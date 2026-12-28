"""Иконки на кнопках (фирменный золотой контур ECLIPSE Signature).

Telegram умеет показывать перед текстом кнопки иконку из набора пользовательских эмодзи
(поле icon_custom_emoji_id). Здесь админ выбирает набор, а бот сам подменяет обычный эмодзи
в начале подписи кнопки на иконку из этого набора с тем же значением.

Настройки (settings):
  button_icons_enabled — "1" включено, по умолчанию выключено;
  button_icon_pack     — короткое имя набора (t.me/addemoji/<имя>);
  button_icon_map      — JSON {эмодзи: id иконки}, собирается при выборе набора.

Подмена делается в одном месте — bot/middlewares/button_icons.py, на любых кнопках бота.
Эмодзи-статусы (🟢 🔴 ⚪ ✅ ❌ и т.п.) не трогаются: по ним админ видит, включено ли что-то.
"""
import json
import logging
import os
import re
from pathlib import Path
from typing import Dict, Optional, Tuple

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

logger = logging.getLogger(__name__)

KEY_ENABLED = "button_icons_enabled"
KEY_PACK = "button_icon_pack"
KEY_MAP = "button_icon_map"
# Telegram показывает icon_custom_emoji_id на кнопках только боту, купившему
# дополнительный юзернейм на Fragment, или если у владельца бота есть Telegram Premium.
# Bot API не умеет спросить это напрямую — статус владельца запоминаем из его update.
KEY_PREMIUM = "button_icons_owner_premium"
KEY_EXTRA_USERNAME = "button_icons_extra_username"
KEY_OWNER_ID = "button_icons_owner_id"

_VS16 = "️"
_ZWJ = "‍"
_KEYCAP = "⃣"
# Эмодзи-статусы: остаются обычными (после удаления U+FE0F)
STATUS_EMOJI = frozenset("🟢🔴⚪🟡🔵🟠🟣⚫✅❌⛔⚠🚧🔘🔕🔔")


# Канонические эмодзи фирменного набора: по ним считается покрытие меню.
# Держим в синхроне с bot/assets/brand_icons/manifest.json и brand_buttons.ICONS
# (это проверяет tests/test_brand_icons.py).
MENU_EMOJI = (
    "⬅ 🏠 🔑 ⚡ 🛒 💳 💰 🎁 👤 👥 🎧 📖 🤖 ⚙ 📱 📲 🌐 📰 📡 📣 🏷 🤝 🎰 🎨 "
    "🪪 🆔 🖥 🌍 🛰 🔗 🛡 📊 📈 ✉ 📞 📋 ✏ 📂 🔍 🛠 ℹ 👁 ⭐ ⏱ 📅 ⏳ 👑 🧾 📜 💾 📥 "
    "📎 💬 🎫 🚀 ❓ ✖ 🗑 🔒 🔓 🧩 🔄 🚪 ➕ ➖ ➡ ✨"
).split()

# Семантические замены: наборы редко содержат все эмодзи бота (например, «🈴»
# есть не везде, а «🏠» почти всегда). Если точного эмодзи в наборе нет —
# берём ближайший по смыслу, чтобы кнопка не выпадала из общего стиля.
ALIASES = {
    "🈴": ("🏠",),
    "↩": ("⬅",),
    "⌛": ("⏳",),
    "🔐": ("🔑", "🔒"),
    "🆔": ("🪪",),
    "📦": ("📥", "📂"),
    "📝": ("✏",),
    "🧹": ("🗑",),
    "🚫": ("✖",),
    "📡": ("📣", "🌐"),
    "📢": ("📣", "📡"),
    "📁": ("📂",),
    "🖼": ("🎨",),
    "📄": ("📜", "🧾"),
    "🛰": ("🌐",),
    "🧩": ("🛠",),
    "🗺": ("🌍",),
    "🩺": ("📊",),
    "🧪": ("🔍",),
    "🎨": ("✨",),
    "📖": ("📋", "✨"),
    "📰": ("📣", "✨"),
    "📲": ("📱",),
    "📞": ("📱", "✨"),
    "✉": ("💬",),
    "🎰": ("🎁", "✨"),
    "🤝": ("👥",),
    "🔗": ("🌐",),
    "🛡": ("🔑", "✨"),
    "🔒": ("🔑",),
    "🔓": ("🔑",),
    "📈": ("📊",),
    "🗣": ("🌐",),
    "📋": ("🧾", "📜", "✨"),
    "🪙": ("💳",),
    "💎": ("💳",),
    "🏦": ("💳",),
    "💸": ("💳",),
    "🌊": ("💳",),
}


