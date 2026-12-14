import sqlite3
import logging
import secrets
import string
import datetime
from typing import Optional, List, Dict, Any, Tuple
from .connection import get_db

logger = logging.getLogger(__name__)
BASE62_ALPHABET = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'

from .db_tariffs import get_tariff_by_id
from .db_settings import get_setting, set_setting


def _stars_amount(tariff) -> int:
    """Цена тарифа в звёздах с учётом автоцены (v1.193)."""
    try:
        from bot.services.stars_pricing import effective_price_stars
        return int(effective_price_stars(tariff))
    except Exception:
        return int(tariff.get('price_stars') or 0)

DEFAULT_REFERRAL_NEW_REF_NOTIFICATION_TEXT = (
    "👥 <b>Новый реферал</b>\n\n"
    "По вашей ссылке зарегистрировался пользователь.\n\n"
    "👤 Имя: <b>%реферал_имя%</b>\n"
    "🔗 Логин: %реферал_логин%\n"
    "📊 Уровень: <b>%реферальный_уровень%</b>"
)

DEFAULT_REFERRAL_PURCHASE_NOTIFICATION_TEXT = (
    "💳 <b>Покупка реферала</b>\n\n"
    "Пользователь <b>%покупатель_имя%</b> (%покупатель_логин%) оплатил тариф.\n\n"
    "🎫 Тариф: <b>%платеж_тариф%</b>\n"
    "💵 Сумма: <b>%платеж_сумма%</b>\n"
    "⏳ Срок: <b>%платеж_срок%</b>\n"
    "🎁 Ваш бонус: <b>%реферальное_вознаграждение%</b>\n"
    "📊 Уровень: <b>%реферальный_уровень%</b>"
)


__all__ = [
    'save_yookassa_payment_id',
    'find_order_by_yookassa_id',
    'find_anonymous_purchase_by_yookassa_id',
    'create_anonymous_purchase',
    'mark_anonymous_purchase_paid',
    'reopen_anonymous_purchase',
    'save_anonymous_purchase_payment_id',
    'save_anonymous_purchase_provisioning',
    'reassign_vpn_key_owner',
    'get_anonymous_purchase_by_order_id',
    'get_abandoned_anonymous_purchases',
    'get_anonymous_purchase_by_claim_code',
    'mark_anonymous_purchase_claimed',
    'save_wata_link_id',
    'find_order_by_wata_link_id',
    'save_platega_transaction_id',
    'find_order_by_platega_transaction_id',
    'save_cardlink_bill_id',
    'find_order_by_cardlink_bill_id',
    'find_latest_pending_cardlink_order_for_user',
    'get_user_payments_stats',
    'get_daily_payments_stats',
    'get_payments_stats',
    'get_key_payments_history',
    '_int_to_base62',
    'create_pending_order',
    'create_paid_order_external',
    'find_order_by_order_id',
    'complete_order',
    'reopen_paid_order',
    'update_order_tariff',
    'update_payment_type',
    'update_payment_key_id',
    'save_payment_balance_deduction',
    'cancel_pending_order',
    'is_order_already_paid',
    'get_key_payments_history',
    'get_referral_levels',
    'get_active_referral_levels',
    'update_referral_level',
    'get_referral_stats',
    'update_referral_stat',
    'is_referral_enabled',
    'get_referral_reward_type',
    'get_referral_conditions_text',
    'parse_referral_notification_levels',
    'get_referral_notification_levels',
    'is_referral_new_ref_notifications_enabled',
    'is_referral_purchase_notifications_enabled',
    'get_referral_new_ref_notification_text',
    'get_referral_purchase_notification_text',
    'get_referral_notification_settings',
    'update_referral_setting',
]

def save_yookassa_payment_id(order_id: str, yookassa_payment_id: str) -> bool:
    """
    Saves the YuKass payment ID in the order record.

    Args:
        order_id: Our internal order_id
        yookassa_payment_id: Payment ID in the Yookassa system

    Returns:
        True if successful
    """
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE payments SET yookassa_payment_id = ? WHERE order_id = ?",
            (yookassa_payment_id, order_id)
        )
        success = cursor.rowcount > 0
        if success:
            logger.info(f"Сохранён yookassa_payment_id={yookassa_payment_id} для order_id={order_id}")
        return success

