from bot.utils.inbounds import filter_inbounds_for_tariff_id
import logging
import uuid
import asyncio
from datetime import datetime
from typing import Optional
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramForbiddenError
from config import ADMIN_IDS
from database.requests import get_or_create_user, is_user_banned, get_all_servers, get_setting, is_referral_enabled, get_user_by_referral_code, set_user_referrer
from bot.states.user_states import RenameKey, ReplaceKey, PhoneLinking
from bot.utils.ru_format import format_rub
from bot.utils.text import escape_html
from bot.utils.key_status_page import render_key_status_page
from bot.utils.user_pages import render_access_blocked_page
from bot.services.panel_sync_coordinator import regular_panel_operation

logger = logging.getLogger(__name__)

router = Router()

@router.message(Command('mykeys', 'my_keys'))
async def cmd_mykeys(message: Message, state: FSMContext):
    """Command handler /mykeys - calls the logic of the 'My Keys' button."""
    if is_user_banned(message.from_user.id):
        await render_access_blocked_page(message, force_new=True)
        return
    await state.clear()
    await show_my_keys(message.from_user.id, message, is_callback=False)

async def _build_my_keys_render_data(telegram_id: int):
    """Prepares list text and dynamic key buttons."""
    from bot.utils.page_dynamic_data import build_my_keys_render_data

    return await build_my_keys_render_data(telegram_id)


async def _render_my_keys_page(target, telegram_id: int, force_new: bool = False) -> None:
    """Renders the “My Keys” page from the pages table."""
    from bot.utils.page_renderer import render_page
    from database.requests import get_user_internal_id, get_user_balance

    keys, keys_list_text, key_buttons = await _build_my_keys_render_data(telegram_id)
    context = {'telegram_id': telegram_id}

    user_internal_id = get_user_internal_id(telegram_id)
    balance_cents = get_user_balance(user_internal_id) if user_internal_id else 0
    balance_text = format_rub(balance_cents, cents=True)

    if not keys:
        await render_page(
            target,
            page_key='my_keys_empty',
            context=context,
            force_new=force_new,
        )
        return

    from database.requests import get_effective_webapp_url
    my_keys_append_buttons = []
    bonus_days = phone_bonus_offer_days(telegram_id)
    if bonus_days:
        my_keys_append_buttons.append([InlineKeyboardButton(
            text=f'📱 Подтвердить номер · +{bonus_days} дн. к подписке', callback_data='phone_bonus')])
    from bot.handlers.user.client_app import app_site_url
    if app_site_url():
        my_keys_append_buttons.append([InlineKeyboardButton(text='📱 Перейти в приложение', callback_data='client_app')])
    if get_effective_webapp_url():
        my_keys_append_buttons.append([InlineKeyboardButton(text='🌐 Управлять на сайте', callback_data='site_login_code')])
    my_keys_append_buttons.append([InlineKeyboardButton(text='🈴 На главную', callback_data='start')])

    rich_html = None
    try:
        from bot.services import client_cabinet as _cab
        if _cab.enabled():
            from bot.services.rich_screens import my_keys_html
            rich_html = my_keys_html(keys)
    except Exception as e:  # noqa: BLE001
        logger.debug('Новый вид «Мои ключи»: %s', e)
    await render_page(
        target,
        page_key='my_keys',
        context=context,
        text_replacements={
            '%keys_list%': keys_list_text,
            '%список_ключей%': keys_list_text,
            '%личный_баланс%': balance_text,
        },
        prepend_buttons=key_buttons,
        append_buttons=my_keys_append_buttons,
        force_new=force_new,
        rich_html=rich_html,
    )


async def rerender_my_keys_page_context(page_context, viewer_id: int) -> bool:
    """Redraws the saved “My Keys” screen after editing via /yaa."""
    context = page_context.context or {}
    telegram_id = context.get('telegram_id') or viewer_id
    await _render_my_keys_page(page_context.message, int(telegram_id))
    return True


async def rerender_key_details_page_context(page_context, viewer_id: int) -> bool:
    """Redraws the saved key card after editing via /yaa."""
    context = page_context.context or {}
    key_id = context.get('key_id')
    if not key_id:
        return False
    telegram_id = context.get('telegram_id') or viewer_id
    await show_key_details(int(telegram_id), int(key_id), page_context.message)
    return True


async def show_my_keys(telegram_id: int, target, is_callback: bool = True):
    """
    General logic for displaying a list of keys.

    Args:
        telegram_id: Telegram user ID
        target: Message or CallbackQuery to send/edit
        is_callback: True if called from a callback (edit), False if called from a command (send a new one)
    """
    await _render_my_keys_page(target, telegram_id, force_new=not is_callback)

# v1.345: карточка ключа, открытая с главной кнопкой «⚡ Подключиться», возвращает «Назад»
# на главную, а не в список ключей (и после экранов QR/устройств — тоже).
_KEY_BACK_TO_MAIN: dict = {}


async def notify_email_login_by_telegram_id(telegram_id: int, email: str, account_id: int) -> None:
    """Уведомляет владельца Telegram-аккаунта, что кто-то вошёл в него на
    сайте/в приложении по почте. Письмо с кодом мог получить и посторонний
    (например, при взломе ящика), поэтому владелец должен узнать о входе и
    одним нажатием отвязать почту."""
    from bot.utils.runtime_state import get_bot_instance

    bot = get_bot_instance()
    if not bot:
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='✅ Это я', callback_data=f'email_login_ok:{account_id}'),
         InlineKeyboardButton(text='❌ Это не я', callback_data=f'email_login_deny:{account_id}')],
    ])
    try:
        await bot.send_message(
            telegram_id,
            '🔐 <b>Вход по почте</b>'
            + '\n\n'
            + 'Кто-то вошёл в этот аккаунт на сайте или в приложении, подтвердив почту '
            + f'<code>{escape_html(email)}</code>.\n\n'
            + 'Если это вы — ничего делать не нужно.\n'
            + 'Если нет — нажмите «❌ Это не я»: почта отвяжется от аккаунта, '
            + 'и вход по ней больше не сработает.',
            reply_markup=kb,
            parse_mode='HTML',
        )
    except Exception as e:
        logger.warning(f'Не удалось отправить уведомление о входе по почте {telegram_id}: {e}')


async def notify_phone_login_by_telegram_id(telegram_id: int, raw_phone: str) -> None:
    """Уведомляет владельца Telegram-аккаунта, что кто-то вошёл в его
    аккаунт на сайте/в приложении по номеру телефона, привязанному через
    бота. Номер телефона переходит к новым людям у оператора связи, и
    голосовое подтверждение на сайте реально дозванивается до ТЕКУЩЕГО
    владельца SIM-карты — без этого уведомления новый владелец номера
    тихо получал бы доступ к чужому аккаунту, ключам и балансу."""
    from bot.services.trial_phone_registry import normalize_phone
    from bot.utils.runtime_state import get_bot_instance

    bot = get_bot_instance()
    if not bot:
        return
    phone_normalized = normalize_phone(raw_phone)
    if not phone_normalized:
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='✅ Это я', callback_data=f'phone_login_ok:{phone_normalized}'),
         InlineKeyboardButton(text='❌ Это не я', callback_data=f'phone_login_deny:{phone_normalized}')],
    ])
    try:
        await bot.send_message(
            telegram_id,
            '🔐 <b>Вход по номеру телефона</b>\n\n'
            'Кто-то только что вошёл в этот аккаунт на сайте или в приложении, '
            'подтвердив ваш номер телефона звонком.\n\n'
            '• <b>Это были вы</b> — нажмите «✅ Это я», сообщение исчезнет.\n'
            '• <b>Это не вы</b> — например, номер сменил владельца — нажмите «❌ Это не я»: '
            'номер отвяжется, этот способ входа закроется.',
            reply_markup=kb, parse_mode='HTML',
        )
    except TelegramForbiddenError:
        pass
    except Exception as e:
        logger.warning(f"Не удалось уведомить {telegram_id} о входе по телефону: {e}")


@router.callback_query(F.data.startswith('phone_login_ok:'))
async def handle_phone_login_ok(callback: CallbackQuery):
    """«Это я» — вход подтверждён, уведомление больше не нужно: убираем его."""
    await callback.answer('Хорошо, вход подтверждён')
    try:
        await callback.message.delete()
        return
    except Exception as e:  # noqa: BLE001 — старое сообщение бот удалить не может
        logger.info(f'Уведомление о входе по телефону не удалено: {e}')
    try:
        # запасной вариант: хотя бы снимаем кнопки и оставляем короткое подтверждение
        await callback.message.edit_text('✅ Вход подтверждён. Ничего делать не нужно.')
    except Exception:  # noqa: BLE001
        pass


@router.callback_query(F.data.startswith('phone_login_deny:'))
async def handle_phone_login_deny(callback: CallbackQuery):
    """Отвязывает номер телефона от аккаунта по кнопке «Это не я» —
    закрывает доступ по номеру для того, кто им сейчас пользуется."""
    phone_normalized = callback.data.split(':', 1)[1]
    from bot.services.trial_phone_registry import unbind_phone_from_verified_owner

    ok = unbind_phone_from_verified_owner(phone_normalized, callback.from_user.id)
    if ok:
        home_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text='🈴 На главную', callback_data='start')],
        ])
        await callback.message.edit_text(
            '✅ <b>Номер отвязан от аккаунта</b>\n\n'
            '• Вход по номеру на сайте и в приложении больше не работает.\n'
            '• Номер больше не занят: его можно привязать заново к другому аккаунту '
            'с подтверждением звонком — в профиле приложения или в кабинете на сайте.\n'
            '• Если в аккаунт уже вошли посторонние — напишите в поддержку из меню бота.',
            reply_markup=home_kb, parse_mode='HTML',
        )
    else:
        await callback.answer('Номер уже был отвязан или не найден.', show_alert=True)
        return
    await callback.answer()


@router.callback_query(F.data.startswith('email_login_ok:'))
async def handle_email_login_ok(callback: CallbackQuery):
    """«Это я» — вход по почте подтверждён, уведомление больше не нужно."""
    await callback.answer('Хорошо, вход подтверждён')
    try:
        await callback.message.delete()
        return
    except Exception as e:  # noqa: BLE001 — старое сообщение бот удалить не может
        logger.info(f'Уведомление о входе по почте не удалено: {e}')
    try:
        await callback.message.edit_text('✅ Вход по почте подтверждён. Ничего делать не нужно.')
    except Exception:  # noqa: BLE001
        pass


