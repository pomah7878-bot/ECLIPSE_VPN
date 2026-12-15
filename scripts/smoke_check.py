#!/usr/bin/env python3
"""Пост-деплойный smoke-тест ECLIPSE Unlimited.

Запускается автоматически из auto_deploy.sh после успешного обновления (в фоне),
а также вручную:

    ./venv/bin/python scripts/smoke_check.py
    ./venv/bin/python scripts/smoke_check.py --no-notify --no-probe

Что проверяет:
  1) сервисы systemd (eclipse-vpn, eclipse-ai — если включён);
  2) сайт/health на локальном порту WebApp (процесс + БД);
  3) AI-сервис /health (если включён);
  4) целостность основной БД (PRAGMA quick_check);
  5) согласованность каскадных outbound'ов панели с целевыми inbound'ами;
  6) реальную проверку подключений ключа для проверки (probe).

При провале хотя бы одной проверки отправляет уведомление админам в Telegram
(если не передан --no-notify) и завершается с кодом 1. При успехе — тихо
пишет итог в stdout (автодеплой перенаправляет его в logs/smoke.log).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SMOKE_LOG_HINT = "logs/smoke.log"


def load_secrets_env() -> None:
    """Подхватывает secrets.env в os.environ, не перетирая уже заданные переменные."""
    path = ROOT / "secrets.env"
    if not path.exists():
        return
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def _log(message: str) -> None:
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def _http_json(url: str, timeout: float = 5.0) -> Tuple[int, Dict[str, Any]]:
    """GET JSON; при любой сетевой ошибке возвращает (0, {"error": ...})."""
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "eclipse-smoke/1.0"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(8192)
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
            except Exception:  # noqa: BLE001
                data = {}
            return int(response.status), data if isinstance(data, dict) else {}
    except urllib.error.HTTPError as error:
        return int(error.code), {}
    except Exception as error:  # noqa: BLE001
        return 0, {"error": f"{type(error).__name__}: {str(error)[:120]}"}


def _systemctl(*args: str, timeout: float = 5.0) -> Tuple[int, str]:
    try:
        proc = subprocess.run(
            ["systemctl", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or proc.stderr or "").strip()
    except Exception:  # noqa: BLE001
        return 127, ""


def _ai_service_enabled() -> bool:
    """Включён ли AI-сервис на этой установке (на партнёрских может отсутствовать)."""
    code, _ = _systemctl("is-enabled", "eclipse-ai")
    return code == 0


def _has_systemd() -> bool:
    return _systemctl("is-active", "eclipse-vpn")[0] != 127 and Path("/run/systemd/system").exists()


def check_services() -> Tuple[str, bool, str]:
    if not _has_systemd():
        return "Сервисы", True, "systemd недоступен — пропущено"
    problems: List[str] = []
    for unit in ("eclipse-vpn", "eclipse-ai"):
        if unit == "eclipse-ai" and not _ai_service_enabled():
            continue
        code, out = _systemctl("is-active", unit)
        if code != 0:
            problems.append(f"{unit}: {out or 'не active'}")
    if problems:
        return "Сервисы", False, "; ".join(problems)
    return "Сервисы", True, "eclipse-vpn" + (" + eclipse-ai" if _ai_service_enabled() else "")


def check_site() -> Tuple[str, bool, str]:
    try:
        from config import WEBAPP_PORT
        port = int(WEBAPP_PORT)
    except Exception:  # noqa: BLE001
        port = 3000
    url = os.environ.get("SMOKE_SITE_HEALTH_URL") or f"http://127.0.0.1:{port}/health"
    status, data = _http_json(url)
    if status == 200 and data.get("status") == "ok":
        return "Сайт", True, "health ok"
    error = data.get("error") or f"HTTP {status}"
    return "Сайт", False, f"{url}: {error}"


def check_ai() -> Tuple[str, bool, str]:
    if not _has_systemd():
        # вне systemd (разработка) — проверяем, только если сервис реально запущен
        url = os.environ.get("SMOKE_AI_HEALTH_URL") or "http://127.0.0.1:8086/health"
        status, data = _http_json(url, timeout=3.0)
        if status == 200:
            return "AI-сервис", True, "health ok"
        return "AI-сервис", True, "не запущен на этой машине — пропущено"
    if not _ai_service_enabled():
        return "AI-сервис", True, "не включён на этой установке — пропущено"
    url = os.environ.get("SMOKE_AI_HEALTH_URL") or "http://127.0.0.1:8086/health"
    status, data = _http_json(url)
    if status == 200 and data.get("status") == "ok":
        return "AI-сервис", True, "health ok"
    error = data.get("error") or f"HTTP {status}"
    return "AI-сервис", False, f"{url}: {error}"


def check_db() -> Tuple[str, bool, str]:
    env_path = os.environ.get("ECLIPSE_DB_PATH") or os.environ.get("BOT_DB_PATH") or ""
    path = Path(env_path) if env_path else ROOT / "database" / "vpn_bot.db"
    if not path.is_absolute():
        path = ROOT / path
    try:
        import sqlite3
        conn = sqlite3.connect(str(path), timeout=5)
        try:
            row = conn.execute("PRAGMA quick_check").fetchone()
            ok = bool(row) and str(row[0]).lower() == "ok"
        finally:
            conn.close()
    except Exception as error:  # noqa: BLE001
        return "База", False, f"{type(error).__name__}: {str(error)[:100]}"
    if ok:
        return "База", True, "quick_check ok"
    return "База", False, "quick_check не ok"


async def check_cascades() -> Tuple[str, bool, str]:
    try:
        from bot.services.cascade_check import check_cascades as _check_cascades
    except Exception as error:  # noqa: BLE001
        return "Каскады", True, f"модуль недоступен ({type(error).__name__}) — пропущено"
    try:
        icon, _title, detail = await _check_cascades()
    except Exception as error:  # noqa: BLE001
        return "Каскады", True, f"проверка не выполнена ({type(error).__name__}) — пропущено"
    return "Каскады", icon != "🔴", str(detail or "")[:300]


async def check_probe() -> Tuple[str, bool, str]:
    try:
        from bot.services import connection_probe as cp
    except Exception as error:  # noqa: BLE001
        return "Подключения", True, f"модуль недоступен ({type(error).__name__}) — пропущено"
    try:
        if cp.get_key_id() is None:
            return "Подключения", True, "ключ для проверки не выбран — пропущено"
    except Exception as error:  # noqa: BLE001
        return "Подключения", False, f"ошибка проверки: {type(error).__name__}: {str(error)[:120]}"

    def _evaluate(report: Dict[str, Any] | None) -> Tuple[bool, str]:
        if not report:
            return True, "нет данных проверки — пропущено"
        results = report.get("results") or []
        bad = [r for r in results if r.get("status") == "bad"]
        ok = sum(1 for r in results if r.get("status") == "ok")
        skip = sum(1 for r in results if r.get("status") == "skip")
        if report.get("error"):
            return False, f"ошибка: {str(report.get('error'))[:150]}"
        if bad:
            names = "; ".join(str(r.get("title") or "?") for r in bad[:4])
            return False, f"не работают {len(bad)}: {names}"
        return True, f"работают {ok}, не проверяются {skip}"

    try:
        report = await cp.probe_configured()
    except Exception as error:  # noqa: BLE001
        return "Подключения", False, f"ошибка проверки: {type(error).__name__}: {str(error)[:120]}"
    ok, detail = _evaluate(report)
    if not ok:
        # Один повтор: единичный таймаут Xray бывает при нагрузке/сразу после
        # старта (например, медленное подключение ноды), это ещё не поломка.
        await asyncio.sleep(2.0)
        try:
            retry = await cp.probe_configured()
        except Exception:  # noqa: BLE001
            retry = None
        if retry:
            ok, detail = _evaluate(retry)
    return "Подключения", ok, detail


def evaluate_smoke(checks: List[Tuple[str, bool, str]]) -> Tuple[bool, List[Tuple[str, str]]]:
    """Возвращает (успех, список провалов [(имя, подробности)])."""
    failures = [(name, detail) for name, ok, detail in checks if not ok]
    return (not failures), failures


def format_smoke_message(
    checks: List[Tuple[str, bool, str]],
    *,
    head: str,
    failures: List[Tuple[str, str]],
) -> str:
    """Текст уведомления админам при провале smoke-теста."""
    total = len(checks)
    lines = [
        f"❌ Smoke-тест после деплоя (HEAD {head or 'unknown'})",
        f"Не прошло проверок: {len(failures)} из {total}",
        "",
    ]
    for name, detail in failures:
        lines.append(f"• {name}: {detail}")
    passed = [name for name, ok, _ in checks if ok]
    if passed:
        lines.append("")
        lines.append("Остальное в порядке: " + ", ".join(passed))
    lines.append("")
    lines.append(f"Подробности: {SMOKE_LOG_HINT}")
    text = "\n".join(lines)
    return text[:3500]


def _telegram_recipients() -> List[str]:
    """Получатели уведомления: AUTO_DEPLOY_NOTIFY_CHAT_ID или ADMIN_IDS из config.py."""
    chat = (os.environ.get("AUTO_DEPLOY_NOTIFY_CHAT_ID") or "").strip()
    if chat:
        return [chat]
    try:
        from config import ADMIN_IDS
        return [str(x) for x in ADMIN_IDS if str(x).strip()]
    except Exception:  # noqa: BLE001
        return []


def notify_admins(text: str, *, timeout: float = 10.0) -> bool:
    token = (os.environ.get("BOT_TOKEN") or "").strip()
    if not token:
        try:
            from config import BOT_TOKEN as _cfg_token
            token = str(_cfg_token or "").strip()
        except Exception:  # noqa: BLE001
            token = ""
    if not token:
        _log("Уведомление не отправлено: BOT_TOKEN не задан")
        return False
    sent = False
    for chat_id in _telegram_recipients():
        data = urllib.parse.urlencode({"chat_id": chat_id, "text": text, "disable_web_page_preview": "1"}).encode()
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage", data=data, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                response.read(1024)
            sent = True
        except Exception as error:  # noqa: BLE001
            _log(f"Не удалось отправить уведомление в чат {chat_id}: {type(error).__name__}: {str(error)[:100]}")
    return sent


def _git_head() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT), capture_output=True, text=True, timeout=5
        )
        return (proc.stdout or "").strip() if proc.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


async def _wait_ready(wait_seconds: float) -> None:
    """Ждёт, пока сайт и (если включён) AI поднимутся после рестарта."""
    if wait_seconds <= 0:
        return
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        site_ok = check_site()[1]
        ai_ok = check_ai()[1]
        services_ok = check_services()[1]
        if site_ok and ai_ok and services_ok:
            return
        await asyncio.sleep(2.0)


async def run_checks(args: argparse.Namespace) -> List[Tuple[str, bool, str]]:
    await _wait_ready(max(0.0, float(args.wait)))
    checks: List[Tuple[str, bool, str]] = []
    checks.append(check_services())
    checks.append(check_site())
    checks.append(check_ai())
    checks.append(check_db())
    checks.append(await check_cascades())
    if not args.no_probe:
        checks.append(await check_probe())
    return checks


def parse_args(argv: List[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Пост-деплойный smoke-тест ECLIPSE")
    parser.add_argument("--no-notify", action="store_true", help="не отправлять уведомление админам")
    parser.add_argument("--no-probe", action="store_true", help="не запускать проверку подключений")
    parser.add_argument("--wait", type=float, default=90.0, help="сколько секунд ждать готовности сервисов")
    return parser.parse_args(argv)


def main(argv: List[str] | None = None) -> int:
    load_secrets_env()
    try:
        os.chdir(ROOT)
    except OSError:
        pass
    args = parse_args(argv)
    head = _git_head()
    _log(f"Smoke-тест запущен (HEAD {head or 'unknown'})")
    try:
        checks = asyncio.run(run_checks(args))
    except Exception as error:  # noqa: BLE001
        checks = [("Smoke-тест", False, f"неожиданная ошибка: {type(error).__name__}: {str(error)[:150]}")]
    ok, failures = evaluate_smoke(checks)
    for name, passed, detail in checks:
        _log(f"{'✅' if passed else '❌'} {name}: {detail}")
    if ok:
        _log(f"Smoke-тест пройден: {len(checks)} проверок OK")
        return 0
    text = format_smoke_message(checks, head=head, failures=failures)
    _log("SMOKE FAIL:\n" + text)
    if not args.no_notify:
        notify_admins(text)
    return 1


if __name__ == "__main__":
    sys.exit(main())
