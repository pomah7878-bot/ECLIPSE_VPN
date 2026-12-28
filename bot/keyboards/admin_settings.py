from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from typing import List, Dict, Any, Optional

from .admin_misc import back_button, home_button, state_pair_buttons

def bot_settings_kb(current_mode: str = 'subscription') -> InlineKeyboardMarkup:
    """
    Keyboard of the 'Bot Settings' section.

    Args:
        current_mode: The bot's current operating mode ('subscription' | 'key').
                      Only affects the label of the mode switch button.
    """
    builder = InlineKeyboardBuilder()
    builder.row(*state_pair_buttons(
        current_mode == 'subscription',
        'Подписка',
        'admin_select_bot_mode:subscription',
        'Ключи',
        'admin_select_bot_mode:key',
        right_active_emoji='🟢',
    ))
    try:
        from bot.handlers.admin.main_view import view_label
        _view = view_label().split(" ", 1)[1]
    except Exception:
        _view = 'Классический'
    try:
        from database.requests import get_menu_min_width, is_channel_gate_enabled
        _w = get_menu_min_width()
        _gate = 'вкл' if is_channel_gate_enabled() else 'выкл'
    except Exception:
        _w, _gate = 40, 'выкл'
    try:
        from bot.services import button_icons as bi
        _brand_text = ('🟢 Иконки ECLIPSE — выключить' if bi.bundled_active()
                       else '✨ Иконки ECLIPSE — включить')
    except Exception:
        _brand_text = '✨ Иконки ECLIPSE — включить'
    # По две кнопки в ряд; подписи короткие, но с текущим значением
    builder.row(
        InlineKeyboardButton(text='🔄 Обновления', callback_data='admin_update_bot'),
        InlineKeyboardButton(text='🌐 Интеграции', callback_data='admin_integrations'),
    )
    builder.row(
        InlineKeyboardButton(text='✏️ Тексты бота', callback_data='admin_edit_texts'),
        # Подпись всегда «Вид главной»: раньше здесь стояло название текущего вида
        # («Приложение»/«Классика»), и кнопку было не найти в настройках.
        InlineKeyboardButton(
            text=f'🏠 Вид главной: {"Классика" if _view == "Классический" else _view}',
            callback_data='admin_main_view',
        ),
    )
    builder.row(
        InlineKeyboardButton(text=f'🔒 Канал: {_gate}', callback_data='admin_channel_gate'),
        InlineKeyboardButton(text=f"📏 Меню: {_w if _w else 'выкл'}", callback_data='admin_menu_width'),
    )
    builder.row(
        InlineKeyboardButton(text=_brand_text, callback_data='admin_btn_icons_brand_toggle'),
    )
    builder.row(
        InlineKeyboardButton(text='📥 Логи', callback_data='admin_logs_menu'),
        InlineKeyboardButton(text='🛑 Остановить', callback_data='admin_stop_bot'),
    )
    builder.row(back_button('admin_panel'), home_button())
    return builder.as_markup()


def bot_mode_toggle_confirm_kb(target_mode: str) -> InlineKeyboardMarkup:
    """
    Confirmation keyboard for switching bot mode.

    Args:
        target_mode: Mode to switch to ('subscription' | 'key')
    """
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text='✅ Да, переключить',
                             callback_data=f'admin_set_bot_mode:{target_mode}'),
        InlineKeyboardButton(text='❌ Отмена', callback_data='admin_bot_settings'),
    )
    return builder.as_markup()


def extensions_diagnostics_kb(setting_buttons: Optional[List[Dict[str, str]]] = None) -> InlineKeyboardMarkup:
    """Custom extension diagnostic screen keyboard."""
    builder = InlineKeyboardBuilder()
    for button in setting_buttons or []:
        text = str(button.get('text') or '').strip()
        callback_data = str(button.get('callback_data') or '').strip()
        if text and callback_data:
            builder.row(InlineKeyboardButton(text=text, callback_data=callback_data))
    builder.row(InlineKeyboardButton(text='🔄 Обновить', callback_data='admin_extensions_diagnostics'))
    builder.row(back_button('admin_panel'), home_button())
    return builder.as_markup()


def custom_reset_preview_kb() -> InlineKeyboardMarkup:
    """Hidden customization reset preview keyboard."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text='🧹 Сбросить кастомизацию', callback_data='admin_custom_reset_confirm'))
    builder.row(InlineKeyboardButton(text='❌ Отмена', callback_data='admin_custom_reset_cancel'))
    return builder.as_markup()


def custom_reset_cancel_kb() -> InlineKeyboardMarkup:
    """Hidden customization reset phrase input keyboard."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text='❌ Отмена', callback_data='admin_custom_reset_cancel'))
    return builder.as_markup()


