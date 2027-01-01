"""
WebApp сервер для VPN-бота.

aiohttp веб-сервер, который:
- Раздаёт index.html (frontend WebApp)
- Предоставляет REST API (/api/keys, /api/status, /api/ping, /api/rename, /api/delete, /api/referral)
- Аутентифицирует запросы через проверку Telegram initData HMAC-SHA256

Запускается параллельно с aiogram polling через asyncio.
"""
import json
import re
import html as _html_module
import logging
import mimetypes
import os
from pathlib import Path
import base64
import hmac
import hashlib
import secrets as _secrets_mod
from datetime import datetime, timezone
import asyncio
import time
from typing import Optional, Dict, Any, Tuple

from aiohttp import web

from bot.services.vpn_api import get_subscription_url_for_key

logger = logging.getLogger(__name__)

# Путь к директории с шаблонами (index.html)
_TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "templates")
_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
mimetypes.add_type("image/webp", ".webp")

# Кэш последней успешно полученной от панели подписки (Happ/INCY),
# ключ — sub_id. In-memory, живёт до перезапуска процесса — если панель
# временно недоступна (таймауты, сетевые проблемы на её стороне), клиент
# получает последнее рабочее содержимое вместо голой ошибки 502.
# См. handle_happ_subscription().
_HAPP_SUB_CACHE: dict = {}

# Одноразовые пары «телефон → TV»: TV показывает QR, телефон отправляет подписку.
_TV_PAIRS: dict = {}
_TV_PAIR_TTL = 1800
_TV_PAIR_LOCK = asyncio.Lock()


def _tv_pair_cleanup(now: float) -> None:
    for key in [k for k, v in _TV_PAIRS.items() if now - v.get("created", 0) > _TV_PAIR_TTL]:
        _TV_PAIRS.pop(key, None)


async def handle_tv_pair_create(request: web.Request) -> web.Response:
    """POST /api/public/tv-pair/create — TV создаёт QR-код для переноса подписки."""
    _ip = _get_client_ip(request)
    if not _rl_allowed(f"tvpair-create:{_ip}", 30, 3600):
        return web.json_response({"ok": False, "error": "rate_limited"}, status=429)
    _rl_record(f"tvpair-create:{_ip}")

    now = asyncio.get_running_loop().time()
    async with _TV_PAIR_LOCK:
        _tv_pair_cleanup(now)
        if len(_TV_PAIRS) >= 5000:
            return web.json_response({"ok": False, "error": "busy"}, status=503)
        code = _secrets_mod.token_hex(4).upper()
        token = _secrets_mod.token_urlsafe(24)
        _TV_PAIRS[code] = {"token": token, "created": now, "body": None}
    scheme = (request.headers.get("X-Forwarded-Proto") or request.scheme or "https").split(",")[0].strip()
    host = (request.headers.get("X-Forwarded-Host") or request.host or "").split(",")[0].strip()
    pair_url = f"{scheme}://{host}/tv-pair?code={code}"
    return web.json_response({"ok": True, "code": code, "token": token, "url": pair_url,
                              "expires_in": _TV_PAIR_TTL})


async def handle_tv_pair_put(request: web.Request) -> web.Response:
    """POST /api/public/tv-pair/put — телефон отправляет подписку на TV по коду из QR."""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "bad_json"}, status=400)
    code = str(data.get("code") or "").strip().upper()
    body = data.get("body")
    if not code or not isinstance(body, str) or not body.strip():
        return web.json_response({"ok": False, "error": "empty"}, status=400)
    if len(body) > 300_000:
        return web.json_response({"ok": False, "error": "too_large"}, status=413)
    _ip = _get_client_ip(request)
    if not _rl_allowed(f"tvpair-put:{_ip}", 120, 3600):
        return web.json_response({"ok": False, "error": "rate_limited"}, status=429)
    _rl_record(f"tvpair-put:{_ip}")
    now = asyncio.get_running_loop().time()
    async with _TV_PAIR_LOCK:
        _tv_pair_cleanup(now)
        pair = _TV_PAIRS.get(code)
        if not pair:
            return web.json_response({"ok": False, "error": "expired"}, status=404)
        pair["body"] = body
    return web.json_response({"ok": True, "code": code})


async def handle_tv_pair_get(request: web.Request) -> web.Response:
    """GET /api/public/tv-pair/get — TV забирает отправленную подписку."""
    code = str(request.query.get("code") or "").strip().upper()
    token = str(request.query.get("token") or "")
    now = asyncio.get_running_loop().time()
    async with _TV_PAIR_LOCK:
        _tv_pair_cleanup(now)
        pair = _TV_PAIRS.get(code)
        if not pair or not token or pair.get("token") != token:
            return web.json_response({"ok": False, "error": "expired"}, status=404)
        body = pair.get("body")
    if not body:
        return web.json_response({"ok": True, "ready": False})
    return web.json_response({"ok": True, "ready": True, "body": body})


async def handle_tv_pair_page(request: web.Request) -> web.Response:
    """GET /tv-pair?code=... — страница-подсказка, если QR открыли браузером."""
    return web.Response(text="""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>ECLIPSE TV</title>
<style>body{background:#07080d;color:#f4f1ea;font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center}div{max-width:420px;padding:24px}b{color:#f3c75b}</style></head>
<body><div><h2><b>ECLIPSE TV</b></h2><p>Откройте приложение ECLIPSE на телефоне и отсканируйте QR-код с телевизора.</p><p>Подписка перенесётся на TV автоматически.</p></div></body></html>""",
                        content_type="text/html")

# v1.188: заголовки, которые понимает только Happ (панель присылает их всем клиентам).
# В режиме «INCY: только свои заголовки» (/sub_mode incy strict) они убираются из ответа INCY.
_INCY_STRIP_HEADERS = (
    "ping-type", "tun-type", "http-auth-mode", "socks-auth-mode", "color-profile",
    "exclude-apns-enable", "routing-enable", "hide-settings", "providerid",
    "subscription-autoconnect", "subscription-autoconnect-type",
    "subscription-ping-onopen-enabled", "subscriptions-sort-type",
    "subscription-auto-update-enable", "notification-subs-expire",
    "sub-expire", "sub-expire-button-link",
    "sub-info-text", "sub-info-color", "sub-info-button-text", "sub-info-button-link",
)


# ============================================================
# Аутентификация: проверка Telegram initData через aiogram
# ============================================================

from bot.utils.payment_text import public_description as _pub  # v1.148 duration

def _validate_init_data(init_data: str, bot_token: str) -> Optional[int]:
    """
    Проверяет подлинность Telegram initData через встроенную проверку aiogram.

    Использует aiogram.utils.web_app.check_webapp_signature для HMAC-SHA256
    валидации и parse_webapp_init_data для извлечения user.id.

    Returns:
        telegram_id пользователя (int) при успехе, None при провале.
    """
    from aiogram.utils.web_app import (
        check_webapp_signature,
        parse_webapp_init_data,
    )

    # Rate-limit на невалидные initData по IP (защита от brute-force атак)
    client_ip = getattr(_validate_init_data, '_current_ip', '0.0.0.0')
    rl_key = f"initdata:invalid:{client_ip}"
    if not _rl_allowed(rl_key, limit=20, window=60):
        logger.warning(
            "WebApp: initData rate-limit превышен для IP %s — временный бан на 60 сек", client_ip
        )
        return None

    try:
        if not check_webapp_signature(bot_token, init_data):
            logger.warning("WebApp: initData signature invalid — access denied")
            _rl_record(rl_key)
            logger.debug(f"WebApp DEBUG: init_data_len={len(init_data)}")
            return None

        data = parse_webapp_init_data(init_data)
        # v1.157: initData старше 48 часов не принимаем (защита от повторного использования)
        try:
            import time as _t
            _auth_ts = data.auth_date.timestamp()
            if _t.time() - _auth_ts > 48 * 3600:
                logger.warning("WebApp: initData устарел (auth_date старше 48 часов) — доступ отклонён")
                return None
        except Exception:
            # v1.195: не смогли проверить свежесть — не доверяем
            logger.warning("WebApp: не удалось проверить auth_date initData — доступ отклонён")
            return None
        # parse_webapp_init_data возвращает объект WebAppInitData, не словарь
        user = data.user
        if user:
            return int(user.id)
        return None

    except Exception as e:
        logger.error(f"WebApp: initData validation error: {e}")
        return None


from bot.webapp.ratelimit import rl_allowed as _rl_allowed, rl_record as _rl_record  # noqa: E402


def _tariff_cdn_gb(tariff_id) -> int:
    try:
        from bot.services.cdn import effective_tariff_cdn_gb
        return effective_tariff_cdn_gb(tariff_id)
    except Exception:
        return 0


def _tariff_purchasable(tariff, key_id=None) -> bool:
    """v1.194: тариф можно купить, если он активен либо это текущий тариф продлеваемого ключа."""
    if not tariff:
        return False
    if tariff.get('is_active'):
        return True
    if key_id:
        try:
            from bot.services.cdn import is_cdn_tariff
            if is_cdn_tariff(tariff.get('id')):
                return True
        except Exception:
            pass
        try:
            from database.requests import get_vpn_key_by_id
            _k = get_vpn_key_by_id(int(key_id))
            return bool(_k and _k.get('tariff_id') == tariff.get('id'))
        except Exception:
            return False
    return False


def _renewal_tariff_allowed(tariff, key_id) -> bool:
    """v1.329: продлить ключ можно только его текущим тарифом или тарифом из его группы —
    так же, как в боте (get_tariffs_for_renewal). Раньше сайт и Mini App принимали любой
    активный тариф, в том числе из чужой группы с другими серверами и лимитами."""
    if not tariff:
        return False
    if not key_id:
        return True
    try:
        from bot.services.cdn import is_cdn_tariff
        if is_cdn_tariff(tariff.get("id")):
            return True
        from database.requests import get_vpn_key_by_id
        from bot.utils.groups import get_tariffs_for_renewal
        key = get_vpn_key_by_id(int(key_id))
        if not key:
            return False
        if key.get("tariff_id") and int(key["tariff_id"]) == int(tariff["id"]):
            return True
        return any(int(t["id"]) == int(tariff["id"]) for t in get_tariffs_for_renewal(key.get("tariff_id") or 0))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Проверка тарифа продления: {e}")
        return False


def _get_telegram_id(request: web.Request) -> Optional[int]:
    """
    Извлекает и проверяет initData из запроса (query param или header).
    Возвращает telegram_id или None.
    """
    from config import BOT_TOKEN

    # Сохраняем IP клиента для rate-limit в _validate_init_data
    _validate_init_data._current_ip = request.remote or "0.0.0.0"

    init_data = request.query.get("initData") or request.headers.get(
        "X-Init-Data", ""
    )
    if init_data:
        return _validate_init_data(init_data, BOT_TOKEN)
    token = request.query.get("token")
    if token:
        from bot.utils.webtoken import verify_token
        return verify_token(token, BOT_TOKEN)
    # Вход из обычного браузера: cookie личного кабинета сайта. Сайт-аккаунт без
    # Telegram (телефон, Google и т.п.) работает через свою служебную личность в
    # users (telegram_id < 0) — на ней лежат его ключи и баланс.
    account_id = _verify_session(request.cookies.get("site_session"))
    if account_id:
        from database.requests import get_site_account_by_id, get_user_by_id, adopt_account_purchase_keys
        account = get_site_account_by_id(account_id)
        if not account:
            return None
        owner_user_id = _resolve_site_account_internal_user_id(account)
        if owner_user_id:
            try:
                adopt_account_purchase_keys(account_id, owner_user_id)
            except Exception as e:  # перенос повторится на следующем запросе, вход не ломаем
                logger.warning(f"Перенос ключей на сайт-аккаунт {account_id} не удался: {e}")
        if account.get("telegram_id"):
            return int(account["telegram_id"])
        owner = get_user_by_id(owner_user_id) if owner_user_id else None
        if owner and owner.get("telegram_id"):
            return int(owner["telegram_id"])
    return None


def _resolve_account_id_for_request(request: web.Request, create: bool = True) -> Optional[int]:
    """Аккаунт кабинета для запроса: cookie сайта, иначе проверенный initData.

    Mini App открывается внутри Telegram без cookie-сессии, поэтому
    привязка телефона должна работать и по initData — иначе в кабинете
    пришлось бы отправлять клиента на /shop#account в браузере.
    create=False — только найти существующий аккаунт (чтение не должно
    заводить запись в site_accounts на каждое открытие кабинета).
    """
    account_id = _verify_session(request.cookies.get("site_session"))
    if account_id:
        return account_id
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return None
    from database.db_accounts import _get_or_create_telegram_site_account, get_site_account_by_telegram_id
    if create:
        return _get_or_create_telegram_site_account(telegram_id)["id"]
    account = get_site_account_by_telegram_id(telegram_id)
    return account["id"] if account else None


async def handle_public_account_adblock_get(request: web.Request) -> web.Response:
    """GET /api/public/account/adblock — ad-списки аккаунта (общие для всех клиентов)."""
    account_id = _resolve_account_id_for_request(request, create=False)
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


async def handle_public_account_adblock_post(request: web.Request) -> web.Response:
    """POST /api/public/account/adblock — сохранить ad-списки аккаунта."""
    account_id = _resolve_account_id_for_request(request, create=False)
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла"}, status=401)
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "bad_json"}, status=400)
    if not isinstance(payload, dict):
        return web.json_response({"ok": False, "error": "bad_json"}, status=400)
    from database.db_adblock import save_adblock
    saved = save_adblock(
        account_id,
        enabled=bool(payload.get("enabled")),
        custom=str(payload.get("custom") or ""),
        imported=str(payload.get("imported") or ""),
    )
    return web.json_response({
        "ok": True,
        "enabled": saved["enabled"] == "1",
        "custom": saved["custom"],
        "imported": saved["imported"],
    })


# ============================================================
# API handlers
# ============================================================
async def handle_language(request: web.Request) -> web.Response:
    """GET /api/language — язык интерфейса пользователя WebApp (ru/en),
    определяется по telegram_id из уже проверенного initData."""
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    from database.requests import get_user_language

    return web.json_response({"language": get_user_language(telegram_id)})

def _format_traffic(used: int, limit: int) -> Dict[str, Any]:
    """Форматирует трафик для фронтенда."""
    def human(b):
        if b < 1024:
            return f"{b} B"
        elif b < 1024 ** 2:
            return f"{b / 1024:.1f} KB"
        elif b < 1024 ** 3:
            return f"{b / 1024 ** 2:.1f} MB"
        elif b < 1024 ** 4:
            return f"{b / 1024 ** 3:.2f} GB"
        return f"{b / 1024 ** 4:.2f} TB"

    return {
        "used_human": human(used),
        "limit_human": "∞" if limit == 0 else human(limit),
        "is_unlimited": limit == 0,
        "used_bytes": used,
        "limit_bytes": limit,
        "percent": 0 if limit == 0 else min(100, round(used / limit * 100, 1)),
    }


def _format_expiry(expires_at: str) -> Dict[str, Any]:
    """Форматирует дату окончания для фронтенда."""
    try:
        dt = datetime.fromisoformat(expires_at.replace(" ", "T"))
        now = datetime.utcnow()
        is_active = dt > now
        delta = dt - now
        days_left = max(0, delta.days)

        if days_left == 0:
            if delta.total_seconds() > 0:
                remaining = "Истекает сегодня"
            else:
                remaining = "Истёк"
        elif days_left <= 30:
            remaining = f"{days_left} дн."
        else:
            remaining = dt.strftime("%d.%m.%Y")

        return {
            "date": dt.strftime("%d.%m.%Y"),
            "time": dt.strftime("%H:%M"),
            "is_active": is_active,
            "days_left": days_left,
            "remaining_human": remaining,
        }
    except Exception:
        return {
            "date": expires_at or "—",
            "time": "",
            "is_active": False,
            "days_left": 0,
            "remaining_human": expires_at or "—",
        }



async def _measure_ping(host: str, port: int, timeout: float = 5.0) -> Optional[int]:
    """Измеряет задержку TCP-соединения с VPN-сервером в миллисекундах.
    DNS резолвится отдельно, чтобы измерять только сетевую задержку."""
    loop = asyncio.get_event_loop()
    ip = None
    # 1) Resolve DNS outside timing window
    try:
        infos = await asyncio.wait_for(loop.getaddrinfo(host, port), timeout=3.0)
        if infos:
            ip = infos[0][4][0]
    except Exception:
        pass
    if not ip:
        ip = host  # fallback: maybe already an IP
    # 2) Measure pure TCP connect (no DNS overhead)
    try:
        start = loop.time()
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(ip, port), timeout=timeout
        )
        writer.close()
        await writer.wait_closed()
        elapsed = loop.time() - start
        return int(elapsed * 1000)
    except (asyncio.TimeoutError, OSError, Exception):
        return None


_devices_cache: Dict[Any, Any] = {}


async def handle_devices(request: web.Request) -> web.Response:
    """GET /api/devices — сколько устройств подключено к каждому активному ключу и лимит
    (для карточки ключа в виде «Приложение»). Ответ кэшируется на 30 с на пользователя,
    чтобы открытие кабинета не нагружало панели."""
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    import time as _t
    now = _t.monotonic()
    cached = _devices_cache.get(telegram_id)
    if cached and now - cached[0] < 30:
        return web.json_response(cached[1])
    from database.db_keys import get_user_keys_for_display
    from database.requests import get_key_details_by_id
    from bot.services.device_management import get_devices_for_key

    async def one(k):
        try:
            full = get_key_details_by_id(k["id"])
            if not full or not full.get("panel_email"):
                return None
            r = await asyncio.wait_for(get_devices_for_key(full), timeout=6)
            return str(k["id"]), {"count": r.get("current_count", 0), "max": r.get("max_devices")}
        except Exception:
            return None

    keys = [k for k in get_user_keys_for_display(telegram_id) if k.get("is_active", 0) == 1][:10]
    found = await asyncio.gather(*[one(k) for k in keys])
    data = {"keys": dict(x for x in found if x)}
    if len(_devices_cache) > 2000:
        _devices_cache.clear()
    _devices_cache[telegram_id] = (now, data)
    return web.json_response(data)


_PING_CACHE: dict = {}
_PING_CACHE_TTL = 30.0


async def handle_ping(request: web.Request) -> web.Response:
    """GET /api/ping — задержка до VPN-сервера для каждого ключа."""
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    # Три TCP-замера на каждый сервер — не повторяем их чаще раза в 30 секунд.
    # Кэшируем только задержки: vpn_active зависит от IP запроса, его считаем всегда.
    now = time.monotonic()
    cache_key = (int(telegram_id), _is_trusted_app_request(request))
    cached = _PING_CACHE.get(cache_key)
    if cached and now - cached[0] < _PING_CACHE_TTL:
        data = cached[1]
        vpn_active = _get_client_ip(request) in await _get_known_vpn_server_ips()
        return web.json_response({**data, "vpn_active": vpn_active})

    try:
        from database.db_keys import get_user_keys_for_display
        from database.connection import get_connection

        keys = get_user_keys_for_display(telegram_id)
        server_ids = set(k.get("server_id") for k in keys if k.get("server_id"))

        pings = {}
        targets = {}
        detailed_targets = _is_trusted_app_request(request)
        conn = get_connection()
        try:
            for sid in server_ids:
                row = conn.execute(
                    "SELECT host, port FROM servers WHERE id=?", (sid,)
                ).fetchone()
                if row:
                    # Браузеру адреса не нужны — он только помечает ключи
                    # ожидающими ответа. Хосты отдаём доверенному приложению.
                    if detailed_targets:
                        targets[str(sid)] = {"host": row["host"], "port": row["port"]}
                    else:
                        targets[str(sid)] = None
                    # 3 замера, берём медиану для стабильности
                    samples = []
                    for _ in range(3):
                        s = await _measure_ping(row["host"], row["port"])
                        if s is not None:
                            samples.append(s)
                    if samples:
                        samples.sort()
                        pings[str(sid)] = samples[len(samples) // 2]  # median
                    else:
                        pings[str(sid)] = None
        finally:
            conn.close()

        # Если запрос пришёл с адреса нашего VPN-сервера, у пользователя включён VPN:
        # замер с устройства пошёл бы через туннель и показал бы не его реальную задержку.
        vpn_active = _get_client_ip(request) in await _get_known_vpn_server_ips()
        payload = {"pings": pings, "targets": targets}
        _PING_CACHE[cache_key] = (now, payload)
        if len(_PING_CACHE) > 5000:
            _PING_CACHE.clear()
        return web.json_response({**payload, "vpn_active": vpn_active})

    except Exception as e:
        logger.error(f"WebApp /api/ping error: {e}", exc_info=True)
        return web.json_response({"error": "internal_error"}, status=500)


async def handle_traffic_history(request: web.Request) -> web.Response:
    """GET /api/traffic-history?key_id=N&days=14 — график трафика по дням для приложения.

    Снапшоты в traffic_history накопительные (traffic_used на момент дня), поэтому
    для графика считаем дельту между соседними днями; сброс трафика при продлении
    даёт отрицательную дельту — показываем 0. Доступ только к своему ключу."""
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        key_id = int(request.query.get("key_id", "0"))
        days = max(1, min(90, int(request.query.get("days", "14"))))
    except ValueError:
        return web.json_response({"error": "invalid_params"}, status=400)
    from database.db_keys import get_key_details_for_user, get_key_traffic_history
    key = get_key_details_for_user(key_id, telegram_id)
    if not key:
        return web.json_response({"error": "not_found"}, status=404)
    try:
        history = get_key_traffic_history(key_id, days)
        rows = []
        prev = None
        for row in history:
            total = int(row.get("traffic_used_bytes") or 0)
            delta = total - prev if prev is not None else 0
            if delta < 0:
                delta = 0  # продление сбросило счётчик
            rows.append({"date": str(row.get("snapshot_date")), "bytes": delta, "total": total})
            prev = total
        traffic = _format_traffic(int(key.get("traffic_used") or 0), int(key.get("traffic_limit") or 0))
        return web.json_response({"ok": True, "key_id": key_id, "days": rows, "traffic": traffic})
    except Exception as e:
        logger.error(f"WebApp /api/traffic-history error: {e}", exc_info=True)
        return web.json_response({"error": "internal_error"}, status=500)


async def handle_key_inbounds(request: web.Request) -> web.Response:
    """GET /api/key/{key_id}/inbounds — детальный список отдельных
    подключений (inbound) ключа, сгруппированных по хосту, с реальным
    пингом каждого. Используется для разворачиваемого блока "Все
    подключения" в WebApp."""
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    # Детальный список пингует каждый inbound — ограничиваем частоту.
    if not _rl_allowed(f"inbounds:{telegram_id}", 60, 60):
        return web.json_response({"error": "rate_limited"}, status=429)

    try:
        key_id = int(request.match_info["key_id"])
    except (KeyError, ValueError):
        return web.json_response({"error": "invalid_key_id"}, status=400)

    from database.requests import get_key_details_for_user
    key = get_key_details_for_user(key_id, telegram_id)
    if not key:
        return web.json_response({"error": "not_found"}, status=404)

    try:
        from bot.services.vpn_api import get_client
        from bot.utils.inbound_links import build_connection_groups, add_ping_to_groups
        client = await get_client(key["server_id"])
        from bot.services.cdn import get_connection_links
        raw = await get_connection_links(client, key_id, key["sub_id"])
        groups = build_connection_groups(raw)  # v1.197: + AmneziaWG/WireGuard/TUIC (по лицензии)
        groups = await add_ping_to_groups(groups)
        vpn_active = _get_client_ip(request) in await _get_known_vpn_server_ips()
        return web.json_response({"groups": groups, "vpn_active": vpn_active})
    except Exception as e:
        logger.warning(f"handle_key_inbounds: ошибка для ключа {key_id}: {e}")
        return web.json_response({"error": "internal_error"}, status=500)


# v1.152 trial notice
def _trial_tariff_ids() -> set:
    ids = set()
    try:
        from database.requests import get_trial_tariff_id, get_groups_with_trial
        t = get_trial_tariff_id()
        if t:
            ids.add(int(t))
        for g in get_groups_with_trial():
            if g.get("trial_tariff_id"):
                ids.add(int(g["trial_tariff_id"]))
    except Exception:
        pass
    return ids


def _is_trial_key(key) -> bool:
    """Пробный ли ключ: по текущему пробному тарифу ИЛИ по метке 'trial' в заказе.

    Метка нужна, чтобы старые пробные ключи не выпадали из защиты после
    смены пробного тарифа админом (та же логика, что в v1.186 для выдачи).
    """
    try:
        tid = key.get("tariff_id")
        if tid and int(tid) in _trial_tariff_ids():
            return True
    except Exception:  # noqa: BLE001
        pass
    key_id = key.get("id")
    if not key_id:
        return False
    try:
        from database.connection import get_db
        with get_db() as conn:
            if conn.execute(
                "SELECT 1 FROM payments WHERE vpn_key_id = ? AND payment_type = 'trial' "
                "AND status = 'paid' LIMIT 1",
                (int(key_id),),
            ).fetchone():
                return True
            if conn.execute(
                "SELECT 1 FROM anonymous_purchases WHERE vpn_key_id = ? "
                "AND yookassa_payment_id = 'trial' AND status IN ('paid', 'claimed') LIMIT 1",
                (int(key_id),),
            ).fetchone():
                return True
    except Exception as e:  # noqa: BLE001
        logger.debug(f"_is_trial_key: не удалось проверить метку trial для ключа {key_id}: {e}")
    return False


async def handle_keys(request: web.Request) -> web.Response:
    """GET /api/keys — возвращает список ключей пользователя."""
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response(
            {"error": "unauthorized"}, status=401
        )

    try:
        from database.db_keys import get_user_keys_for_display

        keys = get_user_keys_for_display(telegram_id)
        result = []

        for key in keys:
            traffic = _format_traffic(
                key.get("traffic_used", 0), key.get("traffic_limit", 0)
            )
            expiry = _format_expiry(key.get("expires_at", ""))

            # Build real subscription URL from panel settings
            sub_url = None
            try:
                from bot.services.vpn_api import get_public_subscription_url_for_key
                sub_url = await get_public_subscription_url_for_key(key)
            except Exception:
                sub_url = None

            result.append({
                "id": key["id"],
                "name": key.get("display_name", f"Ключ #{key['id']}"),
                "server": key.get("server_name", "—"),
                "protocol": "VLESS",
                "traffic": traffic,
                "sub_id": key.get("sub_id"),
                "sub_url": sub_url,
                "server_id": key.get("server_id"),
                "expiry": expiry,
                "is_active": key.get("is_active", 0) == 1,
                "is_trial": _is_trial_key(key),
                "is_admin_granted": bool(key.get("is_admin_granted")),
                "is_premium": bool(key.get("is_premium")),
                "tariff_name": key.get("tariff_name"),
                "cdn": _cdn_key_info(key["id"], {"telegram_id": telegram_id}),
            })

        return web.json_response({"keys": result})

    except Exception as e:
        logger.error(f"WebApp /api/keys error: {e}", exc_info=True)
        return web.json_response(
            {"error": "internal_error"}, status=500
        )


async def handle_status(request: web.Request) -> web.Response:
    """GET /api/status — сводка по всем ключам пользователя."""
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response(
            {"error": "unauthorized"}, status=401
        )

    try:
        from database.db_keys import get_user_keys_for_display

        keys = get_user_keys_for_display(telegram_id)

        active_keys = [k for k in keys if k.get("is_active", 1) == 1]
        total_used = sum(k.get("traffic_used", 0) for k in keys)
        total_limit = sum(
            k.get("traffic_limit", 0)
            for k in keys
            if k.get("traffic_limit", 0) > 0
        )

        nearest_expiry = None
        for k in active_keys:
            exp = k.get("expires_at", "")
            if exp and (nearest_expiry is None or exp < nearest_expiry):
                nearest_expiry = exp

        nearest = _format_expiry(nearest_expiry) if nearest_expiry else None

        # Get bot username from the running bot instance (set at main.py startup)
        from bot.utils.runtime_state import get_bot_username
        bot_username = get_bot_username() or None

        # Проверка доступности пробной подписки
        trial_available = False
        try:
            from database.db_settings import is_trial_enabled, get_trial_tariff_id
            from database.db_users import has_used_trial
            trial_available = (
                is_trial_enabled()
                and get_trial_tariff_id() is not None
                and not has_used_trial(telegram_id)
            )
        except Exception:
            pass

        return web.json_response({
            "total_keys": len(keys),
            "active_keys": len(active_keys),
            "traffic_total_used": _format_traffic(total_used, 0)["used_human"],
            "nearest_expiry": nearest,
            "has_keys": len(keys) > 0,
            "bot_username": bot_username,
            "trial_available": trial_available,
            "app_view": _webapp_app_view(),
            "cosmic": _webapp_cosmic(),
        })

    except Exception as e:
        logger.error(f"WebApp /api/status error: {e}", exc_info=True)
        return web.json_response(
            {"error": "internal_error"}, status=500
        )


def _webapp_app_view() -> bool:
    try:
        from bot.services.main_screen import webapp_app_view_enabled
        return webapp_app_view_enabled()
    except Exception:
        return False


def _webapp_cosmic() -> bool:
    try:
        from bot.services.main_screen import webapp_cosmic_enabled
        return webapp_cosmic_enabled()
    except Exception:
        return False


async def handle_ai_consult(request: web.Request) -> web.Response:
    """POST /api/ai-consult — доверенный прокси к внутреннему AI-сервису.

    Браузер/WebApp никогда не видит SUPPORT_API_TOKEN и не может подставить
    чужой telegram_id — он всегда берётся из уже проверенного initData/token.
    Body JSON: {"message": "текст вопроса"}
    """
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    # Консультации тратят платные токены и поднимают админов — ограничиваем.
    if not _rl_allowed(f"aiconsult:{telegram_id}", 30, 3600):
        return web.json_response({"error": "rate_limited"}, status=429)
    _rl_record(f"aiconsult:{telegram_id}")
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    from bot.services.license import is_feature_available as _lic_ok
    if not _lic_ok("ai_assistant"):
        return web.json_response(
            {"error": "feature_unavailable", "message": "AI-помощник недоступен."}, status=403,
        )

    message = (data.get("message") or "").strip()
    image_base64 = data.get("image_base64")
    if not message and not image_base64:
        return web.json_response({"error": "empty_message"}, status=400)
    if len(message) > 2000:
        return web.json_response({"error": "message_too_long"}, status=400)
    if image_base64 and len(image_base64) > 11 * 1024 * 1024:  # ~8 МБ бинарных данных с запасом на base64-накладные расходы
        return web.json_response({"error": "image_too_large"}, status=400)

    import aiohttp
    from config import SUPPORT_API_TOKEN

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "http://127.0.0.1:8086/consult",
                json={"user_id": telegram_id, "message": message, "image_base64": image_base64,
                      "client": data.get("client") if data.get("client") in ("app", "app_play") else None},
                headers={"X-Support-Token": SUPPORT_API_TOKEN},
                timeout=aiohttp.ClientTimeout(total=40),
            ) as resp:
                if resp.status != 200:
                    logger.warning(f"AI consult proxy: upstream вернул {resp.status}")
                    return web.json_response({"error": "ai_unavailable"}, status=502)
                payload = await resp.json()

                if payload.get("escalate"):
                    try:
                        from aiogram import Bot
                        from config import BOT_TOKEN
                        from database.requests import get_or_create_user, create_support_thread, record_support_message
                        from bot.services.support import send_ai_escalation_to_admins
                        from bot.utils.text import escape_html

                        escalation_text = message or "[прислал скриншот]"
                        esc_user, _ = get_or_create_user(telegram_id)
                        esc_thread = create_support_thread(telegram_id, initiator_type="user")
                        if esc_thread:
                            record_support_message(
                                esc_thread["id"],
                                sender_type="user",
                                sender_telegram_id=telegram_id,
                                recipient_telegram_id=esc_thread.get("assigned_admin_id"),
                                text_html=escape_html(escalation_text),
                                media_type="text",
                                media_file_id=None,
                                source_chat_id=telegram_id,
                                source_message_id=0,
                            )
                            escalation_bot = Bot(token=BOT_TOKEN)
                            try:
                                await send_ai_escalation_to_admins(
                                    escalation_bot,
                                    thread=esc_thread,
                                    user=esc_user,
                                    question=escalation_text,
                                    ai_reply=payload.get("reply", ""),
                                )
                            finally:
                                await escalation_bot.session.close()
                        else:
                            logger.warning(f"WebApp AI escalation: не удалось создать тред для {telegram_id}")
                    except Exception as e:
                        logger.error(f"WebApp AI escalation error: {e}")

                return web.json_response(payload)
    except asyncio.TimeoutError:
        return web.json_response({"error": "ai_timeout"}, status=504)
    except Exception as e:
        logger.error(f"AI consult proxy error: {e}")
        return web.json_response({"error": "ai_unavailable"}, status=502)


async def handle_ai_feedback(request: web.Request) -> web.Response:
    """POST /api/ai-feedback — доверенный прокси к внутреннему AI-сервису
    для оценки 👍/👎 конкретного ответа AI.
    Body JSON: {"response_id": "...", "rating": "up" | "down"}
    """
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    response_id = (data.get("response_id") or "").strip()
    rating = (data.get("rating") or "").strip()
    if not response_id or rating not in ("up", "down"):
        return web.json_response({"error": "invalid_request"}, status=400)

    import aiohttp
    from config import SUPPORT_API_TOKEN

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "http://127.0.0.1:8086/feedback",
                json={"response_id": response_id, "rating": rating},
                headers={"X-Support-Token": SUPPORT_API_TOKEN},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status != 200:
                    return web.json_response({"error": "ai_unavailable"}, status=502)
                return web.json_response({"status": "ok"})
    except asyncio.TimeoutError:
        return web.json_response({"error": "ai_timeout"}, status=504)
    except Exception as e:
        logger.error(f"AI feedback proxy error: {e}")
        return web.json_response({"error": "ai_unavailable"}, status=502)


# ===== v1.322: AI-помощник на сайте =====

