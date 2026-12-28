"""Тесты фирменных иконок на кнопках и middleware оформления."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SUPPORT_API_TOKEN", "dummy")

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from bot.middlewares import button_colors as mw
from bot.services import button_icons as bi

MAP = {"⬅": "111", "🈴": "222", "🔑": "333"}


class SplitLeadingEmojiTest(unittest.TestCase):
    def test_back_button_with_vs16(self):
        self.assertEqual(bi.split_leading_emoji("⬅️ Назад"), ("⬅", "Назад"))

    def test_home_button(self):
        self.assertEqual(bi.split_leading_emoji("🈴 На главную"), ("🈴", "На главную"))

    def test_plain_text(self):
        self.assertEqual(bi.split_leading_emoji("Тарифы"), ("", "Тарифы"))


class StyleTest(unittest.TestCase):
    def test_mapped_button_gets_icon(self):
        btn = InlineKeyboardButton(text="⬅️ Назад", callback_data="back")
        styled = bi.style_button(btn, MAP)
        self.assertEqual(styled.text, "Назад")
        self.assertEqual(styled.icon_custom_emoji_id, "111")

    def test_web_app_button_untouched(self):
        btn = InlineKeyboardButton(text="⬅️ Открыть", web_app=WebAppInfo(url="https://example.com"))
        self.assertIs(bi.style_button(btn, MAP), btn)

    def test_status_emoji_untouched(self):
        btn = InlineKeyboardButton(text="🟢 Включено", callback_data="x")
        self.assertIs(bi.style_button(btn, MAP), btn)

    def test_already_iconed_untouched(self):
        btn = InlineKeyboardButton(text="Назад", callback_data="x", icon_custom_emoji_id="999")
        self.assertIs(bi.style_button(btn, MAP), btn)

    def test_unmapped_untouched(self):
        btn = InlineKeyboardButton(text="⚡ Подключиться", callback_data="x")
        self.assertIs(bi.style_button(btn, MAP), btn)

    def test_markup_same_object_when_nothing_changed(self):
        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="⚡ Подключиться", callback_data="x"),
        ]])
        self.assertIs(bi.style_markup(markup, MAP), markup)

    def test_build_map_skips_duplicates_and_status(self):
        class Sticker:
            def __init__(self, emoji, cid):
                self.emoji = emoji
                self.custom_emoji_id = cid

        stickers = [
            Sticker("⬅️", "1"),
            Sticker("⬅️", "2"),
            Sticker("🟢", "3"),
            Sticker("🔑", "4"),
        ]
        self.assertEqual(bi.build_map(stickers), {"⬅": "1", "🔑": "4"})


class AliasTest(unittest.TestCase):
    def test_home_uses_house_icon(self):
        """Набор без «🈴» должен отдавать иконку дома через алиас «🏠»."""
        btn = InlineKeyboardButton(text="🈴 На главную", callback_data="start")
        styled = bi.style_button(btn, {"🏠": "777"})
        self.assertEqual(styled.text, "На главную")
        self.assertEqual(styled.icon_custom_emoji_id, "777")

    def test_exact_match_wins_over_alias(self):
        self.assertEqual(bi.resolve_icon("🈴", {"🈴": "1", "🏠": "2"}), "1")

    def test_alias_chain_not_required(self):
        self.assertIsNone(bi.resolve_icon("➡", {"🏠": "1"}))

    def test_coverage_counts_aliases(self):
        have, missing = bi.coverage({"🏠": "1", "⬅": "2"})
        self.assertGreaterEqual(have, 2)
        self.assertNotIn("🈴", missing)
        self.assertNotIn("⬅", missing)
        # ➡ в наборе и в алиасах отсутствует — остаётся в списке нехватки
        self.assertIn("➡", missing)


class FakeMethod:
    def __init__(self, reply_markup):
        self.reply_markup = reply_markup

    def model_copy(self, update=None):
        return FakeMethod((update or {}).get("reply_markup", self.reply_markup))


class PlainLabelTest(unittest.TestCase):
    """Кнопки главного меню приходят без эмодзи — фирменный слой добавляет его по смыслу."""

    CASES = {
        "Мои ключи": "🔑",
        "Подключиться": "⚡",
        "Тарифы": "🛒",
        "Пополнить": "💳",
        "Пригласить": "👥",
        "AI-помощник": "🤖",
        "Инструкция": "📖",
        "Новости": "📰",
        "Сайт": "🌐",
        "Приложение": "📲",
        "Админ-панель": "🖥",
        "На главную": "🏠",
    }

    def test_brand_layer_adds_emoji(self):
        from bot.services import brand_buttons
        for label, emoji in self.CASES.items():
            got = brand_buttons.normalize_text(label, "")
            prefix = got.split(" ", 1)[0].replace("\ufe0f", "")
            self.assertEqual(prefix, emoji, label)
            self.assertTrue(got.endswith(f" {label}"), label)

    def test_plain_labels_get_icons(self):
        from bot.services import brand_buttons
        mapping = {emoji: str(1000 + i) for i, emoji in enumerate(sorted(set(self.CASES.values())))}
        rows = [[InlineKeyboardButton(text=label, callback_data="x")] for label in self.CASES]
        markup = InlineKeyboardMarkup(inline_keyboard=rows)
        styled = bi.style_markup(brand_buttons.normalize_markup(markup), mapping)
        for row, (label, emoji) in zip(styled.inline_keyboard, self.CASES.items()):
            button = row[0]
            self.assertEqual(button.text, label, f"подпись «{label}» должна остаться без эмодзи")
            self.assertEqual(button.icon_custom_emoji_id, mapping[emoji], label)

    def test_already_iconed_button_not_branded(self):
        from bot.services import brand_buttons
        button = InlineKeyboardButton(text="Мои ключи", callback_data="x", icon_custom_emoji_id="999")
        markup = InlineKeyboardMarkup(inline_keyboard=[[button]])
        self.assertIs(brand_buttons.normalize_markup(markup), markup)


class MiddlewareTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        mw.reset_state()

    async def _run(self, markup, make_request, cabinet=False, icons_active=True, icons_visible=True):
        method = FakeMethod(markup)
        with mock.patch.object(bi, "active", return_value=icons_active), \
                mock.patch.object(bi, "is_enabled", return_value=icons_active), \
                mock.patch.object(bi, "icon_map", return_value=MAP), \
                mock.patch.object(bi, "custom_icons_visible", return_value=icons_visible), \
                mock.patch("bot.services.client_cabinet.enabled", return_value=cabinet):
            return await mw.ButtonColorsMiddleware()(make_request, bot=None, method=method)

    async def test_icons_apply_without_license(self):
        seen = {}

        async def make_request(bot, method):
            seen["markup"] = method.reply_markup
            return "sent"

        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="⬅️ Назад", callback_data="back"),
        ]])
        result = await self._run(markup, make_request, cabinet=False)
        self.assertEqual(result, "sent")
        button = seen["markup"].inline_keyboard[0][0]
        self.assertEqual(button.icon_custom_emoji_id, "111")
        self.assertEqual(button.text, "Назад")

    async def test_plain_label_styled_without_license(self):
        """Реальный путь middleware: подпись без эмодзи получает иконку."""
        seen = {}

        async def make_request(bot, method):
            seen["markup"] = method.reply_markup
            return "sent"

        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Мои ключи", callback_data="keys"),
        ]])
        await self._run(markup, make_request, cabinet=False)
        button = seen["markup"].inline_keyboard[0][0]
        self.assertEqual(button.text, "Мои ключи")
        self.assertEqual(button.icon_custom_emoji_id, MAP["🔑"])

    async def test_no_style_when_icons_off(self):
        seen = {}

        async def make_request(bot, method):
            seen["markup"] = method.reply_markup
            return "sent"

        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="⬅️ Назад", callback_data="back"),
        ]])
        await self._run(markup, make_request, cabinet=False, icons_active=False)
        self.assertIsNone(seen["markup"].inline_keyboard[0][0].icon_custom_emoji_id)

    async def test_plain_fallback_after_rejection(self):
        calls = []

        async def make_request(bot, method):
            calls.append(method.reply_markup)
            if len(calls) == 1:
                raise TelegramBadRequest(method=method, message="Bad Request: BUTTON_TYPE_INVALID")
            return "sent-fallback"

        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="⬅️ Назад", callback_data="back"),
        ]])
        result = await self._run(markup, make_request, cabinet=False)
        self.assertEqual(result, "sent-fallback")
        self.assertEqual(len(calls), 2)
        self.assertIsNone(calls[1].inline_keyboard[0][0].icon_custom_emoji_id)

    async def test_without_premium_keeps_brand_emoji(self):
        """Без Telegram Premium кастомные иконки не показываются — остаётся обычный эмодзи."""
        seen = {}

        async def make_request(bot, method):
            seen["markup"] = method.reply_markup
            return "sent"

        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Мои ключи", callback_data="keys"),
            InlineKeyboardButton(text="Подключиться", callback_data="connect"),
        ]])
        await self._run(markup, make_request, cabinet=False, icons_visible=False)
        keys, connect = seen["markup"].inline_keyboard[0]
        self.assertEqual(keys.text, "🔑 Мои ключи")
        self.assertEqual(connect.text, "⚡ Подключиться")
        self.assertIsNone(keys.icon_custom_emoji_id)
        self.assertIsNone(connect.icon_custom_emoji_id)

    async def test_without_premium_colors_keep_emoji(self):
        """С цветными кнопками (новый вид) без Premium тоже остаются фирменные эмодзи."""
        seen = {}

        async def make_request(bot, method):
            seen["markup"] = method.reply_markup
            return "sent"

        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Пополнить", callback_data="topup"),
        ]])
        await self._run(markup, make_request, cabinet=True, icons_visible=False)
        button = seen["markup"].inline_keyboard[0][0]
        self.assertEqual(button.text, "💳 Пополнить")
        self.assertIsNone(button.icon_custom_emoji_id)
        self.assertEqual(button.style, "success")

    async def test_icons_pause_after_three_rejections(self):
        async def rejecting(bot, method):
            raise TelegramBadRequest(method=method, message="Bad Request: BUTTON_TYPE_INVALID")

        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="⬅️ Назад", callback_data="back"),
        ]])
        for _ in range(3):
            try:
                await self._run(markup, rejecting, cabinet=False)
            except TelegramBadRequest:
                pass
        self.assertTrue(mw._icons_paused())

        seen = {}

        async def make_request(bot, method):
            seen["styled"] = method.reply_markup is not markup
            return "sent"

        await self._run(markup, make_request, cabinet=False)
        self.assertFalse(seen["styled"], "после паузы иконки не должны применяться")


if __name__ == "__main__":
    unittest.main()
