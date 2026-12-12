import logging
import uuid
from datetime import datetime, timezone
from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove, KeyboardButtonRequestUsers, UsersShared, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext
from config import ADMIN_IDS
from database.requests import get_users_stats, get_all_users_paginated, get_user_by_telegram_id, toggle_user_ban, get_user_vpn_keys, get_user_payments_stats, get_vpn_key_by_id, extend_vpn_key, create_vpn_key_admin, get_active_servers, get_all_tariffs, get_user_balance, get_user_referral_coefficient, set_user_referral_coefficient
from bot.utils.admin import is_admin
from bot.utils.ru_format import format_rub
from bot.utils.datetime_format import format_datetime_for_display
from bot.utils.text import escape_html, safe_edit_or_send
from bot.utils.panel_email import get_panel_email_prefix
from bot.states.admin_states import AdminStates
from bot.keyboards.admin import users_menu_kb, users_list_kb, user_view_kb, user_ban_confirm_kb, key_view_kb, add_key_server_kb, add_key_inbound_kb, add_key_step_kb, add_key_confirm_kb, users_input_cancel_kb, key_action_cancel_kb, back_and_home_kb, home_only_kb, home_button
from bot.services.key_lifecycle import sync_user_keys_panel_access
from bot.services.vpn_api import get_client_from_server_data, VPNAPIError, format_traffic
from bot.services.panel_sync_coordinator import regular_panel_operation

logger = logging.getLogger(__name__)
from bot.utils.text import safe_edit_or_send

router = Router()
USERS_PER_PAGE = 20

def format_user_display(user: dict) -> str:
    """Formats the username for display."""
    if user.get('username'):
        return f"@{user['username']}"
    return f"ID: {user['telegram_id']}"

@router.callback_query(F.data.startswith('admin_user_view:'))
async def show_user_view_callback(callback: CallbackQuery, state: FSMContext):
    """Shows the user card (from callback)."""
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])
    await _show_user_view_edit(callback, state, telegram_id)


@router.callback_query(F.data.startswith('admin_user_create:'))
async def create_user_manually(callback: CallbackQuery, state: FSMContext):
    """Регистрирует пользователя вручную (ещё не запускавшего бота) —
    например, выбранного через нативный Telegram-пикер. После создания
    сразу открывает его карточку, откуда можно выдать ключ."""
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return

    telegram_id = int(callback.data.split(':')[1])
    data = await state.get_data()
    # Подстраховка: используем сохранённые в состоянии username/имя, только
    # если они относятся именно к этому telegram_id (на случай гонки состояний)
    if data.get('pending_create_telegram_id') == telegram_id:
        username = data.get('pending_create_username')
        first_name = data.get('pending_create_first_name')
    else:
        username, first_name = None, None

    from database.requests import get_or_create_user
    user, created = get_or_create_user(telegram_id, username=username, first_name=first_name)
    if created:
        logger.info(f"Админ {callback.from_user.id} вручную создал пользователя {telegram_id} (@{username or '—'})")

    await _show_user_view_edit(callback, state, telegram_id)

async def _show_user_view(message: Message, state: FSMContext, telegram_id: int, username: str | None = None, first_name: str | None = None):
    """Shows the user card (new message). If the user has never started the
    bot yet, offers the admin a way to register them manually instead of a
    dead-end "not found" message."""
    user = get_user_by_telegram_id(telegram_id)
    if not user:
        await state.update_data(
            pending_create_telegram_id=telegram_id,
            pending_create_username=username,
            pending_create_first_name=first_name,
        )
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(text='➕ Создать запись вручную', callback_data=f'admin_user_create:{telegram_id}'))
        builder.row(home_button())
        await safe_edit_or_send(
            message,
            f'❌ Пользователь с ID <code>{telegram_id}</code> ещё не запускал бота.\n\n'
            'Можно создать запись вручную — это зарегистрирует его в системе, чтобы можно было сразу выдать ключ.',
            reply_markup=builder.as_markup(), force_new=True,
        )
        return
    await state.set_state(AdminStates.user_view)
    await state.update_data(current_user_telegram_id=telegram_id)
    (text, keyboard) = _format_user_card(user)
    await safe_edit_or_send(message, text, reply_markup=keyboard, force_new=True)

