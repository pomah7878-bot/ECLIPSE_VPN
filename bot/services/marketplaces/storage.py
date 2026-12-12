"""Хранение исходных этикеток маркетплейса без изменения байтов.

Официальный PDF/PNG печатается как есть, поэтому исходные байты
сохраняются вместе с SHA-256: при повторной выдаче клиент получает ровно
тот файл, что был загружен или получен через API.
"""
from __future__ import annotations

import hashlib
import os
import re
from typing import Any

from database.connection import DB_PATH, get_db

from . import DOCUMENT_KINDS, MARKETPLACES

__all__ = [
    "store_document",
    "load_document",
    "list_documents",
    "MAX_DOCUMENT_BYTES",
]

MAX_DOCUMENT_BYTES = 20 * 1024 * 1024
_DOCUMENTS_DIR = DB_PATH.parent / "marketplace_documents"

_ALLOWED_MIME = {
    "application/pdf": b"%PDF-",
    "image/png": b"\x89PNG\r\n\x1a\n",
}
_EXTENSIONS = {".pdf": "application/pdf", ".png": "image/png"}


def _safe_name(filename: str) -> str:
    """Оставляет только имя без каталогов: путь из запроса не используется."""
    base = os.path.basename(str(filename or "").replace("\\", "/"))
    cleaned = re.sub(r"[^\w.\-]+", "_", base, flags=re.UNICODE).strip("._")
    return cleaned[:120] or "document"


def _detect_mime(filename: str, data: bytes) -> str:
    """Определяет тип по сигнатуре файла, а не по расширению."""
    for mime, signature in _ALLOWED_MIME.items():
        if data.startswith(signature):
            return mime
    extension = os.path.splitext(filename)[1].lower()
    expected = _EXTENSIONS.get(extension, "")
    if expected:
        raise ValueError(
            "Файл повреждён или это не настоящий PDF/PNG. "
            "Загрузите документ из кабинета площадки заново."
        )
    raise ValueError("Поддерживаются только PDF и PNG.")


def _documents_dir() -> os.PathLike:
    _DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)
    return _DOCUMENTS_DIR


def store_document(*, marketplace: str, kind: str, filename: str, data: bytes) -> dict:
    """Сохраняет документ. Возвращает идентификатор, хеш, размер и тип."""
    market = str(marketplace or "").strip()
    if market not in MARKETPLACES:
        raise ValueError("Неизвестная площадка.")

    document_kind = str(kind or "").strip()
    if document_kind not in DOCUMENT_KINDS:
        raise ValueError("Тип документа должен быть товарным или для отправки.")

    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("Файл пустой.")
    payload = bytes(data)
    if len(payload) > MAX_DOCUMENT_BYTES:
        raise ValueError("Файл больше 20 МБ. Загрузите документ меньшего размера.")

    safe_filename = _safe_name(filename)
    mime = _detect_mime(safe_filename, payload)
    digest = hashlib.sha256(payload).hexdigest()

    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO marketplace_documents
                (marketplace, kind, filename, mime, size, sha256, source)
            VALUES (?, ?, ?, ?, ?, ?, 'upload')
            """,
            (market, document_kind, safe_filename, mime, len(payload), digest),
        )
        document_id = int(cursor.lastrowid)

    target = _documents_dir() / f"{document_id}.bin"
    with open(target, "wb") as handle:
        handle.write(payload)

    return {
        "id": document_id,
        "sha256": digest,
        "size": len(payload),
        "mime": mime,
        "filename": safe_filename,
    }


def load_document(document_id: int) -> tuple[bytes, dict]:
    """Возвращает исходные байты и метаданные. Хеш проверяется."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM marketplace_documents WHERE id = ?", (int(document_id),)
        ).fetchone()
    if not row:
        raise ValueError("Документ не найден.")

    target = _DOCUMENTS_DIR / f"{int(document_id)}.bin"
    if not target.exists():
        raise ValueError("Файл документа потерян. Загрузите его заново.")

    with open(target, "rb") as handle:
        payload = handle.read()

    if hashlib.sha256(payload).hexdigest() != row["sha256"]:
        raise ValueError("Файл повреждён: контрольная сумма не совпадает.")

    return payload, dict(row)


def list_documents(*, marketplace: str = "", kind: str = "", limit: int = 100) -> list[dict]:
    clauses: list[str] = []
    params: list[Any] = []
    if marketplace:
        clauses.append("marketplace = ?")
        params.append(str(marketplace))
    if kind:
        clauses.append("kind = ?")
        params.append(str(kind))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    safe_limit = max(1, min(int(limit), 500))
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT * FROM marketplace_documents {where} ORDER BY id DESC LIMIT ?",
            params + [safe_limit],
        ).fetchall()
    return [dict(row) for row in rows]
