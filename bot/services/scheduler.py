"""
Module for automatic tasks.

Includes:
- Sending daily statistics to administrators
- Creating and sending an archive with backups (bot database + VPN panels)
- Synchronization of traffic with VPN servers (every 5 minutes)
- Notifications about ending traffic
"""

import asyncio
import logging
import os
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import BytesIO
from typing import Any, Dict, List, Optional, Sequence

from aiogram import Bot
from aiogram.types import BufferedInputFile, ReplyKeyboardRemove

from config import ADMIN_IDS, GITHUB_REPO_URL
from database.requests import (
    get_all_servers, get_users_stats, get_keys_stats,
    get_daily_payments_stats, get_new_users_count_today,
    get_setting, get_expiring_keys, is_notification_sent_today, log_notification_sent,
    is_update_notifications_enabled, mark_user_bot_blocked
)
from database.db_backup import backup_bot_database_to
from bot.services.vpn_api import (
    get_client_from_server_data,
    VPNAPIError,
    format_traffic,
)
from bot.services.panels.base import PanelDatabaseBackup
from bot.services.panel_sync import (
    SnapshotCollection,
    collect_changed_traffic_updates,
    collect_server_snapshots,
    run_db_to_panel_sync,
)
from bot.services.panel_sync_coordinator import panel_sync_coordinator
from bot.utils.git_utils import check_for_updates
from bot.utils.update_block import is_update_blocked, get_blocked_message, try_unblock
from bot.utils.delivery import is_bot_blocked_error
from bot.utils.text import escape_html
from bot.utils.ru_format import days_ru, format_rub
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.utils.notify_kb import with_home as _with_home

logger = logging.getLogger(__name__)

# Path to the bot database
BOT_DB_PATH = os.path.join(os.path.dirname(__file__), '..', '..', 'database', 'vpn_bot.db')

# Project root folder and local backup folder
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
BACKUP_DIR = os.path.join(PROJECT_ROOT, 'backup')

# How many days to store local backups
BACKUP_RETENTION_DAYS = 7


@dataclass(frozen=True)
class CollectedPanelBackup:
    """Backup of one VPN panel, downloaded once per daily cycle."""

    server_name: str
    filename: str
    backup: PanelDatabaseBackup


@dataclass(frozen=True)
class PanelBackupWarning:
    """Error downloading backup of a specific VPN panel."""

    server_name: str
    message: str


@dataclass(frozen=True)
class PanelBackupCollection:
    """The result of collecting backups of active VPN panels."""

    backups: tuple[CollectedPanelBackup, ...]
    warnings: tuple[PanelBackupWarning, ...]


def _safe_panel_backup_filename(server_name: str, extension: str) -> str:
    """Forms the name of the panel backup file according to the actual database format."""
    safe_name = str(server_name or "server").replace(" ", "_")
    safe_name = "".join("_" if ch in '<>:"/\\|?*' else ch for ch in safe_name).strip(" .")
    if not safe_name:
        safe_name = "server"
    safe_extension = extension if extension.startswith(".") else f".{extension}"
    return f"server_{safe_name}_x-ui{safe_extension}"


def _short_panel_warning(message: str, limit: int = 140) -> str:
    """Limits the error text for Telegram caption."""
    text = " ".join(str(message or "").split())
    if len(text) <= limit:
        return text
    return f"{text[:limit - 3]}..."


async def collect_panel_database_backups() -> PanelBackupCollection:
    """Downloads a backup of active VPN panels once per daily backup cycle."""
    backups: list[CollectedPanelBackup] = []
    warnings: list[PanelBackupWarning] = []

    for server in get_all_servers():
        if not server.get('is_active'):
            continue

        server_name = server.get('name') or f"server_{server.get('id', '')}".strip("_")
        try:
            client = get_client_from_server_data(server)
            backup = await client.get_database_backup()
            filename = _safe_panel_backup_filename(server_name, backup.extension)
            backups.append(
                CollectedPanelBackup(
                    server_name=server_name,
                    filename=filename,
                    backup=backup,
                )
            )
            logger.info(
                "Скачан бэкап панели %s: %s (%s, %s байт)",
                server_name,
                filename,
                backup.db_kind,
                len(backup.data),
            )
        except VPNAPIError as e:
            message = str(e)
            logger.warning("Не удалось скачать бэкап панели %s: %s", server_name, message)
            warnings.append(PanelBackupWarning(server_name=server_name, message=message))
        except Exception as e:
            message = f"{type(e).__name__}: {e}"
            logger.warning("Ошибка при скачивании бэкапа панели %s: %s", server_name, message)
            warnings.append(PanelBackupWarning(server_name=server_name, message=message))

    return PanelBackupCollection(backups=tuple(backups), warnings=tuple(warnings))


def build_backup_caption(today: str, panel_warnings: Sequence[PanelBackupWarning]) -> str:
    """Collects an HTML-safe caption for a Telegram document with a backup archive."""
    lines = [
        f"📦 <b>Ежедневный бэкап за {escape_html(today)}</b>",
        "",
        "Содержит базу данных бота и доступные бэкапы VPN-панелей.",
    ]
    if panel_warnings:
        lines.extend(["", "⚠️ <b>Предупреждения:</b>"])
        visible_warnings = panel_warnings[:3]
        for warning in visible_warnings:
            lines.append(
                "⚠️ Не удалось скачать бэкап панели "
                f"{escape_html(warning.server_name)}: "
                f"{escape_html(_short_panel_warning(warning.message))}"
            )
        hidden_count = len(panel_warnings) - len(visible_warnings)
        if hidden_count > 0:
            lines.append(f"⚠️ И ещё {hidden_count} ошибок panel backup; подробности в логах.")

    return "\n".join(lines)


async def collect_daily_stats() -> str:
    """
    Collects daily statistics for the report.
    
    Returns:
        Rich text statistics
    """
    # User statistics
    users = get_users_stats()
    new_users = get_new_users_count_today()
    
    # Key statistics
    keys = get_keys_stats()
    
    # Payment statistics
    payments = get_daily_payments_stats()
    
    # Server statistics
    servers = get_all_servers()
    servers_info = []
    
    for server in servers:
        if not server.get('is_active'):
            servers_info.append(f"  🔴 <b>{server['name']}</b> — выключен")
            continue
            
        try:
            client = get_client_from_server_data(server)
            stats = await client.get_stats()
            
            if stats.get('online'):
                traffic = format_traffic(stats.get('total_traffic_bytes', 0))
                cpu = stats.get('cpu_percent')
                cpu_text = f", CPU: {cpu}%" if cpu else ""
                online = stats.get('online_clients', 0)
                servers_info.append(
                    f"  🟢 <b>{server['name']}</b>: {online} онлайн, "
                    f"трафик: {traffic}{cpu_text}"
                )
            else:
                servers_info.append(f"  🔴 <b>{server['name']}</b> — недоступен")
        except Exception as e:
            logger.warning(f"Ошибка получения статистики сервера {server['name']}: {e}")
            servers_info.append(f"  ⚠️ <b>{server['name']}</b> — ошибка подключения")
    
    servers_text = "\n".join(servers_info) if servers_info else "  Нет серверов"
    
    # Generating the report text
    today = datetime.now().strftime("%d.%m.%Y")
    
    # Payments
    payments_total = payments.get('paid_count', 0)
    payments_cents = payments.get('paid_cents', 0)
    payments_stars = payments.get('paid_stars', 0)
    payments_rub = payments.get('paid_rub', 0)
    payments_pending = payments.get('pending_count', 0)
    
    payments_text = []
    if payments_cents > 0:
        payments_val = payments_cents / 100
        payments_str = f"{payments_val:g}".replace('.', ',')
        payments_text.append(f"${payments_str}")
    if payments_rub > 0:
        rub_str = f"{payments_rub:g}".replace('.', ',')
        payments_text.append(f"{rub_str} ₽")
    if payments_stars > 0:
        payments_text.append(f"⭐{payments_stars}")
    payments_sum = " + ".join(payments_text) if payments_text else "0"

    # Разбивка по каналу продажи — бот отдельно от сайта (запрошено
    # Романом: раньше суточная статистика показывала только общий
    # итог, не было видно, сколько именно купили на сайте).
    def _fmt_payment_sum(cents_v, rub_v, stars_v):
        parts = []
        if cents_v > 0:
            parts.append(f"${cents_v / 100:g}".replace('.', ','))
        if rub_v > 0:
            parts.append(f"{rub_v:g}".replace('.', ',') + " ₽")
        if stars_v > 0:
            parts.append(f"⭐{stars_v}")
        return " + ".join(parts) if parts else "0"

    bot_count = payments.get('bot_count', 0)
    bot_sum = _fmt_payment_sum(
        payments.get('bot_cents', 0), payments.get('bot_rub', 0), payments.get('bot_stars', 0)
    )
    site_count = payments.get('site_count', 0)
    site_sum = _fmt_payment_sum(0, payments.get('site_rub', 0), 0)
    app_count = payments.get('app_count', 0)
    app_sum = _fmt_payment_sum(0, payments.get('app_rub', 0), 0)
    
    divider = "━━━━━━━━━━━━━━━━━━━━"

    report = f"""📊 <b>Суточная статистика</b> · {today}
{divider}
👥 <b>Пользователи</b>
Всего: <b>{users.get('total', 0)}</b>  •  Активных: <b>{users.get('active', 0)}</b>
Новых за сутки: <b>{new_users}</b>

🔑 <b>VPN-ключи</b>
Всего: <b>{keys.get('total', 0)}</b>  •  Активных: <b>{keys.get('active', 0)}</b>
Истёкших: <b>{keys.get('expired', 0)}</b>  •  Создано за сутки: <b>{keys.get('created_today', 0)}</b>
{divider}
💳 <b>Платежи за сутки</b>
🤖 Бот: <b>{bot_count}</b> · {bot_sum}
🌐 Сайт: <b>{site_count}</b> · {site_sum}
📱 Приложение: <b>{app_count}</b> · {app_sum}
➤ Итого: <b>{payments_total}</b> · {payments_sum} <i>(ожидают: {payments_pending})</i>
{divider}
🖥️ <b>Серверы</b>
{servers_text}
"""
    return report