async def _show_user_view_edit(callback: CallbackQuery, state: FSMContext, telegram_id: int, username: str | None = None, first_name: str | None = None):
    """Shows the user card (editing a message). Same manual-creation offer
    as _show_user_view, for callback-triggered entry points."""
    user = get_user_by_telegram_id(telegram_id)
    if not user:
        await state.update_data(
            pending_create_telegram_id=telegram_id,
            pending_create_username=username,
            pending_create_first_name=first_name,
        )
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(text='➕ Создать запись вручную', callback_data=f'admin_user_create:{telegram_id}'))
        builder.row(home_button())
        await safe_edit_or_send(
            callback.message,
            f'❌ Пользователь с ID <code>{telegram_id}</code> ещё не запускал бота.\n\n'
            'Можно создать запись вручную — это зарегистрирует его в системе, чтобы можно было сразу выдать ключ.',
            reply_markup=builder.as_markup(),
        )
        await callback.answer()
        return
    await state.set_state(AdminStates.user_view)
    await state.update_data(current_user_telegram_id=telegram_id)
    (text, keyboard) = _format_user_card(user)
    await safe_edit_or_send(callback.message, text, reply_markup=keyboard)
    await callback.answer()

_SITE_PROVIDERS = {'google': 'Google', 'yandex': 'Яндекс', 'vk': 'VK', 'phone': 'по номеру телефона', 'telegram': 'кодом из бота'}


def _site_client_lines(user: dict) -> list[str]:
    """Строки карточки для клиента сайта: почта, телефон, способ входа вместо @site_N и отрицательного ID."""
    from database.requests import get_site_account_by_placeholder_user_id, site_account_phone
    account = get_site_account_by_placeholder_user_id(user['id'])
    if not account:
        return ['🌐 <b>Покупатель с сайта без аккаунта</b> (купил без входа, ключ ещё не забран)',
                f'📱 Служебный ID: <code>{user["telegram_id"]}</code>']
    lines = [f'🌐 <b>Клиент сайта #{account["id"]}</b> (без Telegram)']
    provider = _SITE_PROVIDERS.get(account.get('provider') or '', account.get('provider') or '')
    if account.get('email'):
        lines.append(f'📧 Почта: <code>{escape_html(account["email"])}</code>' + (f' · вход через {escape_html(provider)}' if provider and provider in ('Google', 'Яндекс', 'VK') else ''))
    phone = site_account_phone(account)
    if phone:
        lines.append(f'📱 Телефон: <code>+{escape_html(str(phone).lstrip("+"))}</code>' + (' · вход по номеру' if account.get('provider') == 'phone' else ''))
    if not account.get('email') and not phone and provider:
        lines.append(f'🔑 Вход: {escape_html(provider)}')
    lines.append(f'🆔 Служебный ID: <code>{user["telegram_id"]}</code>')
    return lines


