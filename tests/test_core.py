"""Быстрые проверки ядра: python3 -m unittest discover tests (из корня проекта, нужен config.py)."""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests._temp import make_temp_dir
_tmp = make_temp_dir()
os.environ["ECLIPSE_DB_PATH"] = os.path.join(_tmp, "t.db")  # до импорта database.*

from database.migrations import LATEST_VERSION, get_current_version, run_migrations  # noqa: E402
from database.db_licenses import tariff_final_price, tariff_term_savings  # noqa: E402
import database.db_settings as st  # noqa: E402
from database.db_business_operations import apply_balance_operation  # noqa: E402
from database.connection import get_db  # noqa: E402


class CoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_migrations_reach_latest(self):
        self.assertEqual(get_current_version(), LATEST_VERSION)

    def test_set_setting_skips_unchanged(self):
        for key in ("t_plain", "t_user:1"):
            with self.assertLogs("database.db_settings", "INFO") as cm:
                st.set_setting(key, "a")
                st.set_setting(key, "a")
            self.assertEqual(len(cm.output), 1)
            with self.assertLogs("database.db_settings", "INFO"):
                st.set_setting(key, "b")
            self.assertEqual(st.get_setting(key), "b")

    def test_roulette_recent_spins(self):
        from database.db_roulette import get_recent_spins
        from bot.handlers.user.roulette import _spin_line
        with get_db() as c:
            c.execute("INSERT INTO users (telegram_id, username) VALUES (9777, 'win_user')")
            uid = c.execute("SELECT id FROM users WHERE telegram_id = 9777").fetchone()["id"]
            c.execute("INSERT INTO roulette_spins (user_id, telegram_id, tier, prize_type, prize_amount, status) "
                      "VALUES (?, 9777, 'pair', 'days', 2, 'done')", (uid,))
            c.execute("INSERT INTO roulette_spins (user_id, telegram_id, tier, prize_type, prize_amount, status) "
                      "VALUES (?, 9777, 'jackpot', 'days', 7, 'failed')", (uid,))
        rows = get_recent_spins(10)
        self.assertEqual(rows[0]["status"], "failed")
        self.assertEqual(rows[0]["username"], "win_user")
        bad = get_recent_spins(10, only_problem=True)
        self.assertTrue(bad and all(r["status"] != "done" for r in bad))
        self.assertIn("@win_user", _spin_line(rows[1]))
        self.assertIn("+2 дня", _spin_line(rows[1]))
        self.assertIn("не начислен", _spin_line(rows[0]))

    def test_bonus_claims_recent(self):
        from database.db_bonus_tasks import list_recent
        from bot.handlers.user.bonus_tasks import _claim_line
        with get_db() as c:
            c.execute("INSERT INTO users (telegram_id, username) VALUES (9778, 'sharer')")
            uid = c.execute("SELECT id FROM users WHERE telegram_id = 9778").fetchone()["id"]
            c.execute("INSERT INTO bonus_task_claims (user_id, telegram_id, task, status, file_id, days) "
                      "VALUES (?, 9778, 'story', 'approved', 'f', 7)", (uid,))
            c.execute("INSERT INTO bonus_task_claims (user_id, telegram_id, task, status, file_id, days) "
                      "VALUES (?, 9778, 'review', 'pending', 'f', 7)", (uid,))
        rows = list_recent(10)
        self.assertEqual(rows[0]["task"], "review")
        self.assertEqual(rows[0]["username"], "sharer")
        self.assertIn("на проверке", _claim_line(rows[0]))
        self.assertIn("+7 дней", _claim_line(rows[1]))

    def test_roulette_button_hidden_for_admin(self):
        import bot.handlers.user.roulette as rl
        orig_enabled, orig_admin = rl.is_enabled, rl._is_admin
        try:
            rl.is_enabled = lambda: True
            rl._is_admin = lambda uid: uid == 1
            self.assertFalse(rl.can_spin(1))
        finally:
            rl.is_enabled, rl._is_admin = orig_enabled, orig_admin

    def test_tariff_prices(self):
        a = {"id": 1, "price_rub": 1000, "duration_days": 30}
        b = {"id": 2, "price_rub": 2400, "duration_days": 90, "discount_percent": 10}
        self.assertEqual(tariff_final_price(b), 2160)
        self.assertEqual(tariff_term_savings(a, [a, b]), 0)
        self.assertEqual(tariff_term_savings(b, [a, b]), 28)

    def test_balance(self):
        with get_db() as c:
            c.execute("INSERT INTO users (telegram_id, personal_balance) VALUES (777, 0)")
            uid = c.execute("SELECT id FROM users WHERE telegram_id = 777").fetchone()["id"]
        kw = dict(user_id=uid, source="test", reason="t")
        self.assertTrue(apply_balance_operation(operation_type="credit", cents=500, **kw)["ok"])
        self.assertEqual(apply_balance_operation(operation_type="debit", cents=900, **kw)["status"], "insufficient_funds")
        self.assertEqual(apply_balance_operation(operation_type="debit", cents=200, **kw)["balance_after"], 300)

    def test_license_found_by_order(self):
        from database.db_licenses import create_partner_license, find_partner_license_key_by_order
        key = create_partner_license("t", "", 30, notes="Куплено через бота, order_id=LIC_AB12, telegram_id=1")
        self.assertEqual(find_partner_license_key_by_order("LIC_AB12"), key)
        self.assertIsNone(find_partner_license_key_by_order("AB12"))      # чужой суффикс не совпадает
        self.assertIsNone(find_partner_license_key_by_order("LIC_AB1"))   # и чужой префикс тоже
        self.assertIsNone(find_partner_license_key_by_order("LIC_ZZ99"))

    def test_license_retry_does_not_issue_second_key(self):
        import asyncio
        from unittest import mock
        from database import db_licenses as L
        import bot.services.license_purchase as lp, bot.services.billing as bl
        tid = L.create_license_tariff("T", "", 1000, 30)
        L.create_license_purchase("ORD_RETRY", 5, tid)
        with get_db() as c:
            c.execute("UPDATE license_purchases SET yookassa_payment_id='yk' WHERE order_id='ORD_RETRY'")

        async def paid(*a, **k):
            return "succeeded"

        real, calls = L.complete_license_purchase, {"n": 0}

        def flaky(o, k):  # первый раз падает уже ПОСЛЕ создания ключа
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("db locked")
            return real(o, k)

        with mock.patch.object(bl, "check_yookassa_payment_status", paid), \
                mock.patch.object(L, "complete_license_purchase", flaky):
            s1, _ = asyncio.run(lp.issue_license_for_order("ORD_RETRY"))
            s2, info = asyncio.run(lp.issue_license_for_order("ORD_RETRY"))
        self.assertEqual((s1, s2), ("error", "issued"))
        with get_db() as c:
            n = c.execute("SELECT COUNT(*) FROM partner_licenses WHERE instr(notes, 'order_id=ORD_RETRY,') > 0").fetchone()[0]
        self.assertEqual(n, 1)

    def test_daily_tasks_catch_up(self):
        import asyncio, json
        from datetime import datetime
        import bot.services.scheduler as sc
        now = datetime.now()
        before = now.replace(hour=1, minute=0, second=0, microsecond=0)
        st.set_setting("daily_done", "")
        # первый запуск: ничего не догоняем, состояние создаётся
        self.assertFalse(sc._daily_pending(now, 0, 0))
        self.assertFalse(sc._daily_pending(now, 0, 0))
        # бот перезапустили посреди задач: выполнен только один шаг
        st.set_setting("daily_done", json.dumps({"date": now.strftime("%Y-%m-%d"), "steps": ["stats"]}))
        self.assertTrue(sc._daily_pending(now, 0, 0))
        self.assertFalse(sc._daily_pending(before, 3, 0))  # время запуска ещё не наступило
        # шаг с ключом выполняется один раз за день
        runs = []

        async def work():
            runs.append(1)

        asyncio.run(sc._run_daily_step("t", work(), "backup"))
        asyncio.run(sc._run_daily_step("t", work(), "backup"))
        self.assertEqual(len(runs), 1)
        for step in sc._DAILY_STEPS + ("monthly",):  # monthly обязателен 1-го числа
            sc._daily_mark(step)
        self.assertFalse(sc._daily_pending(now, 0, 0))
        # первый запуск 1-го числа: ежемесячное тоже не «догоняем»
        first = datetime(2026, 11, 1, 12, 0)
        st.set_setting("daily_done", "")
        self.assertFalse(sc._daily_pending(first, 0, 0))
        self.assertFalse(sc._daily_pending(first, 0, 0))
        # новый день — снова все шаги к выполнению
        st.set_setting("daily_done", json.dumps({"date": "2000-01-01", "steps": list(sc._DAILY_STEPS)}))
        self.assertTrue(sc._daily_pending(now, 0, 0))

    def test_session_revoked_by_logout(self):
        import asyncio, time
        from unittest import mock
        from bot.webapp import server as sv
        with mock.patch.object(sv, "_get_session_secret", return_value=b"k"):
            c = sv._sign_session(42)
            self.assertEqual(sv._verify_session(c), 42)
            st.set_setting("site_session_min_42", str(int(time.time()) + 5))
            st.invalidate_settings_cache()
            self.assertIsNone(sv._verify_session(c))

    def test_balance_parallel_debits(self):
        import threading
        with get_db() as c:
            c.execute("INSERT INTO users (telegram_id, personal_balance) VALUES (778, 1000)")
            uid = c.execute("SELECT id FROM users WHERE telegram_id = 778").fetchone()["id"]
        res = []
        def go():
            res.append(apply_balance_operation(user_id=uid, operation_type="debit", cents=300, source="t", reason="t")["ok"])
        ts = [threading.Thread(target=go) for _ in range(6)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(sum(res), 3)  # 1000 коп хватает ровно на три списания по 300

    def test_routing_does_not_freeze_fallback(self):
        # профиль из GitHub ещё не загружен: публикация не должна фиксировать запасной шаблон
        st._live_profile_cache["smart"].update(data=None, ts=1e18, busy=True)
        out = json.loads(st.prepare_routing_profile(st.get_default_happ_routing_profile_json("smart"), "happ", "smart"))
        self.assertNotIn("LastUpdated", out)
        self.assertEqual(st.get_setting("routing_published", ""), "")



class NewMenuLookTest(unittest.TestCase):
    def test_auto_style(self):
        from aiogram.types import InlineKeyboardButton as B
        from bot.services.menu_style import auto_style
        self.assertEqual(auto_style(B(text="💳 Оплатить", callback_data="x")), "success")
        self.assertEqual(auto_style(B(text="🗑 Удалить ключ", callback_data="x")), "danger")
        self.assertEqual(auto_style(B(text="🔑 Мои ключи", callback_data="my_keys")), "primary")
        self.assertEqual(auto_style(B(text="✅ Да, удалить", callback_data="confirm_delete_key:1")), "danger")
        self.assertIsNone(auto_style(B(text="❌ Нет", callback_data="cancel")))
        self.assertIsNone(auto_style(B(text="⬅️ Назад", callback_data="start")))
        self.assertIsNone(auto_style(B(text="Оплатить", callback_data="x", style="danger")))

    def test_table(self):
        from bot.utils.rich_view import table
        h = table("Т", [("a", "b")], header=("x", "y"))
        self.assertIn("<h4>Т</h4>", h)
        self.assertIn("<td>a</td><td>b</td>", h)

    def test_to_rich(self):
        from bot.utils.rich_view import to_rich
        h = to_rich("💰 <b>Баланс</b>\n<b>Остаток:</b> 120 ₽\n🔑 Ключей: <b>3</b>\n• Реферал: 5")
        self.assertTrue(h.startswith("<h3>💰 Баланс</h3><table bordered striped compact>"))
        self.assertIn("<td>🔑 Ключей</td><td><b>3</b></td>", h)
        self.assertIn("<td>Реферал</td><td>5</td>", h)
        self.assertEqual(to_rich("Длинный обычный текст.\nВторая строка."),
                         "<p>Длинный обычный текст.<br>Вторая строка.</p>")
        self.assertIn('<a href="x">3</a>', to_rich('A: 1\nB: 2\nC: <a href="x">3</a>'))
        self.assertEqual(to_rich("Ссылка https://t.me/x\n12:30 оплата"),
                         "<p>Ссылка https://t.me/x<br>12:30 оплата</p>")  # не пары
        self.assertIn("<blockquote>a<br>b</blockquote>", to_rich("Т:\n<blockquote>a\nb</blockquote>"))
        self.assertIn("<pre>x\ny</pre>", to_rich("<pre>x\ny</pre>"))
        self.assertIsNone(to_rich("<b>начало\nконец</b>"))  # тег через строки — как есть
        self.assertIsNone(to_rich(""))

    def test_main_subscription_table(self):
        from bot.services import main_screen as m
        st = {'audience': m.AUDIENCE_CLIENT, 'keys': [], 'balance_cents': 50000,
              'active': [{'expires_at': '2054-11-24 00:00:00', 'tariff_id': None}]}
        h = m.build_subscription_html(st, "Ира")
        self.assertIn("<blockquote>", h)
        self.assertIn("Ира, всё работает", h)
        self.assertIn("Баланс", h)
        self.assertIsNone(m.build_subscription_html({'audience': m.AUDIENCE_NEW}, "x"))

    def test_servers_table_and_tree_skip(self):
        from datetime import datetime
        from bot.services.admin_monitoring import build_servers_monitoring_html as b
        snap = {"collected_at": datetime(2026, 10, 30, 17, 31), "servers": [{
            "server": {"name": "S"}, "is_active": True, "panel_online": True,
            "stats": {"online_clients": 3, "cpu_percent": 4, "total_traffic_bytes": 1000},
            "nodes": [{"name": "N", "status": "online", "enable": True, "onlineCount": 2, "cpuPct": 5, "memPct": 30}]}]}
        h = b(snap)
        self.assertIn("<h4>🟢 S · 17:31</h4>", h)
        self.assertIn("<td>🟢 N</td><td>2</td><td>5% / 30%</td>", h)
        self.assertIsNone(b({"servers": []}))

    def test_safe_edit_falls_back_when_edit_refused(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock
        from aiogram.exceptions import TelegramBadRequest
        from aiogram.methods import EditMessageText
        from aiogram.types import Message
        from bot.utils.text import safe_edit_or_send
        msg = MagicMock(spec=Message)
        msg.photo = msg.video = msg.document = msg.animation = None
        msg.edit_text = AsyncMock(side_effect=TelegramBadRequest(
            method=EditMessageText(text="x"), message="Bad Request: rich message can't be edited as text"))
        msg.delete = AsyncMock()
        msg.answer = AsyncMock(return_value="sent")
        r = asyncio.run(safe_edit_or_send(msg, "текст"))
        self.assertEqual(r, "sent")
        msg.delete.assert_awaited()

    def test_servers_screen_helper_not_shadowed(self):
        import inspect
        import bot.handlers.admin.servers as sv
        self.assertEqual(list(inspect.signature(sv.render_servers_screen).parameters), ["message", "servers"])
        self.assertEqual(list(inspect.signature(sv.show_servers_list).parameters), ["callback", "state"])

    def test_server_card_table(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch
        from aiogram.types import Message
        import bot.handlers.admin.servers as sv
        server = {"id": 1, "name": "S", "is_active": False, "protocol": "https", "host": "h", "port": 1, "web_base_path": "/p/",
                  "login": "a", "password": "secret", "panel_version": "3.11.0", "inbound_group": None, "public_ip": ""}
        msg = MagicMock(spec=Message)
        msg.photo = msg.video = msg.document = msg.animation = None
        msg.chat = MagicMock(id=1)
        msg.message_id = 2
        msg.bot = MagicMock()
        msg.bot.edit_message_text = AsyncMock(return_value=msg)
        state = MagicMock()
        state.set_state = AsyncMock()
        state.update_data = AsyncMock()
        with patch.object(sv, "get_server_by_id", return_value=server), patch.object(sv, "get_groups_count", return_value=1), \
                patch.object(sv, "server_view_kb", return_value=None), patch("bot.services.client_cabinet.enabled", return_value=True):
            asyncio.run(sv.render_server_view(msg, 1, state))
        html = msg.bot.edit_message_text.await_args.kwargs["rich_message"].html
        self.assertEqual(html.count("<table"), 3)
        self.assertIn("<td>🔗 URL панели</td><td>https://h:1/p/</td>", html)
        self.assertNotIn("secret", html)

    def test_clean_connection_name(self):
        from bot.handlers.user.keys import _clean_connection_name
        key = {"panel_email": "user_ivrom78_fa3d9c"}
        self.assertEqual(_clean_connection_name({"name": "🇷🇺 AmneziaWG🇨🇿-user_ivrom78_fa3d9c"}, key, "h.example.com"), "🇷🇺 AmneziaWG🇨🇿")
        self.assertEqual(_clean_connection_name({"name": "AmneziaWG-user_other_1a2b"}, {}, ""), "AmneziaWG")
        self.assertEqual(_clean_connection_name({"name": "Хельсинки"}, key, ""), "Хельсинки")

    def test_conf_caption_router(self):
        from bot.handlers.user.keys import _conf_caption
        router = _conf_caption({"protocol_label": "AmneziaWG", "name": "🇷🇺 AmneziaWG для роутеров🇨🇿"})
        phone = _conf_caption({"protocol_label": "AmneziaWG", "name": "🇷🇺 AmneziaWG🇨🇿"})
        self.assertIn("Keenetic", router)
        self.assertNotIn("Открыть в", router)
        self.assertIn("Открыть в", phone)
        self.assertLessEqual(len(router), 1024)
        self.assertLessEqual(len(phone), 1024)

    def test_keenetic_routes_file(self):
        import ipaddress, os, re
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "keenetic-vpn-routes.bat")
        raw = open(path, encoding="ascii", newline="").read()
        self.assertTrue(raw.endswith("\r\n"))  # переносы Windows (CRLF)
        lines = raw.split("\r\n")
        lines = [l for l in lines if l]
        self.assertTrue(0 < len(lines) <= 1024)  # лимит Keenetic на один файл
        for l in lines:
            m = re.fullmatch(r"route ADD (\S+) MASK (\S+) 0\.0\.0\.0", l)
            self.assertTrue(m, l)
            ipaddress.ip_network(f"{m.group(1)}/{m.group(2)}")

if __name__ == "__main__":
    unittest.main()


class WebLogoTest(unittest.TestCase):

    def test_round_favicon(self):
        import time
        from PIL import Image
        from bot.utils.web_logo import build_favicons
        d = make_temp_dir()
        ico = lambda: Image.open(os.path.join(d, "favicon-32x32.png")).convert("RGBA")
        self.assertFalse(build_favicons(d))  # логотипа нет — иконку не трогаем
        # квадратный логотип — круглая иконка
        Image.new("RGB", (300, 300), (200, 30, 30)).save(os.path.join(d, "logo.png"))
        self.assertTrue(build_favicons(d))
        self.assertEqual(ico().getpixel((0, 0))[3], 0)      # угол прозрачный
        self.assertEqual(ico().getpixel((16, 16))[3], 255)  # центр непрозрачный
        # вытянутая надпись — вписана целиком, края по ширине не срезаны кругом
        os.remove(os.path.join(d, ".favicon-round2"))
        Image.new("RGB", (600, 150), (30, 30, 200)).save(os.path.join(d, "logo.png"))
        self.assertTrue(build_favicons(d, force=True))
        self.assertGreater(ico().getpixel((3, 16))[3], 200)   # левый край надписи на месте (круг его срезал бы)
        # своя иконка админа: при запуске не трогаем, при загрузке логотипа в боте — пересобираем
        e = make_temp_dir()
        Image.new("RGB", (300, 300), (0, 200, 0)).save(os.path.join(e, "logo.png"))
        own = os.path.join(e, "favicon.ico")
        Image.new("RGB", (32, 32), (1, 2, 3)).save(own, format="ICO")
        old = time.time() - 86400
        os.utime(own, (old, old))
        before = open(own, "rb").read()
        self.assertTrue(build_favicons(e))
        self.assertEqual(open(own, "rb").read(), before)
        self.assertTrue(build_favicons(e, force=True))
        self.assertNotEqual(open(own, "rb").read(), before)

    def test_web_logo_is_small_and_rebuilt_only_when_source_newer(self):
        import tempfile
        from PIL import Image
        from bot.utils.web_logo import build_web_logo

        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(build_web_logo(d))  # логотипа нет — ничего не создаём
            Image.effect_noise((512, 512), 80).convert("RGBA").save(os.path.join(d, "logo.png"))
            self.assertTrue(build_web_logo(d))
            out = os.path.join(d, "logo-web.png")
            with Image.open(out) as im:
                self.assertLessEqual(max(im.size), 256)
            self.assertLess(os.path.getsize(out), os.path.getsize(os.path.join(d, "logo.png")))
            m = os.path.getmtime(out)
            self.assertTrue(build_web_logo(d))
            self.assertEqual(os.path.getmtime(out), m)  # свежая копия не пересоздаётся


class WebAuthAndLimiterTests(unittest.TestCase):
    TOKEN = "123456:TEST-TOKEN"

    def _signed(self, uid, age_seconds=0, token=None):
        import hashlib, hmac, time, urllib.parse
        fields = {"auth_date": str(int(time.time()) - age_seconds),
                  "user": json.dumps({"id": uid, "first_name": "T"}, separators=(",", ":"))}
        check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        secret = hmac.new(b"WebAppData", (token or self.TOKEN).encode(), hashlib.sha256).digest()
        fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        return urllib.parse.urlencode(fields)

    def test_init_data_accepts_only_fresh_correctly_signed(self):
        from bot.webapp.server import _validate_init_data as v
        self.assertEqual(v(self._signed(42), self.TOKEN), 42)
        self.assertIsNone(v(self._signed(42, token="1:OTHER"), self.TOKEN))        # подпись чужим токеном
        self.assertIsNone(v(self._signed(42).replace("%22id%22%3A42", "%22id%22%3A43"), self.TOKEN))  # подмена id
        self.assertIsNone(v(self._signed(42, age_seconds=3 * 86400), self.TOKEN))  # старше 48 часов

    def test_rate_limiter_counts_window_and_forgets_empty_keys(self):
        from bot.webapp import ratelimit as rl
        rl._BUCKETS.clear()
        for _ in range(3):
            self.assertTrue(rl.rl_allowed("t:1", 3, 60))
            rl.rl_record("t:1")
        self.assertFalse(rl.rl_allowed("t:1", 3, 60))
        self.assertTrue(rl.rl_allowed("t:2", 3, 60))      # другой ключ не затронут
        self.assertTrue(rl.rl_allowed("t:1", 3, 0.0))     # окно прошло — записи не считаются
        self.assertNotIn("t:1", rl._BUCKETS)              # и пустой ключ удалён, не копится

    def test_rate_limiter_cleanup_keeps_entries_needed_by_day_windows(self):
        import time
        from bot.webapp import ratelimit as rl
        rl._BUCKETS.clear()
        rl._BUCKETS["day:1"] = [time.time() - 7200]                  # 2 часа назад, окно — сутки
        for i in range(rl._MAX_KEYS + 1):
            rl._BUCKETS[f"x:{i}"] = []
        rl.rl_allowed("probe", 1, 60)                                  # запускает общую чистку
        self.assertIn("day:1", rl._BUCKETS)                            # суточный лимит не потерян


class EmailLoginTests(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        from bot.webapp import ratelimit
        run_migrations()
        st.set_site_auth_method_enabled("email", True)
        ratelimit._BUCKETS.clear()
        with get_db() as conn:
            conn.execute("DELETE FROM email_login_codes")
            conn.execute("DELETE FROM site_accounts WHERE provider = 'email' OR provider_user_id = 'g-email-test'")
        self.sent = []
        env = mock.patch.dict(os.environ, {
            "SMTP_HOST": "smtp.example.com", "SMTP_USER": "u", "SMTP_PASSWORD": "p", "SMTP_FROM": "noreply@example.com",
        })
        env.start()
        self.addCleanup(env.stop)
        self.real_send = __import__("bot.services.email_sender", fromlist=["x"]).send_login_code
        sender = mock.patch("bot.services.email_sender.send_login_code", lambda to, code, brand: self.sent.append((to, code)))
        sender.start()
        self.addCleanup(sender.stop)

    def _post(self, handler, body, ip="203.0.113.7"):
        import asyncio
        from aiohttp.test_utils import make_mocked_request

        async def run():
            req = make_mocked_request("POST", "/", headers={"X-Forwarded-For": ip, "Content-Type": "application/json"})
            req._read_bytes = json.dumps(body).encode()
            return await handler(req)
        return asyncio.run(run())

    def _start(self, email="Ivan@Example.com", ip="203.0.113.7"):
        from bot.webapp import server as sv
        return self._post(sv.handle_public_account_email_start, {"email": email}, ip)

    def _verify(self, code, **extra):
        from bot.webapp import server as sv
        return self._post(sv.handle_public_account_email_verify, {"email": "ivan@example.com", "code": code, **extra})

    def test_normalize_email(self):
        from bot.services.email_sender import normalize_email as n
        self.assertEqual(n("  Ivan@Example.COM "), "ivan@example.com")
        for bad in ("", "ivan", "a@b", "a b@example.com", "a@example.com\nBcc: x@example.com", "иван@example.com", None, 5, ["a"]):
            self.assertIsNone(n(bad), bad)

    def test_web_login_sets_session_and_burns_code(self):
        from bot.webapp import server as sv
        self.assertEqual(self._start().status, 200)
        to, code = self.sent[-1]
        self.assertEqual(to, "ivan@example.com")
        self.assertRegex(code, r"^\d{6}$")
        resp = self._verify(code)
        body = json.loads(resp.text)
        self.assertTrue(body["ok"])
        self.assertEqual(body.get("account_type"), "email")
        with get_db() as conn:
            row = conn.execute("SELECT * FROM site_accounts WHERE provider = 'email'").fetchone()
        self.assertEqual((row["provider_user_id"], row["email"]), ("ivan@example.com", "ivan@example.com"))
        self.assertEqual(sv._verify_session(resp.cookies["site_session"].value), row["id"])
        self.assertEqual(self._verify(code).status, 400)  # код одноразовый

    def test_same_email_on_oauth_account_is_used(self):
        """Почта — контакт, как номер: вход по ней открывает существующий аккаунт
        (с подпиской), а не заводит рядом пустой."""
        from database.requests import get_or_create_site_account
        from bot.webapp import server as sv
        google = get_or_create_site_account("google", "g-email-test", email="ivan@example.com")
        self._start()
        resp = self._verify(self.sent[-1][1])
        self.assertEqual(sv._verify_session(resp.cookies["site_session"].value), google["id"])
        with get_db() as conn:
            created = conn.execute(
                "SELECT COUNT(*) FROM site_accounts WHERE provider = 'email'"
            ).fetchone()[0]
        self.assertEqual(created, 0, "второй аккаунт на тот же адрес не нужен")

    def test_app_client_gets_exchange_code_with_pkce(self):
        import base64, hashlib
        from bot.webapp import server as sv
        verifier = "v" * 43
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        self._start()
        code = self.sent[-1][1]
        self.assertEqual(self._verify(code, client="app").status, 400)  # без PKCE код не тратится
        resp = self._verify(code, client="app", code_challenge=challenge)
        self.assertNotIn("site_session", resp.cookies)
        exchange_code = json.loads(resp.text)["exchange_code"]
        handler = sv.handle_public_account_oauth_exchange
        self.assertEqual(self._post(handler, {"code": exchange_code, "code_verifier": "x" * 43}).status, 400)
        exchanged = self._post(handler, {"code": exchange_code, "code_verifier": verifier})
        self.assertEqual(json.loads(exchanged.text), {"ok": True})
        self.assertIn("site_session", exchanged.cookies)

    def test_code_dies_after_five_wrong_attempts_and_on_expiry(self):
        from database.requests import consume_email_login_code, create_email_login_code
        code = create_email_login_code("a@example.com")
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(5):
            self.assertFalse(consume_email_login_code("a@example.com", wrong))
        self.assertFalse(consume_email_login_code("a@example.com", code))
        code = create_email_login_code("a@example.com", ttl_minutes=-1)
        self.assertFalse(consume_email_login_code("a@example.com", code))

    def test_new_code_replaces_previous(self):
        from database.requests import consume_email_login_code, create_email_login_code
        old = create_email_login_code("a@example.com")
        new = create_email_login_code("a@example.com")
        if old != new:
            self.assertFalse(consume_email_login_code("a@example.com", old))
        self.assertTrue(consume_email_login_code("a@example.com", new))

    def test_rate_limits_by_address_and_ip(self):
        statuses = [self._start(ip=f"203.0.113.{i}").status for i in range(4)]
        self.assertEqual(statuses, [200, 200, 200, 429])     # одна почта с разных IP
        self.assertEqual(len(self.sent), 3)
        statuses = [self._start(f"user{i}@example.com", ip="203.0.113.99").status for i in range(11)]
        self.assertEqual(statuses, [200] * 10 + [429])       # один IP на разные почты
        for _ in range(10):
            self._verify("bad")
        self.assertEqual(self._verify("bad").status, 429)    # подбор кодов с одного IP

    def test_disabled_without_smtp_or_by_admin(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {"SMTP_HOST": ""}):
            self.assertEqual(self._start().status, 503)
        st.set_site_auth_method_enabled("email", False)
        self.addCleanup(st.set_site_auth_method_enabled, "email", True)
        self.assertEqual(self._start().status, 503)
        self.assertEqual(self.sent, [])

    def test_send_failure_is_reported(self):
        from unittest import mock
        with mock.patch("bot.services.email_sender.send_login_code", side_effect=OSError("down")):
            self.assertEqual(self._start().status, 502)

    def test_smtp_message_and_tls_choice(self):
        from unittest import mock
        from bot.services import email_sender as es
        with mock.patch.object(es.smtplib, "SMTP_SSL") as ssl_cls, mock.patch.object(es.smtplib, "SMTP") as plain_cls:
            self.real_send("a@example.com", "123456", "Бренд")
            ssl_cls.assert_called_once()
            plain_cls.assert_not_called()
            smtp = ssl_cls.return_value
            smtp.login.assert_called_once_with("u", "p")
            msg = smtp.send_message.call_args[0][0]
            self.assertEqual(msg["To"], "a@example.com")
            self.assertIn("123456", msg.get_body(preferencelist=("plain",)).get_content())
            self.assertIn("123456", msg.get_body(preferencelist=("html",)).get_content())
            with mock.patch.dict(os.environ, {"SMTP_PORT": "587"}):
                self.real_send("a@example.com", "123456", "Бренд")
            plain_cls.return_value.starttls.assert_called_once()


class CustomWebhookAmountTests(unittest.TestCase):
    def _run(self, webhook_result, order):
        import asyncio
        from unittest import mock
        import bot.services.custom_payments as cp

        done = []

        async def fake_complete(order_id, **kw):
            done.append(order_id)
            return {"ok": True, "processed_now": True}

        async def fake_handler(provider_id, ctx):
            return webhook_result

        with mock.patch.object(cp, "get_payment_provider", lambda pid: mock.Mock(provider_id="p")), \
                mock.patch.object(cp, "handle_payment_webhook", fake_handler), \
                mock.patch.object(cp, "_find_provider_order_for_webhook", lambda *a: {"order_id": "O1", "provider_id": "p"}), \
                mock.patch.object(cp, "find_order_by_order_id", lambda oid: order), \
                mock.patch.object(cp, "update_payment_provider_order_status", lambda *a, **k: True), \
                mock.patch.object(cp, "update_payment_auto_check", lambda *a, **k: True), \
                mock.patch.object(cp, "complete_custom_payment_order", fake_complete):
            result = asyncio.run(cp.process_custom_payment_webhook("p", {}))
        return result, done

    def test_underpaid_order_is_not_completed(self):
        res, done = self._run({"ignored": False, "status": "succeeded", "amount_cents": 5000}, {"final_amount_cents": 10000})
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "amount_mismatch")
        self.assertEqual(done, [])

    def test_full_or_missing_amount_is_completed(self):
        for amount in (10000, 12000, None):  # ровно, с переплатой и без суммы (старые расширения)
            res, done = self._run({"ignored": False, "status": "succeeded", "amount_cents": amount}, {"final_amount_cents": 10000})
            self.assertTrue(res["ok"], amount)
            self.assertEqual(done, ["O1"], amount)

    def test_webhook_rejects_non_integer_amount(self):
        from bot.utils.payment_provider_registry import _normalize_webhook_result as n
        self.assertEqual(n({"status": "succeeded", "order_id": "O1", "amount_cents": 500})["amount_cents"], 500)
        for bad in ("500", 5.5, -1, True):
            with self.assertRaises(ValueError):
                n({"status": "succeeded", "order_id": "O1", "amount_cents": bad})


class AutoRenewSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_due_keys_are_only_enabled_unbanned_and_expiring_within_a_day(self):
        from database.db_keys import get_keys_due_for_auto_renewal
        with get_db() as c:
            tid = c.execute("INSERT INTO tariffs (name, duration_days, price_cents, price_stars, price_rub) "
                            "VALUES ('AR', 30, 100, 1, 100)").lastrowid
            ids = {}
            for name, tg, banned, auto, when in (
                    ("soon", 9101, 0, 1, "+2 hours"),       # подходит
                    ("expired", 9102, 0, 1, "-3 days"),     # уже истёк, но не обработан — подходит
                    ("far", 9103, 0, 1, "+5 days"),         # ещё рано
                    ("off", 9104, 0, 0, "+2 hours"),        # автопродление выключено
                    ("banned", 9105, 1, 1, "+2 hours")):    # клиент заблокирован
                uid = c.execute("INSERT INTO users (telegram_id, is_banned) VALUES (?, ?)", (tg, banned)).lastrowid
                ids[name] = c.execute(
                    "INSERT INTO vpn_keys (user_id, tariff_id, expires_at, auto_renew) "
                    "VALUES (?, ?, datetime('now', ?), ?)", (uid, tid, when, auto)).lastrowid
        due = {k["id"] for k in get_keys_due_for_auto_renewal(hours=24)}
        self.assertIn(ids["soon"], due)
        self.assertIn(ids["expired"], due)
        for name in ("far", "off", "banned"):
            self.assertNotIn(ids[name], due, name)


class DomainProvisionFallbackTests(unittest.TestCase):
    def _run(self, cf_result):
        import asyncio
        from bot.services import domain_provisioning as dp

        async def fake_ip():
            return "203.0.113.5"

        async def fake_cf(token, domain, ip):
            return cf_result

        async def fake_wait(domain, ip, timeout=240, interval=5):
            return False  # дальше DNS не идём: проверяем только развилку

        saved = (dp.get_server_public_ip, dp.cloudflare_create_or_update_a_record, dp.wait_for_dns_propagation)
        dp.get_server_public_ip, dp.cloudflare_create_or_update_a_record, dp.wait_for_dns_propagation = fake_ip, fake_cf, fake_wait
        try:
            async def collect():
                return [s async for s in dp._provision_backup_domain_impl("shop.example.com", "tok", 1)]
            return asyncio.run(collect())
        finally:
            dp.get_server_public_ip, dp.cloudflare_create_or_update_a_record, dp.wait_for_dns_propagation = saved

    def test_zone_not_found_falls_back_to_manual_record(self):
        from bot.services.domain_provisioning import ZONE_NOT_FOUND_PREFIX
        steps = self._run((False, ZONE_NOT_FOUND_PREFIX + " для домена shop.example.com"))
        self.assertTrue(any("Значение: 203.0.113.5" in s for s in steps))
        self.assertTrue(any("Проверяю распространение DNS" in s for s in steps))

    def test_token_error_still_stops(self):
        steps = self._run((False, "Cloudflare отклонил запрос (проверьте токен): bad"))
        self.assertFalse(any("Проверяю распространение DNS" in s for s in steps))
        self.assertTrue(steps[-1].startswith("❌"))


class TuicFallbackTests(unittest.TestCase):
    CLASH = """
proxies:
- alpn:
  - h3
  congestion-controller: bbr
  name: "Gaming & Calls FI"
  password: pw-1
  port: 19817
  reduce-rtt: true
  server: a.example.com
  type: tuic
  udp-relay-mode: native
  uuid: 11111111-1111-1111-1111-111111111111
- alpn:
  - h3
  congestion-controller: bbr
  name: Gaming DE
  password: p:w@2
  port: 10411
  server: b.example.com
  sni: sni.example.com
  type: tuic
  udp-relay-mode: native
  uuid: 22222222-2222-2222-2222-222222222222
- name: vless-one
  type: vless
  server: c.example.com
  port: 443
"""

    def test_links_from_clash(self):
        from bot.services.tuic_fallback import tuic_links_from_clash
        from bot.utils.inbound_links import parse_inbound_link
        links = tuic_links_from_clash(self.CLASH)
        self.assertEqual(len(links), 2)
        first = parse_inbound_link(links[0])
        self.assertEqual((first["protocol"], first["host"], first["port"]), ("tuic", "a.example.com", 19817))
        self.assertEqual(first["name"], "Gaming & Calls FI")
        self.assertIn("sni=a.example.com", links[0])   # sni нет в записи → домен сервера
        self.assertIn("sni=sni.example.com", links[1])
        self.assertIn("p%3Aw%402", links[1])           # спецсимволы пароля экранированы
        self.assertEqual(tuic_links_from_clash("не yaml: [ "), [])

    def test_merge_adds_only_when_missing(self):
        import asyncio
        import base64
        from bot.services import tuic_fallback as fb

        calls = []

        async def fake_fetch(client, sub_id, headers=None):
            calls.append(sub_id)
            return ["tuic://u:p@h.example.com:1?alpn=h3#n"]

        class FakeClient:
            server_id = 1

        saved = fb.fetch_tuic_links
        fb.fetch_tuic_links = fake_fetch
        try:
            without = "vless://x@h.example.com:443#a\n\nvpn://abc"
            out = asyncio.run(fb.add_missing_tuic_text(without, FakeClient(), "s1"))
            self.assertIn("tuic://u:p@h.example.com:1", out)
            self.assertNotIn("\n\n", out)
            already = "vless://x@h.example.com:443#a\ntuic://u:p@h.example.com:2#b"
            self.assertEqual(asyncio.run(fb.add_missing_tuic_text(already, FakeClient(), "s2")), already)
            self.assertEqual(calls, ["s1"])  # при наличии tuic:// панель не дёргаем
        finally:
            fb.fetch_tuic_links = saved


class FailoverTests(unittest.TestCase):
    def test_backup_used_only_when_down_and_backup_ok(self):
        from unittest import mock
        from bot.services import failover
        store = {}
        with mock.patch.object(failover, "get_setting", lambda k, d=None: store.get(k, d)), \
             mock.patch.object(failover, "set_setting", lambda k, v: store.__setitem__(k, v)), \
             mock.patch("database.db_servers.get_server_by_id", lambda i: {"id": i, "is_active": 1}):
            self.assertIsNone(failover.active_backup_for(1))
            failover.set_backup(1, 2)
            self.assertIsNone(failover.active_backup_for(1))       # резерв есть, узел работает
            failover.set_down(1, True)
            self.assertEqual(failover.active_backup_for(1), 2)
            failover.set_backup(1, 1)
            self.assertIsNone(failover.active_backup_for(1))       # сам себе резерв нельзя
            failover.set_backup(1, 2)
            failover.set_down(2, True)
            self.assertIsNone(failover.active_backup_for(1))       # резерв тоже недоступен
            failover.set_down(1, False)
            self.assertFalse(failover.is_down(1))


class NodeFailoverTests(unittest.IsolatedAsyncioTestCase):
    def _client(self, store, corrupt=False):
        class C:
            async def _request(self, method, path, data=None, **kw):
                if method == "GET":
                    return {"obj": [dict(i) for i in store]}
                ib = next(i for i in store if i["id"] == int(path.rsplit("/", 1)[1]))
                ib.update(data)
                if corrupt:
                    ib["port"] = 1
                return {}
        return C()

    async def _run(self, exclude, store, corrupt=False, saved=None):
        from unittest import mock
        from bot.services import node_failover as nf
        mem = {} if saved is None else saved
        client = self._client(store, corrupt)

        async def get_client(_):
            return client
        with mock.patch.object(nf, "get_setting", lambda k, d=None: mem.get(k, d)), \
             mock.patch.object(nf, "set_setting", lambda k, v: mem.__setitem__(k, v)), \
             mock.patch("bot.services.vpn_api.get_client", get_client):
            return await nf.set_node_excluded(1, 4, exclude), mem

    def _store(self):
        base = {"port": 10, "protocol": "vless", "remark": "x", "settings": "{}", "streamSettings": "{}",
                "sniffing": "{}", "listen": "", "tag": "t", "total": 0, "expiryTime": 0, "up": 5, "down": 6}
        return [dict(base, id=1, nodeId=4, enable=True, excludeFromSub=False),
                dict(base, id=2, nodeId=4, enable=False, excludeFromSub=False),   # выключен вручную
                dict(base, id=3, nodeId=7, enable=True, excludeFromSub=False)]    # другая нода

    async def test_only_enabled_inbounds_of_node_and_restore(self):
        store = self._store()
        (n, err), mem = await self._run(True, store)
        self.assertEqual((n, err), (1, ""))
        self.assertEqual([i["excludeFromSub"] for i in store], [True, False, False])
        self.assertEqual(store[0]["up"], 5)  # счётчики трафика не сброшены
        (n, err), mem = await self._run(False, store, saved=mem)
        self.assertEqual((n, err), (1, ""))
        self.assertEqual([i["excludeFromSub"] for i in store], [False, False, False])

    async def test_rollback_when_panel_changes_other_fields(self):
        store = self._store()
        (n, err), _ = await self._run(True, store, corrupt=True)
        self.assertEqual(n, 0)
        self.assertIn("изменились поля", err)


class ParkedNodeMonitoringTests(unittest.TestCase):
    def test_parked_node_is_not_a_problem(self):
        from bot.services import admin_monitoring as am
        node = am._normalize_node({"id": 4, "name": "N", "status": "offline", "enable": True})
        self.assertTrue(node["problem"])
        node.update(parked=True, problem=False, severity=0)
        self.assertIsNone(am._node_problem_line({"name": "S"}, node))
        self.assertEqual(am._node_icon(node), "🚧")
        self.assertIn("в ремонте", am._format_node_line(node, "└"))


class RepairSkipTests(unittest.TestCase):
    def test_repair_icon_gives_no_alerts(self):
        from bot.services import health_alerts as ha
        state = {}
        for _ in range(ha.FAIL_THRESHOLD + 2):
            ev = ha.evaluate([("🚧", "Панель X", "в ремонте")], state, 1000.0)
            self.assertEqual(ev, [])
        self.assertNotIn("Панель X", state)


class BlockCheckTests(unittest.TestCase):
    SSE = (
        'event:started\ndata:{"online_probes":3,"target":"192.0.2.1"}\n\n:\n'
        'event:result\ndata:{"region":"Москва","verdicts":["tspu_block"]}\n\n'
        'event:result\ndata:{"region":"Москва","verdicts":["tspu_block"]}\n\n'
        'event:result\ndata:{"region":"Пермский край","verdicts":["uncertain"]}\n\n'
        'event:result\ndata:{"region":"Тюмень","verdicts":["ok"]}\n\n'
        'event:done\ndata:{"status":"done"}\n\n'
    )

    def test_parse_and_summary(self):
        from bot.services import block_check as bc
        res = bc.summarize(bc.parse_sse(self.SSE))
        self.assertEqual((res["total"], res["blocked"], res["uncertain"], res["ok"]), (4, 2, 1, 1))
        self.assertEqual(res["regions"], ["Москва"])
        icon, text = bc.verdict_line(res)
        self.assertEqual(icon, "🔴")
        self.assertIn("2 из 4", text)

    def test_clean_cdn_and_error(self):
        from bot.services import block_check as bc
        clean = bc.summarize(bc.parse_sse('event:result\ndata:{"verdicts":["ok"]}\n\n'))
        self.assertEqual(bc.verdict_line(clean)[0], "🟢")
        self.assertEqual(bc.verdict_line(dict(clean, cdn=True))[0], "⚪")
        self.assertEqual(bc.verdict_line({"error": "x"})[0], "⚪")


class BlockDiagnosticsTests(unittest.TestCase):
    def test_lines_from_cache_without_network(self):
        import time
        from unittest import mock
        from bot.services import block_check as bc
        with mock.patch.object(bc, "licensed", lambda: True), mock.patch.object(bc, "auto_enabled", lambda: True), \
             mock.patch.dict(bc._sched, {"ts": time.time() - 125, "checks": [("🔴", "Блокировка: Узел <A>", "заблокирован в 25 из 35 регионов")]}):
            text = "\n".join(bc.diagnostics_lines())
        self.assertIn("🔴 Узел &lt;A&gt;: заблокирован в 25 из 35", text)
        self.assertIn("Проверено 2 мин назад", text)
        with mock.patch.object(bc, "licensed", lambda: False):
            self.assertEqual(bc.diagnostics_lines(), [])


class ButtonIconsTest(unittest.TestCase):
    def test_style_markup(self):
        from aiogram.types import InlineKeyboardButton as B, InlineKeyboardMarkup as M
        from bot.services import button_icons as bi
        m = M(inline_keyboard=[[B(text='🔑 Мои ключи', callback_data='a'), B(text='🟢 Вкл', callback_data='b')],
                               [B(text='🌐 Кабинет', url='https://example.com'), B(text='Без', callback_data='c')]])
        out = bi.style_markup(m, {'🔑': '111', '🌐': '222'})
        r = out.inline_keyboard
        self.assertEqual((r[0][0].text, r[0][0].icon_custom_emoji_id), ('Мои ключи', '111'))
        self.assertEqual(r[0][1].text, '🟢 Вкл')
        self.assertEqual(r[1][0].icon_custom_emoji_id, '222')
        self.assertIs(bi.style_markup(m, {}), m)
        self.assertEqual(bi.parse_pack_name('https://t.me/addemoji/Ab_1'), 'Ab_1')

    def test_coverage(self):
        from bot.services import button_icons as bi
        self.assertTrue(all("\ufe0f" not in e for e in bi.MENU_EMOJI))
        have, missing = bi.coverage({"🔑": "1", "⬅": "2"})
        # 2 точных («🔑», «⬅») + 2 по алиасам: «🔐»→«🔑», «↩»→«⬅»
        self.assertEqual(have, 4)
        self.assertNotIn("🔑", missing)


class RollbackTest(unittest.TestCase):
    def test_points_and_db_backups(self):
        import os, sqlite3, tempfile
        from bot.services import rollback as rb
        old = (rb.BACKUP_DIR, rb.POINTS_FILE)
        with tempfile.TemporaryDirectory() as d:
            rb.BACKUP_DIR, rb.POINTS_FILE = d, os.path.join(d, "p.json")
            try:
                for c in ("a1", "b2", "c3", "d4", "a1"):
                    rb.remember(c)
                rb.remember(None)
                self.assertEqual([p["commit"] for p in rb._read_points()], ["a1", "d4", "c3"])
                day = os.path.join(d, "2026-01-01"); os.makedirs(day)
                good = os.path.join(day, "vpn_bot.db")
                con = sqlite3.connect(good); con.execute("create table users(id int)"); con.commit(); con.close()
                bad = os.path.join(d, "x__database__vpn_bot.db")
                con = sqlite3.connect(bad); con.execute("create table t(id int)"); con.commit(); con.close()
                self.assertTrue(rb.check_db_file(good)[0])
                self.assertFalse(rb.check_db_file(bad)[0])
                with open(os.path.join(d, "junk__database__vpn_bot.db"), "wb") as f:
                    f.write(b"not a db")
                self.assertFalse(rb.check_db_file(os.path.join(d, "junk__database__vpn_bot.db"))[0])
                self.assertEqual(len(rb.list_db_backups()), 3)
                self.assertEqual(rb.restore_db("nope")[0], False)
                self.assertEqual(rb.rollback_code("not-in-list")[0], False)
            finally:
                rb.BACKUP_DIR, rb.POINTS_FILE = old


class LapsedCouponsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_candidates_and_no_repeat(self):
        from bot.services import lapsed_coupons as lc
        with get_db() as c:
            ids = {}
            for tg, days in ((9801, 10), (9802, 2), (9803, 200)):
                c.execute("INSERT INTO users (telegram_id, username) VALUES (?, ?)", (tg, f"lp{tg}"))
                uid = c.execute("SELECT id FROM users WHERE telegram_id = ?", (tg,)).fetchone()["id"]
                ids[tg] = uid
                c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', ?))",
                          (uid, f"-{days} days"))
        got = {x["telegram_id"] for x in lc.find_candidates()}
        self.assertIn(9801, got)          # ушёл 10 дней назад
        self.assertNotIn(9802, got)       # ушёл 2 дня назад — рано
        self.assertNotIn(9803, got)       # ушёл давно
        cand = next(x for x in lc.find_candidates() if x["telegram_id"] == 9801)
        lc.set_enabled(True)
        self.assertTrue(lc.is_enabled())
        lc.set_enabled(False)
        self.assertFalse(lc.is_enabled())
        self.assertIsNotNone(lc.issue_coupon(cand["user_id"], cand["source"]))
        self.assertNotIn(9801, {x["telegram_id"] for x in lc.find_candidates()})  # повторов нет


class UsersListFiltersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_trial_and_banned_filters(self):
        from database.db_users import get_all_users_paginated
        with get_db() as c:
            c.execute("INSERT INTO users (telegram_id, username, used_trial, is_banned) VALUES (9901, 'tr', 1, 0)")
            c.execute("INSERT INTO users (telegram_id, username, used_trial, is_banned) VALUES (9902, 'bn', 0, 1)")
        trial = {u["telegram_id"] for u in get_all_users_paginated(0, 50, "used_trial")[0]}
        banned = {u["telegram_id"] for u in get_all_users_paginated(0, 50, "banned")[0]}
        allu = {u["telegram_id"] for u in get_all_users_paginated(0, 50, "all")[0]}
        self.assertIn(9901, trial)
        self.assertNotIn(9902, trial)
        self.assertIn(9902, banned)
        self.assertNotIn(9902, allu)


class UpdateNoticeTest(unittest.TestCase):
    def test_update_log_fits_telegram_limit(self):
        from bot.utils import git_utils as g
        orig = (g.get_pending_commits_list, g.run_git_command)
        g.get_pending_commits_list = lambda: (True, [{"hash": "a", "message": "m"}] * 10)
        g.run_git_command = lambda args, timeout=30: (True, "abc " + "я<&" * 3000)
        try:
            ok, behind, text, *_ = g.check_for_updates()
        finally:
            g.get_pending_commits_list, g.run_git_command = orig
        self.assertTrue(ok)
        self.assertEqual(behind, 10)
        self.assertLess(len(f"📦 <b>Доступно обновление!</b>\n\n{text}"), 4096)
        self.assertTrue(text.endswith("</pre>"))
        self.assertNotIn("&am</pre>", text)


class UpdateStashConflictRecoveryTest(unittest.TestCase):
    """Обновление не застревает, если локальные правки не удалось вернуть из stash."""

    def test_conflict_keeps_stash_but_finishes_update(self):
        from unittest.mock import patch
        from bot.utils import git_utils as g

        calls = []

        def fake_git(args, timeout=30):
            calls.append(list(args))
            if args[:2] == ['status', '--porcelain']:
                return True, ' M bot/webapp/server.py'
            if args[0] == 'stash' and args[1] == 'push':
                return True, 'Saved working directory'
            if args[0] == 'stash' and args[1] == 'pop':
                return False, 'Auto-merging bot/webapp/server.py\nCONFLICT (content): Merge conflict'
            if args[:2] == ['diff', '--name-only']:
                return True, 'bot/webapp/server.py'
            if args[0] == 'reset':
                return True, 'HEAD is now at abc123'
            if args[0] == 'fetch':
                return True, ''
            if args[:2] == ['rev-parse', '--short']:
                return True, 'abc12'
            if args[:2] == ['branch', '--show-current']:
                return True, 'main'
            if args[0] == 'log':
                return True, 'abc123 Версия 1.558: тест'
            return True, ''

        with patch.object(g, 'run_git_command', side_effect=fake_git), \
                patch.object(g, '_validate_pulled_code', return_value=(True, '')), \
                patch.object(g, '_remember_point'):
            ok, message = g.pull_updates()

        self.assertTrue(ok)
        self.assertIn('Обновление успешно', message)
        self.assertIn('git stash', message)
        self.assertIn('bot/webapp/server.py', message)
        # после конфликта рабочую копию вернули к origin (второй reset --hard),
        # а не оставили репозиторий с неразрешёнными конфликтами
        resets = [c for c in calls if c[0] == 'reset' and c[1] == '--hard']
        self.assertEqual(len(resets), 2)
        self.assertEqual(resets[1][2], 'origin/main')


class LicenseInstallTest(unittest.IsolatedAsyncioTestCase):
    """В лицензии видно, чей это бот и работает ли он прямо сейчас."""

    async def test_report_shows_who_installed(self):
        from unittest.mock import AsyncMock, MagicMock, patch
        from bot.services import license_report as lr
        from database.db_licenses import create_partner_license, list_activations, register_activation

        run_migrations()
        key = create_partner_license("tg4242 (пробный)", set(), 30)
        lic = {"license_key": key, "partner_name": "tg4242 (пробный)"}
        self.assertTrue(lr.license_list_title(lic, []).startswith("⚪ tg4242"))
        self.assertIn("Не установлена", lr.format_install_block(lic, []))

        register_activation(key, "inst-12345678", "203.0.113.5")
        bot = MagicMock()
        bot.get_me = AsyncMock(return_value=MagicMock(username="partner_vpn_bot", full_name="Партнёр <VPN>"))
        with get_db() as c:
            c.execute("INSERT OR IGNORE INTO users (telegram_id, username) VALUES (4242, 'owner_nick')")
        with patch("bot.utils.runtime_state.get_bot_instance", return_value=bot), patch("config.ADMIN_IDS", [4242]):
            info = await lr.build_install_info()
        self.assertEqual(info["bot_username"], "partner_vpn_bot")
        self.assertEqual(info["owner_name"], "owner_nick")
        self.assertGreaterEqual(info["clients"], 1)

        self.assertTrue(lr.record_report(key, "inst-12345678", "", "", "1.540", info=info))
        acts = list_activations(key)
        title = lr.license_list_title(lic, acts)
        self.assertIn("🟢 @partner_vpn_bot (пробный)", title)
        lic["install_no"] = 7
        self.assertTrue(lr.license_list_title(lic, acts).startswith("№7 🟢"))
        self.assertIn("Установка №7", lr.format_install_block(lic, acts))
        card = lr.format_install_block(lic, acts)
        self.assertIn("🟢 <b>Работает</b>", card)
        self.assertIn("Партнёр &lt;VPN&gt;", card)  # имя бота партнёра не ломает разметку
        self.assertIn("tg://user?id=4242", card)

        # отчёт старой версии без новых полей ничего не стирает
        lr.record_report(key, "inst-12345678", "", "", "1.500")
        self.assertEqual(list_activations(key)[0]["bot_username"], "partner_vpn_bot")

        lr.record_report(key, "inst-12345678", "", "", "", info={"bot_username": "bad name!", "clients": -5})
        self.assertEqual(list_activations(key)[0]["bot_username"], "partner_vpn_bot")

        with get_db() as c:
            c.execute("UPDATE license_activations SET last_seen = datetime('now', '-3 days') WHERE license_key = ?", (key,))
        self.assertIn("🔴", lr.license_list_title(lic, list_activations(key)))

        self.assertFalse(lr.record_report(key, "unknown-inst", "", info=info))  # чужая установка не записывается


class ClientAppScreenTest(unittest.TestCase):
    """Раздел приложения есть только там, где оно настроено, и не шлёт код на сервер."""

    def test_only_with_own_app_and_code_after_hash(self):
        from unittest.mock import patch
        from bot.handlers.user import client_app as ca

        with patch("database.requests.get_effective_webapp_url", return_value="https://example.com/"):
            with patch("database.requests.get_effective_own_app_url", return_value=""):
                self.assertIsNone(ca.app_site_url())
            with patch("database.requests.get_effective_own_app_url", return_value="https://example.com/x"):
                self.assertEqual(ca.app_site_url(), "https://example.com")

        text, kb = ca.app_screen("https://example.com", "ABCD-EFGH")
        self.assertIn("<code>ABCD-EFGH</code>", text)
        # куда этот код вводить: Android, Windows, кабинет на сайте; TV — по QR
        for where in ("Где работает код", "Android — ", "Windows — ", "Сайт — ", "Android TV — "):
            self.assertIn(where, text)
        self.assertIn("на каждое устройство берите новый", text)
        urls = [b.url for row in kb.inline_keyboard for b in row if b.url]
        self.assertEqual(urls, ["https://example.com/app", "https://example.com/app/login#ABCD-EFGH"])


class LicenseNumberTest(unittest.TestCase):
    """Номер даётся один раз при первой установке и не меняется."""

    def test_number_follows_first_install(self):
        from database.db_licenses import (
            create_partner_license, list_partner_licenses, register_activation, reset_activations,
        )

        run_migrations()

        def number(key):
            return next(l["install_no"] for l in list_partner_licenses() if l["license_key"] == key)

        first, second, unused = (create_partner_license(n, set(), 30) for n in ("A", "B", "C"))
        register_activation(second, "legacy-203.0.113.9", "203.0.113.9")
        self.assertIsNone(number(second))  # старая версия бота номер не получает

        register_activation(first, "num-inst-0001", "203.0.113.1")
        one = number(first)
        register_activation(second, "num-inst-0002", "203.0.113.2")
        self.assertEqual(number(second), one + 1)

        register_activation(first, "num-inst-0003", "203.0.113.3")
        reset_activations(first)
        register_activation(first, "num-inst-0004", "203.0.113.4")
        self.assertEqual(number(first), one)

        order = [l["license_key"] for l in list_partner_licenses()]
        self.assertLess(order.index(second), order.index(first))
        self.assertLess(order.index(first), order.index(unused))
        self.assertIsNone(number(unused))


class LicenseExtendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_extended_expiry_matches_extend(self):
        from database.db_licenses import (create_partner_license, get_partner_license,
                                          extended_expiry, extend_partner_license)
        key = create_partner_license("Тест продления", {"ai_assistant"}, 10)
        lic = get_partner_license(key)
        preview = extended_expiry(lic, 90)
        self.assertTrue(extend_partner_license(key, 90))
        self.assertEqual(get_partner_license(key)["expires_at"], preview)
        self.assertGreater(preview, lic["expires_at"])


class PingVpnFlagTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def _call(self, client_ip):
        import asyncio
        from aiohttp.test_utils import make_mocked_request
        from bot.webapp import server as w
        saved = (w._get_telegram_id, w._measure_ping, w._get_known_vpn_server_ips)

        async def fake_ping(host, port, timeout=5.0):
            return 10

        async def fake_ips():
            return {"203.0.113.7"}
        w._get_telegram_id = lambda request: 9555
        w._measure_ping = fake_ping
        w._get_known_vpn_server_ips = fake_ips
        try:
            req = make_mocked_request("GET", "/api/ping", headers={"X-Forwarded-For": client_ip})
            resp = asyncio.run(w.handle_ping(req))
            return json.loads(resp.body)
        finally:
            w._get_telegram_id, w._measure_ping, w._get_known_vpn_server_ips = saved

    def test_vpn_flag(self):
        self.assertTrue(self._call("203.0.113.7")["vpn_active"])
        self.assertFalse(self._call("198.51.100.9")["vpn_active"])


class DirectServersProfileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_adds_without_duplicates(self):
        from unittest import mock
        srvs = [{"is_active": 1, "host": "Vpn.Example.com", "public_ip": "1.2.3.4, 5.6.7.8"},
                {"is_active": 1, "host": "9.9.9.9", "public_ip": ""},
                {"is_active": 0, "host": "off.example.com", "public_ip": "2.2.2.2"}]
        with mock.patch("database.db_servers.get_all_servers", return_value=srvs):
            out = st.add_direct_servers({"DirectIp": ["1.2.3.4"], "DirectSites": []})
        self.assertEqual(out["DirectIp"], ["1.2.3.4", "5.6.7.8", "9.9.9.9"])
        self.assertEqual(out["DirectSites"], ["domain:vpn.example.com"])

    def test_off_by_default(self):
        self.assertFalse(st.get_routing_direct_servers())


class HappInstallToggleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_disabled_gives_no_install_code(self):
        import asyncio
        from unittest import mock
        from bot.services import happ_proxy as hp
        self.assertTrue(st.is_happ_install_enabled())
        st.set_happ_install_enabled(False)
        try:
            with mock.patch.object(hp, "is_configured", return_value=True), \
                 mock.patch.object(hp, "add_install", side_effect=AssertionError("не должен вызываться")):
                self.assertIsNone(asyncio.run(hp.get_or_create_install_code_for_sub("sub123")))
        finally:
            st.set_happ_install_enabled(True)


class StripEmailSuffixTest(unittest.TestCase):
    def test_strip_plain_and_base64(self):
        import base64
        from bot.webapp.server import _strip_email_suffix
        body = b"vless://a@h:1#%F0%9F%87%AB-user_x1\nvless://b@h:2#Name"
        out = _strip_email_suffix(body, ["user_x1"]).decode()
        self.assertIn("#%F0%9F%87%AB", out)
        self.assertNotIn("user_x1", out)
        self.assertTrue(out.endswith("#Name"))
        b64 = base64.b64encode(body)
        self.assertNotIn(b"user_x1", base64.b64decode(_strip_email_suffix(b64, ["user_x1"])))
        self.assertEqual(_strip_email_suffix(body, [None]), body)
        cdn = b"vless://u@de-cdn.example.org:443?type=xhttp#Name%20%F0%9F%87%A9%F0%9F%87%AA-de-cdn.example.org"
        self.assertEqual(_strip_email_suffix(cdn, []).decode().split("#")[1], "Name%20%F0%9F%87%A9%F0%9F%87%AA")
        raw = (b"vpn://AAAA\n"
               b"vless://u@a.example.org:1?type=tcp#VLESS%20TCP-user_x1\n"
               b"vless://u@de-cdn.example.org:443?type=xhttp#WL-de-cdn.example.org-user_x1\n"
               b"tuic://u:p@a.example.org:2#Gaming")
        for payload in (raw, base64.b64encode(raw)):
            res = _strip_email_suffix(payload, ["user_x1", "cdn_user_x1"])
            res = res if res.startswith(b"vpn") else base64.b64decode(res)
            names = [l.rsplit(b"#", 1)[1] for l in res.splitlines() if b"#" in l]
            self.assertEqual(names, [b"VLESS%20TCP", b"WL", b"Gaming"])
        two = b"vless://u@de-cdn.example.org:443?type=xhttp#Name-de-cdn.example.org-user_x1"
        self.assertEqual(_strip_email_suffix(two, ["user_x1"]).decode().split("#")[1], "Name")


class AuditFixesTest(unittest.TestCase):
    """1.450: двойная оплата, лимитер и закрепление сертификата панели."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_complete_order_pays_only_once(self):
        from database.db_payments import complete_order, is_order_already_paid, reopen_paid_order
        with get_db() as c:
            c.execute("INSERT OR IGNORE INTO users (telegram_id) VALUES (777001)")
            uid = c.execute("SELECT id FROM users WHERE telegram_id = 777001").fetchone()["id"]
            c.execute("INSERT INTO payments (user_id, order_id, status) VALUES (?, 'audit-ord-1', 'pending')", (uid,))
        self.assertTrue(complete_order("audit-ord-1"))
        self.assertFalse(complete_order("audit-ord-1"))  # второй опрос/вебхук ничего не делает
        self.assertTrue(is_order_already_paid("audit-ord-1"))
        self.assertTrue(reopen_paid_order("audit-ord-1"))
        self.assertTrue(complete_order("audit-ord-1"))  # после неудачной выдачи можно оформить снова

    def test_renewal_db_error_after_extend_does_not_reopen_order(self):
        """Сбой после записи срока не должен открывать заказ заново (иначе ключ продлится дважды)."""
        import asyncio
        from unittest import mock
        from bot.services.billing import process_payment_order
        from database.db_payments import is_order_already_paid
        with get_db() as c:
            c.execute("INSERT OR IGNORE INTO users (telegram_id) VALUES (779402)")
            uid = c.execute("SELECT id FROM users WHERE telegram_id = 779402").fetchone()["id"]
            tid = c.execute("INSERT INTO tariffs (name, duration_days, price_cents, price_stars, price_rub) "
                            "VALUES ('audit-t', 30, 0, 0, 0)").lastrowid
            kid = c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, ?, datetime('now', '+5 days'))",
                            (uid, tid)).lastrowid
            c.execute("INSERT INTO payments (user_id, order_id, status, vpn_key_id) "
                      "VALUES (?, 'audit-ord-2', 'pending', ?)", (uid, kid))

        async def _no_panel(*a, **k):
            return {}
        with mock.patch("bot.services.vpn_api.restore_traffic_limit_in_db", side_effect=RuntimeError("database is locked")), \
                mock.patch("bot.services.vpn_api.sync_key_to_panel_state", _no_panel):
            ok, _, _ = asyncio.run(process_payment_order("audit-ord-2"))
        self.assertTrue(ok)
        self.assertTrue(is_order_already_paid("audit-ord-2"))
        with get_db() as c:
            days = c.execute("SELECT julianday(expires_at) - julianday('now') AS d FROM vpn_keys WHERE id = ?",
                             (kid,)).fetchone()["d"]
        self.assertAlmostEqual(days, 35, delta=0.1)

    def test_rate_limiter_blocks_after_limit(self):
        from bot.webapp.ratelimit import rl_allowed, rl_record
        for _ in range(3):
            self.assertTrue(rl_allowed("audit-rl", 3, 60))
            rl_record("audit-rl")
        self.assertFalse(rl_allowed("audit-rl", 3, 60))

    def test_panel_ssl_verifies_by_default(self):
        import asyncio
        import aiohttp
        from unittest import mock
        from bot.services import panel_tls
        ssl_for = lambda sid, proto="https": asyncio.run(panel_tls.panel_ssl(sid, "h", 1, proto))
        # самоподписанный: отпечаток запоминается при первом подключении и больше не перепроверяется
        with mock.patch.object(panel_tls, "_ca_valid_sync", return_value=False), \
             mock.patch.object(panel_tls, "_probe_sync", return_value="ab" * 32) as probe:
            self.assertIsInstance(ssl_for(21), aiohttp.Fingerprint)
            self.assertIsInstance(ssl_for(21), aiohttp.Fingerprint)
            self.assertEqual(probe.call_count, 1)
        # сертификат центра: обычная проверка, отпечаток не нужен (продление не ломает)
        with mock.patch.object(panel_tls, "_probe_sync", return_value="ca"):
            self.assertIs(ssl_for(22), True)
        self.assertIs(ssl_for(22), True)
        # сертификат не получен — строгая проверка, а не ssl=False
        with mock.patch.object(panel_tls, "_probe_sync", side_effect=OSError("down")):
            self.assertIs(ssl_for(23), True)
        self.assertIs(ssl_for(21, "http"), False)
        st.set_setting("panel_tls_pin", "0")
        try:
            self.assertIs(ssl_for(21), False)
        finally:
            st.set_setting("panel_tls_pin", "1")

    def test_panel_ssl_upgrades_fingerprint_to_ca(self):
        """Панель с самоподписанным сертификатом перешла на сертификат центра."""
        import asyncio
        from unittest import mock
        from bot.services import panel_tls
        key = "panel_tls_pin_31"
        st.set_setting(key, "cd" * 32)
        try:
            with mock.patch.object(panel_tls, "_ca_valid_sync", return_value=True) as check, \
                 mock.patch.object(panel_tls, "_probe_sync") as probe:
                self.assertIs(asyncio.run(panel_tls.panel_ssl(31, "h", 1)), True)
                check.assert_called_once_with("h", 1)
                probe.assert_not_called()
                self.assertEqual(st.get_setting(key), "ca")
            # после перехода повторно проверять CA не нужно
            with mock.patch.object(panel_tls, "_ca_valid_sync") as check:
                self.assertIs(asyncio.run(panel_tls.panel_ssl(31, "h", 1)), True)
                check.assert_not_called()
        finally:
            st.set_setting(key, "")

    def test_panel_ssl_keeps_pin_for_self_signed(self):
        """Сменившийся самоподписанный сертификат не принимается молча."""
        import asyncio
        import aiohttp
        from unittest import mock
        from bot.services import panel_tls
        key = "panel_tls_pin_32"
        st.set_setting(key, "ef" * 32)
        try:
            with mock.patch.object(panel_tls, "_ca_valid_sync", return_value=False):
                ssl_param = asyncio.run(panel_tls.panel_ssl(32, "h", 1))
            self.assertIsInstance(ssl_param, aiohttp.Fingerprint)
            self.assertEqual(st.get_setting(key), "ef" * 32)
        finally:
            st.set_setting(key, "")


class ShopThemesTest(unittest.TestCase):
    def test_every_shop_theme_has_css_in_shop_html(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "bot", "webapp", "templates", "shop.html"), encoding="utf-8") as f:
            html = f.read()
        for tid in st.SHOP_THEMES:
            if tid != "classic":  # classic — исходный вид, переопределений нет
                self.assertIn(f'body[data-theme="{tid}"]', html, tid)

    def test_every_cabinet_theme_has_css_in_index_html(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "bot", "webapp", "templates", "index.html"), encoding="utf-8") as f:
            html = f.read()
        for tid in st.CABINET_THEMES:
            if tid != "classic":
                self.assertIn(f'body[data-theme="{tid}"]', html, tid)


class SubInfoLineTest(unittest.TestCase):
    NAME = "ℹ️ Оплата: @bot"

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_plain_body_line_goes_right_after_first_real_server(self):
        from urllib.parse import quote
        from bot.utils.sub_info_line import add_info_line
        body = b"#profile-title: X\nvless://a@h:1#one\nvless://b@h:2#two"
        out = add_info_line(body, self.NAME).decode("utf-8").split("\n")
        self.assertEqual(out[:2], ["#profile-title: X", "vless://a@h:1#one"])  # первым остаётся настоящий сервер
        self.assertTrue(out[2].startswith("vless://0000") and out[2].endswith("#" + quote(self.NAME, safe="")))
        self.assertEqual(out[3:], ["vless://b@h:2#two"])

    def test_single_server_line_goes_after_it(self):
        from bot.utils.sub_info_line import add_info_line
        out = add_info_line(b"vless://a@h:1#one", self.NAME).decode("utf-8").split("\n")
        self.assertEqual(out[0], "vless://a@h:1#one")
        self.assertEqual(len(out), 2)

    def test_base64_body_and_idempotent(self):
        import base64
        from bot.utils.sub_info_line import add_info_line
        body = base64.b64encode(b"vless://a@h:1#one")
        once = add_info_line(body, self.NAME)
        self.assertEqual(add_info_line(once, self.NAME), once)
        self.assertEqual(base64.b64decode(once).decode("utf-8").count("vless://"), 2)

    def test_empty_or_unreadable_body_untouched(self):
        from bot.utils.sub_info_line import add_info_line
        for body in (b"", b"   \n", b"\xff\xfe", b"not base64 or links!"):
            self.assertEqual(add_info_line(body, self.NAME), body)

    def test_info_line_toggle_exists_and_is_off_by_default(self):
        for app in ("happ", "incy"):
            self.assertIn("info_line", st.CLIENT_TOGGLE_LABELS_BY_APP[app])
            self.assertFalse(st.is_client_toggle_enabled(app, "info_line"))


class ClientToggleMenuTest(unittest.TestCase):
    """Каждый переключатель Happ/INCY обязан быть во всех справочниках меню админки:
    иначе меню падает с KeyError (так сломалась «строка-подсказка» в 1.457)."""

    @staticmethod
    def _dict_assigned_to(path, name):
        import ast
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, *path), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
                return ast.literal_eval(node.value)
        raise AssertionError(f"{name} не найден в {'/'.join(path)}")

    def test_every_toggle_has_icon_and_hint(self):
        icons = self._dict_assigned_to(("bot", "keyboards", "admin_settings.py"), "_icons")
        hints = self._dict_assigned_to(("bot", "handlers", "admin", "integrations.py"), "_CLIENT_SETTING_INFO")
        for app, toggles in st.CLIENT_TOGGLE_LABELS_BY_APP.items():
            for toggle in toggles:
                self.assertIn(toggle, icons, f"нет иконки: {app}/{toggle}")
                self.assertIn(toggle, hints.get(app, {}), f"нет подсказки: {app}/{toggle}")


class StaticVersionTest(unittest.TestCase):
    def test_adds_mtime_version_to_js_and_css_only(self):
        from bot.utils.static_version import version_static_urls
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "vendor"))
            for rel, t in (("site-ai.js", 1700000000), ("vendor/tailwind.css", 1700000500), ("logo.png", 1700000900)):
                p = os.path.join(d, *rel.split("/"))
                open(p, "wb").write(b"x")
                os.utime(p, (t, t))
            html = ('<script src="/static/site-ai.js" defer></script>'
                    '<link href="/static/vendor/tailwind.css">'
                    '<img src="/static/logo.png"><script src="/static/missing.js">')
            out = version_static_urls(html, d)
        self.assertIn('/static/site-ai.js?v=1700000000"', out)
        self.assertIn('/static/vendor/tailwind.css?v=1700000500"', out)
        self.assertIn('src="/static/logo.png"', out)            # картинки не трогаем
        self.assertIn('src="/static/missing.js"', out)          # нет файла — как было

    def test_version_changes_when_file_changes(self):
        from bot.utils.static_version import version_static_urls
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.js")
            open(p, "wb").write(b"x")
            os.utime(p, (1700000000, 1700000000))
            before = version_static_urls('<script src="/static/a.js">', d)
            os.utime(p, (1700000100, 1700000100))
            after = version_static_urls('<script src="/static/a.js">', d)
        self.assertNotEqual(before, after)


class ProbeNameTailsTest(unittest.TestCase):
    def test_strip_name_tails(self):
        from bot.services.connection_probe import strip_name_tails
        t = ["user_x1", "cdn_user_x1", "cdn.example.org"]
        self.assertEqual(strip_name_tails("VLESS REALITY 🇫🇮-user_x1", t), "VLESS REALITY 🇫🇮")
        self.assertEqual(strip_name_tails("Белые списки 🇫🇮-cdn.example.org-cdn_user_x1", t), "Белые списки 🇫🇮")
        self.assertEqual(strip_name_tails("Gaming", t), "Gaming")
        self.assertIsNone(strip_name_tails(None, t))


class TrialNotCountedAsPaymentTest(unittest.TestCase):
    def test_site_trial_not_in_payment_stats(self):
        run_migrations()
        from database.db_payments import get_payments_stats
        with get_db() as c:
            c.execute("INSERT OR IGNORE INTO tariffs (id, name, duration_days, price_cents, price_stars, price_rub) VALUES (9001, 'T', 5, 100, 100, 100)")
            before = get_payments_stats(1)["site_count"]
            c.execute("INSERT INTO anonymous_purchases (order_id, tariff_id, claim_code, status, yookassa_payment_id) VALUES ('pubTR1', 9001, 'TRIA-0001', 'paid', 'trial')")
            c.execute("INSERT INTO anonymous_purchases (order_id, tariff_id, claim_code, status, yookassa_payment_id) VALUES ('pubPD1', 9001, 'TRIA-0002', 'paid', 'yk-123')")
        self.assertEqual(get_payments_stats(1)["site_count"], before + 1)


class LastPaymentTest(unittest.TestCase):
    def test_last_real_payment_skips_trial_and_shows_name(self):
        run_migrations()
        from database.db_payments import get_last_real_payment
        from bot.services.admin_monitoring import _last_payment_text
        with get_db() as c:
            c.execute("INSERT OR IGNORE INTO users (telegram_id, first_name, last_name, username) VALUES (777002, 'Иван', 'Петров', 'ivan')")
            uid = c.execute("SELECT id FROM users WHERE telegram_id = 777002").fetchone()["id"]
            c.execute("INSERT INTO payments (user_id, order_id, status, payment_type, final_amount_cents, paid_at) VALUES (?, 'lp-real', 'paid', 'cards', 25000, '2099-01-01 10:00:00')", (uid,))
            c.execute("INSERT INTO payments (user_id, order_id, status, payment_type, final_amount_cents, paid_at) VALUES (?, 'lp-trial', 'paid', 'trial', 0, '2099-01-02 10:00:00')", (uid,))
        self.assertEqual(get_last_real_payment()["order_id"], "lp-real")
        text = _last_payment_text()
        self.assertIn("Иван Петров", text)
        self.assertIn("250 ₽", text)


class AdminInsightsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_build_text_and_blocks(self):
        from bot.services import admin_insights as ai
        with get_db() as c:
            c.execute("INSERT OR IGNORE INTO tariffs (id, name, duration_days, price_cents, price_stars, price_rub) VALUES (9002, 'T2', 30, 100, 100, 100)")
            c.execute("INSERT OR IGNORE INTO users (telegram_id, first_name) VALUES (777003, 'Анна')")
            uid = c.execute("SELECT id FROM users WHERE telegram_id = 777003").fetchone()["id"]
            c.execute("INSERT INTO payments (user_id, order_id, status, payment_type, final_amount_cents, paid_at) VALUES (?, 'ai-trial', 'paid', 'trial', 0, datetime('now', '-2 days'))", (uid,))
            c.execute("INSERT INTO payments (user_id, order_id, status, payment_type, final_amount_cents, paid_at) VALUES (?, 'ai-real', 'paid', 'cards', 12500, datetime('now', '-1 days'))", (uid,))
            c.execute("INSERT INTO payments (user_id, order_id, status, payment_type, final_amount_cents, paid_at) VALUES (?, 'ai-pend', 'pending', 'cards', 9900, datetime('now', '-1 hours'))", (uid,))
        self.assertGreaterEqual(ai.trial_funnel(7)["bought"], 1)
        self.assertEqual(ai.recent_payments(1)[0]["who"].split()[0] in ("Анна", "гость"), True)
        text = ai.build_text()
        self.assertIn("Аналитика", text)
        self.assertLess(len(text), 3500)
        ai.record_events([("down", "Сервер А", "нет ответа")])
        self.assertEqual(ai.recent_incidents(1)[0]["title"], "Сервер А")
        self.assertIn("Анна", ai.payments_list_text())


class LastBackupTest(unittest.TestCase):
    def test_finds_bot_db_in_dated_subfolder_not_other_files(self):
        import shutil
        from database.db_backup import BACKUP_DIR
        from bot.services.admin_insights import last_backup, _size
        existed = os.path.isdir(BACKUP_DIR)
        day = os.path.join(BACKUP_DIR, "2099-01-01")
        try:
            os.makedirs(day, exist_ok=True)
            with open(os.path.join(day, "vpn_bot.db"), "wb") as f:
                f.write(b"x" * 300000)
            with open(os.path.join(BACKUP_DIR, "note.txt"), "wb") as f:
                f.write(b"y")
            res = last_backup()
            self.assertEqual(res["bytes"], 300000)
        finally:
            shutil.rmtree(day, ignore_errors=True)
            try:
                os.remove(os.path.join(BACKUP_DIR, "note.txt"))
            except OSError:
                pass
            if not existed:
                shutil.rmtree(BACKUP_DIR, ignore_errors=True)
        self.assertEqual(_size(300000), "292 КБ")
        self.assertEqual(_size(5 * 1048576), "5.0 МБ")


class ClientCabinetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_bar(self):
        from bot.services.client_cabinet import bar
        self.assertEqual(bar(30, 100), "▓▓▓░░░░░░░ 30%")
        self.assertEqual(bar(5, 0), "")
        self.assertEqual(bar(500, 100), "▓▓▓▓▓▓▓▓▓▓ 100%")

    def test_collect_and_render(self):
        from aiogram.types import InputRichMessage
        from bot.services import client_cabinet as cab
        with get_db() as c:
            c.execute("INSERT OR IGNORE INTO tariffs (id, name, duration_days, price_cents, price_stars, price_rub) VALUES (9003, 'T3', 30, 100, 100, 100)")
            c.execute("INSERT OR IGNORE INTO users (telegram_id, first_name, personal_balance) VALUES (777004, 'Клиент', 12500)")
            uid = c.execute("SELECT id FROM users WHERE telegram_id = 777004").fetchone()["id"]
            c.execute("INSERT OR IGNORE INTO users (telegram_id, referred_by) VALUES (777005, ?)", (uid,))
            c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at, traffic_used, traffic_limit, client_uuid, panel_email) "
                      "VALUES (?, 9003, datetime('now', '+10 days'), 30000000000, 100000000000, 'cab-uuid', 'cab@x')", (uid,))
            c.execute("INSERT INTO payments (user_id, order_id, status, payment_type, final_amount_cents, paid_at) VALUES (?, 'cab-pay', 'paid', 'cards', 25000, datetime('now', '-2 days'))", (uid,))
        d = cab.collect(777004)
        self.assertEqual((d["keys_active"], d["refs"], d["paid30"]), (1, 1, "250 ₽"))
        self.assertIn("125", d["balance"])
        self.assertTrue(d["days_left"] in (10, 11))
        html_text = cab.build_html(d)
        self.assertTrue(html_text.startswith("<h4>👤 Личный кабинет</h4><table bordered striped compact>"))
        InputRichMessage(html=html_text)
        self.assertIn("Личный кабинет", cab.build_fallback(d))
        styles = [b.style for row in cab.keyboard().inline_keyboard for b in row]
        self.assertEqual(styles[:2], ["primary", "success"])
        last_row = cab.keyboard().inline_keyboard[-1]
        self.assertEqual(len(last_row), 2)  # «Назад» и «На главную» в одной строке

    def test_disabled_by_default(self):
        from bot.services import client_cabinet as cab
        self.assertFalse(cab.enabled())


class BotVersionTest(unittest.TestCase):
    def test_release_number_in_every_commit_format(self):
        from bot.version import parse_bot_release, parse_release_body
        self.assertEqual(parse_bot_release("Версия 1.462: версия файлов"), "1.462")
        self.assertEqual(parse_bot_release("!Версия 1.300: важное"), "1.300")
        self.assertEqual(parse_bot_release("1.467: кабинет клиента в виде таблицы"), "1.467")
        self.assertEqual(parse_bot_release("Новый вид меню: защита от падения (1.476)"), "1.476")
        self.assertIsNone(parse_bot_release("Merge pull request #3 from x/y"))
        self.assertIsNone(parse_bot_release("Правка README"))
        info = parse_release_body("Новый вид меню: защита от падения (1.476)\n")
        self.assertEqual((info["version"], info["title"]), ("1.476", "Новый вид меню: защита от падения"))
        info = parse_release_body("Версия 1.502: кабинет\n\n+ пункт\n\nCo-Authored-By: X <x@y>\nClaude-Session: https://e.x/s\n")
        self.assertEqual(info["bullets"], [("+", "пункт")])
        from bot.utils.git_utils import strip_git_trailers
        log = "abc Версия 2: a\n\n+ x\n\nCo-Authored-By: X <x@y>\nClaude-Session: u\n\ndef Версия 1: b\n"
        self.assertNotIn("Claude", strip_git_trailers(log))
        self.assertIn("def Версия 1: b", strip_git_trailers(log))


class AwgTariffFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    @staticmethod
    def _fx(name):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", name + ".json")
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def setUp(self):
        self.ext = self._fx("awg_inbound_extended")
        self.router = self._fx("awg_inbound_router")
        self.vless = {"protocol": "vless", "settings": "{}"}

    def test_detects_kinds(self):
        from bot.utils.inbounds import is_awg_inbound, is_awg_router_inbound
        self.assertTrue(is_awg_inbound(self.ext) and is_awg_inbound(self.router))
        self.assertFalse(is_awg_router_inbound(self.ext))
        self.assertTrue(is_awg_router_inbound(self.router))
        self.assertFalse(is_awg_inbound(self.vless))
        self.assertFalse(is_awg_router_inbound(self.vless))
        as_dict = dict(self.router, settings=json.loads(self.router["settings"]))
        self.assertTrue(is_awg_router_inbound(as_dict))

    def test_broken_settings_is_regular_awg(self):
        from bot.utils.inbounds import is_awg_inbound, is_awg_router_inbound
        for bad in ("{not json", "", None, "[]"):
            inbound = {"protocol": "amneziawg", "settings": bad}
            self.assertTrue(is_awg_inbound(inbound))
            self.assertFalse(is_awg_router_inbound(inbound))

    def test_allowed_matrix(self):
        from bot.utils.inbounds import inbound_allowed_for_tariff
        for awg, rtr in ((0, 0), (0, 1), (1, 0), (1, 1)):
            t = {"awg_enabled": awg, "awg_router_enabled": rtr}
            self.assertEqual(inbound_allowed_for_tariff(self.ext, t), bool(awg))
            self.assertEqual(inbound_allowed_for_tariff(self.router, t), bool(rtr))
            self.assertTrue(inbound_allowed_for_tariff(self.vless, t))
        self.assertTrue(inbound_allowed_for_tariff(self.ext, None))
        self.assertTrue(inbound_allowed_for_tariff(self.router, None))
        self.assertTrue(inbound_allowed_for_tariff(self.router, {"max_ips": 1}))

    def test_split_keeps_order(self):
        from bot.utils.inbounds import split_inbounds_for_tariff
        allowed, denied = split_inbounds_for_tariff(
            [self.vless, self.ext, self.router], {"awg_enabled": 1, "awg_router_enabled": 0})
        self.assertEqual([allowed, denied], [[self.vless, self.ext], [self.router]])

    def test_migration_flags(self):
        with get_db() as c:
            cols = {r[1] for r in c.execute("PRAGMA table_info(tariffs)")}
            self.assertTrue({"awg_enabled", "awg_router_enabled"} <= cols)
            admin = c.execute("SELECT awg_enabled, awg_router_enabled FROM tariffs WHERE name='Admin Tariff'").fetchone()
        self.assertEqual(tuple(admin), (1, 0))  # тариф существовал до миграции 169

    def test_new_tariff_defaults_off(self):
        with get_db() as c:
            tid = c.execute("INSERT INTO tariffs (name, duration_days, price_cents, price_stars) "
                            "VALUES ('awg_new', 30, 0, 0)").lastrowid
            row = c.execute("SELECT awg_enabled, awg_router_enabled FROM tariffs WHERE id = ?", (tid,)).fetchone()
        self.assertEqual(tuple(row), (0, 0))

    def test_toggle_flag(self):
        from database.requests import toggle_tariff_flag
        with get_db() as c:
            tid = c.execute("INSERT INTO tariffs (name, duration_days, price_cents, price_stars) "
                            "VALUES ('awg_toggle', 30, 0, 0)").lastrowid
        self.assertEqual(toggle_tariff_flag(tid, "awg_router_enabled"), 1)
        self.assertEqual(toggle_tariff_flag(tid, "awg_router_enabled"), 0)
        self.assertEqual(toggle_tariff_flag(tid, "awg_enabled"), 1)
        from database.db_tariffs import get_tariff_by_id
        from bot.utils.inbounds import filter_inbounds_for_tariff_id
        t = get_tariff_by_id(tid)
        self.assertEqual((t["awg_enabled"], t["awg_router_enabled"]), (1, 0))
        self.assertEqual(filter_inbounds_for_tariff_id([self.ext, self.router, self.vless], tid),
                         [self.ext, self.vless])
        self.assertEqual(filter_inbounds_for_tariff_id([self.router], None), [self.router])
        self.assertIsNone(toggle_tariff_flag(999999, "awg_enabled"))
        with self.assertRaises(ValueError):
            toggle_tariff_flag(tid, "is_active")

    def test_tariff_view_kb_awg_row(self):
        from bot.keyboards.admin_tariffs import tariff_view_kb
        rows = tariff_view_kb(3, True, awg=True, awg_router=False).inline_keyboard
        awg_row = next(r for r in rows if r[0].callback_data.startswith("admin_tariff_awg:"))
        self.assertEqual([b.callback_data for b in awg_row],
                         ["admin_tariff_awg:3:awg_enabled", "admin_tariff_awg:3:awg_router_enabled"])
        self.assertEqual([b.text for b in awg_row], ["AmneziaWG: ✅", "AmneziaWG роутеры: ❌"])


class AwgTariffSyncTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    async def _deleted(self, tariff, mode="key", tariff_id=7):
        from unittest import mock
        from bot.services import vpn_api
        from bot.services.panels.base import PanelClientState, PanelServerSnapshot
        router = AwgTariffFilterTests._fx("awg_inbound_router")
        vless = {"id": 1, "protocol": "vless", "remark": "v", "settings": "{}"}
        email = "user_awg_test"
        client = {"email": email, "id": "u1", "subId": "s1", "enable": True}
        snapshot = PanelServerSnapshot(
            api_profile="legacy", inbounds=[vless, router],
            clients={
                # в режиме «ключ» клиент живёт в одном инбаунде, остальные копии — дубли
                email: PanelClientState(email=email, client=client, inbound_ids={router["id"]},
                                        placements={router["id"]: client}),
                "user_other": PanelClientState(email="user_other", client={"email": "user_other", "id": "u2"},
                                               inbound_ids={router["id"]}),
            })
        key = {"id": 5, "server_active": 1, "panel_email": email, "server_id": 3, "tariff_id": tariff_id,
               "client_uuid": "u1", "sub_id": "s1", "expires_at": "2099-01-01 00:00:00", "traffic_limit": 0}
        with mock.patch("database.requests.get_vpn_key_by_id", lambda _: dict(key)), \
             mock.patch("database.db_tariffs.get_tariff_by_id", lambda _: tariff), \
             mock.patch.object(vpn_api, "get_bot_mode", lambda: mode), \
             mock.patch.object(vpn_api, "get_client_from_server_data", lambda _: object()):
            stats = await vpn_api.ensure_subscription_keys_on_server(5, panel_snapshot=snapshot, dry_run=True)
        return stats["deleted"]

    async def test_router_awg_removed_only_without_flag(self):
        for mode in ("key", "subscription"):
            self.assertEqual(await self._deleted({"awg_enabled": 1, "awg_router_enabled": 0}, mode), 1)
            self.assertEqual(await self._deleted({"awg_enabled": 1, "awg_router_enabled": 1}, mode), 0)
            self.assertEqual(await self._deleted(None, mode, tariff_id=None), 0)


class WireGuardProbeTest(unittest.TestCase):
    """wg_probe против локального сервера AmneziaWG, написанного по спецификации WireGuard."""

    def _server(self, sock, srv_priv, client_pub, awg):
        import struct
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        from bot.services import wg_probe as w
        data, addr = sock.recvfrom(4096)
        msg = data[awg["S1"]:]
        assert len(msg) == 148 and 100 <= struct.unpack("<I", msg[:4])[0] <= 200
        srv_pub = w._pub(srv_priv)
        assert msg[116:132] == w._mac(w._hash(w.LABEL_MAC1, srv_pub), msg[:116])
        sender_i, e_i = msg[4:8], msg[8:40]
        c = w._hash(w.CONSTRUCTION)
        h = w._hash(w._hash(c, w.IDENTIFIER), srv_pub)
        c = w._kdf(c, e_i, 1)[0]
        h = w._hash(h, e_i)
        c, k = w._kdf(c, w._dh(srv_priv, e_i), 2)
        static = ChaCha20Poly1305(k).decrypt(w._nonce(0), msg[40:88], h)
        assert static == client_pub
        h = w._hash(h, msg[40:88])
        c, k = w._kdf(c, w._dh(srv_priv, static), 2)
        ChaCha20Poly1305(k).decrypt(w._nonce(0), msg[88:116], h)
        h = w._hash(h, msg[88:116])
        e_r = X25519PrivateKey.generate().private_bytes_raw()
        e_r_pub = w._pub(e_r)
        c = w._kdf(c, e_r_pub, 1)[0]
        h = w._hash(h, e_r_pub)
        c = w._kdf(c, w._dh(e_r, e_i), 1)[0]
        c = w._kdf(c, w._dh(e_r, static), 1)[0]
        c, tau, k = w._kdf(c, b"\0" * 32, 3)
        h = w._hash(h, tau)
        empty = ChaCha20Poly1305(k).encrypt(w._nonce(0), b"", h)
        resp = struct.pack("<I", 300) + b"\7\0\0\0" + sender_i + e_r_pub + empty + b"\0" * 32
        sock.sendto(b"x" * awg["S2"] + resp, addr)
        recv_key, send_key = w._kdf(c, b"", 2)
        data, addr = sock.recvfrom(4096)
        data = data[awg["S4"]:]
        typ, idx, ctr = struct.unpack("<IIQ", data[:16])
        assert 500 <= typ <= 600 and idx == 7
        ip = ChaCha20Poly1305(recv_key).decrypt(w._nonce(ctr), data[16:], None)
        assert w._checksum(ip[:20]) == 0 and ip[16:20] == bytes([8, 8, 8, 8]) and ip[12:16] == bytes([10, 8, 0, 2])
        qid = ip[28:30]
        reply = bytearray(ip[:20]) + struct.pack(">HHHH", 53, 1, 10, 0) + qid
        reply[12:16], reply[16:20] = ip[16:20], ip[12:16]
        enc = ChaCha20Poly1305(send_key).encrypt(w._nonce(0), bytes(reply) + b"\0" * (-len(reply) % 16), None)
        sock.sendto(b"y" * awg["S4"] + struct.pack("<IIQ", 550, struct.unpack("<I", sender_i)[0], 0) + enc, addr)

    def test_amneziawg_handshake_and_dns(self):
        import base64
        import socket
        import threading
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        from bot.services import wg_probe as w
        srv = X25519PrivateKey.generate().private_bytes_raw()
        cli = X25519PrivateKey.generate().private_bytes_raw()
        awg = {"S1": 15, "S2": 20, "S4": 0}
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(5)
        errors = []

        def run():
            try:
                self._server(sock, srv, w._pub(cli), awg)
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        t = threading.Thread(target=run)
        t.start()
        b64 = lambda k: base64.b64encode(k).decode()  # noqa: E731
        conf = (f"[Interface]\nPrivateKey = {b64(cli)}\nAddress = 10.8.0.2/32\nDNS = 8.8.8.8, 8.8.4.4\n"
                f"Jc = 4\nJmin = 10\nJmax = 50\nS1 = 15\nS2 = 20\nS3 = 0\nS4 = 0\n"
                f"H1 = 100-200\nH2 = 300\nH3 = 400\nH4 = 500-600\n\n"
                f"[Peer]\nPublicKey = {b64(w._pub(srv))}\nAllowedIPs = 0.0.0.0/0\n"
                f"Endpoint = 127.0.0.1:{sock.getsockname()[1]}\n")
        res = w.probe_sync(conf)
        t.join()
        sock.close()
        self.assertEqual(errors, [])
        self.assertEqual(res["status"], "ok", res)
        self.assertTrue(res["detail"].startswith("трафик идёт"))

    def test_no_server_is_bad(self):
        import base64
        import socket
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        key = base64.b64encode(X25519PrivateKey.generate().private_bytes_raw()).decode()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
            from bot.services import wg_probe as w
            from unittest import mock
            with mock.patch.object(w, "HANDSHAKE_WAIT", 0.2):
                res = w.probe_sync(f"[Interface]\nPrivateKey = {key}\n[Peer]\nPublicKey = {key}\nEndpoint = 127.0.0.1:{port}\n")
        self.assertEqual(res, {"status": "bad", "detail": "сервер не ответил на рукопожатие"})

    def test_extended_awg_is_skipped(self):
        import base64
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        from bot.services import wg_probe as w
        key = base64.b64encode(X25519PrivateKey.generate().private_bytes_raw()).decode()
        base = f"[Interface]\nPrivateKey = {key}\nAddress = 10.8.0.2/32\nJc = 5\nS1 = 25\nS2 = 46\nH1 = 1\n"
        peer = f"[Peer]\nPublicKey = {key}\nEndpoint = 203.0.113.5:51820\n"
        for extra in ("S3 = 16\n", "S4 = 12\n", "I1 = <r 218>\n", "HeaderProtectionKey = abc\n"):
            res = w.probe_sync(base + extra + peer)
            self.assertEqual(res["status"], "skip", extra)
            self.assertIn("расширенный", res["detail"])
        self.assertFalse(w.parse_config(base + "S3 = 0\nS4 = 0\n" + peer)["extended"])

    def test_tuic_outbound(self):
        from bot.services.connection_probe import tuic_outbound
        ob = tuic_outbound("tuic://u-1:p%40ss@example.com:443?sni=a.example.com&alpn=h3&allow_insecure=1#x")
        self.assertEqual((ob["uuid"], ob["password"], ob["server_port"]), ("u-1", "p@ss", 443))
        self.assertTrue(ob["tls"]["insecure"])
        self.assertEqual(ob["tls"]["server_name"], "a.example.com")


class YcKeyIdTest(unittest.TestCase):
    def test_key_id_detected(self):
        from bot.services.yc_cdn import is_key_id
        self.assertTrue(is_key_id("ajet" + "a1b2c3d4e5f6g7h8"[:16]))
        self.assertFalse(is_key_id("AQVN" + "x" * 36))
        self.assertFalse(is_key_id(""))


class RichSectionsTest(unittest.TestCase):
    def test_sections(self):
        from bot.utils.rich_view import to_rich
        text = ("🧩 <b>Диагностика</b>\n\n🔍 <b>Что проверяется:</b> версия и база\n\n"
                "<b>━━ Система ━━</b>\n✅ Всё в порядке\n✅ <b>Версия:</b> бот 1.491\n✅ <b>Диск:</b> 44 ГБ\n\n"
                "<b>━━ AI-консультант ━━</b>\n🟢 Сервис доступен\nЗа 24 часа: 0 польз.")
        h = to_rich(text)
        self.assertTrue(h.startswith("<h3>🧩 Диагностика</h3><p>🔍 <b>Что проверяется:</b> версия и база</p>"))
        self.assertIn("<h4>Система</h4><p>✅ Всё в порядке</p><table", h)
        self.assertIn("<td>✅ Версия</td><td>бот 1.491</td>", h)
        self.assertIn("<h4>AI-консультант</h4>", h)

    def test_probe_report_html(self):
        from bot.services.connection_probe import format_report_html
        report = {"xray": True, "results": [
            {"status": "ok", "title": "VLESS TLS", "detail": "трафик идёт, 559 мс"},
            {"status": "bad", "title": "AWG <роутер>", "detail": "трафик не идёт"},
            {"status": "skip", "title": "AWG", "proto": "AmneziaWG", "detail": "тест не поддерживает"}]}
        h = format_report_html(report)
        self.assertLess(h.index("AWG &lt;роутер&gt;"), h.index("<details>"))  # нерабочие открыто, рабочие свёрнуты
        self.assertIn("<td>AmneziaWG ×1</td>", h)
        self.assertIn("<td>🔴 Не работает</td><td>1</td>", h)
        self.assertIn("<details open>", format_report_html({"results": report["results"][:1]}))
        self.assertIsNone(format_report_html({"error": "x"}))


class RichPageTest(unittest.TestCase):
    TERMS = ("━━━━━━━━\n⚠️ УСЛОВИЯ\n━━━━━━━━\n◆ Возврат не предусмотрен.\n◆ Возможны <b>перебои</b>.\n\n"
             "Оплачивая подписку, вы соглашаетесь с условиями.")

    def test_page_text(self):
        from bot.utils.rich_view import to_rich
        h = to_rich(self.TERMS)
        self.assertEqual(h, "<h3>⚠️ УСЛОВИЯ</h3><ul><li>Возврат не предусмотрен.</li><li>Возможны <b>перебои</b>.</li></ul>"
                            "<p>Оплачивая подписку, вы соглашаетесь с условиями.</p>")
        self.assertTrue(to_rich("💳 <b>Купить ключ</b>\n\nТекст").startswith("<h3>💳 Купить ключ</h3>"))

    def test_auto_rich_prefix_after_title(self):
        from bot.utils.page_renderer import _auto_rich
        self.assertTrue(_auto_rich("💳 <b>Купить</b>\n\nТекст", "<h4>Т</h4>").startswith("<h3>💳 Купить</h3><h4>Т</h4>"))
        self.assertTrue(_auto_rich(self.TERMS, "<h4>Т</h4>").startswith("<h4>Т</h4><h3>⚠️ УСЛОВИЯ</h3>"))
        self.assertEqual(_auto_rich("(пусто)", "<h4>Т</h4>"), "<h4>Т</h4>")

    def test_tariffs_rich(self):
        from unittest import mock
        import database.requests as dr
        from bot.utils.page_dynamic_data import build_tariff_text
        groups = [{"id": 1, "name": "Premium 👑"}, {"id": 2, "name": "Базовый 🍪"}]
        tariffs = {1: [{"id": 1, "name": "1 месяц — ♾️", "price_rub": 359, "traffic_limit_gb": 0}],
                   2: [{"id": 2, "name": "1 месяц", "price_rub": 125, "traffic_limit_gb": 100}]}
        patches = dict(get_groups_count=lambda: 2, get_all_groups=lambda: groups,
                       get_tariffs_by_group=lambda gid: tariffs[gid], is_cards_enabled=lambda: True,
                       is_stars_enabled=lambda: True, is_crypto_configured=lambda: False)
        for name in ("is_cardlink_configured", "is_demo_payment_enabled", "is_platega_configured",
                     "is_wata_configured", "is_yookassa_qr_configured"):
            patches.setdefault(name, lambda: False)
        with mock.patch.multiple(dr, **patches), \
                mock.patch("bot.services.cdn.effective_tariff_cdn_gb", lambda tid: 0):
            h = build_tariff_text(rich=True)
        self.assertIn("<h3>📋 Тарифы</h3><h4>👑 Premium · ♾ безлимит</h4>", h)
        self.assertIn("<tr><th>Срок</th><th>Цена</th></tr><tr><td>1 месяц</td><td>359 ₽</td></tr>", h)
        self.assertIn("<h4>🍪 Базовый · 100 ГБ</h4>", h)
        self.assertIn("<p>⭐ Также можно оплатить звёздами</p>", h)


class PublicIpViewTest(unittest.TestCase):
    def test_public_ip_html(self):
        from bot.handlers.admin.servers import public_ip_html
        h = public_ip_html(["203.0.113.10", "198.51.100.5"])
        self.assertIn("<h4>Текущие адреса: 2</h4>", h)
        self.assertIn("<tr><td>2</td><td>198.51.100.5</td></tr>", h)
        self.assertIn("<p>Адреса не заданы.</p>", public_ip_html([]))


class RichMiddlewareTest(unittest.TestCase):
    def test_convert(self):
        from unittest import mock
        from aiogram.methods import EditMessageText, SendMessage, SendRichMessage
        from bot.middlewares import rich_view as rv
        from bot.utils.rich_view import plain
        text = "📋 <b>Экран</b>\nБаланс: 1\nКлючи: 2"
        with mock.patch.object(rv, "_enabled", lambda: True):
            m = rv.convert(SendMessage(chat_id=5, text=text, parse_mode="HTML"))
            self.assertIsInstance(m, SendRichMessage)
            self.assertIn("<table", m.rich_message.html)
            e = rv.convert(EditMessageText(chat_id=5, message_id=7, text=text, parse_mode="HTML"))
            self.assertEqual((e.message_id, e.text), (7, None))
            self.assertIsNone(rv.convert(SendMessage(chat_id=-100, text=text, parse_mode="HTML")))  # группа
            self.assertIsNone(rv.convert(SendMessage(chat_id=5, text=text, parse_mode="MarkdownV2")))
            with plain():
                self.assertIsNone(rv.convert(SendMessage(chat_id=5, text=text, parse_mode="HTML")))
            self.assertIn("&lt;b&gt;", rv.convert(SendMessage(chat_id=5, text="<b>x</b>")).rich_message.html)
        with mock.patch.object(rv, "_enabled", lambda: False):
            self.assertIsNone(rv.convert(SendMessage(chat_id=5, text=text, parse_mode="HTML")))

    def test_falls_back_to_original(self):
        import asyncio
        from unittest import mock
        from aiogram.exceptions import TelegramBadRequest
        from aiogram.methods import SendMessage, SendRichMessage
        from bot.middlewares import rich_view as rv
        calls = []

        async def make_request(bot, method):
            calls.append(type(method).__name__)
            if isinstance(method, SendRichMessage):
                raise TelegramBadRequest(method=method, message="Bad Request: can't parse rich message")
            return "ok"

        with mock.patch.object(rv, "_enabled", lambda: True):
            res = asyncio.run(rv.RichViewMiddleware()(make_request, None, SendMessage(chat_id=5, text="a: 1\nb: 2", parse_mode="HTML")))
        self.assertEqual((res, calls), ("ok", ["SendRichMessage", "SendMessage"]))


class FixesBatchTest(unittest.TestCase):
    def test_yookassa_notify(self):
        import asyncio, json
        from unittest import mock
        from aiohttp.test_utils import make_mocked_request
        from bot.webapp import server as sv
        self.assertTrue(sv._is_yookassa_ip("185.71.76.5"))
        self.assertFalse(sv._is_yookassa_ip("203.0.113.5"))
        body = json.dumps({"event": "payment.succeeded", "object": {"id": "pay-1"}}).encode()
        called = []

        async def fake_check(pid):
            called.append(pid)

        async def run(ip):
            req = make_mocked_request("POST", "/api/yookassa/notify", headers={"X-Forwarded-For": ip,
                                      "Content-Type": "application/json"})
            req._read_bytes = body
            with mock.patch.object(sv, "_yookassa_check_now", fake_check):
                resp = await sv.handle_yookassa_notify(req)
                await asyncio.sleep(0)
            return resp.status

        self.assertEqual(asyncio.run(run("203.0.113.5")), 403)  # чужой адрес
        self.assertEqual(asyncio.run(run("77.75.153.10")), 200)
        self.assertEqual(called, ["pay-1"])

    def test_happ_domain_retry_pause(self):
        import asyncio
        from unittest import mock
        from bot.services import happ_proxy as hp
        hp._domain_failed_at.clear()
        calls = []

        async def failing(url):
            calls.append(url)
            raise hp.HappProxyError("This feature requires an active subscription")

        with mock.patch.object(hp, "add_domain", failing), \
                mock.patch("database.requests.get_happ_proxy_registered_domain_hash", lambda: ""):
            self.assertFalse(asyncio.run(hp.ensure_domain_registered("https://example.com/x")))
            self.assertFalse(asyncio.run(hp.ensure_domain_registered("https://example.com/x")))
        self.assertEqual(len(calls), 1)  # второй раз API не дёргаем

    def test_connection_groups_without_qr(self):
        from unittest import mock
        from bot.utils import inbound_links as il
        with mock.patch.object(il, "attach_local_qr", side_effect=AssertionError("QR не нужен")):
            il.build_connection_groups("", with_qr=False)

    def test_button_colors_reraises_unrelated_errors(self):
        import asyncio
        from unittest import mock
        from aiogram.exceptions import TelegramBadRequest
        from aiogram.methods import EditMessageText
        from aiogram.types import InlineKeyboardButton as B, InlineKeyboardMarkup as M
        from bot.middlewares import button_colors as bc
        method = EditMessageText(chat_id=1, message_id=1, text="x",
                                 reply_markup=M(inline_keyboard=[[B(text="✅ Да, удалить", callback_data="confirm_delete_key:1")]]))
        calls = []

        async def make_request(bot, m):
            calls.append(m)
            raise TelegramBadRequest(method=m, message="Bad Request: there is no text in the message to edit")

        with mock.patch("bot.services.client_cabinet.enabled", lambda: True):
            with self.assertRaises(TelegramBadRequest):
                asyncio.run(bc.ButtonColorsMiddleware()(make_request, None, method))
        self.assertEqual(len(calls), 1)  # без повтора и без счёта «отказов цвета»


class AutoServerAfterPaymentTest(unittest.TestCase):
    def _run(self, configure_result):
        import asyncio
        from unittest import mock
        from bot.services import billing
        keys = iter([{"id": 7}, {"id": 7, "server_id": 5}])
        bot = mock.MagicMock()
        bot.send_message = mock.AsyncMock()
        bot.get_me = mock.AsyncMock(return_value=mock.MagicMock(username="b"))

        async def configure(key_id, order_id):
            return configure_result

        with mock.patch("database.requests.get_user_by_id", lambda uid: {"telegram_id": 42}), \
                mock.patch("database.requests.get_key_details_for_user", lambda k, t: next(keys)), \
                mock.patch("bot.services.cdn.is_cdn_tariff", lambda t: False), \
                mock.patch("bot.services.auto_provision.configure_draft_key", configure):
            asyncio.run(billing._notify_automatic_payment_user(
                bot, {"user_id": 1, "vpn_key_id": 7, "tariff_id": 3, "order_id": "X", "_payment_action": "new_key"}))
        args, kwargs = bot.send_message.await_args
        return args[1], str(kwargs["reply_markup"])

    def test_draft_key_configured_automatically(self):
        text, kb = self._run(True)
        self.assertIn("сервер выбран автоматически", text)
        self.assertIn("key:7", kb)

    def test_falls_back_to_manual_setup(self):
        text, kb = self._run(False)
        self.assertIn("осталось выбрать", text)
        self.assertIn("replace_7", kb)


class UnifiedCabinetTest(unittest.TestCase):
    """Единый кабинет: клиент сайта без Telegram входит в «/» и видит ключ, купленный без входа."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_site_account_adopts_purchase_keys(self):
        from unittest.mock import patch
        from aiohttp.test_utils import make_mocked_request
        from database.requests import get_or_create_user
        from database.db_accounts import adopt_account_purchase_keys, get_or_create_site_account_by_phone
        import bot.webapp.server as srv

        account = get_or_create_site_account_by_phone("79990001122")
        anon, _ = get_or_create_user(-777000111, username="anon_x")   # служебная личность анонимной покупки
        real, _ = get_or_create_user(777000222, username="real")      # ключ, уже забранный в бот
        with get_db() as c:
            k1 = c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', '+30 days'))", (anon["id"],)).lastrowid
            k2 = c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', '+30 days'))", (real["id"],)).lastrowid
            for i, k in enumerate((k1, k2)):
                c.execute("INSERT INTO anonymous_purchases (order_id, tariff_id, claim_code, status, vpn_key_id, site_account_id)"
                          " VALUES (?, 1, ?, 'paid', ?, ?)", (f"ucab{i}", f"UC{i}", k, account["id"]))

        with patch.object(srv, "_get_session_secret", return_value=b"s"):
            req = make_mocked_request("GET", "/api/keys", headers={"Cookie": f"site_session={srv._sign_session(account['id'])}"})
            tg_id = srv._get_telegram_id(req)
        self.assertLess(tg_id, 0)
        from database.requests import get_user_internal_id
        owner_id = get_user_internal_id(tg_id)
        with get_db() as c:
            owners = dict(c.execute("SELECT id, user_id FROM vpn_keys WHERE id IN (?, ?)", (k1, k2)).fetchall())
        self.assertEqual(owners[k1], owner_id)       # ключ со служебной личности перешёл к владельцу аккаунта
        self.assertEqual(owners[k2], real["id"])     # забранный в бот ключ не тронут
        self.assertEqual(adopt_account_purchase_keys(account["id"], owner_id), 0)  # повторно ничего не меняет

    def test_key_bought_in_cabinet_belongs_to_site_account(self):
        from database.requests import get_or_create_user
        from database.db_accounts import get_or_create_site_account_by_phone
        import bot.webapp.server as srv

        account = get_or_create_site_account_by_phone("79990009911")
        other = get_or_create_site_account_by_phone("79990009922")
        stranger, _ = get_or_create_user(777000991, username="stranger")
        owner_id = srv._resolve_site_account_internal_user_id(account)
        with get_db() as c:
            own = c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', '+30 days'))", (owner_id,)).lastrowid
            foreign = c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', '+30 days'))", (stranger["id"],)).lastrowid

        self.assertTrue(srv._verify_key_belongs_to_account(own, account))      # куплен в кабинете, без anonymous_purchases
        self.assertFalse(srv._verify_key_belongs_to_account(foreign, account))  # чужой ключ не принимаем
        self.assertFalse(srv._verify_key_belongs_to_account(own, other))        # другой сайт-аккаунт — тоже


class TrialNewClientsTest(unittest.TestCase):
    """Пробный период: только клиент без единого ключа."""

    def test_only_client_without_keys_is_new(self):
        import bot.webapp.server as srv
        from database.db_accounts import get_or_create_site_account_by_phone

        fresh = get_or_create_site_account_by_phone("79990007711")
        self.assertTrue(srv._site_account_is_new_client(fresh))

        with_key = get_or_create_site_account_by_phone("79990007722")
        owner = srv._resolve_site_account_internal_user_id(with_key)
        with get_db() as c:
            c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', '-30 days'))", (owner,))
        self.assertFalse(srv._site_account_is_new_client(with_key))  # и истёкший ключ — уже не новый

        bought = get_or_create_site_account_by_phone("79990007733")
        anon = srv._resolve_site_account_internal_user_id(get_or_create_site_account_by_phone("79990007744"))
        with get_db() as c:
            k = c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', '+1 days'))", (anon,)).lastrowid
            c.execute("INSERT INTO anonymous_purchases (order_id, tariff_id, claim_code, status, vpn_key_id, site_account_id)"
                      " VALUES ('tnew1', 1, 'TN1', 'paid', ?, ?)", (k, bought["id"]))
        self.assertFalse(srv._site_account_is_new_client(bought))


class ClientUpdateTest(unittest.IsolatedAsyncioTestCase):
    """Без файлов раздача честно отвечает 404, с файлами отдаёт версию и файл."""

    async def test_info_and_file(self):
        from unittest.mock import patch
        from aiohttp.test_utils import make_mocked_request
        import bot.webapp.server as srv

        d = make_temp_dir()
        req = make_mocked_request("GET", "/")
        with patch.object(srv, "_client_update_dir", return_value=d):
            self.assertEqual((await srv.handle_client_update_info(req)).status, 404)
            self.assertEqual((await srv.handle_client_update_file(req)).status, 404)
            with open(os.path.join(d, "latest.json"), "w", encoding="utf-8") as f:
                json.dump({"version_code": 2, "sha256": "ab"}, f)
            with open(os.path.join(d, "client.apk"), "wb") as f:
                f.write(b"x")
            info = await srv.handle_client_update_info(req)
            self.assertEqual(json.loads(info.text)["version_code"], 2)
            self.assertIsInstance(await srv.handle_client_update_file(req), srv.web.FileResponse)


class AppClientLabelTest(unittest.TestCase):
    """Метка стоит и на клиенте, и на платеже, остальных не касается."""

    def test_label_reaches_order_and_card(self):
        from database.requests import get_or_create_user, get_user_by_id, create_pending_order, find_order_by_order_id
        from database.db_payments import mark_app_client
        from bot.handlers.admin.users_manage import _format_user_card

        run_migrations()
        ours = get_or_create_user(990071)[0]["id"]
        other = get_or_create_user(990072)[0]["id"]
        _, marked = create_pending_order(user_id=ours, tariff_id=None, payment_type="yookassa_qr")
        _, plain = create_pending_order(user_id=ours, tariff_id=None, payment_type="yookassa_qr")
        mark_app_client(ours, marked)

        self.assertEqual(find_order_by_order_id(marked)["from_app"], 1)
        self.assertEqual(find_order_by_order_id(plain)["from_app"], 0)  # старый платёж из бота остаётся без метки
        self.assertIn("Клиент приложения", _format_user_card(get_user_by_id(ours))[0])
        self.assertNotIn("Клиент приложения", _format_user_card(get_user_by_id(other))[0])


class ConsultClientRuleTest(unittest.TestCase):
    """Статья из поиска не должна перекрывать правило клиента, остальным она приходит как есть."""

    def test_rule_follows_found_article(self):
        import openai
        from unittest.mock import patch
        with patch.object(openai, "AsyncOpenAI", lambda *a, **k: None):
            import ai_support_main as a
        history = [{"role": "user", "content": "вопрос"}]
        self.assertIs(a._with_client_rule(history, None), history)
        self.assertIn("НЕ отправляй", a._with_client_rule(history, "app")[-1]["content"])
        self.assertEqual(history[-1]["content"], "вопрос")  # в историю приписка не попадает
        self.assertEqual(a._kb_tool_text("статья", None), "статья")
        self.assertTrue(a._kb_tool_text("статья", "app").endswith(a.APP_CLIENT_PROMPT))
        # сборка для Google Play: без покупок и баланса, остальные правила те же
        play = a._kb_tool_text("статья", "app_play")
        self.assertTrue(play.endswith(a.APP_PLAY_PROMPT))
        self.assertIn("НЕ отправляй", play)
        for sold in ("оплата с баланса", "Мой баланс", "История платежей", "Мои ключи", "большим числом устройств"):
            self.assertNotIn(sold, play)


class OAuthChooseAccountTest(unittest.TestCase):
    """После выхода в приложении можно войти другим аккаунтом, сайт работает как раньше."""

    def test_choice_only_when_requested(self):
        from unittest.mock import patch
        from bot.services.oauth import build_authorize_url

        with patch("database.requests.get_effective_oauth_credentials", return_value=("id", "secret")):
            self.assertIn("prompt=select_account", build_authorize_url("google", "https://example.com/cb", "s", choose_account=True))
            self.assertIn("force_confirm=yes", build_authorize_url("yandex", "https://example.com/cb", "s", choose_account=True))
            self.assertNotIn("prompt=", build_authorize_url("google", "https://example.com/cb", "s"))
            self.assertNotIn("force_confirm", build_authorize_url("yandex", "https://example.com/cb", "s"))


class TrialVirtualClientTest(unittest.IsolatedAsyncioTestCase):
    """Виртуальный клиент проходит пробный период по настоящим обработчикам приложения."""

    async def asyncSetUp(self):
        run_migrations()
        st.set_setting("trial_enabled", "1")
        self.addCleanup(st.set_setting, "trial_enabled", "0")
        # Тест эмулирует установку, где приложение работает по заголовку
        # X-Eclipse-App без секрета — это разрешено только явным режимом.
        st.set_setting("app_client_secret_compat", "1")
        self.addCleanup(st.set_setting, "app_client_secret_compat", "")

    def _req(self, method, account, ip):
        from aiohttp.test_utils import make_mocked_request
        import bot.webapp.server as srv
        return make_mocked_request(method, "/", headers={
            "Cookie": f"site_session={srv._sign_session(account['id'])}",
            "X-Eclipse-App": "1",
            "X-Forwarded-For": ip,
        })

    async def _offered(self, account, ip):
        import bot.webapp.server as srv
        resp = await srv.handle_public_tariffs(self._req("GET", account, ip))
        return json.loads(resp.text)["trial_available"]

    async def _activate(self, account, ip):
        import bot.webapp.server as srv
        resp = await srv.handle_public_trial_create(self._req("POST", account, ip))
        return resp.status, json.loads(resp.text)

    async def test_new_client_gets_trial_once(self):
        from unittest.mock import AsyncMock, patch
        import bot.webapp.server as srv
        from database.db_accounts import get_or_create_site_account_by_phone

        client = get_or_create_site_account_by_phone("79990008811")
        ip = "203.0.113.81"

        async def provision(tariff_id, order_id, site_account_id=None):
            owner = srv._resolve_site_account_internal_user_id(client)
            with get_db() as c:
                key_id = c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at)"
                                   " VALUES (?, ?, datetime('now', '+3 days'))", (owner, tariff_id)).lastrowid
            return {"key_id": key_id, "sub_url": "https://example.com/sub/t", "placeholder_user_id": owner}

        with patch("database.requests.get_trial_tariff_id", return_value=1),                 patch("bot.services.license.is_feature_available", return_value=True),                 patch("bot.services.anonymous_purchase.provision_anonymous_vpn_key", AsyncMock(side_effect=provision)) as issued:
            self.assertTrue(await self._offered(client, ip))

            status, body = await self._activate(client, ip)
            self.assertEqual((status, body["status"]), (200, "paid"))

            self.assertFalse(await self._offered(client, ip))
            status, body = await self._activate(client, "203.0.113.82")
            self.assertEqual((status, body["error"]), (400, "trial_already_used"))

            buyer = get_or_create_site_account_by_phone("79990008822")
            owner = srv._resolve_site_account_internal_user_id(buyer)
            with get_db() as c:
                c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at)"
                          " VALUES (?, 1, datetime('now', '+30 days'))", (owner,))
            self.assertFalse(await self._offered(buyer, "203.0.113.83"))
            status, body = await self._activate(buyer, "203.0.113.83")
            self.assertEqual((status, body["error"]), (400, "trial_new_clients_only"))

        issued.assert_awaited_once()


