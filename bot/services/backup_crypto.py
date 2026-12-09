"""Шифрование архива бэкапа (AES-256-GCM + PBKDF2).

Архив содержит БД бота (пароли панелей, OAuth/платёжные секреты, приватный
ключ лицензий) и БД панелей. Поэтому в Telegram он уходит только в
зашифрованном виде. Пароль задаётся в secrets.env:

    BACKUP_ARCHIVE_PASSPHRASE=<длинная случайная строка>

Если пароль не задан, send_backup_archive() не отправляет сырой архив.
"""
from __future__ import annotations

import hashlib
import os
import struct
MAGIC = b"ECLBK1"
SALT_LEN = 16
NONCE_LEN = 12
ITERATIONS = 390_000
AAD = b"ECLIPSE_BACKUP_V1"


def _derive(passphrase: str, salt: bytes, iterations: int) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    if not passphrase:
        raise ValueError("Пустой пароль шифрования бэкапа")
    return PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=int(iterations),
    ).derive(passphrase.encode("utf-8"))


def encrypt_bytes(data: bytes, passphrase: str) -> bytes:
    """Возвращает бинарный контейнер ECLBK1: magic|iterations|salt|nonce|ciphertext."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not passphrase:
        raise ValueError("BACKUP_ARCHIVE_PASSPHRASE не задан")
    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    key = _derive(passphrase, salt, ITERATIONS)
    ciphertext = AESGCM(key).encrypt(nonce, data, AAD)
    return MAGIC + struct.pack(">I", ITERATIONS) + salt + nonce + ciphertext


def decrypt_bytes(blob: bytes, passphrase: str) -> bytes:
    """Расшифровывает контейнер ECLBK1. Бросает ValueError при неверном пароле/повреждении."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not blob or not blob.startswith(MAGIC):
        raise ValueError("Это не зашифрованный бэкап ECLIPSE (нет magic ECLBK1)")
    offset = len(MAGIC)
    if len(blob) < offset + 4 + SALT_LEN + NONCE_LEN + 16:
        raise ValueError("Файл бэкапа слишком короткий или повреждён")
    (iterations,) = struct.unpack(">I", blob[offset:offset + 4])
    offset += 4
    if iterations < 100_000 or iterations > 5_000_000:
        raise ValueError("Некорректное число итераций PBKDF2")
    salt = blob[offset:offset + SALT_LEN]
    offset += SALT_LEN
    nonce = blob[offset:offset + NONCE_LEN]
    offset += NONCE_LEN
    key = _derive(passphrase, salt, iterations)
    try:
        return AESGCM(key).decrypt(nonce, blob[offset:], AAD)
    except Exception as exc:  # cryptography raises InvalidTag
        raise ValueError("Неверный пароль или повреждённый бэкап") from exc


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


__all__ = ["encrypt_bytes", "decrypt_bytes", "sha256_hex", "MAGIC"]
