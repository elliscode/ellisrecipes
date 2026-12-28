"""Validates a recipe's markdown and saves it to the website's bucket.

The format is what lambda/lambda_function.py (ellisrecipes-generate) parses:

    # Title
    ...ingredients and directions...
    Servings: 6
    Category: Meals
    Link: https://...        (optional)
    Tags: Italian, Meat

An HTML comment under the title can hold JSON with the recipe's page settings, such as
{"path": "meatballs"}, which gives the recipe its own page at /meatballs/.

Each recipe is written twice: to markdown/, which triggers the site rebuild, and to
mcp-inbox/, which release.sh pulls into the git repo. Without the inbox copy, the next
`release.sh s` (an `aws s3 sync --delete`) would delete the recipe.

An edit also writes mcp-inbox/<name>.sha256, the hash of the version it replaced. That is how
collect_inbox.sh tells an edit of the version in git from a real conflict.
"""

import difflib
import hashlib
import json
import re
import unicodedata
from html import escape
from urllib.parse import urlsplit

from botocore.exceptions import ClientError

from . import config
from .logger import log

# Must match standard_categories in lambda/lambda_function.py (a test checks this).
CATEGORIES = (
    "Meals",
    "Sides",
    "Bread",
    "Soups",
    "Snacks",
    "Dips And Sauces",
    "Drinks",
    "Desserts",
    "Ingredients",
    "Baby Food",
    "Household",
)

MARKDOWN_PREFIX = "markdown/"
INBOX_PREFIX = "mcp-inbox/"
MAX_MARKDOWN_LENGTH = 50_000
MAX_TITLE_LENGTH = 100

FIELDS = ("Servings", "Category", "Link", "Tags")
_FIELD_RE = re.compile(r"^(Servings|Category|Link|Tags)\s*:(.*)$", re.IGNORECASE)
_BOLD_FIELD_RE = re.compile(r"^[*_]+(Servings|Category|Link|Tags)\b", re.IGNORECASE)
_COMMENT_RE = re.compile(r"<!--(.*?)-->", re.DOTALL)
_PATH_RE = re.compile(r"[a-zA-Z0-9_-]+")
_SERVINGS_RE = re.compile(r"^\d+(\.\d+)?$")


class RecipeError(Exception):
    """A problem the LLM can fix. The message is returned to it."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _split_footer(lines):
    """Splits trailing metadata lines off. Returns (body lines, [(field, value), ...] in order)."""
    found = []
    end = len(lines)
    while end > 0:
        line = lines[end - 1].strip()
        match = _FIELD_RE.match(line)
        if match:
            found.append((match.group(1).capitalize(), match.group(2).strip()))
        elif line:
            break
        end -= 1
    return lines[:end], found[::-1]


def _split_comments(text):
    """Takes the HTML comments out, wherever they are. Returns (text without them, [comment, ...])."""
    comments = [match.group(0) for match in _COMMENT_RE.finditer(text)]
    if comments:
        text = re.sub(r"\n{3,}", "\n\n", _COMMENT_RE.sub("", text))
    return text, comments


def page_path(markdown):
    """The path of the recipe's own page, or None. Follows parse_page_settings in lambda/lambda_function.py."""
    for comment in _COMMENT_RE.findall(markdown):
        try:
            settings = json.loads(comment.strip().strip("-").strip())
        except ValueError:
            continue
        path = settings.get("path") if isinstance(settings, dict) else None
        if isinstance(path, str) and _PATH_RE.fullmatch(path):
            return path
    return None


def _check_title(line, problems):
    if not line.startswith("# "):
        problems.append("The first line must be the title as a markdown H1, e.g. '# Meatballs'.")
        return ""
    title = re.sub(r"\s+", " ", line).strip("# ")
    if not any(c.isalnum() for c in title):
        problems.append("The title on the first line is empty.")
    elif len(title) > MAX_TITLE_LENGTH:
        problems.append(f"The title must be at most {MAX_TITLE_LENGTH} characters.")
    return title