class TrialGuardTest(unittest.TestCase):
    """Единый реестр: атомарный захват, связка каналов, бан, автобан, строгий режим."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def _site_account(self, telegram_id=None, phone=None, provider_id=None):
        from database.db_accounts import get_or_create_site_account
        account = get_or_create_site_account('test', provider_id or f"guard-{telegram_id or phone}")
        with get_db() as c:
            if telegram_id:
                c.execute("UPDATE site_accounts SET telegram_id = ? WHERE id = ?", (telegram_id, account['id']))
            if phone:
                c.execute("UPDATE site_accounts SET phone = ? WHERE id = ?", (phone, account['id']))
        from database.db_accounts import get_site_account_by_id
        return get_site_account_by_id(account['id'])

    def test_claim_is_atomic_and_released(self):
        from bot.services import trial_guard
        tg = 990100001
        trial_guard.claim_bot(tg, 'account', 'bot')
        self.assertFalse(trial_guard.claim_bot(tg, 'account', 'bot')['ok'])
        self.assertEqual(trial_guard.status_bot(tg, 'account')['reason'], 'already_used')
        # Откат неудавшейся выдачи снова разрешает пробник.
        claims = [c for c in trial_guard.claims_recent(50) if c['identity_value'] == str(tg)]
        trial_guard.release_claim({'ok': True, 'claim_ids': [c['id'] for c in claims]})
        self.assertTrue(trial_guard.status_bot(tg, 'account')['allowed'])

    def test_site_trial_blocks_bot_trial(self):
        from bot.services import trial_guard
        from database.db_users import get_or_create_user
        tg = 990100002
        get_or_create_user(tg, 'cross_site')
        account = self._site_account(telegram_id=tg, phone='79995550002')
        self.assertTrue(trial_guard.claim_site(account, 'site')['ok'])
        status = trial_guard.status_bot(tg, 'account')
        self.assertFalse(status['allowed'])
        self.assertEqual(status['reason'], 'already_used')

    def test_bot_trial_blocks_site_trial(self):
        from bot.services import trial_guard
        from database.db_users import get_or_create_user
        tg = 990100003
        get_or_create_user(tg, 'cross_bot')
        account = self._site_account(telegram_id=tg)
        self.assertTrue(trial_guard.claim_bot(tg, 'account', 'bot')['ok'])
        status = trial_guard.status_site(account, used_trial=False, is_new_client=True)
        self.assertFalse(status['allowed'])
        self.assertEqual(status['reason'], 'already_used')

    def test_banned_user_gets_no_trial(self):
        from bot.services import trial_guard
        from database.db_users import get_or_create_user, set_user_banned
        tg = 990100004
        get_or_create_user(tg, 'banned_trial')
        set_user_banned(tg, True)
        self.addCleanup(set_user_banned, tg, False)
        self.assertEqual(trial_guard.status_bot(tg, 'account')['reason'], 'banned')
        account = self._site_account(telegram_id=tg)
        self.assertEqual(
            trial_guard.status_site(account, used_trial=False, is_new_client=True)['reason'],
            'banned',
        )

    def test_auto_ban_after_threshold_and_unblock(self):
        from bot.services import trial_guard
        from database.db_users import get_or_create_user, is_user_banned
        st.set_setting('trial_auto_ban_threshold', '2')
        st.set_setting('trial_abuse_alert_threshold', '1')
        self.addCleanup(st.set_setting, 'trial_auto_ban_threshold', '0')
        self.addCleanup(st.set_setting, 'trial_abuse_alert_threshold', '3')
        tg = 990100005
        get_or_create_user(tg, 'auto_ban')
        identities = trial_guard.bot_identities(tg)
        first = trial_guard.record_refusal(
            identities, primary=('telegram', str(tg)), scope='account',
            channel='bot', reason='already_used',
        )
        self.assertFalse(first['auto_banned'])
        second = trial_guard.record_refusal(
            identities, primary=('telegram', str(tg)), scope='account',
            channel='bot', reason='already_used',
        )
        self.assertTrue(second['auto_banned'])
        self.assertTrue(is_user_banned(tg))
        self.assertEqual(trial_guard.status_bot(tg, 'account')['reason'], 'banned')
        auto_block = next(
            b for b in trial_guard.blocked_list(50)
            if b['identity_kind'] == 'telegram' and b['identity_value'] == str(tg)
        )
        trial_guard.unblock(auto_block['id'])
        self.assertFalse(is_user_banned(tg))

    def test_toggle_user_ban_does_not_hold_sqlite_write_lock(self):
        """Бан не должен открывать второе соединение внутри транзакции и вешать loop."""
        from database.db_users import toggle_user_ban
        tg = 990100099
        with get_db() as c:
            c.execute("INSERT INTO users (telegram_id, username) VALUES (?, 'ban_timing')", (tg,))
            uid = c.execute("SELECT id FROM users WHERE telegram_id = ?", (tg,)).fetchone()["id"]
            c.execute("INSERT INTO ip_abuse (user_id, strikes) VALUES (?, 1)", (uid,))
        started = time.monotonic()
        self.assertTrue(toggle_user_ban(tg))
        self.assertFalse(toggle_user_ban(tg))
        self.assertLess(time.monotonic() - started, 3.0)

    def test_public_api_exports(self):
        """Экран админки импортирует это через database.requests — имена должны быть в __all__."""
        from database.requests import (  # noqa: F401
            add_trial_claim,
            get_trial_abuse_alert_threshold,
            get_trial_auto_ban_threshold,
            is_trial_strict_identity,
            is_user_banned_by_id,
            set_trial_abuse_alert_threshold,
            set_trial_auto_ban_threshold,
            set_trial_strict_identity,
            set_user_banned,
            trial_guard_stats,
        )

    def test_backfill_marks_existing_trial_as_used(self):
        """Обновление не открывает повторную выдачу тем, кто брал пробник раньше."""
        from database.migrations import migration_175
        from database.db_trial_guard import find_trial_claim
        with get_db() as c:
            c.execute("INSERT INTO users (telegram_id, username, used_trial) VALUES (990100006, 'legacy_trial', 1)")
        with get_db() as c:
            migration_175(c)  # идемпотентно: CREATE IF NOT EXISTS + INSERT OR IGNORE
        claim = find_trial_claim([('telegram', '990100006')], 'account')
        self.assertIsNotNone(claim)
        self.assertEqual(claim['channel'], 'legacy')

    def test_strict_mode_requires_phone(self):
        from bot.services import trial_guard
        st.set_setting('trial_strict_identity', '1')
        self.addCleanup(st.set_setting, 'trial_strict_identity', '0')
        no_phone = self._site_account(provider_id='strict-no-phone')
        self.assertEqual(
            trial_guard.status_site(no_phone, used_trial=False, is_new_client=True)['reason'],
            'strict_identity_required',
        )
        with_phone = self._site_account(phone='79995550003', provider_id='strict-with-phone')
        self.assertTrue(
            trial_guard.status_site(with_phone, used_trial=False, is_new_client=True)['allowed']
        )


class TrialAndroidDeviceTest(unittest.TestCase):
    """Android-клиенты: распознавание, устройство по HWID/доп. заголовкам, блокировка."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def _site_account(self, provider_id):
        from database.db_accounts import get_or_create_site_account, get_site_account_by_id
        account = get_or_create_site_account('test', provider_id)
        return get_site_account_by_id(account['id'])

    def test_client_detection(self):
        from bot.services.client_apps import detect_client
        cases = (
            ("ECLIPSE TV/1.0.45 (Android 12)", 'eclipse_tv', 'android'),
            ("ECLIPSE-Android/1.0.3-tv (Linux; Android 12)", 'eclipse_tv', 'android'),
            ("ECLIPSE-Android/2.10.9 (Android 14)", 'eclipse_vpn', 'android'),
            ("ECLIPSE VPN/2.10.9 (Android 14)", 'eclipse_vpn', 'android'),
            ("Happ/2.9.0 (Android 14; Pixel 7)", 'happ', 'android'),
            ("INCY/1.0 (iPhone; iOS 18)", 'incy', 'ios'),
            ("v2rayTun/3.2 (Android)", 'v2raytun', 'android'),
            ("Mozilla/5.0 (Windows NT 10.0)", 'browser', 'web'),
        )
        for ua, key, platform in cases:
            with self.subTest(ua=ua):
                client = detect_client(ua)
                self.assertEqual(client['key'], key)
                self.assertEqual(client['platform'], platform)

    def test_extract_device_from_hwid_and_extra_headers(self):
        from aiohttp.test_utils import make_mocked_request
        from bot.services import trial_device as td

        request = make_mocked_request("GET", "/", headers={
            "X-HWID": "device-abc-12345",
            "User-Agent": "Happ/2.9 (Android 14)",
            "X-Device-Model": "Pixel 7",
            "X-Device-OS": "Android",
            "X-Ver-OS": "14",
        })
        device = td.extract_device(request)
        self.assertIsNotNone(device)
        self.assertEqual(device['hash'], td.normalize_hwid("device-abc-12345"))
        self.assertEqual(device['header'], 'X-HWID')
        self.assertEqual(device['client'], 'happ')
        self.assertIn('Pixel 7', device['label'])

        fallback = make_mocked_request("GET", "/", headers={
            "X-Device-Id": "incy-device-987654",
            "User-Agent": "INCY/1.0 (Android 13)",
        })
        device = td.extract_device(fallback)
        self.assertIsNotNone(device)
        self.assertEqual(device['header'], 'X-Device-Id')
        self.assertEqual(device['client'], 'incy')

        no_device = make_mocked_request("GET", "/", headers={"User-Agent": "Mozilla/5.0"})
        self.assertIsNone(td.extract_device(no_device))

    def test_second_trial_from_same_android_device_blocked(self):
        from bot.services import trial_guard
        first = self._site_account('android-dev-1')
        self.assertTrue(trial_guard.claim_site(
            first, 'app', extra_identities=[('device', 'devhash-trial-1')],
        )['ok'])
        second = self._site_account('android-dev-2')
        status = trial_guard.status_site(
            second, used_trial=False, is_new_client=True,
            extra_identities=[('device', 'devhash-trial-1')],
        )
        self.assertFalse(status['allowed'])
        self.assertEqual(status['reason'], 'already_used')

    def test_trial_key_usage_binds_device_and_blocks_new_account(self):
        from database.db_users import get_or_create_user
        from bot.services import trial_guard, trial_device as td
        user = get_or_create_user(990100010, 'android_trial')[0]
        with get_db() as c:
            key_id = c.execute(
                "INSERT INTO vpn_keys (user_id, tariff_id, expires_at) "
                "VALUES (?, 1, datetime('now', '+3 days'))", (user['id'],)
            ).lastrowid
        device_hash = td.normalize_hwid('android-bound-device-42')
        trial_guard.bind_device_to_trial({'id': key_id, 'user_id': user['id']}, device_hash, 'eclipse_tv')
        fresh = self._site_account('android-dev-3')
        status = trial_guard.status_site(
            fresh, used_trial=False, is_new_client=True,
            extra_identities=[('device', device_hash)],
        )
        self.assertEqual(status['reason'], 'already_used')

    def test_device_row_keeps_client(self):
        from database.db_users import get_or_create_user
        from bot.services import trial_device as td
        user = get_or_create_user(990100011, 'android_device_row')[0]
        hwid = td.normalize_hwid('device-row-123456')
        td.check_and_register(hwid, 1, user['id'], client='happ', device_label='Happ · Android 14 · Pixel 7')
        with get_db() as c:
            row = c.execute(
                "SELECT client, device_label FROM trial_devices WHERE hwid_hash = ?", (hwid,)
            ).fetchone()
        self.assertEqual(row['client'], 'happ')
        self.assertIn('Pixel 7', row['device_label'])


