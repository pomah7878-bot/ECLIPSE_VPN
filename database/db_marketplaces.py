"""Хранилище раздела «Маркетплейсы»: товары, привязки, подключения,
профили этикеток, исходные документы и задания.

Схема создаётся миграцией 180 и идемпотентна — повторный вызов
create_marketplace_tables ничего не меняет.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

from .connection import get_db

logger = logging.getLogger(__name__)

__all__ = [
    "create_marketplace_tables",
    "create_product",
    "update_product",
    "get_product",
    "list_products",
    "archive_product",
    "link_product",
    "list_links",
    "get_connections",
    "save_connection",
]


def create_marketplace_tables(conn: sqlite3.Connection) -> None:
    """Создаёт таблицы раздела, если их ещё нет."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS marketplace_products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            manufacturer TEXT NOT NULL DEFAULT '',
            produced_at TEXT NOT NULL DEFAULT '',
            brand TEXT NOT NULL DEFAULT '',
            sku TEXT NOT NULL DEFAULT '',
            gtin TEXT NOT NULL DEFAULT '',
            barcode TEXT NOT NULL DEFAULT '',
            size TEXT NOT NULL DEFAULT '',
            color TEXT NOT NULL DEFAULT '',
            composition TEXT NOT NULL DEFAULT '',
            batch TEXT NOT NULL DEFAULT '',
            expires_at TEXT NOT NULL DEFAULT '',
            extra TEXT NOT NULL DEFAULT '{}',
            archived INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_marketplace_products_name "
        "ON marketplace_products(name)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_marketplace_products_archived "
        "ON marketplace_products(archived)"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS marketplace_product_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            marketplace TEXT NOT NULL,
            external_id TEXT NOT NULL,
            external_sku TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (product_id) REFERENCES marketplace_products(id) ON DELETE CASCADE,
            UNIQUE (marketplace, external_id)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_marketplace_links_product "
        "ON marketplace_product_links(product_id)"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS marketplace_connections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            marketplace TEXT NOT NULL UNIQUE,
            scheme TEXT NOT NULL DEFAULT 'fbs',
            status TEXT NOT NULL DEFAULT 'disconnected',
            secret_encrypted TEXT NOT NULL DEFAULT '',
            last_checked_at TEXT,
            last_error TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS marketplace_label_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            marketplace TEXT NOT NULL,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            width_mm REAL NOT NULL,
            height_mm REAL NOT NULL,
            orientation TEXT NOT NULL DEFAULT 'portrait',
            source_url TEXT NOT NULL DEFAULT '',
            verified_at TEXT,
            requires_check INTEGER NOT NULL DEFAULT 1,
            required_fields TEXT NOT NULL DEFAULT '[]',
            layout TEXT NOT NULL DEFAULT '{}',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (marketplace, kind, name, version)
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS marketplace_documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            marketplace TEXT NOT NULL,
            kind TEXT NOT NULL,
            filename TEXT NOT NULL,
            mime TEXT NOT NULL,
            size INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'upload',
            external_id TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_marketplace_documents_kind "
        "ON marketplace_documents(marketplace, kind, created_at)"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS marketplace_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            payload TEXT NOT NULL DEFAULT '{}',
            result TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_marketplace_jobs_status "
        "ON marketplace_jobs(status, created_at)"
    )


# Поля товара, которые можно менять через update_product.
_PRODUCT_FIELDS = (
    "name", "manufacturer", "produced_at", "brand", "sku", "gtin", "barcode",
    "size", "color", "composition", "batch", "expires_at",
)


def _text(value: Any, field: str) -> str:
    """Приводит значение к строке и убирает внешние пробелы.

    Штрихкоды и GTIN остаются текстом: иначе ведущие нули потерялись бы
    при преобразовании в число.
    """
    if value is None:
        return ""
    return str(value).strip()


def _row_to_product(row: sqlite3.Row) -> dict:
    data = dict(row)
    try:
        data["extra"] = json.loads(data.get("extra") or "{}")
    except (TypeError, ValueError):
        data["extra"] = {}
    return data