def _site_ai_identity(request: web.Request):
    """('client', telegram_id) для вошедшего через Telegram, иначе ('guest', None)."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if account_id:
        try:
            from database.requests import get_site_account_by_id
            account = get_site_account_by_id(account_id)
            tg = account.get("telegram_id") if account else None
            if tg:
                return "client", int(tg)
        except Exception as e:
            logger.debug(f"site-ai: не удалось определить аккаунт: {e}")
    return "guest", None


async def handle_site_ai_config(request: web.Request) -> web.Response:
    """GET /api/public/site-ai/config?page=shop|welcome — нужен ли виджет и с какими настройками."""
    from bot.services import site_ai
    page = "welcome" if request.query.get("page") == "welcome" else "shop"
    mode, _tg = _site_ai_identity(request)
    resp = web.json_response(site_ai.public_config(mode == "client", page))
    resp.headers["Cache-Control"] = "no-store"
    return resp


async def _site_ai_escalate_to_support(telegram_id: int, question: str, ai_reply: str) -> None:
    """Клиент с сайта: заводим обращение в поддержке, как и для Mini App."""
    try:
        from aiogram import Bot
        from config import BOT_TOKEN
        from database.requests import get_or_create_user, create_support_thread, record_support_message
        from bot.services.support import send_ai_escalation_to_admins
        from bot.utils.text import escape_html

        user, _ = get_or_create_user(telegram_id)
        thread = create_support_thread(telegram_id, initiator_type="user")
        if not thread:
            return
        record_support_message(
            thread["id"], sender_type="user", sender_telegram_id=telegram_id,
            recipient_telegram_id=thread.get("assigned_admin_id"), text_html=escape_html(question),
            media_type="text", media_file_id=None, source_chat_id=telegram_id, source_message_id=0,
        )
        bot = Bot(token=BOT_TOKEN)
        try:
            await send_ai_escalation_to_admins(bot, thread=thread, user=user, question=question, ai_reply=ai_reply)
        finally:
            await bot.session.close()
    except Exception as e:
        logger.error(f"site-ai escalation error: {e}")


async def handle_site_ai_ask(request: web.Request) -> web.Response:
    """POST /api/public/site-ai/ask — вопрос AI-помощнику с сайта.
    Body JSON: {"message": "..."}. Личность определяется только по cookie-сессии сайта."""
    from bot.services import site_ai
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    if not site_ai.is_active():
        return web.json_response({"error": "disabled"}, status=403)
    mode, tg = _site_ai_identity(request)
    if mode == "client" and not site_ai.mode_enabled("client"):
        mode, tg = "guest", None
    if not site_ai.mode_enabled(mode):
        return web.json_response({"error": "disabled"}, status=403)

    message = str(data.get("message") or "").strip()
    if not message:
        return web.json_response({"error": "empty_message"}, status=400)
    max_len = site_ai.get_int("msg_len")
    if len(message) > max_len:
        return web.json_response({"error": "message_too_long", "max": max_len}, status=400)

    sid = request.cookies.get("site_ai_sid") or ""
    new_sid = False
    if not re.fullmatch(r"[0-9a-f]{32}", sid):
        sid, new_sid = _secrets_mod.token_hex(16), True

    ip = _get_client_ip(request)
    busy = {"error": "rate_limited", "message": "Слишком много вопросов. Попробуйте позже."}
    if (not _rl_allowed(f"siteai-ip:{ip}", site_ai.get_int("ip_hour"), 3600)
            or not _rl_allowed(f"siteai-sid:{sid}", site_ai.get_int("session_day"), 86400)):
        return web.json_response(busy, status=429)
    if site_ai.daily_total_reached():
        return web.json_response({"error": "busy", "message": "Помощник сегодня занят. Попробуйте завтра или напишите в поддержку."}, status=429)
    _rl_record(f"siteai-ip:{ip}")
    _rl_record(f"siteai-sid:{sid}")
    site_ai.count_request()

    import aiohttp
    from config import SUPPORT_API_TOKEN
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "http://127.0.0.1:8086/consult_site",
                json={"mode": mode, "message": message, "session_id": sid, "user_id": tg},
                headers={"X-Support-Token": SUPPORT_API_TOKEN},
                timeout=aiohttp.ClientTimeout(total=45),
            ) as resp:
                if resp.status != 200:
                    logger.warning(f"site-ai: AI-сервис вернул {resp.status}")
                    return web.json_response({"error": "ai_unavailable", "message": "Помощник временно недоступен."}, status=502)
                payload = await resp.json()
    except asyncio.TimeoutError:
        return web.json_response({"error": "ai_timeout", "message": "Помощник отвечает слишком долго, попробуйте ещё раз."}, status=504)
    except Exception as e:
        logger.error(f"site-ai proxy error: {e}")
        return web.json_response({"error": "ai_unavailable", "message": "Помощник временно недоступен."}, status=502)

    if payload.get("escalate") and tg:
        asyncio.create_task(_site_ai_escalate_to_support(tg, message, payload.get("reply", "")))
    out = web.json_response({"reply": payload.get("reply", ""), "escalate": bool(payload.get("escalate")), "mode": mode})
    if new_sid:
        out.set_cookie("site_ai_sid", sid, max_age=7 * 86400, httponly=True, secure=True, samesite="Lax")
    return out


def _tariff_groups(tariffs: list) -> dict:
    """Группы тарифов для витрины и кабинета: {tariff_id: {group, group_order, short_name}}.
    Несколько групп в админке — как в боте (заголовок группы · лимит, название без хвоста-лимита);
    одна группа — делим по трафику (безлимит / N ГБ), если лимиты разные; иначе без групп."""
    from database.requests import get_groups_count, get_all_groups, get_tariffs_by_group
    from bot.utils.page_dynamic_data import _group_header, _limit_label, _clean_tariff_name
    from bot.utils.rich_view import _plain

    out = {}
    if get_groups_count() > 1:
        for order, group in enumerate(get_all_groups()):
            group_tariffs = get_tariffs_by_group(group["id"])
            if not group_tariffs:
                continue
            header = _plain(_group_header(group["name"]))
            limit = _limit_label(group_tariffs, group)
            for t in group_tariffs:
                out[int(t["id"])] = {
                    "group": f"{header} · {limit}" if limit else header, "group_order": order,
                    "short_name": _clean_tariff_name(t["name"]) if limit else t["name"],
                }
        return out
    limits = sorted({int(t.get("traffic_limit_gb") or 0) for t in tariffs}, key=lambda gb: (gb != 0, gb))
    if len(limits) < 2:
        return out
    for t in tariffs:
        gb = int(t.get("traffic_limit_gb") or 0)
        out[int(t["id"])] = {
            # название целиком: группа по трафику не знает про ежемесячный сброс, «ежемесячно» не теряем
            "group": "♾ Безлимит" if gb == 0 else f"{gb} ГБ", "group_order": limits.index(gb),
            "short_name": t["name"],
        }
    return out


def _with_groups(rows: list, tariffs: list) -> list:
    """Добавляет к строкам тарифов группу и упорядочивает по группам (внутри — как было)."""
    groups = _tariff_groups(tariffs)
    if not groups:
        return rows
    for row in rows:
        row.update(groups.get(int(row["id"]), {"group": "", "group_order": len(groups) + 1, "short_name": row["name"]}))
    return sorted(rows, key=lambda r: r["group_order"])


async def handle_tariffs_list(request: web.Request) -> web.Response:
    """GET /api/tariffs — список активных тарифов для экрана оплаты в WebApp.

    Опциональный query-параметр vpn_key_id: если передан (продление
    конкретного ключа), в ответе помечается его ТЕКУЩИЙ тариф (is_current),
    чтобы клиент не перепутал его с другим и случайно не понизил подписку.
    """
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    from database.db_tariffs import get_all_tariffs

    tariffs = get_all_tariffs(include_hidden=False)

    current_tariff_id = None
    vpn_key_id_raw = request.query.get("vpn_key_id")
    if vpn_key_id_raw:
        try:
            from database.requests import get_vpn_key_by_id, get_user_internal_id
            key_id = int(vpn_key_id_raw)
            key = get_vpn_key_by_id(key_id)
            owner_id = get_user_internal_id(telegram_id)
            # Чужой ключ не должен раскрывать тариф и отметку is_current.
            if key and owner_id and int(key.get("user_id") or 0) == int(owner_id):
                current_tariff_id = key.get("tariff_id")
        except (ValueError, TypeError):
            pass

    # v1.314: скидка активного промокода (в т.ч. совместной акции) — той же логикой, что и оплата
    promo_prices = {}
    try:
        from database.requests import get_user_internal_id
        _uid = get_user_internal_id(telegram_id)
        if _uid:
            from bot.services.site_promo import telegram_prices
            promo_prices = telegram_prices(_uid, tariffs)
    except Exception as e:
        logger.warning(f"tariffs promo preview failed: {e}")

    def _tariff_row(t):
        row = {
            "id": t["id"],
            "name": t["name"],
            "duration_days": t["duration_days"],
            "price_rub": float(t.get("price_rub") or 0),
            "traffic_limit_gb": t.get("traffic_limit_gb"),
            "cdn_gb": _tariff_cdn_gb(t["id"]),
            "is_current": current_tariff_id is not None and t["id"] == current_tariff_id,
        }
        pp = promo_prices.get(int(t["id"]))
        if pp:
            row["old_price_rub"] = row["price_rub"]
            row["price_rub"] = pp["final_rub"]
            row["promo_percent"] = pp["percent"]
        return row

    return web.json_response({"tariffs": _with_groups([_tariff_row(t) for t in tariffs], tariffs)})


async def handle_pay_create(request: web.Request) -> web.Response:
    """v1.329: оплата балансом в Mini App — повторное нажатие во время оформления
    (или сразу после успешной покупки) не создаёт второй заказ и второе списание."""
    telegram_id = _get_telegram_id(request)
    if telegram_id and not _rl_allowed(f"paycreate:{telegram_id}", 20, 3600):
        return web.json_response({"error": "rate_limited"}, status=429)
    if telegram_id:
        _rl_record(f"paycreate:{telegram_id}")
    try:
        data = await request.json()
    except Exception:
        data = {}
    if telegram_id and isinstance(data, dict) and data.get("payment_method") == "balance":
        return await _guarded_purchase(
            ("webapp_balance", telegram_id, str(data.get("tariff_id")), str(data.get("vpn_key_id") or 0)),
            _handle_pay_create_impl(request),
        )
    return await _handle_pay_create_impl(request)


async def _guarded_purchase(guard_key, coro) -> web.Response:
    """Выполняет покупку, если такая же не идёт прямо сейчас и не прошла только что (bot.services.user_locks)."""
    from bot.services.user_locks import try_begin_purchase, end_purchase
    if not try_begin_purchase(guard_key):
        coro.close()
        return web.json_response(
            {"error": "in_progress", "message": "Покупка уже оформляется, подождите несколько секунд."}, status=429,
        )
    done = False
    try:
        resp = await coro
        done = resp.status == 200 and b'"status": "paid"' in (resp.body or b"")
        return resp
    finally:
        end_purchase(guard_key, done)


def _request_platform(request: web.Request) -> str:
    """Платформа заказа/клиента из заголовков (web/android/android_tv/windows/ios/app)."""
    try:
        from bot.services.platforms import detect_request_platform
        return detect_request_platform(request)
    except Exception:  # noqa: BLE001
        return 'web'


def _mark_app_client(request: web.Request, user_id: int, order_id: Optional[str] = None) -> None:
    """Метка для админа, не проверка доступа: поддельный заголовок даст только лишнюю метку."""
    if request.headers.get("X-Eclipse-App") == "1":
        from database.db_payments import mark_app_client
        mark_app_client(user_id, order_id)
    platform = _request_platform(request)
    try:
        from bot.services.platforms import is_native_platform
        if is_native_platform(platform):
            from database.db_users import set_user_platform
            set_user_platform(user_id, platform, overwrite=True)
    except Exception as e:  # noqa: BLE001
        logger.debug(f"_mark_app_client: не удалось сохранить платформу: {e}")


async def _handle_pay_create_impl(request: web.Request) -> web.Response:
    """POST /api/pay/create — создаёт заказ на покупку нового ключа или
    продление существующего. По умолчанию — QR-платёж YooKassa; если
    передан payment_method="balance", списывает стоимость с личного
    баланса и завершает заказ сразу, без QR.
    Body JSON: {"tariff_id": int, "vpn_key_id": int | null, "payment_method": "yookassa_qr" | "balance"}
    """
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    tariff_id = data.get("tariff_id")
    vpn_key_id = data.get("vpn_key_id")
    payment_method = data.get("payment_method") or "yookassa_qr"
    if not tariff_id:
        return web.json_response({"error": "tariff_id_required"}, status=400)
    if payment_method not in ("yookassa_qr", "balance"):
        return web.json_response({"error": "invalid_payment_method"}, status=400)

    from database.requests import get_tariff_by_id, get_user_internal_id, create_pending_order, save_yookassa_payment_id
    from bot.services.promotions import prepare_order_pricing
    from bot.services.billing import create_yookassa_qr_payment

    tariff = get_tariff_by_id(int(tariff_id))
    if not _tariff_purchasable(tariff, vpn_key_id) or not _renewal_tariff_allowed(tariff, vpn_key_id):
        return web.json_response({"error": "tariff_not_found"}, status=404)

    user_id = get_user_internal_id(telegram_id)
    if not user_id:
        return web.json_response({"error": "user_not_found"}, status=404)

    if vpn_key_id:
        # v1.155: ключ должен принадлежать этому пользователю
        from database.requests import get_key_details_for_user
        try:
            _owned = get_key_details_for_user(int(vpn_key_id), telegram_id)
        except (TypeError, ValueError):
            return web.json_response({"error": "invalid_key"}, status=400)
        if not _owned:
            return web.json_response({"error": "key_not_found"}, status=404)

    action = "renewal" if vpn_key_id else "new_key"

    if payment_method == "balance":
        from database.requests import is_balance_payment_enabled as _bp_on
        if not _bp_on():
            return web.json_response({"error": "balance_payment_disabled"}, status=403)
        debited_cents = 0
        try:
            (_, order_id) = create_pending_order(
                user_id=user_id, tariff_id=tariff["id"], payment_type="balance",
                vpn_key_id=int(vpn_key_id) if vpn_key_id else None,
            )
            _mark_app_client(request, user_id, order_id)

            quote = prepare_order_pricing(
                order_id=order_id, user_id=user_id, tariff=tariff,
                payment_type="balance", action=action,
            )
            if not quote.get("ok"):
                return web.json_response(
                    {"error": "pricing_unavailable", "message": quote.get("unavailable_reason", "Оплата сейчас недоступна.")},
                    status=400,
                )

            if quote.get("is_free"):
                result = await _complete_webapp_order(order_id, quote_final_amount_cents=0, telegram_id=telegram_id)
                return web.json_response(result)

            from database.requests import get_user_balance
            current_balance = get_user_balance(user_id)
            if current_balance < quote["final_amount"]:
                return web.json_response({
                    "error": "insufficient_balance",
                    "message": "Недостаточно средств на балансе для этого тарифа.",
                    "balance_cents": current_balance,
                    "required_cents": quote["final_amount"],
                }, status=400)

            from bot.services.balance import debit_user_balance, credit_user_balance
            from database.requests import save_payment_balance_deduction
            debit = await debit_user_balance(
                user_id, quote["final_amount"],
                source="payment_balance", reason="Оплата тарифа с баланса (WebApp)",
                reference_type="payment_order", reference_id=order_id,
                metadata={"payment_type": "balance"},
            )
            if not debit.get("ok"):
                if debit.get("status") == "insufficient_funds":
                    return web.json_response({
                        "error": "insufficient_balance",
                        "message": "Недостаточно средств на балансе для этого тарифа.",
                        "balance_cents": debit.get("balance_before", 0),
                        "required_cents": quote["final_amount"],
                    }, status=400)
                return web.json_response({"error": "debit_failed", "message": "Не удалось списать баланс."}, status=502)
            debited_cents = int(quote["final_amount"])
            save_payment_balance_deduction(order_id, debited_cents)

            result = await _complete_webapp_order(
                order_id, quote_final_amount_cents=quote["final_amount"], telegram_id=telegram_id,
            )
            if result.get("status") != "paid":
                await credit_user_balance(
                    user_id, debited_cents, source="payment_balance_refund",
                    reason="Возврат: оплата тарифа не завершена",
                    reference_type="payment_order_refund", reference_id=order_id,
                )
                debited_cents = 0
            return web.json_response(result)
        except Exception as e:
            logger.error(f"WebApp pay/create (balance) error: {e}")
            if debited_cents:
                try:
                    from database.db_payments import is_order_already_paid
                    if not is_order_already_paid(order_id):
                        from bot.services.balance import credit_user_balance as _refund
                        await _refund(
                            user_id, debited_cents, source="payment_balance_refund",
                            reason="Возврат: ошибка при оплате тарифа",
                            reference_type="payment_order_refund", reference_id=order_id,
                        )
                except Exception as refund_err:
                    logger.error(f"WebApp balance refund failed for {order_id}: {refund_err}")
            return web.json_response({"error": "payment_creation_failed"}, status=502)

    try:
        (_, order_id) = create_pending_order(
            user_id=user_id, tariff_id=tariff["id"], payment_type="yookassa_qr",
            vpn_key_id=int(vpn_key_id) if vpn_key_id else None,
        )
        _mark_app_client(request, user_id, order_id)

        quote = prepare_order_pricing(
            order_id=order_id, user_id=user_id, tariff=tariff,
            payment_type="yookassa_qr", action=action,
        )
        if not quote.get("ok"):
            return web.json_response(
                {"error": "pricing_unavailable", "message": quote.get("unavailable_reason", "Оплата сейчас недоступна.")},
                status=400,
            )

        final_amount_rub = quote["final_amount"] / 100

        if quote.get("is_free"):
            result = await _complete_webapp_order(order_id, quote_final_amount_cents=0, telegram_id=telegram_id)
            return web.json_response(result)

        from aiogram import Bot
        from config import BOT_TOKEN

        pay_bot = Bot(token=BOT_TOKEN)
        try:
            bot_info = await pay_bot.get_me()
            description = _pub(tariff)
            yk_result = await create_yookassa_qr_payment(
                amount_rub=final_amount_rub, order_id=order_id, description=description,
                bot_name=bot_info.username,
            )
        finally:
            await pay_bot.session.close()

        save_yookassa_payment_id(order_id, yk_result["yookassa_payment_id"])
        # клиент мог закрыть приложение до оплаты: заказ всё равно завершится фоновой проверкой
        try:
            from database.requests import schedule_payment_auto_check
            schedule_payment_auto_check(order_id, "yookassa_qr", first_delay_seconds=30)
        except Exception as e:
            logger.error(f"Не удалось поставить заказ в очередь автопроверки {order_id}: {e}")

        qr_image_b64 = base64.b64encode(yk_result["qr_image_data"]).decode("ascii")
        qr_image_data_url = f"data:image/png;base64,{qr_image_b64}"

        return web.json_response({
            "order_id": order_id,
            "qr_image_url": qr_image_data_url,
            "qr_url": yk_result["qr_url"],
            "amount_rub": final_amount_rub,
        })
    except Exception as e:
        logger.error(f"WebApp pay/create error: {e}")
        return web.json_response({"error": "payment_creation_failed"}, status=502)


async def _complete_webapp_order(order_id: str, quote_final_amount_cents: int, telegram_id: int) -> dict:
    """Общая логика завершения оплаченного заказа — та же, что использует
    бот (process_payment_order + начисление рефералки), без Telegram-специфичного
    UI-финала (finalize_payment_ui), так как WebApp сам отрисовывает результат."""
    from aiogram import Bot
    from config import BOT_TOKEN
    from bot.services.billing import process_payment_order, _run_payment_post_actions

    complete_bot = Bot(token=BOT_TOKEN)
    try:
        success, text, order = await process_payment_order(order_id, bot=complete_bot, process_referrals=False)
        if success and order:
            await _run_payment_post_actions(
                order, bot=complete_bot,
                payment_type=("balance" if str(order.get("payment_type")) == "balance" else "yookassa_qr"),
                referral_amount=quote_final_amount_cents, balance_override_cents=0,
            )

            # Для НОВОГО ключа (не продления) after-payment создаётся только
            # черновик — сервер ещё не назначен. В обычном боте это доводится
            # через отдельный FSM-флоу выбора сервера (start_new_key_config),
            # который не переносится напрямую в статeless WebApp — поэтому
            # явно сообщаем клиенту, что нужно доделать настройку в чате бота.
            key_id = order.get("vpn_key_id")
            is_draft = False
            if key_id:
                from database.requests import get_key_details_for_user
                key = get_key_details_for_user(key_id, telegram_id)
                if key and not key.get("server_id"):
                    # Сервер выбирается автоматически — клиенту ничего доделывать не нужно
                    from bot.services.auto_provision import configure_draft_key
                    if await configure_draft_key(int(key_id), order_id):
                        key = get_key_details_for_user(key_id, telegram_id)
                    is_draft = not (key and key.get("server_id"))

            return {
                "status": "paid", "message": text, "is_draft": is_draft,
                "key_id": key_id, "new_key": order.get("_payment_action") == "new_key",
            }
        return {"status": "failed", "message": text}
    finally:
        await complete_bot.session.close()


# Адреса, с которых ЮKassa шлёт HTTP-уведомления (yookassa.ru/developers/using-api/webhooks)
_YOOKASSA_NETS = None


def _is_yookassa_ip(ip: str) -> bool:
    import ipaddress as _ip
    global _YOOKASSA_NETS
    if _YOOKASSA_NETS is None:
        _YOOKASSA_NETS = [_ip.ip_network(n) for n in (
            "185.71.76.0/27", "185.71.77.0/27", "77.75.153.0/25", "77.75.156.11/32",
            "77.75.156.35/32", "77.75.154.128/25", "2a02:5180::/32")]
    try:
        addr = _ip.ip_address(ip)
    except ValueError:
        return False
    return any(addr in n for n in _YOOKASSA_NETS)


async def handle_yookassa_notify(request: web.Request) -> web.Response:
    """HTTP-уведомление ЮKassa об оплате: заказ проверяется сразу, а не по расписанию.

    Содержимому уведомления не доверяем: из него берём только id платежа, статус бот
    сам запрашивает у ЮKassa (как автопроверка). Чужие адреса отклоняются."""
    ip = _get_client_ip(request)
    if not _is_yookassa_ip(ip):
        logger.warning("ЮKassa: уведомление с постороннего адреса %s отклонено", ip)
        return web.Response(status=403)
    try:
        data = await request.json()
    except Exception:
        return web.Response(status=400)
    payment_id = str(((data or {}).get("object") or {}).get("id") or "")[:64]
    if data.get("event") in ("payment.succeeded", "payment.canceled") and payment_id:
        asyncio.create_task(_yookassa_check_now(payment_id))
    return web.Response(status=200)  # ЮKassa ждёт быстрый ответ 200, иначе повторяет


async def _yookassa_check_now(payment_id: str) -> None:
    from database.requests import find_anonymous_purchase_by_yookassa_id, find_order_by_yookassa_id
    try:
        order = find_order_by_yookassa_id(payment_id)
        if order:
            if order.get("status") == "pending":
                from bot.services.payment_auto_check import check_order_now
                from bot.utils.runtime_state import get_bot_instance
                await check_order_now(get_bot_instance(), order["order_id"])
            return
        anon = find_anonymous_purchase_by_yookassa_id(payment_id)
        if anon and anon.get("status") == "pending":
            from bot.services.anonymous_purchase import check_and_complete_anonymous_payment
            await check_and_complete_anonymous_payment(anon["order_id"])
    except Exception as e:
        logger.error("ЮKassa: проверка платежа по уведомлению не удалась: %s", e, exc_info=True)


async def handle_balance_topup(request: web.Request) -> web.Response:
    """POST /api/balance/topup — заказ на пополнение личного баланса и QR ЮKassa.
    Та же схема, что в боте: заказ без тарифа и ключа, деньги зачисляет process_payment_order,
    статус проверяется обычным /api/pay/check. Body JSON: {"amount_rub": int}"""
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    if not _rl_allowed(f"topup:{telegram_id}", 20, 3600):
        return web.json_response({"error": "rate_limited", "message": "Слишком много попыток. Попробуйте позже."}, status=429)
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    from bot.handlers.user.payments.balance import MAX_TOPUP_AMOUNT_RUB, MIN_TOPUP_AMOUNT_RUB
    amount_rub = data.get("amount_rub") if isinstance(data, dict) else None
    if not isinstance(amount_rub, int) or isinstance(amount_rub, bool) or not MIN_TOPUP_AMOUNT_RUB <= amount_rub <= MAX_TOPUP_AMOUNT_RUB:
        return web.json_response({
            "error": "invalid_amount",
            "message": f"Сумма пополнения: от {MIN_TOPUP_AMOUNT_RUB} до {MAX_TOPUP_AMOUNT_RUB} ₽.",
        }, status=400)
    _rl_record(f"topup:{telegram_id}")

    from database.requests import create_pending_order, get_user_internal_id, save_yookassa_payment_id, schedule_payment_auto_check, is_yookassa_qr_configured
    from database.connection import get_db
    from bot.services.billing import create_yookassa_qr_payment
    from bot.utils.payment_text import topup_description

    if not is_yookassa_qr_configured():
        logger.warning("Пополнение баланса (сайт) недоступно: ЮKassa не настроена (telegram_id=%s)", telegram_id)
        return web.json_response({"error": "payment_not_configured", "message": "Пополнение баланса сейчас недоступно."}, status=503)

    user_id = get_user_internal_id(telegram_id)
    if not user_id:
        return web.json_response({"error": "user_not_found"}, status=404)
    _, order_id = create_pending_order(user_id=user_id, tariff_id=None, payment_type="yookassa_qr", vpn_key_id=None)
    _mark_app_client(request, user_id, order_id)
    with get_db() as conn:
        conn.execute("UPDATE payments SET final_amount_cents = ? WHERE order_id = ?", (amount_rub * 100, order_id))

    from aiogram import Bot
    from config import BOT_TOKEN
    pay_bot = Bot(token=BOT_TOKEN)
    try:
        bot_info = await pay_bot.get_me()
        result = await create_yookassa_qr_payment(
            amount_rub=amount_rub, order_id=order_id, description=topup_description(), bot_name=bot_info.username,
        )
    except Exception as e:
        logger.error(f"Не удалось создать платёж на пополнение баланса: {e}")
        return web.json_response({"error": "payment_creation_failed", "message": "Не удалось создать платёж."}, status=502)
    finally:
        await pay_bot.session.close()

    save_yookassa_payment_id(order_id, result["yookassa_payment_id"])
    # клиент мог закрыть приложение до оплаты: баланс всё равно зачислится фоновой проверкой
    try:
        schedule_payment_auto_check(order_id, "yookassa_qr", first_delay_seconds=30)
    except Exception as e:
        logger.error(f"Не удалось поставить пополнение в очередь автопроверки {order_id}: {e}")

    qr_b64 = base64.b64encode(result["qr_image_data"]).decode("ascii")
    return web.json_response({
        "order_id": order_id, "qr_url": result["qr_url"],
        "qr_image_url": f"data:image/png;base64,{qr_b64}", "amount_rub": amount_rub,
    })


async def handle_history(request: web.Request) -> web.Response:
    """GET /api/history — история платежей и движений баланса текущего клиента."""
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    from database.requests import get_user_internal_id
    from database.db_payments import get_user_payment_history
    from bot.utils.ru_format import format_rub

    user_id = get_user_internal_id(telegram_id)
    items = get_user_payment_history(user_id) if user_id else []
    for item in items:
        cents = item.pop("cents")
        item["amount_human"] = ("+" if cents > 0 else "−") + format_rub(abs(cents), cents=True)
        item["income"] = cents > 0
    return web.json_response({"items": items})


async def handle_pay_check(request: web.Request) -> web.Response:
    """POST /api/pay/check — проверяет статус YooKassa QR-платежа и завершает
    заказ (выдача/продление ключа), если оплата прошла.
    Body JSON: {"order_id": "..."}
    """
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    order_id = (data.get("order_id") or "").strip()
    if not order_id:
        return web.json_response({"error": "order_id_required"}, status=400)

    from database.requests import find_order_by_order_id, get_user_internal_id, is_order_already_paid
    from bot.services.billing import check_yookassa_payment_status

    order = find_order_by_order_id(order_id)
    if not order:
        return web.json_response({"error": "order_not_found"}, status=404)

    owner_user_id = get_user_internal_id(telegram_id)
    if not owner_user_id or int(order.get("user_id") or 0) != int(owner_user_id):
        # Не подтверждаем факт существования чужого заказа
        return web.json_response({"error": "order_not_found"}, status=404)

    if order.get("status") == "paid" or is_order_already_paid(order_id):
        return web.json_response({"status": "paid", "already_processed": True})

    payment_id = order.get("yookassa_payment_id")
    if not payment_id:
        return web.json_response({"status": "pending", "message": "Платёж ещё создаётся, попробуйте через пару секунд."})

    try:
        yk_status = await check_yookassa_payment_status(payment_id)
    except Exception as e:
        logger.error(f"WebApp YooKassa status check error: {e}")
        return web.json_response({"status": "pending", "message": "Не удалось проверить статус, попробуйте ещё раз."})

    if yk_status != "succeeded":
        status_map = {"pending": "pending", "waiting_for_capture": "pending", "canceled": "failed"}
        return web.json_response({"status": status_map.get(yk_status, "pending")})

    result = await _complete_webapp_order(order_id, int(order.get("final_amount_cents") or 0), telegram_id)
    return web.json_response(result)


# ============================================================================
# PUBLIC SHOP — покупка через обычный браузер, БЕЗ Telegram-авторизации.
# Для людей без доступа к Telegram/VPN, которым иначе не открыть Mini App.
# Оплата по полной цене (без промокодов/баланса — это только для аккаунтов
# в боте). После оплаты сразу выдаётся рабочий VPN-ключ + код привязки,
# которым потом можно забрать ключ под свой Telegram-аккаунт.
# ============================================================================

_PUBLIC_ORDER_ID_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def _generate_public_order_id() -> str:
    import secrets as _secrets
    return "pub" + "".join(_secrets.choice(_PUBLIC_ORDER_ID_ALPHABET) for _ in range(8))


_CACHED_APP_COMMIT: Optional[str] = None


def _get_cached_app_commit() -> str:
    """Короткий хеш git-коммита, с которым РЕАЛЬНО запущен этот процесс —
    вычисляется один раз при первом обращении и кэшируется на весь срок
    жизни процесса (не на каждый запрос — git rev-parse не бесплатный).

    Отдаётся заголовком X-App-Commit на страницах /shop и /welcome —
    позволяет за секунду проверить (curl -I или вкладка Network в
    браузере), совпадает ли версия, которая РЕАЛЬНО обслуживает
    запросы, с последним коммитом в git log. Если не совпадает — где-то
    работает другой, не перезапущенный процесс (см. `ps aux | grep
    python` — искать лишние копии main.py/webapp_main.py и т.п.)."""
    global _CACHED_APP_COMMIT
    if _CACHED_APP_COMMIT is None:
        from bot.utils.git_utils import get_current_commit
        _CACHED_APP_COMMIT = get_current_commit() or "unknown"
    return _CACHED_APP_COMMIT


def _serve_html_with_brand(filepath: str, title_format: str, header_format: str) -> web.Response:
    """Отдаёт HTML-файл с названием бренда, подставленным ПРЯМО НА СЕРВЕРЕ —
    в отличие от JS-подстановки через applyBrand() (она остаётся как
    подстраховка), здесь бренд уже правильный в самом первом байте ответа,
    поэтому браузер не успевает на долю секунды показать плейсхолдер
    "ECLIPSE Unlimited" до его замены — раньше это было заметно как
    мимолётное мигание чужого бренда.

    title_format / header_format — Python-шаблоны вида "{brand} · Личный кабинет" под
    оформление конкретного файла (title и h1 у index.html/shop.html
    отличаются по формату). Название бренда обязательно экранируется
    (html.escape) — это ввод админа, а не доверенная константа,
    подставлять его в HTML без экранирования небезопасно (риск XSS)."""
    import re

    if not os.path.exists(filepath):
        return web.Response(text="<h1>Template not found</h1>", status=404)

    with open(filepath, "r", encoding="utf-8") as f:
        content = f.read()

    from database.requests import get_effective_brand_name
    brand_name = get_effective_brand_name()
    if brand_name:
        safe_brand = _html_module.escape(brand_name, quote=False)
        content = re.sub(
            r'(<title id="pageTitle">).*?(</title>)',
            lambda m: m.group(1) + title_format.format(brand=safe_brand) + m.group(2),
            content, count=1,
        )
        content = re.sub(
            r'(<h1 id="brandHeader"[^>]*>).*?(</h1>)',
            lambda m: m.group(1) + header_format.format(brand=safe_brand) + m.group(2),
            content, count=1,
        )

    resp = web.Response(text=content, content_type="text/html")
    resp.headers['Cache-Control'] = 'no-store'
    resp.headers['X-App-Commit'] = _get_cached_app_commit()
    return resp


def _seo_head(path: str, title: str) -> str:
    """Теги для поисковиков и превью ссылок (Яндекс, Google, Telegram): описание, адрес страницы, картинка.
    Описание — настройка seo_description, иначе общее по названию бренда."""
    from database.requests import get_effective_brand_name, get_effective_webapp_url, get_setting
    brand = get_effective_brand_name() or "VPN"
    base = (get_effective_webapp_url() or "").rstrip("/")
    desc = (get_setting("seo_description", "") or "").strip() or (
        f"{brand} — быстрый и надёжный VPN. Подключение за минуту, оплата картой и СБП, "
        "работает на телефоне, компьютере и роутере. Управление в Telegram и в личном кабинете.")
    e = lambda v: _html_module.escape(v, quote=True)
    logo = "logo.png" if os.path.exists(os.path.join(_STATIC_DIR, "logo.png")) else "logo.default.png"
    tags = [f'<meta name="description" content="{e(desc)}">',
            '<meta property="og:type" content="website">',
            f'<meta property="og:site_name" content="{e(brand)}">',
            f'<meta property="og:title" content="{e(title)}">',
            f'<meta property="og:description" content="{e(desc)}">',
            '<meta name="twitter:card" content="summary">']
    if base:
        tags += [f'<link rel="canonical" href="{e(base + path)}">',
                 f'<meta property="og:url" content="{e(base + path)}">',
                 f'<meta property="og:image" content="{e(base + "/static/" + logo)}">']
    return "\n".join(tags) + "\n"


_VERIFICATION_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "site_verification")


async def handle_site_verification(request: web.Request) -> web.Response:
    """GET /yandex_XXXX.html, /googleXXXX.html — файл подтверждения прав на сайт для Яндекс Вебмастера
    и Google Search Console. Отдаётся, только если админ положил его в папку site_verification
    (иначе любой мог бы подтвердить права на чужой сайт)."""
    path = os.path.join(_VERIFICATION_DIR, request.match_info["name"])
    if not os.path.isfile(path):
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Content-Type": "text/html; charset=utf-8"})


async def handle_robots_txt(request: web.Request) -> web.Response:
    """GET /robots.txt — поисковикам открыты витрина и описание, закрыты личные и служебные адреса."""
    from database.requests import get_effective_webapp_url
    base = (get_effective_webapp_url() or "").rstrip("/")
    lines = ["User-agent: *", "Disallow: /api/", "Disallow: /happ-sub/", "Disallow: /import",
             "Disallow: /routing/", "Allow: /"]
    if base:
        lines.append(f"Sitemap: {base}/sitemap.xml")
    return web.Response(text="\n".join(lines) + "\n", content_type="text/plain")


_APP_LANDING_SITEMAP = (
    ("/app", "app_premium.html", "weekly", "0.9"),
    ("/app/phone", "app_phone_premium.html", "weekly", "0.8"),
    ("/app/tv", "app_tv_premium.html", "weekly", "0.7"),
    ("/app/windows", "app_windows_premium.html", "weekly", "0.8"),
)


def _sitemap_template_lastmod(template_name: str) -> Optional[str]:
    """Дата изменения шаблона в UTC — для lastmod в sitemap."""
    try:
        mtime = os.path.getmtime(os.path.join(_TEMPLATES_DIR, template_name))
    except OSError:
        return None
    return datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%d")


async def handle_sitemap_xml(request: web.Request) -> web.Response:
    """GET /sitemap.xml — публичные страницы сайта и лендинг приложений."""
    from database.requests import get_effective_webapp_url, is_welcome_page_enabled
    from bot.services import server_status
    base = (get_effective_webapp_url() or "").rstrip("/")
    paths = ["/shop"] + (["/welcome"] if is_welcome_page_enabled() else []) + (["/status"] if server_status.is_enabled() else [])
    urls = "".join(f"<url><loc>{_html_module.escape(base + p)}</loc></url>" for p in paths) if base else ""
    if base:
        for path, template, changefreq, priority in _APP_LANDING_SITEMAP:
            lastmod = _sitemap_template_lastmod(template)
            lastmod_tag = f"<lastmod>{lastmod}</lastmod>" if lastmod else ""
            urls += (
                f"<url><loc>{_html_module.escape(base + path)}</loc>{lastmod_tag}"
                f"<changefreq>{changefreq}</changefreq><priority>{priority}</priority></url>"
            )
    return web.Response(text='<?xml version="1.0" encoding="UTF-8"?>\n'
                        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n',
                        content_type="application/xml")


async def handle_shop_page(request: web.Request) -> web.Response:
    """GET /shop — публичная страница покупки, без Telegram."""
    shop_path = os.path.join(_TEMPLATES_DIR, "shop.html")
    resp = _serve_html_with_brand(
        shop_path,
        title_format="{brand} — премиальный VPN",
        header_format="{brand}",
    )

    from database.requests import get_effective_turnstile_site_key
    turnstile_site_key = get_effective_turnstile_site_key()
    if not turnstile_site_key:
        import logging
        logging.getLogger(__name__).warning(
            "TURNSTILE_SITE_KEY не задан в secrets.env — виджет Turnstile "
            "на /shop не будет работать. Получите site key в кабинете "
            "Cloudflare для домена этой инсталляции и добавьте его в secrets.env."
        )
    patched_body = resp.text.replace("{{TURNSTILE_SITE_KEY}}", turnstile_site_key)
    try:
        from bot.services.branding_mark import powered_by_html
        patched_body = patched_body.replace("{{POWERED_BY}}", powered_by_html())
    except Exception:
        patched_body = patched_body.replace("{{POWERED_BY}}", "")
    from database.requests import get_effective_brand_name as _gbn
    patched_body = patched_body.replace("</head>", _seo_head("/shop", f"{_gbn() or 'VPN'} — премиальный VPN") + "</head>", 1)
    from bot.utils.static_version import version_static_urls
    patched_body = version_static_urls(patched_body, _STATIC_DIR)
    new_resp = web.Response(text=patched_body, content_type="text/html")
    for hk, hv in resp.headers.items():
        if hk.lower() not in ("content-type", "content-length"):
            new_resp.headers[hk] = hv
    for ck, morsel in resp.cookies.items():
        new_resp.cookies[ck] = morsel
    resp = new_resp

    ref_code = request.query.get("ref")
    if ref_code and not request.cookies.get("site_ref_code"):
        # Сохраняем НАВСЕГДА (пока не истечёт) на первый заход по такой
        # ссылке — не перезаписываем, если человек уже пришёл по ЧУЖОЙ
        # реферальной ссылке ранее (первый код должен быть финальным).
        resp.set_cookie(
            "site_ref_code", ref_code.strip(),
            max_age=60 * 60 * 24 * 30, httponly=True, secure=True, samesite="Lax",
        )

    # v1.314: ссылка совместной акции /shop?promo=КОД — код запоминаем в браузере
    promo_param = (request.query.get("promo") or "").strip()
    if promo_param:
        try:
            from bot.services import site_promo as _sp
            _chk = _sp.validate_code(promo_param)
            if _chk["ok"]:
                _code = _chk["promo"]["code"]
                if request.cookies.get(_sp.SITE_PROMO_COOKIE) != _code:
                    from database.db_collabs import record_site_visit
                    record_site_visit(int(_chk["promo"]["id"]), _code)
                resp.set_cookie(
                    _sp.SITE_PROMO_COOKIE, _code,
                    max_age=_sp.SITE_PROMO_MAX_AGE, httponly=True, secure=True, samesite="Lax",
                )
        except Exception as e:
            logger.warning(f"shop promo link failed: {e}")
    return resp


async def handle_public_promo_info(request: web.Request) -> web.Response:
    """GET /api/public/promo — баннер акции для сайта (по сохранённому в браузере промокоду)."""
    from bot.services import site_promo as _sp
    code = request.cookies.get(_sp.SITE_PROMO_COOKIE)
    info = _sp.banner(code) if code else None
    return web.json_response({"ok": True, "promo": info})


async def handle_public_promo_apply(request: web.Request) -> web.Response:
    """POST /api/public/promo/apply — ввод промокода на сайте. Body JSON: {"code": "..."}"""
    _ip = _get_client_ip(request)
    if not _rl_allowed(f"promo-apply:{_ip}", 20, 600):
        return web.json_response({"ok": False, "message": "Слишком много попыток. Попробуйте позже."}, status=429)
    _rl_record(f"promo-apply:{_ip}")
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"ok": False, "message": "Некорректный запрос."}, status=400)
    from bot.services import site_promo as _sp
    chk = _sp.validate_code(data.get("code"))
    if not chk["ok"]:
        return web.json_response({"ok": False, "message": chk["reason"]}, status=400)
    code = chk["promo"]["code"]
    if request.cookies.get(_sp.SITE_PROMO_COOKIE) != code:
        from database.db_collabs import record_site_visit
        record_site_visit(int(chk["promo"]["id"]), code)
    resp = web.json_response({"ok": True, "promo": _sp.banner(code)})
    resp.set_cookie(
        _sp.SITE_PROMO_COOKIE, code,
        max_age=_sp.SITE_PROMO_MAX_AGE, httponly=True, secure=True, samesite="Lax",
    )
    return resp


async def handle_public_promo_clear(request: web.Request) -> web.Response:
    """POST /api/public/promo/clear — убрать сохранённый промокод."""
    from bot.services import site_promo as _sp
    resp = web.json_response({"ok": True})
    resp.del_cookie(_sp.SITE_PROMO_COOKIE)
    return resp


async def handle_welcome_page(request: web.Request) -> web.Response:
    """GET /welcome — публичная страница-витрина для новых (ещё не
    подключившихся) посетителей: описание сервиса + актуальные тарифы,
    без входа в бота и без Telegram initData. Полностью анонимная,
    в отличие от /shop.

    Управляется тогглом is_welcome_page_enabled() — выключена по
    умолчанию, пока админ явно не включит её."""
    from database.requests import is_welcome_page_enabled, get_welcome_template_id, WELCOME_TEMPLATES
    if not is_welcome_page_enabled():
        return web.Response(text="404: Not Found", status=404)

    template_id = get_welcome_template_id()
    filename = WELCOME_TEMPLATES[template_id]['file']
    welcome_path = os.path.join(_TEMPLATES_DIR, filename)
    if os.path.exists(welcome_path):
        from database.requests import get_effective_brand_name
        with open(welcome_path, encoding="utf-8") as f:
            page = f.read()
        title = f"{get_effective_brand_name() or 'VPN'} — быстрый и надёжный VPN"
        page = page.replace("<title>Загрузка…</title>", f"<title>{_html_module.escape(title)}</title>", 1)
        page = page.replace("</head>", _seo_head("/welcome", title) + "</head>", 1)
        resp = web.Response(text=page, content_type="text/html")
        # Без этого браузер кэширует /welcome по URL и продолжает
        # показывать старый шаблон даже после того, как админ выбрал
        # другой в настройках — адрес-то не меняется, а разные шаблоны
        # это разные файлы на сервере.
        resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate'
        resp.headers['Pragma'] = 'no-cache'
        return resp
    return web.Response(text="<h1>Welcome template not found</h1>", status=404)


# ============================================================================
# Демо-страница всех тем и шаблонов (/themes) — только для админа, по токену.
# Токен хранится в настройках (themes_demo_token) и показывается в админке
# бота: Настройки → Интеграции → Сайт и витрина → «Демо всех тем».
# ============================================================================

def _themes_demo_token_ok(token: Optional[str]) -> bool:
    """Проверяет токен демо-страницы /themes. Пустой токен в настройках =
    страница ещё не активирована из админки — доступ закрыт всем."""
    if not token:
        return False
    from database.requests import get_themes_demo_token
    expected = get_themes_demo_token()
    return bool(expected) and hmac.compare_digest(expected, token)


async def handle_themes_demo_page(request: web.Request) -> web.Response:
    """GET /themes?token=… — демо-страница: живой предпросмотр всех тем
    витрины, кабинета, шаблонов /welcome и готовых стилей сайта с возможностью
    применить любой из них. Без действительного токена притворяется 404."""
    token = request.query.get("token", "")
    if not _themes_demo_token_ok(token):
        return web.Response(text="404: Not Found", status=404)

    from database.requests import (
        SHOP_THEMES, CABINET_THEMES, WELCOME_TEMPLATES, SITE_STYLES,
        get_shop_theme_id, get_cabinet_theme_id, get_welcome_template_id,
        get_site_style_id, get_effective_brand_name,
    )
    payload = {
        "brand": get_effective_brand_name() or "VPN",
        "token": token,
        "shop_themes": [{"id": tid, "label": t["label"], "description": t["description"]} for tid, t in SHOP_THEMES.items()],
        "cabinet_themes": [{"id": tid, "label": t["label"], "description": t["description"]} for tid, t in CABINET_THEMES.items()],
        "welcome_templates": [{"id": tid, "label": t["label"], "description": t["description"]} for tid, t in WELCOME_TEMPLATES.items()],
        "site_styles": [{"id": sid, "label": s["label"], "description": s["description"],
                         "shop": s["shop"], "cabinet": s["cabinet"], "cosmic": bool(s.get("cosmic"))}
                        for sid, s in SITE_STYLES.items()],
        "current": {
            "shop": get_shop_theme_id(),
            "cabinet": get_cabinet_theme_id(),
            "welcome": get_welcome_template_id(),
            "style": get_site_style_id(),
            "cosmic": _webapp_cosmic(),
        },
    }
    path = os.path.join(_TEMPLATES_DIR, "themes.html")
    if not os.path.exists(path):
        return web.Response(text="<h1>Themes template not found</h1>", status=404)
    with open(path, encoding="utf-8") as f:
        page = f.read()
    page = page.replace("/*__DATA__*/null", json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c"), 1)
    resp = web.Response(text=page, content_type="text/html")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


async def handle_themes_welcome_preview(request: web.Request) -> web.Response:
    """GET /themes/welcome/{tpl_id}?token=… — предпросмотр конкретного шаблона
    /welcome независимо от того, какой шаблон выбран и включена ли страница."""
    if not _themes_demo_token_ok(request.query.get("token", "")):
        return web.Response(text="404: Not Found", status=404)
    from database.requests import WELCOME_TEMPLATES, get_effective_brand_name
    tpl_id = request.match_info.get("tpl_id", "")
    if tpl_id not in WELCOME_TEMPLATES:
        return web.Response(text="404: Not Found", status=404)
    path = os.path.join(_TEMPLATES_DIR, WELCOME_TEMPLATES[tpl_id]["file"])
    if not os.path.exists(path):
        return web.Response(text="404: Not Found", status=404)
    with open(path, encoding="utf-8") as f:
        page = f.read()
    title = f"{get_effective_brand_name() or 'VPN'} — быстрый и надёжный VPN"
    page = page.replace("<title>Загрузка…</title>", f"<title>{_html_module.escape(title)}</title>", 1)
    resp = web.Response(text=page, content_type="text/html")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


async def handle_themes_apply(request: web.Request) -> web.Response:
    """POST /api/admin/themes/apply — применяет тему/шаблон/готовый стиль
    с демо-страницы /themes. Авторизация — тот же токен демо-страницы.
    Body: {"token": …, "site_style_id": …} ИЛИ {"token": …, "shop_theme_id": …,
    "cabinet_theme_id": …, "cosmic": true/false, "welcome_template_id": …}
    (пустые поля не меняются)."""
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except Exception:
        return web.json_response({"error": "bad_request"}, status=400)
    if not _themes_demo_token_ok(str(data.get("token", ""))):
        return web.json_response({"error": "forbidden"}, status=403)

    from database.requests import (
        SHOP_THEMES, CABINET_THEMES, WELCOME_TEMPLATES, SITE_STYLES,
        set_shop_theme_id, set_cabinet_theme_id, set_welcome_template_id,
        set_site_style, set_setting,
        get_shop_theme_id, get_cabinet_theme_id, get_welcome_template_id,
        get_site_style_id,
    )
    try:
        style_id = str(data.get("site_style_id") or "")
        if style_id:
            if style_id not in SITE_STYLES:
                raise ValueError(f"Неизвестный стиль: {style_id}")
            set_site_style(style_id)
        else:
            shop = str(data.get("shop_theme_id") or "")
            cabinet = str(data.get("cabinet_theme_id") or "")
            welcome = str(data.get("welcome_template_id") or "")
            cosmic = data.get("cosmic")
            if shop:
                if shop not in SHOP_THEMES:
                    raise ValueError(f"Неизвестная тема витрины: {shop}")
                set_shop_theme_id(shop)
            if cabinet:
                if cabinet not in CABINET_THEMES:
                    raise ValueError(f"Неизвестная тема кабинета: {cabinet}")
                set_cabinet_theme_id(cabinet)
            if cosmic is not None:
                set_setting("webapp_cosmic", "1" if cosmic else "0")
            if welcome:
                if welcome not in WELCOME_TEMPLATES:
                    raise ValueError(f"Неизвестный шаблон витрины: {welcome}")
                set_welcome_template_id(welcome)
    except ValueError as e:
        return web.json_response({"error": "unknown_id", "message": str(e)}, status=400)

    return web.json_response({
        "ok": True,
        "current": {
            "shop": get_shop_theme_id(),
            "cabinet": get_cabinet_theme_id(),
            "welcome": get_welcome_template_id(),
            "style": get_site_style_id(),
            "cosmic": _webapp_cosmic(),
        },
    })


async def handle_status_page(request: web.Request) -> web.Response:
    """GET /status — публичная страница статуса серверов (без адресов серверов).
    Выключена по умолчанию: пока админ не включит, отдаёт 404."""
    from bot.services import server_status
    if not server_status.is_enabled():
        return web.Response(text="404: Not Found", status=404)
    return _serve_html_with_brand(
        os.path.join(_TEMPLATES_DIR, "status.html"),
        title_format="{brand} — статус серверов",
        header_format="{brand} — статус серверов",
    )


async def handle_public_status(request: web.Request) -> web.Response:
    """GET /api/public/status — названия серверов, работает/нет и пинг. Без IP."""
    from bot.services import server_status
    if not server_status.is_enabled():
        return web.json_response({"error": "not_found"}, status=404)
    try:
        data = server_status.collect()
    except Exception:
        return web.json_response({"error": "unavailable"}, status=503)
    resp = web.json_response(data)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _client_update_dir() -> str:
    """Папка не в git: файлы загружаются на сервер отдельно и переживают обновления бота."""
    from bot.utils.git_utils import get_project_root
    return os.path.join(get_project_root(), "client_update")


async def handle_client_update_info(request: web.Request) -> web.Response:
    """GET /api/public/client-update — последняя версия клиента; 404, если раздача не настроена."""
    try:
        with open(os.path.join(_client_update_dir(), "latest.json"), encoding="utf-8") as f:
            return web.json_response(json.load(f))
    except (OSError, ValueError):
        return web.json_response({"error": "not_configured"}, status=404)


async def handle_tv_update_info(request: web.Request) -> web.Response:
    """GET /api/public/tv-update — последняя версия Android TV приложения."""
    try:
        with open(os.path.join(_client_update_dir(), "tv-latest.json"), encoding="utf-8") as f:
            return web.json_response(json.load(f))
    except (OSError, ValueError):
        return web.json_response({"error": "not_configured"}, status=404)


_WINDOWS_RELEASE_CACHE: Dict[str, Any] = {"at": 0.0, "data": None}
_WINDOWS_RELEASE_REPO = "pomah7878-bot/ECLIPSE_VPN_Windows"


async def handle_windows_update_info(request: web.Request) -> web.Response:
    """GET /api/public/windows-update — последний релиз Windows с кэшем.

    GitHub API ограничивает анонимные запросы по IP, поэтому читаем обычную
    страницу релиза и её expanded_assets: там есть имя файла, размер и SHA-256.
    Ответ кэшируется, при сбое отдаётся последний успешный снимок.
    """
    now = asyncio.get_running_loop().time()
    cached = _WINDOWS_RELEASE_CACHE.get("data")
    if cached and now - float(_WINDOWS_RELEASE_CACHE.get("at") or 0) < 600:
        return web.json_response(cached)

    import aiohttp
    timeout = aiohttp.ClientTimeout(total=20)
    headers = {"User-Agent": "ECLIPSE-Unlimited-Site"}
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(
                f"https://github.com/{_WINDOWS_RELEASE_REPO}/releases/latest",
                allow_redirects=True,
            ) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"GitHub release HTTP {resp.status}")
                final_url = str(resp.url)
                page = await resp.text()

        tag_match = re.search(r"/releases/tag/([^/?#]+)", final_url)
        if not tag_match:
            raise RuntimeError("release tag not found")
        tag = tag_match.group(1)

        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(
                f"https://github.com/{_WINDOWS_RELEASE_REPO}/releases/expanded_assets/{tag}"
            ) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"GitHub assets HTTP {resp.status}")
                assets_html = await resp.text()

            href_match = re.search(
                r'href="(/[^"]+/releases/download/[^"]+/[^"]+\.exe)"', assets_html
            )
            if not href_match:
                raise RuntimeError("installer asset not found")
            href = href_match.group(1)
            name = href.rsplit("/", 1)[-1]
            digest_match = re.search(r"sha256:([a-f0-9]{64})", assets_html, re.I)
            if not digest_match:
                raise RuntimeError("asset digest not found")

            size = 0
            download_url = "https://github.com" + href
            try:
                async with session.head(download_url, allow_redirects=True) as head:
                    size = int(head.headers.get("Content-Length") or 0)
            except Exception:
                pass
            if not size:
                size_match = re.search(r">([\d.]+)\s*MB<", assets_html)
                if size_match:
                    size = int(float(size_match.group(1)) * 1048576)

        data = {
            "ok": True,
            "tag_name": tag,
            "version": tag.lstrip("v"),
            "name": name,
            "size": size,
            "sha256": digest_match.group(1).lower(),
            "download_url": download_url,
            "release_url": final_url,
        }
        _WINDOWS_RELEASE_CACHE["data"] = data
        _WINDOWS_RELEASE_CACHE["at"] = now
        # Дисковый кэш: если GitHub временно недоступен/лимитирует запросы,
        # Windows-клиент всё равно получит последнюю известную версию.
        try:
            cache_path = Path(_client_update_dir()) / "windows-latest.json"
            tmp = cache_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(cache_path)
        except Exception as cache_err:  # noqa: BLE001
            logger.debug("Windows update cache write: %s", cache_err)
        return web.json_response(data)
    except Exception as e:
        logger.warning(f"Windows update info: {e}")
        if cached:
            return web.json_response(cached)
        try:
            cache_path = Path(_client_update_dir()) / "windows-latest.json"
            if cache_path.exists():
                return web.json_response(json.loads(cache_path.read_text(encoding="utf-8")))
        except Exception as cache_err:  # noqa: BLE001
            logger.debug("Windows update cache read: %s", cache_err)
        return web.json_response({"ok": False, "error": "unavailable"}, status=503)


async def handle_client_update_file(request: web.Request) -> web.StreamResponse:
    """GET /client-update/client.apk — файл обновления."""
    path = os.path.join(_client_update_dir(), "client.apk")
    if not os.path.isfile(path):
        return web.json_response({"error": "not_configured"}, status=404)
    return web.FileResponse(path, headers={"Content-Type": "application/vnd.android.package-archive"})


async def handle_tv_update_file(request: web.Request) -> web.StreamResponse:
    """GET /client-update/tv.apk — APK отдельного приложения для Android TV."""
    path = os.path.join(_client_update_dir(), "tv.apk")
    if not os.path.isfile(path):
        return web.json_response({"error": "not_configured"}, status=404)
    return web.FileResponse(path, headers={"Content-Type": "application/vnd.android.package-archive"})


async def handle_public_site_info(request: web.Request) -> web.Response:
    """GET /api/public/site-info — базовая информация о сервисе, полностью
    без авторизации: название бренда, юзернейм бота, ссылка на новостной
    канал (если настроен). Используется публичными страницами (например
    /welcome, /, /shop), чтобы не хардкодить эти данные в HTML — они
    берутся из настроек текущей инсталляции, как и везде в остальном боте."""
    from database.requests import (
        get_effective_brand_name, get_cabinet_theme_id, get_shop_theme_id, get_marketing_channel_id,
        is_site_auth_method_enabled, get_zvonok_public_key, get_zvonok_campaign_id,
        is_cabinet_import_app_enabled,
    )
    from bot.services.license import is_feature_available

    bot_username = await _resolve_bot_username_for_webapp()

    channel_id = get_marketing_channel_id()
    channel_url = f"https://t.me/{channel_id.lstrip('@')}" if channel_id else None

    from bot.services.email_sender import is_email_configured

    phone_login_enabled = (
        is_site_auth_method_enabled('phone')
        and bool(get_zvonok_public_key())
        and bool(get_zvonok_campaign_id())
    )

    resp = web.json_response({
        "brand_name": get_effective_brand_name(),
        "bot_username": bot_username,
        "cabinet_theme_id": get_cabinet_theme_id(),
        "shop_theme_id": get_shop_theme_id(),
        "cosmic": _webapp_cosmic(),
        "news_channel_url": channel_url,
        "code_login_enabled": is_site_auth_method_enabled('code'),
        "phone_login_enabled": phone_login_enabled,
        "email_login_enabled": is_site_auth_method_enabled('email') and is_email_configured(),
        # Смена почты не включает вход по ней: нужен только настроенный SMTP
        "email_change_enabled": is_email_configured(),
        # Кнопки импорта в Happ/INCY/Karing — платная функция (см.
        # bot/services/license.py, GATED_FEATURES["app_import"]). Раньше
        # веб-кабинет (/ и /shop) показывал эти кнопки ВСЕГДА, когда у ключа
        # есть sub_url, независимо от лицензии — по клику пользователь
        # просто утыкался в страницу "функция недоступна" на /import.
        # Явно передаём статус фичи, чтобы фронтенд не показывал нерабочие
        # кнопки вообще, если она не куплена/выключена админом.
        "app_import_enabled": is_feature_available("app_import"),
        # Помимо общей лицензионной фичи выше, админ КОНКРЕТНОЙ установки
        # может независимо скрыть кнопку под каждое отдельное приложение
        # (например, показывать Happ и INCY, но не Karing) — см.
        # database/db_settings.py, is_cabinet_import_app_enabled().
        "happ_import_enabled": is_cabinet_import_app_enabled("happ"),
        "incy_import_enabled": is_cabinet_import_app_enabled("incy"),
        "karing_import_enabled": is_cabinet_import_app_enabled("karing"),
    })
    resp.headers['Cache-Control'] = 'no-store'
    return resp


async def _resolve_bot_username_for_webapp() -> str:
    """Юзернейм бота — тот же паттерн, что и в handle_public_site_info,
    вынесен отдельно, чтобы использовать и в handle_happ_subscription."""
    from bot.utils.runtime_state import get_bot_username
    return get_bot_username()


def _build_renew_link(key: Dict[str, Any], webapp_url: str, bot_username: str) -> Optional[str]:
    """Ссылка на кнопке продления в Happ (sub-expire-button-link /
    sub-info-button-link).

    Предпочитает сайт: если есть домен и telegram_id владельца ключа —
    генерирует одноразовый код входа (тот же безопасный механизм, что и
    кнопка «Управлять на сайте» в боте) и ведёт сразу на
    {домен}/shop?code=...&key_id=... — клиент попадает в свой личный
    кабинет УЖЕ авторизованным, сразу на нужном ключе, без Telegram.

    Если сайт не настроен или у ключа нет telegram_id (гостевая покупка
    без привязки к боту) — используется прежний способ: диплинк в
    Telegram-бота (?start=renew_{id})."""
    key_id = key.get("id")
    telegram_id = key.get("telegram_id")

    if webapp_url and telegram_id and key_id:
        # Без кода входа: ссылка подписки часто попадает в чужие руки, а заголовок
        # ответа /happ-sub читается без авторизации. Клиент входит на сайт обычным способом.
        return f"{webapp_url.rstrip('/')}/shop?key_id={key_id}"

    if bot_username and key_id:
        return f"https://t.me/{bot_username}?start=renew_{key_id}"

    return None


async def _trial_device_guard(request: web.Request, key: Dict[str, Any]):
    """v1.190: один пробный ключ на устройство. Возвращает готовый ответ для заблокированного
    ключа или None. Любая ошибка = None (подписка не должна ломаться из-за этой проверки)."""
    from bot.services import trial_device as td

    if not td.guard_enabled() or not _is_trial_key(key):
        return None
    key_id, user_id = key.get("id"), key.get("user_id")
    if not key_id or not user_id:
        return None

    device = td.extract_device(request)
    hwid_hash = device["hash"] if device else None

    if td.is_key_blocked(key_id):
        td.touch_block(key_id)
    elif not hwid_hash:
        # Клиент не прислал настоящий идентификатор устройства — проверять нечего.
        return None
    else:
        res = td.check_and_register(
            hwid_hash,
            key_id,
            user_id,
            client=device["client"],
            device_label=device["label"],
        )
        # Пробник реально используется с этого устройства: помечаем его в
        # едином реестре, чтобы второй пробник с него не выдали даже на
        # новый аккаунт (из приложения, где есть HWID).
        try:
            if res["status"] != "allowed":
                from bot.services import trial_guard
                trial_guard.bind_device_to_trial(key, hwid_hash, device["client"])
        except Exception as bind_err:  # noqa: BLE001
            logger.debug(f"trial_device_guard: не удалось привязать устройство к реестру: {bind_err}")
        if res["status"] != "duplicate":
            return None
        created = td.block_key(
            key_id,
            hwid_hash,
            user_id,
            res.get("owner_user_id"),
            client=device["client"],
            device_label=device["label"],
        )
        logger.warning(
            f"trial_device_guard: пробный ключ {key_id} (user {user_id}) заблокирован — устройство "
            f"{device['client_label']} уже использовало пробник (user {res.get('owner_user_id')})"
        )
        if created:
            try:
                from bot.utils.runtime_state import get_bot_instance
                from config import ADMIN_IDS
                bot_instance = get_bot_instance()
                if bot_instance:
                    for admin_id in ADMIN_IDS:
                        try:
                            from bot.utils.notify_kb import with_home
                            await bot_instance.send_message(
                                admin_id,
                                f"⚠️ Повторный пробник на том же устройстве: ключ #{key_id} заблокирован.\n"
                                f"📱 {_html_module.escape(device['label'] or device['client_label'])}\n"
                                f"Список и исключения: /trial_devices",
                                reply_markup=with_home(),
                            )
                        except Exception:
                            pass
            except Exception as notify_err:
                logger.debug(f"trial_device_guard: уведомление не отправлено: {notify_err}")

    from database.requests import get_effective_brand_name, get_effective_webapp_url
    headers = {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"}
    brand = get_effective_brand_name()
    if brand:
        headers["profile-title"] = brand[:25]
    headers["subscription-userinfo"] = "upload=0;download=0;total=0;expire=1"
    headers["sub-info-text"] = "Пробный период на этом устройстве уже использован. Оформите подписку, чтобы продолжить."
    link = _build_renew_link(key, (get_effective_webapp_url() or "").rstrip("/"), await _resolve_bot_username_for_webapp())
    headers["sub-expire"] = "1"
    if link:
        headers["sub-expire-button-link"] = link
        headers["sub-info-button-text"] = "Купить / продлить"
        headers["sub-info-button-link"] = link
    return web.Response(status=200, body=b"", headers=headers)


_LINK_PREVIEW_UA_RE = re.compile(
    r"(telegrambot|whatsapp|facebookexternalhit|twitterbot|slackbot|discordbot|vkshare|"
    r"viber|skypeuripreview|linkedinbot|googlebot|bingbot|yandex(bot|accessibilities)|applebot|embedly)",
    re.IGNORECASE,
)


# v1.215: общий HTTP-сеанс к панели для подписок — соединения и TLS переиспользуются.
# DummyCookieJar: cookies панели не должны попадать от одного клиента к другому.
_UPSTREAM_SESSION = None


def _get_upstream_session():
    global _UPSTREAM_SESSION
    import aiohttp as _ah
    if _UPSTREAM_SESSION is None or _UPSTREAM_SESSION.closed:
        _UPSTREAM_SESSION = _ah.ClientSession(
            cookie_jar=_ah.DummyCookieJar(),
            connector=_ah.TCPConnector(limit=50, ttl_dns_cache=300, keepalive_timeout=30),
        )
    return _UPSTREAM_SESSION


async def _close_upstream_session(app=None) -> None:
    global _UPSTREAM_SESSION
    session, _UPSTREAM_SESSION = _UPSTREAM_SESSION, None
    if session is not None and not session.closed:
        await session.close()


class _upstream_session:
    """async with _upstream_session() as session — выдаёт общий сеанс и НЕ закрывает его."""

    async def __aenter__(self):
        return _get_upstream_session()

    async def __aexit__(self, exc_type, exc, tb):
        return False



class _PanelApiSubscriptionBody(Exception):
    """Внутренний сигнал: тело подписки уже получено через API панели."""

    def __init__(self, body: bytes):
        super().__init__("panel api subscription")
        self.body = body


async def _fetch_subscription_via_panel_api(src_key, sub_id: str):
    """Обёртка над тестируемым сервисом получения подписки через API панели."""
    from bot.services.subscription_fetch import fetch_subscription_via_panel_api
    return await fetch_subscription_via_panel_api(src_key, sub_id)


async def handle_happ_subscription(request: web.Request) -> web.Response:
    """GET /happ-sub/{sub_id} — прокси-обёртка над реальной подпиской,
    отдаваемой панелью 3x-ui, добавляющая заголовки, которые понимает
    приложение Happ (и частично другие VLESS-клиенты, читающие тот же
    стандарт subscription-userinfo):

      - profile-title       — название бренда
      - profile-web-page-url — ссылка на сайт (если настроен)
      - support-url          — ссылка на поддержку в боте
      - subscription-userinfo — трафик/лимит/дата истечения (из нашей
        БД, если панель сама не прислала этот заголовок)
      - sub-expire + sub-expire-button-link — если подписка УЖЕ истекла,
        Happ покажет "Subscription has expired!" с кнопкой "Renew",
        ведущей прямо на карточку ключа в боте для продления
      - sub-info-text + sub-info-button-text/link — если подписка ЕЩЁ
        активна, но истекает в ближайшие 3 дня, показывает мягкое
        предупреждение с той же кнопкой продления (не блокирует
        использование, просто заранее напоминает)

    Само содержимое подписки (список VLESS/VMess-ссылок) передаётся от
    3x-ui БЕЗ ИЗМЕНЕНИЙ — мы только добавляем заголовки поверх.

    Официальный формат заголовков Happ: https://www.happ.su/main/dev-docs/app-management
    """
    sub_id = request.match_info.get("sub_id", "")
    if not sub_id:
        return web.Response(status=404, text="Not Found")

    # v1.206: бот предпросмотра ссылок (Telegram и т.п.) не должен доходить до панели —
    # иначе он регистрируется как «устройство» и занимает слот лимита HWID.
    if _LINK_PREVIEW_UA_RE.search(request.headers.get("User-Agent", "") or ""):
        return web.Response(status=200, text="ECLIPSE VPN subscription link", content_type="text/plain")

    from database.requests import get_vpn_key_by_sub_id
    key = get_vpn_key_by_sub_id(sub_id)
    if not key:
        return web.Response(status=404, text="Not Found")

    # v1.450: зациклившийся клиент не должен каждый раз ходить в панель (обычный клиент — единицы запросов в час)
    if not _rl_allowed(f"sub:{sub_id}", 120, 60):
        return web.Response(status=429, text="Too many requests", headers={"Retry-After": "60"})
    _rl_record(f"sub:{sub_id}")

    # v1.277: учёт устройств Happ (предупреждение о лимите тарифа happ-proxy.com)
    try:
        if (request.headers.get("User-Agent", "") or "").startswith("Happ"):
            from bot.services import happ_devices as _hd
            if _hd.record(request.headers.get("X-HWID"), key.get("id")):
                asyncio.create_task(_hd.check_and_alert())
    except Exception as _hd_err:
        logger.debug(f"happ_devices: {_hd_err}")

    # v1.190: учёт устройств для пробных ключей
    try:
        _blocked_resp = await _trial_device_guard(request, key)
    except Exception as _guard_err:
        logger.warning(f"trial_device_guard: {_guard_err}")
        _blocked_resp = None
    if _blocked_resp is not None:
        return _blocked_resp

    import aiohttp as _aiohttp
    from multidict import CIMultiDict

    from bot.services import failover as _failover
    src_key = await _failover.source_key(key)  # узел заблокирован: подписка с резервного сервера

    # Сначала API панели: публичный subscription-порт может быть закрыт
    # файрволом для сервера бота, хотя API-порт доступен.
    _api_body = await _fetch_subscription_via_panel_api(src_key, sub_id)
    raw_url = None
    if not _api_body:
        raw_url = await get_subscription_url_for_key(src_key)
        if not raw_url:
            return web.Response(status=502, text="Subscription temporarily unavailable")
    # Пробрасываем HWID-идентифицирующие заголовки от РЕАЛЬНОГО клиента
    # (Happ, INCY, v2rayTUN и т.п.) панели — без этого панель в режиме
    # HWID-ограничения не может опознать устройство и отдаёт пустое тело
    # подписки (сама панель добавляет заголовки x-hwid-active/
    # x-hwid-not-supported, сигнализируя об этом). См. стандарт:
    # github.com/XTLS/Xray-core/discussions/4877
    _forward_header_names = (
        "X-HWID", "X-Device-Id", "X-Device-ID", "X-DeviceId",
        "X-Android-Id", "X-Install-Id", "X-Instance-Id",
        "User-Agent", "X-Device-OS", "X-Ver-OS", "X-Device-Model",
    )
    forward_headers = {
        name: request.headers[name]
        for name in _forward_header_names
        if name in request.headers
    }
    # Некоторые клиенты (например, Karing на Windows) НЕ реализуют заголовок
    # X-HWID вообще — панель в режиме HWID-лимита в этом случае считает
    # запрос неавторизованным и отдаёт 404 (пустое тело) независимо от
    # проброса выше, поскольку пробрасывать просто нечего. Чтобы не
    # блокировать таких пользователей, подставляем панели СИНТЕТИЧЕСКИЙ
    # HWID, устойчиво рассчитанный из связки sub_id + User-Agent (режим
    # "device", по умолчанию) — благодаря этому одно и то же устройство при
    # повторных запросах, в том числе из разных сетей (Wi-Fi/мобильная), попадает
    # в один и тот же "слот" на панели и не съедает лимит устройств. Режим "ip"
    # (/sub_mode seed ip) добавляет в расчёт ещё и IP клиента — прежнее
    # поведение: разные IP считаются разными устройствами.
    if "X-HWID" not in forward_headers:
        from database.requests import get_setting as _get_setting_seed
        _client_ip = _get_client_ip(request)
        _ua_for_seed = forward_headers.get('User-Agent', '')
        if (_get_setting_seed("synthetic_hwid_seed", "device") or "device") == "ip":
            _synthetic_seed = f"{sub_id}:{_client_ip}:{_ua_for_seed}"
        else:
            _synthetic_seed = f"{sub_id}:{_ua_for_seed}"
        forward_headers["X-HWID"] = hashlib.sha256(_synthetic_seed.encode("utf-8")).hexdigest()
        logger.info(
            f"handle_happ_subscription: клиент не прислал X-HWID (sub_id={sub_id[:8]}..., "
            f"ip={_client_ip}, UA={_ua_for_seed!r}) — подставляю синтетический HWID, "
            f"чтобы панель в режиме HWID-лимита не блокировала подписку"
        )
    served_from_cache = False
    try:
        if _api_body:
            raise _PanelApiSubscriptionBody(_api_body)
        async with _upstream_session() as session:
            async with session.get(
                raw_url, timeout=_aiohttp.ClientTimeout(total=10), headers=forward_headers
            ) as upstream:
                body = await upstream.read()
                upstream_status = upstream.status
                # Копируем ВСЕ заголовки от панели как есть, кроме тех, что
                # должен считать сам сервер при формировании ответа
                # (Content-Length и т.п.). Раньше здесь копировались
                # только Content-Type и subscription-userinfo — из-за этого
                # пропадали любые другие Happ-заголовки от панели (например,
                # маршрутизация, настроенная во вкладке "Happ" в 3x-ui —
                # это тоже отдельный заголовок, про который мы просто не
                # знали и не копировали).
                from bot.utils.subscription_upstream import filter_upstream_headers
                headers = CIMultiDict(filter_upstream_headers(upstream.headers.items()))
        if upstream_status == 200 and body:
            # Панель ответила успешно — запоминаем на случай, если она
            # временно ляжет до следующего запроса (см. ниже).
            _HAPP_SUB_CACHE[sub_id] = (body, dict(headers))
            while len(_HAPP_SUB_CACHE) > 5000:  # самые старые уходят первыми (порядок вставки)
                _HAPP_SUB_CACHE.pop(next(iter(_HAPP_SUB_CACHE)))
    except _PanelApiSubscriptionBody as _api_exc:
        body = _api_exc.body
        headers = CIMultiDict()
        upstream_status = 200
        served_from_cache = False
        _HAPP_SUB_CACHE[sub_id] = (body, {})
        logger.info(
            "handle_happ_subscription: подписка получена через API панели "
            "(sub_id=%s..., bytes=%s)", sub_id[:8], len(body),
        )
    except Exception as e:
        cached = _HAPP_SUB_CACHE.get(sub_id)
        if cached:
            logger.warning(
                f"handle_happ_subscription: панель недоступна ({sub_id[:8]}...): {e} — "
                f"отдаю клиенту последнюю успешно полученную подписку из кэша"
            )
            body, cached_headers = cached
            headers = CIMultiDict(cached_headers)
            upstream_status = 200
            served_from_cache = True
        else:
            logger.warning(f"handle_happ_subscription: не удалось получить подписку у панели ({sub_id[:8]}...): {e}")
            return web.Response(status=502, text="Upstream subscription unavailable")

    if upstream_status != 200:
        cached = _HAPP_SUB_CACHE.get(sub_id)
        if cached and key.get('panel_removed_at'):
            # клиента штатно убрала panel_only_cleanup — кэш устарел, не отдаём его
            _HAPP_SUB_CACHE.pop(sub_id, None)
            cached = None
        if cached and 400 <= upstream_status < 500:
            from database.requests import get_setting as _get_setting_cache
            if (_get_setting_cache("sub_cache_on_4xx", "0") or "0") == "0":
                # строгий режим: ответ панели 4xx (в т.ч. лимит устройств) — это ответ, а не сбой
                logger.info(
                    f"handle_happ_subscription: панель вернула {upstream_status} для sub_id={sub_id[:8]}... — "
                    f"кэш не отдаём (строгий режим, /sub_mode hwid)"
                )
                try:
                    from bot.services import device_limit_notify as _dln
                    _dln.schedule(key, upstream_status)
                except Exception:
                    pass
                return web.Response(status=502, text="Subscription temporarily unavailable — please try again shortly")
        if cached:
            logger.warning(
                f"handle_happ_subscription: панель вернула {upstream_status} для sub_id={sub_id[:8]}... — "
                f"отдаю клиенту последнюю успешно полученную подписку из кэша"
            )
            body, cached_headers = cached
            headers = CIMultiDict(cached_headers)
            served_from_cache = True
        else:
            # Панель НЕ подтвердила успех (например, 404). Два разных случая:
            #
            # 1. key['panel_removed_at'] уже проставлен — клиента с панели
            #    штатно убрала panel_only_cleanup.py (ключ истёк, клиент
            #    ещё не продлил). Это ожидаемо и никакого внимания не
            #    требует — не засоряем лог уровнем WARNING.
            # 2. panel_removed_at пуст, а панель всё равно не находит
            #    клиента — вот это уже настоящая рассинхронизация (ручное
            #    удаление на панели в обход бота, гонка при удалении и
            #    т.п.), и её стоит смотреть.
            #
            # Раньше здесь ОТСУТСТВОВАЛА эта проверка — клиент получал 200
            # OK с чем бы панель ни ответила, включая пустое тело при 404.
            # Найдено на практике (сервер Артёма) и починено вчера — но при
            # более поздних правках сегодня (разведение настроек Happ/INCY)
            # эта проверка была случайно утеряна при переписывании соседнего
            # блока. Восстановлено.
            if key.get('panel_removed_at'):
                logger.info(
                    f"handle_happ_subscription: панель вернула {upstream_status} для "
                    f"sub_id={sub_id[:8]}... — ключ истёк и убран с панели плановой "
                    f"очисткой (panel_removed_at={key.get('panel_removed_at')}), клиенту нужно продлить"
                )
            else:
                logger.info(
                    f"handle_happ_subscription: панель вернула {upstream_status} для "
                    f"sub_id={sub_id[:8]}... (client_uuid={key.get('client_uuid')}) — "
                    f"либо исчерпан лимит устройств, либо клиент не найден на панели; "
                    f"причина определяется в device_limit_notify"
                )
                try:
                    from bot.services import device_limit_notify as _dln
                    _dln.schedule(key, upstream_status)
                except Exception:
                    pass
            return web.Response(status=502, text="Subscription temporarily unavailable — please try again shortly")

    if served_from_cache:
        headers["X-Eclipse-Cache-Fallback"] = "1"

    # CDN-пакет клиента: ссылки CDN лежат у отдельного клиента панели (свой subId)
    try:
        from bot.services import cdn as _cdn_service
        body = await _cdn_service.merge_cdn_into_subscription(
            body, key, forward_headers, _upstream_session
        )
    except Exception as _cdn_err:
        logger.warning(f"handle_happ_subscription: CDN-ссылки не добавлены ({sub_id[:8]}...): {_cdn_err}")

    # панель 3x-ui 3.11 может отдать вместо TUIC пустые строки — добираем из Clash-подписки
    try:
        from bot.services import tuic_fallback as _tuic_fb
        body = await _tuic_fb.merge_tuic_into_subscription(body, src_key, forward_headers)
    except Exception as _tuic_err:
        logger.debug(f"handle_happ_subscription: TUIC не добавлены ({sub_id[:8]}...): {_tuic_err}")

    _strip_emails = []
    try:
        _pes = {(key or {}).get("panel_email"), (src_key or {}).get("panel_email")} - {None, ""}
        _strip_emails = [e for p in _pes for e in (p, f"cdn_{p}")]
        _before = body
        body = _strip_email_suffix(body, _strip_emails)
        logger.debug(f"names: type={type(_before).__name__} emails={len(_strip_emails)} changed={body != _before}")
    except Exception as _se:
        logger.warning(f"handle_happ_subscription: суффикс email не убран: {_se!r}")

    from database.requests import get_effective_brand_name, get_effective_webapp_url
    if "Content-Type" not in headers:
        headers["Content-Type"] = "text/plain; charset=utf-8"

    brand_name = get_effective_brand_name()
    if brand_name:
        headers["profile-title"] = brand_name[:25]

    webapp_url = get_effective_webapp_url()
    if webapp_url:
        headers["profile-web-page-url"] = f"{webapp_url.rstrip('/')}/shop"

    bot_username = await _resolve_bot_username_for_webapp()
    if bot_username:
        headers["support-url"] = f"https://t.me/{bot_username}?start=support"

    # Happ и INCY используют один движок, но по-разному трактуют одни и
    # те же "Advanced parameter" заголовки — обнаружено на практике:
    # настройка, нужная для нормальной работы Happ, ломала импорт в
    # INCY, и наоборот. Поэтому определяем приложение по User-Agent
    # (Happ шлёт "Happ/4.3.0/...", INCY — "INCY/2.6.1/...") и
    # применяем настройки, специфичные именно для НЕГО, а не общие.
    client_ua = request.headers.get("User-Agent", "")
    if client_ua.startswith("Happ"):
        detected_app = "happ"
    elif client_ua.startswith("INCY"):
        detected_app = "incy"
    else:
        detected_app = None

    from database.requests import get_happ_provider_id
    provider_id = get_happ_provider_id()
    # providerid — механизм ИМЕННО Happ (happ.su/main/dev-docs/app-management).
    # Раньше заголовок отправлялся ВСЕМ клиентам без разбора, включая INCY,
    # Karing и ECLIPSE VPN, у которых нет такого понятия и которые этот
    # заголовок просто не поймут — не критично, но не по документации.
    # Не шлём его только опознанному НЕ-Happ клиенту (INCY); для Karing/
    # ECLIPSE VPN и неопознанных User-Agent (в т.ч. старых версий Happ,
    # не попадающих под текущую проверку) поведение сохранено как раньше.
    if provider_id and detected_app != "incy":
        headers["providerid"] = provider_id

    if provider_id and detected_app == "happ":
        from database.requests import is_client_toggle_enabled
        # Happ ЗАПОМИНАЕТ полученные значения: если просто не слать заголовок,
        # ранее включённая настройка остаётся. Поэтому выключенное явно шлём «0»
        # (и затираем то, что могла прислать панель).
        _happ_off_defaults = {
            "autoconnect": ("subscription-autoconnect", "0"),
            "hide_settings": ("hide-settings", "0"),
            "notify_expire": ("notification-subs-expire", "0"),
            "auto_update": ("subscription-auto-update-enable", "0"),
        }
        if is_client_toggle_enabled("happ", "autoconnect"):
            headers["subscription-autoconnect"] = "1"
            headers["subscription-autoconnect-type"] = "lowestdelay"
            if "subscription-ping-onopen-enabled" not in headers:
                headers["subscription-ping-onopen-enabled"] = "1"
        else:
            headers["subscription-autoconnect"] = "0"
            if "subscription-autoconnect-type" in headers:
                del headers["subscription-autoconnect-type"]
        for _tg, (_hdr, _off) in _happ_off_defaults.items():
            if _tg == "autoconnect":
                continue
            if is_client_toggle_enabled("happ", _tg):
                headers[_hdr] = "1"
            else:
                headers[_hdr] = _off
        if is_client_toggle_enabled("happ", "tcp_ping"):
            headers["ping-type"] = "tcp"
        if is_client_toggle_enabled("happ", "sort_ping"):
            headers["subscriptions-sort-type"] = "ping"
            if "subscription-ping-onopen-enabled" not in headers:
                headers["subscription-ping-onopen-enabled"] = "1"
        elif "subscriptions-sort-type" in headers:
            del headers["subscriptions-sort-type"]
        if (not is_client_toggle_enabled("happ", "autoconnect")
                and not is_client_toggle_enabled("happ", "sort_ping")
                and "subscription-ping-onopen-enabled" in headers):
            del headers["subscription-ping-onopen-enabled"]

    elif detected_app == "incy":
        # У INCY СВОИ имена заголовков и своя семантика — не переиспользуем
        # Happ'овские (проверено по официальной документации INCY:
        # docs.incy.cc/app-management). В частности: sort-order (не
        # subscriptions-sort-type), hide-url (прячет только САМУ ссылку
        # подписки — конфиги серверов внутри остаются видимыми, в
        # отличие от Happ'овского hide-settings), и
        # profile-update-interval — ЧИСЛО часов, а не переключатель
        # вкл/выкл. Автовыбора быстрого сервера и родных уведомлений об
        # истечении через обычные заголовки у INCY нет вообще — это
        # либо часть их отдельного Premium API (нужен свой аккаунт на
        # web.incy-panel.com), либо не поддерживается совсем.
        from database.requests import is_client_toggle_enabled, get_incy_update_interval_hours
        if is_client_toggle_enabled("incy", "sort_ping"):
            headers["sort-order"] = "ping"
        if is_client_toggle_enabled("incy", "hide_url"):
            headers["hide-url"] = "1"
        update_interval = get_incy_update_interval_hours()
        if update_interval:
            headers["profile-update-interval"] = str(update_interval)
        if is_client_toggle_enabled("incy", "hide_check"):
            headers["hide-check"] = "1"
        if is_client_toggle_enabled("incy", "fragmentation"):
            headers["fragmentation-enable"] = "1"
            headers["fragmentation-packets"] = "tlshello"
            headers["fragmentation-length"] = "100-200"
            headers["fragmentation-interval"] = "10-20"

    if detected_app in ("happ", "incy") and "profile-update-interval" not in headers:
        # Как часто приложение перечитывает подписку: от этого зависит свежесть
        # маршрутизации, срока, трафика и баннеров у клиента. Если интервал не
        # задан ни панелью, ни админом (у INCY — в настройках), ставим по
        # умолчанию 6 часов; 0 в настройке sub_default_update_hours — не слать.
        try:
            from database.requests import get_setting as _gs_ui
            _hours = int(_gs_ui("sub_default_update_hours", "6") or 0)
        except Exception:
            _hours = 6
        if _hours > 0:
            headers["profile-update-interval"] = str(_hours)

    if detected_app in ("happ", "incy"):
        # Геонастройки / Routing — необязательный заголовок 'routing',
        # отправляется, только если явно настроен (по умолчанию режим
        # 'disabled' — заголовок не шлётся вообще, ничего не меняется для
        # уже работающих клиентов). Если режим add/onadd включён, но админ
        # не задал свой JSON-профиль вручную — используется дефолтный
        # ECLIPSE-профиль (компактные geo-базы, название = бренд бота),
        # см. get_effective_happ_routing_profile_json. У Happ и INCY общий
        # движок и одинаковая структура JSON-профиля (проверено по офиц.
        # докам обоих — incy.gitbook.io/docs/.../marshrutizaciya-routing),
        # но РАЗНЫЙ префикс схемы в значении заголовка ("happ://" / "incy://"),
        # и у INCY официально НЕТ режима "off" (только add/onadd) — если
        # выбран "off", INCY просто ничего не получает, чтобы не отправить
        # клиенту неподдерживаемое значение.
        from database.requests import get_happ_routing_mode, get_effective_happ_routing_profile_json
        routing_mode = get_happ_routing_mode()
        from database.requests import resolve_routing_variant, get_user_routing_variant
        routing_variant = resolve_routing_variant(key.get("telegram_id"))
        scheme = detected_app  # "happ" или "incy"
        if detected_app == "incy" and routing_mode != "disabled":
            # INCY берёт маршрутизацию в порядке: заголовок autorouting →
            # строка тела с URL → заголовок routing → строка тела с base64.
            # Если админ управляет маршрутами из бота, чужие источники от
            # панели (autorouting в заголовке или строки в теле подписки)
            # перебили бы наш заголовок — убираем их.
            headers.popall("autorouting", None)
            headers.popall("routing", None)
            body = _strip_routing_lines(body)
        if detected_app == "incy":
            body = _name_awg_lines(body)
            body = _strip_email_suffix(body, _strip_emails)
        _incy_auto = False
        if detected_app == "incy" and routing_mode in ("add", "onadd"):
            from database.requests import is_client_toggle_enabled as _tg_on
            _site = (get_effective_webapp_url() or "").rstrip("/")
            # Ссылка ведёт на САМ бот (а не на файл в GitHub): так имя профиля —
            # бренд/заданное админом, а не «ECLIPSE RU» из репозитория, и
            # учитывается свой JSON-профиль админа.
            if _tg_on("incy", "autorouting") and _site:
                _own = get_user_routing_variant(key["telegram_id"]) if key.get("telegram_id") else None
                from database.requests import routing_min_ts as _mts
                _t = _mts(key.get("telegram_id"))
                _q = f"?v={routing_variant}&t={_t}" if (_own or _t) else ""
                headers["autorouting"] = f"incy://autorouting/onadd/{_site}/routing/profile.json{_q}"
                _incy_auto = True
        if _incy_auto:
            pass
        elif routing_mode == "off":
            # off поддерживают оба приложения (Happ: happ://routing/off,
            # INCY: incy://routing/off — docs.incy.cc/routing)
            headers["routing"] = f"{detected_app}://routing/off"
        elif routing_mode in ("add", "onadd"):
            profile_json = get_effective_happ_routing_profile_json(routing_variant)
            if profile_json:
                from database.requests import prepare_routing_profile
                from database.requests import routing_min_ts
                profile_json = prepare_routing_profile(profile_json, detected_app, routing_variant, routing_min_ts(key.get("telegram_id")))
                import base64 as _base64
                profile_b64 = _base64.b64encode(profile_json.encode("utf-8")).decode("ascii")
                headers["routing"] = f"{scheme}://routing/{routing_mode}/{profile_b64}"
                # Для админки: когда клиент последний раз получил профиль (не чаще раза в минуту)
                import time as _t
                from database.requests import get_setting as _gs, set_setting as _ss
                if _t.time() - float(_gs('routing_last_served', '0') or 0) > 60:
                    _ss('routing_last_served', str(int(_t.time())))
                try:
                    if key.get("telegram_id"):
                        from database.requests import record_user_routing_served
                        record_user_routing_served(key["telegram_id"], routing_variant)
                except Exception:
                    pass
                # Счётчик устройств, получивших текущую версию профиля (по HWID, без самих HWID)
                import json as _j
                try:
                    _pk = 'routing_published' if routing_variant == 'smart' else f'routing_published_{routing_variant}'
                    _ts = _j.loads(_gs(_pk, '') or '{}').get('ts', '')
                    _dev = hashlib.sha1(
        f"{sub_id}:{forward_headers.get('X-HWID', '')}".encode(),
        usedforsecurity=False,
    ).hexdigest()[:12]
                    _all = _j.loads(_gs('routing_devices', '') or '{}')
                    if 'ts' in _all:  # формат до 1.388: один счётчик без вариантов
                        _all = {}
                    _d = _all.get(routing_variant) or {}
                    if _d.get('ts') != _ts:
                        _d = {'ts': _ts, 'ids': []}
                    if _dev not in _d['ids'] and len(_d['ids']) < 20000:
                        _d['ids'].append(_dev)
                        _all[routing_variant] = _d
                        _ss('routing_devices', _j.dumps(_all))
                except Exception:
                    pass

    if "subscription-userinfo" not in headers:
        # Далёкая дата (условно "безлимитный срок") в expires_at — тот же
        # служебный маркер, что уже обрабатывается при синхронизации с
        # панелью (см. _key_expiry_time_ms в bot/services/vpn_api.py,
        # порог тоже 90000 дней): такую дату нужно отдавать Happ/INCY как
        # expire=0 ("никогда не истекает"), а не буквальным epoch —
        # иначе вместо "∞" клиент показывает саму дату (обнаружено на
        # практике на одной из white-label инсталляций).
        from datetime import timedelta as _timedelta
        expire_epoch = 0
        try:
            expires_at = key.get("expires_at")
            if expires_at:
                expires_dt = datetime.fromisoformat(expires_at)
                # expires_at в БД хранится в UTC (SQLite datetime('now'))
                if expires_dt <= datetime.utcnow() + _timedelta(days=90000):
                    expire_epoch = int(expires_dt.replace(tzinfo=timezone.utc).timestamp())
        except Exception:
            expire_epoch = 0
        traffic_used = key.get("traffic_used") or 0
        traffic_limit = key.get("traffic_limit") or 0
        headers["subscription-userinfo"] = (
            f"upload=0;download={traffic_used};total={traffic_limit};expire={expire_epoch}"
        )

    is_expired = False
    days_left = None
    try:
        expires_at = key.get("expires_at")
        if expires_at:
            expires_dt = datetime.fromisoformat(expires_at)
            now = datetime.utcnow()
            is_expired = expires_dt < now
            if not is_expired:
                delta = expires_dt - now
                days_left = delta.days
                if delta.seconds > 0:
                    days_left += 1
    except Exception:
        is_expired = False
        days_left = None

    if is_expired:
        # Уже истекла — жёсткий блок Happ: "Subscription has expired!" + Renew.
        # Ведём на сайт (с авто-входом по одноразовому коду), чтобы клиент мог
        # продлить прямо там, без Telegram — VPN всё равно уже не работает,
        # так что открывать Telegram специально ради этого не обязательно.
        renew_link = _build_renew_link(key, webapp_url, bot_username)
        if renew_link:
            headers["sub-expire"] = "1"
            headers["sub-expire-button-link"] = renew_link
    elif _is_trial_key(key) and _build_renew_link(key, webapp_url, bot_username):
        # Пробный период: подсказка, что продление не теряет остаток (бот, сайт, webapp — любой пробник)
        _left = f" Осталось {days_left} дн." if days_left is not None and 0 <= days_left <= 3 else ""
        headers["sub-info-text"] = "🎁 Пробный период." + _left + " Нажмите «Купить / продлить» — остаток дней сохранится"
        headers["sub-info-button-text"] = "Купить / продлить"
        headers["sub-info-button-link"] = _build_renew_link(key, webapp_url, bot_username)
        headers["sub-expire"] = "0"
    elif days_left is not None and 0 <= days_left <= 3 and bot_username and key.get("id"):
        # Ещё активна, но истекает в ближайшие 3 дня — мягкое предупреждение
        # (sub-info-*), а не жёсткий блок. VPN пока работает, поэтому ведём в
        # Telegram-бота (не на сайт) — клиент и так, скорее всего, обычно
        # управляет ключом через бота, пока подписка активна.
        word = "день" if days_left == 1 else ("дня" if 1 < days_left < 5 else "дней")
        headers["sub-info-text"] = f"⚠️ Подписка истекает через {days_left} {word}!"
        headers["sub-info-button-text"] = "Купить / продлить"
        headers["sub-info-button-link"] = f"https://t.me/{bot_username}?start=renew_{key['id']}"
        headers["sub-expire"] = "0"
    elif not is_expired:
        # Happ кэширует баннеры между обновлениями — снимаем их явно, иначе после
        # продления остаётся старое «истекает через N дней». По документации Happ:
        # info-блок отключается ПУСТОЙ строкой (значение «0» на части версий
        # выводится как текст «0»), а уведомление об истечении — значением 0.
        # v1.159: если инфо-блок задала сама панель (например кнопка «AI помощник»),
        # оставляем его — снимаем только наш устаревший баннер.
        if not headers.get("sub-info-text"):
            headers["sub-info-text"] = ""
        # v1.188: бот знает срок точно — для не истёкшего ключа всегда «0»
        # (раньше оставалось «1», которое присылала панель)
        headers["sub-expire"] = "0"

    if detected_app == "incy":
        _ann = _incy_announce(is_expired, days_left, key, webapp_url, bot_username)
        if _ann:
            from database.requests import is_client_toggle_enabled as _ann_on
            if _ann_on("incy", "announce"):
                headers["announce"] = "base64:" + base64.b64encode(_ann[0][:200].encode("utf-8")).decode("ascii")
                if _ann[1]:
                    headers["announce-url"] = _ann[1]

    if detected_app == "incy":
        from database.requests import get_setting as _get_setting_incy
        if (_get_setting_incy("incy_headers_mode", "strict") or "strict") == "strict":
            for _h in _INCY_STRIP_HEADERS:
                headers.popall(_h, None)

    if detected_app in ("happ", "incy"):
        from database.requests import is_client_toggle_enabled as _il_on
        if _il_on(detected_app, "info_line"):
            from bot.utils.sub_info_line import add_info_line
            # короткое название: в списке серверов длинное обрезается
            _who = f"@{bot_username}" if bot_username else "Telegram-бот"
            body = add_info_line(body, f"ℹ️ Оплата: {_who}")

    if detected_app is None and _is_browser_request(request):
        # ссылку открыли в браузере — понятная страница вместо сырого списка подключений
        return _subscription_page(key, body, f"{(webapp_url or '').rstrip('/')}/happ-sub/{sub_id}",
                                  bot_username, is_expired, days_left, headers,
                                  _build_renew_link(key, webapp_url, bot_username), _strip_emails,
                                  _site_ai_support_url(request, webapp_url))

    resp = web.Response(body=body, headers=headers)
    resp.headers['Cache-Control'] = 'no-store'
    return resp


async def handle_routing_profile(request: web.Request) -> web.Response:
    """GET /routing/profile.json — профиль маршрутизации бота (то же, что идёт
    в заголовке routing) по ссылке: для автообновления в INCY (autorouting).
    Имя профиля — бренд бота / заданное админом; персональных данных нет."""
    from database.requests import (
        get_effective_happ_routing_profile_json, prepare_routing_profile,
    )
    app_name = "incy" if request.query.get("app", "incy") == "incy" else "happ"
    from database.requests import HAPP_ROUTING_VARIANTS, get_happ_routing_variant
    variant = request.query.get("v")
    if variant not in HAPP_ROUTING_VARIANTS:
        variant = get_happ_routing_variant()
    try:
        import time as _tm
        min_ts = min(max(int(request.query.get("t", "0")), 0), int(_tm.time()))
    except ValueError:
        min_ts = 0
    profile = prepare_routing_profile(get_effective_happ_routing_profile_json(variant), app_name, variant, min_ts)
    return web.Response(
        text=profile, content_type="application/json", charset="utf-8",
        headers={"Cache-Control": "public, max-age=600"},
    )


_ROUTING_LINE_RE = re.compile(r"^\s*[A-Za-z][\w+.-]*://(autorouting|routing|onadd)(/|$)", re.I)


def _strip_routing_lines(body: bytes) -> bytes:
    """Убирает из тела подписки служебные строки маршрутизации
    (incy://autorouting/..., happ://routing/..., ://onadd/...).
    Тело может быть обычным текстом или base64 со списком ссылок."""
    def _filter(text: str):
        lines = text.splitlines()
        kept = [ln for ln in lines if not _ROUTING_LINE_RE.match(ln)]
        return None if len(kept) == len(lines) else "\n".join(kept)

    try:
        text = body.decode("utf-8")
    except Exception:
        return body
    if "://" in text:
        out = _filter(text)
        return body if out is None else out.encode("utf-8")
    try:
        raw = text.strip().replace("-", "+").replace("_", "/")
        raw += "=" * (-len(raw) % 4)
        decoded = base64.b64decode(raw, validate=True).decode("utf-8")
    except Exception:
        return body
    out = _filter(decoded)
    if out is None:
        return body
    return base64.b64encode(out.encode("utf-8"))


def _is_browser_request(request: web.Request) -> bool:
    """Браузер (а не VPN-приложение): просит HTML и представляется Mozilla. Приложения так не делают."""
    ua = request.headers.get("User-Agent", "") or ""
    return ua.startswith("Mozilla") and "text/html" in (request.headers.get("Accept", "") or "")


def _parse_sub_configs(body: bytes, strip_emails=()) -> list:
    """Подключения из тела подписки (base64 или текст): [{proto, net, sec, port, host, name, link}] — как метки в 3x-ui."""
    import urllib.parse as _up
    raw = body.decode("utf-8", "ignore").strip() if isinstance(body, (bytes, bytearray)) else str(body or "")
    if "://" not in raw:
        try:
            raw = base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8", "ignore")
        except Exception:
            return []

    def _b64(s):
        s = s.replace("-", "+").replace("_", "/")
        return base64.b64decode(s + "=" * (-len(s) % 4)).decode("utf-8", "ignore")

    out = []
    for ln in raw.splitlines():
        ln = ln.strip()
        if "://" not in ln:
            continue
        proto = ln.split("://", 1)[0].lower()
        name = net = sec = port = host = ""
        try:
            if proto == "vmess":
                j = json.loads(_b64(ln.split("://", 1)[1].split("#")[0]))
                name, net, sec, port = j.get("ps", ""), j.get("net", ""), j.get("tls", ""), str(j.get("port", "") or "")
                host = str(j.get("add", "") or j.get("host", "") or "")
            elif proto == "vpn":  # AmneziaWG: base64url текста .conf, название — строка «# …»
                conf = _b64(ln.split("://", 1)[1])
                m = re.search(r"^#\s?(.*)$", conf, re.M)
                name = m.group(1).strip() if m else ""
                m = re.search(r"^Endpoint\s*=\s*(.+):(\d+)\s*$", conf, re.M)
                if m:
                    host, port = m.group(1).strip(), m.group(2)
            else:
                u = _up.urlsplit(ln)
                q = _up.parse_qs(u.query)
                net, sec = (q.get("type") or [""])[0], (q.get("security") or [""])[0]
                port = str(u.port or (q.get("port") or [""])[0] or "")
                host = u.hostname or ""
                name = _up.unquote(u.fragment)
                if proto == "tuic":
                    net, sec = "quic", "tls"
                elif proto == "tg":
                    sec = "faketls"
        except Exception:
            pass
        if sec == "none":
            sec = ""
        # хвост «-<email клиента>»: у AmneziaWG он внутри конфига, общая очистка его не видит
        for e in strip_emails:
            if e and name.lower().endswith("-" + e.lower()):
                name = name[: -len(e) - 1].rstrip()
        out.append({"proto": proto, "net": net.upper()[:12], "sec": sec.upper()[:12], "port": port[:6],
                    "host": host[:255], "name": name[:120], "link": ln})
    return out[:200]


def _site_ai_support_url(request: web.Request, webapp_url) -> str:
    """«Поддержка» на странице подписки: AI-помощник сайта, если он сейчас показался бы этому посетителю
    на /shop (те же проверки, что у виджета); иначе пусто — тогда ссылка ведёт к живому админу в бота."""
    if not webapp_url:
        return ""
    try:
        from bot.services import site_ai
        mode, _tg = _site_ai_identity(request)
        if site_ai.public_config(mode == "client", "shop").get("enabled"):
            return f"{webapp_url.rstrip('/')}/shop#ai"
    except Exception as e:  # noqa: BLE001
        logger.debug(f"sub page: AI-помощник недоступен: {e}")
    return ""


def _subscription_page(key: dict, body: bytes, sub_url: str, bot_username, is_expired: bool, days_left,
                       headers=None, renew_url=None, strip_emails=(), ai_url=None) -> web.Response:
    """Страница подписки для браузера: срок, трафик, ссылка (копия, QR, импорт), список подключений.
    Видна тому же, кто знает ссылку, — что и сама подписка; поисковикам закрыта."""
    from database.requests import get_effective_brand_name, is_cabinet_import_app_enabled
    from bot.services.license import is_feature_available
    imp = is_feature_available("app_import")
    headers = headers or {}
    # скачано/отдано — из subscription-userinfo панели (как в 3x-ui); нет — весь трафик считаем скачанным
    info = dict(kv.split("=", 1) for kv in str(headers.get("subscription-userinfo", "")).replace(" ", "").split(";") if "=" in kv)
    def _int(v):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return 0
    used = int((key or {}).get("traffic_used") or 0)
    up = _int(info.get("upload"))
    down = _int(info.get("download")) or max(used - up, 0)
    data = {
        "brand": get_effective_brand_name(),
        "bot": bot_username or "",
        "sub_url": sub_url,
        "key_name": (key or {}).get("custom_name") or "",
        "expires_at": (key or {}).get("expires_at") or "",
        "days_left": days_left,
        "expired": bool(is_expired),
        "traffic_used": int((key or {}).get("traffic_used") or 0),
        "traffic_limit": int((key or {}).get("traffic_limit") or 0),
        "upload": up,
        "download": down,
        "update_hours": _int(headers.get("profile-update-interval")),
        "support_url": ai_url or headers.get("support-url") or "",
        "support_ai": bool(ai_url),
        "renew_url": renew_url or "",
        "configs": _parse_sub_configs(body, strip_emails),
        "import": {"happ": imp and is_cabinet_import_app_enabled("happ"),
                   "incy": imp and is_cabinet_import_app_enabled("incy")},
    }
    with open(os.path.join(_TEMPLATES_DIR, "subscription.html"), encoding="utf-8") as f:
        page = f.read()
    # JSON внутрь <script>: «<» экранируем, чтобы название ключа не закрыло тег
    page = page.replace("/*__DATA__*/null", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c"))
    resp = web.Response(text=page, content_type="text/html")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def _strip_email_suffix(body: bytes, emails) -> bytes:
    """Панель 3x-ui дописывает к названию сервера email клиента («…🇫🇮-user_abc»), и
    настройки панели это не всегда отключают. Убираем ровно хвост «-<email>» из названий."""
    import urllib.parse as _up
    emails = [e for e in emails if e]

    def _fix(text: str):
        changed, out = False, []
        for ln in text.splitlines():
            if "://" in ln and "#" in ln:
                head, frag = ln.rsplit("#", 1)
                name = _up.unquote(frag)
                # внешние CDN дописывают к названию адрес своего хоста («…🇫🇮-host.example»)
                _m = re.search(r"://(?:[^@/?#]*@)?([^:/?#]+)", head)
                orig = name
                # хвостов может быть несколько подряд («…-хост-email»): снимаем, пока что-то подходит
                for _ in range(3):
                    for e in emails + ([_m.group(1)] if _m else []):
                        if name.lower().endswith("-" + e.lower()):
                            name = name[: -len(e) - 1].rstrip()
                            break
                    else:
                        break
                if name != orig:
                    ln = head + "#" + _up.quote(name, safe="")
                    changed = True
            out.append(ln)
        return "\n".join(out) if changed else None

    try:
        text = body.decode("utf-8")
    except Exception:
        return body
    if "://" in text:
        out = _fix(text)
        return body if out is None else out.encode("utf-8")
    try:
        raw = text.strip().replace("-", "+").replace("_", "/")
        raw += "=" * (-len(raw) % 4)
        decoded = base64.b64decode(raw, validate=True).decode("utf-8")
    except Exception:
        return body
    out = _fix(decoded)
    return body if out is None else base64.b64encode(out.encode("utf-8"))


def _name_awg_lines(body: bytes) -> bytes:
    """v1.333: у строк AmneziaWG (vpn://) панель не пишет название после «#» — оно есть только
    комментарием внутри конфига (# 🇷🇺AmneziaWG🇫🇮). INCY комментарий не читает и показывает
    вместо названия адрес сервера. Дописываем название из конфига в конец строки."""
    import urllib.parse as _up

    def _fix(text: str):
        changed = False
        out = []
        for ln in text.splitlines():
            if ln.startswith("vpn://") and "#" not in ln:
                try:
                    from bot.utils.inbound_links import decode_vpn_link, parse_conf
                    info = parse_conf(decode_vpn_link(ln) or "") or {}
                    name = (info.get("name") or "").strip()
                except Exception:  # noqa: BLE001
                    name = ""
                if name:
                    ln = f"{ln}#{_up.quote(name, safe='')}"
                    changed = True
            out.append(ln)
        return "\n".join(out) if changed else None

    try:
        text = body.decode("utf-8")
    except Exception:
        return body
    if "://" in text:
        out = _fix(text)
        return body if out is None else out.encode("utf-8")
    try:
        raw = text.strip().replace("-", "+").replace("_", "/")
        raw += "=" * (-len(raw) % 4)
        decoded = base64.b64decode(raw, validate=True).decode("utf-8")
    except Exception:
        return body
    out = _fix(decoded)
    return body if out is None else base64.b64encode(out.encode("utf-8"))


def _incy_announce(is_expired, days_left, key, webapp_url, bot_username):
    """Текст и ссылка баннера INCY (заголовки announce/announce-url) или None.
    Максимум 200 символов, кириллица передаётся как base64."""
    try:
        renew = _build_renew_link(key, webapp_url, bot_username)
    except Exception:
        renew = None
    if is_expired:
        return ("⛔ Подписка истекла. Нажмите, чтобы продлить", renew)
    if _is_trial_key(key) and renew:
        left = f" Осталось {days_left} дн." if days_left is not None and 0 <= days_left <= 3 else ""
        return ("🎁 Пробный период." + left + " При продлении остаток дней сохранится", renew)
    if days_left is not None and 0 <= days_left <= 3 and bot_username and key.get("id"):
        word = "день" if days_left == 1 else ("дня" if 1 < days_left < 5 else "дней")
        return (f"⚠️ Подписка истекает через {days_left} {word}. Нажмите, чтобы продлить",
                f"https://t.me/{bot_username}?start=renew_{key['id']}")
    return None


async def handle_landing_tariffs(request: web.Request) -> web.Response:
    """GET /api/public/landing-tariffs — упрощённый список активных тарифов
    для публичной страницы-витрины, БЕЗ авторизации (в отличие от
    /api/public/tariffs, который несмотря на название требует вход).
    Отдаёт только то, что уместно показывать анонимному посетителю:
    длительность, объём трафика, цену — без тарифов, скрытых из продажи
    (is_active=0), без служебных полей."""
    from database.db_tariffs import get_all_tariffs

    tariffs = get_all_tariffs(include_hidden=False)
    result = [
        {
            "duration_days": t.get("duration_days"),
            "traffic_limit_gb": t.get("traffic_limit_gb", 0),
            "price_rub": t.get("price_rub"),
            "price_stars": __import__("bot.services.stars_pricing", fromlist=["x"]).effective_price_stars(t),
        }
        for t in tariffs
    ]
    resp = web.json_response({"tariffs": result})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


async def handle_public_tariffs(request: web.Request) -> web.Response:
    """GET /api/public/tariffs — список тарифов. Требует вход (по коду или
    OAuth) — цены и тарифы не должны быть видны анонимно всем подряд."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    from database.db_tariffs import get_all_tariffs
    from database.requests import is_trial_enabled, get_trial_tariff_id, has_used_trial, get_site_account_by_id

    tariffs = get_all_tariffs(include_hidden=False)

    trial_available = False
    if is_trial_enabled():
        trial_tariff_id = get_trial_tariff_id()
        if trial_tariff_id:
            account = get_site_account_by_id(account_id)
            if account:
                from bot.services import trial_guard
                already_used = _site_account_used_trial(account_id, trial_tariff_id, account.get("telegram_id"))
                status = trial_guard.status_site(
                    account,
                    used_trial=already_used,
                    is_new_client=_site_account_is_new_client(account),
                    extra_identities=_trial_device_extra(request),
                )
                trial_available = status["allowed"]

    current_tariff_id = None
    vpn_key_id_raw = request.query.get("vpn_key_id")
    if vpn_key_id_raw:
        try:
            from database.requests import get_vpn_key_by_id, get_site_account_by_id
            key_id = int(vpn_key_id_raw)
            key = get_vpn_key_by_id(key_id)
            account_id = _verify_session(request.cookies.get("site_session"))
            account = get_site_account_by_id(account_id) if account_id else None
            # Ключ чужого аккаунта не должен раскрывать тариф и is_current.
            if key and account and _verify_key_belongs_to_account(key_id, account):
                current_tariff_id = key.get("tariff_id")
        except (ValueError, TypeError):
            pass

    # v1.314: промокод/совместная акция действует на покупку НОВОГО ключа
    promo_code = None if vpn_key_id_raw else request.cookies.get("site_promo_code")

    def _site_tariff_row(t):
        row = {
            "id": t["id"],
            "name": t["name"],
            "duration_days": t["duration_days"],
            "price_rub": float(t.get("price_rub") or 0),
            "traffic_limit_gb": t.get("traffic_limit_gb"),
            "cdn_gb": _tariff_cdn_gb(t["id"]),
            "is_current": current_tariff_id is not None and t["id"] == current_tariff_id,
        }
        if promo_code:
            from bot.services import site_promo as _sp
            q = _sp.price_for_site(promo_code, t)
            if q["applied"]:
                row["old_price_rub"] = row["price_rub"]
                row["price_rub"] = q["final_cents"] / 100
                row["promo_percent"] = q["percent"]
        return row

    return web.json_response({
        "tariffs": _with_groups([_site_tariff_row(t) for t in tariffs], tariffs),
        "trial_available": trial_available,
    })


def _site_account_is_new_client(account: dict) -> bool:
    """Пробный период — только для новых клиентов: ни одного ключа за всё время,
    ни на служебной личности аккаунта, ни в покупках с сайта."""
    from database.connection import get_db

    owner_user_id = _resolve_site_account_internal_user_id(account)
    with get_db() as conn:
        has_key = conn.execute("SELECT 1 FROM vpn_keys WHERE user_id = ? LIMIT 1", (owner_user_id,)).fetchone()
        has_purchase = conn.execute(
            "SELECT 1 FROM anonymous_purchases WHERE site_account_id = ? AND vpn_key_id IS NOT NULL LIMIT 1",
            (account["id"],),
        ).fetchone()
    return not has_key and not has_purchase


def _site_account_used_trial(account_id: int, trial_tariff_id: int, telegram_id) -> bool:
    """Проверяет, использовал ли этот аккаунт (или связанный с ним реальный
    telegram-пользователь) пробный период — не даёт получить его повторно
    ни через сайт, ни через бота под одним и тем же человеком."""
    from database.connection import get_db

    with get_db() as conn:
        existing = conn.execute(
            """SELECT id FROM anonymous_purchases
               WHERE site_account_id = ? AND tariff_id = ? AND status IN ('paid', 'claimed')""",
            (account_id, trial_tariff_id),
        ).fetchone()
    if existing:
        return True

    # v1.186: пробник распознаём по маркеру 'trial' в заказе, а не только по текущему
    # пробному тарифу — иначе после смены пробного тарифа админом все могли бы взять его снова
    with get_db() as conn:
        any_trial = conn.execute(
            """SELECT id FROM anonymous_purchases
               WHERE site_account_id = ? AND yookassa_payment_id = 'trial' AND status IN ('paid', 'claimed')""",
            (account_id,),
        ).fetchone()
    if any_trial:
        return True

    if telegram_id:
        from database.requests import has_used_trial
        if has_used_trial(telegram_id):
            return True

    return False


async def handle_public_pay_create(request: web.Request) -> web.Response:
    """POST /api/public/pay/create — создаёт анонимный заказ и QR-платёж
    ЮKassa, без Telegram. Цена со скидкой, если в браузере сохранён промокод.
    Body JSON: {"tariff_id": int}
    """
    _pip = _get_client_ip(request)
    if not _rl_allowed(f"pubpay:{_pip}", 20, 3600):
        return web.json_response({"error": "rate_limited"}, status=429)
    _rl_record(f"pubpay:{_pip}")
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    tariff_id = data.get("tariff_id")
    if not tariff_id:
        return web.json_response({"error": "tariff_id_required"}, status=400)

    from database.db_tariffs import get_tariff_by_id
    from database.db_payments import create_anonymous_purchase, save_anonymous_purchase_payment_id

    tariff = get_tariff_by_id(int(tariff_id))
    if not _tariff_purchasable(tariff, None):
        return web.json_response({"error": "tariff_not_found"}, status=404)

    price_rub = float(tariff.get("price_rub") or 0)
    if price_rub <= 0:
        return web.json_response({"error": "invalid_price"}, status=400)

    # v1.314: промокод / совместная акция (цена считается на сервере)
    from bot.services import site_promo as _sp
    promo_quote = _sp.price_for_site(request.cookies.get(_sp.SITE_PROMO_COOKIE), tariff)
    if promo_quote["applied"]:
        price_rub = promo_quote["final_cents"] / 100

    order_id = _generate_public_order_id()

    try:
        claim_code = create_anonymous_purchase(order_id, tariff["id"], from_app=request.headers.get("X-Eclipse-App") == "1", platform=_request_platform(request))
        _sp.tag_purchase(order_id, promo_quote)

        # Если покупатель авторизован (Google/Яндекс/код) — сразу связываем
        # покупку с его аккаунтом, чтобы она отобразилась в личном кабинете
        # без необходимости повторно вводить код привязки.
        account_id = _verify_session(request.cookies.get("site_session"))
        if account_id:
            from database.requests import link_purchase_to_account
            link_purchase_to_account(order_id, account_id)

        from aiogram import Bot
        from config import BOT_TOKEN
        from bot.services.billing import create_yookassa_qr_payment

        pay_bot = Bot(token=BOT_TOKEN)
        try:
            bot_info = await pay_bot.get_me()
            description = _pub(tariff)
            yk_result = await create_yookassa_qr_payment(
                amount_rub=price_rub, order_id=order_id, description=description,
                bot_name=bot_info.username,
            )
        finally:
            await pay_bot.session.close()

        save_anonymous_purchase_payment_id(order_id, yk_result["yookassa_payment_id"])
        # Фоновая подстраховка для сайтовых заказов теперь идёт через ОТДЕЛЬНУЮ,
        # правильную систему (get_abandoned_anonymous_purchases +
        # run_anonymous_payment_auto_check_scheduler) — она сканирует
        # anonymous_purchases напрямую по времени, без отдельной таблицы
        # очереди. Раньше здесь ОШИБОЧНО вызывался schedule_payment_auto_check,
        # рассчитанный на заказы БОТА (payment_auto_checks.order_id имеет
        # FOREIGN KEY на payments.order_id) — у сайтовых заказов нет строки в
        # payments вообще, поэтому эта вставка ломалась с "FOREIGN KEY
        # constraint failed" везде, где SQLite строго проверяет внешние ключи.

        qr_image_b64 = base64.b64encode(yk_result["qr_image_data"]).decode("ascii")
        qr_image_data_url = f"data:image/png;base64,{qr_image_b64}"

        return web.json_response({
            "order_id": order_id,
            # claim_code выдаётся только этому браузеру в момент создания заказа:
            # по нему потом проверяется статус, одного order_id недостаточно.
            "claim_code": claim_code,
            "qr_image_url": qr_image_data_url,
            "qr_url": yk_result["qr_url"],
            "amount_rub": price_rub,
        })
    except Exception as e:
        logger.error(f"Public pay/create error: {e}")
        return web.json_response({"error": "payment_creation_failed"}, status=502)


async def handle_public_pay_check(request: web.Request) -> web.Response:
    """POST /api/public/pay/check — проверяет статус анонимного платежа и,
    если оплата прошла, провижинит рабочий VPN-ключ прямо сейчас.
    Body JSON: {"order_id": "..."}
    """
    _cip = _get_client_ip(request)
    if not _rl_allowed(f"paycheck:{_cip}", 240, 3600):
        return web.json_response({"error": "rate_limited", "status": "pending"}, status=429)
    _rl_record(f"paycheck:{_cip}")
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    order_id = (data.get("order_id") or "").strip()
    if not order_id:
        return web.json_response({"error": "order_id_required"}, status=400)
    provided_code = str(data.get("claim_code") or "").strip()

    from bot.services.anonymous_purchase import check_and_complete_anonymous_payment
    result = await check_and_complete_anonymous_payment(order_id)
    if result["status"] == "not_found":
        return web.json_response({"error": "order_not_found"}, status=404)

    if result["status"] == "paid":
        expected_code = str(result.get("claim_code") or "")
        # Ссылку на подписку и код получения отдаём только тому, кто знает код
        # заказа. Иначе утёкший order_id превращался в чужую подписку и вход.
        if not (provided_code and expected_code and hmac.compare_digest(provided_code, expected_code)):
            return web.json_response({"status": "paid"})
    return web.json_response(result)


# ============================================================================
# SITE SESSIONS & OAuth (Google / Яндекс / VK) — личный кабинет на сайте.
# Сессия — подписанная HMAC cookie (без сторонних библиотек), содержит
# site_account_id и время истечения (30 дней).
# ============================================================================

_SESSION_TTL_SECONDS = 30 * 24 * 3600


def _get_session_secret() -> bytes:
    from database.requests import get_site_session_secret
    return get_site_session_secret().encode()


def _sign_session(account_id: int) -> str:
    import time
    secret = _get_session_secret()
    expires = int(time.time()) + _SESSION_TTL_SECONDS
    payload = f"{account_id}:{expires}"
    sig = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def _verify_session(cookie_value: Optional[str]) -> Optional[int]:
    import time
    if not cookie_value:
        return None
    try:
        account_id_str, expires_str, sig = cookie_value.split(":")
        payload = f"{account_id_str}:{expires_str}"
        expected_sig = hmac.new(_get_session_secret(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            return None
        if int(expires_str) < int(time.time()):
            return None
        # выход на сервере: куки, выданные раньше метки выхода, больше не действуют
        from database.db_settings import get_setting
        issued = int(expires_str) - _SESSION_TTL_SECONDS
        if issued < int(get_setting(f"site_session_min_{int(account_id_str)}", "0") or 0):
            return None
        return int(account_id_str)
    except (ValueError, AttributeError, TypeError):
        return None


# Защита пробного периода от ботов: простой rate-limit по IP в памяти
# процесса (без внешних зависимостей) + проверка Cloudflare Turnstile.
_TRIAL_RATE_LIMIT_WINDOW_SEC = 3600  # 1 час
_TRIAL_RATE_LIMIT_MAX_ATTEMPTS = 3   # максимум попыток с одного IP за окно


def _get_client_ip(request: web.Request) -> str:
    """Реальный IP клиента — учитывает заголовок от прокси (nginx), если есть.

    ВАЖНО: берём ПОСЛЕДНЕЕ значение в X-Forwarded-For, а не первое. nginx
    обычно ДОБАВЛЯЕТ реальный IP подключившегося клиента в конец цепочки
    (директива proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for),
    а не заменяет заголовок целиком — значит любой внешний запрос может
    прислать СВОЙ X-Forwarded-For с произвольным (поддельным) IP первым
    значением. Взятие первого значения без проверки превращает публичные
    эндпоинты (например /api/public/connection-status — виджет "Вы
    защищены") в оракул: можно перебором значений выяснить настоящие IP
    VPN-серверов, просто проверяя, для какого IP приходит "защищено"."""
    # v1.352: если перед nginx стоит CDN (например Cloudflare), в конце
    # X-Forwarded-For окажется адрес самого CDN и лимиты попыток станут общими
    # для всех посетителей. Тогда в окружении задают CLIENT_IP_HEADER
    # (например CF-Connecting-IP) — берём реальный IP из этого заголовка.
    # По умолчанию переменная не задана и поведение прежнее.
    custom_header = os.environ.get("CLIENT_IP_HEADER", "").strip()
    if custom_header:
        candidate = request.headers.get(custom_header, "").split(",")[0].strip()
        if candidate:
            try:
                import ipaddress as _ipaddress
                return str(_ipaddress.ip_address(candidate))
            except ValueError:
                pass
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[-1]
    return request.remote or "unknown"


_connection_status_ip_cache: dict = {"ips": set(), "checked_at": 0.0}
_CONNECTION_STATUS_CACHE_TTL = 300  # 5 минут — резолвить хосты серверов на каждый визит смысла нет


async def _get_known_vpn_server_ips() -> set:
    """Множество IP-адресов всех активных VPN-серверов (панелей). Если
    посетитель сайта заходит с одного из этих адресов — значит его трафик
    реально идёт через наш VPN (когда клиент подключён, ВЕСЬ его интернет,
    включая открытие сайта, выходит через IP сервера). Резолвится не чаще
    раза в 5 минут, чтобы не бить DNS на каждый визит виджета."""
    import time as _time
    now = _time.time()
    if now - _connection_status_ip_cache["checked_at"] < _CONNECTION_STATUS_CACHE_TTL:
        return _connection_status_ip_cache["ips"]

    import socket
    import re
    from database.db_servers import get_all_servers
    ips = set()
    for srv in get_all_servers():
        if not srv.get("is_active"):
            continue
        public_ip_raw = (srv.get("public_ip") or "").strip()
        if public_ip_raw:
            # Админ явно указал реальный(е) адрес(а) (v1.89, v1.91 — список
            # для каскадных/многоадресных серверов) — доверяем полностью,
            # DNS вообще не трогаем. Актуально, если панель за Cloudflare
            # (её домен резолвится в IP Cloudflare, а не в реальный IP
            # сервера — Cloudflare не проксирует VLESS-порты), сервер с
            # несколькими внешними IP ("Global Auto" и т.п.), или каскад
            # из нескольких серверов с разными точками выхода.
            for part in re.split(r"[,\s]+", public_ip_raw):
                part = part.strip()
                if part:
                    ips.add(part)
            continue
        host = (srv.get("host") or "").strip()
        if not host:
            continue
        try:
            resolved = socket.gethostbyname(host)
            ips.add(resolved)
        except (socket.gaierror, OSError):
            ips.add(host)  # уже голый IP, либо временно не резолвится — пробуем как есть

    _connection_status_ip_cache["ips"] = ips
    _connection_status_ip_cache["checked_at"] = now
    return ips


async def handle_public_connection_status(request: web.Request) -> web.Response:
    """GET /api/public/connection-status — для виджета "Вы защищены /
    не защищены" на витрине. Сверяет IP посетителя с адресами наших
    собственных VPN-серверов — никаких cookie или клиентских проверок,
    только реальный маршрут трафика. Если IP не наш — отдаёт страну/город
    через бесплатный гео-сервис, чтобы показать "вот что видно о вас"."""
    ip = _get_client_ip(request)
    known_ips = await _get_known_vpn_server_ips()
    protected = ip in known_ips

    result = {"ip": ip, "protected": protected, "country": None, "city": None}

    if not protected and ip and ip != "unknown":
        # IP приходит из заголовка и подставляется в URL — сверяем, что это
        # действительно IP, а не путь или параметры запроса.
        import ipaddress
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            ip = ""
    if not protected and ip:
        try:
            import aiohttp
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as session:
                # Только https: по открытому http IP клиента уходил бы к
                # стороннему сервису открытым текстом.
                async with session.get(f"https://ipwho.is/{ip}") as resp:
                    data = await resp.json()
                    if data.get("success"):
                        result["country"] = data.get("country")
                        result["city"] = data.get("city")
        except Exception as e:
            logger.debug(f"connection-status: гео-запрос не удался для {ip}: {e}")

    return web.json_response(result)


def _trial_rate_limit_check(ip: str) -> bool:
    """True, если можно пробовать — не превышен лимит попыток с этого IP."""
    return _rl_allowed(f"trial:{ip}", _TRIAL_RATE_LIMIT_MAX_ATTEMPTS, _TRIAL_RATE_LIMIT_WINDOW_SEC)


def _trial_rate_limit_record(ip: str) -> None:
    _rl_record(f"trial:{ip}")


async def _verify_turnstile_token(token: str, remote_ip: str) -> bool:
    """Проверяет токен Cloudflare Turnstile через siteverify API."""
    secret = os.environ.get("TURNSTILE_SECRET_KEY", "")
    if not secret or not token:
        return False
    try:
        import aiohttp
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "https://challenges.cloudflare.com/turnstile/v0/siteverify",
                data={"secret": secret, "response": token, "remoteip": remote_ip},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                result = await resp.json()
                return bool(result.get("success"))
    except Exception as e:
        logger.warning(f"Turnstile verification error: {e}")
        return False


def _is_trusted_app_request(request: web.Request) -> bool:
    """v1.161: запрос из нативного приложения. Если админ задал секрет
    приложения (команда /app_secret), заголовок X-Eclipse-App-Key должен
    совпадать с ним; без заданного секрета работает прежняя проверка по
    X-Eclipse-App: 1 (совместимость со старыми версиями приложения)."""
    if request.headers.get("X-Eclipse-App") != "1":
        return False
    from database.requests import get_setting
    secret = (get_setting("app_client_secret", "") or "").strip()
    if not secret:
        # Секрета нет: заголовок может подставить кто угодно, но именно так
        # работают все клиенты (Windows, Android и TV шлют только X-Eclipse-App).
        # Требование капчи сломало бы пробный период в них, поэтому доверяем,
        # а защиту включают осознанно: выдать ключ (/app_secret new) и включить
        # enforce. Потребовать капчу всегда можно через app_client_secret_compat=0.
        return (get_setting("app_client_secret_compat", "") or "1").strip() != "0"
    # Штатный порядок /app_secret: сначала новый ключ (проверка ещё выключена),
    # потом /app_secret enforce. Старые сборки без ключа работают только
    # до включения строгого режима.
    if (get_setting("app_client_secret_enforced", "") or "").strip() != "1":
        return True
    given = request.headers.get("X-Eclipse-App-Key", "")
    if not given:
        return False
    return hmac.compare_digest(given.encode("utf-8"), secret.encode("utf-8"))


_TRIAL_DENY_HTTP = {
    'banned': ('banned', 403),
    'blocked': ('trial_blocked', 403),
    'already_used': ('trial_already_used', 400),
    'new_clients_only': ('trial_new_clients_only', 400),
    'strict_identity_required': ('trial_identity_required', 400),
}


def _trial_device_extra(request: web.Request) -> list:
    """Личность устройства из заголовков Android/iOS-клиента (если защита включена)."""
    try:
        from bot.services import trial_device as _td
        if not _td.guard_enabled():
            return []
        device = _td.extract_device(request)
        return [('device', device['hash'])] if device else []
    except Exception as e:  # noqa: BLE001
        logger.debug(f'trial: не удалось определить устройство: {e}')
        return []


def _log_site_trial_refusal(request: web.Request, account: Dict[str, Any], status: Dict[str, Any], client_ip: str) -> None:
    """Журналирует отказ сайта и уведомляет админов, если пора."""
    try:
        from bot.services import trial_guard
        identities = status.get('identities') or trial_guard.site_identities(account)
        if account.get('telegram_id'):
            primary = ('telegram', str(account['telegram_id']))
        else:
            primary = ('site_account', str(account['id']))
        channel = 'app' if request.headers.get('X-Eclipse-App') == '1' else 'site'
        reason = status.get('reason') or 'already_used'
        result = trial_guard.record_refusal(
            identities,
            primary=primary,
            scope='account',
            channel=channel,
            reason=reason,
            ip=client_ip,
            user_agent=request.headers.get('User-Agent', ''),
        )
        if result.get('alert'):
            asyncio.create_task(trial_guard.send_abuse_alert(
                channel=channel,
                identities=identities,
                primary=primary,
                reason=reason,
                count=result.get('count') or 0,
                auto_banned=bool(result.get('auto_banned')),
            ))
    except Exception as e:  # noqa: BLE001
        logger.debug(f'trial: не удалось записать отказ сайта: {e}')


async def _handle_public_trial_create_impl(request: web.Request) -> web.Response:
    """POST /api/public/trial/create — активирует бесплатный пробный период
    для текущего залогиненного аккаунта (по коду или OAuth). Без оплаты —
    сразу провижинит рабочий ключ, как и обычная покупка.

    Защищено от ботов: rate-limit по IP + обязательная проверка Cloudflare
    Turnstile (токен передаётся в теле запроса как turnstile_token)."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    from bot.services.license import is_feature_available as _lic_ok
    if not _lic_ok("trial_period"):
        return web.json_response(
            {"error": "feature_unavailable", "message": "Пробный период недоступен."}, status=403,
        )

    client_ip = _get_client_ip(request)
    if not _trial_rate_limit_check(client_ip):
        return web.json_response(
            {"error": "rate_limited", "message": "Слишком много попыток. Попробуйте позже."},
            status=429,
        )

    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}

    # Запрос из нативного приложения (не браузер) — Cloudflare Turnstile
    # там технически невозможен без встроенного WebView-виджета. Пропускаем
    # проверку капчи для этого канала: реальная защита от накрутки триалов
    # здесь — rate-limit по IP (уже проверен выше) и обязательное требование
    # настоящей авторизованной сессии (код из бота или OAuth), а не просто
    # этот заголовок — он не секрет и не заменяет капчу как таковую.
    is_app_request = _is_trusted_app_request(request)
    if not is_app_request:
        turnstile_token = body.get("turnstile_token", "")
        if not await _verify_turnstile_token(turnstile_token, client_ip):
            _trial_rate_limit_record(client_ip)
            return web.json_response(
                {"error": "captcha_failed", "message": "Не удалось подтвердить, что вы не робот. Попробуйте ещё раз."},
                status=400,
            )

    from database.requests import (
        is_trial_enabled, get_trial_tariff_id, get_site_account_by_id,
        create_anonymous_purchase, link_purchase_to_account,
        save_anonymous_purchase_provisioning, mark_anonymous_purchase_paid,
        get_anonymous_purchase_by_order_id, get_user_internal_id, mark_trial_used,
    )

    if not is_trial_enabled():
        return web.json_response({"error": "trial_disabled", "message": "Пробный период сейчас недоступен."}, status=400)

    trial_tariff_id = get_trial_tariff_id()
    if not trial_tariff_id:
        return web.json_response({"error": "trial_not_configured", "message": "Пробный период не настроен."}, status=400)

    account = get_site_account_by_id(account_id)
    if not account:
        return web.json_response({"error": "account_not_found"}, status=404)

    from bot.services import trial_guard

    already_used = _site_account_used_trial(account_id, trial_tariff_id, account.get("telegram_id"))
    device_extra = _trial_device_extra(request)
    status = trial_guard.status_site(
        account,
        used_trial=already_used,
        is_new_client=_site_account_is_new_client(account),
        extra_identities=device_extra,
    )
    if not status["allowed"]:
        _log_site_trial_refusal(request, account, status, client_ip)
        code, http_status = _TRIAL_DENY_HTTP.get(status["reason"], ("trial_already_used", 400))
        return web.json_response(
            {"error": code, "message": status["message"]},
            status=http_status,
        )

    try:
        claim = trial_guard.claim_site(
            account,
            channel='app' if request.headers.get("X-Eclipse-App") == "1" else 'site',
            extra_identities=device_extra,
        )
    except Exception as _claim_err:
        logger.error(f"trial: не удалось зафиксировать выдачу для сайта {account_id}: {_claim_err}")
        return web.json_response(
            {"error": "trial_creation_failed", "message": "Не удалось активировать пробный период. Попробуйте позже."},
            status=502,
        )
    if not claim.get("ok"):
        _log_site_trial_refusal(
            request, account,
            {"reason": "already_used", "identities": trial_guard.site_identities(account)},
            client_ip,
        )
        return web.json_response(
            {"error": "trial_already_used", "message": trial_guard.REASON_MESSAGES["already_used"]},
            status=400,
        )

    order_id = _generate_public_order_id()
    issued = False
    try:
        create_anonymous_purchase(order_id, trial_tariff_id, from_app=request.headers.get("X-Eclipse-App") == "1", platform=_request_platform(request))
        link_purchase_to_account(order_id, account_id)

        from bot.services.anonymous_purchase import provision_anonymous_vpn_key
        result = await provision_anonymous_vpn_key(trial_tariff_id, order_id, site_account_id=account_id)
        issued = True
        save_anonymous_purchase_provisioning(order_id, result["key_id"], result["sub_url"], result["placeholder_user_id"])
        mark_anonymous_purchase_paid(order_id, "trial")  # без реального платежа, просто маркер завершения
        _mark_app_client(request, result["placeholder_user_id"])
        _trial_rate_limit_record(client_ip)  # v1.157: считаем и успешные выдачи (раньше — только провалы капчи)

        if account.get("telegram_id"):
            real_user_id = get_user_internal_id(account["telegram_id"])
            if real_user_id:
                mark_trial_used(real_user_id)

        # Уведомление админам о выдаче пробного периода с сайта — раньше
        # отсутствовало (единственный путь оформления, не заходящий в
        # provision_anonymous_vpn_key через уже уведомляющие обёртки).
        try:
            from bot.services.notifications import notify_admins_payment
            from bot.utils.runtime_state import get_bot_instance
            from database.requests import get_tariff_by_id

            trial_tariff = get_tariff_by_id(trial_tariff_id)
            buyer_label = f"🌐 сайт ({account_id})"
            if account.get("email"):
                buyer_label = f"🌐 {account['email']}"
            elif account.get("provider"):
                buyer_label = f"🌐 сайт ({account['provider']})"

            notify_order = {
                "order_id": order_id,
                "user_id": None,
                "_site_buyer_label": buyer_label,
                "from_app": request.headers.get("X-Eclipse-App") == "1",
                "_payment_action": "trial",
                "tariff_id": trial_tariff_id,
                "tariff_name": trial_tariff.get("name") if trial_tariff else "—",
                "vpn_key_id": result["key_id"],
                "payment_type": "trial",
                "final_amount_cents": 0,
                "price_rub": 0,
            }
            bot_instance = get_bot_instance()
            if bot_instance:
                await notify_admins_payment(bot_instance, notify_order)
        except Exception as notify_err:
            logger.warning(f"Ошибка отправки уведомления админам о пробном периоде с сайта order={order_id}: {notify_err}")

        purchase = get_anonymous_purchase_by_order_id(order_id)
        return web.json_response({
            "status": "paid",
            "claim_code": purchase["claim_code"],
            "sub_url": result["sub_url"],
        })
    except Exception as e:
        if not issued:
            trial_guard.release_claim(claim)
        logger.error(f"Public trial creation error: {e}")
        return web.json_response({"error": "trial_creation_failed", "message": "Не удалось активировать пробный период. Попробуйте позже."}, status=502)


_TRIAL_IN_PROGRESS_ACCOUNTS: set = set()
_TRIAL_IN_PROGRESS_IPS: set = set()


async def handle_public_trial_create(request: web.Request) -> web.Response:
    """v1.186: обёртка над выдачей пробника. Пока запрос одного аккаунта или одного IP
    ещё выполняется, параллельные запросы отклоняются — иначе несколько одновременных
    запросов проходили проверку «ещё не брал» до того, как первый ключ был записан,
    и один аккаунт получал несколько пробных ключей."""
    account_id = _verify_session(request.cookies.get("site_session"))
    client_ip = _get_client_ip(request)
    if account_id and (account_id in _TRIAL_IN_PROGRESS_ACCOUNTS or client_ip in _TRIAL_IN_PROGRESS_IPS):
        return web.json_response(
            {"error": "in_progress", "message": "Пробный период уже оформляется. Подождите несколько секунд."},
            status=429,
        )
    if account_id:
        _TRIAL_IN_PROGRESS_ACCOUNTS.add(account_id)
        _TRIAL_IN_PROGRESS_IPS.add(client_ip)
    try:
        return await _handle_public_trial_create_impl(request)
    finally:
        _TRIAL_IN_PROGRESS_ACCOUNTS.discard(account_id)
        _TRIAL_IN_PROGRESS_IPS.discard(client_ip)


def _get_site_base_url(request: web.Request) -> str:
    from database.requests import get_effective_webapp_url
    default_host = get_effective_webapp_url().replace("https://", "").replace("http://", "").rstrip("/")
    scheme = request.headers.get("X-Forwarded-Proto", "https")
    host = request.headers.get("Host", default_host)
    return f"{scheme}://{host}"


async def handle_oauth_providers(request: web.Request) -> web.Response:
    """GET /api/public/oauth/providers — какие провайдеры реально
    настроены на сервере (чтобы фронтенд не показывал нерабочие кнопки)."""
    from bot.services.oauth import get_configured_providers
    return web.json_response({"providers": get_configured_providers()})


def _is_valid_pkce_challenge(challenge: str) -> bool:
    return 32 <= len(challenge) <= 128 and all(ch.isalnum() or ch in "-_" for ch in challenge)


async def handle_oauth_start(request: web.Request) -> web.Response:
    """GET /auth/{provider}/start — редирект на страницу авторизации провайдера."""
    provider = request.match_info.get("provider", "")
    from bot.services.oauth import OAUTH_PROVIDERS, is_provider_configured, build_authorize_url

    if provider not in OAUTH_PROVIDERS:
        return web.Response(text="Неизвестный провайдер входа.", status=404)
    if not is_provider_configured(provider):
        return web.Response(text=f"Вход через {provider} сейчас не настроен на сервере.", status=503)

    state = _secrets_mod.token_urlsafe(24)
    redirect_uri = f"{_get_site_base_url(request)}/auth/{provider}/callback"
    # В приложении браузер помнит прошлый вход: без выбора после «Выйти» вернётся тот же аккаунт.
    url = build_authorize_url(provider, redirect_uri, state, choose_account=request.query.get("client") == "app")

    resp = web.HTTPFound(url)
    resp.set_cookie("oauth_state", state, max_age=600, httponly=True, secure=True, samesite="Lax")

    # Если пользователь уже залогинен (например, вошёл по коду из бота) и
    # нажал "привязать OAuth" — запоминаем, к какому аккаунту привязывать.
    existing_account_id = _verify_session(request.cookies.get("site_session"))
    if existing_account_id and request.query.get("link") == "1":
        resp.set_cookie("oauth_link_account_id", str(existing_account_id), max_age=600, httponly=True, secure=True, samesite="Lax")

    # Запрос из нативного Android-приложения (?client=app) — запоминаем,
    # чтобы в конце callback'а вернуть код обмена сессии вместо cookie
    # (cookie браузера всё равно не попадёт в OkHttp-клиент приложения).
    if request.query.get("client") == "app":
        resp.set_cookie("oauth_client", "app", max_age=600, httponly=True, secure=True, samesite="Lax")
        # v1.162: PKCE — приложение передаёт code_challenge (base64url от SHA-256 verifier)
        _challenge = (request.query.get("code_challenge") or "").strip()
        if _is_valid_pkce_challenge(_challenge):
            resp.set_cookie("oauth_challenge", _challenge, max_age=600, httponly=True, secure=True, samesite="Lax")

    return resp


async def handle_oauth_callback(request: web.Request) -> web.Response:
    """GET /auth/{provider}/callback — обмен кода на данные пользователя,
    создание/поиск аккаунта, установка сессии."""
    provider = request.match_info.get("provider", "")
    from bot.services.oauth import OAUTH_PROVIDERS, exchange_code_for_user_info

    if provider not in OAUTH_PROVIDERS:
        return web.Response(text="Неизвестный провайдер входа.", status=404)
    from bot.services.oauth import is_provider_configured
    if not is_provider_configured(provider):
        return web.Response(text="Вход через этот сервис отключён.", status=403)

    code = request.query.get("code")
    state = request.query.get("state")
    cookie_state = request.cookies.get("oauth_state")
    if not code or not state or not cookie_state or not hmac.compare_digest(state.encode(), cookie_state.encode()):
        return web.Response(text="Не удалось подтвердить запрос авторизации. Попробуйте войти заново.", status=400)

    redirect_uri = f"{_get_site_base_url(request)}/auth/{provider}/callback"
    try:
        user_info = await exchange_code_for_user_info(provider, code, redirect_uri)
    except Exception as e:
        logger.error(f"OAuth callback error ({provider}): {e}")
        return web.Response(text="Не удалось авторизоваться. Попробуйте ещё раз.", status=502)

    if not user_info.get("provider_user_id"):
        return web.Response(text="Провайдер не вернул идентификатор пользователя.", status=502)

    from database.requests import get_or_create_site_account, attach_oauth_to_existing_account

    link_account_id = request.cookies.get("oauth_link_account_id")
    _session_account = _verify_session(request.cookies.get("site_session"))
    if link_account_id and not (_session_account and str(_session_account) == str(link_account_id)):
        # v1.155: cookie без подтверждения подписанной сессией — игнорируем (защита от захвата аккаунта)
        link_account_id = None
    if link_account_id:
        ok = attach_oauth_to_existing_account(
            int(link_account_id), provider, user_info["provider_user_id"],
            email=user_info.get("email"), display_name=user_info.get("display_name"),
        )
        if not ok:
            resp = web.Response(text="Этот аккаунт уже привязан к другому пользователю сайта.", status=409)
            resp.del_cookie("oauth_state")
            resp.del_cookie("oauth_link_account_id")
            return resp
        account_id = int(link_account_id)
    else:
        account = get_or_create_site_account(
            provider, user_info["provider_user_id"],
            email=user_info.get("email"), display_name=user_info.get("display_name"),
            referred_by_code=request.cookies.get("site_ref_code"),
        )
        account_id = account["id"]

    is_app_client = request.cookies.get("oauth_client") == "app"

    if is_app_client:
        # Запрос из приложения — браузерная cookie бесполезна для OkHttp
        # клиента приложения. Возвращаем одноразовый короткоживущий код
        # обмена через deep-link в приложение вместо cookie.
        from database.requests import create_oauth_exchange_code
        exchange_code = create_oauth_exchange_code(account_id, code_challenge=request.cookies.get("oauth_challenge") or None)
        resp = web.HTTPFound(f"eclipsevpn://oauth-callback?code={exchange_code}")
        resp.del_cookie("oauth_state")
        resp.del_cookie("oauth_link_account_id")
        resp.del_cookie("oauth_client")
        return resp

    session_value = _sign_session(account_id)
    # Вход — сразу в кабинет («/shop» сам переведёт туда); привязка — обратно на «Способы входа»
    resp = web.HTTPFound("/shop#account" if link_account_id else "/shop")
    resp.set_cookie("site_session", session_value, max_age=_SESSION_TTL_SECONDS, httponly=True, secure=True, samesite="Lax")
    resp.del_cookie("oauth_state")
    resp.del_cookie("oauth_link_account_id")
    resp.del_cookie("oauth_client")
    return resp


async def handle_zvonok_postback(request: web.Request) -> web.Response:
    """GET /api/public/zvonok/postback — постбек (вебхук) от zvonok.com,
    приходит МГНОВЕННО при завершении звонка (успех или неответ), в
    отличие от периодического опроса их API. Настраивается на стороне
    zvonok.com отдельно для каждого из двух событий (см. дев-панель →
    Подтверждение номера → Постбеки):

    Успешный дозвон:
      https://ТВОЙ-ДОМЕН/api/public/zvonok/postback?call_id={{ct_call_id}}&result=ok
    Нет ответа на звонок:
      https://ТВОЙ-ДОМЕН/api/public/zvonok/postback?call_id={{ct_call_id}}&result=no_answer

    Не критичен для работы верификации — опрос API остаётся резервным
    вариантом, если постбек не настроен или не дошёл (см.
    check_phone_confirmation)."""
    from database.requests import get_zvonok_postback_token

    token = request.query.get("token", "").strip()
    expected_token = get_zvonok_postback_token()
    if not token or not hmac.compare_digest(token, expected_token):
        logger.warning("Zvonok postback: отклонён запрос с неверным/отсутствующим token")
        return web.Response(text="forbidden", status=403)

    call_id = request.query.get("call_id", "").strip()
    result = request.query.get("result", "").strip()
    if not call_id or result not in ("ok", "no_answer"):
        return web.Response(text="bad_request", status=400)

    from bot.services.zvonok_verification import save_postback_status
    save_postback_status(call_id, confirmed=(result == "ok"))
    return web.Response(text="ok")


# v1.155: call_id привязан к номеру, для которого был запрошен звонок, и одноразовый
_ZV_CALL_BINDINGS: Dict[str, tuple] = {}
_ZV_CALL_TTL_SECONDS = 1800


def _zv_norm_phone(phone: str) -> str:
    from bot.services.trial_phone_registry import normalize_phone
    return normalize_phone(phone or "")


def _zv_bind_call(call_id, phone: str) -> None:
    import time as _t
    now = _t.time()
    for k in [k for k, v in _ZV_CALL_BINDINGS.items() if now - v[1] > _ZV_CALL_TTL_SECONDS]:
        _ZV_CALL_BINDINGS.pop(k, None)
    _ZV_CALL_BINDINGS[str(call_id)] = [_zv_norm_phone(phone), now, 0]


def _zv_call_matches(call_id, phone: str) -> bool:
    import time as _t
    entry = _ZV_CALL_BINDINGS.get(str(call_id))
    if not entry or _t.time() - entry[1] > _ZV_CALL_TTL_SECONDS:
        return False
    return entry[0] == _zv_norm_phone(phone)


def _zv_code_attempt_ok(call_id) -> bool:
    """v1.157: не более 5 попыток ввода кода на один звонок (защита от подбора)."""
    entry = _ZV_CALL_BINDINGS.get(str(call_id))
    if not entry:
        return False
    entry[2] += 1
    if entry[2] > 5:
        _ZV_CALL_BINDINGS.pop(str(call_id), None)
        return False
    return True


def _zv_consume_call(call_id) -> None:
    _ZV_CALL_BINDINGS.pop(str(call_id), None)


def _phone_calls_hour_limit() -> int:
    """Сколько звонков подтверждения в час на весь сайт (настройка phone_calls_hour_limit, по умолчанию 100)."""
    try:
        from database.requests import get_setting
        return max(1, int(get_setting("phone_calls_hour_limit", "100") or 100))
    except Exception:
        return 100


async def _alert_phone_cap(cap: int) -> None:
    from bot.services.anonymous_purchase import _alert_admins
    await _alert_admins(
        "⚠️ <b>Достигнут лимит звонков подтверждения на сайте</b>\n\n"
        f"За последний час заказано {cap} звонков — новые временно отклоняются. "
        "Если это не наплыв клиентов, кто-то пытается заказывать звонки на чужие номера. "
        "Лимит — настройка phone_calls_hour_limit."
    )


async def handle_public_auth_phone_request(request: web.Request) -> web.Response:
    # v1.157: лимиты — каждый звонок стоит денег и беспокоит владельца номера
    _ip = _get_client_ip(request)
    try:
        _rb = await request.json()
    except Exception:
        _rb = {}
    _ph = _zv_norm_phone((_rb.get("phone") or "").strip()) if isinstance(_rb, dict) else ""
    if not _rl_allowed(f"phreq-ip:{_ip}", 10, 3600) or (_ph and not _rl_allowed(f"phreq-ph:{_ph}", 3, 600)):
        return web.json_response(
            {"error": "rate_limited", "message": "Слишком много запросов. Попробуйте позже."}, status=429
        )
    # Общий потолок звонков на весь сайт: с множества адресов нельзя заказать сотни звонков на чужие номера
    _cap = _phone_calls_hour_limit()
    if not _rl_allowed("phreq-all", _cap, 3600):
        if _rl_allowed("phreq-all-alert", 1, 3600):
            _rl_record("phreq-all-alert")
            asyncio.create_task(_alert_phone_cap(_cap))
        return web.json_response(
            {"error": "rate_limited", "message": "Подтверждение по звонку временно недоступно. Попробуйте позже или войдите другим способом."},
            status=429,
        )
    _rl_record("phreq-all")
    _rl_record(f"phreq-ip:{_ip}")
    if _ph:
        _rl_record(f"phreq-ph:{_ph}")
    resp = await _handle_public_auth_phone_request_impl(request)
    try:
        payload = json.loads(resp.text)
        if payload.get("status") == "ok" and payload.get("call_id"):
            body = await request.json()
            _zv_bind_call(payload["call_id"], (body.get("phone") or "").strip())
    except Exception as e:
        logger.warning(f"Не удалось привязать call_id к номеру: {e}")
    return resp


async def _handle_public_auth_phone_request_impl(request: web.Request) -> web.Response:
    """POST /api/public/auth/phone/request — инициирует вход по номеру
    телефона (отдельный, полноценный способ входа — НЕ путать с
    /trial/phone/request, который лишь защита от повторного пробника
    для уже залогиненного аккаунта). Сессия ещё не нужна — это САМ вход."""
    from database.requests import is_site_auth_method_enabled

    if not is_site_auth_method_enabled('phone'):
        return web.json_response({"error": "method_disabled", "message": "Вход по телефону сейчас недоступен."}, status=400)

    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    phone = (body.get("phone") or "").strip()
    if not phone:
        return web.json_response({"error": "phone_required", "message": "Укажите номер телефона."}, status=400)

    # Звоним на номер в международном виде: «909…» без кода страны Zvonok
    # может не распознать, и человек попадёт в другую личность на сайте.
    from bot.services.trial_phone_registry import normalize_phone
    normalized_phone = normalize_phone(phone)
    call_phone = ("+" + normalized_phone) if normalized_phone else phone

    from database.requests import get_zvonok_verification_method
    import bot.services.zvonok_verification as zv

    method = get_zvonok_verification_method()

    if method == "pincode":
        # Мы сами звоним клиенту — код нужно показать ему НА САЙТЕ
        # заранее, он вводит его с клавиатуры телефона во время звонка.
        result = await zv.request_phone_confirmation_pincode(call_phone)
        if not result or not result.get("pincode"):
            return web.json_response(
                {"error": "verification_unavailable", "message": "Вход по телефону временно недоступен, попробуйте позже."},
                status=503,
            )
        return web.json_response({"status": "ok", "method": "pincode", "pincode": result["pincode"], "call_id": result.get("call_id")})

    if method == "flashcall_real":
        # Настоящий Flash Call — клиент читает последние 4 цифры номера,
        # с которого ему позвонили, вводит их у нас на сайте.
        result = await zv.request_phone_confirmation_flashcall_real(call_phone)
        if not result or not result.get("call_id"):
            return web.json_response(
                {"error": "verification_unavailable", "message": "Вход по телефону временно недоступен, попробуйте позже."},
                status=503,
            )
        return web.json_response({"status": "ok", "method": "flashcall_real", "call_id": result["call_id"]})

    if method == "voice_code":
        # Робот диктует код — клиент вводит услышанное у нас на сайте.
        result = await zv.request_phone_confirmation_voice_code(call_phone)
        if not result or not result.get("call_id"):
            return web.json_response(
                {"error": "verification_unavailable", "message": "Вход по телефону временно недоступен, попробуйте позже."},
                status=503,
            )
        return web.json_response({"status": "ok", "method": "voice_code", "call_id": result["call_id"]})

    if method == "press_digit":
        result = await zv.request_phone_confirmation_press_digit(call_phone)
        if not result or not result.get("call_id"):
            return web.json_response(
                {"error": "verification_unavailable", "message": "Вход по телефону временно недоступен, попробуйте позже."},
                status=503,
            )
        return web.json_response({"status": "ok", "method": "press_digit", "call_id": result["call_id"]})

    result = await zv.request_phone_confirmation(call_phone)
    if not result or not result.get("allowed_phones_for_call"):
        return web.json_response(
            {"error": "verification_unavailable", "message": "Вход по телефону временно недоступен, попробуйте позже."},
            status=503,
        )
    return web.json_response({
        "status": "ok",
        "method": "flash_call",
        "allowed_phones_for_call": result["allowed_phones_for_call"],
        "call_id": result.get("call_id"),
    })


async def handle_public_auth_phone_check(request: web.Request) -> web.Response:
    """POST /api/public/auth/phone/check — проверяет подтверждение
    номера (опрашивает zvonok.com напрямую по номеру — своего локального
    состояния тут не нужно, в отличие от /trial/phone/check, где важно
    привязать подтверждение к конкретной уже начатой сессии). При
    успехе — находит/создаёт сайт-аккаунт по этому номеру и выдаёт сессию."""
    from database.requests import is_site_auth_method_enabled

    if not is_site_auth_method_enabled('phone'):
        return web.json_response({"error": "method_disabled"}, status=400)

    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    phone = (body.get("phone") or "").strip()
    call_id = body.get("call_id")
    if not phone or not call_id:
        return web.json_response({"error": "phone_required"}, status=400)
    if not _zv_call_matches(call_id, phone):
        return web.json_response({"status": "ok", "verified": False, "message": "Запросите звонок заново."})

    from database.requests import get_zvonok_verification_method
    import bot.services.zvonok_verification as zv

    method = get_zvonok_verification_method()
    if method in ("voice_code", "flashcall_real"):
        # Здесь клиент присылает то, что ему продиктовал робот, либо
        # последние 4 цифры номера, с которого поступил звонок —
        # сверяем ЛОКАЛЬНО с тем, что мы сами получили при инициации
        # звонка (не требует похода к API Zvonok).
        entered_code = (body.get("entered_code") or "").strip()
        if not entered_code:
            msg = "Введите код, который продиктовал робот." if method == "voice_code" else "Введите 4 цифры номера, с которого поступил звонок."
            return web.json_response({"status": "ok", "verified": False, "message": msg})
        _phk = re.sub(r"\D", "", phone)
        if not _rl_allowed(f"phfail:{_phk}", 10, 3600):
            return web.json_response({"status": "ok", "verified": False, "message": "Слишком много неверных попыток. Попробуйте позже."})
        if not _zv_code_attempt_ok(call_id):
            return web.json_response({"status": "ok", "verified": False, "message": "Слишком много попыток. Запросите звонок заново."})
        confirmed = zv.check_voice_code(call_id, entered_code)
        if not confirmed:
            _rl_record(f"phfail:{_phk}")
    else:
        # Кэшу постбека доверяем ТОЛЬКО для flash_call ("Звонок на
        # проверочный номер") — там "Успешный дозвон" на стороне Zvonok
        # действительно означает "подтверждено". Для методов с кодом/
        # цифрой (pincode, press_digit) "Успешный дозвон" может
        # означать лишь "абонент ответил", а НЕ "ввёл верный код" —
        # доверять кэшу здесь опасно, даже если постбек для этой
        # кампании случайно окажется настроен.
        confirmed = await zv.check_phone_confirmation(call_id, trust_postback_cache=(method == "flash_call"))

    if not confirmed:
        return web.json_response({"status": "ok", "verified": False})
    _zv_consume_call(call_id)

    from bot.services.trial_phone_registry import normalize_phone, get_telegram_id_for_verified_phone

    normalized = normalize_phone(phone)
    existing_telegram_id = get_telegram_id_for_verified_phone(normalized)
    if existing_telegram_id:
        # Этот номер уже подтверждался через бота (например, при получении
        # пробного периода) — узнаём в нём того же человека и входим в его
        # СУЩЕСТВУЮЩИЙ Telegram-аккаунт со всей историей, а не заводим
        # отдельный пустой аккаунт с provider='phone'.
        from database.db_accounts import _get_or_create_telegram_site_account
        account = _get_or_create_telegram_site_account(existing_telegram_id, referred_by_code=request.cookies.get("site_ref_code"))
        account_type = "telegram"
        # Номер телефона со временем может перейти к другому человеку у
        # оператора связи — звонок подтвердит ЕГО, а не прежнего
        # владельца, поэтому предупреждаем владельца аккаунта на каждый
        # такой вход, чтобы он мог отвязать номер кнопкой «Это не я».
        try:
            from bot.handlers.user.keys import notify_phone_login_by_telegram_id
            asyncio.create_task(notify_phone_login_by_telegram_id(existing_telegram_id, normalized))
        except Exception as notify_err:
            logger.warning(f"Не удалось запланировать уведомление о входе по телефону: {notify_err}")
    else:
        from database.db_accounts import get_or_create_site_account_by_phone
        account = get_or_create_site_account_by_phone(normalized, referred_by_code=request.cookies.get("site_ref_code"))
        account_type = "phone"

    # Вход по номеру — номер подтверждён звонком, значит это тот же человек:
    # пишем его в общий реестр, который читает бот (как и привязку в кабинете).
    try:
        from bot.services.trial_phone_registry import register_site_account_phone
        register_site_account_phone(normalized, account["id"], account.get("telegram_id"))
    except Exception as e:
        logger.warning(f"Реестр номеров: вход по номеру для аккаунта {account.get('id')} не записан: {e}")

    session_value = _sign_session(account["id"])
    resp = web.json_response({"status": "ok", "verified": True, "account_type": account_type})
    resp.set_cookie("site_session", session_value, max_age=_SESSION_TTL_SECONDS, httponly=True, secure=True, samesite="Lax")
    return resp


async def handle_public_account_session_login(request: web.Request) -> web.Response:
    """POST /api/public/account/session-login — вход по коду (из бота ИЛИ
    коду покупки на сайте), устанавливает сессионную cookie для дальнейших
    визитов без повторного ввода кода."""
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    code = (data.get("code") or "").strip()
    if not code:
        return web.json_response({"ok": False, "message": "Введите код."}, status=400)

    _login_ip = _get_client_ip(request)
    if not _rl_allowed(f"login-fail:{_login_ip}", 10, 600):
        return web.json_response({"ok": False, "message": "Слишком много неудачных попыток. Попробуйте через 10 минут."}, status=429)

    from database.requests import consume_site_login_code, is_site_auth_method_enabled
    from database.db_accounts import _get_or_create_telegram_site_account

    telegram_id = consume_site_login_code(code) if is_site_auth_method_enabled('code') else None
    if telegram_id:
        account = _get_or_create_telegram_site_account(telegram_id, referred_by_code=request.cookies.get("site_ref_code"))
        session_value = _sign_session(account["id"])
        resp = web.json_response({"ok": True, "account_type": "telegram"})
        resp.set_cookie("site_session", session_value, max_age=_SESSION_TTL_SECONDS, httponly=True, secure=True, samesite="Lax")
        return resp

    # Не код из бота — пробуем как claim_code анонимной покупки
    from database.requests import get_anonymous_purchase_by_claim_code, link_purchase_to_account

    purchase = get_anonymous_purchase_by_claim_code(code)
    if not purchase or not purchase.get("vpn_key_id"):
        _rl_record(f"login-fail:{_login_ip}")
        return web.json_response({"ok": False, "message": "Код не найден или ключ ещё не готов. Проверьте правильность ввода."})

    site_account_id = purchase.get("site_account_id")
    if not site_account_id:
        from database.requests import get_or_create_site_account
        # Гостевая покупка без аккаунта — создаём лёгкий "виртуальный" аккаунт
        # на основе claim_code, чтобы дать такую же сессию
        account = get_or_create_site_account("guest_code", code.strip().upper())
        link_purchase_to_account(purchase["order_id"], account["id"])
        site_account_id = account["id"]

    if (purchase.get("yookassa_payment_id") or "") == "trial":
        try:
            from bot.services import trial_guard
            trial_guard.transfer_site_trial(site_account_id, None)
        except Exception as _e:  # noqa: BLE001
            logger.warning(f"claim login: не удалось перенести отметку о пробнике: {_e}")

    session_value = _sign_session(site_account_id)
    resp = web.json_response({"ok": True, "account_type": "guest"})
    resp.set_cookie("site_session", session_value, max_age=_SESSION_TTL_SECONDS, httponly=True, secure=True, samesite="Lax")
    return resp


async def handle_public_account_email_start(request: web.Request) -> web.Response:
    """POST /api/public/account/email/start — отправляет 6-значный код входа на почту.
    Body JSON: {"email": "..."}"""
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"ok": False, "error": "invalid_json"}, status=400)

    from bot.services import email_sender
    from database.requests import create_email_login_code, get_effective_brand_name, is_site_auth_method_enabled

    if not is_site_auth_method_enabled('email') or not email_sender.is_email_configured():
        return web.json_response(
            {"ok": False, "error": "email_disabled", "message": "Вход по Email сейчас недоступен."}, status=503
        )
    email = email_sender.normalize_email(data.get("email")) if isinstance(data, dict) else None
    if not email:
        return web.json_response({"ok": False, "error": "invalid_email", "message": "Проверьте адрес почты."}, status=400)

    # Лимит за сутки ограничивает и подбор: каждый новый код даёт ещё 5 попыток ввода
    _ip = _get_client_ip(request)
    if (not _rl_allowed(f"email-ip:{_ip}", 10, 3600)
            or not _rl_allowed(f"email-to:{email}", 3, 600)
            or not _rl_allowed(f"email-to-day:{email}", 10, 86400)):
        return web.json_response(
            {"ok": False, "error": "rate_limited", "message": "Слишком много запросов. Попробуйте позже."}, status=429
        )
    _rl_record(f"email-ip:{_ip}")
    _rl_record(f"email-to:{email}")
    _rl_record(f"email-to-day:{email}")

    code = create_email_login_code(email)
    try:
        await asyncio.to_thread(email_sender.send_login_code, email, code, get_effective_brand_name())
    except Exception as e:
        logger.error(f"Не удалось отправить код входа на почту: {e}")
        return web.json_response(
            {"ok": False, "error": "send_failed", "message": "Не удалось отправить письмо. Попробуйте позже."}, status=502
        )
    return web.json_response({"ok": True, "expires_in": 600})


async def handle_public_account_email_verify(request: web.Request) -> web.Response:
    """POST /api/public/account/email/verify — вход по коду с почты. Аккаунт всегда
    свой (provider='email'): с аккаунтами Google/Яндекс/VK и Telegram с той же почтой
    не объединяется, привязка — обычными способами из кабинета.
    Body JSON: {"email": "...", "code": "123456"}; приложение добавляет
    "client": "app" и "code_challenge" (PKCE) и получает exchange_code вместо cookie."""
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"ok": False, "error": "invalid_json"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"ok": False, "error": "invalid_json"}, status=400)

    from bot.services.email_sender import normalize_email
    from database.requests import (
        consume_email_login_code, create_oauth_exchange_code, is_site_auth_method_enabled,
        resolve_email_login_account,
    )

    is_app_client = data.get("client") == "app"
    code_challenge = str(data.get("code_challenge") or "").strip()
    if is_app_client and not _is_valid_pkce_challenge(code_challenge):
        return web.json_response({"ok": False, "error": "invalid_challenge", "message": "Обновите приложение."}, status=400)

    _ip = _get_client_ip(request)
    if not _rl_allowed(f"email-fail:{_ip}", 10, 600):
        return web.json_response(
            {"ok": False, "error": "rate_limited", "message": "Слишком много неудачных попыток. Попробуйте через 10 минут."},
            status=429,
        )
    email = normalize_email(data.get("email"))
    code = str(data.get("code") or "").strip()
    if not is_site_auth_method_enabled('email') or not email or not consume_email_login_code(email, code):
        _rl_record(f"email-fail:{_ip}")
        return web.json_response({"ok": False, "error": "invalid_code", "message": "Код неверный или истёк."}, status=400)

    # Почта — такой же контакт, как номер: если адрес уже привязан к аккаунту
    # Telegram/Google/Яндекс, входим в НЕГО с подпиской и историей, а не в
    # пустой аккаунт. Новый аккаунт — только если адреса нет ни у кого.
    account = resolve_email_login_account(
        email, referred_by_code=request.cookies.get("site_ref_code"),
    )
    account_type = (
        "telegram" if account.get("telegram_id")
        else "email" if (account.get("provider") or "") == "email"
        else "oauth"
    )
    # Вход в аккаунт, привязанный к Telegram, — повод уведомить владельца:
    # письмо с кодом мог получить и посторонний, а «❌ Это не я» отвяжет почту.
    if account.get("telegram_id"):
        try:
            from bot.handlers.user.keys import notify_email_login_by_telegram_id
            asyncio.create_task(notify_email_login_by_telegram_id(
                int(account["telegram_id"]), email, int(account["id"]),
            ))
        except Exception as notify_err:  # noqa: BLE001 — вход важнее уведомления
            logger.warning(f"Не удалось запланировать уведомление о входе по почте: {notify_err}")
    if is_app_client:
        return web.json_response({
            "ok": True, "exchange_code": create_oauth_exchange_code(account["id"], code_challenge=code_challenge),
            "account_type": account_type,
        })
    resp = web.json_response({"ok": True, "account_type": account_type})
    resp.set_cookie("site_session", _sign_session(account["id"]), max_age=_SESSION_TTL_SECONDS, httponly=True, secure=True, samesite="Lax")
    return resp


async def handle_public_account_email_change_start(request: web.Request) -> web.Response:
    """POST /api/public/account/email/change/start — код подтверждения на НОВЫЙ адрес.

    Смена почты, в отличие от входа по почте, ничего не меняет до подтверждения:
    код уходит на новый адрес, и только после него адрес переезжает в аккаунт.
    Body JSON: {"email": "..."}"""
    account_id = _resolve_account_id_for_request(request)
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла, войдите заново."}, status=401)

    try:
        data = await request.json()
    except json.JSONDecodeError:
        data = {}

    from bot.services import email_sender
    from database.requests import get_effective_brand_name, get_site_account_by_id

    if not email_sender.is_email_configured():
        return web.json_response(
            {"ok": False, "error": "email_disabled", "message": "Смена почты сейчас недоступна."}, status=503
        )
    email = email_sender.normalize_email((data or {}).get("email"))
    if not email:
        return web.json_response({"ok": False, "message": "Проверьте адрес почты."}, status=400)

    account = get_site_account_by_id(account_id) or {}
    current = (account.get("email") or "").strip().lower()
    if current == email:
        return web.json_response({"ok": False, "message": "Это уже ваша почта."}, status=409)
    from database.requests import email_taken
    # Занятый адрес НЕ блокирует запрос кода: код из письма подтверждает
    # владение ящиком, и после него адрес можно перевести на этот аккаунт.
    taken_by_other = email_taken(email, exclude_id=account_id)

    _ip = _get_client_ip(request)
    if (not _rl_allowed(f"emailchg-ip:{_ip}", 10, 3600)
            or not _rl_allowed(f"emailchg-acc:{account_id}", 5, 600)
            or not _rl_allowed(f"emailchg-to:{email}", 3, 600)):
        return web.json_response(
            {"ok": False, "message": "Слишком много запросов. Попробуйте позже."}, status=429
        )
    _rl_record(f"emailchg-ip:{_ip}")
    _rl_record(f"emailchg-acc:{account_id}")
    _rl_record(f"emailchg-to:{email}")

    from database.requests import create_email_login_code
    code = create_email_login_code(email)
    try:
        await asyncio.to_thread(email_sender.send_email_change_code, email, code, get_effective_brand_name())
    except Exception as e:
        logger.error(f"Смена почты: не удалось отправить код на {email}: {e}")
        return web.json_response(
            {"ok": False, "message": "Не удалось отправить письмо. Попробуйте позже."}, status=502
        )
    return web.json_response({
        "ok": True, "email": email, "expires_in": 600,
        "email_taken": taken_by_other,
    })


async def handle_public_account_email_change_verify(request: web.Request) -> web.Response:
    """POST /api/public/account/email/change/verify — применяет новый адрес после кода.

    Body JSON: {"email": "...", "code": "123456"}"""
    account_id = _resolve_account_id_for_request(request)
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла, войдите заново."}, status=401)

    try:
        data = await request.json()
    except json.JSONDecodeError:
        data = {}

    from bot.services.email_sender import normalize_email, is_email_configured
    from database.requests import (
        consume_email_login_code, set_account_email, email_taken,
        find_email_owner_accounts, transfer_account_email,
    )

    if not is_email_configured():
        return web.json_response({"ok": False, "message": "Смена почты сейчас недоступна."}, status=503)
    email = normalize_email((data or {}).get("email"))
    code = str((data or {}).get("code") or "").strip()
    if not email or not code:
        return web.json_response({"ok": False, "message": "Введите код из письма."}, status=400)

    _ip = _get_client_ip(request)
    if not _rl_allowed(f"email-fail:{_ip}", 10, 600):
        return web.json_response(
            {"ok": False, "message": "Слишком много неудачных попыток. Попробуйте через 10 минут."}, status=429
        )
    if not consume_email_login_code(email, code):
        _rl_record(f"email-fail:{_ip}")
        return web.json_response({"ok": False, "message": "Код неверный или истёк."}, status=400)

    transferred = False
    if email_taken(email, exclude_id=account_id):
        # Код из письма подтвердил владение ящиком — переносим адрес с того
        # аккаунта, на котором он висел, вместо тупиковой ошибки.
        owners = find_email_owner_accounts(email, exclude_id=account_id)
        if not owners or not transfer_account_email(owners[0]["id"], account_id, email):
            return web.json_response(
                {"ok": False, "email_taken": True, "message": "Не удалось перенести почту. Попробуйте ещё раз."},
                status=409,
            )
        transferred = True
    elif not set_account_email(account_id, email):
        return web.json_response(
            {"ok": False, "message": "Не удалось сменить почту. Попробуйте ещё раз."}, status=500
        )
    logger.info(
        f"Кабинет: аккаунт {account_id} {'перенёс почту с другого аккаунта' if transferred else 'сменил почту'}: {email}"
    )
    return web.json_response({"ok": True, "email": email, "transferred": transferred})


async def handle_public_account_oauth_exchange(request: web.Request) -> web.Response:
    """POST /api/public/account/oauth-exchange — обменивает одноразовый код
    (полученный приложением через deep-link после OAuth-входа в системном
    браузере) на cookie-сессию для дальнейших запросов ИЗ приложения.
    Body JSON: {"code": "..."}"""
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"ok": False, "message": "invalid_json"}, status=400)

    code = (data.get("code") or "").strip()
    if not code:
        return web.json_response({"ok": False, "message": "Код не передан."}, status=400)

    from database.requests import consume_oauth_exchange_code

    _xip = _get_client_ip(request)
    if not _rl_allowed(f"oauth-xchg-fail:{_xip}", 10, 600):
        return web.json_response({"ok": False, "message": "Слишком много попыток. Попробуйте позже."}, status=429)
    account_id = consume_oauth_exchange_code(code, (data.get("code_verifier") or "").strip() or None)
    if not account_id:
        _rl_record(f"oauth-xchg-fail:{_xip}")
        return web.json_response({"ok": False, "message": "Код недействителен или истёк."}, status=400)

    session_value = _sign_session(account_id)
    resp = web.json_response({"ok": True})
    resp.set_cookie("site_session", session_value, max_age=_SESSION_TTL_SECONDS, httponly=True, secure=True, samesite="Lax")
    return resp


async def handle_license_check(request: web.Request) -> web.Response:
    """POST /api/license/check — эндпоинт лицензионного сервера (работает
    на ГЛАВНОЙ инсталляции). Клиентские боты whitelabel-партнёров стучатся
    сюда своим license_key, чтобы узнать функции и срок действия.
    Body JSON: {"license_key": "ECLW-XXXX-XXXX-XXXX"}.

    v1.165: ограничение частоты по IP (общее и отдельно по неудачным
    проверкам — защита от перебора ключей). Ответ 429 не содержит поля
    valid, поэтому клиент не принимает его за отзыв лицензии."""
    _lip = _get_client_ip(request)
    if not _rl_allowed(f"lic-req:{_lip}", 60, 600) or not _rl_allowed(f"lic-fail:{_lip}", 10, 600):
        return web.json_response({"error": "rate_limited"}, status=429)
    _rl_record(f"lic-req:{_lip}")

    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"valid": False, "message": "Некорректный запрос."}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"valid": False, "message": "Некорректный запрос."}, status=400)

    license_key = str(data.get("license_key") or "").strip()
    if not license_key:
        return web.json_response({"valid": False, "message": "Не передан license_key."}, status=400)

    from database.db_licenses import check_license_validity, register_activation, log_license_event
    result = check_license_validity(license_key)
    if not result.get("valid"):
        _rl_record(f"lic-fail:{_lip}")
        return web.json_response(_attach_license_notice(result, license_key))

    import re
    # v1.166: учёт установок. Бот версии 1.166+ присылает instance_id и nonce.
    instance_id = str(data.get("instance_id") or "").strip()
    nonce = str(data.get("nonce") or "").strip()
    if instance_id and (instance_id.lower().startswith("legacy-") or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", instance_id)):
        return web.json_response({"valid": False, "message": "Некорректный идентификатор установки."}, status=400)
    if nonce and not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", nonce):
        return web.json_response({"valid": False, "message": "Некорректный запрос."}, status=400)

    legacy = not instance_id
    allowed, used = register_activation(license_key, instance_id or f"legacy-{_lip}", _lip)
    if not allowed:
        _rl_record(f"lic-fail:{_lip}")
        log_license_event(license_key, "instance_refused", f"{instance_id[:8]} ip={_lip}")
        return web.json_response({
            "valid": False,
            "message": "Лицензия уже используется на другом сервере. Если вы переехали — напишите владельцу лицензии, он освободит место.",
        })

    if instance_id and nonce:
        try:
            from bot.services.license_signing import sign_license_response
            result = dict(result)
            result["signed"] = sign_license_response(result, license_key, instance_id, nonce)
        except Exception as e:
            logger.error(f"Лицензия: не удалось подписать ответ ({e}) — отправляю без подписи")
    return web.json_response(_attach_license_notice(result, license_key))


def _attach_license_notice(result: dict, license_key: str) -> dict:
    """Сообщение владельца для партнёра, который не запускал бота владельца (взял пробную
    в своём боте): уходит один раз вместе с ответом проверки лицензии, бот партнёра покажет его админам."""
    from database.requests import get_setting, set_setting
    note = get_setting(f"license_notice:{license_key}", "") or ""
    if not note:
        return result
    set_setting(f"license_notice:{license_key}", "")
    try:
        from database.db_licenses import log_license_event
        log_license_event(license_key, "offer_delivered", "через проверку лицензии")
    except Exception:
        pass
    return {**result, "notice": note[:2000]}


async def handle_license_report(request: web.Request) -> web.Response:
    """POST /api/license/report — бот партнёра сообщает, какие платные функции у него
    реально действуют (показывается в карточке лицензии). Принимается только от
    установки, уже известной серверу по этому ключу."""
    import re
    _lip = _get_client_ip(request)
    if not _rl_allowed(f"lic-report:{_lip}", 30, 3600):
        return web.json_response({"error": "rate_limited"}, status=429)
    _rl_record(f"lic-report:{_lip}")
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"ok": False}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"ok": False}, status=400)
    from bot.services.license import is_valid_key_format
    from bot.services.license_report import record_report
    license_key = str(data.get("license_key") or "").strip().upper()
    instance_id = str(data.get("instance_id") or "").strip()
    if not is_valid_key_format(license_key) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", instance_id):
        return web.json_response({"ok": False}, status=400)
    ok = record_report(
        license_key, instance_id,
        str(data.get("features") or "")[:600], str(data.get("checked_at") or ""), str(data.get("release") or ""),
        info=data,
    )
    return web.json_response({"ok": bool(ok)})


async def handle_creator_send(request: web.Request) -> web.Response:
    """POST /api/creator/send — «Связь с создателем» (только на главной инсталляции).
    Body: {"instance_id", "token", "text", "meta": {...}}. Ключ лицензии не нужен."""
    _lip = _get_client_ip(request)
    if not _rl_allowed(f"creator-send:{_lip}", 30, 3600):
        return web.json_response({"ok": False, "reason": "rate_limited"}, status=429)
    _rl_record(f"creator-send:{_lip}")
    from bot.services.license import is_license_server
    if not is_license_server():
        return web.json_response({"ok": False, "reason": "disabled"})
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"ok": False, "reason": "bad"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"ok": False, "reason": "bad"}, status=400)
    from bot.services import creator_chat as cc
    result = cc.server_receive(
        str(data.get("instance_id") or ""), str(data.get("token") or ""),
        data.get("text"), data.get("meta"), _lip,
    )
    if result.get("ok") and result.get("delivered") and result.get("thread_id"):
        asyncio.create_task(cc.notify_creator(result["thread_id"], cc.clean_text(data.get("text"))))
    # служебные поля наружу не отдаём
    return web.json_response({k: v for k, v in result.items() if k not in ("thread_id", "msg_id")})


async def handle_creator_status(request: web.Request) -> web.Response:
    """POST /api/creator/status — включена ли «Помощь для админа» (решает создатель).
    Установки спрашивают раз в ~30 минут и по нему показывают или прячут кнопку."""
    _lip = _get_client_ip(request)
    if not _rl_allowed(f"creator-status:{_lip}", 120, 3600):
        return web.json_response({"ok": False, "reason": "rate_limited"}, status=429)
    _rl_record(f"creator-status:{_lip}")
    from bot.services.license import is_license_server
    if not is_license_server():
        return web.json_response({"ok": True, "enabled": False})
    from bot.services import creator_chat as cc
    return web.json_response(cc.server_status())


async def handle_creator_order(request: web.Request) -> web.Response:
    """POST /api/creator/order — заказы «Помощи для админа» (оплата, статусы).
    Body: {"instance_id", "token", "action": list|get|accept|check|confirm|cancel, "order_no", "terms_version"}."""
    _lip = _get_client_ip(request)
    if not _rl_allowed(f"creator-order:{_lip}", 120, 3600):
        return web.json_response({"ok": False, "reason": "rate_limited"}, status=429)
    _rl_record(f"creator-order:{_lip}")
    from bot.services.license import is_license_server
    if not is_license_server():
        return web.json_response({"ok": False, "reason": "disabled"})
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"ok": False, "reason": "bad"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"ok": False, "reason": "bad"}, status=400)
    from bot.services import help_orders as ho
    return web.json_response(await ho.api_order(
        str(data.get("instance_id") or ""), str(data.get("token") or ""), str(data.get("action") or ""),
        data.get("order_no"), str(data.get("terms_version") or ""),
    ))


async def handle_creator_poll(request: web.Request) -> web.Response:
    """POST /api/creator/poll — установка забирает ответы создателя. Body: {"instance_id", "token", "after_id"}."""
    _lip = _get_client_ip(request)
    if not _rl_allowed(f"creator-poll:{_lip}", 600, 3600):
        return web.json_response({"ok": False, "reason": "rate_limited"}, status=429)
    _rl_record(f"creator-poll:{_lip}")
    from bot.services.license import is_license_server
    if not is_license_server():
        return web.json_response({"ok": False, "reason": "disabled", "messages": []})
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"ok": False, "reason": "bad", "messages": []}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"ok": False, "reason": "bad", "messages": []}, status=400)
    from bot.services import creator_chat as cc
    return web.json_response(cc.server_poll(
        str(data.get("instance_id") or ""), str(data.get("token") or ""), data.get("after_id") or 0,
    ))


async def handle_license_trial(request: web.Request) -> web.Response:
    """POST /api/license/trial — пробная лицензия по запросу из бота партнёра (только на
    главном сервере). Body: {"instance_id", "telegram_id"}. Одна на установку и на аккаунт Telegram,
    не больше 2 с одного IP за 30 дней."""
    import re
    _lip = _get_client_ip(request)
    if not _rl_allowed(f"lic-trial:{_lip}", 5, 3600):
        return web.json_response({"error": "rate_limited"}, status=429)
    _rl_record(f"lic-trial:{_lip}")

    from bot.services.license import is_license_server
    from bot.services.license_trial import trial_enabled, trial_days, trial_features
    if not is_license_server() or not trial_enabled():
        return web.json_response({"ok": False, "reason": "disabled", "message": "Пробный период сейчас недоступен."})

    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"ok": False, "reason": "bad", "message": "Некорректный запрос."}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"ok": False, "reason": "bad", "message": "Некорректный запрос."}, status=400)
    instance_id = str(data.get("instance_id") or "").strip()
    try:
        telegram_id = int(data.get("telegram_id"))
    except (TypeError, ValueError):
        telegram_id = 0
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", instance_id) or telegram_id <= 0:
        return web.json_response({"ok": False, "reason": "bad", "message": "Некорректный запрос."}, status=400)

    from database.db_licenses import issue_trial_license, count_recent_trials_by_ip, log_license_event
    if count_recent_trials_by_ip(_lip, 30) >= 2:
        return web.json_response({
            "ok": False, "reason": "limit",
            "message": "С вашего адреса уже выдавались пробные лицензии. Выберите тариф: команда /buy_license в главном боте.",
        })
    days = trial_days()
    res = issue_trial_license(telegram_id, f"tg{telegram_id}", days, trial_features(), instance_id=instance_id, ip=_lip)
    if res["status"] == "already":
        return web.json_response({
            "ok": False, "reason": "used",
            "message": "Пробный период для этой установки или аккаунта уже использован. Выберите тариф: /buy_license в главном боте.",
        })
    log_license_event(res["license_key"], "trial_issued", f"remote tg={telegram_id} inst={instance_id[:8]} ip={_lip}")
    return web.json_response({"ok": True, "license_key": res["license_key"], "expires_at": res["expires_at"], "days": days})


async def handle_public_account_claim_purchase(request: web.Request) -> web.Response:
    """POST /api/public/account/claim-purchase — для УЖЕ залогиненного (через
    OAuth/телефон) аккаунта: привязывает к нему покупку с сайта по её
    claim_code — например, автоматически при входе, если этот же браузер
    ранее оформлял анонимную покупку до входа (см. tryAutoClaimPendingCode
    на фронтенде). В отличие от /account/session-login (который создаёт
    для claim_code НОВУЮ сессию), этот эндпоинт добавляет покупку к
    ТЕКУЩЕЙ, уже открытой сессии, не подменяя её."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла, войдите заново."}, status=401)

    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"ok": False, "message": "Некорректный запрос."}, status=400)

    code = (data.get("code") or "").strip()
    if not code:
        return web.json_response({"ok": False, "message": "Введите код."}, status=400)

    from database.requests import get_anonymous_purchase_by_claim_code, link_purchase_to_account

    purchase = get_anonymous_purchase_by_claim_code(code)
    if not purchase:
        return web.json_response({"ok": False, "message": "Код не найден."})

    existing_account_id = purchase.get("site_account_id")
    if existing_account_id and existing_account_id != account_id:
        # Уже привязана к ДРУГОМУ аккаунту — не перехватываем чужую покупку.
        return web.json_response({"ok": False, "message": "Этот код уже привязан к другому аккаунту."})

    if not existing_account_id:
        link_purchase_to_account(purchase["order_id"], account_id)

    return web.json_response({"ok": True})


async def handle_public_account_link_code(request: web.Request) -> web.Response:
    """POST /api/public/account/link-code — для УЖЕ залогиненного через OAuth
    аккаунта: привязывает его к существующему клиенту бота по коду из бота
    («Мои ключи» → «Управлять на сайте»). Нужно для старых клиентов бота,
    которые впервые заходят на сайт через Google/Яндекс/VK и иначе не
    увидели бы свои реальные ключи."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла, войдите заново."}, status=401)

    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"ok": False, "message": "Некорректный запрос."}, status=400)

    code = (data.get("code") or "").strip()
    if not code:
        return web.json_response({"ok": False, "message": "Введите код."}, status=400)

    from database.requests import consume_site_login_code, link_oauth_to_site_account

    telegram_id = consume_site_login_code(code)
    if not telegram_id:
        return web.json_response({"ok": False, "message": "Код не найден, уже использован или истёк."})

    if not link_oauth_to_site_account(account_id, telegram_id):
        return web.json_response({"ok": False, "message": "Не удалось привязать аккаунт. Обратитесь в поддержку."})

    # v1.186: если этот сайт-аккаунт уже брал пробник — помечаем все
    # связанные личности (Telegram, номер), иначе тот же человек мог взять
    # второй пробник уже в боте.
    try:
        from database.requests import get_trial_tariff_id
        from bot.services import trial_guard
        _tid = get_trial_tariff_id()
        if _tid and _site_account_used_trial(account_id, _tid, None):
            trial_guard.transfer_site_trial(account_id, telegram_id)
    except Exception as _e:
        logger.warning(f"link-code: не удалось перенести отметку о пробнике: {_e}")

    return web.json_response({"ok": True})


async def handle_public_account_history(request: web.Request) -> web.Response:
    """GET /api/public/account/history — платежи и движения баланса сайт-аккаунта."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    from database.requests import get_site_account_by_id, get_user_balance
    from database.db_payments import get_user_payment_history
    account = get_site_account_by_id(account_id)
    if not account:
        return web.json_response({"error": "account_not_found"}, status=404)
    internal_id = _resolve_site_account_internal_user_id(account)
    if not internal_id:
        return web.json_response({"ok": True, "items": [], "balance_cents": 0, "balance_human": "0 ₽"})
    from bot.utils.ru_format import format_rub
    balance_cents = int(get_user_balance(internal_id) or 0)
    return web.json_response({
        "ok": True,
        "balance_cents": balance_cents,
        "balance_human": format_rub(balance_cents, cents=True),
        "items": get_user_payment_history(internal_id, limit=50),
    })


async def handle_public_account_key_rename(request: web.Request) -> web.Response:
    """POST /api/public/account/key/rename — переименовать свой ключ из ЛК сайта."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    from database.requests import get_site_account_by_id
    account = get_site_account_by_id(account_id)
    if not account:
        return web.json_response({"error": "account_not_found"}, status=404)
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)
    try:
        key_id = int(data.get("key_id") or 0)
    except (TypeError, ValueError):
        return web.json_response({"error": "invalid_key_id"}, status=400)
    name = (data.get("name") or data.get("new_name") or "").strip()
    if not key_id:
        return web.json_response({"error": "invalid_key_id"}, status=400)
    if len(name) > 30:
        return web.json_response({"error": "name_too_long"}, status=400)
    if not _verify_key_belongs_to_account(key_id, account):
        return web.json_response({"error": "not_found_or_forbidden"}, status=404)
    from database.db_keys import set_key_custom_name
    if set_key_custom_name(key_id, name):
        return web.json_response({"ok": True})
    return web.json_response({"error": "not_found_or_forbidden"}, status=404)


async def handle_public_account_key_delete(request: web.Request) -> web.Response:
    """POST /api/public/account/key/delete — удалить неактивный свой ключ из ЛК сайта."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    from database.requests import get_site_account_by_id, get_vpn_key_by_id, delete_vpn_key
    account = get_site_account_by_id(account_id)
    if not account:
        return web.json_response({"error": "account_not_found"}, status=404)
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)
    try:
        key_id = int(data.get("key_id") or 0)
    except (TypeError, ValueError):
        return web.json_response({"error": "invalid_key_id"}, status=400)
    key = get_vpn_key_by_id(key_id) if key_id else None
    if not key or not _verify_key_belongs_to_account(key_id, account):
        return web.json_response({"error": "not_found_or_forbidden"}, status=404)
    from database.db_keys import is_key_active
    if is_key_active(key):
        return web.json_response({"error": "key_still_active"}, status=400)
    try:
        if key.get("server_id") and key.get("panel_email"):
            from bot.services.vpn_api import get_client
            client = await get_client(key["server_id"])
            if key.get("sub_id"):
                await client.delete_clients_by_email_on_server(key["panel_email"])
            elif key.get("panel_inbound_id") and key.get("client_uuid"):
                await client.delete_client(key["panel_inbound_id"], key["client_uuid"])
    except Exception as e:  # noqa: BLE001
        logger.warning(f"public key delete: не удалось удалить клиента с панели: {e}")
    if delete_vpn_key(key_id):
        return web.json_response({"ok": True})
    return web.json_response({"error": "db_error"}, status=500)


