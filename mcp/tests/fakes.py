"""In-memory stand-ins for the AWS clients, plus helpers to drive lambda_handler.

Import this before anything under recipes_mcp/: it sets the env vars config.py reads at import time.
"""

import base64
import hashlib
import io
import json
import os
import sys
from urllib.parse import parse_qs, urlencode, urlsplit

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ["BASE_URL"] = "https://api.example.com"
os.environ["DYNAMODB_TABLE_NAME"] = "test-table"
os.environ["SMS_SQS_QUEUE_URL"] = "https://sqs.us-east-1.amazonaws.com/123456789012/sms"
os.environ["ADMIN_PHONES"] = "5555550100"
os.environ["BUCKET_NAME"] = "test-bucket"
os.environ["SITE_URL"] = "https://recipes.example.com"
os.environ["CHATGPT_CLIENT_ID"] = "test-client"
os.environ["CLAUDE_CLIENT_ID"] = "claude-client"
for name in ("CHATGPT_REDIRECT_URIS", "CLAUDE_REDIRECT_URIS"):
    os.environ.pop(name, None)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lambda"))

from botocore.exceptions import ClientError  # noqa: E402

CLIENT_ID = "test-client"
CLIENT_SECRET = "test-secret"
PHONE = "5555550100"
REDIRECT_URI = "https://chatgpt.com/connector_platform_oauth_redirect"
CLAUDE_CLIENT_ID = "claude-client"
CLAUDE_CLIENT_SECRET = "claude-secret"
CLAUDE_REDIRECT_URI = "https://claude.ai/api/mcp/auth_callback"
RESOURCE = "https://api.example.com/mcp"
START_TIME = 1796873600  # 2026-12-10T03:33:20Z


class FakeDynamo:
    def __init__(self):
        self.items = {}

    @staticmethod
    def _key(key):
        return key["key1"]["S"], key["key2"]["S"]

    def put_item(self, TableName, Item):
        self.items[self._key(Item)] = Item

    def get_item(self, TableName, Key, ConsistentRead=False):
        item = self.items.get(self._key(Key))
        return {"Item": item} if item else {}

    def delete_item(self, TableName, Key, ReturnValues="NONE"):
        item = self.items.pop(self._key(Key), None)
        return {"Attributes": item} if item and ReturnValues == "ALL_OLD" else {}

    def records(self, key1):
        return [k2 for (k1, k2) in self.items if k1 == key1]


class FakeSqs:
    def __init__(self):
        self.sent = []

    def send_message(self, QueueUrl, MessageBody):
        self.sent.append({"QueueUrl": QueueUrl, "body": json.loads(MessageBody)})


class FakeS3:
    PAGE_SIZE = 2  # small, so the tests cover pagination

    def __init__(self):
        self.objects = {}
        self.puts = []
        self.fail_put_prefix = None
        self.before_put = None  # called with each key, to simulate someone else writing first

    def etag(self, key):
        return f'"{hashlib.md5(self.objects[key]).hexdigest()}"'

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def put_object(self, Bucket, Key, Body, ContentType=None, IfNoneMatch=None, IfMatch=None):
        if self.before_put:
            self.before_put(Key)
        if self.fail_put_prefix and Key.startswith(self.fail_put_prefix):
            raise ClientError({"Error": {"Code": "InternalError", "Message": "boom"}}, "PutObject")
        if IfNoneMatch == "*" and Key in self.objects:
            raise ClientError({"Error": {"Code": "PreconditionFailed", "Message": "exists"}}, "PutObject")
        if IfMatch is not None and IfMatch != self.etag(Key):
            raise ClientError({"Error": {"Code": "PreconditionFailed", "Message": "changed"}}, "PutObject")
        self.objects[Key] = Body.encode() if isinstance(Body, str) else Body
        self.puts.append(Key)

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key]), "ETag": self.etag(Key)}

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken="0"):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        start = int(ContinuationToken)
        end = start + self.PAGE_SIZE
        page = {"Contents": [{"Key": k, "ETag": self.etag(k)} for k in keys[start:end]], "IsTruncated": end < len(keys)}
        if not keys:
            del page["Contents"]  # as real S3 does
        if page["IsTruncated"]:
            page["NextContinuationToken"] = str(end)
        return page


class Clock:
    def __init__(self, start):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class Fakes:
    def __init__(self):
        from recipes_mcp import clock, config

        self.dynamo = FakeDynamo()
        self.sqs = FakeSqs()
        self.s3 = FakeS3()
        self.clock = Clock(START_TIME)
        config.dynamo = self.dynamo
        config.sqs = self.sqs
        config.s3 = self.s3
        config._client_secret_cache = {"chatgpt": CLIENT_SECRET, "claude": CLAUDE_CLIENT_SECRET}
        clock.now = self.clock


def install():
    return Fakes()


# --- driving the handler -----------------------------------------------------------------


def request(method, path, query=None, body=None, headers=None, form=False):
    headers = {k.lower(): v for k, v in (headers or {}).items()}
    if body is not None and not isinstance(body, str):
        if form:
            headers.setdefault("content-type", "application/x-www-form-urlencoded")
            body = urlencode(body)
        else:
            headers.setdefault("content-type", "application/json")
            body = json.dumps(body)
    event = {
        "version": "2.0",
        "rawPath": path,
        "headers": headers,
        "queryStringParameters": query,
        "body": body,
        "isBase64Encoded": False,
        "requestContext": {"http": {"method": method, "path": path, "sourceIp": "203.0.113.5"}},
    }
    from lambda_function import lambda_handler

    return lambda_handler(event, None)


def json_body(response):
    return json.loads(response["body"]) if response["body"] else None


def pkce_pair(verifier="v" * 43):
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def authorize_query(challenge, **overrides):
    query = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "xyz",
        "scope": "recipes:write offline_access",
        "resource": RESOURCE,
    }
    query.update(overrides)
    return {k: v for k, v in query.items() if v is not None}


def request_id_from(html):
    marker = "name='request_id' value='"
    start = html.index(marker) + len(marker)
    return html[start : html.index("'", start)]


def redirect_params(response):
    assert response["statusCode"] == 302, response
    location = response["headers"]["Location"]
    return location, {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}


def get_auth_code(fakes, verifier="v" * 43):
    """Runs the authorize pages against the fakes; returns the authorization code."""
    _, challenge = pkce_pair(verifier)
    page = request("GET", "/authorize", query=authorize_query(challenge))
    request_id = request_id_from(page["body"])
    request("POST", "/authorize/otp", body={"request_id": request_id, "phone": PHONE}, form=True)
    code = fakes.sqs.sent[-1]["body"]["message"].split()[0]
    response = request("POST", "/authorize/verify", body={"request_id": request_id, "code": code}, form=True)
    _, params = redirect_params(response)
    return params["code"]


def token_request(body, basic=True):
    if basic:
        creds = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        return request("POST", "/token", body=body, headers={"Authorization": f"Basic {creds}"}, form=True)
    return request("POST", "/token", body={**body, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}, form=True)


def get_tokens(fakes):
    verifier, _ = pkce_pair()
    code = get_auth_code(fakes, verifier)
    response = token_request(
        {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI, "code_verifier": verifier}
    )
    assert response["statusCode"] == 200, response
    return json_body(response)


def mcp(message, access_token=None):
    headers = {"Authorization": f"Bearer {access_token}"} if access_token else {}
    return request("POST", "/mcp", body=message, headers=headers)
