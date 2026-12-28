"""
Handlers for the “Bot Settings” section.

Manage updating, stopping the bot and editing texts.
"""
import asyncio
import hashlib
import logging
import os
import sys
from pathlib import Path
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton, FSInputFile
from aiogram.fsm.context import FSMContext
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import GITHUB_REPO_URL
from bot.utils.admin import is_admin
from bot.utils.ru_format import format_rub
from bot.utils.git_utils import (
    get_current_branch,
    get_remote_url,
    set_remote_url,
    check_for_updates,
    pull_updates,
    pull_to_commit,
    force_pull_updates,
    get_last_commit_info,
    install_requirements,
    restart_bot,
)
from bot.keyboards.admin import (
    bot_settings_kb,
    bot_mode_toggle_confirm_kb,
    extensions_diagnostics_kb,
    update_confirm_kb,
    force_overwrite_confirm_kb,
    stop_bot_confirm_kb,
    back_and_home_kb,
    admin_logs_menu_kb,
)
from bot.services.panel_sync_coordinator import regular_panel_operation
from bot.states.admin_states import AdminStates

logger = logging.getLogger(__name__)

from bot.utils.text import escape_html, get_message_text_for_storage, safe_edit_or_send
from bot.utils.update_block import is_update_blocked, get_blocked_message, try_unblock, set_update_blocked

router = Router()
from bot.utils.admin import is_admin as _is_admin_guard
router.callback_query.filter(lambda c: _is_admin_guard(c.from_user.id))
router.message.filter(lambda m: m.from_user is not None and _is_admin_guard(m.from_user.id))


def _installed_bot_version_text() -> str:
    """Return the installed release and commit block for update screens.

    Пересчитывает версию заново из текущего состояния git при каждом
    вызове — иначе после git commit/pull без перезапуска процесса здесь
    показывался бы устаревший релиз/коммит, закэшированный при старте бота.
    """
    from bot.version import resolve_bot_version
    release, commit = resolve_bot_version()
    return (
        f"Текущий релиз: <code>{escape_html(release)}</code>\n"
        f"Текущий коммит: <code>{escape_html(commit)}</code>"
    )

def _format_release_screen(revision: str = "HEAD", max_search: int | None = None) -> str:
    """Экран версии для бота: номер релиза крупно, подзаголовок, список
    изменений. Никаких git-хэшей или сырых сообщений коммитов — это
    внутренняя информация репозитория, а не то, что нужно администратору.

    revision — "HEAD" (установленная версия) или "origin/main" (то, что
    подтянется при обновлении). Если нужная revision не размечена версией —
    ищет последнюю размеченную версию назад по истории и показывает только
    ЧИСЛО изменений поверх неё, без перечисления коммитов.
    """
    from bot.version import resolve_release_info, _RELEASE_SEARCH_DEPTH

    release_info, extra_commits = resolve_release_info(
        revision, max_search or _RELEASE_SEARCH_DEPTH
    )

    if not release_info:
        if extra_commits:
            return f"📦 <b>Доступно изменений:</b> {len(extra_commits)}"
        return (
            "📦 <b>Версия не определена</b>\n"
            "История коммитов не содержит маркера версии."
        )

    marker = release_info["marker"]
    version = release_info["version"]
    title = release_info["title"]
    bullets = release_info["bullets"]

    badge = {"": "", "!": " 🔴 обязательное", "?": " 🧪 бета"}.get(marker, "")
    lines = [f"🏷 <b>Версия {escape_html(version)}</b>{badge}"]
    if title:
        lines.append(f"<i>{escape_html(title)}</i>")
    if bullets:
        lines.append("")
        lines.extend(f"•  {escape_html(text)}" for _, text in bullets)

    if extra_commits:
        lines.append("")
        n = len(extra_commits)
        if n % 10 == 1 and n % 100 != 11:
            suffix = "е"
        elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
            suffix = "я"
        else:
            suffix = "й"
        lines.append(f"<b>После этой версии — ещё {n} изменени{suffix}.</b>")

    return "\n".join(lines)


_EXTENSION_STATUS_LABELS = {
    'ok': 'найдена',
    'directory_missing': 'папка не создана',
    'not_directory': 'путь не является папкой',
}

_EXTENSION_LOAD_REASON_LABELS = {
    'not_loaded': 'загрузка ещё не выполнялась',
    'disabled': 'загрузка выключена',
    'directory_missing': 'папка не создана',
    'not_directory': 'путь не является папкой',
}

_EXTENSION_REGISTRATION_LABELS = {
    'actions': 'actions',
    'guards': 'guards',
    'page_hooks': 'hooks',
    'pricing_policies': 'pricing',
    'promo_reward_policies': 'promo rewards',
    'referral_reward_policies': 'referral rewards',
    'key_lifecycle_hooks': 'key lifecycle',
    'payment_providers': 'payment providers',
    'callback_handlers': 'callbacks',
    'user_access_guards': 'user access',
    'schemas': 'schemas',
    'settings': 'settings',
}

_EXTENSION_UI_TOKENS: dict[str, dict[str, object]] = {}


# ============================================================================
# MAIN SETTINGS MENU
# ============================================================================


def _remember_progress_message(chat_id, message_id) -> None:
    """«Обновление завершено… перезапуск через 2 секунды» — после старта бот его удалит (main.py)."""
    if not message_id:
        return
    try:
        from database.requests import set_setting
        set_setting('pending_restart_progress_msg', f"{chat_id}:{message_id}")
    except Exception as e:
        logger.warning(f"Не удалось запомнить сообщение об обновлении: {e}")

async def _render_bot_settings(callback: CallbackQuery) -> None:
    """Перерисовывает меню «Настройки бота» без ответа на callback."""
    from bot.services.vpn_api import get_bot_mode
    mode = get_bot_mode()
    if mode == 'subscription':
        mode_label = "📡 Подписка"
        mode_desc = (
            "Бот выдаёт пользователю одну <b>subscription-ссылку</b> — "
            "клиент сам подтягивает все протоколы сервера."
        )
    else:
        mode_label = "🔑 Ключи"
        mode_desc = (
            "Бот создаёт один VLESS/VMess-клиент в одном inbound "
            "и выдаёт ссылку + JSON-конфиг."
        )

    text = (
        "⚙️ <b>Настройки бота</b>\n\n"
        f"<b>Режим работы:</b> {mode_label}\n"
        f"<i>{mode_desc}</i>\n\n"
        "Выберите действие:"
    )

    await safe_edit_or_send(callback.message,
        text,
        reply_markup=bot_settings_kb(mode)
    )


@router.callback_query(F.data == "admin_bot_settings")
async def show_bot_settings(callback: CallbackQuery, state: FSMContext):
    """Shows the bot settings menu."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await _render_bot_settings(callback)
    await callback.answer()


@router.callback_query(F.data == "admin_btn_icons_brand_toggle")
async def toggle_brand_icons_from_settings(callback: CallbackQuery):
    """Включает/выключает фирменные иконки ECLIPSE прямо в «Настройках бота»."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.services import button_icons as bi
    enabled = bi.toggle_bundled_pack(premium=bool(getattr(callback.from_user, "is_premium", False)))
    if enabled is None:
        await callback.answer(
            "Фирменный набор ещё не загружен в Telegram. На сервере один раз выполните: "
            "python scripts/publish_brand_icons.py",
            show_alert=True,
        )
        return
    await _render_bot_settings(callback)
    if not enabled:
        answer = "⚪ Иконки ECLIPSE выключены"
    elif bi.custom_icons_visible():
        answer = "✅ Иконки ECLIPSE включены"
    else:
        answer = ("✨ Иконки ECLIPSE включены — без Telegram Premium кнопки получают "
                  "обычные фирменные эмодзи")
    await callback.answer(answer)


async def _show_bot_mode_confirm(callback: CallbackQuery, target: str):
    """Shows confirmation of switching the bot's operating mode."""
    if target == 'subscription':
        warning = (
            "⚠️ <b>Переключение в режим Подписка</b>\n\n"
            "При ближайших синхронизациях (≈раз в 30 минут) бот:\n"
            "• создаст клиентов во всех inbound каждого сервера для существующих ключей "
            "(с единым subId и email);\n"
            "• новые ключи будут выдаваться как <b>subscription URL</b>.\n\n"
            "Текущие пользователи продолжат работать со старыми ссылками "
            "до их замены или продления.\n\n"
            "Продолжить?"
        )
    else:
        warning = (
            "⚠️ <b>Переключение в режим Ключи</b>\n\n"
            "При ближайших синхронизациях бот:\n"
            "• оставит на каждом сервере по одному клиенту (в inbound с минимальным id) "
            "на каждый ключ;\n"
            "• остальных клиентов с тем же email — <b>удалит</b>;\n"
            "• новые ключи будут выдаваться как одна VLESS/VMess-ссылка.\n\n"
            "<b>Subscription URL у пользователей перестанут работать.</b>\n\n"
            "Продолжить?"
        )

    await safe_edit_or_send(callback.message, warning,
                            reply_markup=bot_mode_toggle_confirm_kb(target))
    await callback.answer()


@router.callback_query(F.data == "admin_extensions_diagnostics")
async def show_extensions_diagnostics(callback: CallbackQuery, state: FSMContext):
    """Shows combined diagnostics: config health check, AI service, custom extensions."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    # Проверка панелей и Telegram занимает несколько секунд — отвечаем на нажатие сразу
    await callback.answer("⏳ Проверяю систему…")
    await _render_diagnostics(callback)


@router.callback_query(F.data == "admin_health_alerts_toggle")
async def toggle_health_alerts(callback: CallbackQuery, state: FSMContext):
    """Включает и выключает оповещения о сбоях (панели, узлы, диск, бэкапы)."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.services import health_alerts
    enabled = not health_alerts.is_enabled()
    health_alerts.set_enabled(enabled)
    await callback.answer("🔔 Оповещения включены" if enabled else "🔕 Оповещения выключены")
    await _render_diagnostics(callback)


async def _render_diagnostics(callback: CallbackQuery):
    from bot.utils.custom_extensions import get_custom_extensions_diagnostics, run_active_extension_health_check
    from bot.handlers.user.ai_support_integration import get_ai_stats

    diagnostics = get_custom_extensions_diagnostics()
    health_check = run_active_extension_health_check()
    ai_stats = await get_ai_stats()
    try:
        from bot.services import system_health
        system_lines = system_health.format_block(await system_health.collect(callback.bot))
    except Exception as e:
        system_lines = ["<b>━━ Система ━━</b>", f"⚪ Проверка не выполнена: {escape_html(type(e).__name__)}"]

    text = _format_extensions_diagnostics(diagnostics, health_check, ai_stats, system_lines)
    await _send_view(
        callback.message, text, None,
        extensions_diagnostics_kb(_alerts_toggle_button() + _extension_settings_menu_buttons(diagnostics)),
    )


async def _send_view(message, text: str, rich_html: str | None, kb) -> None:
    """«Новый вид меню» — таблицами, иначе (или если Telegram не принял) обычным текстом."""
    try:
        from bot.services import client_cabinet
        if rich_html and client_cabinet.enabled():
            from bot.utils.rich_view import send as rich_send
            await rich_send(message, rich_html, text, kb)
            return
    except Exception as e:  # noqa: BLE001
        logger.debug("Новый вид экрана: %s", e)
    await safe_edit_or_send(message, text, reply_markup=kb)


def _alerts_toggle_button() -> list[dict[str, str]]:
    from bot.services import health_alerts
    from bot.services.connection_probe import is_licensed
    state = "включены" if health_alerts.is_enabled() else "выключены"
    buttons = [{'text': f'🔔 Оповещения о сбоях: {state}', 'callback_data': 'admin_health_alerts_toggle'}]
    if is_licensed():
        buttons.append({'text': '🧪 Проверка подключений', 'callback_data': 'admin_probe'})
    return buttons


