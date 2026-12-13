"""Тесты своей аватарки: миграция, хранилище и разбор загруженного изображения."""
import base64
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests._temp import make_temp_dir
os.environ["ECLIPSE_DB_PATH"] = os.path.join(make_temp_dir(), "avatars.db")

from database.migrations import LATEST_VERSION, get_current_version, run_migrations  # noqa: E402
from database.db_avatars import get_custom_avatar, set_custom_avatar, delete_custom_avatar  # noqa: E402
from bot.webapp.server import _decode_uploaded_avatar  # noqa: E402

# минимальный валидный JPEG (только magic bytes — Enough для проверки формата)
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"payload"
PNG = b"\x89PNG\r\n\x1a\n" + b"payload"


class AvatarStorageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_migration_created_table(self):
        self.assertEqual(get_current_version(), LATEST_VERSION)

    def test_set_get_replace_delete(self):
        self.assertIsNone(get_custom_avatar(501))
        self.assertTrue(set_custom_avatar(501, JPEG, "image/jpeg"))
        self.assertEqual(get_custom_avatar(501), (JPEG, "image/jpeg"))
        self.assertTrue(set_custom_avatar(501, PNG, "image/png"))
        self.assertEqual(get_custom_avatar(501), (PNG, "image/png"))
        self.assertTrue(delete_custom_avatar(501))
        self.assertIsNone(get_custom_avatar(501))


class UploadedAvatarTests(unittest.TestCase):
    def test_accepts_raw_and_data_uri(self):
        raw = base64.b64encode(JPEG).decode("ascii")
        self.assertEqual(_decode_uploaded_avatar(raw), (JPEG, "image/jpeg"))
        self.assertEqual(
            _decode_uploaded_avatar("data:image/png;base64," + base64.b64encode(PNG).decode("ascii")),
            (PNG, "image/png"),
        )

    def test_rejects_garbage_and_oversized(self):
        self.assertIsNone(_decode_uploaded_avatar(None))
        self.assertIsNone(_decode_uploaded_avatar("not-base64!!!"))
        self.assertIsNone(_decode_uploaded_avatar(base64.b64encode(b"hello world").decode("ascii")))
        too_big = base64.b64encode(b"\xff\xd8\xff" + b"x" * (513 * 1024)).decode("ascii")
        self.assertIsNone(_decode_uploaded_avatar(too_big))


if __name__ == "__main__":
    unittest.main()
