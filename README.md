# Structure

All of the website files are located in the s3 folder, which should be put in an S3 bucket

There is one lambda function here (`lambda/`), that will generate these from the markdown files in the markdown directory of the s3 bucket you create:

- `index.html`, with only the title of each recipe. The browser fetches a recipe's markdown file and formats it (`s3/js/recipe-tools.js`) when its card is opened
- `search-index.json`, the words in each recipe, so that search finds ingredients too
- `<path>/index.html`, a full page for each recipe that asks for one, from `lambda/recipe_page.html`
- `sitemap.xml`, which lists only those full pages, not the main page. `s3/robots.txt` points search engines to it

![markdown files are fed into the lambda, which generates the index.html file](flow.png)

# Giving a recipe its own page

Add a comment with JSON in it under the recipe's title. Only `path` is required:

```
# Pastitsio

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

- `path`: the page is at `https://recipes.elliscode.com/pastitsio/`. Letters, numbers, `_` and `-` only, and not the name of a site folder such as `img`. Anything else is ignored, and the reason is in the lambda's log. If you change or remove it, the old page is deleted
- `image`: a file in `s3/img/`, also used for link previews. Use a JPG of 1920 x 1008, ideally under 300 KB, with the location metadata removed. Without one, `img/recipe-placeholder.svg` is shown
- `blog`: a markdown file in `s3/blog/`, shown under the recipe. It can have headings, paragraphs, lists, links, images, bold and italic
- `color`: a color for the page's headings, buttons, lines and backgrounds instead of red, like `#c2185b`. The lighter and darker shades are worked out from it, and a color too light to read is darkened
- file names are case-sensitive
- `time` and `calories` are also given to Google, for its recipe results. Write the time like `45 minutes` or `2 hours 30 minutes`, and the calories per serving. Google only gets this data if the recipe has an `image`

## Preparing the photo

This turns a phone photo (HEIC or JPG) into the right size and removes its location. It needs ImageMagick (`brew install imagemagick`). Run it from the root of the repo, with your own file names:

```
magick ~/Downloads/IMG_1234.HEIC -auto-orient -resize 1920x1008^ -gravity center -crop 1920x1008+0+0 +repage -profile "/System/Library/ColorSync/Profiles/sRGB Profile.icc" -strip -quality 80 s3/img/my-recipe.jpg
```

- It keeps the middle of the photo. If the food is too high or low in the result, change the last number of `+0+0`: `+0-40` keeps a part 40 pixels higher up, and `+0+40` one 40 pixels lower
- If the file is over 300 KB, lower the `80`
- Wide screens also cut off some of the top and bottom, so leave space around the food when taking the photo

## About the author

The "About the author" text at the bottom of every page is in `lambda/recipe_page.html`, and its photo is `s3/img/ellis.jpg`.

# Preview

To see the site on your computer before releasing it, run this and open http://localhost:8000:

`uv run --no-project --python 3.14 --with boto3 python scripts/preview.py`

# MCP server

`mcp/` is a second lambda, at `https://recipes.mcp.elliscode.com/mcp`, that lets ChatGPT and Claude add, read and edit recipes. It has three tools:

- `upload_recipe(markdown)` adds a recipe, and refuses to overwrite an existing one
- `get_recipe(title)` returns a recipe's markdown and version, or suggests similar titles
- `update_recipe(file, version, markdown)` replaces a recipe, if it hasn't changed since `get_recipe` read it. It can't rename or delete, or remove the comment that gives a recipe its own page

Uploads and edits must be in the right format:

- the first line is the title, as an H1
- the last lines are `Servings:`, `Category:`, `Link:` (optional) and `Tags:`

Both write the recipe to `markdown/` in the bucket, which regenerates the site, and to `mcp-inbox/`. `./release.sh s` moves the inbox into `s3/markdown/` before it syncs, so uploads are not deleted and edits are not reverted. An edit also leaves the hash of the version it replaced in the inbox. If that isn't the version in your local `s3/markdown/`, the release stops with a `CONFLICT` for you to sort out. **Commit those files afterwards.**

Connecting requires a code texted to an allowed phone number. The OAuth code is adapted from `chatgpt-aws-twilio-integration`.

- Setup: [DEPLOYMENT_STEPS.md](DEPLOYMENT_STEPS.md)
- Deploy code changes: `./release.sh m`
- Tests: `uv run --no-project --python 3.14 --with boto3 python -m unittest discover -s mcp/tests`

# Throwback

To when this was hosted on half a laptop in my basement

[django version](https://github.com/elliscode/ellisrecipes/tree/af8ad287b6a0f831802d51a1440a6f052906f3e1)
