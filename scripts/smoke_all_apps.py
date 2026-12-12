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
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.check_app_updates import check  # noqa: E402


INSECURE = False


def _urlopen(url: str, timeout: int = 12):
    if urllib.parse.urlparse(str(url)).scheme not in ("http", "https"):
        raise ValueError(f"разрешены только http/https: {url}")
    ctx = ssl.create_default_context()
    if INSECURE:
        # Только для стендов с самоподписанным сертификатом (флаг --insecure).
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, headers={"User-Agent": "ECLIPSE-smoke/1.0"})
    return urllib.request.urlopen(req, timeout=timeout, context=ctx)  # nosec B310 - схема проверена в _urlopen


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="https://example.com")
    parser.add_argument("--ai-url", default="http://127.0.0.1:8086/health")
    parser.add_argument("--sub-id", default="")
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="не проверять TLS-сертификат (для стендов с самоподписанным сертификатом)",
    )
    args = parser.parse_args()
    global INSECURE
    INSECURE = bool(args.insecure)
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
