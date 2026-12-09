import asyncio
import logging
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, WebAppInfo, BufferedInputFile
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramForbiddenError
from config import ADMIN_IDS
from database.requests import get_or_create_user, is_user_banned, get_setting, is_referral_enabled, get_user_by_referral_code, set_user_referrer
from bot.states.user_states import StartStates, SiteLinkStates
from aiogram.utils.keyboard import InlineKeyboardBuilder
from bot.handlers.user.payments.base import PAYMENT_DEEPLINK_PREFIX
from bot.utils.page_flow import (
    build_page_flow_context,
    parse_registry_names,
    run_page_guards,
    run_page_hooks,
)
from bot.utils.text import escape_html, safe_edit_or_send
from bot.utils.user_pages import render_access_blocked_page
from bot.handlers.user.support import _start_support_dialog

logger = logging.getLogger(__name__)


def _mask_email(email: str) -> str:
    email = (email or "").strip()
    if "@" not in email:
        return email
    local, domain = email.split("@", 1)
    if len(local) <= 2:
        return local[:1] + "***@" + domain
    return local[:2] + "***@" + domain


def _mask_phone(phone: str) -> str:
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    if len(digits) <= 4:
        return "***"
    return "***" + digits[-4:]


def _site_account_label(account: dict) -> str:
    """Безопасное описание сайт-аккаунта для экрана подтверждения привязки."""
    provider = str(account.get("provider") or "").strip()
    labels = {
        "google": "Google", "yandex": "Яндекс", "vk": "VK",
        "phone": "телефон", "email": "email", "telegram": "Telegram",
        "guest_code": "гостевой аккаунт",
    }
    parts = []
    if provider:
        parts.append(labels.get(provider.lower(), provider))
    email = str(account.get("email") or "").strip()
    if email:
        parts.append(_mask_email(email))
    try:
        from database.requests import site_account_phone
        phone = site_account_phone(account)
    except Exception:  # noqa: BLE001
        phone = account.get("phone")
    if phone:
        parts.append(_mask_phone(str(phone)))
    if not parts:
        parts.append(f"аккаунт #{account.get('id')}")
    return " · ".join(parts)

router = Router()


def _clients_text() -> str:
    """«100 клиентов» для плейсхолдера %клиентов% в тексте главной (реальное число пользователей)."""
    try:
        from database.requests import get_all_users_count
        from bot.utils.ru_format import NBSP, plural_ru
        n = int(get_all_users_count() or 0)
        return f"{n}{NBSP}{plural_ru(n, 'клиент', 'клиента', 'клиентов')}"
    except Exception as e:  # noqa: BLE001
        logger.warning("Плейсхолдер %%клиентов%%: %s", e)
        return ''



def _build_tariff_text() -> str:
    """Generates a block of tariffs for the tariff list placeholder.

    v1.348: в «Классическом» виде главной — прежний вид списка (как до изменений),
    в виде «Приложение» — новый аккуратный блок.

    Returns:
        HTML text with a list of tariffs and prices, or an empty line if there are no tariffs
    """
    from bot.utils.page_dynamic_data import build_tariff_text, build_tariff_text_legacy
    try:
        from bot.services.main_screen import current_view, VIEW_APP
        if current_view() == VIEW_APP:
            return build_tariff_text()
    except Exception:
        pass
    return build_tariff_text_legacy()


SHOW_ID_PAGE_KEY = 'show_id'


async def _render_show_id_page(target, force_new: bool = False):
    """Renders the Telegram ID display page via pages."""
    from bot.utils.page_renderer import render_page

    await render_page(target, page_key=SHOW_ID_PAGE_KEY, force_new=force_new)


async def _show_start_payment_status(
    message: Message,
    *,
    title_html: str,
    body_html: str | None = None,
    body_text: str | None = None,
    reply_markup=None,
) -> None:
    """Shows page-backed payment processing status /start."""
    from bot.handlers.user.payments.status_page import show_payment_status_message

    await show_payment_status_message(
        message,
        title_html=title_html,
        body_html=body_html,
        body_text=body_text,
        payment_provider_title='Crypto',
        reply_markup=reply_markup,
        force_new=True,
    )


async def _show_main_page_guard_denied(target, message: str, *, show_alert: bool) -> None:
    if isinstance(target, CallbackQuery):
        await target.answer(message, show_alert=show_alert)
        return

    await safe_edit_or_send(target, message, force_new=True)


def _merge_main_append_buttons(
    hook_append_buttons: list[list[InlineKeyboardButton]] | None,
    admin_append_buttons: list[list[InlineKeyboardButton]] | None,
) -> list[list[InlineKeyboardButton]] | None:
    append_buttons = []
    if hook_append_buttons:
        append_buttons.extend(hook_append_buttons)
    if admin_append_buttons:
        append_buttons.extend(admin_append_buttons)
    return append_buttons or None


def _admin_bonus_badge() -> str:
    """«🔔 N» на кнопке админ-панели, если есть заявки на бонусные дни."""
    try:
        from bot.handlers.user.bonus_tasks import pending_badge
        return pending_badge()
    except Exception:
        return ""


