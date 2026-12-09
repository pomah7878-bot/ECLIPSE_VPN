"""Получение подписки через API 3x-ui (subLinks) с fallback на публичный URL.

Публичный subscription-порт панели может быть закрыт файрволом для сервера
бота, хотя API-порт доступен. В этом случае ссылки забираются через
/panel/api/clients/subLinks/{sub_id}.
"""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

ClientGetter = Callable[[int], Awaitable[Any]]


async def fetch_subscription_via_panel_api(
    src_key: dict | None,
    sub_id: str,
    *,
    get_client_func: Optional[ClientGetter] = None,
) -> Optional[bytes]:
    """Возвращает тело подписки (plain text) или None.

    get_client_func подменяется в тестах; в бою используется
    bot.services.vpn_api.get_client.
    """
    try:
        if get_client_func is None:
            from bot.services.vpn_api import get_client as get_client_func
        sid = int((src_key or {}).get("server_id") or 0)
        panel_sub_id = str((src_key or {}).get("sub_id") or sub_id or "").strip()
        if not sid or not panel_sub_id:
            return None
        client = await get_client_func(sid)
        links = await client.get_subscription_link(panel_sub_id)
        if not links:
            return None
        return str(links).encode("utf-8")
    except Exception as e:  # noqa: BLE001
        logger.debug(
            "subscription_fetch: API subLinks не сработал (%s): %s",
            str(sub_id or "")[:8], e,
        )
        return None


__all__ = ["fetch_subscription_via_panel_api"]
