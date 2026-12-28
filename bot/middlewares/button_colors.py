"""Фирменные подписи, иконки и цвета кнопок исходящих сообщений.

Слои независимы, чтобы иконки не зависели от платной «нового вида меню»:

1. **иконки** (`button_icons`) — работают всегда, когда включены в админке;
2. **бренд-подписи и цвета** (`client_cabinet`) — только в «новом виде меню»
   (требуется лицензия `client_cabinet`). Внутри этого слоя иконки уже
   применяются вместе с цветами.

Если Telegram отклонил клавиатуру (у владельца бота нет Premium, набор
недоступен), запрос повторяется обычными кнопками, а иконки и цвета по
отдельности уходят на паузу, чтобы не повторять отказы каждым сообщением.
"""
import logging
import re
import time
from typing import Any

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup

logger = logging.getLogger(__name__)

FAILS_TO_PAUSE = 3
PAUSE_SECONDS = 900

_state = {
    "color_fails": 0,
    "colors_paused_until": 0.0,
    "icon_fails": 0,
    "icons_paused_until": 0.0,
}


def _colors_paused() -> bool:
    return time.monotonic() < _state["colors_paused_until"]


def _icons_paused() -> bool:
    return time.monotonic() < _state["icons_paused_until"]


def _note_color_failure() -> None:
    _state["color_fails"] += 1
    if _state["color_fails"] >= FAILS_TO_PAUSE:
        _state["colors_paused_until"] = time.monotonic() + PAUSE_SECONDS
        _state["color_fails"] = 0
        logger.warning(
            "Цветные кнопки отклонены Telegram %s раза подряд — цвета отключены на %s мин.",
            FAILS_TO_PAUSE, PAUSE_SECONDS // 60,
        )


def _note_icon_failure() -> None:
    _state["icon_fails"] += 1
    if _state["icon_fails"] >= FAILS_TO_PAUSE:
        _state["icons_paused_until"] = time.monotonic() + PAUSE_SECONDS
        _state["icon_fails"] = 0
        logger.warning(
            "Иконки на кнопках отклонены Telegram %s раза подряд — иконки отключены на %s мин. "
            "Проверьте набор и Premium у владельца бота.",
            FAILS_TO_PAUSE, PAUSE_SECONDS // 60,
        )


def reset_state() -> None:
    """Сброс пауз и счётчиков — для тестов и админской диагностики."""
    for key in _state:
        _state[key] = 0 if "fails" in key else 0.0


class ButtonColorsMiddleware(BaseRequestMiddleware):
    async def __call__(self, make_request, bot, method) -> Any:
        original = getattr(method, "reply_markup", None)
        if not isinstance(original, InlineKeyboardMarkup):
            return await make_request(bot, method)

        try:
            from bot.services import brand_buttons, button_icons, client_cabinet, menu_style
        except Exception as e:  # noqa: BLE001
            logger.debug("button styling imports skipped: %s", e)
            return await make_request(bot, method)

        cabinet = False
        branded = original
        styled = original
        icons_applied = False
        try:
            cabinet = client_cabinet.enabled()
            if cabinet:
                branded = brand_buttons.normalize_markup(original)
                styled = branded
                if not _colors_paused():
                    colored = menu_style.colorize(branded)
                    if colored is not branded:
                        styled = colored
                        icons_applied = True
            # Иконки отдельным слоем: и без лицензии, и когда цвета на паузе.
            # Сначала даём кнопке фирменный эмодзи по смыслу (у многих подписей
            # его нет вовсе), затем заменяем его иконкой из набора.
            if not icons_applied and button_icons.active() and not _icons_paused():
                prepared = brand_buttons.normalize_markup(styled)
                if prepared is not styled:
                    styled = prepared
                # Кастомные иконки заменяют эмодзи, только когда Telegram их покажет.
                # Иначе оставляем фирменные эмодзи (⚡🔑🛒…) — кнопки не остаются пустыми.
                if button_icons.custom_icons_visible():
                    candidate = button_icons.style_markup(styled, button_icons.icon_map())
                    if candidate is not styled:
                        styled = candidate
                        icons_applied = True
        except Exception as e:  # noqa: BLE001
            logger.debug("button styling skipped: %s", e)
            branded, styled, icons_applied = original, original, False

        if styled is original:
            return await make_request(bot, method)

        styled_method = method.model_copy(update={"reply_markup": styled})
        try:
            result = await make_request(bot, styled_method)
        except TelegramBadRequest as e:
            # Ошибки не про кнопки (нельзя править, нет текста, not modified) не лечим повтором
            if not re.search(r"button|markup|style", str(e), re.I):
                raise
            logger.warning("Кнопки с оформлением отклонены Telegram (%s) — отправляю обычные", e)
            if icons_applied:
                _note_icon_failure()
            if cabinet:
                _note_color_failure()
            if branded is not original:
                try:
                    return await make_request(bot, method.model_copy(update={"reply_markup": branded}))
                except TelegramBadRequest:
                    pass
            return await make_request(bot, method)

        if icons_applied:
            _state["icon_fails"] = 0
        if cabinet:
            _state["color_fails"] = 0
        return result