class PlatformDetectionTest(unittest.TestCase):
    """Платформа клиента по заголовкам: бот, сайт, Android, TV, Windows, iOS."""

    def _platform(self, headers):
        from aiohttp.test_utils import make_mocked_request
        from bot.services.platforms import detect_request_platform
        return detect_request_platform(make_mocked_request("GET", "/", headers=headers))

    def test_detection(self):
        cases = (
            ({"User-Agent": "ECLIPSE-Android/2.23.3 (Linux; Android 14)"}, 'android'),
            ({"User-Agent": "ECLIPSE-Android/1.0.45-tv (Linux; Android 12)"}, 'android_tv'),
            ({"User-Agent": "ECLIPSE-Windows/0.2.0"}, 'windows'),
            ({"User-Agent": "Mozilla/5.0 (Windows NT 10.0)"}, 'web'),
            ({"User-Agent": "ECLIPSE-Android/2.23.3", "X-Eclipse-Platform": "android_tv"}, 'android_tv'),
            ({"X-Eclipse-App": "1"}, 'app'),
        )
        for headers, expected in cases:
            with self.subTest(headers=headers):
                self.assertEqual(self._platform(headers), expected)

    def test_labels(self):
        from bot.services.platforms import platform_label
        self.assertIn('Telegram', platform_label('telegram'))
        self.assertIn('Android TV', platform_label('android_tv'))
        self.assertIn('Windows', platform_label('windows'))


