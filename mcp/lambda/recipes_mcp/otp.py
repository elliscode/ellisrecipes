"""Phone one-time codes, following the login in arduino-alarm-clock / foursure:
6 digits, valid 5 minutes, no resend while one is live, 30 s wait after a wrong code,
texted through the existing SMS queue. Codes are stored hashed, and 5 misses void the code.
"""

import hashlib
import hmac
import json
import re
import secrets

from . import clock, config, store
from .logger import log, mask_phone

OTP_SECONDS = 5 * 60
RETRY_WAIT_SECONDS = 30
MAX_FAILURES = 5
US_PHONE_RE = re.compile(r"^[2-9]\d{2}[2-9]\d{6}$")


def normalize_phone(raw):
    """A 10-digit US number from user input like "(555) 555-0100" or "+1 555..."; else None."""
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if US_PHONE_RE.match(digits) else None


def is_allowed(phone):
    return phone in config.ADMIN_PHONES


def _hash(code):
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def request_otp(phone, client_name):
    """Texts a new code unless one is still live. Returns True when a code was sent."""
    if store.get_item("otp", phone) is not None:
        return False
    code = f"{secrets.randbelow(10**6):06d}"
    store.put_item(
        {
            "key1": "otp",
            "key2": phone,
            "otp_hash": _hash(code),
            "failures": 0,
            "last_failure": 0,
            "expiration": clock.now() + OTP_SECONDS,
        }
    )
    message = f"{code} is your code to let {client_name} add recipes to Ellis Recipes. It expires in 5 minutes."
    config.sqs.send_message(
        QueueUrl=config.SMS_SQS_QUEUE_URL, MessageBody=json.dumps({"phone": "+1" + phone, "message": message})
    )
    log("OTP_SENT", phone=mask_phone(phone))
    return True


def verify_otp(phone, submitted):
    """None when the code is right (and it is used up); otherwise a message for the user."""
    record = store.get_item("otp", phone)
    if record is None:
        return "That code has expired. Start connecting again to get a new one."
    wait = record["last_failure"] + RETRY_WAIT_SECONDS - clock.now()
    if wait > 0:
        return f"Please wait {wait} seconds before trying again."
    submitted = re.sub(r"\s", "", str(submitted or ""))
    if not hmac.compare_digest(_hash(submitted), record["otp_hash"]):
        record["failures"] += 1
        record["last_failure"] = clock.now()
        log("OTP_FAILED", level="WARNING", phone=mask_phone(phone), failures=record["failures"])
        if record["failures"] >= MAX_FAILURES:
            store.delete_item("otp", phone)
            return "Too many incorrect codes. Start connecting again to get a new one."
        store.put_item(record)
        return "Incorrect code, please try again."
    store.delete_item("otp", phone)
    return None