async def send_daily_stats(bot: Bot) -> None:
    """
    Sends daily statistics to all administrators.
    
    Args:
        bot: Bot instance
    """
    try:
        report = await collect_daily_stats()
        
        for admin_id in ADMIN_IDS:
            try:
                home_kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🈴 На главную", callback_data="start")]
                ])
                await bot.send_message(
                    chat_id=admin_id,
                    text=report,
                    parse_mode="HTML",
                    reply_markup=home_kb
                )
                logger.info(f"Статистика отправлена админу {admin_id}")
            except Exception as e:
                logger.warning(f"Не удалось отправить статистику админу {admin_id}: {e}")

        logger.info("✅ Суточная статистика отправлена")
        
    except Exception as e:
        logger.error(f"Ошибка при отправке суточной статистики: {e}")


def _build_backup_archive(panel_backups: PanelBackupCollection) -> Optional[bytes]:
    """Синхронная сборка архива — вызывается из отдельного потока.

    sqlite3.backup и zip-дефляция занимают секунды на большой базе; в event
    loop это останавливало бота (не отвечал на апдейты и платежи).
    """
    temp_bot_db_backup = None
    try:
        archive_buffer = BytesIO()
        
        with zipfile.ZipFile(archive_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
            # Adding a bot database
            bot_db_path = os.path.abspath(BOT_DB_PATH)
            if os.path.exists(bot_db_path):
                os.makedirs(BACKUP_DIR, exist_ok=True)
                fd, temp_bot_db_backup = tempfile.mkstemp(
                    prefix='vpn_bot_snapshot_',
                    suffix='.db',
                    dir=BACKUP_DIR,
                )
                os.close(fd)
                snapshot_path = backup_bot_database_to(temp_bot_db_backup)
                zf.write(snapshot_path, 'vpn_bot.db')
                logger.info(f"Добавлен в архив: vpn_bot.db ({snapshot_path.stat().st_size} байт)")
            else:
                logger.warning(f"База данных бота не найдена: {bot_db_path}")
            
            # Add already downloaded backup files of VPN panels
            for item in panel_backups.backups:
                try:
                    zf.writestr(item.filename, item.backup.data)
                    logger.info(
                        f"Добавлен в архив: {item.filename} ({len(item.backup.data)} байт)"
                    )
                except Exception as e:
                    logger.warning(
                        f"Не удалось добавить бэкап панели {item.server_name} в архив: {e}"
                    )
        
        archive_buffer.seek(0)
        return archive_buffer.read()

    except Exception as e:
        logger.error(f"Ошибка при создании архива бэкапов: {e}")
        return None
    finally:
        if temp_bot_db_backup:
            try:
                os.unlink(temp_bot_db_backup)
            except FileNotFoundError:
                pass
            except OSError as e:
                logger.warning(f"Не удалось удалить временный бэкап БД бота {temp_bot_db_backup}: {e}")


async def create_backup_archive(
    panel_backups: Optional[PanelBackupCollection] = None,
) -> Optional[bytes]:
    """Готовит ZIP с базами бота и панелей, не блокируя event loop."""
    if panel_backups is None:
        panel_backups = await collect_panel_database_backups()
    return await asyncio.to_thread(_build_backup_archive, panel_backups)


async def save_local_backup(
    panel_backups: Optional[PanelBackupCollection] = None,
) -> None:
    """
    Saves local copies of all databases to the backup/YYYY-MM-DD/ folder.
    
    Panel files are saved in the actual format: SQLite .db
    or PostgreSQL .dump.
    """
    today = datetime.now().strftime("%Y-%m-%d")
    day_dir = os.path.join(BACKUP_DIR, today)
    
    try:
        if panel_backups is None:
            panel_backups = await collect_panel_database_backups()

        os.makedirs(day_dir, exist_ok=True, mode=0o700)
        try:
            os.chmod(day_dir, 0o700)  # копии содержат секреты панелей
        except OSError:
            pass
        
        # Saving the bot database
        bot_db_path = os.path.abspath(BOT_DB_PATH)
        if os.path.exists(bot_db_path):
            dest = os.path.join(day_dir, 'vpn_bot.db')
            await asyncio.to_thread(backup_bot_database_to, dest)
            try:
                os.chmod(dest, 0o600)  # только владелец: внутри пароли панелей
            except OSError:
                pass
            logger.info(f"Локальный бэкап: vpn_bot.db ({os.path.getsize(dest)} байт)")
        else:
            logger.warning(f"База данных бота не найдена: {bot_db_path}")
        
        # We save already downloaded backup files of VPN panels
        for item in panel_backups.backups:
            try:
                dest = os.path.join(day_dir, item.filename)
                
                with open(dest, 'wb') as f:
                    f.write(item.backup.data)
                
                logger.info(f"Локальный бэкап: {item.filename} ({len(item.backup.data)} байт)")
            except Exception as e:
                logger.warning(
                    f"Не удалось сохранить локальный бэкап панели {item.server_name}: {e}"
                )
        
        logger.info(f"✅ Локальные бэкапы сохранены в {day_dir}")
        
    except Exception as e:
        logger.error(f"Ошибка при сохранении локальных бэкапов: {e}")


def cleanup_old_backups() -> None:
    """
    Recursively deletes any files and links older than the retention period.

    Names and extensions are not taken into account: the backup directory is only for
    for temporary backups. Symbolic links are not bypassed.
    After deleting files, empty subfolders are cleared.
    """
    if not os.path.exists(BACKUP_DIR):
        return

    backup_root = os.path.abspath(BACKUP_DIR)
    if os.path.islink(backup_root):
        logger.error("Очистка backup отменена: корневой каталог является ссылкой")
        return
    cutoff_timestamp = (
        datetime.now() - timedelta(days=BACKUP_RETENTION_DAYS)
    ).timestamp()
    removed_count = 0

    try:
        for current_root, dirnames, filenames in os.walk(
            backup_root,
            topdown=False,
            followlinks=False,
        ):
            current_root = os.path.abspath(current_root)
            if os.path.commonpath([backup_root, current_root]) != backup_root:
                logger.error("Пропущен путь за пределами backup: %s", current_root)
                continue

            for filename in filenames:
                file_path = os.path.join(current_root, filename)
                try:
                    if os.lstat(file_path).st_mtime < cutoff_timestamp:
                        os.unlink(file_path)
                        removed_count += 1
                        logger.info("Удалён старый бэкап: %s", file_path)
                except FileNotFoundError:
                    continue
                except OSError as e:
                    logger.warning("Не удалось удалить старый бэкап %s: %s", file_path, e)

            for dirname in dirnames:
                dir_path = os.path.join(current_root, dirname)
                try:
                    if os.path.islink(dir_path):
                        if os.lstat(dir_path).st_mtime < cutoff_timestamp:
                            os.unlink(dir_path)
                            removed_count += 1
                            logger.info("Удалена старая ссылка из backup: %s", dir_path)
                        continue
                    if not os.listdir(dir_path):
                        os.rmdir(dir_path)
                except FileNotFoundError:
                    continue
                except OSError as e:
                    logger.warning("Не удалось очистить каталог бэкапа %s: %s", dir_path, e)

        if removed_count > 0:
            logger.info("🗑️ Удалено старых файлов и ссылок бэкапов: %s", removed_count)

    except Exception as e:
        logger.error(f"Ошибка при очистке локальных бэкапов: {e}")


async def send_backup_archive(bot: Bot) -> None:
    """
    Creates and sends a backup archive to all administrators.
    It also saves local copies and cleans up old backups.
    
    Args:
        bot: Bot instance
    """
    try:
        panel_backups = await collect_panel_database_backups()

        # We save local backups from already collected data
        await save_local_backup(panel_backups)
        
        # Deleting backups older than 7 days
        cleanup_old_backups()
        
        # Create a ZIP archive for sending to Telegram
        archive_data = await create_backup_archive(panel_backups)
        
        if not archive_data:
            logger.error("Не удалось создать архив бэкапов")
            return
        
        # File name with date
        today = datetime.now().strftime("%Y-%m-%d")

        # Архив содержит БД бота (пароли панелей, OAuth/платёжные секреты,
        # приватный ключ лицензий) и БД панелей. В Telegram отправляем ТОЛЬКО
        # зашифрованный контейнер. Без пароля — не отправляем сырой архив.
        passphrase = (os.environ.get("BACKUP_ARCHIVE_PASSPHRASE", "") or "").strip()
        if not passphrase:
            logger.error(
                "BACKUP_ARCHIVE_PASSPHRASE не задан — сырой архив бэкапа в Telegram "
                "не отправляется. Локальные копии сохранены; задайте пароль в secrets.env."
            )
            for admin_id in ADMIN_IDS:
                try:
                    await bot.send_message(
                        admin_id,
                        "⚠️ <b>Бэкап создан локально, но не отправлен в Telegram</b>\n\n"
                        "Архив содержит секреты (пароли панелей, OAuth/платёжные ключи, "
                        "приватный ключ лицензий), поэтому отправка без шифрования отключена.\n\n"
                        "Задайте <code>BACKUP_ARCHIVE_PASSPHRASE</code> в <code>secrets.env</code> "
                        "и перезапустите бота. Старые незашифрованные архивы удалите.",
                        parse_mode="HTML",
                    )
                except Exception as e:
                    logger.warning("Не удалось уведомить админа %s о бэкапе: %s", admin_id, e)
            return

        try:
            from bot.services.backup_crypto import encrypt_bytes, sha256_hex
            encrypted = await asyncio.to_thread(encrypt_bytes, archive_data, passphrase)
        except Exception as e:
            logger.error("Не удалось зашифровать архив бэкапа: %s", e, exc_info=True)
            return

        filename = f"backup_{today}.zip.enc"
        caption = build_backup_caption(today, panel_backups.warnings)
        caption += (
            "\n\n🔐 <b>Архив зашифрован</b> (AES-256-GCM, PBKDF2). "
            "Пароль — <code>BACKUP_ARCHIVE_PASSPHRASE</code> из secrets.env. "
            f"SHA-256: <code>{sha256_hex(encrypted)}</code>"
        )

        # Sent to admins
        home_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🈴 На главную", callback_data="start")]
        ])
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_document(
                    chat_id=admin_id,
                    document=BufferedInputFile(encrypted, filename=filename),
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=home_kb
                )
                logger.info(f"Бэкап отправлен админу {admin_id}")
            except Exception as e:
                logger.warning(f"Не удалось отправить бэкап админу {admin_id}: {e}")
        
        logger.info(f"✅ Зашифрованный бэкап отправлен ({len(encrypted)} байт)")
        
    except Exception as e:
        logger.error(f"Ошибка при отправке бэкапа: {e}")


