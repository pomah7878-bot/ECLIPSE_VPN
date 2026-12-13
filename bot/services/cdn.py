"""CDN-пакеты (v1.256: остаток суммируется, докупка в тарифах): платный доступ к CDN-инбаунду (обход белых списков).

Как это устроено:
  * CDN-инбаунд скрыт от обычной синхронизации (bot/utils/inbounds.py), основной
    клиент подписки в него не попадает.
  * Пакет = отдельный клиент панели ``cdn_<email ключа>`` с тем же subId. Он попадает
    в подписку ключа, а лимит ГБ и срок действия панель считает и применяет сама.
  * Пакет хранится в таблице cdn_packs (database/db_cdn.py), по одному на ключ.
  * Покупка — с баланса бота; админ может выдать пакет бесплатно и менять объём.
"""
from __future__ import annotations

import asyncio
import logging
import math
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from bot.utils.inbounds import get_cdn_inbound_ids, is_cdn_inbound, reset_cdn_inbound_ids_cache
from database import db_cdn

logger = logging.getLogger(__name__)

GB = 1024 ** 3
DEFAULT_PACK_GB = 10
DEFAULT_PACK_DAYS = 30
NOTIFY_PCT = 80

_key_locks: Dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


# ---------------------------------------------------------------- settings --

def _int_setting(key: str, default: int) -> int:
    try:
        from database.db_settings import get_setting
        value = int(str(get_setting(key, str(default)) or default).strip())
        return value if value >= 0 else default
    except Exception:
        return default


def get_cdn_price_cents() -> int:
    """Цена пакета в копейках (0 = покупка выключена)."""
    return _int_setting("cdn_price_cents", 0)


def get_cdn_pack_gb() -> int:
    value = _int_setting("cdn_pack_gb", DEFAULT_PACK_GB)
    return value if value > 0 else DEFAULT_PACK_GB


def get_cdn_pack_days() -> int:
    value = _int_setting("cdn_pack_days", DEFAULT_PACK_DAYS)
    return value if value > 0 else DEFAULT_PACK_DAYS


def set_cdn_setting(key: str, value: str) -> None:
    from database.db_settings import set_setting
    set_setting(key, value)
    if key == "cdn_inbound_ids":
        reset_cdn_inbound_ids_cache()
    if key in ("cdn_price_cents", "cdn_pack_gb", "cdn_pack_days"):
        try:
            ensure_cdn_tariff()
        except Exception as e:  # noqa: BLE001
            logger.warning("CDN: не удалось обновить служебный тариф: %s", e)


# ------------------------------------------------- служебный тариф для оплаты --
# Пакет CDN оплачивается теми же способами, что и подписка (ЮKassa, карты, Stars,
# WATA, Platega, Cardlink), поэтому у него есть скрытый тариф (is_active=0):
# заказ на этот тариф с ключом выдаёт пакет, а не продлевает подписку.

CDN_TARIFF_NAME = "CDN-пакет"


def get_cdn_tariff_id() -> int:
    return _int_setting("cdn_tariff_id", 0)


def is_cdn_tariff(tariff_id: Any) -> bool:
    try:
        tid = int(tariff_id or 0)
    except (TypeError, ValueError):
        return False
    return tid > 0 and tid == get_cdn_tariff_id()


def ensure_cdn_tariff() -> int:
    """Создаёт/обновляет скрытый тариф под текущую цену пакета. 0 — покупка выключена."""
    from database import db_tariffs
    from database.db_settings import set_setting
    price = get_cdn_price_cents()
    if price <= 0:
        return 0
    rub = max(1, int(round(price / 100)))
    gb, days = get_cdn_pack_gb(), get_cdn_pack_days()
    try:
        from bot.services.stars_pricing import rate_rub
        rate = rate_rub()
    except Exception:  # noqa: BLE001
        rate = None
    usd_cents = int(round(rub / rate * 100)) if rate else 0
    fields = {
        "name": CDN_TARIFF_NAME, "duration_days": days, "price_rub": rub,
        "traffic_limit_gb": gb, "is_active": 0,
    }
    tid = get_cdn_tariff_id()
    current = db_tariffs.get_tariff_by_id(tid, raw=True) if tid else None
    if current:
        changed = {k: v for k, v in fields.items() if current.get(k) != v}
        if usd_cents and current.get("price_cents") != usd_cents:
            changed["price_cents"] = usd_cents
        if changed:
            db_tariffs.update_tariff(tid, **changed)
        return tid
    tid = db_tariffs.add_tariff(
        CDN_TARIFF_NAME, days, usd_cents, 0, price_rub=rub, display_order=998,
        traffic_limit_gb=gb,
    )
    db_tariffs.update_tariff(tid, is_active=0)
    set_setting("cdn_tariff_id", str(tid))
    return tid


# ----------------------------------------------- CDN, входящий в тарифы группы --
# Режим «в тарифах»: CDN входит во все платные тарифы выбранных групп. Объём один на всех
# (cdn_pack_gb), срок пакета равен сроку тарифа, цена CDN прибавляется к цене тарифа.

MODE_OFF, MODE_ADDON, MODE_TARIFFS, MODE_BOTH = "off", "addon", "tariffs", "both"


def _legacy_mode() -> str:
    """Старый одиночный режим (до v1.258): off / addon / tariffs."""
    try:
        from database.db_settings import get_setting
        mode = str(get_setting("cdn_mode", "") or "").strip()
        if mode in (MODE_OFF, MODE_ADDON, MODE_TARIFFS):
            return mode
        return MODE_OFF if str(get_setting("cdn_enabled", "1") or "1").strip() == "0" else MODE_ADDON
    except Exception:  # noqa: BLE001
        return MODE_ADDON


def _flag(key: str, legacy_on: str) -> bool:
    try:
        from database.db_settings import get_setting
        raw = str(get_setting(key, "") or "").strip()
        if raw in ("0", "1"):
            return raw == "1"
    except Exception:  # noqa: BLE001
        pass
    return _legacy_mode() in (legacy_on,)


def is_tariffs_on() -> bool:
    """CDN входит в платные тарифы выбранных групп (выключатель независим от доп. функции)."""
    return _flag("cdn_tariffs_on", MODE_TARIFFS)


def is_addon_on() -> bool:
    """Платный пакет докупается отдельной кнопкой (независим от «CDN в тарифах»)."""
    return _flag("cdn_addon_on", MODE_ADDON)


def set_cdn_flags(*, tariffs: Optional[bool] = None, addon: Optional[bool] = None) -> None:
    """Сохраняет оба выключателя явно (непереданный остаётся как был)."""
    t = is_tariffs_on() if tariffs is None else bool(tariffs)
    a = is_addon_on() if addon is None else bool(addon)
    from database.db_settings import set_setting
    set_setting("cdn_tariffs_on", "1" if t else "0")
    set_setting("cdn_addon_on", "1" if a else "0")
    set_setting("cdn_enabled", "1" if (t or a) else "0")  # для совместимости со старым кодом


def get_cdn_mode() -> str:
    """Сводка для отображения: off / addon / tariffs / both."""
    t, a = is_tariffs_on(), is_addon_on()
    if t and a:
        return MODE_BOTH
    return MODE_TARIFFS if t else MODE_ADDON if a else MODE_OFF