class PlatformStatsTest(unittest.TestCase):
    """Статистика разделяет пользователей и заказы по платформам."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_platform_stats_split(self):
        from database.db_users import get_or_create_user, set_user_platform
        from database.db_stats import get_platform_stats
        tg_bot = 990200001
        tg_android = 990200002
        bot_user = get_or_create_user(tg_bot, 'platform_bot')[0]
        android_user = get_or_create_user(tg_android, 'platform_android')[0]
        set_user_platform(android_user['id'], 'android', overwrite=True)
        with get_db() as c:
            c.execute(
                "INSERT INTO payments (user_id, order_id, status, payment_type, final_amount_cents, paid_at) "
                "VALUES (?, 'plat-bot-1', 'paid', 'yookassa_qr', 10000, datetime('now'))",
                (bot_user['id'],),
            )
            c.execute(
                "INSERT INTO anonymous_purchases (order_id, tariff_id, claim_code, status, platform, created_at) "
                "VALUES ('plat-and-1', 1, 'PLATAND1', 'paid', 'android', datetime('now'))"
            )
        rows = {row['platform']: row for row in get_platform_stats(30)}
        self.assertGreaterEqual(rows.get('telegram', {}).get('users', 0), 1)
        self.assertGreaterEqual(rows.get('android', {}).get('users', 0), 1)
        self.assertGreaterEqual(rows.get('android', {}).get('orders', 0), 1)
        self.assertGreaterEqual(rows.get('telegram', {}).get('revenue_rub', 0), 100)


class IpAbuseEnforcementTest(unittest.TestCase):
    """Страйки, временная блокировка, авторазблокировка и постоянный бан."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def setUp(self):
        st.set_setting('ip_limit_enforce', '1')
        st.set_setting('ip_limit_temp_hours', '24')
        st.set_setting('ip_limit_permanent_strikes', '3')
        st.set_setting('ip_limit_strike_reset_days', '30')
        self.addCleanup(st.set_setting, 'ip_limit_enforce', '1')
        self.addCleanup(st.set_setting, 'ip_limit_temp_hours', '24')
        self.addCleanup(st.set_setting, 'ip_limit_permanent_strikes', '3')
        self.addCleanup(st.set_setting, 'ip_limit_strike_reset_days', '30')

    def _user_with_key(self, tg):
        from database.db_users import get_or_create_user
        user = get_or_create_user(tg, f'ip_{tg}')[0]
        with get_db() as c:
            key_id = c.execute(
                "INSERT INTO vpn_keys (user_id, tariff_id, expires_at) "
                "VALUES (?, 1, datetime('now', '+30 days'))", (user['id'],)
            ).lastrowid
        return user, {'id': key_id, 'user_id': user['id'], 'telegram_id': tg}

    def test_escalation_and_release(self):
        import asyncio
        from unittest.mock import patch
        from bot.services import ip_abuse
        from database.db_users import is_user_banned

        user, key = self._user_with_key(990200010)
        with patch('bot.services.ip_abuse._sync_keys', lambda tg: None):
            first = asyncio.run(ip_abuse.record_episode(key, 6, 1))
            self.assertEqual(first['action'], 'warning')
            self.assertFalse(is_user_banned(990200010))

            # Кулдаун: та же серия не наращивает страйк.
            again = asyncio.run(ip_abuse.record_episode(key, 6, 1))
            self.assertFalse(again.get('counted'))
            self.assertEqual(again['action'], 'cooldown')

            # Следующий эпизод через 13 часов — временная блокировка.
            with get_db() as c:
                c.execute("UPDATE ip_abuse SET last_strike_at = datetime('now', '-13 hours') WHERE user_id = ?", (user['id'],))
            second = asyncio.run(ip_abuse.record_episode(key, 6, 1))
            self.assertEqual(second['action'], 'temp_block')
            self.assertTrue(is_user_banned(990200010))

            # Истекла временная блокировка — доступ возвращается.
            with get_db() as c:
                c.execute("UPDATE ip_abuse SET blocked_until = datetime('now', '-1 minute') WHERE user_id = ?", (user['id'],))
            released = asyncio.run(ip_abuse.release_expired())
            self.assertGreaterEqual(released, 1)
            self.assertFalse(is_user_banned(990200010))

            # Третий эпизод — постоянный бан.
            with get_db() as c:
                c.execute("UPDATE ip_abuse SET last_strike_at = datetime('now', '-13 hours') WHERE user_id = ?", (user['id'],))
            third = asyncio.run(ip_abuse.record_episode(key, 6, 1))
            self.assertEqual(third['action'], 'permanent')
            self.assertTrue(is_user_banned(990200010))
            self.assertTrue(ip_abuse.get_record(user['id'])['permanent'])

            # Ручной разбан снимает постоянную отметку.
            asyncio.run(ip_abuse.unblock(user['id'], by='test'))
            self.assertFalse(is_user_banned(990200010))
            self.assertFalse(ip_abuse.get_record(user['id'])['permanent'])

    def test_small_overflow_is_not_punished(self):
        import asyncio
        from unittest.mock import patch
        from bot.services import ip_abuse
        user, key = self._user_with_key(990200011)
        with patch('bot.services.ip_abuse._sync_keys', lambda tg: None):
            result = asyncio.run(ip_abuse.record_episode(key, 2, 1))
        self.assertEqual(result['action'], 'none')
        self.assertIsNone(ip_abuse.get_record(user['id']))