def _tcp_ping(host: str, port: int, timeout: float = 2.0) -> int | None:
    """Измеряет задержку TCP-подключения к host:port в миллисекундах.
    Возвращает None, если сервер недоступен или порт закрыт."""
    import socket
    import time

    start = time.monotonic()
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.close()
        return int((time.monotonic() - start) * 1000)
    except (socket.timeout, OSError):
        return None


async def update_all_server_latencies() -> None:
    """Фоновая проверка пинга всех серверов (TCP-подключение к host:port).
    Кэшируется в БД, чтобы меню выбора сервера открывалось мгновенно, без
    ожидания реального пинга при каждом клике пользователя."""
    from database.requests import get_all_servers, update_server_latency

    servers = get_all_servers()
    if not servers:
        return

    loop = asyncio.get_event_loop()
    updated = 0
    from bot.services.failover import is_down
    for server in servers:
        if is_down(server["id"]):  # сервер в ремонте: пинг не нужен
            continue
        try:
            latency = await loop.run_in_executor(
                None, _tcp_ping, server["host"], server["port"]
            )
            update_server_latency(server["id"], latency)
            updated += 1
        except Exception as e:
            logger.warning(f"Не удалось проверить пинг сервера {server.get('name')}: {e}")

    logger.info(f"📡 Пинг серверов обновлён: {updated}/{len(servers)}")


async def snapshot_daily_traffic() -> None:
    """
    Сохраняет ежедневный снапшот использованного трафика по каждому
    активному ключу — для последующего построения графика статистики.
    Идемпотентно: повторный вызов в тот же день просто обновляет запись
    (INSERT OR REPLACE по UNIQUE(vpn_key_id, snapshot_date)).
    """
    from database.requests import get_all_active_keys_with_server
    from database.connection import get_db

    keys = get_all_active_keys_with_server()
    if not keys:
        return

    today = datetime.now().strftime('%Y-%m-%d')
    with get_db() as conn:
        for key in keys:
            conn.execute(
                """
                INSERT INTO traffic_history (vpn_key_id, snapshot_date, traffic_used_bytes)
                VALUES (?, ?, ?)
                ON CONFLICT(vpn_key_id, snapshot_date)
                DO UPDATE SET traffic_used_bytes = excluded.traffic_used_bytes
                """,
                (key['id'], today, key.get('traffic_used') or 0),
            )

    logger.info(f"📈 Снапшот трафика за {today} сохранён для {len(keys)} ключей")


async def process_auto_renewals(bot: Bot) -> None:
    """
    Автопродление ключей с включённой опцией: находит ключи, истекающие
    в ближайшие 24 часа, и пытается продлить их с личного баланса
    владельца. При успехе — списывает средства и продлевает ключ. При
    нехватке средств — уведомляет клиента, не трогая ключ (он истечёт
    как обычно, если клиент не пополнит баланс вручную).
    """
    from database.requests import get_keys_due_for_auto_renewal, extend_vpn_key
    from bot.services.balance import debit_user_balance
    from bot.services.vpn_api import extend_key_on_server

    logger.info("🔄 Запуск автопродления ключей...")
    keys = get_keys_due_for_auto_renewal(hours=24)
    if not keys:
        logger.info("🔄 Автопродление: нет ключей, требующих обработки")
        return

    renewed_count = 0
    failed_count = 0
    tech_failed: list[str] = []
    for key in keys:
        key_id = key["id"]
        user_id = key["user_id"]
        telegram_id = key["telegram_id"]
        # Цена как у клиента в магазине: с доплатой за CDN, если он входит в тариф (в БД она не хранится)
        try:
            from database.db_tariffs import get_tariff_by_id as _tariff_by_id
            _t = _tariff_by_id(int(key.get("tariff_id") or 0)) or {}
            _price_rub = _t.get("price_rub") if _t.get("price_rub") is not None else key.get("price_rub")
        except Exception:
            _price_rub = key.get("price_rub")
        price_cents = int(round(float(_price_rub or 0) * 100))  # копейки RUB
        duration_days = int(key.get("duration_days") or 0)
        keyname = key.get("custom_name") or f"Ключ #{key_id}"
        keyname_html = escape_html(str(keyname))   # имя вводит клиент: в HTML-сообщения только экранированным

        if price_cents <= 0 or duration_days <= 0:
            logger.warning(f"Автопродление ключа {key_id}: у тарифа {key.get('tariff_name')} некорректная цена/срок, пропускаю")
            continue

        result = await debit_user_balance(
            user_id,
            price_cents,
            source="auto_renew",
            reason=f"Автопродление ключа «{keyname}» ({key.get('tariff_name')})",
            reference_type="vpn_key",
            reference_id=str(key_id),
        )

        if not result.get("ok"):
            failed_count += 1
            if result.get("status") == "insufficient_funds":
                try:
                    await bot.send_message(
                        chat_id=telegram_id,
                        text=(
                            f"⚠️ <b>Не удалось автопродлить ключ «{keyname_html}»</b>\n\n"
                            f"• Нужно: {format_rub(price_cents, cents=True)}\n"
                            f"• На балансе: {format_rub(_balance_cents(user_id), cents=True)}\n\n"
                            f"Пополните баланс или отключите автопродление в разделе «Мои ключи», "
                            f"иначе ключ истечёт по расписанию."
                        ),
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                            [InlineKeyboardButton(text="💰 Пополнить баланс", callback_data="balance_topup_menu")],
                            [InlineKeyboardButton(text="🈴 На главную", callback_data="start")],
                        ]),
                    )
                except Exception as e:
                    logger.warning(f"Не удалось отправить уведомление о неудачном автопродлении {telegram_id}: {e}")
            continue

        renew_ok = False
        try:
            from bot.services.key_lifecycle import renew_key_access
            renew_result = await renew_key_access(
                key_id, duration_days, reset_traffic=True, tariff_id=key.get("tariff_id"),
                source="auto_renew",
            )
            renew_ok = bool((renew_result or {}).get("db_updated"))
        except Exception as e:
            logger.error(f"Автопродление ключа {key_id}: ошибка продления: {e}")
        if not renew_ok:
            # Деньги списаны, а ключ не продлён — возвращаем и идём к следующему
            _refunded = False
            try:
                from bot.services.balance import credit_user_balance
                await credit_user_balance(
                    user_id, price_cents, source="auto_renew_refund",
                    reason=f"Возврат: автопродление ключа «{keyname}» не удалось",
                    reference_type="vpn_key", reference_id=str(key_id),
                )
                _refunded = True
            except Exception as e:
                logger.error(f"Автопродление ключа {key_id}: не удалось вернуть списание: {e}")
            failed_count += 1
            tech_failed.append(f"#{key_id} «{keyname_html}»")
            try:
                await bot.send_message(
                    chat_id=telegram_id,
                    text=(
                        f"⚠️ <b>Не удалось автопродлить ключ «{keyname_html}»</b>\n\n"
                        + ("Произошла техническая ошибка, деньги возвращены на баланс. " if _refunded
                           else "Произошла техническая ошибка, мы уже разбираемся со списанием. ")
                        + "Можно продлить ключ вручную в разделе «Мои ключи»."
                    ),
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🈴 На главную", callback_data="start")]]),
                )
            except Exception as e:
                logger.warning(f"Не удалось отправить уведомление о сбое автопродления {telegram_id}: {e}")
            continue

        renewed_count += 1
        _cdn_line = ""
        try:
            from bot.services.cdn import effective_tariff_cdn_gb
            _gb = effective_tariff_cdn_gb(key.get("tariff_id"))
            if _gb > 0:
                _cdn_line = f"\n🌐 CDN (обход белых списков): {_gb} ГБ входит в тариф"
        except Exception:
            _cdn_line = ""
        try:
            await bot.send_message(
                chat_id=telegram_id,
                text=(
                    f"✅ <b>Ключ «{keyname_html}» автопродлён</b>\n\n"
                    f"Списано с баланса: {format_rub(price_cents, cents=True)}\n"
                    f"Срок продлён на {days_ru(duration_days)}"
                    f"{_cdn_line}"
                ),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🈴 На главную", callback_data="start")]]),
            )
        except Exception as e:
            logger.warning(f"Не удалось отправить уведомление об автопродлении {telegram_id}: {e}")

    logger.info(f"🔄 Автопродление завершено: продлено {renewed_count}, не удалось {failed_count}")
    if tech_failed:
        # Нехватка денег — обычная ситуация и админу не интересна; технические сбои — интересна
        _text = (f"⚠️ <b>Автопродление: технические сбои — {len(tech_failed)}</b>\n\n"
                 + "\n".join(tech_failed[:15])
                 + ("\n…" if len(tech_failed) > 15 else "")
                 + f"\n\nПродлено успешно: {renewed_count}. Деньги клиентам возвращены (если возврат прошёл — см. логи).")
        for _admin_id in ADMIN_IDS:
            try:
                await bot.send_message(chat_id=_admin_id, text=_text, parse_mode="HTML", reply_markup=_with_home())
            except Exception as e:
                logger.warning(f"Не удалось отправить админу {_admin_id} отчёт об автопродлении: {e}")