async def handle_public_account_referral(request: web.Request) -> web.Response:
    """GET /api/public/account/referral — собственная реферальная
    ссылка сайт-аккаунта. Работает и для чисто сайтовых пользователей
    (без Telegram) — код привязан к их стабильной служебной личности
    (site_accounts.placeholder_user_id), той же, что используется для
    провижининга их ключей, поэтому баланс/дни от рефералов и покупки
    накапливаются на одной и той же внутренней личности."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"ok": True, "logged_in": False})

    from database.requests import get_site_account_by_id, get_effective_webapp_url, is_referral_enabled
    account = get_site_account_by_id(account_id)
    if not account:
        return web.json_response({"error": "account_not_found"}, status=404)

    if not is_referral_enabled():
        return web.json_response({"ok": True, "enabled": False})

    if account.get("telegram_id"):
        from database.requests import get_user_internal_id
        internal_user_id = get_user_internal_id(account["telegram_id"])
    else:
        from database.db_accounts import get_or_create_placeholder_user_for_site_account
        internal_user_id = get_or_create_placeholder_user_for_site_account(account_id)

    from database.requests import ensure_user_referral_code, get_user_balance
    referral_code = ensure_user_referral_code(internal_user_id)
    webapp_url = get_effective_webapp_url()
    referral_link = f"{webapp_url}/shop?ref={referral_code}" if webapp_url else ""

    return web.json_response({
        "ok": True,
        "enabled": True,
        "referral_code": referral_code,
        "referral_link": referral_link,
        "balance_cents": get_user_balance(internal_user_id),
    })


async def handle_public_account_telegram_link(request: web.Request) -> web.Response:
    """POST /api/public/account/telegram-link — ссылка в бота, по которой клиент сайта сам
    привязывает свой Telegram (найти человека в Telegram по номеру или почте бот не может)."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    from database.requests import get_site_account_by_id, make_telegram_link_token
    account = get_site_account_by_id(account_id)
    if not account:
        return web.json_response({"error": "account_not_found"}, status=404)
    if account.get("telegram_id"):
        return web.json_response({"ok": False, "message": "Telegram уже привязан."})
    from bot.utils.runtime_state import get_bot_username
    bot_username = get_bot_username()
    if not bot_username:
        return web.json_response({"ok": False, "message": "Бот недоступен, попробуйте позже."}, status=503)
    token = make_telegram_link_token(account_id)
    return web.json_response({"ok": True, "url": f"https://t.me/{bot_username}?start=sitelink_{token}"})


