"""Своя аватарка аккаунта личного кабинета.

Хранится отдельной таблицей (миграция v181): BLOB не смешивается с
site_accounts, а Telegram-фото остаётся запасным вариантом, если пользователь
свою аватарку удалил.
"""
from typing import Optional, Tuple

from .connection import get_db

__all__ = ["get_custom_avatar", "set_custom_avatar", "delete_custom_avatar"]


def get_custom_avatar(account_id: int) -> Optional[Tuple[bytes, str]]:
    """(bytes, mime) или None — аватарка, поставленная самим пользователем."""
    if not account_id:
        return None
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT image, mime FROM account_avatars WHERE account_id = ?", (account_id,)
            ).fetchone()
    except Exception:
        return None  # до миграции таблицы вход и VPN должны работать
    if not row:
        return None
    image = row["image"] if isinstance(row, dict) or hasattr(row, "keys") else row[0]
    mime = row["mime"] if isinstance(row, dict) or hasattr(row, "keys") else row[1]
    return (bytes(image), mime or "image/jpeg")


def set_custom_avatar(account_id: int, image: bytes, mime: str = "image/jpeg") -> bool:
    if not account_id or not image:
        return False
    with get_db() as conn:
        conn.execute(
            "INSERT INTO account_avatars(account_id, image, mime, updated_at) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(account_id) DO UPDATE SET "
            "image=excluded.image, mime=excluded.mime, updated_at=CURRENT_TIMESTAMP",
            (account_id, sqlite3_binary(image), mime),
        )
    return True


def delete_custom_avatar(account_id: int) -> bool:
    with get_db() as conn:
        cur = conn.execute("DELETE FROM account_avatars WHERE account_id = ?", (account_id,))
    return cur.rowcount > 0


def sqlite3_binary(image: bytes):
    """sqlite3.Binary как отдельная функция — чтобы не импортировать sqlite3
    в каждый modular-тест, который вызывает только чтение."""
    import sqlite3

    return sqlite3.Binary(image)
