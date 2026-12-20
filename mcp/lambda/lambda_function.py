import traceback

from recipes_mcp import config, http, mcp, oauth
from recipes_mcp.logger import log, set_context

ROUTES = {
    ("GET", "/.well-known/oauth-protected-resource"): oauth.protected_resource_metadata_route,
    ("GET", "/.well-known/oauth-protected-resource/mcp"): oauth.protected_resource_metadata_route,
    ("GET", "/.well-known/oauth-authorization-server"): oauth.authorization_server_metadata_route,
    ("GET", "/authorize"): oauth.authorize_route,
    ("POST", "/authorize/otp"): oauth.authorize_otp_route,
    ("POST", "/authorize/verify"): oauth.authorize_verify_route,
    ("POST", "/token"): oauth.token_route,
    ("POST", "/revoke"): oauth.revoke_route,
    ("POST", "/mcp"): mcp.mcp_route,
    ("GET", "/mcp"): mcp.method_not_allowed_route,
    ("DELETE", "/mcp"): mcp.method_not_allowed_route,
    ("GET", "/health"): lambda event: http.json_response(200, {"status": "up"}),
}


def lambda_handler(event, context):
    event = http.normalize_event(event)
    method = http.get_method(event)
    path = http.get_path(event)
    set_context(request_id=getattr(context, "aws_request_id", None), method=method, path=path)
    log("REQUEST", source_ip=http.get_source_ip(event), user_agent=event["headers"].get("user-agent"))

    if not config.BASE_URL:
        log("MISSING_CONFIG", level="ERROR", detail="BASE_URL is not set")

    if method == "OPTIONS":
        response = http.empty_response(204)
    else:
        handler = ROUTES.get((method, path))
        if handler is None:
            response = http.json_response(404, {"error": "not_found"})
        else:
            try:
                response = handler(event)
            except Exception:
                log("UNHANDLED", level="ERROR", error=traceback.format_exc())
                response = http.json_response(500, {"error": "server_error"})

    log("RESPONSE", status=response["statusCode"])
    return response