def find_order_by_yookassa_id(yookassa_payment_id: str) -> Optional[Dict[str, Any]]:
    """
    Finds an order by YuKass payment ID.

    Args:
        yookassa_payment_id: Payment ID in the Yookassa system

    Returns:
        Dictionary with order data or None
    """
    with get_db() as conn:
        cursor = conn.execute(
            "SELECT * FROM payments WHERE yookassa_payment_id = ?",
            (yookassa_payment_id,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None

def save_wata_link_id(order_id: str, wata_link_id: str) -> bool:
    """
    Saves the WATA payment link ID to the order record.

    Args:
        order_id: Our internal order_id
        wata_link_id: WATA link ID

    Returns:
        True if successful
    """
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE payments SET wata_link_id = ? WHERE order_id = ?",
            (wata_link_id, order_id)
        )
        success = cursor.rowcount > 0
        if success:
            logger.info(f"Сохранён wata_link_id={wata_link_id} для order_id={order_id}")
        return success

def find_order_by_wata_link_id(wata_link_id: str) -> Optional[Dict[str, Any]]:
    """
    Finds an order by WATA payment link ID.

    Args:
        wata_link_id: WATA link ID

    Returns:
        Dictionary with order data or None
    """
    with get_db() as conn:
        cursor = conn.execute(
            "SELECT * FROM payments WHERE wata_link_id = ?",
            (wata_link_id,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None

def save_platega_transaction_id(order_id: str, transaction_id: str) -> bool:
    """
    Saves the Platega transaction ID to the order record.

    Args:
        order_id: Our internal order_id
        transaction_id: Transaction ID in the Platega system

    Returns:
        True if successful
    """
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE payments SET platega_transaction_id = ? WHERE order_id = ?",
            (transaction_id, order_id)
        )
        success = cursor.rowcount > 0
        if success:
            logger.info(f"Сохранён platega_transaction_id={transaction_id} для order_id={order_id}")
        return success

def find_order_by_platega_transaction_id(transaction_id: str) -> Optional[Dict[str, Any]]:
    """
    Finds an order by Platega transaction ID.

    Args:
        transaction_id: Transaction ID in the Platega system

    Returns:
        Dictionary with order data or None
    """
    with get_db() as conn:
        cursor = conn.execute(
            "SELECT * FROM payments WHERE platega_transaction_id = ?",
            (transaction_id,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None

def save_cardlink_bill_id(order_id: str, bill_id: str) -> bool:
    """
    Saves the bill_id Cardlink to the order record.

    Args:
        order_id: Our internal order_id
        bill_id: Account ID in the Cardlink system

    Returns:
        True if successful
    """
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE payments SET cardlink_bill_id = ? WHERE order_id = ?",
            (bill_id, order_id)
        )
        success = cursor.rowcount > 0
        if success:
            logger.info(f"Сохранён cardlink_bill_id={bill_id} для order_id={order_id}")
        return success

def find_order_by_cardlink_bill_id(bill_id: str) -> Optional[Dict[str, Any]]:
    """
    Finds an order by bill_id Cardlink.

    Args:
        bill_id: Account ID in the Cardlink system

    Returns:
        Dictionary with order data or None
    """
    with get_db() as conn:
        cursor = conn.execute(
            "SELECT * FROM payments WHERE cardlink_bill_id = ?",
            (bill_id,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None

def find_latest_pending_cardlink_order_for_user(user_id: int) -> Optional[Dict[str, Any]]:
    """
    Finds the last pending order of type 'cardlink' for the user.

    Used when returning a user via deep-link cl_Success/cl_Fail/cl_Result,
    to understand which payment to check.

    Args:
        user_id: Internal user ID

    Returns:
        Dictionary with order data or None
    """
    with get_db() as conn:
        cursor = conn.execute("""
            SELECT * FROM payments
            WHERE user_id = ?
              AND payment_type = 'cardlink'
              AND status = 'pending'
              AND cardlink_bill_id IS NOT NULL
            ORDER BY id DESC
            LIMIT 1
        """, (user_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

def get_user_payments_stats(user_id: int) -> Dict[str, Any]:
    """
    Gets user payment statistics.
    
    Args:
        user_id: Internal user ID
    
    Returns:
        Dictionary with statistics:
        - total_payments: number of payments
        - total_amount_cents: total amount in cents
        - total_amount_stars: total amount in stars
        - last_payment_at: date of last payment
        - tariffs: list of unique tariffs
    """
    with get_db() as conn:
        # General statistics
        cursor = conn.execute("""
            SELECT 
                COUNT(*) as total_payments,
                COALESCE(SUM(CASE WHEN payment_type = 'crypto' THEN COALESCE(final_amount_cents, amount_cents, 0) ELSE 0 END), 0) as total_amount_cents,
                COALESCE(SUM(CASE WHEN payment_type = 'stars' THEN COALESCE(final_amount_stars, amount_stars, 0) ELSE 0 END), 0) as total_amount_stars,
                COALESCE(SUM(CASE WHEN payment_type IN ('cards', 'yookassa_qr', 'wata', 'platega', 'cardlink', 'balance') THEN COALESCE(final_amount_cents, t.price_rub * 100, 0) ELSE 0 END), 0) / 100.0 as total_amount_rub,
                MAX(paid_at) as last_payment_at
            FROM payments p
            LEFT JOIN tariffs t ON p.tariff_id = t.id
            WHERE p.user_id = ? AND p.status = 'paid'
        """, (user_id,))
        stats = dict(cursor.fetchone())
        
        # Unique rates
        cursor = conn.execute("""
            SELECT DISTINCT t.name 
            FROM payments p
            JOIN tariffs t ON p.tariff_id = t.id
            WHERE p.user_id = ?
        """, (user_id,))
        stats['tariffs'] = [row['name'] for row in cursor.fetchall()]
        
        return stats

def get_payments_stats(days: int = 1) -> Dict[str, Any]:
    """
    Receives payment statistics for the last N days (1 = last 24 hours).
    
    Returns:
        Dictionary with statistics:
        - paid_count: number of successful payments
        - paid_cents: amount of successful ones in cents
        - paid_stars: sum of successful ones in stars
        - pending_count: number of pending (unpaid)
    """
    period = (f"-{max(1, int(days))} day",)
    with get_db() as conn:
        # 1. We count USDT (crypto)
        cursor = conn.execute("""
            SELECT 
                COUNT(*) as count,
                COALESCE(SUM(COALESCE(final_amount_cents, amount_cents, 0)), 0) as total_cents
            FROM payments
            WHERE status = 'paid' 
            AND payment_type = 'crypto'
            AND paid_at >= datetime('now', ?)
        """, period)
        crypto_row = cursor.fetchone()
        
        # 2. Count Stars
        cursor = conn.execute("""
            SELECT 
                COUNT(*) as count,
                COALESCE(SUM(COALESCE(final_amount_stars, amount_stars, 0)), 0) as total_stars
            FROM payments
            WHERE status = 'paid' 
            AND payment_type = 'stars'
            AND paid_at >= datetime('now', ?)
        """, period)
        stars_row = cursor.fetchone()
        
        # 3. We count TG payments (historical payment_type 'cards')
        cursor = conn.execute("""
            SELECT 
                COUNT(*) as count,
                COALESCE(SUM(COALESCE(p.final_amount_cents, t.price_rub * 100, 0)), 0) / 100.0 as total_rub
            FROM payments p
            LEFT JOIN tariffs t ON p.tariff_id = t.id
            WHERE p.status = 'paid' 
            AND p.payment_type = 'cards'
            AND p.paid_at >= datetime('now', ?)
        """, period)
        cards_row = cursor.fetchone()
        
        # 4. We count YuKassa (historical payment_type 'yookassa_qr')
        cursor = conn.execute("""
            SELECT
                COUNT(*) as count,
                COALESCE(SUM(COALESCE(p.final_amount_cents, t.price_rub * 100, 0)), 0) / 100.0 as total_rub
            FROM payments p
            LEFT JOIN tariffs t ON p.tariff_id = t.id
            WHERE p.status = 'paid'
            AND p.payment_type = 'yookassa_qr'
            AND p.paid_at >= datetime('now', ?)
        """, period)
        qr_row = cursor.fetchone()

        # 5. We count WATA (Card/SBP - Rubles)
        cursor = conn.execute("""
            SELECT
                COUNT(*) as count,
                COALESCE(SUM(COALESCE(p.final_amount_cents, t.price_rub * 100, 0)), 0) / 100.0 as total_rub
            FROM payments p
            LEFT JOIN tariffs t ON p.tariff_id = t.id
            WHERE p.status = 'paid'
            AND p.payment_type = 'wata'
            AND p.paid_at >= datetime('now', ?)
        """, period)
        wata_row = cursor.fetchone()

        # 6. Count Platega (Rubles)
        cursor = conn.execute("""
            SELECT
                COUNT(*) as count,
                COALESCE(SUM(COALESCE(p.final_amount_cents, t.price_rub * 100, 0)), 0) / 100.0 as total_rub
            FROM payments p
            LEFT JOIN tariffs t ON p.tariff_id = t.id
            WHERE p.status = 'paid'
            AND p.payment_type = 'platega'
            AND p.paid_at >= datetime('now', ?)
        """, period)
        platega_row = cursor.fetchone()

        # 7. We count Cardlink (Card/SBP - Rubles)
        cursor = conn.execute("""
            SELECT
                COUNT(*) as count,
                COALESCE(SUM(COALESCE(p.final_amount_cents, t.price_rub * 100, 0)), 0) / 100.0 as total_rub
            FROM payments p
            LEFT JOIN tariffs t ON p.tariff_id = t.id
            WHERE p.status = 'paid'
            AND p.payment_type = 'cardlink'
            AND p.paid_at >= datetime('now', ?)
        """, period)
        cardlink_row = cursor.fetchone()

        # 8. Считаем покупки С САЙТА (anonymous_purchases) — раньше эта
        # функция вообще не знала об этой таблице, из-за чего суточная
        # статистика молчала про реальные продажи с сайта (обнаружено на
        # практике — Артём: "в суточную статистику данные с сайта не
        # подтягивает"). Сайтовые покупки всегда идут через ЮKassa
        # (рубли), у самой anonymous_purchases нет отдельного
        # final_amount_cents — берём цену тарифа на момент запроса.
        cursor = conn.execute("""
            SELECT
                COUNT(*) as count,
                COALESCE(SUM(COALESCE(t.price_rub, 0)), 0) as total_rub
            FROM anonymous_purchases ap
            LEFT JOIN tariffs t ON ap.tariff_id = t.id
            WHERE ap.status = 'paid'
            AND COALESCE(ap.yookassa_payment_id, '') != 'trial'
            AND ap.created_at >= datetime('now', ?)
        """, period)
        site_row = cursor.fetchone()

        # Из покупок выше отдельно выделяем те, что пришли из мобильного
        # приложения (ap.from_app, см. миграцию v174) — раньше все
        # anonymous_purchases молча считались "сайтом", хотя значимая
        # часть из них шла из приложения (заголовок X-Eclipse-App).
        cursor = conn.execute("""
            SELECT
                COUNT(*) as count,
                COALESCE(SUM(COALESCE(t.price_rub, 0)), 0) as total_rub
            FROM anonymous_purchases ap
            LEFT JOIN tariffs t ON ap.tariff_id = t.id
            WHERE ap.status = 'paid'
            AND COALESCE(ap.yookassa_payment_id, '') != 'trial'
            AND ap.from_app = 1
            AND ap.created_at >= datetime('now', ?)
        """, period)
        app_row = cursor.fetchone()

        # Разбивка по каналу продажи — бот / сайт / приложение
        # (запрошено Романом для суточной статистики; приложение
        # добавлено отдельно от сайта в v174, см. выше).
        app_count = app_row['count'] if app_row else 0
        app_total_rub = app_row['total_rub'] if app_row else 0
        site_count = (site_row['count'] if site_row else 0) - app_count
        site_total_rub = (site_row['total_rub'] if site_row else 0) - app_total_rub

        paid_count = (crypto_row['count'] if crypto_row else 0) + \
                     (stars_row['count'] if stars_row else 0) + \
                     (cards_row['count'] if cards_row else 0) + \
                     (qr_row['count'] if qr_row else 0) + \
                     (wata_row['count'] if wata_row else 0) + \
                     (platega_row['count'] if platega_row else 0) + \
                     (cardlink_row['count'] if cardlink_row else 0) + \
                     (site_row['count'] if site_row else 0)
        total_cents = crypto_row['total_cents'] if crypto_row else 0
        total_stars = stars_row['total_stars'] if stars_row else 0
        total_rub = (cards_row['total_rub'] if cards_row else 0) + \
                    (qr_row['total_rub'] if qr_row else 0) + \
                    (wata_row['total_rub'] if wata_row else 0) + \
                    (platega_row['total_rub'] if platega_row else 0) + \
                    (cardlink_row['total_rub'] if cardlink_row else 0) + \
                    (site_row['total_rub'] if site_row else 0)

        rub_count = sum(
            (row['count'] if row else 0)
            for row in (cards_row, qr_row, wata_row, platega_row, cardlink_row, site_row)
        )
        # site_row уже включал заказы приложения, а paid_count/total_rub
        # считаются от site_row целиком — значит, их трогать не нужно,
        # а вот bot_count/bot_total_rub ("всё, что не сайт") до сих пор
        # неявно включали приложение, раз его вычли только из site_count.
        bot_count = paid_count - site_count - app_count
        bot_total_rub = total_rub - site_total_rub - app_total_rub
        
        return {
            'paid_count': paid_count,
            'paid_cents': total_cents,
            'paid_stars': total_stars,
            'paid_rub': total_rub,
            'pending_count': 0,
            'bot_count': bot_count,
            'bot_cents': total_cents,
            'bot_stars': total_stars,
            'bot_rub': bot_total_rub,
            'site_count': site_count,
            'site_rub': site_total_rub,
            'app_count': app_count,
            'app_rub': app_total_rub,
            'rub_count': rub_count,
        }


def get_daily_payments_stats() -> Dict[str, Any]:
    """Payment statistics for the last 24 hours."""
    return get_payments_stats(1)


def get_key_payments_history(key_id: int) -> List[Dict[str, Any]]:
    """
    Retrieves payment history for a specific key.
    
    Args:
        key_id: Key ID
    
    Returns:
        List of payments sorted by date (descending).
    """
    with get_db() as conn:
        from database.db_business_operations import create_business_operation_tables, get_key_operation_history

        create_business_operation_tables(conn)
        cursor = conn.execute("""
            SELECT 
                p.id, p.paid_at, p.payment_type, p.amount_cents, p.amount_stars,
                p.final_amount_cents, p.final_amount_stars, p.promo_code,
                t.name as tariff_name, t.price_rub,
                'payment' AS history_type
            FROM payments p
            LEFT JOIN tariffs t ON p.tariff_id = t.id
            WHERE p.vpn_key_id = ? AND p.status = 'paid'
            ORDER BY p.paid_at DESC
        """, (key_id,))
        rows = [dict(row) for row in cursor.fetchall()]
    rows.extend(get_key_operation_history(key_id))
    return _sort_key_history_rows(rows)

def _int_to_base62(num: int) -> str:
    """
    Converts a number to a base62 string.
    
    Args:
        num: Positive integer
        
    Returns:
        Base62 string (0-9, A-Z, a-z)
    """
    if num == 0:
        return BASE62_ALPHABET[0]
    
    result = []
    while num > 0:
        result.append(BASE62_ALPHABET[num % 62])
        num //= 62
    
    return ''.join(reversed(result))

def create_pending_order(
    user_id: int,
    tariff_id: Optional[int],
    payment_type: Optional[str],
    vpn_key_id: Optional[int] = None
) -> tuple[int, str]:
    """
    Creates a pending order and generates a unique order_id.
    
    Order_id is generated from the internal record ID in base62 format,
    which guarantees uniqueness and compliance with the cryptoprocessing format
    (max 8 characters A-Za-z0-9).
    
    Args:
        user_id: Internal user ID
        tariff_id: Tariff ID (can be None for crypto)
        payment_type: 'crypto', 'stars' or None (if selected during payment)
        vpn_key_id: ID of the key to renew (None for a new key)
    
    Returns:
        Tuple (payment_id, order_id)
    """
    tariff = get_tariff_by_id(tariff_id) if tariff_id else None

    # Защита от подделанных callback: служебный тариф CDN — только для существующего ключа,
    # а ключ в заказе должен принадлежать плательщику.
    from bot.services.cdn import is_cdn_tariff
    if tariff_id and is_cdn_tariff(tariff_id) and not vpn_key_id:
        raise ValueError("Тариф CDN можно оплатить только для существующего ключа")
    if vpn_key_id:
        with get_db() as _conn:
            _row = _conn.execute("SELECT user_id FROM vpn_keys WHERE id = ?", (vpn_key_id,)).fetchone()
        if not _row or int(_row['user_id']) != int(user_id):
            raise ValueError("Ключ не принадлежит плательщику")

    with get_db() as conn:
        # Step 1: create a record with a temporary order_id
        cursor = conn.execute("""
            INSERT INTO payments 
            (user_id, tariff_id, order_id, payment_type, vpn_key_id, 
             amount_cents, amount_stars, period_days, status, paid_at, created_at)
            VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, 'pending', NULL, CURRENT_TIMESTAMP)
        """, (
            user_id, tariff_id, payment_type, vpn_key_id,
            tariff['price_cents'] if tariff else 0,
            _stars_amount(tariff) if tariff else 0,
            tariff['duration_days'] if tariff else None
        ))
        payment_id = cursor.lastrowid
        
        # Step 2: generate order_id from post ID (base62)
        # Add the prefix '00' to avoid conflicts with external IDs
        order_id = "00" + _int_to_base62(payment_id)
        
        # Step 3: update order_id
        conn.execute("""
            UPDATE payments SET order_id = ? WHERE id = ?
        """, (order_id, payment_id))
        
        logger.info(f"Создан pending order: {order_id} (id={payment_id}, user={user_id}, type={payment_type})")
        return payment_id, order_id

def create_paid_order_external(
    order_id: str,
    user_id: int,
    tariff_id: int,
    payment_type: str,
    amount_cents: int,
    amount_stars: int,
    period_days: int
) -> bool:
    """
    Creates an immediately paid order (for external payments).
    
    Used when payment came from outside (without a prior pending order).
    
    Args:
        order_id: External order ID
        user_id: User ID
        tariff_id: Tariff ID
        payment_type: Payment type ('crypto', 'stars')
        amount_cents: Amount in cents
        amount_stars: Amount in stars
        period_days: Validity period
        
    Returns:
        True if successful
    """
    try:
        with get_db() as conn:
            conn.execute("""
                INSERT INTO payments 
                (user_id, tariff_id, order_id, payment_type, vpn_key_id, 
                 amount_cents, amount_stars, period_days, status, paid_at, created_at)
                VALUES (?, ?, ?, ?, NULL, ?, ?, ?, 'pending', NULL, CURRENT_TIMESTAMP)
            """, (
                user_id, tariff_id, order_id, payment_type,
                amount_cents, amount_stars, period_days
            ))
            logger.info(f"Создан external pending order: {order_id} (user={user_id})")
            return True
    except Exception as e:
        logger.error(f"Ошибка создания external order {order_id}: {e}")
        return False


def get_pending_cards_orders_for_reconcile(
    *,
    min_age_seconds: int = 120,
    max_age_seconds: int = 72 * 3600,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """Pending-заказы Telegram Payments («cards») для фоновой сверки с ЮKassa.

    Telegram иногда не присылает боту successful_payment — тогда заказ висит
    «pending», хотя деньги в ЮKassa уже списаны. Сверка берёт только заказы с
    известным временем создания (created_at), старше min_age_seconds (чтобы не
    обогнать обычное подтверждение от Telegram) и не старше max_age_seconds.
    Возвращает от новых к старым: при нескольких попытках оплаты платёж должен
    привязаться к последнему заказу.
    """
    try:
        with get_db() as conn:
            rows = conn.execute(
                """
                SELECT p.*, u.telegram_id AS user_telegram_id
                FROM payments p
                JOIN users u ON u.id = p.user_id
                WHERE p.payment_type = 'cards'
                  AND p.status = 'pending'
                  AND COALESCE(p.amount_cents, 0) > 0
                  AND p.created_at IS NOT NULL
                  AND p.created_at <= datetime('now', ?)
                  AND p.created_at >= datetime('now', ?)
                ORDER BY p.created_at DESC, p.id DESC
                LIMIT ?
                """,
                (f"-{int(min_age_seconds)} seconds", f"-{int(max_age_seconds)} seconds", int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"Ошибка выборки pending cards-заказов для сверки: {e}")
        return []


def get_pending_cards_orders_for_user(
    telegram_id: int,
    *,
    max_age_seconds: int = 72 * 3600,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """Pending-заказы Telegram Payments («cards») конкретного клиента.

    Используется AI-помощником при проверке «оплатил, а ключ не пришёл».
    В отличие от общей сверки, свежие заказы тоже берутся — помощник
    проверяет по просьбе клиента сразу, не дожидаясь 2 минут.
    """
    try:
        with get_db() as conn:
            rows = conn.execute(
                """
                SELECT p.*, u.telegram_id AS user_telegram_id
                FROM payments p
                JOIN users u ON u.id = p.user_id
                WHERE u.telegram_id = ?
                  AND p.payment_type = 'cards'
                  AND p.status = 'pending'
                  AND COALESCE(p.amount_cents, 0) > 0
                  AND p.created_at IS NOT NULL
                  AND p.created_at >= datetime('now', ?)
                ORDER BY p.created_at DESC, p.id DESC
                LIMIT ?
                """,
                (int(telegram_id), f"-{int(max_age_seconds)} seconds", int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"Ошибка выборки pending cards-заказов пользователя: {e}")
        return []


def cancel_stale_cards_orders(*, max_age_seconds: int = 14 * 24 * 3600) -> int:
    """Отменяет давние pending-заказы Telegram Payments («cards»).

    Сверка ищет оплату в ЮKassa за 14 дней; если за это время платёж так и не
    нашёлся, держать заказ «pending» бессмысленно — он засоряет отчёты и
    админку. Заказы без created_at (до миграции 183) не трогаем: по ним нельзя
    судить о возрасте.
    """
    try:
        with get_db() as conn:
            cursor = conn.execute(
                """
                UPDATE payments SET status = 'canceled'
                WHERE payment_type = 'cards'
                  AND status = 'pending'
                  AND created_at IS NOT NULL
                  AND created_at < datetime('now', ?)
                """,
                (f"-{int(max_age_seconds)} seconds",),
            )
            return int(cursor.rowcount or 0)
    except Exception as e:
        logger.error(f"Ошибка отмены давних pending cards-заказов: {e}")
        return 0


def cancel_stale_pending_orders(*, max_age_seconds: int = 7 * 24 * 3600) -> int:
    """Отменяет давние pending-заказы (кроме cards — у них своя сверка 14 дней).

    Брошенные заказы старше 7 дней засоряют отчёты и админку. Если оплата по
    такому заказу всё же придёт позже, обработка позднего платежа
    (_handle_late_payment) всё равно зачислит её. Заказы без created_at
    (до миграции 183) не трогаем.
    """
    try:
        with get_db() as conn:
            cursor = conn.execute(
                """
                UPDATE payments SET status = 'canceled'
                WHERE status = 'pending'
                  AND COALESCE(payment_type, '') != 'cards'
                  AND created_at IS NOT NULL
                  AND created_at < datetime('now', ?)
                """,
                (f"-{int(max_age_seconds)} seconds",),
            )
            return int(cursor.rowcount or 0)
    except Exception as e:
        logger.error(f"Ошибка отмены давних pending-заказов: {e}")
        return 0


def mark_app_client(user_id: int, order_id: Optional[str] = None) -> None:
    """Запоминает, что клиент (и этот платёж) пришёл из приложения."""
    with get_db() as conn:
        conn.execute("UPDATE users SET from_app = 1 WHERE id = ?", (user_id,))
        if order_id:
            conn.execute("UPDATE payments SET from_app = 1 WHERE order_id = ?", (order_id,))


def find_order_by_order_id(order_id: str) -> Optional[Dict[str, Any]]:
    """
    Finds payment by order_id.
    
    Args:
        order_id: Unique order ID
    
    Returns:
        Dictionary with payment data or None
    """
    with get_db() as conn:
        cursor = conn.execute("""
            SELECT p.*, t.duration_days, t.name as tariff_name
            FROM payments p
            LEFT JOIN tariffs t ON p.tariff_id = t.id
            WHERE p.order_id = ?
        """, (order_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

def complete_order(order_id: str) -> bool:
    """
    Completes the payment: changes the status to 'paid'.
    
    Args:
        order_id: Order ID
    
    Returns:
        True if successful
    """
    with get_db() as conn:
        cursor = conn.execute("""
            UPDATE payments 
            SET status = 'paid', paid_at = CURRENT_TIMESTAMP
            WHERE order_id = ? AND status = 'pending'
        """, (order_id,))
        success = cursor.rowcount > 0
        if success:
            logger.info(f"Order {order_id} завершён (paid)")
        return success


def reopen_paid_order(order_id: str) -> bool:
    """Returns an API order to pending when fulfillment failed after settlement."""
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE payments
            SET status = 'pending', paid_at = NULL
            WHERE order_id = ? AND status = 'paid'
            """,
            (str(order_id),),
        )
        if cursor.rowcount > 0:
            logger.warning("Order %s reopened after fulfillment failure", order_id)
            return True
        return False


def save_payment_balance_deduction(order_id: str, amount_cents: int) -> bool:
    """Persists the internal-balance part that must be debited after settlement."""
    amount = max(0, int(amount_cents or 0))
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE payments SET balance_deduct_cents = ? WHERE order_id = ?",
            (amount, str(order_id)),
        )
        return cursor.rowcount > 0


def cancel_pending_order(order_id: str) -> bool:
    """Marks a provider-canceled pending order, releases its promo reservation
    and (v1.195) returns the balance reserved for a partial payment."""
    canceled = False
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE payments
            SET status = 'canceled'
            WHERE order_id = ? AND status = 'pending'
            """,
            (str(order_id),),
        )
        if cursor.rowcount > 0:
            conn.execute(
                """
                UPDATE promo_redemptions
                SET status = 'canceled'
                WHERE order_id = ? AND status = 'reserved'
                """,
                (str(order_id),),
            )
            canceled = True
    if canceled:
        try:
            from bot.services.balance_reserve import release_balance_reservation
            release_balance_reservation(str(order_id))
        except Exception as release_err:
            logger.error("Не удалось вернуть резерв баланса по заказу %s: %s", order_id, release_err)
    return canceled


def save_telegram_charge_id(order_id: str, charge_id: str) -> bool:
    """v1.195: запоминает идентификатор платежа Telegram (первый; не перезаписывает)."""
    if not charge_id:
        return False
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE payments SET telegram_charge_id = ? WHERE order_id = ? AND telegram_charge_id IS NULL",
            (str(charge_id), str(order_id)),
        )
        return cursor.rowcount > 0


def get_telegram_charge_info(order_id: str):
    """v1.195: данные для возврата звёзд по заказу или None."""
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT p.order_id, p.status, p.payment_type, p.telegram_charge_id, p.amount_stars,
                   p.final_amount_stars, u.telegram_id AS telegram_id
            FROM payments p LEFT JOIN users u ON u.id = p.user_id
            WHERE p.order_id = ?
            """,
            (str(order_id),),
        ).fetchone()
        return dict(row) if row else None

def update_order_tariff(order_id: str, tariff_id: int, payment_type: Optional[str] = None,
                        telegram_id: Optional[int] = None) -> bool:
    """
    Updates the tariff and amounts in the order.
    
    Args:
        order_id: Order ID
        tariff_id: ID of the new tariff
        payment_type: Payment type (optional)
    
    Returns:
        True if successful
    """
    tariff = get_tariff_by_id(tariff_id)
    if not tariff:
        return False

    from bot.services.cdn import is_cdn_tariff
    if is_cdn_tariff(tariff_id):
        with get_db() as _conn:
            _o = _conn.execute("SELECT vpn_key_id FROM payments WHERE order_id = ?", (order_id,)).fetchone()
        if not _o or not _o['vpn_key_id']:
            return False

    with get_db() as conn:
        # v1.194: менять можно только ожидающий заказ и только владельцу
        sql = (
            "UPDATE payments SET tariff_id = ?, amount_cents = ?, amount_stars = ?, "
            "period_days = ?, payment_type = COALESCE(?, payment_type), "
            "final_amount_cents = NULL, final_amount_stars = NULL "
            "WHERE order_id = ? AND status = 'pending'"
        )
        params = [tariff_id, tariff['price_cents'], _stars_amount(tariff),
                  tariff['duration_days'], payment_type, order_id]
        if telegram_id is not None:
            sql += " AND user_id = (SELECT id FROM users WHERE telegram_id = ?)"
            params.append(telegram_id)
        cursor = conn.execute(sql, params)
        success = cursor.rowcount > 0
        if success:
            logger.info(f"Order {order_id} обновлен на тариф {tariff_id} (тип: {payment_type})")
        return success

def update_payment_type(order_id: str, payment_type: str) -> bool:
    """
    Updates the payment type in the order.
    
    Args:
        order_id: Order ID
        payment_type: New payment type ('crypto', 'stars')
        
    Returns:
        True if successful
    """
    with get_db() as conn:
        cursor = conn.execute("""
            UPDATE payments 
            SET payment_type = ?
            WHERE order_id = ?
        """, (payment_type, order_id))
        success = cursor.rowcount > 0
        if success:
             logger.info(f"Order {order_id} тип оплаты обновлен на {payment_type}")
        return success

def update_payment_key_id(order_id: str, vpn_key_id: int) -> bool:
    """
    Links the created VPN key to the payment.
    
    Args:
        order_id: Order ID
        vpn_key_id: Key ID
    
    Returns:
        True if successful
    """
    with get_db() as conn:
        cursor = conn.execute("""
            UPDATE payments 
            SET vpn_key_id = ?
            WHERE order_id = ?
        """, (vpn_key_id, order_id))
        return cursor.rowcount > 0

def is_order_already_paid(order_id: str) -> bool:
    """
    Checks whether the order has already been paid.
    
    Args:
        order_id: Order ID
    
    Returns:
        True if status = 'paid'
    """
    with get_db() as conn:
        cursor = conn.execute(
            "SELECT status FROM payments WHERE order_id = ?",
            (order_id,)
        )
        row = cursor.fetchone()
        return row and row['status'] == 'paid'

def get_key_payments_history(key_id: int) -> List[Dict[str, Any]]:
    """
    Retrieves payment history by key.
    
    Args:
        key_id: Key ID
    
    Returns:
        List of payments with tariff names
    """
    with get_db() as conn:
        from database.db_business_operations import create_business_operation_tables, get_key_operation_history

        create_business_operation_tables(conn)
        cursor = conn.execute("""
            SELECT p.*, t.name as tariff_name, t.price_rub, 'payment' AS history_type
            FROM payments p
            LEFT JOIN tariffs t ON p.tariff_id = t.id
            WHERE p.vpn_key_id = ? AND p.status = 'paid'
            ORDER BY p.paid_at DESC
        """, (key_id,))
        rows = [dict(row) for row in cursor.fetchall()]
    rows.extend(get_key_operation_history(key_id))
    return _sort_key_history_rows(rows)


def _sort_key_history_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(rows, key=lambda row: str(row.get('paid_at') or ''), reverse=True)

def get_referral_levels() -> List[Dict[str, Any]]:
    """
    Get all levels of the referral system.
    
    Returns:
        List [{level_number, percent, enabled}, ...]
    """
    with get_db() as conn:
        cursor = conn.execute(
            "SELECT level_number, percent, enabled FROM referral_levels ORDER BY level_number"
        )
        return [dict(row) for row in cursor.fetchall()]

def get_active_referral_levels() -> List[tuple]:
    """
    Get only included levels.
    
    Returns:
        List of tuples [(level_num, percent), ...]
    """
    with get_db() as conn:
        cursor = conn.execute(
            "SELECT level_number, percent FROM referral_levels WHERE enabled = 1 ORDER BY level_number"
        )
        return [(row['level_number'], row['percent']) for row in cursor.fetchall()]

def update_referral_level(level_number: int, percent: int, enabled: bool) -> bool:
    """
    Update the level of the referral system.
    
    Args:
        level_number: Level number (1, 2, 3)
        percent: Percent (1-100)
        enabled: Whether the level is enabled
    
    Returns:
        True if successful
    """
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE referral_levels SET percent = ?, enabled = ? WHERE level_number = ?",
            (percent, 1 if enabled else 0, level_number)
        )
        success = cursor.rowcount > 0
        if success:
            logger.info(f"Уровень {level_number} обновлён: {percent}%, enabled={enabled}")
        return success

def get_referral_stats(user_id: int) -> List[Dict[str, Any]]:
    """
    Statistics on included levels of the referral program.
    
    Args:
        user_id: Internal user ID (referrer)
    
    Returns:
        List [{level, count, total_reward_cents, total_reward_days}, ...]
    """
    with get_db() as conn:
        cursor = conn.execute(
            "SELECT level_number FROM referral_levels WHERE enabled = 1 ORDER BY level_number"
        )
        active_levels = [row['level_number'] for row in cursor.fetchall()]
        if not active_levels:
            return []

        cursor = conn.execute("""
            SELECT 
                level,
                COUNT(*) as paying_count,
                COALESCE(SUM(total_reward_cents), 0) as total_reward_cents,
                COALESCE(SUM(total_reward_days), 0) as total_reward_days
            FROM referral_stats
            WHERE referrer_id = ?
            GROUP BY level
            ORDER BY level
        """, (user_id,))
        rewards = {row['level']: dict(row) for row in cursor.fetchall()}
        
        # Total number of invitees by level
        # We use recursive CTE (WITH RECURSIVE) to obtain a referral tree
        cursor = conn.execute("""
            WITH RECURSIVE referral_tree(id, level) AS (
                SELECT id, 1 
                FROM users 
                WHERE referred_by = ?
                UNION ALL
                SELECT u.id, rt.level + 1 
                FROM users u
                JOIN referral_tree rt ON u.referred_by = rt.id
                WHERE rt.level < 10
            )
            SELECT level, COUNT(*) as total_count 
            FROM referral_tree 
            WHERE level <= 3
            GROUP BY level
        """, (user_id,))
        counts = {row['level']: row['total_count'] for row in cursor.fetchall()}
        
        result = []
        for level in active_levels:
            rew = rewards.get(level, {
                'level': level,
                'paying_count': 0,
                'total_reward_cents': 0,
                'total_reward_days': 0
            })
            # Replace 'count' with 'total_count' to show all invitees
            rew['count'] = counts.get(level, 0)
            result.append(rew)
            
        return result

def update_referral_stat(
    referrer_id: int, 
    referral_id: int, 
    level: int, 
    reward_cents: int, 
    reward_days: int
) -> bool:
    """
    Update referral statistics (INSERT ON CONFLICT DO UPDATE).
    
    Args:
        referrer_id: Referrer ID
        referral_id: Referral ID
        level: Level (1, 2, 3)
        reward_cents: Reward in kopecks
        reward_days: Reward in days
    
    Returns:
        True if successful
    """
    with get_db() as conn:
        conn.execute("""
            INSERT INTO referral_stats (referrer_id, referral_id, level, total_payments_count, total_reward_cents, total_reward_days)
            VALUES (?, ?, ?, 1, ?, ?)
            ON CONFLICT(referrer_id, referral_id, level) DO UPDATE SET
                total_payments_count = total_payments_count + 1,
                total_reward_cents = total_reward_cents + excluded.total_reward_cents,
                total_reward_days = total_reward_days + excluded.total_reward_days
        """, (referrer_id, referral_id, level, reward_cents, reward_days))
        return True

def is_referral_enabled() -> bool:
    """Is the referral system enabled?

    v1.167: без лицензии на referral_system система выключена целиком —
    привязка по ссылке, начисление наград и Mini App, а не только кнопка."""
    if get_setting('referral_enabled', '0') != '1':
        return False
    from bot.services.license import is_feature_available
    return is_feature_available("referral_system")

def get_referral_reward_type() -> str:
    """Accrual type: 'days' or 'balance'."""
    return get_setting('referral_reward_type', 'days')

def get_referral_conditions_text() -> str:
    """Text of the terms and conditions of the referral program."""
    return get_setting('referral_conditions_text', '')

def parse_referral_notification_levels(raw: Optional[str]) -> List[int]:
    """
    Parses CSV of referral notification levels.

    Valid values: 1, 2, 3. Empty or invalid value
    is treated as the default first level.
    """
    value = (raw or '').strip()
    if not value:
        return [1]

    result = []
    for part in value.split(','):
        part = part.strip()
        if not part.isdigit():
            return [1]
        level = int(part)
        if level not in (1, 2, 3):
            return [1]
        if level not in result:
            result.append(level)

    return result or [1]

def get_referral_notification_levels() -> List[int]:
    """Levels at which the referral manager receives hidden notifications."""
    return parse_referral_notification_levels(
        get_setting('referral_notification_levels', '1')
    )

def is_referral_new_ref_notifications_enabled() -> bool:
    """Are hidden notifications about new referrals enabled?"""
    return get_setting('referral_new_ref_notifications_enabled', '0') == '1'

def is_referral_purchase_notifications_enabled() -> bool:
    """Are hidden notifications enabled for referral purchases?"""
    return get_setting('referral_purchase_notifications_enabled', '0') == '1'

def get_referral_new_ref_notification_text() -> str:
    """The text of the hidden notification about a new referral."""
    return get_setting(
        'referral_new_ref_notification_text',
        DEFAULT_REFERRAL_NEW_REF_NOTIFICATION_TEXT,
    ) or DEFAULT_REFERRAL_NEW_REF_NOTIFICATION_TEXT

def get_referral_purchase_notification_text() -> str:
    """The text of the hidden referral purchase notification."""
    return get_setting(
        'referral_purchase_notification_text',
        DEFAULT_REFERRAL_PURCHASE_NOTIFICATION_TEXT,
    ) or DEFAULT_REFERRAL_PURCHASE_NOTIFICATION_TEXT

def get_referral_notification_settings() -> Dict[str, Any]:
    """Current state of hidden referral notifications for read-only output."""
    return {
        'new_ref_enabled': is_referral_new_ref_notifications_enabled(),
        'new_ref_text_set': bool(get_referral_new_ref_notification_text().strip()),
        'purchase_enabled': is_referral_purchase_notifications_enabled(),
        'purchase_text_set': bool(get_referral_purchase_notification_text().strip()),
        'levels': get_referral_notification_levels(),
    }

def update_referral_setting(key: str, value: str) -> bool:
    """
    Update the referral system settings.
    
    Args:
        key: Setting key
        value: Value
    
    Returns:
        True if successful
    """
    set_setting(key, value)
    return True


# ============================================================================
# ANONYMOUS PURCHASES — покупка через публичную страницу без Telegram,
# с последующей привязкой купленного ключа к аккаунту через код.
# ============================================================================

def _generate_claim_code() -> str:
    """Генерирует случайный, легко читаемый код привязки (без похожих
    символов вроде O/0, I/1), формат XXXX-XXXX."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # без O,0,I,1
    part1 = "".join(secrets.choice(alphabet) for _ in range(4))
    part2 = "".join(secrets.choice(alphabet) for _ in range(4))
    return f"{part1}-{part2}"


def create_anonymous_purchase(
    order_id: str,
    tariff_id: int,
    renewal_of_key_id: Optional[int] = None,
    from_app: bool = False,
    platform: str = 'web',
) -> str:
    """Создаёт запись анонимной покупки и возвращает сгенерированный код
    привязки. Если renewal_of_key_id указан — это продление существующего
    ключа (личный кабинет), а не выпуск нового. from_app — заказ пришёл из
    мобильного приложения (заголовок X-Eclipse-App на запросе, который
    СОЗДАЛ заказ); platform — конкретная платформа (web/android/android_tv/
    windows/ios/app) для раздельной статистики."""
    claim_code = _generate_claim_code()
    platform = (platform or 'web').strip().lower() or 'web'
    with get_db() as conn:
        # На случай крайне маловероятного совпадения — пробуем несколько раз
        for _ in range(5):
            try:
                conn.execute(
                    """INSERT INTO anonymous_purchases
                       (order_id, tariff_id, claim_code, status, renewal_of_key_id, from_app, platform)
                       VALUES (?, ?, ?, 'pending', ?, ?, ?)""",
                    (order_id, tariff_id, claim_code, renewal_of_key_id, int(bool(from_app)), platform),
                )
                return claim_code
            except sqlite3.IntegrityError:
                claim_code = _generate_claim_code()
        raise RuntimeError("Не удалось сгенерировать уникальный код привязки")


def mark_anonymous_purchase_paid(order_id: str, yookassa_payment_id: str) -> bool:
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE anonymous_purchases SET status = 'paid', yookassa_payment_id = ? WHERE order_id = ? AND status = 'pending'",
            (yookassa_payment_id, order_id),
        )
        return cursor.rowcount > 0


def reopen_anonymous_purchase(order_id: str) -> bool:
    """Возвращает оплаченное, но не оформленное ПРОДЛЕНИЕ в ожидание — чтобы опрос
    страницы или автопроверка оформили его повторно (ключ при этом не выдавался)."""
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE anonymous_purchases SET status = 'pending' "
            "WHERE order_id = ? AND status = 'paid' AND renewal_of_key_id IS NOT NULL",
            (order_id,),
        )
        return cursor.rowcount > 0


def save_anonymous_purchase_payment_id(order_id: str, yookassa_payment_id: str) -> bool:
    """Сохраняет yookassa_payment_id сразу после создания платежа, ещё до
    подтверждения оплаты — чтобы /pay/check мог найти, что проверять."""
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE anonymous_purchases SET yookassa_payment_id = ? WHERE order_id = ?",
            (yookassa_payment_id, order_id),
        )
        return cursor.rowcount > 0


def save_anonymous_purchase_provisioning(order_id: str, vpn_key_id: int, sub_url: Optional[str], placeholder_user_id: int) -> bool:
    """Сохраняет результат провижининга (реально созданный ключ) для
    анонимной покупки сразу после успешной оплаты."""
    with get_db() as conn:
        cursor = conn.execute(
            """UPDATE anonymous_purchases
               SET vpn_key_id = ?, sub_url = ?, placeholder_user_id = ?
               WHERE order_id = ?""",
            (vpn_key_id, sub_url, placeholder_user_id, order_id),
        )
        return cursor.rowcount > 0


def reassign_vpn_key_owner(key_id: int, new_user_id: int) -> bool:
    """Перепривязывает ключ к другому владельцу (внутренний user_id) —
    используется при claim'е анонимной покупки: панель 3x-ui не трогаем
    (это не влияет на работу бота), меняем владельца только в нашей базе."""
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE vpn_keys SET user_id = ? WHERE id = ?",
            (new_user_id, key_id),
        )
        return cursor.rowcount > 0


def find_anonymous_purchase_by_yookassa_id(yookassa_payment_id: str) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM anonymous_purchases WHERE yookassa_payment_id = ?", (yookassa_payment_id,)
        ).fetchone()
        return dict(row) if row else None


def get_anonymous_purchase_by_order_id(order_id: str) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM anonymous_purchases WHERE order_id = ?", (order_id,)
        ).fetchone()
        return dict(row) if row else None


def get_user_payment_history(user_id: int, limit: int = 50) -> List[Dict[str, Any]]:
    """История денег клиента для приложения, новые сверху: движения баланса плюс оплаты
    картой/СБП. Оплаты с баланса берутся только из balance_operations, иначе задвоятся;
    пополнение — тоже: в payments у него нет ни тарифа, ни ключа."""
    with get_db() as conn:
        paid = conn.execute(
            """
            SELECT p.paid_at AS at, p.final_amount_cents AS cents, t.name AS tariff_name
            FROM payments p LEFT JOIN tariffs t ON t.id = p.tariff_id
            WHERE p.user_id = ? AND p.status = 'paid' AND p.payment_type != 'balance'
              AND (p.tariff_id IS NOT NULL OR p.vpn_key_id IS NOT NULL)
            ORDER BY p.paid_at DESC LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        operations = conn.execute(
            """
            SELECT created_at AS at, delta_cents, source, reason
            FROM balance_operations WHERE user_id = ?
            ORDER BY created_at DESC LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
    items = [
        {"at": str(r["at"] or ""), "cents": -int(r["cents"] or 0),
         "title": f"Оплата тарифа «{r['tariff_name']}»" if r["tariff_name"] else "Оплата подписки"}
        for r in paid
    ]
    for r in operations:
        delta = int(r["delta_cents"] or 0)
        if r["source"] == "topup":
            title = "Пополнение баланса"
        else:
            title = r["reason"] or ("Зачисление на баланс" if delta > 0 else "Оплата с баланса")
        items.append({"at": str(r["at"] or ""), "cents": delta, "title": title})
    items.sort(key=lambda i: i["at"], reverse=True)
    return items[:limit]


def get_abandoned_anonymous_purchases(min_age_seconds: int = 90, max_age_seconds: int = 7200, limit: int = 20) -> list:
    """Сайтовые заказы, которые остались 'pending' спустя какое-то время
    после создания — клиент мог закрыть вкладку браузера ДО того, как
    быстрая проверка на самой странице успела подтвердить оплату (у
    неё всего несколько попыток за секунды). Подстраховка на случай
    именно такой ситуации — фоновая пересверка раз в минуту-две."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM anonymous_purchases
            WHERE status = 'pending'
              AND yookassa_payment_id IS NOT NULL
              AND created_at <= datetime('now', ? || ' seconds')
              AND created_at >= datetime('now', ? || ' seconds')
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (f"-{min_age_seconds}", f"-{max_age_seconds}", limit),
        ).fetchall()
        return [dict(r) for r in rows]


def get_anonymous_purchase_by_claim_code(claim_code: str) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM anonymous_purchases WHERE claim_code = ?",
            (claim_code.strip().upper(),),
        ).fetchone()
        return dict(row) if row else None


def mark_anonymous_purchase_claimed(claim_code: str, telegram_id: int, vpn_key_id: int) -> bool:
    with get_db() as conn:
        cursor = conn.execute(
            """UPDATE anonymous_purchases
               SET status = 'claimed', claimed_by_telegram_id = ?, claimed_vpn_key_id = ?, claimed_at = CURRENT_TIMESTAMP
               WHERE claim_code = ? AND status = 'paid'""",
            (telegram_id, vpn_key_id, claim_code.strip().upper()),
        )
        return cursor.rowcount > 0



def get_last_real_payment() -> Optional[Dict[str, Any]]:
    """Последняя настоящая оплата (не пробный период и не бесплатный промокод) с данными плательщика."""
    with get_db() as conn:
        row = conn.execute("""
            SELECT p.*, u.first_name, u.last_name, u.username, u.telegram_id
            FROM payments p LEFT JOIN users u ON u.id = p.user_id
            WHERE p.status = 'paid'
              AND COALESCE(p.payment_type, '') NOT IN ('trial', 'promo_free')
              AND (COALESCE(p.final_amount_cents, 0) > 0 OR COALESCE(p.final_amount_stars, 0) > 0)
            ORDER BY p.paid_at DESC, p.id DESC LIMIT 1
        """).fetchone()
        return dict(row) if row else None
