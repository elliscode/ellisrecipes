"""Validates a recipe's markdown and saves it to the website's bucket.

The format is what lambda/lambda_function.py (ellisrecipes-generate) parses:

    # Title
    ...ingredients and directions...
    Servings: 6
    Category: Meals
    Link: https://...        (optional)
    Tags: Italian, Meat

Each recipe is written twice: to markdown/, which triggers the site rebuild, and to
mcp-inbox/, which release.sh pulls into the git repo. Without the inbox copy, the next
`release.sh s` (an `aws s3 sync --delete`) would delete the recipe.
"""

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
    lines = [line.rstrip() for line in text.strip().splitlines()]
    problems = []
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
        raise RecipeError("invalid", "Not uploaded. Fix and try again:\n- " + "\n- ".join(dict.fromkeys(problems)))

    footer = [f"Servings: {servings}", f"Category: {category}"]
    if link:
        footer.append(f"Link: {link}")
    footer.append(f"Tags: {', '.join(tags)}")
    content = "\n".join(body).strip("\n")
    return title, category, f"# {title}\n\n{content}\n\n" + "\n\n".join(footer) + "\n"


def file_name(title):
    """The .md file name for a title. The site links to it unescaped, so URL and path syntax is replaced."""
    name = re.sub(r"[^\w\s\-'&,().!]", "-", title)
    return re.sub(r"\s+", " ", name).strip(" .-") + ".md"


def recipe_url(title, category):
    """Deep link to the recipe's card. Builds the same element id as ellisrecipes-generate."""
    anchor = re.sub(r"[^a-zA-Z0-9]+", "_", category.upper() + "_" + escape(title).upper())
    return f"{config.SITE_URL}/#{anchor}"


def _find_existing(name):
    """The key of a recipe with this file name, ignoring case, or None."""
    kwargs = {"Bucket": config.BUCKET_NAME, "Prefix": MARKDOWN_PREFIX}
    while True:
        page = config.s3.list_objects_v2(**kwargs)
        for item in page.get("Contents", []):
            if item["Key"][len(MARKDOWN_PREFIX) :].casefold() == name.casefold():
                return item["Key"]
        if not page.get("IsTruncated"):
            return None
        kwargs["ContinuationToken"] = page["NextContinuationToken"]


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
        f"Not uploaded: a recipe called '{title}' already exists, and existing recipes can't be changed here. "
        "Ask the user whether to upload it under a different title.",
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

    existing = _find_existing(name)
    if existing:
        current = config.s3.get_object(Bucket=config.BUCKET_NAME, Key=existing)["Body"].read()
        if current == normalized.encode("utf-8"):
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
