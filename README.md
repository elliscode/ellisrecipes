# Structure

All of the website files are located in the s3 folder, which should be put in an S3 bucket

There is one lambda function here, that will generate a new index.html based on all of the markdown files in the markdown directory of the s3 bucket you create

![markdown files are fed into the lambda, which generates the index.html file](flow.png)

# MCP server

`mcp/` is a second lambda, at `https://recipes.mcp.elliscode.com/mcp`, that lets ChatGPT and Claude add recipes. It has one tool, `upload_recipe(markdown)`, which checks the format and refuses to overwrite an existing recipe:

- the first line is the title, as an H1
- the last lines are `Servings:`, `Category:`, `Link:` (optional) and `Tags:`

It writes each recipe to `markdown/` in the bucket, which regenerates the site, and to `mcp-inbox/`. `./release.sh s` moves the inbox into `s3/markdown/` before it syncs, so uploaded recipes are not deleted. **Commit those files afterwards.**

Connecting requires a code texted to an allowed phone number. The OAuth code is adapted from `chatgpt-aws-twilio-integration`.

- Setup: [DEPLOYMENT_STEPS.md](DEPLOYMENT_STEPS.md)
- Deploy code changes: `./release.sh m`
- Tests: `uv run --no-project --python 3.14 --with boto3 python -m unittest discover -s mcp/tests`

# Throwback

To when this was hosted on half a laptop in my basement

[django version](https://github.com/elliscode/ellisrecipes/tree/af8ad287b6a0f831802d51a1440a6f052906f3e1)