"""
Handlers for deleting keys and synchronizing remote keys (admin panel).
"""
from aiogram import Router, F
from aiogram.types import CallbackQuery
import logging
import json

from bot.utils.text import safe_edit_or_send
from bot.keyboards.admin_users import (
    key_delete_confirm_kb,
    sync_deleted_menu_kb,
    sync_deleted_panel_confirm_kb,
    sync_deleted_db_confirm_kb,
    user_view_kb,
    users_menu_kb
)
from database.requests import (
    get_vpn_key_by_id,
    delete_vpn_key,
    get_user_vpn_keys,
    get_active_servers,
    get_all_servers,
    get_users_stats
)
from bot.services.vpn_api import get_client_from_server_data
from bot.services.panel_sync_coordinator import regular_panel_operation

logger = logging.getLogger(__name__)
router = Router()
from bot.utils.admin import is_admin as _is_admin_guard
router.callback_query.filter(lambda c: _is_admin_guard(c.from_user.id))
router.message.filter(lambda m: m.from_user is not None and _is_admin_guard(m.from_user.id))


# Removing one key ────────────────────────────

@router.callback_query(F.data.startswith('admin_key_delete_ask:'))
async def on_key_delete_ask(callback: CallbackQuery):
    """Confirmation of deletion of an individual key."""
    key_id = int(callback.data.split(':')[1])
    key = get_vpn_key_by_id(key_id)

    if not key:
        await callback.answer("❌ Ключ не найден.", show_alert=True)
        return

    user_telegram_id = key.get('telegram_id', 0)

    await safe_edit_or_send(
        callback.message,
        f"⚠️ <b>Внимание!</b>\n\nВы действительно хотите удалить ключ <code>#{key_id}</code>?\n"
        f"Он будет безвозвратно удален из БД и навсегда удален с VPN-сервера.",
        reply_markup=key_delete_confirm_kb(key_id, user_telegram_id)
    )
    await callback.answer()


@router.callback_query(F.data.startswith('admin_key_delete_confirm:'))
@regular_panel_operation
async def on_key_delete_confirm(callback: CallbackQuery):
    """Deleting a key: first from the database, then from the panel."""
    key_id = int(callback.data.split(':')[1])
    key = get_vpn_key_by_id(key_id)

    if not key:
        await callback.answer("❌ Ключ уже был удален.", show_alert=True)
        return

    user_telegram_id = key.get('telegram_id', 0)

    # 1. First we remove it from the database - this is the main source of truth
    delete_vpn_key(key_id)
    logger.info(f"Ключ #{key_id} удалён из БД (админ)")

    # 2. Then we try to remove it from the panel if the key has been linked
    panel_deleted = await _delete_key_from_panel(key)

    status = "✅ Ключ удалён из БД и с панели" if panel_deleted else "✅ Ключ удалён из БД"
    await callback.answer(status, show_alert=True)

    # Returning to the user profile
    if user_telegram_id:
        from database.requests import get_user_by_telegram_id
        user = get_user_by_telegram_id(user_telegram_id)
        if user:
            keys = get_user_vpn_keys(user['id'])
            await safe_edit_or_send(
                callback.message,
                f"👤 Профиль пользователя: <b>{user.get('username', 'Нет')}</b> (ID: <code>{user['telegram_id']}</code>)",
                reply_markup=user_view_kb(
                    user['telegram_id'],
                    keys,
                    bool(user.get('is_banned', 0)),
                    user.get('balance_cents', 0),
                    user.get('referral_coefficient', 1.0)
                )
            )
            return

    # Fallback - user menu
    stats = get_users_stats()
    await safe_edit_or_send(
        callback.message,
        "👥 <b>Управление пользователями</b>",
        reply_markup=users_menu_kb(stats)
    )