async def _render_main_page(target, force_new: bool = False) -> bool:
    """Renders the main page via render_page.
    
    Args:
        target: Message or CallbackQuery
        force_new: Force a new message to be sent
    """
    from bot.utils.page_renderer import render_page
    from database.requests import (
        get_page, is_trial_enabled, get_trial_tariff_id,
        get_trial_mode, get_groups_with_trial, get_user_internal_id, get_eligible_trial_group_ids,
    )

    # Determining telegram_id
    if isinstance(target, CallbackQuery):
        user_id = target.from_user.id
    else:
        user_id = target.from_user.id if hasattr(target, 'from_user') and target.from_user else 0

    from bot.utils.admin import is_admin as _is_admin_check
    is_admin = _is_admin_check(user_id)

    # Generating tariff text
    tariff_text = _build_tariff_text()

    # Dynamic visibility of buttons
    from bot.services import trial_guard as _trial_guard
    if not is_trial_enabled():
        show_trial = False
    elif get_trial_mode() == 'per_group':
        # В режиме "по группам" кнопка видна, если есть хотя бы одна группа
        # с настроенным пробником, который этот пользователь ещё не брал.
        groups_with_trial = get_groups_with_trial()
        if not groups_with_trial:
            show_trial = False
        else:
            internal_id = get_user_internal_id(user_id)
            if not internal_id:
                show_trial = False
            else:
                eligible = get_eligible_trial_group_ids(internal_id, [g['id'] for g in groups_with_trial])
                show_trial = any(
                    _trial_guard.status_bot(user_id, f"group:{gid}")['allowed']
                    for gid in eligible
                )
    else:
        show_trial = (
            get_trial_tariff_id() is not None
            and _trial_guard.status_bot(user_id, 'account')['allowed']
        )
    show_referral = is_referral_enabled()

    from database.requests import is_start_balance_button_enabled, is_ai_support_enabled
    show_balance_button = is_start_balance_button_enabled()

    from bot.services.license import is_feature_available
    show_ai_support = is_feature_available("ai_assistant") and is_ai_support_enabled()

    # btn_start_import_happ/incy НЕ перечислены здесь намеренно: раньше был
    # отдельный общий переключатель «Кнопки импорта на главной», убранный
    # как избыточный — теперь их показ решает ТОЛЬКО сам резолвер кнопки
    # (bot/utils/action_registry.py, _import_scheme_allowed): лицензионная
    # фича app_import И персональный переключатель для конкретного
    # приложения (📲 Кнопки импорта в кабинете в меню админа).
    try:
        from bot.handlers.user.roulette import can_spin as _roulette_can_spin
        show_roulette = _roulette_can_spin(user_id)
    except Exception:
        show_roulette = False
    try:
        from bot.handlers.user.bonus_tasks import is_visible as _bonus_visible
        show_bonus = _bonus_visible(user_id)
    except Exception:
        show_bonus = False

    try:
        from bot.services import client_cabinet as _cab
        show_cabinet = False  # кнопка «Кабинет» на главной не нужна: данные видны в самом меню
    except Exception:
        show_cabinet = False

    visibility = {
        'btn_cabinet': show_cabinet,
        'btn_trial': show_trial,
        'btn_roulette': show_roulette,
        'btn_bonus_tasks': show_bonus,
        'btn_referral': show_referral,
        'btn_balance_topup': show_balance_button,
        'btn_ai_support': show_ai_support,
    }

    # Substitution text
    text_replacements = {
        '%tariffs%': tariff_text,
        '%no_tariffs%': '',
        '%тарифы%': tariff_text,
        '%без_тарифов%': '',
        '%клиентов%': _clients_text(),
    }

    # v1.340: главная «как приложение» — включается, если на странице есть «⚡ Подключиться»
    app_screen_audience = None
    main_rich_html = None
    main_card_media = None

    def _first_raw(t):
        u = getattr(t, 'from_user', None)
        return ((getattr(u, 'first_name', '') or '').strip()[:32]) if u is not None else ''

    try:
        from bot.services import main_screen as _ms
        _main_page_row = get_page('main')
        if _ms.page_uses_app_screen(_main_page_row):
            _state = _ms.get_user_state(user_id)
            app_screen_audience = _state['audience']
            _is_new = app_screen_audience == _ms.AUDIENCE_NEW
            visibility['btn_trial'] = bool(show_trial) and _is_new
            visibility['btn_my_keys'] = not _is_new
            visibility['btn_balance_topup'] = bool(show_balance_button) and not _is_new
            # В виде «Приложение» вся поддержка идёт через AI-помощника (он сам зовёт админа)
            if show_ai_support:
                visibility['btn_support'] = False
            _first = ''
            _user = getattr(target, 'from_user', None)
            if _user is not None:
                _first = escape_html((getattr(_user, 'first_name', '') or '').strip()[:32])
            try:
                from bot.services import client_cabinet as _cab2
                if _cab2.enabled():
                    import re as _re
                    _raw = (_main_page_row.get('text_custom') or _main_page_row.get('text_default') or '')
                    _extra = [
                        _re.sub(r"<[^>]+>", "", _l).strip()
                        for _l in _ms.apply_audience_sections(_raw, app_screen_audience).split("\n")
                        if _l.strip() and "%" not in _l
                    ]
                    main_rich_html = _ms.build_subscription_html(_state, _first_raw(target), extra=_extra[:3])
                    if main_rich_html:
                        try:
                            from bot.services.premium_card import build_premium_card
                            _png = await asyncio.to_thread(
                                build_premium_card, _state, _first_raw(target)
                            )
                            if _png:
                                main_card_media = BufferedInputFile(_png, filename='eclipse-premium.png')
                                main_rich_html = None
                        except Exception as _card_err:  # noqa: BLE001
                            logger.warning(f"Главная: премиум-карточка не собрана: {_card_err}")
                    logger.info("Главная: новый вид %s", "включён" if (main_rich_html or main_card_media) else "не применён (новичок)")
            except Exception as e:  # noqa: BLE001
                logger.debug(f"Главная: таблица подписки не собрана: {e}")
            text_replacements.update({
                '%подписка%': _ms.build_subscription_card(_state),
                '%имя%': _first or 'Привет',
                '%от_цены%': _ms.min_month_price_text(),
                '%предложение%': _ms.build_offer_text(bool(show_trial)),
            })
    except Exception as e:
        logger.warning(f"Главная (новый вид): данные не собраны: {e}")

    # Admin Panel button for administrators
    admin_append_buttons = None
    if is_admin:
        admin_append_buttons = [
            [InlineKeyboardButton(text="⚙️ Админ-панель" + _admin_bonus_badge(), callback_data="admin_panel")]
        ]
    else:
        # клиентам на месте «Админ-панели» — личный кабинет в мини-приложении (нужен https-домен сайта)
        try:
            from database.requests import get_effective_webapp_url
            _cab_url = (get_effective_webapp_url() or '').rstrip('/')
            if _cab_url.startswith('https://'):
                admin_append_buttons = [
                    [InlineKeyboardButton(text="👤 Личный кабинет", web_app=WebAppInfo(url=f"{_cab_url}/"))]
                ]
        except Exception as e:  # noqa: BLE001
            logger.debug(f"Кнопка личного кабинета не построена: {e}")

    context = build_page_flow_context(target, telegram_id=user_id, page_key='main')
    if app_screen_audience:
        context['audience'] = app_screen_audience
    prepend_buttons = None
    append_buttons = admin_append_buttons

    page = get_page('main')
    renew_rows = []
    try:
        from bot.services.renew_hint import build_renew_rows
        renew_rows = build_renew_rows(user_id)
    except Exception as e:
        logger.debug(f'Кнопки продления не построены: {e}')
    if page:
        guard_result = await run_page_guards(
            parse_registry_names(page.get('guard_names')),
            target,
            context,
        )
        if not guard_result.allowed:
            await _show_main_page_guard_denied(
                target,
                guard_result.message or "⚠️ Страница недоступна",
                show_alert=guard_result.show_alert,
            )
            return False

        hook_result = await run_page_hooks(
            parse_registry_names(page.get('hook_names')),
            target,
            context,
        )
        context.update(hook_result.context)
        visibility.update(hook_result.visibility)
        text_replacements.update(hook_result.text_replacements)
        prepend_buttons = hook_result.prepend_buttons
        append_buttons = _merge_main_append_buttons(hook_result.append_buttons, admin_append_buttons)

    # Кнопка новостного канала с динамическим счётчиком непрочитанных —
    # добавляется отдельной строкой сразу после AI-помощника (первой в
    # append_buttons), не как статичная кнопка со страницы. Пост
    # засчитывается "увиденным" в момент показа счётчика здесь, так как
    # Telegram не уведомляет бота о клике по внешней url-кнопке.
    #
    # Канал берётся из marketing_channel_id (та же настройка, что и в
    # разделе «📰 Группа» в админке) — у каждой инсталляции бота свой
    # канал, поэтому здесь нельзя хардкодить конкретный @username.
    # Кнопка просто не показывается, пока админ не настроит свой канал.
    try:
        from database.requests import (
            count_unread_channel_posts, mark_channel_posts_seen,
            get_max_sent_post_id, get_marketing_channel_id,
            get_effective_webapp_url,
        )
        channel_id = get_marketing_channel_id()
        news_button_row = []
        if channel_id:
            channel_username = channel_id.lstrip('@')
            unread_count = count_unread_channel_posts(user_id)
            news_label = f'📰 Новости ({unread_count})' if unread_count > 0 else '📰 Новости'
            news_button_row.append(InlineKeyboardButton(text=news_label, url=f'https://t.me/{channel_username}'))
            if unread_count > 0:
                mark_channel_posts_seen(user_id, get_max_sent_post_id())

        # Кнопка сайта — рядом с новостями, простая прямая ссылка на /shop
        # (БЕЗ одноразового кода автологина). Сознательное решение: у
        # inline-кнопки с url= только один адрес — при долгом нажатии
        # Telegram копирует именно его, и если бы там был одноразовый
        # код входа, скопированная ссылка отдавала бы доступ в личный
        # кабинет любому, кому её передадут (в течение TTL кода). Простая
        # ссылка на /shop безопасна для копирования и расшаривания.
        # Показывается только если домен сайта настроен в админке, как и
        # кнопка новостей — нельзя хардкодить чужой домен для всех
        # инсталляций.
        webapp_url = (get_effective_webapp_url() or '').rstrip('/')
        if webapp_url:
            news_button_row.append(InlineKeyboardButton(text='🌐 Сайт', url=f'{webapp_url}/shop'))

        if news_button_row:
            append_buttons = [news_button_row] + (append_buttons or [])
    except Exception as e:
        logger.warning(f"Не удалось построить кнопку новостей/магазина: {e}")

    # v1.173: метка «Powered by ECLIPSE» — последняя строка (отключается лицензиатом)
    try:
        from bot.services.branding_mark import (
            is_powered_by_visible, POWERED_BY_TEXT, POWERED_BY_URL,
        )
        if is_powered_by_visible() and not is_admin:  # v1.187: админам метку не показываем
            append_buttons = (append_buttons or []) + [[
                InlineKeyboardButton(text=f"⚡ {POWERED_BY_TEXT}", url=POWERED_BY_URL)
            ]]
    except Exception as e:
        logger.warning(f"Не удалось добавить метку Powered by: {e}")

    if renew_rows and app_screen_audience:
        # главная «как приложение»: спокойная подпись вместо «ПРОДЛИТЬ · Ключ №1 (…)»
        try:
            from bot.services.renew_hint import get_renew_keys, days_left as _dl
            _rk = get_renew_keys(user_id)
            _key_rows = [r for r in renew_rows if r and str(getattr(r[0], 'callback_data', '') or '').startswith('key_renew:')]
            for _row, _key in zip(_key_rows, _rk):
                if str(_row[0].callback_data) != f"key_renew:{int(_key['id'])}":
                    continue
                _d = _dl(_key.get('expires_at'))
                if _d is None or _d < 0:
                    _t = '🔄 Продлить подписку'
                elif _d == 0:
                    _t = '🔄 Продлить · последний день'
                else:
                    _t = f'🔄 Продлить · осталось {_d} дн.'
                if len(_rk) > 1:
                    _name = str(_key.get('display_name') or '').split(' (')[0][:14]
                    _t = f'{_t} · {_name}' if _name else _t
                _row[0] = _row[0].model_copy(update={'text': _t})
        except Exception as e:
            logger.debug(f"Подписи «Продлить» не обновлены: {e}")
    if renew_rows:
        prepend_buttons = renew_rows + list(prepend_buttons or [])

    from bot.handlers.user.client_app import app_site_url
    if app_site_url():
        append_buttons = [[InlineKeyboardButton(text='📱 Приложение', callback_data='client_app')]] + list(append_buttons or [])

    sent_menu = await render_page(
        target,
        page_key='main',
        context=context,
        visibility=visibility,
        text_replacements=text_replacements,
        prepend_buttons=prepend_buttons,
        append_buttons=append_buttons,
        force_new=force_new,
        rich_html=main_rich_html,
        media_policy='runtime' if main_card_media else 'page',
        runtime_media=main_card_media,
        runtime_media_type='photo' if main_card_media else None,
        text_override='<b>ECLIPSE Unlimited</b>' if main_card_media else None,
    )
    try:
        from bot.services.main_menu_tracker import remember_main_menu
        remember_main_menu(user_id, sent_menu)
    except Exception as e:
        logger.debug(f'Главное меню не запомнено: {e}')
    return True