def custom_reset_done_kb() -> InlineKeyboardMarkup:
    """Hidden customization reset completion keyboard."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text='⚙️ Настройки бота', callback_data='admin_bot_settings'))
    builder.row(home_button())
    return builder.as_markup()


def trial_settings_kb(enabled: bool, tariff_name: Optional[str]=None, mode: str='account', device_guard_label: Optional[str]=None, abuse_label: Optional[str]=None) -> InlineKeyboardMarkup:
    """
    Trial subscription control keyboard.
    
    Args:
        enabled: Whether trial subscription is enabled
        tariff_name: Name of the selected tariff or None
        mode: 'account' (один пробник на аккаунт) или 'per_group' (по группам)
    """
    builder = InlineKeyboardBuilder()
    builder.row(*state_pair_buttons(
        enabled,
        'Включено',
        'admin_trial_set:1',
        'Выключено',
        'admin_trial_set:0',
    ))
    mode_label = '🎯 На весь аккаунт' if mode == 'account' else '📂 По группам тарифов'
    builder.row(InlineKeyboardButton(text=f'⚙️ Режим: {mode_label}', callback_data='admin_trial_toggle_mode'))
    builder.row(InlineKeyboardButton(text='✏️ Изменить текст', callback_data='admin_trial_edit_text'))
    tariff_label = tariff_name if tariff_name else 'не задан'
    builder.row(InlineKeyboardButton(text=f'📋 Общий тариф: {tariff_label}', callback_data='admin_trial_select_tariff'))
    if abuse_label:
        builder.row(InlineKeyboardButton(text=abuse_label, callback_data='admin_trial_abuse'))
    if device_guard_label:
        builder.row(InlineKeyboardButton(text=device_guard_label, callback_data='admin_trial_devices'))
    builder.row(back_button('admin_payments'), home_button())
    return builder.as_markup()

def expired_key_autodelete_settings_kb(enabled: bool, days: int) -> InlineKeyboardMarkup:
    """Клавиатура настроек автоудаления истекших ключей."""
    builder = InlineKeyboardBuilder()
    builder.row(*state_pair_buttons(
        enabled,
        'Включено',
        'admin_autodelete_set:1',
        'Выключено',
        'admin_autodelete_set:0',
    ))
    builder.row(InlineKeyboardButton(text=f'📅 Дней до удаления: {days}', callback_data='admin_autodelete_edit_days'))
    builder.row(InlineKeyboardButton(text='✏️ Изменить текст уведомления', callback_data='admin_autodelete_edit_text'))
    builder.row(back_button('admin_payments'), home_button())
    return builder.as_markup()


def trial_tariff_select_kb(tariffs: List[Dict[str, Any]], selected_id: Optional[int]=None) -> InlineKeyboardMarkup:
    """
    Keyboard for selecting a tariff for a trial subscription.
    
    Displays all tariffs except Admin Tariff.
    
    Args:
        tariffs: List of all tariffs (including inactive ones)
        selected_id: ID of the currently selected tariff
    """
    builder = InlineKeyboardBuilder()
    for tariff in tariffs:
        if tariff.get('name') == 'Admin Tariff' or str(tariff.get('name') or '').startswith('Совместная акция: '):
            continue
        status = '🟢' if tariff.get('is_active') else '⚪'
        is_selected = tariff['id'] == selected_id
        selected_suffix = ' — выбрано' if is_selected else ''
        builder.row(InlineKeyboardButton(text=f"{status} {tariff['name']} ({tariff['duration_days']} дн.){selected_suffix}", callback_data=f"admin_trial_set_tariff:{tariff['id']}"))
    builder.row(back_button('admin_trial'), home_button())
    return builder.as_markup()

def trial_edit_text_cancel_kb() -> InlineKeyboardMarkup:
    """Keyboard for undoing trial subscription text editing."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text='❌ Отмена', callback_data='admin_trial'))
    return builder.as_markup()

def referral_main_kb(enabled: bool, reward_type: str, levels: List[Dict[str, Any]]) -> InlineKeyboardMarkup:
    """
    Main menu of the referral system.
    
    Args:
        enabled: Whether the system is enabled
        reward_type: Reward type ('days' or 'balance')
        levels: List of levels [{level_number, percent, enabled}, ...]
    """
    builder = InlineKeyboardBuilder()
    toggle_text = '🟢 Выключить' if enabled else '⚪ Включить'
    builder.row(InlineKeyboardButton(text=toggle_text, callback_data='admin_referral_toggle'))
    if reward_type == 'days':
        type_text = '📅 Режим: Дни к ключу'
    else:
        type_text = '💰 Режим: На баланс'
    builder.row(InlineKeyboardButton(text=type_text, callback_data='admin_referral_toggle_type'))
    for level in levels:
        level_num = level['level_number']
        percent = level['percent']
        is_enabled = level['enabled']
        status = '🟢' if is_enabled else '⚪'
        builder.row(InlineKeyboardButton(text=f'{status} Уровень {level_num}: {percent}%', callback_data=f'admin_referral_level:{level_num}'))
    builder.row(InlineKeyboardButton(text='📝 Реферальная страница', callback_data='admin_referral_conditions'))
    builder.row(back_button('admin_marketing'), home_button())
    return builder.as_markup()

