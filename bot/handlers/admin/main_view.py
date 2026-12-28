"""
Админка → Настройки бота → «🏠 Вид главной» (v1.347).

Выбор вида главной страницы для клиентов:
- «Классический» — одна главная для всех, как было раньше;
- «Приложение» — разная главная для новичка, клиента и истёкшей подписки.
Текст и кнопки каждого вида сохраняются, переключаться можно в любой момент.
"""
import logging

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.keyboards.admin_misc import back_button, home_button, state_pair_buttons
from bot.utils.admin import is_admin
from bot.utils.text import safe_edit_or_send

logger = logging.getLogger(__name__)
router = Router()

class IconPackState(StatesGroup):
    waiting_pack = State()


VIEW_LABELS = {'classic': '🏛 Классический', 'app': '📱 Приложение'}


def view_label() -> str:
    try:
        from bot.services.main_screen import current_view
        return VIEW_LABELS.get(current_view(), '🏛 Классический')
    except Exception:  # noqa: BLE001
        return '🏛 Классический'


def _webapp_on() -> bool:
    from bot.services.main_screen import webapp_app_view_enabled
    return webapp_app_view_enabled()


def _text(view: str) -> str:
    from bot.services import client_cabinet
    menu_view = ''
    if client_cabinet.licensed():
        mv = '🟢 включён' if client_cabinet.enabled() else '⚪ выключен'
        menu_view = (f"<b>🎨 Новый вид меню:</b> {mv}\n"
                     "• таблицы и цветные кнопки на экранах бота (клиентских и админских)\n"
                     "• если Telegram не примет такое сообщение, экран покажется обычным текстом\n\n")
    wa = '🟢 включён' if _webapp_on() else '⚪ выключен'
    from bot.services import button_icons as bi
    ic = '🟢 включены' if bi.is_enabled() else '⚪ выключены'
    if bi.is_enabled() and not bi.custom_icons_visible():
        ic += ' (пока обычные фирменные эмодзи — Telegram не показывает кастомные иконки без Premium)'
    pk = f"<code>{bi.pack_name()}</code> ({len(bi.icon_map())} иконок)" if bi.icon_map() else 'не выбран'
    if bi.bundled_active():
        brand_pack = '🟢 включён'
    elif bi.bundled_ready():
        brand_pack = '⚪ выключен — можно включить'
    else:
        brand_pack = '⚪ ещё не опубликован (скрипт publish_brand_icons.py)'
    return (
        "🏠 <b>Вид главной страницы</b>\n\n"
        f"Сейчас: <b>{VIEW_LABELS.get(view, view)}</b>\n\n"
        "<b>🏛 Классический</b>\n"
        "• одна главная для всех — ваш текст и тарифы\n"
        "• кнопки — как в редакторе страниц\n\n"
        "<b>📱 Приложение</b>\n"
        "• новичку — короткое предложение и «🎁 Попробовать бесплатно»\n"
        "• клиенту — карточка подписки и «⚡ Подключиться»\n"
        "• если подписка кончилась — «🔄 Продлить»\n\n"
        f"<b>🌐 Вид «Приложение» в мини-приложении:</b> {wa}\n"
        "• переключается отдельно от бота\n"
        "• новичку — предложение и «🎁 Попробовать», клиенту — карточка подписки, "
        "при истёкшей — «🔄 Продлить»\n\n"
        + menu_view +
        "<b>🌌 Космическая тема</b> — теперь стиль «🌌 Космос» в «Интеграции → Сайт → 🎨 Оформление сайта»\n\n"
        f"<b>🎨 Иконки на кнопках:</b> {ic}\n"
        f"• набор: {pk}\n"
        f"• фирменный набор ECLIPSE Signature: {brand_pack}\n"
        "• вместо обычного эмодзи в начале кнопки показывается иконка из набора (часто анимированная)\n"
        "• нужен набор пользовательских эмодзи (t.me/addemoji/…) и Telegram Premium у владельца бота "
        "(либо купленный юзернейм на Fragment); без Premium бот сам показывает обычные фирменные "
        "эмодзи ⚡🔑🛒… и не оставляет кнопки пустыми\n\n"
        "<i>Текст и кнопки каждого вида сохраняются: переключайтесь в любой момент, "
        "ничего не потеряется. Картинка (баннер) общая для обоих видов.</i>"
    )


