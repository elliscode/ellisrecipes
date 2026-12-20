"""Structured logging: one JSON object per line, so CloudWatch Logs Insights can query fields.

Never log tokens, codes, secrets or full phone numbers. Use mask_phone for phones.
"""

import json

_context = {}


def set_context(**fields):
    _context.clear()
    _context.update({k: v for k, v in fields.items() if v is not None})


def log(event, level="INFO", **fields):
    record = {"level": level, "event": event, **_context, **fields}
    print(json.dumps(record, default=str, separators=(",", ":")))


def mask_phone(phone):
    if not phone:
        return None
    return "***" + str(phone)[-4:]