def _format_user_card(user: dict) -> tuple[str, any]:
    """Formats a user card."""
    telegram_id = user['telegram_id']
    username = user.get('username')
    is_banned = bool(user.get('is_banned'))
    is_bot_blocked = bool(user.get('is_bot_blocked'))
    created_at = format_datetime_for_display(user.get('created_at'), fallback='неизвестно')
    balance_cents = get_user_balance(user['id'])
    referral_coefficient = get_user_referral_coefficient(user['id'])
    vpn_keys = get_user_vpn_keys(user['id'])
    
    lines = []
    if is_banned:
        lines.append('🚫 <b>ПОЛЬЗОВАТЕЛЬ ЗАБАНЕН</b>')
        lines.append('')
        
    if int(telegram_id) < 0:
        # Клиент сайта без Telegram: служебная личность, настоящие данные — в аккаунте сайта
        lines.extend(_site_client_lines(user))
    else:
        if username:
            lines.append(f'👤 Username: @{escape_html(username)}')
        else:
            lines.append('👤 Username: _не указан_')
        lines.append(f'📱 Telegram ID: <code>{telegram_id}</code>')
        # Контакты кабинета: админ искал пользователя по ним — пусть видит подтверждение
        from database.requests import get_site_account_by_telegram_id, site_account_phone
        account = get_site_account_by_telegram_id(int(telegram_id))
        if account:
            if account.get('email'):
                lines.append(f'📧 Почта: <code>{escape_html(account["email"])}</code>')
            phone = site_account_phone(account)
            if phone:
                lines.append(f'📱 Телефон: <code>+{escape_html(str(phone).lstrip("+"))}</code>')
    if user.get('from_app'):
        lines.append('📲 Клиент приложения')
    try:
        from bot.services.platforms import platform_label
        platform = (user.get('platform') or '').strip()
        if platform:
            lines.append(f'🌐 Платформа: <b>{escape_html(platform_label(platform))}</b>')
    except Exception:
        pass
    try:
        from database.requests import get_ip_abuse
        abuse = get_ip_abuse(user['id'])
        if abuse:
            strikes = int(abuse.get('strikes') or 0)
            if abuse.get('permanent'):
                status = 'постоянный бан'
            elif abuse.get('blocked_until'):
                status = f"временная блокировка до {abuse['blocked_until']}"
            else:
                status = 'без блокировки'
            lines.append(f'⚠️ Лимит IP: <b>{strikes}</b> эпизод(ов), {escape_html(status)}')
    except Exception:
        pass
    if int(telegram_id) < 0:
        lines.append('📵 Статус доставки: <b>нет Telegram — сообщения не доставляются</b>')
    elif is_bot_blocked:
        lines.append('📵 Статус доставки: <b>бот заблокирован пользователем</b>')
    else:
        lines.append('📨 Статус доставки: <b>доступен для сообщений</b>')
    
    panel_email_prefix = get_panel_email_prefix(user)
    lines.append(f'📧 E-mail в панели: <code>{escape_html(panel_email_prefix)}</code>')
    lines.append(f'📅 Зарегистрирован: {created_at}')
    
    balance_rub = balance_cents / 100
    lines.append(f'💰 Баланс: <b>{format_rub(balance_rub)}</b>')
    lines.append(f'📊 Реферальный коэффициент: <b>{referral_coefficient}x</b>')
    lines.append('')
    if vpn_keys:
        lines.append(f'🔑 <b>VPN-ключи ({len(vpn_keys)}):</b>')
        for key in vpn_keys:
            if key.get('custom_name'):
                key_name = key['custom_name']
            else:
                uuid = key.get('client_uuid') or ''
                if len(uuid) >= 8:
                    key_name = f'{uuid[:4]}...{uuid[-4:]}'
                else:
                    key_name = uuid or f"Ключ #{key['id']}"
            raw_expires = key.get('expires_at')
            try:
                expires_dt = datetime.fromisoformat(str(raw_expires).replace('Z', '+00:00'))
                if expires_dt.tzinfo is None:
                    expires_dt = expires_dt.replace(tzinfo=timezone.utc)
                if expires_dt < datetime.now(timezone.utc):
                    status = '🔴'
                else:
                    status = '🟢'
            except:
                status = '🔑'
            expires = format_datetime_for_display(raw_expires, fallback='?')
            lines.append(f'  {status} <code>{key_name}</code> (до {expires})')
    else:
        lines.append('🔑 _VPN-ключей нет_')
    payment_stats = get_user_payments_stats(user['id'])
    lines.append('')
    lines.append('💳 <b>Оплаты:</b>')
    total_payments = payment_stats.get('total_payments', 0)
    if total_payments > 0:
        total_usd = payment_stats.get('total_amount_cents', 0) / 100
        total_stars = payment_stats.get('total_amount_stars', 0)
        total_rub = payment_stats.get('total_amount_rub', 0)
        last_payment = format_datetime_for_display(payment_stats.get('last_payment_at'), fallback='?')
        lines.append(f'  📊 Всего платежей: {total_payments}')
        if total_usd > 0:
            total_usd_str = f'{total_usd:g}'.replace('.', ',')
            lines.append(f'  💰 Сумма (крипто): ${total_usd_str}')
        if total_stars > 0:
            lines.append(f'  ⭐ Сумма (Stars): {total_stars}')
        if total_rub > 0:
            total_rub_str = f'{total_rub:g}'.replace('.', ',')
            lines.append(f'  💳 Сумма (Рубли): {total_rub_str} ₽')
        lines.append(f'  📅 Последняя оплата: {last_payment}')
    else:
        lines.append('  _Оплат не было_')
    text = '\n'.join(lines)
    keyboard = user_view_kb(telegram_id, vpn_keys, is_banned, balance_cents, referral_coefficient)
    return (text, keyboard)


def _site_account_for_admin(telegram_id: int, *, create: bool = False):
    """Аккаунт сайта по ID из карточки (обычный Telegram или служебный ID клиента сайта).

    У клиента, созданного администратором прямо в боте, аккаунта сайта нет —
    а почта и телефон живут именно в нём. Поэтому при правке контактов
    (``create=True``) недостающий аккаунт-«мост» создаётся сразу, иначе
    администратор видел «У клиента нет аккаунта сайта» и не мог ничего задать.
    """
    from database.requests import (
        get_site_account_by_telegram_id, get_site_account_by_placeholder_user_id,
    )
    try:
        tg_id = int(telegram_id)
    except (TypeError, ValueError):
        return None
    if tg_id > 0:
        account = get_site_account_by_telegram_id(tg_id)
        if account or not create:
            return account
        from database.db_accounts import _get_or_create_telegram_site_account
        try:
            return _get_or_create_telegram_site_account(tg_id)
        except Exception as e:  # noqa: BLE001 - карточка не должна падать
            logger.warning('Не удалось создать аккаунт сайта для %s: %s', tg_id, e)
            return None
    return get_site_account_by_placeholder_user_id(tg_id)