def create_product(
    *,
    name: str,
    manufacturer: str = "",
    produced_at: str = "",
    brand: str = "",
    sku: str = "",
    gtin: str = "",
    barcode: str = "",
    size: str = "",
    color: str = "",
    composition: str = "",
    batch: str = "",
    expires_at: str = "",
    extra: dict | None = None,
) -> int:
    """Создаёт товар. Наименование изделия обязательно."""
    clean_name = _text(name, "name")
    if not clean_name:
        raise ValueError("Укажите наименование изделия.")

    with get_db() as conn:
        create_marketplace_tables(conn)
        cursor = conn.execute(
            """
            INSERT INTO marketplace_products
                (name, manufacturer, produced_at, brand, sku, gtin, barcode,
                 size, color, composition, batch, expires_at, extra)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_name,
                _text(manufacturer, "manufacturer"),
                _text(produced_at, "produced_at"),
                _text(brand, "brand"),
                _text(sku, "sku"),
                _text(gtin, "gtin"),
                _text(barcode, "barcode"),
                _text(size, "size"),
                _text(color, "color"),
                _text(composition, "composition"),
                _text(batch, "batch"),
                _text(expires_at, "expires_at"),
                json.dumps(extra or {}, ensure_ascii=False),
            ),
        )
        return int(cursor.lastrowid)


def update_product(product_id: int, **fields: Any) -> bool:
    """Меняет поля товара. Пустое наименование недопустимо."""
    updates: list[str] = []
    params: list[Any] = []
    for key, value in fields.items():
        if key == "extra":
            updates.append("extra = ?")
            params.append(json.dumps(value or {}, ensure_ascii=False))
            continue
        if key not in _PRODUCT_FIELDS:
            raise ValueError(f"Неизвестное поле товара: {key}")
        cleaned = _text(value, key)
        if key == "name" and not cleaned:
            raise ValueError("Укажите наименование изделия.")
        updates.append(f"{key} = ?")
        params.append(cleaned)

    if not updates:
        return False

    with get_db() as conn:
        create_marketplace_tables(conn)
        params.extend([int(product_id)])
        cursor = conn.execute(
            f"UPDATE marketplace_products SET {', '.join(updates)}, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            params,
        )
        return cursor.rowcount > 0


def get_product(product_id: int) -> dict | None:
    with get_db() as conn:
        create_marketplace_tables(conn)
        row = conn.execute(
            "SELECT * FROM marketplace_products WHERE id = ?", (int(product_id),)
        ).fetchone()
    return _row_to_product(row) if row else None


def list_products(
    *,
    query: str = "",
    marketplace: str = "",
    include_archived: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> list[dict]:
    """Ищет товары по названию, артикулу, GTIN и штрихкоду."""
    clauses: list[str] = []
    params: list[Any] = []
    if not include_archived:
        clauses.append("p.archived = 0")
    text = _text(query, "query")
    if text:
        pattern = f"%{text}%"
        clauses.append(
            "(p.name LIKE ? OR p.sku LIKE ? OR p.gtin LIKE ? OR p.barcode LIKE ?)"
        )
        params.extend([pattern] * 4)
    if marketplace:
        clauses.append(
            "EXISTS (SELECT 1 FROM marketplace_product_links l "
            "WHERE l.product_id = p.id AND l.marketplace = ?)"
        )
        params.append(_text(marketplace, "marketplace"))

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    safe_limit = max(1, min(int(limit), 500))
    safe_offset = max(0, int(offset))
    with get_db() as conn:
        create_marketplace_tables(conn)
        rows = conn.execute(
            f"SELECT p.* FROM marketplace_products p {where} "
            "ORDER BY p.id DESC LIMIT ? OFFSET ?",
            params + [safe_limit, safe_offset],
        ).fetchall()
    return [_row_to_product(row) for row in rows]


def archive_product(product_id: int) -> bool:
    with get_db() as conn:
        create_marketplace_tables(conn)
        cursor = conn.execute(
            "UPDATE marketplace_products SET archived = 1, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (int(product_id),),
        )
        return cursor.rowcount > 0


def link_product(
    product_id: int,
    marketplace: str,
    external_id: str,
    external_sku: str = "",
) -> int:
    """Привязывает товар к карточке площадки. Повтор не создаёт дубль."""
    market = _text(marketplace, "marketplace")
    external = _text(external_id, "external_id")
    if not market or not external:
        raise ValueError("Нужны площадка и идентификатор карточки.")

    with get_db() as conn:
        create_marketplace_tables(conn)
        existing = conn.execute(
            "SELECT id FROM marketplace_product_links "
            "WHERE marketplace = ? AND external_id = ?",
            (market, external),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE marketplace_product_links SET product_id = ?, external_sku = ? "
                "WHERE id = ?",
                (int(product_id), _text(external_sku, "external_sku"), existing["id"]),
            )
            return int(existing["id"])
        cursor = conn.execute(
            "INSERT INTO marketplace_product_links "
            "(product_id, marketplace, external_id, external_sku) VALUES (?, ?, ?, ?)",
            (int(product_id), market, external, _text(external_sku, "external_sku")),
        )
        return int(cursor.lastrowid)


def list_links(product_id: int) -> list[dict]:
    with get_db() as conn:
        create_marketplace_tables(conn)
        rows = conn.execute(
            "SELECT * FROM marketplace_product_links WHERE product_id = ? "
            "ORDER BY marketplace, id",
            (int(product_id),),
        ).fetchall()
    return [dict(row) for row in rows]


def get_connections() -> list[dict]:
    """Подключения площадок без секретов: ключ наружу не отдаётся."""
    with get_db() as conn:
        create_marketplace_tables(conn)
        rows = conn.execute(
            "SELECT id, marketplace, scheme, status, last_checked_at, last_error "
            "FROM marketplace_connections ORDER BY marketplace"
        ).fetchall()
    return [dict(row) for row in rows]


def save_connection(
    *,
    marketplace: str,
    scheme: str = "fbs",
    status: str = "disconnected",
    secret_encrypted: str = "",
    last_error: str = "",
    touch_checked: bool = False,
) -> None:
    """Сохраняет состояние подключения. Секрет уже зашифрован вызывающим."""
    with get_db() as conn:
        create_marketplace_tables(conn)
        conn.execute(
            """
            INSERT INTO marketplace_connections
                (marketplace, scheme, status, secret_encrypted, last_error,
                 last_checked_at, updated_at)
            VALUES (?, ?, ?, ?, ?, CASE WHEN ? THEN CURRENT_TIMESTAMP END,
                    CURRENT_TIMESTAMP)
            ON CONFLICT(marketplace) DO UPDATE SET
                scheme = excluded.scheme,
                status = excluded.status,
                secret_encrypted = CASE
                    WHEN excluded.secret_encrypted = '' THEN marketplace_connections.secret_encrypted
                    ELSE excluded.secret_encrypted END,
                last_error = excluded.last_error,
                last_checked_at = CASE WHEN ? THEN CURRENT_TIMESTAMP
                    ELSE marketplace_connections.last_checked_at END,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                _text(marketplace, "marketplace"), _text(scheme, "scheme"),
                _text(status, "status"), str(secret_encrypted or ""),
                _text(last_error, "last_error"), 1 if touch_checked else 0,
                1 if touch_checked else 0,
            ),
        )
