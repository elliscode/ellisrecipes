import glob
import hashlib
import importlib.util
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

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
        generator.s3 = fakes.FakeS3()
        for title in ("Meatballs", "Wendy's Mac & Cheese", "Jalapeño Dip"):
            parsed, category, markdown = recipes.parse(RECIPE.replace("# Meatballs", f"# {title}"))
            generator.s3.objects["k"] = markdown.encode()
            html, generated_category = generator.generate_recipe_text({"Key": "k"})
            self.assertEqual(generated_category, "Meals")
            anchor = recipes.recipe_url(parsed, category).split("#")[1]
            self.assertIn(f'<div class="card" id="{anchor}" servings="6">', html)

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
        self.assertEqual(self.s3.puts, [".processing", "index.html"])
        self.assertNotIn(".processing", self.s3.objects)

    def test_builds_again_when_a_recipe_is_edited_during_the_build(self):
        def edit(key):
            if key == "index.html":
                self.s3.before_put = None
                self.s3.objects["markdown/Meatballs.md"] = RECIPE.replace("30 minutes", "25 minutes").encode()

        self.s3.before_put = edit
        self.run_handler()
        self.assertEqual(self.s3.puts, [".processing", "index.html", "index.html"])
        self.assertIn(b"25 minutes", self.s3.objects["index.html"])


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
