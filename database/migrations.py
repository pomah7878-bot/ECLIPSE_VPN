"""
Database migration system.

Migrations are applied automatically when the bot is launched.
Each migration has a unique version number.

INITIAL_VERSION — the version on which migrations were compressed.
All migrations prior to this version are included in migration_initial().
New incremental migrations are added to the MIGRATIONS dictionary.
"""
import sqlite3
import logging
import json
from .connection import get_db

logger = logging.getLogger(__name__)


def _add_column(conn: sqlite3.Connection, table: str, column_def: str) -> None:
    """
    Adds a column to the table, ignoring the error if the column already exists.
    Used in migrations to idempotently add columns.
    """
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column_def}")
    except sqlite3.OperationalError as e:
        if "duplicate column name" in str(e):
            logger.info(f"Колонка {column_def.split()[0]} уже существует в {table} — пропускаем")
        else:
            raise


# The version on which the compression was performed (migration_initial creates a database of this version)
INITIAL_VERSION = 73

# Current version of the database schema (incremented when new migrations are added)
LATEST_VERSION = 183

DEFAULT_BROADCAST_STYLE_PROFILE = {
    "schema_version": 1,
    "tone": "friendly_professional",
    "address": "polite_you",
    "emoji_level": "medium",
    "length": "compact",
    "headline": "emoji_bold",
    "paragraphs": "short",
    "cta": "direct_calm",
    "use_lists": True,
    "custom_instructions": "",
}


def _my_keys_item_template() -> str:
    """Hidden default of one key format on the “My Keys” page."""
    return (
        "%ключ_статус%<b>%ключ_имя%</b> - %ключ_трафик% - до %ключ_дата_окончания%\n"
        "     📍%ключ_сервер% - %ключ_инбаунд% (%ключ_протокол%)"
    )


def _my_keys_page_text() -> str:
    """Default text of the key list page."""
    return (
        "🔑 <b>Мои ключи</b>\n\n"
        "%список_ключей%\n\n"
        "Выберите ключ для управления:"
    )


def _my_keys_page_buttons() -> str:
    """Default buttons on the key list page. "На главную" здесь
    отсутствует специально — добавляется программно САМОЙ ПОСЛЕДНЕЙ (после
    "Управлять на сайте", если она есть) в _render_my_keys_page, чтобы
    навигация всегда оставалась внизу списка, а не посередине."""
    return json.dumps([], ensure_ascii=False)


def _custom_profile_page_text() -> str:
    """Default custom page for your personal account."""
    return (
        "👤 <b>Личный кабинет</b>\n\n"
        "%профиль%\n\n"
        "━━━━━━━━━━━━━━━\n"
        "%ключи_сводка%"
    )


