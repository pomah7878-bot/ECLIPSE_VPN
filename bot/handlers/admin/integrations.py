"""
Router of the "Интеграции" section — domain, AI key, OAuth providers.

Lets the admin configure these directly from the bot if they weren't
provided (or need changing) after installation, instead of editing
config.py/secrets.env by hand on the server.
"""
import asyncio
import logging
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext

from database.requests import (
    get_effective_webapp_url, set_webapp_url,
    get_effective_groq_api_key, set_groq_api_key,
    get_effective_gemini_api_key, set_gemini_api_key,
    get_effective_nvidia_api_key, set_nvidia_api_key,
    get_effective_tavily_api_key, set_tavily_api_key,
    get_effective_oauth_credentials, set_oauth_credentials,
    get_effective_brand_name, set_brand_name,
    get_effective_turnstile_site_key, set_turnstile_site_key,
    get_effective_own_app_name, set_own_app_name,
    get_effective_own_app_url, set_own_app_url,
    is_start_balance_button_enabled, set_start_balance_button_enabled,
    is_welcome_page_enabled, set_welcome_page_enabled,
    WELCOME_TEMPLATES, get_welcome_template_id, set_welcome_template_id,
    CABINET_THEMES, get_cabinet_theme_id, set_cabinet_theme_id,
    SHOP_THEMES, get_shop_theme_id, set_shop_theme_id,
)
from bot.states.admin_states import AdminStates
from bot.utils.admin import is_admin
from bot.utils.text import get_message_text_for_storage, safe_edit_or_send
from bot.keyboards.admin import integrations_menu_kb, integrations_edit_cancel_kb, back_and_home_kb

logger = logging.getLogger(__name__)
router = Router()
from bot.utils.admin import is_admin as _is_admin_guard
router.callback_query.filter(lambda c: _is_admin_guard(c.from_user.id))
router.message.filter(lambda m: m.from_user is not None and _is_admin_guard(m.from_user.id))

_PROVIDER_NAMES = {"google": "Google", "yandex": "Яндекс", "vk": "VK"}


def _mask_secret(value: str) -> str:
    """Маскирует секрет для отображения — показывает только последние 4 символа."""
    if not value:
        return "не задан"
    if len(value) <= 8:
        return "•" * len(value)
    return "•" * (len(value) - 4) + value[-4:]


def _integrations_menu_text() -> str:
    return (
        "🌐 <b>Интеграции</b>\n\n"
        "Выбери раздел — статус каждой настройки виден прямо на кнопке "
        "внутри соответствующего раздела.\n\n"
        "Изменения домена/AI применяются сразу. Для OAuth и AI-ключа "
        "может понадобиться перезапуск соответствующего сервиса — "
        "спросите поддержку, если что-то не заработает сразу."
    )


@router.callback_query(F.data == "admin_integrations")
async def show_integrations_menu(callback: CallbackQuery, state: FSMContext):
    """Показывает категории интеграций (детали — внутри каждой)."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    await state.set_state(AdminStates.integrations_menu)

    await safe_edit_or_send(callback.message, _integrations_menu_text(), reply_markup=integrations_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "admin_integrations_site")
async def show_integrations_site_menu(callback: CallbackQuery):
    """Подменю «Сайт и витрина»."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.keyboards.admin_settings import integrations_site_menu_kb
    await safe_edit_or_send(callback.message, "🌐 <b>Сайт и витрина</b>", reply_markup=integrations_site_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "admin_integrations_auth")