@router.callback_query(F.data.startswith('email_login_deny:'))
async def handle_email_login_deny(callback: CallbackQuery):
    """«Это не я» — отвязывает почту: вход по ней перестаёт работать."""
    account_id = int(callback.data.split(':', 1)[1])
    from database.requests import clear_account_email, get_site_account_by_id

    account = get_site_account_by_id(account_id)
    if not account or not account.get('email'):
        await callback.answer('Почта уже отвязана или не найдена.', show_alert=True)
        return

    clear_account_email(account_id)
    home_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='🈴 На главную', callback_data='start')],
    ])
    await callback.message.edit_text(
        '✅ <b>Почта отвязана от аккаунта</b>\n\n'
        + '• Вход по этой почте на сайте и в приложении больше не работает.\n'
        + '• Если почта всё ещё ваша — добавьте её заново в кабинете: '
        + '«✉️ Почта → Изменить почту».\n'
        + '• Если в аккаунт уже вошли посторонние — напишите в поддержку из меню бота.',
        reply_markup=home_kb, parse_mode='HTML',
    )
    await callback.answer()


@router.callback_query(F.data == 'my_keys')
async def my_keys_handler(callback: CallbackQuery):
    """List of user VPN keys."""
    telegram_id = callback.from_user.id
    _KEY_BACK_TO_MAIN.pop(telegram_id, None)
    await show_my_keys(telegram_id, callback)
    await callback.answer()


_site_code_home_kb = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="🈴 На главную", callback_data="start")],
])


@router.callback_query(F.data == 'site_login_code')
async def site_login_code_handler(callback: CallbackQuery, state: FSMContext):
    """Генерирует одноразовый код для входа в личный кабинет на сайте
    (WEBAPP_URL/shop) — там видны все ключи, трафик, продление."""
    from database.requests import create_site_login_code, get_effective_webapp_url

    webapp_url = get_effective_webapp_url()
    if not webapp_url:
        # Кнопка не должна была появиться без настроенного домена (см.
        # show_my_keys), но перестраховываемся на случай нажатия по уже
        # отправленному сообщению до того, как оно обновилось.
        await callback.answer("Личный кабинет на сайте пока не настроен админом.", show_alert=True)
        return

    code = create_site_login_code(callback.from_user.id, ttl_minutes=10)
    site_host = webapp_url.replace('https://', '').replace('http://', '').rstrip('/')
    await callback.message.answer(
        f"🌐 <b>Код для входа в личный кабинет на сайте</b>\n\n"
        f"<code>{code}</code>\n\n"
        f"Введите его на странице {site_host}/shop во вкладке "
        f"«Личный кабинет» — увидите все свои ключи, трафик и сможете продлить подписку.\n\n"
        f"⏳ Код действует 10 минут и одноразовый.",
        parse_mode='HTML',
        reply_markup=_site_code_home_kb,
    )

    from bot.services.trial_phone_registry import has_telegram_id_linked_phone
    if not has_telegram_id_linked_phone(callback.from_user.id):
        from aiogram.types import ReplyKeyboardMarkup, KeyboardButton
        from bot.states.user_states import PhoneLinking

        await state.set_state(PhoneLinking.waiting_for_contact)
        _bonus_days = phone_bonus_offer_days(callback.from_user.id)
        await callback.message.answer(
            "📱 <b>Хочешь входить на сайт по номеру телефона — без кода?</b>\n\n"
            + (f"🎁 За подтверждение номера — <b>+{_bonus_days} дн. к подписке</b>.\n\n" if _bonus_days else "") +
            "Поделись контактом один раз — дальше вход на сайт будет таким:\n"
            "1. введи номер\n"
            "2. подтверди его звонком\n\n"
            "📞 Звонишь <b>ты нам</b> на бесплатный служебный номер, а не мы тебе.\n"
            "🔐 Рекламных звонков и SMS не будет — номер используется только для входа.\n\n"
            "Можно пропустить и продолжать пользоваться кодом, как обычно.",
            reply_markup=ReplyKeyboardMarkup(
                keyboard=[
                    [KeyboardButton(text='📱 Поделиться номером телефона', request_contact=True)],
                    [KeyboardButton(text='Не сейчас')],
                ],
                resize_keyboard=True,
                one_time_keyboard=True,
            ),
        )
    await callback.answer()


PHONE_BONUS_FEATURE = 'bonus_tasks'  # лицензия «🎁 Бонусные дни»: без неё бонуса нет, бот работает как обычно


def phone_bonus_licensed() -> bool:
    try:
        from bot.services.license import is_feature_available
        return is_feature_available(PHONE_BONUS_FEATURE)
    except Exception:  # noqa: BLE001
        return False


def phone_bonus_setting() -> int:
    """Срок из настройки phone_bonus_days; по умолчанию выключен — админ включает сам в «Маркетинге»."""
    try:
        return max(0, min(365, int(get_setting('phone_bonus_days', '0') or 0)))
    except (TypeError, ValueError):
        return 0


def phone_bonus_days() -> int:
    """Действующий бонус за подтверждение номера: 0 без лицензии или если выключен."""
    return phone_bonus_setting() if phone_bonus_licensed() else 0


def phone_bonus_offer_days(telegram_id: int) -> int:
    """Сколько дней предложить за номер: 0, если бонус выключен, номер уже есть или нет активной подписки
    (дни добавляются к активному ключу)."""
    days = phone_bonus_days()
    if not days:
        return 0
    try:
        from bot.services.trial_phone_registry import has_telegram_id_linked_phone
        from database.requests import get_user_internal_id, get_first_active_key_for_user
        if has_telegram_id_linked_phone(telegram_id) or get_setting(f'phone_bonus_given_{telegram_id}', ''):
            return 0
        user_id = get_user_internal_id(telegram_id)
        return days if user_id and get_first_active_key_for_user(user_id) else 0
    except Exception as e:  # noqa: BLE001
        logger.debug('Бонус за номер: не проверить %s: %s', telegram_id, e)
        return 0


@router.callback_query(F.data == 'phone_bonus')
async def phone_bonus_handler(callback: CallbackQuery, state: FSMContext):
    """«📱 Подтвердить номер» в «Мои ключи»: просим контакт, за него — бонусные дни."""
    from aiogram.types import ReplyKeyboardMarkup, KeyboardButton
    days = phone_bonus_offer_days(callback.from_user.id)
    if not days:
        await callback.answer('Номер уже подтверждён или бонус сейчас недоступен.', show_alert=True)
        return
    await state.set_state(PhoneLinking.waiting_for_contact)
    await callback.message.answer(
        f"📱 <b>Подтвердите номер — и получите +{days} дн. к подписке</b>\n\n"
        "Нажмите кнопку ниже, Telegram сам передаст ваш номер.\n"
        "Зачем: вход на сайт по номеру без кода, а если войдёте на сайте по номеру — "
        "мы сразу узнаем вас и покажем ваши ключи.\n\n"
        "🔐 Рекламных звонков и SMS не будет — номер используется только для входа.",
        parse_mode='HTML',
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text='📱 Поделиться номером телефона', request_contact=True)],
                [KeyboardButton(text='Не сейчас')],
            ],
            resize_keyboard=True,
            one_time_keyboard=True,
        ),
    )
    await callback.answer()


PHONE_BONUS_CHOICES = (0, 1, 3, 5, 7, 14, 30)


def phone_bonus_stats() -> dict:
    """Статистика для админа: подтверждённые номера и выданные бонусы (из журнала операций ключей)."""
    from database.connection import get_db
    with get_db() as conn:
        phones = conn.execute("SELECT COUNT(*) FROM trial_verified_phones WHERE telegram_id IS NOT NULL").fetchone()[0]
        phones_30 = conn.execute("SELECT COUNT(*) FROM trial_verified_phones WHERE telegram_id IS NOT NULL "
                                 "AND created_at >= datetime('now', '-30 days')").fetchone()[0]
        try:
            row = conn.execute("SELECT COUNT(*), COALESCE(SUM(delta_days), 0), "
                               "SUM(CASE WHEN created_at >= datetime('now', '-30 days') THEN 1 ELSE 0 END) "
                               "FROM key_operation_log WHERE source = 'phone_bonus'").fetchone()
        except Exception:  # журнал ещё не создан — бонусов не было
            row = (0, 0, 0)
    return {"phones": phones, "phones_30": phones_30, "bonuses": row[0] or 0, "days": row[1] or 0, "bonuses_30": row[2] or 0}


def _phone_bonus_admin_text() -> str:
    days, st = phone_bonus_days(), phone_bonus_stats()
    status = f"✅ включён — <b>+{days} дн.</b> к подписке" if days else "⛔ выключен"
    return (
        "📱 <b>Бонус за номер телефона</b>\n\n"
        "Клиент с активной подпиской видит в «Мои ключи» кнопку «📱 Подтвердить номер» "
        "и по желанию делится номером встроенной кнопкой Telegram (номер подтверждён Telegram, "
        "чужой или выдуманный не принимается). Дни добавляются к активному ключу один раз.\n"
        "Зачем: клиента, вошедшего на сайт по этому номеру, бот узнаёт и связывает с его Telegram.\n\n"
        f"Статус: {status}\n\n"
        "📊 <b>Статистика</b>\n"
        f"• номер в боте подтвердили: <b>{st['phones']}</b> (за 30 дней: {st['phones_30']})\n"
        f"• бонус получили: <b>{st['bonuses']}</b> (за 30 дней: {st['bonuses_30']})\n"
        f"• выдано дней: <b>{st['days']}</b>\n\n"
        "<i>Подтвердившие номер — все, кто делился им в боте, в том числе при пробном периоде.</i>"
    )


def _phone_bonus_admin_kb() -> InlineKeyboardMarkup:
    cur = phone_bonus_setting()
    buttons = [InlineKeyboardButton(text=("✅ " if n == cur else "") + (f"{n} дн." if n else "Выкл"),
                                    callback_data=f"adm_pb_set:{n}") for n in PHONE_BONUS_CHOICES]
    return InlineKeyboardMarkup(inline_keyboard=[
        buttons[:4], buttons[4:],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_marketing"),
         InlineKeyboardButton(text="🈴 На главную", callback_data="start")],
    ])


@router.callback_query(F.data == 'admin_phone_bonus')
async def admin_phone_bonus(callback: CallbackQuery, state: FSMContext):
    from bot.utils.admin import is_admin
    if is_admin(callback.from_user.id) and not phone_bonus_licensed():
        await callback.answer("Бонус за номер входит в «🎁 Бонусные дни» — доступно в полном тарифе", show_alert=True)
        return
    from bot.utils.text import safe_edit_or_send
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.clear()
    await safe_edit_or_send(callback.message, _phone_bonus_admin_text(), reply_markup=_phone_bonus_admin_kb())
    await callback.answer()