async def _avatar_fields(account_id: int, account: dict, request: web.Request) -> dict:
    """Своя аватарка важнее Telegram-фото; ``refresh_avatar=1`` обновляет фото
    из Telegram прямо при открытии приложения (не чаще раза в минуту)."""
    empty = {"avatar_base64": None, "avatar_source": None}
    from database.db_avatars import get_custom_avatar

    custom = get_custom_avatar(account_id)
    if custom:
        image, mime = custom
        prefix = f"data:{mime};base64,"
        return {
            "avatar_base64": base64.b64encode(image).decode("ascii"),
            "avatar_source": "custom",
            "avatar_mime": mime,
        }
    if account.get("telegram_id"):
        from bot.services.telegram_avatars import get_profile_photo
        from bot.utils.runtime_state import get_bot_instance

        photo = await get_profile_photo(
            get_bot_instance(), int(account["telegram_id"]),
            force=request.query.get("refresh_avatar") == "1",
        )
        if photo:
            return {"avatar_base64": base64.b64encode(photo).decode("ascii"),
                    "avatar_source": "telegram", "avatar_mime": None}
    return empty


def _decode_uploaded_avatar(raw) -> Optional[Tuple[bytes, str]]:
    """Принимаем голый base64 или data:image/...; возвращаем (bytes, mime)."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    mime = "image/jpeg"
    if text.startswith("data:"):
        head, sep, text = text.partition(",")
        if not sep:
            return None
        mime = head[5:].split(";")[0].strip().lower() or "image/jpeg"
    if mime not in ("image/jpeg", "image/png", "image/webp"):
        return None
    try:
        image = base64.b64decode(text, validate=True)
    except Exception:
        return None
    if not image or len(image) > 512 * 1024:
        return None
    if image[:3] == b"\xff\xd8\xff":
        mime = "image/jpeg"
    elif image[:8] == b"\x89PNG\r\n\x1a\n":
        mime = "image/png"
    elif image[:4] == b"RIFF" and image[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        return None
    return image, mime


async def handle_public_account_avatar_set(request: web.Request) -> web.Response:
    """POST /api/public/account/avatar/set — своя аватарка (JSON base64)."""
    account_id = _resolve_account_id_for_request(request)
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла"}, status=401)
    if not _rl_allowed(f"avatar-acc:{account_id}", 20, 3600):
        return web.json_response({"ok": False, "message": "Слишком много попыток"}, status=429)
    _rl_record(f"avatar-acc:{account_id}")
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "message": "Некорректный запрос"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"ok": False, "message": "Некорректный запрос"}, status=400)
    decoded = _decode_uploaded_avatar(data.get("image") or data.get("avatar_base64"))
    if not decoded:
        return web.json_response(
            {"ok": False, "message": "Нужен JPG/PNG/WebP до 512 КБ"}, status=400
        )
    image, mime = decoded
    from database.db_avatars import set_custom_avatar

    set_custom_avatar(account_id, image, mime)
    return web.json_response({
        "ok": True, "avatar_source": "custom", "avatar_mime": mime,
        "avatar_base64": base64.b64encode(image).decode("ascii"),
    })


async def handle_public_account_avatar_reset(request: web.Request) -> web.Response:
    """POST /api/public/account/avatar/reset — вернуть аватар из Telegram."""
    account_id = _resolve_account_id_for_request(request)
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла"}, status=401)
    from database.db_avatars import delete_custom_avatar

    delete_custom_avatar(account_id)
    return web.json_response({"ok": True, "avatar_source": "telegram"})


async def handle_public_account_session(request: web.Request) -> web.Response:
    """GET /api/public/account/session — данные кабинета для текущей
    сессии (OAuth, вход по коду или Telegram Mini App по initData).
    Показывает ВСЕ ключи для клиентов, вошедших через Telegram-мост."""
    # Кнопку «привязать Google/Яндекс/VK» не показываем, если в боте выключены
    # все способы OAuth или для них не заданы ключи: единый источник — oauth/providers.
    from bot.services.oauth import get_configured_providers
    oauth_available = bool(get_configured_providers())

    account_id = _resolve_account_id_for_request(request, create=not request.query.get("phone_only"))
    if not account_id:
        if request.query.get("phone_only") and _get_telegram_id(request):
            # Telegram Mini App: initData проверен, значит человек вошёл —
            # просто сайт-аккаунта ещё нет и номер не привязан. Запись в
            # site_accounts появится при привязке номера, а не при просмотре.
            return web.json_response({
                "ok": True, "logged_in": True,
                "phone": None, "phone_unlink_blocked": None,
            })
        return web.json_response({"ok": True, "logged_in": False})

    from database.requests import (
        get_site_account_by_id, site_account_phone, phone_unlink_blocker, email_unlink_blocker,
    )
    account = get_site_account_by_id(account_id)
    if not account:
        return web.json_response({"ok": True, "logged_in": False})

    # Готовый текст причины, по которой номер нельзя отвязать (None — можно):
    # экран кабинета не дублирует правило про «единственный способ входа».
    phone_unlink_blocked = phone_unlink_blocker(account)
    # То же для почты: приложение показывает причину вместо кнопки «Отвязать».
    email_unlink_blocked = email_unlink_blocker(account)

    # Смена почты доступна, только когда вход по почте включён и SMTP настроен:
    # иначе код просто некуда отправить, и кнопка была бы нерабочей.
    from bot.services.email_sender import is_email_configured
    from database.requests import is_site_auth_method_enabled
    email_change_enabled = is_email_configured()  # смена почты не включает вход по ней

    # Лёгкий режим для блока «Телефон»: Mini App запрашивает его при каждом
    # открытии кабинета, и тянуть ради номера ключи, подписки и аватар
    # Telegram излишне.
    if request.query.get("phone_only"):
        return web.json_response({
            "ok": True, "logged_in": True,
            "phone": site_account_phone(account),
            "phone_unlink_blocked": phone_unlink_blocked, "email_unlink_blocked": email_unlink_blocked,
            "email": account.get("email"),
            "email_change_enabled": email_change_enabled,
        })

    # Аватар нужен всем клиентам (Android, TV, Windows); телеграм-фото
    # обновляется при открытии приложения, своя аватарка имеет приоритет.
    avatar_fields = await _avatar_fields(account_id, account, request)

    if account.get("telegram_id"):
        from database.requests import get_user_keys_for_display
        from bot.services.vpn_api import get_public_subscription_url_for_key

        keys = get_user_keys_for_display(account["telegram_id"])

        async def _with_sub_url(k):
            sub_url = None
            try:
                sub_url = await get_public_subscription_url_for_key({"sub_id": k.get("sub_id"), "server_id": k.get("server_id")})
            except Exception as e:
                logger.warning(f"Не удалось получить sub_url для ключа {k['id']}: {e}")
            return {
                "key_id": k["id"], "display_name": k["display_name"],
                "expires_at": k["expires_at"], "traffic_used": k["traffic_used"] or 0,
                "traffic_limit": k["traffic_limit"] or 0, "is_active": bool(k["is_active"]),
                "server_name": k.get("server_name"), "sub_url": sub_url,
                "is_trial": _is_trial_key(k),
                "is_admin_granted": bool(k.get("is_admin_granted")),
                "is_premium": bool(k.get("is_premium")),
                "tariff_name": k.get("tariff_name"),
                "cdn": _cdn_key_info(k["id"], account),
            }

        keys_with_urls = await asyncio.gather(*[_with_sub_url(k) for k in keys])

        from database.requests import get_user_by_telegram_id, get_user_balance
        balance_cents = 0
        tg_user = get_user_by_telegram_id(account["telegram_id"])
        if tg_user:
            balance_cents = get_user_balance(tg_user["id"]) or 0
        from bot.utils.ru_format import format_rub
        balance_human = format_rub(balance_cents, cents=True)

        return web.json_response({
            "ok": True, "logged_in": True, "account_type": "telegram",
            "can_link_oauth": oauth_available and account.get("provider") in (None, "telegram"),
            "phone": site_account_phone(account),
            "phone_unlink_blocked": phone_unlink_blocked, "email_unlink_blocked": email_unlink_blocked,
            "email": account.get("email"),
            "email_change_enabled": email_change_enabled,
            "keys": keys_with_urls,
            "balance_cents": balance_cents,
            "balance_human": balance_human,
            **avatar_fields,
        })

    from database.requests import get_latest_purchase_for_account, get_key_details_by_id
    purchase = get_latest_purchase_for_account(account_id)
    if not purchase:
        return web.json_response({"ok": True, "logged_in": True, "account_type": "oauth_new", "keys": [],
                                  "phone": site_account_phone(account),
                                  "phone_unlink_blocked": phone_unlink_blocked, "email_unlink_blocked": email_unlink_blocked,
                                  "email": account.get("email"),
                                  "email_change_enabled": email_change_enabled,
                                  "can_link_oauth": oauth_available and not account.get("email"),
                                  **avatar_fields})

    key = get_key_details_by_id(purchase["vpn_key_id"])
    if not key:
        return web.json_response({"ok": True, "logged_in": True, "account_type": "oauth_new", "keys": [],
                                  "phone": site_account_phone(account),
                                  "phone_unlink_blocked": phone_unlink_blocked, "email_unlink_blocked": email_unlink_blocked,
                                  "email": account.get("email"),
                                  "email_change_enabled": email_change_enabled,
                                  "can_link_oauth": oauth_available and not account.get("email"),
                                  **avatar_fields})

    return web.json_response({
        "ok": True, "logged_in": True, "account_type": "oauth",
        "can_link_oauth": oauth_available and not account.get("email"),  # вошёл по телефону — предлагаем Google/Яндекс/VK
        "phone": site_account_phone(account),
        "phone_unlink_blocked": phone_unlink_blocked, "email_unlink_blocked": email_unlink_blocked,
        "email": account.get("email"),
        "email_change_enabled": email_change_enabled,
        "keys": [{
            "key_id": key["id"],
            "display_name": key.get("tariff_name") or f"Ключ #{key['id']}",
            "expires_at": key.get("expires_at"),
            "traffic_used": key.get("traffic_used") or 0,
            "traffic_limit": key.get("traffic_limit") or 0,
            "is_active": True,
            "sub_url": purchase.get("sub_url"),
            "claim_code": purchase.get("claim_code"),
            "is_trial": _is_trial_key(key),
            "cdn": _cdn_key_info(key["id"], account),
        }],
        **avatar_fields,
    })


async def handle_public_account_link_phone_check(request: web.Request) -> web.Response:
    """POST /api/public/account/link-phone-check — привязывает
    ПОДТВЕРЖДЁННЫЙ телефон к УЖЕ залогиненному аккаунту (в отличие от
    /api/public/auth/phone/check, который логинит/создаёт аккаунт по
    телефону как единственному способу входа). Используется для полной
    связки: пользователь вошёл через email/telegram и хочет добавить
    телефон, не теряя существующий email (в отличие от старого
    attach_oauth_to_existing_account, phone хранится в отдельной
    колонке — оба способа сосуществуют).

    В Mini App (запрос с initData от Telegram) та же привязка работает
    без cookie-сессии сайта — см. _resolve_account_id_for_request."""
    account_id = _resolve_account_id_for_request(request)
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла, войдите заново."}, status=401)

    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    phone = (body.get("phone") or "").strip()
    call_id = body.get("call_id")
    if not phone or not call_id:
        return web.json_response({"ok": False, "message": "Не указан телефон или call_id."}, status=400)
    if not _zv_call_matches(call_id, phone):
        return web.json_response({"ok": True, "verified": False, "message": "Запросите звонок заново."})

    from database.requests import get_zvonok_verification_method
    import bot.services.zvonok_verification as zv

    method2 = get_zvonok_verification_method()
    if method2 in ("voice_code", "flashcall_real"):
        entered_code = (body.get("entered_code") or "").strip()
        if not entered_code:
            msg = "Введите код, который продиктовал робот." if method2 == "voice_code" else "Введите 4 цифры номера, с которого поступил звонок."
            return web.json_response({"ok": True, "verified": False, "message": msg})
        if not _zv_code_attempt_ok(call_id):
            return web.json_response({"ok": True, "verified": False, "message": "Слишком много попыток. Запросите звонок заново."})
        confirmed = zv.check_voice_code(call_id, entered_code)
    else:
        # См. подробный комментарий в handle_public_auth_phone_check —
        # кэшу постбека доверяем только для flash_call.
        confirmed = await zv.check_phone_confirmation(call_id, trust_postback_cache=(method2 == "flash_call"))
    if not confirmed:
        return web.json_response({"ok": True, "verified": False})
    _zv_consume_call(call_id)

    from bot.services.trial_phone_registry import normalize_phone
    from database.db_accounts import set_account_phone
    from database.requests import get_site_account_by_id, site_account_phone

    normalized = normalize_phone(phone)
    # Что было привязано раньше — чтобы смена номера не оставила старый в реестре
    previous_phone = site_account_phone(get_site_account_by_id(account_id) or {})
    ok = set_account_phone(account_id, normalized)
    if not ok:
        # Номер подтверждён звонком, но уже принадлежит другому аккаунту — предлагаем действия
        from database.requests import (
            find_site_account_by_phone, get_site_account_by_id, make_phone_proof, phone_merge_blocker,
        )
        other = find_site_account_by_phone(normalized, exclude_id=account_id)
        current = get_site_account_by_id(account_id)
        if not other or not current:
            return web.json_response({"ok": False, "message": "Этот номер уже привязан к другому аккаунту."}, status=409)
        blocker = phone_merge_blocker(current, other)
        return web.json_response({
            "ok": False, "phone_taken": True,
            "message": "Этот номер уже есть у другого аккаунта на сайте.",
            "proof": make_phone_proof(account_id, other["id"], normalized),
            "can_merge": blocker is None, "merge_blocker": blocker,
        }, status=409)

    # Номер подтверждался в боте (например, при пробном периоде) — это тот же человек в Telegram:
    # привязываем его Telegram сразу, как при входе по номеру (ключи переходят к нему)
    telegram_linked = False
    try:
        from bot.services.trial_phone_registry import get_telegram_id_for_verified_phone
        from database.requests import get_site_account_by_id, get_user_by_telegram_id, adopt_account_purchase_keys
        from database.db_accounts import link_oauth_to_site_account
        tg_id = get_telegram_id_for_verified_phone(normalized)
        account = get_site_account_by_id(account_id)
        tg_user = get_user_by_telegram_id(tg_id) if tg_id else None
        if tg_user and account and not account.get("telegram_id") and link_oauth_to_site_account(account_id, tg_id):
            adopt_account_purchase_keys(account_id, tg_user["id"])
            telegram_linked = True
    except Exception as e:
        logger.warning(f"Автопривязка Telegram по номеру для аккаунта {account_id} не удалась: {e}")

    # Двусторонняя синхронизация с ботом: номер попадает в общий реестр
    # «номер → человек» (его читают get_phone_for_telegram_id и
    # get_phone_for_site_account_id). Раньше номер из кабинета жил только в
    # site_accounts.phone, и бот его не видел: «Поделиться контактом» и сайт
    # знали разные номера одного и того же клиента.
    try:
        from bot.services.trial_phone_registry import (
            register_site_account_phone, unregister_site_account_phone,
        )
        if previous_phone and previous_phone != normalized:
            unregister_site_account_phone(previous_phone, account_id)
        fresh = get_site_account_by_id(account_id) or {}
        register_site_account_phone(normalized, account_id, fresh.get("telegram_id"))
    except Exception as e:
        logger.warning(f"Реестр номеров: синхронизация аккаунта {account_id} не удалась: {e}")

    return web.json_response({"ok": True, "verified": True, "phone": normalized, "telegram_linked": telegram_linked})


async def handle_public_account_unlink_email(request: web.Request) -> web.Response:
    """POST /api/public/account/unlink-email — отвязывает почту от кабинета.

    Почта перестаёт быть способом входа и контактом для писем. Если это
    единственный вход (provider='email' и нет Telegram) — отвязка отклоняется:
    иначе клиент потеряет доступ к кабинету и подписке."""
    account_id = _resolve_account_id_for_request(request)
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла, войдите заново."}, status=401)

    from database.requests import get_site_account_by_id, email_unlink_blocker, clear_account_email

    account = get_site_account_by_id(account_id)
    if not account:
        return web.json_response({"ok": False, "message": "Аккаунт не найден, войдите заново."}, status=401)
    blocker = email_unlink_blocker(account)
    if blocker:
        return web.json_response({"ok": False, "message": blocker}, status=409)
    if not clear_account_email(account_id):
        return web.json_response(
            {"ok": False, "message": "Не удалось отвязать почту. Попробуйте ещё раз."}, status=500
        )
    return web.json_response({"ok": True})


async def handle_public_account_unlink_phone(request: web.Request) -> web.Response:
    """POST /api/public/account/unlink-phone — отвязывает номер от кабинета.

    Номер уходит из site_accounts.phone и из общего реестра номеров,
    поэтому бот тоже перестаёт его показывать. Если номер остаётся
    единственным способом входа (provider='phone' или у аккаунта больше
    нет почты/Telegram) — отвязка отклоняется с понятным текстом, чтобы
    клиент не потерял доступ к кабинету."""
    account_id = _resolve_account_id_for_request(request)
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла, войдите заново."}, status=401)

    from database.requests import get_site_account_by_id, site_account_phone, phone_unlink_blocker, clear_account_phone
    from bot.services.trial_phone_registry import unregister_site_account_phone

    account = get_site_account_by_id(account_id)
    if not account:
        return web.json_response({"ok": False, "message": "Аккаунт не найден, войдите заново."}, status=401)
    blocker = phone_unlink_blocker(account)
    if blocker:
        return web.json_response({"ok": False, "message": blocker}, status=409)

    phone = site_account_phone(account)
    if not clear_account_phone(account_id):
        return web.json_response({"ok": False, "message": "Не удалось отвязать номер. Попробуйте ещё раз."}, status=500)
    try:
        unregister_site_account_phone(phone, account_id, account.get("telegram_id"))
    except Exception as e:
        logger.warning(f"Реестр номеров: отвязка номера аккаунта {account_id} не удалась: {e}")
    logger.info(f"Кабинет: аккаунт {account_id} отвязал номер телефона")
    return web.json_response({"ok": True, "phone": None})


async def handle_public_account_phone_switch(request: web.Request) -> web.Response:
    """POST /api/public/account/phone-switch {proof} — войти в аккаунт, которому принадлежит
    только что подтверждённый звонком номер."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла, войдите заново."}, status=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    from database.requests import verify_phone_proof, get_site_account_by_id
    proved = verify_phone_proof((body or {}).get("proof"), account_id)
    if not proved or not get_site_account_by_id(proved[0]):
        return web.json_response({"ok": False, "message": "Подтверждение устарело. Подтвердите номер ещё раз."}, status=400)
    resp = web.json_response({"ok": True})
    resp.set_cookie("site_session", _sign_session(proved[0]), max_age=_SESSION_TTL_SECONDS, httponly=True, secure=True, samesite="Lax")
    return resp


