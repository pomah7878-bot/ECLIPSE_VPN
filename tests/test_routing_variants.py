"""Вариант маршрутизации «Идеальный для РФ»: наличие, профиль, выбор."""
import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests._temp import make_temp_dir

_tmp = make_temp_dir()
os.environ["ECLIPSE_DB_PATH"] = os.path.join(_tmp, "routing.db")
os.environ.setdefault("SUPPORT_API_TOKEN", "dummy")

from database.migrations import run_migrations  # noqa: E402
import database.db_settings as st  # noqa: E402


class IdealVariantTest(unittest.TestCase):
    def setUp(self):
        run_migrations()

    def test_variant_registered(self):
        self.assertIn("ideal", st.HAPP_ROUTING_VARIANTS)
        self.assertTrue(st._LIVE_PROFILE_URLS["ideal"].endswith("IDEAL.JSON"))

    def test_default_profile_has_ru_lists(self):
        with patch.object(st, "_get_live_profile", return_value=None):
            data = json.loads(st.get_default_happ_routing_profile_json("ideal"))
        self.assertIn("Идеальный для РФ", data["Name"])
        self.assertIn("geosite:category-ru", data["DirectSites"])
        self.assertIn("geosite:whitelist", data["DirectSites"])
        self.assertIn("geosite:category-geoblock-ru", data["ProxySites"])
        self.assertIn("geosite:youtube", data["ProxySites"])
        self.assertIn("geosite:category-ads-all", data["BlockSites"])
        self.assertEqual(data["DomainStrategy"], "IPIfNonMatch")

    def test_variant_can_be_selected(self):
        st.set_happ_routing_variant("ideal")
        self.assertEqual(st.get_happ_routing_variant(), "ideal")
        self.assertEqual(st.resolve_routing_variant(None), "ideal")

    def test_user_choice_ideal(self):
        st.set_happ_routing_variant("smart")
        st.set_user_routing_variant(424242, "ideal")
        self.assertEqual(st.get_user_routing_variant(424242), "ideal")
        self.assertEqual(st.resolve_routing_variant(424242), "ideal")
        st.set_user_routing_variant(424242, None)
        self.assertIsNone(st.get_user_routing_variant(424242))

    def test_invalid_variant_rejected(self):
        with self.assertRaises(ValueError):
            st.set_happ_routing_variant("bad")
        with self.assertRaises(ValueError):
            st.set_user_routing_variant(424243, "bad")


if __name__ == "__main__":
    unittest.main()
