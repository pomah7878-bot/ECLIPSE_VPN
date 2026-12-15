"""Проверка каскадов: сверка outbound'ов мастера с inbound'ами нод (REALITY)."""
import asyncio
import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests._temp import make_temp_dir

_tmp = make_temp_dir()
os.environ["ECLIPSE_DB_PATH"] = os.path.join(_tmp, "cascade_check.db")
os.environ.setdefault("SUPPORT_API_TOKEN", "dummy")

from bot.services import cascade_check as cc  # noqa: E402
from bot.services.panels.base import VPNAPIError  # noqa: E402

OUT_TAG = "🇩🇪 reality-To_DE"
NODE = {"id": 4, "name": "Германия🇩🇪", "address": "panel.example.com", "status": "online", "enable": True}
INBOUND_ID = 307
CLIENT_UUID = "11111111-2222-3333-4444-555555555555"
OTHER_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
PUBLIC_KEY = "PublicKeyExample_0123456789abcdef"
SHORT_ID = "a1b2c3d4"
SNI = "blog.api.www.example.com"
ALLOWED_SNI = ("blog.api.www.example.com", "developers.example.com")


def _config(*outbounds):
    return {"inbounds": [], "outbounds": list(outbounds), "routing": {}}


def _outbound(*, tag=OUT_TAG, address="panel.example.com", port=443, uuid=CLIENT_UUID,
              flow="xtls-rprx-vision", sni=SNI, public_key=PUBLIC_KEY, short_id=SHORT_ID,
              vnext=False, protocol="vless", security="reality", reality=True):
    stream = {"network": "tcp", "security": security}
    if reality:
        stream["realitySettings"] = {
            "serverName": sni, "publicKey": public_key, "shortId": short_id,
            "fingerprint": "chrome", "spiderX": "/",
        }
    if vnext:
        settings = {"vnext": [{"address": address, "port": port,
                               "users": [{"id": uuid, "flow": flow, "encryption": "none"}]}]}
    else:
        settings = {"address": address, "port": port, "id": uuid, "flow": flow, "encryption": "none"}
    return {"tag": tag, "protocol": protocol, "settings": settings, "streamSettings": stream}


def _inbound(*, inbound_id=INBOUND_ID, node_id=4, port=8443, protocol="vless", enable=True,
             remark="🇩🇪 reality", tag="n9-in-8443-tcp", clients=None,
             server_names=ALLOWED_SNI, public_key=PUBLIC_KEY, short_ids=(SHORT_ID, ""),
             external_proxy=None, stream_external_proxy=None, as_json=False,
             with_raw=False, security="reality"):
    if clients is None:
        clients = [{"id": CLIENT_UUID, "email": "user_123", "flow": "xtls-rprx-vision", "enable": True}]
    reality = {
        "serverNames": list(server_names) if server_names is not None else [],
        "shortIds": list(short_ids) if short_ids is not None else [],
        "settings": {"publicKey": public_key, "fingerprint": "chrome", "spiderX": "/"},
    }
    if external_proxy is not None:
        reality["externalProxy"] = external_proxy
    stream = {"network": "tcp", "security": security, "realitySettings": reality}
    if stream_external_proxy is not None:
        stream["externalProxy"] = stream_external_proxy
    settings = {"clients": clients, "decryption": "none"}
    inbound = {
        "id": inbound_id, "nodeId": node_id, "port": port, "protocol": protocol,
        "enable": enable, "remark": remark, "tag": tag,
        "settings": settings, "streamSettings": stream,
    }
    if as_json:
        inbound["settings"] = json.dumps(settings, ensure_ascii=False)
        inbound["streamSettings"] = json.dumps(stream, ensure_ascii=False)
    if with_raw:
        # Формат адаптера: разобранные поля лежат в _raw, а верхние settings/streamSettings пустые.
        inbound["settings"] = "{}"
        inbound["streamSettings"] = "{}"
        inbound["_raw"] = {
            "id": inbound_id, "nodeId": node_id, "port": port, "protocol": protocol,
            "enable": enable, "remark": remark, "tag": tag,
            "settings": settings, "streamSettings": stream,
        }
    return inbound