def resolve_icon(emoji: str, mapping: Dict[str, str]) -> Optional[str]:
    """Иконка для эмодзи: точное совпадение, затем алиас, затем None."""
    key = (emoji or "").replace(_VS16, "")
    if key in mapping:
        return mapping[key]
    for alias in ALIASES.get(key, ()):  # type: ignore[arg-type]
        if alias in mapping:
            return mapping[alias]
    return None


def coverage(mapping: Dict[str, str]) -> Tuple[int, list]:
    """(сколько эмодзи меню покрыто — с учётом алиасов, чего не хватает)"""
    missing = [e for e in MENU_EMOJI if resolve_icon(e, mapping) is None]
    return len(MENU_EMOJI) - len(missing), missing


def _is_emoji_start(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x1F000 <= cp <= 0x1FAFF or 0x2190 <= cp <= 0x21FF or 0x2300 <= cp <= 0x23FF
        or 0x2460 <= cp <= 0x27BF or 0x2900 <= cp <= 0x297F or 0x2B00 <= cp <= 0x2BFF
        or cp in (0xA9, 0xAE, 0x203C, 0x2049, 0x2122, 0x2139, 0x3030, 0x303D, 0x3297, 0x3299)
    )


def split_leading_emoji(text: str) -> Tuple[str, str]:
    """('эмодзи', 'остаток подписи без пробела') либо ('', text), если текст не начинается с эмодзи.
    Ключ эмодзи без U+FE0F, чтобы «⬅️» и «⬅» совпадали."""
    if not text or not _is_emoji_start(text[0]):
        return "", text
    i = 1
    while i < len(text):
        ch = text[i]
        if ch in (_VS16, _KEYCAP) or 0x1F3FB <= ord(ch) <= 0x1F3FF or 0xE0020 <= ord(ch) <= 0xE007F:
            i += 1
        elif ch == _ZWJ and i + 1 < len(text) and _is_emoji_start(text[i + 1]):
            i += 2
        elif 0x1F1E6 <= ord(text[i - 1]) <= 0x1F1E6 + 25 and 0x1F1E6 <= ord(ch) <= 0x1F1E6 + 25 and i == 1:
            i += 1  # флаг: две региональные буквы
        else:
            break
    key = text[:i].replace(_VS16, "")
    return key, text[i:].lstrip()


# ── настройки ────────────────────────────────────────────────────────────────

def _get(key: str, default: str = "") -> str:
    from database.requests import get_setting
    value = get_setting(key, default)
    return default if value is None else str(value)


def is_enabled() -> bool:
    return _get(KEY_ENABLED, "0") == "1"


def set_enabled(value: bool) -> None:
    from database.requests import set_setting
    set_setting(KEY_ENABLED, "1" if value else "0")


def pack_name() -> str:
    return _get(KEY_PACK, "").strip()


_map_cache: Dict[str, object] = {"raw": None, "map": {}}