def referral_level_kb(level_num: int, percent: int, enabled: bool) -> InlineKeyboardMarkup:
    """
    Level editing keyboard.
    
    Args:
        level_num: Level number (1-3)
        percent: Current percentage
        enabled: Whether the level is enabled
    """
    builder = InlineKeyboardBuilder()
    toggle_text = '🟢 Выключить' if enabled else '⚪ Включить'
    builder.row(InlineKeyboardButton(text=toggle_text, callback_data=f'admin_referral_level_toggle:{level_num}'))
    builder.row(InlineKeyboardButton(text=f'📊 Процент: {percent}%', callback_data=f'admin_referral_level_percent:{level_num}'))
    builder.row(back_button('admin_referral'), home_button())
    return builder.as_markup()

def referral_back_kb() -> InlineKeyboardMarkup:
    """Keyboard to return to the referral system menu."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text='❌ Отмена', callback_data='admin_referral'))
    return builder.as_markup()


def integrations_menu_kb() -> InlineKeyboardMarkup:
    """Меню раздела «Интеграции» — теперь разбито на категории, чтобы не
    показывать один длинный список из 20+ кнопок."""
    builder = InlineKeyboardBuilder()
    # По две кнопки в ряд; подписи короче, смысл тот же
    builder.row(
        InlineKeyboardButton(text='🌐 Сайт и витрина', callback_data='admin_integrations_site'),
        InlineKeyboardButton(text='🔐 Вход на сайт', callback_data='admin_integrations_auth'),
    )
    builder.row(
        InlineKeyboardButton(text='📞 Телефон (Zvonok)', callback_data='admin_integrations_zvonok'),
        InlineKeyboardButton(text='⚙️ Лимиты устройств', callback_data='admin_integrations_limits'),
    )
    builder.row(
        InlineKeyboardButton(text='📱 Happ', callback_data='admin_integrations_happ'),
        InlineKeyboardButton(text='⚡ INCY', callback_data='admin_integrations_incy'),
    )
    builder.row(InlineKeyboardButton(text='🤖 AI-суппорт: ключи и настройки', callback_data='admin_integrations_apikeys'))
    builder.row(back_button('admin_bot_settings'), home_button())
    return builder.as_markup()


def integrations_site_menu_kb() -> InlineKeyboardMarkup:
    """Подменю «Сайт и витрина» — домен, бренд, приложение, витрина."""
    from database.requests import is_start_balance_button_enabled, is_welcome_page_enabled, get_welcome_template_id, WELCOME_TEMPLATES, get_cabinet_theme_id, CABINET_THEMES, get_shop_theme_id, SHOP_THEMES, get_webapp_url_backup, get_cloudflare_api_token
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text='🌐 Домен сайта', callback_data='admin_edit_webapp_url'))
    cf_label = '☁️ Cloudflare API-токен' + (': настроен ✅' if get_cloudflare_api_token() else ' (не задан)')
    builder.row(InlineKeyboardButton(text=cf_label, callback_data='admin_edit_cloudflare_token'))
    backup_label = '🔁 Резервный домен' + (f': {get_webapp_url_backup()}' if get_webapp_url_backup() else ' (не задан)')
    builder.row(InlineKeyboardButton(text=backup_label, callback_data='admin_edit_webapp_url_backup'))
    if get_webapp_url_backup():
        builder.row(InlineKeyboardButton(text='🔄 Сделать резервный основным', callback_data='admin_swap_webapp_url_ask'))
    builder.row(InlineKeyboardButton(text='🔐 Turnstile site key', callback_data='admin_edit_turnstile_site_key'))
    builder.row(InlineKeyboardButton(text='🏷 Название бренда', callback_data='admin_edit_brand_name'))
    builder.row(InlineKeyboardButton(text='🖼 Логотип (сайт + бот)', callback_data='admin_edit_logo'))
    builder.row(InlineKeyboardButton(text='📱 Своё приложение', callback_data='admin_edit_own_app'))
    # Раньше здесь была отдельная общая кнопка «📥 Кнопки импорта на
    # главной» (включала/выключала все три сразу, без учёта лицензии) —
    # убрана как избыточная и вводившая в заблуждение: показ каждой
    # кнопки (Happ/INCY/Karing, включая на главном экране) теперь решает
    # ТОЛЬКО переключатель ниже + лицензионная фича app_import.
    builder.row(InlineKeyboardButton(
        text='📲 Кнопки импорта в кабинете (Happ/INCY/Karing)',
        callback_data='admin_integrations_cabinet_import',
    ))
    builder.row(InlineKeyboardButton(
        text='💰 Кнопка пополнения баланса: ✅' if is_start_balance_button_enabled() else '💰 Кнопка пополнения баланса: ❌',
        callback_data='admin_toggle_start_balance_button',
    ))
    builder.row(InlineKeyboardButton(
        text='🛬 Витрина для новых (/welcome): ✅' if is_welcome_page_enabled() else '🛬 Витрина для новых (/welcome): ❌',
        callback_data='admin_toggle_welcome_page',
    ))
    from bot.services import server_status as _server_status
    builder.row(InlineKeyboardButton(
        text='📡 Статус серверов (/status): ✅' if _server_status.is_enabled() else '📡 Статус серверов (/status): ❌',
        callback_data='admin_toggle_status_page',
    ))
    from database.requests import SITE_STYLES, get_site_style_id
    style_id = get_site_style_id()
    builder.row(InlineKeyboardButton(
        text=f"🎨 Оформление сайта: {SITE_STYLES[style_id]['label'] if style_id else 'свой набор'}",
        callback_data='admin_site_style_menu',
    ))
    builder.row(InlineKeyboardButton(
        text='🖼 Демо всех тем (страница /themes)',
        callback_data='admin_themes_demo',
    ))
    builder.row(back_button('admin_integrations'), home_button())
    return builder.as_markup()


def integrations_auth_menu_kb() -> InlineKeyboardMarkup:
    """Подменю «Способы входа на сайт» — все 6 способов с переключателями."""
    from database.requests import is_site_auth_method_enabled
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text='🔵 Google OAuth', callback_data='admin_edit_oauth:google'),
        InlineKeyboardButton(
            text='✅ Вкл' if is_site_auth_method_enabled('google') else '❌ Выкл',
            callback_data='admin_toggle_auth_method:google',
        ),
    )
    builder.row(
        InlineKeyboardButton(text='🟡 Яндекс OAuth', callback_data='admin_edit_oauth:yandex'),
        InlineKeyboardButton(
            text='✅ Вкл' if is_site_auth_method_enabled('yandex') else '❌ Выкл',
            callback_data='admin_toggle_auth_method:yandex',
        ),
    )
    builder.row(
        InlineKeyboardButton(text='🔷 VK OAuth', callback_data='admin_edit_oauth:vk'),
        InlineKeyboardButton(
            text='✅ Вкл' if is_site_auth_method_enabled('vk') else '❌ Выкл',
            callback_data='admin_toggle_auth_method:vk',
        ),
    )
    builder.row(
        InlineKeyboardButton(text='🔑 Вход по коду из бота', callback_data='admin_noop'),
        InlineKeyboardButton(
            text='✅ Вкл' if is_site_auth_method_enabled('code') else '❌ Выкл',
            callback_data='admin_toggle_auth_method:code',
        ),
    )
    builder.row(
        InlineKeyboardButton(text='📱 Вход по номеру телефона', callback_data='admin_noop'),
        InlineKeyboardButton(
            text='✅ Вкл' if is_site_auth_method_enabled('phone') else '❌ Выкл',
            callback_data='admin_toggle_auth_method:phone',
        ),
    )
    builder.row(
        InlineKeyboardButton(text='📧 Вход по Email', callback_data='admin_noop'),
        InlineKeyboardButton(
            text='✅ Вкл' if is_site_auth_method_enabled('email') else '❌ Выкл',
            callback_data='admin_toggle_auth_method:email',
        ),
    )
    builder.row(InlineKeyboardButton(text='✉️ Настроить почту (SMTP)', callback_data='admin_integrations_smtp'))
    builder.row(back_button('admin_integrations'), home_button())
    return builder.as_markup()


def _mask_secret(value: str) -> str:
    """Секрет для показа в кнопке: только последние 4 символа."""
    if not value:
        return 'не задан'
    return '•' * max(0, len(value) - 4) + value[-4:] if len(value) > 8 else '•' * len(value)


def integrations_smtp_menu_kb() -> InlineKeyboardMarkup:
    """Подменю «Почта (SMTP)»: поля, проверка отправки и переключатель входа по Email.

    Значения берутся действующие: из админки, а если поле пустое — из
    secrets.env (см. bot.services.email_sender.smtp_config).
    """
    from bot.services.email_sender import smtp_config
    from database.requests import is_site_auth_method_enabled

    cfg = smtp_config()
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=f"Хост: {cfg['host'] or 'не задан'}", callback_data='admin_edit_smtp:host'))
    builder.row(InlineKeyboardButton(
        text=f"Порт: {cfg['port'] or '465'}", callback_data='admin_edit_smtp:port'))
    builder.row(InlineKeyboardButton(
        text=f"Логин: {cfg['user'] or 'не задан'}", callback_data='admin_edit_smtp:user'))
    builder.row(InlineKeyboardButton(
        text=f"Пароль: {_mask_secret(cfg['password'])}", callback_data='admin_edit_smtp:password'))
    builder.row(InlineKeyboardButton(
        text=f"Отправитель: {cfg['from'] or 'не задан'}", callback_data='admin_edit_smtp:from'))
    builder.row(InlineKeyboardButton(text='📨 Проверить отправку', callback_data='admin_smtp_test'))
    builder.row(
        InlineKeyboardButton(text='📧 Вход по Email', callback_data='admin_noop'),
        InlineKeyboardButton(
            text='✅ Вкл' if is_site_auth_method_enabled('email') else '❌ Выкл',
            callback_data='admin_toggle_auth_method:email',
        ),
    )
    builder.row(back_button('admin_integrations_auth'), home_button())
    return builder.as_markup()


def integrations_cabinet_import_menu_kb() -> InlineKeyboardMarkup:
    """Подменю «Кнопки импорта в кабинете» — независимый переключатель на
    каждое приложение (Happ/INCY/Karing) в веб-кабинете (/) и на сайте
    (/shop). Это ОТДЕЛЬНАЯ настройка от лицензионной фичи app_import —
    та решает, доступен ли импорт вообще, а эта — какие именно из трёх
    кнопок показывать, если он доступен."""
    from database.requests import CABINET_IMPORT_APPS, is_cabinet_import_app_enabled
    builder = InlineKeyboardBuilder()
    for app, label in CABINET_IMPORT_APPS.items():
        builder.row(
            InlineKeyboardButton(text=label, callback_data='admin_noop'),
            InlineKeyboardButton(
                text='✅ Вкл' if is_cabinet_import_app_enabled(app) else '❌ Выкл',
                callback_data=f'admin_toggle_cabinet_import:{app}',
            ),
        )
    builder.row(back_button('admin_integrations_site'), home_button())
    return builder.as_markup()


def integrations_zvonok_menu_kb() -> InlineKeyboardMarkup:
    """Подменю «Верификация телефона (Zvonok)» — API Key, свой Campaign
    ID для КАЖДОГО из пяти официальных способов, и текущий активный способ."""
    from database.requests import (
        get_zvonok_public_key, get_zvonok_campaign_id, get_zvonok_pincode_campaign_id,
        get_zvonok_flashcall_real_campaign_id, get_zvonok_voice_code_campaign_id,
        get_zvonok_press_digit_campaign_id, get_zvonok_verification_method,
        get_zvonok_proxy_url, ZVONOK_METHODS,
    )
    method = get_zvonok_verification_method()
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=f"📞 Zvonok API Key: {'✅ задан' if get_zvonok_public_key() else 'не задан'}",
        callback_data='admin_edit_zvonok_public_key',
    ))
    builder.row(InlineKeyboardButton(
        text=f"📱 Способ верификации: {ZVONOK_METHODS[method]}",
        callback_data='admin_zvonok_method_menu',
    ))
    builder.row(InlineKeyboardButton(
        text=f"☎️ ID (Звонок на проверочный номер): {'✅' if get_zvonok_campaign_id() else '—'}",
        callback_data='admin_edit_zvonok_campaign_id',
    ))
    builder.row(InlineKeyboardButton(
        text=f"⚡ ID (Flash Call): {'✅' if get_zvonok_flashcall_real_campaign_id() else '—'}",
        callback_data='admin_edit_zvonok_flashcall_real_campaign_id',
    ))
    builder.row(InlineKeyboardButton(
        text=f"📟 ID (Ввод кода при звонке): {'✅' if get_zvonok_pincode_campaign_id() else '—'}",
        callback_data='admin_edit_zvonok_pincode_campaign_id',
    ))
    builder.row(InlineKeyboardButton(
        text=f"🗣 ID (Диктовка кода роботом): {'✅' if get_zvonok_voice_code_campaign_id() else '—'}",
        callback_data='admin_edit_zvonok_voice_code_campaign_id',
    ))
    builder.row(InlineKeyboardButton(
        text=f"🔢 ID (Подтверждение звонком): {'✅' if get_zvonok_press_digit_campaign_id() else '—'}",
        callback_data='admin_edit_zvonok_press_digit_campaign_id',
    ))
    builder.row(InlineKeyboardButton(
        text=f"🌐 Прокси для Zvonok: {'✅ задан' if get_zvonok_proxy_url() else 'не задан'}",
        callback_data='admin_edit_zvonok_proxy_url',
    ))
    builder.row(InlineKeyboardButton(text='📡 Постбек (мгновенное подтверждение)', callback_data='admin_zvonok_postback_info'))
    builder.row(back_button('admin_integrations'), home_button())
    return builder.as_markup()


def integrations_zvonok_method_menu_kb() -> InlineKeyboardMarkup:
    """Подменю выбора одного из пяти способов верификации звонком."""
    from database.requests import get_zvonok_verification_method, ZVONOK_METHODS
    current = get_zvonok_verification_method()
    builder = InlineKeyboardBuilder()
    for method_id, label in ZVONOK_METHODS.items():
        mark = "✅ " if method_id == current else ""
        builder.row(InlineKeyboardButton(text=f"{mark}{label}", callback_data=f'admin_set_zvonok_method:{method_id}'))
    builder.row(back_button('admin_integrations_zvonok'), home_button())
    return builder.as_markup()


def integrations_client_app_menu_kb(app: str) -> InlineKeyboardMarkup:
    """Подменю настроек конкретного приложения (Happ или INCY) — у
    каждого приложения СВОЙ реальный набор параметров (см.
    CLIENT_TOGGLE_LABELS_BY_APP — по официальной документации обоих,
    у них разные заголовки и разное поведение, несмотря на общий
    движок). Provider ID (happ-proxy.com) актуален ТОЛЬКО для Happ — у
    INCY отдельная система (web.incy-panel.com), не интегрированная."""
    from database.requests import (
        get_happ_provider_id, is_client_toggle_enabled, CLIENT_APPS,
        CLIENT_TOGGLE_LABELS_BY_APP, get_incy_update_interval_hours,
    )
    app_label = CLIENT_APPS[app]
    builder = InlineKeyboardBuilder()

    if app == 'happ':
        happ_provider_status = "✅ задан" if get_happ_provider_id() else "не задан"
        builder.row(InlineKeyboardButton(
            text=f"🆔 Happ Provider ID: {happ_provider_status}",
            callback_data='admin_edit_happ_provider_id',
        ))
        builder.row(InlineKeyboardButton(
            text="🌐 happ-proxy.com API (лимиты, HWID, push)",
            callback_data='admin_happ_proxy_menu',
        ))
        builder.row(InlineKeyboardButton(
            text="🗺 Маршрутизация (routing)",
            callback_data='admin_happ_routing_menu',
        ))
        builder.row(InlineKeyboardButton(
            text="📊 Устройства Happ (лимит тарифа)",
            callback_data='admin_happ_devices',
        ))

    _icons = {'autoconnect': '⚡', 'sort_ping': '📊', 'notify_expire': '🔔', 'auto_update': '🔄', 'hide_settings': '🔒', 'hide_url': '🔗', 'announce': '📢', 'hide_check': '🙈', 'fragmentation': '🧩', 'autorouting': '🗺', 'tcp_ping': '📡', 'info_line': 'ℹ️'}
    for toggle, label in CLIENT_TOGGLE_LABELS_BY_APP[app].items():
        builder.row(
            InlineKeyboardButton(text=f"{_icons[toggle]} {label}", callback_data=f'admin_happ_info:{app}:{toggle}'),
            InlineKeyboardButton(
                text='✅ Вкл' if is_client_toggle_enabled(app, toggle) else '❌ Выкл',
                callback_data=f'admin_toggle_client_setting:{app}:{toggle}',
            ),
        )

    if app == 'incy':
        interval = get_incy_update_interval_hours()
        interval_status = f"{interval} ч." if interval else "не задан (по умолчанию у приложения)"
        builder.row(InlineKeyboardButton(
            text=f"⏱ Интервал автообновления: {interval_status}",
            callback_data='admin_edit_incy_update_interval',
        ))
        builder.row(InlineKeyboardButton(
            text="🗺 Маршрутизация (routing)",
            callback_data='admin_happ_routing_menu',
        ))
        builder.row(InlineKeyboardButton(
            text="🧭 INCY из панели 3x-ui (что где настраивать)",
            callback_data='admin_incy_panel_info',
        ))

    builder.row(back_button('admin_integrations'), home_button())
    return builder.as_markup()


def happ_proxy_menu_kb() -> InlineKeyboardMarkup:
    """Подменю «happ-proxy.com API» — лимитированные ссылки (InstallID),
    привязка домена, просмотр HWID по ключу, push-уведомления и
    remote-команды. provider_code на практике совпадает с Happ Provider ID
    (личный кабинет happ-proxy.com показывает один код и для заголовка
    подписки, и для API) — если отдельно не задан, автоматически
    используется уже сохранённый Provider ID."""
    from database.requests import get_happ_proxy_provider_code, get_happ_proxy_auth_key, get_happ_install_limit, get_setting
    builder = InlineKeyboardBuilder()

    provider_code = get_happ_proxy_provider_code()
    provider_code_own = get_setting('happ_proxy_provider_code', '')
    auth_key = get_happ_proxy_auth_key()
    configured = bool(provider_code and auth_key)

    if provider_code and not provider_code_own:
        provider_code_status = "✅ задан (= Provider ID)"
    elif provider_code:
        provider_code_status = "✅ задан"
    else:
        provider_code_status = "не задан"
    builder.row(InlineKeyboardButton(
        text=f"🔑 provider_code: {provider_code_status}",
        callback_data='admin_edit_happ_proxy_provider_code',
    ))
    builder.row(InlineKeyboardButton(
        text=f"🔑 auth_key: {'✅ задан' if auth_key else 'не задан'}",
        callback_data='admin_edit_happ_proxy_auth_key',
    ))
    from database.requests import is_happ_install_enabled
    builder.row(InlineKeyboardButton(
        text=f"🔗 Лимит устройств Happ: {'✅ вкл' if is_happ_install_enabled() else '⚪ выкл (держит панель)'}",
        callback_data='admin_toggle_happ_install',
    ))
    builder.row(InlineKeyboardButton(
        text=f"🔢 Лимит устройств по умолчанию: {get_happ_install_limit()}",
        callback_data='admin_edit_happ_install_limit',
    ))

    if configured:
        builder.row(InlineKeyboardButton(text="📡 HWID по ключу", callback_data='admin_happ_proxy_hwid_lookup'))
        builder.row(InlineKeyboardButton(text="📋 Список лимитированных ссылок", callback_data='admin_happ_proxy_list_installs'))
        builder.row(InlineKeyboardButton(text="🔢 Изменить лимит ссылки ключа", callback_data='admin_happ_proxy_edit_limit'))
        builder.row(InlineKeyboardButton(text="⏯ Вкл/выкл ссылку ключа", callback_data='admin_happ_proxy_toggle_link'))
        builder.row(InlineKeyboardButton(text="📢 Push всем", callback_data='admin_happ_proxy_push_all'))
        builder.row(InlineKeyboardButton(text="📨 Push по ключу", callback_data='admin_happ_proxy_push_key'))
        builder.row(InlineKeyboardButton(text="🔄 Обновить подписку у всех", callback_data='admin_happ_proxy_refresh_all'))
        builder.row(InlineKeyboardButton(text="🔄 Обновить подписку у ключа", callback_data='admin_happ_proxy_refresh_key'))
        builder.row(InlineKeyboardButton(text="🌐 Сменить домен подписки у всех", callback_data='admin_happ_proxy_change_domain_all'))
    else:
        builder.row(InlineKeyboardButton(
            text="ℹ️ Сначала задайте provider_code и auth_key",
            callback_data='admin_happ_proxy_menu',
        ))

    builder.row(back_button('admin_integrations_happ'), home_button())
    return builder.as_markup()


def happ_routing_menu_kb() -> InlineKeyboardMarkup:
    """Подменю «Маршрутизация (routing)» — необязательный заголовок
    'routing' в подписке Happ (happ.su/main/dev-docs → Геонастройки).
    По умолчанию режим 'disabled' — ничего не отправляется и не меняется
    для существующих клиентов."""
    from database.requests import (
        get_happ_routing_mode, get_happ_routing_profile_json,
        get_happ_routing_profile_name, get_effective_brand_name,
    )

    mode = get_happ_routing_mode()
    profile_json = get_happ_routing_profile_json()
    profile_name = None
    if profile_json:
        try:
            import json
            profile_name = json.loads(profile_json).get('Name')
        except Exception:
            profile_name = None

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=f"📝 JSON-профиль: {'✅ свой (' + profile_name + ')' if (profile_json and profile_name) else ('✅ свой задан' if profile_json else 'по умолчанию (ECLIPSE)')}",
        callback_data='admin_edit_happ_routing_profile',
    ))
    if not profile_json:
        default_name = get_happ_routing_profile_name() or get_effective_brand_name()
        builder.row(InlineKeyboardButton(
            text=f"✏️ Название профиля: {default_name}",
            callback_data='admin_edit_happ_routing_name',
        ))

    if not profile_json:
        from database.requests import get_happ_routing_variant
        variant = get_happ_routing_variant()
        builder.row(
            InlineKeyboardButton(text=('✅ ' if variant == 'smart' else '') + '🧠 Умный',
                                 callback_data='admin_set_happ_routing_variant:smart'),
            InlineKeyboardButton(text=('✅ ' if variant == 'whitelist' else '') + '🏦 БС (whitelist)',
                                 callback_data='admin_set_happ_routing_variant:whitelist'),
        )
        builder.row(InlineKeyboardButton(
            text=('✅ ' if variant == 'ideal' else '') + '🇷🇺 Идеальный для РФ (максимум для России)',
            callback_data='admin_set_happ_routing_variant:ideal',
        ))

    if not profile_json:
        from database.requests import get_routing_user_choice_enabled
        builder.row(InlineKeyboardButton(
            text=f"👤 Выбор клиентом: {'✅ вкл' if get_routing_user_choice_enabled() else '⚪ выкл'}",
            callback_data='admin_toggle_routing_user_choice',
        ))

    from database.requests import get_routing_direct_servers
    builder.row(InlineKeyboardButton(
        text=f"📡 Серверы напрямую (честный пинг): {'✅ вкл' if get_routing_direct_servers() else '⚪ выкл'}",
        callback_data='admin_toggle_routing_direct_servers',
    ))

    mode_labels = {
        'disabled': '⚪ Выключено (заголовок не отправляется)',
        'add': '➕ Добавить профиль (add)',
        'onadd': '⚡ Добавить и активировать (onadd)',
        'off': '🚫 Отключить маршрутизацию у клиента (off)',
    }
    for m, label in mode_labels.items():
        text = f"✅ {label}" if m == mode else label
        builder.row(InlineKeyboardButton(text=text, callback_data=f'admin_set_happ_routing_mode:{m}'))

    builder.row(back_button('admin_integrations_happ'), home_button())
    return builder.as_markup()


def integrations_apikeys_menu_kb() -> InlineKeyboardMarkup:
    """Подменю «AI-суппорт: ключи и настройки» — вкл/выкл, AI-провайдеры, веб-поиск."""
    from database.requests import is_ai_support_enabled
    builder = InlineKeyboardBuilder()
    status = '🟢 Включён' if is_ai_support_enabled() else '⚪ Выключен'
    builder.row(InlineKeyboardButton(text=f'AI-суппорт: {status}', callback_data='admin_toggle_ai_support'))
    builder.row(InlineKeyboardButton(text='🤖 Ключ AI (Groq)', callback_data='admin_edit_groq_key'))
    builder.row(InlineKeyboardButton(text='✨ Ключ AI (Gemini)', callback_data='admin_edit_gemini_key'))
    builder.row(InlineKeyboardButton(text='🟢 Ключ AI (NVIDIA)', callback_data='admin_edit_nvidia_key'))
    builder.row(InlineKeyboardButton(text='🔍 Ключ веб-поиска (Tavily)', callback_data='admin_edit_tavily_key'))
    builder.row(InlineKeyboardButton(text='🌐 AI на сайте', callback_data='admin_site_ai'))
    builder.row(back_button('admin_integrations'), home_button())
    return builder.as_markup()


def integrations_limits_menu_kb() -> InlineKeyboardMarkup:
    """Подменю «Ограничения устройств» — HWID/IP, удаление с панели."""
    from database.requests import get_device_limit_type, DEVICE_LIMIT_TYPES
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=f"📱 Ограничение устройств: {DEVICE_LIMIT_TYPES[get_device_limit_type()]['label']}",
        callback_data='admin_device_limit_type_menu',
    ))
    from database.requests import get_setting as _get_setting
    _notify_user_on = (_get_setting('device_limit_notify_user', '1') or '1') != '0'
    _notify_admin_on = (_get_setting('device_limit_notify_admin', '1') or '1') != '0'
    builder.row(InlineKeyboardButton(
        text=f"🔔 Клиентам о лимите: {'🟢 Вкл' if _notify_user_on else '⚪ Выкл'}",
        callback_data='admin_toggle_devlimit_notify:user',
    ))
    builder.row(InlineKeyboardButton(
        text=f"🔔 Мне о лимите: {'🟢 Вкл' if _notify_admin_on else '⚪ Выкл'}",
        callback_data='admin_toggle_devlimit_notify:admin',
    ))
    from bot.services.panel_only_cleanup import get_panel_cleanup_delay_days
    builder.row(InlineKeyboardButton(
        text=f"🧹 Удаление с панели через: {get_panel_cleanup_delay_days()} дн.",
        callback_data='admin_edit_panel_cleanup_days',
    ))
    builder.row(back_button('admin_integrations'), home_button())
    return builder.as_markup()


def integrations_edit_cancel_kb(back_callback: str = 'admin_integrations') -> InlineKeyboardMarkup:
    """Клавиатура отмены при вводе значения интеграции. «Отмена» ведёт в
    конкретное подменю (back_callback) — это уже эквивалент «Назад»;
    «На главную» добавлена отдельно, чтобы не выходить из режима ввода
    через два тапа, если админ передумал возвращаться в интеграции."""
    builder = InlineKeyboardBuilder()
    builder.row(back_button(back_callback), home_button())
    return builder.as_markup()



def happ_devices_kb() -> InlineKeyboardMarkup:
    """Экран «Устройства Happ»: выбор лимита тарифа и вкл/выкл предупреждений."""
    from bot.services import happ_devices as hd
    current = hd.get_limit()
    builder = InlineKeyboardBuilder()
    presets = [20, 50, 100, 200, 500]
    builder.row(*[
        InlineKeyboardButton(
            text=f"{'✅ ' if n == current else ''}{n}",
            callback_data=f'admin_happ_dev_limit:{n}',
        ) for n in presets
    ])
    builder.row(InlineKeyboardButton(
        text=f"🔔 Предупреждения: {'✅ вкл' if hd.alerts_enabled() else '❌ выкл'}",
        callback_data='admin_happ_dev_alerts',
    ))
    builder.row(back_button('admin_integrations_happ'), home_button())
    return builder.as_markup()