class PaymentHistoryTest(unittest.TestCase):
    """История в приложении: деньги не задваиваются и не смешиваются между клиентами."""

    def test_history_merges_without_duplicates(self):
        from database.requests import get_or_create_user
        from database.db_payments import get_user_payment_history

        user, _ = get_or_create_user(777000444, username="hist")
        other, _ = get_or_create_user(777000555, username="hist2")
        with get_db() as c:
            c.execute("INSERT INTO payments (user_id, tariff_id, order_id, payment_type, final_amount_cents, status, paid_at)"
                      " VALUES (?, 1, 'h-card', 'yookassa_qr', 35900, 'paid', '2026-11-01 10:00:00')", (user["id"],))
            c.execute("INSERT INTO payments (user_id, tariff_id, order_id, payment_type, final_amount_cents, status, paid_at)"
                      " VALUES (?, 1, 'h-bal', 'balance', 12500, 'paid', '2026-11-02 10:00:00')", (user["id"],))
            c.execute("INSERT INTO payments (user_id, order_id, payment_type, final_amount_cents, status, paid_at)"
                      " VALUES (?, 'h-top', 'yookassa_qr', 50000, 'paid', '2026-11-03 09:00:00')", (user["id"],))
            c.execute("INSERT INTO payments (user_id, tariff_id, order_id, payment_type, final_amount_cents, status)"
                      " VALUES (?, 1, 'h-wait', 'yookassa_qr', 100, 'pending')", (user["id"],))
            c.execute("INSERT INTO payments (user_id, tariff_id, order_id, payment_type, final_amount_cents, status)"
                      " VALUES (?, 1, 'h-other', 'yookassa_qr', 999, 'paid')", (other["id"],))
            for delta, source, at in ((50000, "topup", "2026-11-03 09:00:01"), (-12500, "purchase", "2026-11-02 10:00:01")):
                c.execute("INSERT INTO balance_operations (user_id, operation_type, delta_cents, balance_before,"
                          " balance_after, source, created_at) VALUES (?, 'x', ?, 0, 0, ?, ?)", (user["id"], delta, source, at))

        items = get_user_payment_history(user["id"])
        self.assertEqual([i["cents"] for i in items], [50000, -12500, -35900])  # новые сверху
        self.assertEqual(items[0]["title"], "Пополнение баланса")
        self.assertEqual(items[1]["title"], "Оплата с баланса")
        self.assertEqual(get_user_payment_history(user["id"], limit=1)[0]["cents"], 50000)


