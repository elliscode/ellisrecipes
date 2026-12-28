import glob
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from xml.etree import ElementTree

from botocore.exceptions import ClientError

import fakes
from fakes import get_tokens, json_body, mcp, request

from recipes_mcp import recipes

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")

RECIPE = """# Meatballs

## Ingredients

- `1/2` cup bread crumbs

## Directions

- Bake for 30 minutes.

Servings: 6

Category: Meals

Link: https://www.allrecipes.com/recipe/268249/italian-baked-meatballs/

Tags: Italian, Meat, Christmas
"""


def load_generator():
    """lambda/lambda_function.py, the code that turns these files into the website."""
    path = os.path.join(REPO, "lambda", "lambda_function.py")
    spec = importlib.util.spec_from_file_location("generator", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, pathlib.Path(path).read_text(encoding="utf-8")


class ParseTest(unittest.TestCase):
    def rejects(self, markdown, *expected):
        with self.assertRaises(recipes.RecipeError) as caught:
            recipes.parse(markdown)
        for text in expected:
            self.assertIn(text, caught.exception.message)
        return caught.exception.message

    def test_valid_recipe_is_unchanged(self):
        self.assertEqual(recipes.parse(RECIPE), ("Meatballs", "Meals", RECIPE))

    def test_link_is_optional(self):
        without = re.sub(r"Link:.*\n\n", "", RECIPE)
        self.assertEqual(recipes.parse(without)[2], without)
        self.assertEqual(recipes.parse(re.sub(r"Link:.*", "Link:", RECIPE))[2], without)

    def test_footer_order_case_and_spacing_are_normalized(self):
        messy = "\r\n# Soup\r\n- Boil.\r\ntags: Vegan,  vegan, Greek,\r\nlink: https://x.com/a\r\ncategory: dips and sauces\r\nServings:4\r\n"
        self.assertEqual(
            recipes.parse(messy)[2],
            "# Soup\n\n- Boil.\n\nServings: 4\n\nCategory: Dips And Sauces\n\nLink: https://x.com/a\n\nTags: Vegan, Greek\n",
        )

    def test_title_must_be_first_line_h1(self):
        self.rejects("Here you go!\n" + RECIPE, "first line must be the title")
        self.rejects(RECIPE.replace("# Meatballs", "## Meatballs"), "first line must be the title")
        self.rejects(RECIPE.replace("# Meatballs", "Meatballs"), "first line must be the title")

    def test_required_fields(self):
        for name in ("Servings", "Category", "Tags"):
            self.rejects(re.sub(rf"{name}:.*", "", RECIPE), f"'{name}: ")
            self.rejects(re.sub(rf"{name}:.*", f"{name}:", RECIPE), f"'{name}: ")

    def test_all_problems_reported_at_once(self):
        self.rejects("# Toast\n\n- Toast it.", "'Servings: ", "'Category: ", "'Tags: ")

    def test_bad_values(self):
        self.rejects(RECIPE.replace("Servings: 6", "Servings: 4-6"), "single number")
        self.rejects(RECIPE.replace("Servings: 6", "Servings: 0"), "single number")
        self.rejects(RECIPE.replace("Category: Meals", "Category: Dinner"), "Dips And Sauces", "'Dinner'")
        self.rejects(RECIPE.replace("Italian, Meat, Christmas", ", ,"), "at least one tag")

    def test_bad_links(self):
        for link in ("javascript:alert(1)", "N/A", "[site](https://x.com)", "https://", "https://x.com/a b", "http://[x"):
            self.rejects(re.sub(r"Link:.*", lambda _: f"Link: {link}", RECIPE), "plain http(s) URL")

    def test_fields_must_be_plain_and_at_the_bottom(self):
        message = self.rejects(RECIPE + "\nEnjoy!\n", "very bottom")
        self.assertNotIn("Missing", message)
        self.rejects(RECIPE.replace("Servings: 6", "**Servings:** 6"), "no bold")
        self.rejects(RECIPE + "\nServings: 8\n", "more than one 'Servings:'")

    def test_comments_are_kept_under_the_title(self):
        comment = '<!--\n{\n    "path": "meatballs"\n}\n-->'
        expected = RECIPE.replace("# Meatballs\n", f"# Meatballs\n\n{comment}\n")
        self.assertEqual(recipes.parse(expected)[2], expected)
        self.assertEqual(recipes.parse(f"{comment}\n{RECIPE}")[2], expected)
        self.assertEqual(recipes.parse(f"{RECIPE}\n{comment}")[2], expected)
        self.assertEqual(recipes.parse(RECIPE.replace("## Directions", f"{comment}\n\n## Directions"))[2], expected)
        self.rejects(RECIPE.replace("## Directions", "<!-- oops\n## Directions"), "never closed")
        self.rejects(comment, "nothing in it")

    def test_other_structure(self):
        self.rejects(RECIPE.replace("## Directions", "# Directions"), "only one H1")
        self.rejects(f"```markdown\n{RECIPE}```", "code fence")
        self.rejects("# Toast\n\n## Ingredients\n\nServings: 1\nCategory: Meals\nTags: Vegan", "no content")
        self.rejects("", "required")
        self.rejects(None, "required")
        self.rejects(RECIPE + "x" * recipes.MAX_MARKDOWN_LENGTH, "at most")

    def test_file_names(self):
        self.assertEqual(recipes.file_name("Wendy's Chili"), "Wendy's Chili.md")
        self.assertEqual(recipes.file_name("Jalapeño Dip"), "Jalapeño Dip.md")
        self.assertEqual(recipes.file_name("../../index"), "index.md")
        self.assertEqual(recipes.file_name('50/50 "Best" #1 Rolls?'), "50-50 -Best- -1 Rolls.md")


class MatchesGeneratorTest(unittest.TestCase):
    def test_categories_match(self):
        _, source = load_generator()
        listed = re.search(r"standard_categories = \[(.*?)\]", source, re.DOTALL).group(1)
        self.assertEqual(tuple(re.findall(r"'([^']+)'", listed)), recipes.CATEGORIES)

    def test_generator_renders_upload_with_matching_anchor(self):
        generator, _ = load_generator()
        for title in ("Meatballs", "Wendy's Mac & Cheese", "Jalapeño Dip"):
            parsed, category, markdown = recipes.parse(RECIPE.replace("# Meatballs", f"# {title}"))
            recipe = generator.parse_recipe("markdown/k.md", '"abcdef123456"', markdown)
            self.assertEqual(recipe["category"], "Meals")
            anchor = recipes.recipe_url(parsed, category).split("#")[1]
            self.assertIn(
                f'<div class="card" id="{anchor}" data-md="markdown/k.md?v=abcdef12">', generator.render_card(recipe)
            )

    def test_most_existing_recipes_would_be_accepted(self):
        """Guards against rules that don't fit how the site's recipes are really written."""
        paths = glob.glob(os.path.join(REPO, "s3", "markdown", "*.md"))
        failures = {}
        for path in paths:
            try:
                recipes.parse(pathlib.Path(path).read_text(encoding="utf-8"))
            except recipes.RecipeError as e:
                failures[os.path.basename(path)] = e.message
        self.assertLess(len(failures), len(paths) * 0.05, failures)


class UploadTest(unittest.TestCase):
    def setUp(self):
        self.fakes = fakes.install()
        self.token = get_tokens(self.fakes)["access_token"]
        for name in ("Apple Pie", "Barley", "Zucchini"):
            self.fakes.s3.objects[f"markdown/{name}.md"] = b"# existing"

    def call(self, arguments, name="upload_recipe", token=None):
        message = {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        return mcp(message, token or self.token)

    def upload(self, markdown):
        return json_body(self.call({"markdown": markdown}))["result"]

    def test_upload_writes_inbox_then_site(self):
        result = self.upload(RECIPE)
        self.assertNotIn("isError", result)
        self.assertEqual(self.fakes.s3.puts, ["mcp-inbox/Meatballs.md", "markdown/Meatballs.md"])
        self.assertEqual(self.fakes.s3.objects["markdown/Meatballs.md"], RECIPE.encode())
        self.assertEqual(result["structuredContent"]["url"], "https://recipes.example.com/#MEALS_MEATBALLS")

    def test_retry_is_a_success_without_writing_again(self):
        self.upload(RECIPE)
        result = self.upload(RECIPE)
        self.assertTrue(result["structuredContent"]["duplicate"])
        self.assertEqual(len(self.fakes.s3.puts), 2)

    def test_existing_recipe_is_never_overwritten(self):
        for title in ("Zucchini", "zucchini"):
            result = self.upload(RECIPE.replace("# Meatballs", f"# {title}"))
            self.assertTrue(result["isError"])
            self.assertIn("already exists", result["content"][0]["text"])
        self.assertEqual(self.fakes.s3.puts, [])

    def test_failed_inbox_write_never_reaches_the_site(self):
        self.fakes.s3.fail_put_prefix = "mcp-inbox/"
        self.assertEqual(self.call({"markdown": RECIPE})["statusCode"], 500)
        self.assertNotIn("markdown/Meatballs.md", self.fakes.s3.objects)

    def test_invalid_recipe_is_a_tool_error(self):
        result = self.upload("# Toast\n\n- Toast it.")
        self.assertTrue(result["isError"])
        self.assertEqual(self.fakes.s3.puts, [])

    def test_auth_required(self):
        response = self.call({"markdown": RECIPE}, token="nope")
        self.assertEqual(response["statusCode"], 401)
        self.assertEqual(self.fakes.s3.puts, [])

    def test_unknown_tool(self):
        self.assertEqual(json_body(self.call({}, name="delete_recipe"))["error"]["code"], -32602)

    def test_protocol(self):
        unauthorized = mcp({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertIn("resource_metadata=", unauthorized["headers"]["WWW-Authenticate"])
        message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}
        result = json_body(mcp(message, self.token))["result"]
        self.assertEqual(result["protocolVersion"], "2025-11-25")
        tools = json_body(mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, self.token))["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["upload_recipe", "get_recipe", "update_recipe"])
        notification = mcp({"jsonrpc": "2.0", "method": "notifications/initialized"}, self.token)
        self.assertEqual(notification["statusCode"], 202)
        self.assertEqual(request("GET", "/mcp")["statusCode"], 405)

    def test_example_in_tool_description_is_valid(self):
        from recipes_mcp.mcp import UPDATE_RECIPE_TOOL, UPLOAD_RECIPE_TOOL

        for tool in (UPLOAD_RECIPE_TOOL, UPDATE_RECIPE_TOOL):
            description = tool["description"]
            example = description[description.index("# Meatballs") : description.index("Rules:")]
            self.assertEqual(recipes.parse(example)[0], "Meatballs")


class EditTest(unittest.TestCase):
    EDITED = RECIPE.replace("30 minutes", "25 minutes")
    SITE, INBOX, HASH = "markdown/Meatballs.md", "mcp-inbox/Meatballs.md", "mcp-inbox/Meatballs.sha256"

    def setUp(self):
        self.fakes = fakes.install()
        self.s3 = self.fakes.s3
        self.token = get_tokens(self.fakes)["access_token"]
        self.s3.objects[self.SITE] = RECIPE.encode()
        for name in ("Aloo Gobi", "Turkey Meatballs", "Barley"):
            self.s3.objects[f"markdown/{name}.md"] = RECIPE.replace("# Meatballs", f"# {name}").encode()

    def call_raw(self, name, **arguments):
        params = {"name": name, "arguments": arguments}
        return mcp({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": params}, self.token)

    def call(self, name, **arguments):
        return json_body(self.call_raw(name, **arguments))["result"]

    def version(self, title="Meatballs"):
        return self.call("get_recipe", title=title)["structuredContent"]["version"]

    def update(self, markdown, version=None, file="Meatballs.md"):
        return self.call("update_recipe", file=file, markdown=markdown, version=version or self.version())

    def assert_rejected(self, result, text):
        self.assertTrue(result["isError"])
        self.assertIn(text, result["content"][0]["text"])

    def test_get(self):
        result = self.call("get_recipe", title="meatballs")
        content = result["structuredContent"]
        self.assertEqual(content["markdown"], RECIPE)
        self.assertEqual((content["title"], content["file"]), ("Meatballs", "Meatballs.md"))
        self.assertEqual(content["url"], "https://recipes.example.com/#MEALS_MEATBALLS")
        self.assertIn(content["version"], result["content"][0]["text"])
        self.assertIn(RECIPE, result["content"][0]["text"])

    def test_get_unknown_title_suggests(self):
        self.assert_rejected(self.call("get_recipe", title="the meatballs recipe"), "Meatballs; Turkey Meatballs")
        self.assert_rejected(self.call("get_recipe", title="Allo Gobbi"), "Aloo Gobi")
        self.assert_rejected(self.call("get_recipe", title="Xyzzy"), "Nothing similar")
        self.assert_rejected(self.call("get_recipe"), "required")

    def test_edit_writes_hash_then_inbox_then_site(self):
        result = self.update(self.EDITED)
        self.assertFalse(result["structuredContent"]["unchanged"])
        self.assertEqual(self.s3.puts, [self.HASH, self.INBOX, self.SITE])
        self.assertEqual(self.s3.objects[self.HASH].decode(), hashlib.sha256(RECIPE.encode()).hexdigest())
        self.assertEqual(self.s3.objects[self.INBOX], self.EDITED.encode())
        self.assertEqual(self.s3.objects[self.SITE], self.EDITED.encode())

    def test_second_edit_keeps_first_hash(self):
        self.update(self.EDITED)
        again = self.EDITED.replace("Servings: 6", "Servings: 8")
        self.update(again)
        self.assertEqual(self.s3.objects[self.HASH].decode(), hashlib.sha256(RECIPE.encode()).hexdigest())
        self.assertEqual(self.s3.objects[self.INBOX], again.encode())

    def test_wrong_version_rejected(self):
        self.assert_rejected(self.update(self.EDITED, version="old"), "get_recipe again")
        self.assertEqual(self.s3.puts, [])

    def test_losing_a_race_leaves_the_winner_in_site_and_inbox(self):
        version, other = self.version(), RECIPE.replace("30 minutes", "99 minutes").encode()

        def someone_else_writes(key):
            if key == self.SITE:
                self.s3.before_put = None
                self.s3.objects[self.SITE] = other

        self.s3.before_put = someone_else_writes
        self.assert_rejected(self.update(self.EDITED, version=version), "get_recipe again")
        self.assertEqual(self.s3.objects[self.SITE], other)
        self.assertEqual(self.s3.objects[self.INBOX], other)

    def test_failed_site_write_is_not_left_in_the_inbox(self):
        version = self.version()
        self.s3.fail_put_prefix = "markdown/"
        response = self.call_raw("update_recipe", file="Meatballs.md", markdown=self.EDITED, version=version)
        self.assertEqual(response["statusCode"], 500)
        self.assertEqual(self.s3.objects[self.INBOX], RECIPE.encode())

    def test_unchanged_or_repeated_edit_writes_nothing(self):
        version = self.version()
        self.assertTrue(self.update(RECIPE)["structuredContent"]["unchanged"])
        self.assertEqual(self.s3.puts, [])
        self.update(self.EDITED, version=version)
        self.assertTrue(self.update(self.EDITED, version=version)["structuredContent"]["unchanged"])
        self.assertEqual(len(self.s3.puts), 3)

    def test_rename_rejected(self):
        self.assert_rejected(self.update(self.EDITED.replace("# Meatballs", "# Best Meatballs")), "can't be renamed")
        self.assertEqual(self.s3.puts, [])

    def test_edit_that_would_delete_the_recipes_page_is_rejected(self):
        with_page = RECIPE.replace("# Meatballs\n", '# Meatballs\n\n<!-- {"path": "meatballs"} -->\n')
        self.s3.objects[self.SITE] = with_page.encode()
        self.assert_rejected(self.update(self.EDITED), "/meatballs/")
        self.assertEqual(self.s3.puts, [])
        self.assertNotIn("isError", self.update(with_page.replace("30 minutes", "25 minutes")))
        self.assertNotIn("isError", self.update(with_page.replace('"meatballs"', '"best-meatballs"')))

    def test_invalid_or_unknown_rejected(self):
        self.assert_rejected(self.update(self.EDITED.replace("Servings: 6", "")), "'Servings: ")
        self.assert_rejected(self.update(self.EDITED, file="../index.html"), "no recipe file")
        self.assert_rejected(self.call("update_recipe", markdown=self.EDITED), "required")
        self.assertEqual(self.s3.puts, [])

    def test_recipe_whose_title_differs_from_its_file_name(self):
        old = RECIPE.replace("# Meatballs", "# Easy Goulash Recipe")
        self.s3.objects["markdown/Goulash.md"] = old.encode()
        got = self.call("get_recipe", title="goulash")["structuredContent"]
        self.assertEqual((got["title"], got["file"]), ("Easy Goulash Recipe", "Goulash.md"))
        result = self.update(old.replace("30 minutes", "25 minutes"), got["version"], got["file"])
        self.assertNotIn("isError", result)
        self.assertIn(b"25 minutes", self.s3.objects["markdown/Goulash.md"])
        self.assertNotIn("markdown/Easy Goulash Recipe.md", self.s3.objects)

    def test_old_recipe_that_fails_validation_can_be_read(self):
        self.s3.objects["markdown/Ant Poison.md"] = b"# Ant Poison\n\n- Mix.\n\nServings: 30\n\nCategory: Household\n"
        self.assertEqual(self.call("get_recipe", title="Ant Poison")["structuredContent"]["title"], "Ant Poison")


class GeneratorRebuildTest(unittest.TestCase):
    """lambda_handler in lambda/lambda_function.py."""

    def setUp(self):
        self.generator, _ = load_generator()
        self.s3 = self.generator.s3 = fakes.FakeS3()
        self.s3.PAGE_SIZE = 1000
        self.s3.objects["markdown/Meatballs.md"] = RECIPE.encode()
        patcher = mock.patch.object(self.generator.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_handler(self):
        with mock.patch("builtins.print"):
            self.generator.lambda_handler({}, None)

    def test_builds_once_when_nothing_changes(self):
        self.run_handler()
        self.assertEqual(self.s3.puts, [".processing", "sitemap.xml", "search-index.json", "index.html"])
        self.assertNotIn(".processing", self.s3.objects)

    def test_builds_again_when_a_recipe_is_edited_during_the_build(self):
        def edit(key):
            if key == "index.html":
                self.s3.before_put = None
                self.s3.objects["markdown/Meatballs.md"] = RECIPE.replace("30 minutes", "25 minutes").encode()

        self.s3.before_put = edit
        self.run_handler()
        self.assertEqual(self.s3.puts, [".processing"] + ["sitemap.xml", "search-index.json", "index.html"] * 2)
        self.assertIn(b" 25 ", self.s3.objects["search-index.json"])

    def test_a_failed_build_does_not_block_later_ones(self):
        self.s3.fail_put_prefix = "index.html"
        with self.assertRaises(ClientError):
            self.run_handler()
        self.assertNotIn(".processing", self.s3.objects)


class GeneratorPagesTest(unittest.TestCase):
    def setUp(self):
        self.generator, _ = load_generator()
        self.s3 = self.generator.s3 = fakes.FakeS3()
        self.s3.PAGE_SIZE = 1000

    def add(self, comment, title="Meatballs", recipe=RECIPE):
        text = recipe.replace("# Meatballs\n", f"# {title}\n\n{comment}\n")
        self.s3.objects[f"markdown/{title}.md"] = text.encode()

    def build(self):
        with mock.patch("builtins.print") as printed:
            self.generator.generate_index()
        self.log = "\n".join(str(call.args[0]) for call in printed.call_args_list)
        return self.s3.objects["index.html"].decode()

    def pages(self):
        return [key for key in self.s3.objects if key.endswith("/index.html")]

    def page(self):
        return self.s3.objects["meatballs/index.html"].decode()

    def test_main_page_only_has_titles(self):
        self.add('<!-- {"path": "meatballs"} -->')
        self.add("", "Mac & Cheese")
        index = self.build()
        self.assertIn('data-page="/meatballs/"', index)
        self.assertIn('data-md="markdown/Mac%20%26%20Cheese.md?v=', index)
        self.assertIn(">Mac &amp; Cheese</h3>", index)
        self.assertNotIn("bread crumbs", index)
        words = json.loads(self.s3.objects["search-index.json"])["MEALS_MEATBALLS"].split()
        self.assertLessEqual({"meatballs", "crumbs", "1/2", "christmas", "meals"}, set(words))
        self.assertNotIn("path", " ".join(words))

    def test_comment_forms(self):
        for comment in (
            '<!-- {"path": "meatballs"} -->',
            '<!---\n{\n    "path": "meatballs",\n    "time": "1 hour"\n}\n-->',
            '<!-- a note -->\n<!--{"path":"meatballs"}-->',
        ):
            self.s3.objects.clear()
            self.add(comment)
            self.build()
            self.assertEqual(self.pages(), ["meatballs/index.html"], comment)
            self.assertNotIn("a note", self.page())
            self.assertEqual(recipes.page_path(comment), "meatballs")

    def test_bad_paths_are_ignored(self):
        for comment in (
            '<!-- {"path": "../x"} -->',
            '<!-- {"path": "a b"} -->',
            '<!-- {"path": "a\\n"} -->',
            '<!-- {"path": ""} -->',
            '<!-- {"path": 5} -->',
            '<!-- {"path": "CSS"} -->',
            '<!-- {"path": "x",} -->',
            '<!-- {"image": "img/a.jpg"} -->',
        ):
            self.add(comment)
            self.assertNotIn("data-page", self.build(), comment)
            self.assertEqual(self.pages(), [], comment)

    def test_first_recipe_keeps_a_duplicate_path(self):
        self.add('<!-- {"path": "dinner"} -->', "Apples")
        self.add('<!-- {"path": "dinner"} -->', "Bananas")
        self.assertEqual(self.build().count("data-page"), 1)
        self.assertIn(b"<h1>Apples</h1>", self.s3.objects["dinner/index.html"])
        self.assertIn("another recipe already uses it", self.log)

    def test_old_pages_are_deleted_but_only_ours(self):
        self.s3.objects["handmade/index.html"] = b"hi"
        self.add('<!-- {"path": "old"} -->')
        self.build()
        self.add('<!-- {"path": "new"} -->')
        self.build()
        self.assertEqual(sorted(self.pages()), ["handmade/index.html", "new/index.html"])
        self.add("")
        self.build()
        self.assertEqual(self.pages(), ["handmade/index.html"])

    def test_sitemap_only_lists_recipe_pages(self):
        self.add('<!-- {"path": "meatballs"} -->')
        self.add("", "Apples")
        self.build()
        sitemap = ElementTree.fromstring(self.s3.objects["sitemap.xml"])
        self.assertEqual([url.text for url in sitemap.findall("./{*}url/{*}loc")], ["https://recipes.elliscode.com/meatballs/"])
        self.assertIn("/sitemap.xml", pathlib.Path(REPO, "s3", "robots.txt").read_text())

    def test_page_contents(self):
        self.s3.objects["blog/meatballs.md"] = (
            b"# Why <I> like it\n\nOne **bold** and\n*italic* [link](https://x.com/a_b_c).\n\n- a\n- b\n\n"
            b"![Pan](img/pan.jpg) [bad](javascript:alert)\n"
        )
        self.add(
            '<!-- {"path": "meatballs", "image": "img/my balls.jpg", "blog": "blog/meatballs.md", '
            '"subtitle": "With <b>sauce", "time": "30 minutes", "calories": 200} -->'
        )
        self.build()
        page = self.page()
        for text in (
            '<img id="photo" src="/img/my%20balls.jpg" alt="Meatballs"',
            '<meta property="og:image" content="https://recipes.elliscode.com/img/my%20balls.jpg">',
            '<link rel="canonical" href="https://recipes.elliscode.com/meatballs/">',
            "With &lt;b&gt;sauce",
            "30 minutes",
            "200 calories",
            '<div class="left"><section class="ingredients"><h2>Ingredients</h2><ul><li><span originalvalue="1/2"',
            '<div class="right"><section class="directions"><h2>Directions</h2><ol><li>Bake',
            "<h2>Why &lt;I&gt; like it</h2><p>One <strong>bold</strong> and <em>italic</em> "
            '<a href="https://x.com/a_b_c">link</a>.</p><ul><li>a</li><li>b</li></ul>',
            '<img src="/img/pan.jpg" alt="Pan"> <a href="#">bad</a>',
        ):
            self.assertIn(text, page)
        self.assertNotIn("allrecipes.com", page)
        self.assertNotIn("Christmas", page[page.index("<body>"):])  # Tags are only for search engines

    def structured_data(self):
        found = re.search(r'<script type="application/ld\+json">(.*?)</script>', self.page())
        return json.loads(found.group(1)) if found else None

    def test_structured_data(self):
        self.add(
            '<!-- {"path": "meatballs", "image": "img/a.jpg", "time": "1.5 hours", "calories": "680 kcal"} -->',
            recipe=RECIPE.replace("- Bake", "### Oven:\n\n- Say </script> & bake"),
        )
        self.build()
        data = self.structured_data()
        self.assertEqual(data["@type"], "Recipe")
        self.assertEqual(data["image"], ["https://recipes.elliscode.com/img/a.jpg"])
        self.assertEqual((data["recipeYield"], data["totalTime"]), ("6 servings", "PT90M"))
        self.assertEqual(data["nutrition"]["calories"], "680 calories")
        self.assertEqual(data["recipeIngredient"], ["1/2 cup bread crumbs"])
        section = data["recipeInstructions"][0]
        self.assertEqual((section["@type"], section["name"]), ("HowToSection", "Oven"))
        self.assertEqual(section["itemListElement"][0]["text"], "Say </script> & bake for 30 minutes.")
        self.assertNotIn("description", data)

    def test_no_structured_data_without_a_photo(self):
        self.add('<!-- {"path": "meatballs"} -->')
        self.build()
        self.assertIsNone(self.structured_data())

    def test_durations(self):
        for text, expected in {
            "6 hours": "PT360M",
            "2 hours 30 minutes": "PT150M",
            "1 hr and 5 mins": "PT65M",
            "2 days": "PT2880M",
            "about an hour": "",
            "1-2 hours": "",
            "": "",
        }.items():
            self.assertEqual(self.generator.iso_duration(text), expected, text)

    def test_color(self):
        self.add('<!-- {"path": "meatballs", "color": "#960f18"} -->')
        self.build()
        self.assertIn("<style>:root { --accent: #960f18; --heading: ", self.page())

    def test_bad_color_is_ignored(self):
        for color in ('"pink"', '"#12345"', '"#fff;} body {"', "123456"):
            self.add('<!-- {"path": "meatballs", "color": %s} -->' % color)
            self.build()
            self.assertNotIn("<style>", self.page(), color)
            self.assertIn("ignoring the color", self.log)

    def test_every_color_is_readable(self):
        def rgb(shade):
            return [int(shade[i:i + 2], 16) / 255 for i in (0, 2, 4)]

        for color in ("#fff", "#000", "#ffc0cb", "#ffff00", "#00ff00", "#c2185b", "#0000ff", "#888888"):
            shades = dict(re.findall(r"--(\w+): #(\w{6});", self.generator.render_theme(color)))
            for text, behind in (
                ("accent", "background"), ("accent", "pale"), ("heading", "light"), ("text", "light")
            ):
                ratio = self.generator.contrast(rgb(shades[text]), rgb(shades[behind]))
                self.assertGreater(ratio, 4.4, (color, text, behind))

    def test_page_without_optional_things(self):
        self.add('<!-- {"path": "meatballs", "image": "https://x.com/a.jpg", "blog": "blog/missing.md"} -->')
        self.build()
        self.assertIn('src="/img/recipe-placeholder.svg"', self.page())
        self.assertIn('class="author"', self.page())
        for text in ("og:image", "calories", 'class="blog"', 'class="subtitle"'):
            self.assertNotIn(text, self.page())

    def test_notes_and_missing_sections(self):
        lines = ["## Equipment", "- pan", "## Ingredients", "- egg", "## Instructions", "- fry", "## Recipe Notes:", "- hot"]
        html = self.generator.render_sections(lines)
        order = [html.index(text) for text in ("Equipment", 'class="columns"', "Ingredients", "Instructions", 'class="notes"')]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("columns", self.generator.render_sections(["## Ingredients", "- egg", "## Preparation", "- fry"]))


@unittest.skipUnless(shutil.which("node"), "needs node")
class FormatterMatchesGeneratorTest(unittest.TestCase):
    def test_cards_and_pages_format_every_recipe_the_same(self):
        """formatRecipe in recipe-tools.js formats cards, and render_lines in lambda_function.py formats pages."""
        generator, _ = load_generator()
        files = sorted(glob.glob(os.path.join(REPO, "s3", "markdown", "*.md")))
        script = (
            "const fs = require('fs'); const [tools, ...files] = process.argv.slice(1);"
            "const format = new Function(fs.readFileSync(tools, 'utf8') + '; return formatRecipe;')();"
            "console.log(JSON.stringify(files.map(f => format(fs.readFileSync(f, 'utf8'), 'id', 'url', null).html)));"
        )
        tools = os.path.join(REPO, "s3", "js", "recipe-tools.js")
        done = subprocess.run(["node", "-e", script, tools, *files], capture_output=True, text=True, check=True)
        for path, card in zip(files, json.loads(done.stdout), strict=True):
            with mock.patch("builtins.print"):
                recipe = generator.parse_recipe("k", "", pathlib.Path(path).read_text(encoding="utf-8"))
            html = ""
            lines = []
            for line in [*recipe["lines"], None]:
                if line is None or line.startswith("## "):
                    html += generator.render_lines(lines, "ul").replace("h4>", "h6>").replace("h3>", "h5>")
                    html += f"<h4>{generator.escape(line.strip('# '))}</h4>" if line else ""
                    lines = []
                else:
                    lines.append(line)
            self.assertIn(html + '<div class="close-div">', card, os.path.basename(path))


class CollectInboxTest(unittest.TestCase):
    SCRIPT = os.path.join(REPO, "mcp", "scripts", "collect_inbox.sh")

    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        (self.dir / "mcp-inbox").mkdir()
        (self.dir / "s3" / "markdown").mkdir(parents=True)
        self.local = self.dir / "s3" / "markdown" / "Wendy's Chili.md"
        self.inbox = self.dir / "mcp-inbox" / "Wendy's Chili.md"
        self.hash = self.dir / "mcp-inbox" / "Wendy's Chili.sha256"

    def run_script(self):
        done = subprocess.run([os.path.abspath(self.SCRIPT)], cwd=self.dir, capture_output=True, text=True)
        return done.returncode, done.stdout

    def write(self, local=None, inbox=None, replaced=None):
        for path, text in ((self.local, local), (self.inbox, inbox)):
            if text is not None:
                path.write_text(text)
        if replaced is not None:
            self.hash.write_text(hashlib.sha256(replaced.encode()).hexdigest())

    def test_new_recipe(self):
        self.write(inbox="new", replaced="uploaded then edited")
        code, out = self.run_script()
        self.assertEqual((code, self.local.read_text()), (0, "new"))
        self.assertIn("New recipe", out)
        self.assertEqual(list((self.dir / "mcp-inbox").iterdir()), [])

    def test_identical(self):
        self.write(local="same", inbox="same", replaced="old")
        self.assertEqual(self.run_script()[0], 0)
        self.assertEqual(list((self.dir / "mcp-inbox").iterdir()), [])

    def test_clean_edit(self):
        self.write(local="old", inbox="new", replaced="old")
        code, out = self.run_script()
        self.assertEqual((code, self.local.read_text()), (0, "new"))
        self.assertIn("Updated recipe", out)
        self.assertEqual(list((self.dir / "mcp-inbox").iterdir()), [])

    def test_conflicts_keep_both_copies(self):
        for replaced in (None, "old"):
            self.write(local="edited locally too", inbox="new", replaced=replaced)
            code, out = self.run_script()
            self.assertEqual(code, 1)
            self.assertIn("CONFLICT", out)
            self.assertEqual((self.local.read_text(), self.inbox.read_text()), ("edited locally too", "new"))

    def test_hash_without_recipe_is_a_warning(self):
        self.write(local="old", replaced="old")
        code, out = self.run_script()
        self.assertEqual(code, 0)
        self.assertIn("WARNING", out)
        self.assertTrue(self.hash.exists())


if __name__ == "__main__":
    unittest.main()
