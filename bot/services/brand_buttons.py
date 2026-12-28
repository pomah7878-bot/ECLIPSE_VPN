"""ECLIPSE brand buttons for the Telegram bot.

Telegram does not allow custom button colours or fonts: an inline button only supports the
default, primary (blue), success (green) and danger (red) styles, and a button label is plain
text. The bot therefore uses one icon vocabulary across every menu, plus the same colour rules
as the app: primary for navigation/actions, success for payments and enabling, danger for
destructive actions.

The vocabulary replaces the random emoji that different keyboards used (📋, 🛒, 🤖, ❓, …) with
one set: 🔑 subscriptions, 🛒 tariff purchase, 💳 payments, ⚡ connection, 👤 profile, 👥 referrals,
🎧 support, 📖 guides, 🤖 AI, ⚙️ settings, 📱 devices, 📲 app, 📰 news, etc. Each symbol maps to a
gold ECLIPSE Signature icon in bot/assets/brand_icons. Status emojis (✅/❌/⚠️) and country flags
are kept, pagination and separators are never touched.
"""
from __future__ import annotations

import re
from typing import Optional

from bot.services.button_icons import split_leading_emoji

# One vocabulary for all bot menus.
ICONS = {
    "back": "⬅️",
    "home": "🏠",
    "close": "✖️",
    "keys": "🔑",
    "buy": "🛒",
    "pay": "💳",
    "balance": "💰",
    "renew": "🔄",
    "connect": "⚡",
    "trial": "🎁",
    "profile": "👤",
    "referral": "👥",
    "support": "🎧",
    "guide": "📖",
    "ai": "🤖",
    "settings": "⚙️",
    "devices": "📱",
    "promo": "🏷️",
    "servers": "🌍",
    "stats": "📊",
    "info": "ℹ️",
    "site": "🌐",
    "app": "📲",
    "news": "📰",
    "channel": "📡",
    "danger": "🗑️",
    "confirm": "✅",
    "cancel": "❌",
    # Admin menus use the same vocabulary but keep their specific symbols.
    "users": "👥",
    "broadcast": "📣",
    "license": "🪪",
    "panel": "🖥️",
    "backup": "💾",
    "logs": "📜",
    "language": "🌐",
    "history": "🧾",
    "download": "📥",
    "clock": "⏱",
    "star": "⭐",
    "attach": "📎",
    "chat": "💬",
    "more": "❓",
    "eye": "👁️",
    "rocket": "🚀",
    "ticket": "🎫",
    "edit": "✏️",
    "plus": "➕",
    "minus": "➖",
    "search": "🔍",
    "folder": "📂",
    "tools": "🛠️",
    "logout": "🚪",
    "generic": "✨",
    # Secondary sections and admin categories.
    "palette": "🎨",
    "mail": "✉️",
    "phone": "📞",
    "copy": "📋",
    "game": "🎰",
    "collab": "🤝",
    "link": "🔗",
    "network": "🛰️",
    "shield": "🛡️",
    "lock": "🔒",
    "unlock": "🔓",
    "id": "🆔",
    "modules": "🧩",
    "trend": "📈",
}

_STATUS_START = re.compile(r"^[✅❌⚠️🚫🔴🟢🟡⚪⚫✔✖]")
_ONLY_EMOJI_OR_SYMBOL = re.compile(r"^[\W_]+$", re.UNICODE)


def _clean(text: str) -> str:
    """Remove the keyboard-specific leading emoji and collapse whitespace."""
    _, rest = split_leading_emoji(text or "")
    rest = re.sub(r"\s+", " ", rest or "").strip()
    return rest


def _has_flag(text: str) -> bool:
    return bool(re.match(r"^[\U0001F1E6-\U0001F1FF]{2}", text or ""))


def _is_pagination(text: str, cb: str) -> bool:
    t = text.strip()
    if not t:
        return True
    if re.fullmatch(r"[\d\s/.,:•]+", t):
        return True
    if t in {"◀", "▶", "◀️", "▶️", "‹", "›", "<", ">", "«", "»"}:
        return True
    if "page" in (cb or "").lower() and len(t) <= 4:
        return True
    return False