@router.callback_query(F.data.startswith('adm_pb_set:'))
async def admin_phone_bonus_set(callback: CallbackQuery):
    from bot.utils.admin import is_admin
    if is_admin(callback.from_user.id) and not phone_bonus_licensed():
        await callback.answer("Бонус за номер входит в «🎁 Бонусные дни» — доступно в полном тарифе", show_alert=True)
        return
    from bot.utils.text import safe_edit_or_send
    from database.requests import set_setting
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        days = int(callback.data.split(':', 1)[1])
    except ValueError:
        await callback.answer()
        return
    if days not in PHONE_BONUS_CHOICES:
        await callback.answer()
        return
    set_setting('phone_bonus_days', str(days))
    await safe_edit_or_send(callback.message, _phone_bonus_admin_text(), reply_markup=_phone_bonus_admin_kb())
    await callback.answer("Выключено" if not days else f"Бонус: +{days} дн.")


async def _grant_phone_bonus(telegram_id: int) -> str:
    """Начисляет бонус за номер один раз. Возвращает строку для сообщения клиенту (или пустую)."""
    days = phone_bonus_days()
    if not days or get_setting(f'phone_bonus_given_{telegram_id}', ''):
        return ''
    from database.requests import get_user_internal_id, set_setting
    from bot.services.rewards import grant_days_to_first_active_key
    user_id = get_user_internal_id(telegram_id)
    if not user_id:
        return ''
    try:
        result = await grant_days_to_first_active_key(
            user_id, days, source='phone_bonus', reason='phone_verified',
            reference_type='phone_bonus', reference_id=str(telegram_id),
        )
    except Exception as e:  # noqa: BLE001
        logger.error('Бонус за номер: ошибка начисления %s: %s', telegram_id, e)
        return ''
    if result.get('ok'):
        set_setting(f'phone_bonus_given_{telegram_id}', '1')
        return f"\n\n🎁 <b>+{days} дн. к подписке начислено!</b>"
    if result.get('reason') == 'no_active_key':
        return f"\n\nℹ️ Бонус +{days} дн. добавляется к активной подписке — сейчас её нет."
    return ''


@router.message(PhoneLinking.waiting_for_contact, F.contact.as_('contact'))
async def handle_phone_linking_contact(message: Message, state: FSMContext, contact):
    """Принимает контакт для отдельной привязки телефона (не связанной
    с получением пробного периода) — предлагается после генерации кода
    входа на сайт. Используется тот же общий реестр, что и для пробника
    (trial_verified_phones), поэтому вход по телефону на сайте сразу
    узнает этого пользователя."""
    from aiogram.types import ReplyKeyboardRemove

    if contact.user_id != message.from_user.id:
        await message.answer("❌ Это не твой собственный номер телефона. Поделись именно своим контактом.")
        return

    from bot.services.trial_phone_registry import link_phone, has_telegram_id_linked_phone

    already_linked = has_telegram_id_linked_phone(message.from_user.id)
    linked = link_phone(contact.phone_number, message.from_user.id)
    await state.clear()
    if not linked:
        await message.answer(
            "ℹ️ Этот номер телефона уже привязан к другому аккаунту — обратись в поддержку, если это ошибка.",
            reply_markup=ReplyKeyboardRemove(),
        )
        return
    bonus = await _grant_phone_bonus(message.from_user.id) if not already_linked else ''
    await message.answer(
        "✅ Номер привязан! Теперь для входа на сайт можно использовать номер телефона "
        "вместо кода из бота — на странице входа выбери «Войти по номеру телефона»." + bonus,
        parse_mode='HTML',
        reply_markup=ReplyKeyboardRemove(),
    )


@router.message(PhoneLinking.waiting_for_contact, F.text == 'Не сейчас')
async def handle_phone_linking_skip(message: Message, state: FSMContext):
    from aiogram.types import ReplyKeyboardRemove
    await state.clear()
    await message.answer("Хорошо, можно привязать номер позже — просто ещё раз нажми «Код для входа на сайт».", reply_markup=ReplyKeyboardRemove())

async def show_key_details(telegram_id: int, key_id: int, message, is_callback: bool = True, prepend_text: str=''):
    """General logic for displaying key details."""
    from database.requests import get_key_details_for_user, get_key_payments_history, is_key_active, is_traffic_exhausted
    from bot.services.vpn_api import format_traffic
    from bot.utils.key_pages import build_key_details_replacements
    from bot.utils.page_renderer import render_page
    import logging
    logger = logging.getLogger(__name__)
    key = get_key_details_for_user(key_id, telegram_id)
    if not key:
        await render_key_status_page(
            message,
            title_html='❌ <b>Ключ не найден</b>',
            body_text='Ключ не найден или вы не являетесь его владельцем.',
            force_new=not is_callback,
        )
        return
    traffic_exhausted = is_traffic_exhausted(key)
    key_active = is_key_active(key)
    if traffic_exhausted:
        status = '🔴 Трафик исчерпан'
    elif key_active:
        status = '🟢 Активен'
    else:
        status = '🔴 Истёк'
    inbound_name = '—'
    protocol = '—'
    is_unconfigured = not key.get('server_id')
    traffic_used = key.get('traffic_used', 0) or 0
    traffic_limit = key.get('traffic_limit', 0) or 0
    if is_unconfigured:
        traffic_info = '⚠️ Требует настройки'
    elif traffic_limit > 0:
        used_str = format_traffic(traffic_used)
        limit_str = format_traffic(traffic_limit)
        percent = traffic_used / traffic_limit * 100 if traffic_limit > 0 else 0
        traffic_info = f'{used_str} из {limit_str} ({percent:.1f}%)'
    elif traffic_used > 0:
        traffic_info = f'{format_traffic(traffic_used)} (безлимит)'
    else:
        traffic_info = 'Безлимит'
    if key.get('sub_id'):
        # Subscription: one key covers all inbound servers at once
        inbound_name = 'Все протоколы'
        protocol = 'SUBSCRIPTION'
    elif key.get('server_active') and key.get('panel_email'):
        try:
            from bot.services.vpn_api import get_client
            client = await get_client(key['server_id'])
            stats = await client.get_client_stats(key['panel_email'])
            if stats:
                protocol = stats.get('protocol', 'vless').upper()
                inbound_name = stats.get('remark', 'VPN') or 'VPN'
        except Exception as e:
            logger.warning(f'Ошибка получения протокола: {e}')
    payments = get_key_payments_history(key_id)
    phone_masked = ''
    try:
        from database.requests import get_site_account_by_telegram_id as _ga
        _p = (_ga(telegram_id) or {}).get('phone') or ''
        if _p.startswith('+7') and len(_p) == 12:
            phone_masked = '+7 ••• •••-' + _p[-4:-2] + '-' + _p[-2:]
        elif len(_p) >= 8:
            phone_masked = '••• ' + _p[-4:]
    except Exception:
        pass

    replacements = build_key_details_replacements(
        key,
        payments,
        status=status,
        traffic_info=traffic_info,
        inbound_name=inbound_name,
        protocol=protocol,
        prepend_html=prepend_text,
        phone_masked=phone_masked,
    )
    back_to_main = _KEY_BACK_TO_MAIN.get(int(telegram_id)) == int(key_id)
    nav_visibility = None
    nav_append = None
    if back_to_main:
        nav_visibility = {'btn_my_keys': False, 'btn_back_main': False}
        # «Назад» тут тоже вёл бы на главную — две одинаковые кнопки не нужны (v1.347)
        nav_append = [[InlineKeyboardButton(text='🈴 На главную', callback_data='start')]]
    rich_html = None
    try:
        from bot.services import client_cabinet as _cab
        if _cab.enabled() and not prepend_text:
            from bot.services.rich_screens import key_details_html
            rich_html = key_details_html(key, status, traffic_info, inbound_name, protocol, payments)
    except Exception as e:  # noqa: BLE001
        logger.debug('Новый вид карточки ключа: %s', e)
    if rich_html and phone_masked:
        rich_html += "\n<b>📱 Телефон:</b> " + phone_masked
    await render_page(
        message,
        page_key='key_details',
        rich_html=rich_html,
        visibility=nav_visibility,
        append_buttons=nav_append,
        context={
            'telegram_id': telegram_id,
            'key_id': key_id,
            'key_active': key_active,
            'is_unconfigured': is_unconfigured,
            'traffic_exhausted': traffic_exhausted,
            'renew_highlight': _renew_needed(key),
            'has_sub_id': bool(key.get('sub_id')),
            'has_panel_email': bool(key.get('panel_email')),
        },
        text_replacements=replacements,
        force_new=not is_callback,
        # «Назад» и «На главную» — всегда последней строкой, ниже
        # «Устройства» и любых других добавляемых кнопок, независимо от
        # того, в каком порядке админ расставил кнопки в редакторе страниц.
        bottom_button_ids={'btn_my_keys', 'btn_back_main'},
    )

def _renew_needed(key) -> bool:
    try:
        from bot.services.renew_hint import needs_renew
        return needs_renew(key.get('expires_at'))
    except Exception:
        return False


@router.callback_query(F.data.startswith('key_delete:'))
@regular_panel_operation
async def key_delete_handler(callback: CallbackQuery):
    """Removing an expired key by the user."""
    key_id = int(callback.data.split(':')[1])
    telegram_id = callback.fromuser.id if hasattr(callback, 'fromuser') else callback.from_user.id
    from database.requests import get_key_details_for_user, delete_vpn_key
    from bot.services.vpn_api import get_client
    import logging
    logger = logging.getLogger(__name__)
    key = get_key_details_for_user(key_id, telegram_id)
    if not key:
        await callback.answer('❌ Ключ не найден или вы не являетесь его владельцем.', show_alert=True)
        return
    if key['is_active']:
        await callback.answer('❌ Активные ключи нельзя удалить.', show_alert=True)
        return
    if key.get('server_id') and key.get('panel_email'):
        try:
            client = await get_client(key['server_id'])
            if key.get('sub_id'):
                # Subscription: delete all clients with this email on the server
                deleted = await client.delete_clients_by_email_on_server(key['panel_email'])
                logger.info(
                    f"Subscription-ключ {key_id}: удалено {deleted} клиентов "
                    f"с email {key['panel_email']} с сервера 3X-UI"
                )
            elif key.get('panel_inbound_id') and key.get('client_uuid'):
                await client.delete_client(key['panel_inbound_id'], key['client_uuid'])
                logger.info(f"Клиент {key.get('panel_email', 'unknown')} удален с сервера 3X-UI")
        except Exception as e:
            logger.warning(f"Не удалось удалить клиента {key.get('panel_email', 'unknown')} с сервера 3X-UI: {e}")
    success = delete_vpn_key(key_id)
    if success:
        await callback.answer(f"✅ Ключ {key['display_name']} успешно удален.", show_alert=True)
        await show_my_keys(telegram_id, callback)
    else:
        await callback.answer('❌ Ошибка при удалении ключа из БД.', show_alert=True)

@router.callback_query(F.data.startswith('key:'))
async def key_details_handler(callback: CallbackQuery):
    """Detailed information about the key with improved statistics."""
    parts = callback.data.split(':')
    key_id = int(parts[1])
    telegram_id = callback.from_user.id
    if len(parts) > 2 and parts[2] == 'm':
        _KEY_BACK_TO_MAIN[telegram_id] = key_id
    await show_key_details(telegram_id, key_id, callback.message)
    await callback.answer()