def _auto_renew_note(key_id: int) -> str:
    """Строка для напоминания об истечении: если у ключа включено автопродление — сколько спишется
    и хватает ли баланса (с учётом доплаты за CDN, если он входит в тариф)."""
    try:
        from database.db_keys import get_vpn_key_by_id
        from database.db_tariffs import get_tariff_by_id
        from database.requests import get_user_balance
        key = get_vpn_key_by_id(int(key_id))
        if not key or not key.get("auto_renew"):
            return ""
        tariff = get_tariff_by_id(int(key.get("tariff_id") or 0)) or {}
        price = float(tariff.get("price_rub") or 0)
        if price <= 1:
            return ""
        balance = (get_user_balance(int(key["user_id"])) or 0) / 100
        if balance + 1e-9 >= price:
            return (f"\n\n🔁 <b>Автопродление включено:</b> с баланса спишется {format_rub(price)} "
                    f"(сейчас на балансе {format_rub(balance)}).")
        return (f"\n\n🔁 <b>Автопродление включено, но на балансе не хватает денег:</b> нужно {format_rub(price)}, "
                f"сейчас {format_rub(balance)}. Пополните баланс, иначе ключ истечёт.")
    except Exception as e:
        logger.debug(f"Не удалось добавить строку автопродления в напоминание: {e}")
        return ""


def _balance_cents(user_id) -> int:
    try:
        from database.requests import get_user_balance
        return int(get_user_balance(int(user_id)) or 0)
    except Exception:  # noqa: BLE001
        return 0


