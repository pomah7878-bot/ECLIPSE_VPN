"""Тесты слияния служебного пользователя с реальным Telegram-пользователем."""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database.db_accounts import merge_placeholder_user_into  # noqa: E402


class UserMergeTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                telegram_id INTEGER,
                username TEXT,
                is_banned INTEGER DEFAULT 0,
                created_at TEXT,
                used_trial INTEGER DEFAULT 0,
                referral_code TEXT,
                referred_by INTEGER,
                personal_balance INTEGER DEFAULT 0,
                referral_coefficient REAL,
                is_bot_blocked INTEGER DEFAULT 0,
                first_name TEXT,
                last_name TEXT,
                active_promo_code_id INTEGER,
                language TEXT,
                from_app INTEGER DEFAULT 0,
                platform TEXT
            );
            CREATE TABLE site_accounts (
                id INTEGER PRIMARY KEY,
                telegram_id INTEGER,
                placeholder_user_id INTEGER
            );
            CREATE TABLE vpn_keys (id INTEGER PRIMARY KEY, user_id INTEGER);
            CREATE TABLE payments (id INTEGER PRIMARY KEY, user_id INTEGER);
            CREATE TABLE anonymous_purchases (
                id INTEGER PRIMARY KEY,
                placeholder_user_id INTEGER,
                site_account_id INTEGER
            );
        """)
        self.conn.execute(
            "INSERT INTO users (id, telegram_id, username, personal_balance, used_trial, created_at) "
            "VALUES (1, -123, 'site_10', 500, 1, '2026-01-01')"
        )
        self.conn.execute(
            "INSERT INTO users (id, telegram_id, username, personal_balance, used_trial, created_at) "
            "VALUES (2, 777, 'real', 100, 0, '2026-02-01')"
        )
        self.conn.execute("INSERT INTO site_accounts (id, telegram_id, placeholder_user_id) VALUES (10, 777, 1)")
        self.conn.execute("INSERT INTO vpn_keys (id, user_id) VALUES (100, 1)")
        self.conn.execute("INSERT INTO payments (id, user_id) VALUES (200, 1)")
        self.conn.execute("INSERT INTO anonymous_purchases (id, placeholder_user_id, site_account_id) VALUES (300, 1, 10)")

    def tearDown(self):
        self.conn.close()

    def test_merge_moves_history_and_deletes_service_user(self):
        self.assertTrue(merge_placeholder_user_into(self.conn, 1, 2))
        self.assertEqual(self.conn.execute("SELECT user_id FROM vpn_keys WHERE id=100").fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT user_id FROM payments WHERE id=200").fetchone()[0], 2)
        self.assertEqual(
            self.conn.execute("SELECT placeholder_user_id FROM anonymous_purchases WHERE id=300").fetchone()[0], 2
        )
        self.assertIsNone(self.conn.execute("SELECT placeholder_user_id FROM site_accounts WHERE id=10").fetchone()[0])
        self.assertIsNone(self.conn.execute("SELECT id FROM users WHERE id=1").fetchone())
        self.assertEqual(self.conn.execute("SELECT personal_balance FROM users WHERE id=2").fetchone()[0], 600)
        self.assertEqual(self.conn.execute("SELECT used_trial FROM users WHERE id=2").fetchone()[0], 1)

    def test_real_user_is_never_deleted(self):
        self.assertFalse(merge_placeholder_user_into(self.conn, 2, 1))
        self.assertIsNotNone(self.conn.execute("SELECT id FROM users WHERE id=2").fetchone())


class SiteLinkSecurityTests(unittest.TestCase):
    def setUp(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE users (id INTEGER PRIMARY KEY, telegram_id INTEGER);
            CREATE TABLE site_accounts (
                id INTEGER PRIMARY KEY, telegram_id INTEGER, placeholder_user_id INTEGER
            );
            CREATE TABLE anonymous_purchases (id INTEGER PRIMARY KEY, site_account_id INTEGER);
            CREATE TABLE vpn_keys (id INTEGER PRIMARY KEY, user_id INTEGER);
        """)
        self.conn.execute("INSERT INTO users (id, telegram_id) VALUES (1, 777)")
        self.conn.execute("INSERT INTO site_accounts (id, telegram_id) VALUES (10, NULL)")
        self.conn.execute("INSERT INTO site_accounts (id, telegram_id) VALUES (20, 777)")

        @contextmanager
        def fake_db():
            yield self.conn
            self.conn.commit()

        self.patch = patch("database.db_accounts.get_db", fake_db)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.conn.close()

    def test_bearer_link_cannot_merge_another_account(self):
        from database.db_accounts import link_oauth_to_site_account

        self.assertFalse(link_oauth_to_site_account(10, 777, allow_merge=False))
        self.assertIsNone(
            self.conn.execute("SELECT telegram_id FROM site_accounts WHERE id=10").fetchone()[0]
        )
        self.assertIsNotNone(
            self.conn.execute("SELECT id FROM site_accounts WHERE id=20").fetchone()
        )

    def test_explicit_confirmation_can_merge_own_account(self):
        from database.db_accounts import link_oauth_to_site_account

        self.assertTrue(link_oauth_to_site_account(10, 777, allow_merge=True))
        self.assertEqual(
            self.conn.execute("SELECT telegram_id FROM site_accounts WHERE id=10").fetchone()[0], 777
        )
        self.assertIsNone(
            self.conn.execute("SELECT id FROM site_accounts WHERE id=20").fetchone()
        )


if __name__ == "__main__":
    unittest.main()