def _check_link(link):
    try:
        parts = urlsplit(link)
        ok = parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
    except ValueError:
        ok = False
    return ok and not re.search(r"[\s<>\"]", link)


def parse(markdown):
    """Returns (title, category, normalized markdown), or raises RecipeError listing every problem."""
    if not isinstance(markdown, str) or not markdown.strip():
        raise RecipeError("empty", "markdown is required: the full recipe as a string.")
    if len(markdown) > MAX_MARKDOWN_LENGTH:
        raise RecipeError("too_long", f"The recipe must be at most {MAX_MARKDOWN_LENGTH} characters.")

    text = unicodedata.normalize("NFC", markdown.lstrip("\ufeff"))
    text = "\n".join(line.rstrip() for line in text.splitlines())
    text, comments = _split_comments(text)
    if not text.strip():
        raise RecipeError("empty", "The recipe has nothing in it except a comment.")
    lines = [line.rstrip() for line in text.strip().splitlines()]
    problems = []
    if "<!--" in text:
        problems.append("There is an HTML comment that is never closed with '-->'.")
    title = _check_title(lines[0], problems)
    body, found = _split_footer(lines[1:])

    misplaced = set()
    for line in (line.strip() for line in body):
        match = _FIELD_RE.match(line) or _BOLD_FIELD_RE.match(line)
        if match:
            misplaced.add(match.group(1).capitalize())
        elif line.startswith("# "):
            problems.append("Use only one H1 (the title). Use '## ' for sections such as '## Ingredients'.")
        elif line.startswith("```"):
            problems.append("Do not wrap the recipe in a code fence.")
    if misplaced:
        names = ", ".join(f for f in FIELDS if f in misplaced)
        problems.append(
            f"{names}: must be plain lines (no bold) at the very bottom of the recipe, with nothing but "
            "other metadata lines after them."
        )
    if not any(line.strip() and not line.strip().startswith("#") for line in body):
        problems.append("The recipe has no content between the title and the metadata lines.")

    fields = dict(found)
    for name in FIELDS:
        if sum(1 for f, _ in found if f == name) > 1:
            problems.append(f"There is more than one '{name}:' line.")

    def value(name, example):
        """A required field's value. Adds a problem if it's missing, unless it was reported as misplaced."""
        if not fields.get(name) and name not in misplaced:
            problems.append(f"Missing required line at the bottom, e.g. '{name}: {example}'.")
        return fields.get(name, "")

    servings = value("Servings", "6")
    if servings and not (_SERVINGS_RE.match(servings) and float(servings) > 0):
        problems.append(f"Servings must be a single number above 0, e.g. 'Servings: 6', not '{servings}'.")

    raw_category = value("Category", "Meals")
    category = {c.lower(): c for c in CATEGORIES}.get(raw_category.lower(), "")
    if raw_category and not category:
        problems.append(f"Category must be one of: {', '.join(CATEGORIES)}. '{raw_category}' is not one of them.")

    tags = []
    raw_tags = value("Tags", "Italian, Meat")
    for tag in (t.strip() for t in raw_tags.split(",")):
        if tag and tag.lower() not in (t.lower() for t in tags):
            tags.append(tag)
    if raw_tags and not tags:
        problems.append("Tags must have at least one tag, e.g. 'Tags: Italian, Meat'.")

    link = fields.get("Link", "")
    if link and not _check_link(link):
        problems.append(
            "Link must be a plain http(s) URL, e.g. 'Link: https://example.com/recipe'. "
            "If there is no real URL, leave the Link line out."
        )

    if problems:
        raise RecipeError("invalid", "Not saved. Fix and try again:\n- " + "\n- ".join(dict.fromkeys(problems)))

    footer = [f"Servings: {servings}", f"Category: {category}"]
    if link:
        footer.append(f"Link: {link}")
    footer.append(f"Tags: {', '.join(tags)}")
    content = "\n\n".join([*comments, "\n".join(body).strip("\n")])
    return title, category, f"# {title}\n\n{content}\n\n" + "\n\n".join(footer) + "\n"