async def handle_public_account_phone_merge(request: web.Request) -> web.Response:
    """POST /api/public/account/phone-merge {proof} — влить аккаунт с этим номером в текущий."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"ok": False, "message": "Сессия истекла, войдите заново."}, status=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    from database.requests import verify_phone_proof, merge_site_account_into
    proved = verify_phone_proof((body or {}).get("proof"), account_id)
    if not proved:
        return web.json_response({"ok": False, "message": "Подтверждение устарело. Подтвердите номер ещё раз."}, status=400)
    error = merge_site_account_into(account_id, proved[0], proved[1])
    if error:
        return web.json_response({"ok": False, "message": error}, status=409)
    logger.info(f"Сайт: аккаунт {proved[0]} объединён с {account_id} по подтверждённому номеру")
    return web.json_response({"ok": True})


async def handle_public_account_logout(request: web.Request) -> web.Response:
    """POST /api/public/account/logout — выход из личного кабинета."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if account_id:
        # не только стираем cookie: украденная копия после выхода тоже перестаёт работать
        import time
        from database.db_settings import set_setting, invalidate_settings_cache
        set_setting(f"site_session_min_{account_id}", str(int(time.time())))
        invalidate_settings_cache()
    resp = web.json_response({"ok": True})
    resp.del_cookie("site_session")
    return resp


