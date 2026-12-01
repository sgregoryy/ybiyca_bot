"""Шифрование логинов/паролей услуг в базе (Fernet).

Ключ берётся из ACCESS_SECRET_KEY (.env). Если не задан — выводится из BOT_TOKEN.
Сгенерировать свой ключ:  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""
import base64
import hashlib
import logging
import os
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from src.config import config

logger = logging.getLogger(__name__)


def _fernet() -> Fernet:
    key = os.getenv("ACCESS_SECRET_KEY")
    if key:
        return Fernet(key.encode())
    derived = base64.urlsafe_b64encode(hashlib.sha256(("access:" + config.telegram.token).encode()).digest())
    return Fernet(derived)


def encrypt(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        logger.error("Не удалось расшифровать значение: ACCESS_SECRET_KEY (или BOT_TOKEN, из которого он выводится) изменился")
        return ""
