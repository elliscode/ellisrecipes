"""Environment-based configuration and shared AWS clients.

Other modules reach the clients through this module (config.dynamo, config.s3, ...)
rather than importing them by name, so the tests can swap in fakes.
"""

import os
from dataclasses import dataclass

import boto3

# Public base URL, e.g. https://recipes.mcp.elliscode.com
# It is the OAuth issuer, and BASE_URL + "/mcp" is the MCP resource URL.
BASE_URL = os.environ.get("BASE_URL", "").rstrip("/")
TABLE_NAME = os.environ.get("DYNAMODB_TABLE_NAME", "ellisrecipes-mcp")

# The website's bucket and public address.
BUCKET_NAME = os.environ.get("BUCKET_NAME", "daniel-townsend-ellisrecipes")
SITE_URL = os.environ.get("SITE_URL", "https://recipes.elliscode.com").rstrip("/")

# The existing, shared SMS queue that the aws-lambda-twilio consumer reads. Used for login codes.
SMS_SQS_QUEUE_URL = os.environ.get("SMS_SQS_QUEUE_URL", "")


def _split(value):
    return [v.strip() for v in value.split(",") if v.strip()]


# 10-digit US numbers allowed to authorize, comma-separated. Never sent to ChatGPT or Claude.
ADMIN_PHONES = _split(os.environ.get("ADMIN_PHONES", ""))


@dataclass
class Client:
    """An OAuth client. An empty client_id disables it."""

    key: str
    name: str
    client_id: str
    secret_param: str  # name of the SSM SecureString that holds the client secret
    redirect_uris: list


CLIENTS = {
    "chatgpt": Client(
        key="chatgpt",
        name="ChatGPT",
        client_id=os.environ.get("CHATGPT_CLIENT_ID", ""),
        secret_param=os.environ.get("CHATGPT_CLIENT_SECRET_PARAM", "/ellisrecipes-mcp/chatgpt-client-secret"),
        redirect_uris=_split(
            os.environ.get("CHATGPT_REDIRECT_URIS", "https://chatgpt.com/connector_platform_oauth_redirect")
        ),
    ),
    "claude": Client(
        key="claude",
        name="Claude",
        client_id=os.environ.get("CLAUDE_CLIENT_ID", ""),
        secret_param=os.environ.get("CLAUDE_CLIENT_SECRET_PARAM", "/ellisrecipes-mcp/claude-client-secret"),
        redirect_uris=_split(
            os.environ.get(
                "CLAUDE_REDIRECT_URIS",
                "https://claude.ai/api/mcp/auth_callback,https://claude.com/api/mcp/auth_callback",
            )
        ),
    ),
}

dynamo = boto3.client("dynamodb")
s3 = boto3.client("s3")
sqs = boto3.client("sqs")
ssm = boto3.client("ssm")

_client_secret_cache = {}


def mcp_resource():
    return f"{BASE_URL}/mcp"


def get_client_secret(client):
    """The client's secret from SSM, fetched once per execution environment."""
    if client.key not in _client_secret_cache:
        response = ssm.get_parameter(Name=client.secret_param, WithDecryption=True)
        _client_secret_cache[client.key] = response["Parameter"]["Value"]
    return _client_secret_cache[client.key]
