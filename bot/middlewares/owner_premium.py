"""Обновляет статус Telegram Premium владельца бота по его входящим update.

Telegram показывает custom emoji на кнопках (icon_custom_emoji_id), только если
у владельца бота есть Telegram Premium или у бота куплен дополнительный юзернейм
на Fragment. Bot API не отдаёт Premium владельца отдельным методом, но в каждом
update есть from_user.is_premium. Когда владелец сам нажимает кнопку или пишет
боту, статус обновляется: без Premium кнопки получают обычные фирменные эмодзи
(⚡🔑🛒…), с Premium — снова кастомные иконки набора.
"""
import logging
from typing import Any

from aiogram import BaseMiddleware

logger = logging.getLogger(__name__)


class OwnerPremiumMiddleware(BaseMiddleware):
    async def __call__(self, handler, event: Any, data: dict) -> Any:
        try:
            user = data.get("event_from_user")
            if user is not None:
                from bot.services import button_icons as bi
                bi.note_premium(user.id, bool(getattr(user, "is_premium", False)))
        except Exception as e:  # noqa: BLE001
            logger.debug("owner premium note skipped: %s", e)
        return await handler(event, data)