async def _probe_guard(callback: CallbackQuery) -> bool:
    """Только админ и только при наличии лицензии на функцию."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return False
    from bot.services.connection_probe import is_licensed
    if not is_licensed():
        await callback.answer("🧪 Проверка подключений доступна только по лицензии", show_alert=True)
        return False
    return True


# ===== v1.318: проверка работоспособности подключений из подписки =====

def _probe_kb(rows: list[list[tuple[str, str]]], back: str = "admin_extensions_diagnostics"):
    from bot.keyboards.admin_misc import back_button, home_button
    builder = InlineKeyboardBuilder()
    for row in rows:
        builder.row(*[InlineKeyboardButton(text=t, callback_data=c) for t, c in row])
    builder.row(back_button(back), home_button())
    return builder.as_markup()


async def _render_probe_menu(callback: CallbackQuery):
    from bot.services import connection_probe as cp
    from database.db_keys import get_vpn_key_by_id
    key_id = cp.get_key_id()
    key = get_vpn_key_by_id(key_id) if key_id else None
    xray = cp.find_xray()
    lines = [
        "🧪 <b>Проверка подключений</b>",
        "",
        "Бот берёт подключения одного вашего ключа так, как их получает клиент, и проверяет каждое: "
        "порт, TLS, срок сертификата и (если установлен Xray) реальный трафик.",
        "",
        f"<b>Ключ для проверки:</b> {('#' + str(key_id)) if key else 'не выбран'}",
        f"<b>Реальный тест:</b> {'доступен (Xray найден)' if xray else 'недоступен: Xray не найден на сервере бота'}",
        f"<b>TUIC:</b> {'проверяется (sing-box найден)' if cp.find_singbox() else 'не проверяется: нужен sing-box'}",
        "<b>WireGuard и AmneziaWG:</b> проверяет сам бот",
        f"<b>Автопроверка раз в 15 минут:</b> {'включена' if cp.auto_enabled() else 'выключена'}",
        "",
        "<i>Совет: возьмите свой ключ без жёсткого лимита устройств, бот проверяет с одного IP.</i>",
    ]
    rows = []
    if key:
        rows.append([("▶️ Проверить сейчас", "admin_probe_run")])
    rows.append([("🔑 Выбрать ключ" if not key else "🔑 Сменить ключ", "admin_probe_pick")])
    rows.append([(f"🔔 Автопроверка: {'вкл' if cp.auto_enabled() else 'выкл'}", "admin_probe_auto")])
    await safe_edit_or_send(callback.message, "\n".join(lines), reply_markup=_probe_kb(rows))


@router.callback_query(F.data == "admin_probe")
async def probe_menu(callback: CallbackQuery, state: FSMContext):
    if not await _probe_guard(callback):
        return
    await callback.answer()
    await _render_probe_menu(callback)


@router.callback_query(F.data == "admin_probe_auto")
async def probe_toggle_auto(callback: CallbackQuery, state: FSMContext):
    if not await _probe_guard(callback):
        return
    from bot.services import connection_probe as cp
    cp.set_auto(not cp.auto_enabled())
    await callback.answer("Автопроверка включена" if cp.auto_enabled() else "Автопроверка выключена")
    await _render_probe_menu(callback)


@router.callback_query(F.data == "admin_probe_pick")
async def probe_pick_key(callback: CallbackQuery, state: FSMContext):
    if not await _probe_guard(callback):
        return
    from database.db_keys import get_user_keys_for_display
    await callback.answer()
    keys = get_user_keys_for_display(callback.from_user.id) or []
    if not keys:
        await safe_edit_or_send(
            callback.message,
            "🧪 <b>Ключ для проверки</b>\n\nУ вас нет своих ключей. Создайте ключ для себя "
            "(пробный или купленный) и вернитесь сюда.",
            reply_markup=_probe_kb([], back="admin_probe"),
        )
        return
    rows = [[(f"#{k['id']} · {str(k.get('display_name') or k.get('server_name') or 'ключ')[:30]}",
              f"admin_probe_set:{k['id']}")] for k in keys[:20]]
    await safe_edit_or_send(
        callback.message,
        "🧪 <b>Выберите ключ для проверки</b>\n\nПоказаны ваши ключи. Лучше взять ключ с большим лимитом устройств.",
        reply_markup=_probe_kb(rows, back="admin_probe"),
    )


@router.callback_query(F.data.startswith("admin_probe_set:"))
async def probe_set_key(callback: CallbackQuery, state: FSMContext):
    if not await _probe_guard(callback):
        return
    from bot.services import connection_probe as cp
    from database.db_keys import get_vpn_key_by_id
    try:
        key_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный ключ", show_alert=True)
        return
    key = get_vpn_key_by_id(key_id)
    if not key or int(key.get("telegram_id") or 0) != callback.from_user.id:
        await callback.answer("Ключ не найден или не ваш", show_alert=True)
        return
    cp.set_key_id(key_id)
    await callback.answer("Ключ выбран")
    await _render_probe_menu(callback)


@router.callback_query(F.data == "admin_probe_run")
async def probe_run(callback: CallbackQuery, state: FSMContext):
    if not await _probe_guard(callback):
        return
    from bot.services import connection_probe as cp
    await callback.answer("⏳ Проверяю…")
    await safe_edit_or_send(
        callback.message,
        "🧪 <b>Проверка подключений</b>\n\n⏳ Идёт проверка, это может занять до минуты…",
        reply_markup=_probe_kb([], back="admin_probe"),
    )
    try:
        report = await cp.probe_configured()
    except Exception as e:  # noqa: BLE001
        report = {"results": [], "xray": False, "error": type(e).__name__}
    if report is None:
        await _render_probe_menu(callback)
        return
    await _send_view(
        callback.message, cp.format_report(report), cp.format_report_html(report),
        _probe_kb([[("🔄 Повторить", "admin_probe_run")]], back="admin_probe"),
    )


def _format_ai_diagnostics_block(ai_stats: dict | None) -> list[str]:
    """AI-сервис: доступность + краткая статистика, если сервис отвечает."""
    lines = ["<b>━━ AI-консультант ━━</b>"]
    if ai_stats is None:
        lines.append("🔴 Сервис недоступен (проверьте systemctl status eclipse-ai)")
        return lines

    lines.append("🟢 Сервис доступен")
    for period_key, period_label in (("last_24h", "За 24 часа"), ("all_time", "За всё время")):
        w = ai_stats.get(period_key) or {}
        if not w:
            continue
        lines.append(
            f"{period_label}: {w.get('unique_users', 0)} польз., "
            f"{w.get('total_responses', 0)} ответов, "
            f"{w.get('escalations', 0)} эскалаций ({w.get('escalation_rate_percent', 0)}%), "
            f"👍{w.get('feedback_up', 0)} 👎{w.get('feedback_down', 0)}"
        )
    return lines


def _format_extensions_diagnostics(diagnostics: dict, health_check: dict, ai_stats: dict | None = None,
                                   system_lines: list[str] | None = None) -> str:
    if health_check.get('healthy'):
        health_lines = [
            "<b>━━ Активная проверка конфигурации ━━</b>",
            "✅ Всё работает",
            f"Проверено экранов бота: {health_check.get('checked_pages', 0)} (все текстовые страницы и кнопки на них).",
            "",
        ]
    else:
        issues = health_check.get('issues') or []
        health_lines = [
            "<b>━━ Активная проверка конфигурации ━━</b>",
            f"🔴 Найдены проблемы ({len(issues)})",
        ]
        health_lines.extend(f"• {escape_html(issue)}" for issue in issues[:10])
        if len(issues) > 10:
            health_lines.append(f"• ещё {len(issues) - 10}")
        health_lines.append("")

    ai_lines = _format_ai_diagnostics_block(ai_stats)

    enabled = bool(diagnostics.get('enabled'))
    status_icon = '🟢' if enabled else '⚪'
    directory = Path(str(diagnostics.get('directory') or 'custom_extensions'))
    directory_label = _EXTENSION_STATUS_LABELS.get(
        str(diagnostics.get('directory_status') or ''),
        'неизвестно',
    )

    last_load = diagnostics.get('last_load') or {}
    loaded = list(last_load.get('loaded') or [])
    failed = dict(last_load.get('failed') or {})
    skipped = bool(last_load.get('skipped'))
    reason = str(last_load.get('reason') or '')
    reason_label = _EXTENSION_LOAD_REASON_LABELS.get(reason, reason or 'выполнена')

    files = list(diagnostics.get('files') or [])
    candidates = sum(1 for item in files if item.get('status') == 'candidate')
    invalid = sum(1 for item in files if item.get('status') == 'invalid_filename')
    ignored = sum(1 for item in files if item.get('status') == 'ignored_private')

    lines = [
        "🧩 <b>Диагностика</b>",
        "",
        "🔍 <b>Что проверяется:</b> версия и обновления, база данных, диск, бэкапы, "
        "фоновые задачи, лицензия, панели 3x-ui, Telegram, оплаты, экраны бота, "
        "AI-консультант и кастомные расширения.",
        "",
    ]
    if system_lines:
        lines.extend(system_lines)
        lines.append("")
    lines.extend(health_lines)
    try:
        from bot.services import block_check
        block_lines = block_check.diagnostics_lines()
        if block_lines:
            lines.append("")
            lines.extend(block_lines)
    except Exception:  # noqa: BLE001 — диагностика не должна падать из-за этого блока
        pass
    lines.extend(ai_lines)
    lines.append("")
    lines.append("<b>━━ Кастомные расширения ━━</b>")
    lines.extend([
        f"<b>Загрузка:</b> {status_icon} {'включена' if enabled else 'выключена'}",
        f"<b>Папка:</b> <code>{escape_html(directory.name)}</code> — {escape_html(directory_label)}",
        f"<b>Последняя загрузка:</b> {escape_html(reason_label) if skipped else 'выполнена'}",
        f"<b>Файлы:</b> {len(files)} всего, {candidates} к загрузке, {invalid} с ошибкой имени, {ignored} приватных",
        f"<b>Итог:</b> {len(loaded)} загружено, {len(failed)} с ошибками",
    ])

    if loaded:
        lines.extend(["", "<b>Загружены:</b>"])
        lines.extend(f"• <code>{escape_html(name)}</code>" for name in loaded[:8])
        if len(loaded) > 8:
            lines.append(f"• ещё {len(loaded) - 8}")

    if failed:
        lines.extend(["", "<b>Ошибки:</b>"])
        for filename, error in list(sorted(failed.items()))[:6]:
            short_error = str(error)[:180]
            lines.append(f"• <code>{escape_html(filename)}</code>: {escape_html(short_error)}")
        if len(failed) > 6:
            lines.append(f"• ещё {len(failed) - 6}")

    registrations = dict(diagnostics.get('registrations') or {})
    if registrations:
        lines.extend(["", "<b>Регистрации расширений:</b>"])
        for extension_name, items in list(sorted(registrations.items()))[:8]:
            summary = _format_extension_registration_summary(items)
            lines.append(f"• <code>{escape_html(extension_name)}</code>: {escape_html(summary)}")
        if len(registrations) > 8:
            lines.append(f"• ещё {len(registrations) - 8}")

    text = "\n".join(lines)
    if len(text) > 4000:  # предел сообщения Telegram
        text = text[:3990].rsplit("\n", 1)[0] + "\n…"
    return text


def _format_extension_registration_summary(items: dict) -> str:
    parts: list[str] = []
    for key, label in _EXTENSION_REGISTRATION_LABELS.items():
        count = len(items.get(key) or [])
        if count:
            parts.append(f"{label} {count}")
    return ", ".join(parts) if parts else "нет зарегистрированных объектов"


def _extension_settings_menu_buttons(diagnostics: dict) -> list[dict[str, str]]:
    settings = dict(diagnostics.get('settings') or {})
    buttons: list[dict[str, str]] = []
    for extension_id, fields in sorted(settings.items()):
        if not fields:
            continue
        token = _extension_ui_token('extension', extension_id)
        buttons.append({
            'text': f'🧩 {extension_id}',
            'callback_data': f'admin_ext_settings:{token}',
        })
    return buttons


@router.callback_query(F.data.startswith("admin_ext_settings:"))
async def show_extension_settings(callback: CallbackQuery, state: FSMContext):
    """Shows settings of one custom extension."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    token_data = _resolve_extension_ui_token(callback, 'extension')
    if token_data is None:
        await callback.answer("Обновите экран расширений", show_alert=True)
        return
    await state.clear()
    extension_id = str(token_data['extension_id'])
    await _render_extension_settings_screen(callback.message, extension_id)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_ext_edit:"))