def _days_left_ceil(expires_at, fallback) -> int:
    """Сколько дней осталось до конца ключа, с округлением вверх (минимум 1).

    SQL отдаёт целую часть: ключ, до конца которого 5 часов, получал «через 0 дней».
    """
    try:
        from datetime import datetime, timezone
        dt = datetime.fromisoformat(str(expires_at).replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        seconds = (dt - datetime.now(timezone.utc)).total_seconds()
        return max(1, int(-(-seconds // 86400)))
    except Exception:  # noqa: BLE001
        try:
            return max(1, int(fallback))
        except (TypeError, ValueError):
            return 1


async def check_and_send_expiry_notifications(bot: Bot) -> None:
    """
    Checks and sends notifications about expiring keys.
    
    Uses a single HTML contract. Dynamic substitutions 
    are escaped via escape_html().
    """
    logger.info("⏳ Запуск проверки истекающих ключей...")
    try:
        from bot.utils.event_placeholders import build_user_event_context, render_event_placeholders
        from bot.utils.text import send_media_or_text
        days = int(get_setting('notification_days', '3'))
        from bot.utils.message_editor import get_message_data
        
        # Default text in HTML
        default_notification = (
            '⚠️ <b>Ваш VPN-ключ %ключ_имя% скоро истекает!</b>\n\n'
            'Через %ключ_дней_до_окончания% дней закончится срок действия вашего ключа.\n\n'
            'Продлите подписку, чтобы сохранить доступ к VPN без перерыва!'
        )
        notification_data = get_message_data('notification_text', default_notification)
        notification_text = notification_data.get('text', default_notification)
        notification_media = notification_data.get('media_file_id')
        notification_media_type = notification_data.get('media_type')
        
        expiring_keys = get_expiring_keys(days)
        sent_count = 0

        # v1.151 trial notice
        trial_tariff_ids = set()
        try:
            from database.requests import get_trial_tariff_id, get_groups_with_trial
            if get_trial_tariff_id():
                trial_tariff_ids.add(int(get_trial_tariff_id()))
            for _g in get_groups_with_trial():
                if _g.get('trial_tariff_id'):
                    trial_tariff_ids.add(int(_g['trial_tariff_id']))
        except Exception as _e:
            logger.warning(f"Не удалось определить пробные тарифы: {_e}")
        default_trial_notification = (
            '⏳ <b>Пробный период скоро закончится</b>\n\n'
            'Ключ %ключ_имя% действует ещё %ключ_дней_до_окончания% дн.\n\n'
            'Чтобы продолжить пользоваться сервисом, просто нажмите «Купить / продлить» и выберите тариф. '
            'Оставшиеся дни добавятся к новому сроку, а ключ и подписка в приложении останутся прежними — '
            'ничего настраивать заново не нужно.'
        )
        trial_notification_text = get_setting('trial_notification_text', '') or default_trial_notification
        
        for key_info in expiring_keys:
            vpn_key_id = key_info['vpn_key_id']
            user_telegram_id = key_info['user_telegram_id']
            days_left = _days_left_ceil(key_info.get('expires_at'), key_info['days_left'])
            keyname = key_info.get('custom_name') or f"Ключ #{vpn_key_id}"
            
            # Checking if we sent today
            if is_notification_sent_today(vpn_key_id):
                continue
            
            event_context = build_user_event_context(user_telegram_id)
            event_context.update({
                'key_name': keyname,
                'key_days_left': days_left,
            })
            is_trial_key = bool(key_info.get('tariff_id')) and int(key_info['tariff_id']) in trial_tariff_ids
            text = render_event_placeholders(
                trial_notification_text if is_trial_key else notification_text,
                'key_expiring',
                event_context,
                mode='html',
            )
            text += _auto_renew_note(vpn_key_id)
            
            # Keyboard with "My keys" and "Home" buttons
            builder = InlineKeyboardBuilder()
            builder.row(InlineKeyboardButton(text="🔄 ПРОДЛИТЬ", callback_data=f"key_renew:{vpn_key_id}", style="success"))
            builder.row(InlineKeyboardButton(text="🔑 Мои ключи", callback_data="my_keys"))
            builder.row(InlineKeyboardButton(text="🈴 На главную", callback_data="start"))
            kb = builder.as_markup()
            
            try:
                await send_media_or_text(
                    bot,
                    chat_id=user_telegram_id,
                    text=text,
                    media=notification_media,
                    media_type=notification_media_type,
                    reply_markup=kb,
                )
                log_notification_sent(vpn_key_id)
                sent_count += 1
            except Exception as e:
                if is_bot_blocked_error(e):
                    mark_user_bot_blocked(user_telegram_id)
                    logger.info(f"Пользователь {user_telegram_id} помечен как заблокировавший бота")
                else:
                    logger.warning(f"Не удалось отправить уведомление пользователю {user_telegram_id}: {e}")
            
            # Slight delay between messages
            await asyncio.sleep(0.3)
        
        if sent_count > 0:
            logger.info(f"📬 Отправлено {sent_count} уведомлений об истечении ключей")
        else:
            logger.info("Нет ключей требующих уведомления")
    
    except Exception as e:
        logger.error(f"Ошибка в check_and_send_expiry_notifications: {e}")


def get_seconds_until(target_hour: int, target_minute: int = 0) -> int:
    """
    Calculates the number of seconds until the specified time of day.
    
    Args:
        target_hour: Target hour (0-23)
        target_minute: Target minute (0-59)
    
    Returns:
        Number of seconds until target time
    """
    now = datetime.now()
    target = now.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)
    
    # If time has already passed today, we plan for tomorrow
    if target <= now:
        target += timedelta(days=1)
    
    return int((target - now).total_seconds())


_DAILY_STEPS = ("stats", "backup", "expiry", "autorenew", "snapshot")


def _daily_state(now: Optional[datetime] = None) -> Dict[str, Any]:
    """Какие шаги ежедневных задач уже выполнены сегодня: {'date': 'ГГГГ-ММ-ДД', 'steps': [...]}.
    now — тот же момент, что у вызывающего (иначе около полуночи «сегодня» у них разное)."""
    import json as _json
    today = (now or datetime.now()).strftime("%Y-%m-%d")
    try:
        state = _json.loads(get_setting("daily_done", "") or "{}")
    except Exception:
        state = {}
    if not isinstance(state, dict) or state.get("date") != today:
        return {"date": today, "steps": [], "fresh": not state}
    state.setdefault("steps", [])
    return state


def _daily_mark(step: str) -> None:
    import json as _json
    from database.requests import set_setting
    state = _daily_state()
    if step not in state["steps"]:
        state["steps"].append(step)
    set_setting("daily_done", _json.dumps({"date": state["date"], "steps": state["steps"]}))


def _daily_pending(now: datetime, target_hour: int, target_minute: int) -> bool:
    """Есть ли невыполненные сегодня шаги, хотя время запуска уже прошло (бот был выключен
    или перезапущен в это время). При самом первом запуске ничего не догоняем."""
    import json as _json
    if now < now.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0):
        return False
    required = _DAILY_STEPS + (("monthly",) if now.day == 1 else ())
    if not (get_setting("daily_done", "") or "").strip():
        from database.requests import set_setting
        set_setting("daily_done", _json.dumps({"date": now.strftime("%Y-%m-%d"), "steps": list(required)}))
        return False
    state = _daily_state(now)
    return any(step not in state["steps"] for step in required)


async def _run_daily_step(name: str, coro, key: Optional[str] = None) -> None:
    """v1.157: ошибка одного шага не прерывает остальные ежедневные задачи.
    key — шаг запоминается как выполненный сегодня (оборванный перезапуском повторится при старте)."""
    if key and key in _daily_state()["steps"]:
        coro.close()
        return
    failed = False
    try:
        await coro
    except asyncio.CancelledError:
        raise
    except Exception as e:
        failed = True
        logger.error(f"Ошибка шага ежедневных задач «{name}»: {e}", exc_info=True)
    if key and not failed:
        # Упавший шаг НЕ помечаем выполненным: иначе бэкап или уведомления
        # молча пропускались бы до следующего дня и не догонялись при рестарте.
        _daily_mark(key)


async def run_daily_tasks(bot: Bot) -> None:
    """
    Background task for running daily tasks.
    
    Schedule:
    - 03:00 — Daily statistics
    - 03:05 — Archive with backups
    
    Args:
        bot: Bot instance
    """
    logger.info("🕐 Планировщик ежедневных задач запущен")
    
    while True:
        try:
            # Read the time from the settings or use the default 03:00
            time_str = get_setting('daily_tasks_time', '03:00')
            try:
                target_hour, target_minute = map(int, time_str.split(':'))
            except Exception as e:
                logger.error(f"Некорректный формат настройки daily_tasks_time '{time_str}': {e}. Используем 03:00")
                target_hour, target_minute = 3, 0

            # We wait until the specified time
            if _daily_pending(datetime.now(), target_hour, target_minute):
                # бот был выключен или перезапущен во время запуска задач — догоняем невыполненное
                seconds_to_wait = 90
                logger.info("Ежедневные задачи за сегодня не завершены — догоняю через 90 с")
            else:
                seconds_to_wait = get_seconds_until(target_hour, target_minute)
                logger.info(f"Следующий запуск задач ({time_str}) через {seconds_to_wait // 3600}ч {(seconds_to_wait % 3600) // 60}м")
            
            await asyncio.sleep(seconds_to_wait)
            
            # Sending statistics
            logger.info("📊 Запуск отправки суточной статистики...")
            await _run_daily_step("суточная статистика", send_daily_stats(bot), "stats")

            # Автоочистка панели от осиротевших ключей (user_*, которых нет в БД)
            try:
                from bot.handlers.admin.users_keys_deleted import cleanup_orphaned_panel_clients
                cleanup_stats = await cleanup_orphaned_panel_clients()
                if cleanup_stats['deleted_count'] or cleanup_stats['errors_count']:
                    logger.info(
                        "🧹 Автоочистка панели: удалено %s, ошибок %s",
                        cleanup_stats['deleted_count'], cleanup_stats['errors_count'],
                    )
            except Exception as e:
                logger.error(f"Ошибка автоочистки панели: {e}")

            # Автоудаление истекших ключей (30+ дней по умолчанию) с уведомлением
            try:
                from bot.services.expired_key_autodelete import process_expired_key_autodeletion
                autodelete_stats = await process_expired_key_autodeletion(bot)
                if not autodelete_stats.get('skipped') and (autodelete_stats['deleted_count'] or autodelete_stats['errors_count']):
                    logger.info(
                        "🗑 Автоудаление истекших ключей: уведомлено %s, удалено %s, ошибок %s",
                        autodelete_stats['notified_count'], autodelete_stats['deleted_count'], autodelete_stats['errors_count'],
                    )
            except Exception as e:
                logger.error(f"Ошибка автоудаления истекших ключей: {e}")

            # Удаление неактивных ключей именно с панели (сам ключ в боте
            # остаётся, клиент может продлить как обычно)
            try:
                from bot.services.panel_only_cleanup import process_panel_only_cleanup
                panel_cleanup_stats = await process_panel_only_cleanup()
                if panel_cleanup_stats['cleaned_count'] or panel_cleanup_stats['errors_count']:
                    logger.info(
                        "🧹 Очистка неактивных ключей с панели: убрано %s, ошибок %s",
                        panel_cleanup_stats['cleaned_count'], panel_cleanup_stats['errors_count'],
                    )
            except Exception as e:
                logger.error(f"Ошибка очистки неактивных ключей с панели: {e}")
            
            # Wait 5 minutes
            await asyncio.sleep(300)
            
            # Sending a backup
            logger.info("📦 Запуск создания и отправки бэкапа...")
            await _run_daily_step("бэкап", send_backup_archive(bot), "backup")
            
            # Wait 5 minutes
            await asyncio.sleep(300)
            
            # Sending notifications to users
            await _run_daily_step("уведомления об истечении", check_and_send_expiry_notifications(bot), "expiry")

            # Автопродление ключей с личного баланса
            await _run_daily_step("автопродление", process_auto_renewals(bot), "autorenew")

            # Купон для клиентов, ушедших неделю назад (выключено по умолчанию, повторов нет)
            from bot.services.lapsed_coupons import process_lapsed_coupons
            await _run_daily_step("купоны вернувшимся", process_lapsed_coupons(bot))

            # Снапшот трафика для графика статистики
            await _run_daily_step("снапшот трафика", snapshot_daily_traffic(), "snapshot")
            
            # Monthly traffic reset (1st day of every month)
            if datetime.now().day == 1:
                await _run_daily_step("ежемесячное обслуживание", monthly_traffic_reset(bot), "monthly")
            
            # We wait a little so as not to start again at the same minute
            await asyncio.sleep(60)
            
        except asyncio.CancelledError:
            logger.info("Планировщик ежедневных задач остановлен")
            break
        except Exception as e:
            logger.error(f"Ошибка в планировщике ежедневных задач: {e}")
            # We wait an hour and try again
            await asyncio.sleep(3600)


async def check_and_notify_updates(bot: Bot) -> None:
    """
    Checks for updates and notifies administrators if there are any.
    
    Args:
        bot: Bot instance
    """
    if not is_update_notifications_enabled():
        logger.info("🔕 Уведомления о новых версиях отключены, фоновая проверка пропущена")
        return

    logger.info("🔍 Ежедневная проверка обновлений...")
    
    # Checking if GitHub URL is configured
    if not GITHUB_REPO_URL:
        logger.warning("GitHub URL не настроен, пропускаем проверку обновлений")
        return

    # Checking the unlock conditions
    try_unblock()

    if is_update_blocked():
        logger.info("🔒 Обновления заблокированы, отправляем уведомление")
        msg = get_blocked_message()
        # OK button to close the notification
        builder = InlineKeyboardBuilder()
        builder.row(InlineKeyboardButton(text="✅ OK", callback_data="dismiss_msg"))
        kb = builder.as_markup()
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(
                    chat_id=admin_id,
                    text=msg,
                    reply_markup=_with_home(kb),
                    parse_mode="HTML"
                )
            except Exception as e:
                logger.warning(f"Не удалось отправить уведомление о блокировке админу {admin_id}: {e}")
        return
        
    try:
        # Checking for updates
        success, commits_behind, log_text, has_blocking, blocking_commit, is_beta_only = await asyncio.to_thread(check_for_updates)
        
        if success and commits_behind > 0:
            if is_beta_only:
                logger.info(f"📦 Найдено {commits_behind} новых коммитов, но все они бета-версии (начинаются с '?'). Уведомление не отправляется.")
                return
                
            logger.info(f"📦 Найдено {commits_behind} новых коммитов")
            
            # Update button (same callback_data as in the admin panel)
            builder = InlineKeyboardBuilder()
            builder.row(
                InlineKeyboardButton(
                    text="🔄 Обновить бота", 
                    callback_data="admin_update_bot"
                )
            )
            
            kb = builder.as_markup()
            
            # Generating the notification text
            notify_text = f"📦 <b>Доступно обновление!</b>\n\n{log_text}"
            
            # Sending notifications to admins
            for admin_id in ADMIN_IDS:
                try:
                    await bot.send_message(
                        chat_id=admin_id,
                        text=notify_text,
                        reply_markup=_with_home(kb),
                        parse_mode="HTML"
                    )
                except Exception as e:
                    logger.warning(f"Не удалось отправить уведомление об обновлении админу {admin_id}: {e}")
        else:
            logger.info("✅ Обновлений не найдено")
            
    except Exception as e:
        logger.error(f"Ошибка при проверке обновлений: {e}")


async def run_update_check_scheduler(bot: Bot) -> None:
    """
    Background task for checking updates daily.
    
    Schedule:
    - 12:00 — Checking for updates
    
    Args:
        bot: Bot instance
    """
    logger.info("🕐 Планировщик обновлений запущен")
    
    while True:
        try:
            # Read the time from the settings or use the default 12:00
            time_str = get_setting('update_check_time', '12:00')
            try:
                target_hour, target_minute = map(int, time_str.split(':'))
            except Exception as e:
                logger.error(f"Некорректный формат настройки update_check_time '{time_str}': {e}. Используем 12:00")
                target_hour, target_minute = 12, 0

            # We wait until the specified time
            seconds_to_wait = get_seconds_until(target_hour, target_minute)
            logger.info(f"Следующая проверка обновлений ({time_str}) через {seconds_to_wait // 3600}ч {(seconds_to_wait % 3600) // 60}м")
            
            await asyncio.sleep(seconds_to_wait)
            
            # Checking for updates
            await check_and_notify_updates(bot)
            
            # We wait 5 minutes so as not to start again
            await asyncio.sleep(300)
            
        except asyncio.CancelledError:
            logger.info("Планировщик обновлений остановлен")
            break
        except Exception as e:
            logger.error(f"Ошибка в планировщике обновлений: {e}")
            # We wait an hour and try again
            await asyncio.sleep(3600)


# ============================================================================
# TRAFFIC SYNCHRONIZATION (every 5 minutes)
# ============================================================================

# Traffic notification thresholds (% of remaining traffic)
TRAFFIC_THRESHOLDS = [10, 5, 3, 2, 1, 0]


async def _monthly_traffic_reset_impl(bot: Bot) -> None:
    """
    Monthly tasks (1st day of each month):
    
    1. Reset traffic (if monthly_traffic_reset_enabled = 1)
    2. Reconciliation of the database and the panel (ALWAYS) - correction of discrepancies between expiryTime and totalGB
    
    Args:
        bot: Bot instance
    """
    from database.requests import (
        get_all_active_keys_with_server,
        reset_key_traffic_notification,
        update_key_traffic_limit,
        get_tariff_by_id
    )
    from database.db_groups import get_all_groups
    from bot.services.vpn_api import sync_key_to_panel_state

    # Автосброс трафика теперь настраивается ОТДЕЛЬНО для каждой группы
    # тарифов (см. миграцию v85), а не одним общим флагом на весь бот —
    # это позволяет иметь одновременно линейку тарифов по времени (со
    # сбросом) и отдельную линейку чисто по трафику (без сброса).
    groups_reset_map = {g['id']: bool(g.get('monthly_reset_enabled')) for g in get_all_groups()}
    any_group_reset_enabled = any(groups_reset_map.values())
    reset_enabled = any_group_reset_enabled
    all_keys = get_all_active_keys_with_server()
    all_servers = get_all_servers()
    initial_snapshots = await collect_server_snapshots(all_keys, all_servers)
    
    # === PART 1: Traffic reset (для ключей из групп с включённым автосбросом) ===
    reset_success = 0
    reset_errors = 0

    if any_group_reset_enabled:
        logger.info("🔄 Запуск ежемесячного сброса трафика (по группам тарифов)...")
        keys = all_keys
        keys_with_limit = [k for k in keys if (k.get('traffic_limit', 0) or 0) > 0] if keys else []

        for key in keys_with_limit:
            try:
                tariff_id = key.get('tariff_id')
                tariff = get_tariff_by_id(tariff_id) if tariff_id else None
                group_id = tariff.get('group_id') if tariff else None
                if not groups_reset_map.get(group_id, False):
                    continue

                panel_snapshot = initial_snapshots.snapshots.get(int(key['server_id']))
                if panel_snapshot is None:
                    raise RuntimeError("Panel snapshot is unavailable")

                tariff_limit = key.get('traffic_limit', 0) or 0
                if tariff and (tariff.get('traffic_limit_gb', 0) or 0) > 0:
                    tariff_limit = tariff['traffic_limit_gb'] * (1024**3)

                # Updating the database
                update_key_traffic_limit(key['id'], tariff_limit)
                reset_key_traffic_notification(key['id'])

                # Push to the panel (up/down reset + correct data from the database)
                await sync_key_to_panel_state(
                    key['id'],
                    reset_traffic=True,
                    panel_snapshot=panel_snapshot,
                )
                reset_success += 1
            except Exception as e:
                reset_errors += 1
                logger.error(f"Ошибка сброса трафика для ключа {key['id']}: {e}")
    else:
        logger.info("🔄 Ежемесячный сброс трафика отключён")
    
    # === PART 2: Database reconciliation↔panel (ALWAYS) ===
    logger.info("🔍 Запуск ежемесячной сверки БД↔панель...")
    sync_fixed = 0
    sync_errors = 0
    
    reconciliation_snapshots = (
        await collect_server_snapshots(all_keys, all_servers)
        if reset_enabled
        else initial_snapshots
    )
    reconciliation_plan = await run_db_to_panel_sync(
        all_keys,
        all_servers,
        apply=True,
        snapshots=reconciliation_snapshots,
    )
    sync_fixed = sum(report.changed for report in reconciliation_plan.reports)
    sync_errors = reconciliation_plan.errors

    # ===Report to admins ===
    report_parts = ["🔄 <b>Ежемесячное обслуживание</b>\n"]
    if reset_enabled:
        report_parts.append(f"📊 <b>Сброс трафика:</b> ✅ {reset_success}")
        if reset_errors > 0:
            report_parts.append(f"  ❌ Ошибок: {reset_errors}")
    report_parts.append(f"🔍 <b>Сверка БД↔панель:</b> 🔧 {sync_fixed}")
    if sync_errors > 0:
        report_parts.append(f"  ❌ Ошибок: {sync_errors}")
    
    report = "\n".join(report_parts)
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                chat_id=admin_id,
                text=report,
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🈴 На главную", callback_data="start")]])
            )
        except Exception as e:
            logger.warning(f"Не удалось отправить отчёт админу {admin_id}: {e}")

async def monthly_traffic_reset(bot: Bot) -> None:
    """Run monthly panel maintenance under the regular mutation gate."""
    async with panel_sync_coordinator.regular():
        await _monthly_traffic_reset_impl(bot)


async def sync_traffic_stats(
    bot: Bot,
    *,
    keys: Optional[List[Dict[str, Any]]] = None,
    servers: Optional[List[Dict[str, Any]]] = None,
    snapshots: Optional[SnapshotCollection] = None,
) -> SnapshotCollection:
    """
    Queries all servers and updates the traffic cache for each key.
    Checks notification thresholds and sends notifications to users.
    
    Graceful degradation: if the server is unavailable, log WARNING,
    We do not reset the traffic, we continue processing the remaining servers.
    """
    from database.requests import (
        get_all_active_keys_with_server, bulk_update_traffic,
        update_key_notified_pct, get_setting
    )
    
    keys = list(keys) if keys is not None else get_all_active_keys_with_server()
    if not keys:
        return snapshots or SnapshotCollection()
    
    servers = list(servers) if servers is not None else get_all_servers()
    collection = snapshots or await collect_server_snapshots(keys, servers)
    for server_id, error in collection.errors.items():
        logger.warning(
            "Traffic synchronization skipped server %s: %s",
            server_id,
            error,
        )

    # Only changed cumulative counters are written to SQLite.
    traffic_updates = collect_changed_traffic_updates(keys, collection.snapshots)
    
    # Mass update of traffic in the database
    if traffic_updates:
        bulk_update_traffic(traffic_updates)

    # Checking notification thresholds
    notification_text_template = get_setting(
        'traffic_notification_text',
        '⚠️ По ключу <b>%ключ_имя%</b> осталось %ключ_трафик_процент_остатка%% трафика (%ключ_трафик_использовано% из %ключ_трафик_лимит%)'
    )

    for key in keys:
        try:
            server_id = int(key['server_id'])
        except (KeyError, TypeError, ValueError):
            continue
        if server_id not in collection.snapshots:
            continue
        if not key.get('_traffic_snapshot_known'):
            continue
        traffic_limit = key.get('traffic_limit', 0) or 0
        if traffic_limit == 0:
            continue  # Unlimited - skip it
        
        # We use the updated value or from the database
        traffic_used = key.get('_new_traffic_used', key.get('traffic_used', 0) or 0)
        notified_pct = key.get('traffic_notified_pct', 100)
        
        # Calculate the remaining percentage
        remaining_pct = max(0, (1 - traffic_used / traffic_limit) * 100)
        
        # Checking the thresholds
        for threshold in TRAFFIC_THRESHOLDS:
            if remaining_pct <= threshold and notified_pct > threshold:
                # Sending a notification
                telegram_id = key.get('telegram_id')
                if telegram_id:
                    # Forming the key name
                    if key.get('custom_name'):
                        keyname = key['custom_name']
                    elif key.get('client_uuid'):
                        uuid = key['client_uuid']
                        keyname = f"{uuid[:4]}...{uuid[-4:]}" if len(uuid) >= 8 else uuid
                    else:
                        keyname = f"Ключ #{key['id']}"
                    
                    from bot.utils.event_placeholders import build_user_event_context, render_event_placeholders

                    event_context = build_user_event_context(int(telegram_id))
                    event_context.update(
                        {
                            'key_name': keyname,
                            'key_traffic_remaining_percent': threshold,
                            'key_traffic_used_text': format_traffic(traffic_used),
                            'key_traffic_limit_text': format_traffic(traffic_limit),
                        }
                    )
                    msg = render_event_placeholders(
                        notification_text_template,
                        'key_traffic_low',
                        event_context,
                        mode='html',
                    )
                    
                    try:
                        await bot.send_message(
                            chat_id=telegram_id,
                            text=msg,
                            parse_mode="HTML",
                            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🈴 На главную", callback_data="start")]]),
                        )
                    except Exception as e:
                        logger.warning(f"Не удалось отправить уведомление о трафике пользователю {telegram_id}: {e}")
                
                # Update the threshold in the database
                update_key_notified_pct(key['id'], threshold)
                key['traffic_notified_pct'] = threshold
                break  # Only one notification at a time
    
    # For subscription keys: if according to our traffic counter the traffic is exhausted or
    # the key has expired - we disconnect ALL clients with this email on the server immediately.
    # totalGB on individual inbounds is the same, but clients will not disconnect themselves
    # until their own counter reaches the limit, so we do it manually.
    from database.db_keys import is_key_active, is_traffic_exhausted
    from bot.services.vpn_api import ensure_subscription_keys_on_server

    for key in keys:
        if not key.get('sub_id'):
            continue
        # Replace traffic_used with a fresh value for verification
        merged = dict(key)
        if '_new_traffic_used' in key:
            merged['traffic_used'] = key['_new_traffic_used']
        if is_traffic_exhausted(merged) or not is_key_active(merged):
            panel_snapshot = collection.snapshots.get(int(key['server_id']))
            if panel_snapshot is None:
                continue
            try:
                await ensure_subscription_keys_on_server(
                    key['id'],
                    panel_snapshot=panel_snapshot,
                )
            except Exception as e:
                logger.warning(
                    f"sync_traffic_stats: ensure_subscription_keys для key {key['id']} "
                    f"при истечении не удался: {e}"
                )

    logger.debug(f"Синхронизация трафика завершена: обновлено {len(traffic_updates)} ключей")
    return collection


async def materialize_subscription_state(
    *,
    keys: Optional[List[Dict[str, Any]]] = None,
    servers: Optional[List[Dict[str, Any]]] = None,
    snapshots: Optional[SnapshotCollection] = None,
) -> None:
    """
    Full pass through all active keys with challenge
    ensure_subscription_keys_on_server() - finishes missing clients
    in subscription mode and deletes unnecessary ones in keys mode.

    Runs once every ~30 minutes (every 6 traffic-sync cycles).
    """
    from database.requests import get_all_active_keys_with_server
    keys = list(keys) if keys is not None else get_all_active_keys_with_server()
    if not keys:
        return

    logger.info(f"🔁 materialize_subscription_state: проход по {len(keys)} ключам")
    servers = list(servers) if servers is not None else get_all_servers()
    plan = await run_db_to_panel_sync(
        keys,
        servers,
        apply=True,
        snapshots=snapshots,
    )
    stats_total: Dict[str, int] = {}
    for report in plan.reports:
        for name, value in report.stats.items():
            stats_total[name] = stats_total.get(name, 0) + int(value or 0)
        if report.error:
            logger.warning(
                "materialize_subscription_state skipped server %s: %s",
                report.server_name,
                report.error,
            )
    if any(stats_total.values()):
        logger.info(f"🔁 materialize_subscription_state завершён: {stats_total}")


async def run_channel_posts_scheduler(bot: Bot) -> None:
    """
    Фоновая задача публикации запланированных постов в маркетинговый канал.
    Проверяет очередь каждую минуту, публикует созревшие посты и уведомляет
    администраторов об успехе или неудаче каждой публикации.

    Заменяет собой системный at/atd, который оказался нестабилен на этом
    сервере (посты молча не публиковались без видимой причины).
    """
    from database.requests import (
        get_due_scheduled_posts,
        mark_scheduled_post_sent,
        reschedule_post_to_next_day,
        record_post_retry_error,
    )

    # Правило повтора: если публикация не удалась, планировщик продолжает
    # пробовать её на каждом цикле (раз в минуту) в течение дня, но не
    # позже 21:00 по Москве. Если к этому времени пост так и не опубликован,
    # он автоматически переносится на то же время следующего дня.
    MSK_OFFSET_HOURS = 3
    RETRY_CUTOFF_HOUR_MSK = 21

    logger.info("📢 Планировщик постов канала запущен (проверка каждую минуту)")
    await asyncio.sleep(15)

    while True:
        try:
            from bot.services.license import is_feature_available as _feature_ok
            due_posts = get_due_scheduled_posts(limit=10) if _feature_ok("channel_posts") else []
            now_msk = datetime.utcnow() + timedelta(hours=MSK_OFFSET_HOURS)
            past_cutoff = now_msk.hour >= RETRY_CUTOFF_HOUR_MSK

            for post in due_posts:
                post_id = post['id']
                channel_id = post['channel_id']
                try:
                    media_id = post.get('media_file_id')
                    if media_id:
                        media_type = post.get('media_type')
                        send, arg = {
                            'video': (bot.send_video, 'video'),
                            'animation': (bot.send_animation, 'animation'),
                        }.get(media_type, (bot.send_photo, 'photo'))
                        from bot.handlers.admin.channel_posts import _is_split_post
                        split = _is_split_post(post['content'], media_id)
                        msg = None
                        if split and media_type not in ('video', 'animation'):
                            # Фото + длинный текст: одним сообщением (фото превью над текстом).
                            from bot.utils.post_media import publish_photo_with_long_text
                            msg = await publish_photo_with_long_text(
                                bot, channel_id, post_id, media_id, post['content'],
                            )
                        if msg is None:
                            msg = await send(
                                channel_id, **{arg: media_id},
                                caption=None if split else (post['content'] or None), parse_mode='HTML',
                            )
                            if split:
                                # Текст длиннее подписи (1024): вторым сообщением, ответом на медиа.
                                await bot.send_message(
                                    channel_id, post['content'], parse_mode='HTML',
                                    reply_to_message_id=msg.message_id,
                                )
                    else:
                        msg = await bot.send_message(
                            channel_id, post['content'], parse_mode='HTML',
                        )
                    mark_scheduled_post_sent(post_id)
                    logger.info(f"📢 Пост #{post_id} опубликован в {channel_id}, message_id={msg.message_id}")
                    preview = post['content'][:80].replace('\n', ' ')
                    for admin_id in ADMIN_IDS:
                        try:
                            await bot.send_message(
                                admin_id,
                                f"✅ Пост #{post_id} опубликован в {channel_id}\n\n<i>{preview}...</i>",
                                parse_mode='HTML',
                                reply_markup=_with_home(),
                            )
                        except Exception:
                            pass
                except Exception as post_error:
                    error_text = str(post_error)
                    record_post_retry_error(post_id, error_text)
                    if past_cutoff:
                        reschedule_post_to_next_day(post_id)
                        logger.warning(
                            f"⏰ Пост #{post_id} не опубликован до 21:00 МСК, перенесён на завтра: {error_text}"
                        )
                        for admin_id in ADMIN_IDS:
                            try:
                                await bot.send_message(
                                    admin_id,
                                    f"⏰ Пост #{post_id} в {channel_id} не удалось опубликовать до 21:00 МСК — "
                                    f"перенесён на то же время завтра.\n<pre>{error_text[:500]}</pre>",
                                    parse_mode='HTML',
                                    reply_markup=_with_home(),
                                )
                            except Exception:
                                pass
                    else:
                        logger.warning(
                            f"⚠️ Пост #{post_id} не опубликован (попробуем снова в течение дня): {error_text}"
                        )
        except Exception as e:
            logger.error(f"Ошибка в планировщике постов канала: {e}", exc_info=True)

        await asyncio.sleep(60)


async def run_duplicate_detection_scheduler(bot: Bot) -> None:
    """
    Раз в сутки проверяет каждый активный сервер на потенциальные
    дубликаты клиентов (ботовый + вручную созданный с пересекающимися IP)
    и уведомляет админов только о НОВЫХ находках — с интерактивными
    кнопками для ручного решения (удалить / объединить / игнорировать).
    Ботовый клиент никогда не удаляется автоматически.
    """
    from bot.services.duplicate_detection import find_potential_duplicate_clients
    from bot.keyboards.admin_duplicate_pairs import duplicate_pair_notification_kb

    logger.info("🔍 Планировщик обнаружения дубликатов клиентов запущен (раз в сутки)")
    await asyncio.sleep(120)

    while True:
        try:
            from database.requests import get_active_servers, save_duplicate_pair

            servers = get_active_servers()
            for server in servers:
                server_id = int(server['id'])
                try:
                    pairs = await find_potential_duplicate_clients(server_id)
                except Exception as e:
                    logger.warning(f"Не удалось проверить дубликаты для сервера {server_id}: {e}")
                    continue

                for pair in pairs:
                    shared_ips_str = ','.join(sorted(pair['shared_ips']))
                    is_new = save_duplicate_pair(
                        server_id, pair['bot_email'], pair['manual_email'], shared_ips_str,
                    )
                    if not is_new:
                        continue

                    from database.requests import get_pending_duplicate_pairs
                    latest = get_pending_duplicate_pairs(limit=1)
                    if not latest:
                        continue
                    pair_row = latest[0]

                    text = (
                        f"🔍 <b>Возможный дубликат клиента</b>\n\n"
                        f"Ботовый: <code>{pair['bot_email']}</code>\n"
                        f"Вручную созданный: <code>{pair['manual_email']}</code>\n"
                        f"Общие IP за 30 дней: <code>{shared_ips_str}</code>\n\n"
                        f"Похоже, это один и тот же человек. Ботовый ключ никогда не удаляется."
                    )
                    for admin_id in ADMIN_IDS:
                        try:
                            await bot.send_message(
                                admin_id, text, parse_mode='HTML',
                                reply_markup=_with_home(duplicate_pair_notification_kb(pair_row['id'])),
                            )
                        except Exception:
                            pass
        except Exception as e:
            logger.error(f"Ошибка в планировщике обнаружения дубликатов: {e}", exc_info=True)

        await asyncio.sleep(24 * 60 * 60)


async def run_traffic_sync_scheduler(bot: Bot) -> None:
    """
    Background task to synchronize traffic every 5 minutes.
    Every 12 cycles (≈60 min) additionally causes
    materialize_subscription_state() to fit clients on panels
    under the current bot_mode.

    Args:
        bot: Bot instance
    """
    logger.info("📊 Планировщик синхронизации трафика запущен (каждые 5 мин, materialize каждые 60 мин)")

    # First launch 30 seconds after the bot starts
    await asyncio.sleep(30)

    cycle = 0
    while True:
        try:
            async with panel_sync_coordinator.regular():
                from database.requests import get_all_active_keys_with_server

                cycle_keys = get_all_active_keys_with_server()
                cycle_servers = get_all_servers()
                cycle_snapshots = await collect_server_snapshots(
                    cycle_keys,
                    cycle_servers,
                )
                await sync_traffic_stats(
                    bot,
                    keys=cycle_keys,
                    servers=cycle_servers,
                    snapshots=cycle_snapshots,
                )
                try:
                    from bot.services.server_alerts import process_server_health
                    await process_server_health(
                        bot, cycle_servers, cycle_snapshots.errors,
                        checked_ids=set(cycle_snapshots.snapshots.keys()),
                    )
                except Exception as e:
                    logger.error(f"Ошибка проверки доступности серверов: {e}")
                try:
                    from bot.services.key_lifecycle import process_expired_key_lifecycle_events

                    await process_expired_key_lifecycle_events()
                except Exception as e:
                    logger.error(f"Ошибка обработки key_expired lifecycle events: {e}")
                cycle += 1
                # Reuse the same snapshots every twelfth cycle (about 60 minutes).
                if cycle % 12 == 0:
                    try:
                        await materialize_subscription_state(
                            keys=cycle_keys,
                            servers=cycle_servers,
                            snapshots=cycle_snapshots,
                        )
                    except Exception as e:
                        logger.error(f"Ошибка в materialize_subscription_state: {e}")
                # Пинг серверов — на первом цикле после запуска и дальше каждый третий (раз в ~15 минут):
                # иначе частые перезапуски откладывают пинг, и проверка «Планировщик» поднимает ложную тревогу
                if cycle % 3 == 1:
                    try:
                        await update_all_server_latencies()
                    except Exception as e:
                        logger.error(f"Ошибка обновления пинга серверов: {e}")

            # Wait 5 minutes
            await asyncio.sleep(300)

        except asyncio.CancelledError:
            logger.info("Планировщик синхронизации трафика остановлен")
            break
        except Exception as e:
            logger.error(f"Ошибка в планировщике синхронизации трафика: {e}")
            # Wait 2 minutes and try again
            await asyncio.sleep(120)


async def run_license_check_scheduler(bot: Bot) -> None:
    """Фоновая задача периодической проверки лицензии whitelabel-партнёра
    (каждые 6 часов)."""
    from bot.services.license import refresh_license_status, get_license_key

    # v1.165: планировщик работает всегда — ключ могли ввести кнопкой уже после
    # запуска бота, и без регулярной проверки функции отключились бы через 72 часа.
    logger.info("🔑 Планировщик проверки лицензии запущен (каждые 6 часов)")

    while True:
        try:
            if get_license_key():
                await refresh_license_status()
            from bot.services.license_limits import process_license_notices
            await process_license_notices(bot)
        except asyncio.CancelledError:
            logger.info("Планировщик проверки лицензии остановлен")
            break
        except Exception as e:
            logger.error(f"Ошибка в планировщике проверки лицензии: {e}")

        await asyncio.sleep(6 * 3600)


async def run_license_purchase_sweeper(bot: Bot) -> None:
    """Только на ГЛАВНОЙ инсталляции: каждые 2 минуты проверяет оплаты лицензий,
    по которым покупатель не нажал «Я оплатил», и сам выдаёт ключ."""
    from bot.services.license import is_license_server
    from bot.services.license_purchase import (
        process_abandoned_license_purchases, process_license_expiry_reminders,
    )

    if not is_license_server():
        return

    logger.info("🔑 Автовыдача оплаченных лицензий запущена (каждые 2 минуты)")
    await asyncio.sleep(30)
    _tick = 0
    while True:
        try:
            await process_abandoned_license_purchases(bot)
            if _tick % 30 == 0:  # напоминания об окончании — примерно раз в час
                await process_license_expiry_reminders(bot)
            _tick += 1
        except asyncio.CancelledError:
            logger.info("Автовыдача лицензий остановлена")
            break
        except Exception as e:
            logger.error(f"Ошибка автовыдачи лицензий: {e}")
        await asyncio.sleep(120)
