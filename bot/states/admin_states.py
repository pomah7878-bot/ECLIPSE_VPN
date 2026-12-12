"""
FSM status for the admin panel.

Managing multi-step administrator dialogs.
"""
from aiogram.fsm.state import State, StatesGroup


class AdminStates(StatesGroup):
    """Admin panel states."""
    
    # ========== Main menu ==========
    admin_menu = State()  # Admin main screen
    custom_reset_confirm_phrase = State()  # Hidden customization reset confirmation phrase
    waiting_for_autodelete_days = State()  # Ввод числа дней для автоудаления истёкших ключей

    # ========== Интеграции (домен, AI, OAuth) ==========
    integrations_menu = State()          # Экран статуса интеграций
    edit_webapp_url = State()            # Ввод домена сайта
    edit_webapp_url_backup = State()     # Ввод резервного домена сайта
    edit_cloudflare_api_token = State()  # Ввод Cloudflare API-токена
    edit_turnstile_site_key = State()    # Ввод Turnstile site key
    edit_panel_cleanup_days = State()    # Ввод задержки удаления неактивных ключей с панели
    edit_happ_provider_id = State()      # Ввод Happ Provider ID
    edit_happ_proxy_provider_code = State()  # Ввод provider_code для API happ-proxy.com
    edit_happ_proxy_auth_key = State()       # Ввод auth_key для API happ-proxy.com
    edit_happ_install_limit = State()        # Ввод лимита устройств для новых лимитированных ссылок
    happ_proxy_hwid_lookup = State()         # Ввод ID ключа для просмотра HWID по лимитированной ссылке
    happ_proxy_push_all_text = State()       # Ввод текста push-уведомления для рассылки всем
    happ_proxy_push_key_id = State()         # Ввод ID ключа для точечного push-уведомления
    happ_proxy_push_key_text = State()       # Ввод текста push-уведомления для конкретного ключа
    happ_proxy_refresh_key_id = State()      # Ввод ID ключа для принудительного обновления подписки
    happ_proxy_edit_limit_key_id = State()   # Ввод ID ключа для изменения лимита его лимитированной ссылки
    happ_proxy_edit_limit_value = State()    # Ввод нового значения лимита
    happ_proxy_toggle_key_id = State()       # Ввод ID ключа для вкл/выкл его лимитированной ссылки
    happ_proxy_change_domain_value = State()  # Ввод нового домена для remote-команды смены домена подписки
    edit_happ_routing_profile = State()      # Ввод JSON-профиля маршрутизации Happ
    edit_menu_min_width = State()            # Ввод ширины меню (символов)
    edit_happ_routing_name = State()         # Ввод названия (Name) дефолтного профиля маршрутизации
    edit_logo = State()                  # Загрузка логотипа (фото)
    edit_incy_update_interval = State()  # Ввод интервала автообновления INCY (часы)
    edit_zvonok_public_key = State()     # Ввод Zvonok API Public Key
    edit_zvonok_campaign_id = State()    # Ввод Zvonok Campaign ID
    edit_zvonok_pincode_campaign_id = State()  # Ввод Zvonok Campaign ID (пин-код)
    # ========== Почта (SMTP) для входа по Email ==========
    edit_smtp_host = State()        # SMTP-хост (smtp.mail.ru и т.п.)
    edit_smtp_port = State()        # SMTP-порт (465/587)
    edit_smtp_user = State()        # Логин ящика
    edit_smtp_password = State()    # Пароль приложения
    edit_smtp_from = State()        # Адрес отправителя
    edit_smtp_test_to = State()     # Адрес для проверочного письма
    edit_zvonok_flashcall_real_campaign_id = State()  # Ввод Zvonok Campaign ID (Flash Call)
    edit_zvonok_voice_code_campaign_id = State()  # Ввод Zvonok Campaign ID (диктовка кода)
    edit_zvonok_press_digit_campaign_id = State()  # Ввод Zvonok Campaign ID (нажать цифру)
    edit_zvonok_proxy_url = State()      # Ввод HTTP-прокси для Zvonok (обход гео-редиректа)
    edit_groq_key = State()              # Ввод ключа Groq (AI)
    edit_gemini_key = State()            # Ввод ключа Gemini (AI, резервный лейн)
    edit_nvidia_key = State()            # Ввод ключа NVIDIA NIM (AI, дополнительный лейн)
    edit_brand_name = State()            # Ввод названия бренда (для текстов AI)
    edit_own_app_name = State()          # Ввод названия собственного приложения
    edit_own_app_url = State()           # Ввод ссылки на собственное приложение
    edit_tavily_key = State()            # Ввод ключа Tavily (веб-поиск AI)
    edit_oauth_client_id = State()       # Ввод Client ID OAuth-провайдера
    edit_oauth_client_secret = State()   # Ввод Client Secret OAuth-провайдера

    # ========== Server management ==========
    servers_list = State()           # Server list
    server_view = State()            # View a specific server
    edit_server_inbound_group = State()  # Ввод номера группы inbound'ов (маркер --N)
    edit_server_public_ip = State()      # Ввод публичного IP сервера (для виджета «Защищено»)
    
    # ========== Adding a server (step-by-step dialogue) ==========
    add_server_auth_method = State() # Authentication method selection
    add_server_name = State()        # Step 1: Title
    add_server_url = State()         # Step 2: Panel URL
    add_server_api_token = State()   # Step 3: 3X-UI API token
    add_server_login = State()       # Step 3: Login
    add_server_password = State()    # Step 4: Password
    add_server_confirm = State()     # Confirmation after verification
    
    # ========== Editing the server ==========
    edit_server = State()            # Editing with navigation through parameters
    
    # ========== Deleting a server ==========
    delete_server_confirm = State()  # Deletion confirmation
    
    # ========== Section “Payments” ==========
    payments_menu = State()          # Main payment screen
    cards_setup_token = State()      # Entering the YuKassa token

    # ========== Setting up QR payment YuKassa ==========
    qr_setup_shop_id = State()       # Entering Shop ID
    qr_setup_secret_key = State()    # Enter Secret Key

    # ========== WATA setup ==========
    wata_setup_token = State()       # Entering the WATA JWT token

    # ========== Setting up Platega ==========
    platega_setup_merchant = State()  # Enter Merchant ID Platega
    platega_setup_secret = State()    # Enter Secret Platega

    # ========== Cardlink setup ==========
    cardlink_setup_shop_id = State()    # Enter Shop ID Cardlink
    cardlink_setup_api_token = State()  # Entering Cardlink API token

    # ========== Referral system ==========
    referral_menu = State()          # Main menu of the referral system
    referral_level_edit = State()    # Editing a Level
    waiting_balance_amount = State()    # Entering the balance amount
    waiting_coefficient = State()        # Entering the coefficient
    support_waiting_message = State()    # Entering a message to the user/response in support
    promocode_add_code = State()
    promocode_add_discount = State()
    promocode_add_expires = State()
    promocode_add_limit = State()
    promocode_edit_value = State()
    collab_new_title = State()       # Совместная акция: название партнёра
    collab_edit_value = State()      # Совместная акция: значение поля
    collab_issue_user = State()      # Совместная акция: участник для бесплатного ключа
    site_ai_edit_value = State()     # AI на сайте: значение настройки
    coupon_setting_value = State()
    coupon_generate_discount = State()
    coupon_generate_lifetime = State()
    coupon_generate_count = State()
    
    # ========== Editing messages (universal editor) ==========
    waiting_for_message = State()    # Waiting for a new message (same for all editors)
    waiting_for_link_url = State()   # Waiting for link URL to be entered
    waiting_for_link_button_name = State()  # Waiting for the link button name to be entered
    extension_setting_value = State()  # Entering a custom extension setting value
    
    # ========== Tariff management ==========
    tariffs_list = State()           # List of tariffs
    tariff_view = State()            # View a specific tariff
    
    # ========== Adding a tariff (step-by-step dialogue) ==========
    add_tariff_name = State()        # Step 1: Title
    add_tariff_price_cents = State() # Step 2: Price in cents
    add_tariff_price_stars = State() # Step 3: Price in stars
    add_tariff_price_rub = State()   # Step 4: Price in rubles (cards)
    add_tariff_duration = State()    # Step 5: Duration
    add_tariff_traffic_limit = State() # Step 6: Data Limit (GB)
    add_tariff_max_ips = State()     # Step 7: Device Limit (IP)
    add_tariff_confirm = State()     # Confirmation

    # ========== Edit tariff ==========
    edit_tariff = State()            # Editing with navigation through parameters
    
    # ========== Newsletter ==========
    broadcast_menu = State()         # Mailing main screen
    broadcast_waiting_message = State()      # Waiting for a message to be sent
    broadcast_waiting_notify_days = State()  # Waiting for number of days to notify
    
    # ========== Section “Users” ==========
    users_menu = State()             # Section main screen
    users_list = State()             # List of users with pagination
    user_view = State()              # View a specific user
    waiting_user_id = State()        # Waiting for telegram_id input
    admin_edit_contact_phone = State()  # Админ меняет телефон клиента без подтверждения
    admin_edit_contact_email = State()  # Админ меняет почту клиента без подтверждения
    
    # ========== VPN Key Management ==========
    key_view = State()               # View a specific key
    key_extend_days = State()        # Entering the number of days to extend
    key_change_traffic = State()     # Entering a new traffic limit
    
    # ========== Adding a key by administrator ==========
    add_key_server = State()         # Server selection
    add_key_inbound = State()        # Selecting inbound (protocol)
    add_key_traffic = State()        # Entering traffic limit (GB)
    add_key_days = State()           # Enter validity period (days)
    add_key_confirm = State()        # Creation Confirmation
    
    # ========== Management of tariff groups ==========
    group_add_name = State()         # Entering a new group name
    group_edit_name = State()        # Entering a new group name
    tariff_select_group = State()    # Selecting a group when adding a tariff
    server_select_group = State()    # Selecting a group when adding a server

    # Публикация постов в маркетинговый канал
    channel_post_text = State()      # Ввод текста поста
    channel_post_date = State()      # Ввод даты публикации
    channel_post_time = State()      # Ввод времени публикации
    channel_post_preview = State()   # Экран превью перед подтверждением
    channel_settings_input = State() # Ввод username маркетингового канала
    channel_footer_input = State()   # Ввод своего HTML-подвала постов канала

    # Импорт вручную созданных клиентов панели
    import_orphan_telegram_id = State()  # Ввод Telegram ID/username для привязки
    cdn_setting_value = State()      # Ввод значения настройки CDN
    cdn_provider_value = State()     # Ввод ключа/каталога/цены для данных CDN у провайдера
    cdn_key_volume = State()         # Ввод объёма CDN-пакета ключа (ГБ)
    cdn_tariff_gb = State()          # Ввод объёма CDN, входящего в тариф (ГБ)

    # Whitelabel-лицензии партнёров (визуальный раздел меню админки)
    license_create_name = State()          # Ввод имени партнёра
    license_tariff_create_name = State()   # Ввод названия тарифа на продажу
    license_tariff_create_price = State()  # Ввод цены тарифа на продажу
    license_tariff_edit_name = State()     # Редактирование названия существующего тарифа
    license_tariff_edit_discount = State()  # Скидка (%) на тариф лицензии
    license_tariff_edit_price = State()    # Редактирование цены существующего тарифа
    my_license_enter_code = State()        # Партнёр вводит код лицензии, выданный напрямую
    creator_chat_message = State()         # Установка пишет сообщение создателю
    creator_reply = State()                # Создатель вводит ответ установке
    help_offer_custom = State()            # Создатель вводит «Название | цена» своего предложения
    help_offer_price = State()             # Создатель вводит цену своей услуги в предложении
    help_offer_desc = State()              # Создатель вводит описание работ в предложении
    help_price_title = State()             # Прайс помощи: название новой услуги
    help_price_price = State()             # Прайс помощи: цена новой услуги
    help_price_note = State()              # Прайс помощи: пояснение новой услуги
    help_price_edit = State()              # Прайс помощи: правка поля существующей услуги
    help_executor_edit = State()           # Создатель вводит сведения об исполнителе для условий
    help_decline_reason = State()          # Создатель вводит причину отказа в заказе
    help_decline_refund = State()          # Создатель вводит сумму возврата при отказе
    help_discount = State()                # Создатель вводит скидку на заказ (% или рубли)
    help_order_close = State()             # Создатель закрывает заказ: «возврат | причина»

    channel_post_edit_text = State()  # Ввод нового текста взамен существующего поста в очереди


