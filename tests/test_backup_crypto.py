"""Регрессионные тесты шифрования бэкапов."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot.services.backup_crypto import decrypt_bytes, encrypt_bytes  # noqa: E402


class BackupCryptoTests(unittest.TestCase):
    def test_roundtrip_and_wrong_password(self):
        data = b"PK\x03\x04secret backup payload" * 100
        blob = encrypt_bytes(data, "correct horse battery staple")
        self.assertTrue(blob.startswith(b"ECLBK1"))
        self.assertEqual(decrypt_bytes(blob, "correct horse battery staple"), data)
        with self.assertRaises(ValueError):
            decrypt_bytes(blob, "wrong password")

    def test_empty_password_rejected(self):
        with self.assertRaises(ValueError):
            encrypt_bytes(b"x", "")


if __name__ == "__main__":
    unittest.main()