async def _delete_key_from_panel(key: dict) -> bool:
    """Removes a key from the panel, taking into account subscription keys in all inbound."""
    key_id = key.get('id')
    if not (key.get('server_active') and key.get('host')):
        return False

    is_subscription_key = bool(key.get('sub_id') and key.get('panel_email'))
    is_single_key = bool(key.get('panel_inbound_id') and key.get('client_uuid'))
    if not (is_subscription_key or is_single_key):
        return False

    try:
        server_data = _build_server_data(key)
        client = get_client_from_server_data(server_data)

        if is_subscription_key:
            deleted_count = await client.delete_clients_by_email_on_server(key['panel_email'])
            if deleted_count > 0:
                logger.info(
                    f"Ключ #{key_id} удалён с панели {key.get('server_name')} "
                    f"по panel_email={key.get('panel_email')} ({deleted_count} inbound/client)"
                )
                return True
            logger.warning(
                f"Ключ #{key_id} не найден на панели {key.get('server_name')} "
                f"по panel_email={key.get('panel_email')}"
            )
            return False

        await client.delete_client(key['panel_inbound_id'], key['client_uuid'])
        logger.info(f"Ключ #{key_id} удалён с панели {key.get('server_name')}")
        return True
    except Exception as e:
        logger.warning(f"Не удалось удалить ключ #{key_id} с панели: {e}")
        return False


# ──────────────────── Synchronizing remote keys ────────────────────────

@router.callback_query(F.data == 'admin_sync_deleted_menu')
async def on_sync_deleted_menu(callback: CallbackQuery):
    """Submenu for synchronizing remote keys."""
    await safe_edit_or_send(
        callback.message,
        "🗑️ <b>Синхронизация удалённых ключей</b>\n\n"
        "Выберите действие:\n"
        "1. <b>Очистить панель</b>: удаляет с VPN-серверов ключи, которых <b>нет в нашей базе</b>.\n"
        "2. <b>Очистить базу</b>: удаляет из нашей БД ключи, которых <b>нет на VPN-серверах</b>.\n\n"
        "⚠️ <b>Внимание: обе операции необратимы!</b>",
        reply_markup=sync_deleted_menu_kb()
    )
    await callback.answer()


# ──────────────── Cleaning the panel (remove orphans from servers) ─────────────────

@router.callback_query(F.data == 'admin_sync_deleted_panel_ask')
async def on_sync_deleted_panel_ask(callback: CallbackQuery):
    """We ask for confirmation to clean the panel."""
    await safe_edit_or_send(
        callback.message,
        "🧹 <b>Очистка панели</b>\n\n"
        "Вы собираетесь удалить с VPN-серверов ключи (почты которых начинаются на <code>user_</code>), "
        "которых нет в базе данных этого бота.\n\n"
        "Вы уверены?",
        reply_markup=sync_deleted_panel_confirm_kb()
    )
    await callback.answer()


def _bot_client_user_id(email: str) -> int | None:
    """Достаёт id пользователя из email клиента, созданного ботом: user_<id>."""
    if not email:
        return None
    lowered = email.strip().lower()
    if not lowered.startswith("user_"):
        return None
    tail = lowered[len("user_"):]
    digits = ""
    for ch in tail:
        if ch.isdigit():
            digits += ch
        else:
            break
    return int(digits) if digits else None


async def collect_orphaned_panel_clients() -> dict:
    """Собирает клиентов панели, которых нет в БД бота, и делит их на две группы.

    Ничего не удаляет — только читает панель и базу.

    * ``deletable`` — email вида ``user_<id>``, и такого пользователя в боте нет:
      это мусор, его можно удалить.
    * ``protected`` — email указывает на существующего пользователя, а записи
      ключа в базе нет. Такое обычно означает потерянную запись у оплаченного
      клиента: удаление отнимет доступ. Таких клиентов никогда не удаляем
      автоматически, только показываем администратору.
    """
    servers = get_active_servers()

    from database.connection import get_db
    with get_db() as conn:
        rows = conn.execute(
            "SELECT LOWER(panel_email) as email FROM vpn_keys WHERE panel_email IS NOT NULL"
        ).fetchall()
        user_rows = conn.execute("SELECT id FROM users").fetchall()
    db_emails_all = {r['email'] for r in rows}
    known_user_ids = {int(r['id']) for r in user_rows}

    deletable: list[dict] = []
    protected: list[dict] = []
    failed_servers: list[dict] = []

    for server in servers:
        try:
            client = get_client_from_server_data(server)
            inbounds = await client.get_inbounds()

            for inbound in inbounds:
                inbound_id = inbound['id']
                settings = json.loads(inbound.get('settings', '{}'))
                clients = settings.get('clients', [])

                for cl in clients:
                    cl_email = cl.get('email', '') or ''
                    lowered = cl_email.lower()
                    if not lowered.startswith('user_') or lowered in db_emails_all:
                        continue
                    user_id = _bot_client_user_id(cl_email)
                    item = {
                        'server_id': server['id'],
                        'server_name': server.get('name') or str(server['id']),
                        'inbound_id': inbound_id,
                        'email': cl_email,
                        'uuid': cl.get('id') or cl.get('password'),
                        'user_id': user_id,
                    }
                    if user_id is not None and user_id in known_user_ids:
                        protected.append(item)
                    else:
                        deletable.append(item)

        except Exception as e:
            logger.error(f"Очистка панели: ошибка связи с {server['name']}: {e}")
            failed_servers.append({'id': server['id'], 'name': server['name']})

    return {
        'deletable': deletable,
        'protected': protected,
        'failed_servers': failed_servers,
    }


