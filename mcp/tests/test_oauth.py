import base64
import unittest

import fakes
from fakes import (
    PHONE,
    REDIRECT_URI,
    authorize_query,
    get_auth_code,
    get_tokens,
    json_body,
    mcp,
    pkce_pair,
    redirect_params,
    request,
    request_id_from,
    token_request,
)

from recipes_mcp import oauth

PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


class MetadataTest(unittest.TestCase):
    def setUp(self):
        fakes.install()

    def test_protected_resource_metadata(self):
        body = json_body(request("GET", "/.well-known/oauth-protected-resource"))
        self.assertEqual(body["resource"], "https://api.example.com/mcp")
        self.assertEqual(body["authorization_servers"], ["https://api.example.com"])

    def test_authorization_server_metadata(self):
        body = json_body(request("GET", "/.well-known/oauth-authorization-server"))
        self.assertEqual(body["issuer"], "https://api.example.com")
        self.assertEqual(body["code_challenge_methods_supported"], ["S256"])
        self.assertTrue(body["authorization_response_iss_parameter_supported"])
        self.assertIn("offline_access", body["scopes_supported"])


class AuthorizeTest(unittest.TestCase):
    def setUp(self):
        self.fakes = fakes.install()
        _, self.challenge = pkce_pair()

    def start(self):
        page = request("GET", "/authorize", query=authorize_query(self.challenge))
        self.assertEqual(page["statusCode"], 200)
        self.assertIn("frame-ancestors 'none'", page["headers"]["Content-Security-Policy"])
        self.assertIn("https://chatgpt.com", page["headers"]["Content-Security-Policy"])
        return request_id_from(page["body"])

    def test_full_flow_redirects_with_code_state_and_iss(self):
        request_id = self.start()
        request("POST", "/authorize/otp", body={"request_id": request_id, "phone": "(555) 555-0100"}, form=True)
        sms = self.fakes.sqs.sent[-1]
        self.assertEqual(sms["body"]["phone"], "+15555550100")
        code = sms["body"]["message"].split()[0]
        response = request("POST", "/authorize/verify", body={"request_id": request_id, "code": code}, form=True)
        location, params = redirect_params(response)
        self.assertTrue(location.startswith(REDIRECT_URI + "?"))
        self.assertEqual(params["state"], "xyz")
        self.assertEqual(params["iss"], "https://api.example.com")
        self.assertIn("code", params)
        # The request is used up.
        again = request("POST", "/authorize/verify", body={"request_id": request_id, "code": code}, form=True)
        self.assertEqual(again["statusCode"], 400)

    def test_unknown_client_gets_error_page_not_redirect(self):
        response = request("GET", "/authorize", query=authorize_query(self.challenge, client_id="evil"))
        self.assertEqual(response["statusCode"], 400)
        self.assertNotIn("Location", response["headers"])

    def test_unlisted_redirect_uri_gets_error_page_not_redirect(self):
        response = request(
            "GET", "/authorize", query=authorize_query(self.challenge, redirect_uri="https://evil.example/cb")
        )
        self.assertEqual(response["statusCode"], 400)
        self.assertNotIn("Location", response["headers"])

    def test_missing_pkce_redirects_with_error(self):
        response = request("GET", "/authorize", query=authorize_query(self.challenge, code_challenge_method="plain"))
        _, params = redirect_params(response)
        self.assertEqual(params["error"], "invalid_request")
        self.assertEqual(params["iss"], "https://api.example.com")

    def test_wrong_resource_redirects_with_invalid_target(self):
        response = request("GET", "/authorize", query=authorize_query(self.challenge, resource="https://other/mcp"))
        _, params = redirect_params(response)
        self.assertEqual(params["error"], "invalid_target")

    def test_unknown_scope_redirects_with_invalid_scope(self):
        response = request("GET", "/authorize", query=authorize_query(self.challenge, scope="admin"))
        _, params = redirect_params(response)
        self.assertEqual(params["error"], "invalid_scope")

    def test_disallowed_phone_gets_same_answer_and_no_sms(self):
        request_id = self.start()
        response = request("POST", "/authorize/otp", body={"request_id": request_id, "phone": "2125551234"}, form=True)
        self.assertEqual(response["statusCode"], 200)
        self.assertIn("If that number can use this service", response["body"])
        self.assertEqual(self.fakes.sqs.sent, [])
        verify = request("POST", "/authorize/verify", body={"request_id": request_id, "code": "123456"}, form=True)
        self.assertEqual(verify["statusCode"], 403)

    def test_invalid_phone_shows_form_again(self):
        request_id = self.start()
        response = request("POST", "/authorize/otp", body={"request_id": request_id, "phone": "123"}, form=True)
        self.assertEqual(response["statusCode"], 400)
        self.assertIn("10-digit", response["body"])

    def test_no_resend_while_code_live(self):
        request_id = self.start()
        request("POST", "/authorize/otp", body={"request_id": request_id, "phone": PHONE}, form=True)
        response = request("POST", "/authorize/otp", body={"request_id": request_id, "phone": PHONE}, form=True)
        self.assertIn("already sent", response["body"])
        self.assertEqual(len(self.fakes.sqs.sent), 1)

    def test_wrong_code_then_wait_then_lockout(self):
        request_id = self.start()
        request("POST", "/authorize/otp", body={"request_id": request_id, "phone": PHONE}, form=True)
        real = self.fakes.sqs.sent[-1]["body"]["message"].split()[0]
        wrong = "000000" if real != "000000" else "111111"

        response = request("POST", "/authorize/verify", body={"request_id": request_id, "code": wrong}, form=True)
        self.assertIn("Incorrect code", response["body"])
        response = request("POST", "/authorize/verify", body={"request_id": request_id, "code": real}, form=True)
        self.assertIn("Please wait", response["body"])

        for _ in range(4):
            self.fakes.clock.advance(31)
            response = request("POST", "/authorize/verify", body={"request_id": request_id, "code": wrong}, form=True)
        self.assertIn("Too many incorrect codes", response["body"])
        self.fakes.clock.advance(31)
        response = request("POST", "/authorize/verify", body={"request_id": request_id, "code": real}, form=True)
        self.assertIn("expired", response["body"])

    def test_expired_request(self):
        request_id = self.start()
        self.fakes.clock.advance(oauth.AUTH_REQUEST_SECONDS + 1)
        response = request("POST", "/authorize/otp", body={"request_id": request_id, "phone": PHONE}, form=True)
        self.assertEqual(response["statusCode"], 400)
        self.assertIn("expired", response["body"])