# --- Админ меняет контакты клиента без подтверждения звонком/кодом ---

@router.callback_query(F.data.startswith('admin_user_phone:'))
async def admin_phone_edit_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])
    account = _site_account_for_admin(telegram_id, create=True)
    if not account:
        await callback.answer('Не удалось создать аккаунт сайта', show_alert=True)
        return
    from database.requests import site_account_phone
    current = site_account_phone(account)
    builder = InlineKeyboardBuilder()
    if current:
        builder.row(InlineKeyboardButton(
            text='🗑 Очистить номер', callback_data=f'admin_user_phone_clear:{telegram_id}',
        ))
    builder.row(
        InlineKeyboardButton(text='⬅️ Назад', callback_data=f'admin_user_view:{telegram_id}'),
        home_button(),
    )
    await state.update_data(admin_contact_telegram_id=telegram_id)
    await state.set_state(AdminStates.admin_edit_contact_phone)
    await safe_edit_or_send(
        callback.message,
        '📞 <b>Телефон клиента</b>\n\n'
        + (f'Сейчас: <code>+{escape_html(str(current).lstrip("+"))}</code>\n\n' if current else 'Номер не привязан.\n\n')
        + 'Отправьте новый номер (например <code>+7 999 123-45-67</code>) — '
          'админ привязывает напрямую, без звонка подтверждения.',
        reply_markup=builder.as_markup(),
    )
    await callback.answer()


@router.message(AdminStates.admin_edit_contact_phone)
async def admin_phone_edit_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    telegram_id = (await state.get_data()).get('admin_contact_telegram_id')
    account = _site_account_for_admin(telegram_id) if telegram_id else None
    if not account:
        await message.answer('Аккаунт не найден. Откройте карточку клиента заново.')
        await state.clear()
        return
    from bot.services.trial_phone_registry import (
        normalize_phone, register_site_account_phone, unregister_site_account_phone,
    )
    from database.requests import (
        clear_account_phone, find_site_account_by_phone, get_site_account_by_id,
        set_account_phone, site_account_phone,
    )
    phone = normalize_phone(message.text or '')
    if len(phone) < 10:
        await message.answer('Некорректный номер. Пример: <code>+7 999 123-45-67</code>', parse_mode='HTML')
        return
    old = site_account_phone(account)
    other = find_site_account_by_phone(phone, exclude_id=account['id'])
    if other:
        clear_account_phone(other['id'])
    if not set_account_phone(account['id'], phone):
        await message.answer('Не удалось привязать номер. Попробуйте другой.')
        return
    fresh = get_site_account_by_id(account['id']) or {}
    try:
        if old and old != phone:
            unregister_site_account_phone(old, account['id'], fresh.get('telegram_id'))
        register_site_account_phone(phone, account['id'], fresh.get('telegram_id'))
    except Exception as e:
        logger.warning(f'Админ {message.from_user.id}: реестр номера не синхронизирован: {e}')
    logger.info(f'Админ {message.from_user.id} привязал номер {phone} к аккаунту сайта {account["id"]}')
    await message.answer(f'✅ Телефон клиента: <code>+{phone}</code>', parse_mode='HTML')
    await state.clear()
    await _show_user_view(message, state, int(telegram_id))


@router.callback_query(F.data.startswith('admin_user_phone_clear:'))
async def admin_phone_edit_clear(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])
    account = _site_account_for_admin(telegram_id)
    if not account:
        await callback.answer('У клиента нет аккаунта сайта', show_alert=True)
        return
    from bot.services.trial_phone_registry import unregister_site_account_phone
    from database.requests import clear_account_phone, site_account_phone
    phone = site_account_phone(account)
    if clear_account_phone(account['id']) and phone:
        try:
            unregister_site_account_phone(phone, account['id'], account.get('telegram_id'))
        except Exception as e:
            logger.warning(f'Админ {callback.from_user.id}: реестр номера не очищен: {e}')
    logger.info(f'Админ {callback.from_user.id} отвязал номер аккаунта сайта {account["id"]}')
    await state.clear()
    await _show_user_view_edit(callback, state, telegram_id)