class TariffGroupsTest(unittest.TestCase):
    """Витрина и кабинет делят тарифы на группы, как бот."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_single_group_splits_by_traffic(self):
        import bot.webapp.server as srv
        tariffs = [{"id": 1, "name": "1 месяц — ♾", "traffic_limit_gb": 0},
                   {"id": 2, "name": "1 месяц — (100 ГБ)", "traffic_limit_gb": 100},
                   {"id": 3, "name": "1 год — ♾", "traffic_limit_gb": 0}]
        rows = srv._with_groups([{"id": t["id"], "name": t["name"]} for t in tariffs], tariffs)
        self.assertEqual([(r["id"], r["group"]) for r in rows], [(1, "♾ Безлимит"), (3, "♾ Безлимит"), (2, "100 ГБ")])
        self.assertEqual(rows[2]["short_name"], "1 месяц — (100 ГБ)")  # название целиком
        same = [{"id": 1, "name": "a", "traffic_limit_gb": 0}]
        self.assertNotIn("group", srv._with_groups([{"id": 1, "name": "a"}], same)[0])  # один лимит — без групп


class SiteTelegramLinkTest(unittest.TestCase):
    """Клиент сайта привязывает Telegram: ключи из кабинета переходят к нему; карточка в админке."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_link_moves_keys_and_token(self):
        import time
        from database.requests import get_or_create_user
        from database.db_accounts import (
            get_or_create_site_account_by_phone, get_or_create_placeholder_user_for_site_account,
            link_oauth_to_site_account, make_telegram_link_token, verify_telegram_link_token, site_account_phone,
        )
        account = get_or_create_site_account_by_phone("79990003344")
        self.assertEqual(site_account_phone(account), "79990003344")  # номер входа считается номером аккаунта
        placeholder_id = get_or_create_placeholder_user_for_site_account(account["id"])
        with get_db() as c:
            key_id = c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', '+30 days'))",
                               (placeholder_id,)).lastrowid

        token = make_telegram_link_token(account["id"])
        self.assertEqual(verify_telegram_link_token(token), account["id"])
        self.assertIsNone(verify_telegram_link_token(token[:-1] + ("0" if token[-1] != "0" else "1")))  # подделка
        self.assertIsNone(verify_telegram_link_token(f"{account['id']}_{int(time.time()) - 1}_x"))  # просрочен

        real, _ = get_or_create_user(777000333, username="real_link")
        self.assertTrue(link_oauth_to_site_account(account["id"], 777000333))
        with get_db() as c:
            owner = c.execute("SELECT user_id FROM vpn_keys WHERE id = ?", (key_id,)).fetchone()[0]
        self.assertEqual(owner, real["id"])
        self.assertFalse(link_oauth_to_site_account(account["id"], 777000444))  # второй Telegram не привязать

    def test_admin_card_for_site_client(self):
        from database.requests import get_user_by_id
        from database.db_accounts import get_or_create_site_account_by_phone, get_or_create_placeholder_user_for_site_account
        from bot.handlers.admin.users_manage import _format_user_card
        account = get_or_create_site_account_by_phone("79990005566")
        user = get_user_by_id(get_or_create_placeholder_user_for_site_account(account["id"]))
        text, _ = _format_user_card(user)
        self.assertIn("Клиент сайта", text)
        self.assertIn("+79990005566", text)
        self.assertIn("сообщения не доставляются", text)
        self.assertNotIn("Username: @site_", text)
        from bot.keyboards.admin_users import user_view_kb
        buttons = lambda tg: [b.text for row in user_view_kb(tg, [], False).inline_keyboard for b in row]
        self.assertFalse(any("Написать" in t or "Найти на всех панелях" in t for t in buttons(-123)))
        self.assertTrue(any("Написать" in t for t in buttons(555)))


class SitePhoneLinkTest(unittest.TestCase):
    """Номер как второй способ входа: вход по нему открывает тот же аккаунт; чужой номер не привязать."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_linked_phone_login_and_conflict(self):
        from database.db_accounts import get_or_create_site_account, get_or_create_site_account_by_phone, set_account_phone
        yandex = get_or_create_site_account("yandex", "ya-777", email="a@ya.ru")
        self.assertTrue(set_account_phone(yandex["id"], "79990007788"))
        self.assertEqual(get_or_create_site_account_by_phone("79990007788")["id"], yandex["id"])  # тот же аккаунт
        phone_only = get_or_create_site_account_by_phone("79990009900")
        self.assertFalse(set_account_phone(yandex["id"], "79990009900"))  # номер занят аккаунтом «вход по телефону»
        self.assertNotEqual(phone_only["id"], yandex["id"])


class SitePhoneMergeTest(unittest.TestCase):
    """Номер уже есть у другого аккаунта: объединение без потерь, отказ, когда потери были бы."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_merge_phone_account_into_oauth(self):
        from database.db_accounts import (
            get_or_create_site_account, get_or_create_site_account_by_phone, get_or_create_placeholder_user_for_site_account,
            find_site_account_by_phone, make_phone_proof, verify_phone_proof, merge_site_account_into,
            get_site_account_by_id, phone_merge_blocker,
        )
        keep = get_or_create_site_account("yandex", "ya-merge", email="m@ya.ru")
        drop = get_or_create_site_account_by_phone("79991112233")
        drop_owner = get_or_create_placeholder_user_for_site_account(drop["id"])
        with get_db() as c:
            key_id = c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', '+30 days'))",
                               (drop_owner,)).lastrowid
        self.assertEqual(find_site_account_by_phone("79991112233", exclude_id=keep["id"])["id"], drop["id"])

        proof = make_phone_proof(keep["id"], drop["id"], "79991112233")
        self.assertEqual(verify_phone_proof(proof, keep["id"]), (drop["id"], "79991112233"))
        self.assertIsNone(verify_phone_proof(proof, drop["id"]))  # выдано другому аккаунту
        self.assertIsNone(verify_phone_proof(proof.replace("79991112233", "79990000000"), keep["id"]))  # подмена номера

        self.assertIsNone(merge_site_account_into(keep["id"], drop["id"], "79991112233"))
        keep_owner = get_site_account_by_id(keep["id"])["placeholder_user_id"]
        with get_db() as c:
            self.assertEqual(c.execute("SELECT user_id FROM vpn_keys WHERE id = ?", (key_id,)).fetchone()[0], keep_owner)
        self.assertIsNone(get_site_account_by_id(drop["id"]))
        self.assertEqual(get_or_create_site_account_by_phone("79991112233")["id"], keep["id"])  # вход по номеру — в keep

        google = get_or_create_site_account("google", "g-merge", email="g@gmail.com")
        self.assertIn("Google", phone_merge_blocker(keep, google))  # вход через Google пропал бы


class SitePhoneSyncTest(unittest.TestCase):
    """Номер из кабинета попадает в общий реестр (его видит бот), отвязка убирает связку."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_register_or_unregister(self):
        from database.db_accounts import (
            get_or_create_site_account, get_site_account_by_id, set_account_phone,
            clear_account_phone, phone_unlink_blocker, site_account_phone,
        )
        from bot.services.trial_phone_registry import (
            register_site_account_phone, unregister_site_account_phone,
            get_phone_for_site_account_id, get_phone_for_telegram_id,
        )
        account = get_or_create_site_account("google", "g-sync", email="s@gmail.com")
        self.assertTrue(set_account_phone(account["id"], "79996661234"))
        # без записи в реестр бот номер из кабинета не видит
        self.assertIsNone(get_phone_for_site_account_id(account["id"]))
        self.assertTrue(register_site_account_phone("79996661234", account["id"], 777001234))
        self.assertEqual(get_phone_for_site_account_id(account["id"]), "79996661234")
        self.assertEqual(get_phone_for_telegram_id(777001234), "79996661234")
        self.assertTrue(register_site_account_phone("79996661234", account["id"]))  # повтор — не ошибка
        self.assertTrue(register_site_account_phone("+7 (999) 666-12-34", account["id"]))  # тот же номер иначе записан
        # чужой аккаунт и чужой Telegram номер не перехватывают
        other = get_or_create_site_account("google", "g-sync-2", email="s2@gmail.com")
        self.assertFalse(register_site_account_phone("79996661234", other["id"]))
        self.assertFalse(register_site_account_phone("79996661234", account["id"], 777999999))

        # email останется — отвязать можно
        self.assertIsNone(phone_unlink_blocker(get_site_account_by_id(account["id"])))
        self.assertTrue(clear_account_phone(account["id"]))
        self.assertIsNone(site_account_phone(get_site_account_by_id(account["id"])))
        self.assertTrue(unregister_site_account_phone("79996661234", account["id"], 777001234))
        self.assertIsNone(get_phone_for_site_account_id(account["id"]))
        self.assertIsNone(get_phone_for_telegram_id(777001234))  # в боте номер тоже пропал
        self.assertFalse(unregister_site_account_phone("79996661234", account["id"]))  # уже отвязан

    def test_unlink_blockers(self):
        from database.db_accounts import (
            get_or_create_site_account, get_or_create_site_account_by_phone, get_site_account_by_id,
            set_account_phone, phone_unlink_blocker,
        )
        phone_login = get_or_create_site_account_by_phone("79996665234")
        self.assertIn("входите по этому номеру", phone_unlink_blocker(phone_login))

        bare = get_or_create_site_account("telegram", "tg-bare")
        self.assertTrue(set_account_phone(bare["id"], "79996665222"))
        self.assertIn("единственный способ", phone_unlink_blocker(get_site_account_by_id(bare["id"])))
        self.assertIsNone(phone_unlink_blocker({**get_site_account_by_id(bare["id"]), "email": "x@example.com"}))
        self.assertIn("не привязан", phone_unlink_blocker({"provider": "google", "email": "x@example.com"}))


class ContactRebindAfterUnlinkTest(unittest.TestCase):
    """Отвязанный телефон/почта должны отдаваться другому аккаунту
    после подтверждения (звонком / кодом на новый адрес)."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_phone_login_account_unbinds_and_phone_becomes_free(self):
        from database.db_accounts import (
            clear_account_phone, find_site_account_by_phone, get_or_create_site_account,
            get_or_create_site_account_by_phone, get_site_account_by_id,
            phone_unlink_blocker, set_account_phone, site_account_phone,
        )
        acc = get_or_create_site_account_by_phone("79998887766")
        with get_db() as conn:
            conn.execute("UPDATE site_accounts SET telegram_id = 777111222 WHERE id = ?", (acc["id"],))
        # вход по номеру + Telegram: отвязка разрешена и номер фактически свободен
        self.assertIsNone(phone_unlink_blocker(get_site_account_by_id(acc["id"])))
        self.assertTrue(clear_account_phone(acc["id"]))
        updated = get_site_account_by_id(acc["id"])
        self.assertIsNone(site_account_phone(updated))
        self.assertNotEqual(updated["provider"], "phone")
        other = get_or_create_site_account("google", "g-rebind", email="rebind@example.com")
        self.assertTrue(set_account_phone(other["id"], "79998887766"))
        self.assertIsNone(find_site_account_by_phone("79998887766", exclude_id=other["id"]))

    def test_bot_deny_clears_site_account_too(self):
        from database.db_accounts import (
            get_or_create_site_account, get_or_create_site_account_by_phone,
            get_site_account_by_id, set_account_phone, site_account_phone,
        )
        from bot.services.trial_phone_registry import (
            get_phone_for_telegram_id, register_site_account_phone,
            unbind_phone_from_verified_owner,
        )
        acc = get_or_create_site_account_by_phone("79995554433")
        self.assertTrue(register_site_account_phone("79995554433", acc["id"], 777333444))
        self.assertTrue(unbind_phone_from_verified_owner("79995554433", 777333444))
        self.assertIsNone(get_phone_for_telegram_id(777333444))
        self.assertIsNone(site_account_phone(get_site_account_by_id(acc["id"])))
        other = get_or_create_site_account("google", "g-rebind-2", email="rebind2@example.com")
        self.assertTrue(set_account_phone(other["id"], "79995554433"))

    def test_stranger_cannot_unbind_someones_phone(self):
        from database.db_accounts import (
            get_or_create_site_account_by_phone, get_site_account_by_id, site_account_phone,
        )
        from bot.services.trial_phone_registry import register_site_account_phone, unbind_phone_from_verified_owner
        acc = get_or_create_site_account_by_phone("79994443322")
        self.assertTrue(register_site_account_phone("79994443322", acc["id"], 777555666))
        self.assertFalse(unbind_phone_from_verified_owner("79994443322", 999999999))
        self.assertEqual(site_account_phone(get_site_account_by_id(acc["id"])), "79994443322")

    def test_unbound_email_can_be_bound_to_other_account(self):
        from database.requests import (
            clear_account_email, email_taken, get_or_create_site_account, set_account_email,
        )
        acc = get_or_create_site_account("email", "rebind-mail@example.com", email="rebind-mail@example.com")
        with get_db() as conn:
            conn.execute("UPDATE site_accounts SET telegram_id = 777777888 WHERE id = ?", (acc["id"],))
        self.assertTrue(clear_account_email(acc["id"]))
        self.assertFalse(email_taken("rebind-mail@example.com"))
        other = get_or_create_site_account("google", "g-rebind-mail", email="other@example.com")
        self.assertTrue(set_account_email(other["id"], "rebind-mail@example.com"))

    def test_confirmed_email_can_be_transferred_to_other_account(self):
        from database.requests import (
            find_email_owner_accounts, get_or_create_site_account, get_site_account_by_id,
            transfer_account_email,
        )
        old = get_or_create_site_account("email", "transfer-old@example.com", email="transfer-old@example.com")
        with get_db() as conn:
            conn.execute("UPDATE site_accounts SET telegram_id = 777999001 WHERE id = ?", (old["id"],))
        new = get_or_create_site_account("google", "g-transfer", email="g transfer@example.com")
        owners = find_email_owner_accounts("transfer-old@example.com", exclude_id=new["id"])
        self.assertEqual([o["id"] for o in owners], [old["id"]])
        self.assertTrue(transfer_account_email(old["id"], new["id"], "transfer-old@example.com"))
        updated_old = get_site_account_by_id(old["id"])
        updated_new = get_site_account_by_id(new["id"])
        self.assertIsNone(updated_old["email"])
        self.assertEqual(updated_old["provider"], "telegram")  # вход не потерян
        self.assertEqual(updated_old["provider_user_id"], "777999001")
        self.assertEqual(updated_new["email"], "transfer-old@example.com")
        self.assertEqual(find_email_owner_accounts("transfer-old@example.com", exclude_id=new["id"]), [])


class FreeUnlinkedPhoneMigrationTest(unittest.TestCase):
    """v180: старые отвязки не должны блокировать номер у другого аккаунта."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_stale_phone_identity_and_registry_are_cleaned(self):
        from database.connection import get_db
        from database.migrations import migration_180
        from database.db_accounts import (
            get_or_create_site_account, get_or_create_site_account_by_phone,
            get_site_account_by_id, set_account_phone, site_account_phone,
        )
        acc = get_or_create_site_account_by_phone("79993332222")
        with get_db() as conn:
            # эмуляция старой отвязки: обнулили только phone, provider='phone' остался
            conn.execute("UPDATE site_accounts SET phone = NULL WHERE id = ?", (acc["id"],))
            conn.execute(
                "INSERT OR REPLACE INTO trial_verified_phones "
                "(phone_normalized, telegram_id, site_account_id) VALUES (?, NULL, ?)",
                ("79993332222", acc["id"]),
            )
            migration_180(conn)
        updated = get_site_account_by_id(acc["id"])
        self.assertIsNone(site_account_phone(updated))
        self.assertNotEqual(updated["provider"], "phone")
        other = get_or_create_site_account("google", "g-mig180", email="mig180@example.com")
        self.assertTrue(set_account_phone(other["id"], "79993332222"))
        with get_db() as conn:
            row = conn.execute(
                "SELECT id FROM trial_verified_phones WHERE phone_normalized = ?",
                ("79993332222",),
            ).fetchone()
        self.assertIsNone(row)


class StealthNodeTest(unittest.TestCase):
    """Изолированный stealth-узел: аддитивные файлы, без касания рабочих конфигов."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        import pathlib
        cls.root = pathlib.Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location(
            "stealth_config", cls.root / "scripts/stealth_config.py"
        )
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_config_is_valid_and_isolated(self):
        cfg = self.mod.build_config(
            target="example.com:443", port=2096, private_key="PRIVATE",
            uuids=["11111111-1111-4111-8111-111111111111"],
            short_id="a1b2c3d4e5f60718", spider_x="/stealth-1",
            listen="0.0.0.0", log_file="/var/log/eclipse-stealth/xray.log",
        )
        self.assertEqual(cfg["inbounds"][0]["tag"], "stealth-reality")
        self.assertEqual(cfg["inbounds"][0]["port"], 2096)
        stream = cfg["inbounds"][0]["streamSettings"]
        self.assertEqual(stream["network"], "raw")
        self.assertEqual(stream["security"], "reality")
        reality = stream["realitySettings"]
        self.assertEqual(reality["target"], "example.com:443")
        self.assertEqual(reality["serverNames"], ["example.com"])
        self.assertEqual(reality["shortIds"], ["a1b2c3d4e5f60718"])
        self.assertEqual(reality["spiderX"], "/stealth-1")
        self.assertNotIn("api", cfg)  # не конфликтуем с основным Xray

    def test_config_generator_creates_unique_ids(self):
        cfg = self.mod.build_config(
            target="example.com:443", port=2096, private_key="PRIVATE",
            uuids=["11111111-1111-4111-8111-111111111111"],
            short_id=None, spider_x=None, listen="0.0.0.0", log_file="/tmp/x.log",
        )
        reality = cfg["inbounds"][0]["streamSettings"]["realitySettings"]
        self.assertEqual(len(reality["shortIds"][0]), 16)
        self.assertTrue(reality["spiderX"].startswith("/"))

    def test_vless_outbound_chain_is_built(self):
        cfg = self.mod.build_config(
            target="example.com:443", port=2096, private_key="PRIVATE",
            uuids=["11111111-1111-4111-8111-111111111111"],
            short_id="a1b2c3d4e5f60718", spider_x="/stealth-1",
            listen="0.0.0.0", log_file="/tmp/x.log",
            outbound_link=(
                "vless://22222222-2222-4222-8222-222222222222@ro.example.com:443"
                "?security=reality&sni=ro-site.com&pbk=PUBKEY&fp=chrome"
                "&flow=xtls-rprx-vision&type=raw#RO"
            ),
        )
        exit_out = cfg["outbounds"][0]
        self.assertEqual(exit_out["tag"], "ro-exit")
        self.assertEqual(exit_out["settings"]["vnext"][0]["address"], "ro.example.com")
        self.assertEqual(exit_out["settings"]["vnext"][0]["port"], 443)
        vless_user = exit_out["settings"]["vnext"][0]["users"][0]
        self.assertEqual(vless_user["flow"], "xtls-rprx-vision")
        self.assertEqual(vless_user["encryption"], "none")
        self.assertEqual(exit_out["streamSettings"]["realitySettings"]["serverName"], "ro-site.com")
        self.assertEqual(cfg["routing"]["rules"][0]["outboundTag"], "ro-exit")
        self.assertEqual(cfg["outbounds"][1]["tag"], "direct")

    def test_ss_outbound_chain_is_built(self):
        import base64
        userinfo = base64.b64encode(b"aes-256-gcm:secret").decode()
        link = f"ss://{userinfo}@ro.example.com:8388#RO"
        out = self.mod.build_outbound(link)
        self.assertEqual(out["protocol"], "shadowsocks")
        srv = out["settings"]["servers"][0]
        self.assertEqual((srv["address"], srv["port"], srv["method"], srv["password"]),
                         ("ro.example.com", 8388, "aes-256-gcm", "secret"))

    def test_setup_script_parses_real_xray_x25519_output(self):
        script = (self.root / "scripts/stealth_node_setup.sh").read_text(encoding="utf-8")
        self.assertIn("/PrivateKey|Private key/", script)
        self.assertIn("/PublicKey|Public key/", script)

    def test_setup_script_does_not_stop_default_xray(self):
        script = (self.root / "scripts/stealth_node_setup.sh").read_text(encoding="utf-8")
        self.assertIn("DISABLE_DEFAULT_XRAY", script)
        self.assertGreaterEqual(script.count("systemctl disable --now xray.service"), 1)
        # строка остановки ДОЛЖНА быть только под явным флагом, без else-ветки
        self.assertIn('if [ "${DISABLE_DEFAULT_XRAY:-0}" = "1" ]', script)

    def test_setup_script_never_writes_production_config(self):
        script = (self.root / "scripts/stealth_node_setup.sh").read_text(encoding="utf-8")
        self.assertIn("/etc/eclipse-stealth", script)
        self.assertIn("eclipse-stealth.service", script)
        self.assertIn('--out "$CONFIG_FILE"', script)
        # рабочий конфиг 3x-ui упоминается только в комментарии «не трогает»
        self.assertNotIn('> /usr/local/etc/xray/config.json', script)

    def test_runbook_and_canary_exist(self):
        self.assertTrue((self.root / "docs/STEALTH_NODE.md").is_file())
        self.assertTrue((self.root / "scripts/stealth_canary.ps1").is_file())


class AdminContactEditTest(unittest.TestCase):
    """Кнопки смены контактов в карточке админки и корректный вызов safe_edit_or_send."""

    def test_user_card_has_contact_buttons(self):
        from bot.keyboards.admin_users import user_view_kb
        kb = user_view_kb(123456789, [], False)
        texts = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn('📞 Телефон', texts)
        self.assertIn('✉️ Почта', texts)

    def test_contact_helpers_are_exported_from_requests(self):
        from database import requests
        for name in (
            'set_account_phone', 'clear_account_phone', 'find_site_account_by_phone',
            'site_account_phone', 'get_site_account_by_id', 'get_site_account_by_telegram_id',
            'get_site_account_by_placeholder_user_id', 'clear_account_email',
            'set_account_email', 'find_email_owner_accounts',
        ):
            self.assertTrue(hasattr(requests, name), f'{name} не экспортирован из database.requests')

    def test_safe_edit_or_send_calls_have_no_parse_mode_kwarg(self):
        # safe_edit_or_send сам хардкодит HTML; лишний kwarg роняет обработчик
        # нажатия кнопки ("что-то пошло не так").
        import ast
        import pathlib
        path = pathlib.Path(__file__).resolve().parents[1] / 'bot/handlers/admin/users_manage.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == 'safe_edit_or_send':
                self.assertNotIn(
                    'parse_mode', [kw.arg for kw in node.keywords],
                    f'safe_edit_or_send с parse_mode на строке {node.lineno}',
                )


class CabinetPhoneTest(unittest.TestCase):
    """Карточка «Личный кабинет» в боте показывает номер, привязанный в кабинете сайта."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_format_phone(self):
        from bot.services.client_cabinet import format_phone
        self.assertEqual(format_phone("79996664455"), "+7 999 666-44-55")
        self.assertEqual(format_phone("+7 (999) 666-44-55"), "+7 999 666-44-55")
        self.assertEqual(format_phone("89996664455"), "+7 999 666-44-55")
        self.assertEqual(format_phone("380501112233"), "+380501112233")
        self.assertEqual(format_phone(""), "")
        self.assertEqual(format_phone(None), "")

    def test_collect_shows_synced_phone(self):
        from bot.services import client_cabinet as cab
        from bot.services.trial_phone_registry import link_phone
        from database.requests import get_or_create_user
        get_or_create_user(777006, username="cab_phone")
        self.assertTrue(link_phone("79996664455", 777006))
        data = cab.collect(777006)
        self.assertEqual(data["phone"], "+7 999 666-44-55")
        self.assertIn("📱 Телефон", cab.build_html(data))
        self.assertIn("+7 999 666-44-55", cab.build_fallback(data))

    def test_collect_falls_back_to_site_account(self):
        from bot.services import client_cabinet as cab
        from database.db_accounts import get_or_create_site_account, link_oauth_to_site_account, set_account_phone
        account = get_or_create_site_account("telegram", "tg-cab-phone")
        self.assertTrue(link_oauth_to_site_account(account["id"], 777007))
        self.assertTrue(set_account_phone(account["id"], "79996667788"))
        self.assertEqual(cab.collect(777007)["phone"], "+7 999 666-77-88")
        self.assertEqual(cab.collect(777008)["phone"], "")  # у остальных телефона нет


class PhoneNormalizationTest(unittest.TestCase):
    """Номер без кода страны — тот же человек: «909…» не должен создавать второй аккаунт."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_normalize_without_country_code(self):
        from bot.services.trial_phone_registry import normalize_phone
        self.assertEqual(normalize_phone("9099638727"), "79099638727")
        self.assertEqual(normalize_phone("79099638727"), "79099638727")
        self.assertEqual(normalize_phone("+7 (909) 963-87-27"), "79099638727")
        self.assertEqual(normalize_phone("89099638727"), "79099638727")
        self.assertEqual(normalize_phone("380501112233"), "380501112233")  # чужая страна не трогаем
        self.assertEqual(normalize_phone(""), "")

    def test_phone_login_finds_same_account_without_country_code(self):
        from database.db_accounts import get_or_create_site_account_by_phone
        account = get_or_create_site_account_by_phone("79002233445")
        self.assertEqual(get_or_create_site_account_by_phone("9002233445")["id"], account["id"])