def _build_devices_message(key_id: int, key_name: str, result: dict) -> tuple:
    """Собирает текст и клавиатуру экрана «Устройства» из результата
    device_management.get_devices_for_key. Возвращает (text, keyboard)."""
    from bot.services.device_management import format_device_line
    from bot.utils.text import escape_html

    max_devices = result.get('max_devices') or '—'
    devices = result.get('devices') or []
    limit_type = result.get('limit_type')

    lines = [
        f"📱 <b>Устройства ключа «{escape_html(key_name)}»</b>\n",
        f"Подключено: {result['current_count']} из {max_devices}",
    ]
    if limit_type != 'hwid':
        lines.append("ℹ️ Режим ограничения — по IP: тип/модель устройства панель не хранит, "
                      "отключить можно только все устройства сразу.")
    lines.append("")

    if not devices:
        lines.append("Сейчас не подключено ни одного устройства.")
    else:
        for i, d in enumerate(devices):
            lines.append(escape_html(format_device_line(d, i + 1)))

    builder = InlineKeyboardMarkup(inline_keyboard=[])
    rows = []
    if limit_type == 'hwid':
        for i, d in enumerate(devices):
            if d.get('device_id') is None:
                continue
            label = d.get('model') or d.get('os') or f'Устройство {i + 1}'
            rows.append([InlineKeyboardButton(
                text=f'❌ Отключить «{label}»'[:64],
                callback_data=f'key_device_disconnect:{key_id}:{d["device_id"]}',
            )])
    rows.append([InlineKeyboardButton(text='🔄 Обновить', callback_data=f'key_devices:{key_id}')])
    rows.append([InlineKeyboardButton(text='⬅️ Назад', callback_data=f'key:{key_id}'), InlineKeyboardButton(text='🈴 На главную', callback_data='start')])
    builder.inline_keyboard = rows

    return "\n".join(lines), builder


async def _render_devices_screen(callback: CallbackQuery, key_id: int) -> None:
    """Рисует/обновляет экран «Устройства» поверх уже отвеченного callback
    (сам callback.answer НЕ вызывает — это забота вызывающего хендлера,
    чтобы не пытаться ответить на один и тот же callback дважды)."""
    telegram_id = callback.from_user.id

    from database.requests import get_key_details_for_user
    key = get_key_details_for_user(key_id, telegram_id)
    if not key:
        await callback.message.edit_text("❌ Ключ не найден или вы не являетесь его владельцем.")
        return
    if not key.get('panel_email'):
        await callback.message.edit_text(
            "Ключ ещё не настроен на сервере.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text='⬅️ Назад', callback_data=f'key:{key_id}'),
                InlineKeyboardButton(text='🈴 На главную', callback_data='start')
            ]]),
        )
        return

    from bot.services.device_management import get_devices_for_key, DeviceManagementError

    key_name = key.get('display_name') or f"ключ #{key_id}"
    try:
        result = await get_devices_for_key(key)
    except DeviceManagementError as e:
        await callback.message.edit_text(
            f"❌ {e}",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text='⬅️ Назад', callback_data=f'key:{key_id}'),
                InlineKeyboardButton(text='🈴 На главную', callback_data='start')
            ]]),
        )
        return
    except Exception as e:
        logger.warning(f"Ошибка получения списка устройств ключа {key_id}: {e}")
        await callback.message.edit_text(
            "Не удалось получить список устройств. Попробуйте ещё раз чуть позже.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text='🔄 Обновить', callback_data=f'key_devices:{key_id}'),
            ], [
                InlineKeyboardButton(text='⬅️ Назад', callback_data=f'key:{key_id}'),
                InlineKeyboardButton(text='🈴 На главную', callback_data='start'),
            ]]),
        )
        return

    text, keyboard = _build_devices_message(key_id, key_name, result)
    await callback.message.edit_text(text, parse_mode='HTML', reply_markup=keyboard)


@router.callback_query(F.data.startswith('key_devices:'))
async def key_devices_handler(callback: CallbackQuery):
    """Список подключённых устройств ключа (тип/модель в режиме HWID, или
    список IP в режиме IP) с кнопками точечного отключения."""
    key_id = int(callback.data.split(':')[1])
    await callback.answer('Проверяю устройства…')
    await _render_devices_screen(callback, key_id)


@router.callback_query(F.data.startswith('key_device_disconnect:'))
async def key_device_disconnect_handler(callback: CallbackQuery):
    """Отключает одно конкретное устройство (только режим HWID)."""
    parts = callback.data.split(':')
    key_id = int(parts[1])
    device_id = int(parts[2])
    telegram_id = callback.from_user.id

    from database.requests import get_key_details_for_user
    key = get_key_details_for_user(key_id, telegram_id)
    if not key:
        await callback.answer('❌ Ключ не найден или вы не являетесь его владельцем.', show_alert=True)
        return

    from bot.services.device_management import disconnect_device as _disconnect_device

    outcome = await _disconnect_device(key, device_id)
    if not outcome.get('ok'):
        await callback.answer(outcome.get('message') or 'Не удалось отключить устройство.', show_alert=True)
        return

    await callback.answer('✅ Устройство отключено')
    await _render_devices_screen(callback, key_id)


@router.callback_query(F.data.startswith('key_show:'))
async def key_show_handler(callback: CallbackQuery):
    """Show copy key (with QR and JSON)."""
    from database.requests import get_key_details_for_user
    from bot.utils.key_sender import build_key_delivery_target, send_key_with_qr
    key_id = int(callback.data.split(':')[1])
    telegram_id = callback.from_user.id
    key = get_key_details_for_user(key_id, telegram_id)
    if not key:
        await callback.answer('❌ Ключ не найден или вы не являетесь его владельцем.', show_alert=True)
        return
    if not key['client_uuid']:
        from bot.utils.page_renderer import render_page

        await render_page(callback, page_key='key_show_unconfigured')
        await callback.answer()
        return
    # v1.312: без промежуточного экрана «⏳ Получение данных ключа» — карточка сразу
    # сменяется на QR (раньше экран мигал: карточка → статус → удаление → QR внизу)
    await send_key_with_qr(callback, key)
    await callback.answer()


async def show_renew_payment_page(callback: CallbackQuery, key: dict, key_id: int, force_new: bool = False):
    """Shows the page for selecting a payment method for key renewal from pages."""
    from bot.utils.action_registry import SYSTEM_BUTTONS
    from bot.utils.page_renderer import render_page

    telegram_id = callback.from_user.id
    context = {
        'key_id': key_id,
        'telegram_id': telegram_id,
    }
    payment_button_ids = (
        'btn_renew_pay_crypto',
        'btn_renew_pay_stars',
        'btn_renew_pay_cards',
        'btn_renew_pay_qr',
        'btn_renew_pay_wata',
        'btn_renew_pay_platega',
        'btn_renew_pay_cardlink',
        'btn_renew_pay_demo',
        'btn_renew_pay_balance',
    )
    has_payment_method = any(
        SYSTEM_BUTTONS[button_id](context) is not None
        for button_id in payment_button_ids
    )
    if not has_payment_method:
        try:
            from bot.utils.payment_provider_registry import list_payment_providers

            has_payment_method = bool(list_payment_providers(enabled_only=True, context=context))
        except Exception:
            has_payment_method = False

    if not has_payment_method:
        await render_page(
            callback,
            page_key='renew_payment_unavailable',
            context=context,
            force_new=force_new,
        )
        return

    key_name = escape_html(key.get('display_name') or 'VPN-ключ')
    text_replacements = {
        '%key_name%': key_name,
        '%ключ_имя%': key_name,
    }

    await render_page(
        callback,
        page_key='renew_payment',
        context=context,
        text_replacements=text_replacements,
        force_new=force_new,
    )


@router.callback_query(F.data.startswith('key_renew:'))
async def key_renew_select_payment(callback: CallbackQuery):
    """Selecting a payment method for renewal (immediately, without tariff)."""
    from database.requests import get_key_details_for_user
    key_id = int(callback.data.split(':')[1])
    telegram_id = callback.from_user.id
    key = get_key_details_for_user(key_id, telegram_id)
    if not key:
        await callback.answer('❌ Ключ не найден или вы не являетесь его владельцем.', show_alert=True)
        return
    await show_renew_payment_page(callback, key, key_id)
    await callback.answer()

@router.callback_query(F.data.startswith('key_replace:'))
async def key_replace_start_handler(callback: CallbackQuery, state: FSMContext):
    """Beginning of the key replacement procedure."""
    from database.requests import get_key_details_for_user, get_active_servers, is_traffic_exhausted
    from bot.keyboards.user import replace_server_list_kb
    from bot.utils.key_pages import build_replace_server_select_data, keyboard_rows
    from bot.utils.groups import get_servers_for_key
    from bot.utils.page_renderer import render_page
    key_id = int(callback.data.split(':')[1])
    telegram_id = callback.from_user.id
    key = get_key_details_for_user(key_id, telegram_id)
    if not key:
        await callback.answer('❌ Ключ не найден или вы не являетесь его владельцем.', show_alert=True)
        return
    if not key['is_active']:
        await callback.answer('⏳ Срок действия ключа истёк.\nПродлите его перед заменой.', show_alert=True)
        return
    if is_traffic_exhausted(key):
        await callback.answer('📊 Трафик закончился.\nПродлите ключ перед заменой.', show_alert=True)
        return
    tariff_id = key.get('tariff_id')
    servers = get_servers_for_key(tariff_id) if tariff_id else get_active_servers()
    if not servers:
        await callback.answer('❌ Нет доступных серверов', show_alert=True)
        return
    await state.set_state(ReplaceKey.users_server)
    await state.update_data(replace_key_id=key_id)
    screen_data = build_replace_server_select_data()
    await render_page(
        callback,
        page_key='key_replace_server_select',
        text_replacements={
            '%screen_data%': screen_data,
            '%экран_данные%': screen_data,
        },
        prepend_buttons=keyboard_rows(replace_server_list_kb(servers, key_id)),
    )
    await callback.answer()