def _kind(text: str, cb: str) -> Optional[str]:
    """Semantic kind for a button, or None when the label must stay untouched."""
    raw = (text or "").strip()
    t = _clean(raw).lower()
    c = (cb or "").lower()
    both = f"{t} {c}"

    if not raw or _has_flag(raw) or _is_pagination(raw, c):
        return None
    # Status toggles: keep their ✅/❌/⚠️ so the current state remains obvious.
    if _STATUS_START.match(raw):
        return None
    # A separator / noop row must stay as is.
    if not re.search(r"[A-Za-zА-Яа-я0-9]", t) or c in {"noop", "none", "ignore"}:
        return None

    # 1. Navigation — the most common shared labels.
    if re.search(r"(^|[ _-])(back|back_to|prev|previous|назад)", c) or re.match(
        r"^(назад|back|◀|‹)", t
    ):
        return "back"
    if c in {"start", "main", "main_menu", "home", "cmd_start"} or re.match(
        r"^(на главную|главная|в главное меню|вид главной|home)", t
    ):
        return "home"
    if re.search(r"(^|[ _-])(cancel|close|отмена|закрыть)", both) and not re.search(
        r"(удал|delete|remove|block|ban|revoke|disable)", both
    ):
        return "close"

    # 2. Destructive actions before generic words.
    if re.search(
        r"(удал|удален|delete|remove|block|ban|revoke|deactivate|отключ|сброс|останов|"
        r"stop|danger|dangerous|очист|clear|снять ключ|(^|[_:])del([_:]|$))",
        both,
    ):
        return "danger"

    # 3. AI before support: the AI entry point often contains the word „поддержка“ too.
    if re.search(r"(^|[_ ])(ai|ai_support|assistant|нейро)([_ ]|$)|ии-|ai-", both):
        return "ai"

    # 4. Guides are books, support is a headset, chat is a speech bubble.
    if re.search(r"(инструкц|руководств|guide|manual|справк|faq|баз[ау] знаний)", both):
        return "guide"
    if re.search(r"(support|help|помощ|поддерж)", both):
        return "support"

    # 5. Phone before trial: „Бонус за номер телефона“ is about the phone.
    if re.search(r"(телефон|phone|zvonok|звонок|flash.?call|номер телефона|phone_bonus)", both):
        return "phone"

    # 6. Roulette and prizes.
    if re.search(r"(roulette|рулетк|adm_rl|призы|выигр|прокрутк)", both):
        return "game"

    if "trial" in c or re.search(r"(пробн|trial|тест-период|бонусн|bonus(?!.*phone)|подар)", t):
        return "trial"

    # 7. Referrals and partner promotions.
    if re.search(r"(совмест|collab|партн[её]р|партнер)", both):
        return "collab"
    if re.search(r"(referral|refer|реферал|приглас)", both):
        return "referral"

    # 8. News (newspaper), channel (tower), broadcast/marketing (megaphone).
    if "channel_posts" in c or re.search(r"(новост|news)", both):
        return "news"
    if re.search(r"(broadcast|рассылк|push(?!_token))", both):
        return "broadcast"
    if re.search(r"(channel|канал)", both):
        return "channel"
    if re.search(r"(marketing|маркетинг)", both):
        return "broadcast"

    # 9. Platforms/extensions/modules.
    if re.search(r"(platforms|платформ|extensions|расширен|модул|modules|плагин|plugins)", both):
        return "modules"

    # 10. Devices and apps (different phone outlines in the icon set).
    if re.search(r"(device|устройств)", both):
        return "devices"
    if re.search(
        r"(^|[^a-z])(app|application)([^a-z]|$)|приложени|клиент приложени|\b(?:happ|incy|karing)\b",
        both,
    ):
        return "app"

    if re.search(r"(promo|промокод|promocode|промо)", both):
        return "promo"

    # 11. Look and feel: palette before site, so „Оформление сайта“ is a palette.
    if re.search(
        r"(palette|оформлен|стил[ья]|theme|тема|логотип|logo|иконк|icons|набор иконок|дизайн|design)",
        both,
    ):
        return "palette"

    # 12. Servers, network/CDN, protection and protocols.
    if re.search(r"(servers|server|сервер|локаци)", both):
        return "servers"
    if re.search(r"(cdn|network|сеть|трафик|satellite)", both):
        return "network"
    if re.search(
        r"(shield|защит|безопасн|лимит ip|ipabuse|ip_abuse|amnezia|wireguard|reality|"
        r"vless|vmess|trojan|протокол|верификац|verification|лимитированн)",
        both,
    ):
        return "shield"

    # 13. Access and secrets: unlocked before locked.
    if re.search(r"(unlock|разреш|разблок|снять запрет|открыть доступ)", both):
        return "unlock"
    if re.search(
        r"(secret|пароль|password|api.?токен|api.?token|provider token|jwt|token|токен|"
        r"ip_perm|навсегда)",
        both,
    ):
        return "lock"

    if re.search(r"(e-?mail|почт|smtp|mail)(?![a-z])", both):
        return "mail"
    if re.search(r"(integrations?|интеграц|webhook|вебхук)", both):
        return "link"
    if re.search(r"(language|язык)", both):
        return "language"
    if re.search(r"(site|website|сайт|лендинг|landing)", both):
        return "site"

    if re.search(r"(analytics|аналитик|insights|trend)", both):
        return "trend"
    if re.search(r"(stats|statistic|статистик)", both):
        return "stats"

    if re.search(r"(settings|setting|настройк|настро|конфиг|menu_width)", both):
        return "settings"

    # 14. Profile before generic ID so „Мой ID“ stays a profile.
    if re.search(
        r"(profile|account|profile_id|show_id|my_id|профил|аккаунт|кабинет|личный|мой id)",
        both,
    ):
        return "profile"
    if re.search(r"(^|[\s_:])(id|айди|идентификатор)([\s_:]|$)", both):
        return "id"

    if re.search(r"(balance|баланс)", both):
        return "balance"

    if re.search(r"(renew|extend|продл|продлен|update|обнов|замен|replace)", both):
        return "renew"

    if re.search(r"(license|лиценз)", both):
        return "license"
    if re.search(
        r"(pay|payment|topup|top_up|prepayment|qr_payment|card|crypto|usdt|оплат|пополн|"
        r"платеж|платёж|сбп|wata|platega|cardlink|yookassa|юkassa|юкасса|stars|звезд)",
        both,
    ):
        return "pay"
    if re.search(r"(buy|purchase|tariff|тариф|купить|покупк|витрин|shop|магазин)", both):
        return "buy"
    if re.search(r"(connect|connection|подключ)", both):
        return "connect"
    if re.search(r"(config|конфиг|ключ|key|subscription|подписк)", both):
        return "keys"
    if re.search(r"(users|пользовател|участник)", both):
        return "users"
    if re.search(r"(panel|панел)", both):
        return "panel"
    if re.search(r"(backup|бэкап|резервн|восстанов|откат|rollback|restore|архив)", both):
        return "backup"
    if re.search(r"(logs|лог|журнал)", both):
        return "logs"
    if re.match(r"^(да|yes|подтверд|confirm|принять)", t):
        return "confirm"
    if re.match(r"^(нет|no)\b", t):
        return "cancel"

    # 15. Common submenu actions that otherwise keep their old random emoji.
    if re.search(r"(history|истори|заказ|orders|receipt|чек|квитанц)", both):
        return "history"
    if re.search(r"(download|скач|выгру|загруз|маршрут|файл)", both):
        return "download"
    if re.search(
        r"(period|срок|период|дней|день|время|таймер|clock|интервал|^\d+\s*(ч|час|дн|дня|дней|мес)$)",
        both,
    ):
        return "clock"
    if re.search(r"(review|отзыв|рейтинг|star|звезд)", both):
        return "star"
    if re.search(r"(attach|скриншот|screenshot|прикреп|фото)", both):
        return "attach"
    if re.search(r"(chat|чат|ответ|reply|написать|сообщени)", both):
        return "chat"
    if re.search(r"(more|ещё|еще|далее|next)", both):
        return "more"
    if re.search(r"(preview|превью|посмотреть|eye|показать|как видит|демо)", both):
        return "eye"
    if re.search(r"(launch|запуск|к запуску|rocket|импорт)", both):
        return "rocket"
    if re.search(r"(ticket|купон|билет)", both):
        return "ticket"
    if re.search(r"(copy|скопир|копир)", both):
        return "copy"
    if re.search(r"(edit|измен|редакт|текст|назван|переимен)", both):
        return "edit"
    if re.search(r"(add|добав|созда|new|сгенерир)", both):
        return "plus"
    if re.search(r"(minus|списать|убав|вычесть)", both):
        return "minus"
    if re.search(r"(search|поиск|найти|find)", both):
        return "search"
    if re.search(r"(folder|папк|групп|group)", both):
        return "folder"
    if re.search(r"(tools|инструмент|диагност|провер|тест|wrench|repair)", both):
        return "tools"
    if re.search(r"(выйти|выход|logout|отвязать)", both):
        return "logout"

    # Nothing matched: a neutral ECLIPSE spark keeps every actionable button in one style.
    return "generic"