def _write_orphan_log(items: list[dict]) -> str:
    """Пишет список удаляемых клиентов в logs/, чтобы удаление можно было отменить вручную."""
    from datetime import datetime, timezone
    from pathlib import Path

    project_root = Path(__file__).resolve().parents[3]
    logs_dir = project_root / 'logs'
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    path = logs_dir / f'panel_orphans_{stamp}.txt'
    lines = [
        '# Клиенты панели, удалённые как сироты. Для восстановления потребуются',
        '# server/inbound/uuid и настройки клиента из панели.',
        f'# время (UTC): {stamp}',
    ]
    for item in items:
        lines.append(
            f"server={item['server_name']} inbox={item['inbound_id']} "
            f"email={item['email']} uuid={item['uuid']}"
        )
    path.write_text("\n".join(lines) + "\n", encoding='utf-8')
    return str(path)


async def delete_orphaned_panel_clients(items: list[dict]) -> dict:
    """Удаляет ровно переданных клиентов-сирот; защищённых не трогает никогда."""
    if not items:
        return {'deleted_count': 0, 'errors_count': 0, 'failed_servers': [], 'log_path': ''}

    log_path = _write_orphan_log(items)

    by_server: dict[int, list[dict]] = {}
    for item in items:
        by_server.setdefault(int(item['server_id']), []).append(item)

    servers = {int(s['id']): s for s in get_active_servers()}
    deleted_count = 0
    errors_count = 0
    failed_servers: list[dict] = []

    for server_id, server_items in by_server.items():
        server = servers.get(server_id)
        if not server:
            failed_servers.append({'id': server_id, 'name': str(server_id)})
            continue
        try:
            client = get_client_from_server_data(server)
            for item in server_items:
                try:
                    await client.delete_client(item['inbound_id'], item['uuid'])
                    deleted_count += 1
                    logger.info(
                        "Очистка панели: удалён сирота %s с %s", item['email'], item['server_name']
                    )
                except Exception as e:
                    logger.error(f"Очистка панели: ошибка удаления {item['email']}: {e}")
                    errors_count += 1
        except Exception as e:
            logger.error(f"Очистка панели: ошибка связи с {server['name']}: {e}")
            failed_servers.append({'id': server['id'], 'name': server['name']})

    return {
        'deleted_count': deleted_count,
        'errors_count': errors_count,
        'failed_servers': failed_servers,
        'log_path': log_path,
    }


async def cleanup_orphaned_panel_clients() -> dict:
    """Совместимость с планировщиком: собрать сирот и удалить только безопасных.

    Возвращает ``deleted_count``, ``errors_count``, ``failed_servers`` и
    ``protected_count`` — сколько клиентов реальных пользователей не тронуто.
    """
    found = await collect_orphaned_panel_clients()
    stats = await delete_orphaned_panel_clients(found['deletable'])
    stats['protected_count'] = len(found['protected'])
    if found['failed_servers']:
        stats['failed_servers'] = (stats.get('failed_servers') or []) + [
            fs for fs in found['failed_servers']
            if fs not in (stats.get('failed_servers') or [])
        ]
    return stats