def _kb(view: str) -> InlineKeyboardMarkup:
    from bot.services import button_icons as bi
    from bot.services import client_cabinet
    menu_view_row = [[InlineKeyboardButton(
        text=('🟢 Новый вид меню — выключить' if client_cabinet.enabled() else '⚪ Новый вид меню — включить'),
        callback_data='admin_cabinet_toggle',
    )]] if client_cabinet.licensed() else []
    return InlineKeyboardMarkup(inline_keyboard=[
        list(state_pair_buttons(
            view == 'classic',
            'Классический', 'admin_main_view_set:classic',
            'Приложение', 'admin_main_view_set:app',
            right_active_emoji='🟢',
        )),
        [InlineKeyboardButton(
            text=('🟢 Webapp: «Приложение» — выключить' if _webapp_on() else '⚪ Webapp: «Приложение» — включить'),
            callback_data='admin_webapp_view_toggle',
        )],
        *menu_view_row,
        [InlineKeyboardButton(
            text=('🟢 Иконки на кнопках — выключить' if bi.is_enabled() else '⚪ Иконки на кнопках — включить'),
            callback_data='admin_btn_icons_toggle',
        )],
        [InlineKeyboardButton(text='📦 Набор иконок', callback_data='admin_btn_icons_pack'),
         InlineKeyboardButton(text='👁 Проверить', callback_data='admin_btn_icons_preview')],
        [InlineKeyboardButton(
            text=('🟢 Фирменный набор ECLIPSE — выключить' if bi.bundled_active()
                  else '✨ Фирменный набор ECLIPSE — включить'),
            callback_data='admin_btn_icons_brand',
        )],
        [back_button('admin_bot_settings'), home_button()],
    ])


async def _show(callback: CallbackQuery) -> None:
    from bot.services.main_screen import current_view
    view = current_view()
    await safe_edit_or_send(callback.message, _text(view), reply_markup=_kb(view))


