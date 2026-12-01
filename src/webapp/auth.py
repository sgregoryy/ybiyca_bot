"""Проверка подписи Telegram initData (https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app)."""
import hashlib
import hmac
import json
import time
from typing import Optional
from urllib.parse import parse_qsl

MAX_AGE_SECONDS = 60 * 60  # shorter session lifetime; client must reopen Mini App after 1 hour
FUTURE_SKEW_SECONDS = 60  # accept small clock skew, not future-dated sessions
MAX_INIT_DATA_LENGTH = 8192


def validate_init_data(init_data: str, bot_token: str) -> Optional[dict]:
    """Возвращает данные пользователя (dict) или None, если подпись неверна/устарела."""
    if not init_data or not bot_token or len(init_data) > MAX_INIT_DATA_LENGTH:
        return None
    try:
        raw_pairs = parse_qsl(init_data, keep_blank_values=True)
        # Duplicate keys are ambiguous and can cause different signature interpretations.
        if len({key for key, _ in raw_pairs}) != len(raw_pairs):
            return None
        pairs = dict(raw_pairs)
        received_hash = pairs.pop("hash", None)
        if not received_hash:
            return None

        check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        calc_hash = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc_hash, received_hash):
            return None

        auth_date = int(pairs.get("auth_date", "0"))
        age = time.time() - auth_date
        if auth_date <= 0 or age > MAX_AGE_SECONDS or age < -FUTURE_SKEW_SECONDS:
            return None

        user = json.loads(pairs.get("user", "{}"))
        return user if isinstance(user, dict) and type(user.get("id")) is int and user["id"] > 0 else None
    except Exception:
        return None