def _verify_key_belongs_to_account(key_id: int, account: dict) -> bool:
    """Проверяет, что ключ реально принадлежит этому аккаунту личного
    кабинета — через telegram_id (существующие клиенты бота), через
    anonymous_purchases (OAuth/гостевые покупки с сайта) или через служебную
    личность сайт-аккаунта (ключи, купленные в кабинете через /api/pay/create)."""
    if account.get("telegram_id"):
        from database.requests import get_key_details_by_id
        key = get_key_details_by_id(key_id)
        return bool(key and key.get("telegram_id") == account["telegram_id"])

    from database.connection import get_db
    owner_user_id = _resolve_site_account_internal_user_id(account)
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM anonymous_purchases WHERE site_account_id = ? AND vpn_key_id = ? LIMIT 1",
            (account["id"], key_id),
        ).fetchone()
        if row is not None:
            return True
        row = conn.execute(
            "SELECT 1 FROM vpn_keys WHERE id = ? AND user_id = ? LIMIT 1", (key_id, owner_user_id)
        ).fetchone()
        return row is not None


async def handle_public_key_inbounds(request: web.Request) -> web.Response:
    """GET /api/public/key/{key_id}/inbounds — детальный список отдельных
    подключений (inbound) ключа для личного кабинета на сайте, та же
    логика, что и в WebApp-версии."""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        key_id = int(request.match_info["key_id"])
    except (KeyError, ValueError):
        return web.json_response({"error": "invalid_key_id"}, status=400)

    from database.requests import get_site_account_by_id, get_key_details_by_id
    account = get_site_account_by_id(account_id)
    if not account or not _verify_key_belongs_to_account(key_id, account):
        return web.json_response({"error": "key_not_found"}, status=404)

    key = get_key_details_by_id(key_id)
    if not key:
        return web.json_response({"error": "key_not_found"}, status=404)

    try:
        from bot.services.vpn_api import get_client
        from bot.utils.inbound_links import build_connection_groups, add_ping_to_groups
        client = await get_client(key["server_id"])
        from bot.services.cdn import get_connection_links
        raw = await get_connection_links(client, key_id, key["sub_id"])
        groups = build_connection_groups(raw)  # v1.197: + AmneziaWG/WireGuard/TUIC (по лицензии)
        groups = await add_ping_to_groups(groups)
        vpn_active = _get_client_ip(request) in await _get_known_vpn_server_ips()
        return web.json_response({"groups": groups, "vpn_active": vpn_active})
    except Exception as e:
        logger.warning(f"handle_public_key_inbounds: ошибка для ключа {key_id}: {e}")
        return web.json_response({"error": "internal_error"}, status=500)


