"""Revoke ChatGPT's or Claude's access, or both, by deleting their grant records.

Their access and refresh tokens stop working immediately, and they'll ask to authorize again.
Uses your local AWS credentials. Run it yourself from the repo root:

    uv run --no-project --python 3.14 --with boto3 python mcp/scripts/revoke.py chatgpt|claude|all
"""

import sys

import boto3

TABLE = "ellisrecipes-mcp"

if len(sys.argv) != 2 or sys.argv[1] not in ("chatgpt", "claude", "all"):
    sys.exit("usage: revoke.py chatgpt|claude|all")
who = sys.argv[1]

dynamo = boto3.client("dynamodb", region_name="us-east-1")
pages = dynamo.get_paginator("query").paginate(
    TableName=TABLE,
    KeyConditionExpression="key1 = :k1",
    ExpressionAttributeValues={":k1": {"S": "grant"}},
)
count = 0
for page in pages:
    for item in page["Items"]:
        if who in ("all", item["client"]["S"]):
            dynamo.delete_item(TableName=TABLE, Key={"key1": item["key1"], "key2": item["key2"]})
            count += 1
print(f"Revoked {count} grant(s) for {who}.")
