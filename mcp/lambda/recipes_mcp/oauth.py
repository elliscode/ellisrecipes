"""A minimal OAuth 2.1 authorization server for the predefined clients in config.CLIENTS (ChatGPT, Claude).

- Authorization code flow with PKCE (S256 only), RFC 9207 "iss" in every redirect response.
- The user proves who they are with a texted code to a number in ADMIN_PHONES.
- Tokens are opaque random strings, stored only as SHA-256 hashes.
- Access tokens last 1 hour. Refresh tokens rotate on every use; replaying a rotated one
  (after a short grace period for concurrent refreshes) revokes the whole grant.
- A grant lasts at most 120 days from authorization, however often it is refreshed.
- Every code, grant and refresh token belongs to one client and is refused from any other.
- Deleting the grant record revokes every token issued under it, immediately.
"""

import base64
import binascii
import hashlib
import hmac
import re
import secrets
from urllib.parse import unquote_plus, urlencode, urlsplit

from . import clock, config, otp, store, templates
from .http import get_query, html_response, json_response, parse_body, redirect_response
from .logger import log, mask_phone

SCOPE_WRITE = "recipes:write"
SCOPE_OFFLINE = "offline_access"
SUPPORTED_SCOPES = (SCOPE_WRITE, SCOPE_OFFLINE)

ACCESS_TOKEN_SECONDS = 60 * 60
GRANT_SECONDS = 120 * 24 * 60 * 60  # ~4 months
AUTH_REQUEST_SECONDS = 10 * 60
AUTH_CODE_SECONDS = 2 * 60
REFRESH_REUSE_GRACE_SECONDS = 60

CODE_VERIFIER_RE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
S256_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9\-_]{43}$")


# --- helpers -----------------------------------------------------------------------------


def hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _new_secret():
    return secrets.token_urlsafe(32)


def _same(a, b):
    return isinstance(a, str) and isinstance(b, str) and hmac.compare_digest(a.encode(), b.encode())


def _s256(verifier):
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _find_client(client_id):
    """The configured client with this ID, or None. Clients without an ID set are disabled."""
    for client in config.CLIENTS.values():
        if client.client_id and _same(client_id, client.client_id):
            return client
    return None


def _resource_ok(resource):
    return isinstance(resource, str) and resource.rstrip("/") == config.mcp_resource()


def _with_params(uri, params):
    params = {k: v for k, v in params.items() if v}
    return uri + ("&" if "?" in uri else "?") + urlencode(params)


def _page(status, html, client=None):
    # Chrome applies form-action to the redirect after a form post, so the client's
    # redirect origins have to be allowed alongside 'self'.
    origins = sorted({f"{urlsplit(u).scheme}://{urlsplit(u).netloc}" for u in (client.redirect_uris if client else ())})
    csp = (
        "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; "
        f"form-action {' '.join(["'self'", *origins])}"
    )
    return html_response(status, html, headers={"Content-Security-Policy": csp})


def _token_error(status, error, description=None, headers=None):
    body = {"error": error}
    if description:
        body["error_description"] = description
    return json_response(status, body, headers={"Cache-Control": "no-store", **(headers or {})})


# --- metadata ----------------------------------------------------------------------------


def protected_resource_metadata_route(event):
    """RFC 9728."""
    return json_response(
        200,
        {
            "resource": config.mcp_resource(),
            "authorization_servers": [config.BASE_URL],
            "scopes_supported": [SCOPE_WRITE],
            "bearer_methods_supported": ["header"],
            "resource_name": "Ellis Recipes",
        },
    )


def authorization_server_metadata_route(event):
    """RFC 8414."""
    base = config.BASE_URL
    return json_response(
        200,
        {
            "issuer": base,
            "authorization_endpoint": f"{base}/authorize",
            "token_endpoint": f"{base}/token",
            "revocation_endpoint": f"{base}/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
            "revocation_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
            "scopes_supported": list(SUPPORTED_SCOPES),
            "authorization_response_iss_parameter_supported": True,
        },
    )


# --- authorization endpoint + pages ------------------------------------------------------