def _resolve_site_account_internal_user_id(account: dict) -> Optional[int]:
    """Внутренний user_id (бот) для этого сайт-аккаунта — та же служебная
    личность, на которой лежит баланс (см. handle_public_account_referral):
    для аккаунтов, привязанных к Telegram — обычный user по telegram_id,
    для чисто сайтовых (OAuth/телефон) — их постоянный placeholder_user_id."""
    if account.get("telegram_id"):
        from database.requests import get_user_internal_id
        return get_user_internal_id(account["telegram_id"])
    from database.db_accounts import get_or_create_placeholder_user_for_site_account
    return get_or_create_placeholder_user_for_site_account(account["id"])


def _cdn_key_info(key_id: int, account: Optional[dict] = None) -> dict:
    """Состояние CDN-пакета ключа для личного кабинета (сайт и WebApp)."""
    try:
        from bot.services import cdn as _cdn
        from database import db_cdn
        key_id = int(key_id)
        from database.db_keys import get_vpn_key_by_id as _get_key
        _cdn_key = _get_key(key_id) or {}
        pack = db_cdn.get_pack(key_id)
        pack_view = None
        if pack:
            pack_view = {
                "status": pack["status"],
                "used_bytes": int(pack["used_bytes"] or 0),
                "limit_bytes": int(pack["limit_bytes"] or 0),
                "expires_at": pack["expires_at"],
                "is_free": bool(pack.get("is_free")),
            }
        balance_cents = None
        if account:
            try:
                from database.requests import get_user_balance
                internal_id = _resolve_site_account_internal_user_id(account)
                if internal_id:
                    balance_cents = int(get_user_balance(internal_id) or 0)
            except Exception:
                balance_cents = None
        return {
            "offered": bool(_cdn.is_cdn_offered_for_key(key_id)),
            "price_cents": _cdn.get_sale_price_cents(),
            "price_text": _cdn.format_price(_cdn.get_sale_price_cents()),
            "gb": _cdn.get_cdn_pack_gb(),
            "days": _cdn.pack_term_days(_cdn_key),
            "pack": pack_view,
            "balance_cents": balance_cents,
            "tariff_id": (_cdn.ensure_cdn_tariff() if _cdn.get_sale_price_cents() > 0 else 0) or None,
        }
    except Exception as e:
        logger.warning(f"CDN info для ключа {key_id}: {e}")
        return {"offered": False}


async def _cdn_buy_response(key_id: int, account: dict) -> web.Response:
    """Покупка CDN-пакета с баланса: общая логика сайта и WebApp."""
    info = _cdn_key_info(key_id, account)
    if not info.get("offered") or int(info.get("price_cents") or 0) <= 0:
        return web.json_response({"error": "cdn_unavailable", "message": "Покупка CDN сейчас недоступна."}, status=400)

    internal_user_id = _resolve_site_account_internal_user_id(account)
    if not internal_user_id:
        return web.json_response({"error": "account_not_linked", "message": "Аккаунт не привязан к балансу."}, status=400)

    from bot.services import cdn as _cdn
    from bot.services.panel_sync_coordinator import panel_sync_coordinator
    from bot.services.user_locks import try_begin_purchase, end_purchase
    # v1.332: тот же ключ защиты, что и в боте — двойной клик не покупает второй пакет
    guard_key = ("cdn", int(key_id))
    if not try_begin_purchase(guard_key):
        return web.json_response(
            {"error": "in_progress", "message": "Пакет уже оформляется или только что оформлен."}, status=429,
        )
    result = {}
    try:
        async with panel_sync_coordinator.regular():
            result = await _cdn.purchase_pack(key_id, int(internal_user_id))
    except Exception as e:
        logger.warning(f"CDN buy с сайта, ключ {key_id}: {e}")
        return web.json_response({"error": "internal_error", "message": "Не удалось оформить пакет. Попробуйте позже."}, status=502)
    finally:
        end_purchase(guard_key, bool(result.get("ok")))

    if not result.get("ok"):
        if result.get("error") == "insufficient_funds":
            return web.json_response({
                "error": "insufficient_balance",
                "message": f"Недостаточно средств на балансе. Нужно {_cdn.format_price(result.get('need', 0))}.",
            }, status=400)
        extra = " Деньги возвращены на баланс." if result.get("refunded") else ""
        return web.json_response({"error": "cdn_failed", "message": f"{result.get('error')}.{extra}"}, status=502)

    return web.json_response({
        "ok": True,
        "message": _cdn.paid_message_short(),
        "cdn": _cdn_key_info(key_id, account),
    })


async def handle_key_cdn_buy(request: web.Request) -> web.Response:
    """POST /api/key/{key_id}/cdn/buy — покупка CDN-пакета в Telegram WebApp
    (авторизация по initData), оплата с баланса бота."""
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        key_id = int(request.match_info["key_id"])
    except (KeyError, ValueError):
        return web.json_response({"error": "invalid_key_id"}, status=400)
    from database.requests import get_key_details_for_user
    if not get_key_details_for_user(key_id, telegram_id):
        return web.json_response({"error": "key_not_found"}, status=404)
    return await _cdn_buy_response(key_id, {"telegram_id": telegram_id})


async def handle_public_account_key_cdn_buy(request: web.Request) -> web.Response:
    """POST /api/public/account/key/cdn/buy — покупка CDN-пакета для ключа
    личного кабинета с личного баланса (обход белых списков).
    Body JSON: {"key_id": int}"""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    key_id = data.get("key_id")
    if not key_id:
        return web.json_response({"error": "key_id_required"}, status=400)

    from database.requests import get_site_account_by_id
    account = get_site_account_by_id(account_id)
    if not account or not _verify_key_belongs_to_account(int(key_id), account):
        return web.json_response({"error": "key_not_found"}, status=404)

    return await _cdn_buy_response(int(key_id), account)


async def handle_public_account_key_renew_create(request: web.Request) -> web.Response:
    """POST /api/public/account/key/renew/create — продление КОНКРЕТНОГО
    ключа для текущей сессии (работает и при нескольких ключах у клиента).
    Body JSON: {"key_id": int, "tariff_id": int}"""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    key_id = data.get("key_id")
    tariff_id = data.get("tariff_id")
    if not key_id:
        return web.json_response({"error": "key_id_required"}, status=400)

    from database.requests import get_site_account_by_id
    account = get_site_account_by_id(account_id)
    if not account or not _verify_key_belongs_to_account(int(key_id), account):
        return web.json_response({"error": "key_not_found"}, status=404)

    if not tariff_id:
        # ECLIPSE: автопродление на тот же тариф, что уже был у ключа —
        # клиент не выбирает тариф заново при обычном продлении.
        from database.requests import get_vpn_key_by_id
        current_key = get_vpn_key_by_id(int(key_id))
        if not current_key or not current_key.get("tariff_id"):
            return web.json_response({"error": "current_tariff_not_found"}, status=404)
        tariff_id = current_key["tariff_id"]

    from database.db_tariffs import get_tariff_by_id
    from database.db_payments import create_anonymous_purchase, save_anonymous_purchase_payment_id

    tariff = get_tariff_by_id(int(tariff_id))
    if not _tariff_purchasable(tariff, key_id) or not _renewal_tariff_allowed(tariff, key_id):
        return web.json_response({"error": "tariff_not_found"}, status=404)

    price_rub = float(tariff.get("price_rub") or 0)
    if price_rub <= 0:
        return web.json_response({"error": "invalid_price"}, status=400)

    order_id = _generate_public_order_id()

    try:
        create_anonymous_purchase(order_id, tariff["id"], renewal_of_key_id=int(key_id), from_app=request.headers.get("X-Eclipse-App") == "1", platform=_request_platform(request))

        from aiogram import Bot
        from config import BOT_TOKEN
        from bot.services.billing import create_yookassa_qr_payment

        pay_bot = Bot(token=BOT_TOKEN)
        try:
            bot_info = await pay_bot.get_me()
            description = _pub(tariff)
            yk_result = await create_yookassa_qr_payment(
                amount_rub=price_rub, order_id=order_id, description=description,
                bot_name=bot_info.username,
            )
        finally:
            await pay_bot.session.close()

        save_anonymous_purchase_payment_id(order_id, yk_result["yookassa_payment_id"])
        # Фоновая подстраховка для сайтовых заказов теперь идёт через ОТДЕЛЬНУЮ,
        # правильную систему (get_abandoned_anonymous_purchases +
        # run_anonymous_payment_auto_check_scheduler) — она сканирует
        # anonymous_purchases напрямую по времени, без отдельной таблицы
        # очереди. Раньше здесь ОШИБОЧНО вызывался schedule_payment_auto_check,
        # рассчитанный на заказы БОТА (payment_auto_checks.order_id имеет
        # FOREIGN KEY на payments.order_id) — у сайтовых заказов нет строки в
        # payments вообще, поэтому эта вставка ломалась с "FOREIGN KEY
        # constraint failed" везде, где SQLite строго проверяет внешние ключи.

        qr_image_b64 = base64.b64encode(yk_result["qr_image_data"]).decode("ascii")
        qr_image_data_url = f"data:image/png;base64,{qr_image_b64}"

        return web.json_response({
            "order_id": order_id,
            "qr_image_url": qr_image_data_url,
            "qr_url": yk_result["qr_url"],
            "amount_rub": price_rub,
        })
    except Exception as e:
        logger.error(f"Public account key/renew/create error: {e}")
        return web.json_response({"error": "payment_creation_failed"}, status=502)


async def handle_public_account_key_renew_check(request: web.Request) -> web.Response:
    """POST /api/public/account/key/renew/check — проверка статуса
    продления конкретного ключа. Body JSON: {"order_id": "..."}"""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    order_id = (data.get("order_id") or "").strip()
    if not order_id:
        return web.json_response({"error": "order_id_required"}, status=400)

    from database.requests import get_anonymous_purchase_by_order_id, mark_anonymous_purchase_paid
    from bot.services.billing import check_yookassa_payment_status

    purchase = get_anonymous_purchase_by_order_id(order_id)
    if not purchase or not purchase.get("renewal_of_key_id"):
        return web.json_response({"error": "order_not_found"}, status=404)

    from database.requests import get_site_account_by_id
    _owner = get_site_account_by_id(account_id)
    if not _owner or not _verify_key_belongs_to_account(int(purchase["renewal_of_key_id"]), _owner):
        return web.json_response({"error": "order_not_found"}, status=404)

    if purchase["status"] == "paid":
        return web.json_response({"status": "paid", "message": "Ключ уже продлён."})

    payment_id = purchase.get("yookassa_payment_id")
    if not payment_id:
        return web.json_response({"status": "pending", "message": "Платёж ещё создаётся, попробуйте через пару секунд."})

    try:
        yk_status = await check_yookassa_payment_status(payment_id)
    except Exception as e:
        logger.error(f"Public account key renew status check error: {e}")
        return web.json_response({"status": "pending", "message": "Не удалось проверить статус, попробуйте ещё раз."})

    if yk_status != "succeeded":
        status_map = {"pending": "pending", "waiting_for_capture": "pending", "canceled": "failed"}
        return web.json_response({"status": status_map.get(yk_status, "pending")})

    if not mark_anonymous_purchase_paid(order_id, payment_id):
        purchase = get_anonymous_purchase_by_order_id(order_id)
        if purchase and purchase["status"] == "paid":
            return web.json_response({"status": "paid", "message": "Ключ уже продлён."})
        return web.json_response({"status": "pending", "message": "Обрабатываем платёж, попробуйте через несколько секунд."})

    from bot.services.anonymous_purchase import complete_renewal_purchase
    result = await complete_renewal_purchase(purchase)
    if not result.get("ok"):
        return web.json_response({"status": "pending", "message": result.get("message")})
    return web.json_response({"status": "paid", "message": result.get("message")})


async def handle_public_account_key_renew_balance(request: web.Request) -> web.Response:
    """v1.329: защита от двойного продления (двойной клик → два списания)."""
    account_id = _verify_session(request.cookies.get("site_session"))
    try:
        data = await request.json()
    except Exception:
        data = {}
    if account_id and isinstance(data, dict) and data.get("key_id"):
        return await _guarded_purchase(
            ("site_renew_balance", int(account_id), str(data.get("key_id"))),
            _handle_public_account_key_renew_balance_impl(request),
        )
    return await _handle_public_account_key_renew_balance_impl(request)


async def _handle_public_account_key_renew_balance_impl(request: web.Request) -> web.Response:
    """POST /api/public/account/key/renew/balance — продление КОНКРЕТНОГО
    ключа личного кабинета оплатой с личного баланса, без QR/ЮKassa —
    завершается сразу, синхронно, в один запрос (в отличие от
    /create + /check для ЮKassa).
    Body JSON: {"key_id": int, "tariff_id": int | null}"""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    from database.requests import is_balance_payment_enabled as _bp_on
    if not _bp_on():
        return web.json_response({"error": "balance_payment_disabled"}, status=403)
    key_id = data.get("key_id")
    tariff_id = data.get("tariff_id")
    if not key_id:
        return web.json_response({"error": "key_id_required"}, status=400)

    from database.requests import get_site_account_by_id
    account = get_site_account_by_id(account_id)
    if not account or not _verify_key_belongs_to_account(int(key_id), account):
        return web.json_response({"error": "key_not_found"}, status=404)

    if not tariff_id:
        # Тот же автовыбор текущего тарифа, что и в .../key/renew/create.
        from database.requests import get_vpn_key_by_id
        current_key = get_vpn_key_by_id(int(key_id))
        if not current_key or not current_key.get("tariff_id"):
            return web.json_response({"error": "current_tariff_not_found"}, status=404)
        tariff_id = current_key["tariff_id"]

    from database.db_tariffs import get_tariff_by_id
    tariff = get_tariff_by_id(int(tariff_id))
    if not _tariff_purchasable(tariff, key_id) or not _renewal_tariff_allowed(tariff, key_id):
        return web.json_response({"error": "tariff_not_found"}, status=404)

    price_cents = int(round(float(tariff.get("price_rub") or 0) * 100))
    if price_cents <= 0:
        return web.json_response({"error": "invalid_price"}, status=400)

    internal_user_id = _resolve_site_account_internal_user_id(account)
    if not internal_user_id:
        return web.json_response({"error": "account_not_linked"}, status=400)

    import time as _time
    from bot.services.balance import debit_user_balance, credit_user_balance

    order_reference = f"site-key-renew-{key_id}-{int(_time.time() * 1000)}"
    debit_result = await debit_user_balance(
        internal_user_id, price_cents,
        source="payment_balance", reason="Продление ключа с сайта (оплата балансом)",
        reference_type="site_key_renewal", reference_id=order_reference,
        metadata={"key_id": int(key_id), "tariff_id": int(tariff_id)},
    )
    if not debit_result.get("ok"):
        if debit_result.get("status") == "insufficient_funds":
            return web.json_response({
                "error": "insufficient_balance",
                "message": "Недостаточно средств на балансе для этого тарифа.",
                "balance_cents": debit_result.get("balance_before", 0),
                "required_cents": price_cents,
            }, status=400)
        return web.json_response({"error": "debit_failed", "message": "Не удалось списать баланс."}, status=502)

    from bot.services.anonymous_purchase import renew_anonymous_vpn_key
    try:
        result = await renew_anonymous_vpn_key(int(key_id), int(tariff_id), payment_type="balance", from_app=request.headers.get("X-Eclipse-App") == "1")
    except Exception as e:
        result = {"ok": False, "message": str(e)}

    if not result.get("ok"):
        # Продление не удалось уже ПОСЛЕ списания — возвращаем деньги,
        # чтобы клиент не остался без ключа и без баланса одновременно.
        await credit_user_balance(
            internal_user_id, price_cents,
            source="refund", reason="Возврат за неудавшееся продление ключа с сайта (баланс)",
            reference_type="site_key_renewal", reference_id=order_reference,
            metadata={"key_id": int(key_id), "tariff_id": int(tariff_id)},
        )
        return web.json_response({"error": "renew_failed", "message": result.get("message")}, status=502)

    return web.json_response({"status": "paid", "message": result.get("message")})


def _serialize_device(d: dict) -> dict:
    """Готовит одну запись устройства для отдачи фронтенду сайта."""
    return {
        "device_id": d.get("device_id"),
        "ip": d.get("ip"),
        "os": d.get("os"),
        "os_version": d.get("os_version"),
        "model": d.get("model"),
        "first_seen": d.get("first_seen"),
        "last_seen": d.get("last_seen"),
    }


async def handle_public_account_key_devices(request: web.Request) -> web.Response:
    """POST /api/public/account/key/devices — список подключённых устройств
    ключа личного кабинета: с типом/моделью (режим HWID) или списком IP
    (режим IP, без типа устройства — панель их не хранит в этом режиме).
    Body JSON: {"key_id": int}"""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    key_id = data.get("key_id")
    if not key_id:
        return web.json_response({"error": "key_id_required"}, status=400)

    from database.requests import get_site_account_by_id, get_key_details_by_id
    account = get_site_account_by_id(account_id)
    if not account or not _verify_key_belongs_to_account(int(key_id), account):
        return web.json_response({"error": "key_not_found"}, status=404)

    key = get_key_details_by_id(int(key_id))
    if not key or not key.get("panel_email"):
        return web.json_response({"error": "key_not_configured"}, status=400)

    from bot.services.device_management import get_devices_for_key, DeviceManagementError
    try:
        result = await get_devices_for_key(key)
    except DeviceManagementError as e:
        return web.json_response({"error": "panel_error", "message": str(e)}, status=502)
    except Exception as e:
        logger.warning(f"Public account key/devices error для ключа {key_id}: {e}")
        return web.json_response({"error": "internal_error"}, status=502)

    return web.json_response({
        "limit_type": result["limit_type"],
        "max_devices": result.get("max_devices"),
        "current_count": result["current_count"],
        "devices": [_serialize_device(d) for d in result.get("devices") or []],
    })


async def handle_public_account_key_device_disconnect(request: web.Request) -> web.Response:
    """POST /api/public/account/key/device_disconnect — отключает ОДНО
    устройство ключа личного кабинета (доступно только в режиме HWID).
    Body JSON: {"key_id": int, "device_id": int}"""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    key_id = data.get("key_id")
    device_id = data.get("device_id")
    if not key_id or device_id is None:
        return web.json_response({"error": "key_id_and_device_id_required"}, status=400)

    from database.requests import get_site_account_by_id, get_key_details_by_id
    account = get_site_account_by_id(account_id)
    if not account or not _verify_key_belongs_to_account(int(key_id), account):
        return web.json_response({"error": "key_not_found"}, status=404)

    key = get_key_details_by_id(int(key_id))
    if not key or not key.get("panel_email"):
        return web.json_response({"error": "key_not_configured"}, status=400)

    from bot.services.device_management import disconnect_device as _disconnect_device
    try:
        result = await _disconnect_device(key, int(device_id))
    except Exception as e:
        logger.warning(f"Public account key/device_disconnect error для ключа {key_id}: {e}")
        return web.json_response({"error": "internal_error"}, status=502)

    if not result.get("ok"):
        return web.json_response({"error": "disconnect_failed", "message": result.get("message")}, status=502)

    return web.json_response({"status": "ok", "message": result.get("message")})


async def handle_public_account_buy_balance(request: web.Request) -> web.Response:
    """POST /api/public/account/buy/balance — покупка НОВОГО ключа для
    залогиненного личного кабинета сайта, оплата с личного баланса, без
    QR/ЮKassa — завершается сразу, синхронно, в один запрос.
    Body JSON: {"tariff_id": int}"""
    account_id = _verify_session(request.cookies.get("site_session"))
    if not account_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    from database.requests import is_balance_payment_enabled as _bp_on
    if not _bp_on():
        return web.json_response({"error": "balance_payment_disabled"}, status=403)
    tariff_id = data.get("tariff_id")
    if not tariff_id:
        return web.json_response({"error": "tariff_id_required"}, status=400)

    from bot.services.anonymous_purchase import complete_anonymous_purchase_via_balance
    from bot.services.user_locks import try_begin_purchase, end_purchase
    guard_key = ("site_balance", int(account_id), str(tariff_id))
    if not try_begin_purchase(guard_key):
        return web.json_response({"error": "purchase_failed", "message": "Покупка уже оформляется, подождите несколько секунд."}, status=429)
    _done = False
    try:
        result = await complete_anonymous_purchase_via_balance(
            account_id, int(tariff_id), promo_code=request.cookies.get("site_promo_code"),
            from_app=request.headers.get("X-Eclipse-App") == "1",
            platform=_request_platform(request),
        )
        _done = bool(result.get("ok"))
    except Exception as e:
        logger.error(f"Public account buy/balance error: {e}")
        return web.json_response({"error": "payment_creation_failed"}, status=502)
    finally:
        end_purchase(guard_key, _done)

    if not result.get("ok"):
        if result.get("insufficient"):
            return web.json_response({
                "error": "insufficient_balance",
                "message": result.get("message"),
                "balance_cents": result.get("balance_cents", 0),
                "required_cents": result.get("required_cents", 0),
            }, status=400)
        return web.json_response({"error": "purchase_failed", "message": result.get("message")}, status=502)

    return web.json_response({
        "status": "paid",
        "claim_code": result.get("claim_code"),
        "sub_url": result.get("sub_url"),
    })


async def handle_public_account_lookup(request: web.Request) -> web.Response:
    """POST /api/public/account/lookup — вход в личный кабинет по коду,
    без Telegram. Body JSON: {"code": "XXXX-XXXX"}"""
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    code = (data.get("code") or "").strip()
    if not code:
        return web.json_response({"ok": False, "message": "Введите код."}, status=400)

    # v1.212: как у session-login — не более 10 неудачных попыток с одного IP за 10 минут
    _lk_ip = _get_client_ip(request)
    if not _rl_allowed(f"lookup-fail:{_lk_ip}", 10, 600):
        return web.json_response(
            {"ok": False, "message": "Слишком много неудачных попыток. Попробуйте через 10 минут."},
            status=429,
        )

    # v1.450: подбор с множества IP — общий потолок неудачных попыток за час (обычных ошибок ввода единицы)
    if not _rl_allowed("lookup-fail-all", 300, 3600):
        return web.json_response(
            {"ok": False, "message": "Слишком много неудачных попыток. Попробуйте позже."},
            status=429,
        )

    from bot.services.anonymous_purchase import get_account_info_by_claim_code
    result = await get_account_info_by_claim_code(code)
    if not (isinstance(result, dict) and result.get("ok")):
        _rl_record(f"lookup-fail:{_lk_ip}")
        _rl_record("lookup-fail-all")
    return web.json_response(result)


async def handle_public_account_renew_create(request: web.Request) -> web.Response:
    """POST /api/public/account/renew/create — создаёт платёж на продление
    существующего ключа личного кабинета.
    Body JSON: {"code": "XXXX-XXXX", "tariff_id": int}"""
    _pip = _get_client_ip(request)
    if not _rl_allowed(f"pubrenew:{_pip}", 20, 3600):
        return web.json_response({"error": "rate_limited"}, status=429)
    _rl_record(f"pubrenew:{_pip}")
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    code = (data.get("code") or "").strip()
    tariff_id = data.get("tariff_id")
    if not code or not tariff_id:
        return web.json_response({"error": "code_and_tariff_id_required"}, status=400)

    from bot.services.anonymous_purchase import get_account_info_by_claim_code
    account = await get_account_info_by_claim_code(code)
    if not account.get("ok"):
        return web.json_response({"error": "invalid_code", "message": account.get("message")}, status=404)

    from database.db_tariffs import get_tariff_by_id
    from database.db_payments import create_anonymous_purchase, save_anonymous_purchase_payment_id

    tariff = get_tariff_by_id(int(tariff_id))
    if not _tariff_purchasable(tariff, account.get("key_id")) or not _renewal_tariff_allowed(tariff, account.get("key_id")):
        return web.json_response({"error": "tariff_not_found"}, status=404)

    price_rub = float(tariff.get("price_rub") or 0)
    if price_rub <= 0:
        return web.json_response({"error": "invalid_price"}, status=400)

    order_id = _generate_public_order_id()

    try:
        create_anonymous_purchase(order_id, tariff["id"], renewal_of_key_id=account["key_id"], from_app=request.headers.get("X-Eclipse-App") == "1", platform=_request_platform(request))

        from aiogram import Bot
        from config import BOT_TOKEN
        from bot.services.billing import create_yookassa_qr_payment

        pay_bot = Bot(token=BOT_TOKEN)
        try:
            bot_info = await pay_bot.get_me()
            description = _pub(tariff)
            yk_result = await create_yookassa_qr_payment(
                amount_rub=price_rub, order_id=order_id, description=description,
                bot_name=bot_info.username,
            )
        finally:
            await pay_bot.session.close()

        save_anonymous_purchase_payment_id(order_id, yk_result["yookassa_payment_id"])
        # Фоновая подстраховка для сайтовых заказов теперь идёт через ОТДЕЛЬНУЮ,
        # правильную систему (get_abandoned_anonymous_purchases +
        # run_anonymous_payment_auto_check_scheduler) — она сканирует
        # anonymous_purchases напрямую по времени, без отдельной таблицы
        # очереди. Раньше здесь ОШИБОЧНО вызывался schedule_payment_auto_check,
        # рассчитанный на заказы БОТА (payment_auto_checks.order_id имеет
        # FOREIGN KEY на payments.order_id) — у сайтовых заказов нет строки в
        # payments вообще, поэтому эта вставка ломалась с "FOREIGN KEY
        # constraint failed" везде, где SQLite строго проверяет внешние ключи.

        qr_image_b64 = base64.b64encode(yk_result["qr_image_data"]).decode("ascii")
        qr_image_data_url = f"data:image/png;base64,{qr_image_b64}"

        return web.json_response({
            "order_id": order_id,
            "qr_image_url": qr_image_data_url,
            "qr_url": yk_result["qr_url"],
            "amount_rub": price_rub,
        })
    except Exception as e:
        logger.error(f"Public account renew/create error: {e}")
        return web.json_response({"error": "payment_creation_failed"}, status=502)


async def handle_public_account_renew_check(request: web.Request) -> web.Response:
    """POST /api/public/account/renew/check — проверяет статус платежа за
    продление и, если оплачен, реально продлевает ключ.
    Body JSON: {"order_id": "..."}"""
    _cip = _get_client_ip(request)
    if not _rl_allowed(f"paycheck:{_cip}", 240, 3600):
        return web.json_response({"error": "rate_limited", "status": "pending"}, status=429)
    _rl_record(f"paycheck:{_cip}")
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)

    order_id = (data.get("order_id") or "").strip()
    if not order_id:
        return web.json_response({"error": "order_id_required"}, status=400)

    from database.db_payments import get_anonymous_purchase_by_order_id, mark_anonymous_purchase_paid
    from bot.services.billing import check_yookassa_payment_status

    purchase = get_anonymous_purchase_by_order_id(order_id)
    if not purchase or not purchase.get("renewal_of_key_id"):
        return web.json_response({"error": "order_not_found"}, status=404)

    if purchase["status"] in ("paid", "claimed"):
        return web.json_response({"status": "paid", "message": "Ключ уже продлён."})

    payment_id = purchase.get("yookassa_payment_id")
    if not payment_id:
        return web.json_response({"status": "pending", "message": "Платёж ещё создаётся, попробуйте через пару секунд."})

    try:
        yk_status = await check_yookassa_payment_status(payment_id)
    except Exception as e:
        logger.error(f"Public renew check error: {e}")
        return web.json_response({"status": "pending", "message": "Не удалось проверить статус, попробуйте ещё раз."})

    if yk_status != "succeeded":
        status_map = {"pending": "pending", "waiting_for_capture": "pending", "canceled": "failed"}
        return web.json_response({"status": status_map.get(yk_status, "pending")})

    if not mark_anonymous_purchase_paid(order_id, payment_id):
        purchase = get_anonymous_purchase_by_order_id(order_id)
        if purchase and purchase["status"] in ("paid", "claimed"):
            return web.json_response({"status": "paid", "message": "Ключ уже продлён."})
        return web.json_response({"status": "pending", "message": "Обрабатываем платёж, попробуйте через несколько секунд."})

    from bot.services.anonymous_purchase import complete_renewal_purchase
    result = await complete_renewal_purchase(purchase)
    if not result.get("ok"):
        return web.json_response({"status": "pending", "message": result.get("message")})
    return web.json_response({"status": "paid", "message": result.get("message")})