@router.callback_query(F.data.startswith('admin_user_email:'))
async def admin_email_edit_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])
    account = _site_account_for_admin(telegram_id, create=True)
    if not account:
        await callback.answer('Не удалось создать аккаунт сайта', show_alert=True)
        return
    current = (account.get('email') or '').strip()
    builder = InlineKeyboardBuilder()
    if current:
        builder.row(InlineKeyboardButton(
            text='🗑 Очистить почту', callback_data=f'admin_user_email_clear:{telegram_id}',
        ))
    builder.row(
        InlineKeyboardButton(text='⬅️ Назад', callback_data=f'admin_user_view:{telegram_id}'),
        home_button(),
    )
    await state.update_data(admin_contact_telegram_id=telegram_id)
    await state.set_state(AdminStates.admin_edit_contact_email)
    await safe_edit_or_send(
        callback.message,
        '✉️ <b>Почта клиента</b>\n\n'
        + (f'Сейчас: <code>{escape_html(current)}</code>\n\n' if current else 'Почта не привязана.\n\n')
        + 'Отправьте новый адрес — админ меняет напрямую, без письма с кодом.',
        reply_markup=builder.as_markup(),
    )
    await callback.answer()


@router.message(AdminStates.admin_edit_contact_email)
async def admin_email_edit_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    telegram_id = (await state.get_data()).get('admin_contact_telegram_id')
    account = _site_account_for_admin(telegram_id) if telegram_id else None
    if not account:
        await message.answer('Аккаунт не найден. Откройте карточку клиента заново.')
        await state.clear()
        return
    from bot.services.email_sender import normalize_email
    from database.requests import clear_account_email, find_email_owner_accounts, set_account_email
    email = normalize_email(message.text or '')
    if not email:
        await message.answer('Некорректный адрес почты. Пример: <code>name@mail.ru</code>', parse_mode='HTML')
        return
    for owner in find_email_owner_accounts(email, exclude_id=account['id']):
        clear_account_email(owner['id'])
    if not set_account_email(account['id'], email):
        await message.answer('Не удалось привязать почту. Попробуйте другой адрес.')
        return
    logger.info(f'Админ {message.from_user.id} привязал почту {email} к аккаунту сайта {account["id"]}')
    await message.answer(f'✅ Почта клиента: <code>{escape_html(email)}</code>', parse_mode='HTML')
    await state.clear()
    await _show_user_view(message, state, int(telegram_id))


@router.callback_query(F.data.startswith('admin_user_email_clear:'))
async def admin_email_edit_clear(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])
    account = _site_account_for_admin(telegram_id)
    if not account:
        await callback.answer('У клиента нет аккаунта сайта', show_alert=True)
        return
    from database.requests import clear_account_email
    clear_account_email(account['id'])
    logger.info(f'Админ {callback.from_user.id} отвязал почту аккаунта сайта {account["id"]}')
    await state.clear()
    await _show_user_view_edit(callback, state, telegram_id)


@router.callback_query(F.data.startswith('admin_user_toggle_ban:'))
async def request_ban_confirmation(callback: CallbackQuery, state: FSMContext):
    """Request confirmation of ban/unban."""
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])
    user = get_user_by_telegram_id(telegram_id)
    if not user:
        await callback.answer('Пользователь не найден', show_alert=True)
        return
    is_banned = bool(user.get('is_banned'))
    if is_banned:
        action = 'разблокировать'
    else:
        action = 'заблокировать'
    text = f'⚠️ <b>Подтверждение</b>\n\nВы уверены, что хотите <b>{action}</b> пользователя <code>{format_user_display(user)}</code>?'
    await safe_edit_or_send(callback.message, text, reply_markup=user_ban_confirm_kb(telegram_id, is_banned))
    await callback.answer()

@router.callback_query(F.data.startswith('admin_user_ban_confirm:'))
@regular_panel_operation
async def confirm_ban_toggle(callback: CallbackQuery, state: FSMContext):
    """Confirmation and execution of ban/unban."""
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])
    new_status = toggle_user_ban(telegram_id)
    if new_status is None:
        await callback.answer('Пользователь не найден', show_alert=True)
        return
    action_text = 'заблокирован' if new_status else 'разблокирован'
    icon = '🚫' if new_status else '✅'
    try:
        sync_result = await sync_user_keys_panel_access(telegram_id)
        keys_total = int(sync_result.get('keys_total', 0) or 0)
        synced = int(sync_result.get('synced', 0) or 0)
        errors = int(sync_result.get('errors', 0) or 0)
        if keys_total == 0:
            panel_status = 'ключей нет'
        elif errors:
            panel_status = f'панель: {synced}/{keys_total}, ошибок: {errors}'
        else:
            panel_status = 'панель синхронизирована'
    except Exception as e:
        logger.warning(f"Не удалось синхронизировать панель после бана пользователя {telegram_id}: {e}")
        panel_status = 'панель: ошибка синхронизации'

    from bot.services.user_notify import notify_user
    await notify_user(
        callback.bot, telegram_id,
        '🚫 <b>Доступ к сервису ограничен администратором.</b>\n\nЕсли считаете это ошибкой, свяжитесь с администратором сервиса.'
        if new_status else
        '✅ <b>Доступ к сервису восстановлен.</b>\n\nМожно пользоваться ключами и подпиской как обычно.',
    )
    await callback.answer(f'{icon} Пользователь {action_text}. {panel_status}', show_alert=True)
    await _show_user_view_edit(callback, state, telegram_id)