def file_name(title):
    """The .md file name for a title. The site links to it unescaped, so URL and path syntax is replaced."""
    name = re.sub(r"[^\w\s\-'&,().!]", "-", title)
    return re.sub(r"\s+", " ", name).strip(" .-") + ".md"


def recipe_url(title, category):
    """Deep link to the recipe's card. Builds the same element id as ellisrecipes-generate."""
    anchor = re.sub(r"[^a-zA-Z0-9]+", "_", category.upper() + "_" + escape(title).upper())
    return f"{config.SITE_URL}/#{anchor}"


def _list_files():
    """The file names of every recipe on the site."""
    names = []
    kwargs = {"Bucket": config.BUCKET_NAME, "Prefix": MARKDOWN_PREFIX}
    while True:
        page = config.s3.list_objects_v2(**kwargs)
        names += [item["Key"][len(MARKDOWN_PREFIX) :] for item in page.get("Contents", [])]
        if not page.get("IsTruncated"):
            return [name for name in names if name.endswith(".md")]
        kwargs["ContinuationToken"] = page["NextContinuationToken"]


def _match(name, files):
    """The file with this name, ignoring case, or None."""
    return next((f for f in files if f.casefold() == name.casefold()), None)


def _suggest(title, files):
    """Up to 8 recipe names that share a word with the title or are spelled like it, best first."""
    wanted = title.casefold()
    words = {w for w in re.findall(r"\w+", wanted) if len(w) > 2} - {"the", "and", "with", "recipe"}
    scored = []
    for name in (f.removesuffix(".md") for f in files):
        name_words = set(re.findall(r"\w+", name.casefold()))
        shared = len(words & name_words)
        similarity = difflib.SequenceMatcher(None, wanted, name.casefold()).ratio()
        if shared or similarity >= 0.6:
            scored.append((-shared, len(name_words), -similarity, name))
    return [name for *_, name in sorted(scored)[:8]]


def _read(name):
    """(content bytes, ETag) of a recipe on the site."""
    response = config.s3.get_object(Bucket=config.BUCKET_NAME, Key=MARKDOWN_PREFIX + name)
    return response["Body"].read(), response["ETag"]


def _put(key, markdown, **kwargs):
    config.s3.put_object(
        Bucket=config.BUCKET_NAME,
        Key=key,
        Body=markdown.encode("utf-8"),
        ContentType="text/markdown; charset=utf-8",
        **kwargs,
    )


def _already_exists(title):
    return RecipeError(
        "exists",
        f"Not uploaded: a recipe called '{title}' already exists. Ask the user whether to change that recipe "
        "(get_recipe, then update_recipe) or upload this one under a different title.",
    )


def upload(markdown):
    title, category, normalized = parse(markdown)
    name = file_name(title)
    result = {
        "status": "uploaded",
        "title": title,
        "file": name,
        "url": recipe_url(title, category),
        "duplicate": False,
    }

    existing = _match(name, _list_files())
    if existing:
        if _read(existing)[0] == normalized.encode("utf-8"):
            return {**result, "duplicate": True}  # a retried call
        raise _already_exists(title)

    # Inbox first: a recipe must never be live without the copy that protects it from release.sh.
    _put(INBOX_PREFIX + name, normalized)
    try:
        _put(MARKDOWN_PREFIX + name, normalized, IfNoneMatch="*")
    except ClientError as e:
        if e.response["Error"]["Code"] in ("PreconditionFailed", "ConditionalRequestConflict"):
            raise _already_exists(title) from e
        raise
    log("RECIPE_UPLOADED", file=name, category=category)
    return result


