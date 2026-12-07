"""Шифрование чувствительных полей в SQLite (encryption at rest).

Алгоритм: Fernet из библиотеки `cryptography` (AES-128-CBC + HMAC-SHA256,
случайный IV на каждое значение, проверка целостности).

Ключ задаётся в переменной окружения DATA_ENCRYPTION_KEY и НЕ хранится
в репозитории / на Volume рядом с базой. Для ротации можно указать
несколько ключей через запятую: шифрует первый, расшифровать можно любым.

Сгенерировать ключ:
    python crypto_utils.py
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

PREFIX = "enc1:"

logger = logging.getLogger("crypto")

_fernet: MultiFernet | None = None
_index_key: bytes | None = None


def init_crypto_from_env() -> None:
    """Читает DATA_ENCRYPTION_KEY. Без ключа бот не запускается (fail closed)."""
    global _fernet, _index_key

    raw = os.getenv("DATA_ENCRYPTION_KEY", "").strip()
    if not raw:
        raise RuntimeError(
            "DATA_ENCRYPTION_KEY не задан. Сгенерируй ключ командой "
            "`python crypto_utils.py` и добавь его в .env / переменные "
            "окружения хостинга. Ключ нужно сохранить отдельно: без него "
            "зашифрованные данные не восстановить."
        )

    keys = [k.strip() for k in raw.split(",") if k.strip()]
    try:
        fernets = [Fernet(k.encode()) for k in keys]
    except Exception as exc:
        raise RuntimeError(
            "DATA_ENCRYPTION_KEY имеет неверный формат: нужен ключ Fernet "
            "(44 символа base64)."
        ) from exc

    _fernet = MultiFernet(fernets)
    # Отдельный ключ для «слепого индекса» (поиск дублей без расшифровки).
    # Выводится из основного ключа, но с другим назначением.
    _index_key = hashlib.sha256(b"index-v1:" + keys[0].encode()).digest()


def _require() -> MultiFernet:
    if _fernet is None:
        raise RuntimeError("crypto не инициализирован: вызови init_crypto_from_env()")
    return _fernet


def is_encrypted(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt_text(value):
    """Шифрует строку. None и уже зашифрованные значения не трогает."""
    if value is None or is_encrypted(value):
        return value
    token = _require().encrypt(str(value).encode("utf-8")).decode("ascii")
    return PREFIX + token


def decrypt_text(value):
    """Расшифровывает строку. Старые (незашифрованные) значения возвращает как есть."""
    if value is None or not is_encrypted(value):
        return value
    try:
        return _require().decrypt(value[len(PREFIX):].encode("ascii")).decode("utf-8")
    except InvalidToken:
        logger.error("Не удалось расшифровать значение: неверный ключ или повреждённые данные")
        return ""


def blind_index(*parts: str) -> str:
    """HMAC-хэш для проверки уникальности без хранения открытого текста."""
    if _index_key is None:
        _require()
    data = "\x00".join(parts).encode("utf-8")
    return hmac.new(_index_key, data, hashlib.sha256).hexdigest()


if __name__ == "__main__":
    print("Твой DATA_ENCRYPTION_KEY (сохрани в менеджере паролей и в .env):")
    print(Fernet.generate_key().decode())