# ============================================================================
# SERVER SETTINGS
# ============================================================================

SERVER_COMMON_PARAMS = [
    {
        "key": "name",
        "label": "Название",
        "hint": "например: Server-DE, Германия-1",
        "validate": lambda x: len(x) >= 2,
        "error": "Название должно быть минимум 2 символа"
    },
    {
        "key": "panel_url",
        "label": "URL панели",
        "hint": "например: https://192.168.1.1:2053/secretpath/ или просто 192.168.1.1:2053",
        "validate": lambda x: len(x.strip()) >= 5 and ":" in x,
        "error": "Введите корректную ссылку с портом, например: https://123.45.67.89:2053/api/"
    },
]

SERVER_API_TOKEN_PARAM = {
    "key": "api_token",
    "label": "API-ключ",
    "hint": "создайте отдельный токен в настройках безопасности 3X-UI и отправьте его сюда",
    "validate": lambda x: len(x.strip()) >= 8,
    "error": "API-ключ должен содержать минимум 8 символов"
}

SERVER_LOGIN_PARAMS = [
    {
        "key": "login",
        "label": "Логин",
        "hint": "логин для входа в панель",
        "validate": lambda x: len(x) >= 1,
        "error": "Введите логин"
    },
    {
        "key": "password",
        "label": "Пароль",
        "hint": "пароль для входа в панель",
        "validate": lambda x: len(x) >= 1,
        "error": "Введите пароль"
    },
]