@router.callback_query(F.data == 'admin_main_view')
async def cb_main_view(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    await _show(callback)
    await callback.answer()


@router.callback_query(F.data.startswith('admin_main_view_set:'))
async def cb_main_view_set(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    target = callback.data.split(':', 1)[1]
    if target not in VIEW_LABELS:
        await callback.answer()
        return
    from bot.services.main_screen import switch_view
    try:
        changed = switch_view(target)
    except Exception as e:  # noqa: BLE001
        logger.error('Не удалось переключить вид главной: %s', e)
        await callback.answer('❌ Не удалось переключить вид', show_alert=True)
        return
    await _show(callback)
    await callback.answer(
        f"✅ Включён вид «{VIEW_LABELS[target].split(' ', 1)[1]}». Нажмите /start, чтобы посмотреть."
        if changed else 'Этот вид уже включён'
    )


@router.callback_query(F.data == 'admin_webapp_view_toggle')
async def cb_webapp_view_toggle(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    from bot.services.main_screen import set_webapp_app_view
    new = not _webapp_on()
    try:
        set_webapp_app_view(new)
    except Exception as e:  # noqa: BLE001
        logger.error('Не удалось переключить вид webapp: %s', e)
        await callback.answer('❌ Не удалось переключить', show_alert=True)
        return
    await _show(callback)
    await callback.answer('✅ Webapp: вид «Приложение» ' + ('включён' if new else 'выключен'))


@router.callback_query(F.data == 'admin_webapp_cosmic_toggle')
async def cb_webapp_cosmic_toggle(callback: CallbackQuery, state: FSMContext):
    # кнопка из старых сообщений: «Космос» теперь — стиль в «🎨 Оформление сайта»
    from bot.handlers.admin.integrations import show_site_style_menu
    await show_site_style_menu(callback, state)


@router.callback_query(F.data == 'admin_btn_icons_toggle')
async def cb_icons_toggle(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    from bot.services import button_icons as bi
    if not bi.is_enabled() and not bi.icon_map():
        await callback.answer('Сначала выберите набор иконок: кнопка «📦 Набор иконок»', show_alert=True)
        return
    new = not bi.is_enabled()
    bi.set_enabled(new)
    await _show(callback)
    await callback.answer('✅ Иконки ' + ('включены' if new else 'выключены'))


@router.callback_query(F.data == 'admin_btn_icons_preview')
async def cb_icons_preview(callback: CallbackQuery):
    """Показывает, как выглядят кнопки с выбранным набором иконок."""
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    from bot.services import button_icons as bi
    icons = bi.icon_map()
    if not icons:
        await callback.answer('Сначала выберите набор иконок: кнопка «📦 Набор иконок»', show_alert=True)
        return
    # Реальные подписи главного меню: иконки подставит тот же middleware,
    # который оформляет сообщения бота. Так предпросмотр проверяет реальный путь.
    samples = [
        'Подключиться', 'Мои ключи', 'Тарифы', 'Пополнить',
        'Пригласить', 'AI-помощник', 'Инструкция', 'Приложение',
        'Новости', 'Сайт', 'Админ-панель',
    ]
    rows, row = [], []
    for label in samples:
        row.append(InlineKeyboardButton(text=label, callback_data='admin_btn_icons_preview'))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    mode_note = (
        'Кастомные иконки доступны — Telegram их покажет.'
        if bi.custom_icons_visible()
        else 'Кастомные иконки сейчас недоступны (нужен Telegram Premium у владельца бота '
             'или купленный юзернейм на Fragment) — кнопки показываются с обычными '
             'фирменными эмодзи ⚡🔑🛒….'
    )
    await callback.message.answer(
        '👁 <b>Предпросмотр иконок</b>\n\n'
        'Так кнопки выглядят с выбранным набором. ' + mode_note,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data == 'admin_btn_icons_brand')
async def cb_icons_brand(callback: CallbackQuery):
    """Включает/выключает уже опубликованный фирменный набор ECLIPSE Signature."""
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    from bot.services import button_icons as bi
    info = bi.bundled_pack_info()
    if not info:
        await callback.answer(
            'Фирменный набор ещё не загружен в Telegram. На сервере один раз выполните: '
            'python scripts/publish_brand_icons.py',
            show_alert=True,
        )
        return
    enabled = bi.toggle_bundled_pack(premium=bool(getattr(callback.from_user, "is_premium", False)))
    if enabled is None:
        await callback.answer(
            'Фирменный набор ещё не загружен в Telegram. На сервере один раз выполните: '
            'python scripts/publish_brand_icons.py',
            show_alert=True,
        )
        return
    await _show(callback)
    if not enabled:
        answer = '⚪ Иконки ECLIPSE выключены'
    elif bi.custom_icons_visible():
        answer = f"✅ Включён набор ECLIPSE Signature: {len(info['map'])} иконок"
    else:
        answer = ("✨ Набор ECLIPSE Signature включён — без Telegram Premium кнопки "
                  "получают обычные фирменные эмодзи")
    await callback.answer(answer)


@router.callback_query(F.data == 'admin_btn_icons_pack')
async def cb_icons_pack(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer('⛔ Доступ запрещён', show_alert=True)
        return
    from bot.services import button_icons as bi
    total = len(bi.MENU_EMOJI)
    good = max(1, round(total * 0.75))
    low = max(1, total // 2)
    await state.set_state(IconPackState.waiting_pack)
    await safe_edit_or_send(
        callback.message,
        "📦 <b>Набор иконок</b>\n\nПришлите ссылку на набор пользовательских эмодзи, например "
        "<code>t.me/addemoji/имя</code>, или просто его имя.\n"
        "Подойдёт любой набор, в том числе анимированный.\n\n"
        "<b>Как выбрать:</b>\n"
        "• один набор в едином стиле, лучше контурный\n"
        "• для главного меню важнее всего: ⚡ 🔑 🛒 💳 💰 👥 📖 📲 📰 🌐 ⚙\n"
        "• после загрузки бот покажет, сколько эмодзи меню покрыто и каких не хватает\n"
        f"• от {good} из {total} — хороший набор; меньше {low} — лучше поискать другой\n"
        "• чего не хватает, остаётся обычным эмодзи, ничего не ломается\n\n"
        "<b>Нужен Premium у владельца бота</b> (аккаунта, на который он зарегистрирован), иначе Telegram "
        "иконки не покажет.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[back_button('admin_main_view'), home_button()]]),
    )
    await callback.answer()


@router.message(StateFilter(IconPackState.waiting_pack))
async def msg_icons_pack(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    from bot.services import button_icons as bi
    name = bi.parse_pack_name(message.text or '')
    if not name:
        await message.answer('Не похоже на набор. Пришлите ссылку вида t.me/addemoji/имя')
        return
    try:
        mapping = await bi.load_pack(message.bot, name)
    except Exception as e:  # noqa: BLE001
        await message.answer(f'❌ Не удалось взять набор: {e}')
        return
    await state.clear()
    have, missing = bi.coverage(mapping)
    cover = f"Покрывает меню: <b>{have} из {have + len(missing)}</b> эмодзи."
    if missing:
        cover += "\nНе хватает (останутся обычными): " + " ".join(missing)
    await message.answer(
        f"✅ Набор <code>{name}</code> сохранён: {len(mapping)} иконок.\n{cover}\n\n"
        "Теперь включите «Иконки на кнопках» в «Вид главной страницы».",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[back_button('admin_main_view'), home_button()]]),
    )