async def edit_extension_setting(callback: CallbackQuery, state: FSMContext):
    """Starts FSM editing for one extension setting."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    token_data = _resolve_extension_ui_token(callback, 'field')
    if token_data is None:
        await callback.answer("Обновите экран расширений", show_alert=True)
        return

    extension_id = str(token_data['extension_id'])
    field_key = str(token_data['field_key'])
    from bot.utils.extension_settings import get_extension_setting_field

    field = get_extension_setting_field(extension_id, field_key)
    if field['type'] == 'choice':
        await safe_edit_or_send(
            callback.message,
            _format_extension_choice_text(extension_id, field),
            reply_markup=_extension_choice_kb(extension_id, field_key),
        )
        await callback.answer()
        return
    if field['type'] == 'bool':
        await callback.answer("Используйте переключатель", show_alert=True)
        return

    await state.set_state(AdminStates.extension_setting_value)
    await state.update_data(
        extension_id=extension_id,
        field_key=field_key,
        editing_message=callback.message,
    )
    await safe_edit_or_send(
        callback.message,
        _format_extension_setting_edit_prompt(extension_id, field),
        reply_markup=_extension_setting_cancel_kb(extension_id),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin_ext_set:"))
async def set_extension_setting(callback: CallbackQuery, state: FSMContext):
    """Saves a quick setting value from button callbacks."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    token_data = _resolve_extension_ui_token(callback, 'set')
    if token_data is None:
        await callback.answer("Обновите экран расширений", show_alert=True)
        return
    extension_id = str(token_data['extension_id'])
    field_key = str(token_data['field_key'])
    value = token_data['value']
    from bot.utils.extension_settings import save_extension_setting

    try:
        save_extension_setting(extension_id, field_key, value)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return

    await state.clear()
    await _render_extension_settings_screen(callback.message, extension_id)
    await callback.answer("Сохранено")


@router.callback_query(F.data.startswith("admin_ext_clear:"))
async def clear_extension_setting(callback: CallbackQuery, state: FSMContext):
    """Clears a saved extension setting value."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    token_data = _resolve_extension_ui_token(callback, 'field')
    if token_data is None:
        await callback.answer("Обновите экран расширений", show_alert=True)
        return
    extension_id = str(token_data['extension_id'])
    field_key = str(token_data['field_key'])
    from bot.utils.extension_settings import clear_extension_setting

    clear_extension_setting(extension_id, field_key)
    await state.clear()
    await _render_extension_settings_screen(callback.message, extension_id)
    await callback.answer("Очищено")


@router.message(AdminStates.extension_setting_value, ~F.text.startswith('/'))
async def save_extension_setting_from_message(message: Message, state: FSMContext):
    """Saves an extension setting from admin plain text input."""
    if not is_admin(message.from_user.id):
        return

    data = await state.get_data()
    extension_id = data.get('extension_id')
    field_key = data.get('field_key')
    editing_message = data.get('editing_message')
    if not extension_id or not field_key:
        await state.clear()
        from bot.keyboards.admin_misc import home_only_kb
        await safe_edit_or_send(message, "❌ Ошибка состояния.", force_new=True, reply_markup=home_only_kb())
        return

    from bot.utils.extension_settings import (
        get_extension_setting_field,
        parse_extension_setting_input,
        save_extension_setting,
    )

    field = get_extension_setting_field(str(extension_id), str(field_key))
    raw_value = get_message_text_for_storage(message, 'plain')
    try:
        value = parse_extension_setting_input(field, raw_value)
        save_extension_setting(str(extension_id), str(field_key), value)
    except ValueError as exc:
        target = editing_message or message
        await safe_edit_or_send(
            target,
            _format_extension_setting_edit_prompt(str(extension_id), field, error=str(exc)),
            reply_markup=_extension_setting_cancel_kb(str(extension_id)),
            force_new=editing_message is None,
        )
        return

    try:
        await message.delete()
    except Exception:
        pass
    await state.clear()

    if editing_message:
        await _render_extension_settings_screen(editing_message, str(extension_id))
    else:
        await _render_extension_settings_screen(message, str(extension_id), force_new=True)


def _format_extension_settings_text(extension_id: str) -> str:
    from bot.utils.extension_settings import get_extension_settings_state

    states = get_extension_settings_state(extension_id)
    lines = [
        "🧩 <b>Настройки расширения</b>",
        "",
        f"<b>Расширение:</b> <code>{escape_html(extension_id)}</code>",
    ]
    if not states:
        lines.extend(["", "У расширения нет редактируемых настроек."])
        return "\n".join(lines)

    lines.append("")
    for item in states:
        field = item['field']
        label = escape_html(str(field.get('label') or field.get('key')))
        display = escape_html(str(item.get('display_value') or ''))
        warning = " ⚠️" if item.get('is_saved_invalid') else ""
        lines.append(f"• <b>{label}</b>: <code>{display}</code>{warning}")
        if item.get('is_saved_invalid'):
            lines.append("  <i>Сохранённое значение не подходит к текущему описанию поля, используется значение по умолчанию.</i>")
        help_text = str(field.get('help') or '').strip()
        if help_text:
            lines.append(f"  <i>{escape_html(help_text)}</i>")
    return "\n".join(lines)


def _format_extension_choice_text(extension_id: str, field: dict) -> str:
    return (
        "🧩 <b>Выбор значения расширения</b>\n\n"
        f"<b>Расширение:</b> <code>{escape_html(extension_id)}</code>\n"
        f"<b>Поле:</b> {escape_html(str(field.get('label') or field.get('key')))}"
    )


def _format_extension_setting_edit_prompt(extension_id: str, field: dict, *, error: str = '') -> str:
    from bot.utils.extension_settings import get_extension_settings_state

    state = next(
        (item for item in get_extension_settings_state(extension_id) if item['field']['key'] == field['key']),
        None,
    )
    current = state.get('display_value') if state else field.get('default', '')
    lines = [
        "✏️ <b>Изменение настройки расширения</b>",
        "",
        f"<b>Расширение:</b> <code>{escape_html(extension_id)}</code>",
        f"<b>Поле:</b> {escape_html(str(field.get('label') or field.get('key')))}",
        f"<b>Текущее значение:</b> <code>{escape_html(str(current))}</code>",
    ]
    help_text = str(field.get('help') or '').strip()
    placeholder = str(field.get('placeholder') or '').strip()
    if help_text:
        lines.extend(["", escape_html(help_text)])
    if placeholder:
        lines.append(f"<i>Пример: {escape_html(placeholder)}</i>")
    if error:
        lines.extend(["", f"❌ <b>Ошибка:</b> {escape_html(error)}"])
    lines.extend(["", "Отправьте новое значение одним сообщением."])
    return "\n".join(lines)


async def _render_extension_settings_screen(target, extension_id: str, *, force_new: bool = False) -> None:
    await safe_edit_or_send(
        target,
        _format_extension_settings_text(extension_id),
        reply_markup=_extension_settings_kb(extension_id),
        force_new=force_new,
    )


def _extension_settings_kb(extension_id: str):
    from bot.utils.extension_settings import get_extension_settings_state

    builder = InlineKeyboardBuilder()
    for item in get_extension_settings_state(extension_id):
        field = item['field']
        key = field['key']
        label = _short_button_label(str(field.get('label') or key))
        field_type = field['type']
        if field_type == 'bool':
            current = bool(item.get('value'))
            true_token = _extension_ui_token('set', extension_id, key, True)
            false_token = _extension_ui_token('set', extension_id, key, False)
            builder.row(
                InlineKeyboardButton(
                    text=(f'🟢 {label}: Включено' if current else f'⚪ {label}: Включено'),
                    callback_data=f'admin_ext_set:{true_token}',
                ),
                InlineKeyboardButton(
                    text=(f'⚪ {label}: Выключено' if current else f'🔴 {label}: Выключено'),
                    callback_data=f'admin_ext_set:{false_token}',
                ),
            )
        elif field_type == 'choice':
            token = _extension_ui_token('field', extension_id, key)
            builder.row(InlineKeyboardButton(text=f'🎚 {label}', callback_data=f'admin_ext_edit:{token}'))
        elif field_type == 'secret':
            token = _extension_ui_token('field', extension_id, key)
            builder.row(
                InlineKeyboardButton(text=f'🔐 Изменить: {label}', callback_data=f'admin_ext_edit:{token}'),
                InlineKeyboardButton(text='🧹 Очистить', callback_data=f'admin_ext_clear:{token}'),
            )
        else:
            token = _extension_ui_token('field', extension_id, key)
            builder.row(InlineKeyboardButton(text=f'✏️ {label}', callback_data=f'admin_ext_edit:{token}'))
    builder.row(
        InlineKeyboardButton(text='⬅️ Назад', callback_data='admin_extensions_diagnostics'),
        InlineKeyboardButton(text='🈴 На главную', callback_data='start'),
    )
    return builder.as_markup()


def _extension_choice_kb(extension_id: str, field_key: str):
    from bot.utils.extension_settings import get_extension_config, get_extension_setting_field

    field = get_extension_setting_field(extension_id, field_key)
    current = get_extension_config(extension_id).get(field_key)
    builder = InlineKeyboardBuilder()
    for choice in field.get('choices') or []:
        value = choice['value']
        token = _extension_ui_token('set', extension_id, field_key, value)
        prefix = '🟢' if value == current else '⚪'
        builder.row(InlineKeyboardButton(text=f"{prefix} {choice['label']}", callback_data=f'admin_ext_set:{token}'))
    back_token = _extension_ui_token('extension', extension_id)
    builder.row(
        InlineKeyboardButton(text='⬅️ Назад', callback_data=f'admin_ext_settings:{back_token}'),
        InlineKeyboardButton(text='🈴 На главную', callback_data='start'),
    )
    return builder.as_markup()


def _extension_setting_cancel_kb(extension_id: str):
    token = _extension_ui_token('extension', extension_id)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text='❌ Отмена', callback_data=f'admin_ext_settings:{token}'))
    return builder.as_markup()


def _extension_ui_token(kind: str, extension_id: str, field_key: str = '', value: object = None) -> str:
    raw = f'{kind}|{extension_id}|{field_key}|{repr(value)}'
    token = hashlib.sha1(raw.encode('utf-8'), usedforsecurity=False).hexdigest()[:14]
    _EXTENSION_UI_TOKENS[token] = {
        'kind': kind,
        'extension_id': extension_id,
        'field_key': field_key,
        'value': value,
    }
    return token


def _resolve_extension_ui_token(callback: CallbackQuery, expected_kind: str) -> dict[str, object] | None:
    data_text = str(callback.data or '')
    token = data_text.split(':', 1)[1] if ':' in data_text else ''
    data = _EXTENSION_UI_TOKENS.get(token)
    if not data or data.get('kind') != expected_kind:
        return None
    return data


def _short_button_label(label: str, limit: int = 34) -> str:
    text = label.strip()
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + '…'


@router.callback_query(F.data.startswith("admin_select_bot_mode:"))
async def admin_select_bot_mode(callback: CallbackQuery, state: FSMContext):
    """Opens confirmation only when selecting another mode."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    target = callback.data.split(":", 1)[1]
    if target not in ('subscription', 'key'):
        await callback.answer("⛔ Недопустимое значение", show_alert=True)
        return

    from bot.services.vpn_api import get_bot_mode
    current = get_bot_mode()
    if target == current:
        label = "📡 Подписка" if target == 'subscription' else "🔑 Ключи"
        await callback.answer(f"Режим уже выбран: {label}")
        return

    await _show_bot_mode_confirm(callback, target)