@router.callback_query(F.data == 'admin_sync_deleted_panel_ask')
@regular_panel_operation
async def on_sync_deleted_panel_ask(callback: CallbackQuery):
    """Предпросмотр: что именно будет удалено с панели, до удаления."""
    await safe_edit_or_send(
        callback.message,
        "🔍 <b>Сверка панели и базы</b>\n\nЧитаю списки клиентов, ничего не меняю. Подождите."
    )

    found = await collect_orphaned_panel_clients()
    deletable = found['deletable']
    protected = found['protected']

    if not deletable and not protected:
        await safe_edit_or_send(
            callback.message,
            "✅ <b>Расхождений нет</b>\n\nНа панелях нет клиентов, которых не было бы в базе.",
            reply_markup=sync_deleted_menu_kb(),
        )
        await callback.answer()
        return

    examples = "\n".join(f"• <code>{item['email']}</code> — {item['server_name']}" for item in deletable[:5])
    protected_examples = "\n".join(
        f"• <code>{item['email']}</code> — {item['server_name']}, пользователь #{item['user_id']}"
        for item in protected[:5]
    )

    parts = ["🧹 <b>Сверка панели и базы</b>\n"]
    if deletable:
        parts.append(f"Можно удалить: <b>{len(deletable)}</b> (клиент не найден в базе)")
        if examples:
            parts.append(examples)
    else:
        parts.append("Удалять нечего: потерянных клиентов нет.")

    if protected:
        parts.append(
            f"\n⚠️ <b>Не будут тронуты: {len(protected)}</b> — это ключи существующих "
            f"пользователей, у которых пропала запись в базе. Удаление отняло бы у них доступ."
        )
        if protected_examples:
            parts.append(protected_examples)

    if deletable:
        parts.append("\nПеред удалением список сохраняется в <code>logs/panel_orphans_*.txt</code>.")
        markup = sync_deleted_panel_confirm_kb()
    else:
        markup = sync_deleted_menu_kb()

    await safe_edit_or_send(callback.message, "\n\n".join(parts), reply_markup=markup)
    await callback.answer()


@router.callback_query(F.data == 'admin_sync_deleted_panel_confirm')
@regular_panel_operation
async def on_sync_deleted_panel_confirm(callback: CallbackQuery):
    """Удаление сирот с панели: удаляются только те, кого нет среди пользователей бота."""
    await safe_edit_or_send(
        callback.message,
        "⏳ <b>Очистка панели: собираю данные...</b>\n\nПожалуйста, подождите."
    )

    found = await collect_orphaned_panel_clients()
    stats = await delete_orphaned_panel_clients(found['deletable'])

    text_append = ""
    if stats['failed_servers']:
        failed_names = ", ".join(f"<b>{fs['name']}</b>" for fs in stats['failed_servers'])
        text_append = f"\n\n⚠️ <b>Не удалось подключиться к серверам:</b> {failed_names}"

    protected_note = ""
    if found['protected']:
        protected_note = (
            f"\n🛡 Не тронуто ключей реальных пользователей: <b>{len(found['protected'])}</b>"
        )

    log_note = ""
    if stats.get('log_path'):
        log_note = f"\n📄 Список удалённого: <code>{stats['log_path']}</code>"

    await safe_edit_or_send(
        callback.message,
        f"✅ <b>Очистка панели завершена</b>\n\n"
        f"🗑 Удалено ключей-сирот: <b>{stats['deleted_count']}</b>\n"
        f"❌ Ошибок: <b>{stats['errors_count']}</b>{protected_note}{log_note}{text_append}",
        reply_markup=sync_deleted_menu_kb()
    )
    await callback.answer()


# ───────────── Cleaning the database (scanning + categorical deletion) ──────────

@router.callback_query(F.data == 'admin_sync_deleted_db_ask')
async def on_sync_deleted_db_ask(callback: CallbackQuery):
    """We suggest running a database scan."""
    await safe_edit_or_send(
        callback.message,
        "🔍 <b>Сканирование базы данных</b>\n\n"
        "Бот проверит все серверы и покажет отчёт:\n"
        "• Ключи без привязки к серверу\n"
        "• Ключи удалённых серверов\n"
        "• Ключи, отсутствующие на панелях\n"
        "• Ключи недоступных серверов\n\n"
        "<b>Ничего не будет удалено автоматически</b> — вы сами выберете, что удалять.\n\n"
        "Начать сканирование?",
        reply_markup=sync_deleted_db_confirm_kb()
    )
    await callback.answer()


