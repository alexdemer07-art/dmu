"""Секреты пользователя: пароль веба (scrypt) и пароль Subsonic (AES-GCM).

Почему два секрета, а не один:

* `password_hash` — scrypt, необратимо. Этого достаточно, чтобы пустить человека
  в веб: пароль пришёл, хеш сошёлся.
* `subsonic_password_enc` — AES-GCM, обратимо. Subsonic-клиент присылает
  `t = md5(пароль + соль)` и сам пароль не отправляет никогда. Проверить такой
  токен можно только зная пароль целиком, поэтому его приходится хранить
  зашифрованным. Хеш здесь бесполезен.

Ключ живёт в `DMU_SECRET_KEY` (32 байта, hex или base64), а не в базе: база
уезжает в бэкапы и валяется рядом с кодом, ключ — только в окружении сервиса.
Смена ключа = `key_version` в строке пользователя, чтобы старые записи можно
было отличить от новых.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import secrets
import threading

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# scrypt: n=2^14 держит ~16 МБ памяти и ~50–100 мс на 1 vCPU. Дешевле — уже
# перебор на видеокарте, дороже — сервис начнёт думать над каждым логином.
SCRYPT_N = 1 << 14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAXMEM = 64 * 1024 * 1024
SCRYPT_DKLEN = 32
# Потолок для параметров, прочитанных из базы: битая строка не должна съесть память VPS.
SCRYPT_MAX_N = 1 << 18
SCRYPT_MAX_R = 32
SALT_BYTES = 16

# scrypt — это ~16 МБ на один вызов. Сервис живёт под MemoryMax=200M (deploy/
# dmu-core.service): десяток одновременных логинов выедает память и получает
# OOM-kill вместо кода 40. Поэтому дорогой вызов идёт через семафор — очередь
# ожидания дешевле, чем упавший процесс. Потолок 3: ~48 МБ поверх 37 МБ сервиса.
SCRYPT_CONCURRENCY = 3
_SCRYPT_SLOTS = threading.BoundedSemaphore(SCRYPT_CONCURRENCY)

KEY_BYTES = 32
KEY_VERSION = 1
NONCE_BYTES = 12
ENC_FORMAT = "aesgcm"

# Понятная ошибка вместо «invalid key» в кишках cryptography.
KEY_HELP = (
    'Сгенерируй ключ: python -c "import secrets;print(secrets.token_hex(32))" '
    "и положи его в DMU_SECRET_KEY в окружении сервиса."
)


class SecretKeyError(RuntimeError):
    """Ключ шифрования отсутствует, испорчен или не подходит."""


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    """Единственная точка входа в scrypt: память ограничена семафором.

    Вызов блокирующий и держит слот на всё время работы. FastAPI выполняет
    синхронные роуты в пуле потоков, поэтому потолок работает как надо.
    """
    with _SCRYPT_SLOTS:
        return hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=SCRYPT_MAXMEM,
            dklen=dklen,
        )


def hash_password(password: str) -> str:
    """scrypt-хеш для проверки входа в веб. Формат: scrypt$n$r$p$salt$hash."""
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_DKLEN)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str | None) -> bool:
    """Сверяет пароль с хешем. Битая или чужая строка — просто «не подошёл»."""
    if not encoded:
        return False
    try:
        scheme, n_raw, r_raw, p_raw, salt_hex, digest_hex = encoded.split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n_raw), int(r_raw), int(p_raw)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, TypeError):
        return False

    # Параметры приходят из базы: не даём им превратиться в бомбу по памяти.
    if not 1 < n <= SCRYPT_MAX_N or not 1 <= r <= SCRYPT_MAX_R or not 1 <= p <= 16:
        return False
    if not expected or len(salt) < 8:
        return False

    try:
        digest = _scrypt(password, salt, n, r, p, len(expected))
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(digest, expected)


def load_key(raw: str | bytes | None) -> bytes:
    """32 байта из hex или base64. Иначе — внятная ошибка, а не молчание."""
    if isinstance(raw, bytes):
        if len(raw) != KEY_BYTES:
            raise SecretKeyError(f"DMU_SECRET_KEY должен быть {KEY_BYTES} байта. {KEY_HELP}")
        return raw

    text = (raw or "").strip()
    if not text:
        raise SecretKeyError(f"DMU_SECRET_KEY не задан. {KEY_HELP}")

    data: bytes | None = None
    if len(text) == KEY_BYTES * 2:
        try:
            data = bytes.fromhex(text)
        except ValueError:
            data = None

    if data is None:
        padded = text + "=" * (-len(text) % 4)
        for decoder in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                candidate = decoder(padded)
            except (binascii.Error, ValueError):
                continue
            if len(candidate) == KEY_BYTES:
                data = candidate
                break

    if data is None or len(data) != KEY_BYTES:
        raise SecretKeyError(
            f"DMU_SECRET_KEY должен быть {KEY_BYTES} байта в hex (64 символа) или base64. {KEY_HELP}"
        )
    return data


def _aad(key_version: int) -> bytes:
    """Метка версии ключа внутри шифротекста: другая версия — другой контекст."""
    return f"dmu-subsonic-password:{key_version}".encode("ascii")


def encrypt_secret(key: bytes, plaintext: str, key_version: int = KEY_VERSION) -> str:
    """Шифрует пароль Subsonic. Формат: aesgcm:v1:<base64(nonce + ciphertext)>."""
    nonce = os.urandom(NONCE_BYTES)
    sealed = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), _aad(key_version))
    payload = base64.b64encode(nonce + sealed).decode("ascii")
    return f"{ENC_FORMAT}:{key_version}:{payload}"


def decrypt_secret(key: bytes, blob: str, key_version: int | None = None) -> str:
    """Расшифровывает пароль Subsonic.

    `key_version` из строки пользователя сверяется с меткой в самом блобе:
    после ротации ключа старая запись честно скажет «ключ не тот», а не выдаст мусор.
    """
    try:
        fmt, version_raw, payload = blob.split(":", 2)
        version = int(version_raw)
        raw = base64.b64decode(payload)
    except (ValueError, binascii.Error):
        raise SecretKeyError("subsonic_password_enc испорчен: не разобрать формат") from None

    if fmt != ENC_FORMAT or len(raw) <= NONCE_BYTES:
        raise SecretKeyError("subsonic_password_enc испорчен: неизвестный формат")
    if key_version is not None and version != key_version:
        raise SecretKeyError(
            f"пароль зашифрован ключом версии {version}, а у пользователя {key_version}"
        )

    try:
        return AESGCM(key).decrypt(raw[:NONCE_BYTES], raw[NONCE_BYTES:], _aad(version)).decode("utf-8")
    except InvalidTag:
        raise SecretKeyError("DMU_SECRET_KEY не подходит: расшифровать пароль не удалось") from None
    except UnicodeDecodeError:
        raise SecretKeyError("subsonic_password_enc испорчен: не UTF-8") from None


def subsonic_token(password: str, salt: str) -> str:
    """`t` из Subsonic-запроса: md5(пароль + соль) в hex."""
    return hashlib.md5((password + salt).encode("utf-8")).hexdigest()


__all__ = [
    "KEY_VERSION",
    "SCRYPT_CONCURRENCY",
    "SecretKeyError",
    "decrypt_secret",
    "encrypt_secret",
    "hash_password",
    "load_key",
    "subsonic_token",
    "verify_password",
]