@router.callback_query(F.data == "admin_toggle_bot_mode")
async def admin_toggle_bot_mode(callback: CallbackQuery, state: FSMContext):
    """Compatible toggle for old posts."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from bot.services.vpn_api import get_bot_mode
    current = get_bot_mode()
    target = 'key' if current == 'subscription' else 'subscription'
    await _show_bot_mode_confirm(callback, target)


@router.callback_query(F.data.startswith("admin_set_bot_mode:"))
@regular_panel_operation
async def admin_set_bot_mode(callback: CallbackQuery, state: FSMContext):
    """Saves the new bot operating mode in settings."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    target = callback.data.split(":", 1)[1]
    if target not in ('subscription', 'key'):
        await callback.answer("⛔ Недопустимое значение", show_alert=True)
        return

    from database.db_settings import set_setting
    set_setting('bot_mode', target)
    logger.info(
        f"Bot mode переключён в '{target}' администратором {callback.from_user.id}"
    )
    label = "📡 Подписка" if target == 'subscription' else "🔑 Ключи"
    await callback.answer(f"✅ Режим установлен: {label}", show_alert=True)
    await show_bot_settings(callback, state)






# ============================================================================
# MANUAL UPDATE OF THE BOT (COMMAND /UPDATE)
# ============================================================================

@router.message(Command("license_create"))
async def license_create_cmd(message: Message):
    """Скрытая команда: /license_create Имя_партнёра тариф [дней]"""
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=3)
    if len(parts) < 3:
        await message.answer(
            "Использование: <code>/license_create Имя_партнёра тариф [дней]</code>\n\n"
            "Тариф: <code>basic</code> или <code>full</code>. Дней не указано — бессрочная лицензия.",
            parse_mode="HTML",
        )
        return
    partner_name = parts[1]
    tier = parts[2].lower()
    duration_days = None
    if len(parts) > 3:
        try:
            duration_days = int(parts[3])
        except ValueError:
            await message.answer("❌ Число дней должно быть целым числом.")
            return
    if tier not in ("basic", "full"):
        await message.answer("❌ Тариф должен быть <code>basic</code> или <code>full</code>.", parse_mode="HTML")
        return
    from database.db_licenses import create_partner_license
    license_key = create_partner_license(partner_name, tier, duration_days)
    duration_text = days_ru(duration_days) if duration_days else "бессрочно"
    await message.answer(
        f"✅ <b>Лицензия создана</b>\n\n"
        f"Партнёр: {escape_html(partner_name)}\n"
        f"Тариф: {tier}\n"
        f"Срок: {duration_text}\n\n"
        f"Ключ (отправь партнёру для вставки в его secrets.env как LICENSE_KEY):\n"
        f"<code>{license_key}</code>",
        parse_mode="HTML",
    )


@router.message(Command("license_list"))
async def license_list_cmd(message: Message):
    """Скрытая команда: показывает список всех лицензий партнёров."""
    if not is_admin(message.from_user.id):
        return
    from database.db_licenses import list_partner_licenses
    licenses = list_partner_licenses()
    if not licenses:
        await message.answer("Лицензий пока нет.")
        return
    lines = ["📋 <b>Лицензии партнёров:</b>\n"]
    for lic in licenses:
        status = "✅ активна" if lic["is_active"] else "🚫 деактивирована"
        expires = lic["expires_at"] or "бессрочно"
        lines.append(
            f"<b>{lic['partner_name']}</b> — {lic['tier']} — {status}\n"
            f"  <code>{lic['license_key']}</code>\n"
            f"  до: {expires}\n"
        )
    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3990] + "\n\n… (список обрезан)"
    await message.answer(text, parse_mode="HTML")


@router.message(Command("license_extend"))
async def license_extend_cmd(message: Message):
    """Скрытая команда: /license_extend КЛЮЧ дней"""
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("Использование: <code>/license_extend КЛЮЧ дней</code>", parse_mode="HTML")
        return
    license_key, days_str = parts[1], parts[2]
    try:
        days = int(days_str)
    except ValueError:
        await message.answer("❌ Число дней должно быть целым числом.")
        return
    from database.db_licenses import extend_partner_license
    ok = extend_partner_license(license_key, days)
    if ok:
        await message.answer(f"✅ Лицензия <code>{license_key}</code> продлена на {days} дней.", parse_mode="HTML")
    else:
        await message.answer("❌ Лицензия с таким ключом не найдена.")


@router.message(Command("license_deactivate"))
async def license_deactivate_cmd(message: Message):
    """Скрытая команда: /license_deactivate КЛЮЧ"""
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("Использование: <code>/license_deactivate КЛЮЧ</code>", parse_mode="HTML")
        return
    from database.db_licenses import deactivate_partner_license
    ok = deactivate_partner_license(parts[1])
    if ok:
        await message.answer(f"✅ Лицензия <code>{parts[1]}</code> деактивирована.", parse_mode="HTML")
    else:
        await message.answer("❌ Лицензия с таким ключом не найдена.")


@router.message(Command("license_tariff_create"))
async def license_tariff_create_cmd(message: Message):
    """Скрытая команда: /license_tariff_create Название тариф цена [дней]
    Например: /license_tariff_create "Полный на месяц" full 5000 30
    Дней не указано — бессрочная лицензия при покупке этого тарифа."""
    if not is_admin(message.from_user.id):
        return
    import shlex
    try:
        parts = shlex.split(message.text or "")
    except ValueError:
        await message.answer("❌ Не удалось разобрать команду — проверь кавычки.")
        return
    if len(parts) < 4:
        await message.answer(
            "Использование: <code>/license_tariff_create Название тариф цена [дней]</code>\n\n"
            'Пример: <code>/license_tariff_create "Полный месяц" full 5000 30</code>\n'
            "Тариф: <code>basic</code> или <code>full</code>. Дней не указано — бессрочная лицензия.",
            parse_mode="HTML",
        )
        return
    name = parts[1]
    tier = parts[2].lower()
    try:
        price_rub = float(parts[3])
    except ValueError:
        await message.answer("❌ Цена должна быть числом.")
        return
    duration_days = None
    if len(parts) > 4:
        try:
            duration_days = int(parts[4])
        except ValueError:
            await message.answer("❌ Число дней должно быть целым числом.")
            return
    if tier not in ("basic", "full"):
        await message.answer("❌ Тариф должен быть <code>basic</code> или <code>full</code>.", parse_mode="HTML")
        return
    from database.db_licenses import create_license_tariff
    tariff_id = create_license_tariff(name, tier, price_rub, duration_days)
    duration_text = days_ru(duration_days) if duration_days else "бессрочно"
    await message.answer(
        f"✅ <b>Тариф на лицензию создан</b> (id={tariff_id})\n\n"
        f"Название: {name}\n"
        f"Тариф: {tier}\n"
        f"Цена: {price_rub:.0f} ₽\n"
        f"Срок: {duration_text}\n\n"
        f"Теперь любой пользователь может купить его командой <code>/buy_license</code>.",
        parse_mode="HTML",
    )


@router.message(Command("license_tariff_list"))
async def license_tariff_list_cmd(message: Message):
    """Скрытая команда: список тарифов на лицензии."""
    if not is_admin(message.from_user.id):
        return
    from database.db_licenses import get_active_license_tariffs
    tariffs = get_active_license_tariffs()
    if not tariffs:
        await message.answer("Тарифов на лицензию пока нет. Создай через /license_tariff_create.")
        return
    lines = ["📋 <b>Тарифы на лицензию:</b>\n"]
    for t in tariffs:
        duration_text = f"{t['duration_days']} дн." if t["duration_days"] else "бессрочно"
        lines.append(f"id={t['id']} — {t['name']} — {t['tier']} — {duration_text} — {t['price_rub']:.0f} ₽")
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("license_status"))
async def license_status_cmd(message: Message):
    """Скрытая команда: показывает статус лицензии ЭТОЙ инсталляции."""
    if not is_admin(message.from_user.id):
        return
    from bot.services.license import get_license_key, get_license_tier
    from database.requests import get_setting
    license_key = get_license_key()
    if not license_key:
        from bot.services.license import is_license_server as _is_main
        if _is_main():
            await message.answer("🔓 Главная инсталляция — все функции доступны без лицензии.")
        else:
            await message.answer(
                "🔒 Лицензия не введена — платные функции отключены.\n"
                "Введите код: «💳 Моя лицензия» → «🔑 Ввести код лицензии»."
            )
        return
    tier = get_license_tier()
    expires_at = get_setting("license_expires_at", "") or "бессрочно"
    partner_name = get_setting("license_partner_name", "") or "—"
    checked_at = get_setting("license_checked_at", "") or "ещё не проверялась"
    await message.answer(
        f"🔑 <b>Статус лицензии</b>\n\n"
        f"Ключ: <code>{license_key}</code>\n"
        f"Партнёр: {escape_html(partner_name)}\n"
        f"Тариф: <b>{tier}</b>\n"
        f"Действует до: {expires_at}\n"
        f"Последняя проверка: {checked_at}",
        parse_mode="HTML",
    )


@router.message(Command("update"))
async def admin_update_cmd(message: Message, state: FSMContext):
    """Hidden emergency update command for administrators."""
    if not is_admin(message.from_user.id):
        return
        
    # Check and update remote URL if necessary
    current_remote = get_remote_url()
    if current_remote != GITHUB_REPO_URL and GITHUB_REPO_URL:
        set_remote_url(GITHUB_REPO_URL)
        
    await safe_edit_or_send(message,
        "🔄 <b>Экстренное обновление...</b>\n\n"
        "Загружаю изменения с GitHub..."
    )
    
    success, log_message = await asyncio.to_thread(pull_updates)
    
    if not success:
        await safe_edit_or_send(message,
            f"❌ <b>Ошибка обновления</b>\n\n{log_message}"
        )
        return
        
    logger.info(f"🔄 Бот экстренно обновлён администратором {message.from_user.id} через команду /update")
    
    progress = await safe_edit_or_send(message,
        f"✅ <b>Обновление завершено!</b>\n\n{log_message}\n\n"
        "🔄 Перезапуск бота через 2 секунды...",
        force_new=True
    )
    
    await state.clear()
    await asyncio.sleep(2)
    
    # Install/update dependencies
    success, req_message = await asyncio.to_thread(install_requirements)  # pip не должен блокировать цикл событий
    if not success:
        logger.error(f"Ошибка установки зависимостей: {req_message}")
        await safe_edit_or_send(message,
            f"⚠️ <b>Ошибка установки зависимостей</b>\n\n{req_message}\n\n"
            "Бот не будет перезапущен. Проверьте requirements.txt и попробуйте снова.",
            force_new=True
        )
        return
    
    _remember_progress_message(message.chat.id, getattr(progress, "message_id", None))
    restart_bot(notify_admin_id=message.from_user.id)


# ============================================================================
# BOT UPDATE (INTERFACE)
# ============================================================================