class PhoneMergeMigrationTest(unittest.TestCase):
    """Миграция v178: дубль, созданный номером без +7, вливается в аккаунт с подпиской."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_migration_merges_countryless_duplicate(self):
        from database.connection import get_db
        from database.migrations import migration_178
        from database.requests import get_or_create_user
        from database.db_accounts import (
            get_or_create_site_account, link_oauth_to_site_account, get_site_account_by_id,
        )

        telegram_id = 777911001
        user, _ = get_or_create_user(telegram_id, username="phone_merge_mig")
        canon = get_or_create_site_account("phone", "79001234567")
        self.assertTrue(link_oauth_to_site_account(canon["id"], telegram_id))
        duplicate = get_or_create_site_account("phone", "9001234567")
        with get_db() as c:
            key_id = c.execute(
                "INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', '+30 days'))",
                (user["id"],),
            ).lastrowid
            c.execute(
                "INSERT INTO anonymous_purchases (order_id, tariff_id, claim_code, status, vpn_key_id, site_account_id) "
                "VALUES ('mig-178', 1, 'MIG1-781', 'paid', ?, ?)",
                (key_id, duplicate["id"]),
            )
            c.execute(
                "INSERT INTO trial_verified_phones (phone_normalized, telegram_id, site_account_id) VALUES (?, ?, ?)",
                ("9001234567", None, duplicate["id"]),
            )
            c.execute(
                "INSERT INTO trial_verified_phones (phone_normalized, telegram_id) VALUES (?, ?)",
                ("79001234567", telegram_id),
            )
            c.execute(
                "INSERT INTO trial_claims (identity_kind, identity_value, scope) VALUES ('phone', '9001234567', 'account')"
            )
            c.execute(
                "INSERT INTO trial_claims (identity_kind, identity_value, scope) VALUES ('phone', '79001234567', 'account')"
            )
            c.execute("UPDATE site_accounts SET placeholder_user_id = ? WHERE id = ?", (user["id"], canon["id"]))
            c.execute("UPDATE site_accounts SET placeholder_user_id = ? WHERE id = ?", (user["id"], duplicate["id"]))
            migration_178(c)

        # проверяем после коммита: запросы ниже идут отдельными соединениями
        with get_db() as c:
            # дубль сохранил сессию и получил личность канонического аккаунта
            survivor = c.execute("SELECT * FROM site_accounts WHERE id = ?", (duplicate["id"],)).fetchone()
            self.assertIsNotNone(survivor)
            self.assertEqual(survivor["provider_user_id"], "79001234567")
            self.assertEqual(survivor["phone"], "79001234567")
            self.assertEqual(survivor["telegram_id"], telegram_id)
            self.assertIsNone(c.execute("SELECT 1 FROM site_accounts WHERE id = ?", (canon["id"],)).fetchone())

            purchase = c.execute("SELECT site_account_id FROM anonymous_purchases WHERE order_id = 'mig-178'").fetchone()
            self.assertEqual(purchase["site_account_id"], duplicate["id"])

            registry = c.execute(
                "SELECT phone_normalized, site_account_id FROM trial_verified_phones "
                "WHERE phone_normalized IN ('9001234567', '79001234567')"
            ).fetchall()
            self.assertEqual(len(registry), 1)
            self.assertEqual(registry[0]["phone_normalized"], "79001234567")
            self.assertEqual(registry[0]["site_account_id"], duplicate["id"])

            claims = c.execute(
                "SELECT identity_value FROM trial_claims WHERE identity_kind = 'phone' "
                "AND identity_value IN ('9001234567', '79001234567')"
            ).fetchall()
            self.assertEqual([row["identity_value"] for row in claims], ["79001234567"])

    def test_migration_merges_oauth_canonical(self):
        from database.connection import get_db
        from database.migrations import migration_179
        from database.requests import get_or_create_user
        from database.db_accounts import (
            get_or_create_site_account, link_oauth_to_site_account, set_account_phone,
            get_or_create_placeholder_user_for_site_account,
        )

        telegram_id = 777911002
        user, _ = get_or_create_user(telegram_id, username="phone_merge_oauth")
        canon = get_or_create_site_account("google", "g-mig-179", email="g179@example.com")
        self.assertTrue(link_oauth_to_site_account(canon["id"], telegram_id))
        self.assertTrue(set_account_phone(canon["id"], "79005556677"))
        duplicate = get_or_create_site_account("phone", "9005556677")
        placeholder = get_or_create_placeholder_user_for_site_account(duplicate["id"])

        with get_db() as c:
            key_id = c.execute(
                "INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', '+30 days'))",
                (placeholder,),
            ).lastrowid
            c.execute(
                "INSERT INTO anonymous_purchases (order_id, tariff_id, claim_code, status, vpn_key_id, site_account_id) "
                "VALUES ('mig-179', 1, 'MIG1-791', 'paid', ?, ?)",
                (key_id, duplicate["id"]),
            )
            migration_179(c)

        with get_db() as c:
            self.assertIsNone(c.execute("SELECT 1 FROM site_accounts WHERE id = ?", (duplicate["id"],)).fetchone())
            kept = c.execute("SELECT * FROM site_accounts WHERE id = ?", (canon["id"],)).fetchone()
            self.assertEqual(kept["provider"], "google")  # вход через Google сохранён
            self.assertEqual(kept["phone"], "79005556677")
            self.assertEqual(kept["telegram_id"], telegram_id)
            purchase = c.execute("SELECT site_account_id FROM anonymous_purchases WHERE order_id = 'mig-179'").fetchone()
            self.assertEqual(purchase["site_account_id"], canon["id"])
            owner = c.execute("SELECT user_id FROM vpn_keys WHERE id = ?", (key_id,)).fetchone()
            self.assertEqual(owner["user_id"], user["id"])  # ключ переехал владельцу


class PhoneLoginNoticeTest(unittest.IsolatedAsyncioTestCase):
    """Уведомление о входе по номеру: «Это я» убирает сообщение, «Это не я» отвязывает номер."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    async def test_notification_has_both_buttons(self):
        from unittest.mock import AsyncMock, patch
        import bot.handlers.user.keys as keys
        bot = AsyncMock()
        with patch("bot.utils.runtime_state.get_bot_instance", return_value=bot):
            await keys.notify_phone_login_by_telegram_id(777920001, "+7 909 111-22-33")
        kb = bot.send_message.call_args.kwargs["reply_markup"]
        texts = [b.text for row in kb.inline_keyboard for b in row]
        self.assertEqual(texts, ["✅ Это я", "❌ Это не я"])
        datas = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertEqual(datas, ["phone_login_ok:79091112233", "phone_login_deny:79091112233"])

    async def test_ok_deletes_notification(self):
        from unittest.mock import AsyncMock, MagicMock
        import bot.handlers.user.keys as keys
        callback = MagicMock()
        callback.data = "phone_login_ok:79091112233"
        callback.from_user.id = 777920001
        callback.answer = AsyncMock()
        callback.message.delete = AsyncMock()
        await keys.handle_phone_login_ok(callback)
        callback.message.delete.assert_awaited_once()
        callback.answer.assert_awaited()

    async def test_deny_unlinks_and_explains_next_steps(self):
        from unittest.mock import AsyncMock, MagicMock
        from bot.services.trial_phone_registry import link_phone, get_phone_for_telegram_id
        import bot.handlers.user.keys as keys
        self.assertTrue(link_phone("79091112244", 777920002))
        callback = MagicMock()
        callback.data = "phone_login_deny:79091112244"
        callback.from_user.id = 777920002
        callback.answer = AsyncMock()
        callback.message.edit_text = AsyncMock()
        await keys.handle_phone_login_deny(callback)
        text = callback.message.edit_text.call_args.args[0]
        self.assertIn("Номер отвязан", text)
        self.assertIn("поддержку", text)  # что делать дальше
        self.assertIsNone(get_phone_for_telegram_id(777920002))

    async def test_deny_without_link_answers_alert(self):
        from unittest.mock import AsyncMock, MagicMock
        import bot.handlers.user.keys as keys
        callback = MagicMock()
        callback.data = "phone_login_deny:79091112255"
        callback.from_user.id = 777920003
        callback.answer = AsyncMock()
        callback.message.edit_text = AsyncMock()
        await keys.handle_phone_login_deny(callback)
        callback.message.edit_text.assert_not_awaited()
        self.assertTrue(callback.answer.call_args.kwargs.get("show_alert"))

    async def test_unlink_removes_empty_registry_row(self):
        from bot.services.trial_phone_registry import (
            link_phone, unlink_phone_from_telegram, get_phone_for_telegram_id,
        )
        from database.connection import get_db
        self.assertTrue(link_phone("79091112266", 777920004))
        self.assertTrue(unlink_phone_from_telegram("79091112266", 777920004))
        self.assertIsNone(get_phone_for_telegram_id(777920004))
        with get_db() as c:
            self.assertIsNone(
                c.execute("SELECT 1 FROM trial_verified_phones WHERE phone_normalized = '79091112266'").fetchone()
            )


class SiteEmailChangeTest(unittest.TestCase):
    """Смена почты: адрес переносится, у входа по почте переезжает и логин."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_change_email_keeps_login_method(self):
        from database.db_accounts import (
            get_or_create_site_account, get_site_account_by_id, set_account_email, email_taken,
        )
        google = get_or_create_site_account("google", "g-email-1", email="old1@example.com")
        self.assertTrue(set_account_email(google["id"], "new1@example.com"))
        updated = get_site_account_by_id(google["id"])
        self.assertEqual(updated["email"], "new1@example.com")
        self.assertEqual(updated["provider"], "google")  # вход не изменился
        self.assertEqual(updated["provider_user_id"], "g-email-1")
        self.assertTrue(email_taken("new1@example.com", exclude_id=0))
        self.assertFalse(email_taken("new1@example.com", exclude_id=google["id"]))

    def test_change_email_moves_email_login(self):
        from database.db_accounts import (
            get_or_create_site_account, get_site_account_by_id, set_account_email,
        )
        mail = get_or_create_site_account("email", "old2@example.com", email="old2@example.com")
        self.assertTrue(set_account_email(mail["id"], "new2@example.com"))
        updated = get_site_account_by_id(mail["id"])
        # иначе старый адрес продолжал бы входить в аккаунт
        self.assertEqual(updated["provider_user_id"], "new2@example.com")
        self.assertEqual(updated["email"], "new2@example.com")

    def test_email_of_another_account_is_taken(self):
        from database.db_accounts import get_or_create_site_account, set_account_email, email_taken
        first = get_or_create_site_account("google", "g-email-3", email="first3@example.com")
        second = get_or_create_site_account("yandex", "y-email-3", email="second3@example.com")
        self.assertFalse(set_account_email(second["id"], "first3@example.com"))
        self.assertTrue(email_taken("first3@example.com", exclude_id=second["id"]))


class SmtpSettingsTest(unittest.TestCase):
    """SMTP: значения из админки важнее secrets.env, неполный набор — не настроено."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def tearDown(self):
        from database.db_settings import set_setting
        for key in ("smtp_host", "smtp_port", "smtp_user", "smtp_password", "smtp_from"):
            set_setting(key, "")

    def test_env_is_used_when_settings_empty(self):
        import os
        from unittest.mock import patch
        from bot.services.email_sender import smtp_config, is_email_configured
        env = {"SMTP_HOST": "env.mail.ru", "SMTP_PORT": "465", "SMTP_USER": "a@mail.ru",
               "SMTP_PASSWORD": "secret", "SMTP_FROM": "a@mail.ru"}
        with patch.dict(os.environ, env, clear=False):
            cfg = smtp_config()
            self.assertEqual(cfg["host"], "env.mail.ru")
            self.assertEqual(cfg["user"], "a@mail.ru")
            self.assertTrue(is_email_configured())

    def test_settings_override_env_per_field(self):
        import os
        from unittest.mock import patch
        from database.db_settings import set_setting
        from bot.services.email_sender import smtp_config
        env = {"SMTP_HOST": "env.mail.ru", "SMTP_PORT": "465", "SMTP_USER": "a@mail.ru",
               "SMTP_PASSWORD": "secret", "SMTP_FROM": "a@mail.ru"}
        with patch.dict(os.environ, env, clear=False):
            set_setting("smtp_host", "smtp.yandex.ru")
            set_setting("smtp_port", "587")
            cfg = smtp_config()
            self.assertEqual(cfg["host"], "smtp.yandex.ru")  # админка важнее
            self.assertEqual(cfg["port"], "587")
            self.assertEqual(cfg["user"], "a@mail.ru")       # остальное — из env

    def test_incomplete_config_is_not_configured(self):
        import os
        from unittest.mock import patch
        from bot.services.email_sender import is_email_configured, send_test_message
        env = {"SMTP_HOST": "env.mail.ru", "SMTP_USER": "a@mail.ru", "SMTP_FROM": "a@mail.ru"}
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("SMTP_PASSWORD", None)
            self.assertFalse(is_email_configured())
            with self.assertRaises(RuntimeError):
                send_test_message("a@mail.ru", "ECLIPSE")

    def test_admin_menu_shows_masked_password(self):
        import os
        from unittest.mock import patch
        from bot.keyboards.admin_settings import integrations_smtp_menu_kb
        env = {"SMTP_HOST": "env.mail.ru", "SMTP_PORT": "465", "SMTP_USER": "a@mail.ru",
               "SMTP_PASSWORD": "sWPIRR8mgiAhqJ0yVTfo", "SMTP_FROM": "a@mail.ru"}
        with patch.dict(os.environ, env, clear=False):
            texts = [b.text for row in integrations_smtp_menu_kb().inline_keyboard for b in row]
        self.assertTrue(any("smtp.mail.ru" in t or "env.mail.ru" in t for t in texts))
        self.assertFalse(any("sWPIRR8mgiAhqJ0yVTfo" in t for t in texts))  # пароль не показываем


class BrandedEmailTest(unittest.TestCase):
    """Письма уходят с HTML-версией в фирменном стиле, а не только текстом."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def _capture(self, func, *args):
        from unittest import mock
        sent = {}

        def fake_send(to, subject, body, html_body=None):
            sent.update(to=to, subject=subject, body=body, html=html_body)

        with mock.patch("bot.services.email_sender.send_message", fake_send), \
                mock.patch("bot.services.email_sender._site_url", lambda: "https://example.com"):
            func(*args)
        return sent

    def test_login_code_email_is_branded(self):
        from bot.services.email_sender import send_login_code
        sent = self._capture(send_login_code, "user@example.com", "123456", "ECLIPSE Unlimited")
        page = sent["html"]
        self.assertIn("123456", page)
        self.assertIn("ECLIPSE Unlimited", page)
        self.assertIn("https://example.com/static/logo.png", page)
        self.assertIn("Ваш код входа", page)
        self.assertIn("123456", sent["body"])  # текстовая версия тоже осталась
        self.assertNotIn("$", page)            # все подстановки шаблона закрыты

    def test_email_change_code_has_own_wording(self):
        from bot.services.email_sender import send_email_change_code
        sent = self._capture(send_email_change_code, "user@example.com", "777000", "ECLIPSE Unlimited")
        self.assertIn("подтверждение новой почты", sent["subject"])
        self.assertIn("Подтвердите новую почту", sent["html"])
        self.assertIn("777000", sent["html"])

    def test_test_message_has_no_code_block(self):
        from bot.services.email_sender import send_test_message
        sent = self._capture(send_test_message, "user@example.com", "ECLIPSE Unlimited")
        self.assertIn("Почта настроена", sent["html"])
        self.assertNotIn("letter-spacing:9px", sent["html"])

    def test_message_has_text_and_html_parts(self):
        from bot.services.email_sender import _build_message
        msg = _build_message(
            "user@example.com", "noreply@example.com", "Тема", "текст", "<html><body>hi</body></html>",
        )
        self.assertEqual(msg.get_content_type(), "multipart/alternative")
        self.assertEqual([p.get_content_type() for p in msg.iter_parts()], ["text/plain", "text/html"])
        self.assertTrue(msg["Date"])
        self.assertTrue(msg["Message-ID"])

    def test_brand_and_code_are_escaped(self):
        from unittest import mock
        from bot.services.email_sender import render_email
        with mock.patch("bot.services.email_sender._site_url", lambda: "https://example.com"):
            page = render_email(
                "<b>Бренд</b>", subject="s", eyebrow="e", title="t", lead="l", code="<123>",
            )
        self.assertNotIn("<b>Бренд</b>", page)
        self.assertIn("&lt;b&gt;Бренд&lt;/b&gt;", page)
        self.assertIn("&lt;123&gt;", page)


class AdminUserContactSearchTest(unittest.TestCase):
    """Поиск пользователя в админке по почте и номеру телефона."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_find_account_by_email_any_case(self):
        from database.db_accounts import get_or_create_site_account, find_site_account_by_contact
        acc = get_or_create_site_account("google", "g-search-1", email="Search@Example.com")
        self.assertEqual(find_site_account_by_contact("search@example.com")["id"], acc["id"])
        self.assertEqual(find_site_account_by_contact("SEARCH@EXAMPLE.COM")["id"], acc["id"])

    def test_find_account_by_phone_any_format(self):
        from database.db_accounts import (
            get_or_create_site_account, set_account_phone, find_site_account_by_contact,
        )
        acc = get_or_create_site_account("phone", "79991234567")
        set_account_phone(acc["id"], "79991234567")
        for raw in ("+7 999 123-45-67", "8 999 123 45 67", "9991234567", "79991234567"):
            found = find_site_account_by_contact(raw)
            self.assertIsNotNone(found, raw)
            self.assertEqual(found["id"], acc["id"], raw)

    def test_unknown_contact_returns_none(self):
        from database.db_accounts import find_site_account_by_contact
        self.assertIsNone(find_site_account_by_contact("nobody-here@example.com"))
        self.assertIsNone(find_site_account_by_contact("0000000000"))

    def test_site_contact_resolves_placeholder_id(self):
        from bot.handlers.admin.users_list import _resolve_site_contact
        from database.db_accounts import get_or_create_site_account, set_account_email
        acc = get_or_create_site_account("yandex", "y-search-2")
        set_account_email(acc["id"], "placeholder@example.com")
        telegram_id = _resolve_site_contact("placeholder@example.com")
        self.assertIsNotNone(telegram_id)
        # без Telegram — служебный отрицательный ID клиента сайта
        self.assertLess(telegram_id, 0)


class DeleteUserEverywhereTest(unittest.IsolatedAsyncioTestCase):
    """Удаление клиента: ключи, платежи, аккаунт сайта, обращения — всё исчезает."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    async def test_delete_removes_all_user_data(self):
        import asyncio
        from database.connection import get_db
        from database.requests import (
            get_or_create_user, get_user_by_telegram_id, get_or_create_site_account,
            create_support_thread,
        )
        from bot.services.user_cleanup import delete_user_everywhere

        telegram_id = 987654321
        user, _ = get_or_create_user(telegram_id, username="deleteme")
        user_id = user["id"]
        account = get_or_create_site_account("google", "g-delete-1", email="delete@example.com")

        with get_db() as conn:
            conn.execute(
                "INSERT INTO servers (name, host, port, login, password, web_base_path, is_active) "
                "VALUES ('test-server', '', 2053, 'u', 'p', '/', 0)"
            )
            server_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO tariffs (name, duration_days, price_cents, price_stars, price_rub, is_active) "
                "VALUES ('test-tariff', 30, 10000, 0, 100, 1)"
            )
            tariff_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO vpn_keys (user_id, server_id, tariff_id, panel_email, client_uuid, expires_at) "
                "VALUES (?, ?, ?, 'del@panel', 'uuid-del', datetime('now', '+30 days'))",
                (user_id, server_id, tariff_id),
            )
            conn.execute(
                "INSERT INTO payments (user_id, order_id, amount_cents, status) "
                "VALUES (?, 'order-delete-1', 10000, 'succeeded')",
                (user_id,),
            )
            conn.execute(
                "INSERT INTO balance_operations (user_id, operation_type, delta_cents, balance_before, balance_after, source) "
                "VALUES (?, 'credit', 500, 0, 500, 'admin')",
                (user_id,),
            )
            conn.execute(
                "UPDATE site_accounts SET telegram_id = ?, phone = '79990001122' WHERE id = ?",
                (telegram_id, account["id"]),
            )
            conn.execute(
                "INSERT INTO trial_verified_phones (phone_normalized, telegram_id, site_account_id) "
                "VALUES ('79990001122', ?, ?)",
                (telegram_id, account["id"]),
            )
        create_support_thread(telegram_id, initiator_type="user")

        report = await delete_user_everywhere(telegram_id)

        self.assertIsNotNone(report)
        self.assertEqual(report["keys"], 1)
        self.assertEqual(report["accounts"], 1)
        self.assertIsNone(get_user_by_telegram_id(telegram_id))
        with get_db() as conn:
            for table, column, value in (
                ("vpn_keys", "user_id", user_id),
                ("payments", "user_id", user_id),
                ("balance_operations", "user_id", user_id),
                ("site_accounts", "id", account["id"]),
                ("trial_verified_phones", "telegram_id", telegram_id),
                ("support_threads", "user_telegram_id", telegram_id),
            ):
                left = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (value,)).fetchone()[0]
                self.assertEqual(left, 0, f"остались строки в {table}")

    async def test_delete_unknown_user_returns_none(self):
        from bot.services.user_cleanup import delete_user_everywhere
        self.assertIsNone(await delete_user_everywhere(111111111))


class EmailLoginResolveTest(unittest.TestCase):
    """Вход по почте подтягивает существующий аккаунт с подпиской, как номер телефона."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_prefers_telegram_linked_account(self):
        from database.requests import (
            get_or_create_user, get_or_create_site_account, resolve_email_login_account,
        )
        from database.connection import get_db

        user, _ = get_or_create_user(111222333, username="email-login")
        account = get_or_create_site_account("google", "g-email-login", email="login1@example.com")
        with get_db() as conn:
            conn.execute(
                "UPDATE site_accounts SET telegram_id = ? WHERE id = ?", (111222333, account["id"])
            )
        resolved = resolve_email_login_account("Login1@Example.com")
        self.assertEqual(resolved["id"], account["id"])
        self.assertEqual(resolved["telegram_id"], 111222333)

    def test_merges_separate_email_account_and_keeps_its_purchases(self):
        from database.requests import (
            get_or_create_user, get_or_create_site_account, resolve_email_login_account,
        )
        from database.connection import get_db

        get_or_create_user(111222444, username="email-login-2")
        telegram_account = get_or_create_site_account("telegram", "111222444", email="login2@example.com")
        email_account = get_or_create_site_account("email", "login2@example.com", email="login2@example.com")
        with get_db() as conn:
            conn.execute(
                "UPDATE site_accounts SET telegram_id = ? WHERE id = ?", (111222444, telegram_account["id"])
            )
            conn.execute(
                "INSERT INTO anonymous_purchases (order_id, tariff_id, claim_code, status, site_account_id) "
                "VALUES ('order-emaillogin-2', 1, 'CLAIM2', 'paid', ?)",
                (email_account["id"],),
            )

        resolved = resolve_email_login_account("login2@example.com")
        self.assertEqual(resolved["id"], telegram_account["id"])
        with get_db() as conn:
            left = conn.execute(
                "SELECT COUNT(*) FROM site_accounts WHERE id = ?", (email_account["id"],)
            ).fetchone()[0]
            moved = conn.execute(
                "SELECT site_account_id FROM anonymous_purchases WHERE order_id = 'order-emaillogin-2'"
            ).fetchone()[0]
        self.assertEqual(left, 0, "пустой email-аккаунт должен влиться в основной")
        self.assertEqual(moved, telegram_account["id"], "покупка должна переехать в основной аккаунт")

    def test_creates_email_account_for_new_address(self):
        from database.requests import resolve_email_login_account
        account = resolve_email_login_account("brand-new@example.com")
        self.assertEqual(account["provider"], "email")
        self.assertEqual(account["email"], "brand-new@example.com")


class ClearAccountEmailTest(unittest.TestCase):
    """«❌ Это не я» на уведомлении о входе: почта отвязывается, вход по ней закрыт."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_email_login_account_switches_to_telegram(self):
        from database.requests import get_or_create_site_account, clear_account_email, get_site_account_by_id
        account = get_or_create_site_account("email", "revoke1@example.com", email="revoke1@example.com")
        from database.connection import get_db
        with get_db() as conn:
            conn.execute("UPDATE site_accounts SET telegram_id = 123456789 WHERE id = ?", (account["id"],))

        self.assertTrue(clear_account_email(account["id"]))
        updated = get_site_account_by_id(account["id"])
        self.assertIsNone(updated["email"])
        # вход по почте больше не совпадает ни с provider, ни с provider_user_id
        self.assertEqual(updated["provider"], "telegram")
        self.assertEqual(updated["provider_user_id"], "123456789")

    def test_oauth_account_just_loses_contact_email(self):
        from database.requests import get_or_create_site_account, clear_account_email, get_site_account_by_id
        account = get_or_create_site_account("google", "g-revoke-2", email="revoke2@example.com")
        self.assertTrue(clear_account_email(account["id"]))
        updated = get_site_account_by_id(account["id"])
        self.assertIsNone(updated["email"])
        self.assertEqual(updated["provider"], "google")  # вход через Google не страдает

    def test_unknown_account_returns_false(self):
        from database.requests import clear_account_email
        self.assertFalse(clear_account_email(999999))

    def test_unlink_invalidates_existing_sessions(self):
        """Старые cookie перестают работать сразу после «Это не я»."""
        import time
        from database.requests import get_or_create_site_account, clear_account_email
        from database.db_settings import get_setting
        from database.connection import get_db

        account = get_or_create_site_account("email", "revoke3@example.com", email="revoke3@example.com")
        key = "site_session_min_%d" % account["id"]
        with get_db() as conn:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        self.assertIsNone(get_setting(key))

        before = int(time.time())
        self.assertTrue(clear_account_email(account["id"]))
        after = int(time.time())
        value = get_setting(key)  # кэш должен быть сброшен, иначе вернётся None
        self.assertIsNotNone(value)
        self.assertTrue(before <= int(value) <= after)


class EmailUnlinkApiTest(unittest.TestCase):
    """Отвязка почты из кабинета и приложения: контактную — можно, единственный вход — нельзя."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def _post(self, account_id):
        import asyncio
        from aiohttp.test_utils import make_mocked_request
        from bot.webapp import server as sv

        async def run():
            req = make_mocked_request(
                "POST", "/",
                headers={
                    "Cookie": "site_session=" + sv._sign_session(account_id),
                    "Content-Type": "application/json",
                },
            )
            req._read_bytes = b"{}"
            return await sv.handle_public_account_unlink_email(req)

        return asyncio.run(run())

    def test_contact_email_is_unlinked(self):
        from database.requests import get_or_create_site_account, get_site_account_by_id
        account = get_or_create_site_account("google", "g-unlink-1", email="unlink1@example.com")
        resp = self._post(account["id"])
        self.assertEqual(resp.status, 200)
        self.assertIsNone(get_site_account_by_id(account["id"])["email"])

    def test_email_login_of_last_resort_is_kept(self):
        from database.requests import get_or_create_site_account, get_site_account_by_id
        account = get_or_create_site_account("email", "unlink2@example.com", email="unlink2@example.com")
        resp = self._post(account["id"])
        self.assertEqual(resp.status, 409)
        self.assertEqual(get_site_account_by_id(account["id"])["email"], "unlink2@example.com")


