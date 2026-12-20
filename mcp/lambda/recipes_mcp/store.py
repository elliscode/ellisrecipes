"""DynamoDB access. One table, partition key key1, sort key key2, TTL attribute "expiration".

Record types (key1 / key2):
  otp           / phone           OTP hash, failures, last_failure
  authreq       / request id      pending /authorize request (10 min)
  authcode      / sha256(code)    one-time authorization code (2 min)
  grant         / grant id        an authorization for one client (ChatGPT or Claude); deleting it revokes every token issued under it
  access        / sha256(token)   access token (1 h)
  refresh       / sha256(token)   current refresh token
  refresh_used  / sha256(token)   tombstone of a rotated refresh token, for reuse detection

DynamoDB TTL deletes lazily, so reads here also treat expired records as missing.
"""

from decimal import Decimal

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

from . import clock, config

_serializer = TypeSerializer()
_deserializer = TypeDeserializer()


def _plain(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _to_dynamo(item):
    return {k: _serializer.serialize(v) for k, v in item.items()}


def _from_dynamo(item):
    return {k: _plain(_deserializer.deserialize(v)) for k, v in item.items()}


def _key(key1, key2):
    return {"key1": {"S": key1}, "key2": {"S": key2}}


def _live(item):
    if item is None:
        return None
    expiration = item.get("expiration")
    if expiration is not None and expiration <= clock.now():
        return None
    return item


def get_item(key1, key2):
    if not key2:
        return None
    response = config.dynamo.get_item(TableName=config.TABLE_NAME, Key=_key(key1, key2), ConsistentRead=True)
    item = response.get("Item")
    return _live(_from_dynamo(item)) if item else None


def put_item(item):
    config.dynamo.put_item(TableName=config.TABLE_NAME, Item=_to_dynamo(item))
    return item


def delete_item(key1, key2):
    config.dynamo.delete_item(TableName=config.TABLE_NAME, Key=_key(key1, key2))


def take_item(key1, key2):
    """Atomically delete a record and return it, so a one-time value can only be used once."""
    if not key2:
        return None
    response = config.dynamo.delete_item(TableName=config.TABLE_NAME, Key=_key(key1, key2), ReturnValues="ALL_OLD")
    item = response.get("Attributes")
    return _live(_from_dynamo(item)) if item else None