@router.callback_query(F.data == "admin_update_bot")
async def show_update_confirm(callback: CallbackQuery, state: FSMContext):
    """Shows update confirmation."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    # Checking if GitHub is configured
    if not GITHUB_REPO_URL:
        await safe_edit_or_send(callback.message, 
            "❌ <b>GitHub не настроен</b>\n\n"
            "Укажите URL репозитория в файле <code>config.py</code>:\n"
            "<code>GITHUB_REPO_URL = \"https://github.com/user/repo.git\"</code>",
            reply_markup=back_and_home_kb("admin_bot_settings")
        )
        await callback.answer()
        return
    
    # Check and update remote URL if necessary
    current_remote = get_remote_url()
    if current_remote != GITHUB_REPO_URL:
        set_remote_url(GITHUB_REPO_URL)

    # Checking the unlock conditions
    try_unblock()

    if is_update_blocked():
        await safe_edit_or_send(callback.message,
            get_blocked_message(),
            reply_markup=back_and_home_kb("admin_bot_settings")
        )
        await callback.answer()
        return
    
    # Showing a verification message
    await safe_edit_or_send(callback.message, 
        "🔍 <b>Проверка обновлений...</b>\n\n"
        "Подключаюсь к GitHub..."
    )
    
    # Checking for updates
    success, commits_behind, log_text, has_blocking, blocking_commit, is_beta_only = await asyncio.to_thread(check_for_updates)
    
    if not success:
        await safe_edit_or_send(callback.message, 
            f"❌ <b>Ошибка проверки</b>\n\n{log_text}",
            reply_markup=back_and_home_kb("admin_bot_settings")
        )
        await callback.answer()
        return
    
    if commits_behind > 0:
        branch = get_current_branch() or "main"
        target_rev = f"origin/{branch}"
    else:
        target_rev = "HEAD"

    # Экран версии для бота: только номер релиза и changelog, без git-хэшей
    # и сырых сообщений коммитов — это внутренняя информация репозитория,
    # не то, что нужно администратору.
    # Глубина поиска версийного маркера: когда обновлений нет
    # (commits_behind == 0), нельзя ограничиваться одним коммитом — маркер
    # версии может быть на несколько коммитов назад (например, после него
    # шли коммиты документации). В этом случае используем дефолтную глубину,
    # иначе экран не найдёт версию и покажет только счётчик изменений.
    release_screen = _format_release_screen(
        target_rev,
        max_search=max(commits_behind, 1) if commits_behind else None,
    )

    # We save data about the blocking commit in the FSM state
    await state.update_data(
        has_blocking=has_blocking,
        blocking_commit=blocking_commit
    )

    # If there are no updates
    if commits_behind == 0:
        await safe_edit_or_send(callback.message, 
            "✅ <b>Обновление не требуется</b>\n"
            "У вас установлена последняя версия.\n\n"
            f"{release_screen}",
            reply_markup=update_confirm_kb(has_updates=False)
        )
    elif has_blocking and blocking_commit:
        # Install the marked version as a separate update stage.
        from bot.version import parse_bot_release
        blocking_version = parse_bot_release(blocking_commit['message'])
        blocking_label = f"версии {escape_html(blocking_version)}" if blocking_version else "обязательного обновления"

        await safe_edit_or_send(callback.message, 
            f"📦 <b>Доступно обновление</b>\n\n"
            f"{release_screen}\n\n"
            f"Сначала будет установлена сборка {blocking_label} — это важное "
            "обновление, устанавливается отдельным этапом.\n\n"
            "После него бот автоматически перезапустится. Если потребуется "
            "дополнительная настройка, бот сообщит об этом после запуска.",
            reply_markup=update_confirm_kb(has_updates=True, has_blocking=True)
        )
    elif is_beta_only:
        # Beta updates only
        await safe_edit_or_send(callback.message, 
            f"🧪 <b>Доступна бета-версия!</b>\n\n"
            f"{release_screen}\n\n"
            "⚠️ Это тестовая версия. Устанавливайте на свой страх и риск.",
            reply_markup=update_confirm_kb(has_updates=True, has_blocking=False, is_beta_only=True)
        )
    else:
        # There are regular updates
        await safe_edit_or_send(callback.message, 
            f"📦 <b>Доступно обновление</b>\n\n"
            f"{release_screen}\n\n"
            "⚠️ После обновления бот автоматически перезапустится.\n"
            "Это займёт несколько секунд.",
            reply_markup=update_confirm_kb(has_updates=True, has_blocking=False, is_beta_only=False)
        )

    await callback.answer()


@router.callback_query(F.data == "admin_update_bot_confirm")
async def update_bot_confirmed(callback: CallbackQuery, state: FSMContext):
    """Updates and restarts the bot."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    # Check and update remote URL if necessary
    current_remote = get_remote_url()
    if current_remote != GITHUB_REPO_URL:
        set_remote_url(GITHUB_REPO_URL)
    
    # Getting data about a blocking commit from FSM state
    data = await state.get_data()
    has_blocking = data.get('has_blocking', False)
    blocking_commit = data.get('blocking_commit')
    
    if has_blocking and blocking_commit:
        await safe_edit_or_send(callback.message, 
            "🔄 <b>Обновление...</b>\n\n"
            f"Устанавливаю версию <code>{blocking_commit['hash'][:8]}</code>..."
        )
        
        success, message = pull_to_commit(blocking_commit['hash'])
    else:
        # Regular update - git pull
        await safe_edit_or_send(callback.message, 
            "🔄 <b>Обновление...</b>\n\n"
            "Загружаю изменения с GitHub..."
        )
        
        success, message = await asyncio.to_thread(pull_updates)
    
    if not success:
        await safe_edit_or_send(callback.message, 
            f"❌ <b>Ошибка обновления</b>\n\n{message}",
            reply_markup=back_and_home_kb("admin_bot_settings")
        )
        await callback.answer()
        return
    
    # Successful update - show the log and restart
    logger.info(f"🔄 Бот обновлён администратором {callback.from_user.id}")
    
    if has_blocking:
        set_update_blocked()

    await safe_edit_or_send(callback.message,
        f"✅ <b>Обновление завершено!</b>\n\n{message}\n\n"
        "🔄 Перезапуск бота через 2 секунды..."
    )
    
    await callback.answer("Бот перезапускается...", show_alert=True)
    
    # Clearing FSM state
    await state.clear()
    
    # We give time to send the message
    await asyncio.sleep(2)
    
    # Install/update dependencies
    success, req_message = await asyncio.to_thread(install_requirements)  # pip не должен блокировать цикл событий
    if not success:
        logger.error(f"Ошибка установки зависимостей: {req_message}")
        await safe_edit_or_send(callback.message,
            f"⚠️ <b>Ошибка установки зависимостей</b>\n\n{req_message}\n\n"
            "Бот не будет перезапущен. Проверьте requirements.txt и попробуйте снова."
        )
        return
    
    # Restarting the bot
    _remember_progress_message(callback.message.chat.id, callback.message.message_id)
    restart_bot(notify_admin_id=callback.from_user.id)



@router.callback_query(F.data == "admin_force_overwrite")
async def show_force_overwrite(callback: CallbackQuery, state: FSMContext):
    """Shows a warning before a forced overwrite."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    # Checking if GitHub is configured
    if not GITHUB_REPO_URL:
        await safe_edit_or_send(callback.message, 
            "❌ <b>GitHub не настроен</b>\n\n"
            "Укажите URL репозитория в файле <code>config.py</code>:\n"
            "<code>GITHUB_REPO_URL = \"https://github.com/user/repo.git\"</code>",
            reply_markup=back_and_home_kb("admin_bot_settings")
        )
        await callback.answer()
        return
        
    await safe_edit_or_send(callback.message, 
        "⚠️ <b>ПРИНУДИТЕЛЬНАЯ ПЕРЕЗАПИСЬ</b>\n\n"
        f"Все файлы бота (кроме конфигурации и баз данных) будут перезаписаны оригинальными файлами из репозитория:\n<code>{GITHUB_REPO_URL}</code>\n\n"
        "🛑 *Внимание: Все ваши локальные изменения в коде будут безвозвратно потеряны!*\n\n"
        "Вы действительно хотите продолжить?",
        reply_markup=force_overwrite_confirm_kb()
    )
    await callback.answer()


@router.callback_query(F.data == "admin_force_overwrite_confirm")
async def force_overwrite_confirmed(callback: CallbackQuery, state: FSMContext):
    """Performs a forced rewrite and restart of the bot."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    # Check and update remote URL if necessary
    current_remote = get_remote_url()
    if current_remote != GITHUB_REPO_URL and GITHUB_REPO_URL:
        set_remote_url(GITHUB_REPO_URL)
    
    await safe_edit_or_send(callback.message, 
        "🔄 <b>Принудительная перезапись...</b>\n\n"
        "Связываюсь с репозиторием и проверяю обновления..."
    )
    
    # Checking for blocking commits before rewriting
    from bot.utils.git_utils import get_pending_commits_list, find_first_blocking_commit
    
    success_fetch, pending_commits = await asyncio.to_thread(get_pending_commits_list)
    blocking_commit = find_first_blocking_commit(pending_commits) if success_fetch else None
    
    if blocking_commit:
        # There is a blocking commit - we update only to it (via reset --hard)
        success, message = pull_to_commit(blocking_commit['hash'])
        
        if not success:
            await safe_edit_or_send(callback.message, 
                f"❌ <b>Ошибка перезаписи</b>\n\n{message}",
                reply_markup=back_and_home_kb("admin_bot_settings")
            )
            await callback.answer()
            return
        
        # Block updates
        set_update_blocked()
        
        blocking_hash = blocking_commit['hash'][:8]
        
        logger.info(f"🔄 Принудительная перезапись до блокирующего коммита {blocking_hash} администратором {callback.from_user.id}")
        
        await safe_edit_or_send(callback.message, 
            f"✅ <b>Перезапись завершена!</b>\n\n{message}\n\n"
            "После перезапуска бот проверит готовность к следующим обновлениям.\n\n"
            "🔄 Перезапуск бота через 2 секунды..."
        )
    else:
        # No blocking commits - full rewrite
        success, message = await asyncio.to_thread(force_pull_updates)
        
        if not success:
            await safe_edit_or_send(callback.message, 
                f"❌ <b>Ошибка перезаписи</b>\n\n{message}",
                reply_markup=back_and_home_kb("admin_bot_settings")
            )
            await callback.answer()
            return
        
        logger.info(f"🔄 Бот принудительно перезаписан администратором {callback.from_user.id}")
        
        await safe_edit_or_send(callback.message, 
            f"✅ <b>Успешно!</b>\n\n{message}\n\n"
            "🔄 Перезапуск бота через 2 секунды..."
        )
    
    await callback.answer("Бот перезапускается...", show_alert=True)
    
    # Clearing FSM state
    await state.clear()
    
    # We give time to send the message
    await asyncio.sleep(2)
    
    # Install/update dependencies
    success, req_message = await asyncio.to_thread(install_requirements)  # pip не должен блокировать цикл событий
    if not success:
        logger.error(f"Ошибка установки зависимостей: {req_message}")
        await safe_edit_or_send(callback.message,
            f"⚠️ <b>Ошибка установки зависимостей</b>\n\n{req_message}\n\n"
            "Бот не будет перезапущен. Проверьте requirements.txt и попробуйте снова."
        )
        return
    
    # Restarting the bot
    _remember_progress_message(callback.message.chat.id, callback.message.message_id)
    restart_bot(notify_admin_id=callback.from_user.id)


# ============================================================================
# CHANGING TEXTS (STUB)
# ============================================================================

# ============================================================================
# CHANGING TEXTS
# ============================================================================

from bot.states.admin_states import AdminStates

