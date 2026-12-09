#!/usr/bin/env python3
"""Диагностика /happ-sub/{sub_id}: статус, заголовки и тип тела.

Не печатает сами VLESS-ссылки/ключи — только длину и признаки формата.

Использование:
    python scripts/check_happ_subscription.py <sub_id>
    python scripts/check_happ_subscription.py <sub_id> --app incy
    WEBAPP_URL=https://example.com python scripts/check_happ_subscription.py <sub_id>
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _base_url() -> str:
    value = (os.environ.get("WEBAPP_URL") or "").strip().rstrip("/")
    if value:
        return value
    try:
        from database.requests import get_effective_webapp_url
        return (get_effective_webapp_url() or "").strip().rstrip("/")
    except Exception:
        return ""


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("sub_id")
    parser.add_argument("--app", choices=("happ", "incy", "other"), default="happ")
    args = parser.parse_args()

    base = _base_url()
    if not base:
        print("WEBAPP_URL не задан и get_effective_webapp_url() пуст")
        return 2
    url = f"{base}/happ-sub/{args.sub_id}"
    ua = {"happ": "Happ/4.3.0", "incy": "INCY/2.6.1", "other": "curl/8"}[args.app]

    import aiohttp
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url, headers={"User-Agent": ua, "Accept-Encoding": "identity"}) as resp:
            body = await resp.read()
            print(f"URL: {url}")
            print(f"HTTP: {resp.status}")
            for name in ("content-type", "content-encoding", "content-length",
                         "profile-title", "profile-update-interval",
                         "subscription-userinfo", "sub-expire", "routing",
                         "x-eclipse-cache-fallback"):
                if name in resp.headers:
                    print(f"{name}: {resp.headers[name][:200]}")
            raw = body.decode("utf-8", "ignore")
            looks_links = "://" in raw
            looks_b64 = False
            if not looks_links and raw:
                try:
                    base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True)
                    looks_b64 = True
                except Exception:
                    pass
            print(f"body: {len(body)} bytes; links={looks_links}; base64={looks_b64}")
            if resp.status != 200:
                print(f"body-prefix: {raw[:120]!r}")
            if resp.headers.get("content-encoding"):
                print("⚠️ Content-Encoding присутствует даже при Accept-Encoding: identity — проверить upstream")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
