"""Per-account ad-blocking lists (custom domains + imported filter lists).

Stored in a single JSON column in the settings table — the same storage the
server already uses for other account-scoped preferences. Lists are kept
identical across phone / TV / Windows via /api/public/account/adblock.
"""
from __future__ import annotations

import json
from typing import Dict

from .db_settings import get_setting, set_setting

_PREFIX = "adblock_account_"


def _key(account_id: int) -> str:
    return f"{_PREFIX}{int(account_id)}"


def get_adblock(account_id: int) -> Dict[str, str]:
    raw = get_setting(_key(account_id), "")
    if not raw:
        return {"enabled": "1", "custom": "", "imported": ""}
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError
    except Exception:
        return {"enabled": "1", "custom": "", "imported": ""}
    return {
        "enabled": "1" if str(data.get("enabled", "1")) != "0" else "0",
        "custom": str(data.get("custom") or "")[:200000],
        "imported": str(data.get("imported") or "")[:200000],
    }


def save_adblock(account_id: int, enabled: bool = True,
                 custom: str = "", imported: str = "") -> Dict[str, str]:
    data = {
        "enabled": "1" if enabled else "0",
        "custom": str(custom or "")[:200000],
        "imported": str(imported or "")[:200000],
    }
    set_setting(_key(account_id), json.dumps(data, ensure_ascii=False))
    return data