@router.callback_query(F.data.startswith('admin_user_delete:'))
async def request_user_delete(callback: CallbackQuery, state: FSMContext):
    """Подтверждение полного удаления клиента — со списком того, что исчезнет."""
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])
    user = get_user_by_telegram_id(telegram_id)
    if not user:
        await callback.answer('Пользователь не найден', show_alert=True)
        return

    keys = get_user_vpn_keys(user['id'])
    from database.requests import get_site_account_by_telegram_id, get_site_account_by_placeholder_user_id
    account = (get_site_account_by_telegram_id(telegram_id)
               or get_site_account_by_placeholder_user_id(user['id']))

    lines = ['🗑 <b>Удалить клиента?</b>', '', f'Клиент: {format_user_display(user)}']
    contacts = []
    if account:
        if account.get('email'):
            contacts.append(f"почта <code>{escape_html(account['email'])}</code>")
        phone = (account.get('phone') or '').strip()
        if phone:
            contacts.append(f"телефон <code>+{escape_html(phone.lstrip('+'))}</code>")
    if contacts:
        lines.append('Контакты: ' + ', '.join(contacts))
    lines += [
        '',
        'Будет удалено <b>навсегда</b>:',
        f'• ключи: <b>{len(keys)}</b> (снимаются с панелей)',
        '• платежи, баланс и история операций',
        '• реферальные начисления и бонусы',
        '• обращения в поддержку и заказы помощи',
        '• аккаунт сайта, почта и телефон (если привязаны)',
        '• история пробных периодов',
        '',
        'Лицензии и партнёрские записи не затрагиваются.',
        'Отменить это действие нельзя.',
    ]

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text='🗑 Да, удалить навсегда', callback_data=f'admin_user_delete_confirm:{telegram_id}'))
    builder.row(InlineKeyboardButton(text='⬅️ Назад', callback_data=f'admin_user_view:{telegram_id}'))
    await safe_edit_or_send(callback.message, '\n'.join(lines), reply_markup=builder.as_markup())
    await callback.answer()


@router.callback_query(F.data.startswith('admin_user_delete_confirm:'))
@regular_panel_operation
async def confirm_user_delete(callback: CallbackQuery, state: FSMContext):
    """Удаляет клиента: ключи с панелей, затем все данные из базы."""
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])

    await callback.answer('⏳ Удаляю…')
    await safe_edit_or_send(
        callback.message,
        '⏳ Удаляю клиента: снимаю ключи с панелей и чищу историю…',
    )

    from bot.services.user_cleanup import delete_user_everywhere
    try:
        report = await delete_user_everywhere(telegram_id)
    except Exception as e:  # noqa: BLE001 — показываем причину админу
        logger.exception(f"Ошибка удаления клиента {telegram_id}")
        await safe_edit_or_send(
            callback.message,
            f'❌ Не удалось удалить клиента.\n\nПричина: <code>{escape_html(str(e)[:300])}</code>',
            reply_markup=home_only_kb(),
        )
        return

    if not report:
        await safe_edit_or_send(
            callback.message, '❌ Такого клиента уже нет в базе.', reply_markup=home_only_kb())
        return

    lines = [
        '✅ <b>Клиент удалён</b>', '',
        f'• ключей: <b>{report["keys"]}</b>',
        f'• аккаунтов сайта: <b>{report["accounts"]}</b>',
        f'• обращений в поддержку: <b>{report["threads"]}</b>',
    ]
    if report['keys_failed']:
        lines += ['', '⚠️ <b>Не удалось снять с панели:</b>']
        lines += [f'• {escape_html(name)}' for name in report['keys_failed']]
        lines += ['', 'Из бота ключи удалены, но на панели могли остаться — проверьте вручную.']

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text='👥 К списку пользователей', callback_data='admin_users_list'))
    builder.row(home_button())
    await state.set_state(AdminStates.users_menu)
    await safe_edit_or_send(callback.message, '\n'.join(lines), reply_markup=builder.as_markup())


