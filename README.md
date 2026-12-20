# Structure

All of the website files are located in the s3 folder, which should be put in an S3 bucket

There is one lambda function here, that will generate a new index.html based on all of the markdown files in the markdown directory of the s3 bucket you create

![markdown files are fed into the lambda, which generates the index.html file](flow.png)

# MCP server

`mcp/` is a second lambda, at `https://recipes.mcp.elliscode.com/mcp`, that lets ChatGPT and Claude add, read and edit recipes. It has three tools:

- `upload_recipe(markdown)` adds a recipe, and refuses to overwrite an existing one
- `get_recipe(title)` returns a recipe's markdown and version, or suggests similar titles
- `update_recipe(file, version, markdown)` replaces a recipe, if it hasn't changed since `get_recipe` read it. It can't rename or delete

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