def icon_map() -> Dict[str, str]:
    raw = _get(KEY_MAP, "")
    if raw != _map_cache["raw"]:
        try:
            data = json.loads(raw) if raw else {}
            parsed = {str(k).replace("\ufe0f", ""): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except (ValueError, TypeError):
            parsed = {}
        _map_cache["raw"], _map_cache["map"] = raw, parsed
    return _map_cache["map"]  # type: ignore[return-value]


def active() -> bool:
    return is_enabled() and bool(icon_map())


def owner_id() -> Optional[int]:
    """user_id владельца набора/бота: из настроек, окружения или первого ADMIN_IDS."""
    raw = _get(KEY_OWNER_ID, "").strip()
    if raw.isdigit():
        return int(raw)
    for name in ("BRAND_ICONS_OWNER_ID", "OWNER_ID"):
        value = (os.environ.get(name) or "").strip()
        if value.isdigit():
            return int(value)
    try:
        from config import ADMIN_IDS
        for value in ADMIN_IDS or []:
            if str(value).isdigit() and int(value) > 0:
                return int(value)
    except Exception:  # noqa: BLE001
        pass
    return None


def note_premium(user_id: int, is_premium: bool) -> Optional[bool]:
    """Запоминает Telegram Premium владельца (из update.from_user.is_premium)."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    if owner_id() != uid:
        return None
    value = "1" if is_premium else "0"
    if _get(KEY_PREMIUM, "") != value:
        from database.requests import set_setting
        set_setting(KEY_PREMIUM, value)
    return bool(is_premium)


def custom_icons_visible() -> bool:
    """Доступны ли кастомные иконки в кнопках у этого бота.

    True, если у владельца бота записан Telegram Premium или у бота есть
    дополнительный (купленный на Fragment) юзернейм. Пока статус неизвестен,
    безопаснее показать обычные эмодзи, чем кнопки вовсе без значков.
    """
    return _get(KEY_EXTRA_USERNAME, "0") == "1" or _get(KEY_PREMIUM, "0") == "1"


# ── фирменный набор ECLIPSE Signature ───────────────────────────────────────

BUNDLE_DIR = Path(__file__).resolve().parents[1] / "assets" / "brand_icons"
BUNDLE_PACK = BUNDLE_DIR / "pack.json"
BUNDLE_MANIFEST = BUNDLE_DIR / "manifest.json"


def bundled_pack_info() -> Optional[Dict[str, object]]:
    """Опубликованный фирменный набор из bot/assets/brand_icons/pack.json.

    Файл создаёт scripts/publish_brand_icons.py после загрузки иконок в Telegram:
    в нём лежат имя набора и {эмодзи: custom_emoji_id}. Без файла набор ещё не
    загружен (или запуск был на другой установке).
    """
    try:
        if not BUNDLE_PACK.exists():
            return None
        data = json.loads(BUNDLE_PACK.read_text(encoding="utf-8"))
        mapping = data.get("emoji_map") or data.get("map") or {}
        if not isinstance(mapping, dict):
            return None
        normalized = {
            str(k).replace(_VS16, ""): str(v)
            for k, v in mapping.items()
            if str(k).strip() and str(v).strip()
        }
        name = str(data.get("name") or "").strip()
        if not name or not normalized:
            return None
        return {
            "name": name,
            "title": str(data.get("title") or "ECLIPSE Signature"),
            "map": normalized,
        }
    except (OSError, ValueError, TypeError):
        return None


def bundled_ready() -> bool:
    return bundled_pack_info() is not None


def apply_bundled_pack() -> Optional[Dict[str, object]]:
    """Сохраняет фирменный набор в настройках и включает иконки.

    Возвращает информацию о наборе либо None, если он ещё не опубликован.
    """
    info = bundled_pack_info()
    if not info:
        return None
    from database.requests import set_setting
    set_setting(KEY_PACK, str(info["name"]))
    set_setting(KEY_MAP, json.dumps(info["map"], ensure_ascii=False))
    set_setting(KEY_ENABLED, "1")
    return info


def bundled_active() -> bool:
    """Фирменный набор ECLIPSE сейчас выбран и иконки включены."""
    info = bundled_pack_info()
    return bool(info and is_enabled() and pack_name() == str(info["name"]))


def toggle_bundled_pack(premium: Optional[bool] = None) -> Optional[bool]:
    """Включает/выключает фирменный набор ECLIPSE.

    True — набор включён, False — выключен, None — набор ещё не опубликован
    в Telegram (pack.json отсутствует). Выключение не стирает выбранный набор:
    повторное включение применит его снова.
    """
    info = bundled_pack_info()
    if not info:
        return None
    if is_enabled() and pack_name() == str(info["name"]):
        set_enabled(False)
        return False
    apply_bundled_pack()
    if premium is not None:
        from database.requests import set_setting
        set_setting(KEY_PREMIUM, "1" if premium else "0")
    return True


def save_bundled_pack(name: str, title: str, mapping: Dict[str, str], published_at: str = "") -> Path:
    """Запоминает опубликованный набор рядом с иконками (переживает сброс настроек БД)."""
    BUNDLE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "name": name,
        "title": title,
        "emoji_map": {str(k).replace(_VS16, ""): str(v) for k, v in mapping.items()},
    }
    if published_at:
        payload["published_at"] = published_at
    BUNDLE_PACK.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return BUNDLE_PACK


# ── набор иконок ─────────────────────────────────────────────────────────────

_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")


def parse_pack_name(text: str) -> Optional[str]:
    """Имя набора из ссылки (t.me/addemoji/имя, tg://addemoji?set=имя) или просто имени."""
    value = (text or "").strip()
    m = re.search(r"(?:addemoji/|[?&]set=)([A-Za-z0-9_]+)", value)
    if m:
        value = m.group(1)
    return value if _NAME_RE.match(value) else None


def build_map(stickers) -> Dict[str, str]:
    """{эмодзи: custom_emoji_id} по стикерам набора; при повторе берётся первая иконка."""
    out: Dict[str, str] = {}
    for st in stickers:
        cid = getattr(st, "custom_emoji_id", None)
        key, _ = split_leading_emoji(getattr(st, "emoji", "") or "")
        if cid and key and key not in STATUS_EMOJI and key not in out:
            out[key] = str(cid)
    return out


async def load_pack(bot, name: str) -> Dict[str, str]:
    """Загружает набор у Telegram и сохраняет его в настройки. Бросает ValueError, если это не
    набор пользовательских эмодзи или в нём нет подходящих иконок."""
    from database.requests import set_setting
    sticker_set = await bot.get_sticker_set(name)
    if getattr(sticker_set, "sticker_type", None) != "custom_emoji":
        raise ValueError("это набор обычных стикеров, нужен набор пользовательских эмодзи (t.me/addemoji/…)")
    mapping = build_map(sticker_set.stickers)
    if not mapping:
        raise ValueError("в наборе нет иконок с понятным эмодзи")
    set_setting(KEY_PACK, name)
    set_setting(KEY_MAP, json.dumps(mapping, ensure_ascii=False))
    return mapping


# ── подмена на кнопках ───────────────────────────────────────────────────────

def style_button(btn: InlineKeyboardButton, mapping: Dict[str, str]) -> InlineKeyboardButton:
    if btn.web_app is not None or getattr(btn, "icon_custom_emoji_id", None):
        return btn
    key, rest = split_leading_emoji(btn.text or "")
    if not key or not rest or key in STATUS_EMOJI:
        return btn
    icon = resolve_icon(key, mapping)
    if not icon:
        return btn
    return btn.model_copy(update={"text": rest, "icon_custom_emoji_id": icon})


def style_markup(markup: InlineKeyboardMarkup, mapping: Dict[str, str]) -> InlineKeyboardMarkup:
    """Новая клавиатура с иконками; если менять нечего — возвращает тот же объект."""
    changed = False
    rows = []
    for row in markup.inline_keyboard:
        new_row = []
        for b in row:
            nb = style_button(b, mapping)
            changed = changed or nb is not b
            new_row.append(nb)
        rows.append(new_row)
    return InlineKeyboardMarkup(inline_keyboard=rows) if changed else markup