@router.callback_query(F.data == 'admin_sync_deleted_db_confirm')
async def on_sync_deleted_db_scan(callback: CallbackQuery):
    """Scanning databases and servers - displaying a report-menu with categories."""
    await safe_edit_or_send(
        callback.message,
        "⏳ <b>Сканирование: проверяю серверы...</b>\n\nПожалуйста, подождите."
    )

    report = await _scan_db_keys()
    text = _build_scan_report_text(report)

    from bot.keyboards.admin_users import sync_deleted_db_report_kb
    await safe_edit_or_send(
        callback.message,
        text,
        reply_markup=sync_deleted_db_report_kb(report)
    )
    await callback.answer()


# ──────────── Category 1: keys without server (server_id = NULL)

@router.callback_query(F.data == 'admin_sync_db_orphans_ask')
async def on_sync_db_orphans_ask(callback: CallbackQuery):
    """Confirmation of deleting keys without a server."""
    from database.connection import get_db
    with get_db() as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM vpn_keys WHERE server_id IS NULL"
        ).fetchone()[0]
        unconfigured = conn.execute(
            "SELECT COUNT(*) FROM vpn_keys WHERE server_id IS NULL AND panel_email IS NULL"
        ).fetchone()[0]

    if total == 0:
        await callback.answer("✅ Ключей без сервера не найдено.", show_alert=True)
        return

    warning = ""
    if unconfigured > 0:
        warning = (
            f"\n\n⚠️ <b>Внимание:</b> среди них <b>{unconfigured}</b> ненастроенных — "
            f"это купленные, но ещё не активированные пользователями ключи! "
            f"Удаление лишит их возможности настроить оплаченный ключ."
        )

    from bot.keyboards.admin_users import sync_db_orphans_confirm_kb
    await safe_edit_or_send(
        callback.message,
        f"🗑️ <b>Удаление ключей без сервера</b>\n\n"
        f"Будет удалено <b>{total}</b> ключей, у которых не указан сервер.{warning}\n\n"
        f"Продолжить?",
        reply_markup=sync_db_orphans_confirm_kb()
    )
    await callback.answer()


@router.callback_query(F.data == 'admin_sync_db_orphans_confirm')
@regular_panel_operation
async def on_sync_db_orphans_confirm(callback: CallbackQuery):
    """Removing keys without a server."""
    from database.connection import get_db
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id FROM vpn_keys WHERE server_id IS NULL"
        ).fetchall()

    deleted = 0
    for row in rows:
        try:
            delete_vpn_key(row['id'])
            deleted += 1
        except Exception as e:
            logger.error(f"Очистка БД (orphans): ошибка удаления ключа {row['id']}: {e}")

    await safe_edit_or_send(
        callback.message,
        f"✅ <b>Удалено ключей без сервера:</b> <b>{deleted}</b>",
        reply_markup=sync_deleted_menu_kb()
    )
    await callback.answer()


# ──────── Category 2: remote server keys (not in the servers table) ─────────

@router.callback_query(F.data.startswith('admin_sync_db_gone_ask:'))
async def on_sync_db_gone_ask(callback: CallbackQuery):
    """Confirmation of deletion of remote server keys."""
    server_id = int(callback.data.split(':')[1])

    from database.connection import get_db
    with get_db() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM vpn_keys WHERE server_id = ?", (server_id,)
        ).fetchone()[0]

    if count == 0:
        await callback.answer("✅ Ключей не найдено.", show_alert=True)
        return

    from bot.keyboards.admin_users import sync_db_gone_confirm_kb
    await safe_edit_or_send(
        callback.message,
        f"👻 <b>Удаление ключей удалённого сервера</b>\n\n"
        f"Сервер с ID <b>{server_id}</b> больше не существует в базе данных бота.\n\n"
        f"Будет удалено <b>{count}</b> ключей, привязанных к этому серверу.\n\n"
        f"Продолжить?",
        reply_markup=sync_db_gone_confirm_kb(server_id)
    )
    await callback.answer()