def _current_title(markdown, name):
    """The title as the site shows it. A few old recipes have a title that differs from the file name."""
    lines = _split_comments(markdown.lstrip("\ufeff"))[0].strip().splitlines()
    return _check_title(lines[0], []) or name.removesuffix(".md") if lines else name.removesuffix(".md")


def _current_url(markdown, title):
    try:
        return recipe_url(title, parse(markdown)[1])
    except RecipeError:
        return config.SITE_URL  # an old recipe that doesn't pass today's checks


def get(title):
    if not isinstance(title, str) or not title.strip():
        raise RecipeError("empty", "title is required.")
    title = title.strip()
    files = _list_files()
    name = _match(title, files) or _match(file_name(title), files)
    if name is None:
        suggestions = _suggest(title, files)
        hint = (
            f"The closest are: {'; '.join(suggestions)}. Use one if it is clearly what the user meant, otherwise ask."
            if suggestions
            else "Nothing similar was found. Ask the user for the recipe's name on the site."
        )
        raise RecipeError("not_found", f"There is no recipe called '{title}'. {hint}")
    content, etag = _read(name)
    markdown = content.decode("utf-8")
    current_title = _current_title(markdown, name)
    return {
        "title": current_title,
        "file": name,
        "url": _current_url(markdown, current_title),
        "version": etag.strip('"'),
        "markdown": markdown,
    }


def _stale():
    return RecipeError(
        "stale",
        "Not saved: the recipe has changed since you read it. Call get_recipe again and redo the edit on that version.",
    )


def update(name, markdown, version):
    if not isinstance(name, str) or not isinstance(version, str) or not version.strip():
        raise RecipeError("empty", "file and version are required: pass the values that get_recipe returned.")
    title, category, normalized = parse(markdown)
    existing = _match(name, _list_files())
    if existing is None:
        raise RecipeError("not_found", f"There is no recipe file '{name}'. Use the file value from get_recipe.")
    name = existing

    current, etag = _read(name)
    current_title = _current_title(current.decode("utf-8"), name)
    if file_name(title).casefold() != file_name(current_title).casefold():
        raise RecipeError(
            "renamed",
            f"Not saved: recipes can't be renamed here. Keep the first line as '# {current_title}', and tell the "
            "user the title can't be changed this way.",
        )
    path = page_path(current.decode("utf-8"))
    if path and not page_path(normalized):
        raise RecipeError(
            "page_lost",
            f"Not saved: this recipe has its own page, /{path}/, and the edit would delete it. Copy the "
            "'<!-- { ... } -->' comment under the title from get_recipe exactly.",
        )
    new = normalized.encode("utf-8")
    result = {
        "status": "updated",
        "title": title,
        "file": name,
        "url": recipe_url(title, category),
        "unchanged": False,
    }
    # Before the version check, so that repeating a successful call succeeds.
    if current in (new, markdown.encode("utf-8")):
        return {**result, "status": "unchanged", "unchanged": True}
    if etag.strip('"') != version.strip().strip('"'):
        raise _stale()

    # The first hash since the last release is the version git has, so later edits must not replace it.
    try:
        _put(f"{INBOX_PREFIX}{name.removesuffix('.md')}.sha256", hashlib.sha256(current).hexdigest(), IfNoneMatch="*")
    except ClientError as e:
        if e.response["Error"]["Code"] != "PreconditionFailed":
            raise
    _put(INBOX_PREFIX + name, normalized)
    try:
        _put(MARKDOWN_PREFIX + name, normalized, IfMatch=etag)
    except ClientError as e:
        # The site didn't take the edit, so the inbox mustn't keep it, or the next release would publish it.
        _put(INBOX_PREFIX + name, _read(name)[0].decode("utf-8"))
        if e.response["Error"]["Code"] in ("PreconditionFailed", "ConditionalRequestConflict"):
            raise _stale() from e
        raise
    log("RECIPE_UPDATED", file=name, category=category)
    return result