@router.callback_query(ReplaceKey.users_server, F.data.startswith('replace_server:'))
async def key_replace_server_handler(callback: CallbackQuery, state: FSMContext):
    """Selecting a server to replace."""
    from database.requests import get_server_by_id, get_key_details_for_user
    from bot.services.vpn_api import (
        get_client,
        get_client_subscription_inbounds,
        VPNAPIError,
        is_subscription_mode,
    )
    from bot.keyboards.user import replace_inbound_list_kb, replace_confirm_kb
    from bot.utils.key_pages import build_replace_confirm_data, build_server_screen_data, keyboard_rows
    from bot.utils.page_renderer import render_page
    server_id = int(callback.data.split(':')[1])
    server = get_server_by_id(server_id)
    if not server:
        await callback.answer('Сервер не найден', show_alert=True)
        return
    await state.update_data(replace_server_id=server_id)

    # Subscription mode: skip the inbound selection - confirmation immediately
    if is_subscription_mode():
        data = await state.get_data()
        key_id = data.get('replace_key_id')
        key = get_key_details_for_user(key_id, callback.from_user.id)
        if not key:
            await callback.answer('❌ Ключ не найден', show_alert=True)
            return
        # Minimum server test (we will receive inbounds later during execution)
        try:
            client = await get_client(server_id)
            inbounds = await get_client_subscription_inbounds(client)
            if not inbounds:
                await callback.answer('❌ На сервере нет доступных протоколов', show_alert=True)
                return
        except VPNAPIError as e:
            await callback.answer(f'❌ Ошибка подключения: {e}', show_alert=True)
            return
        await state.set_state(ReplaceKey.confirm)
        await state.update_data(replace_inbound_id=None)
        replace_data = build_replace_confirm_data(
            key,
            server,
            subscription_mode=True,
        )
        await render_page(
            callback,
            page_key='key_replace_confirm',
            text_replacements={
                '%key_replace_data%': replace_data,
                '%замена_ключа_данные%': replace_data,
            },
            prepend_buttons=keyboard_rows(replace_confirm_kb(key_id)),
        )
        await callback.answer()
        return

    try:
        client = await get_client(server_id)
        inbounds = await client.get_inbounds()
        _key = get_key_details_for_user((await state.get_data()).get('replace_key_id'), callback.from_user.id)
        inbounds = filter_inbounds_for_tariff_id(inbounds, _key.get('tariff_id') if _key else None)
        if not inbounds:
            await callback.answer('❌ На сервере нет доступных протоколов', show_alert=True)
            return
        data = await state.get_data()
        key_id = data.get('replace_key_id')
        await state.set_state(ReplaceKey.users_inbound)
        screen_data = build_server_screen_data(server)
        await render_page(
            callback,
            page_key='key_replace_inbound_select',
            text_replacements={
                '%screen_data%': screen_data,
                '%экран_данные%': screen_data,
            },
            prepend_buttons=keyboard_rows(replace_inbound_list_kb(inbounds, key_id)),
        )
    except VPNAPIError as e:
        await callback.answer(f'❌ Ошибка подключения: {e}', show_alert=True)
        return
    await callback.answer()

@router.callback_query(ReplaceKey.users_inbound, F.data.startswith('replace_inbound:'))
async def key_replace_inbound_handler(callback: CallbackQuery, state: FSMContext):
    """Select inbound and confirm."""
    from database.requests import get_server_by_id, get_key_details_for_user
    from bot.keyboards.user import replace_confirm_kb
    from bot.utils.key_pages import build_replace_confirm_data, keyboard_rows
    from bot.utils.page_renderer import render_page
    inbound_id = int(callback.data.split(':')[1])
    await state.update_data(replace_inbound_id=inbound_id)
    data = await state.get_data()
    key_id = data.get('replace_key_id')
    server_id = data.get('replace_server_id')
    key = get_key_details_for_user(key_id, callback.from_user.id)
    server = get_server_by_id(server_id)
    await state.set_state(ReplaceKey.confirm)
    replace_data = build_replace_confirm_data(
        key,
        server,
        subscription_mode=False,
    )
    await render_page(
        callback,
        page_key='key_replace_confirm',
        text_replacements={
            '%key_replace_data%': replace_data,
            '%замена_ключа_данные%': replace_data,
        },
        prepend_buttons=keyboard_rows(replace_confirm_kb(key_id)),
    )
    await callback.answer()

@router.callback_query(ReplaceKey.confirm, F.data == 'replace_confirm')
@regular_panel_operation
async def key_replace_execute(callback: CallbackQuery, state: FSMContext):
    """Performing a key replacement."""
    from database.requests import get_key_details_for_user, get_server_by_id, update_key_traffic, update_vpn_key_connection
    from bot.services.vpn_api import (
        calculate_panel_total_for_key,
        get_client,
        get_client_subscription_inbounds,
        get_key_traffic_snapshot,
        VPNAPIError,
        is_subscription_mode,
    )
    from bot.handlers.admin.users_keys import generate_unique_email
    from bot.utils.key_sender import build_key_delivery_target, send_key_with_qr
    import uuid as _uuid
    data = await state.get_data()
    key_id = data.get('replace_key_id')
    new_server_id = data.get('replace_server_id')
    new_inbound_id = data.get('replace_inbound_id')  # None in subscription
    telegram_id = callback.from_user.id
    current_key = get_key_details_for_user(key_id, telegram_id)
    new_server_data = get_server_by_id(new_server_id)
    if not current_key or not new_server_data:
        await callback.answer('❌ Ошибка данных', show_alert=True)
        return
    # v1.293: срок и трафик проверяются и в момент замены (подтверждение могло ждать долго)
    from database.requests import is_traffic_exhausted as _traffic_out
    if not current_key.get('is_active'):
        await callback.answer('⏳ Срок действия ключа истёк.\nПродлите его перед заменой.', show_alert=True)
        return
    if _traffic_out(current_key):
        await callback.answer('📊 Трафик закончился.\nПродлите ключ перед заменой.', show_alert=True)
        return
    # v1.293: двойное нажатие не создаёт второй комплект клиентов на панели
    import asyncio as _asyncio
    _lock = _REPLACE_LOCKS.setdefault(int(key_id), _asyncio.Lock())
    if _lock.locked():
        await callback.answer('⏳ Замена уже выполняется, подождите…')
        return
    try:
        async with _lock:
            await _key_replace_execute_locked(callback, state, key_id, new_server_id, new_inbound_id, current_key, new_server_data)
    finally:
        if not _lock.locked():
            _REPLACE_LOCKS.pop(int(key_id), None)


_REPLACE_LOCKS: dict = {}