@router.message(Command('start'), StateFilter('*'))
async def cmd_start(message: Message, state: FSMContext, command: CommandObject):
    """/start command handler."""
    user_id = message.from_user.id
    username = message.from_user.username
    logger.info(f'CMD_START: User {user_id} started bot')

    (user, is_new) = get_or_create_user(
        user_id,
        username,
        first_name=getattr(message.from_user, 'first_name', None),
        last_name=getattr(message.from_user, 'last_name', None),
    )
    try:
        from database.requests import set_user_platform
        set_user_platform(user['id'], 'telegram')
    except Exception as e:  # noqa: BLE001
        logger.debug(f'Не удалось сохранить платформу telegram для {user_id}: {e}')
    if user.get('is_banned'):
        await render_access_blocked_page(message, force_new=True)
        return

    args = command.args

    # Убираем накопившийся «хвост» страниц прошлых действий (до новых сообщений этого /start)
    try:
        from bot.services import main_menu_tracker as _mt
        await _mt.purge_flow(message.bot, message.chat.id)
    except Exception as e:
        logger.debug(f'Не удалось убрать хвост сообщений: {e}')

    if is_new:
        from bot.keyboards.user import language_choice_kb

        await state.set_state(StartStates.choosing_language)
        await state.update_data(pending_start_args=args)
        await message.answer(
            "🌍 Choose your language / Выберите язык:",
            reply_markup=language_choice_kb(),
        )
        return

    if not (args and args.startswith(PAYMENT_DEEPLINK_PREFIX)):
        if not await _check_channel_gate(message, user_id, state, args):
            return

    await _continue_start(message, state, user, args, is_new, user_id, username)



