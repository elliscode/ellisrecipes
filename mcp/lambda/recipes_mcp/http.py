"""API Gateway HTTP API (payload v2) helpers: request parsing and response building."""

import base64
import json
from urllib.parse import parse_qsl

# Bearer-token endpoints use no cookies, so a wildcard origin is safe. It lets browser-based
# MCP clients (e.g. MCP Inspector) reach the metadata, token and /mcp endpoints.
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Authorization, Content-Type, Mcp-Protocol-Version, Mcp-Session-Id",
    "Access-Control-Expose-Headers": "WWW-Authenticate, Mcp-Session-Id",
}


def normalize_event(event):
    event = dict(event or {})
    event["headers"] = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    if event.get("isBase64Encoded") and event.get("body"):
        event["body"] = base64.b64decode(event["body"]).decode("utf-8")
        event["isBase64Encoded"] = False
    return event


def get_method(event):
    http_ctx = (event.get("requestContext") or {}).get("http") or {}
    return (http_ctx.get("method") or event.get("httpMethod") or "").upper()


def get_path(event):
    path = event.get("rawPath") or event.get("path") or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    return path


def get_query(event):
    return event.get("queryStringParameters") or {}


def get_source_ip(event):
    return ((event.get("requestContext") or {}).get("http") or {}).get("sourceIp")


def parse_body(event):
    """The request body as a dict: JSON, or application/x-www-form-urlencoded."""
    body = event.get("body")
    if not body:
        return {}
    content_type = (event.get("headers") or {}).get("content-type", "")
    if "json" in content_type or body.lstrip().startswith("{"):
        try:
            data = json.loads(body)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}
    return dict(parse_qsl(body, keep_blank_values=True))


def json_response(status, body, headers=None):
    all_headers = {"Content-Type": "application/json", **CORS_HEADERS}
    all_headers.update(headers or {})
    return {"statusCode": status, "headers": all_headers, "body": json.dumps(body)}


def empty_response(status, headers=None):
    all_headers = dict(CORS_HEADERS)
    all_headers.update(headers or {})
    return {"statusCode": status, "headers": all_headers, "body": ""}


def html_response(status, html, headers=None):
    all_headers = {
        "Content-Type": "text/html; charset=utf-8",
        "Cache-Control": "no-store",
        "X-Frame-Options": "DENY",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }
    all_headers.update(headers or {})
    return {"statusCode": status, "headers": all_headers, "body": html}


def redirect_response(location, headers=None):
    all_headers = {"Location": location, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    all_headers.update(headers or {})
    return {"statusCode": 302, "headers": all_headers, "body": ""}