def get_cdn_group_ids() -> List[int]:
    try:
        from database.db_settings import get_setting
        raw = str(get_setting("cdn_group_ids", "") or "")
        return sorted({int(x) for x in raw.replace(";", ",").split(",") if x.strip().isdigit()})
    except Exception:  # noqa: BLE001
        return []


def toggle_cdn_group(group_id: int) -> bool:
    """Включает/выключает CDN для группы тарифов. Возвращает новое состояние."""
    from database.db_settings import set_setting
    ids = set(get_cdn_group_ids())
    if group_id in ids:
        ids.discard(group_id)
        on = False
    else:
        ids.add(group_id)
        on = True
    set_setting("cdn_group_ids", ",".join(str(i) for i in sorted(ids)))
    return on


def get_tariff_cdn_gb(tariff_id: Any) -> int:
    """Объём CDN, входящий в тариф (настройка, без учёта главного выключателя)."""
    if not is_tariffs_on():
        return 0
    try:
        tid = int(tariff_id or 0)
    except (TypeError, ValueError):
        return 0
    if tid <= 0 or is_cdn_tariff(tid):
        return 0
    try:
        from database.db_groups import get_tariff_group_id
        if int(get_tariff_group_id(tid)) not in get_cdn_group_ids():
            return 0
    except Exception:  # noqa: BLE001
        return 0
    return get_cdn_pack_gb()


def effective_tariff_cdn_gb(tariff_id: Any) -> int:
    """CDN в тарифе с учётом готовности CDN: 0, если выключен или не настроен инбаунд."""
    return get_tariff_cdn_gb(tariff_id) if is_cdn_active() else 0


def tariff_cdn_surcharge_rub(tariff_id: Any) -> int:
    """Доплата за CDN в цене тарифа, ₽ (0, если CDN в тариф не входит)."""
    if effective_tariff_cdn_gb(tariff_id) <= 0:
        return 0
    cents = get_cdn_price_cents()
    return max(1, int(round(cents / 100))) if cents > 0 else 0