def authorize_route(event):
    q = get_query(event)
    client_id = q.get("client_id", "")
    redirect_uri = q.get("redirect_uri", "")

    # Never redirect to an unverified client or URI: show an error page instead.
    client = _find_client(client_id)
    if client is None:
        log("AUTHORIZE_REJECTED", level="WARNING", reason="unknown_client")
        return _page(400, templates.error_page("Unknown client."))
    if redirect_uri not in client.redirect_uris:
        # Logged in full so it can be added to <CLIENT>_REDIRECT_URIS if it is genuine.
        log("AUTHORIZE_REJECTED", level="WARNING", reason="redirect_uri_not_allowed", client=client.key, redirect_uri=redirect_uri)
        return _page(400, templates.error_page("This redirect URI is not allowed."))

    state = q.get("state", "")

    def fail(error, description):
        log("AUTHORIZE_REJECTED", level="WARNING", reason=error, detail=description)
        return redirect_response(
            _with_params(
                redirect_uri,
                {"error": error, "error_description": description, "state": state, "iss": config.BASE_URL},
            )
        )

    if q.get("response_type") != "code":
        return fail("unsupported_response_type", "response_type must be code")
    challenge = q.get("code_challenge", "")
    if q.get("code_challenge_method") != "S256" or not S256_CHALLENGE_RE.match(challenge):
        return fail("invalid_request", "PKCE with code_challenge_method=S256 is required")
    resource = q.get("resource") or config.mcp_resource()
    if not _resource_ok(resource):
        return fail("invalid_target", f"resource must be {config.mcp_resource()}")
    requested = (q.get("scope") or "").split()
    unknown = [s for s in requested if s not in SUPPORTED_SCOPES]
    if unknown:
        return fail("invalid_scope", f"unsupported scope: {' '.join(unknown)}")
    scope = SCOPE_WRITE + (f" {SCOPE_OFFLINE}" if SCOPE_OFFLINE in requested else "")

    request_id = _new_secret()
    store.put_item(
        {
            "key1": "authreq",
            "key2": request_id,
            "client": client.key,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": challenge,
            "resource": config.mcp_resource(),
            "scope": scope,
            "phone": "",
            "expiration": clock.now() + AUTH_REQUEST_SECONDS,
        }
    )
    log("AUTHORIZE_STARTED", client=client.key)
    return _page(200, templates.phone_form(request_id, client.name), client)


def _expired_page():
    return _page(400, templates.error_page("This authorization request has expired. Start connecting again."))


def authorize_otp_route(event):
    body = parse_body(event)
    request_id = body.get("request_id", "")
    request = store.get_item("authreq", request_id)
    if request is None:
        return _expired_page()
    client = config.CLIENTS[request["client"]]

    phone = otp.normalize_phone(body.get("phone"))
    if phone is None:
        return _page(400, templates.phone_form(request_id, client.name, error="Enter a 10-digit US phone number."), client)

    # The same answer whether or not the number is allowed, so it can't be probed.
    notice = "If that number can use this service, a code is on its way. It expires in 5 minutes."
    if otp.is_allowed(phone):
        if not otp.request_otp(phone, client.name):
            notice = "A code was already sent in the last 5 minutes. Check your messages."
        request["phone"] = phone
    else:
        log("OTP_NOT_ALLOWED", level="WARNING", phone=mask_phone(phone))
        request["phone"] = ""
    store.put_item(request)
    return _page(200, templates.code_form(request_id, client.name, notice=notice), client)


def authorize_verify_route(event):
    body = parse_body(event)
    request_id = body.get("request_id", "")
    request = store.get_item("authreq", request_id)
    if request is None:
        return _expired_page()
    client = config.CLIENTS[request["client"]]

    phone = request.get("phone")
    if not phone:
        return _page(403, templates.code_form(request_id, client.name, error="Incorrect code, please try again."), client)
    error = otp.verify_otp(phone, body.get("code"))
    if error:
        return _page(403, templates.code_form(request_id, client.name, error=error), client)

    if store.take_item("authreq", request_id) is None:
        return _expired_page()
    code = _new_secret()
    store.put_item(
        {
            "key1": "authcode",
            "key2": hash_token(code),
            "client": client.key,
            "redirect_uri": request["redirect_uri"],
            "code_challenge": request["code_challenge"],
            "resource": request["resource"],
            "scope": request["scope"],
            "phone": phone,
            "expiration": clock.now() + AUTH_CODE_SECONDS,
        }
    )
    log("AUTHORIZE_APPROVED", client=client.key, phone=mask_phone(phone))
    return redirect_response(
        _with_params(request["redirect_uri"], {"code": code, "state": request["state"], "iss": config.BASE_URL})
    )


# --- token + revocation endpoints --------------------------------------------------------


