#!/usr/bin/env python3
"""Проверка целостности файлов обновлений Android/TV.

Сверяет latest.json с реальными APK: наличие файла, SHA-256, версию.
Windows-обновление проверяется отдельно через /api/public/windows-update.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def check(meta_name: str, apk_name: str) -> bool:
    meta_path = ROOT / "client_update" / meta_name
    apk_path = ROOT / "client_update" / apk_name
    if not meta_path.exists() or not apk_path.exists():
        print(f"FAIL {meta_name}: нет {meta_path if not meta_path.exists() else apk_path}")
        return False
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    actual = sha256(apk_path)
    expected = str(meta.get("sha256") or "")
    ok = bool(expected) and actual == expected
    print(
        f"{'OK  ' if ok else 'FAIL'} {apk_name}: version={meta.get('version_name')} "
        f"code={meta.get('version_code')} sha256={actual[:16]}..."
    )
    if not ok:
        print(f"     expected={expected}")
    return ok


def main() -> int:
    results = [
        check("latest.json", "client.apk"),
        check("tv-latest.json", "tv.apk"),
    ]
    if (ROOT / "client_update" / "latest-2.23.3.json").exists():
        results.append(check("latest-2.23.3.json", "client-2.23.3.apk"))
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
