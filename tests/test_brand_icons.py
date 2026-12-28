"""Тесты фирменного набора ECLIPSE Signature: каталог, файлы, отображение меню."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SUPPORT_API_TOKEN", "dummy")

from aiogram.exceptions import TelegramBadRequest
from PIL import Image

from bot.services import brand_buttons
from bot.services import button_icons as bi

ASSETS = Path(__file__).resolve().parent.parent / "bot" / "assets" / "brand_icons"
MANIFEST = json.loads((ASSETS / "manifest.json").read_text(encoding="utf-8"))


class BrandIconAssetsTest(unittest.TestCase):
    def test_manifest_is_consistent(self):
        icons = MANIFEST["icons"]
        self.assertGreaterEqual(len(icons), 60)
        self.assertEqual(MANIFEST["title"], "ECLIPSE Signature")
        self.assertEqual(MANIFEST["edition"], "Exclusive")
        self.assertEqual(MANIFEST["origin"], "ECLIPSE original")
        self.assertGreaterEqual(MANIFEST["version"], 2)
        names = [i["name"] for i in icons]
        keys = [i["key"] for i in icons]
        self.assertEqual(len(names), len(set(names)), "имена иконок повторяются")
        self.assertEqual(len(keys), len(set(keys)), "эмодзи-ключи повторяются")
        for icon in icons:
            self.assertNotIn("\ufe0f", icon["key"], icon["name"])
            self.assertEqual(icon["key"], icon["emoji"].replace("\ufe0f", ""), icon["name"])
            self.assertTrue(icon["file"].startswith("png/"), icon["name"])
            self.assertTrue(icon["svg"].startswith("svg/"), icon["name"])
            self.assertEqual(icon["source"], "ECLIPSE original", icon["name"])

    def test_all_icons_are_original_artwork(self):
        """67 иконок — только оригинальный арт ECLIPSE, без Lucide и других наборов."""
        self.assertFalse((ASSETS / "LICENSE-lucide.txt").exists())
        for icon in MANIFEST["icons"]:
            svg = (ASSETS / icon["svg"]).read_text(encoding="utf-8")
            self.assertIn("ECLIPSE original artwork", svg, icon["name"])
            self.assertNotIn("lucide", svg.lower(), icon["name"])
            self.assertIn("eclipseGold", svg, icon["name"])
        readme = (ASSETS / "README.md").read_text(encoding="utf-8")
        self.assertIn("нарисованы с нуля для ECLIPSE", readme)
        self.assertNotIn("Lucide", readme)

    def test_png_files_are_ready_for_telegram(self):
        for icon in MANIFEST["icons"]:
            path = ASSETS / icon["file"]
            self.assertTrue(path.exists(), f"нет файла {path}")
            self.assertLessEqual(path.stat().st_size, 64 * 1024, f"слишком большой {path.name}")
            with Image.open(path) as im:
                self.assertEqual(im.size, (100, 100), icon["name"])
                self.assertEqual(im.mode, "RGBA", icon["name"])
                self.assertIsNotNone(im.getchannel("A").getbbox(), f"пустая иконка {icon['name']}")
            self.assertTrue((ASSETS / icon["svg"]).exists(), f"нет SVG {icon['name']}")

    def test_brand_vocabulary_has_an_icon(self):
        """Каждому смысловому эмодзи из brand_buttons соответствует иконка набора."""
        keys = {i["key"] for i in MANIFEST["icons"]}
        status = {s.replace("\ufe0f", "") for s in bi.STATUS_EMOJI}
        for kind, emoji in brand_buttons.ICONS.items():
            key = emoji.replace("\ufe0f", "")
            if key in status:
                continue
            self.assertIn(key, keys, f"для вида «{kind}» ({emoji}) нет фирменной иконки")

    def test_menu_emoji_matches_manifest(self):
        self.assertEqual(set(bi.MENU_EMOJI), {i["key"] for i in MANIFEST["icons"]})

    def test_full_pack_covers_whole_menu(self):
        mapping = {i["key"]: str(1000 + n) for n, i in enumerate(MANIFEST["icons"])}
        have, missing = bi.coverage(mapping)
        self.assertEqual(have, len(MANIFEST["icons"]))
        self.assertEqual(missing, [])

    def test_aliases_fall_back_to_new_icons(self):
        keys = {i["key"] for i in MANIFEST["icons"]}
        for source, targets in bi.ALIASES.items():
            self.assertNotIn("\ufe0f", source)
            self.assertTrue(
                any(target in keys for target in targets),
                f"алиас {source!r} ведёт в пустоту: {targets}",
            )

    def test_svg_carries_gold_gradient(self):
        svg = (ASSETS / "svg" / "connect.svg").read_text(encoding="utf-8")
        self.assertIn("eclipseGold", svg)
        self.assertIn("#FFF4CC", svg)
        self.assertIn("stroke=\"#3B260D\"", svg)

    def test_menu_preview_exists(self):
        for name in ("preview.png", "preview_menu.png", "README.md", "manifest.json"):
            path = ASSETS / name
            self.assertTrue(path.exists(), name)
            self.assertGreater(path.stat().st_size, 100, name)

    def test_generator_matches_committed_svgs(self):
        from scripts import make_brand_icons as make

        self.assertEqual([n for n, _, _ in make.CATALOG], [i["name"] for i in MANIFEST["icons"]])
        for name, emoji, _kind in make.CATALOG:
            self.assertNotIn("lucide", make.ART[name].lower(), name)
            expected = make.build_svg(make.ART[name])
            actual = (ASSETS / "svg" / f"{name}.svg").read_text(encoding="utf-8")
            self.assertEqual(actual.replace("\r\n", "\n"), expected.replace("\r\n", "\n"), name)


class BrandVocabularyTest(unittest.TestCase):
    CASES: ClassVar[dict[str, str]] = {
        "Подключиться": "connect",
        "Мои ключи": "keys",
        "Тарифы": "buy",
        "Пополнить": "pay",
        "Пополнить баланс": "balance",
        "Пригласить": "referral",
        "AI-помощник": "ai",
        "Инструкция": "guide",
        "Справка": "guide",
        "Приложение": "app",
        "Новости": "news",
        "Сайт": "site",
        "Админ-панель": "panel",
        "Личный кабинет": "profile",
        "Помощь": "support",
        "Написать в поддержку": "support",
        "Платформы": "modules",
        "Аналитика": "trend",
        "Лимит IP": "shield",
        "Интеграции": "link",
        "Оформление сайта": "palette",
        "Набор иконок": "palette",
        "Почта": "mail",
        "Вход по Email": "mail",
        "Телефон": "phone",
        "Бонус за номер телефона": "phone",
        "Рулетка": "game",
        "Совместные акции": "collab",
        "Обновить": "renew",
        "Восстановить базу": "backup",
        "Откат и восстановление": "backup",
        "Скопировать ссылку": "copy",
        "Настроить": "settings",
        "Промокоды": "promo",
        "Канал: вкл": "channel",
        "CDN (обход белых списков)": "network",
        "AmneziaWG": "shield",
        "Изменить пароль": "lock",
        "Разрешить ключ": "unlock",
        "Изменить Merchant ID": "id",
        "Мой ID": "profile",
        "Очистить логи": "danger",
        "Переименовать": "edit",
        "Сгенерировать": "plus",
        "Импорт в Happ": "app",
    }

    def test_semantic_kinds(self):
        for label, expected in self.CASES.items():
            with self.subTest(label=label):
                self.assertEqual(brand_buttons._kind(label, ""), expected)

    def test_channel_posts_are_news(self):
        self.assertEqual(brand_buttons._kind("Группа", "admin_channel_posts"), "news")

    def test_app_has_its_own_emoji(self):
        self.assertEqual(brand_buttons.normalize_text("Приложение", "client_app"), "📲 Приложение")
        self.assertEqual(brand_buttons.normalize_text("Устройства", "devices"), "📱 Устройства")

    def test_status_labels_stay_untouched(self):
        for label in ("🟢 Включено", "✅ Подтвердить", "❌ Отмена", "🇷🇺 Русский"):
            self.assertIsNone(brand_buttons._kind(label, "x"))


class BundledPackTest(unittest.TestCase):
    def test_save_and_apply_bundle(self):
        mapping = {"⚡": "123", "🔑": "456"}
        with tempfile.TemporaryDirectory() as tmp:
            pack_file = Path(tmp) / "pack.json"
            with mock.patch.object(bi, "BUNDLE_PACK", pack_file):
                bi.save_bundled_pack("eclipse_signature_by_test_bot", "ECLIPSE Signature", mapping, "2026-01-01T00:00:00+00:00")
                info = bi.bundled_pack_info()
                self.assertEqual(info["name"], "eclipse_signature_by_test_bot")
                self.assertEqual(info["map"], mapping)
                self.assertTrue(bi.bundled_ready())
                with mock.patch("database.requests.set_setting") as set_setting:
                    applied = bi.apply_bundled_pack()
                self.assertEqual(applied["title"], "ECLIPSE Signature")
                values = {call.args[0]: call.args[1] for call in set_setting.call_args_list}
                self.assertEqual(values[bi.KEY_PACK], "eclipse_signature_by_test_bot")
                self.assertEqual(values[bi.KEY_ENABLED], "1")
                self.assertEqual(json.loads(values[bi.KEY_MAP]), mapping)

    def test_no_bundle_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(bi, "BUNDLE_PACK", Path(tmp) / "missing.json"):
            self.assertFalse(bi.bundled_ready())
            self.assertIsNone(bi.apply_bundled_pack())


class BrandToggleTest(unittest.TestCase):
    INFO: ClassVar[dict] = {
        "name": "eclipse_exclusive_by_test_bot",
        "title": "ECLIPSE Signature",
        "map": {"⚡": "1", "🔑": "2"},
    }

    def test_toggle_enables_and_disables(self):
        from bot.services import button_icons as bi

        settings = {}

        def get_setting(key, default=""):
            return settings.get(key, default)

        def set_setting(key, value):
            settings[key] = value

        with mock.patch.object(bi, "bundled_pack_info", return_value=self.INFO), \
                mock.patch("database.requests.get_setting", side_effect=get_setting), \
                mock.patch("database.requests.set_setting", side_effect=set_setting):
            self.assertFalse(bi.bundled_active())
            self.assertTrue(bi.toggle_bundled_pack())
            self.assertTrue(bi.bundled_active())
            self.assertEqual(settings[bi.KEY_ENABLED], "1")
            self.assertEqual(settings[bi.KEY_PACK], self.INFO["name"])
            self.assertEqual(json.loads(settings[bi.KEY_MAP]), self.INFO["map"])
            self.assertFalse(bi.toggle_bundled_pack())
            self.assertFalse(bi.bundled_active())
            self.assertEqual(settings[bi.KEY_ENABLED], "0")
            self.assertEqual(settings[bi.KEY_PACK], self.INFO["name"])
            self.assertTrue(bi.toggle_bundled_pack())
            self.assertTrue(bi.bundled_active())

    def test_other_pack_is_not_brand_active_and_toggles_to_brand(self):
        from bot.services import button_icons as bi

        settings = {bi.KEY_ENABLED: "1", bi.KEY_PACK: "eclipse_signature_by_test_bot"}
        with mock.patch.object(bi, "bundled_pack_info", return_value=self.INFO), \
                mock.patch("database.requests.get_setting", side_effect=lambda k, d="": settings.get(k, d)), \
                mock.patch("database.requests.set_setting", side_effect=lambda k, v: settings.__setitem__(k, v)):
            self.assertFalse(bi.bundled_active())
            self.assertTrue(bi.toggle_bundled_pack())
            self.assertEqual(settings[bi.KEY_PACK], self.INFO["name"])
            self.assertTrue(bi.bundled_active())

    def test_toggle_without_published_pack_returns_none(self):
        from bot.services import button_icons as bi

        with mock.patch.object(bi, "bundled_pack_info", return_value=None), \
                mock.patch.object(bi, "set_enabled") as set_enabled:
            self.assertIsNone(bi.toggle_bundled_pack())
            set_enabled.assert_not_called()


class PremiumVisibilityTest(unittest.TestCase):
    INFO: ClassVar[dict] = {
        "name": "eclipse_exclusive_by_test_bot",
        "title": "ECLIPSE Signature",
        "map": {"⚡": "1", "🔑": "2", "💳": "3"},
    }

    def test_default_falls_back_to_emoji(self):
        """Пока статус не подтверждён (или Premium нет) — кастомные иконки не показываем."""
        settings: dict = {}
        with mock.patch("database.requests.get_setting",
                        side_effect=lambda k, d="": settings.get(k, d)):
            self.assertFalse(bi.custom_icons_visible())
            settings[bi.KEY_PREMIUM] = "1"
            self.assertTrue(bi.custom_icons_visible())
            settings[bi.KEY_PREMIUM] = "0"
            self.assertFalse(bi.custom_icons_visible())
            settings[bi.KEY_EXTRA_USERNAME] = "1"
            self.assertTrue(bi.custom_icons_visible())

    def test_toggle_records_premium(self):
        settings: dict = {bi.KEY_OWNER_ID: "1"}
        with mock.patch.object(bi, "bundled_pack_info", return_value=self.INFO), \
                mock.patch("database.requests.get_setting",
                           side_effect=lambda k, d="": settings.get(k, d)), \
                mock.patch("database.requests.set_setting",
                           side_effect=lambda k, v: settings.__setitem__(k, v)):
            self.assertTrue(bi.toggle_bundled_pack(premium=False))
            self.assertEqual(settings[bi.KEY_ENABLED], "1")
            self.assertEqual(settings[bi.KEY_PREMIUM], "0")
            self.assertFalse(bi.custom_icons_visible())
            self.assertFalse(bi.toggle_bundled_pack(premium=False))
            self.assertTrue(bi.toggle_bundled_pack(premium=True))
            self.assertEqual(settings[bi.KEY_PREMIUM], "1")
            self.assertTrue(bi.custom_icons_visible())

    def test_colorize_falls_back_to_brand_emoji_without_premium(self):
        from aiogram.types import InlineKeyboardButton as B
        from aiogram.types import InlineKeyboardMarkup as M

        from bot.services import menu_style

        markup = M(inline_keyboard=[[
            B(text="Подключиться", callback_data="connect"),
            B(text="Пополнить", callback_data="topup"),
        ]])
        settings = {
            bi.KEY_ENABLED: "1",
            bi.KEY_MAP: json.dumps({"⚡": "1", "💳": "3"}, ensure_ascii=False),
            bi.KEY_PREMIUM: "0",
        }
        with mock.patch("database.requests.get_setting",
                        side_effect=lambda k, d="": settings.get(k, d)):
            result = menu_style.colorize(markup)
        connect, topup = result.inline_keyboard[0]
        self.assertEqual(connect.text, "⚡ Подключиться")
        self.assertEqual(topup.text, "💳 Пополнить")
        self.assertIsNone(connect.icon_custom_emoji_id)
        self.assertIsNone(topup.icon_custom_emoji_id)
        self.assertEqual(connect.style, "primary")
        self.assertEqual(topup.style, "success")
        settings[bi.KEY_PREMIUM] = "1"
        with mock.patch("database.requests.get_setting",
                        side_effect=lambda k, d="": settings.get(k, d)):
            result = menu_style.colorize(markup)
        connect, topup = result.inline_keyboard[0]
        self.assertEqual(connect.text, "Подключиться")
        self.assertEqual(connect.icon_custom_emoji_id, "1")
        self.assertEqual(topup.icon_custom_emoji_id, "3")


class OwnerPremiumMiddlewareTest(unittest.IsolatedAsyncioTestCase):
    async def test_owner_premium_is_remembered_from_update(self):
        from bot.middlewares.owner_premium import OwnerPremiumMiddleware

        settings: dict = {bi.KEY_OWNER_ID: "1"}
        handler = AsyncMock(return_value="ok")
        user = SimpleNamespace(id=1, is_premium=True)
        with mock.patch("database.requests.get_setting",
                        side_effect=lambda k, d="": settings.get(k, d)), \
                mock.patch("database.requests.set_setting",
                           side_effect=lambda k, v: settings.__setitem__(k, v)):
            result = await OwnerPremiumMiddleware()(handler, object(), {"event_from_user": user})
            self.assertTrue(bi.custom_icons_visible())
        self.assertEqual(result, "ok")
        self.assertEqual(settings[bi.KEY_PREMIUM], "1")
        handler.assert_awaited_once()

    async def test_non_owner_is_ignored(self):
        from bot.middlewares.owner_premium import OwnerPremiumMiddleware

        settings: dict = {bi.KEY_OWNER_ID: "1"}
        handler = AsyncMock(return_value="ok")
        user = SimpleNamespace(id=2, is_premium=True)
        with mock.patch("database.requests.get_setting",
                        side_effect=lambda k, d="": settings.get(k, d)), \
                mock.patch("database.requests.set_setting",
                           side_effect=lambda k, v: settings.__setitem__(k, v)):
            await OwnerPremiumMiddleware()(handler, object(), {"event_from_user": user})
        self.assertNotIn(bi.KEY_PREMIUM, settings)


class BrandSettingsUiTest(unittest.TestCase):
    def _brand_button(self):
        from bot.keyboards.admin_settings import bot_settings_kb

        kb = bot_settings_kb("subscription")
        return next(b for row in kb.inline_keyboard for b in row
                    if b.callback_data == "admin_btn_icons_brand_toggle")

    def test_bot_settings_menu_has_brand_toggle(self):
        from bot.keyboards.admin_settings import bot_settings_kb

        kb = bot_settings_kb("subscription")
        datas = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("admin_btn_icons_brand_toggle", datas)
        self.assertIn("admin_main_view", datas)

    def test_brand_toggle_label_reflects_state(self):
        with mock.patch("bot.services.button_icons.bundled_active", return_value=False):
            self.assertIn("включить", self._brand_button().text)
        with mock.patch("bot.services.button_icons.bundled_active", return_value=True):
            self.assertIn("выключить", self._brand_button().text)


class BrandAdminHandlerTest(unittest.IsolatedAsyncioTestCase):
    async def test_settings_toggle_handler_rerenders(self):
        from bot.handlers.admin import system

        callback = MagicMock()
        callback.from_user.id = 1
        callback.from_user.is_premium = False
        callback.answer = AsyncMock()
        with mock.patch.object(system, "is_admin", return_value=True), \
                mock.patch.object(system, "_render_bot_settings", AsyncMock()) as render, \
                mock.patch("bot.services.button_icons.toggle_bundled_pack", return_value=True) as toggle, \
                mock.patch("bot.services.button_icons.custom_icons_visible", return_value=False):
            await system.toggle_brand_icons_from_settings(callback)
        render.assert_awaited_once_with(callback)
        callback.answer.assert_awaited_once()
        self.assertIn("включены", callback.answer.call_args.args[0])
        self.assertIn("эмодзи", callback.answer.call_args.args[0])
        self.assertEqual(toggle.call_args.kwargs.get("premium"), False)

    async def test_settings_toggle_reports_custom_icons_when_premium(self):
        from bot.handlers.admin import system

        callback = MagicMock()
        callback.from_user.id = 1
        callback.from_user.is_premium = True
        callback.answer = AsyncMock()
        with mock.patch.object(system, "is_admin", return_value=True), \
                mock.patch.object(system, "_render_bot_settings", AsyncMock()), \
                mock.patch("bot.services.button_icons.toggle_bundled_pack", return_value=True) as toggle, \
                mock.patch("bot.services.button_icons.custom_icons_visible", return_value=True):
            await system.toggle_brand_icons_from_settings(callback)
        callback.answer.assert_awaited_once_with("✅ Иконки ECLIPSE включены")
        self.assertEqual(toggle.call_args.kwargs.get("premium"), True)

    async def test_settings_toggle_alerts_when_not_published(self):
        from bot.handlers.admin import system

        callback = MagicMock()
        callback.from_user.id = 1
        callback.answer = AsyncMock()
        with mock.patch.object(system, "is_admin", return_value=True), \
                mock.patch.object(system, "_render_bot_settings", AsyncMock()) as render, \
                mock.patch("bot.services.button_icons.toggle_bundled_pack", return_value=None):
            await system.toggle_brand_icons_from_settings(callback)
        render.assert_not_awaited()
        self.assertIn("publish_brand_icons.py", callback.answer.call_args.args[0])
        self.assertTrue(callback.answer.call_args.kwargs.get("show_alert"))

    async def test_main_view_brand_button_toggles_off(self):
        from bot.handlers.admin import main_view

        callback = MagicMock()
        callback.from_user.id = 1
        callback.answer = AsyncMock()
        info = {"name": "eclipse_exclusive_by_test_bot", "title": "ECLIPSE Signature",
                "map": {"⚡": "1"}}
        with mock.patch.object(main_view, "is_admin", return_value=True), \
                mock.patch.object(main_view, "_show", AsyncMock()) as show, \
                mock.patch("bot.services.button_icons.bundled_pack_info", return_value=info), \
                mock.patch("bot.services.button_icons.toggle_bundled_pack", return_value=False):
            await main_view.cb_icons_brand(callback)
        show.assert_awaited_once_with(callback)
        self.assertIn("выключены", callback.answer.call_args.args[0])


class PublishHelperTest(unittest.TestCase):
    def test_pack_name_and_icons(self):
        from scripts import publish_brand_icons as pub

        self.assertEqual(
            pub._pack_name("eclipse_signature", "vless_keysvpn_bot", None),
            "eclipse_signature_by_vless_keysvpn_bot",
        )
        manifest, icons = pub._load_icons()
        self.assertEqual(manifest["title"], "ECLIPSE Signature")
        self.assertEqual(len(icons), len(MANIFEST["icons"]))
        with self.assertRaises(SystemExit):
            pub._pack_name("eclipse_signature", "bot", "плохое имя")


class PublishDryRunTest(unittest.IsolatedAsyncioTestCase):
    async def test_dry_run_does_not_touch_network(self):
        from scripts import publish_brand_icons as pub
        env = {"BOT_TOKEN": "not-used-in-dry-run", "BRAND_ICONS_OWNER_ID": "123"}
        args = SimpleNamespace(owner_id=None, name=None, dry_run=True)
        with mock.patch.dict(os.environ, env, clear=False), \
                mock.patch.object(pub, "Bot", side_effect=AssertionError("сеть не должна вызываться")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(await pub.publish(args), 0)


class PublishFlowTest(unittest.IsolatedAsyncioTestCase):
    async def _publish(self, missing_message: str):
        from scripts import publish_brand_icons as pub

        class FakeSticker:
            def __init__(self, emoji, cid):
                self.emoji = emoji
                self.custom_emoji_id = cid

        class FakeSet:
            def __init__(self, stickers):
                self.sticker_type = "custom_emoji"
                self.stickers = stickers

        class FakeBot:
            def __init__(self, token):
                self.token = token
                self.username = "test_bot"
                self.session = SimpleNamespace(close=AsyncMock())
                self.stickers = []
                self.created = None

            async def get_me(self):
                return SimpleNamespace(username=self.username)

            async def get_sticker_set(self, name):
                if not self.stickers:
                    raise TelegramBadRequest(
                        method=SimpleNamespace(name=name),
                        message=missing_message,
                    )
                return FakeSet(self.stickers)

            async def create_new_sticker_set(self, **kwargs):
                self.created = kwargs
                emoji = (kwargs["stickers"][0].emoji_list or [""])[0]
                self.stickers.append(FakeSticker(emoji, "100"))
                return True

            async def add_sticker_to_set(self, **kwargs):
                emoji = (kwargs["sticker"].emoji_list or [""])[0]
                self.stickers.append(FakeSticker(emoji, str(100 + len(self.stickers))))
                return True

        fake = FakeBot("token")
        env = {"BOT_TOKEN": "test-token", "BRAND_ICONS_OWNER_ID": "123"}
        args = SimpleNamespace(owner_id=None, name=None, dry_run=False)
        with mock.patch.dict(os.environ, env, clear=False), \
                mock.patch.object(pub, "Bot", return_value=fake), \
                mock.patch.object(bi, "save_bundled_pack", MagicMock(return_value=Path("/tmp/pack.json"))) as save_bundle, \
                mock.patch("database.requests.set_setting") as set_setting, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(await pub.publish(args), 0)
        return fake, save_bundle, set_setting

    async def test_creates_pack_saves_bundle_and_enables_icons(self):
        from bot.services import button_icons as bi

        fake, save_bundle, set_setting = await self._publish("Bad Request: STICKER_SET_NOT_FOUND")
        self.assertEqual(fake.created["name"], "eclipse_exclusive_by_test_bot")
        self.assertEqual(fake.created["user_id"], 123)
        self.assertEqual(fake.created["sticker_type"], "custom_emoji")
        self.assertFalse(fake.created["needs_repainting"])
        self.assertEqual(fake.created["sticker_format"], "static")
        self.assertEqual(len(fake.stickers), len(MANIFEST["icons"]))
        name, title, mapping = save_bundle.call_args.args[:3]
        self.assertEqual(name, "eclipse_exclusive_by_test_bot")
        self.assertEqual(title, "ECLIPSE Signature")
        self.assertEqual(set(mapping), {i["key"] for i in MANIFEST["icons"]})
        values = {call.args[0]: call.args[1] for call in set_setting.call_args_list}
        self.assertEqual(values[bi.KEY_ENABLED], "1")
        self.assertEqual(values[bi.KEY_PACK], "eclipse_exclusive_by_test_bot")
        fake.session.close.assert_awaited_once()

    async def test_creates_pack_when_telegram_answers_stickerset_invalid(self):
        """Telegram отвечает STICKERSET_INVALID на запрос ещё не созданного набора."""
        from bot.services import button_icons as bi

        fake, save_bundle, set_setting = await self._publish("Bad Request: STICKERSET_INVALID")
        self.assertIsNotNone(fake.created)
        self.assertEqual(fake.created["name"], "eclipse_exclusive_by_test_bot")
        self.assertEqual(len(fake.stickers), len(MANIFEST["icons"]))
        self.assertEqual(save_bundle.call_args.args[0], "eclipse_exclusive_by_test_bot")
        values = {call.args[0]: call.args[1] for call in set_setting.call_args_list}
        self.assertEqual(values[bi.KEY_ENABLED], "1")
        fake.session.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
