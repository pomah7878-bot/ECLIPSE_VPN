import base64
import json
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / "bot" / "webapp" / "templates" / "subscription.html"


def test_subscription_page_uses_premium_template():
    html = TEMPLATE.read_text(encoding="utf-8")

    for marker in (
        "--gold: #d9b36c",
        'class="grid-main"',
        'id="statusPill"',
        'id="cfgList"',
        'id="qrModal"',
        "@media (max-width: 520px)",
        "prefers-reduced-motion",
        "Свобода интернета.",
    ):
        assert marker in html

    assert "mc.yandex" not in html
    assert html.count("</script>") == 1


def test_subscription_page_keeps_interactions():
    html = TEMPLATE.read_text(encoding="utf-8")

    for hook in (
        "qrSub",
        "copySub",
        "cfgList",
        "copyAllConfigs",
        "renderImportApps",
        "openQr",
        "buildFilters",
    ):
        assert hook in html


def test_parse_sub_configs_returns_host():
    from bot.webapp import server as srv

    vmess = base64.b64encode(json.dumps({
        "ps": "DE", "add": "vmess.example", "port": "443", "net": "ws", "tls": "tls",
    }).encode()).decode()
    awg = base64.urlsafe_b64encode(
        b"[Interface]\n# RU AWG\n[Peer]\nEndpoint = vpn.example:51820\n"
    ).decode().rstrip("=")
    body = (
        "vless://u@vless.example:443?security=reality#VLESS\n"
        "vmess://" + vmess + "\n"
        "vpn://" + awg
    ).encode()

    configs = srv._parse_sub_configs(body)

    assert [(c["proto"], c["host"], c["port"]) for c in configs] == [
        ("vless", "vless.example", "443"),
        ("vmess", "vmess.example", "443"),
        ("vpn", "vpn.example", "51820"),
    ]