async def show_integrations_auth_menu(callback: CallbackQuery):
    """Подменю «Способы входа на сайт»."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.keyboards.admin_settings import integrations_auth_menu_kb
    await safe_edit_or_send(
        callback.message,
        "🔐 <b>Способы входа на сайт</b>\n\n"
        "Переключатель работает независимо от того, настроены ли учётные "
        "данные — можно временно скрыть способ, не удаляя сами ключи.",
        reply_markup=integrations_auth_menu_kb(),
    )
    await callback.answer()


@router.callback_query(F.data == "admin_integrations_cabinet_import")
async def show_integrations_cabinet_import_menu(callback: CallbackQuery):
    """Подменю «Кнопки импорта в кабинете» — Happ/INCY/Karing по отдельности."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.keyboards.admin_settings import integrations_cabinet_import_menu_kb
    await safe_edit_or_send(
        callback.message,
        "📲 <b>Кнопки импорта в кабинете</b>\n\n"
        "Показывать ли в личном кабинете (в боте и на сайте) кнопку импорта подписки в конкретное приложение.\n\n"
        "ℹ️ Это не зависит от покупки самой функции импорта в лицензии: если функция недоступна на тарифе, кнопки скрыты в любом случае.",
        reply_markup=integrations_cabinet_import_menu_kb(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin_toggle_cabinet_import:"))
async def toggle_cabinet_import(callback: CallbackQuery):
    """Включает/выключает кнопку импорта в кабинете для конкретного
    приложения (Happ/INCY/Karing) — независимо от лицензионной фичи
    app_import, которая решает, доступен ли импорт вообще."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import (
        CABINET_IMPORT_APPS, is_cabinet_import_app_enabled, set_cabinet_import_app_enabled,
    )

    app = callback.data.split(":", 1)[1]
    if app not in CABINET_IMPORT_APPS:
        await callback.answer("Неизвестное приложение", show_alert=True)
        return

    new_value = not is_cabinet_import_app_enabled(app)
    set_cabinet_import_app_enabled(app, new_value)

    label = CABINET_IMPORT_APPS[app]
    await callback.answer(f"{'✅ Включено' if new_value else '❌ Выключено'}: {label}")
    from bot.keyboards.admin_settings import integrations_cabinet_import_menu_kb
    await safe_edit_or_send(
        callback.message,
        "📲 <b>Кнопки импорта в кабинете</b>\n\n"
        "Показывать ли в личном кабинете (в боте и на сайте) кнопку импорта подписки в конкретное приложение.\n\n"
        "ℹ️ Это не зависит от покупки самой функции импорта в лицензии: если функция недоступна на тарифе, кнопки скрыты в любом случае.",
        reply_markup=integrations_cabinet_import_menu_kb(),
    )


@router.callback_query(F.data == "admin_integrations_zvonok")
async def show_integrations_zvonok_menu(callback: CallbackQuery):
    """Подменю «Верификация телефона (Zvonok)»."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.services.license import is_feature_available
    if not is_feature_available("zvonok_verification"):
        await callback.answer("Эта функция доступна в полном тарифе", show_alert=True)
        return
    from bot.keyboards.admin_settings import integrations_zvonok_menu_kb
    await safe_edit_or_send(
        callback.message,
        "📞 <b>Верификация телефона (Zvonok)</b>\n\n"
        "Нужна для входа по номеру телефона на сайте — регистрация на "
        "zvonok.com, раздел «Подтверждение номера» → «Звонок на "
        "проверочный номер».",
        reply_markup=integrations_zvonok_menu_kb(),
    )
    await callback.answer()


@router.callback_query(F.data == "admin_zvonok_postback_info")
async def show_zvonok_postback_info(callback: CallbackQuery):
    """Показывает готовые к вставке ссылки постбека с РЕАЛЬНЫМ доменом
    этой инсталляции — админу остаётся только скопировать (тап по коду
    в Telegram копирует его целиком) и вставить в личном кабинете
    zvonok.com."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import get_effective_webapp_url, get_zvonok_postback_token
    webapp_url = (get_effective_webapp_url() or "").rstrip("/")

    if not webapp_url:
        text = (
            "📡 <b>Постбек (мгновенное подтверждение)</b>\n\n"
            "⚠️ Сначала задай домен сайта (Интеграции → 🌐 Сайт и витрина → "
            "Домен сайта) — без него нельзя построить рабочие ссылки."
        )
    else:
        postback_token = get_zvonok_postback_token()
        success_url = f"{webapp_url}/api/public/zvonok/postback?call_id={{ct_call_id}}&amp;result=ok&amp;token={postback_token}"
        no_answer_url = f"{webapp_url}/api/public/zvonok/postback?call_id={{ct_call_id}}&amp;result=no_answer&amp;token={postback_token}"
        text = (
            "📡 <b>Постбек (мгновенное подтверждение)</b>\n\n"
            "Что даёт постбек:\n"
            "• без него подтверждение звонка приходит с задержкой — бот сам периодически спрашивает Zvonok, успел ли клиент позвонить\n"
            "• с ним Zvonok сообщает результат мгновенно сразу после звонка — клиент почти не ждёт\n\n"
            "<b>Как включить:</b> личный кабинет zvonok.com → "
            "«Подтверждение номера» → выбери свою кампанию → «Постбеки» "
            "→ вставь ссылки ниже в соответствующие поля (тапни, чтобы "
            "скопировать):\n\n"
            "<b>Успешный дозвон:</b>\n"
            f"<code>{success_url}</code>\n\n"
            "<b>Нет ответа на звонок:</b>\n"
            f"<code>{no_answer_url}</code>\n\n"
            "Метод запроса — GET (уже стоит по умолчанию у Zvonok). "
            "Если не настроить постбек — всё продолжит работать как "
            "раньше, просто чуть медленнее (через периодический опрос)."
        )

    from bot.keyboards.admin_settings import integrations_zvonok_menu_kb
    await safe_edit_or_send(callback.message, text, reply_markup=integrations_zvonok_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "admin_integrations_apikeys")
async def show_integrations_apikeys_menu(callback: CallbackQuery):
    """Подменю «AI-суппорт: ключи и настройки»."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.services.license import is_feature_available
    if not is_feature_available("ai_assistant"):
        # Все ключи в этом разделе (Groq, Gemini, NVIDIA, Tavily) обслуживают
        # именно AI-помощника — без него они бесполезны, поэтому раздел
        # гейтится той же функцией, а не заводится отдельной.
        await callback.answer("Эта функция доступна на вашем тарифе", show_alert=True)
        return
    from bot.keyboards.admin_settings import integrations_apikeys_menu_kb
    await safe_edit_or_send(callback.message, "🤖 <b>AI-суппорт: ключи и настройки</b>", reply_markup=integrations_apikeys_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "admin_toggle_ai_support")
async def toggle_ai_support(callback: CallbackQuery):
    """Включает/выключает AI-суппорт (не трогая саму лицензию — партнёр
    может временно отключить, например, чтобы не тратить лимиты Groq/
    Gemini, и включить обратно в любой момент)."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.services.license import is_feature_available
    if not is_feature_available("ai_assistant"):
        await callback.answer("Эта функция доступна на вашем тарифе", show_alert=True)
        return
    from database.requests import is_ai_support_enabled, set_ai_support_enabled
    current = is_ai_support_enabled()
    set_ai_support_enabled(not current)
    await callback.answer("✅ AI-суппорт включён" if not current else "⚪ AI-суппорт выключен")
    from bot.keyboards.admin_settings import integrations_apikeys_menu_kb
    await safe_edit_or_send(callback.message, "🤖 <b>AI-суппорт: ключи и настройки</b>", reply_markup=integrations_apikeys_menu_kb())


@router.callback_query(F.data == "admin_integrations_happ")
async def show_integrations_happ_menu(callback: CallbackQuery):
    """Подменю «Happ»."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.keyboards.admin_settings import integrations_client_app_menu_kb
    await safe_edit_or_send(
        callback.message,
        "📱 <b>Happ</b>\n\n"
        "Provider ID открывает расширенные параметры приложения:\n"
        "• автовыбор сервера\n"
        "• уведомления об истечении подписки\n\n"
        "ℹ️ Provider ID общий с INCY, но переключатели ниже — только для Happ. У INCY свой раздел.",
        reply_markup=integrations_client_app_menu_kb('happ'),
    )
    await callback.answer()


@router.callback_query(F.data == "admin_integrations_incy")
async def show_integrations_incy_menu(callback: CallbackQuery):
    """Подменю «INCY»."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.keyboards.admin_settings import integrations_client_app_menu_kb
    await safe_edit_or_send(
        callback.message,
        "⚡ <b>INCY</b>\n\n"
        "Provider ID открывает расширенные параметры приложения:\n"
        "• автовыбор сервера\n"
        "• уведомления об истечении подписки\n\n"
        "ℹ️ Provider ID общий с Happ, но переключатели ниже — только для INCY. У Happ свой раздел.",
        reply_markup=integrations_client_app_menu_kb('incy'),
    )
    await callback.answer()


_CLIENT_SETTING_INFO = {
    'happ': {
        'autoconnect': (
            "⚡ Автовыбор быстрого сервера\n\n"
            "Приложение само измеряет отклик (пинг) каждого сервера в подписке "
            "и подключается к самому быстрому при запуске — не нужно выбирать "
            "сервер вручную."
        ),
        'sort_ping': (
            "📊 Автосортировка по пингу\n\n"
            "Сервера в списке подписки показываются в порядке от самого "
            "быстрого к самому медленному (недоступные — в конце), вместо "
            "порядка, в котором они пришли с панели."
        ),
        'tcp_ping': (
            "📡 TCP-пинг (честный при VPN)\n\n"
            "Happ меряет пинг как время открытия соединения с сервером, а не «через прокси» "
            "до тестового сайта. VPN отключать не нужно. Работает только при заданном Provider ID. "
            "Если сервер за CDN, число может показать ближайшую точку CDN."
        ),
        'notify_expire': (
            "🔔 Родные уведомления об истечении\n\n"
            "Приложение само присылает push: за 3 дня до конца подписки и затем раз в день. "
            "Дополняет наш баннер, не заменяет его."
        ),
        'auto_update': (
            "🔄 Глобальное автообновление подписок\n\n"
            "Приложение само обновляет ВСЕ подписки при запуске — не только "
            "нашу, а любые другие, добавленные в это же приложение."
        ),
        'hide_settings': (
            "🔒 Скрыть настройки серверов\n\n"
            "Клиент не сможет смотреть, редактировать и передавать конфигурации серверов. "
            "Работает, пока у Provider ID в Happ не превышен лимит устройств."
        ),
        'info_line': (
            "ℹ️ Строка-подсказка в списке серверов\n\n"
            "Вторым в списке идёт нерабочая запись «Оплата: @бот» (подключиться к ней нельзя) — "
            "бесплатная замена баннеру. Видна после обновления подписки."
        ),
    },
    'incy': {
        'sort_ping': (
            "📊 Автосортировка по пингу\n\n"
            "Сервера в списке подписки показываются в порядке от самого "
            "быстрого к самому медленному, вместо порядка, в котором они "
            "пришли с панели."
        ),
        'hide_url': (
            "🔗 Скрыть ссылку подписки\n\n"
            "Клиент не скопирует ссылку и не покажет QR. Это НЕ «скрыть настройки» у Happ: "
            "конфиги серверов остаются видимыми."
        ),
        'announce': (
            "📢 Баннер о сроке и пробнике\n\n"
            "Объявление с кнопкой продления на главном экране INCY: подписка истекла, "
            "осталось 3 дня или меньше, идёт пробный период. В Happ свой механизм."
        ),
        'hide_check': (
            "🙈 Скрыть кнопку «Проверка»\n\n"
            "Убирает с главного экрана INCY кнопку проверки соединения (Android и iOS). "
            "Полезно, если клиенты путаются в её результатах."
        ),
        'fragmentation': (
            "🧩 TCP-фрагментация\n\n"
            "Дробит TLS-рукопожатие (100-200 байт, пауза 10-20 мс), помогает против DPI. "
            "Может замедлить подключение: включайте, если у клиентов блокируется соединение."
        ),
        'autorouting': (
            "🗺 Автообновление маршрутов\n\n"
            "Профиль маршрутизации ECLIPSE подтягивается по ссылке и обновляется сам, "
            "без обновления подписки. Работает, если не задан свой JSON-профиль "
            "и режим маршрутизации не «выкл»."
        ),
        'info_line': (
            "ℹ️ Строка-подсказка в списке серверов\n\n"
            "Вторым в списке идёт нерабочая запись «Оплата: @бот» (подключиться к ней нельзя) — "
            "бесплатная замена баннеру INCY Premium. Видна после обновления."
        ),
    },
}


@router.callback_query(F.data.startswith("admin_happ_info:"))
async def show_happ_setting_info(callback: CallbackQuery):
    """Показывает всплывающее пояснение при тапе на название настройки
    — в Telegram нет наведения мышкой, поэтому это ближайший аналог
    подсказки. Пояснения РАЗНЫЕ для Happ и INCY, т.к. у них не всегда
    одинаковое реальное поведение."""
    _, app, key = callback.data.split(":", 2)
    text = _CLIENT_SETTING_INFO.get(app, {}).get(key, "Пояснение недоступно.")
    if len(text) > 200:  # лимит Telegram на текст всплывающего окна — 200 символов
        text = text[:197] + "…"
    await callback.answer(text, show_alert=True)


_LIMITS_MENU_TEXT = (
    "⚙️ <b>Ограничения устройств</b>\n\n"
    "🔔 <b>Уведомления о лимите</b>\n"
    "• Клиентам — сообщение, когда на их ключе исчерпан лимит устройств, с кнопкой управления устройствами\n"
    "• Мне — такое же сообщение администратору\n\n"
    "Работает в режимах «по устройствам» и «по IP»."
)


@router.callback_query(F.data == "admin_integrations_limits")
async def show_integrations_limits_menu(callback: CallbackQuery):
    """Подменю «Ограничения устройств»."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.keyboards.admin_settings import integrations_limits_menu_kb
    await safe_edit_or_send(callback.message, _LIMITS_MENU_TEXT, reply_markup=integrations_limits_menu_kb())
    await callback.answer()


@router.callback_query(F.data.startswith("admin_toggle_devlimit_notify:"))
async def toggle_devlimit_notify(callback: CallbackQuery):
    """Включает/выключает уведомления о лимите устройств: клиентам (user) или админу (admin)."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    target = callback.data.split(":", 1)[1]
    if target not in ("user", "admin"):
        await callback.answer("❌ Неизвестная настройка", show_alert=True)
        return
    from database.requests import get_setting, set_setting
    name = f"device_limit_notify_{target}"
    current = (get_setting(name, "1") or "1") != "0"
    set_setting(name, "0" if current else "1")
    who = "клиентам" if target == "user" else "администратору"
    await callback.answer(f"⚪ Уведомления {who} выключены" if current else f"✅ Уведомления {who} включены")
    from bot.keyboards.admin_settings import integrations_limits_menu_kb
    await safe_edit_or_send(callback.message, _LIMITS_MENU_TEXT, reply_markup=integrations_limits_menu_kb())


# ============================================================
# Домен сайта
# ============================================================

@router.callback_query(F.data == "admin_edit_webapp_url")
async def edit_webapp_url_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    await state.set_state(AdminStates.edit_webapp_url)
    current = get_effective_webapp_url()
    await safe_edit_or_send(
        callback.message,
        f"🌐 <b>Домен сайта</b>\n\nТекущий: <code>{current or 'не задан'}</code>\n\n"
        "<b>Зачем это нужно:</b>\n"
        "Этот адрес используется в боте в нескольких местах:\n"
        "• открытие WebApp (личный кабинет со ссылкой на подписку и оплатой)\n"
        "• публичная страница магазина (её дают клиентам AI-помощник и посты в канале)\n"
        "• страницы быстрого импорта подписки в Happ/INCY\n"
        "• ссылка на магазин в подвале постов маркетингового канала\n\n"
        "Если домен не задан или неверен, эти функции будут недоступны или поведут клиента не туда.\n\n"
        "<b>Что нужно перед тем, как менять:</b>\n"
        "1. Домен куплен и его DNS (A-запись) указывает на IP этого сервера\n"
        "2. На сервере настроен nginx, проксирующий этот домен на бота/WebApp\n"
        "3. Выпущен и подключён SSL-сертификат (например, через <code>certbot</code>) — "
        "без валидного HTTPS клиенты будут видеть ошибку безопасности в браузере\n\n"
        "Если это уже готово — отправьте новый адрес, например:\n<code>https://мой-домен.ru</code>\n\n"
        "(без слэша на конце — если добавите, он всё равно уберётся автоматически)",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_site'),
    )
    await callback.answer()


@router.callback_query(F.data == "admin_edit_turnstile_site_key")
async def edit_turnstile_site_key_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    await state.set_state(AdminStates.edit_turnstile_site_key)
    current = get_effective_turnstile_site_key()
    await safe_edit_or_send(
        callback.message,
        f"🔐 <b>Turnstile site key</b>\n\nТекущий: <code>{current or 'не задан'}</code>\n\n"
        "<b>Зачем это нужно:</b>\n"
        "Публичный ключ показывает виджет «я не робот» (Cloudflare Turnstile) на странице /shop, например при получении бесплатного пробного периода. Это защита от ботов.\n\n"
        "⚠️ <b>Важно:</b> ключ привязан к домену в кабинете Cloudflare. На новом домене старый ключ не заработает — нужен новый.\n\n"
        "<b>Как получить:</b>\n"
        "1. Зарегистрируйтесь в Cloudflare (бесплатно): "
        "<code>dash.cloudflare.com</code>\n"
        "2. В левом меню: Turnstile → Add widget\n"
        "3. Укажите домен вашего сайта (тот же, что в «Домен сайта» выше)\n"
        "4. Скопируйте выданный <b>Site Key</b> (публичный) и отправьте его сюда\n\n"
        "Не перепутайте с <b>Secret Key</b> — тот отдельно задаётся в "
        "secrets.env на сервере и сюда вводить не нужно.",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_site'),
    )
    await callback.answer()


@router.message(AdminStates.edit_turnstile_site_key)
async def edit_turnstile_site_key_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if not value.startswith("0x"):
        await safe_edit_or_send(
            message,
            "❌ Site key Cloudflare Turnstile обычно начинается с <code>0x</code>. "
            "Проверьте, что вы скопировали именно Site Key (не Secret Key), "
            "и попробуйте ещё раз.",
        )
        return

    try:
        await message.delete()
    except Exception:
        pass

    set_turnstile_site_key(value)
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(
        f"✅ Turnstile site key сохранён: <code>{_mask_secret(value)}</code>\n\n"
        "Изменение применится сразу — перезапуск сервиса не требуется.",
        reply_markup=back_and_home_kb('admin_integrations_site'),
    )


@router.message(AdminStates.edit_webapp_url)
async def edit_webapp_url_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if not value.startswith("https://"):
        await safe_edit_or_send(
            message,
            "❌ Адрес обязательно должен начинаться с <code>https://</code> (не http://).\n\n"
            "Telegram не позволяет открывать WebApp по обычному HTTP. С таким адресом перестанут работать:\n"
            "• кнопка «Проверить домен»\n"
            "• любые другие WebApp-кнопки в боте\n\n"
            "Убедитесь, что SSL-сертификат настроен, и попробуйте ещё раз.",
        )
        return

    try:
        await message.delete()
    except Exception:
        pass

    set_webapp_url(value)
    await state.set_state(AdminStates.integrations_menu)

    check_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔍 Проверить домен", web_app=WebAppInfo(url=value))],
    ])
    await message.answer(
        f"✅ Домен сохранён: <code>{value}</code>\n\n"
        "Нажми кнопку ниже, чтобы сразу открыть личный кабинет и убедиться, что "
        "всё работает — Telegram передаст туда твои реальные данные (подписку, "
        "ключи, баланс), точно так же, как увидит любой другой пользователь бота.\n\n"
        "Если вместо кабинета увидишь ошибку или белый экран — значит на "
        "сервере что-то не так с nginx/SSL, домен ещё не готов.",
        parse_mode="HTML", reply_markup=check_kb,
    )
    await message.answer(_integrations_menu_text(), parse_mode="HTML", reply_markup=integrations_menu_kb())


@router.callback_query(F.data == "admin_edit_webapp_url_backup")
async def edit_webapp_url_backup_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.services.license import is_feature_available
    if not is_feature_available("domain_autoprovision"):
        await callback.answer("Эта функция доступна в полном тарифе", show_alert=True)
        return

    from database.requests import get_webapp_url_backup, get_cloudflare_api_token
    await state.set_state(AdminStates.edit_webapp_url_backup)
    current = get_webapp_url_backup()
    kb = integrations_edit_cancel_kb('admin_integrations_site')
    if current:
        kb.inline_keyboard.insert(0, [InlineKeyboardButton(text='🗑 Удалить домен', callback_data='admin_delete_webapp_url_backup_ask')])
    cf_line = (
        "☁️ Cloudflare-токен настроен — DNS-запись бот создаст сам."
        if get_cloudflare_api_token()
        else "📋 Cloudflare-токен не задан — бот попросит добавить одну A-запись вручную, дальше всё остальное сделает сам."
    )
    await safe_edit_or_send(
        callback.message,
        f"🔁 <b>Резервный домен сайта — автонастройка</b>\n\nТекущий: <code>{current or 'не задан'}</code>\n\n"
        "<b>Зачем это нужно:</b>\n"
        "Если основной домен заблокируют (провайдер или DPI режет по SNI), одна кнопка «Сделать резервный основным» переключит все НОВЫЕ ссылки подписки на резервный домен — без перезапуска бота.\n\n"
        "ℹ️ Уже выданные клиентам ссылки на старый домен продолжат работать сами, поэтому не удаляйте его.\n\n"
        f"{cf_line}\n\n"
        "Единственное, что нужно заранее — сам домен должен быть куплен (у любого регистратора). "
        "Всё остальное (DNS, nginx, SSL) бот настроит сам за один проход.\n\n"
        "Отправьте домен (без <code>https://</code>), например:\n<code>резервный-домен.ru</code>",
        reply_markup=kb,
    )
    await callback.answer()


@router.message(AdminStates.edit_webapp_url_backup)
async def edit_webapp_url_backup_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    from database.requests import set_webapp_url_backup, get_cloudflare_api_token
    from bot.services.domain_provisioning import provision_backup_domain

    raw = get_message_text_for_storage(message, "plain").strip()
    domain = raw.replace("https://", "").replace("http://", "").strip().strip("/")
    if not domain or "." not in domain:
        await safe_edit_or_send(message, "❌ Похоже на невалидный домен. Отправьте домен без протокола, например: <code>резервный-домен.ru</code>")
        return

    try:
        await message.delete()
    except Exception:
        pass

    await state.set_state(AdminStates.integrations_menu)
    cf_token = get_cloudflare_api_token()
    progress_msg = await message.answer(f"🚀 <b>Автонастройка {domain}</b>\n\nНачинаю...", parse_mode="HTML")

    last_text = ""
    success = False
    async for step in provision_backup_domain(domain, cloudflare_api_token=cf_token or None):
        last_text = step
        try:
            await progress_msg.edit_text(f"🚀 <b>Автонастройка {domain}</b>\n\n{step}", parse_mode="HTML")
        except Exception:
            pass
        if step.startswith("✅ Готово!"):
            success = True

    if success:
        set_webapp_url_backup(f"https://{domain}")
        check_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔍 Проверить резервный домен", web_app=WebAppInfo(url=f"https://{domain}"))],
        ])
        await message.answer(
            f"🎉 Резервный домен настроен и сохранён: <code>https://{domain}</code>",
            parse_mode="HTML", reply_markup=check_kb,
        )
    else:
        await message.answer(
            f"⚠️ Автонастройка не завершилась успехом (см. последний шаг выше) — резервный домен "
            f"НЕ сохранён. Устраните причину и отправьте домен ещё раз.",
        )
    await message.answer(_integrations_menu_text(), parse_mode="HTML", reply_markup=integrations_menu_kb())


@router.callback_query(F.data == "admin_edit_cloudflare_token")
async def edit_cloudflare_token_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.services.license import is_feature_available
    if not is_feature_available("domain_autoprovision"):
        await callback.answer("Эта функция доступна в полном тарифе", show_alert=True)
        return

    from database.requests import get_cloudflare_api_token
    await state.set_state(AdminStates.edit_cloudflare_api_token)
    current = get_cloudflare_api_token()
    kb = integrations_edit_cancel_kb('admin_integrations_site')
    if current:
        kb.inline_keyboard.insert(0, [InlineKeyboardButton(text='🗑 Удалить токен', callback_data='admin_delete_cloudflare_token_ask')])
    await safe_edit_or_send(
        callback.message,
        f"☁️ <b>Cloudflare API-токен</b>\n\nТекущий: <code>{_mask_secret(current) if current else 'не задан'}</code>\n\n"
        "<b>Зачем это нужно:</b> если DNS ваших доменов управляется через Cloudflare, бот сможет "
        "сам создавать A-запись резервного домена — без единого ручного действия при автонастройке.\n\n"
        "Если DNS не в Cloudflare — просто пропустите это, автонастройка всё равно сработает, "
        "только с одним ручным шагом (добавить A-запись у вашего регистратора).\n\n"
        "<b>Как получить токен:</b>\n"
        "1. dash.cloudflare.com → профиль (справа сверху) → My Profile → API Tokens\n"
        "2. Create Token → шаблон «Edit zone DNS»\n"
        "3. Ограничьте зоной(ями), где будете заводить резервные домены\n"
        "4. Скопируйте токен и отправьте сюда",
        reply_markup=kb,
    )
    await callback.answer()


@router.message(AdminStates.edit_cloudflare_api_token)
async def edit_cloudflare_token_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    from database.requests import set_cloudflare_api_token
    value = get_message_text_for_storage(message, "plain").strip()

    try:
        await message.delete()
    except Exception:
        pass

    if not value or value.startswith("/"):
        await state.set_state(AdminStates.integrations_menu)
        await message.answer(
            "❌ Ввод отменён — это не похоже на токен.",
            reply_markup=integrations_edit_cancel_kb('admin_integrations_site'),
        )
        return

    set_cloudflare_api_token(value)
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(
        f"✅ Cloudflare API-токен сохранён: <code>{_mask_secret(value)}</code>\n\n"
        "Теперь автонастройка резервного домена будет создавать DNS-запись сама.",
        parse_mode="HTML", reply_markup=integrations_menu_kb(),
    )


@router.callback_query(F.data == "admin_swap_webapp_url_ask")
async def admin_swap_webapp_url_ask(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import get_webapp_url_backup
    primary = get_effective_webapp_url()
    backup = get_webapp_url_backup()
    confirm_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Да, поменять местами", callback_data="admin_swap_webapp_url_yes")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_integrations_site")],
    ])
    await safe_edit_or_send(
        callback.message,
        "🔄 <b>Поменять домены местами?</b>\n\n"
        f"Основной станет: <code>{backup}</code>\n"
        f"Резервным станет: <code>{primary}</code>\n\n"
        "<b>Что изменится:</b>\n"
        "• все НОВЫЕ ссылки подписки сразу начнут использовать новый основной домен\n"
        "• уже выданные клиентам ссылки на прежний основной домен продолжат работать сами\n\n"
        "⚠️ Держите прежний домен, nginx и сертификат включёнными.",
        reply_markup=confirm_kb,
    )
    await callback.answer()


@router.callback_query(F.data == "admin_swap_webapp_url_yes")
async def admin_swap_webapp_url_yes(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import swap_webapp_url_with_backup
    swap_webapp_url_with_backup()
    new_primary = get_effective_webapp_url()
    await callback.answer(f"✅ Основной домен теперь: {new_primary}")
    await show_integrations_site_menu(callback)


@router.callback_query(F.data == "admin_edit_panel_cleanup_days")
async def edit_panel_cleanup_days_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from bot.services.panel_only_cleanup import get_panel_cleanup_delay_days

    await state.set_state(AdminStates.edit_panel_cleanup_days)
    current = get_panel_cleanup_delay_days()
    await safe_edit_or_send(
        callback.message,
        f"🧹 <b>Удаление неактивных ключей с панели</b>\n\nТекущее значение: <code>{current}</code> дней\n\n"
        "Через сколько дней после истечения подписки клиент удаляется с VPN-панели 3x-ui (это освобождает место в панели).\n"
        "По умолчанию <b>0</b> — удаляется сразу.\n\n"
        "⚠️ <b>Не путать</b> с полным удалением ключа из самого бота (отдельная "
        "настройка, по умолчанию 30 дней) — даже после удаления с панели клиент "
        "по-прежнему может продлить подписку в боте в обычный срок. После "
        "продления восстановится та же самая ссылка подписки, клиенту ничего "
        "менять не нужно.\n\n"
        "Отправьте число дней (0 — удалять сразу):",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_limits'),
    )
    await callback.answer()


@router.message(AdminStates.edit_panel_cleanup_days)
async def edit_panel_cleanup_days_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    try:
        days = int(value)
        if days < 0:
            raise ValueError
    except ValueError:
        await safe_edit_or_send(message, "❌ Введите целое число дней (0 или больше). Попробуйте ещё раз.")
        return

    try:
        await message.delete()
    except Exception:
        pass

    from bot.services.panel_only_cleanup import set_panel_cleanup_delay_days
    set_panel_cleanup_delay_days(days)
    await state.set_state(AdminStates.integrations_menu)

    await message.answer(f"✅ Сохранено: клиент будет удаляться с панели через {days} дней после истечения подписки.")
    await message.answer(_integrations_menu_text(), parse_mode="HTML", reply_markup=integrations_menu_kb())


@router.callback_query(F.data == "admin_edit_logo")
async def edit_logo_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    await state.set_state(AdminStates.edit_logo)
    await safe_edit_or_send(
        callback.message,
        "🖼 <b>Логотип</b>\n\n"
        "Пришли одним сообщением фото (не файлом-документом) — оно "
        "сразу заменит:\n"
        "• логотип на сайте (страница /shop)\n"
        "• картинку в приветственном сообщении бота (/start)\n\n"
        "Рекомендуется квадратное изображение, например 512×512.",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_site'),
    )
    await callback.answer()


@router.message(AdminStates.edit_logo, F.photo)
async def edit_logo_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    photo = message.photo[-1]  # самое большое доступное разрешение
    file = await message.bot.get_file(photo.file_id)
    if file.file_size and file.file_size > 8 * 1024 * 1024:
        await safe_edit_or_send(message, "❌ Файл слишком большой (максимум 8 МБ). Пришли изображение поменьше.")
        return

    try:
        import os
        file_io = await message.bot.download_file(file.file_path)
        static_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "webapp", "static")
        logo_path = os.path.join(static_dir, "logo.png")
        os.makedirs(static_dir, exist_ok=True)
        logo_bytes = file_io.read()
        with open(logo_path, "wb") as f:
            f.write(logo_bytes)
        from bot.utils.web_logo import build_web_logo
        build_web_logo(static_dir)
    except Exception as e:
        logger.error(f"Не удалось сохранить загруженный логотип: {e}")
        await safe_edit_or_send(message, "❌ Не удалось сохранить файл логотипа на сервере. Попробуй ещё раз.")
        return

    from bot.utils.web_logo import build_favicons
    build_favicons(static_dir, force=True)  # иконка вкладки из нового логотипа

    from database.db_pages import update_page_custom
    update_page_custom('main', image=photo.file_id, media_type='photo')

    from bot.keyboards.admin_settings import integrations_site_menu_kb
    await state.clear()
    await safe_edit_or_send(
        message,
        "✅ Логотип обновлён — на сайте, в приветственном сообщении бота и в иконке "
        "вкладки браузера (favicon).\n\n"
        "Нажми /start, чтобы сразу увидеть новую картинку в боте. Обновление favicon "
        "в уже открытых вкладках браузера может занять время из-за кеширования — "
        "попробуй жёсткое обновление страницы (Ctrl+F5), если старая иконка не пропала.",
        reply_markup=integrations_site_menu_kb(),
    )


@router.message(AdminStates.edit_logo)
async def edit_logo_wrong_type(message: Message):
    """Пользователь прислал не фото (текст, документ и т.п.)."""
    if not is_admin(message.from_user.id):
        return
    if (message.text or '').strip() == '❌ Отмена':
        return  # обработается отдельным хендлером отмены, если он есть
    await safe_edit_or_send(message, "Пришли именно фото (не документом) — или нажми «Отмена» ниже, чтобы выйти без изменений.")


@router.callback_query(F.data == "admin_edit_happ_provider_id")
async def edit_happ_provider_id_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import get_happ_provider_id

    await state.set_state(AdminStates.edit_happ_provider_id)
    current = get_happ_provider_id()
    current_text = current if current else "не задан"
    await safe_edit_or_send(
        callback.message,
        f"🆔 <b>Happ Provider ID</b>\n\nТекущее значение: <code>{current_text}</code>\n\n"
        "Открывает «Advanced parameters» у Happ, в том числе уведомления об истечении подписки (sub-info / sub-expire), которые мы отправляем.\n\n"
        "Без Provider ID эти уведомления официально не гарантированы на всех платформах.\n\n"
        "Получить: зарегистрируйся на <b>happ-proxy.com</b> — ID будет виден в "
        "правом верхнем углу/профиле.\n\n"
        "Отправь свой Provider ID или «-», чтобы убрать его:",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_happ'),
    )
    await callback.answer()


@router.message(AdminStates.edit_happ_provider_id, F.text, ~F.text.startswith('/'))
async def edit_happ_provider_id_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if not value or value.startswith("/"):
        await safe_edit_or_send(message, "❌ Похоже, это команда, а не значение (например, ты случайно отправил /start). Отправь именно свой Provider ID ещё раз.")
        return

    try:
        await message.delete()
    except Exception:
        pass

    from database.requests import set_happ_provider_id
    clear = value == "-"
    set_happ_provider_id("" if clear else value)
    await state.set_state(AdminStates.integrations_menu)

    await message.answer("✅ Happ Provider ID убран" if clear else f"✅ Happ Provider ID сохранён: <code>{_mask_secret(value)}</code>", parse_mode="HTML")
    await message.answer(_integrations_menu_text(), parse_mode="HTML", reply_markup=integrations_menu_kb())


@router.callback_query(F.data == "admin_edit_zvonok_public_key")
async def edit_zvonok_public_key_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import get_zvonok_public_key

    await state.set_state(AdminStates.edit_zvonok_public_key)
    current = get_zvonok_public_key()
    current_text = current if current else "не задан"
    await safe_edit_or_send(
        callback.message,
        f"🔑 <b>Zvonok API Public Key</b>\n\nТекущее значение: <code>{current_text}</code>\n\n"
        "Нужен для верификации номера телефона перед выдачей пробного периода "
        "на сайте (защита от повторного получения через сайт после бота).\n\n"
        "Получить: зарегистрируйся на <b>zvonok.com</b> → Настройки профиля → "
        "«API Public Key» → «Сгенерировать».\n\n"
        "Отправь ключ:",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_zvonok'),
    )
    await callback.answer()


@router.message(AdminStates.edit_zvonok_public_key, F.text, ~F.text.startswith('/'))
async def edit_zvonok_public_key_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if not value or value.startswith("/"):
        await safe_edit_or_send(message, "❌ Похоже, это команда, а не значение (например, ты случайно отправил /start). Отправь именно ключ ещё раз.")
        return

    try:
        await message.delete()
    except Exception:
        pass

    from database.requests import set_zvonok_public_key
    set_zvonok_public_key(value)
    await state.set_state(AdminStates.integrations_menu)

    await message.answer(f"✅ Zvonok API Public Key сохранён: <code>{_mask_secret(value)}</code>", parse_mode="HTML")
    await message.answer(_integrations_menu_text(), parse_mode="HTML", reply_markup=integrations_menu_kb())


@router.callback_query(F.data == "admin_edit_zvonok_campaign_id")
async def edit_zvonok_campaign_id_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import get_zvonok_campaign_id

    await state.set_state(AdminStates.edit_zvonok_campaign_id)
    current = get_zvonok_campaign_id()
    current_text = current if current else "не задан"
    await safe_edit_or_send(
        callback.message,
        f"📞 <b>Zvonok Campaign ID</b>\n\nТекущее значение: <code>{current_text}</code>\n\n"
        "ID кампании ТИПА «Звонок на проверочный номер» на zvonok.com — "
        "именно этот тип, не любой другой (иначе способ не заработает).\n\n"
        '<a href="https://zvonok.com/manager/phones/create/?campaign_type=pincode_incoming">➕ Создать кампанию этого типа</a>\n\n'
        "Отправь ID кампании:",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_zvonok'),
    )
    await callback.answer()


@router.message(AdminStates.edit_zvonok_campaign_id, F.text, ~F.text.startswith('/'))
async def edit_zvonok_campaign_id_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if not value or value.startswith("/"):
        await safe_edit_or_send(message, "❌ Похоже, это команда, а не значение (например, ты случайно отправил /start). Отправь именно ID кампании ещё раз.")
        return

    try:
        await message.delete()
    except Exception:
        pass

    from database.requests import set_zvonok_campaign_id
    set_zvonok_campaign_id(value)
    await state.set_state(AdminStates.integrations_menu)

    from bot.keyboards.admin_settings import integrations_zvonok_menu_kb
    await message.answer(f"✅ Zvonok Campaign ID сохранён: <code>{_mask_secret(value)}</code>", parse_mode="HTML", reply_markup=integrations_zvonok_menu_kb())


@router.callback_query(F.data == "admin_edit_zvonok_pincode_campaign_id")
async def edit_zvonok_pincode_campaign_id_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import get_zvonok_pincode_campaign_id

    await state.set_state(AdminStates.edit_zvonok_pincode_campaign_id)
    current = get_zvonok_pincode_campaign_id()
    current_text = current if current else "не задан"
    await safe_edit_or_send(
        callback.message,
        f"📟 <b>Ввод кода при звонке</b>\n\nТекущее значение: <code>{current_text}</code>\n\n"
        "ID кампании ТИПА «Ввод кода при звонке» на zvonok.com — "
        "именно этот тип, не любой другой (иначе способ не заработает).\n\n"
        '<a href="https://zvonok.com/manager/phones/create/?campaign_type=pincode">➕ Создать кампанию этого типа</a>\n\n'
        "Отправь ID кампании:",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_zvonok'),
    )
    await callback.answer()


@router.message(AdminStates.edit_zvonok_pincode_campaign_id, F.text, ~F.text.startswith('/'))
async def edit_zvonok_pincode_campaign_id_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if not value or value.startswith("/"):
        await safe_edit_or_send(message, "❌ Похоже, это команда, а не значение. Отправь именно ID кампании ещё раз.")
        return

    try:
        await message.delete()
    except Exception:
        pass

    from database.requests import set_zvonok_pincode_campaign_id
    set_zvonok_pincode_campaign_id(value)
    await state.set_state(AdminStates.integrations_menu)

    from bot.keyboards.admin_settings import integrations_zvonok_menu_kb
    await message.answer(f"✅ Campaign ID (пин-код) сохранён: <code>{_mask_secret(value)}</code>", parse_mode="HTML", reply_markup=integrations_zvonok_menu_kb())


@router.callback_query(F.data == "admin_edit_zvonok_flashcall_real_campaign_id")
async def edit_zvonok_flashcall_real_campaign_id_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import get_zvonok_flashcall_real_campaign_id
    await state.set_state(AdminStates.edit_zvonok_flashcall_real_campaign_id)
    current = get_zvonok_flashcall_real_campaign_id()
    current_text = current if current else "не задан"
    await safe_edit_or_send(
        callback.message,
        f"⚡ <b>Flash Call</b>\n\nТекущее значение: <code>{current_text}</code>\n\n"
        "ID кампании ТИПА «Flash Call» на zvonok.com — "
        "именно этот тип, не любой другой (иначе способ не заработает).\n\n"
        '<a href="https://zvonok.com/manager/phones/create/?campaign_type=flashcall">➕ Создать кампанию этого типа</a>\n\n'
        "Отправь ID кампании:",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_zvonok'),
    )
    await callback.answer()


@router.message(AdminStates.edit_zvonok_flashcall_real_campaign_id, F.text, ~F.text.startswith('/'))
async def edit_zvonok_flashcall_real_campaign_id_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    value = get_message_text_for_storage(message, "plain").strip()
    if not value or value.startswith("/"):
        await safe_edit_or_send(message, "❌ Похоже, это команда, а не значение. Отправь именно ID кампании ещё раз.")
        return
    try:
        await message.delete()
    except Exception:
        pass
    from database.requests import set_zvonok_flashcall_real_campaign_id
    set_zvonok_flashcall_real_campaign_id(value)
    await state.set_state(AdminStates.integrations_menu)
    from bot.keyboards.admin_settings import integrations_zvonok_menu_kb
    await message.answer(f"✅ Campaign ID (Flash Call) сохранён: <code>{_mask_secret(value)}</code>", parse_mode="HTML", reply_markup=integrations_zvonok_menu_kb())


@router.callback_query(F.data == "admin_edit_zvonok_voice_code_campaign_id")
async def edit_zvonok_voice_code_campaign_id_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import get_zvonok_voice_code_campaign_id
    await state.set_state(AdminStates.edit_zvonok_voice_code_campaign_id)
    current = get_zvonok_voice_code_campaign_id()
    current_text = current if current else "не задан"
    await safe_edit_or_send(
        callback.message,
        f"🗣 <b>Диктовка кода роботом</b>\n\nТекущее значение: <code>{current_text}</code>\n\n"
        "ID кампании ТИПА «Диктовка кода роботом» на zvonok.com — "
        "именно этот тип, не любой другой (иначе способ не заработает).\n\n"
        '<a href="https://zvonok.com/manager/phones/create/?campaign_type=tellcode">➕ Создать кампанию этого типа</a>\n\n'
        "Отправь ID кампании:",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_zvonok'),
    )
    await callback.answer()


@router.message(AdminStates.edit_zvonok_voice_code_campaign_id, F.text, ~F.text.startswith('/'))
async def edit_zvonok_voice_code_campaign_id_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    value = get_message_text_for_storage(message, "plain").strip()
    if not value or value.startswith("/"):
        await safe_edit_or_send(message, "❌ Похоже, это команда, а не значение. Отправь именно ID кампании ещё раз.")
        return
    try:
        await message.delete()
    except Exception:
        pass
    from database.requests import set_zvonok_voice_code_campaign_id
    set_zvonok_voice_code_campaign_id(value)
    await state.set_state(AdminStates.integrations_menu)
    from bot.keyboards.admin_settings import integrations_zvonok_menu_kb
    await message.answer(f"✅ Campaign ID (диктовка кода) сохранён: <code>{_mask_secret(value)}</code>", parse_mode="HTML", reply_markup=integrations_zvonok_menu_kb())


@router.callback_query(F.data == "admin_edit_zvonok_press_digit_campaign_id")
async def edit_zvonok_press_digit_campaign_id_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import get_zvonok_press_digit_campaign_id
    await state.set_state(AdminStates.edit_zvonok_press_digit_campaign_id)
    current = get_zvonok_press_digit_campaign_id()
    current_text = current if current else "не задан"
    await safe_edit_or_send(
        callback.message,
        f"🔢 <b>Подтверждение звонком</b>\n\nТекущее значение: <code>{current_text}</code>\n\n"
        "ID кампании ТИПА «Подтверждение звонком» на zvonok.com (робот "
        "просит нажать конкретную цифру) — именно этот тип, не «Ввод "
        "кода» и не любой другой (иначе способ не заработает).\n\n"
        '<a href="https://zvonok.com/manager/phones/create/?campaign_type=pincode_short">➕ Создать кампанию этого типа</a>\n\n'
        "Отправь ID кампании:",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_zvonok'),
    )
    await callback.answer()


@router.message(AdminStates.edit_zvonok_press_digit_campaign_id, F.text, ~F.text.startswith('/'))
async def edit_zvonok_press_digit_campaign_id_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    value = get_message_text_for_storage(message, "plain").strip()
    if not value or value.startswith("/"):
        await safe_edit_or_send(message, "❌ Похоже, это команда, а не значение. Отправь именно ID кампании ещё раз.")
        return
    try:
        await message.delete()
    except Exception:
        pass
    from database.requests import set_zvonok_press_digit_campaign_id
    set_zvonok_press_digit_campaign_id(value)
    await state.set_state(AdminStates.integrations_menu)
    from bot.keyboards.admin_settings import integrations_zvonok_menu_kb
    await message.answer(f"✅ Campaign ID (нажать цифру) сохранён: <code>{_mask_secret(value)}</code>", parse_mode="HTML", reply_markup=integrations_zvonok_menu_kb())


@router.callback_query(F.data == "admin_edit_zvonok_proxy_url")
async def edit_zvonok_proxy_url_start(callback: CallbackQuery, state: FSMContext):
    """Ввод HTTP(S)-прокси для запросов к zvonok.com — обход гео-редиректа
    на callo.com для серверов вне России."""
    from database.requests import get_zvonok_proxy_url

    await state.set_state(AdminStates.edit_zvonok_proxy_url)
    current = get_zvonok_proxy_url()
    current_text = current or "не задан"
    await safe_edit_or_send(
        callback.message,
        f"🌐 <b>Прокси для запросов к Zvonok</b>\n\nТекущее значение: <code>{current_text}</code>\n\n"
        "Нужен, если ваш сервер находится вне России — zvonok.com редиректит "
        "запросы к своему API на международный бренд callo.com вместо ответа, "
        "и верификация телефона падает с ошибкой «временно недоступна».\n\n"
        "Пришлите адрес в формате:\n"
        "<code>http://user:pass@host:port</code> или <code>http://host:port</code>\n\n"
        "Отправьте «-», чтобы отключить прокси.",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_zvonok'),
    )
    await callback.answer()


@router.message(AdminStates.edit_zvonok_proxy_url, F.text, ~F.text.startswith('/'))
async def edit_zvonok_proxy_url_save(message: Message, state: FSMContext):
    """Сохраняет прокси для Zvonok (или отключает, если прислали «-»)."""
    value = message.text.strip()
    if value == "-":
        value = ""

    try:
        await message.delete()
    except Exception:
        pass

    from database.requests import set_zvonok_proxy_url
    set_zvonok_proxy_url(value)
    await state.set_state(AdminStates.integrations_menu)

    if value:
        await message.answer(f"✅ Прокси для Zvonok сохранён: <code>{_mask_secret(value)}</code>")
    else:
        await message.answer("✅ Прокси для Zvonok отключён.")

    from bot.keyboards.admin_settings import integrations_zvonok_menu_kb
    await message.answer(
        "📞 <b>Верификация телефона (Zvonok)</b>",
        reply_markup=integrations_zvonok_menu_kb(),
    )


@router.callback_query(F.data == "admin_zvonok_method_menu")
async def show_zvonok_method_menu(callback: CallbackQuery):
    """Показывает подменю выбора одного из пяти способов верификации звонком."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.keyboards.admin_settings import integrations_zvonok_method_menu_kb
    await safe_edit_or_send(
        callback.message,
        "📱 <b>Способ верификации звонком</b>\n\n"
        "☎️ <b>Клиент звонит нам</b> — клиент сам звонит на служебный номер, узнаём по номеру звонящего.\n\n"
        "⚡ <b>Flash Call</b> — Zvonok звонит клиенту, код — последние 4 цифры номера, отвечать не нужно.\n\n"
        "📟 <b>Мы звоним + код</b> — показываем код на сайте заранее, клиент вводит его с клавиатуры телефона.\n\n"
        "🗣 <b>Диктовка кода</b> — робот произносит код, клиент вводит услышанное у нас на сайте.\n\n"
        "🔢 <b>Нажать цифру</b> — робот просит нажать конкретную цифру, без кода.\n\n"
        "У КАЖДОГО способа — своя, отдельно созданная кампания на zvonok.com со своим Campaign ID.",
        reply_markup=integrations_zvonok_method_menu_kb(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin_set_zvonok_method:"))
async def set_zvonok_method(callback: CallbackQuery):
    """Устанавливает конкретный способ верификации из пяти — предупреждает,
    если для него не задан свой Campaign ID."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import (
        set_zvonok_verification_method, ZVONOK_METHODS,
        get_zvonok_campaign_id, get_zvonok_flashcall_real_campaign_id,
        get_zvonok_pincode_campaign_id, get_zvonok_voice_code_campaign_id,
        get_zvonok_press_digit_campaign_id,
    )

    method = callback.data.split(":", 1)[1]
    if method not in ZVONOK_METHODS:
        await callback.answer("Неизвестный способ", show_alert=True)
        return
    set_zvonok_verification_method(method)

    campaign_getters = {
        'flash_call': get_zvonok_campaign_id,
        'flashcall_real': get_zvonok_flashcall_real_campaign_id,
        'pincode': get_zvonok_pincode_campaign_id,
        'voice_code': get_zvonok_voice_code_campaign_id,
        'press_digit': get_zvonok_press_digit_campaign_id,
    }
    warning = ""
    if not campaign_getters[method]():
        warning = " ⚠️ Задай ещё Campaign ID для этого способа ниже — без него он не заработает."

    await callback.answer(f"Способ верификации: {ZVONOK_METHODS[method]}.{warning}", show_alert=bool(warning))

    from bot.keyboards.admin_settings import integrations_zvonok_menu_kb
    await safe_edit_or_send(callback.message, "📞 <b>Верификация телефона (Zvonok)</b>", reply_markup=integrations_zvonok_menu_kb())



# Кнопка «📥 Кнопки импорта на главной» (общий переключатель на все три
# приложения разом, без учёта лицензии) убрана как избыточная — теперь
# видимость каждой кнопки (в т.ч. на главном экране) решает переключатель
# «📲 Кнопки импорта в кабинете» (admin_toggle_cabinet_import) вместе с
# лицензионной фичей app_import. См. bot/utils/action_registry.py.


@router.callback_query(F.data == "admin_toggle_start_balance_button")
async def toggle_start_balance_button(callback: CallbackQuery, state: FSMContext):
    """Включает/выключает кнопку пополнения баланса на главной странице."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    current = is_start_balance_button_enabled()
    set_start_balance_button_enabled(not current)
    await callback.answer("✅ Кнопка включена" if not current else "⚪ Кнопка выключена")
    await show_integrations_site_menu(callback)


@router.callback_query(F.data == "admin_toggle_welcome_page")
async def toggle_welcome_page(callback: CallbackQuery, state: FSMContext):
    """Включает/выключает публичную страницу-витрину /welcome для новых
    посетителей (описание сервиса + тарифы, без входа в бота)."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    current = is_welcome_page_enabled()
    set_welcome_page_enabled(not current)
    webapp_url = get_effective_webapp_url()
    if not current and webapp_url:
        await callback.answer(f"✅ Витрина включена: {webapp_url}/welcome", show_alert=True)
    else:
        await callback.answer("✅ Витрина включена" if not current else "⚪ Витрина выключена (адрес теперь отдаёт 404)")
    await show_integrations_site_menu(callback)


@router.callback_query(F.data == "admin_toggle_status_page")
async def toggle_status_page(callback: CallbackQuery, state: FSMContext):
    """Включает/выключает статус серверов: страница /status и кнопка в «Справке».
    Клиенты видят только названия серверов и пинг, без адресов."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.services import server_status
    enabled = not server_status.is_enabled()
    server_status.set_enabled(enabled)
    webapp_url = get_effective_webapp_url()
    if enabled:
        text = (
            "✅ Статус серверов включён\n\n"
            "• Кнопка «📡 Статус серверов» в «Справке»\n"
            "• Адреса серверов клиенты не видят"
            + (f"\n• Страница: {webapp_url}/status" if webapp_url else "")
        )
        await callback.answer(text[:200], show_alert=True)
    else:
        await callback.answer("⚪ Статус серверов выключен")
    await show_integrations_site_menu(callback)


@router.callback_query(F.data == "admin_welcome_template_menu")
async def show_welcome_template_menu(callback: CallbackQuery, state: FSMContext):
    """Показывает список доступных шаблонов страницы /welcome с описанием."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    current_id = get_welcome_template_id()
    lines = ["🎨 <b>Шаблон витрины /welcome</b>\n", "Выберите дизайн — применится сразу, без обновления бота:\n"]
    for tid, info in WELCOME_TEMPLATES.items():
        mark = "✅ " if tid == current_id else ""
        lines.append(f"{mark}<b>{info['label']}</b>\n{info['description']}")

    from aiogram.utils.keyboard import InlineKeyboardBuilder
    builder = InlineKeyboardBuilder()
    for tid, info in WELCOME_TEMPLATES.items():
        mark = "✅ " if tid == current_id else ""
        builder.row(InlineKeyboardButton(text=f"{mark}{info['label']}", callback_data=f"admin_set_welcome_template:{tid}"))
    from bot.keyboards.admin_misc import back_button, home_button
    builder.row(back_button("admin_site_style_menu"), home_button())

    await safe_edit_or_send(callback.message, "\n\n".join(lines), reply_markup=builder.as_markup())
    await callback.answer()


@router.callback_query(F.data.startswith("admin_set_welcome_template:"))
async def set_welcome_template_handler(callback: CallbackQuery, state: FSMContext):
    """Сохраняет выбранный шаблон и возвращает в это же подменю (обновлённое)."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    template_id = callback.data.split(":", 1)[1]
    try:
        set_welcome_template_id(template_id)
        await callback.answer(f"✅ Применён шаблон: {WELCOME_TEMPLATES[template_id]['label']}")
    except ValueError:
        await callback.answer("❌ Неизвестный шаблон", show_alert=True)
        return

    await show_welcome_template_menu(callback, state)


@router.callback_query(F.data == "admin_cabinet_theme_menu")
async def show_cabinet_theme_menu(callback: CallbackQuery, state: FSMContext):
    """Показывает список доступных тем личного кабинета (index.html)."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    current_id = get_cabinet_theme_id()
    lines = ["🎭 <b>Тема личного кабинета</b>\n", "Применяется сразу, без обновления бота. "
             "Темы не смешиваются: выбор любой темы, кроме «Классический», выключает стиль «🌌 Космос» "
             "(«🎨 Оформление сайта»).\n"]
    for tid, info in CABINET_THEMES.items():
        mark = "✅ " if tid == current_id else ""
        lines.append(f"{mark}<b>{info['label']}</b>\n{info['description']}")

    from aiogram.utils.keyboard import InlineKeyboardBuilder
    builder = InlineKeyboardBuilder()
    for tid, info in CABINET_THEMES.items():
        mark = "✅ " if tid == current_id else ""
        builder.row(InlineKeyboardButton(text=f"{mark}{info['label']}", callback_data=f"admin_set_cabinet_theme:{tid}"))
    from bot.keyboards.admin_misc import back_button, home_button
    builder.row(back_button("admin_site_style_menu"), home_button())

    await safe_edit_or_send(callback.message, "\n\n".join(lines), reply_markup=builder.as_markup())
    await callback.answer()


@router.callback_query(F.data.startswith("admin_set_cabinet_theme:"))
async def set_cabinet_theme_handler(callback: CallbackQuery, state: FSMContext):
    """Сохраняет выбранную тему кабинета и возвращает в это же подменю."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    theme_id = callback.data.split(":", 1)[1]
    try:
        set_cabinet_theme_id(theme_id)
        await callback.answer(f"✅ Применена тема: {CABINET_THEMES[theme_id]['label']}")
    except ValueError:
        await callback.answer("❌ Неизвестная тема", show_alert=True)
        return

    await show_cabinet_theme_menu(callback, state)


@router.callback_query(F.data == "admin_shop_theme_menu")
async def show_shop_theme_menu(callback: CallbackQuery, state: FSMContext):
    """Показывает список доступных тем страницы /shop."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    current_id = get_shop_theme_id()
    lines = ["🛍 <b>Тема витрины (/shop)</b>\n", "Применяется сразу, без обновления бота. "
             "Темы не смешиваются: выбор любой темы, кроме «Classic Gold», выключает стиль «🌌 Космос» "
             "(«🎨 Оформление сайта»).\n"]
    for tid, info in SHOP_THEMES.items():
        mark = "✅ " if tid == current_id else ""
        lines.append(f"{mark}<b>{info['label']}</b>\n{info['description']}")

    from aiogram.utils.keyboard import InlineKeyboardBuilder
    builder = InlineKeyboardBuilder()
    for tid, info in SHOP_THEMES.items():
        mark = "✅ " if tid == current_id else ""
        builder.row(InlineKeyboardButton(text=f"{mark}{info['label']}", callback_data=f"admin_set_shop_theme:{tid}"))
    from bot.keyboards.admin_misc import back_button, home_button
    builder.row(back_button("admin_site_style_menu"), home_button())

    await safe_edit_or_send(callback.message, "\n\n".join(lines), reply_markup=builder.as_markup())
    await callback.answer()


@router.callback_query(F.data.startswith("admin_set_shop_theme:"))
async def set_shop_theme_handler(callback: CallbackQuery, state: FSMContext):
    """Сохраняет выбранную тему витрины и возвращает в это же подменю."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    theme_id = callback.data.split(":", 1)[1]
    try:
        set_shop_theme_id(theme_id)
        await callback.answer(f"✅ Применена тема: {SHOP_THEMES[theme_id]['label']}")
    except ValueError:
        await callback.answer("❌ Неизвестная тема", show_alert=True)
        return

    await show_shop_theme_menu(callback, state)


@router.callback_query(F.data == "admin_site_style_menu")
async def show_site_style_menu(callback: CallbackQuery, state: FSMContext):
    """Одно меню оформления сайта: готовый стиль сразу для витрины, кабинета и «Космоса»."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import SITE_STYLES, get_site_style_id
    current_id = get_site_style_id()
    lines = ["🎨 <b>Оформление сайта</b>\n",
             "Стиль применяется сразу ко всему сайту:\n"
             "• витрина /shop\n"
             "• личный кабинет и мини-приложение\n"]
    for sid, info in SITE_STYLES.items():
        mark = "✅ " if sid == current_id else ""
        lines.append(f"{mark}<b>{info['label']}</b>\n{info['description']}")
    if not current_id:
        lines.append("✳️ Сейчас — свой набор тем (выбран в «Тонкой настройке»).")

    builder = InlineKeyboardBuilder()
    for sid, info in SITE_STYLES.items():
        mark = "✅ " if sid == current_id else ""
        builder.row(InlineKeyboardButton(text=f"{mark}{info['label']}", callback_data=f"admin_set_site_style:{sid}"))
    builder.row(InlineKeyboardButton(text=f"📄 Шаблон /welcome: {WELCOME_TEMPLATES[get_welcome_template_id()]['label']}",
                                     callback_data="admin_welcome_template_menu"))
    builder.row(InlineKeyboardButton(text="🛍 Тонкая настройка: витрина", callback_data="admin_shop_theme_menu"),
                InlineKeyboardButton(text="🎭 Тонкая настройка: кабинет", callback_data="admin_cabinet_theme_menu"))
    from bot.keyboards.admin_misc import back_button, home_button
    builder.row(back_button("admin_integrations_site"), home_button())

    await safe_edit_or_send(callback.message, "\n\n".join(lines), reply_markup=builder.as_markup())
    await callback.answer()


@router.callback_query(F.data == "admin_themes_demo")
async def show_themes_demo_page_link(callback: CallbackQuery):
    """Ссылка на демо-страницу /themes — живой предпросмотр всех тем витрины,
    кабинета, шаблонов /welcome и готовых стилей с применением в один клик.
    Доступ к странице — только по одноразовому токену из этой ссылки."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import get_themes_demo_token, get_effective_webapp_url
    base = (get_effective_webapp_url() or "").rstrip("/")
    if not base:
        await callback.answer("Сначала укажите домен сайта", show_alert=True)
        return
    token = get_themes_demo_token(create=True)
    url = f"{base}/themes?token={token}"

    text = ("🖼 <b>Демо всех тем и шаблонов</b>\n\n"
            "Страница с живым предпросмотром всего оформления:\n"
            "• темы витрины /shop (включая «Космос»)\n"
            "• темы личного кабинета\n"
            "• шаблоны страницы /welcome\n"
            "• готовые стили сайта\n\n"
            "Любую тему можно применить прямо со страницы — изменения сразу "
            "вступят в силу для всех посетителей.\n\n"
            f"🔗 Ссылка (доступ только по ней, никому не передавайте):\n<code>{url}</code>")

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text="🖼 Открыть демо-страницу", url=url))
    from bot.keyboards.admin_misc import back_button, home_button
    builder.row(back_button("admin_integrations_site"), home_button())
    await safe_edit_or_send(callback.message, text, reply_markup=builder.as_markup())
    await callback.answer()


@router.callback_query(F.data.startswith("admin_set_site_style:"))
async def set_site_style_handler(callback: CallbackQuery, state: FSMContext):
    """Применяет готовый стиль сайта и возвращает в это же меню."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import SITE_STYLES, set_site_style
    style_id = callback.data.split(":", 1)[1]
    if style_id not in SITE_STYLES:
        await callback.answer("❌ Неизвестный стиль", show_alert=True)
        return
    set_site_style(style_id)
    await callback.answer(f"✅ Применён стиль: {SITE_STYLES[style_id]['label']}")
    await show_site_style_menu(callback, state)


@router.callback_query(F.data == "admin_device_limit_type_menu")
async def show_device_limit_type_menu(callback: CallbackQuery, state: FSMContext):
    """Показывает выбор типа ограничения количества устройств на ключ."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import DEVICE_LIMIT_TYPES, get_device_limit_type

    current_id = get_device_limit_type()
    lines = [
        "📱 <b>Ограничение устройств на ключ</b>\n",
        "Общая настройка для всех тарифов и ключей — выбирает СПОСОБ подсчёта устройств:\n",
    ]
    for tid, info in DEVICE_LIMIT_TYPES.items():
        mark = "✅ " if tid == current_id else ""
        lines.append(f"{mark}<b>{info['label']}</b>\n{info['description']}")
    lines.append(
        "\n💡 Само ЧИСЛО разрешённых устройств настраивается не здесь, а "
        "отдельно у каждого тарифа: ⚙️ Настройки → 💳 Тарифы → выбери тариф "
        "→ пункт «Устройств»."
    )

    from aiogram.utils.keyboard import InlineKeyboardBuilder
    builder = InlineKeyboardBuilder()
    for tid, info in DEVICE_LIMIT_TYPES.items():
        mark = "✅ " if tid == current_id else ""
        builder.row(InlineKeyboardButton(text=f"{mark}{info['label']}", callback_data=f"admin_set_device_limit_type:{tid}"))
    builder.row(InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_integrations_limits"))

    await safe_edit_or_send(callback.message, "\n\n".join(lines), reply_markup=builder.as_markup())
    await callback.answer()


@router.callback_query(F.data.startswith("admin_set_device_limit_type:"))
async def set_device_limit_type_handler(callback: CallbackQuery, state: FSMContext):
    """Сохраняет выбранный тип ограничения устройств."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import DEVICE_LIMIT_TYPES, set_device_limit_type

    type_id = callback.data.split(":", 1)[1]
    try:
        set_device_limit_type(type_id)
        await callback.answer(f"✅ Применено: {DEVICE_LIMIT_TYPES[type_id]['label']}")
    except ValueError:
        await callback.answer("❌ Неизвестный тип", show_alert=True)
        return

    await show_device_limit_type_menu(callback, state)


# ============================================================
# Название бренда (для текстов AI-помощника)
# ============================================================

@router.callback_query(F.data == "admin_edit_brand_name")
async def edit_brand_name_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    await state.set_state(AdminStates.edit_brand_name)
    current = get_effective_brand_name()
    await safe_edit_or_send(
        callback.message,
        f"🏷 <b>Название бренда</b>\n\nТекущее: <code>{current}</code>\n\n"
        "Как AI-помощник должен называть ваш сервис, отвечая клиентам "
        "(например: <code>EDITION</code>, <code>MyVPN</code>). Отправьте новое название.\n\n"
        "⚠️ После сохранения перезапустите AI-сервис на сервере: <code>systemctl restart eclipse-ai</code>",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_site'),
    )
    await callback.answer()


@router.message(AdminStates.edit_brand_name)
async def edit_brand_name_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if not value or len(value) > 64:
        await safe_edit_or_send(message, "❌ Название должно быть непустым и короче 64 символов. Попробуйте ещё раз.")
        return

    try:
        await message.delete()
    except Exception:
        pass

    set_brand_name(value)
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(
        f"✅ Название бренда сохранено: <code>{value}</code>\n\n"
        "⚠️ Не забудьте: <code>systemctl restart eclipse-ai</code>",
        parse_mode="HTML", reply_markup=integrations_menu_kb(),
    )


# ============================================================
# Своё приложение (AI рекомендует его в первую очередь, если задано)
# ============================================================

@router.callback_query(F.data == "admin_edit_own_app")
async def edit_own_app_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from bot.services.license import is_feature_available
    if not is_feature_available("custom_app"):
        await callback.answer("Эта функция доступна на вашем тарифе", show_alert=True)
        return

    await state.set_state(AdminStates.edit_own_app_name)
    current_name = get_effective_own_app_name()
    current_url = get_effective_own_app_url()
    current_text = f"{current_name} — {current_url}" if current_name else "не задано (рекомендуются только Happ/INCY)"
    await safe_edit_or_send(
        callback.message,
        f"📱 <b>Своё приложение</b>\n\nТекущее: <code>{current_text}</code>\n\n"
        "Если у вас есть собственный VPN-клиент — AI-помощник будет рекомендовать "
        "именно его в первую очередь. Отправьте название и ссылку в двух строках:\n"
        "<code>Название\nhttps://ссылка-на-приложение</code>\n\n"
        "Чтобы убрать (рекомендовать только сторонние клиенты) — отправьте одно тире: <code>-</code>\n\n"
        "⚠️ После сохранения перезапустите AI-сервис на сервере: <code>systemctl restart eclipse-ai</code>",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_site'),
    )
    await callback.answer()


@router.message(AdminStates.edit_own_app_name)
async def edit_own_app_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    raw = get_message_text_for_storage(message, "plain").strip()

    try:
        await message.delete()
    except Exception:
        pass

    if raw == "-":
        set_own_app_name("")
        set_own_app_url("")
        await state.set_state(AdminStates.integrations_menu)
        await message.answer(
            "✅ Своё приложение убрано — AI будет рекомендовать только сторонние клиенты (Happ, INCY).\n\n"
            "⚠️ Не забудьте: <code>systemctl restart eclipse-ai</code>",
            parse_mode="HTML", reply_markup=integrations_menu_kb(),
        )
        return

    lines = [ln.strip() for ln in raw.split("\n") if ln.strip()]
    if len(lines) != 2 or not (lines[1].startswith("https://") or lines[1].startswith("http://")):
        await safe_edit_or_send(
            message,
            "❌ Нужно ровно две строки: название на первой, ссылка (начинающаяся с https://) на второй. "
            "Или отправьте <code>-</code>, чтобы убрать рекомендацию своего приложения.",
        )
        return

    name, url = lines
    set_own_app_name(name)
    set_own_app_url(url)
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(
        f"✅ Своё приложение сохранено: <code>{name}</code> — <code>{url}</code>\n\n"
        "⚠️ Не забудьте: <code>systemctl restart eclipse-ai</code>",
        parse_mode="HTML", reply_markup=integrations_menu_kb(),
    )


# ============================================================
# Ключ AI (Groq)
# ============================================================

@router.callback_query(F.data == "admin_edit_groq_key")
async def edit_groq_key_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    await state.set_state(AdminStates.edit_groq_key)
    current = get_effective_groq_api_key()
    await safe_edit_or_send(
        callback.message,
        f"🤖 <b>Ключ AI (Groq)</b>\n\nТекущий: <code>{_mask_secret(current)}</code>\n\n"
        "Получите бесплатный ключ на console.groq.com → API Keys, затем отправьте его сюда.\n\n"
        "⚠️ После сохранения перезапустите AI-сервис на сервере: <code>systemctl restart eclipse-ai</code>",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_apikeys'),
    )
    await callback.answer()


@router.message(AdminStates.edit_groq_key)
async def edit_groq_key_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if len(value) < 10:
        await safe_edit_or_send(message, "❌ Слишком короткое значение. Проверьте, что скопировали ключ целиком.")
        return

    try:
        await message.delete()
    except Exception:
        pass

    set_groq_api_key(value)
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(
        f"✅ Ключ сохранён: <code>{_mask_secret(value)}</code>\n\n"
        "⚠️ Не забудьте: <code>systemctl restart eclipse-ai</code>",
        parse_mode="HTML", reply_markup=integrations_menu_kb(),
    )


# ============================================================
# Ключ AI (Gemini) — резервный лейн
# ============================================================

@router.callback_query(F.data == "admin_edit_gemini_key")
async def edit_gemini_key_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    await state.set_state(AdminStates.edit_gemini_key)
    current = get_effective_gemini_api_key()
    await safe_edit_or_send(
        callback.message,
        f"✨ <b>Ключ AI (Gemini)</b>\n\nТекущий: <code>{_mask_secret(current)}</code>\n\n"
        "Резервный лейн — используется, когда все модели Groq недоступны. "
        "Получите бесплатный ключ на aistudio.google.com → Get API key, затем отправьте его сюда.\n\n"
        "⚠️ После сохранения перезапустите AI-сервис на сервере: <code>systemctl restart eclipse-ai</code>",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_apikeys'),
    )
    await callback.answer()


@router.message(AdminStates.edit_gemini_key)
async def edit_gemini_key_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if len(value) < 10:
        await safe_edit_or_send(message, "❌ Слишком короткое значение. Проверьте, что скопировали ключ целиком.")
        return

    try:
        await message.delete()
    except Exception:
        pass

    set_gemini_api_key(value)
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(
        f"✅ Ключ сохранён: <code>{_mask_secret(value)}</code>\n\n"
        "⚠️ Не забудьте: <code>systemctl restart eclipse-ai</code>",
        parse_mode="HTML", reply_markup=integrations_menu_kb(),
    )


# ============================================================
# Ключ AI (NVIDIA NIM) — дополнительный лейн
# ============================================================

@router.callback_query(F.data == "admin_edit_nvidia_key")
async def edit_nvidia_key_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    await state.set_state(AdminStates.edit_nvidia_key)
    current = get_effective_nvidia_api_key()
    await safe_edit_or_send(
        callback.message,
        f"🟢 <b>Ключ AI (NVIDIA NIM)</b>\n\nТекущий: <code>{_mask_secret(current)}</code>\n\n"
        "Дополнительный лейн — включается, когда недоступны модели Groq и Gemini. "
        "Модель: <code>Nemotron 3 Ultra 550B</code> (nvidia/nemotron-3-ultra-550b-a55b). "
        "Бесплатный ключ без карты: build.nvidia.com → API Keys (лимит ~40 запросов в минуту), затем отправьте его сюда.\n\n"
        "⚠️ После сохранения перезапустите AI-сервис на сервере: <code>systemctl restart eclipse-ai</code>",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_apikeys'),
    )
    await callback.answer()


@router.message(AdminStates.edit_nvidia_key)
async def edit_nvidia_key_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if len(value) < 10:
        await safe_edit_or_send(message, "❌ Слишком короткое значение. Проверьте, что скопировали ключ целиком.")
        return

    try:
        await message.delete()
    except Exception:
        pass

    set_nvidia_api_key(value)
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(
        f"✅ Ключ сохранён: <code>{_mask_secret(value)}</code>\n\n"
        "⚠️ Не забудьте: <code>systemctl restart eclipse-ai</code>",
        parse_mode="HTML", reply_markup=integrations_menu_kb(),
    )


# ============================================================
# Ключ веб-поиска (Tavily)
# ============================================================

@router.callback_query(F.data == "admin_edit_tavily_key")
async def edit_tavily_key_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    await state.set_state(AdminStates.edit_tavily_key)
    current = get_effective_tavily_api_key()
    await safe_edit_or_send(
        callback.message,
        f"🔍 <b>Ключ веб-поиска (Tavily)</b>\n\nТекущий: <code>{_mask_secret(current)}</code>\n\n"
        "Используется AI-консультантом для поиска актуальной информации в интернете.\n"
        "Получите бесплатный ключ на tavily.com → API Keys, затем отправьте его сюда.\n\n"
        "⚠️ После сохранения перезапустите AI-сервис на сервере: <code>systemctl restart eclipse-ai</code>",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_apikeys'),
    )
    await callback.answer()


@router.message(AdminStates.edit_tavily_key)
async def edit_tavily_key_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if len(value) < 10:
        await safe_edit_or_send(message, "❌ Слишком короткое значение. Проверьте, что скопировали ключ целиком.")
        return

    try:
        await message.delete()
    except Exception:
        pass

    set_tavily_api_key(value)
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(
        f"✅ Ключ сохранён: <code>{_mask_secret(value)}</code>\n\n"
        "⚠️ Не забудьте: <code>systemctl restart eclipse-ai</code>",
        parse_mode="HTML", reply_markup=integrations_menu_kb(),
    )


# ============================================================
# OAuth-провайдеры (Google / Яндекс / VK)
# ============================================================

@router.callback_query(F.data == "admin_noop")
async def admin_noop_handler(callback: CallbackQuery):
    """Кнопка-подпись без действия — просто гасит спиннер загрузки."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await callback.answer()


@router.callback_query(F.data.startswith("admin_toggle_auth_method:"))
async def toggle_auth_method(callback: CallbackQuery):
    """Включает/выключает конкретный способ входа на сайте (OAuth или
    вход по коду из бота) — независимо от того, настроены ли для него
    учётные данные."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import (
        SITE_AUTH_METHODS, is_site_auth_method_enabled, set_site_auth_method_enabled,
    )

    method = callback.data.split(":", 1)[1]
    if method not in SITE_AUTH_METHODS:
        await callback.answer("Неизвестный способ входа", show_alert=True)
        return

    new_value = not is_site_auth_method_enabled(method)
    set_site_auth_method_enabled(method, new_value)

    label = SITE_AUTH_METHODS[method]
    await callback.answer(f"{'✅ Включено' if new_value else '❌ Выключено'}: {label}")
    await safe_edit_or_send(callback.message, _integrations_menu_text(), reply_markup=integrations_menu_kb())


# ============================================================
# Почта (SMTP) — код входа по Email и подтверждение смены почты
# ============================================================

_SMTP_MENU_TEXT = (
    "✉️ <b>Почта (SMTP)</b>\n\n"
    "Через почту работают вход по Email и подтверждение смены почты в кабинете "
    "и приложении. Пока не заполнены хост, логин, пароль и отправитель, "
    "эти функции у клиентов скрыты.\n\n"
    "<b>Пароль — не от ящика, а «пароль приложения»:</b>\n"
    "• Mail.ru: Настройки → Безопасность → Пароли для внешних приложений\n"
    "• Яндекс: id.yandex.ru → Безопасность → Пароли приложений\n"
    "• Gmail: Аккаунт Google → Безопасность → Пароли приложений (нужна 2FA)\n\n"
    "<b>Порты:</b> 465 — SSL (обычно), 587 — STARTTLS.\n"
    "Отправитель обычно совпадает с логином.\n\n"
    "После настройки включите «📧 Вход по Email» — это отдельный переключатель."
)

_SMTP_FIELDS = {
    "host": (AdminStates.edit_smtp_host, "smtp_host", "Хост SMTP",
             "например <code>smtp.mail.ru</code>, <code>smtp.yandex.ru</code>, <code>smtp.gmail.com</code>"),
    "port": (AdminStates.edit_smtp_port, "smtp_port", "Порт",
             "обычно <code>465</code> (SSL). Если провайдер требует STARTTLS — <code>587</code>"),
    "user": (AdminStates.edit_smtp_user, "smtp_user", "Логин",
             "полный адрес ящика, например <code>name@mail.ru</code>"),
    "password": (AdminStates.edit_smtp_password, "smtp_password", "Пароль приложения",
                 "это не пароль от ящика: Mail.ru → Настройки → Безопасность → "
                 "Пароли для внешних приложений (Яндекс и Gmail — так же)"),
    "from": (AdminStates.edit_smtp_from, "smtp_from", "Адрес отправителя",
             "обычно совпадает с логином, например <code>name@mail.ru</code>"),
}


def _smtp_menu_text() -> str:
    from bot.services.email_sender import is_email_configured
    status = "🟢 настроено" if is_email_configured() else "🔴 не настроено"
    return _SMTP_MENU_TEXT + f"\n\nСтатус: {status}"


@router.callback_query(F.data == "admin_integrations_smtp")
async def show_smtp_menu(callback: CallbackQuery, state: FSMContext):
    """Настройка SMTP из бота: админам не нужно править secrets.env на сервере."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.services.license import GATED_FEATURES, is_feature_available
    if not is_feature_available("site_webapp"):
        await callback.answer(
            f"Входит в лицензию: {GATED_FEATURES['site_webapp']}", show_alert=True
        )
        return
    from bot.keyboards.admin_settings import integrations_smtp_menu_kb
    await state.set_state(AdminStates.integrations_menu)
    await safe_edit_or_send(callback.message, _smtp_menu_text(), reply_markup=integrations_smtp_menu_kb())
    await callback.answer()


@router.callback_query(F.data.startswith("admin_edit_smtp:"))
async def edit_smtp_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    field = callback.data.split(":", 1)[1]
    if field not in _SMTP_FIELDS:
        await callback.answer("Неизвестное поле", show_alert=True)
        return
    field_state, setting_key, label, hint = _SMTP_FIELDS[field]

    from bot.services.email_sender import smtp_config
    current = smtp_config().get(field, "")
    shown = (_mask_secret(current) if field == "password" else current) or "не задан"

    await state.set_state(field_state)
    await safe_edit_or_send(
        callback.message,
        f"✉️ <b>{label}</b>\n\n"
        f"Сейчас: <code>{shown}</code>\n\n"
        f"{hint}\n\n"
        "Отправьте новое значение одним сообщением.",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_smtp'),
    )
    await callback.answer()


async def _save_smtp_field(message: Message, state: FSMContext, field: str, value: str) -> None:
    from database.db_settings import set_setting
    from bot.keyboards.admin_settings import integrations_smtp_menu_kb

    _field_state, setting_key, label, _ = _SMTP_FIELDS[field]
    set_setting(setting_key, value)
    try:
        await message.delete()
    except Exception:
        pass
    await state.set_state(AdminStates.integrations_menu)
    shown = _mask_secret(value) if field == "password" else value
    await message.answer(f"✅ Сохранено: <b>{label}</b> = <code>{shown}</code>", parse_mode="HTML")
    await message.answer(_smtp_menu_text(), parse_mode="HTML", reply_markup=integrations_smtp_menu_kb())


@router.message(AdminStates.edit_smtp_host)
async def edit_smtp_host_save(message: Message, state: FSMContext):
    value = get_message_text_for_storage(message, "plain").strip().lower()
    value = value.replace("https://", "").replace("http://", "").strip("/ ")
    if not value or "." not in value or " " in value:
        await safe_edit_or_send(
            message,
            "❌ Нужен только адрес сервера, например <code>smtp.mail.ru</code> — без "
            "<code>https://</code> и пробелов. Попробуйте ещё раз.",
        )
        return
    await _save_smtp_field(message, state, "host", value)


@router.message(AdminStates.edit_smtp_port)
async def edit_smtp_port_save(message: Message, state: FSMContext):
    value = get_message_text_for_storage(message, "plain").strip()
    if not value.isdigit() or not (1 <= int(value) <= 65535):
        await safe_edit_or_send(message, "❌ Порт — число от 1 до 65535. Обычно 465 или 587.")
        return
    await _save_smtp_field(message, state, "port", value)


@router.message(AdminStates.edit_smtp_user)
async def edit_smtp_user_save(message: Message, state: FSMContext):
    from bot.services.email_sender import normalize_email
    email = normalize_email(get_message_text_for_storage(message, "plain"))
    if not email:
        await safe_edit_or_send(message, "❌ Нужен полный адрес ящика, например <code>name@mail.ru</code>.")
        return
    await _save_smtp_field(message, state, "user", email)


@router.message(AdminStates.edit_smtp_from)
async def edit_smtp_from_save(message: Message, state: FSMContext):
    from bot.services.email_sender import normalize_email
    email = normalize_email(get_message_text_for_storage(message, "plain"))
    if not email:
        await safe_edit_or_send(message, "❌ Нужен адрес отправителя, например <code>name@mail.ru</code>.")
        return
    await _save_smtp_field(message, state, "from", email)


@router.message(AdminStates.edit_smtp_password)
async def edit_smtp_password_save(message: Message, state: FSMContext):
    value = get_message_text_for_storage(message, "plain").strip().replace(" ", "")
    if len(value) < 6:
        await safe_edit_or_send(
            message,
            "❌ Пароль приложения короче 6 символов — похоже, это не он.\n\n"
            "Нужен пароль для внешнего приложения из настроек почты, а не пароль от ящика.",
        )
        return
    await _save_smtp_field(message, state, "password", value)


@router.callback_query(F.data == "admin_smtp_test")
async def smtp_test_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.services.email_sender import is_email_configured
    if not is_email_configured():
        await callback.answer("Сначала заполните хост, логин, пароль и отправителя", show_alert=True)
        return
    await state.set_state(AdminStates.edit_smtp_test_to)
    await safe_edit_or_send(
        callback.message,
        "📨 <b>Проверка отправки</b>\n\n"
        "Отправьте адрес, на который прислать проверочное письмо. "
        "Если оно дойдёт — SMTP настроен верно.",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_smtp'),
    )
    await callback.answer()


@router.message(AdminStates.edit_smtp_test_to)
async def smtp_test_send(message: Message, state: FSMContext):
    from bot.services import email_sender

    to_email = email_sender.normalize_email(get_message_text_for_storage(message, "plain"))
    if not to_email:
        await safe_edit_or_send(message, "❌ Проверьте адрес почты и попробуйте ещё раз.")
        return

    error = ""
    try:
        await asyncio.to_thread(email_sender.send_test_message, to_email, get_effective_brand_name())
    except Exception as e:  # noqa: BLE001 — показываем причину админу
        error = str(e)[:300]

    try:
        await message.delete()
    except Exception:
        pass
    await state.set_state(AdminStates.integrations_menu)
    from bot.keyboards.admin_settings import integrations_smtp_menu_kb
    if error:
        await message.answer(
            f"❌ Не удалось отправить письмо на <code>{to_email}</code>.\n\n"
            f"Причина: <code>{error}</code>\n\n"
            "Чаще всего: неверный пароль приложения, закрыт доступ по SMTP у почтового "
            "провайдера или блокировка порта на сервере.",
            parse_mode="HTML",
        )
    else:
        await message.answer(
            f"✅ Письмо отправлено на <code>{to_email}</code>. Если его нет — проверьте «Спам».",
            parse_mode="HTML",
        )
    await message.answer(_smtp_menu_text(), parse_mode="HTML", reply_markup=integrations_smtp_menu_kb())


@router.callback_query(F.data.startswith("admin_toggle_client_setting:"))
async def toggle_client_setting(callback: CallbackQuery):
    """Включает/выключает конкретную настройку для КОНКРЕТНОГО
    приложения (Happ или INCY по отдельности) — обнаружено на практике,
    что эти два приложения по-разному трактуют одни и те же 'Advanced
    parameter' заголовки, поэтому настраиваются раздельно."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import (
        get_happ_provider_id, is_client_toggle_enabled, set_client_toggle_enabled,
        CLIENT_APPS, CLIENT_TOGGLE_LABELS_BY_APP,
    )

    _, app, toggle = callback.data.split(":", 2)
    if app not in CLIENT_APPS or toggle not in CLIENT_TOGGLE_LABELS_BY_APP.get(app, {}):
        await callback.answer("Неизвестная настройка", show_alert=True)
        return

    new_value = not is_client_toggle_enabled(app, toggle)
    set_client_toggle_enabled(app, toggle, new_value)

    warning = ""
    if app == "happ" and new_value and not get_happ_provider_id():
        warning = " ⚠️ Задай ещё Provider ID выше — без него это официально не гарантированно работает."
    label = CLIENT_TOGGLE_LABELS_BY_APP[app][toggle]
    app_label = CLIENT_APPS[app]
    await callback.answer(f"{'✅ Включено' if new_value else '❌ Выключено'} для {app_label}: {label}.{warning}", show_alert=bool(warning))

    from bot.keyboards.admin_settings import integrations_client_app_menu_kb
    await safe_edit_or_send(callback.message, f"{'📱' if app == 'happ' else '⚡'} <b>{app_label}</b>", reply_markup=integrations_client_app_menu_kb(app))


@router.callback_query(F.data == "admin_edit_incy_update_interval")
async def edit_incy_update_interval_start(callback: CallbackQuery, state: FSMContext):
    """Запрашивает интервал автообновления подписки в INCY — в отличие
    от Happ, это ЧИСЛО часов (profile-update-interval), а не простой
    переключатель."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from database.requests import get_incy_update_interval_hours
    await state.set_state(AdminStates.edit_incy_update_interval)
    current = get_incy_update_interval_hours()
    current_text = f"{current} ч." if current else "не задан"
    await safe_edit_or_send(
        callback.message,
        f"⏱ <b>Интервал автообновления подписки в INCY</b>\n\nТекущее значение: {current_text}\n\n"
        "Пришли число — сколько часов между автоматическими обновлениями подписки в приложении "
        "(целое число, кратное 1 часу). Пришли <code>0</code>, чтобы сбросить и не отправлять "
        "этот параметр вообще (тогда приложение использует своё поведение по умолчанию).",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_incy'),
    )
    await callback.answer()


@router.message(AdminStates.edit_incy_update_interval, F.text)
async def edit_incy_update_interval_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    text = (message.text or '').strip()
    if not text.isdigit():
        await safe_edit_or_send(message, "❌ Пришли целое число (часы), например <code>6</code>, или <code>0</code> для сброса.")
        return

    hours = int(text)
    try:
        await message.delete()
    except Exception:
        pass

    from database.requests import set_incy_update_interval_hours
    set_incy_update_interval_hours(hours if hours > 0 else None)

    await state.clear()
    from bot.keyboards.admin_settings import integrations_client_app_menu_kb
    status = f"{hours} ч." if hours > 0 else "сброшен (используется поведение приложения по умолчанию)"
    await safe_edit_or_send(
        message,
        f"✅ Интервал автообновления INCY: {status}",
        reply_markup=integrations_client_app_menu_kb('incy'),
    )


@router.callback_query(F.data.startswith("admin_edit_oauth:"))
async def edit_oauth_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    provider = callback.data.split(":")[1]
    if provider not in _PROVIDER_NAMES:
        await callback.answer("Неизвестный провайдер", show_alert=True)
        return

    await state.update_data(oauth_provider=provider)
    await state.set_state(AdminStates.edit_oauth_client_id)

    client_id, client_secret = get_effective_oauth_credentials(provider)
    name = _PROVIDER_NAMES[provider]
    await safe_edit_or_send(
        callback.message,
        f"ℹ️ Redirect URI для регистрации приложения {name} (потребуется на сайте {name}, не сюда):\n"
        f"<code>{get_effective_webapp_url()}/auth/{provider}/callback</code>\n\n"
        f"— — —\n\n"
        f"{name} OAuth — <b>Client ID</b>\n\n"
        f"Текущий: <code>{client_id or 'не задан'}</code>\n\n"
        f"Теперь отправьте сюда Client ID из консоли разработчика {name} (не ссылку выше).",
        reply_markup=integrations_edit_cancel_kb('admin_integrations_auth'),
    )
    await callback.answer()


@router.message(AdminStates.edit_oauth_client_id)
async def edit_oauth_client_id_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if len(value) < 3:
        await safe_edit_or_send(message, "❌ Слишком короткое значение. Попробуйте ещё раз.")
        return
    if value.startswith("http://") or value.startswith("https://"):
        await safe_edit_or_send(
            message,
            "❌ Это похоже на ссылку (например, Redirect URI), а не на Client ID.\n"
            "Client ID выглядит как набор цифр/букв из консоли разработчика. Попробуйте ещё раз.",
        )
        return

    try:
        await message.delete()
    except Exception:
        pass

    await state.update_data(oauth_client_id=value)
    await state.set_state(AdminStates.edit_oauth_client_secret)

    data = await state.get_data()
    provider = data.get("oauth_provider")
    name = _PROVIDER_NAMES.get(provider, provider)
    await message.answer(
        f"{name} OAuth — <b>Client Secret</b>\n\nТеперь отправьте Client Secret.",
        parse_mode="HTML", reply_markup=integrations_edit_cancel_kb('admin_integrations_auth'),
    )


@router.message(AdminStates.edit_oauth_client_secret)
async def edit_oauth_client_secret_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = get_message_text_for_storage(message, "plain").strip()
    if len(value) < 3:
        await safe_edit_or_send(message, "❌ Слишком короткое значение. Попробуйте ещё раз.")
        return
    if value.startswith("http://") or value.startswith("https://"):
        await safe_edit_or_send(
            message,
            "❌ Это похоже на ссылку (например, Redirect URI), а не на Client Secret.\n"
            "Client Secret — это отдельная строка-пароль из консоли разработчика, не ссылка. Попробуйте ещё раз.",
        )
        return

    try:
        await message.delete()
    except Exception:
        pass

    data = await state.get_data()
    provider = data.get("oauth_provider")
    client_id = data.get("oauth_client_id")
    if not provider or not client_id:
        await message.answer("❌ Данные сессии потеряны, начните заново через меню интеграций.")
        await state.set_state(AdminStates.integrations_menu)
        return

    set_oauth_credentials(provider, client_id, value)
    name = _PROVIDER_NAMES.get(provider, provider)
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(
        f"✅ {name} OAuth сохранён: <code>{_mask_secret(value)}</code>",
        parse_mode="HTML", reply_markup=integrations_menu_kb(),
    )


# ============================================================
# Удаление Cloudflare API-токена и резервного домена
# ============================================================

def _delete_confirm_kb(confirm_callback: str, cancel_callback: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="🗑 Да, удалить", callback_data=confirm_callback),
        InlineKeyboardButton(text="❌ Отмена", callback_data=cancel_callback),
    )
    return builder.as_markup()


@router.callback_query(F.data == "admin_delete_cloudflare_token_ask")
async def delete_cloudflare_token_ask(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await safe_edit_or_send(
        callback.message,
        "☁️ Удалить сохранённый Cloudflare API-токен?\n\n"
        "Автонастройка новых резервных доменов через Cloudflare перестанет работать, "
        "пока вы не зададите токен заново. Уже настроенные домены не пострадают.",
        reply_markup=_delete_confirm_kb("admin_delete_cloudflare_token_confirm", "admin_integrations_site"),
    )
    await callback.answer()


@router.callback_query(F.data == "admin_delete_cloudflare_token_confirm")
async def delete_cloudflare_token_confirm(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import set_cloudflare_api_token
    from bot.keyboards.admin_settings import integrations_site_menu_kb
    set_cloudflare_api_token("")
    await state.clear()
    await callback.answer("✅ Токен удалён")
    await safe_edit_or_send(callback.message, "🌐 <b>Сайт и витрина</b>", reply_markup=integrations_site_menu_kb())


@router.callback_query(F.data == "admin_delete_webapp_url_backup_ask")
async def delete_webapp_url_backup_ask(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import get_webapp_url_backup
    current = get_webapp_url_backup()
    await safe_edit_or_send(
        callback.message,
        f"🔁 Удалить резервный домен <code>{current}</code> из настроек бота?\n\n"
        "Это уберёт домен только из настроек бота — сам сайт, nginx-конфиг и SSL-сертификат "
        "на сервере останутся нетронутыми, домен нужно будет удалить вручную, если он больше не нужен.",
        reply_markup=_delete_confirm_kb("admin_delete_webapp_url_backup_confirm", "admin_integrations_site"),
    )
    await callback.answer()


@router.callback_query(F.data == "admin_delete_webapp_url_backup_confirm")
async def delete_webapp_url_backup_confirm(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import set_webapp_url_backup
    from bot.keyboards.admin_settings import integrations_site_menu_kb
    set_webapp_url_backup("")
    await state.clear()
    await callback.answer("✅ Резервный домен удалён из настроек")
    await safe_edit_or_send(callback.message, "🌐 <b>Сайт и витрина</b>", reply_markup=integrations_site_menu_kb())


# ============================================================
# happ-proxy.com API — лимитированные ссылки, HWID, push/remote
# ============================================================

def _happ_proxy_menu_text() -> str:
    return (
        "🌐 <b>happ-proxy.com API</b>\n\n"
        "provider_code и auth_key — из личного кабинета happ-proxy.com, раздел API "
        "(это ОТДЕЛЬНЫЕ данные от Happ Provider ID выше — тот просто уходит в заголовок "
        "подписки, а эти нужны для вызовов API).\n\n"
        "После задания provider_code/auth_key при первом импорте в Happ у клиента бот сам "
        "зарегистрирует домен сайта и создаст лимитированную ссылку (install_code) для его "
        "подписки — с лимитом устройств из настройки ниже. Push и «обновить подписку» требуют "
        "платного тарифа happ-proxy.com (Enterprise для push, Pro/Enterprise для remote-команд).\n\n"
        "🔗 <b>Лимит устройств Happ</b>\n"
        "• Вкл — лимит считает и держит Happ (лимитированная ссылка)\n"
        "• Выкл — новые ссылки не создаются, подписка отдаётся обычной, лимит держит панель по HWID/IP\n"
        "• Уже выданные ссылки продолжают работать\n"
        "• Минус выкл: Happ сам не покажет «лимит превышен», а клиент без HWID считается менее точно"
    )


@router.callback_query(F.data == "admin_toggle_happ_install")
async def toggle_happ_install(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import is_happ_install_enabled, set_happ_install_enabled
    set_happ_install_enabled(not is_happ_install_enabled())
    from bot.keyboards.admin_settings import happ_proxy_menu_kb
    await safe_edit_or_send(callback.message, _happ_proxy_menu_text(), reply_markup=happ_proxy_menu_kb())
    await callback.answer("✅ Готово")


@router.callback_query(F.data == "admin_happ_proxy_menu")
async def show_happ_proxy_menu(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.clear()
    from bot.keyboards.admin_settings import happ_proxy_menu_kb
    await safe_edit_or_send(callback.message, _happ_proxy_menu_text(), reply_markup=happ_proxy_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "admin_edit_happ_proxy_provider_code")
async def edit_happ_proxy_provider_code_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import get_happ_proxy_provider_code
    await state.set_state(AdminStates.edit_happ_proxy_provider_code)
    current = get_happ_proxy_provider_code()
    await safe_edit_or_send(
        callback.message,
        f"🔑 <b>provider_code (happ-proxy.com API)</b>\n\nТекущее значение: <code>{_mask_secret(current) if current else 'не задан'}</code>\n\n"
        "8 символов, буквы и цифры. Это ТОТ ЖЕ КОД, что и Happ Provider ID — в личном кабинете "
        "happ-proxy.com он показан в шапке как «ID провайдера» / «Provider ID». Если уже задавали "
        "Provider ID для заголовка подписки — можно отправить то же самое значение (или просто "
        "нажать «Отмена»: он и так будет использован автоматически, менять здесь не обязательно).\n\n"
        "Отправь provider_code:",
        reply_markup=integrations_edit_cancel_kb('admin_happ_proxy_menu'),
    )
    await callback.answer()


@router.message(AdminStates.edit_happ_proxy_provider_code, F.text, ~F.text.startswith('/'))
async def edit_happ_proxy_provider_code_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    import re as _re
    value = get_message_text_for_storage(message, "plain").strip()
    try:
        await message.delete()
    except Exception:
        pass
    if not _re.fullmatch(r"[A-Za-z0-9]{8}", value):
        await message.answer("❌ provider_code должен быть строго 8 символов (буквы/цифры). Попробуй ещё раз или нажми «Отмена».")
        return
    from database.requests import set_happ_proxy_provider_code
    set_happ_proxy_provider_code(value)
    await state.set_state(AdminStates.integrations_menu)
    from bot.keyboards.admin_settings import happ_proxy_menu_kb
    await message.answer(f"✅ provider_code сохранён: <code>{_mask_secret(value)}</code>", parse_mode="HTML")
    await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())


@router.callback_query(F.data == "admin_edit_happ_proxy_auth_key")
async def edit_happ_proxy_auth_key_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import get_happ_proxy_auth_key
    await state.set_state(AdminStates.edit_happ_proxy_auth_key)
    current = get_happ_proxy_auth_key()
    await safe_edit_or_send(
        callback.message,
        f"🔑 <b>auth_key (happ-proxy.com API)</b>\n\nТекущее значение: <code>{_mask_secret(current) if current else 'не задан'}</code>\n\n"
        "32 символа (буквы, цифры, «-» и «_»). Личный кабинет happ-proxy.com → раздел API.\n\n"
        "Отправь auth_key:",
        reply_markup=integrations_edit_cancel_kb('admin_happ_proxy_menu'),
    )
    await callback.answer()


@router.message(AdminStates.edit_happ_proxy_auth_key, F.text, ~F.text.startswith('/'))
async def edit_happ_proxy_auth_key_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    import re as _re
    value = get_message_text_for_storage(message, "plain").strip()
    try:
        await message.delete()
    except Exception:
        pass
    if not _re.fullmatch(r"[-_A-Za-z0-9]{32}", value):
        await message.answer("❌ auth_key должен быть строго 32 символа (буквы/цифры/-/_). Попробуй ещё раз или нажми «Отмена».")
        return
    from database.requests import set_happ_proxy_auth_key
    set_happ_proxy_auth_key(value)
    await state.set_state(AdminStates.integrations_menu)
    from bot.keyboards.admin_settings import happ_proxy_menu_kb
    await message.answer(f"✅ auth_key сохранён: <code>{_mask_secret(value)}</code>", parse_mode="HTML")
    await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())


@router.callback_query(F.data == "admin_edit_happ_install_limit")
async def edit_happ_install_limit_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import get_happ_install_limit
    await state.set_state(AdminStates.edit_happ_install_limit)
    await safe_edit_or_send(
        callback.message,
        f"🔢 <b>Лимит устройств по умолчанию</b>\n\nТекущее значение: {get_happ_install_limit()}\n\n"
        "Сколько устройств сможет установить одну и ту же подписку клиента через Happ (от 1 до 100).\n\n"
        "ℹ️ Применяется только к НОВЫМ лимитированным ссылкам. На уже созданные для существующих клиентов не влияет.\n\n"
        "Отправь число от 1 до 100:",
        reply_markup=integrations_edit_cancel_kb('admin_happ_proxy_menu'),
    )
    await callback.answer()


@router.message(AdminStates.edit_happ_install_limit, F.text, ~F.text.startswith('/'))
async def edit_happ_install_limit_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    value = get_message_text_for_storage(message, "plain").strip()
    if not value.isdigit() or not (1 <= int(value) <= 100):
        await message.answer("❌ Нужно целое число от 1 до 100. Попробуй ещё раз или нажми «Отмена».")
        return
    from database.requests import set_happ_install_limit
    set_happ_install_limit(int(value))
    await state.set_state(AdminStates.integrations_menu)
    from bot.keyboards.admin_settings import happ_proxy_menu_kb
    await message.answer(f"✅ Лимит устройств по умолчанию: {int(value)}")
    await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())


def _happ_proxy_error_text(e: "Exception") -> str:
    from bot.services.happ_proxy import HappProxyError
    if isinstance(e, HappProxyError):
        return f"❌ happ-proxy.com: {e.msg}"
    return f"❌ Ошибка: {e}"


async def _resolve_install_code_for_key(key_id: int):
    """Возвращает (key, install_code) для ключа, либо (key, None), если у
    ключа ещё не было импорта в Happ (нет sub_id или install_code ещё не
    создавался — он создаётся лениво при первом клике клиента на импорт,
    не заранее админом)."""
    from database.requests import get_vpn_key_by_id, get_happ_install_link
    key = get_vpn_key_by_id(key_id)
    if not key:
        return None, None
    sub_id = key.get('sub_id')
    if not sub_id:
        return key, None
    cached = get_happ_install_link(sub_id)
    return key, (cached['install_code'] if cached else None)


@router.callback_query(F.data == "admin_happ_proxy_hwid_lookup")
async def happ_proxy_hwid_lookup_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.set_state(AdminStates.happ_proxy_hwid_lookup)
    await safe_edit_or_send(
        callback.message,
        "📡 <b>HWID по ключу</b>\n\nОтправь ID ключа (число — видно в карточке ключа клиента "
        "в разделе «Ключи»), чтобы посмотреть список устройств (HWID), установивших его "
        "лимитированную ссылку Happ.",
        reply_markup=integrations_edit_cancel_kb('admin_happ_proxy_menu'),
    )
    await callback.answer()


@router.message(AdminStates.happ_proxy_hwid_lookup, F.text, ~F.text.startswith('/'))
async def happ_proxy_hwid_lookup_run(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    value = get_message_text_for_storage(message, "plain").strip()
    if not value.isdigit():
        await message.answer("❌ Нужен числовой ID ключа. Попробуй ещё раз или нажми «Отмена».")
        return
    key, install_code = await _resolve_install_code_for_key(int(value))
    from bot.keyboards.admin_settings import happ_proxy_menu_kb
    if not key:
        await message.answer(f"❌ Ключ с ID {value} не найден.")
        return
    if not install_code:
        await message.answer(
            "ℹ️ У этого ключа ещё нет лимитированной ссылки Happ — она создаётся "
            "автоматически при первом клике клиента на «Импорт в Happ», а не заранее."
        )
        await state.set_state(AdminStates.integrations_menu)
        await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())
        return

    from bot.services.happ_proxy import list_hwid
    try:
        hwids = await list_hwid(install_code=install_code)
    except Exception as e:
        await message.answer(_happ_proxy_error_text(e))
        await state.set_state(AdminStates.integrations_menu)
        await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())
        return

    if not hwids:
        text = f"📡 Ключ #{value} (install_code <code>{install_code}</code>): устройств пока нет."
        await message.answer(text, parse_mode="HTML")
        await state.set_state(AdminStates.integrations_menu)
        await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())
        return

    lines = [f"📡 Ключ #{value} (install_code <code>{install_code}</code>), устройств: {len(hwids)}:\n"]
    for h in hwids:
        lines.append(f"• <code>{h.get('hwid')}</code> — {h.get('device_name') or '?'} ({h.get('date')})")
    text = "\n".join(lines)

    # Кнопки удаления по индексу (не по самому HWID — строка HWID+install_code
    # вместе легко превышают лимит Telegram в 64 байта на callback_data),
    # список HWID хранится в FSM-состоянии до следующего действия.
    await state.update_data(happ_hwid_install_code=install_code, happ_hwid_list=[h.get('hwid') for h in hwids])
    builder = InlineKeyboardBuilder()
    for i, h in enumerate(hwids):
        short = (h.get('device_name') or h.get('hwid'))[:24]
        builder.row(InlineKeyboardButton(text=f"🗑 {short}", callback_data=f"admin_happ_del_hwid:{i}"))
    builder.row(InlineKeyboardButton(text="⬅ Назад", callback_data='admin_happ_proxy_menu'))
    await message.answer(text, parse_mode="HTML", reply_markup=builder.as_markup())


@router.callback_query(F.data.startswith("admin_happ_del_hwid:"))
async def happ_proxy_delete_hwid_by_index(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    data = await state.get_data()
    install_code = data.get('happ_hwid_install_code')
    hwid_list = data.get('happ_hwid_list') or []
    try:
        index = int(callback.data.split(":", 1)[1])
        hwid = hwid_list[index]
    except (ValueError, IndexError):
        await callback.answer("Список устарел, повторите поиск заново.", show_alert=True)
        return
    if not install_code:
        await callback.answer("Список устарел, повторите поиск заново.", show_alert=True)
        return

    from bot.services.happ_proxy import delete_hwid
    try:
        remaining = await delete_hwid(hwid, install_code=install_code)
    except Exception as e:
        await callback.answer(_happ_proxy_error_text(e), show_alert=True)
        return

    await callback.answer(f"✅ Устройство удалено, осталось: {remaining}")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass


@router.callback_query(F.data == "admin_happ_proxy_push_all")
async def happ_proxy_push_all_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.set_state(AdminStates.happ_proxy_push_all_text)
    await safe_edit_or_send(
        callback.message,
        "📢 <b>Push всем пользователям Happ</b>\n\n"
        "Требует тариф Enterprise на happ-proxy.com. Уходит ВСЕМ пользователям с "
        "приложением на Android и iOS (не только вашим клиентам — всем клиентам "
        "ЭТОГО provider_code). Не чаще одного раза в 5 минут.\n\n"
        "Отправь текст уведомления:",
        reply_markup=integrations_edit_cancel_kb('admin_happ_proxy_menu'),
    )
    await callback.answer()


@router.message(AdminStates.happ_proxy_push_all_text, F.text, ~F.text.startswith('/'))
async def happ_proxy_push_all_run(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    text = get_message_text_for_storage(message, "plain").strip()
    from bot.services.happ_proxy import send_push_notification
    from bot.keyboards.admin_settings import happ_proxy_menu_kb
    try:
        await send_push_notification(text, os_list=["android", "ios"])
    except Exception as e:
        await message.answer(_happ_proxy_error_text(e))
    else:
        await message.answer("✅ Push-уведомление отправлено всем пользователям.")
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())


@router.callback_query(F.data == "admin_happ_proxy_push_key")
async def happ_proxy_push_key_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.set_state(AdminStates.happ_proxy_push_key_id)
    await safe_edit_or_send(
        callback.message,
        "📨 <b>Push по ключу</b>\n\nТребует тариф Enterprise на happ-proxy.com.\n\n"
        "Отправь ID ключа:",
        reply_markup=integrations_edit_cancel_kb('admin_happ_proxy_menu'),
    )
    await callback.answer()


@router.message(AdminStates.happ_proxy_push_key_id, F.text, ~F.text.startswith('/'))
async def happ_proxy_push_key_id_entered(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    value = get_message_text_for_storage(message, "plain").strip()
    if not value.isdigit():
        await message.answer("❌ Нужен числовой ID ключа. Попробуй ещё раз или нажми «Отмена».")
        return
    await state.update_data(happ_push_key_id=int(value))
    await state.set_state(AdminStates.happ_proxy_push_key_text)
    await message.answer("Теперь отправь текст уведомления для этого ключа:")


@router.message(AdminStates.happ_proxy_push_key_text, F.text, ~F.text.startswith('/'))
async def happ_proxy_push_key_text_entered(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    key_id = data.get('happ_push_key_id')
    text = get_message_text_for_storage(message, "plain").strip()
    from bot.keyboards.admin_settings import happ_proxy_menu_kb

    key, install_code = await _resolve_install_code_for_key(key_id)
    if not key or not install_code:
        await message.answer("❌ У этого ключа ещё нет лимитированной ссылки Happ (нет данных об устройствах для адресной отправки).")
        await state.set_state(AdminStates.integrations_menu)
        await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())
        return

    from bot.services.happ_proxy import list_hwid, send_push_notification
    try:
        hwids = [h['hwid'] for h in await list_hwid(install_code=install_code)][:5]
        if not hwids:
            await message.answer("ℹ️ У этого ключа пока нет устройств с установленным Happ (список HWID пуст).")
        else:
            await send_push_notification(text, hwid_list=hwids)
            await message.answer(f"✅ Push отправлен на {len(hwids)} устройство(а) этого ключа.")
    except Exception as e:
        await message.answer(_happ_proxy_error_text(e))
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())


@router.callback_query(F.data == "admin_happ_proxy_refresh_all")
async def happ_proxy_refresh_all(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await callback.answer("Отправляю команду...", show_alert=False)
    from bot.services.happ_proxy import update_subscription_now
    try:
        await update_subscription_now(os_list=["android", "ios"])
    except Exception as e:
        await callback.message.answer(_happ_proxy_error_text(e))
    else:
        await callback.message.answer("✅ Команда «обновить подписку» отправлена всем устройствам (Pro/Enterprise happ-proxy.com).")


@router.callback_query(F.data == "admin_happ_proxy_refresh_key")
async def happ_proxy_refresh_key_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.set_state(AdminStates.happ_proxy_refresh_key_id)
    await safe_edit_or_send(
        callback.message,
        "🔄 <b>Обновить подписку у ключа</b>\n\nТребует тариф Pro/Enterprise на happ-proxy.com.\n\n"
        "Отправь ID ключа:",
        reply_markup=integrations_edit_cancel_kb('admin_happ_proxy_menu'),
    )
    await callback.answer()


@router.message(AdminStates.happ_proxy_refresh_key_id, F.text, ~F.text.startswith('/'))
async def happ_proxy_refresh_key_run(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    value = get_message_text_for_storage(message, "plain").strip()
    from bot.keyboards.admin_settings import happ_proxy_menu_kb
    if not value.isdigit():
        await message.answer("❌ Нужен числовой ID ключа. Попробуй ещё раз или нажми «Отмена».")
        return

    key, install_code = await _resolve_install_code_for_key(int(value))
    if not key or not install_code:
        await message.answer("❌ У этого ключа ещё нет лимитированной ссылки Happ (нет данных об устройствах).")
        await state.set_state(AdminStates.integrations_menu)
        await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())
        return

    from bot.services.happ_proxy import list_hwid, update_subscription_now
    try:
        hwids = [h['hwid'] for h in await list_hwid(install_code=install_code)][:5]
        if not hwids:
            await message.answer("ℹ️ У этого ключа пока нет устройств с установленным Happ.")
        else:
            await update_subscription_now(hwid_list=hwids)
            await message.answer(f"✅ Команда «обновить подписку» отправлена на {len(hwids)} устройство(а) этого ключа.")
    except Exception as e:
        await message.answer(_happ_proxy_error_text(e))
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())


@router.callback_query(F.data == "admin_happ_proxy_list_installs")
async def happ_proxy_list_installs_run(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await callback.answer("Загружаю список...")
    from bot.services.happ_proxy import list_installs
    from database.requests import get_vpn_key_by_sub_id
    try:
        installs = await list_installs()
    except Exception as e:
        await callback.message.answer(_happ_proxy_error_text(e))
        return

    if not installs:
        await callback.message.answer("📋 Лимитированных ссылок пока нет — они создаются автоматически при первом импорте клиента в Happ.")
        return

    from database.requests import list_happ_install_links
    by_code = {row['install_code']: row for row in list_happ_install_links()}

    lines = [f"📋 Лимитированные ссылки ({len(installs)}):\n"]
    for item in installs[:50]:
        code = item.get('install_code')
        cached = by_code.get(code)
        key_label = "?"
        if cached:
            key = get_vpn_key_by_sub_id(cached['sub_id'])
            if key:
                key_label = f"ключ #{key['id']}"
        status = "🟢" if item.get('status') == 10 else "⚪"
        lines.append(
            f"{status} <code>{code}</code> — {key_label}, устройств {item.get('install_count')}/{item.get('install_limit')}"
        )
    if len(installs) > 50:
        lines.append(f"\n… показаны первые 50 из {len(installs)}.")
    await callback.message.answer("\n".join(lines), parse_mode="HTML")


@router.callback_query(F.data == "admin_happ_proxy_edit_limit")
async def happ_proxy_edit_limit_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.set_state(AdminStates.happ_proxy_edit_limit_key_id)
    await safe_edit_or_send(
        callback.message,
        "🔢 <b>Изменить лимит ссылки ключа</b>\n\nОтправь ID ключа:",
        reply_markup=integrations_edit_cancel_kb('admin_happ_proxy_menu'),
    )
    await callback.answer()


@router.message(AdminStates.happ_proxy_edit_limit_key_id, F.text, ~F.text.startswith('/'))
async def happ_proxy_edit_limit_key_id_entered(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    value = get_message_text_for_storage(message, "plain").strip()
    from bot.keyboards.admin_settings import happ_proxy_menu_kb
    if not value.isdigit():
        await message.answer("❌ Нужен числовой ID ключа. Попробуй ещё раз или нажми «Отмена».")
        return

    from database.requests import get_happ_install_link
    key, _ = await _resolve_install_code_for_key(int(value))
    if not key or not key.get('sub_id'):
        await message.answer("❌ Ключ не найден или у него нет подписки.")
        await state.set_state(AdminStates.integrations_menu)
        await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())
        return
    cached = get_happ_install_link(key['sub_id'])
    if not cached or not cached.get('install_id'):
        await message.answer("ℹ️ У этого ключа ещё нет лимитированной ссылки Happ (создаётся автоматически при первом импорте клиента).")
        await state.set_state(AdminStates.integrations_menu)
        await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())
        return

    await state.update_data(happ_edit_limit_install_id=cached['install_id'], happ_edit_limit_sub_id=key['sub_id'])
    await state.set_state(AdminStates.happ_proxy_edit_limit_value)
    await message.answer(f"Текущий лимит: {cached.get('install_limit')}.\n\nОтправь новое значение (1-100):")


@router.message(AdminStates.happ_proxy_edit_limit_value, F.text, ~F.text.startswith('/'))
async def happ_proxy_edit_limit_value_entered(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    value = get_message_text_for_storage(message, "plain").strip()
    from bot.keyboards.admin_settings import happ_proxy_menu_kb
    if not value.isdigit() or not (1 <= int(value) <= 100):
        await message.answer("❌ Нужно целое число от 1 до 100. Попробуй ещё раз или нажми «Отмена».")
        return

    data = await state.get_data()
    install_id = data.get('happ_edit_limit_install_id')
    sub_id = data.get('happ_edit_limit_sub_id')
    from bot.services.happ_proxy import update_install
    try:
        await update_install(install_id, install_limit=int(value))
    except Exception as e:
        await message.answer(_happ_proxy_error_text(e))
    else:
        from database.requests import get_happ_install_link, save_happ_install_link
        cached = get_happ_install_link(sub_id)
        if cached:
            save_happ_install_link(sub_id, cached['install_code'], install_id, int(value))
        await message.answer(f"✅ Лимит устройств обновлён: {value}.")
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())


@router.callback_query(F.data == "admin_happ_proxy_toggle_link")
async def happ_proxy_toggle_link_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.set_state(AdminStates.happ_proxy_toggle_key_id)
    await safe_edit_or_send(
        callback.message,
        "⏯ <b>Вкл/выкл лимитированную ссылку ключа</b>\n\nОтключённая ссылка перестаёт пускать новые "
        "устройства (уже установленные продолжают работать). Отправь ID ключа:",
        reply_markup=integrations_edit_cancel_kb('admin_happ_proxy_menu'),
    )
    await callback.answer()


@router.message(AdminStates.happ_proxy_toggle_key_id, F.text, ~F.text.startswith('/'))
async def happ_proxy_toggle_link_run(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    value = get_message_text_for_storage(message, "plain").strip()
    from bot.keyboards.admin_settings import happ_proxy_menu_kb
    if not value.isdigit():
        await message.answer("❌ Нужен числовой ID ключа. Попробуй ещё раз или нажми «Отмена».")
        return

    from database.requests import get_happ_install_link
    key, _ = await _resolve_install_code_for_key(int(value))
    if not key or not key.get('sub_id'):
        await message.answer("❌ Ключ не найден или у него нет подписки.")
        await state.set_state(AdminStates.integrations_menu)
        await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())
        return
    cached = get_happ_install_link(key['sub_id'])
    if not cached or not cached.get('install_id'):
        await message.answer("ℹ️ У этого ключа ещё нет лимитированной ссылки Happ.")
        await state.set_state(AdminStates.integrations_menu)
        await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())
        return

    from bot.services.happ_proxy import list_installs, update_install
    try:
        current = await list_installs(install_id=cached['install_id'])
        current_status = current[0]['status'] if current else 10
        new_status = 5 if current_status == 10 else 10
        await update_install(cached['install_id'], status=new_status)
    except Exception as e:
        await message.answer(_happ_proxy_error_text(e))
    else:
        await message.answer(f"✅ Ссылка теперь {'🟢 включена' if new_status == 10 else '⚪ отключена'}.")
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())


@router.callback_query(F.data == "admin_happ_proxy_change_domain_all")
async def happ_proxy_change_domain_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.set_state(AdminStates.happ_proxy_change_domain_value)
    await safe_edit_or_send(
        callback.message,
        "🌐 <b>Сменить домен подписки у всех</b>\n\nRemote-команда (требует тариф Pro/Enterprise) — все "
        "устройства с Happ получат команду сменить домен подписки на новый, БЕЗ переустановки. "
        "Используй, если домен сайта сменился и старый вот-вот перестанет работать.\n\n"
        "Отправь новый домен (например: <code>newdomain.com</code>):",
        reply_markup=integrations_edit_cancel_kb('admin_happ_proxy_menu'),
    )
    await callback.answer()


@router.message(AdminStates.happ_proxy_change_domain_value, F.text, ~F.text.startswith('/'))
async def happ_proxy_change_domain_run(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    value = get_message_text_for_storage(message, "plain").strip()
    from bot.keyboards.admin_settings import happ_proxy_menu_kb
    from bot.services.happ_proxy import send_remote_command
    try:
        await send_remote_command("sub-change", os_list=["android", "ios"], change_type="domain", change_value=value)
    except Exception as e:
        await message.answer(_happ_proxy_error_text(e))
    else:
        await message.answer(f"✅ Команда смены домена на «{value}» отправлена всем устройствам.")
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(_happ_proxy_menu_text(), parse_mode="HTML", reply_markup=happ_proxy_menu_kb())


# ============================================================
# Маршрутизация Happ (заголовок 'routing' в подписке)
# ============================================================

_HAPP_ROUTING_EXAMPLE_PROFILE = """{
  "Name": "China",
  "GlobalProxy": "true",
  "RemoteDNSType": "DoH",
  "RemoteDNSDomain": "https://cloudflare-dns.com/dns-query",
  "RemoteDNSIP": "1.1.1.1",
  "DomesticDNSType": "DoU",
  "DomesticDNSIP": "8.8.8.8",
  "DirectSites": ["geosite:cn", "geosite:geolocation-cn"],
  "DirectIp": ["geoip:cn"],
  "ProxySites": ["geosite:geolocation-!cn"],
  "BlockSites": ["geosite:category-ads-all"],
  "DomainStrategy": "IPIfNonMatch"
}"""


def _happ_routing_menu_text() -> str:
    """Полный текст страницы «Маршрутизация (routing)» — одинаковый при открытии
    и после любого действия на ней."""
    from database.requests import get_happ_routing_profile_json, get_effective_brand_name
    has_custom = bool(get_happ_routing_profile_json())
    default_note = (
        "Свой JSON-профиль не задан — используется дефолтный профиль ECLIPSE "
        "(лёгкие geo-базы, не превышающие лимит памяти туннеля на слабых "
        f"устройствах), название — «{get_effective_brand_name()}» (бренд бота). "
        "Название можно сменить отдельно ниже, не редактируя весь JSON."
        if not has_custom else
        "Задан свой JSON-профиль — используется он целиком, дефолтный профиль "
        "ECLIPSE игнорируется."
    )
    import json as _json
    from database.requests import get_setting
    from bot.utils.datetime_format import format_datetime_for_display
    from database.requests import get_happ_routing_variant
    _v = get_happ_routing_variant()
    try:
        _pub = _json.loads(get_setting('routing_published' if _v == 'smart' else f'routing_published_{_v}', '') or '{}').get('ts')
    except Exception:
        _pub = None
    try:
        _d = (_json.loads(get_setting('routing_devices', '') or '{}').get(_v) or {})
        _got = len(_d.get('ids', [])) if _d.get('ts') == _pub else 0
    except Exception:
        _got = 0
    def _when(ts):
        try:
            from datetime import datetime, timezone
            return format_datetime_for_display(datetime.fromtimestamp(int(ts), timezone.utc))
        except Exception:
            return 'ещё не было'
    status = (
        "📊 <b>Состояние</b>\n"
        f"• Новая версия опубликована: {_when(_pub)}\n"
        f"• Клиент получил профиль последний раз: {_when(get_setting('routing_last_served', ''))}\n"
        f"• Устройств получили эту версию: {_got}\n\n"
        "📡 <b>Серверы напрямую</b> — в профиль добавляются адреса и домены активных серверов "
        "как «напрямую», чтобы пинг в приложении был честным при включённом VPN. "
        "Минус: все клиенты получат в профиле адреса серверов. Включайте и проверьте на телефоне.\n\n"
    )
    try:
        from bot.services.license import is_feature_available
        _lock = "" if is_feature_available('routing') else (
            "🔒 <b>Недоступно на вашей лицензии.</b> Маршрутизация — платная функция: "
            "пока она не включена в лицензию, клиентам ничего не отправляется.\n\n")
    except Exception:
        _lock = ""
    return (
        "🗺 <b>Маршрутизация (routing)</b>\n\n" + _lock + status +
        "Необязательный заголовок подписки — задаёт профиль маршрутизации "
        "(какие сайты/IP идут напрямую, через прокси или блокируются). Работает "
        "одинаково для <b>Happ и INCY</b> (общий движок, одна и та же настройка "
        "ниже применяется к обоим — под капотом бот сам подставляет нужную схему "
        "ссылки, happ:// или incy://, в зависимости от того, кто открыл подписку). "
        "Не требует Provider ID. Karing и фирменное приложение ECLIPSE VPN этот "
        "заголовок не поддерживают (у них другой, несовместимый способ "
        "маршрутизации) — для них ничего не отправляется. По умолчанию "
        "выключено — ничего не отправляется, поведение клиентов не меняется.\n\n"
        f"{default_note}\n\n"
        "<b>Вариант профиля</b> (если свой JSON не задан):\n"
        "• 🧠 Умный — российские сайты напрямую, зарубежные и AI через VPN.\n"
        "• 🏦 БС (whitelist) — напрямую только банки, госсервисы, операторы и маркетплейсы "
        "из белого списка, всё остальное через VPN. Строже; подходит, если приложения "
        "банков и Госуслуг капризничают.\n"
        "• 🇷🇺 Идеальный для РФ — максимум для России: российские сервисы, CDN и игры "
        "напрямую, заблокированное и AI через VPN, реклама и трекеры блокируются. "
        "Рекомендуется как вариант по умолчанию.\n"
        "После смены клиенты получат новый профиль при следующем обновлении подписки.\n\n"
        "<b>Выбор клиентом</b> — на карточке ключа появляется кнопка «🗺 Маршрутизация»: "
        "клиент сам выбирает «Умный», «БС» или «Как у всех» (= вариант выше). "
        "Работает, пока свой JSON-профиль не задан и режим add/onadd.\n\n"
        "«Добавить» (add) — профиль появится в списке у клиента, но не станет "
        "активным автоматически, если уже есть другой активный. «Добавить и "
        "активировать» (onadd) — станет активным сразу, даже поверх другого "
        "активного профиля. «Отключить у клиента» (off) — выключает маршрутизацию "
        "целиком; <b>поддерживается только у Happ</b> (у INCY по офиц. документации "
        "такого режима нет — если он выбран, INCY просто не получит заголовок)."
    )


@router.callback_query(F.data == "admin_happ_routing_menu")
async def show_happ_routing_menu(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.clear()
    from bot.keyboards.admin_settings import happ_routing_menu_kb
    await safe_edit_or_send(callback.message, _happ_routing_menu_text(), reply_markup=happ_routing_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "admin_toggle_routing_user_choice")
async def toggle_routing_user_choice(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import get_routing_user_choice_enabled, set_routing_user_choice_enabled
    set_routing_user_choice_enabled(not get_routing_user_choice_enabled())
    from bot.keyboards.admin_settings import happ_routing_menu_kb
    await safe_edit_or_send(callback.message, _happ_routing_menu_text(), reply_markup=happ_routing_menu_kb())
    await callback.answer("✅ Готово")


@router.callback_query(F.data == "admin_toggle_routing_direct_servers")
async def toggle_routing_direct_servers(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import get_routing_direct_servers, set_routing_direct_servers, request_routing_publish
    set_routing_direct_servers(not get_routing_direct_servers())
    request_routing_publish()
    from bot.keyboards.admin_settings import happ_routing_menu_kb
    await safe_edit_or_send(callback.message, _happ_routing_menu_text(), reply_markup=happ_routing_menu_kb())
    await callback.answer("✅ Готово")


@router.callback_query(F.data.startswith("admin_set_happ_routing_variant:"))
async def set_happ_routing_variant_run(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    variant = callback.data.split(":", 1)[1]
    from database.requests import set_happ_routing_variant
    try:
        set_happ_routing_variant(variant)
    except ValueError:
        await callback.answer("Неизвестный вариант", show_alert=True)
        return
    from bot.keyboards.admin_settings import happ_routing_menu_kb
    await safe_edit_or_send(callback.message, _happ_routing_menu_text(), reply_markup=happ_routing_menu_kb())
    await callback.answer("✅ Вариант обновлён")


@router.callback_query(F.data.startswith("admin_set_happ_routing_mode:"))
async def set_happ_routing_mode_run(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    mode = callback.data.split(":", 1)[1]
    from database.requests import set_happ_routing_mode
    set_happ_routing_mode(mode)
    from bot.keyboards.admin_settings import happ_routing_menu_kb
    await safe_edit_or_send(callback.message, _happ_routing_menu_text(), reply_markup=happ_routing_menu_kb())
    await callback.answer("✅ Режим обновлён")


@router.callback_query(F.data == "admin_edit_happ_routing_name")
async def edit_happ_routing_name_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from database.requests import get_effective_brand_name, get_happ_routing_profile_name
    await state.set_state(AdminStates.edit_happ_routing_name)
    current = get_happ_routing_profile_name()
    current_note = f"«{current}» (задано вручную)" if current else f"«{get_effective_brand_name()}» (бренд бота, своё имя не задано)"
    await safe_edit_or_send(
        callback.message,
        "📝 <b>Название профиля маршрутизации</b>\n\n"
        "Это поле <code>Name</code> дефолтного профиля ECLIPSE (действует, только "
        "пока НЕ задан свой JSON-профиль целиком — там имя внутри самого JSON).\n\n"
        f"Сейчас: {current_note}.\n\n"
        "Пришли новое название, или «-» чтобы вернуть по умолчанию (бренд бота).",
        reply_markup=integrations_edit_cancel_kb('admin_happ_routing_menu'),
    )
    await callback.answer()


@router.message(AdminStates.edit_happ_routing_name, F.text, ~F.text.startswith('/'))
async def edit_happ_routing_name_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    from bot.keyboards.admin_settings import happ_routing_menu_kb
    from database.requests import set_happ_routing_profile_name, get_effective_brand_name
    raw = get_message_text_for_storage(message, "plain").strip()
    if raw == "-":
        set_happ_routing_profile_name("")
        await message.answer(f"✅ Название сброшено — будет использоваться бренд бота: «{get_effective_brand_name()}».")
    else:
        set_happ_routing_profile_name(raw)
        await message.answer(f"✅ Название профиля маршрутизации: «{raw}»")
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(_happ_routing_menu_text(), parse_mode="HTML", reply_markup=happ_routing_menu_kb())


@router.callback_query(F.data == "admin_edit_happ_routing_profile")
async def edit_happ_routing_profile_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.set_state(AdminStates.edit_happ_routing_profile)
    await safe_edit_or_send(
        callback.message,
        "📝 <b>JSON-профиль маршрутизации</b>\n\n"
        "Пришли JSON-профиль целиком (структура — см. документацию Happ, поле "
        "<code>Name</code> обязательно). Пример:\n\n"
        f"<pre>{_HAPP_ROUTING_EXAMPLE_PROFILE}</pre>",
        reply_markup=integrations_edit_cancel_kb('admin_happ_routing_menu'),
    )
    await callback.answer()


@router.message(AdminStates.edit_happ_routing_profile, F.text, ~F.text.startswith('/'))
async def edit_happ_routing_profile_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    import json
    raw = get_message_text_for_storage(message, "plain").strip()
    from bot.keyboards.admin_settings import happ_routing_menu_kb
    try:
        parsed = json.loads(raw)
    except Exception as e:
        await message.answer(f"❌ Это не валидный JSON: {e}\n\nПопробуй ещё раз или нажми «Отмена».")
        return
    if not isinstance(parsed, dict) or not parsed.get('Name'):
        await message.answer("❌ Профиль должен быть JSON-объектом с обязательным полем \"Name\". Попробуй ещё раз или нажми «Отмена».")
        return

    from database.requests import set_happ_routing_profile_json
    set_happ_routing_profile_json(json.dumps(parsed, ensure_ascii=False))
    await state.set_state(AdminStates.integrations_menu)
    await message.answer(f"✅ Профиль «{parsed['Name']}» сохранён.")
    await message.answer(_happ_routing_menu_text(), parse_mode="HTML", reply_markup=happ_routing_menu_kb())


# ---------------------------------------------------------------- v1.277: устройства Happ
def _happ_devices_text() -> str:
    from bot.services import happ_devices as hd
    st = hd.stats()
    return (
        "📊 <b>Устройства Happ</b>\n\n"
        f"За 30 дней: <b>{st['total']}</b> из {st['limit']} ({st['percent']}%)\n"
        f"Активных за 7 дней: {st['active7']}\n\n"
        "Это оценка бота по запросам подписки. Точное число показывает кабинет happ-proxy.com.\n"
        "При превышении лимита тарифа Happ отключает премиум-функции "
        "(скрытие настроек и др.) у всех клиентов.\n\n"
        "Выберите лимит вашего тарифа Happ:"
    )


@router.callback_query(F.data == "admin_happ_devices")
async def happ_devices_screen(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.keyboards.admin_settings import happ_devices_kb
    await safe_edit_or_send(callback.message, _happ_devices_text(), reply_markup=happ_devices_kb())
    await callback.answer()


@router.callback_query(F.data.startswith("admin_happ_dev_limit:"))
async def happ_devices_set_limit(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        value = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer()
        return
    from bot.services import happ_devices as hd
    from bot.keyboards.admin_settings import happ_devices_kb
    hd.set_limit(value)
    await safe_edit_or_send(callback.message, _happ_devices_text(), reply_markup=happ_devices_kb())
    await callback.answer("✅ Лимит сохранён")


@router.callback_query(F.data == "admin_happ_dev_alerts")
async def happ_devices_toggle_alerts(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.services import happ_devices as hd
    from bot.keyboards.admin_settings import happ_devices_kb
    hd.set_alerts_enabled(not hd.alerts_enabled())
    await safe_edit_or_send(callback.message, _happ_devices_text(), reply_markup=happ_devices_kb())
    await callback.answer("Готово")


# ---------------------------------------------------------------- v1.278: INCY из панели 3x-ui
def _incy_panel_info_text() -> str:
    from database.requests import is_client_toggle_enabled, get_incy_update_interval_hours
    def mark(toggle: str) -> str:
        return "бот ✅" if is_client_toggle_enabled("incy", toggle) else "бот ❌ (берётся из панели)"
    interval = get_incy_update_interval_hours()
    return (
        "🧭 <b>INCY: что где настраивать</b>\n\n"
        "Панель 3x-ui сама отдаёт заголовки INCY, если во вкладке «Incy» включено "
        "«Автоопределение заголовков Incy». Бот пропускает их клиенту и добавляет поверх "
        "только свои.\n\n"
        "<b>Задаётся в панели (вкладка «Приложение»)</b>\n"
        "• Описание профиля\n"
        "• Email поддержки (кнопка «Email»)\n"
        "• Ссылка объявления\n"
        "• Ссылка Premium (кнопка в карточке; пусто — кнопки нет)\n\n"
        "<b>Задаётся в боте (перебивает панель)</b>\n"
        f"• Сортировка по пингу: {mark('sort_ping')}\n"
        f"• Скрыть ссылку подписки: {mark('hide_url')}\n"
        f"• Скрыть кнопку «Проверка»: {mark('hide_check')}\n"
        f"• Фрагментация: {mark('fragmentation')}\n"
        f"• Интервал обновления: {str(interval) + ' ч.' if interval else 'не задан (по умолчанию 6 ч.)'}\n"
        "• Маршрутизация: раздел «Маршрутизация (routing)»\n\n"
        "<b>Только с Premium INCY</b>\n"
        "• Баннер («Баннеры» в панели): без Premium приложение его игнорирует\n"
        "• Тема, принудительные настройки, push, доступ админа по HWID — через кабинет "
        "web.incy-panel.com, не через панель 3x-ui\n\n"
        "<b>Как применить изменения в панели</b>\n"
        "Сохранить и перезапустить панель. Клиенты увидят их при следующем обновлении подписки."
    )


@router.callback_query(F.data == "admin_incy_panel_info")
async def incy_panel_info_screen(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.keyboards.admin_misc import back_button, home_button
    markup = InlineKeyboardMarkup(inline_keyboard=[[back_button('admin_integrations_incy'), home_button()]])
    await safe_edit_or_send(callback.message, _incy_panel_info_text(), reply_markup=markup)
    await callback.answer()
