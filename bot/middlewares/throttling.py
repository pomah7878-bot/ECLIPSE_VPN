"""Per-user anti-flood middleware for Telegram updates.

The bot is single-process today, so a small in-memory sliding window is enough
to stop command/callback flooding. For horizontal scaling replace this with a
Redis-backed limiter.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

logger = logging.getLogger(__name__)


class ThrottlingMiddleware(BaseMiddleware):
    """Limits messages/callbacks per Telegram user per minute.

    Admins get a higher limit so bulk admin work is not blocked. Bots and
    service events without ``from_user`` are ignored.
    """

    def __init__(self, default_limit: int = 30, admin_limit: int = 120, window_seconds: float = 60.0):
        super().__init__()
        self.default_limit = max(1, int(default_limit))
        self.admin_limit = max(self.default_limit, int(admin_limit))
        self.window_seconds = float(window_seconds)
        self._buckets: Dict[tuple[int, str], deque[float]] = {}
        self._last_notice: Dict[tuple[int, str], float] = {}

    def _limit_for(self, user_id: int) -> int:
        try:
            from bot.utils.admin import is_admin
            if is_admin(int(user_id)):
                return self.admin_limit
        except Exception:
            pass
        return self.default_limit

    def _prune(self, now: float) -> None:
        if len(self._buckets) <= 10000:
            return
        stale = [
            key for key, bucket in self._buckets.items()
            if not bucket or now - bucket[-1] > self.window_seconds
        ]
        for key in stale:
            self._buckets.pop(key, None)
            self._last_notice.pop(key, None)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user") or getattr(event, "from_user", None)
        if user is None or getattr(user, "is_bot", False):
            return await handler(event, data)

        user_id = int(user.id)
        key = (user_id, event.__class__.__name__)
        now = time.monotonic()
        self._prune(now)

        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = deque()
            self._buckets[key] = bucket
        while bucket and now - bucket[0] > self.window_seconds:
            bucket.popleft()

        if len(bucket) >= self._limit_for(user_id):
            # Не спамим предупреждением на каждое лишнее событие.
            if now - self._last_notice.get(key, 0.0) > 10.0:
                self._last_notice[key] = now
                try:
                    if isinstance(event, CallbackQuery):
                        await event.answer("⏳ Слишком много запросов. Подождите немного.", show_alert=False)
                    elif isinstance(event, Message):
                        await event.answer("⏳ Слишком много запросов. Подождите немного.")
                except Exception:
                    pass
            return None

        bucket.append(now)

        # Мониторинг медленных хендлеров (> 3 сек)
        handler_name = getattr(handler, '__name__', None) or type(handler).__name__
        started = time.monotonic()
        try:
            result = await handler(event, data)
            elapsed = time.monotonic() - started
            if elapsed > 5.0:
                logger.warning(
                    "🐌 МЕДЛЕННЫЙ ХЕНДЛЕР: %s — %.1f сек (user=%s, event=%s)",
                    handler_name, elapsed, user_id, type(event).__name__,
                )
            elif elapsed > 3.0:
                logger.info(
                    "⏱️ Заметный хендлер: %s — %.1f сек (user=%s, event=%s)",
                    handler_name, elapsed, user_id, type(event).__name__,
                )
            return result
        except Exception:
            elapsed = time.monotonic() - started
            if elapsed > 3.0:
                logger.warning(
                    "🐌 МЕДЛЕННЫЙ ХЕНДЛЕР С ОШИБКОЙ: %s — %.1f сек (user=%s, event=%s)",
                    handler_name, elapsed, user_id, type(event).__name__,
                )
            raise


__all__ = ["ThrottlingMiddleware"]