@router.callback_query(F.data.startswith('admin_user_coefficient:'))
async def start_coefficient_edit(callback: CallbackQuery, state: FSMContext):
    """Start editing the coefficient."""
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])
    user = get_user_by_telegram_id(telegram_id)
    if not user:
        await callback.answer('Пользователь не найден', show_alert=True)
        return
    current_coefficient = get_user_referral_coefficient(user['id'])
    await state.set_state(AdminStates.waiting_coefficient)
    await state.update_data(coefficient_user_telegram_id=telegram_id, coefficient_edit_message_id=callback.message.message_id)
    await safe_edit_or_send(callback.message, f'📊 <b>Редактирование реферального коэффициента</b>\n\n👤 {format_user_display(user)}\n📱 ID: <code>{telegram_id}</code>\n\nТекущий реферальный коэффициент: <b>{current_coefficient}x</b>\n\nВведите новый реферальный коэффициент (0.0 - 10.0):', reply_markup=back_and_home_kb(f'admin_user_view:{telegram_id}'))
    await callback.answer()

@router.message(AdminStates.waiting_coefficient, F.text, ~F.text.startswith('/'))
async def process_coefficient_input(message: Message, state: FSMContext):
    """Processing coefficient input."""
    if not is_admin(message.from_user.id):
        return
    from bot.utils.text import get_message_text_for_storage
    text = get_message_text_for_storage(message, 'plain').replace(',', '.')
    try:
        coefficient = float(text)
        if not 0.0 <= coefficient <= 10.0:
            raise ValueError()
    except ValueError:
        await message.delete()
        return
    data = await state.get_data()
    telegram_id = data.get('coefficient_user_telegram_id')
    edit_message_id = data.get('coefficient_edit_message_id')
    user = get_user_by_telegram_id(telegram_id)
    if not user:
        await message.delete()
        return
    set_user_referral_coefficient(user['id'], coefficient)
    await message.delete()
    if edit_message_id:
        try:
            await message.bot.edit_message_text(chat_id=message.chat.id, message_id=edit_message_id, text=f'📊 <b>Реферальный коэффициент обновлён</b>\n\n👤 {format_user_display(user)}\n📱 ID: <code>{telegram_id}</code>\n\nНовый реферальный коэффициент: <b>{coefficient}x</b>', reply_markup=back_and_home_kb(f'admin_user_view:{telegram_id}'), parse_mode='HTML')
        except Exception:
            pass
    await state.clear()

@router.callback_query(F.data.regexp('^admin_user_balance:(\\d+)$'))
async def show_balance_toast(callback: CallbackQuery):
    """Кнопка-ярлык с текущим балансом — сама сумма уже видна в тексте
    кнопки, по клику просто подтверждаем, чтобы не оставлять пользователя
    смотреть на бесконечный спиннер (изменить баланс — соседние кнопки
    «➕ Пополнить»/«➖ Списать»)."""
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])
    user = get_user_by_telegram_id(telegram_id)
    if not user:
        await callback.answer('Пользователь не найден', show_alert=True)
        return
    balance_rub = get_user_balance(user['id']) / 100
    await callback.answer(f'💰 Текущий баланс: {format_rub(balance_rub)}')

@router.callback_query(F.data.regexp('^admin_user_balance_add:(\\d+)$'))
async def start_balance_add(callback: CallbackQuery, state: FSMContext):
    """Start of replenishing the user's balance."""
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])
    user = get_user_by_telegram_id(telegram_id)
    if not user:
        await callback.answer('Пользователь не найден', show_alert=True)
        return
    current_balance = get_user_balance(user['id'])
    balance_rub = current_balance / 100
    await state.set_state(AdminStates.waiting_balance_amount)
    await state.update_data(balance_user_telegram_id=telegram_id, balance_operation='add')
    await safe_edit_or_send(callback.message, f'💰 <b>Пополнение баланса</b>\n\n👤 {format_user_display(user)}\n📱 ID: <code>{telegram_id}</code>\n💼 Текущий баланс: <b>{format_rub(balance_rub)}</b>\n\nВведите сумму пополнения в рублях (например: 100 или 50.5):', reply_markup=back_and_home_kb(f'admin_user_view:{telegram_id}'))
    await callback.answer()