@router.callback_query(F.data == 'site_link_confirm')
async def site_link_confirm(callback: CallbackQuery, state: FSMContext):
    """Подтверждение привязки Telegram к сайт-аккаунту (защита от CSRF/захвата)."""
    from database.requests import (
        verify_telegram_link_token, get_site_account_by_id, link_oauth_to_site_account,
        adopt_account_purchase_keys, get_user_internal_id,
    )
    from bot.keyboards.admin import home_only_kb

    data = await state.get_data()
    token = str(data.get('site_link_token') or '')
    expected_account_id = data.get('site_link_account_id')
    account_id = verify_telegram_link_token(token)
    if not account_id or expected_account_id is None or int(expected_account_id) != int(account_id):
        await state.clear()
        await callback.answer('Ссылка устарела. Запросите привязку заново.', show_alert=True)
        return

    account = get_site_account_by_id(int(account_id))
    if not account:
        await state.clear()
        await callback.answer('Аккаунт не найден. Запросите привязку заново.', show_alert=True)
        return
    if account.get('telegram_id'):
        await state.clear()
        await safe_edit_or_send(
            callback.message,
            '⚠️ К этому аккаунту на сайте уже привязан Telegram. Ничего не изменено.',
            reply_markup=home_only_kb(),
        )
        await callback.answer()
        return

    if not link_oauth_to_site_account(int(account_id), callback.from_user.id, allow_merge=False):
        await state.clear()
        await safe_edit_or_send(
            callback.message,
            '⚠️ Не удалось привязать Telegram: у вас уже есть аккаунт на сайте. '
            'Войдите в него и привяжите Telegram оттуда — так ничего не потеряется.',
            reply_markup=home_only_kb(),
        )
        await callback.answer()
        return

    internal_id = get_user_internal_id(callback.from_user.id)
    if internal_id:
        try:
            adopt_account_purchase_keys(int(account_id), int(internal_id))
        except Exception as e:  # noqa: BLE001
            logger.warning('site_link_confirm: не удалось перенести ключи аккаунта %s: %s', account_id, e)

    await state.clear()
    await safe_edit_or_send(
        callback.message,
        '✅ <b>Telegram привязан к аккаунту на сайте!</b>\n\n'
        'Ключи с сайта теперь в разделе «Мои ключи», а уведомления будут приходить сюда.',
        reply_markup=home_only_kb(),
    )
    await callback.answer()