@router.callback_query(F.data == "admin_edit_texts")
async def edit_texts_menu(callback: CallbackQuery, state: FSMContext):
    """Menu for selecting text for editing."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.keyboards.admin import back_and_home_kb
    
    builder = InlineKeyboardBuilder()
    
    builder.row(InlineKeyboardButton(text="📝 Главная страница", callback_data="edit_text:main"))
    builder.row(InlineKeyboardButton(text="📝 Справка (текст)", callback_data="edit_text:help"))
    builder.row(InlineKeyboardButton(text="📝 Текст перед оплатой", callback_data="edit_text:prepayment"))
    builder.row(InlineKeyboardButton(text="📝 Текст выдачи ключа", callback_data="edit_text:key_delivery"))
    builder.row(InlineKeyboardButton(text="📢 Ссылка: Новости", callback_data="edit_link:news"))
    builder.row(InlineKeyboardButton(text="💬 Ссылка: Поддержка", callback_data="edit_link:support"))
    
    builder.row(InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_bot_settings"))
    
    await safe_edit_or_send(callback.message, 
        "✏️ <b>Редактирование текстов</b>\n\n"
        "Выберите, что хотите изменить:",
        reply_markup=builder.as_markup()
    )
    await callback.answer()


@router.callback_query(F.data.startswith("edit_text:"))
async def edit_text_start(callback: CallbackQuery, state: FSMContext):
    """Start editing specific text using a universal editor."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from bot.handlers.admin.message_editor import show_message_editor
    
    key = callback.data.split(":")[1]
    
    # White list of valid keys - protection against injection of an arbitrary settings key
    ALLOWED_KEYS = {
        'main',
        'help',
        'prepayment',
        'key_delivery',
    }
    
    if key not in ALLOWED_KEYS:
        await callback.answer("⛔ Недопустимый параметр", show_alert=True)
        return
    
    # Help texts for each key
    help_texts = {
        'main': (
            "📝 <b>Справка: Текст главной страницы</b>\n\n"
            "Чтобы изменить текст, вернитесь и просто отправьте боту новое сообщение с нужным текстом.\n"
            "Вы можете прикрепить фото/видео.\n\n"
            "Переменные:\n"
            "• <code>%тарифы%</code> — список тарифов с ценами\n"
            "• <code>%без_тарифов%</code> — не добавлять тарифы"
        ),
        'key_delivery': (
            "📝 <b>Справка: Текст выдачи ключа</b>\n\n"
            "Формат: <b>только текст</b> (без фото).\n\n"
            "Переменные:\n"
            "• <code>%ключ_для_копирования%</code> — ссылка или ключ в моноширинном виде для копирования\n"
            "• <code>%ключ_ссылка%</code> — чистая ссылка без code/pre, кликабельная для HTTP/HTTPS подписки\n"
            "• <code>%ключ_ссылка_url%</code> — URL-кодированная ссылка для URL-кнопок\n\n"
            "Можно использовать один тег или оба сразу."
        ),
    }
    
    current_allowed_types = ['text'] if key == 'key_delivery' else ['text', 'photo', 'video', 'animation']
    
    await show_message_editor(
        callback.message, state,
        key=key,
        back_callback='admin_edit_texts',
        help_text=help_texts.get(key),
        allowed_types=current_allowed_types,
    )
    await callback.answer()


# ============================================================================
# EDITING LINK BUTTONS (NEWS, SUPPORT) in JSON help pages
# ============================================================================

import json

def _get_help_button(btn_id: str) -> dict:
    from database.requests import get_page
    row = get_page('help')
    if not row:
        return {}
    buttons_json = row.get('buttons_custom') or row.get('buttons_default', '[]')
    if not buttons_json:
        buttons_json = '[]'
    try:
        buttons = json.loads(buttons_json)
        for btn in buttons:
            if btn.get('id') == btn_id:
                return btn
    except Exception:
        pass
    return {}

def _update_help_button(btn_id: str, updates: dict) -> None:
    from database.requests import get_page, update_page_custom
    row = get_page('help')
    if not row:
        return
    buttons_json = row.get('buttons_custom') or row.get('buttons_default', '[]')
    if not buttons_json:
        buttons_json = '[]'
    try:
        buttons = json.loads(buttons_json)
        found = False
        for btn in buttons:
            if btn.get('id') == btn_id:
                btn.update(updates)
                found = True
                break
        if found:
            update_page_custom('help', buttons=json.dumps(buttons, ensure_ascii=False))
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(f"Error updating help button: {e}")


@router.callback_query(F.data.startswith("edit_link:"))
async def edit_link_menu(callback: CallbackQuery, state: FSMContext):
    """Link button editing menu."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    
    link_type = callback.data.split(":")[1]
    
    if link_type not in ('news', 'support'):
        await callback.answer("⛔ Недопустимый параметр", show_alert=True)
        return
    
    btn_id = f"btn_{link_type}"
    btn_data = _get_help_button(btn_id)
    
    current_url = btn_data.get('action_value', 'Не задано')
    is_hidden = btn_data.get('is_hidden', False)
    
    # Label is stored with '📢' or '💬' emoji, let's try to cut it off if there is one
    raw_label = btn_data.get('label', 'Новости' if link_type == 'news' else 'Поддержка')
    button_name = raw_label[2:] if raw_label.startswith('📢 ') or raw_label.startswith('💬 ') else raw_label
    
    # Titles for the header
    titles = {
        'news': 'Новости',
        'support': 'Поддержка'
    }
    
    hidden_status = "👁️ Скрыта" if is_hidden else "👁️‍🗨️ Показывается"
    
    builder = InlineKeyboardBuilder()
    
    builder.row(InlineKeyboardButton(
        text="🔗 Изменить ссылку",
        callback_data=f"edit_link_url:{link_type}"
    ))
    builder.row(InlineKeyboardButton(
        text=f"{'👁️‍🗨️ Показать' if is_hidden else '👁️ Скрыть'} кнопку",
        callback_data=f"toggle_link_hidden:{link_type}"
    ))
    builder.row(InlineKeyboardButton(
        text=f"✏️ Название: {button_name}",
        callback_data=f"edit_link_name:{link_type}"
    ))
    builder.row(InlineKeyboardButton(
        text="⬅️ Назад",
        callback_data="admin_edit_texts"
    ))
    
    await safe_edit_or_send(callback.message, 
        f"🔗 <b>Редактирование: {titles[link_type]}</b>\n\n"
        f"📍 <b>Ссылка:</b> <code>{current_url}</code>\n"
        f"🏷 <b>Название кнопки:</b> {button_name}\n"
        f"👀 <b>Статус:</b> {hidden_status}",
        reply_markup=builder.as_markup()
    )
    await callback.answer()


@router.callback_query(F.data.startswith("edit_link_url:"))
async def edit_link_url_start(callback: CallbackQuery, state: FSMContext):
    """Start editing the link URL."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    from bot.keyboards.admin import cancel_kb
    
    link_type = callback.data.split(":")[1]
    
    if link_type not in ('news', 'support'):
        await callback.answer("⛔ Недопустимый параметр", show_alert=True)
        return
    
    btn_id = f"btn_{link_type}"
    btn_data = _get_help_button(btn_id)
    current_url = btn_data.get('action_value', 'Не задано')
    
    titles = {
        'news': 'Новости',
        'support': 'Поддержка'
    }
    
    await state.set_state(AdminStates.waiting_for_link_url)
    await state.update_data(editing_btn_id=btn_id, return_to=f"edit_link:{link_type}", editing_message=callback.message)
    
    await safe_edit_or_send(callback.message, 
        f"🔗 <b>Изменение ссылки: {titles[link_type]}</b>\n\n"
        f"📜 <b>Текущая ссылка:</b>\n<code>{current_url}</code>\n\n"
        f"👇 Отправьте новую ссылку (должна начинаться с http:// или https://):",
        reply_markup=cancel_kb(f"edit_link:{link_type}")
    )
    await callback.answer()


@router.message(AdminStates.waiting_for_link_url, ~F.text.startswith('/'))
async def edit_link_url_save(message: Message, state: FSMContext):
    """Saving a new link."""
    if not is_admin(message.from_user.id):
        return
    
    from bot.keyboards.admin import back_and_home_kb, cancel_kb
    from bot.utils.text import get_message_text_for_storage
    
    data = await state.get_data()
    btn_id = data.get('editing_btn_id')
    return_to = data.get('return_to', 'admin_edit_texts')
    editing_message = data.get('editing_message')
    
    if not btn_id:
        await state.clear()
        from bot.keyboards.admin_misc import home_only_kb
        await safe_edit_or_send(message, "❌ Ошибка состояния.", force_new=True, reply_markup=home_only_kb())
        return
    
    new_value = get_message_text_for_storage(message, 'plain')
    
    # URL Validation
    if not new_value.startswith(('http://', 'https://')):
        await safe_edit_or_send(message,
            "❌ <b>Ошибка:</b> Ссылка должна начинаться с <code>http://</code> или <code>https://</code>\n\n"
            f"Вы ввели: <code>{new_value}</code>\n\n"
            "Попробуйте ещё раз или нажмите Отмена.",
            reply_markup=cancel_kb(return_to)
        )
        return
    
    # Deleting a user's message
    try:
        await message.delete()
    except Exception:
        pass

    # WebApp-кнопки Telegram работают только по https:// — для обычного
    # http:// такой выбор технически невозможен, сохраняем сразу как
    # обычную ссылку, не задавая лишнего вопроса.
    if new_value.startswith('https://'):
        await state.update_data(pending_link_value=new_value)
        from aiogram.utils.keyboard import InlineKeyboardBuilder
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(text="🔗 Обычная ссылка", callback_data="confirm_help_link_type:url"))
        builder.row(InlineKeyboardButton(text="📱 WebApp (открыть внутри Telegram)", callback_data="confirm_help_link_type:web_app"))
        builder.row(InlineKeyboardButton(text="❌ Отмена", callback_data=return_to))
        await safe_edit_or_send(
            message,
            f"🔗 <b>Как открывать эту ссылку?</b>\n\n<code>{new_value}</code>\n\n"
            "🔗 <b>Обычная ссылка</b> — откроется в браузере устройства (подходит для сайтов, каналов, соцсетей)\n\n"
            "📱 <b>WebApp</b> — откроется прямо внутри Telegram, без выхода в браузер (подходит для личного кабинета, магазина и т.п.)",
            reply_markup=builder.as_markup(),
        )
        return

    _update_help_button(btn_id, {'action_type': 'url', 'action_value': new_value})
    await state.clear()
    
    # Redrawing the message
    if editing_message:
        try:
            await safe_edit_or_send(editing_message,
                f"✅ <b>Ссылка сохранена!</b>\n\n<code>{new_value}</code>",
                reply_markup=back_and_home_kb(return_to)
            )
        except Exception:
            await safe_edit_or_send(message,
                f"✅ <b>Ссылка сохранена!</b>\n\n<code>{new_value}</code>",
                reply_markup=back_and_home_kb(return_to),
                force_new=True
            )
    else:
        await safe_edit_or_send(message,
            f"✅ <b>Ссылка сохранена!</b>\n\n<code>{new_value}</code>",
            reply_markup=back_and_home_kb(return_to),
            force_new=True
        )