class TokenTest(unittest.TestCase):
    def setUp(self):
        self.fakes = fakes.install()

    def exchange(self, code, verifier="v" * 43, **overrides):
        body = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
        }
        body.update(overrides)
        return token_request(body)

    def test_code_exchange_issues_tokens(self):
        response = self.exchange(get_auth_code(self.fakes))
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")
        body = json_body(response)
        self.assertEqual(body["token_type"], "Bearer")
        self.assertEqual(body["expires_in"], 3600)
        self.assertEqual(body["scope"], "recipes:write offline_access")
        self.assertIn("refresh_token", body)
        # Only hashes are stored.
        self.assertNotIn(body["access_token"], self.fakes.dynamo.records("access"))
        self.assertIn(oauth.hash_token(body["access_token"]), self.fakes.dynamo.records("access"))

    def test_client_secret_post_also_works(self):
        verifier, _ = pkce_pair()
        code = get_auth_code(self.fakes, verifier)
        body = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
        }
        self.assertEqual(token_request(body, basic=False)["statusCode"], 200)

    def test_code_is_single_use(self):
        code = get_auth_code(self.fakes)
        self.assertEqual(self.exchange(code)["statusCode"], 200)
        response = self.exchange(code)
        self.assertEqual(json_body(response)["error"], "invalid_grant")

    def test_wrong_verifier_rejected(self):
        response = self.exchange(get_auth_code(self.fakes), verifier="w" * 43)
        self.assertEqual(json_body(response)["error"], "invalid_grant")

    def test_wrong_redirect_uri_rejected(self):
        response = self.exchange(get_auth_code(self.fakes), redirect_uri="https://chatgpt.com/other")
        self.assertEqual(json_body(response)["error"], "invalid_grant")

    def test_expired_code_rejected(self):
        code = get_auth_code(self.fakes)
        self.fakes.clock.advance(oauth.AUTH_CODE_SECONDS + 1)
        self.assertEqual(json_body(self.exchange(code))["error"], "invalid_grant")

    def test_bad_client_secret_rejected(self):
        code = get_auth_code(self.fakes)
        response = request(
            "POST",
            "/token",
            body={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": "test-client",
                "client_secret": "nope",
            },
            form=True,
        )
        self.assertEqual(response["statusCode"], 401)
        self.assertEqual(json_body(response)["error"], "invalid_client")

    def test_unsupported_grant_type(self):
        response = token_request({"grant_type": "client_credentials"})
        self.assertEqual(json_body(response)["error"], "unsupported_grant_type")

    def test_refresh_rotates(self):
        tokens = get_tokens(self.fakes)
        response = token_request({"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
        self.assertEqual(response["statusCode"], 200)
        new = json_body(response)
        self.assertNotEqual(new["refresh_token"], tokens["refresh_token"])
        self.assertEqual(json_body(mcp(PING, new["access_token"]))["result"], {})
        # The old refresh token no longer works.
        again = token_request({"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
        self.assertEqual(json_body(again)["error"], "invalid_grant")

    def test_quick_replay_of_rotated_token_does_not_revoke(self):
        tokens = get_tokens(self.fakes)
        new = json_body(token_request({"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}))
        token_request({"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
        self.assertEqual(mcp(PING, new["access_token"])["statusCode"], 200)

    def test_late_replay_of_rotated_token_revokes_grant(self):
        tokens = get_tokens(self.fakes)
        new = json_body(token_request({"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}))
        self.fakes.clock.advance(oauth.REFRESH_REUSE_GRACE_SECONDS + 1)
        token_request({"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
        self.assertEqual(mcp(PING, new["access_token"])["statusCode"], 401)
        latest = token_request({"grant_type": "refresh_token", "refresh_token": new["refresh_token"]})
        self.assertEqual(json_body(latest)["error"], "invalid_grant")

    def test_access_token_expires_after_an_hour(self):
        tokens = get_tokens(self.fakes)
        self.fakes.clock.advance(3599)
        self.assertEqual(mcp(PING, tokens["access_token"])["statusCode"], 200)
        self.fakes.clock.advance(2)
        self.assertEqual(mcp(PING, tokens["access_token"])["statusCode"], 401)

    def test_grant_ends_after_120_days_even_with_refreshes(self):
        tokens = get_tokens(self.fakes)
        refresh = tokens["refresh_token"]
        for _ in range(119):
            self.fakes.clock.advance(24 * 60 * 60)
            response = token_request({"grant_type": "refresh_token", "refresh_token": refresh})
            self.assertEqual(response["statusCode"], 200)
            refresh = json_body(response)["refresh_token"]
        self.fakes.clock.advance(24 * 60 * 60)
        response = token_request({"grant_type": "refresh_token", "refresh_token": refresh})
        self.assertEqual(json_body(response)["error"], "invalid_grant")

    def test_access_token_capped_at_grant_expiry(self):
        tokens = get_tokens(self.fakes)
        self.fakes.clock.advance(oauth.GRANT_SECONDS - 600)
        response = token_request({"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
        self.assertEqual(json_body(response)["expires_in"], 600)

    def test_revoke_kills_access_and_refresh(self):
        tokens = get_tokens(self.fakes)
        response = request(
            "POST",
            "/revoke",
            body={"token": tokens["refresh_token"], "client_id": "test-client", "client_secret": "test-secret"},
            form=True,
        )
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(mcp(PING, tokens["access_token"])["statusCode"], 401)
        again = token_request({"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
        self.assertEqual(json_body(again)["error"], "invalid_grant")

    def test_revoke_requires_client_auth(self):
        tokens = get_tokens(self.fakes)
        response = request("POST", "/revoke", body={"token": tokens["access_token"]}, form=True)
        self.assertEqual(response["statusCode"], 401)
        self.assertEqual(mcp(PING, tokens["access_token"])["statusCode"], 200)


class TwoClientsTest(unittest.TestCase):
    """ChatGPT and Claude have separate credentials, and neither can use what was issued to the other."""

    def setUp(self):
        self.fakes = fakes.install()

    def as_claude(self, path, body):
        creds = base64.b64encode(f"{fakes.CLAUDE_CLIENT_ID}:{fakes.CLAUDE_CLIENT_SECRET}".encode()).decode()
        return request("POST", path, body=body, headers={"Authorization": f"Basic {creds}"}, form=True)

    def claude_tokens(self):
        verifier, challenge = pkce_pair()
        redirect_uri = fakes.CLAUDE_REDIRECT_URI
        query = authorize_query(challenge, client_id=fakes.CLAUDE_CLIENT_ID, redirect_uri=redirect_uri)
        page = request("GET", "/authorize", query=query)
        self.assertIn("Claude is asking", page["body"])
        self.assertNotIn("ChatGPT", page["body"])
        self.assertIn("https://claude.ai", page["headers"]["Content-Security-Policy"])
        request_id = request_id_from(page["body"])
        request("POST", "/authorize/otp", body={"request_id": request_id, "phone": PHONE}, form=True)
        code = self.fakes.sqs.sent[-1]["body"]["message"].split()[0]
        response = request("POST", "/authorize/verify", body={"request_id": request_id, "code": code}, form=True)
        location, params = redirect_params(response)
        self.assertTrue(location.startswith(redirect_uri + "?"))
        body = {
            "grant_type": "authorization_code",
            "code": params["code"],
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }
        response = self.as_claude("/token", body)
        self.assertEqual(response["statusCode"], 200)
        return json_body(response)

    def test_claude_full_flow_and_refresh(self):
        tokens = self.claude_tokens()
        self.assertEqual(mcp(PING, tokens["access_token"])["statusCode"], 200)
        new = self.as_claude("/token", {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
        self.assertEqual(mcp(PING, json_body(new)["access_token"])["statusCode"], 200)

    def test_redirect_uri_of_other_client_rejected(self):
        _, challenge = pkce_pair()
        response = request(
            "GET", "/authorize", query=authorize_query(challenge, redirect_uri=fakes.CLAUDE_REDIRECT_URI)
        )
        self.assertEqual(response["statusCode"], 400)

    def test_secret_of_other_client_rejected(self):
        body = {"grant_type": "refresh_token", "client_id": fakes.CLAUDE_CLIENT_ID, "client_secret": "test-secret"}
        self.assertEqual(request("POST", "/token", body=body, form=True)["statusCode"], 401)

    def test_code_of_other_client_rejected(self):
        body = {
            "grant_type": "authorization_code",
            "code": get_auth_code(self.fakes),
            "redirect_uri": REDIRECT_URI,
            "code_verifier": "v" * 43,
        }
        self.assertEqual(json_body(self.as_claude("/token", body))["error"], "invalid_grant")

    def test_refresh_token_of_other_client_rejected_and_not_used_up(self):
        tokens = get_tokens(self.fakes)
        body = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}
        self.assertEqual(json_body(self.as_claude("/token", body))["error"], "invalid_grant")
        self.assertEqual(token_request(body)["statusCode"], 200)

    def test_revoking_one_client_leaves_the_other(self):
        chatgpt, claude = get_tokens(self.fakes), self.claude_tokens()
        self.as_claude("/revoke", {"token": chatgpt["access_token"]})  # not Claude's, so ignored
        self.assertEqual(mcp(PING, chatgpt["access_token"])["statusCode"], 200)
        self.as_claude("/revoke", {"token": claude["access_token"]})
        self.assertEqual(mcp(PING, claude["access_token"])["statusCode"], 401)
        self.assertEqual(mcp(PING, chatgpt["access_token"])["statusCode"], 200)

    def test_blank_client_id_is_disabled(self):
        from recipes_mcp import config

        client = config.CLIENTS["claude"]
        client.client_id = ""
        self.addCleanup(setattr, client, "client_id", fakes.CLAUDE_CLIENT_ID)
        _, challenge = pkce_pair()
        response = request("GET", "/authorize", query=authorize_query(challenge, client_id=""))
        self.assertEqual(response["statusCode"], 400)


if __name__ == "__main__":
    unittest.main()
