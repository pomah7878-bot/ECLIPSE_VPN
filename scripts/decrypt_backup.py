#!/usr/bin/env python3
"""Расшифровка backup_YYYY-MM-DD.zip.enc, отправленного ботом.

Использование:
    python scripts/decrypt_backup.py backup_2026-01-01.zip.enc
    BACKUP_ARCHIVE_PASSPHRASE='...' python scripts/decrypt_backup.py file.enc out.zip

Пароль — значение BACKUP_ARCHIVE_PASSPHRASE из secrets.env.
"""
from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.services.backup_crypto import decrypt_bytes, sha256_hex  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    src = Path(sys.argv[1])
    if not src.is_file():
        print(f"Файл не найден: {src}")
        return 2
    dst = Path(sys.argv[2]) if len(sys.argv) > 2 else src.with_suffix("")
    passphrase = (os.environ.get("BACKUP_ARCHIVE_PASSPHRASE") or "").strip()
    if not passphrase:
        passphrase = getpass.getpass("BACKUP_ARCHIVE_PASSPHRASE: ").strip()
    if not passphrase:
        print("Пустой пароль")
        return 2
    blob = src.read_bytes()
    try:
        data = decrypt_bytes(blob, passphrase)
    except ValueError as exc:
        print(f"Ошибка: {exc}")
        return 1
    dst.write_bytes(data)
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass
    print(f"OK: {dst} ({len(data)} байт), sha256={sha256_hex(data)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
