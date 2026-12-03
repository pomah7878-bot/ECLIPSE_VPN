"""Handlers for cross-device ad-block list sync.

Kept in a small module (rather than the already huge server.py) so the
routing stays readable; the functions are imported and registered there.
"""
from __future__ import annotations

from aiohttp import web


async def handle_public_account_adblock_get(request: web.Request) -> web.Response:
    """GET /api/public/account/adblock — ad lists saved under the account."""
    account_id = _resolve_account_id_for_request(request)
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла"}, status=401)
    from database.db_adblock import get_adblock
    data = get_adblock(account_id)
    return web.json_response({
        "ok": True,
        "enabled": data["enabled"] == "1",
        "custom": data["custom"],
        "imported": data["imported"],
    })


async def handle_public_account_adblock_set(request: web.Request) -> web.Response:
    """POST /api/public/account/adblock — save lists from any device."""
    account_id = _resolve_account_id_for_request(request)
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла"}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "message": "Некорректный запрос"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "message": "Некорректный запрос"}, status=400)
    custom = str(body.get("custom") or "")[:200000]
    imported = str(body.get("imported") or "")[:200000]
    enabled = body.get("enabled", True) is not False
    from database.db_adblock import save_adblock
    save_adblock(account_id, enabled=enabled, custom=custom, imported=imported)
    return web.json_response({"ok": True, "enabled": enabled,
                              "custom": custom, "imported": imported})