async def _key_replace_execute_locked(callback, state, key_id, new_server_id, new_inbound_id, current_key, new_server_data):
    from database.requests import get_key_details_for_user, update_key_traffic, update_vpn_key_connection
    from bot.services.vpn_api import (
        calculate_panel_total_for_key,
        get_client,
        get_client_subscription_inbounds,
        get_key_traffic_snapshot,
        VPNAPIError,
        is_subscription_mode,
    )
    from bot.handlers.admin.users_keys import generate_unique_email
    from bot.utils.key_sender import build_key_delivery_target, send_key_with_qr
    import uuid as _uuid
    telegram_id = callback.from_user.id
    if not (await state.get_data()).get('replace_key_id'):
        return
    delivery_target = callback
    status_message = await render_key_status_page(
        callback,
        title_html='⏳ <b>Выполняется замена ключа</b>',
        body_html='',
    )
    delivery_target = build_key_delivery_target(callback, status_message)

    subscription_mode = is_subscription_mode()
    old_had_sub = bool(current_key.get('sub_id'))
    is_same_server = current_key.get('server_id') == new_server_id

    try:
        traffic_limit = current_key.get('traffic_limit', 0) or 0
        traffic_used = current_key.get('traffic_used', 0) or 0
        old_client = None

        # === 1. Recording current traffic from the old client ===
        if current_key.get('server_id') and current_key.get('server_active') and current_key.get('panel_email'):
            old_client = await get_client(current_key['server_id'])
            if traffic_limit > 0:
                try:
                    if old_had_sub:
                        old_inbounds = await get_client_subscription_inbounds(old_client)
                    else:
                        old_inbounds = await old_client.get_inbounds()
                    snapshot = await get_key_traffic_snapshot(old_client, current_key, old_inbounds)
                    if not snapshot:
                        raise VPNAPIError('панель не вернула счётчики трафика старого ключа')
                    traffic_used = snapshot['traffic_used']
                    update_key_traffic(key_id, traffic_used)
                    current_key['traffic_used'] = traffic_used
                    logger.info(
                        f"Перед заменой ключа {key_id} зафиксирован трафик: "
                        f"{traffic_used / 1024 ** 3:.1f} ГБ"
                    )
                except Exception as e:
                    raise VPNAPIError(
                        f'Не удалось обновить трафик старого ключа перед заменой: {e}'
                    )

        if traffic_limit > 0 and traffic_used >= traffic_limit:
            await render_key_status_page(
                delivery_target,
                title_html='📊 <b>Трафик закончился</b>',
                body_text='Продлите ключ, чтобы снова получить доступ к замене.',
            )
            return

        # === 2. Delete old ===
        if current_key.get('server_id') and current_key.get('server_active') and current_key.get('panel_email'):
            try:
                if old_client is None:
                    old_client = await get_client(current_key['server_id'])
                if old_had_sub or subscription_mode:
                    # We delete all clients with this email on the old server
                    deleted = await old_client.delete_clients_by_email_on_server(current_key['panel_email'])
                    logger.info(
                        f"Старый ключ {key_id}: удалено {deleted} клиентов с email "
                        f"{current_key['panel_email']} на сервере {current_key['server_id']}"
                    )
                else:
                    await old_client.delete_client(current_key['panel_inbound_id'], current_key['client_uuid'])
                    logger.info(f"Старый ключ {key_id} успешно удалён (uuid: {current_key['client_uuid']})")
            except Exception as e:
                error_msg = str(e)
                logger.warning(f'Ошибка удаления старого ключа {key_id}: {error_msg}')
                if is_same_server and not (old_had_sub or subscription_mode):
                    if 'not found' in error_msg.lower() or 'не найден' in error_msg.lower() or 'no client remained' in error_msg.lower():
                        logger.info('Ключ не найден на сервере, считаем удаленным.')
                    else:
                        raise VPNAPIError(f'Не удалось удалить старый ключ: {error_msg}. Замена отменена во избежание дублей.')
                # v1.293: старый сервер недоступен — удалим старого клиента позже,
                # иначе после возврата сервера у клиента будет второй рабочий доступ
                try:
                    from bot.services.deferred_panel_delete import schedule_deferred_delete
                    schedule_deferred_delete(
                        server_id=current_key['server_id'],
                        panel_email=current_key['panel_email'],
                        by_email=bool(old_had_sub or subscription_mode),
                        inbound_id=current_key.get('panel_inbound_id'),
                        client_uuid=current_key.get('client_uuid'),
                        key_id=key_id,
                    )
                except Exception as defer_err:
                    logger.error(f'Не удалось запланировать удаление старого ключа {key_id}: {defer_err}')

        # === 3. Counting balances ===
        new_client = await get_client(new_server_id)
        user_fake_dict = {'telegram_id': telegram_id, 'username': current_key.get('username')}
        new_email = generate_unique_email(user_fake_dict)
        if traffic_limit > 0:
            remaining_bytes = calculate_panel_total_for_key(current_key, 0)
            gb = 1024 ** 3
            limit_gb = int((remaining_bytes + gb - 1) // gb) if remaining_bytes > 0 else 0
        else:
            remaining_bytes = 0
            limit_gb = 0
        expires_at = datetime.fromisoformat(current_key['expires_at'])
        now = datetime.utcnow()  # expires_at хранится в UTC
        delta = expires_at - now
        days_left = delta.days
        if delta.seconds > 0:
            days_left += 1
        if days_left < 1:
            days_left = 1

        limit_ip = 1
        if current_key.get('tariff_id'):
            from database.db_tariffs import get_tariff_by_id
            tariff = get_tariff_by_id(current_key['tariff_id'])
            if tariff:
                limit_ip = tariff.get('max_ips', 1)

        # === 4. Creating a new one ===
        if subscription_mode:
            inbounds = await get_client_subscription_inbounds(new_client)
            inbounds = filter_inbounds_for_tariff_id(inbounds, current_key.get('tariff_id'))
            if not inbounds:
                raise RuntimeError('На сервере нет доступных inbound')
            new_sub_id = _uuid.uuid4().hex
            first_inbound_id = None
            first_uuid = None
            created = 0
            for inb in inbounds:
                try:
                    flow = await new_client.get_inbound_flow(inb['id'])
                    res = await new_client.add_client(
                        inbound_id=inb['id'], email=new_email,
                        total_gb=limit_gb, expire_days=days_left,
                        limit_ip=limit_ip, enable=True, tg_id=str(telegram_id),
                        flow=flow, sub_id=new_sub_id,
                    )
                    if first_inbound_id is None or inb['id'] < first_inbound_id:
                        first_inbound_id = inb['id']
                        first_uuid = res['uuid']
                    created += 1
                except Exception as e:
                    logger.warning(
                        f"replace_execute (subscription): не удалось создать клиента "
                        f"в inbound {inb['id']}: {e}"
                    )
            if not first_uuid or first_inbound_id is None or created == 0:
                raise RuntimeError('Не удалось создать ни одного клиента на новом сервере')
            update_vpn_key_connection(
                key_id=key_id, server_id=new_server_id,
                panel_inbound_id=first_inbound_id, panel_email=new_email,
                client_uuid=first_uuid, sub_id=new_sub_id,
            )
        else:
            flow = await new_client.get_inbound_flow(new_inbound_id)
            res = await new_client.add_client(
                inbound_id=new_inbound_id, email=new_email,
                total_gb=limit_gb, expire_days=days_left,
                limit_ip=limit_ip, enable=True, tg_id=str(telegram_id), flow=flow,
            )
            new_uuid = res['uuid']
            # Clear sub_id (now this is the keys-mode key)
            update_vpn_key_connection(
                key_id=key_id, server_id=new_server_id,
                panel_inbound_id=new_inbound_id, panel_email=new_email,
                client_uuid=new_uuid, sub_id=None,
            )

        # === 5. Traffic transfer ===
        if traffic_limit > 0:
            logger.info(
                f'Перенос трафика ключа {key_id}: остаток {remaining_bytes / 1024 ** 3:.1f} ГБ, '
                f'полный тариф {traffic_limit / 1024 ** 3:.1f} ГБ, '
                f'использовано {traffic_used / 1024 ** 3:.1f} ГБ'
            )
        if subscription_mode:
            from bot.services.vpn_api import sync_key_to_panel_state
            sync_stats = await sync_key_to_panel_state(key_id)
            if not sync_stats.get('ok'):
                logger.warning(f"replace_execute: subscription-ключ {key_id} синхронизирован не полностью: {sync_stats}")

        await state.clear()
        updated_key = get_key_details_for_user(key_id, telegram_id)
        from bot.services.key_lifecycle import emit_key_lifecycle_event_safe

        await emit_key_lifecycle_event_safe(
            'key_replaced',
            {
                'key_id': key_id,
                'user_id': current_key.get('user_id'),
                'telegram_id': telegram_id,
                'old_key': dict(current_key),
                'new_key': dict(updated_key or {}),
                'old_server_id': current_key.get('server_id'),
                'new_server_id': new_server_id,
                'new_inbound_id': new_inbound_id,
                'subscription_mode': subscription_mode,
                'traffic_limit': traffic_limit,
                'traffic_used': traffic_used,
                'remaining_bytes': remaining_bytes,
            },
        )
        await send_key_with_qr(delivery_target, updated_key, is_new=True)
    except Exception as e:
        logger.error(f'Ошибка при замене ключа (user={callback.from_user.id}, key={key_id}): {e}')
        await render_key_status_page(
            delivery_target,
            title_html='❌ <b>Произошла ошибка при замене ключа</b>',
            body_text='Попробуйте позже или обратитесь в поддержку.',
        )

@router.callback_query(F.data.startswith('key_traffic_chart:'))
async def key_traffic_chart_handler(callback: CallbackQuery):
    """Строит и отправляет график дневного расхода трафика по ключу."""
    from database.requests import get_key_details_for_user, get_key_traffic_history
    from bot.utils.traffic_chart import generate_traffic_chart
    from aiogram.types import BufferedInputFile

    key_id = int(callback.data.split(':')[1])
    telegram_id = callback.from_user.id
    key = get_key_details_for_user(key_id, telegram_id)
    if not key:
        await callback.answer('❌ Ключ не найден или вы не являетесь его владельцем.', show_alert=True)
        return

    await callback.answer('📈 Строю график...')
    keyname = key.get('custom_name') or f"Ключ #{key_id}"
    history = get_key_traffic_history(key_id, days=14)
    png_bytes = generate_traffic_chart(history, keyname)

    from aiogram.utils.keyboard import InlineKeyboardBuilder
    back_kb = InlineKeyboardBuilder()
    back_kb.row(InlineKeyboardButton(text='⬅️ Назад', callback_data=f'key:{key_id}'), InlineKeyboardButton(text='🈴 На главную', callback_data='start'))
    await callback.message.answer_photo(
        photo=BufferedInputFile(png_bytes, filename="traffic_chart.png"),
        caption=f"📈 <b>Статистика трафика — {escape_html(str(keyname))}</b>\n\nПоследние 14 дней (данные накапливаются постепенно).",
        parse_mode="HTML",
        reply_markup=back_kb.as_markup(),
    )


@router.callback_query(F.data.startswith('key_auto_renew_toggle:'))
async def key_auto_renew_toggle_handler(callback: CallbackQuery):
    """Переключает автопродление ключа с личного баланса и обновляет карточку."""
    from database.requests import get_key_details_for_user, toggle_key_auto_renew

    key_id = int(callback.data.split(':')[1])
    telegram_id = callback.from_user.id
    key = get_key_details_for_user(key_id, telegram_id)
    if not key:
        await callback.answer('❌ Ключ не найден или вы не являетесь его владельцем.', show_alert=True)
        return

    try:
        new_state = toggle_key_auto_renew(key_id)
    except ValueError:
        await callback.answer('❌ Ключ не найден.', show_alert=True)
        return

    await callback.answer(
        '✅ Автопродление включено' if new_state else '⛔ Автопродление выключено'
    )
    await show_key_details(telegram_id, key_id, callback.message)


@router.callback_query(F.data.startswith('key_rename:'))
async def key_rename_start_handler(callback: CallbackQuery, state: FSMContext):
    """Start renaming the key."""
    from database.requests import get_key_details_for_user
    from bot.keyboards.user import cancel_kb
    from bot.utils.key_pages import build_key_rename_data, keyboard_rows
    from bot.utils.page_renderer import render_page
    key_id = int(callback.data.split(':')[1])
    telegram_id = callback.from_user.id
    key = get_key_details_for_user(key_id, telegram_id)
    if not key:
        await callback.answer('❌ Ключ не найден или вы не являетесь его владельцем.', show_alert=True)
        return
    await state.set_state(RenameKey.waiting_for_name)
    await state.update_data(key_id=key_id)
    key_rename_data = build_key_rename_data(key)
    await render_page(
        callback,
        page_key='key_rename_prompt',
        text_replacements={
            '%key_rename_data%': key_rename_data,
            '%ключ_переименование_данные%': key_rename_data,
        },
        prepend_buttons=keyboard_rows(cancel_kb(cancel_callback=f'key:{key_id}')),
    )
    await callback.answer()

@router.message(RenameKey.waiting_for_name)
async def key_rename_submit_handler(message: Message, state: FSMContext):
    """Processing the entry of a new key name."""
    from database.requests import update_key_custom_name
    from bot.utils.text import get_message_text_for_storage
    data = await state.get_data()
    key_id = data.get('key_id')
    new_name = get_message_text_for_storage(message, 'plain')
    if not key_id:
        await state.clear()
        await render_key_status_page(
            message,
            title_html='❌ <b>Ошибка состояния</b>',
            body_text='Попробуйте снова.',
            force_new=True,
        )
        return
    if len(new_name) > 30:
        await render_key_status_page(
            message,
            title_html='⚠️ <b>Имя слишком длинное</b>',
            body_text='Максимум 30 символов. Попробуйте короче.',
            force_new=True,
        )
        return
    success = update_key_custom_name(key_id, message.from_user.id, new_name)
    if success:
        prepend = f'✅ Ключ переименован в <b>{escape_html(new_name)}</b>'
    else:
        prepend = '❌ Не удалось переименовать ключ.'
    await state.clear()
    await show_key_details(message.from_user.id, key_id, message, is_callback=False, prepend_text=prepend)


async def _get_latest_active_key_with_sub(telegram_id: int):
    """Возвращает последний созданный активный ключ пользователя с sub_id, либо None."""
    from database.db_keys import get_user_keys_for_display
    keys = get_user_keys_for_display(telegram_id)
    candidates = [k for k in keys if k.get('is_active') and k.get('sub_id')]
    if not candidates:
        return None
    candidates.sort(key=lambda k: k.get('id') or 0, reverse=True)
    return candidates[0]


async def _get_specific_active_key_with_sub(telegram_id: int, key_id: int):
    """Возвращает конкретный ключ пользователя (по id) с sub_id, если он
    активен и принадлежит этому telegram_id, либо None."""
    from database.db_keys import get_user_keys_for_display
    keys = get_user_keys_for_display(telegram_id)
    for k in keys:
        if k.get('id') == key_id and k.get('is_active') and k.get('sub_id'):
            return k
    return None


async def _handle_import_deeplink(callback: CallbackQuery, scheme: str, app_name: str, key_id: Optional[int] = None):
    """Формирует и отправляет диплинк для импорта подписки в приложение
    (Happ/INCY/Karing/ECLIPSE VPN).

    Если известно, с карточки какого именно ключа была нажата кнопка
    (key_id — из callback_data вида "import_happ:{key_id}"), используется
    СТРОГО этот ключ, а не «последний активный ключ клиента» — иначе при
    нескольких ключах импорт с карточки старого ключа мог незаметно
    подставить подписку другого, более нового ключа."""
    from bot.services.license import is_feature_available
    if not is_feature_available("app_import"):
        await callback.answer("Эта функция доступна на вашем тарифе", show_alert=True)
        return

    # Помимо общей лицензионной фичи выше, админ конкретной установки может
    # независимо скрыть кнопку под каждое отдельное приложение (например,
    # оставить Happ и INCY, но выключить Karing) — см.
    # database/db_settings.py, is_cabinet_import_app_enabled().
    from database.requests import is_cabinet_import_app_enabled, CABINET_IMPORT_APPS
    if scheme in CABINET_IMPORT_APPS and not is_cabinet_import_app_enabled(scheme):
        await callback.answer("Импорт в это приложение сейчас отключён администратором", show_alert=True)
        return

    from bot.services.vpn_api import get_public_subscription_url_for_key
    if key_id is not None:
        key = await _get_specific_active_key_with_sub(callback.from_user.id, key_id)
        if not key:
            await callback.answer(
                "У этого ключа нет активной подписки для импорта — возможно, он истёк "
                "или подписка ещё не настроена. Откройте карточку нужного ключа в «🔑 Мои ключи».",
                show_alert=True,
            )
            return
    else:
        key = await _get_latest_active_key_with_sub(callback.from_user.id)
        if not key:
            await callback.answer(
                "У вас нет активного ключа с подпиской для импорта. Сначала оформите подписку.",
                show_alert=True,
            )
            return
    sub_url = await get_public_subscription_url_for_key(key)
    if not sub_url:
        await callback.answer(
            "Не удалось получить ссылку-подписку. Попробуйте позже.",
            show_alert=True,
        )
        return
    from database.requests import get_effective_webapp_url
    webapp_url = get_effective_webapp_url()
    if not webapp_url:
        # Страница /import живёт на сайте — без настроенного домена сайта
        # ссылка на неё была бы нерабочей (см. handle_import в server.py:
        # там она в этом случае всё равно будет отклонена как "чужая").
        await callback.answer(
            "Импорт в приложение по ссылке доступен только если у сервиса "
            "настроен свой сайт. Обратитесь в поддержку.",
            show_alert=True,
        )
        return
    import urllib.parse
    deeplink = f"{webapp_url}/import?scheme={scheme}&url=" + urllib.parse.quote(sub_url, safe='')
    await callback.answer()
    from bot.keyboards.admin_misc import home_button
    rows = [[InlineKeyboardButton(text=f"📥 Открыть в {app_name}", url=deeplink)]]
    note = ""
    # v1.277: для Happ предлагаем и своё приложение (в нём настройки скрыты без
    # ограничений тарифа Happ). Кнопка только если импорт в ECLIPSE VPN разрешён.
    if scheme == "happ":
        eclipse_link = f"{webapp_url}/import?scheme=eclipse&url=" + urllib.parse.quote(sub_url, safe='')
        rows.append([InlineKeyboardButton(text="📱 Открыть в ECLIPSE VPN (наше приложение)", url=eclipse_link)])
        note = "\n\nСвоё приложение ECLIPSE VPN работает без ограничений сторонних клиентов."
    rows.append([home_button()])
    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    await callback.message.answer(
        f"Нажмите на кнопку ниже, чтобы импортировать вашу подписку в {app_name}:{note}",
        reply_markup=markup,
    )


def _parse_import_callback_key_id(callback_data: str, prefix: str) -> Optional[int]:
    """Достаёт key_id из callback_data вида "import_happ:{key_id}", если он
    там есть (кнопка была показана на карточке конкретного ключа)."""
    if not callback_data.startswith(f"{prefix}:"):
        return None
    raw = callback_data[len(prefix) + 1:]
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


@router.callback_query(F.data.startswith("import_pick:"))
async def import_pick_key_handler(callback: CallbackQuery):
    """Выбор ключа для импорта с главной страницы, когда у клиента несколько
    активных ключей. Кнопка каждого ключа ведёт на import_<app>:{key_id} —
    дальше импортируется СТРОГО выбранный ключ."""
    scheme = callback.data.split(":", 1)[1]
    app_names = {"happ": "Happ", "incy": "INCY", "karing": "Karing", "eclipse": "ECLIPSE VPN"}
    if scheme not in app_names:
        await callback.answer("Неизвестное приложение", show_alert=True)
        return
    from bot.utils.action_registry import _import_scheme_allowed
    if not _import_scheme_allowed(scheme):
        await callback.answer("Импорт в это приложение сейчас недоступен", show_alert=True)
        return
    from database.db_keys import get_user_keys_for_display
    keys = [k for k in get_user_keys_for_display(callback.from_user.id) if k.get('is_active') and k.get('sub_id')]
    if not keys:
        await callback.answer("У вас нет активного ключа с подпиской для импорта.", show_alert=True)
        return
    keys.sort(key=lambda k: k.get('id') or 0, reverse=True)
    rows = []
    for k in keys[:20]:
        name = k.get('display_name') or f"Ключ #{k['id']}"
        until = str(k.get('expires_at') or '')[:10]
        label = f"🔑 {name}" + (f" · до {until[8:10]}.{until[5:7]}" if len(until) == 10 else "")
        rows.append([InlineKeyboardButton(text=label[:60], callback_data=f"import_{scheme}:{k['id']}")])
    rows.append([InlineKeyboardButton(text="🈴 На главную", callback_data="start")])
    await callback.answer()
    await callback.message.answer(
        f"Выберите ключ, который нужно импортировать в {app_names[scheme]}:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data == "import_happ")
@router.callback_query(F.data.startswith("import_happ:"))
async def import_happ_handler(callback: CallbackQuery):
    key_id = _parse_import_callback_key_id(callback.data, "import_happ")
    await _handle_import_deeplink(callback, "happ", "Happ", key_id=key_id)


@router.callback_query(F.data == "import_incy")
@router.callback_query(F.data.startswith("import_incy:"))
async def import_incy_handler(callback: CallbackQuery):
    key_id = _parse_import_callback_key_id(callback.data, "import_incy")
    await _handle_import_deeplink(callback, "incy", "INCY", key_id=key_id)


@router.callback_query(F.data == "import_karing")
@router.callback_query(F.data.startswith("import_karing:"))
async def import_karing_handler(callback: CallbackQuery):
    key_id = _parse_import_callback_key_id(callback.data, "import_karing")
    await _handle_import_deeplink(callback, "karing", "Karing", key_id=key_id)


@router.callback_query(F.data == "import_eclipse")
@router.callback_query(F.data.startswith("import_eclipse:"))
async def import_eclipse_handler(callback: CallbackQuery):
    key_id = _parse_import_callback_key_id(callback.data, "import_eclipse")
    await _handle_import_deeplink(callback, "eclipse", "ECLIPSE VPN", key_id=key_id)

# ===== v1.198: экран «Подключения» — все протоколы подписки (в т.ч. AmneziaWG/WireGuard/TUIC)
# Открывается кнопкой «🔌 Подключения» на экране «Показать подписку». Везде есть «Назад» и «На главную».

def _connection_tag(item: dict) -> str:
    import hashlib
    return hashlib.md5((item.get('link') or '').encode('utf-8'), usedforsecurity=False).hexdigest()[:8]


def _clean_connection_name(ib: dict, key: dict, host: str = '') -> str:
    """Название подключения без «-email клиента» и «-хост», которые панель дописывает к имени."""
    from bot.services.connection_probe import strip_name_tails
    panel_email = key.get('panel_email') or ''
    tails = [t for e in ([panel_email] if panel_email else []) for t in (e, f'cdn_{e}')] + ([host] if host else [])
    import re as _re
    name = str(strip_name_tails(ib.get('name'), tails) or '')
    return _re.sub(r'-user_[\w.]+$', '', name).strip()  # запасной вариант, если email ключа не известен


def _conf_caption(item: dict) -> str:
    """Подпись к .conf: для подключения «для роутеров» — шаги для роутера (Keenetic), иначе для приложения."""
    head = f"📎 <b>Конфиг {item['protocol_label']}</b> — файл .conf прикреплён выше, нажмите на него, чтобы скачать\n\n"
    if 'для роутеров' in str(item.get('name') or '').lower():
        return (
            head
            + '<b>Как подключить роутер (Keenetic):</b>\n'
            '1. Веб-интерфейс → «Управление» → «Параметры системы» → «Изменить набор компонентов» → '
            'включите <b>WireGuard VPN</b> и обновите\n'
            '2. «Интернет» → «Другие подключения» → «Загрузить из файла» → выберите этот .conf\n'
            '3. Включите «Использовать для выхода в интернет» и включите подключение\n\n'
            'Чтобы через VPN шли только нужные сервисы (Telegram, Google, Meta и др.), не включайте «выход в интернет» '
            'и загрузите маршруты кнопкой ниже.\n\n'
            'Один файл — одно устройство: на два роутера один и тот же файл не ставьте. '
            'Никому его не пересылайте — в нём ваш личный ключ'
        )
    return (
        head
        + '<b>Как подключиться:</b>\n'
        '1. Установите <b>AmneziaVPN</b> или <b>AmneziaWG</b> (кнопка «Скачать приложение» — в разделе «🛡 AmneziaWG»)\n'
        '2. Нажмите на файл выше → «Открыть в» AmneziaWG\n'
        '   или отсканируйте QR-код ниже\n'
        '3. Один файл — одно устройство. Никому не пересылайте его: в нём ваш личный ключ'
    )


def _connections_nav(key_id: int, back_callback: Optional[str] = None, back_text: str = '⬅️ Назад') -> list:
    """Нижняя строка навигации экранов «Подключения»: назад и на главную."""
    return [
        InlineKeyboardButton(text=back_text, callback_data=back_callback or f'key_show:{key_id}'),
        InlineKeyboardButton(text='🈴 На главную', callback_data='start'),
    ]


async def _load_key_connections(key: dict) -> list:
    from bot.services.vpn_api import get_client
    from bot.utils.inbound_links import build_connection_groups
    client = await get_client(key['server_id'])
    from bot.services.cdn import get_connection_links
    raw = await get_connection_links(client, key['id'], key['sub_id'])
    return build_connection_groups(raw)


@router.callback_query(F.data.startswith('key_protocols:'))
async def key_protocols_handler(callback: CallbackQuery):
    """Список подключений ключа по протоколам; по нажатию — конфиг/ссылка."""
    from bot.services.license import is_feature_available
    from bot.utils.text import safe_edit_or_send
    key_id = int(callback.data.split(':')[1])
    if not is_feature_available('extra_protocols'):
        await callback.answer('🔒 Недоступно на вашем тарифе', show_alert=True)
        return
    from database.requests import get_key_details_for_user
    key = get_key_details_for_user(key_id, callback.from_user.id)
    if not key or not key.get('sub_id') or not key.get('server_id'):
        await callback.answer('Ключ не найден', show_alert=True)
        return
    await callback.answer('Загружаю…')
    nav_only = InlineKeyboardMarkup(inline_keyboard=[_connections_nav(key_id)])
    try:
        groups = await _load_key_connections(key)
    except Exception as e:
        logger.warning(f'Подключения ключа {key_id}: {e}')
        await safe_edit_or_send(
            callback.message,
            '❌ Не удалось получить подключения AmneziaWG. Попробуйте чуть позже.',
            reply_markup=nav_only,
        )
        return
    rows = []
    for group in groups:
        for ib in group['inbounds']:
            if ib.get('protocol_label') != 'AmneziaWG':
                continue  # v1.201: в этом разделе только AmneziaWG
            name = _clean_connection_name(ib, key, group.get('host') or '')
            label = f"📄 {name}" if ib['protocol_label'].lower() in name.lower() else f"📄 {name} — {ib['protocol_label']}"
            rows.append([InlineKeyboardButton(text=label[:60], callback_data=f"key_proto:{key_id}:{_connection_tag(ib)}")])
    if not rows:
        await safe_edit_or_send(
            callback.message,
            '🛡 <b>AmneziaWG</b>\n\nДля этого ключа подключений AmneziaWG пока нет. Попробуйте позже или напишите в поддержку.',
            reply_markup=nav_only,
        )
        return
    # v1.217: одна ссылка на официальную страницу загрузки
    rows.append([InlineKeyboardButton(text='⬇️ Скачать приложение', url='https://amnezia.org/ru/downloads')])
    rows.append(_connections_nav(key_id))
    text = (
        '🛡 <b>AmneziaWG</b>\n\n'
        'Быстрый протокол, который хорошо работает там, где обычный VPN блокируют.\n\n'
        '<b>Как подключиться:</b>\n'
        '1. Установите <b>AmneziaVPN</b> или отдельное приложение <b>AmneziaWG</b> (кнопка «Скачать приложение» ниже)\n'
        '2. Нажмите кнопку с подключением ниже — бот пришлёт файл .conf и QR-код\n'
        '3. Импорт в приложении:\n'
        '   • <b>AmneziaVPN</b> — «+» → «Вставить» ключ или «Сканировать QR-код»\n'
        '   • <b>AmneziaWG</b> на Android — «+» → «Импорт из файла или архива»\n'
        '   • <b>AmneziaWG</b> на iPhone — нажмите на файл → «Поделиться» → AmneziaWG '
        '(на iPhone и Mac приложение ищите в App Store по названию «AmneziaWG»)\n'
        '   • <b>Windows / macOS</b> — «Добавить туннель» и выберите файл .conf\n'
        '4. Включите туннель\n\n'
        '⚠️ <b>Один файл — одно устройство.</b> Если поставить его на два устройства сразу, '
        'соединения будут мешать друг другу — для второго устройства создайте отдельный ключ.\n'
        '🔒 Файл содержит ваш личный ключ — никому его не пересылайте.\n\n'
        '<b>Выберите подключение:</b>'
    )
    await safe_edit_or_send(callback.message, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


def _brand_conf_filename(key: dict, key_id: int, fallback: str) -> str:
    """v1.217: имя .conf — «<Бренд>-<название ключа>.conf». Ошибка — прежнее имя."""
    import re as _re
    try:
        from database.requests import get_effective_brand_name
        def _clean(text: str, limit: int) -> str:
            return _re.sub(r"[^\w.-]+", "_", (text or "").strip(), flags=_re.UNICODE).strip("._-")[:limit]
        brand = _clean(get_effective_brand_name(), 40)
        name = _clean(key.get('custom_name') or '', 40) or f"Key-{key_id}"
        return f"{brand}-{name}.conf" if brand else fallback
    except Exception:
        return fallback


@router.callback_query(F.data.startswith('key_routes_bat:'))
async def key_routes_bat_handler(callback: CallbackQuery):
    """Присылает файл маршрутов для Keenetic (.bat): через VPN идут только перечисленные подсети."""
    import os
    from aiogram.types import BufferedInputFile
    from bot.services.license import is_feature_available
    from bot.utils.git_utils import get_project_root
    if not is_feature_available('extra_protocols'):
        await callback.answer('🔒 Недоступно на вашем тарифе', show_alert=True)
        return
    path = os.path.join(get_project_root(), 'assets', 'keenetic-vpn-routes.bat')
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except OSError as e:
        logger.warning(f'Файл маршрутов Keenetic не прочитан: {e}')
        await callback.answer('Файл временно недоступен', show_alert=True)
        return
    await callback.answer()
    key_id = int(callback.data.split(':')[1])
    await callback.message.bot.send_document(
        callback.message.chat.id,
        BufferedInputFile(data, filename='keenetic-vpn-routes.bat'),
        caption=(
            '📥 <b>Маршруты для Keenetic</b>\n\n'
            'Через VPN пойдут только перечисленные подсети (Telegram, Google, Meta, Cloudflare, '
            'ИИ-сервисы: ChatGPT, Claude, Gemini, Grok, Copilot и др.), '
            'остальной трафик — напрямую.\n\n'
            '1. Создайте подключение AmneziaWG из .conf и <b>не</b> включайте для него «выход в интернет»\n'
            '2. «Сетевые правила» → «Маршрутизация» → добавьте маршруты из этого файла (.bat) '
            'и выберите интерфейс подключения AmneziaWG'
        ),
        parse_mode='HTML',
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[_connections_nav(key_id, f'key_protocols:{key_id}')]),
    )


@router.callback_query(F.data.startswith('key_proto:'))
async def key_proto_handler(callback: CallbackQuery):
    """Отправляет выбранное подключение: .conf + QR для WG/AWG, ссылка для остальных.
    Под последним сообщением — «Назад» и «На главную» (в одну строку)."""
    import base64
    from aiogram.types import BufferedInputFile
    from bot.services.license import is_feature_available
    parts = callback.data.split(':')
    key_id, tag = int(parts[1]), parts[2]
    if not is_feature_available('extra_protocols'):
        await callback.answer('🔒 Недоступно на вашем тарифе', show_alert=True)
        return
    from database.requests import get_key_details_for_user
    key = get_key_details_for_user(key_id, callback.from_user.id)
    if not key or not key.get('sub_id') or not key.get('server_id'):
        await callback.answer('Ключ не найден', show_alert=True)
        return
    try:
        groups = await _load_key_connections(key)
    except Exception as e:
        logger.warning(f'Подключение ключа {key_id}: {e}')
        await callback.answer('Не удалось получить подключение', show_alert=True)
        return
    item = next((ib for g in groups for ib in g['inbounds'] if _connection_tag(ib) == tag), None)
    if not item:
        await callback.answer('Список изменился — откройте «AmneziaWG» заново', show_alert=True)
        return
    item = {**item, 'name': _clean_connection_name(item, key, next((g.get('host') or '' for g in groups if item in g['inbounds']), ''))}
    await callback.answer()
    chat_id = callback.message.chat.id
    bot = callback.message.bot
    nav_rows = [_connections_nav(key_id, f'key_protocols:{key_id}')]
    if 'для роутеров' in str(item.get('name') or '').lower():
        nav_rows.insert(0, [InlineKeyboardButton(text='📥 Маршруты для Keenetic (.bat)', callback_data=f'key_routes_bat:{key_id}')])
    nav = InlineKeyboardMarkup(inline_keyboard=nav_rows)
    if item.get('kind') == 'conf':
        item['filename'] = _brand_conf_filename(key, key_id, item.get('filename') or 'config.conf')
    qr = item.get('qr_png') or ''
    png = base64.b64decode(qr.split(',', 1)[1]) if qr.startswith('data:image/png;base64,') else None
    if item.get('kind') == 'conf':
        first_msg = await bot.send_document(
            chat_id,
            BufferedInputFile(item['config_text'].encode('utf-8'), filename=item.get('filename') or 'config.conf'),
            caption=_conf_caption(item),
            parse_mode='HTML',
            reply_markup=None if png else nav,
        )
        last_msg = None
        if png:
            last_msg = await bot.send_photo(chat_id, BufferedInputFile(png, filename='qr.png'), caption='📷 Или отсканируйте QR-код в приложении AmneziaWG', reply_markup=nav)
            _conn_register(chat_id, first_msg, last_msg, callback.message.message_id)
        _track_key_messages(chat_id, first_msg, last_msg)
    else:
        first_msg = await bot.send_message(
            chat_id,
            f"🔗 <b>{escape_html(item['protocol_label'])}</b> — {escape_html(item['name'])}\n"
            + (f"<i>{escape_html(item['protocol_info']['summary'])}</i>\n" if item.get('protocol_info') else '')
            + f"\n<code>{escape_html(item['link'])}</code>",
            parse_mode='HTML',
            reply_markup=None if png else nav,
        )
        last_msg = None
        if png:
            last_msg = await bot.send_photo(chat_id, BufferedInputFile(png, filename='qr.png'), caption='QR-код', reply_markup=nav)
            _conn_register(chat_id, first_msg, last_msg, callback.message.message_id)
        _track_key_messages(chat_id, first_msg, last_msg)


def _track_key_messages(chat_id, *messages):
    """Файл .conf, QR и ссылка с личным ключом убираются при возврате на главную (в т.ч. через /start)."""
    try:
        from bot.services.main_menu_tracker import track_sensitive
        track_sensitive(chat_id, *[m for m in messages if m])
    except Exception as e:
        logger.debug(f'Сообщения с ключом не запомнены: {e}')


# ===== v1.199: удаление файла/ссылки при возврате назад =====
_CONN_COMPANIONS: dict = {}


def _conn_register(chat_id, first_msg, last_msg, list_msg_id=None):
    """Запоминает, какие сообщения прислали вместе с QR (последнее — с кнопками)."""
    try:
        if first_msg and last_msg:
            if len(_CONN_COMPANIONS) > 500:
                _CONN_COMPANIONS.clear()
            _CONN_COMPANIONS[(chat_id, last_msg.message_id)] = [first_msg.message_id] + ([list_msg_id] if list_msg_id else [])
    except Exception:
        pass


from aiogram import BaseMiddleware as _BaseMw


class ConnCleanupMiddleware(_BaseMw):
    """Нажатие кнопки под QR подключения → удаляем файл конфига/ссылку (там личный ключ)."""

    async def __call__(self, handler, event, data):
        try:
            msg = getattr(event, 'message', None)
            ids = _CONN_COMPANIONS.pop((msg.chat.id, msg.message_id), None) if msg else None
            for mid in ids or []:
                try:
                    await msg.bot.delete_message(msg.chat.id, mid)
                except Exception:
                    pass
        except Exception:
            pass
        return await handler(event, data)