SERVER_PARAMS = SERVER_COMMON_PARAMS + SERVER_LOGIN_PARAMS


def get_server_params(auth_method: str = "login_password") -> list:
    """Returns server fields for the selected authentication method."""
    if auth_method == "api_token":
        return SERVER_COMMON_PARAMS + [SERVER_API_TOKEN_PARAM]
    return SERVER_COMMON_PARAMS + SERVER_LOGIN_PARAMS


def get_param_by_index(index: int, auth_method: str = "login_password") -> dict:
    """Gets the server parameter by index."""
    params = get_server_params(auth_method)
    if 0 <= index < len(params):
        return params[index]
    return params[0]


def get_total_params(auth_method: str = "login_password") -> int:
    """Returns the total number of server parameters."""
    return len(get_server_params(auth_method))


# ============================================================================
# TARIFF PARAMETERS
# ============================================================================

TARIFF_PARAMS = [
    {
        "key": "name",
        "label": "Название",
        "hint": "например: Месяц, Полгода, Год",
        "validate": lambda x: 1 <= len(x) <= 50,
        "error": "Название от 1 до 50 символов"
    },
    {
        "key": "price_cents",
        "label": "Цена (USDT)",
        "hint": "в долларах: 3.00, 5.50, 10",
        "validate": lambda x: (
            x.replace('.', '', 1).replace(',', '', 1).isdigit() and 
            0.01 <= float(x.replace(',', '.')) <= 1000.00
        ),
        "error": "Цена от $0.01 до $1000.00",
        "convert": lambda x: int(float(x.replace(',', '.')) * 100),
        "format": lambda x: f"${(x / 100):g}".replace('.', ',')
    },
    {
        "key": "price_stars",
        "label": "Цена (Stars)",
        "hint": "в Telegram Stars (1-100000)",
        "validate": lambda x: x.isdigit() and 1 <= int(x) <= 100000,
        "error": "Цена от 1 до 100000 Stars",
        "convert": int,
        "format": lambda x: f"⭐ {x}"
    },
    {
        "key": "price_rub",
        "label": "Цена (₽)",
        "hint": "в целых рублях: минимум ~100 руб",
        "validate": lambda x: x.isdigit() and 0 <= int(x) <= 100000,
        "error": "Цена от 0 до 100000 рублей (целое число)",
        "convert": int,
        "format": lambda x: f"{x} ₽",
        "help": "⚠️ *Важно:*\n• Telegram не позволяет платежи меньше $1\n• минимальная цена в рублях — около 100 ₽, иначе бот вернёт ошибку\n• чтобы скрыть тариф из оплат картой — установите 0"
    },
    {
        "key": "duration_days",
        "label": "Длительность",
        "hint": "в днях (1-99999)",
        "validate": lambda x: x.isdigit() and 1 <= int(x) <= 99999,
        "error": "Длительность от 1 до 99999 дней",
        "convert": int,
        "format": lambda x: f"{x} дн."
    },
    {
        "key": "traffic_limit_gb",
        "label": "Лимит трафика (ГБ)",
        "hint": "0 = безлимит, иначе число ГБ",
        "validate": lambda x: x.isdigit() and 0 <= int(x) <= 99999,
        "error": "Введите число от 0 до 99999 (0 = безлимит)",
        "convert": int,
        "format": lambda x: f"{x} ГБ" if x > 0 else "Безлимит"
    },
    {
        "key": "max_ips",
        "label": "Лимит устройств",
        "hint": "Минимум 1. Тип ограничения (IP или HWID) настраивается в Интеграциях",
        "validate": lambda x: x.isdigit() and 1 <= int(x) <= 999,
        "error": "Введите число от 1 до 999",
        "convert": int,
        "format": lambda x: f"{x} устр."
    },
    {
        "key": "display_order",
        "label": "Порядок отображения",
        "hint": "меньше = выше в списке (0-99)",
        "validate": lambda x: x.isdigit() and 0 <= int(x) <= 99,
        "error": "Порядок от 0 до 99",
        "convert": int
    },
]


def get_tariff_param_by_index(index: int) -> dict:
    """
    Gets the tariff parameter by index.
    
    Args:
        index: Parameter index
    """
    if 0 <= index < len(TARIFF_PARAMS):
        return TARIFF_PARAMS[index]
    return TARIFF_PARAMS[0]


def get_tariff_params_list() -> list:
    """Returns a list of tariff parameters."""
    return TARIFF_PARAMS


def get_total_tariff_params() -> int:
    """Returns the total number of tariff parameters."""
    return len(TARIFF_PARAMS)

