"""Фоновая сверка потерянных подтверждений Telegram Payments (тип «cards»).

Telegram после успешной оплаты присылает боту сообщение с successful_payment.
Иногда это сообщение не доходит (сбой на стороне Telegram/провайдера) — тогда
заказ остаётся pending, хотя ЮKassa уже получила деньги и клиент остался без
подписки. Здесь такие заказы «догоняются» по данным API ЮKassa:

  * берём pending-заказы типа cards с известным временем создания;
  * ищем succeeded-платёж Telegram-бота (cms_name=telegram_bot_apiv3) с тем же
    telegram_id (description), той же суммой и временем рядом с заказом;
  * сохраняем id платежа в заказ и завершаем его тем же путём, что и
    автопроверка API-платежей (идемпотентно, без повторного начисления).

Платёж привязывается к самому новому подходящему заказу пользователя: если
клиент создал две попытки подряд, деньги относятся к последней.

Дополнительно (для AI-помощника поддержки) есть проверка по конкретному
telegram_id: check_user_telegram_payments() — она и зачисляет подходящий
pending-заказ, и сообщает, какие успешные платежи видит ЮKassa.
"""
from __future__ import annotations

import asyncio
import base64
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

logger = logging.getLogger(__name__)

YOOKASSA_API_URL = "https://api.yookassa.ru/v3/payments"
RECONCILE_MIN_AGE_SECONDS = 120
RECONCILE_MAX_AGE_SECONDS = 14 * 24 * 3600
RECONCILE_STALE_AFTER_SECONDS = 14 * 24 * 3600
RECONCILE_LIMIT = 20
RECONCILE_INTERVAL_SECONDS = 180
PAYMENT_GRACE_BEFORE_SECONDS = 300
PAYMENT_MAX_DELAY_AFTER_ORDER_SECONDS = 14 * 24 * 3600
_TELEGRAM_CMS = "telegram_bot_apiv3"
_MAX_PAGES = 20


