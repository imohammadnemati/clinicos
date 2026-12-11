import hashlib
import hmac
import json
from urllib.parse import urlencode

import pytest

from staff_api import AuthenticationError, validate_telegram_init_data

BOT_TOKEN = "123456:test-token"


def signed_init_data(user_id=42, auth_date=1800000000, token=BOT_TOKEN):
    values = {
        "auth_date": str(auth_date),
        "query_id": "AAE-test",
        "user": json.dumps({"id": user_id, "first_name": "Clinic"}, separators=(",", ":")),
    }
    check = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    secret = hmac.new(token.encode(), b"WebAppData", hashlib.sha256).digest()
    values["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(values)


def test_valid_telegram_init_data_returns_verified_identity():
    result = validate_telegram_init_data(signed_init_data(), BOT_TOKEN, now=1800000010)
    assert result["user_id"] == 42
    assert result["user"]["first_name"] == "Clinic"


@pytest.mark.parametrize("mutate", [
    lambda value: value.replace("first_name", "last_name"),
    lambda value: value.replace("AAE-test", "AAE-forged"),
])
def test_tampered_init_data_is_rejected(mutate):
    with pytest.raises(AuthenticationError):
        validate_telegram_init_data(mutate(signed_init_data()), BOT_TOKEN, now=1800000010)


def test_expired_or_future_init_data_is_rejected():
    with pytest.raises(AuthenticationError):
        validate_telegram_init_data(signed_init_data(), BOT_TOKEN, now=1800003601)
    with pytest.raises(AuthenticationError):
        validate_telegram_init_data(signed_init_data(auth_date=1800000100), BOT_TOKEN, now=1800000000)


def test_missing_token_and_duplicate_fields_are_rejected():
    with pytest.raises(AuthenticationError):
        validate_telegram_init_data(signed_init_data(), "")
    with pytest.raises(AuthenticationError):
        validate_telegram_init_data(signed_init_data() + "&auth_date=1800000000", BOT_TOKEN, now=1800000010)