@router.callback_query(F.data.startswith('admin_sync_db_gone_confirm:'))
@regular_panel_operation
async def on_sync_db_gone_confirm(callback: CallbackQuery):
    """Removing keys from a remote server."""
    server_id = int(callback.data.split(':')[1])

    from database.connection import get_db
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id FROM vpn_keys WHERE server_id = ?", (server_id,)
        ).fetchall()

    deleted = 0
    for row in rows:
        try:
            delete_vpn_key(row['id'])
            deleted += 1
        except Exception as e:
            logger.error(f"Очистка БД (gone): ошибка удаления ключа {row['id']}: {e}")

    await safe_edit_or_send(
        callback.message,
        f"✅ <b>Удалено ключей удалённого сервера ID {server_id}:</b> <b>{deleted}</b>",
        reply_markup=sync_deleted_menu_kb()
    )
    await callback.answer()


# ───────── Category 3: keys not present on the responding server ──────────

@router.callback_query(F.data.startswith('admin_sync_db_missing_ask:'))
async def on_sync_db_missing_ask(callback: CallbackQuery):
    """Confirmation of deletion of keys missing from the panel (rescanning)."""
    server_id = int(callback.data.split(':')[1])
    from database.requests import get_server_by_id
    server = get_server_by_id(server_id)

    if not server:
        await callback.answer("❌ Сервер не найден.", show_alert=True)
        return

    await safe_edit_or_send(
        callback.message,
        f"⏳ <b>Проверяю сервер {server['name']}...</b>"
    )

    try:
        client = get_client_from_server_data(server)
        inbounds = await client.get_inbounds()

        panel_emails = set()
        for inbound in inbounds:
            settings = json.loads(inbound.get('settings', '{}'))
            for cl in settings.get('clients', []):
                panel_emails.add(cl.get('email', '').lower())

        from database.connection import get_db
        with get_db() as conn:
            rows = conn.execute(
                "SELECT id, panel_email FROM vpn_keys WHERE server_id = ? AND panel_email IS NOT NULL",
                (server_id,)
            ).fetchall()

        missing_count = sum(1 for r in rows if r['panel_email'].lower() not in panel_emails)

        if missing_count == 0:
            await safe_edit_or_send(
                callback.message,
                f"✅ <b>{server['name']}</b>: все ключи на месте!",
                reply_markup=sync_deleted_menu_kb()
            )
            await callback.answer()
            return

        from bot.keyboards.admin_users import sync_db_missing_confirm_kb
        await safe_edit_or_send(
            callback.message,
            f"🗑️ <b>Удаление ключей с {server['name']}</b>\n\n"
            f"На сервере <b>{server['name']}</b> не найдено <b>{missing_count}</b> ключей.\n"
            f"Они есть в БД бота, но отсутствуют на панели 3X-UI.\n\n"
            f"Скорее всего они были удалены вручную через веб-интерфейс панели.\n\n"
            f"Удалить эти записи из БД?",
            reply_markup=sync_db_missing_confirm_kb(server_id)
        )
    except Exception as e:
        logger.error(f"Ошибка при пересканировании {server['name']}: {e}")
        await safe_edit_or_send(
            callback.message,
            f"❌ Не удалось подключиться к серверу <b>{server['name']}</b>.\n\n"
            f"Возможно, сервер стал недоступен после сканирования.",
            reply_markup=sync_deleted_menu_kb()
        )
    await callback.answer()