@router.callback_query(F.data.startswith("confirm_help_link_type:"))
async def confirm_help_link_type(callback: CallbackQuery, state: FSMContext):
    """Сохраняет ссылку с выбранным типом кнопки (обычная ссылка / WebApp)."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    from bot.keyboards.admin import back_and_home_kb

    chosen_type = callback.data.split(":", 1)[1]
    data = await state.get_data()
    btn_id = data.get('editing_btn_id')
    new_value = data.get('pending_link_value')
    return_to = data.get('return_to', 'admin_edit_texts')

    if not btn_id or not new_value:
        await callback.answer("❌ Ошибка состояния, попробуйте заново.", show_alert=True)
        await state.clear()
        return

    _update_help_button(btn_id, {'action_type': chosen_type, 'action_value': new_value})
    await state.clear()

    type_label = "📱 WebApp" if chosen_type == "web_app" else "🔗 Обычная ссылка"
    await safe_edit_or_send(
        callback.message,
        f"✅ <b>Ссылка сохранена!</b> ({type_label})\n\n<code>{new_value}</code>",
        reply_markup=back_and_home_kb(return_to),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("toggle_link_hidden:"))
async def toggle_link_hidden(callback: CallbackQuery, state: FSMContext):
    """Switching the visibility of a link button."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    link_type = callback.data.split(":")[1]
    
    if link_type not in ('news', 'support'):
        await callback.answer("⛔ Недопустимый параметр", show_alert=True)
        return
    
    btn_id = f"btn_{link_type}"
    btn_data = _get_help_button(btn_id)
    current_status = btn_data.get('is_hidden', False)
    
    _update_help_button(btn_id, {'is_hidden': not current_status})
    
    # Returning to the link editing menu
    await edit_link_menu(callback, state)


@router.callback_query(F.data.startswith("edit_link_name:"))
async def edit_link_name_start(callback: CallbackQuery, state: FSMContext):
    """Start editing the name of the link button."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    from bot.keyboards.admin import cancel_kb
    
    link_type = callback.data.split(":")[1]
    
    if link_type not in ('news', 'support'):
        await callback.answer("⛔ Недопустимый параметр", show_alert=True)
        return
    
    btn_id = f"btn_{link_type}"
    btn_data = _get_help_button(btn_id)
    
    raw_label = btn_data.get('label', 'Новости' if link_type == 'news' else 'Поддержка')
    current_name = raw_label[2:] if raw_label.startswith('📢 ') or raw_label.startswith('💬 ') else raw_label
    
    titles = {
        'news': 'Новости',
        'support': 'Поддержка'
    }
    
    await state.set_state(AdminStates.waiting_for_link_button_name)
    await state.update_data(editing_btn_id=btn_id, link_type=link_type)
    
    await safe_edit_or_send(callback.message, 
        f"✏️ <b>Изменение названия кнопки: {titles[link_type]}</b>\n\n"
        f"🏷 <b>Текущее название:</b> {current_name}\n\n"
        f"👇 Отправьте новое название для кнопки (максимум 30 символов):",
        reply_markup=cancel_kb(f"edit_link:{link_type}")
    )
    await callback.answer()


@router.message(AdminStates.waiting_for_link_button_name)
async def edit_link_name_save(message: Message, state: FSMContext):
    """Saving the new name of the link button."""
    from bot.keyboards.admin import back_and_home_kb
    
    data = await state.get_data()
    btn_id = data.get('editing_btn_id')
    link_type = data.get('link_type')
    
    if not btn_id:
        await state.clear()
        from bot.keyboards.admin_misc import home_only_kb
        await safe_edit_or_send(message, "❌ Ошибка состояния.", force_new=True, reply_markup=home_only_kb())
        return
    
    from bot.utils.text import get_message_text_for_storage
    
    new_name = get_message_text_for_storage(message, 'plain')[:30]
    
    if len(new_name) < 1:
        await safe_edit_or_send(message,
            "❌ <b>Название не может быть пустым</b>\n\n"
            "Попробуйте ещё раз или нажмите Отмена.",
            reply_markup=back_and_home_kb(f"edit_link:{link_type}" if link_type else "admin_edit_texts")
        )
        return
    
    new_label = f"📢 {new_name}" if link_type == 'news' else f"💬 {new_name}"
    _update_help_button(btn_id, {'label': new_label})
    
    await state.clear()

    try:
        await message.delete()
    except Exception:
        pass
    
    await safe_edit_or_send(message,
        f"✅ <b>Название сохранено!</b>\n\n{new_name}",
        reply_markup=back_and_home_kb(f"edit_link:{link_type}" if link_type else "admin_edit_texts"),
        force_new=True
    )




# ============================================================================
# STOP BOT
# ============================================================================

@router.callback_query(F.data == "admin_stop_bot")
async def show_stop_bot_confirm(callback: CallbackQuery, state: FSMContext):
    """Shows a confirmation window for stopping the bot."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    await safe_edit_or_send(callback.message, 
        "🛑 <b>Остановка бота</b>\n\n"
        "Вы уверены, что хотите остановить бот?\n\n"
        "⚠️ Бот перестанет отвечать на сообщения пользователей "
        "до следующего ручного запуска.",
        reply_markup=stop_bot_confirm_kb()
    )
    await callback.answer()


@router.callback_query(F.data == "admin_stop_bot_confirm")
async def stop_bot_confirmed(callback: CallbackQuery, state: FSMContext):
    """Bot stop confirmation - stops polling."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    await safe_edit_or_send(callback.message, 
        "🛑 <b>Бот останавливается...</b>\n\n"
        "Спасибо за использование!"
    )
    await callback.answer("Бот останавливается...", show_alert=True)
    
    logger.info(f"🛑 Бот остановлен администратором {callback.from_user.id}")
    
    # We give time to send the message
    await asyncio.sleep(1)
    
    # Finishing the script
    sys.exit(0)


# ============================================================================
# DOWNLOADING LOGS
# ============================================================================

@router.callback_query(F.data == "admin_logs_menu")
async def show_logs_menu(callback: CallbackQuery, state: FSMContext):
    """Log download menu."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
        
    await safe_edit_or_send(callback.message, 
        "📥 <b>Скачивание логов</b>\n\n"
        "Выберите какие логи хотите скачать:",
        reply_markup=admin_logs_menu_kb()
    )
    await callback.answer()

@router.callback_query(F.data == "admin_download_log_full")
async def download_log_full(callback: CallbackQuery, state: FSMContext):
    """Download the full log."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    log_path = "logs/bot.log"
    if not os.path.exists(log_path):
        await callback.answer("Файл логов не найден.", show_alert=True)
        return
    
    # We respond to the callback before sending the file to avoid a timeout
    await callback.answer()
    
    await callback.message.answer_document(
        document=FSInputFile(log_path, filename="bot.log"),
        caption="📄 Полный лог бота"
    )
    await callback.answer()

@router.callback_query(F.data == "admin_download_log_errors")
async def download_log_errors(callback: CallbackQuery, state: FSMContext):
    """Downloading a log with errors."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    log_path = "logs/bot.log"
    error_log_path = "logs/errors.log"
    
    if not os.path.exists(log_path):
        await callback.answer("Файл логов не найден.", show_alert=True)
        return
    
    try:
        with open(log_path, 'r', encoding='utf-8') as f_in, open(error_log_path, 'w', encoding='utf-8') as f_out:
            capturing = False
            for line in f_in:
                # Start of a new entry in the log format [2026-...
                if line.startswith('['):
                    if ' [ERROR] ' in line or ' [WARNING] ' in line or ' [CRITICAL] ' in line or ' [EXCEPTION] ' in line:
                        capturing = True
                        f_out.write(line)
                    else:
                        capturing = False
                elif capturing:
                    # Traceback lines
                    f_out.write(line)
    except Exception as e:
        logger.error(f"Ошибка при формировании лога ошибок: {e}")
        await callback.answer("Ошибка при обработке логов.", show_alert=True)
        return
    
    if not os.path.exists(error_log_path) or os.path.getsize(error_log_path) == 0:
        await callback.answer("Ошибок не найдено! 🎉", show_alert=True)
        return
    
    # We respond to the callback before sending the file to avoid a timeout
    await callback.answer()
        
    await callback.message.answer_document(
        document=FSInputFile(error_log_path, filename="errors.log"),
        caption="⚠️ Лог ошибок и предупреждений"
    )


@router.callback_query(F.data == "admin_clear_logs_confirm")
async def confirm_clear_logs(callback: CallbackQuery, state: FSMContext):
    """Shows a warning before clearing logs."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.keyboards.admin import back_button
    
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text="✅ Да, очистить", callback_data="admin_clear_logs_do"))
    builder.row(back_button("admin_logs_menu"))
    
    await safe_edit_or_send(callback.message,
        "🧹 <b>Очистка логов</b>\n\n"
        "Вы уверены, что хотите полностью стереть старые файлы логов и очистить текущие <code>bot.log</code> и <code>errors.log</code>?\n"
        "Это безвозвратное действие.",
        reply_markup=builder.as_markup()
    )
    await callback.answer()

@router.callback_query(F.data == "admin_clear_logs_do")
async def do_clear_logs(callback: CallbackQuery, state: FSMContext):
    """Clears log files."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    
    try:
        import glob
        
        # Clearing current files
        for log_path in ["logs/bot.log", "logs/errors.log"]:
            if os.path.exists(log_path):
                with open(log_path, 'w', encoding='utf-8') as f:
                    f.write("") 
                    
        # Delete old log files (bot.log.1, bot.log.2, etc.)
        for old_log in glob.glob("logs/bot.log.*"):
            if os.path.exists(old_log):
                try:
                    os.remove(old_log)
                except Exception as e:
                    logger.error(f"Не удалось удалить старый лог {old_log}: {e}")
                
        await callback.answer("🧹 Логи успешно очищены!", show_alert=True)
    except Exception as e:
        logger.error(f"Ошибка при очистке логов: {e}")
        await callback.answer(f"❌ Ошибка: {e}", show_alert=True)
    
    await show_logs_menu(callback, state)


# ============================================================================
# Ширина меню (menu_min_width)
# ============================================================================

@router.callback_query(F.data == "admin_menu_width")
async def menu_width_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    from bot.states.admin_states import AdminStates
    from bot.keyboards.admin_settings import integrations_edit_cancel_kb
    from database.requests import get_menu_min_width
    cur = get_menu_min_width()
    await state.set_state(AdminStates.edit_menu_min_width)
    await safe_edit_or_send(
        callback.message,
        "📏 <b>Ширина меню</b>\n\n"
        "Чтобы все меню бота были одной ширины, к коротким текстам добавляется "
        "невидимое заполнение до указанной длины (в символах).\n\n"
        f"Сейчас: <b>{cur if cur else 'выключено'}</b>.\n\n"
        "Пришли число от 10 до 80 (рекомендуется 30–40), или <code>0</code> — выключить.\n"
        "Если пузырь слишком узкий — увеличь число, если слишком широкий (кнопки переносятся) — уменьши.",
        reply_markup=integrations_edit_cancel_kb('admin_bot_settings'),
    )
    await callback.answer()


@router.message(AdminStates.edit_menu_min_width, F.text, ~F.text.startswith('/'))
async def menu_width_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    raw = (message.text or "").strip()
    try:
        val = int(raw)
        if val != 0 and not (10 <= val <= 80):
            raise ValueError
    except ValueError:
        await message.answer("❌ Нужно число от 10 до 80 или 0 (выключить). Попробуй ещё раз.")
        return
    from database.requests import set_menu_min_width
    from bot.middlewares.menu_width import reset_cache
    set_menu_min_width(val)
    reset_cache()
    await state.clear()
    from bot.keyboards.admin_settings import bot_settings_kb
    from bot.services.vpn_api import get_bot_mode
    await message.answer(
        f"✅ Ширина меню: {val if val else 'выключено'}. Откройте любое меню, чтобы оценить.",
        reply_markup=bot_settings_kb(get_bot_mode()),
    )