class PhoneBonusTest(unittest.IsolatedAsyncioTestCase):
    """Бонус за номер: только с лицензией «Бонусные дни», по умолчанию выключен, один раз."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    async def test_offer_and_single_grant(self):
        from unittest.mock import AsyncMock, patch
        from database.requests import get_or_create_user, set_setting
        import bot.handlers.user.keys as keys

        user, _ = get_or_create_user(777000555, username="bonus_user")
        with get_db() as c:
            c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', '+30 days'))", (user["id"],))
        active = patch("database.requests.get_first_active_key_for_user", return_value={"id": 1})
        licensed = patch("bot.services.license.is_feature_available", return_value=True)
        with get_db() as c:  # настройка по умолчанию (соседний тест мог её выставить)
            c.execute("DELETE FROM settings WHERE key = 'phone_bonus_days'")
        from database.db_settings import invalidate_settings_cache
        invalidate_settings_cache()
        with active, licensed:
            self.assertEqual(keys.phone_bonus_offer_days(777000555), 0)  # по умолчанию выключен
            set_setting("phone_bonus_days", "5")
            self.assertEqual(keys.phone_bonus_offer_days(777000555), 5)
        with active, patch("bot.services.license.is_feature_available", return_value=False):
            self.assertEqual(keys.phone_bonus_offer_days(777000555), 0)  # без лицензии — нет, бот работает как раньше
        grant = AsyncMock(return_value={"ok": True})
        with patch("bot.services.rewards.grant_days_to_first_active_key", grant), licensed:
            self.assertIn("+5 дн.", await keys._grant_phone_bonus(777000555))
            self.assertEqual(await keys._grant_phone_bonus(777000555), "")  # второй раз — нет
        grant.assert_awaited_once()
        with active, licensed:
            self.assertEqual(keys.phone_bonus_offer_days(777000555), 0)  # после начисления кнопки нет

    def test_admin_screen_and_stats(self):
        from unittest.mock import patch
        import bot.handlers.user.keys as keys
        from bot.keyboards.admin_misc import marketing_menu_kb
        from database.requests import set_setting
        self.assertIn("admin_phone_bonus", [b.callback_data for row in marketing_menu_kb().inline_keyboard for b in row])
        with get_db() as c:
            c.execute("INSERT OR IGNORE INTO trial_verified_phones (phone_normalized, telegram_id) VALUES ('79995550001', 777000666)")
        self.assertGreaterEqual(keys.phone_bonus_stats()["phones"], 1)
        with patch("bot.services.license.is_feature_available", return_value=True):
            set_setting("phone_bonus_days", "0")
            self.assertIn("выключен", keys._phone_bonus_admin_text())
            set_setting("phone_bonus_days", "5")
            self.assertIn("+5 дн.", keys._phone_bonus_admin_text())


class StartCleanChatTest(unittest.IsolatedAsyncioTestCase):
    """/start чистит переписку клиента: всё до команды, пачками по 100; админов не трогает."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    async def test_clean_ranges_and_admin(self):
        from unittest.mock import AsyncMock, patch
        from bot.services import main_menu_tracker as mt
        bot = AsyncMock()
        with patch("config.ADMIN_IDS", [111]):
            await mt.clean_chat_history(bot, 222, 222, 450)  # первая очистка: 300 сообщений назад
            batches = [c.kwargs["message_ids"] for c in bot.delete_messages.await_args_list]
            self.assertEqual(batches[0][0], 150)
            self.assertEqual(batches[-1][-1], 449)  # сама команда 450 остаётся
            self.assertTrue(all(len(b) <= 100 for b in batches))
            bot.delete_messages.reset_mock()
            await mt.clean_chat_history(bot, 222, 222, 460)  # следующая — с прошлой команды
            self.assertEqual(bot.delete_messages.await_args.kwargs["message_ids"], list(range(450, 460)))
            bot.delete_messages.reset_mock()
            await mt.clean_chat_history(bot, 111, 111, 500)  # чат админа не трогаем
            bot.delete_messages.assert_not_awaited()


class ThemesExclusiveTest(unittest.TestCase):
    """Темы не смешиваются: космическая и темы кабинета/витрины взаимоисключающие."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_switching(self):
        from database.db_settings import (set_cabinet_theme_id, set_shop_theme_id, get_cabinet_theme_id,
                                          get_shop_theme_id)
        from bot.services.main_screen import set_webapp_cosmic, webapp_cosmic_enabled
        set_cabinet_theme_id("vivid")
        set_shop_theme_id("rose")
        set_webapp_cosmic(True)
        self.assertEqual((get_cabinet_theme_id(), get_shop_theme_id()), ("classic", "classic"))
        set_cabinet_theme_id("sharp")
        self.assertFalse(webapp_cosmic_enabled())
        set_webapp_cosmic(True)
        set_shop_theme_id("aurora")
        self.assertFalse(webapp_cosmic_enabled())
        set_webapp_cosmic(True)
        set_cabinet_theme_id("classic")  # классическая тема космическую не выключает
        self.assertTrue(webapp_cosmic_enabled())

    def test_site_styles(self):
        from database.db_settings import (SITE_STYLES, CABINET_THEMES, SHOP_THEMES, set_site_style,
                                          get_site_style_id, set_cabinet_theme_id, get_shop_theme_id)
        from bot.services.main_screen import webapp_cosmic_enabled
        for sid, s in SITE_STYLES.items():
            self.assertIn(s["shop"], SHOP_THEMES, sid)
            self.assertIn(s["cabinet"], CABINET_THEMES, sid)
            set_site_style(sid)
            self.assertEqual(get_site_style_id(), sid)
            self.assertEqual(webapp_cosmic_enabled(), bool(s.get("cosmic")), sid)
        set_site_style("cosmic")
        set_site_style("pop")  # уход с «Космоса» выключает его
        self.assertFalse(webapp_cosmic_enabled())
        set_cabinet_theme_id("mono")  # ручная тонкая настройка — свой набор
        self.assertEqual((get_site_style_id(), get_shop_theme_id()), ("", "pop"))


class UpdateNoticeTest(unittest.IsolatedAsyncioTestCase):
    """После обновления админу — одно одноразовое сообщение со списком изменений и подсказкой про /start."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    async def test_single_tracked_message(self):
        from unittest.mock import AsyncMock, MagicMock, patch
        import main
        from database.requests import set_setting
        from bot.services import main_menu_tracker as mt
        set_setting("last_notified_deploy_commit", "aaa")
        bot = MagicMock()
        bot.send_message = AsyncMock(side_effect=lambda chat, text, **k: MagicMock(message_id=77, text=text))
        with patch("bot.utils.git_utils.get_current_commit", return_value="bbb"), \
                patch("bot.utils.git_utils.run_git_command", return_value=(True, "bbb Новое")) as git_log, \
                patch("config.ADMIN_IDS", [101, 202]):
            sent = await main._notify_admins_about_deploy(bot, restart_admin_id="101")
        self.assertEqual(sent, {101, 202})
        self.assertIn("--no-merges", git_log.call_args.args[0])  # служебные коммиты слияния не показываем
        texts = {c.args[0]: c.args[1] for c in bot.send_message.call_args_list}
        self.assertIn("/start", texts[101])
        self.assertNotIn("/start", texts[202])
        self.assertIn(77, mt._load_sensitive(101))  # уберётся при /start


class LicenseEndNoticeTest(unittest.IsolatedAsyncioTestCase):
    """Окончание лицензии: одно сообщение админам с кнопками «Купить» и «Ввести код»."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    async def test_ended_notice_once_with_buttons(self):
        from unittest.mock import AsyncMock, MagicMock, patch
        from bot.services import license_limits as ll
        from database.requests import set_setting
        set_setting("license_expires_at", "2020-01-01 00:00:00")
        set_setting("license_partner_name", "Тест (пробный)")
        set_setting("license_ended_notified", "")
        bot = MagicMock(); bot.send_message = AsyncMock()
        with patch("bot.services.license.get_license_key", return_value="KEY"), \
                patch.object(ll, "is_licensed", return_value=False), \
                patch.object(ll, "is_over_limits", return_value=False), \
                patch("bot.services.license.get_license_bot_username", return_value="srv_bot"), \
                patch("config.ADMIN_IDS", [7]):
            await ll.process_license_notices(bot)
            await ll.process_license_notices(bot)  # второй раз — уже не шлёт
        self.assertEqual(bot.send_message.call_count, 1)
        text = bot.send_message.call_args.args[1]
        self.assertIn("Пробный период закончился", text)
        kb = bot.send_message.call_args.kwargs["reply_markup"].inline_keyboard
        flat = [b for r in kb for b in r]
        self.assertEqual(flat[0].url, "https://t.me/srv_bot?start=buy_license")
        self.assertEqual(flat[1].callback_data, "my_license_enter_code")


class LicenseOfferTest(unittest.IsolatedAsyncioTestCase):
    """Владелец отправляет партнёру предложение купить лицензию — показ, потом отправка."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    async def test_preview_then_send(self):
        from unittest.mock import AsyncMock, MagicMock, patch
        import bot.handlers.admin.licenses as h
        from database.db_licenses import issue_trial_license, create_partner_license
        key = issue_trial_license(424242, "tg424242", 3, {"ai_assistant"})["license_key"]
        with get_db() as c:
            c.execute("UPDATE partner_licenses SET expires_at = '2020-01-02 00:00:00' WHERE license_key = ?", (key,))
        cb = MagicMock(); cb.from_user.id = 1; cb.answer = AsyncMock(); cb.bot.send_message = AsyncMock()
        with patch.object(h, "is_admin", return_value=True), \
                patch.object(h, "safe_edit_or_send", AsyncMock()) as edit, \
                patch.object(h, "show_license_detail", AsyncMock()):
            cb.data = f"license_offer:{key}"
            await h.license_offer(cb)
            self.assertIn("Пробный период закончился", edit.call_args.args[1])
            cb.bot.send_message.assert_not_called()  # сначала только показ
            cb.data = f"license_offer_send:{key}"
            await h.license_offer(cb)
            args, kw = cb.bot.send_message.call_args
            self.assertEqual(args[0], 424242)
            self.assertIn("02.01.2020", args[1])
            self.assertEqual(kw["reply_markup"].inline_keyboard[0][0].callback_data, "buy_license_open")
            manual = create_partner_license("Ручная", {"ai_assistant"}, 30)
            cb.bot.send_message.reset_mock()
            cb.data = f"license_offer_send:{manual}"
            await h.license_offer(cb)
            cb.bot.send_message.assert_not_called()  # кому писать — неизвестно

    async def test_relay_when_partner_never_started_bot(self):
        from unittest.mock import AsyncMock, MagicMock, patch
        import bot.handlers.admin.licenses as h
        import bot.webapp.server as srv
        from bot.services import license as lic_mod, license_limits as ll
        from database.db_licenses import issue_trial_license
        from database.requests import get_setting
        key = issue_trial_license(434343, "tg434343", 3, {"ai_assistant"})["license_key"]
        cb = MagicMock(); cb.from_user.id = 1; cb.answer = AsyncMock()
        cb.bot.send_message = AsyncMock(side_effect=Exception("Forbidden: bot can't initiate conversation"))
        cb.data = f"license_offer_send:{key}"
        with patch.object(h, "is_admin", return_value=True), patch.object(h, "safe_edit_or_send", AsyncMock()), \
                patch.object(h, "show_license_detail", AsyncMock()):
            await h.license_offer(cb)
        self.assertIn("собственном боте", cb.answer.call_args.args[0])
        self.assertIn("<b>", h._license_offer_text({"partner_name": "x (пробный)", "expires_at": "2020-01-01 00:00:00"}))
        self.assertNotIn("<", get_setting(f"license_notice:{key}", ""))  # в очереди — без HTML
        out = srv._attach_license_notice({"valid": False}, key)
        self.assertIn("Пробный период", out["notice"])
        self.assertNotIn("notice", srv._attach_license_notice({"valid": False}, key))  # отдаётся один раз
        lic_mod._save_server_notice(out["notice"])  # бот партнёра получил ответ
        bot = MagicMock(); bot.send_message = AsyncMock()
        with patch("bot.services.license.get_license_key", return_value=""), \
                patch.object(ll, "is_over_limits", return_value=False), \
                patch("bot.services.license.get_license_bot_username", return_value="srv_bot"), \
                patch("config.ADMIN_IDS", [9]):
            await ll.process_license_notices(bot)
        text = bot.send_message.call_args.args[1]
        self.assertTrue(text.startswith("<b>"))
        self.assertIn("Пробный период", text)
        self.assertEqual(get_setting("license_server_notice", ""), "")


class ReleaseNotesTest(unittest.TestCase):
    """Автоматический релиз: версии из CHANGELOG после прошлого релиза."""

    def test_notes(self):
        import importlib.util
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        spec = importlib.util.spec_from_file_location("rn", os.path.join(root, ".github", "scripts", "release_notes.py"))
        rn = importlib.util.module_from_spec(spec); spec.loader.exec_module(rn)
        log = "# X\n- **1.12** — в\n- **1.11** — б\n- **1.9** — а\n"
        tag, body = rn.notes(log, "v1.9")
        self.assertEqual(tag, "v1.12")
        self.assertIn("с 1.11 по 1.12", body)
        self.assertNotIn("1.9**", body)
        self.assertEqual(rn.notes(log, "v1.11"), ("v1.12", "- **1.12** — в"))
        self.assertIsNone(rn.notes(log, "v1.12"))


class SeoTest(unittest.IsolatedAsyncioTestCase):
    """SEO: robots.txt, sitemap.xml, описание и превью на витрине."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    async def test_robots_sitemap_head(self):
        from unittest.mock import patch
        from aiohttp.test_utils import TestClient, TestServer
        import bot.webapp.server as srv
        with patch("database.requests.get_effective_webapp_url", return_value="https://vpn.example"), \
                patch("database.requests.get_effective_brand_name", return_value="Луна <VPN>"), \
                patch("bot.services.license.is_feature_available", return_value=True):
            client = TestClient(TestServer(srv.create_web_app()))
            await client.start_server()
            try:
                robots = await (await client.get("/robots.txt")).text()
                self.assertIn("Disallow: /happ-sub/", robots)
                self.assertIn("Sitemap: https://vpn.example/sitemap.xml", robots)
                sm = await (await client.get("/sitemap.xml")).text()
                self.assertIn("<loc>https://vpn.example/shop</loc>", sm)
                shop = await (await client.get("/shop")).text()
                head = shop.split("</head>")[0]
                self.assertIn('<link rel="canonical" href="https://vpn.example/shop">', head)
                self.assertIn('name="description" content="Луна &lt;VPN&gt; — быстрый', head)
                self.assertNotIn("<VPN>", head.split("<title")[0] + head.split("</title>")[1])
                with patch("database.requests.is_welcome_page_enabled", return_value=True):
                    wl = await (await client.get("/welcome")).text()
                    sm2 = await (await client.get("/sitemap.xml")).text()
                self.assertIn("<title>Луна &lt;VPN&gt; — быстрый и надёжный VPN</title>", wl)
                self.assertIn('href="https://vpn.example/welcome"', wl)
                self.assertIn("/welcome</loc>", sm2)
            finally:
                await client.close()

    async def test_verification_file(self):
        from unittest.mock import patch
        from aiohttp.test_utils import TestClient, TestServer
        import bot.webapp.server as srv
        d = make_temp_dir()
        with open(os.path.join(d, "yandex_7306692f4273f3d0.html"), "w") as f:
            f.write("<html><body>Verification: 7306692f4273f3d0</body></html>")
        with patch.object(srv, "_VERIFICATION_DIR", d):
            client = TestClient(TestServer(srv.create_web_app()))
            await client.start_server()
            try:
                r = await client.get("/yandex_7306692f4273f3d0.html")
                self.assertEqual(r.status, 200)
                self.assertIn("Verification: 7306692f4273f3d0", await r.text())
                # чужой код не подтверждается: файла нет — 404
                self.assertEqual((await client.get("/yandex_aaaaaaaaaaaaaaaa.html")).status, 404)
            finally:
                await client.close()


class SubscriptionPageTest(unittest.TestCase):
    """Ссылка подписки в браузере — страница как в 3x-ui; приложениям — прежний список."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_browser_page_and_apps(self):
        import base64 as b64
        from unittest.mock import MagicMock, patch
        import bot.webapp.server as srv
        req = lambda ua, acc: MagicMock(headers={"User-Agent": ua, "Accept": acc})
        self.assertTrue(srv._is_browser_request(req("Mozilla/5.0 (iPhone)", "text/html,*/*")))
        self.assertFalse(srv._is_browser_request(req("Happ/4.3.0", "*/*")))
        self.assertFalse(srv._is_browser_request(req("Mozilla/5.0", "*/*")))  # v2rayN и т.п. HTML не просят
        vm = b64.b64encode(json.dumps({"ps": "DE"}).encode()).decode()
        body = b64.b64encode(("vless://u@h:443#NL%20%3C%2Fscript%3E\nvmess://" + vm).encode())
        cfgs = srv._parse_sub_configs(body)
        self.assertEqual([(c["proto"], c["name"]) for c in cfgs], [("vless", "NL </script>"), ("vmess", "DE")])
        awg = b64.urlsafe_b64encode(b"[Interface]\n# RU AWG\n[Peer]\nEndpoint = 1.2.3.4:51820\n").decode().rstrip("=")
        c = srv._parse_sub_configs(("vless://u@h:8443?type=xhttp&security=reality#R\ntuic://u@h:443#T\nvpn://" + awg).encode())
        self.assertEqual([(x["proto"], x["net"], x["sec"], x["port"], x["name"]) for x in c],
                         [("vless", "XHTTP", "REALITY", "8443", "R"), ("tuic", "QUIC", "TLS", "443", "T"), ("vpn", "", "", "51820", "RU AWG")])
        awg2 = b64.urlsafe_b64encode(b"# RU AWG FI-user_ab12\n").decode().rstrip("=")
        self.assertEqual(srv._parse_sub_configs(("vpn://" + awg2).encode(), ["user_ab12"])[0]["name"], "RU AWG FI")
        with patch("bot.services.license.is_feature_available", return_value=False):
            resp = srv._subscription_page({"custom_name": "</script><b>", "expires_at": "2099-01-01 00:00:00"}, body,
                                          "https://s.example/happ-sub/X", "bot", False, None,
                                          {"subscription-userinfo": "upload=5; download=7; total=0"}, None)
        html = resp.text
        self.assertEqual(html.count("</script>"), 1)  # только собственный скрипт страницы
        # в адресе страницы лежит секрет подписки, поэтому сторонней аналитики тут быть не должно
        self.assertNotIn("mc.yandex.ru", html)
        self.assertNotIn("ym(114852939", html)
        self.assertNotIn("</script><b>", html)  # данные не закрывают тег скрипта
        data = json.loads(html.split("const D = ", 1)[1].split(";\n", 1)[0])
        self.assertEqual((data["upload"], data["download"]), (5, 7))
        self.assertEqual(data["import"], {"happ": False, "incy": False})
        self.assertEqual(resp.headers["X-Robots-Tag"], "noindex, nofollow")

    def test_support_link_prefers_site_ai(self):
        from unittest.mock import MagicMock, patch
        import bot.webapp.server as srv
        req = MagicMock(cookies={})
        with patch("bot.services.site_ai.public_config", return_value={"enabled": True}):
            self.assertEqual(srv._site_ai_support_url(req, "https://s.example/"), "https://s.example/shop#ai")
        with patch("bot.services.site_ai.public_config", return_value={"enabled": False}):
            self.assertEqual(srv._site_ai_support_url(req, "https://s.example"), "")  # тогда — живой админ в боте
        self.assertEqual(srv._site_ai_support_url(req, ""), "")


class SecurityHardeningTest(unittest.IsolatedAsyncioTestCase):
    """Защита сайта и данных: лимит звонков, заголовки, данные для ИИ, журнал сроков."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    async def test_phone_calls_global_cap_and_headers(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        import bot.webapp.server as srv
        from bot.webapp import ratelimit
        from database.requests import set_setting
        ratelimit._BUCKETS.clear()
        set_setting("phone_calls_hour_limit", "2")
        ok = AsyncMock(side_effect=lambda request: web.json_response({"status": "ok"}))  # новый ответ на каждый запрос
        alert = AsyncMock()
        with patch.object(srv, "_handle_public_auth_phone_request_impl", ok), \
                patch.object(srv, "_alert_phone_cap", alert), \
                patch("bot.services.license.is_feature_available", return_value=True):
            client = TestClient(TestServer(srv.create_web_app()))
            await client.start_server()
            try:
                codes = []
                for i in range(4):  # разные адреса и номера — лимиты на адрес и номер не срабатывают
                    with patch.object(srv, "_get_client_ip", return_value=f"10.0.0.{i}"):
                        r = await client.post("/api/public/auth/phone/request", json={"phone": f"7999000000{i}"})
                        codes.append(r.status)
                self.assertEqual(codes, [200, 200, 429, 429])
                await asyncio.sleep(0)
                self.assertEqual(alert.await_count, 1)  # одно уведомление админу, не на каждый отказ
                r = await client.get("/")
                for h in ("Strict-Transport-Security", "X-Content-Type-Options", "Referrer-Policy",
                          "Content-Security-Policy", "Permissions-Policy"):
                    self.assertIn(h, r.headers)
                self.assertIn("frame-ancestors", r.headers["Content-Security-Policy"])
            finally:
                await client.close()
        ratelimit._BUCKETS.clear()
        set_setting("phone_calls_hour_limit", "100")

    def test_ai_profile_hides_link_and_pii(self):
        import openai
        from unittest.mock import patch
        with patch.object(openai, "AsyncOpenAI", lambda *a, **k: None):
            import ai_support_main as a
        p = {"found": True, "user": {"first_name": "Иван", "last_name": "Петров", "username": "ivan_p", "referred_by": 5},
             "referred_by_username": "friend",
             "keys": [{"id": 22, "sub_url": "https://site/happ-sub/SECRET123", "expires_at": "2031-01-01"}], "payments": []}
        text = a._format_customer_profile(p)
        for secret in ("SECRET123", "Петров", "ivan_p", "friend"):
            self.assertNotIn(secret, text)
        self.assertIn("Иван", text)
        self.assertEqual(a._restore_links("ссылка: [[ССЫЛКА_КЛЮЧА_22]]", p), "ссылка: https://site/happ-sub/SECRET123")
        # ИИ оформляет ссылку по-разному: в href, Markdown — после фильтра HTML ссылка должна остаться рабочей
        for raw in ('<a href="[[ССЫЛКА_КЛЮЧА_22]]">ключ</a>', '[ключ]([[ССЫЛКА_КЛЮЧА_22]])'):
            self.assertEqual(a._restore_links(a._sanitize_reply(raw), p), '<a href="https://site/happ-sub/SECRET123">ключ</a>')
        self.assertNotIn("javascript", a._sanitize_reply('<a href="javascript:alert(1)">x</a>'))

    async def test_expiry_audit_log(self):
        from unittest.mock import AsyncMock, patch
        from database.requests import get_or_create_user
        from database.db_business_operations import get_key_operation_history
        import bot.services.key_lifecycle as kl
        user, _ = get_or_create_user(777000888, username="audit_user")
        with get_db() as c:
            key_id = c.execute("INSERT INTO vpn_keys (user_id, tariff_id, expires_at) VALUES (?, 1, datetime('now', '+100 days'))",
                               (user["id"],)).lastrowid
        with patch("bot.services.vpn_api.sync_key_to_panel_state", AsyncMock(return_value={"ok": 1, "errors": 0})), \
                patch("bot.services.vpn_api.restore_traffic_limit_in_db", return_value=True):
            await kl.renew_key_access(key_id, -30, source="admin", reference_id="111")
            await kl.renew_key_access(key_id, 365, source="payment", reference_id="ord1")
        hist = get_key_operation_history(key_id)
        self.assertEqual(len(hist), 1)  # продление после оплаты в истории — как сама оплата, без дубля
        op = hist[0]
        self.assertEqual((op["operation_source"], op["delta_days"]), ("admin", -30))
        self.assertEqual(op["reason"], "Изменение срока администратором")  # id админа клиенту не показываем
        self.assertNotIn("111", op["reason"])
        self.assertTrue(op["expires_before"] > op["expires_after"])
        with get_db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM key_operation_log WHERE vpn_key_id = ? AND source = 'payment'",
                                       (key_id,)).fetchone()[0], 1)  # в базе запись об оплате есть


class NvidiaFallbackLaneTest(unittest.IsolatedAsyncioTestCase):
    """NVIDIA NIM — дополнительный лейн: подключается только при наличии
    ключа, стоит последним и не получает Groq-специфичных полей запроса."""

    @classmethod
    def setUpClass(cls):
        run_migrations()

    def _module(self):
        import openai
        from unittest.mock import patch
        with patch.object(openai, "AsyncOpenAI", lambda *a, **k: None):
            import ai_support_main as a
        return a

    def test_chain_places_nvidia_last_and_only_with_client(self):
        a = self._module()
        base = a._build_model_chain(None)
        self.assertEqual([s.provider for s in base], ["groq"] * 4 + ["gemini"])
        chain = a._build_model_chain(object())
        self.assertEqual([s.provider for s in chain][:-1], [s.provider for s in base])
        self.assertEqual(chain[-1].provider, "nvidia")
        self.assertEqual(chain[-1].model_id, a.NVIDIA_MODEL)
        self.assertEqual(chain[-1].cooldown_key, f"nvidia:{a.NVIDIA_MODEL.rsplit('/', 1)[-1]}")

    def test_key_from_db_wins_over_env(self):
        from unittest.mock import patch
        st.set_nvidia_api_key("")
        try:
            with patch.dict(os.environ, {"NVIDIA_API_KEY": "env-key"}):
                self.assertEqual(st.get_effective_nvidia_api_key(), "env-key")
            st.set_nvidia_api_key("db-key")
            with patch.dict(os.environ, {"NVIDIA_API_KEY": "env-key"}):
                self.assertEqual(st.get_effective_nvidia_api_key(), "db-key")
        finally:
            st.set_nvidia_api_key("")

    async def test_nvidia_lane_sends_no_groq_fields(self):
        a = self._module()
        captured = {}

        class _Completions:
            async def create(self, **kwargs):
                captured.update(kwargs)
                return "ответ"

        class _Client:
            class chat:
                completions = _Completions()

        spec = a.ModelSpec("nvidia", _Client(), "nvidia/nemotron", "nvidia:nemotron")
        self.assertEqual(await a._call_model(spec, [{"role": "user", "content": "привет"}]), "ответ")
        self.assertNotIn("extra_body", captured)  # лишние поля NIM отклоняет как 422
        self.assertEqual(captured["model"], "nvidia/nemotron")
