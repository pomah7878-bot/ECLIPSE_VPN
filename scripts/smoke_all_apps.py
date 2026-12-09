#!/usr/bin/env python3
"""Повторяемая проверка всех приложений: сайт, API, AI, БД и APK."""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sqlite3
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.check_app_updates import check  # noqa: E402


def _urlopen(url: str, timeout: int = 12):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, headers={"User-Agent": "ECLIPSE-smoke/1.0"})
    return urllib.request.urlopen(req, timeout=timeout, context=ctx)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="https://eclipse.unlimited.bot.nu")
    parser.add_argument("--ai-url", default="http://127.0.0.1:8086/health")
    parser.add_argument("--sub-id", default="")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    failures = []

    pages = [
        "/", "/shop", "/app", "/app/windows", "/app/android",
        "/tv-pair", "/api/public/site-info", "/api/public/client-update",
        "/api/public/tv-update", "/api/public/windows-update",
        "/api/public/connection-status", "/health",
    ]
    if args.sub_id:
        pages.append(f"/happ-sub/{args.sub_id}")
    for path in pages:
        try:
            with _urlopen(base + path) as r:
                body = r.read(2000)
                print(f"PASS {r.status:3d} {path} ({len(body)}b)")
        except urllib.error.HTTPError as e:
            print(f"FAIL {e.code:3d} {path}")
            failures.append(path)
        except Exception as e:
            print(f"FAIL     {path}: {type(e).__name__}: {e}")
            failures.append(path)

    try:
        with _urlopen(args.ai_url) as r:
            data = json.loads(r.read(5000))
            print(f"PASS {r.status:3d} AI health: {data.get('status')}")
    except Exception as e:
        print(f"FAIL AI health: {type(e).__name__}: {e}")
        failures.append("ai-health")

    try:
        db = ROOT / "database" / "vpn_bot.db"
        conn = sqlite3.connect(db)
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        conn.close()
        print(f"{'PASS' if integrity == 'ok' else 'FAIL'} DB integrity: {integrity}")
        if integrity != "ok":
            failures.append("db-integrity")
    except Exception as e:
        print(f"FAIL DB: {type(e).__name__}: {e}")
        failures.append("db")

    if not (check("latest.json", "client.apk") and check("tv-latest.json", "tv.apk")):
        failures.append("apk")

    print("\nSMOKE:", "OK" if not failures else "FAILED: " + ", ".join(failures))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