def apply_cdn_surcharge(tariff: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Прибавляет цену CDN к цене тарифа (₽, USDT и Stars), если CDN входит в тариф.
    Бесплатные тарифы не трогает. Повторно не применяется."""
    if not tariff or "cdn_surcharge_rub" in tariff:
        return tariff
    try:
        add = tariff_cdn_surcharge_rub(tariff.get("id"))
        paid = (tariff.get("price_rub") or 0) > 1 or (tariff.get("price_cents") or 0) > 0 \
            or (tariff.get("price_stars") or 0) > 0
        if add <= 0 or not paid:
            return tariff
        tariff["cdn_surcharge_rub"] = add
        if (tariff.get("price_rub") or 0) > 1:
            tariff["price_rub"] = int(tariff["price_rub"]) + add
        from bot.services.stars_pricing import rate_rub, calc_stars
        rate = rate_rub()
        if rate:
            tariff["price_cents"] = int(tariff.get("price_cents") or 0) + int(round(add / rate * 100))
        if int(tariff.get("price_stars") or 0) > 0:
            extra = calc_stars({"price_rub": add, "price_cents": 0}) or 0
            tariff["price_stars"] = int(tariff["price_stars"]) + extra
    except Exception as e:  # noqa: BLE001
        logger.warning("CDN: не удалось добавить цену CDN к тарифу: %s", e)
    return tariff


def cdn_badge(tariff: Optional[Dict[str, Any]]) -> str:
    """Пометка для кнопок и карточек тарифа: «+CDN 10 ГБ» (пусто, если CDN в тариф не входит
    или CDN выключен)."""
    gb = effective_tariff_cdn_gb((tariff or {}).get("id"))
    return f"+CDN (обход БС) {gb} ГБ" if gb > 0 else ""


# ------------------------------------------- повтор невыданных пакетов из тарифа --
# Если панель не приняла CDN-клиента при покупке/продлении тарифа, клиент уже заплатил за CDN.
# Запоминаем ключ, предупреждаем клиента и админа один раз и повторяем попытку раз в час.

_PENDING_KEY = "cdn_pending_grants"
PENDING_MAX_TRIES = 24


def _pending_load() -> Dict[str, Dict[str, Any]]:
    try:
        import json
        from database.db_settings import get_setting
        data = json.loads(get_setting(_PENDING_KEY, "{}") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _pending_save(data: Dict[str, Dict[str, Any]]) -> None:
    import json
    from database.db_settings import set_setting
    set_setting(_PENDING_KEY, json.dumps(data, ensure_ascii=False))


def _pending_add(key_id: int, error: str) -> bool:
    """Запоминает невыданный пакет. True — ключ добавлен впервые (значит, надо оповестить)."""
    data = _pending_load()
    k = str(int(key_id))
    is_new = k not in data
    entry = data.get(k) or {"tries": 0, "since": datetime.utcnow().isoformat(timespec="seconds")}
    entry["error"] = str(error)[:200]
    data[k] = entry
    _pending_save(data)
    return is_new


def _pending_remove(key_id: int) -> None:
    data = _pending_load()
    if data.pop(str(int(key_id)), None) is not None:
        _pending_save(data)


async def _notify_admins(bot, text: str) -> None:
    try:
        from config import ADMIN_IDS
        from bot.utils.notify_kb import with_home
        for admin_id in list(ADMIN_IDS)[:5]:
            try:
                await bot.send_message(admin_id, text, parse_mode="HTML", reply_markup=with_home())
            except Exception as e:  # noqa: BLE001
                logger.debug("CDN: уведомление админу %s не доставлено: %s", admin_id, e)
    except Exception as e:  # noqa: BLE001
        logger.debug("CDN: не удалось уведомить админов: %s", e)


async def _on_grant_failed(key: Dict[str, Any], error: str) -> None:
    """Пакет из тарифа не выдан: оповещаем клиента и админа (один раз) и ставим повтор."""
    key_id = int(key["id"])
    first = _pending_add(key_id, error)
    if not first:
        return
    try:
        from bot.utils.runtime_state import get_bot_instance
        bot = get_bot_instance()
        if not bot:
            return
        await _notify(
            bot, key,
            "⚠️ <b>CDN из вашего тарифа пока не подключился.</b>\n\n"
            "Оплата получена, мы повторяем подключение автоматически и сообщим, когда оно заработает. "
            "Обычные подключения работают как раньше. Если CDN не появится в течение суток, напишите в поддержку.",
        )
        who = f"@{key.get('username')}" if key.get("username") else f"tg {key.get('telegram_id') or '—'}"
        await _notify_admins(
            bot,
            "❌ <b>Не выдан CDN из тарифа</b>\n\n"
            f"Ключ: #{key_id}, владелец: {who}\n"
            f"Ошибка: {str(error)[:200]}\n"
            "Повторяю подключение раз в час. Проверьте CDN-инбаунд на серверах: /cdn → «Проверить инбаунд».",
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("CDN: оповещение о сбое выдачи не отправлено: %s", e)


async def grant_tariff_pack(key_id: int) -> None:
    """Подключает пакет CDN, входящий в тариф ключа. Никогда не бросает исключений:
    сбой CDN не должен ломать покупку или продление подписки. При сбое клиент и админ
    оповещаются, выдача повторяется раз в час (retry_pending_grants)."""
    key = None
    try:
        from database.db_tariffs import get_tariff_by_id
        from database.requests import get_vpn_key_by_id
        key = get_vpn_key_by_id(int(key_id))
        if not key:
            _pending_remove(key_id)
            return
        if not key.get("tariff_id") or is_cdn_tariff(key.get("tariff_id")):
            return
        _end = _key_end(key)
        if _end and _end <= datetime.utcnow():
            _pending_remove(key_id)
            return  # подписка уже истекла: выдавать нечего
        gb = effective_tariff_cdn_gb(key["tariff_id"])
        if gb <= 0:
            _pending_remove(key_id)
            return
        tariff = get_tariff_by_id(int(key["tariff_id"]), raw=True) or {}
        if (tariff.get("price_rub") or 0) <= 1 and (tariff.get("price_cents") or 0) <= 0 \
                and (tariff.get("price_stars") or 0) <= 0:
            return  # бесплатный и пробный тарифы CDN не получают
        days = int(tariff.get("duration_days") or 0) or get_cdn_pack_days()
        pack = db_cdn.get_pack(int(key_id))
        end = _key_end(key)
        want_until = end or (datetime.utcnow() + timedelta(days=days))
        if pack and pack["status"] == db_cdn.STATUS_ACTIVE and int(pack["limit_bytes"] or 0) >= gb * GB:
            try:
                until = datetime.fromisoformat(str(pack["expires_at"]))
            except ValueError:
                until = None
            if until and until >= want_until - timedelta(hours=1):
                _pending_remove(key_id)
                return  # пакет уже действует до конца подписки
        result = await activate_pack(int(key_id), gb=gb, days=days, is_free=False, to_key_end=bool(end), carry=True)
        if not result.get("ok"):
            logger.warning("CDN: пакет из тарифа не выдан, ключ %s: %s", key_id, result.get("error"))
            await _on_grant_failed(key, str(result.get("error") or "неизвестная ошибка"))
        else:
            _pending_remove(key_id)
            try:
                from bot.utils.runtime_state import get_bot_instance
                bot = get_bot_instance()
                if bot:
                    await _notify(bot, key, paid_message(result["gb"], result["days"], result, tariff=True))
            except Exception as e:  # noqa: BLE001
                logger.debug("CDN: уведомление о пакете из тарифа не отправлено: %s", e)
    except Exception as e:  # noqa: BLE001
        logger.warning("CDN: пакет из тарифа не выдан, ключ %s: %s", key_id, e)
        if key:
            try:
                await _on_grant_failed(key, str(e))
            except Exception:  # noqa: BLE001
                pass


async def retry_pending_grants(bot) -> Dict[str, int]:
    """Раз в час повторяет невыданные пакеты из тарифов. После PENDING_MAX_TRIES попыток сдаётся
    и сообщает админу."""
    stats = {"retried": 0, "done": 0, "gave_up": 0}
    data = _pending_load()
    for k in list(data.keys()):
        key_id = int(k)
        entry = data.get(k) or {}
        tries = int(entry.get("tries") or 0) + 1
        stats["retried"] += 1
        data = _pending_load()
        if k in data:
            data[k]["tries"] = tries
            _pending_save(data)
        await grant_tariff_pack(key_id)
        data = _pending_load()
        if k not in data:
            stats["done"] += 1
            continue
        if tries >= PENDING_MAX_TRIES:
            data.pop(k, None)
            _pending_save(data)
            stats["gave_up"] += 1
            await _notify_admins(
                bot,
                f"🛑 <b>CDN из тарифа не выдан после {tries} попыток</b>\n\n"
                f"Ключ: #{key_id}. Автоповтор остановлен. Выдайте пакет вручную: "
                "Пользователи → ключ → «🌐 CDN-пакет».",
            )
    return stats


async def fulfil_paid_order(key_id: int, order_id: str) -> Dict[str, Any]:
    """Выдача пакета по оплаченному заказу (вызывается один раз на заказ)."""
    result = await activate_pack(key_id, gb=get_cdn_pack_gb(), days=get_cdn_pack_days(), is_free=False, carry=True)
    if not result.get("ok"):
        raise RuntimeError(f"Пакет CDN не выдан для заказа {order_id}: {result.get('error')}")
    return result


def _fmt_until(value: Any) -> str:
    try:
        return value.strftime("%d.%m.%Y")
    except Exception:  # noqa: BLE001
        return ""


def paid_message(gb: int, days: int, result: Optional[Dict[str, Any]] = None, *, tariff: bool = False,
                head: Optional[str] = None) -> str:
    """Сообщение клиенту после подключения пакета: что произошло и что делать дальше.
    result — ответ activate_pack: если к пакету прибавился остаток, пишем «пополнен»;
    tariff=True — пакет выдан в составе тарифа (покупка или продление)."""
    result = result or {}
    until = _fmt_until(result.get("expires_at"))
    until_txt = f" до {until}" if until else f" на {days} дн."
    carried = int(result.get("carried_bytes") or 0)
    if head:
        pass
    elif tariff:
        head = f"✅ В ваш тариф входит CDN — обход белых списков: {gb} ГБ{until_txt}."
    elif carried > 0:
        added = max(1, int(round(gb - carried / GB)))
        head = f"✅ Пакет CDN пополнен: +{added} ГБ. Теперь доступно {gb} ГБ{until_txt}."
    else:
        head = f"✅ Услуга «CDN — обход белых списков» активирована: {gb} ГБ{until_txt}."
    return (
        f"{head}\n\n"
        "🔄 Что сделать сейчас:\n"
        "1. Откройте приложение Happ.\n"
        "2. Обновите подписку: нажмите кнопку 🔄 рядом с её названием.\n"
        "3. В списке появится подключение CDN. Включайте его, когда мобильный интернет "
        "работает только на «белых» адресах.\n\n"
        "Обычные подключения работают как раньше."
    )


def _refill_hint() -> str:
    """Подсказка, как получить новый пакет, с учётом включённых способов."""
    if get_sale_price_cents() > 0:
        return " Докупить пакет можно на экране CDN."
    if is_cdn_active() and is_tariffs_on():
        return " Новый пакет выдаётся при продлении тарифа с CDN."
    return ""


def paid_message_short() -> str:
    """Короткий вариант для всплывающих уведомлений сайта и WebApp."""
    return ("✅ Услуга «CDN — обход белых списков» активирована. Откройте Happ и обновите "
            "подписку кнопкой 🔄: появится подключение CDN.")


def is_cdn_enabled() -> bool:
    """Главный выключатель CDN (⚙️ /cdn). Выключен — тарифы без CDN, продаж нет;
    настройки тарифов сохраняются, действующие пакеты работают до конца срока."""
    return is_tariffs_on() or is_addon_on()


def is_cdn_active() -> bool:
    """CDN включён и настроен (есть CDN-инбаунд): только тогда он продаётся и выдаётся."""
    return is_cdn_enabled() and bool(get_cdn_inbound_ids())


# ------------------------------------------------------------------ промо --
# Пробный CDN: админ включает кнопку «Попробовать бесплатно», клиент получает небольшой
# пакет один раз (на пользователя), дальше — обычная покупка.

DEFAULT_PROMO_GB = 2
DEFAULT_PROMO_DAYS = 7


def is_promo_on() -> bool:
    from database.db_settings import get_setting
    return str(get_setting("cdn_promo_on", "0") or "0").strip() == "1"


def set_promo_on(on: bool) -> None:
    from database.db_settings import set_setting
    set_setting("cdn_promo_on", "1" if on else "0")


def get_promo_gb() -> int:
    value = _int_setting("cdn_promo_gb", DEFAULT_PROMO_GB)
    return value if value > 0 else DEFAULT_PROMO_GB


def get_promo_days() -> int:
    value = _int_setting("cdn_promo_days", DEFAULT_PROMO_DAYS)
    return value if value > 0 else DEFAULT_PROMO_DAYS


def is_promo_active() -> bool:
    """Проба выдаётся только в режиме «Платный пакет» при настроенном CDN: после пробы клиент может купить."""
    return is_promo_on() and is_addon_on() and is_cdn_active()


PROMO_BATCH = 50
PROMO_RETRY_SEC = 6 * 3600
_promo_skip: Dict[int, float] = {}
_promo_running = False


def _promo_candidate_rows(limit: Optional[int] = None) -> List[tuple]:
    """(ключ, пользователь): по одному рабочему ключу на клиента, у которого ещё не было пробы и пакета."""
    from database.connection import get_db
    sql = (
        "SELECT MIN(k.id) AS key_id, k.user_id FROM vpn_keys k "
        "WHERE k.sub_id IS NOT NULL AND k.sub_id != '' AND k.panel_email IS NOT NULL AND k.panel_email != '' "
        "AND k.server_id IS NOT NULL AND k.expires_at > datetime('now') "
        "AND k.user_id NOT IN (SELECT user_id FROM cdn_promo_claims) "
        "AND k.user_id NOT IN (SELECT user_id FROM cdn_packs WHERE user_id IS NOT NULL) "
        "AND k.id NOT IN (SELECT vpn_key_id FROM cdn_packs) "
        "GROUP BY k.user_id ORDER BY k.user_id"
    )
    if limit:
        sql += f" LIMIT {int(limit)}"
    with get_db() as conn:
        db_cdn.ensure_promo_table(conn)
        return [(int(r[0]), int(r[1])) for r in conn.execute(sql).fetchall()]


def promo_pending_count() -> int:
    """Сколько клиентов получили бы пробу сейчас (верхняя оценка до проверки ключей на панели)."""
    try:
        return len(_promo_candidate_rows())
    except Exception as e:  # noqa: BLE001
        logger.debug("CDN: подсчёт кандидатов пробы: %s", e)
        return 0


async def claim_promo(key_id: int, user_id: int) -> Dict[str, Any]:
    """Выдаёт пробный пакет. Проба занимается атомарно до выдачи и освобождается, если выдача не удалась."""
    from database.db_keys import get_vpn_key_by_id
    if not is_promo_active():
        return {"ok": False, "error": "Пробный CDN сейчас недоступен"}
    gb, days = get_promo_gb(), get_promo_days()
    async with _buy_locks[key_id]:
        key = get_vpn_key_by_id(key_id)
        if not key or int(key.get("user_id") or 0) != int(user_id):
            return {"ok": False, "error": "Ключ не найден"}
        problem = validate_key_for_purchase(key)
        if problem:
            return {"ok": False, "error": problem}
        if db_cdn.get_pack(key_id):
            return {"ok": False, "error": "На этом ключе уже есть пакет CDN"}
        if not db_cdn.promo_try_claim(int(user_id), key_id, gb, days):
            return {"ok": False, "error": "Пробный CDN вы уже получали"}
        try:
            result = await activate_pack(key_id, gb=gb, days=days, is_free=True)
        except Exception as e:  # noqa: BLE001
            logger.error("CDN: выдача пробы упала, key=%s: %s", key_id, e)
            result = {"ok": False, "error": "Сервер сейчас недоступен. Попробуйте позже"}
        if not result.get("ok"):
            db_cdn.promo_release(int(user_id))
            return {"ok": False, "error": result.get("error") or "Не удалось выдать пакет"}
        return result


async def run_promo_sweep(bot, limit: Optional[int] = PROMO_BATCH) -> int:
    """Раздаёт пробу подходящим клиентам и присылает каждому уведомление. limit=None — раздать всем.
    Один проход за раз; если админ выключил пробу или платный пакет, выдача прекращается."""
    global _promo_running
    if _promo_running or not is_promo_active():
        return 0
    _promo_running = True
    granted = 0
    try:
        import time
        from database.db_keys import get_vpn_key_by_id
        from bot.services.panel_sync_coordinator import panel_sync_coordinator
        for key_id, user_id in _promo_candidate_rows():
            if not is_promo_active():
                break
            if _promo_skip.get(key_id, 0) > time.time():
                continue
            try:
                async with panel_sync_coordinator.regular():
                    result = await claim_promo(key_id, user_id)
            except Exception as e:  # noqa: BLE001
                logger.error("CDN: проба для ключа %s: %s", key_id, e)
                result = {"ok": False}
            if result.get("ok"):
                granted += 1
                key = get_vpn_key_by_id(key_id) or {}
                head = f"🎁 Вам подарен пробный CDN: {result['gb']} ГБ на {result['days']} дн."
                await _notify(bot, key, paid_message(result["gb"], result["days"], result, head=head))
            else:
                _promo_skip[key_id] = time.time() + PROMO_RETRY_SEC
            if limit and granted >= limit:
                break
            await asyncio.sleep(0.5)
    except Exception as e:  # noqa: BLE001
        logger.error("CDN: раздача пробы: %s", e)
    finally:
        _promo_running = False
    if granted:
        logger.info("🎁 CDN: пробный пакет выдан клиентам: %s", granted)
    return granted


def get_sale_price_cents() -> int:
    """Цена платного пакета для клиента: 0 (покупка недоступна), если доп. функция выключена
    или CDN не настроен. «CDN в тарифах» на продажу пакета не влияет."""
    return get_cdn_price_cents() if is_cdn_active() and is_addon_on() else 0


def format_price(cents: int) -> str:
    rub = cents / 100
    text = f"{rub:.2f}".rstrip("0").rstrip(".")
    return f"{text.replace('.', ',')} ₽"


def cdn_email(panel_email: str) -> str:
    return f"cdn_{panel_email}"


def cdn_sub_id(sub_id: str) -> str:
    """Отдельный subId CDN-клиента: панель 3x-ui не даёт двум клиентам один subId."""
    return f"{sub_id}cdn"


def _split_links(raw: bytes):
    """(список ссылок, был ли base64) или (None, False), если формат не распознан."""
    import base64
    text = (raw or b"").decode("utf-8", "ignore").strip()
    if not text or text[0] in "{[":
        return None, False
    if "://" in text:
        return [line.strip() for line in text.splitlines() if line.strip()], False
    try:
        decoded = base64.b64decode(text + "=" * (-len(text) % 4), validate=True).decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return None, False
    if "://" not in decoded:
        return None, False
    return [line.strip() for line in decoded.splitlines() if line.strip()], True


def merge_subscription_bodies(main: bytes, extra: bytes) -> bytes:
    """Добавляет ссылки из extra к подписке main в том же формате (base64 или текст)."""
    import base64
    main_links, main_b64 = _split_links(main)
    extra_links, _ = _split_links(extra)
    if not main_links or not extra_links:
        return main
    merged = main_links + [link for link in extra_links if link not in main_links]
    text = "\n".join(merged)
    if main_b64:
        return base64.b64encode(text.encode("utf-8"))
    return text.encode("utf-8")


async def get_connection_links(client, key_id: int, sub_id: str) -> str:
    """Ссылки подключений ключа для списка «Все подключения»: основные + CDN, если пакет активен."""
    try:  # узел заблокирован: ссылки берём с резервного сервера
        from bot.services import failover
        from database.requests import get_vpn_key_by_id
        if failover.active_backup_for(getattr(client, "server_id", None)):
            src = await failover.source_key(get_vpn_key_by_id(int(key_id)) or {})
            if src.get("server_id") and src["server_id"] != getattr(client, "server_id", None):
                from bot.services.vpn_api import get_client
                client = await get_client(src["server_id"])
    except Exception as e:  # noqa: BLE001
        logger.debug("failover: ссылки подключений с основного сервера: %s", e)
    raw = await client.get_subscription_link(sub_id) or ""
    try:
        pack = db_cdn.get_pack(int(key_id))
        if pack and pack["status"] == db_cdn.STATUS_ACTIVE:
            extra = await client.get_subscription_link(cdn_sub_id(sub_id))
            if extra:
                raw = f"{raw}\n{extra}".strip()
    except Exception as e:  # noqa: BLE001
        logger.debug("CDN: ссылки CDN-клиента не добавлены в список подключений: %s", e)
    try:
        from bot.services.tuic_fallback import add_missing_tuic_text
        raw = await add_missing_tuic_text(raw, client, sub_id)
    except Exception as e:  # noqa: BLE001
        logger.debug("TUIC: не добавлены в список подключений: %s", e)
    return raw


async def merge_cdn_into_subscription(body: bytes, key: Dict[str, Any], forward_headers: Dict[str, str], session_factory) -> bytes:
    """Если у ключа активен CDN-пакет, добавляет CDN-ссылки в подписку клиента.

    CDN-клиент панели имеет собственный subId, поэтому его ссылки берём отдельным
    запросом. Сначала через API панели (/panel/api/clients/subLinks) — он быстрый
    и работает, даже если публичный subscription-порт закрыт файрволом для сервера
    бота. Только если API не вернул ссылки, пробуем публичный URL с коротким
    таймаутом: старый код качал только URL и на закрытом порту тратил 8 секунд
    внутри подписки, из-за чего Happ обрывал запрос (499) и «не обновлялся».
    """
    if not key or not key.get("id") or not key.get("sub_id") or not key.get("server_id"):
        return body
    pack = db_cdn.get_pack(int(key["id"]))
    if not pack or pack["status"] != db_cdn.STATUS_ACTIVE:
        return body
    from bot.services.vpn_api import get_client
    client = await get_client(int(key["server_id"]))
    extra = b""
    try:
        links = await client.get_subscription_link(cdn_sub_id(key["sub_id"]))
        if links:
            extra = str(links).encode("utf-8")
    except Exception as e:  # noqa: BLE001
        logger.debug("CDN: API subLinks не сработал для ключа %s: %s", key.get("id"), e)
    if not extra:
        import aiohttp
        url = await client.build_subscription_url(cdn_sub_id(key["sub_id"]))
        if not url:
            return body
        async with session_factory() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=3), headers=forward_headers) as resp:
                if resp.status != 200:
                    logger.info("CDN: подписка CDN-клиента вернула %s для ключа %s", resp.status, key.get("id"))
                    return body
                extra = await resp.read()
    if not extra:
        return body
    return merge_subscription_bodies(body, extra)


def is_cdn_offered_for_key(key_id: int) -> bool:
    """Показывать ли клиенту кнопку CDN: CDN настроен и цена задана, либо пакет уже есть."""
    pack = db_cdn.get_pack(key_id)
    if pack and pack["status"] in (
        db_cdn.STATUS_ACTIVE, db_cdn.STATUS_EXHAUSTED, db_cdn.STATUS_SUSPENDED, db_cdn.STATUS_EXPIRED,
    ):
        return True
    return get_sale_price_cents() > 0


# ------------------------------------------------------------- panel level --

async def _server_context(server_id: int):
    from bot.services.vpn_api import get_client, get_client_subscription_inbounds
    client = await get_client(server_id)
    inbounds = await get_client_subscription_inbounds(client, include_ignored=True)
    return client, inbounds, [i for i in inbounds if is_cdn_inbound(i)]


async def _remove_panel_clients(client, inbounds: List[Dict[str, Any]], email: str) -> int:
    from bot.services.vpn_api import _delete_client_from_snapshot, _parse_clients_by_email
    removed = 0
    for inbound_id, cl in sorted(_parse_clients_by_email(inbounds, email).items()):
        uid = cl.get("id") or cl.get("password")
        if not uid:
            continue
        try:
            await _delete_client_from_snapshot(
                client, None, inbound_id=inbound_id, client_uuid=uid, email=email,
            )
            removed += 1
        except Exception as e:  # noqa: BLE001
            logger.warning("CDN: не удалось удалить клиента %s из inbound %s: %s", email, inbound_id, e)
    return removed


def _limit_ip_for_key(key: Dict[str, Any]) -> int:
    try:
        if key.get("tariff_id"):
            from database.db_tariffs import get_tariff_by_id
            tariff = get_tariff_by_id(key["tariff_id"])
            if tariff and tariff.get("max_ips") is not None:
                return int(tariff["max_ips"])
    except Exception as e:  # noqa: BLE001
        logger.debug("CDN: limitIp тарифа недоступен: %s", e)
    return 1


def _validate_key(key: Optional[Dict[str, Any]]) -> Optional[str]:
    if not key:
        return "Ключ не найден"
    if not key.get("sub_id"):
        return "У ключа нет подписки: CDN доступен только для подписок"
    if not key.get("server_id") or not key.get("server_active") or not key.get("panel_email"):
        return "Ключ не настроен на сервере"
    return None


async def _provision(key: Dict[str, Any], *, total_gb: int, expire_days: int) -> Dict[str, Any]:
    """Пересоздаёт CDN-клиента на панели с нуля (счётчик трафика обнуляется)."""
    from bot.services.vpn_api import _add_client_from_snapshot
    client, inbounds, cdn_inbounds = await _server_context(int(key["server_id"]))
    if not cdn_inbounds:
        return {"ok": False, "error": "На сервере нет CDN-инбаунда: проверьте настройки CDN"}
    email = cdn_email(key["panel_email"])
    await _remove_panel_clients(client, inbounds, email)
    limit_ip = _limit_ip_for_key(key)
    added, errors = 0, []
    for inbound in cdn_inbounds:
        try:
            flow = ""
            try:
                flow = await client.get_inbound_flow(inbound["id"]) or ""
            except Exception:  # noqa: BLE001
                flow = ""
            await _add_client_from_snapshot(
                client, None,
                inbound_id=inbound["id"], email=email, total_gb=int(total_gb),
                expire_days=int(expire_days), limit_ip=limit_ip, enable=True,
                tg_id=str(key.get("telegram_id") or ""), flow=flow, sub_id=cdn_sub_id(key["sub_id"]),
            )
            added += 1
        except Exception as e:  # noqa: BLE001
            errors.append(str(e))
            logger.warning("CDN: не удалось создать клиента %s в inbound %s: %s", email, inbound.get("id"), e)
    if not added:
        logger.warning("CDN: панель не приняла клиента %s: %s", email, "; ".join(errors)[:300])
        return {"ok": False, "error": "Сервер не принял подключение CDN. Попробуйте позже"}
    return {"ok": True, "added": added}


async def _unprovision(key: Dict[str, Any]) -> int:
    """Снимает CDN-клиента с панели. Если после удаления он там остался, бросает ошибку:
    пакет нельзя считать отключённым, пока CDN-ключ на панели жив (повторим в следующий проход)."""
    from bot.services.vpn_api import _parse_clients_by_email
    client, inbounds, _ = await _server_context(int(key["server_id"]))
    email = cdn_email(key["panel_email"])
    removed = await _remove_panel_clients(client, inbounds, email)
    if removed or _parse_clients_by_email(inbounds, email):
        _, fresh, _ = await _server_context(int(key["server_id"]))
        if _parse_clients_by_email(fresh, email):
            raise RuntimeError("CDN-клиент остался на панели")
    return removed


async def get_pack_usage(key: Dict[str, Any]) -> Optional[int]:
    """Фактически израсходовано (байт) по CDN-клиенту панели, None — данных нет."""
    from bot.services.vpn_api import get_client
    client = await get_client(int(key["server_id"]))
    email = cdn_email(key["panel_email"])
    try:
        stats = await client.get_client_stats(email, resolve_inbound=False)
    except TypeError:
        stats = await client.get_client_stats(email)
    if not stats:
        return None
    return int(stats.get("up", 0) or 0) + int(stats.get("down", 0) or 0)


# ------------------------------------------------------------- operations --

def _key_end(key: Dict[str, Any]) -> Optional[datetime]:
    return db_cdn.parse_time(key.get("expires_at")) if key.get("expires_at") else None


def pack_term_days(key: Optional[Dict[str, Any]], days: Optional[int] = None) -> int:
    """Срок платного пакета для ключа, дней: не дольше самой подписки (дни после её окончания
    пакет всё равно не работает)."""
    days = int(days if days is not None else get_cdn_pack_days())
    end = _key_end(key or {})
    if end:
        left = (end - datetime.utcnow()).total_seconds()
        days = min(days, max(1, math.ceil(left / 86400)))
    return max(1, days)


async def activate_pack(
    key_id: int,
    *,
    gb: Optional[int] = None,
    days: Optional[int] = None,
    is_free: bool = False,
    to_key_end: bool = False,
    carry: bool = False,
) -> Dict[str, Any]:
    """Выдаёт/продлевает пакет: клиент панели создаётся заново, счётчик с нуля.
    Платный пакет не живёт дольше подписки; to_key_end — пакет действует ровно до конца подписки
    (CDN в тарифе). Бесплатный пакет админа срезается только если срок не указан явно."""
    from database.db_keys import get_vpn_key_by_id
    gb = int(gb if gb is not None else get_cdn_pack_gb())
    days = int(days if days is not None else get_cdn_pack_days())
    if gb <= 0 or days <= 0:
        return {"ok": False, "error": "Объём и срок должны быть больше нуля"}
    async with _key_locks[key_id]:
        key = get_vpn_key_by_id(key_id)
        problem = _validate_key(key)
        if problem:
            return {"ok": False, "error": problem}
        now = datetime.utcnow()
        span = timedelta(days=days)
        # v1.256: остаток действующего пакета (объём и срок) прибавляется к новому
        carry_bytes = 0
        if carry:
            old = db_cdn.get_pack(key_id)
            if old and old["status"] in (db_cdn.STATUS_ACTIVE, db_cdn.STATUS_EXHAUSTED, db_cdn.STATUS_SUSPENDED):
                old_exp = db_cdn.parse_time(old["expires_at"])
                if old_exp and old_exp > now:
                    used = int(old.get("used_bytes") or 0)
                    if old["status"] == db_cdn.STATUS_ACTIVE:
                        try:
                            live = await get_pack_usage(key)
                            if live is not None:
                                used = max(used, int(live))
                        except Exception as e:  # noqa: BLE001
                            logger.debug("CDN: расход для переноса остатка недоступен: %s", e)
                    carry_bytes = max(0, int(old["limit_bytes"]) - used)
                    span += old_exp - now
        end = _key_end(key)
        if end:
            left = end - now
            if to_key_end:
                span = left
            elif not is_free:
                span = min(span, left)
            if span.total_seconds() <= 0:
                return {"ok": False, "error": "Подписка ключа истекла: сначала продлите её"}
        days = max(1, math.ceil(span.total_seconds() / 86400))
        total_gb = gb + math.ceil(carry_bytes / GB)
        result = await _provision(key, total_gb=total_gb, expire_days=days)
        if not result["ok"]:
            return result
        expires_at = now + span
        db_cdn.save_pack(
            key_id, user_id=key.get("user_id"), server_id=key.get("server_id"),
            panel_email=key["panel_email"], limit_bytes=gb * GB + carry_bytes, expires_at=expires_at,
            is_free=is_free,
        )
        return {"ok": True, "gb": total_gb, "days": days, "expires_at": expires_at, "carried_bytes": carry_bytes}


async def set_pack_volume(key_id: int, gb: int) -> Dict[str, Any]:
    """Меняет объём действующего пакета (срок прежний, счётчик с нуля на новый объём)."""
    from database.db_keys import get_vpn_key_by_id
    gb = int(gb)
    if gb <= 0:
        return {"ok": False, "error": "Объём должен быть больше нуля"}
    async with _key_locks[key_id]:
        pack = db_cdn.get_pack(key_id)
        key = get_vpn_key_by_id(key_id)
        problem = _validate_key(key)
        if problem:
            return {"ok": False, "error": problem}
        if not pack:
            return {"ok": False, "error": "У ключа нет пакета CDN"}
        expires = db_cdn.parse_time(pack["expires_at"]) or datetime.utcnow()
        remaining = expires - datetime.utcnow()
        if remaining.total_seconds() <= 0:
            return {"ok": False, "error": "Срок пакета уже вышел: выдайте новый"}
        days_left = max(1, math.ceil(remaining.total_seconds() / 86400))
        result = await _provision(key, total_gb=gb, expire_days=days_left)
        if not result["ok"]:
            return result
        db_cdn.save_pack(
            key_id, user_id=key.get("user_id"), server_id=key.get("server_id"),
            panel_email=key["panel_email"], limit_bytes=gb * GB, expires_at=expires,
            is_free=bool(pack.get("is_free")),
        )
        return {"ok": True, "gb": gb}


async def deactivate_pack(key_id: int, status: str = db_cdn.STATUS_REVOKED) -> Dict[str, Any]:
    """Снимает CDN-клиента с панели и ставит пакету статус."""
    from database.db_keys import get_vpn_key_by_id
    async with _key_locks[key_id]:
        pack = db_cdn.get_pack(key_id)
        key = get_vpn_key_by_id(key_id)
        if key and key.get("server_id") and key.get("panel_email") and key.get("server_active"):
            try:
                if status in (db_cdn.STATUS_ACTIVE, db_cdn.STATUS_SUSPENDED) and pack:
                    used = await get_pack_usage(key)
                    if used is not None:
                        db_cdn.update_pack(key_id, used_bytes=used)
            except Exception as e:  # noqa: BLE001
                logger.debug("CDN: расход перед снятием недоступен: %s", e)
            try:
                await _unprovision(key)
            except Exception as e:  # noqa: BLE001
                logger.warning("CDN: не удалось снять клиента ключа %s: %s", key_id, e)
                return {"ok": False, "error": str(e)}
        if pack:
            db_cdn.update_pack(key_id, status=status)
        return {"ok": True}


async def restore_suspended_pack(key_id: int) -> Dict[str, Any]:
    """Возвращает приостановленный пакет с остатком ГБ и прежним сроком."""
    from database.db_keys import get_vpn_key_by_id
    async with _key_locks[key_id]:
        pack = db_cdn.get_pack(key_id)
        key = get_vpn_key_by_id(key_id)
        if not pack or pack["status"] != db_cdn.STATUS_SUSPENDED:
            return {"ok": False, "error": "Пакет не приостановлен"}
        problem = _validate_key(key)
        if problem:
            return {"ok": False, "error": problem}
        expires = db_cdn.parse_time(pack["expires_at"]) or datetime.utcnow()
        remaining_seconds = (expires - datetime.utcnow()).total_seconds()
        remaining_bytes = int(pack["limit_bytes"]) - int(pack["used_bytes"] or 0)
        if remaining_seconds <= 0 or remaining_bytes <= 0:
            db_cdn.update_pack(key_id, status=db_cdn.STATUS_EXPIRED if remaining_seconds <= 0 else db_cdn.STATUS_EXHAUSTED)
            return {"ok": False, "error": "Пакет закончился"}
        result = await _provision(
            key, total_gb=max(1, math.ceil(remaining_bytes / GB)),
            expire_days=max(1, math.ceil(remaining_seconds / 86400)),
        )
        if result["ok"]:
            db_cdn.update_pack(key_id, status=db_cdn.STATUS_ACTIVE)
        return result


# ------------------------------------------------------------- user level --

_buy_locks: Dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


def validate_key_for_purchase(key: Optional[Dict[str, Any]]) -> Optional[str]:
    """Покупать пакет можно только для рабочего, не просроченного ключа не забаненного владельца."""
    problem = _validate_key(key)
    if problem:
        return problem
    if key.get("is_banned"):
        return "Аккаунт заблокирован"
    expires = db_cdn.parse_time(key.get("expires_at")) if key.get("expires_at") else None
    if expires and expires < datetime.utcnow():
        return "Подписка ключа истекла: сначала продлите её"
    return None


async def purchase_pack(key_id: int, user_id: int) -> Dict[str, Any]:
    """Покупка пакета с баланса: списание → выдача; при ЛЮБОМ сбое выдачи деньги возвращаются.
    Параллельные покупки на один ключ выстраиваются в очередь (двойной клик не списывает дважды)."""
    from bot.services.balance import credit_user_balance, debit_user_balance
    from database.db_keys import get_vpn_key_by_id
    price = get_cdn_price_cents()
    if price <= 0:
        return {"ok": False, "error": "Покупка CDN сейчас недоступна"}
    if get_sale_price_cents() <= 0:
        return {"ok": False, "error": "Покупка CDN сейчас недоступна"}
    gb, days = get_cdn_pack_gb(), get_cdn_pack_days()
    async with _buy_locks[key_id]:
        key = get_vpn_key_by_id(key_id)
        if key and int(key.get("user_id") or 0) != int(user_id):
            return {"ok": False, "error": "Ключ не найден"}
        problem = validate_key_for_purchase(key)
        if problem:
            return {"ok": False, "error": problem}
        days = pack_term_days(key, days)
        debit = await debit_user_balance(
            user_id, price, source="cdn_pack", reason=f"Пакет CDN {gb} ГБ на {days} дн.",
            reference_type="cdn_pack", reference_id=str(key_id),
        )
        if not debit.get("ok"):
            if debit.get("status") == "insufficient_funds":
                return {"ok": False, "error": "insufficient_funds", "need": price}
            return {"ok": False, "error": "Не удалось списать оплату"}
        try:
            result = await activate_pack(key_id, gb=gb, days=days, is_free=False, carry=True)
        except Exception as e:  # noqa: BLE001
            logger.error("CDN: выдача пакета упала, key=%s: %s", key_id, e)
            result = {"ok": False, "error": "Сервер сейчас недоступен. Попробуйте позже"}
        if not result["ok"]:
            try:
                await credit_user_balance(
                    user_id, price, source="cdn_pack_refund", reason="Возврат: пакет CDN не выдан",
                    reference_type="cdn_pack", reference_id=str(key_id),
                )
            except Exception as e:  # noqa: BLE001
                logger.error("CDN: не удалось вернуть оплату user=%s key=%s: %s", user_id, key_id, e)
            return {"ok": False, "error": result["error"], "refunded": True}
        result["price"] = price
        return result


def describe_pack(pack: Optional[Dict[str, Any]]) -> str:
    """Текст статуса пакета для клиента и админа (HTML)."""
    from bot.services.vpn_api import format_traffic
    if not pack:
        return "Пакет не подключён"
    expires = db_cdn.parse_time(pack["expires_at"])
    until = expires.strftime("%d.%m.%Y %H:%M") + " UTC" if expires else "?"
    limit, used = int(pack["limit_bytes"]), int(pack["used_bytes"] or 0)
    status = {
        db_cdn.STATUS_ACTIVE: "🟢 Активен",
        db_cdn.STATUS_EXHAUSTED: "🔴 Объём исчерпан",
        db_cdn.STATUS_EXPIRED: "🔴 Срок вышел",
        db_cdn.STATUS_SUSPENDED: "⏸ Приостановлен (ключ неактивен)",
        db_cdn.STATUS_REVOKED: "⛔ Отключён",
    }.get(pack["status"], pack["status"])
    lines = [
        f"Статус: {status}",
        f"Объём: {format_traffic(used)} из {format_traffic(limit)}",
        f"Действует до: {until}",
    ]
    if pack.get("is_free"):
        trial = False
        try:
            trial = db_cdn.promo_is_trial_key(int(pack["vpn_key_id"]))
        except Exception:  # noqa: BLE001
            pass
        lines.append("🎁 Пробный пакет" if trial else "🎁 Выдан администратором")
    return "\n".join(lines)


# -------------------------------------------------------------- scheduler --

async def _notify(bot, key: Dict[str, Any], text: str) -> None:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    telegram_id = key.get("telegram_id")
    if not telegram_id:
        return
    key_id = key.get("id")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🌐 Управление CDN", callback_data=f"key_cdn:{key_id}")],
        [InlineKeyboardButton(text="🈴 На главную", callback_data="start")],
    ])
    try:
        await bot.send_message(int(telegram_id), text, reply_markup=kb, parse_mode="HTML")
    except Exception as e:  # noqa: BLE001
        logger.debug("CDN: уведомление пользователю %s не доставлено: %s", telegram_id, e)


async def notify_admin_grant(bot, key_id: int, result: Dict[str, Any]) -> None:
    """Сообщает клиенту, что администратор подключил или изменил ему CDN. Не бросает исключений."""
    try:
        from database.requests import get_vpn_key_by_id
        key = get_vpn_key_by_id(int(key_id))
        if not key or not result.get("ok"):
            return
        until = _fmt_until(result.get("expires_at"))
        gb = result.get("gb")
        text = ("🎁 <b>Администратор обновил ваш CDN — обход белых списков"
                + (f": {gb} ГБ" if gb else "") + (f" до {until}" if until else "") + ".</b>\n\n"
                "Откройте Happ и обновите подписку кнопкой 🔄: появится подключение CDN. "
                "Обычные подключения работают как раньше.")
        await _notify(bot, key, text)
    except Exception as e:  # noqa: BLE001
        logger.debug("CDN: уведомление о выдаче администратором не отправлено: %s", e)


REMIND_DAYS = 3
_REMIND_KEY = "cdn_expiry_notified"


async def _remind_pack_expiry(bot, key: Dict[str, Any], pack: Dict[str, Any], expires: Optional[datetime]) -> bool:
    """За REMIND_DAYS дней до конца пакета (если он заканчивается раньше подписки) напоминает клиенту.
    Один раз на срок пакета. Пакеты, которые длятся до конца подписки, отдельно не напоминают:
    о конце подписки клиент уже узнаёт из обычного напоминания."""
    try:
        if not expires:
            return False
        left = expires - datetime.utcnow()
        if left.total_seconds() <= 0 or left > timedelta(days=REMIND_DAYS):
            return False
        end = _key_end(key)
        if end and end - expires <= timedelta(days=1):
            return False
        import json
        from database.db_settings import get_setting, set_setting
        try:
            sent = json.loads(get_setting(_REMIND_KEY, "{}") or "{}")
        except ValueError:
            sent = {}
        token = str(pack.get("expires_at"))
        if sent.get(str(key["id"])) == token:
            return False
        sent[str(key["id"])] = token
        try:  # не копим записи по ключам, у которых пакета уже нет
            live = {str(p["vpn_key_id"]) for p in db_cdn.list_packs([db_cdn.STATUS_ACTIVE, db_cdn.STATUS_SUSPENDED])}
            sent = {k: v for k, v in sent.items() if k in live}
            sent[str(key["id"])] = token
        except Exception:  # noqa: BLE001
            pass
        set_setting(_REMIND_KEY, json.dumps(sent))
        days = max(1, math.ceil(left.total_seconds() / 86400))
        await _notify(bot, key, f"⏳ <b>Пакет CDN закончится через {days} дн.</b>\n"
                                "Обычные ключи подписки работают как раньше." + _refill_hint())
        return True
    except Exception as e:  # noqa: BLE001
        logger.debug("CDN: напоминание о сроке пакета: %s", e)
        return False


def _is_trial(key_id: int) -> bool:
    """Пробный пакет: бесплатный и выданный по пробе (купленный на том же ключе позже пробным не считается)."""
    try:
        pack = db_cdn.get_pack(int(key_id))
        return bool(pack and pack.get("is_free")) and db_cdn.promo_is_trial_key(int(key_id))
    except Exception:  # noqa: BLE001
        return False


async def process_cdn_packs(bot) -> Dict[str, int]:
    """Раз в час: срок, расход, приостановка при неактивном ключе, уведомления."""
    from database.db_keys import get_vpn_key_by_id, is_key_active
    stats = {"expired": 0, "exhausted": 0, "suspended": 0, "restored": 0, "notified": 0, "errors": 0}
    for pack in db_cdn.list_packs([db_cdn.STATUS_ACTIVE, db_cdn.STATUS_SUSPENDED]):
        key_id = int(pack["vpn_key_id"])
        try:
            key = get_vpn_key_by_id(key_id)
            if not key:
                # ключ удалён — снимаем CDN-клиента по данным пакета и убираем пакет
                if pack.get("server_id") and pack.get("panel_email"):
                    await _unprovision({"server_id": pack["server_id"], "panel_email": pack["panel_email"]})
                db_cdn.delete_pack(key_id)
                continue
            if not key.get("server_id"):
                continue
            expires = db_cdn.parse_time(pack["expires_at"])
            if expires and expires <= datetime.utcnow():
                done = await deactivate_pack(key_id, db_cdn.STATUS_EXPIRED)
                if not done.get("ok"):
                    stats["errors"] += 1      # панель недоступна: статус не меняем, повторим в следующий проход
                    continue
                stats["expired"] += 1
                if _is_trial(key_id):
                    text = ("⏰ <b>Пробный CDN закончился.</b>\nCDN-подключение отключено. "
                            "Обычные ключи подписки работают как раньше.")
                else:
                    text = "⏰ <b>Пакет CDN закончился по сроку.</b>\nОбычные ключи подписки работают как раньше."
                await _notify(bot, key, text + _refill_hint())
                stats["notified"] += 1
                continue
            key_ok = is_key_active(key) and not key.get("is_banned")
            if pack["status"] == db_cdn.STATUS_ACTIVE and key_ok:
                if await _remind_pack_expiry(bot, key, pack, expires):
                    stats["notified"] += 1
            if pack["status"] == db_cdn.STATUS_SUSPENDED:
                if key_ok:
                    res = await restore_suspended_pack(key_id)
                    if res.get("ok"):
                        stats["restored"] += 1
                continue
            if not key_ok:
                await deactivate_pack(key_id, db_cdn.STATUS_SUSPENDED)
                stats["suspended"] += 1
                continue
            used = await get_pack_usage(key)
            if used is None:
                continue
            limit = int(pack["limit_bytes"])
            db_cdn.update_pack(key_id, used_bytes=used)
            if limit > 0 and used >= limit:
                done = await deactivate_pack(key_id, db_cdn.STATUS_EXHAUSTED)
                if not done.get("ok"):
                    stats["errors"] += 1
                    continue
                db_cdn.update_pack(key_id, used_bytes=limit)
                stats["exhausted"] += 1
                if _is_trial(key_id):
                    text = ("📦 <b>Пробный CDN исчерпан.</b>\nCDN-подключение отключено. "
                            "Обычные ключи подписки работают как раньше.")
                else:
                    text = "📦 <b>Пакет CDN исчерпан.</b>\nОбычные ключи подписки работают как раньше."
                await _notify(bot, key, text + _refill_hint())
                stats["notified"] += 1
            elif limit > 0 and used * 100 // limit >= NOTIFY_PCT and int(pack["notified_pct"] or 0) < NOTIFY_PCT:
                db_cdn.update_pack(key_id, notified_pct=NOTIFY_PCT)
                await _notify(bot, key, f"⚠️ <b>Пакет CDN почти закончился.</b>\nИспользовано {used * 100 // limit}%." + _refill_hint())
                stats["notified"] += 1
        except Exception as e:  # noqa: BLE001
            stats["errors"] += 1
            logger.error("CDN: ошибка обработки пакета ключа %s: %s", key_id, e)
    return stats


async def run_cdn_scheduler(bot) -> None:
    """Фоновая задача: раз в час обрабатывает CDN-пакеты."""
    from bot.services.panel_sync_coordinator import panel_sync_coordinator
    logger.info("🌐 Планировщик CDN-пакетов запущен (раз в час)")
    await asyncio.sleep(90)
    while True:
        try:
            if _pending_load():
                async with panel_sync_coordinator.regular():
                    rstats = await retry_pending_grants(bot)
                logger.info("🌐 CDN: повтор невыданных пакетов: %s", rstats)
            if db_cdn.list_packs([db_cdn.STATUS_ACTIVE, db_cdn.STATUS_SUSPENDED]):
                async with panel_sync_coordinator.regular():
                    stats = await process_cdn_packs(bot)
                if any(stats.values()):
                    logger.info("🌐 CDN-пакеты: %s", stats)
            if is_promo_active():
                await run_promo_sweep(bot)
            try:
                from bot.services import yc_cdn
                await yc_cdn.check_limits(bot)
            except Exception as e:  # noqa: BLE001
                logger.debug("CDN: проверка лимитов провайдера: %s", e)
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            logger.info("Планировщик CDN-пакетов остановлен")
            break
        except Exception as e:  # noqa: BLE001
            logger.error("Ошибка планировщика CDN-пакетов: %s", e)
            await asyncio.sleep(300)