@router.callback_query(F.data == 'site_link_cancel')
async def site_link_cancel(callback: CallbackQuery, state: FSMContext):
    """Отмена привязки Telegram к сайт-аккаунту."""
    from bot.keyboards.admin import home_only_kb
    await state.clear()
    await safe_edit_or_send(
        callback.message,
        '❌ Привязка Telegram к аккаунту на сайте отменена.',
        reply_markup=home_only_kb(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("set_lang:"), StartStates.choosing_language)
async def on_language_chosen(callback: CallbackQuery, state: FSMContext):
    """Сохраняет выбранный язык нового пользователя и продолжает /start
    с теми параметрами (deep-link args), с которыми он изначально пришёл."""
    from database.requests import set_user_language

    lang = callback.data.split(":", 1)[1]
    telegram_id = callback.from_user.id
    username = callback.from_user.username

    set_user_language(telegram_id, lang)

    data = await state.get_data()
    args = data.get('pending_start_args')
    await state.clear()

    (user, _) = get_or_create_user(
        telegram_id,
        username,
        first_name=getattr(callback.from_user, 'first_name', None),
        last_name=getattr(callback.from_user, 'last_name', None),
    )

    try:
        await callback.message.delete()
    except Exception:
        pass

    if not (args and args.startswith(PAYMENT_DEEPLINK_PREFIX)):
        if not await _check_channel_gate(callback.message, telegram_id, state, args):
            await callback.answer()
            return

    await _continue_start(callback, state, user, args, True, telegram_id, username)
    await callback.answer()


async def _check_channel_gate(send_target, telegram_id: int, state: FSMContext, args: str | None) -> bool:
    """Проверяет обязательную подписку на канал, если она включена.

    Возвращает True, если пользователь может продолжить (гейт выключен,
    канал не настроен, проверка технически не удалась — fail-open чтобы не
    заблокировать всех пользователей из-за сбоя API, или подписка есть).
    Возвращает False и показывает экран "подпишитесь", если подписки нет —
    вызывающий код должен прекратить дальнейшую обработку /start. args
    сохраняется в FSM, чтобы после успешной подписки продолжить с тем же
    deep-link'ом, откуда пользователь начинал.
    """
    from database.requests import is_channel_gate_enabled, get_gate_channel_id

    if not is_channel_gate_enabled():
        return True

    channel_id = get_gate_channel_id()
    if not channel_id:
        return True

    from bot.services.telegram_membership import check_telegram_chat_member
    result = await check_telegram_chat_member(
        send_target.bot, chat_id=channel_id, telegram_id=telegram_id,
    )

    if not result['ok']:
        logger.warning(
            f"Проверка подписки на канал не удалась (fail-open, пропускаем): {result.get('reason')}"
        )
        return True

    if result['is_member']:
        return True

    await state.update_data(pending_gate_args=args)

    builder = InlineKeyboardBuilder()
    if channel_id.startswith('@'):
        builder.row(InlineKeyboardButton(
            text='📢 Перейти в канал',
            url=f'https://t.me/{channel_id.lstrip("@")}',
        ))
    builder.row(InlineKeyboardButton(text='✅ Я подписался', callback_data='recheck_channel_gate'))

    await send_target.answer(
        '🔒 <b>Требуется подписка</b>\n\n'
        'Чтобы пользоваться ботом, подпишитесь на наш канал и нажмите «Я подписался».',
        parse_mode='HTML',
        reply_markup=builder.as_markup(),
    )
    return False


@router.callback_query(F.data == 'recheck_channel_gate')
async def recheck_channel_gate(callback: CallbackQuery, state: FSMContext):
    """Повторная проверка подписки после нажатия «Я подписался»."""
    telegram_id = callback.from_user.id
    username = callback.from_user.username

    data = await state.get_data()
    args = data.get('pending_gate_args')

    if not await _check_channel_gate(callback.message, telegram_id, state, args):
        await callback.answer('⚠️ Подписка пока не найдена, попробуйте ещё раз через пару секунд', show_alert=True)
        return

    from database.requests import get_or_create_user
    (user, _) = get_or_create_user(
        telegram_id, username,
        first_name=getattr(callback.from_user, 'first_name', None),
        last_name=getattr(callback.from_user, 'last_name', None),
    )
    await state.clear()

    try:
        await callback.message.delete()
    except Exception:
        pass

    await _continue_start(callback, state, user, args, False, telegram_id, username)
    await callback.answer()


async def _continue_start(
    render_target: Message | CallbackQuery,
    state: FSMContext,
    user: dict,
    args: str | None,
    is_new: bool,
    telegram_id: int,
    username: str | None,
):
    """Продолжение /start после определения языка (для новых пользователей)
    или сразу (для существующих). render_target передаётся напрямую только
    в функции, явно поддерживающие Message|CallbackQuery; для остального
    используется send_target — гарантированно настоящий Message."""
    send_target = render_target.message if isinstance(render_target, CallbackQuery) else render_target

    if args:
        try:
            from bot.handlers.user.payments.base import handle_payment_deeplink
            if await handle_payment_deeplink(
                send_target, state, args,
                user_internal_id=user['id'],
                telegram_id=telegram_id,
            ):
                return
        except Exception as e:
            logger.exception(f'Ошибка обработки платёжного deep-link: {e}')
            await _show_start_payment_status(
                send_target,
                title_html='❌ <b>Ошибка проверки платежа</b>',
                body_text='Произошла ошибка при проверке платежа.',
            )
            return

    await state.clear()

    if args and args.startswith('pr_'):
        from bot.handlers.user.promo import render_promo_status_page
        from bot.services.promotions import activate_promo_code_for_user
        from database.requests import record_promo_link_visit

        code = args[3:].strip()
        promo_result = activate_promo_code_for_user(user['id'], code, allow_coupons=False)
        if promo_result['ok']:
            promo = promo_result['promo']
            record_promo_link_visit(
                promo_code_id=promo['id'],
                code=promo['code'],
                user_id=user['id'],
                telegram_id=telegram_id,
                start_param=args,
            )
            _title_html = "🎟 <b>Промокод сохранён</b>"
            _body_html = (
                f"Код <b>{escape_html(promo['code'])}</b> "
                "будет учтён при следующей оплате."
            )
            try:
                from bot.services.collabs import client_promo_screen
                _collab_screen = client_promo_screen(promo)
                if _collab_screen:
                    _title_html, _body_html = _collab_screen
            except Exception as e:
                logger.debug(f'Экран совместной акции не показан: {e}')
            await render_promo_status_page(
                send_target,
                title_html=_title_html,
                body_html=_body_html,
                force_new=True,
            )
        else:
            await render_promo_status_page(
                send_target,
                title_html="⚠️ <b>Промо-ссылка недоступна</b>",
                body_text=promo_result['message'],
                force_new=True,
            )

    if args == 'buy_license':
        from bot.handlers.admin.license_shop import show_license_tariffs
        await show_license_tariffs(send_target, telegram_id)
        return

    if args and args.startswith('sitelink_'):
        # ВАЖНО: ссылка — bearer-токен. Привязка только после явного
        # подтверждения в боте, иначе злоумышленник может отправить жертве
        # свою ссылку и получить доступ к её ключам/покупкам.
        from database.requests import verify_telegram_link_token, get_site_account_by_id
        from bot.keyboards.admin import home_only_kb

        token = args[len('sitelink_'):].strip()
        account_id = verify_telegram_link_token(token)
        account = get_site_account_by_id(account_id) if account_id else None
        if not account:
            text = '⚠️ Ссылка устарела. Нажмите «Привязать Telegram» в личном кабинете на сайте ещё раз.'
        elif account.get('telegram_id') == telegram_id:
            text = '✅ Этот Telegram уже привязан к вашему аккаунту на сайте.'
        elif account.get('telegram_id'):
            text = '⚠️ К этому аккаунту на сайте уже привязан другой Telegram.'
        else:
            await state.set_state(SiteLinkStates.confirm)
            await state.update_data(site_link_token=token, site_link_account_id=int(account_id))
            builder = InlineKeyboardBuilder()
            builder.row(
                InlineKeyboardButton(text='✅ Привязать', callback_data='site_link_confirm'),
                InlineKeyboardButton(text='❌ Отмена', callback_data='site_link_cancel'),
            )
            await send_target.answer(
                '🔗 <b>Подтвердите привязку Telegram</b>\n\n'
                f'Аккаунт на сайте: {escape_html(_site_account_label(account))}\n\n'
                'Если это ваш аккаунт — подтвердите привязку. '
                'Если вы не запрашивали её, нажмите «Отмена».',
                parse_mode='HTML',
                reply_markup=builder.as_markup(),
            )
            return
        await send_target.answer(text, parse_mode='HTML', reply_markup=home_only_kb())
        return

    if args and args.startswith('claim_'):
        from bot.services.anonymous_purchase import claim_anonymous_purchase
        from bot.keyboards.admin import home_only_kb

        code = args[6:].strip()
        claim_result = await claim_anonymous_purchase(
            code, telegram_id, username=username,
        )
        if claim_result['ok']:
            await send_target.answer(
                f"✅ <b>Ключ привязан к вашему аккаунту!</b>\n\n{escape_html(claim_result['message'])}\n\n"
                "Откройте раздел «Мои ключи», чтобы увидеть его.",
                parse_mode='HTML',
                reply_markup=home_only_kb(),
            )
        else:
            await send_target.answer(
                f"⚠️ {escape_html(claim_result['message'])}",
                parse_mode='HTML',
                reply_markup=home_only_kb(),
            )
        return

    if is_new and args and args.startswith('ref_'):
        ref_code = args[4:]
        referrer = get_user_by_referral_code(ref_code)
        if referrer and referrer['id'] != user['id']:
            if set_user_referrer(user['id'], referrer['id']):
                logger.info(f"User {telegram_id} привязан к рефереру {referrer['telegram_id']}")
                try:
                    from bot.services.notifications import notify_referrers_new_referral
                    await notify_referrers_new_referral(render_target.bot, user['id'])
                except Exception as notify_err:
                    logger.warning(f'Ошибка уведомления о новом реферале: {notify_err}')

    
    # Обработка deep-link параметров для покупки и замены ключей
    if args == 'buy':
        from bot.handlers.user.tariffs import _render_buy_page
        try:
            await _render_buy_page(render_target)
        except Exception as e:
            logger.exception(f'Ошибка открытия страницы покупки: {e}')
        return

    if args == 'trial':
        from database.requests import is_trial_enabled, get_trial_tariff_id
        from bot.services import trial_guard
        from bot.utils.page_renderer import render_page
        try:
            if not is_trial_enabled():
                await send_target.answer('❌ Пробная подписка сейчас недоступна')
            elif get_trial_tariff_id() is None:
                await send_target.answer('❌ Пробный тариф не настроен')
            else:
                status = trial_guard.status_bot(telegram_id, 'account')
                if not status['allowed']:
                    await send_target.answer(status['message'])
                else:
                    await render_page(send_target, page_key='trial')
        except Exception as e:
            logger.exception(f'Ошибка открытия страницы триала: {e}')
        return
    

    if args == 'support':
        try:
            await _start_support_dialog(render_target, state)
        except Exception as e:
            logger.exception(f'Ошибка открытия поддержки: {e}')
        return

    if args == 'ai_support':
        # Локальный импорт — избегаем циклической зависимости с ai_handler.py
        # (тот при обратном переходе в меню тоже импортирует start.py локально).
        from bot.handlers.user.ai_handler import AIChatStates
        try:
            await state.set_state(AIChatStates.waiting_for_question)
            await send_target.answer(
                "🤖 <b>AI Помощник</b>\n\nЗадайте вопрос — я вижу вашу подписку, ключи и историю платежей, отвечу конкретно по вашей ситуации.",
                parse_mode="HTML"
            )
        except Exception as e:
            logger.exception(f'Ошибка открытия AI-помощника: {e}')
        return

    if args == 'buy_card':
        # ECLIPSE: повторяет логику pay_cards_select_tariff() из
        # bot/handlers/user/payments/yookassa.py, адаптированную под
        # Message вместо CallbackQuery — та функция делает
        # "if ':' in callback.data", а у Message такого атрибута нет,
        # поэтому вызвать её напрямую с send_target нельзя. order_id
        # здесь всегда None — это вход для НОВОЙ покупки, не продолжение
        # уже созданного заказа.
        from database.requests import get_all_tariffs
        from bot.keyboards.user import tariff_select_kb
        from bot.keyboards.admin import home_only_kb
        from bot.handlers.user.payments.tariff_select_page import (
            show_payment_tariff_select_page, build_payment_tariff_select_page_context,
        )
        try:
            tariffs = get_all_tariffs(include_hidden=False)
            if not tariffs:
                await show_payment_tariff_select_page(
                    send_target,
                    context=build_payment_tariff_select_page_context(
                        provider_title_html='💳 <b>Оплатить картой</b>',
                        instruction_html='😔 Нет доступных тарифов.\n\nПопробуйте позже или обратитесь в поддержку.',
                    ),
                    runtime_markup=home_only_kb(),
                )
            else:
                await show_payment_tariff_select_page(
                    send_target,
                    context=build_payment_tariff_select_page_context(provider_title_html='💳 <b>Оплатить картой</b>'),
                    runtime_markup=tariff_select_kb(tariffs, order_id=None, is_cards=True),
                )
        except Exception as e:
            logger.exception(f'Ошибка открытия оплаты картой: {e}')
        return

    if args and (args.startswith('replace_') or args.startswith('renew_')):
        from bot.handlers.user.keys import show_key_details
        try:
            key_id = int(args.split('_', 1)[1])
        except (IndexError, ValueError):
            key_id = None
        if key_id is not None:
            try:
                await show_key_details(telegram_id, key_id, send_target, is_callback=False)
            except Exception as e:
                logger.exception(f'Ошибка открытия карточки ключа: {e}')
            return
    
    # Одно главное меню в чате: убираем прежнее меню и саму команду /start
    try:
        from bot.services.main_menu_tracker import cleanup_before_start
        await cleanup_before_start(
            send_target.bot, send_target.chat.id, telegram_id,
            command_message=render_target if isinstance(render_target, Message) else None,
        )
    except Exception as e:
        logger.debug(f'Не удалось убрать старое меню: {e}')

    try:
        await _render_main_page(render_target, force_new=True)
    except TelegramForbiddenError:
        logger.warning(f'User {telegram_id} blocked the bot during /start')
    except Exception as e:
        logger.error(f'Error sending start message to {telegram_id}: {e}')


@router.callback_query(F.data == 'start')
async def callback_start(callback: CallbackQuery, state: FSMContext):
    """Return to the main screen using the button."""
    user_id = callback.from_user.id
    if is_user_banned(user_id):
        await callback.answer('⛔ Доступ заблокирован', show_alert=True)
        return
    await state.clear()

    # Одно главное меню и без хвоста страниц оплаты/подменю в чате
    from bot.services import main_menu_tracker as mt
    msg = callback.message
    chat_id = msg.chat.id if msg else user_id
    prev_menu = mt.menu_id(user_id)
    # Нажатие на старом сообщении (уведомление, после перезапуска) — меню присылаем внизу,
    # а не превращаем в меню случайное сообщение где-то выше по чату
    known = bool(msg) and mt.is_known_message(user_id, msg.message_id)

    rendered = await _render_main_page(callback, force_new=not known)
    if rendered:
        try:
            current = mt.menu_id(user_id)
            await mt.purge_flow(callback.bot, chat_id, keep={current})
            await mt.delete_old_menu(callback.bot, chat_id, prev_menu, current)
        except Exception as e:
            logger.debug(f'Не удалось навести порядок в чате: {e}')
        await callback.answer()


@router.message(Command('help'))
async def cmd_help(message: Message, state: FSMContext):
    """Command handler /help - calls the logic of the 'Help' button."""
    if is_user_banned(message.from_user.id):
        await render_access_blocked_page(message, force_new=True)
        return
    await state.clear()
    await _render_help_page(message)


@router.message(Command('id'))
async def cmd_id(message: Message):
    """Command handler /id - shows Telegram user ID."""
    await _render_show_id_page(message, force_new=True)


@router.callback_query(F.data == 'show_id')
async def show_id_handler(callback: CallbackQuery):
    """Shows Telegram user ID by page builder button."""
    if is_user_banned(callback.from_user.id):
        await callback.answer('⛔ Доступ заблокирован', show_alert=True)
        return

    await _render_show_id_page(callback)
    await callback.answer()


async def _render_help_page(target):
    """Renders a help page via render_page."""
    from bot.utils.page_renderer import render_page
    try:
        from bot.services import server_status
        show_status = server_status.is_enabled()
    except Exception:
        show_status = False
    await render_page(target, page_key='help', visibility={'btn_server_status': show_status})


@router.callback_query(F.data == 'help')
async def help_handler(callback: CallbackQuery):
    """Shows help for a button."""
    await _render_help_page(callback)
    await callback.answer()


@router.callback_query(F.data == 'noop')
async def noop_handler(callback: CallbackQuery):
    """Stub: Clicking on the group header does nothing."""
    await callback.answer()


@router.callback_query(F.data == 'dismiss_msg')
async def dismiss_msg_handler(callback: CallbackQuery):
    """Deletes a message using the OK button."""
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.answer()