@router.callback_query(F.data.regexp('^admin_user_balance_deduct:(\\d+)$'))
async def start_balance_deduct(callback: CallbackQuery, state: FSMContext):
    """Start of debiting the user's balance."""
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    telegram_id = int(callback.data.split(':')[1])
    user = get_user_by_telegram_id(telegram_id)
    if not user:
        await callback.answer('Пользователь не найден', show_alert=True)
        return
    current_balance = get_user_balance(user['id'])
    balance_rub = current_balance / 100
    await state.set_state(AdminStates.waiting_balance_amount)
    await state.update_data(balance_user_telegram_id=telegram_id, balance_operation='deduct')
    await safe_edit_or_send(callback.message, f'💸 <b>Списание баланса</b>\n\n👤 {format_user_display(user)}\n📱 ID: <code>{telegram_id}</code>\n💼 Текущий баланс: <b>{format_rub(balance_rub)}</b>\n\nВведите сумму списания в рублях (например: 100 или 50.5):', reply_markup=back_and_home_kb(f'admin_user_view:{telegram_id}'))
    await callback.answer()

@router.message(AdminStates.waiting_balance_amount, F.text, ~F.text.startswith('/'))
async def process_balance_amount(message: Message, state: FSMContext):
    """Processing the balance amount entry."""
    if not is_admin(message.from_user.id):
        return
    from bot.utils.text import get_message_text_for_storage
    text = get_message_text_for_storage(message, 'plain').replace(',', '.')
    try:
        amount_rub = float(text)
        if amount_rub <= 0:
            raise ValueError()
    except ValueError:
        await safe_edit_or_send(message, '❌ Введите положительное число (например: 100 или 50.5)')
        return
    amount_cents = int(round(amount_rub * 100))
    data = await state.get_data()
    telegram_id = data.get('balance_user_telegram_id')
    operation = data.get('balance_operation')
    if not telegram_id:
        await safe_edit_or_send(message, '❌ Ошибка: потерян контекст операции')
        return
    user = get_user_by_telegram_id(telegram_id)
    if not user:
        await safe_edit_or_send(message, '❌ Пользователь не найден')
        return
    user_id = user['id']
    current_balance = get_user_balance(user_id)
    if operation == 'deduct':
        if amount_cents > current_balance:
            balance_rub = current_balance / 100
            await safe_edit_or_send(message, f'❌ Недостаточно средств на балансе.\nТекущий баланс: {format_rub(balance_rub)}\nПопытка списать: {format_rub(amount_rub)}')
            return
        from bot.services.balance import debit_user_balance

        result = await debit_user_balance(
            user_id,
            amount_cents,
            source='admin_manual',
            reason='Ручное списание администратором',
            performed_by=message.from_user.id,
            metadata={'admin_telegram_id': message.from_user.id},
        )
        if not result.get('ok'):
            await safe_edit_or_send(message, '❌ Не удалось списать баланс. Проверьте текущий баланс пользователя.')
            return
        new_balance = int(result.get('balance_after') or get_user_balance(user_id))
        new_balance_rub = new_balance / 100
        await safe_edit_or_send(message, f'✅ Баланс списан\n\nСписано: {format_rub(amount_rub)}\nНовый баланс: {format_rub(new_balance_rub)}')
        from bot.services.user_notify import notify_user
        await notify_user(message.bot, telegram_id,
                          f'💸 <b>С вашего баланса списано {format_rub(amount_rub)}</b>\n\nБаланс: {format_rub(new_balance_rub)}.')
        logger.info(f'Админ {message.from_user.id} списал {amount_cents} коп с баланса user {user_id}')
    else:
        from bot.services.balance import credit_user_balance

        result = await credit_user_balance(
            user_id,
            amount_cents,
            source='admin_manual',
            reason='Ручное пополнение администратором',
            performed_by=message.from_user.id,
            metadata={'admin_telegram_id': message.from_user.id},
        )
        if not result.get('ok'):
            await safe_edit_or_send(message, '❌ Не удалось пополнить баланс. Попробуйте ещё раз.')
            return
        new_balance = int(result.get('balance_after') or get_user_balance(user_id))
        new_balance_rub = new_balance / 100
        await safe_edit_or_send(message, f'✅ Баланс пополнен\n\nПополнено: {format_rub(amount_rub)}\nНовый баланс: {format_rub(new_balance_rub)}')
        from bot.services.user_notify import notify_user
        await notify_user(message.bot, telegram_id,
                          f'💰 <b>Ваш баланс пополнен на {format_rub(amount_rub)}</b>\n\nБаланс: {format_rub(new_balance_rub)}.')
        logger.info(f'Админ {message.from_user.id} пополнил баланс user {user_id} на {amount_cents} коп')
    try:
        await message.delete()
    except:
        pass
    await state.update_data(balance_user_telegram_id=None, balance_operation=None)