def _custom_profile_page_buttons() -> str:
    """Default buttons on the personal account page."""
    return json.dumps([
        {"id": "btn_profile_my_keys", "label": "🔑 Мои ключи", "color": "secondary", "row": 0, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_my_keys"},
        {"id": "btn_profile_buy", "label": "💳 Купить ключ", "color": "secondary", "row": 0, "col": 1, "is_hidden": False, "action_type": "internal", "action_value": "cmd_buy"},
        {"id": "btn_profile_referral", "label": "🔗 Реферальная система", "color": "secondary", "row": 1, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_referral"},
        {"id": "btn_profile_show_id", "label": "🆔 Мой ID", "color": "secondary", "row": 1, "col": 1, "is_hidden": False, "action_type": "internal", "action_value": "cmd_show_id"},
        {"id": "btn_profile_help", "label": "❓ Справка", "color": "secondary", "row": 2, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_help"},
        {"id": "btn_profile_back_main", "label": "🈴 На главную", "color": "secondary", "row": 3, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_back_main"},
    ], ensure_ascii=False)


def _my_keys_empty_page_text() -> str:
    """Default text of the empty “My Keys” page."""
    return (
        "🔑 <b>Мои ключи</b>\n\n"
        "У вас пока нет VPN-ключей.\n\n"
        "Нажмите «Купить ключ», чтобы приобрести доступ! 🚀"
    )


def _my_keys_empty_page_buttons() -> str:
    """Default buttons on the empty “My Keys” page."""
    return json.dumps([
        {"id": "btn_buy_key",   "label": "💳 Купить ключ", "color": "secondary", "row": 0, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_buy"},
        {"id": "btn_back_main", "label": "🈴 На главную", "color": "secondary", "row": 1, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_back_main"},
    ], ensure_ascii=False)


def _renew_payment_page_text() -> str:
    """Default text on the payment method selection page for renewal."""
    return (
        "💳 <b>Продление ключа</b>\n\n"
        "🔑 Ключ: <b>%ключ_имя%</b>\n\n"
        "Выберите способ оплаты:"
    )


def _renew_payment_page_buttons() -> str:
    """Default buttons on the page for selecting a payment method when renewing."""
    return json.dumps([
        {"id": "btn_renew_enter_promo", "label": "🎟 Ввести промокод",            "color": "secondary", "row": 0, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_renew_pay_crypto",  "label": "🪙 Оплатить USDT",              "color": "secondary", "row": 1, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_renew_pay_stars",   "label": "⭐ Оплатить звёздами",          "color": "secondary", "row": 2, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_renew_pay_cards",   "label": "💳 Оплатить картой",                "color": "secondary", "row": 3, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_renew_pay_qr",      "label": "🏦 Оплатить по СБП",                     "color": "secondary", "row": 4, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_renew_pay_wata",    "label": "🌊 WATA",                       "color": "secondary", "row": 5, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_renew_pay_platega", "label": "💸 Platega",                    "color": "secondary", "row": 6, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_renew_pay_cardlink", "label": "🔗 Cardlink",                  "color": "secondary", "row": 7, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_renew_pay_demo",    "label": "🏦 Демо оплата (РФ карта)",     "color": "secondary", "row": 8, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_renew_pay_balance", "label": "💎 Использовать баланс",        "color": "secondary", "row": 9, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_renew_back",        "label": "⬅️ Назад",                     "color": "secondary", "row": 10, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_back_main",         "label": "🈴 На главную",                "color": "secondary", "row": 10, "col": 1, "is_hidden": False, "action_type": "internal", "action_value": "cmd_back_main"},
    ], ensure_ascii=False)


def _qr_payment_page_text() -> str:
    """Default text of the QR payment technical page."""
    return (
        "%платеж_провайдер%\n\n"
        "%платеж_ключ_строка%"
        "💳 <b>Тариф:</b> %платеж_тариф%\n"
        "💰 <b>Сумма:</b> %платеж_сумма%\n"
        "⏳ <b>%платеж_срок_тип%:</b> %платеж_срок%\n"
        "%платеж_скидка_строка%"
        "\n%платеж_инструкция%\n\n"
        "<i>%платеж_подсказка%</i>"
    )


def _crypto_payment_page_text() -> str:
    """Default text of the transition screen to crypto-payment."""
    return (
        "%платеж_провайдер%\n\n"
        "%платеж_ключ_строка%"
        "💳 <b>Тариф:</b> %платеж_тариф%\n"
        "💰 <b>Сумма к оплате:</b> %платеж_сумма%\n"
        "%платеж_скидка_строка%"
        "\n%платеж_инструкция%"
    )


def _balance_payment_page_text() -> str:
    """Default text of the balance payment screen."""
    return (
        "💳 <b>Оплата тарифа «%платеж_тариф%»</b>\n\n"
        "💰 Сумма: %платеж_сумма%\n"
        "%платеж_скидка_строка%"
        "💎 Ваш баланс: %платеж_баланс%\n\n"
        "✅ С баланса будет списано: %платеж_списание_баланса%\n"
        "💳 К оплате: %платеж_остаток_к_оплате%"
        "%платеж_доплата_подсказка%"
    )


def _demo_payment_page_text() -> str:
    """Default text of the payment demo screen."""
    return (
        "%платеж_провайдер%\n\n"
        "%платеж_инструкция%\n\n"
        "%платеж_ключ_строка%"
        "📦 <b>Тариф:</b> %платеж_тариф%\n"
        "📅 <b>%платеж_срок_тип%:</b> %платеж_срок%\n"
        "💰 <b>Сумма:</b> %платеж_сумма%\n\n"
        "<i>%платеж_подсказка%</i>"
    )


def _payment_tariff_select_page_text() -> str:
    """Default text of the payment tariff selection screen."""
    return (
        "%платеж_провайдер%\n\n"
        "%платеж_ключ_строка%"
        "%платеж_инструкция%"
        "%платеж_подсказка%"
    )


def _payment_status_page_text() -> str:
    """Default text of the payment status screen."""
    return (
        "%платеж_провайдер%\n\n"
        "%платеж_инструкция%"
        "%платеж_подсказка%"
    )


def _support_start_page_text() -> str:
    """Default login text for built-in support."""
    return (
        "%поддержка_заголовок%\n\n"
        "%поддержка_инструкция%"
    )


def _support_status_page_text() -> str:
    """Default text of the result of a support request."""
    return (
        "%поддержка_статус_заголовок%\n\n"
        "%поддержка_статус_текст%"
    )


def _promo_enter_page_text() -> str:
    """Default text for entering a promotional code or coupon."""
    return (
        "🎟 <b>Промокод</b>\n\n"
        "Отправьте промокод или одноразовый купон одним сообщением.\n\n"
        "Ручной ввод заменит промокод, который мог быть сохранён по промо-ссылке."
    )


def _promo_status_page_text() -> str:
    """Default text of the result of processing a promotional code or coupon."""
    return (
        "%промо_статус_заголовок%\n\n"
        "%промо_статус_текст%"
    )


def _key_status_page_text() -> str:
    """Default text of the key operation status."""
    return (
        "%ключ_статус_заголовок%\n\n"
        "%ключ_статус_текст%"
    )


def _show_id_page_text() -> str:
    """Default text of the Telegram ID page."""
    return (
        "🆔 <b>Ваш Telegram ID</b>\n\n"
        "<code>%telegram_id%</code>"
    )


def _prepayment_unavailable_page_text() -> str:
    """Page defaults when purchase methods are not available."""
    return (
        "💳 <b>Купить ключ</b>\n\n"
        "😔 К сожалению, сейчас оплата недоступна.\n\n"
        "Попробуйте позже или обратитесь в поддержку."
    )


def _access_blocked_page_text() -> str:
    """Blocked access page default."""
    return (
        "⛔ <b>Доступ заблокирован</b>\n\n"
        "Ваш аккаунт заблокирован. Обратитесь в поддержку."
    )


def _empty_page_buttons() -> str:
    """Default without page buttons."""
    return '[]'


def _home_only_page_buttons() -> str:
    """Default button to return to home."""
    return json.dumps([
        {"id": "btn_back_main", "label": "🈴 На главную", "color": "secondary", "row": 0, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_back_main"},
    ], ensure_ascii=False)


def _referral_new_ref_notification_text() -> str:
    """Hidden default notification to the referral provider about a new referral."""
    return (
        "👥 <b>Новый реферал</b>\n\n"
        "По вашей ссылке зарегистрировался пользователь.\n\n"
        "👤 Имя: <b>%реферал_имя%</b>\n"
        "🔗 Логин: %реферал_логин%\n"
        "📊 Уровень: <b>%реферальный_уровень%</b>"
    )


def _referral_purchase_notification_text() -> str:
    """Hidden default notification to the referral provider about the purchase of a referral."""
    return (
        "💳 <b>Покупка реферала</b>\n\n"
        "Пользователь <b>%покупатель_имя%</b> (%покупатель_логин%) оплатил тариф.\n\n"
        "🎫 Тариф: <b>%платеж_тариф%</b>\n"
        "💵 Сумма: <b>%платеж_сумма%</b>\n"
        "⏳ Срок: <b>%платеж_срок%</b>\n"
        "🎁 Ваш бонус: <b>%реферальное_вознаграждение%</b>\n"
        "📊 Уровень: <b>%реферальный_уровень%</b>"
    )


def _key_navigation_page_buttons() -> str:
    """Static navigation buttons after key operations."""
    return json.dumps([
        {"id": "btn_help",      "label": "📄 Инструкция", "color": "secondary", "row": 0, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_help"},
        {"id": "btn_my_keys",   "label": "🔑 Мои ключи", "color": "secondary", "row": 0, "col": 1, "is_hidden": False, "action_type": "internal", "action_value": "cmd_my_keys"},
        {"id": "btn_back_main", "label": "🈴 На главную", "color": "secondary", "row": 1, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_back_main"},
    ], ensure_ascii=False)


def _key_details_page_buttons() -> str:
    """Key card buttons: actions and bottom navigation."""
    return json.dumps([
        {"id": "btn_key_show_key",          "label": "📋 Показать ключ",      "color": "secondary", "row": 0, "col": 0, "is_hidden": False, "action_type": "system",   "action_value": None},
        {"id": "btn_key_show_subscription", "label": "📋 Показать подписку", "color": "secondary", "row": 0, "col": 0, "is_hidden": False, "action_type": "system",   "action_value": None},
        {"id": "btn_key_configure",         "label": "⚙️ Настроить",         "color": "secondary", "row": 0, "col": 0, "is_hidden": False, "action_type": "system",   "action_value": None},
        {"id": "btn_key_renew",             "label": "📈 Продлить",          "color": "secondary", "row": 0, "col": 1, "is_hidden": False, "action_type": "system",   "action_value": None},
        {"id": "btn_key_replace",           "label": "🔄 Заменить",          "color": "secondary", "row": 1, "col": 0, "is_hidden": False, "action_type": "system",   "action_value": None},
        {"id": "btn_key_delete",            "label": "🗑 Удалить",           "color": "secondary", "row": 1, "col": 0, "is_hidden": False, "action_type": "system",   "action_value": None},
        {"id": "btn_key_rename",            "label": "✏️ Переименовать",    "color": "secondary", "row": 1, "col": 1, "is_hidden": False, "action_type": "system",   "action_value": None},
        {"id": "btn_key_auto_renew_toggle",  "label": "🔄 Автопродление",     "color": "secondary", "row": 2, "col": 0, "is_hidden": False, "action_type": "system",   "action_value": None},
        {"id": "btn_key_devices",           "label": "📱 Устройства",        "color": "secondary", "row": 2, "col": 1, "is_hidden": False, "action_type": "system",   "action_value": None},
        {"id": "btn_my_keys",               "label": "⬅️ Назад",             "color": "secondary", "row": 3, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_my_keys"},
        {"id": "btn_back_main",             "label": "🈴 На главную",        "color": "secondary", "row": 3, "col": 1, "is_hidden": False, "action_type": "internal", "action_value": "cmd_back_main"},
    ], ensure_ascii=False)


def _renew_payment_unavailable_buttons() -> str:
    """Page buttons when renewal options are not available."""
    return json.dumps([
        {"id": "btn_renew_back", "label": "⬅️ Назад", "color": "secondary", "row": 0, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_back_main",  "label": "🈴 На главную", "color": "secondary", "row": 0, "col": 1, "is_hidden": False, "action_type": "internal", "action_value": "cmd_back_main"},
    ], ensure_ascii=False)


def _key_details_page_text() -> str:
    """Default of a specific key card."""
    return "%ключ_информация%\n%ключ_история_операций%"


def _key_show_unconfigured_page_text() -> str:
    """Default of the page showing a key that has not yet been configured."""
    return (
        "📋 <b>Показать ключ</b>\n\n"
        "⚠️ Ключ ещё не создан на сервере.\n"
        "Обратитесь в поддержку."
    )


def _renew_payment_unavailable_page_text() -> str:
    """Unavailable renewal page default."""
    return (
        "💳 <b>Продление ключа</b>\n\n"
        "😔 Способы оплаты временно недоступны.\n"
        "Попробуйте позже."
    )


def _key_replace_server_select_page_text() -> str:
    """Server selection default for key replacement."""
    return (
        "🔄 <b>Замена ключа</b>\n\n"
        "%экран_данные%\n\n"
        "Выберите сервер:"
    )


def _key_replace_inbound_select_page_text() -> str:
    """Protocol selection default for key replacement."""
    return (
        "🖥️ <b>Выбор протокола</b>\n\n"
        "%экран_данные%\n\n"
        "Выберите протокол:"
    )


def _key_replace_confirm_page_text() -> str:
    """Key replacement confirmation default."""
    return (
        "⚠️ <b>Подтверждение замены</b>\n\n"
        "%замена_ключа_данные%\n\n"
        "Вы уверены?"
    )


def _key_rename_prompt_page_text() -> str:
    """New key name request defaulted."""
    return (
        "✏️ <b>Переименование ключа</b>\n\n"
        "%ключ_переименование_данные%\n\n"
        "Введите новое название для ключа (макс. 30 символов):\n"
        "<i>(Отправьте любой текст)</i>"
    )


def _new_key_server_select_page_text() -> str:
    """Server selection default after payment."""
    return (
        "🎉 <b>Оплата прошла успешно!</b>\n\n"
        "%экран_данные%"
    )


def _new_key_inbound_select_page_text() -> str:
    """Protocol selection default after payment."""
    return (
        "🖥️ <b>Выбор протокола</b>\n\n"
        "%экран_данные%\n\n"
        "Выберите протокол:"
    )


def _new_key_no_servers_page_text() -> str:
    """The page defaults to no servers after payment."""
    return (
        "🎉 <b>Оплата прошла успешно!</b>\n\n"
        "⚠️ К сожалению, сейчас нет доступных серверов.\n"
        "Пожалуйста, свяжитесь с поддержкой."
    )


def _key_runtime_page_defaults() -> dict:
    """Defaults on key pages edited only via /yaa."""
    return {
        'key_details': (_key_details_page_text(), _key_details_page_buttons()),
        'key_show_unconfigured': (_key_show_unconfigured_page_text(), _key_navigation_page_buttons()),
        'renew_payment_unavailable': (_renew_payment_unavailable_page_text(), _renew_payment_unavailable_buttons()),
        'key_replace_server_select': (_key_replace_server_select_page_text(), _empty_page_buttons()),
        'key_replace_inbound_select': (_key_replace_inbound_select_page_text(), _empty_page_buttons()),
        'key_replace_confirm': (_key_replace_confirm_page_text(), _empty_page_buttons()),
        'key_rename_prompt': (_key_rename_prompt_page_text(), _empty_page_buttons()),
        'new_key_server_select': (_new_key_server_select_page_text(), _empty_page_buttons()),
        'new_key_inbound_select': (_new_key_inbound_select_page_text(), _empty_page_buttons()),
        'new_key_no_servers': (_new_key_no_servers_page_text(), _home_only_page_buttons()),
    }


def get_current_version() -> int:
    """
    Gets the current version of the database schema.
    
    Returns:
        int: Version number (0 if version table does not exist)
    """
    with get_db() as conn:
        # Checking the existence of the schema_version table
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
        )
        if not cursor.fetchone():
            return 0
        
        cursor = conn.execute("SELECT version FROM schema_version LIMIT 1")
        row = cursor.fetchone()
        return row["version"] if row else 0


def set_version(conn: sqlite3.Connection, version: int) -> None:
    """
    Sets the database schema version.
    
    Args:
        conn: Connection to the database
        version: Version number
    """
    conn.execute("DELETE FROM schema_version")
    conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))


# ═══════════════════════════════════════════════════════════════════════════════
# Initial migration (v1–v21 compression)
# ═══════════════════════════════════════════════════════════════════════════════

def migration_initial(conn: sqlite3.Connection) -> None:
    """
    Initial migration: creates the complete database schema at version 73.
    
    Called only on new installations (version = 0).
    Condenses v1–v73 migrations into a single function.
    
    Includes all core and feature tables, indexes, settings, editable pages and
    page routes that existed at the v73 compatibility boundary.
    """
    logger.info("Создание БД (базовая схема v73)...")

    # ── schema_version ────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER NOT NULL
        )
    """)

    # ── settings ──────────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)

    default_settings = [
        ('broadcast_filter', 'all'),
        ('broadcast_in_progress', '0'),
        (
            'broadcast_style_profile',
            json.dumps(DEFAULT_BROADCAST_STYLE_PROFILE, ensure_ascii=False, separators=(',', ':')),
        ),
        ('broadcast_config_revision', '0'),
        ('notification_days', '3'),
        ('notification_text',
         '⚠️ <b>Ваш VPN-ключ %ключ_имя% скоро истекает!</b>\n\n'
         'Через %ключ_дней_до_окончания% дней закончится срок действия вашего ключа.\n\n'
         'Продлите подписку, чтобы сохранить доступ к VPN без перерыва!'),
        ('trial_enabled', '0'),
        ('trial_tariff_id', ''),
        ('cards_enabled', '0'),
        ('cards_provider_token', ''),
        ('yookassa_qr_enabled', '0'),
        ('yookassa_shop_id', ''),
        ('yookassa_secret_key', ''),
        ('crypto_enabled', '0'),
        ('crypto_item_url', ''),
        ('crypto_secret_key', ''),
        ('wata_enabled', '0'),
        ('wata_jwt_token', ''),
        ('platega_enabled', '0'),
        ('platega_merchant_id', ''),
        ('platega_secret', ''),
        ('cardlink_enabled', '0'),
        ('cardlink_shop_id', ''),
        ('cardlink_api_token', ''),
        ('stars_enabled', '0'),
        ('demo_payment_enabled', '0'),
        ('traffic_notification_text',
         '⚠️ По ключу <b>%ключ_имя%</b> осталось %ключ_трафик_процент_остатка%% трафика (%ключ_трафик_использовано% из %ключ_трафик_лимит%)'),
        ('monthly_traffic_reset_enabled', '0'),
        ('referral_enabled', '0'),
        ('referral_reward_type', 'days'),
        ('referral_new_ref_notifications_enabled', '0'),
        ('referral_new_ref_notification_text', _referral_new_ref_notification_text()),
        ('referral_purchase_notifications_enabled', '0'),
        ('referral_purchase_notification_text', _referral_purchase_notification_text()),
        ('referral_notification_levels', '1'),
        ('usd_rub_rate', '9500'),
        ('update_blocked', '0'),
        ('daily_tasks_time', '03:00'),
        ('update_check_time', '12:00'),
        ('update_notifications_enabled', '1'),
        ('display_timezone', 'Europe/Moscow'),
        ('telegram_link_domain', 'telegram.me'),
        ('my_keys_item_template', _my_keys_item_template()),
        ('custom_extensions_enabled', '0'),
        ('custom_payment_webhooks_enabled', '0'),
        ('custom_payment_webhooks_host', '127.0.0.1'),
        ('custom_payment_webhooks_port', '8088'),
        ('custom_payment_webhooks_path_prefix', '/custom-payment-webhook'),
        ('coupon_auto_enabled', '0'),
        ('coupon_auto_discount_percent', '10'),
        ('coupon_auto_lifetime_days', '90'),
        ('support_claim_cleanup_mode', 'remove_button'),
        # The bot operating mode for new installations is Subscription
        # (the bot issues a subscription URL, keys in all inbound with a single subId).
        # Existing installations reached v73 before this baseline was compressed.
        ('bot_mode', 'subscription'),
    ]
    for key, value in default_settings:
        conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value))

    # ── users ─────────────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL UNIQUE,
            username TEXT,
            first_name TEXT,
            last_name TEXT,
            is_banned INTEGER DEFAULT 0,
            is_bot_blocked INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            used_trial INTEGER DEFAULT 0,
            referral_code TEXT,
            referred_by INTEGER REFERENCES users(id),
            personal_balance INTEGER DEFAULT 0,
            referral_coefficient REAL DEFAULT 1.0,
            active_promo_code_id INTEGER
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_telegram_id ON users(telegram_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_is_bot_blocked ON users(is_bot_blocked)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_referral_code ON users(referral_code)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_referred_by ON users(referred_by)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_created_at ON users(created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_username_lower ON users(LOWER(username))")

    # ── tariffs ───────────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS tariffs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            duration_days INTEGER NOT NULL,
            price_cents INTEGER NOT NULL,
            price_stars INTEGER NOT NULL,
            display_order INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1,
            price_rub INTEGER DEFAULT 0,
            traffic_limit_gb INTEGER DEFAULT 0,
            group_id INTEGER DEFAULT 1,
            max_ips INTEGER DEFAULT 1
        )
    """)

    # Hidden tariff for admin keys
    conn.execute("""
        INSERT INTO tariffs (name, duration_days, price_cents, price_stars, display_order, is_active)
        SELECT 'Admin Tariff', 365, 0, 0, 999, 0
        WHERE NOT EXISTS (SELECT 1 FROM tariffs WHERE name = 'Admin Tariff')
    """)

    # ── tariff_groups ─────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS tariff_groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            sort_order INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        INSERT OR IGNORE INTO tariff_groups (id, name, sort_order)
        VALUES (1, 'Основная', 1)
    """)

    # ── servers ───────────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS servers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            host TEXT NOT NULL,
            port INTEGER NOT NULL,
            web_base_path TEXT NOT NULL,
            login TEXT NOT NULL,
            password TEXT NOT NULL,
            is_active INTEGER DEFAULT 1,
            protocol TEXT DEFAULT 'https',
            api_token TEXT,
            panel_version TEXT,
            panel_api_profile TEXT,
            panel_checked_at TEXT
        )
    """)

    # ── server_groups ─────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS server_groups (
            server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
            group_id  INTEGER NOT NULL REFERENCES tariff_groups(id) ON DELETE CASCADE,
            PRIMARY KEY (server_id, group_id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_server_groups_group ON server_groups(group_id)")

    # ── vpn_keys ──────────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS vpn_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            server_id INTEGER,
            tariff_id INTEGER NOT NULL,
            panel_inbound_id INTEGER,
            client_uuid TEXT,
            panel_email TEXT,
            custom_name TEXT,
            expires_at DATETIME NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            traffic_used INTEGER DEFAULT 0,
            traffic_limit INTEGER DEFAULT 0,
            traffic_updated_at DATETIME,
            traffic_notified_pct INTEGER DEFAULT 100,
            sub_id TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (server_id) REFERENCES servers(id),
            FOREIGN KEY (tariff_id) REFERENCES tariffs(id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_vpn_keys_user_id ON vpn_keys(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_vpn_keys_expires_at ON vpn_keys(expires_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_vpn_keys_user_expires ON vpn_keys(user_id, expires_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_vpn_keys_server_email ON vpn_keys(server_id, panel_email)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_vpn_keys_panel_email_lower ON vpn_keys(LOWER(panel_email))")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_vpn_keys_server_id ON vpn_keys(server_id)")

    # ── payments ──────────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vpn_key_id INTEGER,
            user_id INTEGER NOT NULL,
            tariff_id INTEGER,
            order_id TEXT NOT NULL UNIQUE,
            payment_type TEXT,
            amount_cents INTEGER,
            amount_stars INTEGER,
            period_days INTEGER,
            status TEXT DEFAULT 'paid',
            paid_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            yookassa_payment_id TEXT,
            wata_link_id TEXT,
            platega_transaction_id TEXT,
            cardlink_bill_id TEXT,
            promo_code_id INTEGER,
            promo_code TEXT,
            discount_percent INTEGER DEFAULT 0,
            original_amount_cents INTEGER,
            discount_amount_cents INTEGER DEFAULT 0,
            final_amount_cents INTEGER,
            original_amount_stars INTEGER,
            discount_amount_stars INTEGER DEFAULT 0,
            final_amount_stars INTEGER,
            is_promo_free INTEGER DEFAULT 0,
            FOREIGN KEY (vpn_key_id) REFERENCES vpn_keys(id),
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (tariff_id) REFERENCES tariffs(id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_user_id ON payments(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_paid_at ON payments(paid_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_order_id ON payments(order_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_yookassa_payment_id ON payments(yookassa_payment_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_wata_link_id ON payments(wata_link_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_platega_transaction_id ON payments(platega_transaction_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_cardlink_bill_id ON payments(cardlink_bill_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_status_paid_at ON payments(status, paid_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_key_status_paid_at ON payments(vpn_key_id, status, paid_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_promo_code_id ON payments(promo_code_id)")

    # ── notification_log ──────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS notification_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vpn_key_id INTEGER NOT NULL,
            sent_at DATE NOT NULL,
            FOREIGN KEY (vpn_key_id) REFERENCES vpn_keys(id)
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_notification_log_unique ON notification_log(vpn_key_id, sent_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notification_log_vpn_key ON notification_log(vpn_key_id)")

    # ── referral_levels ───────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS referral_levels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            level_number INTEGER NOT NULL UNIQUE,
            percent INTEGER NOT NULL,
            enabled INTEGER DEFAULT 1
        )
    """)
    conn.execute("INSERT OR IGNORE INTO referral_levels (level_number, percent, enabled) VALUES (1, 10, 1)")
    conn.execute("INSERT OR IGNORE INTO referral_levels (level_number, percent, enabled) VALUES (2, 5, 0)")
    conn.execute("INSERT OR IGNORE INTO referral_levels (level_number, percent, enabled) VALUES (3, 2, 0)")

    # ── referral_stats ────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS referral_stats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referrer_id INTEGER NOT NULL,
            referral_id INTEGER NOT NULL,
            level INTEGER NOT NULL,
            total_payments_count INTEGER DEFAULT 0,
            total_reward_cents INTEGER DEFAULT 0,
            total_reward_days INTEGER DEFAULT 0,
            FOREIGN KEY (referrer_id) REFERENCES users(id),
            FOREIGN KEY (referral_id) REFERENCES users(id),
            UNIQUE (referrer_id, referral_id, level)
        )
    """)

    # ── support ───────────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS support_threads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            user_telegram_id INTEGER NOT NULL,
            initiator_type TEXT NOT NULL CHECK (initiator_type IN ('user', 'admin')),
            initiator_admin_id INTEGER,
            assigned_admin_id INTEGER,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_message_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS support_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thread_id INTEGER NOT NULL,
            sender_type TEXT NOT NULL CHECK (sender_type IN ('user', 'admin')),
            sender_telegram_id INTEGER NOT NULL,
            recipient_telegram_id INTEGER,
            text_html TEXT NOT NULL DEFAULT '',
            media_type TEXT,
            media_file_id TEXT,
            source_chat_id INTEGER NOT NULL,
            source_message_id INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (thread_id) REFERENCES support_threads(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS support_admin_notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thread_id INTEGER NOT NULL,
            admin_telegram_id INTEGER NOT NULL,
            card_message_id INTEGER,
            copy_message_id INTEGER,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (thread_id) REFERENCES support_threads(id) ON DELETE CASCADE
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_threads_user ON support_threads(user_telegram_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_threads_assigned ON support_threads(assigned_admin_id, updated_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_messages_thread ON support_messages(thread_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_admin_notifications_thread ON support_admin_notifications(thread_id, is_active)")

    # ── promotions ────────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS promo_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL CHECK (type IN ('promo', 'coupon')),
            code TEXT NOT NULL UNIQUE,
            discount_percent INTEGER NOT NULL DEFAULT 0
                CHECK (discount_percent >= 0 AND discount_percent <= 100),
            expires_at TIMESTAMP,
            is_active INTEGER NOT NULL DEFAULT 1,
            activation_limit INTEGER,
            usage_count INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'manual',
            issued_to_user_id INTEGER,
            created_by_admin_id INTEGER,
            snapshot_discount_percent INTEGER,
            snapshot_lifetime_days INTEGER,
            snapshot_generated_at TIMESTAMP,
            note TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (issued_to_user_id) REFERENCES users(id) ON DELETE SET NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS promo_redemptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            promo_code_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            order_id TEXT NOT NULL,
            code TEXT NOT NULL,
            discount_percent INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'reserved'
                CHECK (status IN ('reserved', 'applied', 'canceled')),
            payment_type TEXT,
            action TEXT,
            original_amount INTEGER NOT NULL DEFAULT 0,
            discount_amount INTEGER NOT NULL DEFAULT 0,
            final_amount INTEGER NOT NULL DEFAULT 0,
            amount_unit TEXT NOT NULL DEFAULT 'cents',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            applied_at TIMESTAMP,
            FOREIGN KEY (promo_code_id) REFERENCES promo_codes(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS promo_link_visits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            promo_code_id INTEGER NOT NULL,
            code TEXT NOT NULL,
            user_id INTEGER,
            telegram_id INTEGER NOT NULL,
            start_param TEXT NOT NULL,
            converted_order_id TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            converted_at TIMESTAMP,
            FOREIGN KEY (promo_code_id) REFERENCES promo_codes(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_promo_codes_type ON promo_codes(type, is_active)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_promo_codes_source ON promo_codes(source)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_promo_codes_expires ON promo_codes(expires_at)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_promo_redemptions_order ON promo_redemptions(order_id) WHERE status != 'canceled'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_promo_redemptions_user ON promo_redemptions(user_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_promo_redemptions_code_status ON promo_redemptions(promo_code_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_promo_link_visits_code ON promo_link_visits(promo_code_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_promo_link_visits_user ON promo_link_visits(user_id, created_at)")

    # ── custom extensions ─────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS extension_schema_versions (
            extension_id TEXT PRIMARY KEY,
            version INTEGER NOT NULL DEFAULT 0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS extension_storage (
            extension_id TEXT NOT NULL,
            key TEXT NOT NULL,
            value TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (extension_id, key)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS extension_core_operations (
            extension_id TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            operation TEXT NOT NULL,
            target_user_id INTEGER,
            amount INTEGER,
            reason TEXT,
            status TEXT NOT NULL,
            metadata TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (extension_id, idempotency_key)
        )
    """)

    # ── payment provider bridge ────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS payment_provider_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL UNIQUE,
            provider_id TEXT NOT NULL,
            payment_type TEXT NOT NULL,
            provider_payment_id TEXT,
            payment_url TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            metadata_json TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (order_id) REFERENCES payments(order_id) ON DELETE CASCADE
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payment_provider_orders_provider ON payment_provider_orders(provider_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payment_provider_orders_external ON payment_provider_orders(provider_id, provider_payment_id)")

    # ── lifecycle and business operation logs ─────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS key_lifecycle_event_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vpn_key_id INTEGER NOT NULL REFERENCES vpn_keys(id) ON DELETE CASCADE,
            event_name TEXT NOT NULL,
            event_token TEXT NOT NULL,
            metadata_json TEXT,
            emitted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (vpn_key_id, event_name, event_token)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_key_lifecycle_event_lookup ON key_lifecycle_event_log(event_name, vpn_key_id, event_token)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_key_lifecycle_event_emitted ON key_lifecycle_event_log(emitted_at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS key_operation_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vpn_key_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            operation_type TEXT NOT NULL,
            delta_days INTEGER DEFAULT 0,
            source TEXT NOT NULL,
            reason TEXT,
            reference_type TEXT,
            reference_id TEXT,
            expires_before TEXT,
            expires_after TEXT,
            metadata TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_key_operation_log_key_created ON key_operation_log(vpn_key_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_key_operation_log_user_created ON key_operation_log(user_id, created_at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS balance_operations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            operation_type TEXT NOT NULL,
            delta_cents INTEGER NOT NULL,
            balance_before INTEGER NOT NULL,
            balance_after INTEGER NOT NULL,
            source TEXT NOT NULL,
            reason TEXT,
            reference_type TEXT,
            reference_id TEXT,
            performed_by INTEGER,
            metadata TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_balance_operations_user_created ON balance_operations(user_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_balance_operations_reference ON balance_operations(reference_type, reference_id)")

    # ── pages ─────────────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS pages (
            page_key         TEXT PRIMARY KEY,
            text_default     TEXT NOT NULL DEFAULT '',
            image_default    TEXT,
            media_type_default TEXT,
            buttons_default  TEXT NOT NULL DEFAULT '[]',
            text_custom      TEXT,
            image_custom     TEXT,
            media_type_custom TEXT,
            updated_at       TIMESTAMP,
            buttons_custom   TEXT,
            guard_names      TEXT NOT NULL DEFAULT '[]',
            hook_names       TEXT NOT NULL DEFAULT '[]'
        )
    """)

    # Default page data (texts in HTML, buttons in JSON)
    page_defaults = {
        'main': {
            'text': (
                "🔐 <b>Добро пожаловать в VPN-бот!</b>\n\n"
                "Быстрый, безопасный и анонимный доступ к интернету.\n"
                "Без логов, без ограничений, без проблем! 🚀\n\n"
                "%тарифы%"
            ),
            'buttons': json.dumps([
                {"id": "btn_my_keys",  "label": "🔑 Мои ключи",         "color": "secondary", "row": 0, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_my_keys"},
                {"id": "btn_buy_key",  "label": "💳 Купить ключ",        "color": "secondary", "row": 0, "col": 1, "is_hidden": False, "action_type": "internal", "action_value": "cmd_buy"},
                {"id": "btn_trial",    "label": "🎁 Пробная подписка",   "color": "secondary", "row": 1, "col": 0, "is_hidden": True,  "action_type": "internal", "action_value": "cmd_trial"},
                {"id": "btn_referral", "label": "🔗 Реферальная ссылка",  "color": "secondary", "row": 2, "col": 0, "is_hidden": True,  "action_type": "internal", "action_value": "cmd_referral"},
                {"id": "btn_help",     "label": "❓ Справка",             "color": "secondary", "row": 2, "col": 1, "is_hidden": False, "action_type": "internal", "action_value": "cmd_help"},
                {"id": "btn_support",  "label": "💬 Написать в поддержку", "color": "secondary", "row": 3, "col": 0, "is_hidden": True, "action_type": "internal", "action_value": "cmd_support"},
            ], ensure_ascii=False),
        },
        'help': {
            'text': (
                "🔐 Этот бот предоставляет доступ к VPN-сервису.\n\n"
                "<b>Как это работает:</b>\n"
                "1. Купите ключ через раздел «Купить ключ»\n\n"
                "2. Установите VPN-клиент для вашего устройства:\n\n"
                "Hiddify или v2rayNG или V2Box\n"
                "Подробная инструкция по настройке VPN👇 https://telegra.ph/Kak-nastroit-VPN-Gajd-za-2-minuty-01-23\n\n"
                "3. Импортируйте ключ в приложение\n\n"
                "4. Подключайтесь и наслаждайтесь! 🚀"
            ),
            'buttons': json.dumps([
                {"id": "btn_news",      "label": "📢 Новости",    "color": "secondary", "row": 0, "col": 0, "is_hidden": True, "action_type": "url", "action_value": "https://%telegram_link_domain%/"},
                {"id": "btn_support",   "label": "💬 Поддержка",  "color": "secondary", "row": 0, "col": 1, "is_hidden": True, "action_type": "url", "action_value": "https://%telegram_link_domain%/"},
                {"id": "btn_back_main", "label": "🈴 На главную", "color": "secondary", "row": 1, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_back_main"},
            ], ensure_ascii=False),
        },
        'trial': {
            'text': (
                "🎁 <b>Пробная подписка</b>\n\n"
                "Хотите попробовать наш VPN бесплатно?\n\n"
                "Мы предлагаем пробный период, чтобы вы могли убедиться в качестве "
                "и скорости нашего сервиса.\n\n"
                "<b>Что входит в пробный доступ:</b>\n"
                "• Полный доступ к VPN без ограничений по сайтам\n"
                "• Высокая скорость соединения\n"
                "• Несколько протоколов на выбор\n\n"
                "Нажмите кнопку ниже, чтобы активировать пробный доступ прямо сейчас!\n\n"
                "<i>Пробный период предоставляется один раз на аккаунт.</i>"
            ),
            'buttons': json.dumps([
                {"id": "btn_activate_trial", "label": "✅ Активировать",  "color": "primary",   "row": 0, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_activate_trial"},
                {"id": "btn_back_main",      "label": "🈴 На главную",   "color": "secondary", "row": 1, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_back_main"},
            ], ensure_ascii=False),
        },
        'prepayment': {
            'text': (
                "💳 <b>Купить ключ</b>\n\n"
                "🔐 <b>Что вы получаете:</b>\n"
                "• Доступ к нескольким серверам и протоколам\n"
                "• 1 ключ = 1 устройство (одновременное подключение)\n"
                "• Лимит трафика: до 1 ТБ в месяц (сброс каждые 30 дней)\n\n"
                "⚠️ <b>Важно знать:</b>\n"
                "• Средства не возвращаются — услуга считается оказанной в момент получения ключа\n"
                "• Мы не даём никаких гарантий бесперебойной работы сервиса в будущем\n"
                "• Мы не можем гарантировать, что данная технология останется рабочей\n\n"
                "<i>Приобретая ключ, вы соглашаетесь с этими условиями.</i>"
            ),
            'buttons': json.dumps([
                {"id": "btn_enter_promo", "label": "🎟 Ввести промокод",        "color": "primary",   "row": 0, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_pay_crypto",  "label": "🪙 Оплатить USDT",          "color": "primary",   "row": 1, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_pay_stars",   "label": "⭐ Оплатить звёздами",      "color": "primary",   "row": 2, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_pay_cards",   "label": "💳 Оплатить картой",           "color": "primary",   "row": 3, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_pay_qr",      "label": "🏦 Оплатить по СБП",                "color": "primary",   "row": 4, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_pay_wata",    "label": "🌊 WATA",                  "color": "primary",   "row": 5, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_pay_platega", "label": "💸 Platega",               "color": "primary",   "row": 6, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_pay_cardlink", "label": "🔗 Cardlink",             "color": "primary",   "row": 7, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_pay_demo",    "label": "🏦 Демо оплата (РФ карта)", "color": "primary",   "row": 8, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_pay_balance", "label": "💎 Использовать баланс",    "color": "primary",   "row": 9, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_back_main",   "label": "🈴 На главную",             "color": "secondary", "row": 10, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_back_main"},
            ], ensure_ascii=False),
        },
        'renew_payment': {
            'text': _renew_payment_page_text(),
            'buttons': _renew_payment_page_buttons(),
        },
        'my_keys': {
            'text': _my_keys_page_text(),
            'buttons': _my_keys_page_buttons(),
        },
        'my_keys_empty': {
            'text': _my_keys_empty_page_text(),
            'buttons': _my_keys_empty_page_buttons(),
        },
        'referral': {
            'text': (
                "👥 <b>Реферальная система</b>\n\n"
                "📎 Ваша реферальная ссылка:\n"
                "<code>%реферальная_ссылка%</code>\n\n"
                "━━━━━━━━━━━━━━━\n"
                "📝 <b>Условия:</b>\n"
                "Приглашённые пользователи регистрируются по вашей ссылке. "
                "Когда они оплачивают подписку, вы получаете реферальное вознаграждение.\n\n"
                "━━━━━━━━━━━━━━━\n"
                "%реферальная_статистика%"
            ),
            'buttons': json.dumps([
                {"id": "btn_back_main", "label": "🈴 На главную", "color": "secondary", "row": 0, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_back_main"},
            ], ensure_ascii=False),
        },
        'key_delivery': {
            'text': (
                "✅ <b>Ваш VPN-ключ!</b>\n\n"
                "%ключ_для_копирования%\n"
                "☝️ Нажмите, чтобы скопировать.\n\n"
                "📱 <b>Инструкция:</b>\n"
                "1. Скопируйте ссылку или отсканируйте QR-код.\n"
                "2. Импортируйте в свой клиент. Какой именно клиент подходит, смотри в инструкции по кнопке ниже.\n"
                "3. Нажмите подключиться!"
            ),
            'buttons': json.dumps([
                {"id": "btn_key_import_happ",   "label": "🚀 Импорт в Happ",   "color": "success",   "row": 0, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_key_import_incy",   "label": "⚡️ Импорт в INCY",   "color": "primary",   "row": 0, "col": 1, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_key_import_karing", "label": "🎯 Импорт в Karing", "color": "secondary", "row": 1, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_help",      "label": "📄 Инструкция",  "color": "secondary", "row": 1, "col": 1, "is_hidden": False, "action_type": "internal", "action_value": "cmd_help"},
                {"id": "btn_my_keys",   "label": "🔑 Мои ключи",  "color": "secondary", "row": 2, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_my_keys"},
                {"id": "btn_key_traffic_chart", "label": "📈 Статистика", "color": "secondary", "row": 2, "col": 1, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_key_delivery_back", "label": "⬅️ Назад",   "color": "secondary", "row": 3, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
                {"id": "btn_back_main", "label": "🈴 На главную",  "color": "secondary", "row": 3, "col": 1, "is_hidden": False, "action_type": "internal", "action_value": "cmd_back_main"},
            ], ensure_ascii=False),
        },
    }
    for page_key, (text_default, buttons_default) in _key_runtime_page_defaults().items():
        page_defaults[page_key] = {
            'text': text_default,
            'buttons': buttons_default,
        }

    page_defaults.update({
        'custom_profile': {
            'text': _custom_profile_page_text(),
            'buttons': _custom_profile_page_buttons(),
        },
        'qr_payment': {
            'text': _qr_payment_page_text(),
            'buttons': _empty_page_buttons(),
        },
        'crypto_payment': {
            'text': _crypto_payment_page_text(),
            'buttons': _empty_page_buttons(),
        },
        'balance_payment': {
            'text': _balance_payment_page_text(),
            'buttons': _empty_page_buttons(),
        },
        'demo_payment': {
            'text': _demo_payment_page_text(),
            'buttons': _empty_page_buttons(),
        },
        'payment_tariff_select': {
            'text': _payment_tariff_select_page_text(),
            'buttons': _empty_page_buttons(),
        },
        'payment_status': {
            'text': _payment_status_page_text(),
            'buttons': _empty_page_buttons(),
        },
        'support_start': {
            'text': _support_start_page_text(),
            'buttons': _empty_page_buttons(),
        },
        'support_status': {
            'text': _support_status_page_text(),
            'buttons': _home_only_page_buttons(),
        },
        'promo_enter': {
            'text': _promo_enter_page_text(),
            'buttons': _empty_page_buttons(),
        },
        'promo_status': {
            'text': _promo_status_page_text(),
            'buttons': _empty_page_buttons(),
        },
        'key_status': {
            'text': _key_status_page_text(),
            'buttons': _home_only_page_buttons(),
        },
        'show_id': {
            'text': _show_id_page_text(),
            'buttons': _home_only_page_buttons(),
        },
        'prepayment_unavailable': {
            'text': _prepayment_unavailable_page_text(),
            'buttons': _home_only_page_buttons(),
        },
        'access_blocked': {
            'text': _access_blocked_page_text(),
            'buttons': _home_only_page_buttons(),
        },
    })

    for page_key, data in page_defaults.items():
        conn.execute(
            "INSERT OR IGNORE INTO pages (page_key, text_default, buttons_default) VALUES (?, ?, ?)",
            (page_key, data['text'], data['buttons'])
        )

    # ── page routes ───────────────────────────────────────────────────────────

    conn.execute("""
        CREATE TABLE IF NOT EXISTS page_routes (
            route_key TEXT PRIMARY KEY,
            page_key TEXT NOT NULL,
            guard_names TEXT NOT NULL DEFAULT '[]',
            hook_names TEXT NOT NULL DEFAULT '[]',
            is_enabled INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (page_key) REFERENCES pages(page_key)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_page_routes_page_key ON page_routes(page_key)")
    conn.execute(
        """
        INSERT OR IGNORE INTO page_routes
            (route_key, page_key, guard_names, hook_names, is_enabled)
        VALUES ('profile', 'custom_profile', '["not_banned"]', '[]', 1)
        """
    )

    logger.info("БД создана (базовая схема v73)")


# ═══════════════════════════════════════════════════════════════════════════════
# Incremental migrations (added below as the project develops)
# ═══════════════════════════════════════════════════════════════════════════════

def migration_74(conn):
    """Migration v74: payment auto-check state and the restored t.me default."""
    _add_column(conn, "payments", "balance_deduct_cents INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS payment_auto_checks (
            order_id TEXT PRIMARY KEY,
            provider_id TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'active'
                CHECK (state IN (
                    'active', 'provider_succeeded', 'completed',
                    'canceled', 'exhausted', 'completion_failed'
                )),
            started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            next_check_at TIMESTAMP,
            last_check_at TIMESTAMP,
            check_attempts INTEGER NOT NULL DEFAULT 0,
            completion_attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (order_id) REFERENCES payments(order_id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_payment_auto_checks_due
        ON payment_auto_checks(state, next_check_at)
        """
    )
    conn.execute(
        """
        UPDATE settings
        SET value = 't.me'
        WHERE key = 'telegram_link_domain' AND value = 'telegram.me'
        """
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO settings (key, value)
        VALUES ('telegram_link_domain', 't.me')
        """
    )
    logger.info(
        "Migration v74 applied: payment auto-check state ready, "
        "default Telegram link domain restored to t.me"
    )


def migration_75(conn: sqlite3.Connection) -> None:
    """Migration v75: broadcast style profile and working-config revision."""
    defaults = (
        (
            "broadcast_style_profile",
            json.dumps(
                DEFAULT_BROADCAST_STYLE_PROFILE,
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        ),
        ("broadcast_config_revision", "0"),
    )
    for key, value in defaults:
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (key, value),
        )
    logger.info("Migration v75 applied: broadcast editor settings ready")


def migration_76(conn: sqlite3.Connection) -> None:
    """Migration v76: добавляет ai_visible к promo_codes — контроль того,
    какие промокоды AI-консультант имеет право показывать клиентам
    (по умолчанию все существующие промокоды остаются видимыми)."""
    conn.execute(
        "ALTER TABLE promo_codes ADD COLUMN ai_visible INTEGER NOT NULL DEFAULT 1"
    )
    logger.info("Migration v76 applied: ai_visible column added to promo_codes")


def migration_77(conn: sqlite3.Connection) -> None:
    """Migration v77: таблица анонимных покупок через публичную страницу
    (без Telegram) — покупатель получает рабочий VPN-ключ сразу на странице
    оплаты. Тот же claim_code служит и кодом привязки к Telegram-аккаунту,
    и кодом входа в личный кабинет на сайте (просмотр трафика, продление)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS anonymous_purchases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL UNIQUE,
            tariff_id INTEGER NOT NULL,
            claim_code TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'pending',
            yookassa_payment_id TEXT,
            vpn_key_id INTEGER,
            renewal_of_key_id INTEGER,
            sub_url TEXT,
            placeholder_user_id INTEGER,
            claimed_by_telegram_id INTEGER,
            claimed_vpn_key_id INTEGER,
            claimed_at TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_anon_purchases_claim_code ON anonymous_purchases(claim_code)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_anon_purchases_order_id ON anonymous_purchases(order_id)")
    logger.info("Migration v77 applied: anonymous_purchases table created")


def migration_78(conn: sqlite3.Connection) -> None:
    """Migration v78: аккаунты личного кабинета на публичном сайте через
    OAuth (Google/Яндекс/VK) — более удобная альтернатива входу по коду
    (код остаётся рабочим как запасной вариант и для привязки к Telegram)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS site_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            provider_user_id TEXT NOT NULL,
            email TEXT,
            display_name TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(provider, provider_user_id)
        )
    """)
    conn.execute("ALTER TABLE anonymous_purchases ADD COLUMN site_account_id INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_anon_purchases_site_account ON anonymous_purchases(site_account_id)")
    logger.info("Migration v78 applied: site_accounts table + anonymous_purchases.site_account_id created")


def migration_79(conn: sqlite3.Connection) -> None:
    """Migration v79: telegram_id в site_accounts — чтобы существующие
    клиенты бота могли войти в личный кабинет на сайте (по одноразовому
    коду из бота) и видеть/продлевать СВОИ реальные ключи, а не только
    анонимные покупки с сайта. Плюс таблица самих кодов входа."""
    conn.execute("ALTER TABLE site_accounts ADD COLUMN telegram_id INTEGER")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_site_accounts_telegram_id "
        "ON site_accounts(telegram_id) WHERE telegram_id IS NOT NULL"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS site_login_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            telegram_id INTEGER NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            expires_at TIMESTAMP NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_site_login_codes_code ON site_login_codes(code)")
    logger.info("Migration v79 applied: site_accounts.telegram_id + site_login_codes table")


def migration_80(conn: sqlite3.Connection) -> None:
    """Migration v80: подстраховка для anonymous_purchases — некоторые
    серверы применили более раннюю версию migration_77 (её содержимое
    дорабатывалось уже после того, как она была отмечена применённой на
    части серверов, а система миграций отслеживает по номеру версии, не по
    содержимому). Проверяем реальную схему и довобавляем то, чего не
    хватает, вместо того чтобы полагаться на номер версии."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(anonymous_purchases)").fetchall()}
    required_cols = {
        "renewal_of_key_id": "INTEGER",
        "sub_url": "TEXT",
        "placeholder_user_id": "INTEGER",
        "site_account_id": "INTEGER",
    }
    for col, col_type in required_cols.items():
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE anonymous_purchases ADD COLUMN {col} {col_type}")
            logger.info(f"Migration v80: добавлена недостающая колонка anonymous_purchases.{col}")
    logger.info("Migration v80 applied: anonymous_purchases схема сверена и дополнена при необходимости")


def migration_84(conn: sqlite3.Connection) -> None:
    """Migration v84: создаёт таблицу knowledge_base — база знаний для
    RAG (Retrieval-Augmented Generation) AI-консультанта. Эмбеддинги
    хранятся как JSON-массив float (384 измерения, модель
    intfloat/multilingual-e5-small), поиск — косинусное сходство в Python
    (объём базы небольшой, отдельная векторная СУБД не нужна)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS knowledge_base (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            category TEXT,
            embedding TEXT NOT NULL,
            is_active INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_base_active ON knowledge_base(is_active)")
    logger.info("Migration v84 applied: таблица knowledge_base создана")


def migration_83(conn: sqlite3.Connection) -> None:
    """Migration v83: создаёт таблицу traffic_history — ежедневные снапшоты
    использованного трафика по каждому ключу, для построения графика
    статистики. Наполняется постепенно, начиная с этого дня."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS traffic_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vpn_key_id INTEGER NOT NULL,
            snapshot_date DATE NOT NULL,
            traffic_used_bytes INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (vpn_key_id) REFERENCES vpn_keys(id),
            UNIQUE(vpn_key_id, snapshot_date)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_traffic_history_key_date ON traffic_history(vpn_key_id, snapshot_date)")
    logger.info("Migration v83 applied: таблица traffic_history создана")


def migration_82(conn: sqlite3.Connection) -> None:
    """Migration v82: добавляет поля latency_ms/latency_checked_at в servers —
    кэш пинга серверов, обновляется фоновым планировщиком (не в реальном
    времени при открытии меню, чтобы не тормозить UI)."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(servers)").fetchall()}
    if "latency_ms" not in existing_cols:
        conn.execute("ALTER TABLE servers ADD COLUMN latency_ms INTEGER")
        logger.info("Migration v82: добавлена колонка servers.latency_ms")
    if "latency_checked_at" not in existing_cols:
        conn.execute("ALTER TABLE servers ADD COLUMN latency_checked_at DATETIME")
        logger.info("Migration v82: добавлена колонка servers.latency_checked_at")
    logger.info("Migration v82 applied: servers.latency_ms готово")


def migration_81(conn: sqlite3.Connection) -> None:
    """Migration v81: добавляет поле auto_renew в vpn_keys — включённое
    автопродление ключа с личного баланса при истечении срока."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(vpn_keys)").fetchall()}
    if "auto_renew" not in existing_cols:
        conn.execute("ALTER TABLE vpn_keys ADD COLUMN auto_renew INTEGER DEFAULT 0")
        logger.info("Migration v81: добавлена колонка vpn_keys.auto_renew")
    logger.info("Migration v81 applied: vpn_keys.auto_renew готово")


def migration_85(conn: sqlite3.Connection) -> None:
    """Migration v85: добавляет поле monthly_reset_enabled в tariff_groups —
    автосброс трафика 1-го числа теперь настраивается ОТДЕЛЬНО для каждой
    группы тарифов, а не одним общим переключателем на весь бот. Это
    позволяет иметь одновременно линейку тарифов по времени (месяц/полгода/
    год, со сбросом) и отдельную линейку чисто по трафику (без сброса)."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(tariff_groups)").fetchall()}
    if "monthly_reset_enabled" not in existing_cols:
        conn.execute("ALTER TABLE tariff_groups ADD COLUMN monthly_reset_enabled INTEGER DEFAULT 0")
        logger.info("Migration v85: добавлена колонка tariff_groups.monthly_reset_enabled")
    logger.info("Migration v85 applied: tariff_groups.monthly_reset_enabled готово")


def migration_86(conn: sqlite3.Connection) -> None:
    """Migration v86: пробный период по группам тарифов.

    - tariff_groups.trial_tariff_id — свой пробный тариф для каждой группы
      (NULL = у этой группы пробника нет).
    - Настройка trial_mode ('account' | 'per_group', по умолчанию 'account')
      — либо один пробник на весь аккаунт (старое поведение), либо
      пользователь может взять по одному пробнику в каждой группе.
    - Таблица user_group_trials — учёт того, что пользователь УЖЕ взял
      пробник именно в этой группе (нужна только в режиме 'per_group';
      старый общий флаг users.used_trial продолжает работать в режиме
      'account' без изменений)."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(tariff_groups)").fetchall()}
    if "trial_tariff_id" not in existing_cols:
        conn.execute("ALTER TABLE tariff_groups ADD COLUMN trial_tariff_id INTEGER REFERENCES tariffs(id)")
        logger.info("Migration v86: добавлена колонка tariff_groups.trial_tariff_id")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_group_trials (
            user_id INTEGER NOT NULL,
            group_id INTEGER NOT NULL,
            claimed_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, group_id),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (group_id) REFERENCES tariff_groups(id) ON DELETE CASCADE
        )
    """)
    logger.info("Migration v86 applied: пробный период по группам тарифов готов")


def migration_87(conn: sqlite3.Connection) -> None:
    """Migration v87: таблица scheduled_channel_posts — запланированные
    посты для маркетингового Telegram-канала. Публикуются встроенным
    планировщиком бота (надёжнее, чем системный at/atd, который оказался
    нестабилен на этом сервере)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS scheduled_channel_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id TEXT NOT NULL,
            content TEXT NOT NULL,
            scheduled_at DATETIME NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'sent', 'failed')),
            sent_at DATETIME,
            error_message TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_scheduled_channel_posts_due ON scheduled_channel_posts(status, scheduled_at)")
    logger.info("Migration v87 applied: таблица scheduled_channel_posts создана")


def migration_88(conn: sqlite3.Connection) -> None:
    """Migration v88: таблица user_channel_read_status — учёт, до какого
    поста маркетингового канала пользователь уже "видел" уведомление в
    главном меню бота (используется для счётчика непрочитанных, похожего
    на счётчик непрочитанных сообщений в чатах)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_channel_read_status (
            telegram_id INTEGER PRIMARY KEY,
            last_seen_post_id INTEGER NOT NULL DEFAULT 0,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    logger.info("Migration v88 applied: таблица user_channel_read_status создана")


def migration_89(conn: sqlite3.Connection) -> None:
    """Migration v89: таблица detected_duplicate_pairs — найденные по
    совпадению IP потенциальные дубликаты клиентов (ботовый + вручную
    созданный), с учётом статуса, чтобы не уведомлять админа повторно об
    уже рассмотренных парах."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS detected_duplicate_pairs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            server_id INTEGER NOT NULL,
            bot_email TEXT NOT NULL,
            manual_email TEXT NOT NULL,
            shared_ips TEXT,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'resolved', 'ignored')),
            detected_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            resolved_at DATETIME,
            UNIQUE(server_id, bot_email, manual_email)
        )
    """)
    logger.info("Migration v89 applied: таблица detected_duplicate_pairs создана")


def migration_90(conn: sqlite3.Connection) -> None:
    """Migration v90: добавляет поле language в users — язык интерфейса
    пользователя (мультиязычность бота). DEFAULT 'ru' — существующие
    пользователи и новые записи без явного языка считаются русскоязычными."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "language" not in existing_cols:
        conn.execute("ALTER TABLE users ADD COLUMN language TEXT DEFAULT 'ru'")
        logger.info("Migration v90: добавлена колонка users.language")
    logger.info("Migration v90 applied: users.language готово")


def migration_91(conn: sqlite3.Connection) -> None:
    """Migration v91: добавляет поле translations в pages — JSON с переводами
    редактируемых страниц по языкам, вида {"en": {"text": "..."}}. Кнопки и
    медиа не переводятся (языконезависимы), только основной текст."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(pages)").fetchall()}
    if "translations" not in existing_cols:
        conn.execute("ALTER TABLE pages ADD COLUMN translations TEXT DEFAULT '{}'")
        logger.info("Migration v91: добавлена колонка pages.translations")
    logger.info("Migration v91 applied: pages.translations готово")


def migration_92(conn: sqlite3.Connection) -> None:
    """Migration v92: таблица oauth_exchange_codes — одноразовые короткоживущие
    коды для обмена OAuth-сессии (полученной в системном браузере) на
    cookie-сессию внутри нативного Android-приложения. По той же схеме, что
    и site_login_codes, но привязана к site_account_id, а не к telegram_id —
    OAuth-аккаунт не обязательно связан с Telegram."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS oauth_exchange_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            account_id INTEGER NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            expires_at TIMESTAMP NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_oauth_exchange_codes_code ON oauth_exchange_codes(code)")
    logger.info("Migration v92 applied: oauth_exchange_codes table")


def migration_93(conn: sqlite3.Connection) -> None:
    """Migration v93: добавляет кнопку 🤖 AI-помощник в дефолтный набор кнопок
    главной страницы (buttons_default, page_key='main').

    Раньше action cmd_ai_support уже существовал в action_registry.py и
    обработчик ai_support_open был полностью реализован (bot/handlers/user/
    ai_handler.py), но кнопка нигде не подключалась к интерфейсу по
    умолчанию — единственный вход был через прямой deep-link
    ?start=ai_support, который требовалось патчить вручную на каждом
    сервере. Эта миграция чинит это для всех установок бота — новых и уже
    работающих.

    Трогает только buttons_default. Если админ уже кастомизировал главную
    страницу через редактор (buttons_custom не NULL), кнопку нужно будет
    добавить туда вручную — миграция не переопределяет ручные правки.
    """
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'main'"
    ).fetchone()
    if not row:
        logger.warning("Migration v93: страница 'main' не найдена, пропускаю")
        return

    try:
        buttons = json.loads(row["buttons_default"] or '[]')
    except (TypeError, ValueError):
        buttons = []

    if any(b.get('action_value') == 'cmd_ai_support' for b in buttons):
        logger.info("Migration v93: кнопка cmd_ai_support уже есть в buttons_default, пропускаю")
    else:
        ai_button = {
            "id": "btn_ai_support", "label": "🤖 AI-помощник", "color": "primary",
            "row": 0, "col": 0, "is_hidden": False,
            "action_type": "internal", "action_value": "cmd_ai_support",
        }
        for b in buttons:
            b['row'] = b.get('row', 0) + 1
        buttons.insert(0, ai_button)
        conn.execute(
            "UPDATE pages SET buttons_default = ? WHERE page_key = 'main'",
            (json.dumps(buttons, ensure_ascii=False),)
        )
        logger.info("Migration v93 applied: кнопка AI-помощника добавлена в buttons_default главной страницы")

    if row["buttons_custom"]:
        logger.warning(
            "Migration v93: у главной страницы задан buttons_custom (кастомизация админом) — "
            "кнопку AI-помощника нужно добавить туда вручную через редактор страниц (/yaa)."
        )


def migration_94(conn: sqlite3.Connection) -> None:
    """Migration v94: добавляет кнопки быстрого импорта подписки в приложение
    ("📥 Открыть в Happ/Karing/INCY") в дефолтный набор кнопок страницы
    деталей ключа (buttons_default, page_key='key_details').

    Резолверы btn_key_import_happ/karing/incy и обработчики import_happ/
    import_karing/import_incy (bot/handlers/user/keys.py) полностью
    реализованы и зарегистрированы в SYSTEM_BUTTONS (bot/utils/
    action_registry.py), но ни разу не были добавлены в buttons_default
    этой страницы ни при начальной установке, ни в последующих
    миграциях — фича была недостижима ни через одну кнопку интерфейса
    ни у одной установки бота.

    Кнопка "Открыть в ECLIPSE VPN" (btn_key_import_eclipse) намеренно НЕ
    включена сюда — она открывает подписку в собственном Android-форке
    (схема eclipsevpn://install-sub), которого нет ни у одного white-label
    клиента, разворачивающего этот бот под своим брендом. Резолвер и
    обработчик import_eclipse остаются в коде рабочими на случай, если
    конкретная инсталляция (например, основной бот ECLIPSE Unlimited)
    захочет добавить эту кнопку себе вручную через редактор страниц.

    Трогает только buttons_default. Если админ уже кастомизировал эту
    страницу через редактор (buttons_custom не NULL), кнопки нужно будет
    добавить туда вручную.
    """
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_details'"
    ).fetchone()
    if not row:
        logger.warning("Migration v94: страница 'key_details' не найдена, пропускаю")
        return

    try:
        buttons = json.loads(row["buttons_default"] or '[]')
    except (TypeError, ValueError):
        buttons = []

    import_button_ids = {
        "btn_key_import_happ", "btn_key_import_karing", "btn_key_import_incy",
    }
    if any(b.get('id') in import_button_ids for b in buttons):
        logger.info("Migration v94: кнопки импорта уже есть в buttons_default, пропускаю")
    else:
        # Вставляем новыми строками сразу после кнопок действий с ключом,
        # перед навигацией "Мои ключи"/"На главную" — сдвигаем последние вниз
        # на 2 строки (под два новых ряда кнопок импорта).
        nav_ids = {'btn_my_keys', 'btn_back_main'}
        insert_row = max((b.get('row', 0) for b in buttons if b.get('id') not in nav_ids), default=-1) + 1
        for b in buttons:
            if b.get('id') in nav_ids:
                b['row'] = b.get('row', 0) + 2

        import_buttons = [
            {"id": "btn_key_import_happ",   "label": "📥 Открыть в Happ",   "color": "secondary", "row": insert_row, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
            {"id": "btn_key_import_incy",   "label": "📥 Открыть в INCY",   "color": "secondary", "row": insert_row, "col": 1, "is_hidden": False, "action_type": "system", "action_value": None},
            {"id": "btn_key_import_karing", "label": "📥 Открыть в Karing", "color": "secondary", "row": insert_row + 1, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        ]
        buttons.extend(import_buttons)
        conn.execute(
            "UPDATE pages SET buttons_default = ? WHERE page_key = 'key_details'",
            (json.dumps(buttons, ensure_ascii=False),)
        )
        logger.info("Migration v94 applied: кнопки быстрого импорта добавлены в buttons_default key_details")

    if row["buttons_custom"]:
        logger.warning(
            "Migration v94: у страницы key_details задан buttons_custom (кастомизация админом) — "
            "кнопки импорта нужно добавить туда вручную через редактор страниц."
        )


def migration_95(conn: sqlite3.Connection) -> None:
    """Migration v95: добавляет кнопки быстрого импорта подписки
    ("📥 Импорт HAPP"/"📥 Импорт INCY") в дефолтный набор кнопок ГЛАВНОЙ
    страницы (buttons_default, page_key='main'), сразу после кнопки
    AI-помощника — по образцу главного бота ECLIPSE Unlimited, где эти
    кнопки уже были добавлены вручную через buttons_custom.

    В отличие от кнопок на странице key_details (migration_94, которые
    привязаны к конкретному ключу через system-резолверы), эти — простые
    статичные действия (cmd_import_happ/cmd_import_incy из
    action_registry.py), поэтому их можно включать/выключать одним
    тогглом: is_start_import_buttons_enabled() (по умолчанию включено —
    у новых пользователей бота кнопки видны сразу).

    Трогает только buttons_default. Если админ уже кастомизировал главную
    страницу через редактор (buttons_custom не NULL), кнопки нужно будет
    добавить туда вручную.
    """
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'main'"
    ).fetchone()
    if not row:
        logger.warning("Migration v95: страница 'main' не найдена, пропускаю")
        return

    try:
        buttons = json.loads(row["buttons_default"] or '[]')
    except (TypeError, ValueError):
        buttons = []

    import_button_ids = {"btn_start_import_happ", "btn_start_import_incy"}
    if any(b.get('id') in import_button_ids for b in buttons):
        logger.info("Migration v95: кнопки импорта на главной уже есть в buttons_default, пропускаю")
    else:
        # AI-помощник (добавлен migration_93) всегда занимает row=0. Вставляем
        # новую строку сразу после него, сдвигая всё остальное на 1 вниз.
        ai_button_row = next((b.get('row', 0) for b in buttons if b.get('id') == 'btn_ai_support'), -1)
        insert_row = ai_button_row + 1
        for b in buttons:
            if b.get('id') != 'btn_ai_support' and b.get('row', 0) >= insert_row:
                b['row'] = b.get('row', 0) + 1

        import_buttons = [
            {"id": "btn_start_import_happ", "label": "📥 Импорт HAPP", "color": "secondary", "row": insert_row, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_import_happ"},
            {"id": "btn_start_import_incy", "label": "📥 Импорт INCY", "color": "secondary", "row": insert_row, "col": 1, "is_hidden": False, "action_type": "internal", "action_value": "cmd_import_incy"},
        ]
        buttons.extend(import_buttons)
        conn.execute(
            "UPDATE pages SET buttons_default = ? WHERE page_key = 'main'",
            (json.dumps(buttons, ensure_ascii=False),)
        )
        logger.info("Migration v95 applied: кнопки импорта HAPP/INCY добавлены в buttons_default главной страницы")

    if row["buttons_custom"]:
        logger.warning(
            "Migration v95: у главной страницы задан buttons_custom (кастомизация админом) — "
            "кнопки импорта нужно добавить туда вручную через редактор страниц (уже могут быть добавлены)."
        )


def migration_96(conn: sqlite3.Connection) -> None:
    """Migration v96: добавляет кнопку "💰 Пополнить баланс" в дефолтный
    набор кнопок ГЛАВНОЙ страницы (buttons_default, page_key='main'), в
    ту же строку, что и "🎁 Пробная подписка" — по образцу главного бота
    ECLIPSE Unlimited, где эта кнопка уже была добавлена вручную через
    buttons_custom.

    Резолвер btn_balance_topup зарегистрирован в SYSTEM_BUTTONS
    (action_registry.py) и полностью функционален (открывает меню выбора
    суммы пополнения) независимо от контекста — безопасно включать по
    умолчанию для любой инсталляции.

    Управляется тогглом is_start_balance_button_enabled() (по умолчанию
    включено — у новых пользователей бота кнопка видна сразу), так же
    как кнопки импорта из migration_95.

    Трогает только buttons_default. Если админ уже кастомизировал главную
    страницу через редактор (buttons_custom не NULL), кнопку нужно будет
    добавить туда вручную (или переименовать существующий id на
    'btn_balance_topup', если она там уже есть под другим id — тогда
    тоггл заработает и для неё).
    """
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'main'"
    ).fetchone()
    if not row:
        logger.warning("Migration v96: страница 'main' не найдена, пропускаю")
        return

    try:
        buttons = json.loads(row["buttons_default"] or '[]')
    except (TypeError, ValueError):
        buttons = []

    if any(b.get('id') == 'btn_balance_topup' for b in buttons):
        logger.info("Migration v96: кнопка пополнения баланса уже есть в buttons_default, пропускаю")
    else:
        # Кладём в ту же строку, что и "🎁 Пробная подписка" (col=1, если
        # там свободно), иначе — отдельной новой строкой.
        trial_row = next((b.get('row', 0) for b in buttons if b.get('id') == 'btn_trial'), None)
        if trial_row is not None and not any(b.get('row') == trial_row and b.get('col') == 1 for b in buttons):
            target_row, target_col = trial_row, 1
        else:
            target_row = max((b.get('row', 0) for b in buttons), default=-1) + 1
            target_col = 0

        buttons.append({
            "id": "btn_balance_topup", "label": "💰 Пополнить баланс", "color": "secondary",
            "row": target_row, "col": target_col, "is_hidden": False,
            "action_type": "system", "action_value": None,
        })
        conn.execute(
            "UPDATE pages SET buttons_default = ? WHERE page_key = 'main'",
            (json.dumps(buttons, ensure_ascii=False),)
        )
        logger.info("Migration v96 applied: кнопка пополнения баланса добавлена в buttons_default главной страницы")

    if row["buttons_custom"]:
        logger.warning(
            "Migration v96: у главной страницы задан buttons_custom (кастомизация админом) — "
            "кнопку пополнения баланса нужно добавить туда вручную через редактор страниц."
        )


def migration_97(conn: sqlite3.Connection) -> None:
    """Migration v97: переставляет порядок кнопок дефолтной главной
    страницы (buttons_default, page_key='main') под точное расположение
    основного бота ECLIPSE Unlimited:

        row0: 🔑 Мои ключи      | 💳 Купить ключ
        row1: 🎁 Пробная подписка | 💰 Пополнить баланс
        row2: 🔗 Реферальная ссылка | ❓ Справка
        row3: 🤖 AI-помощник
        row4: 📥 Импорт HAPP    | 📥 Импорт INCY
        row5: 💬 Написать в поддержку

    Кнопки, добавленные миграциями v93-v96 (AI-помощник, импорт, баланс),
    изначально легли в другом порядке (не совпадающем с боевым ботом,
    где эти же кнопки были один раз расставлены вручную через
    buttons_custom). Эта миграция только переставляет row/col у уже
    существующих кнопок по их id — ничего не добавляет и не удаляет,
    action_value/label/is_hidden не трогает.

    "💬 Написать в поддержку" на боевом боте отсутствует (там вместо неё
    используется AI-помощник + эскалация к живому админу), но здесь
    оставлена — как самостоятельная опция для пользователей, которые
    хотят сразу писать человеку, а не через AI. Просто размещена
    последней строкой, не мешая порядку остальных кнопок.

    Трогает только buttons_default. Если админ уже кастомизировал главную
    страницу через редактор (buttons_custom не NULL), порядок нужно будет
    поправить там отдельно.
    """
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'main'"
    ).fetchone()
    if not row:
        logger.warning("Migration v97: страница 'main' не найдена, пропускаю")
        return

    try:
        buttons = json.loads(row["buttons_default"] or '[]')
    except (TypeError, ValueError):
        buttons = []

    target_positions = {
        "btn_my_keys": (0, 0),
        "btn_buy_key": (0, 1),
        "btn_trial": (1, 0),
        "btn_balance_topup": (1, 1),
        "btn_referral": (2, 0),
        "btn_help": (2, 1),
        "btn_ai_support": (3, 0),
        "btn_start_import_happ": (4, 0),
        "btn_start_import_incy": (4, 1),
        "btn_support": (5, 0),
    }

    changed = False
    for b in buttons:
        target = target_positions.get(b.get('id'))
        if target is not None and (b.get('row'), b.get('col')) != target:
            b['row'], b['col'] = target
            changed = True

    if changed:
        conn.execute(
            "UPDATE pages SET buttons_default = ? WHERE page_key = 'main'",
            (json.dumps(buttons, ensure_ascii=False),)
        )
        logger.info("Migration v97 applied: порядок кнопок главной страницы приведён к боевому расположению")
    else:
        logger.info("Migration v97: порядок кнопок уже совпадает с целевым, пропускаю")

    if row["buttons_custom"]:
        logger.warning(
            "Migration v97: у главной страницы задан buttons_custom (кастомизация админом) — "
            "порядок нужно поправить там отдельно (buttons_default эта миграция не влияет на активную кастомизацию)."
        )


def migration_98(conn: sqlite3.Connection) -> None:
    """Migration v98: добавляет поле panel_removed_at в vpn_keys — момент,
    когда клиент был удалён именно с VPN-панели (не из бота) фоновой
    очисткой неактивных ключей. Ключ при этом остаётся в боте — клиент
    ещё может продлить подписку в обычный срок (см.
    expired_key_autodelete_days), просто без активного подключения на
    панели до момента продления."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(vpn_keys)").fetchall()}
    if "panel_removed_at" not in existing_cols:
        conn.execute("ALTER TABLE vpn_keys ADD COLUMN panel_removed_at TEXT DEFAULT NULL")
        logger.info("Migration v98: добавлена колонка vpn_keys.panel_removed_at")
    logger.info("Migration v98 applied: vpn_keys.panel_removed_at готово")


def migration_99(conn: sqlite3.Connection) -> None:
    """Migration v99: добавляет поле inbound_group в servers — позволяет
    разделить одну физическую панель 3x-ui на несколько отдельных
    "виртуальных" записей сервера в боте. Если задано (число), бот
    использует только те inbound'ы панели, у которых в конце tag стоит
    маркер --N (например, "мой-тег--1" или "мой-тег--1--2", если inbound
    нужен сразу нескольким группам). Если не задано (NULL, по умолчанию)
    — используются все inbound'ы, как и раньше (полная обратная
    совместимость)."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(servers)").fetchall()}
    if "inbound_group" not in existing_cols:
        conn.execute("ALTER TABLE servers ADD COLUMN inbound_group INTEGER DEFAULT NULL")
        logger.info("Migration v99: добавлена колонка servers.inbound_group")
    logger.info("Migration v99 applied: servers.inbound_group готово")


def migration_100(conn: sqlite3.Connection) -> None:
    """Migration v100: создаёт таблицу trial_verified_phones — общий
    реестр номеров телефонов, уже использованных для получения пробного
    периода. Проверяется и с сайта, и из бота, чтобы один и тот же
    человек не мог получить пробник дважды под разными аккаунтами
    (Telegram + анонимный OAuth-аккаунт на сайте)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS trial_verified_phones (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone_normalized TEXT NOT NULL UNIQUE,
            telegram_id INTEGER,
            site_account_id INTEGER,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    logger.info("Migration v100 applied: таблица trial_verified_phones создана")


def migration_101(conn: sqlite3.Connection) -> None:
    """Migration v101: создаёт таблицу site_trial_phone_pending —
    промежуточное состояние верификации номера телефона на сайте перед
    получением пробного периода (через zvonok.com, "Звонок на
    проверочный номер"). Отдельно от trial_verified_phones — та таблица
    хранит УЖЕ использованные для пробника номера навсегда, а эта —
    только текущий процесс подтверждения для конкретной сессии сайта."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS site_trial_phone_pending (
            account_id INTEGER PRIMARY KEY,
            phone_raw TEXT NOT NULL,
            call_id TEXT,
            verified_at TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    logger.info("Migration v101 applied: таблица site_trial_phone_pending создана")


def migration_102(conn: sqlite3.Connection) -> None:
    """Migration v102: добавляет поле referred_by_code в site_accounts —
    реферальный код (тот же, что и в боте, users.referral_code), под
    которым сайт-аккаунт был создан по ссылке вида /shop?ref=КОД.
    Хранится НАВСЕГДА на самом аккаунте, независимо от способа входа
    (OAuth/телефон/код) — и продолжает работать, даже если аккаунт
    позже привяжется к Telegram (site_accounts.telegram_id) — при
    оплате реальных покупок с сайта реферал по этому коду будет
    корректно вознаграждён, так же как и за приглашённых через бота."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(site_accounts)").fetchall()}
    if "referred_by_code" not in existing_cols:
        conn.execute("ALTER TABLE site_accounts ADD COLUMN referred_by_code TEXT DEFAULT NULL")
        logger.info("Migration v102: добавлена колонка site_accounts.referred_by_code")
    logger.info("Migration v102 applied: site_accounts.referred_by_code готово")


def migration_103(conn: sqlite3.Connection) -> None:
    """Migration v103: добавляет site_accounts.placeholder_user_id —
    позволяет чисто сайтовым пользователям (без Telegram) иметь
    СТАБИЛЬНУЮ внутреннюю личность (для накопления покупок/реферальных
    начислений на ОДНОМ и том же users.id, а не на новом одноразовом
    при каждой покупке, как было раньше). Собственный реферальный код
    для такой личности — это обычный users.referral_code (через
    ensure_user_referral_code), отдельное поле не нужно."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(site_accounts)").fetchall()}
    if "placeholder_user_id" not in existing_cols:
        conn.execute("ALTER TABLE site_accounts ADD COLUMN placeholder_user_id INTEGER DEFAULT NULL")
        logger.info("Migration v103: добавлена колонка site_accounts.placeholder_user_id")
    logger.info("Migration v103 applied: стабильная личность для сайтовых аккаунтов готова")


def migration_104(conn: sqlite3.Connection) -> None:
    """Migration v104: создаёт таблицу zvonok_postback_status — локальный
    кэш результатов звонка, приходящих МГНОВЕННО через постбек (вебхук)
    от zvonok.com, а не только через периодический опрос их API.
    Опрос остаётся как резервный вариант на случай, если постбек не
    дошёл (сетевые проблемы на стороне zvonok.com и т.п.)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS zvonok_postback_status (
            call_id TEXT PRIMARY KEY,
            confirmed INTEGER NOT NULL,
            received_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    logger.info("Migration v104 applied: таблица zvonok_postback_status создана")


def migration_105(conn: sqlite3.Connection) -> None:
    """Migration v105: site_accounts.phone — отдельная колонка для номера
    телефона, независимая от provider/provider_user_id. Раньше телефон
    хранился как provider='phone', что означало: один аккаунт мог иметь
    ЛИБО email (через OAuth) ЛИБО телефон, никогда оба одновременно —
    привязка OAuth к телефонному аккаунту стирала номер (см.
    attach_oauth_to_existing_account, которая перезаписывает
    provider/provider_user_id целиком). Теперь оба способа могут
    сосуществовать в одной записи для полной связки аккаунта."""
    conn.execute("ALTER TABLE site_accounts ADD COLUMN phone TEXT")
    logger.info("Migration v105 applied: site_accounts.phone column added")


def migration_106(conn: sqlite3.Connection) -> None:
    """Migration v106: создаёт таблицу zvonok_pending_voice_codes — для
    способа верификации «Диктовка кода роботом»: код НЕ показывается
    клиенту заранее (в отличие от «Ввод кода при звонке») — робот сам
    произносит его во время звонка, а клиент вводит услышанное на
    НАШЕМ сайте. Нужно временно хранить ожидаемое значение (полученное
    от Zvonok при инициации звонка), чтобы сверить с тем, что клиент
    введёт."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS zvonok_pending_voice_codes (
            call_id TEXT PRIMARY KEY,
            expected_pincode TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    logger.info("Migration v106 applied: таблица zvonok_pending_voice_codes создана")


def migration_107(conn: sqlite3.Connection) -> None:
    """Migration v107: создаёт таблицу partner_licenses — лицензии
    whitelabel-партнёров (запускается на ГЛАВНОМ сервере — том, что
    выступает "лицензионным сервером" для всех остальных инсталляций
    бота). Каждая инсталляция бота у партнёра стучится сюда своим
    license_key, чтобы узнать свой тариф (basic/full) и до какого
    числа он активен."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS partner_licenses (
            license_key TEXT PRIMARY KEY,
            partner_name TEXT NOT NULL,
            tier TEXT NOT NULL DEFAULT 'basic',
            expires_at TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    logger.info("Migration v107 applied: таблица partner_licenses создана")


def migration_108(conn: sqlite3.Connection) -> None:
    """Migration v108: создаёт таблицы license_tariffs (тарифы на сами
    whitelabel-лицензии — отдельные от VPN-тарифов) и license_purchases
    (заказы на покупку лицензии через бота, для автовыдачи ключа после
    оплаты)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS license_tariffs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            tier TEXT NOT NULL,
            duration_days INTEGER,
            price_rub REAL NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            display_order INTEGER NOT NULL DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS license_purchases (
            order_id TEXT PRIMARY KEY,
            telegram_id INTEGER NOT NULL,
            license_tariff_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            license_key TEXT,
            yookassa_payment_id TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    logger.info("Migration v108 applied: таблицы license_tariffs и license_purchases созданы")


def migration_109(conn: sqlite3.Connection) -> None:
    """Migration v109: добавляет поле features (список функций через
    запятую — 'ai_assistant,zvonok_verification,...') в partner_licenses
    и license_tariffs. Раньше был жёсткий выбор из двух готовых наборов
    (basic/full) — теперь администратор вручную выбирает ЛЮБОЙ набор из
    доступных функций для каждой конкретной лицензии/тарифа. Колонка
    tier сохраняется для обратной совместимости со старыми записями
    (basic → пустой набор, full → все функции), но новый код опирается
    на features."""
    try:
        conn.execute("ALTER TABLE partner_licenses ADD COLUMN features TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass  # колонка уже существует (повторный прогон миграции)
    try:
        conn.execute("ALTER TABLE license_tariffs ADD COLUMN features TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass

    # Переносим старые записи: tier='full' -> все функции, tier='basic' -> пусто
    all_features = "ai_assistant,zvonok_verification,site_webapp,broadcast_marketing"
    conn.execute("UPDATE partner_licenses SET features = ? WHERE tier = 'full' AND (features IS NULL OR features = '')", (all_features,))
    conn.execute("UPDATE license_tariffs SET features = ? WHERE tier = 'full' AND (features IS NULL OR features = '')", (all_features,))
    logger.info("Migration v109 applied: добавлено поле features, старые basic/full перенесены")


def migration_110(conn: sqlite3.Connection) -> None:
    """Migration v110: список переключаемых функций расширен с 4 до 10 —
    добавлены промокоды/купоны, своё приложение, публикация в канал,
    пробный период, реферальная система, импорт в Happ/INCY/Karing.

    Для лицензий/тарифов, у которых tier='full' (то есть изначально
    были куплены/выданы "со всеми функциями"), добавляем и НОВЫЕ функции
    тоже — раз человек платил за "всё", он должен получить и то, что
    появилось позже, автоматически. Тем, у кого custom-набор (только
    часть функций из старых четырёх), новые функции НЕ добавляем — им
    их нужно включить вручную, если захотят."""
    new_features = ["promo_coupons", "custom_app", "channel_posts", "trial_period", "referral_system", "app_import"]

    for table in ("partner_licenses", "license_tariffs"):
        rows = conn.execute(f"SELECT rowid, features FROM {table} WHERE tier = 'full'").fetchall()
        for row in rows:
            rowid, features_str = row[0], row[1] or ""
            current = set(f for f in features_str.split(",") if f)
            current.update(new_features)
            conn.execute(f"UPDATE {table} SET features = ? WHERE rowid = ?", (",".join(sorted(current)), rowid))

    logger.info("Migration v110 applied: список функций расширен, старым full-лицензиям добавлены новые функции")


def migration_111(conn: sqlite3.Connection) -> None:
    """Версия 111: уточнены подписи кнопок оплаты на страницах покупки и
    продления ключа.

    + "TG payments"/"Оплата картой" -> "Оплатить картой"
    + "ЮКасса"/подпись СБП с эмодзи телефона -> "Оплата по СБП" с эмодзи банка

    Правит buttons_default (дефолты, задаются миграцией) и buttons_custom
    (если админ ранее кастомизировал эти кнопки через админ-панель) —
    в обоих местах ищет и меняет подстроки, чтобы сработало независимо от
    того, кастомизирована страница или нет."""
    replacements = [
        ("📁 TG payments", "💳 Оплатить картой"),
        ("TG payments", "Оплатить картой"),
        ("Оплата картой", "Оплатить картой"),
        ("📱 ЮКасса", "🏦 Оплата по СБП"),
        ("📱 <b>СБП</b>", "🏦 <b>СБП</b>"),
        ("📱 СБП", "🏦 СБП"),
        ("📱 Доплатить через СБП", "🏦 Доплатить через СБП"),
        ("📱 <b>Оплата по СБП</b>", "🏦 <b>Оплата по СБП</b>"),
    ]

    for page_key in ("prepayment", "renew_payment"):
        row = conn.execute(
            "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = ?",
            (page_key,)
        ).fetchone()
        if row is None:
            continue

        for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
            raw = row[column_index]
            if not raw:
                continue
            buttons = json.loads(raw)
            changed = False
            for btn in buttons:
                label = btn.get("label", "")
                for old, new in replacements:
                    if old in label:
                        btn["label"] = label.replace(old, new)
                        changed = True
                        break
            if changed:
                conn.execute(
                    f"UPDATE pages SET {column_name} = ? WHERE page_key = ?",
                    (json.dumps(buttons, ensure_ascii=False), page_key)
                )

    logger.info("Migration v111 applied: подписи кнопок оплаты обновлены (Оплатить картой / Оплата по СБП)")


def migration_112(conn: sqlite3.Connection) -> None:
    """Версия 112: подпись "Оплата по СБП" -> "Оплатить по СБП" — для
    согласованности с соседней кнопкой "Оплатить картой" (обе теперь в
    форме глагола, а не существительного)."""
    replacements = [
        ("Оплата по СБП", "Оплатить по СБП"),
    ]

    for page_key in ("prepayment", "renew_payment"):
        row = conn.execute(
            "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = ?",
            (page_key,)
        ).fetchone()
        if row is None:
            continue

        for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
            raw = row[column_index]
            if not raw:
                continue
            buttons = json.loads(raw)
            changed = False
            for btn in buttons:
                label = btn.get("label", "")
                for old, new in replacements:
                    if old in label:
                        btn["label"] = label.replace(old, new)
                        changed = True
                        break
            if changed:
                conn.execute(
                    f"UPDATE pages SET {column_name} = ? WHERE page_key = ?",
                    (json.dumps(buttons, ensure_ascii=False), page_key)
                )

    logger.info("Migration v112 applied: подпись СБП переведена в форму глагола (Оплатить по СБП)")


def migration_113(conn: sqlite3.Connection) -> None:
    """Migration v113: добавляет кнопки быстрого импорта (Happ/INCY/Karing)
    на экран выдачи ключа (key_delivery) для УЖЕ существующих установок.
    Раньше эти кнопки были только на странице деталей ключа (key_details,
    "Мои ключи"), и чтобы найти их, нужно было сделать лишний переход —
    теперь они сразу видны в сообщении о выдаче/продлении ключа.

    Трогает только buttons_default (не buttons_custom) — если админ уже
    настроил свой текст/кнопки для этой страницы через редактор, его
    кастомизация не перезаписывается: новые кнопки в этом случае нужно
    будет добавить вручную через тот же редактор."""
    import json as _json

    row = conn.execute(
        "SELECT buttons_default FROM pages WHERE page_key = 'key_delivery'"
    ).fetchone()
    if not row or not row[0]:
        logger.info("Migration v113: страница key_delivery не найдена — пропускаю")
        return

    buttons = _json.loads(row[0])
    ids_present = {b.get("id") for b in buttons}
    if "btn_key_import_happ" in ids_present:
        logger.info("Migration v113: кнопки импорта уже есть — пропускаю")
        return

    for b in buttons:
        b["row"] = b.get("row", 0) + 1

    import_buttons = [
        {"id": "btn_key_import_happ", "label": "🚀 Импорт в Happ", "color": "success",
         "row": 0, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_key_import_incy", "label": "⚡️ Импорт в INCY", "color": "primary",
         "row": 0, "col": 1, "is_hidden": False, "action_type": "system", "action_value": None},
        {"id": "btn_key_import_karing", "label": "🎯 Импорт в Karing", "color": "secondary",
         "row": 1, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None},
    ]
    new_buttons = import_buttons + buttons

    conn.execute(
        "UPDATE pages SET buttons_default = ? WHERE page_key = 'key_delivery'",
        (_json.dumps(new_buttons, ensure_ascii=False),),
    )
    logger.info("Migration v113 applied: import buttons added to key_delivery page")


def migration_114(conn: sqlite3.Connection) -> None:
    """Версия 114: новая платная функция "🌐 Автонастройка резервного
    домена (DNS+nginx+SSL)" — добавлена в GATED_FEATURES.

    Как и при расширении в v110: лицензиям/тарифам с tier='full' новая
    функция добавляется автоматически (кто платил за "всё", получает и
    новое). Тем, у кого custom-набор, функцию нужно включить вручную."""
    new_feature = "domain_autoprovision"

    for table in ("partner_licenses", "license_tariffs"):
        rows = conn.execute(f"SELECT rowid, features FROM {table} WHERE tier = 'full'").fetchall()
        for row in rows:
            rowid, features_str = row[0], row[1] or ""
            current = set(f for f in features_str.split(",") if f)
            current.add(new_feature)
            conn.execute(f"UPDATE {table} SET features = ? WHERE rowid = ?", (",".join(sorted(current)), rowid))

    logger.info("Migration v114 applied: domain_autoprovision добавлена старым full-лицензиям")


def migration_115(conn: sqlite3.Connection) -> None:
    """Версия 115: убирает кнопки быстрого импорта ("Открыть в Happ/INCY/
    Karing/ECLIPSE VPN") со страницы деталей ключа (key_details) —
    они добавлялись туда миграцией v94, но с v113 те же самые кнопки уже
    показываются на экране выдачи/продления ключа (key_delivery), где их
    видно сразу, без лишнего перехода. На карточке управления ключом
    (Мои ключи → конкретный ключ) они дублировались и просто загромождали
    экран действиями по редактированию/продлению ключа.

    Правит и buttons_default, и buttons_custom (если админ настраивал
    страницу через редактор и добавил себе ещё и "Открыть в ECLIPSE VPN"
    вручную — эта кнопка тоже убирается)."""
    import_button_ids = {
        "btn_key_import_happ", "btn_key_import_incy",
        "btn_key_import_karing", "btn_key_import_eclipse",
    }

    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_details'"
    ).fetchone()
    if not row:
        logger.info("Migration v115: страница 'key_details' не найдена, пропускаю")
        return

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue
        filtered = [b for b in buttons if b.get("id") not in import_button_ids]
        if len(filtered) != len(buttons):
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_details'",
                (json.dumps(filtered, ensure_ascii=False),)
            )


def migration_116(conn: sqlite3.Connection) -> None:
    """Версия 116: кнопки импорта на главной странице (btn_start_import_happ/
    incy) переводятся с action_type="internal" на action_type="system" —
    чтобы они, как и одноимённые кнопки на карточке ключа (v1.84), могли
    вести сразу по прямой ссылке в один клик вместо промежуточного экрана
    "Открыть в ...".

    action_value больше не нужен для системных кнопок (резолвер определяется
    напрямую по id кнопки) — оставляем как есть, он просто игнорируется.

    Правит и buttons_default, и buttons_custom."""
    import_button_ids = {"btn_start_import_happ", "btn_start_import_incy"}

    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'main'"
    ).fetchone()
    if not row:
        logger.info("Migration v116: страница 'main' не найдена, пропускаю")
        return

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue
        changed = False
        for b in buttons:
            if b.get("id") in import_button_ids and b.get("action_type") != "system":
                b["action_type"] = "system"
                changed = True
        if changed:
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'main'",
                (json.dumps(buttons, ensure_ascii=False),)
            )

    logger.info("Migration v116 applied: кнопки импорта на главной переведены на прямую ссылку")


def migration_117(conn: sqlite3.Connection) -> None:
    """Версия 117: кнопка "На главную" на странице "Мои ключи" опускается
    в самый низ — под "Управлять на сайте" (если она есть), а не висит
    посередине между списком ключей и ссылкой на сайт.

    btn_back_main убирается со страницы как отдельная кнопка БД — теперь
    она добавляется программно в _render_my_keys_page() последней в
    append_buttons, всегда после "Управлять на сайте"."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'my_keys'"
    ).fetchone()
    if not row:
        logger.info("Migration v117: страница 'my_keys' не найдена, пропускаю")
        return

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue
        filtered = [b for b in buttons if b.get("id") != "btn_back_main"]
        if len(filtered) != len(buttons):
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'my_keys'",
                (json.dumps(filtered, ensure_ascii=False),)
            )

    logger.info("Migration v117 applied: btn_back_main убран со страницы my_keys (теперь добавляется программно последним)")


def migration_118(conn: sqlite3.Connection) -> None:
    """Версия 118: кнопка "⬅️ Назад" на экране выдачи/продления ключа
    (key_delivery) — раньше её не было вообще, хотя у соседнего экрана
    выбора способа оплаты при продлении (renew_payment) такая кнопка уже
    есть (btn_renew_back). Ведёт туда же, куда и уже существующая кнопка
    "Мои ключи" (cmd_my_keys) — у этого экрана нет единственного
    фиксированного родителя (сюда попадают и после покупки, и после
    продления), поэтому "Мои ключи" — самый универсальный вариант "назад".

    Правит и buttons_default, и buttons_custom."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_delivery'"
    ).fetchone()
    if not row:
        logger.info("Migration v118: страница 'key_delivery' не найдена, пропускаю")
        return

    back_button = {
        "id": "btn_key_delivery_back", "label": "⬅️ Назад", "color": "secondary",
        "row": 3, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_my_keys",
    }

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if any(b.get("id") == "btn_key_delivery_back" for b in buttons):
            continue
        # Сдвигаем "На главную" на следующую колонку, чтобы Назад встал перед ней
        for b in buttons:
            if b.get("id") == "btn_back_main":
                b["col"] = 1
        buttons.append(back_button)
        conn.execute(
            f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_delivery'",
            (json.dumps(buttons, ensure_ascii=False),)
        )

    logger.info("Migration v118 applied: кнопка Назад добавлена на экран выдачи/продления ключа")


def migration_119(conn: sqlite3.Connection) -> None:
    """Версия 119: новая колонка servers.public_ip — явно указанный
    публичный IP сервера для виджета "Вы защищены" на витрине (v1.88).

    Виджет резолвит DNS у server.host (адрес для входа в саму панель) —
    но это не всегда тот же адрес, через который реально выходит VLESS-
    трафик клиентов. Например, если панель за Cloudflare — её домен
    резолвится в IP Cloudflare, а не в реальный IP сервера (Cloudflare не
    проксирует VLESS-порты); или сервер с несколькими внешними IP
    ("Global Auto" и подобные). public_ip позволяет админу задать реальный
    адрес явно; если не задан — резолвинг host остаётся резервным
    вариантом (обратная совместимость, ничего не ломается)."""
    _add_column(conn, "servers", "public_ip TEXT")
    logger.info("Migration v119 applied: добавлена колонка servers.public_ip")


def migration_120(conn: sqlite3.Connection) -> None:
    """Версия 120: чистит servers.public_ip от мусора вроде "/start" —
    до этой версии обработчик ручного ввода не отфильтровывал команды
    (F.text без ~F.text.startswith("/")), и если админ отправлял /start,
    находясь в режиме ввода IP, текст команды сохранялся как есть."""
    rows = conn.execute("SELECT id, public_ip FROM servers WHERE public_ip IS NOT NULL AND public_ip != ''").fetchall()
    for row in rows:
        server_id, raw = row[0], row[1] or ""
        parts = [p.strip() for p in raw.replace(",", " ").split() if p.strip()]
        cleaned = [p for p in parts if "/" not in p and "." in p and len(p) <= 253]
        if cleaned != parts:
            new_value = ", ".join(cleaned) if cleaned else None
            conn.execute("UPDATE servers SET public_ip = ? WHERE id = ?", (new_value, server_id))
            logger.info(f"Migration v120: очищен public_ip сервера {server_id}: {raw!r} -> {new_value!r}")

    logger.info("Migration v120 applied: servers.public_ip очищен от невалидных значений")


def migration_121(conn: sqlite3.Connection) -> None:
    """Версия 121: на карточке ключа (key_details) кнопка "Мои ключи"
    переименована в "Назад" — функция та же (возврат к списку ключей), но
    название точнее отражает, что это навигация назад с карточки
    конкретного ключа, а не отдельный переход в другой раздел.

    Правит только страницу key_details (не трогает btn_my_keys на других
    страницах, например key_delivery — там название "Мои ключи" уместно)."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_details'"
    ).fetchone()
    if not row:
        logger.info("Migration v121: страница 'key_details' не найдена, пропускаю")
        return

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue
        changed = False
        for b in buttons:
            if b.get("id") == "btn_my_keys" and b.get("label") != "⬅️ Назад":
                b["label"] = "⬅️ Назад"
                changed = True
        if changed:
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_details'",
                (json.dumps(buttons, ensure_ascii=False),)
            )

    logger.info("Migration v121 applied: кнопка 'Мои ключи' на карточке ключа переименована в 'Назад'")


def migration_122(conn: sqlite3.Connection) -> None:
    """Версия 122: убирает кнопку "Мои ключи" с экрана выдачи/продления
    ключа (key_delivery) — с v1.87 там уже есть "⬅️ Назад", ведущая ТУДА
    ЖЕ (cmd_my_keys), поэтому "Мои ключи" стала чистым дублем."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_delivery'"
    ).fetchone()
    if not row:
        logger.info("Migration v122: страница 'key_delivery' не найдена, пропускаю")
        return

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue
        filtered = [b for b in buttons if b.get("id") != "btn_my_keys"]
        if len(filtered) != len(buttons):
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_delivery'",
                (json.dumps(filtered, ensure_ascii=False),)
            )

    logger.info("Migration v122 applied: дублирующая кнопка 'Мои ключи' убрана с экрана key_delivery")


def migration_123(conn: sqlite3.Connection) -> None:
    """Версия 123: возвращает кнопку "Мои ключи" на экран выдачи/продления
    ключа (key_delivery) — отмена v122. Админ явно подтвердил, что хочет
    видеть её на этом экране отдельным рядом, несмотря на то что "⬅️
    Назад" ведёт туда же."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_delivery'"
    ).fetchone()
    if not row:
        logger.info("Migration v123: страница 'key_delivery' не найдена, пропускаю")
        return

    my_keys_button = {
        "id": "btn_my_keys", "label": "🔑 Мои ключи", "color": "secondary",
        "row": 2, "col": 0, "is_hidden": False, "action_type": "internal", "action_value": "cmd_my_keys",
    }

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if any(b.get("id") == "btn_my_keys" for b in buttons):
            continue
        # Сдвигаем Назад/На главную на следующий ряд, чтобы Мои ключи встала перед ними
        for b in buttons:
            if b.get("id") in ("btn_key_delivery_back", "btn_back_main"):
                b["row"] = b.get("row", 0) + 1
        buttons.append(my_keys_button)
        conn.execute(
            f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_delivery'",
            (json.dumps(buttons, ensure_ascii=False),)
        )

    logger.info("Migration v123 applied: кнопка 'Мои ключи' возвращена на экран key_delivery")


def migration_124(conn: sqlite3.Connection) -> None:
    """Версия 124: гарантированно ставит "⬅️ Назад" и "🈴 На главную" на
    экране key_delivery на ОДНУ И ТУ ЖЕ строку (col 0 и col 1), а не
    полагается на относительный сдвиг, как v123 — если фактическое
    расположение кнопок на конкретной инсталляции (buttons_custom) уже
    отличалось от ожидаемого, относительный сдвиг мог не свести их
    вместе. Здесь номер строки выставляется явно и одинаково для обеих,
    ниже последней из остальных кнопок."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_delivery'"
    ).fetchone()
    if not row:
        logger.info("Migration v124: страница 'key_delivery' не найдена, пропускаю")
        return

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue

        others = [b for b in buttons if b.get("id") not in ("btn_key_delivery_back", "btn_back_main")]
        if not others:
            continue
        target_row = max((b.get("row") or 0) for b in others) + 1

        changed = False
        for b in buttons:
            if b.get("id") == "btn_key_delivery_back" and (b.get("row") != target_row or b.get("col") != 0):
                b["row"], b["col"] = target_row, 0
                changed = True
            elif b.get("id") == "btn_back_main" and (b.get("row") != target_row or b.get("col") != 1):
                b["row"], b["col"] = target_row, 1
                changed = True

        if changed:
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_delivery'",
                (json.dumps(buttons, ensure_ascii=False),)
            )

    logger.info("Migration v124 applied: Назад и На главную на key_delivery гарантированно в одной строке")


def migration_126(conn: sqlite3.Connection) -> None:
    """Версия 126: окончательный порядок кнопок на экране key_delivery —
    "⬅️ Назад" слева (col 0), "🈴 На главную" справа (col 1), на одной
    строке. Форсирует это расположение независимо от того, в каком
    состоянии сейчас находятся кнопки (после v124 или после промежуточной
    попытки поменять их местами)."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_delivery'"
    ).fetchone()
    if not row:
        logger.info("Migration v126: страница 'key_delivery' не найдена, пропускаю")
        return

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue

        back_btn = next((b for b in buttons if b.get("id") == "btn_key_delivery_back"), None)
        home_btn = next((b for b in buttons if b.get("id") == "btn_back_main"), None)
        if not back_btn or not home_btn:
            continue

        target_row = back_btn.get("row") if back_btn.get("row") == home_btn.get("row") else max(
            back_btn.get("row") or 0, home_btn.get("row") or 0
        )

        changed = False
        if back_btn.get("row") != target_row or back_btn.get("col") != 0:
            back_btn["row"], back_btn["col"] = target_row, 0
            changed = True
        if home_btn.get("row") != target_row or home_btn.get("col") != 1:
            home_btn["row"], home_btn["col"] = target_row, 1
            changed = True

        if changed:
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_delivery'",
                (json.dumps(buttons, ensure_ascii=False),)
            )

    logger.info("Migration v126 applied: Назад (слева) и На главную (справа) на key_delivery в финальном порядке")


def migration_127(conn: sqlite3.Connection) -> None:
    """Версия 127: реальный порядок отображения кнопок в строке определяется
    ПОРЯДКОМ ЭЛЕМЕНТОВ В МАССИВЕ buttons, а не полем col — page_renderer
    строит клавиатуру строго в порядке итерации по списку, col при сборке
    не используется вообще. Миграции v124/v126 меняли только col, поэтому
    на инсталляциях, где btn_back_main физически стоял в массиве раньше
    btn_key_delivery_back, "На главную" продолжала отображаться слева
    несмотря на "правильный" col. Здесь элементы переставляются местами
    в самом массиве, чтобы btn_key_delivery_back шёл непосредственно перед
    btn_back_main."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_delivery'"
    ).fetchone()
    if not row:
        logger.info("Migration v127: страница 'key_delivery' не найдена, пропускаю")
        return

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue

        back_idx = next((i for i, b in enumerate(buttons) if b.get("id") == "btn_key_delivery_back"), None)
        home_idx = next((i for i, b in enumerate(buttons) if b.get("id") == "btn_back_main"), None)
        if back_idx is None or home_idx is None:
            continue
        if back_idx < home_idx:
            continue  # уже в правильном порядке

        back_btn = buttons[back_idx]
        home_btn = buttons[home_idx]
        remaining = [b for i, b in enumerate(buttons) if i not in (back_idx, home_idx)]
        insert_at = min(back_idx, home_idx)
        remaining[insert_at:insert_at] = [back_btn, home_btn]

        conn.execute(
            f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_delivery'",
            (json.dumps(remaining, ensure_ascii=False),)
        )

    logger.info("Migration v127 applied: btn_key_delivery_back переставлен перед btn_back_main в самом массиве")


def migration_128(conn: sqlite3.Connection) -> None:
    """Версия 128: кнопка "⬅️ Назад" на экране key_delivery теперь ведёт
    на карточку ТОГО ЖЕ ключа (на шаг назад), а не сразу к общему списку
    "Мои ключи". Раньше это была internal-кнопка с action_value
    'cmd_my_keys' (всегда список); теперь это system-кнопка
    (_resolve_key_delivery_back), которая строит callback 'key:{key_id}' —
    но для этого сама программа выдачи ключа (send_key_with_qr /
    render_key_delivery_page) должна передавать key_id в контекст рендера,
    что сделано отдельно в коде. Здесь только переключаем сохранённые в БД
    button-записи с internal на system."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_delivery'"
    ).fetchone()
    if not row:
        logger.info("Migration v128: страница 'key_delivery' не найдена, пропускаю")
        return

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue

        changed = False
        for b in buttons:
            if b.get("id") == "btn_key_delivery_back" and (
                b.get("action_type") != "system" or b.get("action_value") is not None
            ):
                b["action_type"] = "system"
                b["action_value"] = None
                changed = True

        if changed:
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_delivery'",
                (json.dumps(buttons, ensure_ascii=False),)
            )

    logger.info("Migration v128 applied: btn_key_delivery_back переключена на system-обработчик (шаг назад к карточке ключа)")


def migration_129(conn: sqlite3.Connection) -> None:
    """Версия 1.110: таблица кэша лимитированных ссылок Happ (happ-proxy.com
    API) — install_code создаётся ОДИН РАЗ на sub_id ключа (чтобы не плодить
    новые install-записи в happ-proxy.com при каждом повторном импорте одной
    и той же подписки) и переиспользуется при последующих открытиях кнопки
    импорта в Happ. install_id — числовой id записи на стороне happ-proxy.com
    (нужен для update-install/list-hwid)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS happ_install_links (
            sub_id TEXT PRIMARY KEY,
            install_code TEXT NOT NULL,
            install_id INTEGER,
            install_limit INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    logger.info("Migration v129 applied: создана таблица happ_install_links (кэш лимитированных ссылок Happ)")


def migration_130(conn: sqlite3.Connection) -> None:
    """Версия 1.137: кнопка "📈 Статистика" (график трафика за 14 дней)
    переносится с карточки ключа (key_details) на экран выдачи ключа/
    подписки (key_delivery, рядом с "🔑 Мои ключи") — там она логичнее
    смотрится вместе с самой ссылкой/QR, а не среди действий с ключом.

    1. Добавляет btn_key_traffic_chart в key_delivery (buttons_default и
       buttons_custom, если задан) — если такой кнопки там ещё нет.
    2. Убирает с key_details любую кнопку с меткой "Статистика" (без
       учёта регистра/эмодзи) — это была ручная кастомизация через
       редактор кнопок (buttons_custom), которой нет в buttons_default,
       поэтому предсказать её id заранее нельзя; сопоставление по тексту
       метки — единственный надёжный способ найти именно её."""
    import re as _re

    def _label_is_stats(label) -> bool:
        if not isinstance(label, str):
            return False
        stripped = _re.sub(r'[^\w]', '', label, flags=_re.UNICODE).lower()
        return 'статистика' in stripped

    # 1. key_delivery: добавляем btn_key_traffic_chart рядом с btn_my_keys
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_delivery'"
    ).fetchone()
    if row:
        chart_button = {
            "id": "btn_key_traffic_chart", "label": "📈 Статистика", "color": "secondary",
            "row": 2, "col": 1, "is_hidden": False, "action_type": "system", "action_value": None,
        }
        for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
            raw = row[column_index]
            if not raw:
                continue
            try:
                buttons = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if any(b.get("id") == "btn_key_traffic_chart" for b in buttons):
                continue
            buttons.append(chart_button)
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_delivery'",
                (json.dumps(buttons, ensure_ascii=False),)
            )
        logger.info("Migration v130: btn_key_traffic_chart добавлена на key_delivery")
    else:
        logger.info("Migration v130: страница 'key_delivery' не найдена, пропускаю добавление кнопки")

    # 2. key_details: убираем старую ручную кнопку "Статистика"
    row = conn.execute(
        "SELECT buttons_custom FROM pages WHERE page_key = 'key_details'"
    ).fetchone()
    if row and row[0]:
        try:
            buttons = json.loads(row[0])
        except (TypeError, ValueError):
            buttons = None
        if buttons is not None:
            filtered = [b for b in buttons if not _label_is_stats(b.get('label'))]
            if len(filtered) != len(buttons):
                conn.execute(
                    "UPDATE pages SET buttons_custom = ? WHERE page_key = 'key_details'",
                    (json.dumps(filtered, ensure_ascii=False),)
                )
                logger.info("Migration v130: кнопка 'Статистика' убрана с key_details (buttons_custom)")

    logger.info("Migration v130 applied: Статистика перенесена с key_details на key_delivery")


def migration_131(conn: sqlite3.Connection) -> None:
    """Версия 1.138: кнопка "📱 Устройства" на карточке ключа (key_details)
    переведена из append_buttons (отдельная строка ниже "Автопродление")
    в обычную кнопку страницы (btn_key_devices, row=2, col=1) — теперь
    рендерится в ОДНОЙ строке с "🔄 Автопродление" (row=2, col=0), а не
    отдельной строкой под ней.

    Правит и buttons_default, и buttons_custom (если задан), если такой
    кнопки там ещё нет — не трогает остальные кнопки/их порядок."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_details'"
    ).fetchone()
    if not row:
        logger.info("Migration v131: страница 'key_details' не найдена, пропускаю")
        return

    devices_button = {
        "id": "btn_key_devices", "label": "📱 Устройства", "color": "secondary",
        "row": 2, "col": 1, "is_hidden": False, "action_type": "system", "action_value": None,
    }

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if any(b.get("id") == "btn_key_devices" for b in buttons):
            continue
        buttons.append(devices_button)
        conn.execute(
            f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_details'",
            (json.dumps(buttons, ensure_ascii=False),)
        )

    logger.info("Migration v131 applied: btn_key_devices добавлена на key_details (в одну строку с Автопродление)")


def migration_132(conn: sqlite3.Connection) -> None:
    """Версия 1.139: исправляет строку кнопки "📱 Устройства" на карточке
    ключа (key_details) — migration_131 ставила её в ЖЁСТКО заданный
    row=2, но у части установок (например, после ручных customizations
    через редактор кнопок — добавления/удаления своих кнопок, менявших
    нумерацию строк) "🔄 Автопродление" оказалась не в row=2, а в другой
    строке — из-за чего "Устройства" осталась отдельной строкой НИЖЕ,
    а не рядом с "Автопродление", как задумано.

    Вместо жёсткого номера строки — теперь ищет ФАКТИЧЕСКИЙ row кнопки
    btn_key_auto_renew_toggle в каждом наборе кнопок key_details и
    переставляет btn_key_devices в ту же строку (col — свободная из
    0/1, если col автопродления не 0). Если автопродления в наборе нет
    вообще — строку не трогает (оставляет как есть)."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_details'"
    ).fetchone()
    if not row:
        logger.info("Migration v132: страница 'key_details' не найдена, пропускаю")
        return

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue

        auto_renew_row = None
        auto_renew_col = 0
        devices_btn = None
        for b in buttons:
            if b.get("id") == "btn_key_auto_renew_toggle":
                auto_renew_row = b.get("row")
                auto_renew_col = b.get("col", 0)
            elif b.get("id") == "btn_key_devices":
                devices_btn = b

        if auto_renew_row is None or devices_btn is None:
            continue

        target_col = 1 if auto_renew_col == 0 else 0
        if devices_btn.get("row") == auto_renew_row and devices_btn.get("col") == target_col:
            continue

        devices_btn["row"] = auto_renew_row
        devices_btn["col"] = target_col
        conn.execute(
            f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_details'",
            (json.dumps(buttons, ensure_ascii=False),)
        )
        logger.info(
            "Migration v132: btn_key_devices переставлена в row=%s col=%s (%s)",
            auto_renew_row, target_col, column_name,
        )

    logger.info("Migration v132 applied: строка btn_key_devices выровнена по фактическому row Автопродления")


def migration_136(conn: sqlite3.Connection) -> None:
    """Версия 1.166: привязка лицензии к установкам. partner_licenses.max_instances
    (сколько установок бота могут одновременно использовать ключ, 0 = без
    ограничения), таблица license_activations (какие установки и когда
    обращались) и license_events (журнал событий по лицензиям). Идемпотентно."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(partner_licenses)").fetchall()]
    if cols and "max_instances" not in cols:
        conn.execute("ALTER TABLE partner_licenses ADD COLUMN max_instances INTEGER DEFAULT 2")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS license_activations (
            license_key TEXT NOT NULL,
            instance_id TEXT NOT NULL,
            first_seen TEXT DEFAULT CURRENT_TIMESTAMP,
            last_seen TEXT DEFAULT CURRENT_TIMESTAMP,
            last_ip TEXT,
            PRIMARY KEY (license_key, instance_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS license_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            license_key TEXT NOT NULL,
            event TEXT NOT NULL,
            details TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_license_events_key ON license_events(license_key, event)")
    logger.info("Migration v136 applied: license_activations, license_events, max_instances")


def migration_137(conn: sqlite3.Connection) -> None:
    """Версия 1.179: пробная лицензия — один раз на аккаунт Telegram."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS license_trials (
            telegram_id INTEGER PRIMARY KEY,
            license_key TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    logger.info("Migration v137 applied: license_trials")


def migration_138(conn: sqlite3.Connection) -> None:
    """Версия 1.180: пробная лицензия по запросу из бота партнёра — одна на установку
    (instance_id) и ограничение по IP."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(license_trials)").fetchall()]
    if cols and "instance_id" not in cols:
        conn.execute("ALTER TABLE license_trials ADD COLUMN instance_id TEXT")
    if cols and "ip" not in cols:
        conn.execute("ALTER TABLE license_trials ADD COLUMN ip TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_license_trials_instance ON license_trials(instance_id) WHERE instance_id IS NOT NULL")
    logger.info("Migration v138 applied: license_trials.instance_id, ip")


def migration_139(conn: sqlite3.Connection) -> None:
    """Версия 1.190: учёт устройств для пробных ключей (один пробник на устройство)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS trial_devices (
            hwid_hash TEXT PRIMARY KEY,
            user_id INTEGER,
            key_id INTEGER,
            allowed INTEGER NOT NULL DEFAULT 0,
            first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS trial_device_blocks (
            key_id INTEGER PRIMARY KEY,
            hwid_hash TEXT,
            user_id INTEGER,
            owner_user_id INTEGER,
            hits INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    logger.info("Migration v139 applied: trial_devices, trial_device_blocks")


def migration_140(conn: sqlite3.Connection) -> None:
    """Версия 1.195: payments.telegram_charge_id — идентификатор платежа Telegram
    (нужен для возврата звёзд). Идемпотентно."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(payments)").fetchall()]
    if cols and "telegram_charge_id" not in cols:
        conn.execute("ALTER TABLE payments ADD COLUMN telegram_charge_id TEXT")
    logger.info("Migration v140 applied: payments.telegram_charge_id")


def migration_135(conn: sqlite3.Connection) -> None:
    """Версия 1.165: license_purchases — снимок условий тарифа на момент заказа
    (features/duration_days/price_rub), метка захвата заказа при выдаче ключа
    (claimed_at) — защита от повторной выдачи ключей за один платёж. Идемпотентно."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(license_purchases)").fetchall()]
    if cols:
        for name, ddl in (("features", "TEXT"), ("duration_days", "INTEGER"),
                          ("price_rub", "REAL"), ("claimed_at", "TEXT")):
            if name not in cols:
                conn.execute("ALTER TABLE license_purchases ADD COLUMN %s %s" % (name, ddl))
    logger.info("Migration v135 applied: license_purchases снимок тарифа и claimed_at")


def migration_134(conn: sqlite3.Connection) -> None:
    """Версия 1.162: oauth_exchange_codes.code_challenge — привязка кода обмена
    OAuth к приложению, начавшему вход (PKCE), чтобы код нельзя было перехватить
    другим приложением через deep-link. Идемпотентно."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(oauth_exchange_codes)").fetchall()]
    if cols and "code_challenge" not in cols:
        conn.execute("ALTER TABLE oauth_exchange_codes ADD COLUMN code_challenge TEXT")
    logger.info("Migration v134 applied: oauth_exchange_codes.code_challenge")


def migration_133(conn: sqlite3.Connection) -> None:
    """Версия 1.142: кнопки быстрого импорта «📥 Импорт HAPP» / «📥 Импорт INCY»
    убираются с ГЛАВНОГО экрана бота у всех установок (импорт остаётся на
    карточке ключа и на экране выдачи ключа/подписки).

    Убирает и системные кнопки (btn_start_import_happ / btn_start_import_incy),
    и кнопки, добавленные вручную через редактор (action_value
    cmd_import_happ / cmd_import_incy / import_happ / import_incy, либо подпись
    «Импорт ... HAPP/INCY»). Правит buttons_default и buttons_custom страницы
    'main'. Идемпотентно."""
    remove_ids = {"btn_start_import_happ", "btn_start_import_incy"}
    remove_actions = {"cmd_import_happ", "cmd_import_incy", "import_happ", "import_incy"}

    def _is_import_btn(b) -> bool:
        if not isinstance(b, dict):
            return False
        if b.get("id") in remove_ids:
            return True
        if b.get("action_value") in remove_actions:
            return True
        label = str(b.get("label") or "").lower()
        return "импорт" in label and ("happ" in label or "incy" in label)

    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'main'"
    ).fetchone()
    if not row:
        logger.info("Migration v133: страница 'main' не найдена, пропускаю")
        return

    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(buttons, list):
            continue
        filtered = [b for b in buttons if not _is_import_btn(b)]
        if len(filtered) != len(buttons):
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'main'",
                (json.dumps(filtered, ensure_ascii=False),)
            )
            logger.info("Migration v133: убрано кнопок импорта с главной: %d (%s)",
                        len(buttons) - len(filtered), column_name)

    logger.info("Migration v133 applied: кнопки импорта убраны с главного экрана")


def migration_141(conn: sqlite3.Connection) -> None:
    """Версия 1.198: кнопка «🔌 Подключения» на экране «Показать подписку» (key_delivery).
    Ставится отдельной строкой над «Назад / На главную»: строки от «Назад» и ниже
    сдвигаются на одну вниз. Правит buttons_default и buttons_custom, если кнопки ещё нет."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_delivery'"
    ).fetchone()
    if not row:
        logger.info("Migration v141: страница 'key_delivery' не найдена, пропускаю")
        return
    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if any(b.get("id") == "btn_key_protocols" for b in buttons):
            continue
        back_row = next((b.get("row") for b in buttons if b.get("id") == "btn_key_delivery_back"), None)
        if back_row is None:
            back_row = max([int(b.get("row", 0)) for b in buttons] + [-1]) + 1
        for b in buttons:
            if int(b.get("row", 0)) >= int(back_row):
                b["row"] = int(b.get("row", 0)) + 1
        buttons.append({
            "id": "btn_key_protocols", "label": "🔌 Подключения", "color": "secondary",
            "row": int(back_row), "col": 0, "is_hidden": False, "action_type": "system", "action_value": None,
        })
        conn.execute(
            f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_delivery'",
            (json.dumps(buttons, ensure_ascii=False),)
        )
    logger.info("Migration v141 applied: btn_key_protocols добавлена на key_delivery")


def migration_142(conn: sqlite3.Connection) -> None:
    """Версия 1.201: кнопка «🔌 Подключения» → «🛡 AmneziaWG» на key_delivery.
    Меняет подпись только если её не правили вручную."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_delivery'"
    ).fetchone()
    if not row:
        return
    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue
        changed = False
        for b in buttons:
            if b.get("id") == "btn_key_protocols" and b.get("label") == "🔌 Подключения":
                b["label"] = "🛡 AmneziaWG"
                changed = True
        if changed:
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_delivery'",
                (json.dumps(buttons, ensure_ascii=False),)
            )
    logger.info("Migration v142 applied: кнопка btn_key_protocols переименована в AmneziaWG")


def migration_143(conn: sqlite3.Connection) -> None:
    """Версия 1.215: индексы для поиска ключа по sub_id (каждое обновление подписки) и client_uuid."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(vpn_keys)")}
    if "sub_id" in columns:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_vpn_keys_sub_id ON vpn_keys(sub_id)")
    if "client_uuid" in columns:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_vpn_keys_client_uuid ON vpn_keys(client_uuid)")
    logger.info("Migration v143 applied: индексы vpn_keys(sub_id), vpn_keys(client_uuid)")


def migration_147(conn: sqlite3.Connection) -> None:
    """Версия 1.280: «Связь с создателем» — таблицы чата установок с создателем."""
    from bot.services.creator_chat import ensure_tables
    ensure_tables(conn)
    logger.info("Migration v147 applied: creator_threads, creator_messages, creator_chat_local, help_orders")


def migration_148(conn: sqlite3.Connection) -> None:
    """Версия 1.281: скидки на заказы помощи (list_price_rub, discount_text) и учёт всех платежей заказа."""
    from bot.services.help_orders import ensure_tables
    ensure_tables(conn)
    logger.info("Migration v148 applied: help_orders (скидки), help_order_payments")


def migration_146(conn: sqlite3.Connection) -> None:
    """Версия 1.277: учёт устройств Happ (happ_devices) для предупреждений о лимите тарифа."""
    from bot.services.happ_devices import ensure_table
    ensure_table(conn)
    logger.info("Migration v146 applied: happ_devices")


def migration_145(conn: sqlite3.Connection) -> None:
    """Версия 1.226: CDN-пакеты (обход белых списков) — таблица cdn_packs и кнопка
    «🌐 CDN» на карточке ключа (key_details). Идемпотентно."""
    from database.db_cdn import create_table
    create_table(conn)
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_details'"
    ).fetchone()
    if row:
        for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
            raw = row[column_index]
            if not raw:
                continue
            try:
                buttons = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if any(b.get("id") == "btn_key_cdn" for b in buttons):
                continue
            next_row = max([int(b.get("row", 0)) for b in buttons] + [-1]) + 1
            buttons.append({
                "id": "btn_key_cdn", "label": "🌐 CDN (обход белых списков)", "color": "secondary",
                "row": next_row, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None,
            })
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_details'",
                (json.dumps(buttons, ensure_ascii=False),)
            )
    logger.info("Migration v145 applied: cdn_packs и кнопка btn_key_cdn")


def migration_144(conn: sqlite3.Connection) -> None:
    """Версия 1.218: прокрутки рулетки."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS roulette_spins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            telegram_id INTEGER NOT NULL,
            dice_value INTEGER,
            tier TEXT,
            prize_type TEXT,
            prize_amount INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_roulette_spins_user ON roulette_spins(user_id, created_at)")
    # Платная функция «roulette»: лицензиям и тарифам tier='full' добавляется
    # автоматически (как в миграции 114), custom-наборам — включать вручную.
    for table in ("partner_licenses", "license_tariffs"):
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not {"tier", "features"} <= columns:
            continue
        for row in conn.execute(f"SELECT rowid, features FROM {table} WHERE tier = 'full'").fetchall():
            current = {f for f in (row[1] or "").split(",") if f}
            current.add("roulette")
            conn.execute(f"UPDATE {table} SET features = ? WHERE rowid = ?", (",".join(sorted(current)), row[0]))
    # Кнопка «🎰 Рулетка» на главной странице (скрыта по умолчанию, показывается
    # кодом только когда рулетка включена и есть лицензия). Добавляется и в
    # стандартный набор, и в набор, изменённый админом через редактор.
    try:
        for col in ("buttons_default", "buttons_custom"):
            page = conn.execute(f"SELECT {col} FROM pages WHERE page_key = 'main'").fetchone()
            if not page or not page[0]:
                continue
            try:
                buttons = json.loads(page[0])
            except (TypeError, ValueError):
                continue
            if any(b.get("id") == "btn_roulette" for b in buttons):
                continue
            last_row = max((b.get("row", 0) for b in buttons), default=-1)
            buttons.append({
                "id": "btn_roulette", "label": "🎰 Рулетка", "color": "secondary",
                "row": last_row + 1, "col": 0, "is_hidden": True,
                "action_type": "internal", "action_value": "cmd_roulette",
            })
            conn.execute(f"UPDATE pages SET {col} = ? WHERE page_key = 'main'",
                         (json.dumps(buttons, ensure_ascii=False),))
    except sqlite3.Error as e:
        logger.warning("Migration v144: не удалось добавить кнопку рулетки на главную: %s", e)
    logger.info("Migration v144 applied: таблица roulette_spins, функция roulette для full-лицензий")


def migration_149(conn: sqlite3.Connection) -> None:
    """Версия 1.299: отчёт бота партнёра о реально действующих платных функциях
    (колонки в license_activations). Идемпотентно."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(license_activations)").fetchall()]
    for name in ("reported_features", "reported_at", "reported_checked_at", "reported_release"):
        if cols and name not in cols:
            conn.execute(f"ALTER TABLE license_activations ADD COLUMN {name} TEXT")
    logger.info("Migration v149 applied: license_activations.reported_*")


def _add_page_button(conn: sqlite3.Connection, page_key: str, button: dict, before_id: str | None = None) -> None:
    """Добавляет кнопку на страницу (и в стандартный, и в изменённый админом набор).
    before_id — поставить отдельной строкой перед строкой этой кнопки (её и ниже сдвинуть)."""
    for col in ("buttons_default", "buttons_custom"):
        page = conn.execute(f"SELECT {col} FROM pages WHERE page_key = ?", (page_key,)).fetchone()
        if not page or not page[0]:
            continue
        try:
            buttons = json.loads(page[0])
        except (TypeError, ValueError):
            continue
        if not isinstance(buttons, list) or any(b.get("id") == button["id"] for b in buttons):
            continue
        anchor = next((b for b in buttons if b.get("id") == before_id), None) if before_id else None
        if anchor is not None:
            row = int(anchor.get("row", 0))
            for b in buttons:
                if int(b.get("row", 0)) >= row:
                    b["row"] = int(b.get("row", 0)) + 1
        else:
            row = max((int(b.get("row", 0)) for b in buttons), default=-1) + 1
        buttons.append(dict(button, row=row, col=0))
        conn.execute(f"UPDATE pages SET {col} = ? WHERE page_key = ?",
                     (json.dumps(buttons, ensure_ascii=False), page_key))


def migration_150(conn: sqlite3.Connection) -> None:
    """Версия 1.301: бонусные дни за отзыв и сторис (заявки с проверкой админом),
    кнопки «🎁 Бонусные дни» на главной и «📡 Статус серверов» в справке.
    Обе функции выключены по умолчанию, кнопки скрыты, пока админ не включит."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bonus_task_claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            telegram_id INTEGER NOT NULL,
            task TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            file_id TEXT,
            days INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            decided_at TIMESTAMP,
            decided_by INTEGER
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bonus_task_claims_user ON bonus_task_claims(user_id, task, status)")
    try:
        _add_page_button(conn, "main", {
            "id": "btn_bonus_tasks", "label": "🎁 Бонусные дни", "color": "secondary",
            "is_hidden": True, "action_type": "internal", "action_value": "cmd_bonus_tasks",
        })
        _add_page_button(conn, "help", {
            "id": "btn_server_status", "label": "📡 Статус серверов", "color": "secondary",
            "is_hidden": True, "action_type": "internal", "action_value": "cmd_server_status",
        }, before_id="btn_back_main")
    except sqlite3.Error as e:
        logger.warning("Migration v150: не удалось добавить кнопки: %s", e)
    logger.info("Migration v150 applied: bonus_task_claims, кнопки бонусных дней и статуса серверов")


def migration_151(conn: sqlite3.Connection) -> None:
    """Версия 1.303: платная функция «bonus_tasks» (бонусные дни за отзыв и сторис).
    Лицензиям и тарифам tier='full' добавляется автоматически, custom — вручную."""
    for table in ("partner_licenses", "license_tariffs"):
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not {"tier", "features"} <= columns:
            continue
        for row in conn.execute(f"SELECT rowid, features FROM {table} WHERE tier = 'full'").fetchall():
            current = {f for f in (row[1] or "").split(",") if f}
            current.add("bonus_tasks")
            conn.execute(f"UPDATE {table} SET features = ? WHERE rowid = ?", (",".join(sorted(current)), row[0]))
    logger.info("Migration v151 applied: функция bonus_tasks для full-лицензий")


def migration_152(conn: sqlite3.Connection) -> None:
    """Версия 1.309: кнопка «🌐 CDN (обход белых списков)» на экране выдачи ключа
    (key_delivery) — в одной строке с «🛡 AmneziaWG». Если строки с AmneziaWG нет или в ней
    уже две кнопки — отдельной строкой над «Назад». Идемпотентно."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_delivery'"
    ).fetchone()
    if not row:
        return
    for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
        raw = row[column_index]
        if not raw:
            continue
        try:
            buttons = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if any(b.get("id") == "btn_key_cdn" for b in buttons):
            continue
        awg = next((b for b in buttons if b.get("id") == "btn_key_protocols"), None)
        new_btn = {
            "id": "btn_key_cdn", "label": "🌐 CDN (обход белых списков)", "color": "secondary",
            "is_hidden": False, "action_type": "system", "action_value": None,
        }
        in_row = [b for b in buttons if awg is not None and b.get("row") == awg.get("row")]
        if awg is not None and len(in_row) == 1:
            new_btn["row"], new_btn["col"] = int(awg.get("row", 0)), int(awg.get("col", 0)) + 1
        else:
            back_row = next((b.get("row") for b in buttons if b.get("id") == "btn_key_delivery_back"), None)
            if back_row is None:
                back_row = max([int(b.get("row", 0)) for b in buttons] + [-1]) + 1
            for b in buttons:
                if int(b.get("row", 0)) >= int(back_row):
                    b["row"] = int(b.get("row", 0)) + 1
            new_btn["row"], new_btn["col"] = int(back_row), 0
        buttons.append(new_btn)
        conn.execute(
            f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_delivery'",
            (json.dumps(buttons, ensure_ascii=False),)
        )
    logger.info("Migration v152 applied: btn_key_cdn добавлена на key_delivery")


def migration_153(conn: sqlite3.Connection) -> None:
    """Версия 1.310: кнопка CDN остаётся только на экране выдачи ключа (key_delivery) —
    с карточки ключа (key_details) убирается как дубль. Идемпотентно."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_details'"
    ).fetchone()
    if row:
        for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
            raw = row[column_index]
            if not raw:
                continue
            try:
                buttons = json.loads(raw)
            except (TypeError, ValueError):
                continue
            kept = [b for b in buttons if b.get("id") != "btn_key_cdn"]
            if len(kept) != len(buttons):
                conn.execute(
                    f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_details'",
                    (json.dumps(kept, ensure_ascii=False),)
                )
    logger.info("Migration v153 applied: btn_key_cdn убрана с key_details")


def migration_154(conn: sqlite3.Connection) -> None:
    """Версия 1.313: «Совместные акции» — таблицы collab_campaigns и collab_members.
    Данных партнёров в миграции нет: акции создаются админом в боте."""
    from database.db_collabs import create_tables
    create_tables(conn)
    logger.info("Migration v154 applied: collab_campaigns, collab_members")


def migration_155(conn: sqlite3.Connection) -> None:
    """Версия 1.314: совместные акции на сайте — в сайтовых покупках запоминаем
    применённый промокод и суммы (для аналитики акции и лимита активаций)."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(anonymous_purchases)").fetchall()}
    for col in ("promo_code_id", "promo_original_cents", "promo_discount_cents", "promo_final_cents"):
        if col not in existing:
            conn.execute(f"ALTER TABLE anonymous_purchases ADD COLUMN {col} INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_anon_purchases_promo ON anonymous_purchases(promo_code_id)")
    logger.info("Migration v155 applied: anonymous_purchases.promo_*")


def migration_156(conn: sqlite3.Connection) -> None:
    """Версия 1.321: платные функции «collabs» (совместные акции) и «connection_probe»
    (проверка подключений). Лицензиям и тарифам tier='full' добавляются автоматически."""
    for table in ("partner_licenses", "license_tariffs"):
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not {"tier", "features"} <= columns:
            continue
        for row in conn.execute(f"SELECT rowid, features FROM {table} WHERE tier = 'full'").fetchall():
            current = {f for f in (row[1] or "").split(",") if f}
            current.update({"collabs", "connection_probe"})
            conn.execute(f"UPDATE {table} SET features = ? WHERE rowid = ?", (",".join(sorted(current)), row[0]))
    logger.info("Migration v156 applied: функции collabs и connection_probe для full-лицензий")


def migration_160(conn: sqlite3.Connection) -> None:
    """Версия 1.375: раскладка с разделами на главной (откатана в 1.376, см. migration_161)."""
    logger.info("Migration v160: без изменений (раскладка откатана в 1.376)")


def migration_159(conn: sqlite3.Connection) -> None:
    """Версия 1.374: раскладка «Ещё» (откатана в 1.376, см. migration_161)."""
    logger.info("Migration v159: без изменений (раскладка откатана в 1.376)")


def migration_161(conn: sqlite3.Connection) -> None:
    """Версия 1.376: возврат главной вида «Приложение» к раскладке 1.373.

    Убирает кнопки «Ещё»/«Баланс и бонусы»/«Помощь» (1.374–1.375), возвращает на главную
    спрятанные кнопки и прежние ряды. Только там, где эти кнопки есть — то есть раскладка
    собрана автоматически; у остальных ничего не меняется."""
    import json as _json
    drop = {"btn_app_more", "btn_app_money", "btn_app_help"}
    unhide = {"btn_balance_topup", "btn_referral", "btn_help", "btn_ai_support",
              "btn_support", "btn_roulette", "btn_bonus_tasks"}
    core = {"btn_trial": (0, 0), "btn_connect": (0, 1), "btn_my_keys": (1, 0), "btn_buy_key": (1, 1),
            "btn_balance_topup": (2, 0), "btn_referral": (2, 1), "btn_ai_support": (3, 0), "btn_help": (3, 1)}

    def restore(raw):
        try:
            buttons = _json.loads(raw or "[]")
        except (TypeError, ValueError):
            return None
        if not isinstance(buttons, list) or not all(isinstance(b, dict) for b in buttons):
            return None
        if not any(b.get("id") in drop for b in buttons):
            return None
        buttons = [b for b in buttons if b.get("id") not in drop]
        for b in buttons:
            if b.get("id") in core:
                b["row"], b["col"] = core[b["id"]]
            if b.get("id") in unhide:
                b["is_hidden"] = False
        # остальные кнопки — под основными, начиная с 4-го ряда, в прежнем порядке
        next_row, prev = 4, None
        for b in sorted((x for x in buttons if x.get("id") not in core),
                        key=lambda x: (x.get("row", 0), x.get("col", 0))):
            if prev is not None and b.get("row", 0) != prev:
                next_row += 1
            prev = b.get("row", 0)
            b["row"] = next_row
        buttons.sort(key=lambda x: (x.get("row", 0), x.get("col", 0)))
        return _json.dumps(buttons, ensure_ascii=False)

    row = conn.execute("SELECT buttons_custom FROM pages WHERE page_key = 'main'").fetchone()
    if row and row[0]:
        new = restore(row[0])
        if new:
            conn.execute("UPDATE pages SET buttons_custom = ? WHERE page_key = 'main'", (new,))
    snap = conn.execute("SELECT value FROM settings WHERE key = 'main_view_snapshot:app'").fetchone()
    if snap and snap[0]:
        try:
            data = _json.loads(snap[0])
            new = restore(data.get("buttons_custom"))
            if new:
                data["buttons_custom"] = new
                conn.execute("UPDATE settings SET value = ? WHERE key = 'main_view_snapshot:app'",
                             (_json.dumps(data, ensure_ascii=False),))
        except (TypeError, ValueError):
            pass
    logger.info("Migration v161 applied: главная возвращена к раскладке 1.373")


def migration_158(conn: sqlite3.Connection) -> None:
    """Версия 1.371: посты канала с медиа — тип и file_id фото/видео/GIF."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(scheduled_channel_posts)")}
    if "media_type" not in columns:
        conn.execute("ALTER TABLE scheduled_channel_posts ADD COLUMN media_type TEXT")
    if "media_file_id" not in columns:
        conn.execute("ALTER TABLE scheduled_channel_posts ADD COLUMN media_file_id TEXT")
    logger.info("Migration v158 applied: медиа в постах канала")


def migration_157(conn: sqlite3.Connection) -> None:
    """Версия 1.322: платная функция «site_ai» (AI-помощник на сайте).
    Лицензиям и тарифам tier='full' добавляется автоматически, custom — вручную."""
    for table in ("partner_licenses", "license_tariffs"):
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not {"tier", "features"} <= columns:
            continue
        for row in conn.execute(f"SELECT rowid, features FROM {table} WHERE tier = 'full'").fetchall():
            current = {f for f in (row[1] or "").split(",") if f}
            current.add("site_ai")
            conn.execute(f"UPDATE {table} SET features = ? WHERE rowid = ?", (",".join(sorted(current)), row[0]))
    logger.info("Migration v157 applied: функция site_ai для full-лицензий")


def migration_162(conn: sqlite3.Connection) -> None:
    """Версия 1.388: кнопка «🗺 Маршрутизация» на карточке ключа (key_details) —
    клиент сам выбирает вариант профиля. Идемпотентно; показывается только когда
    выбор включён (см. _resolve_key_routing)."""
    row = conn.execute(
        "SELECT buttons_default, buttons_custom FROM pages WHERE page_key = 'key_details'"
    ).fetchone()
    if row:
        for column_index, column_name in ((0, "buttons_default"), (1, "buttons_custom")):
            raw = row[column_index]
            if not raw:
                continue
            try:
                buttons = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if any(b.get("id") == "btn_key_routing" for b in buttons):
                continue
            nav = [b for b in buttons if b.get("id") in ("btn_my_keys", "btn_back_main")]
            if nav:  # новая строка — над «Назад / На главную»
                next_row = min(int(b.get("row", 0)) for b in nav)
                for b in nav:
                    b["row"] = int(b.get("row", 0)) + 1
            else:
                next_row = max([int(b.get("row", 0)) for b in buttons] + [-1]) + 1
            buttons.append({
                "id": "btn_key_routing", "label": "🗺 Маршрутизация", "color": "secondary",
                "row": next_row, "col": 0, "is_hidden": False, "action_type": "system", "action_value": None,
            })
            conn.execute(
                f"UPDATE pages SET {column_name} = ? WHERE page_key = 'key_details'",
                (json.dumps(buttons, ensure_ascii=False),)
            )
    logger.info("Migration v162 applied: кнопка btn_key_routing на key_details")


def migration_163(conn: sqlite3.Connection) -> None:
    """Версия 1.390: сбрасывает опубликованный профиль «БС» (1.388–1.389 могли опубликовать его
    с правилами «Умного», пока база из GitHub не загрузилась) — заново соберётся при первом запросе."""
    conn.execute("DELETE FROM settings WHERE key IN ('routing_published_whitelist', 'routing_devices')")
    logger.info("Migration v163 applied: профиль БС будет опубликован заново")


def migration_164(conn: sqlite3.Connection) -> None:
    """Версия 1.392: платная функция «routing» (маршрутизация Happ/INCY и выбор клиентом).
    Лицензиям и тарифам tier='full' добавляется автоматически, custom — вручную."""
    for table in ("partner_licenses", "license_tariffs"):
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not {"tier", "features"} <= columns:
            continue
        for row in conn.execute(f"SELECT rowid, features FROM {table} WHERE tier = 'full'").fetchall():
            current = {f for f in (row[1] or "").split(",") if f}
            current.add("routing")
            conn.execute(f"UPDATE {table} SET features = ? WHERE rowid = ?", (",".join(sorted(current)), row[0]))
    logger.info("Migration v164 applied: функция routing для full-лицензий")


def migration_165(conn: sqlite3.Connection) -> None:
    """Версия 1.397: скидка на тарифы лицензий (discount_percent) и цены, где больший срок
    выгоднее: Рост 3990 → 3390, Максимум 6990 → 5690. Цены меняются только у тарифов с прежними
    стандартными названием, сроком и ценой — если вы правили их вручную, ничего не трогается."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='license_tariffs'").fetchone():
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(license_tariffs)")}
    if "discount_percent" not in columns:
        conn.execute("ALTER TABLE license_tariffs ADD COLUMN discount_percent INTEGER NOT NULL DEFAULT 0")
    for name, days, old, new_price in (("Рост", 180, 3990, 3390), ("Максимум", 365, 6990, 5690)):
        conn.execute(
            "UPDATE license_tariffs SET price_rub = ? WHERE name LIKE ? AND duration_days = ? AND price_rub = ?",
            (new_price, f"%{name}%", days, old),
        )
    logger.info("Migration v165 applied: скидки на тарифы лицензий, цены по сроку")


def migration_166(conn: sqlite3.Connection) -> None:
    """Версия 1.419: платная функция «block_check» (проверка блокировок IP серверов и нод).
    Лицензиям и тарифам tier='full' добавляется автоматически, custom — вручную."""
    for table in ("partner_licenses", "license_tariffs"):
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not {"tier", "features"} <= columns:
            continue
        for row in conn.execute(f"SELECT rowid, features FROM {table} WHERE tier = 'full'").fetchall():
            current = {f for f in (row[1] or "").split(",") if f}
            current.add("block_check")
            conn.execute(f"UPDATE {table} SET features = ? WHERE rowid = ?", (",".join(sorted(current)), row[0]))
    logger.info("Migration v166 applied: функция block_check для full-лицензий")


def migration_167(conn: sqlite3.Connection) -> None:
    """Версия 1.465: «Аналитика для админа» — журнал инцидентов и платная функция admin_insights
    (лицензиям и тарифам tier='full' добавляется автоматически, custom — вручную)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS admin_incidents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at DATETIME DEFAULT CURRENT_TIMESTAMP,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            detail TEXT
        )
    """)
    for table in ("partner_licenses", "license_tariffs"):
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not {"tier", "features"} <= columns:
            continue
        for row in conn.execute(f"SELECT rowid, features FROM {table} WHERE tier = 'full'").fetchall():
            current = {f for f in (row[1] or "").split(",") if f}
            current.add("admin_insights")
            conn.execute(f"UPDATE {table} SET features = ? WHERE rowid = ?", (",".join(sorted(current)), row[0]))
    logger.info("Migration v167 applied: журнал инцидентов и функция admin_insights")


def migration_168(conn: sqlite3.Connection) -> None:
    """Версия 1.467: лицензионная функция «client_cabinet» (личный кабинет клиента в виде таблицы)
    и скрытая кнопка «👤 Кабинет» на главной (показывается кодом, только когда кабинет включён)."""
    import json
    for table in ("partner_licenses", "license_tariffs"):
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not {"tier", "features"} <= columns:
            continue
        for row in conn.execute(f"SELECT rowid, features FROM {table} WHERE tier = 'full'").fetchall():
            current = {f for f in (row[1] or "").split(",") if f}
            current.add("client_cabinet")
            conn.execute(f"UPDATE {table} SET features = ? WHERE rowid = ?", (",".join(sorted(current)), row[0]))
    try:
        for col in ("buttons_default", "buttons_custom"):
            page = conn.execute(f"SELECT {col} FROM pages WHERE page_key = 'main'").fetchone()
            if not page or not page[0]:
                continue
            try:
                buttons = json.loads(page[0])
            except (TypeError, ValueError):
                continue
            if any(b.get("id") == "btn_cabinet" for b in buttons):
                continue
            last_row = max((b.get("row", 0) for b in buttons), default=-1)
            buttons.append({
                "id": "btn_cabinet", "label": "👤 Кабинет", "color": "secondary",
                "row": last_row + 1, "col": 0, "is_hidden": True,
                "action_type": "internal", "action_value": "cmd_cabinet",
            })
            conn.execute(f"UPDATE pages SET {col} = ? WHERE page_key = 'main'",
                         (json.dumps(buttons, ensure_ascii=False),))
    except sqlite3.Error as e:
        logger.warning("Migration v168: не удалось добавить кнопку кабинета на главную: %s", e)
    logger.info("Migration v168 applied: функция client_cabinet и кнопка кабинета")


def migration_169(conn: sqlite3.Connection) -> None:
    """AmneziaWG по тарифам: две галочки на тарифе. Существующим тарифам обычный AmneziaWG
    оставляем (как было до обновления), «для роутеров» — выключен; новые тарифы — 0/0."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(tariffs)")}
    for col in ("awg_enabled", "awg_router_enabled"):
        if col not in columns:
            conn.execute(f"ALTER TABLE tariffs ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0")
    conn.execute("UPDATE tariffs SET awg_enabled = 1")
    logger.info("Migration v169 applied: галочки AmneziaWG на тарифах")


def migration_170(conn: sqlite3.Connection) -> None:
    """Вход по Email: на адрес действует один последний код, в базе — только его подпись."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_login_codes (
            email TEXT PRIMARY KEY,
            code_hash TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            expires_at TIMESTAMP NOT NULL
        )
    """)
    logger.info("Migration v170 applied: email_login_codes table")


def migration_171(conn: sqlite3.Connection) -> None:
    """Метка источника: клиент и платёж из приложения."""
    conn.execute("ALTER TABLE users ADD COLUMN from_app INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE payments ADD COLUMN from_app INTEGER NOT NULL DEFAULT 0")
    logger.info("Migration v171 applied: users.from_app, payments.from_app")


def migration_172(conn: sqlite3.Connection) -> None:
    """Кто и где поставил лицензию: данные из отчёта бота партнёра."""
    for name, kind in (("bot_username", "TEXT"), ("bot_name", "TEXT"), ("owner_id", "INTEGER"), ("owner_name", "TEXT"),
                       ("clients", "INTEGER"), ("active_keys", "INTEGER")):
        conn.execute(f"ALTER TABLE license_activations ADD COLUMN {name} {kind}")
    logger.info("Migration v172 applied: license_activations.bot_*, owner_*, clients, active_keys")


def migration_173(conn: sqlite3.Connection) -> None:
    """Постоянный номер лицензии по дате первой установки."""
    conn.execute("ALTER TABLE partner_licenses ADD COLUMN install_no INTEGER")
    rows = conn.execute(
        "SELECT license_key FROM license_activations WHERE instance_id NOT LIKE 'legacy-%' "
        "GROUP BY license_key ORDER BY MIN(first_seen), license_key"
    ).fetchall()
    for number, row in enumerate(rows, 1):
        conn.execute("UPDATE partner_licenses SET install_no = ? WHERE license_key = ?", (number, row[0]))
    logger.info("Migration v173 applied: partner_licenses.install_no")



def migration_174(conn: sqlite3.Connection) -> None:
    """Метка источника для анонимных (сайт/приложение) заказов: та же идея,
    что и payments.from_app в v171, но для anonymous_purchases — туда
    v171 не попала колонка, хотя именно через эту таблицу идут все
    сайтовые/приложенские QR- и балансовые покупки и продления."""
    conn.execute("ALTER TABLE anonymous_purchases ADD COLUMN from_app INTEGER NOT NULL DEFAULT 0")
    logger.info("Migration v174 applied: anonymous_purchases.from_app")


def _norm_trial_phone(raw) -> str:
    """Локальная нормализация номера для бэкфилла (без импорта bot.* в миграциях)."""
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    return digits


def migration_175(conn: sqlite3.Connection) -> None:
    """Единый учёт выдачи пробного периода и защита от повторной выдачи.

    trial_claims — кто и в каком объёме уже получил пробник (Telegram,
    сайт-аккаунт, подтверждённый номер; scope 'account' или 'group:<id>').
    trial_abuse_events — попытки получить пробник повторно (для анализа).
    trial_blocks — запрет пробника конкретной личности (ручной или авто).
    trial_abuse_alerts — не чаще одного уведомления админам в сутки.

    Бэкфилл переносит уже выданные пробники из старого учёта, чтобы
    обновление не открыло повторную выдачу тем, кто брал пробник раньше.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS trial_claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            identity_kind TEXT NOT NULL,
            identity_value TEXT NOT NULL,
            scope TEXT NOT NULL DEFAULT 'account',
            channel TEXT NOT NULL DEFAULT 'legacy',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(identity_kind, identity_value, scope)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_trial_claims_identity "
        "ON trial_claims(identity_kind, identity_value)"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS trial_abuse_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            identity_kind TEXT NOT NULL,
            identity_value TEXT NOT NULL,
            scope TEXT NOT NULL DEFAULT 'account',
            channel TEXT NOT NULL DEFAULT 'unknown',
            reason TEXT NOT NULL DEFAULT 'already_used',
            ip TEXT,
            user_agent TEXT,
            detail TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_trial_abuse_identity "
        "ON trial_abuse_events(identity_kind, identity_value, created_at)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_trial_abuse_created "
        "ON trial_abuse_events(created_at)"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS trial_blocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            identity_kind TEXT NOT NULL,
            identity_value TEXT NOT NULL,
            reason TEXT,
            created_by TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(identity_kind, identity_value)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS trial_abuse_alerts (
            identity_kind TEXT NOT NULL,
            identity_value TEXT NOT NULL,
            alerted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(identity_kind, identity_value)
        )
    """)

    # --- бэкфилл выданных пробников (старый учёт) ---
    conn.execute(
        "INSERT OR IGNORE INTO trial_claims (identity_kind, identity_value, scope, channel) "
        "SELECT 'telegram', CAST(telegram_id AS TEXT), 'account', 'legacy' "
        "FROM users WHERE used_trial = 1"
    )
    conn.execute(
        "INSERT OR IGNORE INTO trial_claims (identity_kind, identity_value, scope, channel) "
        "SELECT 'telegram', CAST(u.telegram_id AS TEXT), 'group:' || t.group_id, 'legacy' "
        "FROM user_group_trials t JOIN users u ON u.id = t.user_id"
    )
    conn.execute(
        "INSERT OR IGNORE INTO trial_claims (identity_kind, identity_value, scope, channel) "
        "SELECT 'site_account', CAST(site_account_id AS TEXT), 'account', 'legacy' "
        "FROM anonymous_purchases "
        "WHERE yookassa_payment_id = 'trial' AND status IN ('paid', 'claimed') "
        "AND site_account_id IS NOT NULL"
    )
    conn.execute(
        "INSERT OR IGNORE INTO trial_claims (identity_kind, identity_value, scope, channel) "
        "SELECT 'telegram', CAST(sa.telegram_id AS TEXT), 'account', 'legacy' "
        "FROM anonymous_purchases ap JOIN site_accounts sa ON sa.id = ap.site_account_id "
        "WHERE ap.yookassa_payment_id = 'trial' AND ap.status IN ('paid', 'claimed') "
        "AND sa.telegram_id IS NOT NULL"
    )
    phone_rows = conn.execute(
        "SELECT DISTINCT COALESCE(NULLIF(sa.phone, ''), "
        "  CASE WHEN sa.provider = 'phone' THEN sa.provider_user_id END) AS phone "
        "FROM anonymous_purchases ap JOIN site_accounts sa ON sa.id = ap.site_account_id "
        "WHERE ap.yookassa_payment_id = 'trial' AND ap.status IN ('paid', 'claimed')"
    ).fetchall()
    for row in phone_rows:
        phone = _norm_trial_phone(row[0] if not isinstance(row, sqlite3.Row) else row["phone"])
        if phone:
            conn.execute(
                "INSERT OR IGNORE INTO trial_claims (identity_kind, identity_value, scope, channel) "
                "VALUES ('phone', ?, 'account', 'legacy')",
                (phone,),
            )
    logger.info("Migration v175 applied: trial_claims, trial_abuse_events, trial_blocks, trial_abuse_alerts")


def migration_176(conn: sqlite3.Connection) -> None:
    """Учёт Android-клиентов для пробников: каким приложением пришло устройство.

    trial_devices.client/device_label — чтобы админ видел, из какого клиента
    (ECLIPSE TV, Happ, INCY, v2rayTun и др.) устройство брало пробник.
    last_seen — когда устройство последний раз запрашивало подписку.
    """
    for table, columns in (
        ("trial_devices", (("client", "TEXT"), ("device_label", "TEXT"), ("last_seen", "TEXT"))),
        ("trial_device_blocks", (("client", "TEXT"), ("device_label", "TEXT"))),
    ):
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, kind in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    conn.execute(
        "UPDATE trial_devices SET last_seen = COALESCE(last_seen, first_seen)"
    )
    logger.info("Migration v176 applied: trial_devices/trial_device_blocks client, device_label, last_seen")


def migration_177(conn: sqlite3.Connection) -> None:
    """Платформа клиента и учёт злоупотреблений лимитом IP.

    users.platform / anonymous_purchases.platform — откуда пришёл клиент:
    telegram, web, android, android_tv, windows, ios, app. Нужно для
    раздельной статистики и развития функций под конкретную платформу.

    ip_abuse — по одному ряду на пользователя: сколько раз превышал лимит
    IP, когда последний раз, до какого времени временно заблокирован,
    постоянный ли он нарушитель. ip_abuse_events — журнал действий.
    """
    user_cols = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "platform" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN platform TEXT NOT NULL DEFAULT ''")
    ap_cols = {row[1] for row in conn.execute("PRAGMA table_info(anonymous_purchases)").fetchall()}
    if "platform" not in ap_cols:
        conn.execute("ALTER TABLE anonymous_purchases ADD COLUMN platform TEXT NOT NULL DEFAULT ''")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS ip_abuse (
            user_id INTEGER PRIMARY KEY,
            key_id INTEGER,
            strikes INTEGER NOT NULL DEFAULT 0,
            first_strike_at TEXT,
            last_strike_at TEXT,
            last_seen_at TEXT,
            last_used INTEGER NOT NULL DEFAULT 0,
            last_limit INTEGER NOT NULL DEFAULT 0,
            blocked_until TEXT,
            permanent INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ip_abuse_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            key_id INTEGER,
            used INTEGER NOT NULL DEFAULT 0,
            limit_ips INTEGER NOT NULL DEFAULT 0,
            action TEXT NOT NULL,
            detail TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_ip_abuse_events_user ON ip_abuse_events(user_id, created_at)"
    )

    # Бэкфилл платформы: telegram-бот, сайт и уже помеченные приложением клиенты.
    conn.execute("UPDATE users SET platform = 'telegram' WHERE platform = '' AND telegram_id > 0")
    conn.execute("UPDATE users SET platform = 'web' WHERE platform = '' AND telegram_id <= 0")
    conn.execute("UPDATE users SET platform = 'android' WHERE from_app = 1")
    conn.execute("UPDATE anonymous_purchases SET platform = 'web' WHERE platform = ''")
    conn.execute("UPDATE anonymous_purchases SET platform = 'android' WHERE from_app = 1")
    logger.info("Migration v177 applied: platform, ip_abuse, ip_abuse_events")


def _norm_phone_with_country(digits: str) -> str:
    """Телефон без кода страны → международный вид (v178).

    Та же логика, что в bot.services.trial_phone_registry.normalize_phone;
    здесь продублирована намеренно: миграция не должна зависеть от кода,
    который может измениться позже.
    """
    d = "".join(ch for ch in str(digits or "") if ch.isdigit())
    if len(d) == 11 and d.startswith("8"):
        return "7" + d[1:]
    if len(d) == 10 and d.startswith("9"):
        return "7" + d
    return d


def _merge_phone_accounts(conn: sqlite3.Connection, keep_id: int, drop_id: int, phone: str) -> None:
    """Вливает сайт-аккаунт drop в keep внутри соединения миграции (v178).

    Повторяет merge_site_account_into, но без второго соединения с базой:
    во время миграции открывать ещё одно нельзя — оно упрётся в блокировку.
    """
    keep = conn.execute(
        "SELECT id, provider, telegram_id, placeholder_user_id FROM site_accounts WHERE id = ?",
        (keep_id,),
    ).fetchone()
    drop = conn.execute(
        "SELECT id, provider, telegram_id, placeholder_user_id FROM site_accounts WHERE id = ?",
        (drop_id,),
    ).fetchone()
    if not keep or not drop or keep_id == drop_id:
        return
    if drop[1] not in ("phone", "telegram"):
        # вход через Google/Яндекс/VK потерялся бы при объединении
        logger.warning("Migration v178: аккаунт %s не объединён — вход через %s", drop_id, drop[1])
        return

    telegram_id = keep[2] or drop[2]
    keep_placeholder, drop_placeholder = keep[3], drop[3]
    owner = None
    if telegram_id:
        row = conn.execute("SELECT id FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        owner = row[0] if row else None
    if owner is None and not keep_placeholder and drop_placeholder:
        keep_placeholder = drop_placeholder  # чтобы ключи не остались без владельца
    if owner is None:
        owner = keep_placeholder
    for placeholder in {drop_placeholder, keep_placeholder if telegram_id else None} - {None, owner}:
        conn.execute("UPDATE vpn_keys SET user_id = ? WHERE user_id = ?", (owner, placeholder))
    conn.execute("UPDATE anonymous_purchases SET site_account_id = ? WHERE site_account_id = ?", (keep_id, drop_id))
    conn.execute("UPDATE trial_verified_phones SET site_account_id = ? WHERE site_account_id = ?", (keep_id, drop_id))
    conn.execute("DELETE FROM site_accounts WHERE id = ?", (drop_id,))
    conn.execute(
        "UPDATE site_accounts SET phone = ?, telegram_id = ?, placeholder_user_id = ? WHERE id = ?",
        (phone, telegram_id, keep_placeholder, keep_id),
    )
    conn.execute(
        "UPDATE site_accounts SET provider_user_id = ? WHERE id = ? AND provider = 'phone'",
        (phone, keep_id),
    )
    logger.info("Migration v178: аккаунт %s объединён с %s по номеру %s", drop_id, keep_id, phone)


def migration_178(conn: sqlite3.Connection) -> None:
    """Номер без кода страны — тот же человек, а не второй аккаунт.

    Номер, набранный как «909…» (без +7), сохранялся отдельной личностью:
    создавался пустой сайт-аккаунт без подписки, хотя в боте тот же номер
    уже был привязан к Telegram. Приводим сохранённые номера к виду
    «7909…» в реестре номеров, сайт-аккаунтах и отметках пробников;
    аккаунты-дубли объединяем, сохраняя покупки и ключи.
    """
    changed = 0

    # 1. Реестр номеров «номер → человек»
    registry = conn.execute(
        "SELECT id, phone_normalized, telegram_id, site_account_id FROM trial_verified_phones"
    ).fetchall()
    for rid, phone, telegram_id, site_account_id in registry:
        target = _norm_phone_with_country(phone)
        if not target or target == phone:
            continue
        other = conn.execute(
            "SELECT id FROM trial_verified_phones WHERE phone_normalized = ? AND id != ?",
            (target, rid),
        ).fetchone()
        if other:
            conn.execute(
                "UPDATE trial_verified_phones SET telegram_id = COALESCE(telegram_id, ?), "
                "site_account_id = COALESCE(site_account_id, ?) WHERE id = ?",
                (telegram_id, site_account_id, other[0]),
            )
            conn.execute("DELETE FROM trial_verified_phones WHERE id = ?", (rid,))
        else:
            conn.execute(
                "UPDATE trial_verified_phones SET phone_normalized = ? WHERE id = ?", (target, rid)
            )
        changed += 1

    # 2. Сайт-аккаунты: номер входа и привязанный номер
    accounts = conn.execute(
        "SELECT id, provider, provider_user_id, phone, telegram_id FROM site_accounts"
    ).fetchall()
    for account_id, provider, provider_user_id, phone, telegram_id in accounts:
        # предыдущее объединение могло убрать этот аккаунт — тогда он уже влит в другой
        if not conn.execute("SELECT 1 FROM site_accounts WHERE id = ?", (account_id,)).fetchone():
            continue
        by_phone_login = provider == "phone"
        raw = provider_user_id if by_phone_login else phone
        target = _norm_phone_with_country(raw)
        if not target or target == raw:
            continue
        other = conn.execute(
            "SELECT id, telegram_id FROM site_accounts WHERE id != ? AND "
            "((provider = 'phone' AND provider_user_id = ?) OR phone = ?) LIMIT 1",
            (account_id, target, target),
        ).fetchone()
        if other:
            other_id, other_telegram = other[0], other[1]
            # Оставляем аккаунт с Telegram (на нём подписка); если Telegram у
            # текущего — оставляем текущий, чтобы его сессия не потерялась.
            if not telegram_id and other_telegram:
                keep_id, drop_id = account_id, other_id
            else:
                keep_id, drop_id = other_id, account_id
            _merge_phone_accounts(conn, keep_id, drop_id, target)
            survive_id = keep_id
        else:
            survive_id = account_id
            if by_phone_login:
                conn.execute(
                    "UPDATE site_accounts SET provider_user_id = ? WHERE id = ?", (target, account_id)
                )
            conn.execute("UPDATE site_accounts SET phone = ? WHERE id = ?", (target, account_id))
        conn.execute(
            "UPDATE trial_verified_phones SET site_account_id = ? WHERE site_account_id = ?",
            (survive_id, account_id),
        )
        changed += 1

    # 3. Отметки пробников: номер — одна из личностей человека
    claims = conn.execute(
        "SELECT id, identity_value, scope FROM trial_claims WHERE identity_kind = 'phone'"
    ).fetchall()
    for claim_id, value, scope in claims:
        target = _norm_phone_with_country(value)
        if not target or target == value:
            continue
        duplicate = conn.execute(
            "SELECT id FROM trial_claims WHERE identity_kind = 'phone' AND identity_value = ? "
            "AND scope = ? AND id != ?",
            (target, scope, claim_id),
        ).fetchone()
        if duplicate:
            conn.execute("DELETE FROM trial_claims WHERE id = ?", (claim_id,))
        else:
            conn.execute("UPDATE trial_claims SET identity_value = ? WHERE id = ?", (target, claim_id))
        changed += 1

    logger.info("Migration v178 applied: номер без кода страны приведён к +7 (записей: %s)", changed)


def migration_179(conn: sqlite3.Connection) -> None:
    """Добивает дубли номеров без +7, которые v178 не смогла объединить.

    Если у «короткого» аккаунта (provider='phone') есть канонический
    тёзка с другим способом входа (Google/Яндекс/VK), v178 оставляла
    такой аккаунт как есть: объединять в сторону OAuth-аккаунта она
    избегала, чтобы не потерять вход. Здесь вливаем короткий аккаунт в
    канонический — вход через Google/Яндекс/VK у него сохраняется, а
    покупки и ключи переезжают к владельцу.
    """
    changed = 0
    accounts = conn.execute(
        "SELECT id, provider, provider_user_id, phone, telegram_id FROM site_accounts"
    ).fetchall()
    for account_id, provider, provider_user_id, phone, telegram_id in accounts:
        if not conn.execute("SELECT 1 FROM site_accounts WHERE id = ?", (account_id,)).fetchone():
            continue
        by_phone_login = provider == "phone"
        raw = provider_user_id if by_phone_login else phone
        target = _norm_phone_with_country(raw)
        if not target or target == raw:
            continue
        other = conn.execute(
            "SELECT id, telegram_id, provider FROM site_accounts WHERE id != ? AND "
            "((provider = 'phone' AND provider_user_id = ?) OR phone = ?) LIMIT 1",
            (account_id, target, target),
        ).fetchone()
        if not other:
            # дубля нет — просто приводим номер к международному виду
            if by_phone_login:
                conn.execute("UPDATE site_accounts SET provider_user_id = ? WHERE id = ?", (target, account_id))
            conn.execute("UPDATE site_accounts SET phone = ? WHERE id = ?", (target, account_id))
            changed += 1
            continue
        other_id, other_telegram, other_provider = other[0], other[1], other[2]
        # Оставляем аккаунт с Telegram (на нём подписка клиента)
        if telegram_id and not other_telegram:
            keep_id, drop_id = account_id, other_id
            drop_provider = other_provider
        else:
            keep_id, drop_id = other_id, account_id
            drop_provider = provider
        if drop_provider not in ("phone", "telegram"):
            logger.warning(
                "Migration v179: аккаунт %s не объединён — вход через %s", drop_id, drop_provider
            )
            continue
        _merge_phone_accounts(conn, keep_id, drop_id, target)
        changed += 1

    logger.info("Migration v179 applied: дубли номеров без +7 объединены (записей: %s)", changed)


def migration_180(conn: sqlite3.Connection) -> None:
    """Освобождает номера, отвязанные ДО исправления в v1.613.

    Раньше отвязка обнуляла только site_accounts.phone, а для аккаунтов,
    созданных входом по номеру, оставалась личность
    provider='phone' + provider_user_id=<номер>. Такой номер продолжали
    считать занятым и привязка с подтверждением звонком отклонялась
    «этот номер уже используется».

    Заодно убираем из общего реестра номеров ссылки на аккаунты, у которых
    этого номера больше нет (иначе повторная привязка молча не пишется
    в реестр, который читает бот).
    """
    freed_accounts = 0
    stale = conn.execute(
        "SELECT id, telegram_id, email FROM site_accounts "
        "WHERE provider = 'phone' AND phone IS NULL"
    ).fetchall()
    for account_id, telegram_id, email in stale:
        new_provider, new_id = None, None
        if telegram_id:
            candidate = str(telegram_id)
            busy = conn.execute(
                "SELECT id FROM site_accounts WHERE provider = 'telegram' "
                "AND provider_user_id = ? AND id != ?",
                (candidate, account_id),
            ).fetchone()
            if not busy:
                new_provider, new_id = "telegram", candidate
        if not new_provider and email:
            candidate = (email or "").strip().lower()
            busy = conn.execute(
                "SELECT id FROM site_accounts WHERE provider = 'email' "
                "AND LOWER(provider_user_id) = ? AND id != ?",
                (candidate, account_id),
            ).fetchone()
            if not busy:
                new_provider, new_id = "email", candidate
        if not new_provider:
            new_provider, new_id = "revoked", f"revoked-{account_id}"
        conn.execute(
            "UPDATE site_accounts SET provider = ?, provider_user_id = ? "
            "WHERE id = ? AND provider = 'phone' AND phone IS NULL",
            (new_provider, new_id, account_id),
        )
        freed_accounts += 1

    cleaned_registry = 0
    registry = conn.execute(
        "SELECT id, phone_normalized, telegram_id, site_account_id FROM trial_verified_phones"
    ).fetchall()
    for row_id, phone, telegram_id, site_account_id in registry:
        if not site_account_id:
            continue
        owner = conn.execute(
            "SELECT id FROM site_accounts WHERE id = ? AND "
            "(phone = ? OR (provider = 'phone' AND provider_user_id = ?))",
            (site_account_id, phone, phone),
        ).fetchone()
        if owner:
            continue
        conn.execute(
            "UPDATE trial_verified_phones SET site_account_id = NULL WHERE id = ?", (row_id,)
        )
        if not telegram_id:
            conn.execute("DELETE FROM trial_verified_phones WHERE id = ?", (row_id,))
        cleaned_registry += 1

    logger.info(
        "Migration v180 applied: освобождено старых номеров: %s, чистых записей реестра: %s",
        freed_accounts, cleaned_registry,
    )


def migration_181(conn: sqlite3.Connection) -> None:
    """Своя аватарка пользователя: отдельная таблица, чтобы не тащить BLOB
    в site_accounts и не ломать существующие запросы к аккаунту."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS account_avatars ("
        "account_id INTEGER PRIMARY KEY, "
        "image BLOB NOT NULL, "
        "mime TEXT NOT NULL DEFAULT 'image/jpeg', "
        "updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    )
    logger.info("Migration v181 applied: account_avatars table ready")


def migration_182(conn: sqlite3.Connection) -> None:
    """Индексы под частые запросы: вход на сайт ищет аккаунт по провайдеру,
    миграции номеров — по телефону. Без индексов это полный скан таблицы."""
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_site_accounts_provider "
        "ON site_accounts(provider, provider_user_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_site_accounts_phone "
        "ON site_accounts(phone)"
    )
    logger.info("Migration v182 applied: индексы site_accounts готовы")


def migration_183(conn: sqlite3.Connection) -> None:
    """Время создания заказа: нужно фоновой сверке Telegram-платежей (cards),
    когда Telegram не прислал боту successful_payment, а деньги в ЮKassa уже
    списаны. Без отметки времени нельзя понять, к какому заказу относится платёж."""
    _add_column(conn, "payments", "created_at TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_payments_cards_pending "
        "ON payments(payment_type, status, created_at)"
    )
    logger.info("Migration v183 applied: payments.created_at готова")


MIGRATIONS = {
    74: migration_74,
    75: migration_75,
    76: migration_76,
    77: migration_77,
    78: migration_78,
    79: migration_79,
    80: migration_80,
    81: migration_81,
    82: migration_82,
    83: migration_83,
    84: migration_84,
    85: migration_85,
    86: migration_86,
    87: migration_87,
    88: migration_88,
    89: migration_89,
    90: migration_90,
    91: migration_91,
    92: migration_92,
    93: migration_93,
    94: migration_94,
    95: migration_95,
    96: migration_96,
    97: migration_97,
    98: migration_98,
    99: migration_99,
    100: migration_100,
    101: migration_101,
    102: migration_102,
    103: migration_103,
    104: migration_104,
    105: migration_105,
    106: migration_106,
    107: migration_107,
    108: migration_108,
    109: migration_109,
    110: migration_110,
    111: migration_111,
    112: migration_112,
    113: migration_113,
    114: migration_114,
    115: migration_115,
    116: migration_116,
    117: migration_117,
    118: migration_118,
    119: migration_119,
    120: migration_120,
    121: migration_121,
    122: migration_122,
    123: migration_123,
    124: migration_124,
    126: migration_126,
    127: migration_127,
    128: migration_128,
    129: migration_129,
    130: migration_130,
    131: migration_131,
    132: migration_132,
    133: migration_133,
    134: migration_134,
    135: migration_135,
    136: migration_136,
    137: migration_137,
    138: migration_138,
    139: migration_139,
    140: migration_140,
    141: migration_141,
    142: migration_142,
    143: migration_143,
    144: migration_144,
    145: migration_145,
    146: migration_146,
    147: migration_147,
    148: migration_148,
    149: migration_149,
    150: migration_150,
    151: migration_151,
    152: migration_152,
    153: migration_153,
    154: migration_154,
    155: migration_155,
    156: migration_156,
    157: migration_157,
    158: migration_158,
    159: migration_159,
    160: migration_160,
    161: migration_161,
    162: migration_162,
    163: migration_163,
    164: migration_164,
    165: migration_165,
    166: migration_166,
    167: migration_167,
    168: migration_168,
    169: migration_169,
    170: migration_170,
    171: migration_171,
    172: migration_172,
    173: migration_173,
    174: migration_174,
    175: migration_175,
    176: migration_176,
    177: migration_177,
    178: migration_178,
    179: migration_179,
    180: migration_180,
    181: migration_181,
    182: migration_182,
    183: migration_183,
}



def run_migrations() -> None:
    """Обёртка v1.334: после миграций сбрасываем кэш настроек (миграции пишут в settings напрямую)."""
    try:
        _run_migrations_impl()
    finally:
        try:
            from database.db_settings import invalidate_settings_cache
            invalidate_settings_cache()
        except Exception:
            pass


def _backup_before_migration(current: int) -> None:
    """Копия базы перед миграцией (рядом с базой, хранятся 2 последние). Сбой копии не мешает запуску."""
    import sqlite3
    from database.connection import DB_PATH
    try:
        target = DB_PATH.with_name(f"{DB_PATH.name}.pre-v{current}.bak")
        src = sqlite3.connect(DB_PATH)
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        old = sorted(DB_PATH.parent.glob(f"{DB_PATH.name}.pre-v*.bak"), key=lambda p: p.stat().st_mtime)
        for p in old[:-2]:
            p.unlink(missing_ok=True)
        logger.info(f"💾 Копия БД перед миграцией: {target.name}")
    except Exception as e:
        logger.warning(f"Не удалось сделать копию БД перед миграцией: {e}")


def _run_migrations_impl() -> None:
    """
    Runs all necessary migrations.
    
    Logic:
    - version = 0 (new install): calls migration_initial → sets INITIAL_VERSION → applies incremental migrations up to LATEST_VERSION
    - version = LATEST_VERSION: does nothing
    - version < INITIAL_VERSION: error (need to update via intermediate version)
    - version >= INITIAL_VERSION: applies incremental migrations from MIGRATIONS
    """
    try:
        current = get_current_version()
        
        if current >= LATEST_VERSION:
            logger.info(f"✅ БД соответствует версии {LATEST_VERSION}. Миграция не требуется.")
            return
        
        # Protection: Database on an intermediate version that cannot be updated with compressed migrations
        if 0 < current < INITIAL_VERSION:
            raise RuntimeError(
                f"Версия БД ({current}) ниже минимально поддерживаемой ({INITIAL_VERSION}). "
                f"Сначала обновите бот до промежуточной версии, чтобы БД мигрировала до v{INITIAL_VERSION}."
            )
        
        logger.info(f"🔄 Требуется миграция БД с версии {current} до {LATEST_VERSION}")
        if current > 0:
            _backup_before_migration(current)

        with get_db() as conn:
            # New installation - creating a database from scratch
            if current == 0:
                migration_initial(conn)
                set_version(conn, INITIAL_VERSION)
                current = INITIAL_VERSION
            
            # Incremental migrations after the compressed baseline.
            for version in range(current + 1, LATEST_VERSION + 1):
                if version in MIGRATIONS:
                    logger.info(f"🚀 Применяю миграцию v{version}...")
                    MIGRATIONS[version](conn)
                    set_version(conn, version)
        
        logger.info(f"✅ Миграция успешная: БД обновлена до версии {LATEST_VERSION}")
        
    except Exception as e:
        logger.error(f"❌ Неуспешная миграция: {e}")
        raise