# Каскад по умолчанию согласован: outbound идёт на externalProxy 443, UUID клиента есть.
DEFAULT_EXTERNAL = [{"dest": "panel.example.com", "port": 443}]


class AnalyzeCascadesTest(unittest.TestCase):
    def test_consistent_cascade_ok(self):
        issues = cc.analyze_cascades(_config(_outbound()), [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        self.assertEqual(issues, [])
        self.assertEqual(cc.cascade_check_from(issues, 1),
                         ("✅", "Каскады", "проверено каскадов: 1 — настройки согласованы"))

    def test_incident_sni_mismatch(self):
        """Вчерашний случай: SNI outbound'а не входит в serverNames inbound'а."""
        outbound = _outbound(sni="www.example.com")
        inbounds = [_inbound(external_proxy=DEFAULT_EXTERNAL,
                             server_names=("blog.api.www.example.com", "developers.example.com"))]
        issues = cc.analyze_cascades(_config(outbound), inbounds, [NODE])
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(issue["severity"], "error")
        self.assertEqual(issue["check"], "sni")
        self.assertEqual(issue["tag"], OUT_TAG)
        self.assertEqual(issue["node_name"], "Германия🇩🇪")
        self.assertEqual(issue["inbound_tag"], "n9-in-8443-tcp")
        self.assertEqual(issue["inbound_remark"], "🇩🇪 reality")
        self.assertIn("Каскад «🇩🇪 reality-To_DE» → нода «Германия🇩🇪» (inbound «🇩🇪 reality»)", issue["message"])
        self.assertIn("SNI «www.example.com» не входит в разрешённые serverNames", issue["message"])
        self.assertIn("blog.api.www.example.com, developers.example.com", issue["message"])
        icon, title, detail = cc.cascade_check_from(issues, 1)
        self.assertEqual((icon, title), ("🔴", "Каскады"))
        self.assertIn("www.example.com", detail)

    def test_public_key_mismatch(self):
        outbound = _outbound(public_key="AnotherPublicKey_zzzzzzzzzzzzzzzz")
        issues = cc.analyze_cascades(
            _config(outbound), [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        self.assertEqual([i["check"] for i in issues], ["public_key"])
        self.assertEqual(issues[0]["severity"], "error")
        self.assertIn("publicKey каскада не совпадает с publicKey inbound", issues[0]["message"])
        self.assertEqual(cc.cascade_check_from(issues, 1)[0], "🔴")

    def test_short_id_mismatch(self):
        outbound = _outbound(short_id="deadbeef")
        issues = cc.analyze_cascades(
            _config(outbound), [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        self.assertEqual([i["check"] for i in issues], ["short_id"])
        self.assertEqual(issues[0]["severity"], "error")
        self.assertIn("shortId «deadbeef» не входит в разрешённые shortIds", issues[0]["message"])
        self.assertIn(SHORT_ID, issues[0]["message"])

    def test_empty_short_id_allowed_when_inbound_allows_it(self):
        # В shortIds inbound'а есть пустая строка — пустой shortId каскада допустим.
        issues = cc.analyze_cascades(
            _config(_outbound(short_id="")),
            [_inbound(external_proxy=DEFAULT_EXTERNAL, short_ids=(SHORT_ID, ""))], [NODE])
        self.assertEqual(issues, [])
        # А если пустого shortId в списке нет — это ошибка.
        issues = cc.analyze_cascades(
            _config(_outbound(short_id="")),
            [_inbound(external_proxy=DEFAULT_EXTERNAL, short_ids=(SHORT_ID,))], [NODE])
        self.assertEqual([i["check"] for i in issues], ["short_id"])
        self.assertIn("не задан shortId", issues[0]["message"])

    def test_port_mismatch_external_proxy(self):
        inbounds = [_inbound(port=8443, external_proxy=[{"dest": "panel.example.com", "port": 8443}])]
        issues = cc.analyze_cascades(_config(_outbound(port=443)), inbounds, [NODE])
        self.assertEqual([i["check"] for i in issues], ["port"])
        self.assertEqual(issues[0]["severity"], "error")
        self.assertIn("порт каскада 443 не совпадает с портом externalProxy inbound: 8443",
                      issues[0]["message"])

    def test_port_mismatch_direct_inbound_port(self):
        issues = cc.analyze_cascades(
            _config(_outbound(port=443)), [_inbound(port=8443, external_proxy=[])], [NODE])
        self.assertEqual([i["check"] for i in issues], ["port"])
        self.assertEqual(issues[0]["severity"], "error")
        self.assertIn("порт каскада 443 не совпадает с портом inbound: 8443", issues[0]["message"])

    def test_direct_inbound_port_match_without_external_proxy(self):
        issues = cc.analyze_cascades(
            _config(_outbound(port=8443)), [_inbound(port=8443, external_proxy=[])], [NODE])
        self.assertEqual(issues, [])

    def test_external_proxy_in_stream_settings(self):
        """Старый формат 3x-ui: externalProxy лежит в streamSettings, а не в realitySettings."""
        inbounds = [_inbound(port=8443, external_proxy=None,
                             stream_external_proxy=[{"dest": "panel.example.com", "port": 443}])]
        issues = cc.analyze_cascades(_config(_outbound(port=443)), inbounds, [NODE])
        self.assertEqual(issues, [])

    def test_uuid_missing_matched_by_port(self):
        inbounds = [_inbound(
            external_proxy=DEFAULT_EXTERNAL,
            clients=[{"id": OTHER_UUID, "email": "other", "flow": "xtls-rprx-vision", "enable": True}],
        )]
        issues = cc.analyze_cascades(_config(_outbound(uuid=CLIENT_UUID)), inbounds, [NODE])
        self.assertEqual([i["check"] for i in issues], ["uuid"])
        self.assertEqual(issues[0]["severity"], "error")
        self.assertIn("UUID клиента каскада не найден среди клиентов inbound", issues[0]["message"])

    def test_target_inbound_not_found_is_warn(self):
        # У ноды нет inbound'ов с таким UUID/портом.
        inbounds = [_inbound(node_id=99, external_proxy=DEFAULT_EXTERNAL)]
        issues = cc.analyze_cascades(_config(_outbound()), inbounds, [NODE])
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["severity"], "warn")
        self.assertEqual(issues[0]["check"], "target")
        self.assertIn("не найден целевой inbound", issues[0]["message"])
        self.assertIn("Каскад «🇩🇪 reality-To_DE» → нода «Германия🇩🇪»", issues[0]["message"])
        self.assertEqual(cc.cascade_check_from(issues, 1)[0], "⚠️")

    def test_no_inbounds_at_all_is_warn(self):
        issues = cc.analyze_cascades(_config(_outbound()), [], [NODE])
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["severity"], "warn")
        self.assertIn("не найден целевой inbound", issues[0]["message"])

    def test_flow_mismatch(self):
        inbounds = [_inbound(
            external_proxy=DEFAULT_EXTERNAL,
            clients=[{"id": CLIENT_UUID, "email": "user_123", "flow": "xtls-rprx-direct", "enable": True}],
        )]
        issues = cc.analyze_cascades(
            _config(_outbound(flow="xtls-rprx-vision")), inbounds, [NODE])
        self.assertEqual([i["check"] for i in issues], ["flow"])
        self.assertIn("flow каскада «xtls-rprx-vision» не совпадает с flow клиента inbound «xtls-rprx-direct»",
                      issues[0]["message"])

    def test_flow_not_flagged_when_missing_on_one_side(self):
        # flow необязателен: если он не задан у каскада, это не расхождение.
        issues = cc.analyze_cascades(
            _config(_outbound(flow="")), [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        self.assertEqual(issues, [])

    def test_flow_udp443_variant_matches_vision(self):
        issues = cc.analyze_cascades(
            _config(_outbound(flow="xtls-rprx-vision-udp443")),
            [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        self.assertEqual(issues, [])

    def test_disabled_inbound_and_client(self):
        inbounds = [_inbound(enable=False, external_proxy=DEFAULT_EXTERNAL)]
        issues = cc.analyze_cascades(_config(_outbound()), inbounds, [NODE])
        self.assertEqual([i["check"] for i in issues], ["inbound_enabled"])
        self.assertIn("inbound выключен в панели", issues[0]["message"])

        inbounds = [_inbound(external_proxy=DEFAULT_EXTERNAL, clients=[
            {"id": CLIENT_UUID, "email": "user_123", "flow": "xtls-rprx-vision", "enable": False}])]
        issues = cc.analyze_cascades(_config(_outbound()), inbounds, [NODE])
        self.assertEqual([i["check"] for i in issues], ["client_enabled"])
        self.assertIn("клиент каскада выключен в inbound", issues[0]["message"])

    def test_non_cascade_outbounds_ignored(self):
        outbounds = [
            {"tag": "direct", "protocol": "freedom", "settings": {}},
            {"tag": "blocked", "protocol": "blackhole", "settings": {}},
            {"tag": "warp", "protocol": "wireguard", "settings": {}},
            # vless+reality, но служебный тег — не каскад.
            _outbound(tag="api"),
            # адрес не совпадает ни с одной нодой.
            _outbound(tag="Чужой", address="other.example.net"),
            # vless без REALITY.
            _outbound(tag="Обычный", security="none", reality=False),
            # не vless.
            _outbound(tag="Троян", protocol="trojan"),
        ]
        issues, checked = cc._analyze(_config(*outbounds), [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        self.assertEqual(issues, [])
        self.assertEqual(checked, 0)
        icon, title, detail = cc.cascade_check_from(issues, checked)
        self.assertEqual((icon, title, detail), ("⚪", "Каскады", "каскадных outbound'ов нет"))

    def test_vnext_format_and_json_strings(self):
        config = _config(_outbound(vnext=True))
        inbounds = [_inbound(external_proxy=DEFAULT_EXTERNAL, as_json=True)]
        issues = cc.analyze_cascades(config, inbounds, [NODE])
        self.assertEqual(issues, [])
        self.assertEqual(cc.cascade_check_from(issues, 1)[0], "✅")

    def test_outbound_json_strings(self):
        outbound = _outbound(vnext=True)
        outbound["settings"] = json.dumps(outbound["settings"], ensure_ascii=False)
        outbound["streamSettings"] = json.dumps(outbound["streamSettings"], ensure_ascii=False)
        issues = cc.analyze_cascades(_config(outbound), [_inbound(as_json=True, external_proxy=DEFAULT_EXTERNAL)], [NODE])
        self.assertEqual(issues, [])

    def test_inbound_raw_format(self):
        inbounds = [_inbound(with_raw=True, external_proxy=DEFAULT_EXTERNAL)]
        self.assertEqual(cc.analyze_cascades(_config(_outbound()), inbounds, [NODE]), [])

    def test_multiple_nodes_same_address(self):
        # Две ноды с одним адресом: целевой inbound находится по nodeId любой из них.
        second = {"id": 5, "name": "Германия-2", "address": "panel.example.com", "enable": True}
        inbounds = [_inbound(node_id=5, external_proxy=DEFAULT_EXTERNAL)]
        issues = cc.analyze_cascades(_config(_outbound()), inbounds, [NODE, second])
        self.assertEqual(issues, [])

    def test_garbage_data_does_not_crash(self):
        self.assertEqual(cc.analyze_cascades(None, None, None), [])
        self.assertEqual(cc.analyze_cascades({}, [], []), [])
        self.assertEqual(cc.analyze_cascades({"outbounds": "не список"}, "не список", "не список"), [])
        bad_config = {"outbounds": [
            None, "строка", 42, {},
            {"protocol": "vless", "settings": "{не json", "streamSettings": "[]"},
            {"protocol": "vless", "settings": None, "streamSettings": {"realitySettings": "{}"}},
        ]}
        bad_inbounds = [None, "строка", {}, {"nodeId": 4, "settings": "{битый", "streamSettings": 5}]
        bad_nodes = [None, "строка", {}, {"id": 4}, {"id": 4, "address": "panel.example.com"}]
        issues = cc.analyze_cascades(bad_config, bad_inbounds, bad_nodes)
        self.assertIsInstance(issues, list)
        for issue in issues:
            self.assertIn(issue["severity"], ("error", "warn"))
            self.assertTrue(issue["message"])

    def test_json_string_live_config(self):
        config = json.dumps(_config(_outbound()), ensure_ascii=False)
        issues = cc.analyze_cascades(config, [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        self.assertEqual(issues, [])


class CascadeCheckFromTest(unittest.TestCase):
    def test_no_cascades(self):
        self.assertEqual(cc.cascade_check_from([], 0), ("⚪", "Каскады", "каскадных outbound'ов нет"))

    def test_errors_and_warnings_join_errors_first(self):
        issues = [
            {"severity": "warn", "message": "Предупреждение"},
            {"severity": "error", "message": "Ошибка 1"},
            {"severity": "error", "message": "Ошибка 2"},
        ]
        icon, title, detail = cc.cascade_check_from(issues, 2)
        self.assertEqual((icon, title), ("🔴", "Каскады"))
        self.assertEqual(detail, "Ошибка 1; Ошибка 2; Предупреждение")

    def test_only_warnings(self):
        issues = [{"severity": "warn", "message": "Не нашли цель"}]
        self.assertEqual(cc.cascade_check_from(issues, 1), ("⚠️", "Каскады", "Не нашли цель"))

    def test_long_detail_is_truncated(self):
        issues = [{"severity": "error", "message": "Очень длинная проблема " * 30}]
        icon, title, detail = cc.cascade_check_from(issues, 1)
        self.assertEqual(icon, "🔴")
        self.assertLessEqual(len(detail), 400)
        self.assertTrue(detail.endswith("…"))


class FakeClient:
    def __init__(self, config=None, inbounds=None, nodes=None, *,
                 config_error=None, inbounds_error=None):
        self.config = config
        self.inbounds = inbounds if inbounds is not None else []
        self.nodes = nodes if nodes is not None else []
        self.config_error = config_error
        self.inbounds_error = inbounds_error
        self.include_ignored = None
        self.calls = []

    async def _request(self, method, endpoint, **kwargs):
        self.calls.append((method, endpoint))
        if self.config_error is not None:
            raise self.config_error
        return {"success": True, "obj": self.config}

    async def get_nodes(self):
        return self.nodes

    async def get_inbounds(self, include_ignored=False):
        self.include_ignored = include_ignored
        if self.inbounds_error is not None:
            raise self.inbounds_error
        return self.inbounds


class CheckCascadesTest(unittest.TestCase):
    SERVERS = [{"id": 7, "name": "Мастер", "is_active": 1}]

    def _run(self, clients, servers=None):
        if not isinstance(clients, list):
            clients = [clients]
        servers = self.SERVERS if servers is None else servers
        with patch("database.requests.get_all_servers", return_value=servers), \
             patch("bot.services.failover.is_down", return_value=False), \
             patch("bot.services.vpn_api.get_client", AsyncMock(side_effect=clients)):
            return asyncio.run(cc.check_cascades())

    def test_consistent(self):
        fake = FakeClient(_config(_outbound()), [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        icon, title, detail = self._run(fake)
        self.assertEqual((icon, title), ("✅", "Каскады"))
        self.assertEqual(detail, "проверено каскадов: 1 — настройки согласованы")
        self.assertEqual(fake.calls, [("GET", "/panel/api/server/getConfigJson")])
        self.assertIs(fake.include_ignored, True)

    def test_incident_is_red(self):
        incident = _outbound(sni="www.example.com")
        fake = FakeClient(_config(incident), [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        icon, title, detail = self._run(fake)
        self.assertEqual((icon, title), ("🔴", "Каскады"))
        self.assertIn("SNI «www.example.com» не входит в разрешённые serverNames", detail)

    def test_config_json_string_is_parsed(self):
        fake = FakeClient(json.dumps(_config(_outbound()), ensure_ascii=False),
                          [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        icon, _, _ = self._run(fake)
        self.assertEqual(icon, "✅")

    def test_no_cascades(self):
        fake = FakeClient(_config({"tag": "direct", "protocol": "freedom", "settings": {}}), [], [NODE])
        icon, title, detail = self._run(fake)
        self.assertEqual((icon, title, detail), ("⚪", "Каскады", "каскадных outbound'ов нет"))

    def test_unsupported_endpoint_is_gray(self):
        fake = FakeClient(config_error=VPNAPIError(
            "Ошибка API: Метод не найден (404). Проверьте настройки сервера."))
        icon, title, detail = self._run(fake)
        self.assertEqual((icon, title, detail), ("⚪", "Каскады", "панель не отдаёт Xray-конфиг"))

    def test_network_error_is_warn(self):
        fake = FakeClient(config_error=VPNAPIError("Панель недоступна: таймаут подключения"))
        icon, title, detail = self._run(fake)
        self.assertEqual((icon, title), ("⚠️", "Каскады"))
        self.assertTrue(detail.startswith("не удалось проверить: "))
        self.assertIn("Панель недоступна", detail)

    def test_no_active_servers(self):
        icon, title, detail = self._run(FakeClient(), servers=[])
        self.assertEqual((icon, title, detail), ("⚪", "Каскады", "нет активных серверов"))

    def test_several_servers_aggregate(self):
        good = FakeClient(_config(_outbound()), [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        bad = FakeClient(_config(_outbound(sni="www.example.com")),
                         [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        servers = [{"id": 7, "is_active": 1}, {"id": 8, "is_active": 1}]
        icon, _, detail = self._run([good, bad], servers=servers)
        self.assertEqual(icon, "🔴")
        self.assertIn("SNI «www.example.com»", detail)

    def test_error_plus_unsupported_still_red(self):
        bad = FakeClient(_config(_outbound(sni="www.example.com")),
                         [_inbound(external_proxy=DEFAULT_EXTERNAL)], [NODE])
        unsupported = FakeClient(config_error=VPNAPIError("Ошибка API: Метод не найден (404)."))
        servers = [{"id": 7, "is_active": 1}, {"id": 8, "is_active": 1}]
        icon, _, detail = self._run([bad, unsupported], servers=servers)
        self.assertEqual(icon, "🔴")
        self.assertIn("SNI «www.example.com»", detail)


class DiagnosticsIntegrationTest(unittest.TestCase):
    """Проверка «Каскады» встроена в «Диагностику» и в оповещения о сбоях."""

    def _collect(self, cascade):
        from bot.services import system_health as sh
        ok = ("✅", "Проверка", "ок")
        patches = [
            patch.object(sh, "check_version", return_value=ok),
            patch.object(sh, "check_updates", return_value=ok),
            patch.object(sh, "check_database", return_value=ok),
            patch.object(sh, "check_disk", return_value=ok),
            patch.object(sh, "check_backups", return_value=ok),
            patch.object(sh, "check_scheduler", return_value=ok),
            patch.object(sh, "check_license", return_value=ok),
            patch.object(sh, "_connections_check", return_value=ok),
            patch.object(sh, "check_business", return_value=[ok]),
            patch.object(sh, "check_panels", AsyncMock(return_value=[("✅", "Панель X", "ok")])),
            patch.object(sh, "check_telegram", AsyncMock(return_value=("✅", "Telegram API", "ok"))),
            patch("bot.services.cascade_check.check_cascades", cascade),
        ]
        for item in patches:
            item.start()
        try:
            return asyncio.run(sh.collect(None))
        finally:
            for item in reversed(patches):
                item.stop()

    def test_collect_includes_cascade_check(self):
        checks = self._collect(AsyncMock(return_value=("⚠️", "Каскады", "не удалось проверить: x")))
        self.assertIn(("⚠️", "Каскады", "не удалось проверить: x"), checks)
        self.assertIn(("✅", "Панель X", "ok"), checks)

    def test_collect_survives_cascade_failure(self):
        checks = self._collect(AsyncMock(side_effect=RuntimeError("сбой")))
        self.assertIn(("🔴", "Каскады", "RuntimeError: сбой"), checks)
        self.assertIn(("✅", "Панель X", "ok"), checks)

    def _alert_checks(self, cascade):
        from bot.services import health_alerts as ha
        from bot.services import system_health as sh
        with patch.object(sh, "check_disk", return_value=("✅", "Диск", "ok")), \
             patch.object(sh, "check_backups", return_value=("✅", "Бэкапы", "ok")), \
             patch.object(sh, "check_scheduler", return_value=("✅", "Планировщик", "ok")), \
             patch.object(sh, "check_panels", AsyncMock(return_value=[("✅", "Панель X", "ok")])), \
             patch("bot.services.cascade_check.check_cascades", cascade), \
             patch("bot.services.block_check.scheduled_checks", AsyncMock(return_value=[])):
            return asyncio.run(ha.collect_alert_checks())

    def test_alert_checks_include_cascades(self):
        checks = self._alert_checks(AsyncMock(return_value=("🔴", "Каскады", "SNI не тот")))
        self.assertIn(("🔴", "Каскады", "SNI не тот"), checks)
        self.assertIn(("✅", "Панель X", "ok"), checks)

    def test_alert_checks_survive_cascade_failure(self):
        checks = self._alert_checks(AsyncMock(side_effect=RuntimeError("сбой")))
        self.assertIn(("✅", "Панель X", "ok"), checks)
        self.assertFalse(any(title == "Каскады" for _, title, _ in checks))

    def test_cascade_red_alerts_after_two_cycles_and_recovers(self):
        from bot.services import health_alerts as ha
        state = {}
        broken = [("🔴", "Каскады", "SNI не тот")]
        self.assertEqual(ha.evaluate(broken, state, 1000.0), [])
        self.assertEqual(ha.evaluate(broken, state, 1300.0),
                         [("down", "Каскады", "SNI не тот")])
        healed = [("✅", "Каскады", "проверено каскадов: 1 — настройки согласованы")]
        self.assertEqual(ha.evaluate(healed, state, 1600.0),
                         [("recovered", "Каскады", "проверено каскадов: 1 — настройки согласованы")])
        # ⚠️ сам по себе тревоги не поднимает (сколько бы циклов подряд ни был).
        warning_state = {}
        for moment in (1000.0, 1300.0, 1600.0):
            self.assertEqual(ha.evaluate([("⚠️", "Каскады", "не удалось проверить")], warning_state, moment), [])
        # ⚪ (нет данных) состояние не меняет.
        state.clear()
        self.assertEqual(ha.evaluate([("⚪", "Каскады", "панель не отдаёт Xray-конфиг")], state, 1000.0), [])
        self.assertEqual(state, {})


if __name__ == "__main__":
    unittest.main()