@router.callback_query(F.data.startswith('admin_sync_db_missing_confirm:'))
@regular_panel_operation
async def on_sync_db_missing_confirm(callback: CallbackQuery):
    """Removing keys that are missing from the panel (with re-checking)."""
    server_id = int(callback.data.split(':')[1])
    from database.requests import get_server_by_id
    server = get_server_by_id(server_id)

    if not server:
        await callback.answer("❌ Сервер не найден.", show_alert=True)
        return

    await safe_edit_or_send(
        callback.message,
        f"⏳ <b>Удаляю ключи с {server['name']}...</b>"
    )

    try:
        client = get_client_from_server_data(server)
        inbounds = await client.get_inbounds()

        panel_emails = set()
        for inbound in inbounds:
            settings = json.loads(inbound.get('settings', '{}'))
            for cl in settings.get('clients', []):
                panel_emails.add(cl.get('email', '').lower())

        from database.connection import get_db
        with get_db() as conn:
            rows = conn.execute(
                "SELECT id, panel_email FROM vpn_keys WHERE server_id = ? AND panel_email IS NOT NULL",
                (server_id,)
            ).fetchall()

        deleted = 0
        for row in rows:
            if row['panel_email'].lower() not in panel_emails:
                try:
                    delete_vpn_key(row['id'])
                    deleted += 1
                    logger.info(f"Очистка БД: удалён {row['panel_email']} — нет на панели {server['name']}")
                except Exception as e:
                    logger.error(f"Очистка БД (missing): ошибка удаления ключа {row['id']}: {e}")

        await safe_edit_or_send(
            callback.message,
            f"✅ <b>Операция завершена</b>\n\n"
            f"🗑 Удалено с {server['name']}: <b>{deleted}</b>",
            reply_markup=sync_deleted_menu_kb()
        )
    except Exception as e:
        logger.error(f"Ошибка при удалении с {server['name']}: {e}")
        await safe_edit_or_send(
            callback.message,
            f"❌ Не удалось подключиться к серверу <b>{server['name']}</b>.",
            reply_markup=sync_deleted_menu_kb()
        )
    await callback.answer()


# ────────── Category 4: inaccessible server keys (force delete) ──────────

@router.callback_query(F.data.startswith('admin_sync_db_unreach_ask:'))
async def on_sync_db_unreach_ask(callback: CallbackQuery):
    """Confirmation of forced deletion of keys for an inaccessible server."""
    server_id = int(callback.data.split(':')[1])
    all_servers = get_all_servers()
    server_name = next((s['name'] for s in all_servers if s['id'] == server_id), f"ID {server_id}")

    from database.connection import get_db
    with get_db() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM vpn_keys WHERE server_id = ?", (server_id,)
        ).fetchone()[0]

    if count == 0:
        await callback.answer("✅ Ключей не найдено.", show_alert=True)
        return

    from bot.keyboards.admin_users import sync_db_unreach_confirm_kb
    await safe_edit_or_send(
        callback.message,
        f"⚠️ <b>Внимание!</b>\n\n"
        f"Сервер <b>{server_name}</b> недоступен.\n\n"
        f"Вы действительно хотите удалить <b>ВСЕ {count}</b> ключей в базе данных, "
        f"которые привязаны к этому серверу?\n\n"
        f"🚨 <b>Чем это грозит:</b> Если сервер просто временно упал, перезагружается "
        f"или заблокирован РКН, вы безвозвратно удалите абсолютно рабочие ключи пользователей! "
        f"Они потеряют доступ к конфигурациям в боте и подписка может сломаться.",
        reply_markup=sync_db_unreach_confirm_kb(server_id)
    )
    await callback.answer()


@router.callback_query(F.data.startswith('admin_sync_db_unreach_confirm:'))
@regular_panel_operation
async def on_sync_db_unreach_confirm(callback: CallbackQuery):
    """Forced deletion of keys for an inaccessible server."""
    server_id = int(callback.data.split(':')[1])

    await safe_edit_or_send(
        callback.message,
        "⏳ <b>Удаление ключей...</b>\n\nПожалуйста, подождите."
    )

    from database.connection import get_db
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id FROM vpn_keys WHERE server_id = ?", (server_id,)
        ).fetchall()

    deleted = 0
    for row in rows:
        try:
            delete_vpn_key(row['id'])
            deleted += 1
        except Exception as e:
            logger.error(f"Очистка БД (unreach): ошибка удаления ключа {row['id']}: {e}")

    await safe_edit_or_send(
        callback.message,
        f"✅ <b>Операция завершена</b>\n\n"
        f"🗑 Принудительно удалено ключей: <b>{deleted}</b>",
        reply_markup=sync_deleted_menu_kb()
    )
    await callback.answer()


# ──────────────────────── Utilities ────────────────────────