async def handle_rename(request: web.Request) -> web.Response:
    """POST /api/rename — переименование ключа.

    Body JSON: {"key_id": 123, "name": "Новое имя"}
    """
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        data = await request.json()
        key_id = int(data.get("key_id", 0))
        new_name = (data.get("new_name") or data.get("name") or "").strip()

        if not key_id:
            return web.json_response({"error": "invalid_key_id"}, status=400)

        if len(new_name) > 30:
            return web.json_response({"error": "name_too_long"}, status=400)

        from database.db_keys import update_key_custom_name

        success = update_key_custom_name(key_id, telegram_id, new_name)
        if success:
            return web.json_response({"success": True})
        else:
            return web.json_response({"error": "not_found_or_forbidden"}, status=404)

    except (ValueError, TypeError):
        return web.json_response({"error": "bad_request"}, status=400)
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)
    except Exception as e:
        logger.error(f"WebApp /api/rename error: {e}", exc_info=True)
        return web.json_response({"error": "internal_error"}, status=500)


async def handle_delete(request: web.Request) -> web.Response:
    """POST /api/delete — удаление истекшего ключа.

    Body JSON: {"key_id": 123}
    Удаляет только если ключ принадлежит пользователю и не активен.
    """
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        data = await request.json()
        key_id = int(data.get("key_id", 0))

        if not key_id:
            return web.json_response({"error": "invalid_key_id"}, status=400)

        from database.db_keys import get_key_details_for_user, delete_vpn_key
        from bot.services.vpn_api import get_client

        key = get_key_details_for_user(key_id, telegram_id)
        if not key:
            return web.json_response({"error": "not_found_or_forbidden"}, status=404)

        # Запрещаем удалять активные ключи
        if key.get("is_active"):
            return web.json_response({"error": "key_still_active"}, status=400)

        # Удаляем клиента с панели 3X-UI
        if key.get("server_id") and key.get("panel_email"):
            try:
                client = await get_client(key["server_id"])
                if key.get("sub_id"):
                    deleted = await client.delete_clients_by_email_on_server(key["panel_email"])
                    logger.info(f"Subscription-ключ {key_id}: удалено {deleted} клиентов с панели")
                elif key.get("panel_inbound_id") and key.get("client_uuid"):
                    await client.delete_client(key["panel_inbound_id"], key["client_uuid"])
                    logger.info(f"Клиент {key.get('panel_email')} удалён с панели")
            except Exception as e:
                logger.warning(f"Не удалось удалить клиента с панели: {e}")

        success = delete_vpn_key(key_id)
        if success:
            return web.json_response({"success": True})
        else:
            return web.json_response({"error": "db_error"}, status=500)

    except (ValueError, TypeError):
        return web.json_response({"error": "bad_request"}, status=400)
    except json.JSONDecodeError:
        return web.json_response({"error": "invalid_json"}, status=400)
    except Exception as e:
        logger.error(f"WebApp /api/delete error: {e}", exc_info=True)
        return web.json_response({"error": "internal_error"}, status=500)


async def handle_referral(request: web.Request) -> web.Response:
    """GET /api/referral — реферальная программа и личный баланс.

    Returns: {referral_link, balance_cents, balance_human, referrals_count}
    """
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)

    try:
        from database.db_users import (
            get_user_by_telegram_id,
            get_user_balance,
            ensure_user_referral_code,
        )
        from database.connection import get_connection

        user = get_user_by_telegram_id(telegram_id)
        if not user:
            return web.json_response({"error": "user_not_found"}, status=404)

        user_internal_id = user["id"]
        balance_cents = get_user_balance(user_internal_id)

        referral_code = ensure_user_referral_code(user_internal_id)

        # Get bot username from the running bot instance (set at main.py startup)
        from bot.utils.runtime_state import get_bot_username
        bot_username = get_bot_username() or None

        # НЕ подставляем чужой bot_username как fallback — если lookup не
        # удался, лучше пустая ссылка (клиент попробует обновить страницу),
        # чем реферальная ссылка, ведущая на другого, чужого бота.
        referral_link = f"https://t.me/{bot_username}?start=ref_{referral_code}" if bot_username else ""
        if telegram_id < 0:  # клиент сайта без Telegram — приглашаем на сайт, как в /shop
            from database.requests import get_effective_webapp_url
            site = (get_effective_webapp_url() or "").rstrip("/")
            referral_link = f"{site}/shop?ref={referral_code}" if site else ""

        # Count referrals
        referrals_count = 0
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT COUNT(*) as cnt FROM users WHERE referred_by = ?",
                (user_internal_id,)
            ).fetchone()
            if row:
                referrals_count = row["cnt"]
        except Exception:
            # Fallback: try referred_by_code field
            try:
                conn2 = get_connection.__wrapped__ if hasattr(get_connection, '__wrapped__') else None
                row = conn.execute(
                    "SELECT COUNT(*) as cnt FROM users WHERE referred_by_code = ?",
                    (referral_code,)
                ).fetchone()
                if row:
                    referrals_count = row["cnt"]
            except Exception:
                pass
        finally:
            conn.close()

        # Format balance
        from bot.utils.ru_format import format_rub
        balance_human = format_rub(balance_cents, cents=True)

        return web.json_response({
            "referral_link": referral_link,
            "referral_code": referral_code,
            "balance_cents": balance_cents,
            "balance_human": balance_human,
            "referrals_count": referrals_count,
        })

    except Exception as e:
        logger.error(f"WebApp /api/referral error: {e}", exc_info=True)
        return web.json_response({"error": "internal_error"}, status=500)


async def handle_weblink(request: web.Request) -> web.Response:
    """GET /api/weblink — генерирует подписанную ссылку для браузера (TTL 1 час)."""
    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        return web.json_response({"error": "unauthorized"}, status=401)
    # Внешняя страница с подписанной ссылкой — только если админ сам задал
    # WEBLINK_URL в config.py. Иначе ведём на личный кабинет собственного сайта
    # (без токена): данные клиента не уходят на чужой домен.
    try:
        from config import WEBLINK_URL
    except ImportError:
        WEBLINK_URL = ""
    base = (WEBLINK_URL or "").strip().rstrip("/")
    if base:
        from config import BOT_TOKEN
        from bot.utils.webtoken import make_token
        token = make_token(telegram_id, BOT_TOKEN, ttl_seconds=3600)
        return web.json_response({"url": f"{base}?token={token}"})
    from database.requests import get_effective_webapp_url, is_site_auth_method_enabled
    site = (get_effective_webapp_url() or "").strip().rstrip("/")
    if not site:
        return web.json_response({"error": "not_configured"}, status=404)
    if telegram_id < 0 or not is_site_auth_method_enabled('code'):  # <0: сайт-аккаунт, он уже в браузере
        return web.json_response({"url": f"{site}/"})
    # Одноразовый код (10 мин): кабинет в браузере сразу открывается под этим клиентом
    from database.requests import create_site_login_code
    code = create_site_login_code(telegram_id)
    return web.json_response({"url": f"{site}/?code={code}"})

async def handle_qr_png(request: web.Request) -> web.Response:
    """GET /api/qr.png?d=... — v1.329: QR-код рисуется на своём сервере. Раньше страницы
    брали картинку у api.qrserver.com, и туда уходила ссылка подписки клиента."""
    data = request.query.get("d", "")
    if not data or len(data) > 2048:
        return web.Response(status=400, text="bad request")
    ip = _get_client_ip(request)
    if not _rl_allowed(f"qr:{ip}", 300, 3600):
        return web.Response(status=429, text="rate limited")
    _rl_record(f"qr:{ip}")
    try:
        import io
        import qrcode
        qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_L, box_size=8, border=2)
        qr.add_data(data)
        qr.make(fit=True)
        buf = io.BytesIO()
        qr.make_image(fill_color="black", back_color="white").save(buf, format="PNG")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"QR: {e}")
        return web.Response(status=500, text="error")
    resp = web.Response(body=buf.getvalue(), content_type="image/png")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


async def handle_favicon(request: web.Request) -> web.Response:
    """GET /favicon.ico — браузеры запрашивают этот путь напрямую,
    независимо от тегов <link rel=\"icon\"> в HTML."""
    favicon_path = os.path.join(_STATIC_DIR, "favicon.ico")
    if os.path.exists(favicon_path):
        return web.FileResponse(favicon_path)
    return web.Response(status=404)


async def handle_index(request: web.Request) -> web.Response:
    """GET / — раздаёт index.html."""
    index_path = os.path.join(_TEMPLATES_DIR, "index.html")
    return _serve_html_with_brand(
        index_path,
        title_format="{brand} · Личный кабинет",
        header_format="{brand}",
    )
def _extract_sub_id_from_sub_url(sub_url: str) -> Optional[str]:
    """Достаёт sub_id из ссылки вида '{webapp_url}/happ-sub/{sub_id}'."""
    if not sub_url or "/happ-sub/" not in sub_url:
        return None
    tail = sub_url.rsplit("/happ-sub/", 1)[1]
    # На случай query-параметров после sub_id (сейчас их не бывает, но на
    # будущее — не должны попасть в install_code lookup).
    return tail.split("?", 1)[0].split("#", 1)[0].strip() or None


def _import_error_page(title: str, message: str) -> web.Response:
    """Небольшая страница-заглушка в том же стиле, что и import.html —
    показывается вместо голого 404/503, когда ссылка на импорт оказалась
    нештатной (устарела, была подделана или тариф не позволяет импорт)."""
    page_html = f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{_html_module.escape(title)}</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
       background: #0f172a; color: #e2e8f0; display: flex; align-items: center;
       justify-content: center; min-height: 100vh; margin: 0; padding: 20px; }}
.card {{ background: #1e293b; border-radius: 16px; padding: 32px 24px; max-width: 380px;
        width: 100%; text-align: center; box-shadow: 0 4px 24px rgba(0,0,0,0.3); }}
.icon {{ font-size: 48px; margin-bottom: 12px; }}
h1 {{ font-size: 20px; margin: 0 0 12px; font-weight: 700; }}
p {{ font-size: 14px; color: #94a3b8; line-height: 1.6; margin: 6px 0; }}
</style></head><body>
<div class="card"><div class="icon">⚠️</div>
<h1>{_html_module.escape(title)}</h1>
<p>{_html_module.escape(message)}</p>
</div></body></html>"""
    return web.Response(text=page_html, content_type="text/html", status=400)


async def handle_import(request: web.Request) -> web.Response:
    """GET /import — раздаёт страницу-редирект для импорта подписки в
    Happ/INCY/Karing/ECLIPSE VPN.

    ВАЖНО: `url` из query-параметров — это ссылка, которую приложение
    клиента добавит себе как VPN-подписку, поэтому она принимается
    ТОЛЬКО если это настоящая ссылка-подписка этого же сайта (вида
    "{webapp_url}/happ-sub/{sub_id}", см. get_public_subscription_url_for_key
    в vpn_api.py — все ссылки на импорт, которые бот/сайт показывают
    пользователю, всегда именно такие). Так исключается подстановка
    произвольного чужого адреса в диплинк (иначе ссылку с ДОВЕРЕННОГО
    домена можно было бы использовать, чтобы подсунуть пользователю чужой
    VPN-сервер). sub_id дополнительно сверяется с БД — так гарантированно
    импортируется именно та подписка, на которую указывает ссылка, а не
    произвольный текст.

    Для scheme=happ, если в админке настроены provider_code/auth_key
    happ-proxy.com (API лимитированных ссылок), дополнительно:
      1) при необходимости регистрирует домен сайта в happ-proxy.com
         (ensure_domain_registered — не чаще одного раза на смену домена);
      2) получает/создаёт install_code для sub_id этого ключа (кэшируется
         в БД — один install_code на подписку, не на каждый клик);
      3) передаёт install_code странице через встроенный <script>, чтобы
         клиентский JS добавил параметр InstallID к ссылке happ://add/...
         (см. happ.su/main/dev-docs/limited-links).
    Если API не настроено или запрос не удался — страница отдаётся как
    раньше, без InstallID (импорт всё равно работает, просто без лимита
    установок)."""
    from bot.services.license import is_feature_available
    if not is_feature_available("app_import"):
        return _import_error_page(
            "Функция недоступна",
            "Импорт подписки в приложение сейчас недоступен на этом тарифе.",
        )

    import_path = os.path.join(_TEMPLATES_DIR, "import.html")
    if not os.path.exists(import_path):
        return web.Response(text="<h1>Import template not found</h1>", status=404)

    scheme = request.query.get("scheme", "").strip().lower()

    # Помимо общей лицензионной фичи выше, админ конкретной установки может
    # независимо скрыть кнопку под каждое отдельное приложение (см.
    # database/db_settings.py, is_cabinet_import_app_enabled) — если так,
    # прямой запрос к /import с этим scheme тоже должен быть отклонён, а
    # не только скрыта сама кнопка на фронтенде.
    from database.requests import is_cabinet_import_app_enabled, CABINET_IMPORT_APPS
    if scheme in CABINET_IMPORT_APPS and not is_cabinet_import_app_enabled(scheme):
        return _import_error_page(
            "Функция недоступна",
            "Импорт подписки в это приложение сейчас отключён администратором.",
        )

    raw_url = request.query.get("url", "").strip()
    if not raw_url:
        return _import_error_page(
            "Ссылка не передана",
            "Откройте карточку ключа в боте или в личном кабинете и запустите импорт ещё раз.",
        )

    from database.requests import get_effective_webapp_url, get_vpn_key_by_sub_id
    webapp_url = (get_effective_webapp_url() or "").rstrip("/")
    expected_prefix = f"{webapp_url}/happ-sub/" if webapp_url else None

    sub_id = None
    if expected_prefix and raw_url.startswith(expected_prefix):
        sub_id = _extract_sub_id_from_sub_url(raw_url)

    if not sub_id:
        logger.warning(
            "handle_import: url не является собственной ссылкой-подпиской "
            "этого сайта (scheme=%s) — запрос отклонён", scheme,
        )
        return _import_error_page(
            "Ссылка недействительна",
            "Эта ссылка на импорт не похожа на настоящую ссылку-подписку этого "
            "сервиса — возможно, она устарела или повреждена. Откройте карточку "
            "ключа в боте или в личном кабинете и запустите импорт оттуда ещё раз.",
        )

    key = get_vpn_key_by_sub_id(sub_id)
    if not key:
        return _import_error_page(
            "Ключ не найден",
            "Похоже, эта подписка была удалена или ссылка устарела. Откройте "
            "«🔑 Мои ключи» в боте, чтобы получить актуальную ссылку на импорт.",
        )

    sub_url = raw_url

    install_code = ""
    if scheme == "happ":
        try:
            from bot.services.happ_proxy import is_configured, ensure_domain_registered, get_or_create_install_code_for_sub
            if is_configured():
                if webapp_url and await ensure_domain_registered(webapp_url):
                    install_code = await get_or_create_install_code_for_sub(sub_id) or ""
        except Exception as e:
            # Никогда не должны ломать сам импорт из-за проблем с
            # happ-proxy.com — в худшем случае просто без InstallID.
            logger.warning(f"handle_import: не удалось подготовить InstallID для happ-proxy.com: {e}")

    html = await asyncio.to_thread(lambda: open(import_path, encoding="utf-8").read())
    if install_code:
        # «<» экранируем: значение приходит из внешнего сервиса и не должно
        # уметь закрыть тег script.
        safe_install = json.dumps(install_code).replace("<", "\\u003c")
        injection = f'<script>window.__ECLIPSE_HAPP_INSTALLID__={safe_install};</script>'
        html = html.replace("<script>", injection + "\n<script>", 1)
    return web.Response(text=html, content_type="text/html")


async def handle_awg_open(request: web.Request) -> web.Response:
    """GET /awg-open/{token} — v1.217: страница скачивания конфигурации AmneziaWG.

    Токен выдаёт бот (bot.utils.awg_open_tokens), живёт 15 минут. В токене лежит
    текст .conf (личный ключ клиента), поэтому ответ не кэшируется и не индексируется."""
    from bot.services.license import is_feature_available
    if not is_feature_available("extra_protocols"):
        return _import_error_page(
            "Функция недоступна",
            "Импорт AmneziaWG сейчас недоступен на этом тарифе.",
        )
    from bot.utils.awg_open_tokens import get_link
    token = request.match_info.get("token", "")
    payload = get_link(token)
    if not isinstance(payload, dict) or not payload.get("conf"):
        return _import_error_page(
            "Ссылка устарела",
            "Вернитесь в бот и нажмите кнопку «Скачать конфигурацию» ещё раз.",
        )
    page_path = os.path.join(_TEMPLATES_DIR, "awg_open.html")
    if not os.path.exists(page_path):
        return web.Response(text="<h1>Template not found</h1>", status=404)
    page = await asyncio.to_thread(lambda: open(page_path, encoding="utf-8").read())
    file_url = f"/awg-open/{token}/file"
    page = page.replace("__FILE_URL_JSON__", json.dumps(file_url).replace("</", "<\\/"))
    resp = web.Response(text=page, content_type="text/html")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


async def handle_awg_file(request: web.Request) -> web.Response:
    """GET /awg-open/{token}/file — v1.217: отдаёт .conf как вложение (начинается загрузка)."""
    from bot.services.license import is_feature_available
    if not is_feature_available("extra_protocols"):
        return web.Response(text="Функция недоступна", status=403)
    from bot.utils.awg_open_tokens import get_link
    payload = get_link(request.match_info.get("token", ""))
    if not isinstance(payload, dict) or not payload.get("conf"):
        return web.Response(text="Ссылка устарела", status=404)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", str(payload.get("filename") or "ECLIPSE_AWG.conf"))
    if not name.lower().endswith(".conf"):
        name += ".conf"
    resp = web.Response(body=str(payload["conf"]).encode("utf-8"), content_type="application/octet-stream")
    resp.headers["Content-Disposition"] = f'attachment; filename="{name}"'
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


def _app_page_mode() -> tuple:
    """Как отвечать на /app: ("templates"|"redirect"|"stub", ссылка на своё приложение).

    templates — главная установка с настроенным своим приложением: отдаём
    встроенный лендинг приложений (как раньше). redirect — партнёрская
    установка со ссылкой «Своё приложение»: перенаправляем на неё, чтобы
    белый лейбл не показывал чужой лендинг. stub — приложение не настроено
    (или ссылка ведёт на этот же /app): показываем брендированную заглушку
    «Приложение скоро появится» вместо ошибки 404.
    """
    from urllib.parse import urlparse

    from database.requests import get_effective_own_app_url, get_effective_webapp_url

    own = (get_effective_own_app_url() or "").strip()
    if not own:
        return "stub", ""
    try:
        from bot.services.license import is_license_server
        is_main = bool(is_license_server())
    except Exception:
        is_main = False
    if is_main:
        return "templates", own
    site = (get_effective_webapp_url() or "").strip()
    if site:
        target, base = urlparse(own), urlparse(site)
        if target.netloc.lower() == base.netloc.lower() and (target.path.rstrip("/") or "") in (
            "", "/app", "/app/phone", "/app/windows", "/app/tv", "/app/login",
        ):
            return "stub", ""
    return "redirect", own


def _app_stub_response() -> web.Response:
    """Брендированная страница-заглушка, пока приложение не подключено."""
    from database.requests import get_effective_brand_name, get_effective_webapp_url

    brand = (get_effective_brand_name() or "").strip() or "VPN"
    site = (get_effective_webapp_url() or "").strip().rstrip("/")
    shop_url = f"{site}/shop" if site else "/shop"
    try:
        from bot.utils.runtime_state import get_bot_username
        bot_username = (get_bot_username() or "").strip().lstrip("@")
    except Exception:
        bot_username = ""
    bot_url = f"https://t.me/{bot_username}" if bot_username else ""

    esc = lambda value: _html_module.escape(str(value), quote=True)
    if bot_url:
        primary = (
            f'<a class="btn btn-gold" href="{esc(bot_url)}" target="_blank" rel="noopener">'
            'Открыть Telegram-бота</a>'
        )
        secondary = f'<a class="btn btn-ghost" href="{esc(shop_url)}">Как подключиться</a>'
    else:
        primary = f'<a class="btn btn-gold" href="{esc(shop_url)}">Перейти на сайт</a>'
        secondary = ""

    page_path = os.path.join(_TEMPLATES_DIR, "app_stub.html")
    try:
        with open(page_path, "r", encoding="utf-8") as fh:
            page = fh.read()
    except OSError:
        page = (
            '<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>{{TITLE}}</title></head>'
            '<body style="font-family:sans-serif;padding:32px;text-align:center">'
            '<h1>{{TITLE}}</h1><p>Приложение скоро появится. Пока подключайтесь через '
            'Happ, INCY или Karing — инструкция в боте.</p>'
            '<p><a href="{{SHOP_URL}}">Перейти на сайт</a></p></body></html>'
        )
    page = (
        page.replace("{{TITLE}}", esc(f"{brand} — приложение скоро появится"))
        .replace("{{BRAND}}", esc(brand))
        .replace("{{SHOP_URL}}", esc(shop_url))
        .replace("{{PRIMARY_BUTTON}}", primary)
        .replace("{{SECONDARY_BUTTON}}", secondary)
    )
    resp = web.Response(text=page, content_type="text/html")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


async def _serve_app_page(template: str) -> web.Response:
    mode, own = _app_page_mode()
    if mode == "stub":
        return _app_stub_response()
    if mode == "redirect":
        raise web.HTTPFound(own)
    page_path = os.path.join(_TEMPLATES_DIR, template)
    if not os.path.exists(page_path):
        return web.Response(text="<h1>App page not found</h1>", status=404)
    resp = web.FileResponse(page_path)
    resp.headers["Cache-Control"] = "no-cache"
    return resp


async def handle_app_page(request: web.Request) -> web.Response:
    """GET /app — лендинг приложений или заглушка, пока приложения нет."""
    return await _serve_app_page("app_premium.html")


async def handle_app_phone_page(request: web.Request) -> web.Response:
    """GET /app/phone — страница Android-приложения."""
    return await _serve_app_page("app_phone_premium.html")


async def handle_app_windows_page(request: web.Request) -> web.Response:
    """GET /app/windows — страница Windows-приложения."""
    return await _serve_app_page("app_windows_premium.html")


async def handle_app_tv_page(request: web.Request) -> web.Response:
    """GET /app/tv — страница Android TV-приложения."""
    return await _serve_app_page("app_tv_premium.html")


async def handle_app_android_redirect(request: web.Request) -> web.Response:
    raise web.HTTPFound("/app/phone")


async def handle_app_login_page(request: web.Request) -> web.Response:
    """GET /app/login — мост из кнопки бота в приложение: Telegram не открывает
    свои схемы ссылок напрямую. Код лежит после # и на сервер не приходит."""
    mode, _own = _app_page_mode()
    if mode != "templates":
        raise web.HTTPFound("/app")
    return web.FileResponse(os.path.join(_TEMPLATES_DIR, "app_login.html"))


# ============================================================
# CORS: разрешаем запросы с собственного домена WebApp
# ============================================================

def _build_cors_allowed() -> tuple:
    from database.requests import get_effective_webapp_url
    allowed = [get_effective_webapp_url().rstrip("/")]
    # Дополнительные разрешённые источники можно перечислить через
    # переменную окружения CORS_EXTRA_ORIGINS (через запятую), например
    # для отдельного статического сайта поддержки на другом домене.
    extra = os.environ.get("CORS_EXTRA_ORIGINS", "")
    if extra:
        allowed.extend(o.strip().rstrip("/") for o in extra.split(",") if o.strip())
    return tuple(allowed)



@web.middleware
async def csrf_middleware(request: web.Request, handler):
    """Защита cookie-сессии сайта от CSRF.

    Изменяющие запросы с cookie site_session принимаются только с того же
    источника, что и сайт (Origin/Referer). Mini App и нативное приложение
    авторизуются заголовками, cookie у них нет — их это не затрагивает.
    """
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.cookies.get("site_session"):
        from urllib.parse import urlsplit

        source = request.headers.get("Origin") or request.headers.get("Referer") or ""
        if not source:
            # Браузер присылает Origin для изменяющих запросов. Его отсутствие —
            # признак нативного клиента: приложения на Dart и Java работают по
            # cookie, но Origin не шлют. Браузерная CSRF без Origin невозможна,
            # поэтому пропускаем такие запросы только с заголовком клиента.
            native_client = (
                request.headers.get("X-Eclipse-App")
                or request.headers.get("X-Eclipse-Platform")
                or request.headers.get("X-HWID")
            )
            if not native_client:
                logger.warning("CSRF: %s %s с cookie-сессией без Origin/Referer", request.method, request.path)
                return web.json_response({"error": "csrf"}, status=403)
        else:
            parts = urlsplit(source)
            origin = f"{parts.scheme}://{parts.netloc}".rstrip("/")
            allowed = {a.rstrip("/") for a in _build_cors_allowed()}
            if origin not in allowed and parts.netloc != request.host:
                logger.warning("CSRF: отклонён %s %s, источник %s", request.method, request.path, source[:120])
                return web.json_response({"error": "csrf"}, status=403)
    return await handler(request)


@web.middleware
async def cors_middleware(request: web.Request, handler):
    origin = request.headers.get("Origin", "")
    allowed = origin if origin in _build_cors_allowed() else ""

    if request.method == "OPTIONS":
        resp = web.Response(status=204)
    else:
        resp = await handler(request)

    if allowed:
        resp.headers["Access-Control-Allow-Origin"] = allowed
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Init-Data"
        resp.headers["Vary"] = "Origin"
    return resp


# ============================================================
# App factory
# ============================================================

_LICENSE_GATE_ALWAYS_ALLOWED_PREFIXES = (
    "/happ-sub/",
    "/routing/",
    "/import",
    "/awg-open/",
    "/api/status",
    "/api/ping",
    "/health",
    "/api/devices",
    "/api/license/",
    "/api/creator/",
    "/static/",
    "/favicon.ico",
    "/api/qr.png",
    "/yandex_",
    "/google",
    # v1.165: Telegram Mini App и оплата из него — базовые функции, они работают
    # всегда (сайт и личный кабинет закрываются лицензией «site_webapp»)
    "/api/keys",
    "/api/key/",
    "/api/pay/",
    "/api/tariffs",
    "/api/language",
    "/api/rename",
    "/api/delete",
    "/api/referral",
    "/api/weblink",
    "/api/ai-consult",
    "/api/ai-feedback",
)


@web.middleware
async def bad_input_middleware(request: web.Request, handler):
    """v1.334: неверные данные в запросе к API (например, tariff_id="abc") — ответ 400,
    а не 500 «Internal Server Error» с трассировкой в журнале."""
    try:
        return await handler(request)
    except (ValueError, TypeError) as e:
        if not request.path.startswith("/api/"):
            raise
        logger.info("Некорректный запрос %s %s: %s", request.method, request.path, e)
        return web.json_response({"error": "bad_request", "message": "Некорректные данные запроса."}, status=400)


@web.middleware
async def license_gate_middleware(request: web.Request, handler):
    """Блокирует доступ к сайту/личному кабинету (шоп, оплата, аккаунт),
    если у whitelabel-партнёра нет активной лицензии полного тарифа —
    см. bot/services/license.py. Доставка подписки для уже оплативших
    клиентов (см. _LICENSE_GATE_ALWAYS_ALLOWED_PREFIXES) НИКОГДА не
    блокируется вне зависимости от статуса лицензии."""
    path = request.path
    if path == "/" or any(path.startswith(prefix) for prefix in _LICENSE_GATE_ALWAYS_ALLOWED_PREFIXES):
        return await handler(request)

    from bot.services.license import is_feature_available
    if not is_feature_available("site_webapp"):
        if path.startswith("/api/"):
            return web.json_response(
                {"error": "feature_unavailable", "message": "Сайт временно недоступен."},
                status=503,
            )
        return web.Response(
            text="<html><body style='font-family:sans-serif;text-align:center;padding:60px;'>"
                 "<h2>Сайт временно недоступен</h2></body></html>",
            content_type="text/html",
            status=503,
        )

    return await handler(request)


# Заголовки безопасности для всех ответов сайта (setdefault — свои заголовки обработчиков сохраняются):
# HSTS — только HTTPS (браузеры учитывают его лишь на HTTPS-ответах); nosniff — не угадывать тип файлов;
# Referrer-Policy — коды и токены из адресной строки не уходят на чужие сайты;
# frame-ancestors — сайт нельзя встроить в чужую страницу (кроме Telegram Web, где открывается Mini App);
# Permissions-Policy — камера, микрофон, местоположение, USB странице не нужны.
_SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Content-Security-Policy": "frame-ancestors 'self' https://telegram.org https://*.telegram.org",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), usb=()",
}


async def _security_headers(request: web.Request, response: web.StreamResponse):
    for name, value in _SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)


async def _static_js_css_revalidate(request: web.Request, response: web.StreamResponse):
    """JS/CSS сверяем по ETag, изображения кэшируем на сутки.

    Изображения версионируются query-параметрами (?v=...), поэтому суточный
    кэш безопасен и убирает повторную загрузку тяжёлых скриншотов. Content-Type
    задаём явно: в Python 3.12 на сервере mimetypes не знает .webp и aiohttp
    отдаёт application/octet-stream, что ломает корректную обработку картинок.
    """
    if not request.path.startswith("/static/"):
        return
    if request.path.endswith((".js", ".css")):
        response.headers.setdefault("Cache-Control", "no-cache")
        return
    ext = os.path.splitext(request.path)[1].lower()
    content_types = {
        ".webp": "image/webp",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".svg": "image/svg+xml",
        ".ico": "image/x-icon",
    }
    if ext in content_types:
        response.headers["Content-Type"] = content_types[ext]
        response.headers.setdefault("Cache-Control", "public, max-age=86400")



async def handle_health(request: web.Request) -> web.Response:
    """Публичный health-check для мониторинга: процесс и БД живы."""
    db_ok = True
    try:
        from database.connection import get_db
        with get_db() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception as e:  # noqa: BLE001
        db_ok = False
        logger.warning("health: БД недоступна: %s", e)
    payload = {
        "status": "ok" if db_ok else "degraded",
        "service": "eclipse-vpn",
        "db": "ok" if db_ok else "error",
    }
    return web.json_response(payload, status=200 if db_ok else 503)


def create_web_app() -> web.Application:
    """Создаёт aiohttp приложение с маршрутами WebApp."""
    app = web.Application(middlewares=[csrf_middleware, cors_middleware, license_gate_middleware, bad_input_middleware], client_max_size=12 * 1024 * 1024)
    app.on_response_prepare.append(_static_js_css_revalidate)
    app.on_response_prepare.append(_security_headers)
    app.on_cleanup.append(_close_upstream_session)
    app.router.add_get("/api/weblink", handle_weblink)
    app.router.add_static("/static/", path=_STATIC_DIR, name="static")
    app.router.add_get("/favicon.ico", handle_favicon)
    app.router.add_get(r"/{name:(?:yandex_[0-9a-f]{8,40}|google[0-9a-f]{8,40})\.html}", handle_site_verification)
    app.router.add_get("/robots.txt", handle_robots_txt)
    app.router.add_get("/sitemap.xml", handle_sitemap_xml)
    app.router.add_get("/api/qr.png", handle_qr_png)
    app.router.add_get("/", handle_index)
    app.router.add_get("/import", handle_import)
    app.router.add_get("/app", handle_app_page)
    app.router.add_get("/app/phone", handle_app_phone_page)
    app.router.add_get("/app/windows", handle_app_windows_page)
    app.router.add_get("/app/tv", handle_app_tv_page)
    app.router.add_get("/app/android", handle_app_android_redirect)
    app.router.add_get("/app/login", handle_app_login_page)
    app.router.add_get("/api/keys", handle_keys)
    app.router.add_get("/api/traffic-history", handle_traffic_history)
    app.router.add_get("/api/key/{key_id}/inbounds", handle_key_inbounds)
    app.router.add_post("/api/key/{key_id}/cdn/buy", handle_key_cdn_buy)
    app.router.add_get("/api/public/key/{key_id}/inbounds", handle_public_key_inbounds)
    app.router.add_get("/api/status", handle_status)
    app.router.add_get("/api/ping", handle_ping)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/api/devices", handle_devices)
    app.router.add_get("/api/language", handle_language)
    app.router.add_post("/api/ai-consult", handle_ai_consult)
    app.router.add_post("/api/ai-feedback", handle_ai_feedback)
    app.router.add_get("/api/public/site-ai/config", handle_site_ai_config)
    app.router.add_post("/api/public/site-ai/ask", handle_site_ai_ask)
    app.router.add_get("/api/tariffs", handle_tariffs_list)
    app.router.add_post("/api/pay/create", handle_pay_create)
    app.router.add_post("/api/pay/check", handle_pay_check)
    app.router.add_post("/api/balance/topup", handle_balance_topup)
    app.router.add_get("/api/history", handle_history)
    app.router.add_post("/api/yookassa/notify", handle_yookassa_notify)
    app.router.add_get("/shop", handle_shop_page)
    app.router.add_get("/welcome", handle_welcome_page)
    app.router.add_get("/themes", handle_themes_demo_page)
    app.router.add_get("/themes/welcome/{tpl_id}", handle_themes_welcome_preview)
    app.router.add_post("/api/admin/themes/apply", handle_themes_apply)
    app.router.add_get("/api/public/site-info", handle_public_site_info)
    app.router.add_get("/api/public/client-update", handle_client_update_info)
    app.router.add_get("/api/public/tv-update", handle_tv_update_info)
    app.router.add_get("/api/public/windows-update", handle_windows_update_info)
    app.router.add_get("/client-update/client.apk", handle_client_update_file)
    app.router.add_get("/client-update/tv.apk", handle_tv_update_file)
    app.router.add_post("/api/public/tv-pair/create", handle_tv_pair_create)
    app.router.add_post("/api/public/tv-pair/put", handle_tv_pair_put)
    app.router.add_get("/api/public/tv-pair/get", handle_tv_pair_get)
    app.router.add_get("/tv-pair", handle_tv_pair_page)
    app.router.add_get("/status", handle_status_page)
    app.router.add_get("/api/public/status", handle_public_status)
    app.router.add_get("/api/public/connection-status", handle_public_connection_status)
    app.router.add_get("/happ-sub/{sub_id}", handle_happ_subscription)
    app.router.add_get("/routing/profile.json", handle_routing_profile)
    app.router.add_get("/awg-open/{token}", handle_awg_open)
    app.router.add_get("/awg-open/{token}/file", handle_awg_file)
    app.router.add_get("/api/public/landing-tariffs", handle_landing_tariffs)
    app.router.add_get("/api/public/tariffs", handle_public_tariffs)
    app.router.add_get("/api/public/promo", handle_public_promo_info)
    app.router.add_post("/api/public/promo/apply", handle_public_promo_apply)
    app.router.add_post("/api/public/promo/clear", handle_public_promo_clear)
    app.router.add_post("/api/public/pay/create", handle_public_pay_create)
    app.router.add_post("/api/public/trial/create", handle_public_trial_create)
    app.router.add_post("/api/public/pay/check", handle_public_pay_check)
    app.router.add_post("/api/public/account/lookup", handle_public_account_lookup)
    app.router.add_post("/api/public/account/renew/create", handle_public_account_renew_create)
    app.router.add_post("/api/public/account/renew/check", handle_public_account_renew_check)
    app.router.add_get("/api/public/oauth/providers", handle_oauth_providers)
    app.router.add_get("/auth/{provider}/start", handle_oauth_start)
    app.router.add_get("/auth/{provider}/callback", handle_oauth_callback)
    app.router.add_get("/api/public/zvonok/postback", handle_zvonok_postback)
    app.router.add_post("/api/public/auth/phone/request", handle_public_auth_phone_request)
    app.router.add_post("/api/public/auth/phone/check", handle_public_auth_phone_check)
    app.router.add_post("/api/public/account/link-phone-check", handle_public_account_link_phone_check)
    app.router.add_post("/api/public/account/session-login", handle_public_account_session_login)
    app.router.add_post("/api/public/account/oauth-exchange", handle_public_account_oauth_exchange)
    app.router.add_post("/api/public/account/email/start", handle_public_account_email_start)
    app.router.add_post("/api/public/account/email/verify", handle_public_account_email_verify)
    app.router.add_post("/api/public/account/email/change/start", handle_public_account_email_change_start)
    app.router.add_post("/api/public/account/email/change/verify", handle_public_account_email_change_verify)
    app.router.add_post("/api/license/check", handle_license_check)
    app.router.add_post("/api/license/report", handle_license_report)
    app.router.add_post("/api/license/trial", handle_license_trial)
    app.router.add_post("/api/creator/send", handle_creator_send)
    app.router.add_post("/api/creator/poll", handle_creator_poll)
    app.router.add_post("/api/creator/status", handle_creator_status)
    app.router.add_post("/api/creator/order", handle_creator_order)
    app.router.add_post("/api/public/account/claim-purchase", handle_public_account_claim_purchase)
    app.router.add_post("/api/public/account/link-code", handle_public_account_link_code)
    app.router.add_get("/api/public/account/referral", handle_public_account_referral)
    app.router.add_get("/api/public/account/history", handle_public_account_history)
    app.router.add_post("/api/public/account/key/rename", handle_public_account_key_rename)
    app.router.add_post("/api/public/account/key/delete", handle_public_account_key_delete)
    app.router.add_get("/api/public/account/session", handle_public_account_session)
    app.router.add_post("/api/public/account/avatar/set", handle_public_account_avatar_set)
    app.router.add_post("/api/public/account/avatar/reset", handle_public_account_avatar_reset)
    app.router.add_get("/api/public/account/adblock", handle_public_account_adblock_get)
    app.router.add_post("/api/public/account/adblock", handle_public_account_adblock_post)
    app.router.add_post("/api/public/account/telegram-link", handle_public_account_telegram_link)
    app.router.add_post("/api/public/account/phone-switch", handle_public_account_phone_switch)
    app.router.add_post("/api/public/account/phone-merge", handle_public_account_phone_merge)
    app.router.add_post("/api/public/account/unlink-phone", handle_public_account_unlink_phone)
    app.router.add_post("/api/public/account/unlink-email", handle_public_account_unlink_email)
    app.router.add_post("/api/public/account/logout", handle_public_account_logout)
    app.router.add_post("/api/public/account/key/renew/create", handle_public_account_key_renew_create)
    app.router.add_post("/api/public/account/key/renew/check", handle_public_account_key_renew_check)
    app.router.add_post("/api/public/account/key/renew/balance", handle_public_account_key_renew_balance)
    app.router.add_post("/api/public/account/key/devices", handle_public_account_key_devices)
    app.router.add_post("/api/public/account/key/device_disconnect", handle_public_account_key_device_disconnect)
    app.router.add_post("/api/public/account/key/cdn/buy", handle_public_account_key_cdn_buy)
    app.router.add_post("/api/public/account/buy/balance", handle_public_account_buy_balance)
    app.router.add_post("/api/rename", handle_rename)
    app.router.add_post("/api/delete", handle_delete)
    app.router.add_get("/api/referral", handle_referral)
    return app


async def run_webapp(host: str = "127.0.0.1", port: int = 3000) -> None:
    """Запускает aiohttp WebApp."""
    app = create_web_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host=host, port=port)
    await site.start()
    logger.info(f"🌐 WebApp started on http://{host}:{port}")
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
