"""Безопасная фильтрация заголовков upstream-подписки для Happ/INCY."""
from __future__ import annotations

from typing import Iterable, Iterator, Tuple

# aiohttp распаковывает тело автоматически (auto_decompress=True). Если
# пробросить Content-Encoding дальше, Happ/INCY попытаются распаковать уже
# распакованное тело и покажут «не удалось обновить подписку».
SKIP_UPSTREAM_HEADERS = frozenset({
    "content-length",
    "transfer-encoding",
    "connection",
    "date",
    "server",
    "content-encoding",
    "content-disposition",
    "content-range",
    "accept-ranges",
})


def filter_upstream_headers(items: Iterable[Tuple[str, str]]) -> Iterator[Tuple[str, str]]:
    """Оставляет только заголовки, безопасные для ответа клиенту."""
    for key, value in items:
        if str(key).lower() not in SKIP_UPSTREAM_HEADERS:
            yield key, value


__all__ = ["SKIP_UPSTREAM_HEADERS", "filter_upstream_headers"]
