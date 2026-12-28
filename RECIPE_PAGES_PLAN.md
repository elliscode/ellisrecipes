# Recipe cards from markdown, plus blog-style recipe pages

## Context

The `ellisrecipes-generate` Lambda currently converts all 230 recipes to HTML and puts them in one 690 KB `index.html`. Two changes:

1. **Main page:** the generated page holds only the card titles. A recipe's content is fetched from its `.md` file by XHR when the card is opened, and formatted in the browser.
2. **Recipe pages:** a recipe whose markdown has a JSON comment with a valid `path` also gets a page at `/<path>/`, styled like the recipe template described under "Page design": ad, photo, recipe card, optional blog.

Checked on the live site: `/brussel-sprouts/` already looks for `brussel-sprouts/index.html`, and `.md` files are publicly readable. No CloudFront or DNS changes are needed.

## Decisions

| Topic | Decision |
|---|---|
| Card content | XHR to the `.md` on open (your choice) |
| Recipes with a page | Card opens in place, with a "Full page" link (your choice) |
| Info bar | Servings always; `time` and `calories` only if in the JSON; no stars (your choice) |
| Ad | Requested on every device. The "Another app by elliscode" image shows until an ad loads, and stays if none does (your choice) |
| **Search** | With only titles in the page, searching "chickpea" would miss recipes that only have it as an ingredient. The Lambda will also write `search-index.json` (about 170 KB: each recipe's words and tags), loaded only when someone uses search. **Say so if title-only search is fine and I'll drop this.** |
| **Recipe pages** | The Lambda writes finished HTML, not an XHR shell, so Google and link previews can read it |

## The JSON comment

```
<!--
{
    "path": "pastitsio",
    "image": "img/pastitsio.jpg",
    "blog": "blog/pastitsio.md",
    "subtitle": "Greek baked pasta",
    "time": "2 hours",
    "calories": "600"
}
-->
```

The subtitle, time and calories above are made-up examples.

- It can be on one line or several, and `<!---` works too. I'd put it directly under the title. Comments never appear in the rendered recipe.
- `path` must fully match `[a-zA-Z0-9_-]+`. If it doesn't, or the JSON is broken, the recipe is a standard one and the reason is logged.
- Also refused: `css`, `js`, `img`, `markdown`, `blog`, `mcp-inbox` (they'd collide with site folders), and a `path` another recipe already uses.
- Every other field is optional. `image` must be under `img/` and `blog` under `blog/`. File names are case-sensitive.

## Changes

### 1. Generator: `lambda/lambda_function.py`
- Split `generate_recipe_text` into **parse** (title, footer fields, comment, body lines) and **render**.
- `index.html`: each card is just its title, plus `data-md` (URL-encoded `.md` address with `?v=<etag>`, so edits aren't hidden by browser caching) and `data-page` if it has a page. Card IDs don't change, so existing `#SIDES_BRUSSEL_SPROUTS` links keep working.
- Write `search-index.json` and `<path>/index.html` for each recipe page.
- Record the generated paths in a `.pages` file. When a `path` is changed or removed, delete the old page. Only pages listed there are ever deleted.
- Include `blog/` in `list_recipe_versions`, so blog edits made during a build are picked up.
- New `lambda/recipe_page.html`: the page template, filled with `string.Template`. It includes canonical and social-preview tags.

### 2. Browser code: `s3/js/`
- New `recipe-tools.js`, shared by both page types: the markdown formatter (a port of today's Python rules) and, moved from `ellisrecipes.js`, the servings scaling, print, share, alert and address-change modal.
- `ellisrecipes.js`: `showRecipe` fetches and formats on first open, then keeps the result. It shows "Loading…", and a retry message on failure. Buttons are wired up after the content arrives. `searchBackend` uses the search index, and matches titles until that loads.
- New `recipe-page.js`: the ad and page buttons. The ad code is adapted from `foursure/s3/blog/template.html` (same publisher ID, 240x60, app `ellisrecipes`, slot `topbar`).
- The Share button still copies `www.ellisrecipes.com` links. I'll change it to `recipes.elliscode.com`; recipe pages share their own address.
- Must run on KaiOS 2.5's old browser: XHR and flexbox, no `async`, CSS grid or flex `gap`.

### 3. Page design: new `s3/css/recipe-page.css`
The template image isn't in the repo. It is a white page with a full-width food photo across the top third, a large, heavy, high-contrast serif title (Bodoni style, wide letter spacing) centred below it, and a small uppercase subtitle. Next is a thin-bordered bar with icons for servings, time and calories, split by vertical lines. Below are uppercase "INGREDIENTS" (about a third of the width, no bullets) and "DIRECTIONS" (numbered) columns, then a thin-bordered "NOTES" box. All black on white, in serif fonts.

Top to bottom:
1. **Ad bar:** 60px, sticky, ad centred.
2. **Photo:** full width, cropped to a maximum height (about 640px desktop, 260px mobile, 120px KaiOS). A simple placeholder, `img/recipe-placeholder.svg`, is used if there's no image; swap in your own later.
3. **Title, subtitle, bordered info bar.**
4. **Recipe:** ingredients left and numbered directions right; servings scaling, print and share are kept. The source link and tags are only on the main page's card.
5. **Notes box**, if the recipe has a notes section.
6. **Blog**, if set. Supports headings, paragraphs, lists, links, bold, italic and images.

| Width | Layout |
|---|---|
| 600px and up | Two columns, as in the template |
| Under 600px | Ingredients, then directions |
| 240px | Same order, with smaller text, tight margins and a compact info bar |

"Instructions" counts as directions. Eight recipes lack the standard two sections (e.g. Bolognese); given a page, they'd use one column. Printing hides the ad, photo and blog. The title is in Bodoni Moda, and the subtitle and headings in Cormorant Garamond, from Google Fonts. All other text, and everything on KaiOS-sized screens, uses fonts already on the device.

### 4. MCP server: `mcp/lambda/recipes_mcp/recipes.py`, `mcp.py`
ChatGPT or Claude could drop the comment while editing a recipe, which would delete its page. So `parse` will accept the comment anywhere and save it under the title, and `update` will reject an edit that loses it. The tool descriptions will say to keep it.

### 5. Other files
- `release.sh`: exclude `search-index.json` and `.pages` from the `--delete` sync, which would otherwise remove them. Generated pages are already covered by `*index.html`.
- Copy in `s3/img/placeholder-ad.png` (from `kaios-shared-list`) and `s3/js/kaiads.v5.min.js` (from `foursure`).
- `s3/markdown/Pastitsio.md`: add a comment with `path` and `image`, as the first real page. The photo is ready at `s3/img/pastitsio.jpg`. Add `blog`, `subtitle`, `time` and `calories` when you have them.
- Photos for later recipes: JPG, 1920 x 1008 (also the OpenGraph shape), ideally under 300 KB, with location metadata removed. Phone originals are slow on KaiOS and can contain GPS coordinates.
- New `scripts/preview.py`: runs the real generator against the local `s3/` folder and serves the result, without AWS.
- Update `README.md` and `DEPLOYMENT_STEPS.md`.

## What you'll need to do

1. **Trigger:** add an S3 trigger on `ellisrecipes-generate` for the `blog/` prefix, or blog edits won't rebuild pages. It must not cover the whole bucket, or the generator would trigger itself forever.
2. **Permissions:** check that the generator's role can read `blog/*`, and write and delete `*/index.html`, `search-index.json` and `.pages`. Its policy isn't in this repo, so I'll write out the statement to compare.
3. **Deploy:** `./release.sh ls`, then `./release.sh m`. Cards may not open for about a minute, until the new `index.html` is built.
4. **KaiAds:** they require an `app-ads.txt` at your root domain and may delay payment without it. `elliscode.com/app-ads.txt` is currently a 404.
5. **Optional:** CloudFront isn't compressing anything. Turning that on would shrink the text files considerably.

## Verification

- **Python tests** (existing `unittest` command in the README, with updated generator tests): title-only cards, both comment forms, bad/reserved/duplicate paths, missing image or blog, HTML escaping, stale page removal, and the comment surviving MCP edits.
- **Formatter check:** run the new JS formatter in Node over all 230 recipes and compare with the current Python output, so no recipe changes by accident.
- **In a browser**, using `scripts/preview.py`:
  - Main page: open and close, `#` links, back button, scaling, search by ingredient, print, failed fetch.
  - Recipe page at 1280, 768, 375 and 240px: with and without image and blog, sticky ad bar, ad placeholder.
- **You, after deploying:** check both page types on a real KaiOS phone, including whether an ad appears.