def normalize_text(text: str, callback_data: Optional[str]) -> str:
    """One brand-prefixed label. Unknown/admin-specific labels are returned unchanged."""
    kind = _kind(text or "", callback_data or "")
    if kind is None:
        return text
    icon = ICONS.get(kind)
    if not icon:
        return text
    body = _clean(text or "")
    if not body:
        return text
    prefix = f"{icon} "
    # Already in the brand style: do not touch it.
    if (text or "").startswith(prefix):
        return text
    result = prefix + body
    # Telegram limits inline button labels to 64 characters.
    return result if len(result) <= 64 else text


def normalize_markup(markup):
    """Return the same markup with every eligible inline button label normalised."""
    try:
        from aiogram.types import InlineKeyboardMarkup
    except Exception:  # pragma: no cover - the bot always has aiogram
        return markup
    if not isinstance(markup, InlineKeyboardMarkup):
        return markup
    changed = False
    rows = []
    for row in markup.inline_keyboard:
        new_row = []
        for b in row:
            # Кнопку с уже выставленной иконкой не трогаем: иначе к эмодзи
            # добавится ещё и иконка, и в подписи останется лишний символ.
            if getattr(b, "icon_custom_emoji_id", None):
                new_row.append(b)
                continue
            text = normalize_text(b.text or "", b.callback_data)
            if text != (b.text or ""):
                b = b.model_copy(update={"text": text})
                changed = True
            new_row.append(b)
        rows.append(new_row)
    return InlineKeyboardMarkup(inline_keyboard=rows) if changed else markup