def _parse_utc(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            try:
                dt = datetime.strptime(value.strip()[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _now_utc(value: Optional[datetime] = None) -> datetime:
    now = value or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _payment_amount_cents(payment: Dict[str, Any]) -> Optional[int]:
    amount = payment.get("amount") or {}
    if str(amount.get("currency") or "") != "RUB":
        return None
    try:
        return int(round(float(amount.get("value") or 0) * 100))
    except (TypeError, ValueError):
        return None


def _payment_created(payment: Dict[str, Any]) -> Optional[datetime]:
    return _parse_utc(payment.get("created_at"))


def _telegram_user_id(payment: Dict[str, Any]) -> Optional[int]:
    """Telegram Payments кладёт telegram_id пользователя в description как есть."""
    meta = payment.get("metadata") or {}
    if str(meta.get("cms_name") or "") != _TELEGRAM_CMS:
        return None
    description = str(payment.get("description") or "").strip()
    if not description.isdigit():
        return None
    return int(description)


async def _fetch_succeeded_payments(start: datetime, end: datetime) -> List[Dict[str, Any]]:
    """GET /v3/payments?status=succeeded за период, с пагинацией по cursor."""
    from database.requests import get_yookassa_credentials

    shop_id, secret_key = get_yookassa_credentials()
    if not shop_id or not secret_key:
        raise RuntimeError("ЮKassa: не настроены shop_id или secret_key")
    token = base64.b64encode(f"{shop_id}:{secret_key}".encode()).decode()
    headers = {"Authorization": f"Basic {token}", "Content-Type": "application/json"}
    params_base = {
        "status": "succeeded",
        "created_at.gte": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "created_at.lte": end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "limit": "100",
    }
    payments: List[Dict[str, Any]] = []
    cursor: Optional[str] = None
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for _ in range(_MAX_PAGES):
            params = dict(params_base)
            if cursor:
                params["cursor"] = cursor
            async with session.get(YOOKASSA_API_URL, params=params, headers=headers) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"ЮKassa list payments: HTTP {resp.status}")
                data = await resp.json()
            items = data.get("items") or []
            payments.extend(item for item in items if isinstance(item, dict))
            cursor = data.get("next_cursor")
            if not cursor or not items:
                break
    return payments


def _get_pending_orders(**kwargs: Any) -> List[Dict[str, Any]]:
    from database.db_payments import get_pending_cards_orders_for_reconcile

    return get_pending_cards_orders_for_reconcile(**kwargs)


def _get_pending_orders_for_user(telegram_id: int, **kwargs: Any) -> List[Dict[str, Any]]:
    from database.db_payments import get_pending_cards_orders_for_user

    return get_pending_cards_orders_for_user(int(telegram_id), **kwargs)


def cancel_expired_cards_orders(*, max_age_seconds: int = RECONCILE_STALE_AFTER_SECONDS) -> int:
    """Отменяет давние pending-заказы cards, оплата по которым так и не нашлась."""
    from database.db_payments import cancel_stale_cards_orders

    return cancel_stale_cards_orders(max_age_seconds=max_age_seconds)


def _find_order_by_yookassa_id(payment_id: str) -> Optional[Dict[str, Any]]:
    from database.db_payments import find_order_by_yookassa_id

    return find_order_by_yookassa_id(payment_id)


def _save_yookassa_payment_id(order_id: str, payment_id: str) -> bool:
    from database.db_payments import save_yookassa_payment_id

    return save_yookassa_payment_id(order_id, payment_id)


async def _complete_order(order_id: str, bot: Any) -> Dict[str, Any]:
    from bot.services.billing import complete_payment_order_background

    return await complete_payment_order_background(
        order_id, bot=bot, notify_user=True,
    )


async def _notify_admins(bot: Any, order: Dict[str, Any], payment_id: str) -> None:
    """Сообщает администраторам, что платёж зачислен «догоняющей» сверкой."""
    if bot is None:
        return
    try:
        from config import ADMIN_IDS
        from bot.utils.text import escape_html

        order_id = str(order.get("order_id") or "")
        amount_cents = int(order.get("final_amount_cents") or order.get("amount_cents") or 0)
        text = (
            "🔄 <b>Догоняющее зачисление Telegram-платежа</b>\n\n"
            "Telegram не прислал подтверждение оплаты — заказ завершён по данным ЮKassa.\n"
            f"Заказ: <code>{escape_html(order_id)}</code>\n"
            f"Сумма: {amount_cents / 100:.0f} ₽\n"
            f"Платёж ЮKassa: <code>{escape_html(payment_id)}</code>"
        )
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(admin_id, text, parse_mode="HTML")
            except Exception as notify_error:  # noqa: BLE001
                logger.warning(
                    "Не удалось уведомить админа %s о догоняющем зачислении order=%s: %s",
                    admin_id, order_id, notify_error,
                )
    except Exception as error:  # noqa: BLE001
        logger.warning("Уведомление админов о догоняющем зачислении не отправлено: %s", error)


def _prepare_orders(
    orders: List[Dict[str, Any]],
    now: datetime,
    min_age_seconds: int,
) -> Tuple[List[Tuple[datetime, Dict[str, Any], int]], int]:
    """Отбирает заказы с валидным временем/пользователем и достаточным возрастом."""
    prepared: List[Tuple[datetime, Dict[str, Any], int]] = []
    errors = 0
    for order in orders:
        created = _parse_utc(order.get("created_at"))
        tg_id = order.get("user_telegram_id")
        if created is None or not tg_id:
            errors += 1
            continue
        if (now - created).total_seconds() < min_age_seconds:
            continue
        prepared.append((created, order, int(tg_id)))
    return prepared, errors


async def _reconcile_prepared(
    prepared: List[Tuple[datetime, Dict[str, Any], int]],
    bot: Any,
    *,
    now: datetime,
) -> Dict[str, int]:
    """Сопоставляет подготовленные заказы с успешными платежами ЮKassa."""
    summary = {"matched": 0, "completed": 0, "already": 0, "errors": 0}
    if not prepared:
        return summary

    start = min(item[0] for item in prepared) - timedelta(seconds=PAYMENT_GRACE_BEFORE_SECONDS)
    end = now + timedelta(seconds=60)
    try:
        payments = await _fetch_succeeded_payments(start, end)
    except Exception as error:  # noqa: BLE001
        logger.warning("Сверка Telegram-платежей: ЮKassa недоступна: %s", error)
        summary["errors"] += 1
        return summary

    by_user: Dict[int, List[Dict[str, Any]]] = {}
    for payment in payments:
        tg_id = _telegram_user_id(payment)
        created = _payment_created(payment)
        amount = _payment_amount_cents(payment)
        pid = str(payment.get("id") or "")
        if tg_id is None or created is None or amount is None or not pid:
            continue
        by_user.setdefault(tg_id, []).append(
            {"id": pid, "created": created, "amount_cents": amount}
        )

    used: set = set()
    for order_time, order, tg_id in sorted(prepared, key=lambda item: item[0], reverse=True):
        order_id = str(order.get("order_id") or "")
        expected = int(order.get("final_amount_cents") or order.get("amount_cents") or 0)
        if not order_id or expected <= 0:
            continue
        candidates = []
        for payment in by_user.get(tg_id, []):
            if payment["id"] in used or payment["amount_cents"] != expected:
                continue
            delta = (payment["created"] - order_time).total_seconds()
            if delta < -PAYMENT_GRACE_BEFORE_SECONDS:
                continue
            if delta > PAYMENT_MAX_DELAY_AFTER_ORDER_SECONDS:
                continue
            candidates.append((delta, payment))
        if not candidates:
            continue
        candidates.sort(key=lambda item: item[0])
        payment = candidates[0][1]
        pid = payment["id"]

        other = _find_order_by_yookassa_id(pid)
        if other and str(other.get("order_id") or "") != order_id:
            logger.warning(
                "Сверка Telegram-платежей: платёж %s уже привязан к заказу %s — пропускаем",
                pid, other.get("order_id"),
            )
            continue

        used.add(pid)
        summary["matched"] += 1
        try:
            _save_yookassa_payment_id(order_id, pid)
        except Exception as error:  # noqa: BLE001
            logger.warning(
                "Сверка Telegram-платежей: не удалось сохранить платёж %s у заказа %s: %s",
                pid, order_id, error,
            )
        try:
            result = await _complete_order(order_id, bot)
        except Exception as error:  # noqa: BLE001
            logger.error(
                "Сверка Telegram-платежей: ошибка завершения заказа %s (платёж %s): %s",
                order_id, pid, error, exc_info=True,
            )
            summary["errors"] += 1
            continue
        if not result.get("ok"):
            logger.warning(
                "Сверка Telegram-платежей: заказ %s не завершён (платёж %s): %s",
                order_id, pid, result.get("text"),
            )
            summary["errors"] += 1
            continue
        if not result.get("processed_now", True):
            summary["already"] += 1
            continue
        summary["completed"] += 1
        logger.info(
            "Сверка Telegram-платежей: заказ %s завершён по платежу ЮKassa %s "
            "(Telegram не прислал successful_payment)",
            order_id, pid,
        )
        await _notify_admins(bot, order, pid)
    return summary


async def reconcile_pending_cards(
    bot: Any,
    *,
    now: Optional[datetime] = None,
    limit: int = RECONCILE_LIMIT,
    min_age_seconds: int = RECONCILE_MIN_AGE_SECONDS,
    max_age_seconds: int = RECONCILE_MAX_AGE_SECONDS,
) -> Dict[str, int]:
    """Один проход сверки. Возвращает сводку для лога."""
    summary = {"queued": 0, "matched": 0, "completed": 0, "already": 0, "errors": 0}
    now = _now_utc(now)

    try:
        orders = _get_pending_orders(
            min_age_seconds=min_age_seconds,
            max_age_seconds=max_age_seconds,
            limit=limit,
        )
    except Exception as error:  # noqa: BLE001
        logger.error("Сверка Telegram-платежей: не удалось получить заказы: %s", error)
        return {**summary, "errors": 1}

    prepared, prep_errors = _prepare_orders(orders, now, min_age_seconds)
    summary["queued"] = len(prepared)
    summary["errors"] += prep_errors
    if not prepared:
        return summary

    result = await _reconcile_prepared(prepared, bot, now=now)
    summary.update(result)
    return summary


async def find_telegram_payments(
    telegram_id: int,
    *,
    days: int = 7,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Успешные Telegram-платежи (карта) пользователя в ЮKassa за N дней."""
    now = _now_utc(now)
    start = now - timedelta(days=max(1, int(days)))
    payments = await _fetch_succeeded_payments(start, now + timedelta(seconds=60))
    out: List[Dict[str, Any]] = []
    for payment in payments:
        if _telegram_user_id(payment) != int(telegram_id):
            continue
        created = _payment_created(payment)
        amount = _payment_amount_cents(payment)
        pid = str(payment.get("id") or "")
        if created is None or amount is None or not pid:
            continue
        out.append({
            "id": pid,
            "amount_cents": amount,
            "created_at": created.isoformat(),
        })
    out.sort(key=lambda item: item["created_at"], reverse=True)
    return out


async def check_user_telegram_payments(
    telegram_id: int,
    bot: Any,
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Проверка Telegram-платежей конкретного клиента для AI-помощника.

    Возвращает сводку: сколько pending-заказов было/осталось, какие заказы
    завершены этим проходом и какие успешные Telegram-платежи видит ЮKassa.
    """
    now = _now_utc(now)
    result: Dict[str, Any] = {
        "pending_before": 0,
        "pending_after": 0,
        "completed_orders": [],
        "pending_orders": [],
        "yookassa_payments": [],
        "matched": 0,
        "completed": 0,
        "errors": 0,
        "error": None,
    }
    try:
        orders = _get_pending_orders_for_user(
            int(telegram_id),
            max_age_seconds=RECONCILE_MAX_AGE_SECONDS,
            limit=RECONCILE_LIMIT,
        )
    except Exception as error:  # noqa: BLE001
        orders = []
        result["error"] = f"БД: {error}"
        result["errors"] += 1

    prepared, prep_errors = _prepare_orders(orders, now, min_age_seconds=0)
    before_ids = [str(order.get("order_id") or "") for _, order, _ in prepared]
    result["pending_before"] = len(before_ids)
    result["errors"] += prep_errors

    if prepared:
        summary = await _reconcile_prepared(prepared, bot, now=now)
        result["matched"] = summary["matched"]
        result["completed"] = summary["completed"]
        result["errors"] += summary["errors"]

    try:
        after = _get_pending_orders_for_user(
            int(telegram_id),
            max_age_seconds=RECONCILE_MAX_AGE_SECONDS,
            limit=RECONCILE_LIMIT,
        )
        after_ids = {str(order.get("order_id") or "") for order in after}
    except Exception as error:  # noqa: BLE001
        after_ids = set(before_ids)
        result["error"] = result["error"] or f"БД: {error}"

    result["pending_orders"] = sorted(oid for oid in after_ids if oid)
    result["pending_after"] = len(result["pending_orders"])
    result["completed_orders"] = [oid for oid in before_ids if oid and oid not in after_ids]

    try:
        result["yookassa_payments"] = await find_telegram_payments(int(telegram_id), now=now)
    except Exception as error:  # noqa: BLE001
        result["error"] = result["error"] or f"ЮKassa: {error}"
        result["errors"] += 1
    return result


async def run_cards_reconcile_scheduler(bot: Any) -> None:
    """Фоновая задача: сверка раз в 3 минуты под надзором main.py."""
    logger.info("Scheduler сверки Telegram-платежей (cards) запущен")
    while True:
        try:
            summary = await reconcile_pending_cards(bot)
            if summary["queued"] or summary["completed"] or summary["errors"]:
                logger.info("Сверка Telegram-платежей (cards): %s", summary)
            try:
                expired = cancel_expired_cards_orders()
                if expired:
                    logger.info(
                        "Сверка Telegram-платежей: отменено %s давних pending-заказов cards "
                        "(оплата в ЮKassa не найдена за 14 дней)",
                        expired,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001
                logger.error("Ошибка отмены давних pending-заказов cards: %s", error, exc_info=True)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001
            logger.error("Ошибка сверки Telegram-платежей (cards): %s", error, exc_info=True)
        await asyncio.sleep(RECONCILE_INTERVAL_SECONDS)


__all__ = [
    "PAYMENT_GRACE_BEFORE_SECONDS",
    "PAYMENT_MAX_DELAY_AFTER_ORDER_SECONDS",
    "RECONCILE_INTERVAL_SECONDS",
    "RECONCILE_LIMIT",
    "RECONCILE_MAX_AGE_SECONDS",
    "RECONCILE_MIN_AGE_SECONDS",
    "RECONCILE_STALE_AFTER_SECONDS",
    "cancel_expired_cards_orders",
    "check_user_telegram_payments",
    "find_telegram_payments",
    "reconcile_pending_cards",
    "run_cards_reconcile_scheduler",
]