async def _scan_db_keys() -> dict:
    """
    Scans all keys into the database and servers, classifies them into categories.
    
    Returns:
        Dictionary with scan results by category
    """
    all_servers = get_all_servers()
    all_server_ids = {s['id'] for s in all_servers}

    from database.connection import get_db
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, panel_email, server_id FROM vpn_keys"
        ).fetchall()
    all_keys = [dict(r) for r in rows]

    # Category 1: server_id = NULL
    null_server_keys = [k for k in all_keys if k.get('server_id') is None]
    null_total = len(null_server_keys)
    null_unconfigured = len([k for k in null_server_keys if not k.get('panel_email')])

    # Category 2: server_id points to a non-existent server
    deleted_srv_keys = {}
    for key in all_keys:
        sid = key.get('server_id')
        if sid is not None and sid not in all_server_ids:
            if sid not in deleted_srv_keys:
                deleted_srv_keys[sid] = 0
            deleted_srv_keys[sid] += 1

    # Categories 3-5: results by server
    server_results = []
    for server in all_servers:
        sid = server['id']
        keys_on_server = [k for k in all_keys
                          if k.get('server_id') == sid and k.get('panel_email')]
        if not keys_on_server:
            continue

        result = {
            'server_id': sid,
            'name': server['name'],
            'is_active': bool(server.get('is_active')),
            'total_keys': len(keys_on_server),
        }

        try:
            client = get_client_from_server_data(server)
            inbounds = await client.get_inbounds()

            panel_emails = set()
            for inbound in inbounds:
                settings = json.loads(inbound.get('settings', '{}'))
                for cl in settings.get('clients', []):
                    panel_emails.add(cl.get('email', '').lower())

            missing = 0
            ok = 0
            for key in keys_on_server:
                email = (key.get('panel_email') or '').lower()
                if email not in panel_emails:
                    missing += 1
                else:
                    ok += 1

            result['status'] = 'reachable'
            result['missing_count'] = missing
            result['ok_count'] = ok
        except Exception as e:
            logger.error(f"Сканирование: ошибка связи с {server['name']}: {e}")
            result['status'] = 'unreachable'

        server_results.append(result)

    return {
        'null_total': null_total,
        'null_unconfigured': null_unconfigured,
        'deleted_srv_keys': deleted_srv_keys,
        'server_results': server_results,
    }


def _build_scan_report_text(report: dict) -> str:
    """Generates report text from scan results."""
    lines = ["🔍 <b>Результаты сканирования</b>\n"]
    has_issues = False

    # Category 1: no server
    if report['null_total'] > 0:
        has_issues = True
        text = f"📋 Ключи без сервера: <b>{report['null_total']}</b>"
        if report['null_unconfigured'] > 0:
            text += f"\n  ⚠️ Из них <b>{report['null_unconfigured']}</b> — ненастроенные (купленные, не активированные)"
        lines.append(text)

    # Category 2: remote servers
    for sid, count in report['deleted_srv_keys'].items():
        has_issues = True
        lines.append(f"\n👻 Удалённый сервер (ID {sid}): <b>{count}</b> ключей")

    # Categories 3-5: by server
    for r in report['server_results']:
        if r['status'] == 'reachable':
            if r.get('missing_count', 0) > 0:
                has_issues = True
                lines.append(
                    f"\n🟢 <b>{r['name']}</b>: <b>{r['missing_count']}</b> не найдено на панели, "
                    f"{r['ok_count']} ОК"
                )
            else:
                lines.append(f"\n✅ <b>{r['name']}</b>: все {r['ok_count']} ключей на месте")
        elif r['status'] == 'unreachable':
            has_issues = True
            active_text = "" if r['is_active'] else " (деактивирован)"
            emoji = "🔴" if r['is_active'] else "⏸️"
            lines.append(
                f"\n{emoji} <b>{r['name']}</b>{active_text}: не отвечает "
                f"({r['total_keys']} ключей)"
            )

    if not has_issues:
        lines.append("\n✅ Всё чисто — удалять нечего!")

    return "\n".join(lines)


def _build_server_data(key: dict) -> dict:
    """Generates server_data from the key data for get_client_from_server_data."""
    return {
        'id': key.get('server_id'),
        'name': key.get('server_name'),
        'host': key.get('host'),
        'port': key.get('port'),
        'web_base_path': key.get('web_base_path', ''),
        'login': key.get('login'),
        'password': key.get('password'),
        'protocol': key.get('protocol', 'https'),
        'inbound_group': key.get('inbound_group'),
    }