@router.message(Command("app_secret"))
async def app_secret_cmd(message: Message):
    """v1.161: секрет Android-приложения для пробного периода без капчи.
    /app_secret — статус, /app_secret new — создать новый, /app_secret off — выключить."""
    import secrets as _secrets
    from database.requests import get_setting, set_setting

    if not is_admin(message.from_user.id):
        return
    arg = ((message.text or "").split(maxsplit=1) + [""])[1].strip().lower()
    current = (get_setting("app_client_secret", "") or "").strip()

    if arg == "new":
        new_secret = _secrets.token_urlsafe(24)
        set_setting("app_client_secret", new_secret)
        set_setting("app_client_secret_enforced", "0")
        await message.answer(
            "🔑 <b>Секрет приложения создан</b>\n\n"
            f"<code>{new_secret}</code>\n\n"
            "Строгая проверка пока <b>выключена</b>: старые версии приложения работают как раньше.\n\n"
            "<b>Что делать дальше:</b>\n"
            "1. Добавьте секрет в GitHub Secrets как <code>APP_CLIENT_SECRET</code>\n"
            "2. Выпустите новую версию приложения\n"
            "3. Когда она разойдётся — включите проверку: <code>/app_secret enforce</code>\n\n"
            "🗑 Сообщение с секретом лучше удалить после копирования.",
            parse_mode="HTML",
        )
        return
    if arg == "enforce":
        if not current:
            await message.answer("Сначала создайте секрет: <code>/app_secret new</code>", parse_mode="HTML")
            return
        set_setting("app_client_secret_enforced", "1")
        await message.answer(
            "🔒 Строгая проверка <b>включена</b>\n\n"
            "Пробный период из приложения без верного ключа потребует капчу.\n\n"
            "Отключить: <code>/app_secret soft</code>.",
            parse_mode="HTML",
        )
        return
    if arg == "soft":
        set_setting("app_client_secret_enforced", "0")
        await message.answer("🔓 Строгая проверка выключена, секрет сохранён.", parse_mode="HTML")
        return
    if arg == "off":
        set_setting("app_client_secret", "")
        set_setting("app_client_secret_enforced", "0")
        await message.answer("🔓 Секрет приложения отключён: действует прежняя проверка по заголовку X-Eclipse-App.", parse_mode="HTML")
        return

    enforced = (get_setting("app_client_secret_enforced", "") or "").strip() == "1"
    if not current:
        status = "не задан (проверка только по заголовку X-Eclipse-App)"
    elif enforced:
        status = "задан, строгая проверка включена 🔒"
    else:
        status = "задан, строгая проверка выключена 🔓"
    await message.answer(
        f"🔑 <b>Секрет приложения:</b> {status}\n\n"
        "<code>/app_secret new</code> — создать новый (проверка выключена)\n"
        "<code>/app_secret enforce</code> — включить строгую проверку\n"
        "<code>/app_secret soft</code> — выключить строгую проверку\n"
        "<code>/app_secret off</code> — удалить секрет",
        parse_mode="HTML",
    )


@router.message(Command("powered_by"))
async def powered_by_cmd(message: Message):
    """v1.173: метка «Powered by ECLIPSE». /powered_by — статус, /powered_by off — скрыть
    (только при действующей лицензии), /powered_by on — показать."""
    from bot.services.branding_mark import (
        can_hide_powered_by, is_powered_by_visible, set_powered_by_hidden,
    )

    if not is_admin(message.from_user.id):
        return
    arg = ((message.text or "").split(maxsplit=1) + [""])[1].strip().lower()

    if arg == "off":
        if set_powered_by_hidden(True):
            await message.answer("✅ Метка «Powered by ECLIPSE» отключена в боте и на сайте.")
        else:
            await message.answer(
                "🔒 Отключение метки не входит в вашу лицензию. Обратитесь к поставщику лицензии."
            )
        return
    if arg == "on":
        set_powered_by_hidden(False)
        await message.answer("✅ Метка «Powered by ECLIPSE» включена.")
        return

    status = "показывается" if is_powered_by_visible() else "отключена"
    can = "можно отключить: /powered_by off" if can_hide_powered_by() else "отключение не входит в вашу лицензию"
    await message.answer(f"⚡ Метка «Powered by ECLIPSE»: {status}\n{can}")


@router.message(Command("refund_stars"))
async def refund_stars_cmd(message: Message):
    """v1.196: /refund_stars <номер заказа> — вернуть сумму оплаченного заказа на баланс пользователя
    (физического возврата денег и звёзд нет)."""
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()[1:]
    force = len(parts) == 2 and parts[1].lower() == "force"
    if len(parts) != 1 and not force:
        await message.answer("Использование: <code>/refund_stars НОМЕР_ЗАКАЗА</code>\nСумма заказа вернётся на баланс пользователя.", parse_mode="HTML")
        return
    from database.db_payments import find_order_by_order_id
    order = find_order_by_order_id(parts[0])
    if not order:
        await message.answer("❌ Заказ не найден.")
        return
    # v1.293: по неоплаченному заказу деньги не зачисляются без явного подтверждения
    status = str(order.get("status") or "")
    if status != "paid" and not force:
        await message.answer(
            f"⚠️ Заказ <code>{parts[0]}</code> не в статусе «оплачен» (сейчас: {status or '—'}).\n\n"
            "Если вы уверены, что клиент заплатил (например, заказ вернулся в ожидание после сбоя выдачи), "
            f"повторите: <code>/refund_stars {parts[0]} force</code>",
            parse_mode="HTML",
        )
        return
    from bot.services.balance_reserve import credit_order_to_balance
    cents = credit_order_to_balance(
        parts[0], 'admin_order_refund', parts[0],
        f'Возврат на баланс по заказу {parts[0]} (админ)',
    )
    if cents <= 0:
        await message.answer("ℹ️ Ничего не зачислено: возврат по этому заказу уже сделан или сумма заказа равна нулю.")
        return
    if status == "pending":
        # заказ закрываем, чтобы его не оформили второй раз после возврата
        from database.db_payments import cancel_pending_order
        cancel_pending_order(parts[0])
    await message.answer(
        f"↩️ На баланс пользователя зачислено {format_rub(cents / 100)} по заказу <code>{parts[0]}</code>. "
        "Ключ или подписку, если нужно, отключите вручную.",
        parse_mode="HTML",
    )


@router.message(Command("trial_devices"))
async def trial_devices_cmd(message: Message):
    """v1.190: учёт устройств для пробников.
    /trial_devices — статус и последние блокировки; on/off — включить/выключить;
    unblock <id ключа> — снять блокировку и разрешить это устройство."""
    from bot.services import trial_device as td

    if not is_admin(message.from_user.id):
        return
    from bot.services.license import is_feature_available as _lic_td
    if not _lic_td("trial_period"):
        await message.answer("🔒 Эта функция недоступна без лицензии. Обратитесь к поставщику лицензии.")
        return
    parts = (message.text or "").split()[1:]
    note = ""
    if parts and parts[0].lower() in ("on", "off"):
        td.set_guard_enabled(parts[0].lower() == "on")
        note = "✅ Проверка включена.\n\n" if parts[0].lower() == "on" else "⏸ Проверка выключена.\n\n"
    elif len(parts) == 2 and parts[0].lower() == "unblock" and parts[1].isdigit():
        if td.unblock_key(int(parts[1])):
            note = f"✅ Ключ #{parts[1]} разблокирован, устройство добавлено в исключения.\n\n"
        else:
            note = f"ℹ️ Для ключа #{parts[1]} блокировки нет.\n\n"
    elif parts:
        await message.answer("❌ Не понял. Примеры: /trial_devices, /trial_devices off, /trial_devices unblock 123")
        return

    st = td.stats()
    lines = [
        note + "📱 <b>Учёт устройств для пробников</b>",
        f"Проверка: <b>{'включена' if td.guard_enabled() else 'выключена'}</b>",
        f"Запомнено устройств: {st['devices']}, заблокировано ключей: {st['blocks']}",
    ]
    blocks = td.recent_blocks(10)
    if blocks:
        lines.append("\nПоследние блокировки:")
        for b in blocks:
            device = (b.get('device_label') or b.get('client') or '').strip()
            device_suffix = f", {escape_html(device)}" if device else ""
            lines.append(
                f"• ключ #{b['key_id']} (tg {b.get('tg') or '—'}){device_suffix}, устройство уже было у tg {b.get('owner_tg') or '—'}, "
                f"запросов: {b['hits']}, {b['created_at']}"
            )
        lines.append("\nСнять блокировку: /trial_devices unblock <id ключа>")
    lines.append("\nВыключить: /trial_devices off")
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("devlimit"))
async def devlimit_cmd(message: Message):
    """v1.208: уведомления о лимите устройств.
    /devlimit — статус; /devlimit user on|off; /devlimit admin on|off."""
    from database.requests import get_setting, set_setting

    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").lower().split()[1:]
    if len(parts) == 2:
        what, val = parts
        if what in ("user", "admin") and val in ("on", "off"):
            set_setting(f"device_limit_notify_{what}", "1" if val == "on" else "0")
        else:
            await message.answer("❌ Не понял. Примеры: /devlimit user off, /devlimit admin on")
            return
    user_on = (get_setting("device_limit_notify_user", "1") or "1") != "0"
    admin_on = (get_setting("device_limit_notify_admin", "1") or "1") != "0"
    await message.answer(
        "📱 <b>Уведомления о лимите устройств</b>\n\n"
        f"Пользователю: <b>{'включены' if user_on else 'выключены'}</b>\n"
        "  /devlimit user on — включить\n"
        "  /devlimit user off — выключить\n\n"
        f"Администратору: <b>{'включены' if admin_on else 'выключены'}</b>\n"
        "  /devlimit admin on — включить\n"
        "  /devlimit admin off — выключить\n\n"
        "Пользователь получает сообщение не чаще раза в 6 часов на ключ, "
        "администратор — не чаще раза в сутки на ключ (и не более 10 сообщений в час).\n\n"
        "🛡 Нарушения и наказания: /ipabuse\n"
        "📊 Платформы клиентов: /platforms",
        parse_mode="HTML",
    )


@router.message(Command("sub_mode"))
async def sub_mode_cmd(message: Message):
    """v1.188: режимы выдачи подписки.
    /sub_mode — статус; /sub_mode incy strict|all; /sub_mode hwid strict|friendly."""
    from database.requests import get_setting, set_setting

    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").lower().split()[1:]
    if len(parts) == 2:
        what, val = parts
        if what == "incy" and val in ("strict", "all"):
            set_setting("incy_headers_mode", val)
        elif what == "hwid" and val in ("strict", "friendly"):
            set_setting("sub_cache_on_4xx", "0" if val == "strict" else "1")
        elif what == "seed" and val in ("device", "ip"):
            set_setting("synthetic_hwid_seed", val)
        else:
            await message.answer("❌ Не понял. Примеры: /sub_mode incy strict, /sub_mode hwid friendly, /sub_mode seed device")
            return
    incy = (get_setting("incy_headers_mode", "strict") or "strict")
    hwid = "friendly" if (get_setting("sub_cache_on_4xx", "0") or "0") != "0" else "strict"
    seed = "ip" if (get_setting("synthetic_hwid_seed", "device") or "device") == "ip" else "device"
    await message.answer(
        "⚙️ <b>Режимы подписки</b>\n\n"
        f"INCY: <b>{'только свои заголовки (по умолчанию)' if incy == 'strict' else 'все заголовки панели'}</b>\n"
        "  /sub_mode incy strict — убрать из ответа INCY заголовки, понятные только Happ\n"
        "  /sub_mode incy all — как раньше\n\n"
        f"Лимит устройств: <b>{'строгий (по умолчанию)' if hwid == 'strict' else 'мягкий'}</b>\n"
        "  /sub_mode hwid strict — если панель отказала (404/403), не подменять ответ сохранённой копией\n"
        "  /sub_mode hwid friendly — как раньше\n\n"
        f"Идентификатор для клиентов без HWID (Karing и т.п.): <b>{'по устройству (по умолчанию)' if seed == 'device' else 'по IP'}</b>\n"
        "  /sub_mode seed device — не зависит от сети, смена Wi-Fi/мобильной сети не занимает новое место\n"
        "  /sub_mode seed ip — прежнее поведение: каждый новый IP считается новым устройством",
        parse_mode="HTML",
    )