def _client_credentials(event, body):
    auth = (event.get("headers") or {}).get("authorization", "")
    if auth.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(auth[6:].strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return None, None, True
        client_id, _, secret = decoded.partition(":")
        return unquote_plus(client_id), unquote_plus(secret), True
    return body.get("client_id"), body.get("client_secret"), False


def _authenticate_client(event, body):
    """(client, None) when the client is authenticated; otherwise (None, the 401 response to return)."""
    client_id, secret, used_basic = _client_credentials(event, body)
    client = _find_client(client_id)
    if client and secret and _same(secret, config.get_client_secret(client)):
        return client, None
    log("CLIENT_AUTH_FAILED", level="WARNING")
    headers = {"WWW-Authenticate": 'Basic realm="ellisrecipes-mcp"'} if used_basic else None
    return None, _token_error(401, "invalid_client", "client authentication failed", headers)


def _issue_tokens(grant):
    now = clock.now()
    access_token = _new_secret()
    refresh_token = _new_secret()
    access_expiration = min(now + ACCESS_TOKEN_SECONDS, grant["expiration"])
    store.put_item(
        {
            "key1": "access",
            "key2": hash_token(access_token),
            "client": grant["client"],
            "grant_id": grant["key2"],
            "phone": grant["phone"],
            "scope": grant["scope"],
            "resource": grant["resource"],
            "expiration": access_expiration,
        }
    )
    store.put_item(
        {
            "key1": "refresh",
            "key2": hash_token(refresh_token),
            "client": grant["client"],
            "grant_id": grant["key2"],
            "expiration": grant["expiration"],
        }
    )
    return json_response(
        200,
        {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": access_expiration - now,
            "refresh_token": refresh_token,
            "scope": grant["scope"],
        },
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


def _exchange_code(client, body):
    code = body.get("code")
    if not code:
        return _token_error(400, "invalid_request", "code is required")
    record = store.take_item("authcode", hash_token(code))
    if record is None or record["client"] != client.key:
        return _token_error(400, "invalid_grant", "authorization code is invalid, expired or already used")
    if body.get("redirect_uri") != record["redirect_uri"]:
        return _token_error(400, "invalid_grant", "redirect_uri does not match the authorization request")
    verifier = body.get("code_verifier", "")
    if not CODE_VERIFIER_RE.match(verifier) or not _same(_s256(verifier), record["code_challenge"]):
        return _token_error(400, "invalid_grant", "PKCE verification failed")
    resource = body.get("resource")
    if resource and not _resource_ok(resource):
        return _token_error(400, "invalid_target", f"resource must be {config.mcp_resource()}")

    now = clock.now()
    grant = store.put_item(
        {
            "key1": "grant",
            "key2": _new_secret(),
            "client": client.key,
            "phone": record["phone"],
            "scope": record["scope"],
            "resource": record["resource"],
            "created_at": now,
            "expiration": now + GRANT_SECONDS,
        }
    )
    log("GRANT_CREATED", client=client.key, grant_id=grant["key2"][:8], phone=mask_phone(grant["phone"]))
    return _issue_tokens(grant)


def _revoke_grant(grant_id, reason):
    store.delete_item("grant", grant_id)
    log(
        "GRANT_REVOKED",
        level="WARNING" if reason == "refresh_token_reuse" else "INFO",
        grant_id=grant_id[:8],
        reason=reason,
    )


def _refresh(client, body):
    token = body.get("refresh_token")
    if not token:
        return _token_error(400, "invalid_request", "refresh_token is required")
    token_hash = hash_token(token)
    # Check the owner before taking the token, so another client can't use it up.
    record = store.get_item("refresh", token_hash)
    if record is not None and record["client"] != client.key:
        return _token_error(400, "invalid_grant", "refresh token is invalid, expired or already used")
    record = store.take_item("refresh", token_hash)
    if record is None:
        used = store.get_item("refresh_used", token_hash)
        if used is not None and used["client"] == client.key and clock.now() - used["used_at"] > REFRESH_REUSE_GRACE_SECONDS:
            # A rotated token came back: assume it leaked and kill the grant.
            _revoke_grant(used["grant_id"], "refresh_token_reuse")
        return _token_error(400, "invalid_grant", "refresh token is invalid, expired or already used")

    grant = store.get_item("grant", record["grant_id"])
    if grant is None:
        return _token_error(400, "invalid_grant", "the authorization was revoked or has expired")
    store.put_item(
        {
            "key1": "refresh_used",
            "key2": token_hash,
            "client": client.key,
            "grant_id": grant["key2"],
            "used_at": clock.now(),
            "expiration": grant["expiration"],
        }
    )
    return _issue_tokens(grant)


def token_route(event):
    body = parse_body(event)
    client, failure = _authenticate_client(event, body)
    if failure:
        return failure
    grant_type = body.get("grant_type")
    if grant_type == "authorization_code":
        return _exchange_code(client, body)
    if grant_type == "refresh_token":
        return _refresh(client, body)
    return _token_error(400, "unsupported_grant_type", "grant_type must be authorization_code or refresh_token")


def revoke_route(event):
    """RFC 7009. Revoking any token revokes its whole grant. Always 200, even for unknown tokens."""
    body = parse_body(event)
    client, failure = _authenticate_client(event, body)
    if failure:
        return failure
    token = body.get("token")
    if token:
        token_hash = hash_token(token)
        for key1 in ("access", "refresh", "refresh_used"):
            record = store.get_item(key1, token_hash)
            if record is not None and record["client"] == client.key:
                _revoke_grant(record["grant_id"], "revocation_endpoint")
                break
    return json_response(200, {}, headers={"Cache-Control": "no-store"})


# --- resource server side ----------------------------------------------------------------


def validate_access_token(event):
    """Returns (token_record, None) or (None, error) where error is None when no token was sent,
    "invalid_token", or "insufficient_scope"."""
    auth = (event.get("headers") or {}).get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return None, None
    token = auth[7:].strip()
    record = store.get_item("access", hash_token(token)) if token else None
    if record is None or not _resource_ok(record.get("resource")):
        return None, "invalid_token"
    if store.get_item("grant", record["grant_id"]) is None:
        return None, "invalid_token"
    if SCOPE_WRITE not in record.get("scope", "").split():
        return None, "insufficient_scope"
    return record, None
