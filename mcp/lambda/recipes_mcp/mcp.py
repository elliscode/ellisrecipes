"""A stateless MCP server over Streamable HTTP: JSON-RPC in a POST, one JSON response back.
No SSE stream and no session id, which the spec allows, and which suits Lambda.
"""

import json

from . import config, oauth, recipes
from .http import empty_response, json_response
from .logger import log

SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
DEFAULT_PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "ellisrecipes-mcp", "title": "Ellis Recipes", "version": "1.0.0"}

INSTRUCTIONS = (
    "Adds recipes to the user's recipe website, Ellis Recipes. Use upload_recipe when the user asks to save, "
    "add or upload a recipe to their site."
)

UPLOAD_RECIPE_TOOL = {
    "name": "upload_recipe",
    "title": "Upload recipe",
    "description": (
        "Publish a new recipe to the user's public recipe website. Only call it when the user asks to upload or "
        "save a recipe there. It cannot change an existing recipe.\n\n"
        "Pass the whole recipe as markdown in exactly this format:\n\n"
        "# Meatballs\n\n"
        "## Ingredients\n\n"
        "- `1/2` cup bread crumbs\n"
        "- `1.5` pounds ground beef\n\n"
        "## Directions\n\n"
        "- Preheat the oven to 350 degrees F.\n"
        "- Mix everything, roll into balls and bake for 30 minutes.\n\n"
        "Servings: 6\n\n"
        "Category: Meals\n\n"
        "Link: https://example.com/meatballs\n\n"
        "Tags: Italian, Meat\n\n"
        "Rules:\n"
        "- The first line is the title as an H1. Use '## ' and '### ' for sections.\n"
        "- Write ingredients and directions as '- ' lists, not numbered lists.\n"
        "- Put each ingredient quantity in backticks, number only (`2`, `1/2`, `1.5`), so the site can scale it. "
        "Don't put other numbers, such as temperatures and times, in backticks.\n"
        "- The metadata lines go at the very bottom as plain text. Servings, Category and Tags are required.\n"
        "- Servings is a single number.\n"
        f"- Category is one of: {', '.join(recipes.CATEGORIES)}.\n"
        "- Tags are comma-separated, e.g. Vegetarian, Vegan, Meat, Seafood, Italian, Greek, Mexican, Indian, "
        "Asian, Thanksgiving, Christmas.\n"
        "- Link is optional. Use the URL of the source recipe, or a share link to this chat if the user gave you "
        "one. Otherwise leave the Link line out. Never guess or make up a URL."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "markdown": {
                "type": "string",
                "description": "The complete recipe in the markdown format above, not wrapped in a code fence.",
                "minLength": 1,
                "maxLength": recipes.MAX_MARKDOWN_LENGTH,
            },
        },
        "required": ["markdown"],
        "additionalProperties": False,
    },
    "outputSchema": {
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "title": {"type": "string"},
            "file": {"type": "string"},
            "url": {"type": "string"},
            "duplicate": {"type": "boolean"},
        },
        "required": ["status", "title", "file", "url", "duplicate"],
    },
    "annotations": {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
}


class _InvalidParams(Exception):
    pass


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _call_tool(params, token):
    name = params.get("name")
    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict):
        raise _InvalidParams("arguments must be an object")
    if name != UPLOAD_RECIPE_TOOL["name"]:
        raise _InvalidParams(f"Unknown tool: {name}")

    try:
        result = recipes.upload(arguments.get("markdown"))
    except recipes.RecipeError as e:
        log("RECIPE_REJECTED", level="WARNING", client=token["client"], code=e.code, detail=e.message)
        return {"content": [{"type": "text", "text": e.message}], "isError": True}

    if result["duplicate"]:
        text = f"'{result['title']}' was already uploaded with the same content: {result['url']}"
    else:
        text = f"Uploaded '{result['title']}'. It should be on the site in about a minute: {result['url']}"
    return {"content": [{"type": "text", "text": text}], "structuredContent": result}


def _handle(message, token):
    if not isinstance(message, dict):
        return _error(None, -32600, "Invalid Request")
    if "method" not in message:
        # A response from the client (we never send requests), or junk.
        return (
            None
            if ("result" in message or "error" in message)
            else _error(message.get("id"), -32600, "Invalid Request")
        )
    if "id" not in message:
        return None  # notification, e.g. notifications/initialized

    request_id = message["id"]
    method = message["method"]
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _error(request_id, -32602, "params must be an object")
    try:
        if method == "initialize":
            requested = params.get("protocolVersion")
            result = {
                "protocolVersion": requested if requested in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": INSTRUCTIONS,
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [UPLOAD_RECIPE_TOOL]}
        elif method == "tools/call":
            result = _call_tool(params, token)
        else:
            return _error(request_id, -32601, f"Method not found: {method}")
    except _InvalidParams as e:
        return _error(request_id, -32602, str(e))
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _unauthorized(error):
    challenge = f'Bearer resource_metadata="{config.BASE_URL}/.well-known/oauth-protected-resource"'
    status = 401
    if error == "insufficient_scope":
        status = 403
        challenge += f', error="insufficient_scope", scope="{oauth.SCOPE_WRITE}"'
    elif error:
        challenge += f', error="{error}"'
    return json_response(status, {"error": error or "unauthorized"}, headers={"WWW-Authenticate": challenge})


def mcp_route(event):
    token, error = oauth.validate_access_token(event)
    if token is None:
        return _unauthorized(error)

    try:
        payload = json.loads(event.get("body") or "")
    except ValueError:
        return json_response(400, _error(None, -32700, "Parse error"))

    if isinstance(payload, list):
        responses = [r for r in (_handle(m, token) for m in payload) if r is not None]
        return json_response(200, responses) if responses else empty_response(202)
    response = _handle(payload, token)
    return empty_response(202) if response is None else json_response(200, response)


def method_not_allowed_route(event):
    # Streamable HTTP lets a server decline the GET (SSE) stream and DELETE (session end).
    return empty_response(405, headers={"Allow": "POST"})
