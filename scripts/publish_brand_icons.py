"""Публикует фирменный набор ECLIPSE Signature в Telegram и подключает его к боту.

Запускать на сервере бота (нужны secrets.env/config.py с BOT_TOKEN, доступ к БД и
Telegram Premium у владельца набора — user_id из ADMIN_IDS):

    python scripts/publish_brand_icons.py
    python scripts/publish_brand_icons.py --owner-id 123456789

Скрипт:
  1. создаёт (или дополняет) набор пользовательских эмодзи
     eclipse_exclusive_by_<username_бота> из 67 PNG-иконок;
  2. сохраняет карту {эмодзи: custom_emoji_id} в
     bot/assets/brand_icons/pack.json — она переживает сброс настроек БД;
  3. включает иконки в настройках бота (button_icons_enabled=1).

Повторный запуск безопасен: уже загруженные эмодзи пропускаются, добавляются
только недостающие. Токен бота не печатается.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, InputSticker

from bot.services import button_icons as bi

ASSETS = ROOT / "bot" / "assets" / "brand_icons"
MANIFEST = ASSETS / "manifest.json"


def load_secrets_env() -> None:
    """Подхватывает secrets.env в os.environ, не перетирая уже заданные переменные."""
    path = ROOT / "secrets.env"
    if not path.exists():
        return
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def _config_value(name: str, default=""):
    try:
        import config  # type: ignore
        return getattr(config, name, default)
    except Exception:  # noqa: BLE001
        return default


def _token() -> str:
    token = os.environ.get("BOT_TOKEN") or _config_value("BOT_TOKEN", "")
    token = str(token or "").strip()
    if not token or "ВАШ_ТОКЕН" in token:
        raise SystemExit(
            "BOT_TOKEN не настроен: задайте его в config.py или secrets.env на сервере бота."
        )
    return token


def _owner_id(cli_value: int | None) -> int:
    if cli_value:
        return int(cli_value)
    env_owner = os.environ.get("BRAND_ICONS_OWNER_ID") or os.environ.get("OWNER_ID")
    if env_owner and str(env_owner).isdigit():
        return int(env_owner)
    admins = _config_value("ADMIN_IDS", []) or []
    for value in admins:
        if str(value).isdigit() and int(value) > 0:
            return int(value)
    raise SystemExit(
        "Не найден владелец набора: укажите --owner-id <Telegram user_id> "
        "или добавьте ADMIN_IDS в config.py."
    )


def _load_icons() -> tuple[dict, list[dict]]:
    if not MANIFEST.exists():
        raise SystemExit(f"Нет manifest.json: {MANIFEST}")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    icons = manifest.get("icons") or []
    if not icons:
        raise SystemExit("manifest.json не содержит иконок")
    seen = set()
    for icon in icons:
        path = ASSETS / icon["file"]
        if not path.exists():
            raise SystemExit(f"Нет файла иконки: {path} (соберите: python scripts/build_brand_icons.py)")
        key = bi.split_leading_emoji(icon.get("emoji") or "")[0]
        if not key:
            raise SystemExit(f"Некорректный эмодзи у иконки {icon.get('name')}: {icon.get('emoji')!r}")
        if key in seen:
            raise SystemExit(f"Эмодзи повторяется в manifest.json: {icon['emoji']!r}")
        seen.add(key)
    return manifest, icons


def _input_sticker(icon: dict) -> InputSticker:
    emoji = icon["emoji"]
    fields = getattr(InputSticker, "model_fields", {})
    emoji_kwargs = {"emoji_list": [emoji]} if "emoji_list" in fields else {"emoji": emoji}
    return InputSticker(
        sticker=FSInputFile(ASSETS / icon["file"]),
        format="static",
        **emoji_kwargs,
    )


def _key(emoji: str) -> str:
    return bi.split_leading_emoji(emoji or "")[0]


def _pack_name(short_name: str, username: str, override: str | None) -> str:
    if override:
        name = override.strip()
    else:
        name = f"{short_name}_by_{username}"
    if not bi.parse_pack_name(name):
        raise SystemExit(
            "Некорректное имя набора: нужно 1–64 символа A-Z a-z 0-9 _, начинается с буквы; "
            "имя, созданное ботом, должно оканчиваться на _by_<username_бота>."
        )
    return name


async def publish(args) -> int:
    manifest, icons = _load_icons()
    token = _token()
    owner_id = _owner_id(args.owner_id)
    title = str(manifest.get("title") or "ECLIPSE Signature")
    short_name = str(manifest.get("short_name") or "eclipse_exclusive")

    if args.dry_run:
        print(f"Готово к публикации: {len(icons)} иконок, «{title}»")
        print(f"Владелец: {owner_id} (нужен Telegram Premium)")
        print("Файлы иконок на месте; сеть и БД не изменялись (--dry-run).")
        return 0

    bot = Bot(token=token)
    try:
        me = await bot.get_me()
        usernames = [str(u).lower() for u in (getattr(me, "active_usernames", None) or []) if u]
        extra_username = any(u != (me.username or "").lower() for u in usernames)
        pack = _pack_name(short_name, me.username or "", args.name)

        existing = None
        try:
            existing = await bot.get_sticker_set(pack)
        except TelegramBadRequest as exc:
            # Для несуществующего набора Telegram может ответить и STICKER_SET_NOT_FOUND,
            # и STICKERSET_INVALID (так он отвечает для custom_emoji-наборов).
            text = str(exc).lower()
            if (
                "sticker_set_not_found" not in text
                and "stickerset_invalid" not in text
                and "not found" not in text
            ):
                raise

        if existing is not None:
            if getattr(existing, "sticker_type", None) != "custom_emoji":
                raise SystemExit(f"Имя {pack} уже занято обычным набором стикеров — выберите другое.")
            have = {_key(getattr(st, "emoji", "")) for st in existing.stickers if getattr(st, "custom_emoji_id", None)}
            missing = [i for i in icons if _key(i["emoji"]) not in have]
            print(f"Набор уже существует: @{pack} ({len(existing.stickers)} иконок, не хватает {len(missing)}).")
            for index, icon in enumerate(missing, 1):
                await bot.add_sticker_to_set(user_id=owner_id, name=pack, sticker=_input_sticker(icon))
                print(f"  + {index}/{len(missing)}: {icon['name']}")
        else:
            first, rest = icons[0], icons[1:]
            await bot.create_new_sticker_set(
                user_id=owner_id,
                name=pack,
                title=title[:64],
                stickers=[_input_sticker(first)],
                sticker_type="custom_emoji",
                needs_repainting=False,
                sticker_format="static",
            )
            print(f"Создан набор «{title}»: @{pack}")
            for index, icon in enumerate(rest, 1):
                await bot.add_sticker_to_set(user_id=owner_id, name=pack, sticker=_input_sticker(icon))
                print(f"  + {index}/{len(rest)}: {icon['name']}")

        final = await bot.get_sticker_set(pack)
        mapping = bi.build_map(final.stickers)
        expected = {_key(i["emoji"]) for i in icons}
        missing_after = sorted(expected - set(mapping))
        if missing_after:
            raise SystemExit("В наборе не хватает иконок после загрузки: " + " ".join(missing_after))

        stamp = datetime.now(UTC).replace(microsecond=0).isoformat()
        bundle_path = bi.save_bundled_pack(pack, title, mapping, published_at=stamp)
        print(f"Карта иконок сохранена: {bundle_path} ({len(mapping)} шт.)")

        # Настройки бота — тем же путём, что и админка.
        from database.requests import set_setting
        set_setting(bi.KEY_OWNER_ID, str(owner_id))
        set_setting(bi.KEY_EXTRA_USERNAME, "1" if extra_username else "0")
        set_setting(bi.KEY_PACK, pack)
        set_setting(bi.KEY_MAP, json.dumps(mapping, ensure_ascii=False))
        set_setting(bi.KEY_ENABLED, "1")
        if extra_username:
            print("Иконки включены в настройках бота (у бота есть дополнительный юзернейм — кастомные иконки доступны).")
        else:
            print("Иконки включены в настройках бота. Если у владельца нет Telegram Premium, "
                  "кнопки автоматически используют обычные фирменные эмодзи.")
        print(f"Набор в Telegram: https://t.me/addemoji/{pack}")
        print("Проверка в боте: админка → Вид главной → «👁 Проверить».")
        return 0
    except TelegramBadRequest as exc:
        text = str(exc)
        hint = ""
        if any(word in text.lower() for word in ("premium", "custom_emoji", "sticker_type", "user_id")):
            hint = ("\nПодсказка: владелец набора (--owner-id) должен быть пользователем Telegram "
                    "с Premium и хотя бы раз открыть этого бота; user_id должен совпадать с владельцем бота.")
        print(f"Telegram отклонил публикацию: {text}{hint}", file=sys.stderr)
        return 2
    finally:
        await bot.session.close()


def parse_args():
    parser = argparse.ArgumentParser(description="Публикация фирменных иконок ECLIPSE Signature в Telegram")
    parser.add_argument("--owner-id", type=int, help="Telegram user_id владельца набора (по умолчанию первый ADMIN_IDS)")
    parser.add_argument("--name", help="Имя набора (по умолчанию eclipse_exclusive_by_<username_бота>)")
    parser.add_argument("--dry-run", action="store_true", help="Проверить файлы и настройки без обращения к Telegram и БД")
    return parser.parse_args()


def main() -> None:
    load_secrets_env()
    args = parse_args()
    raise SystemExit(asyncio.run(publish(args)))


if __name__ == "__main__":
    main()
