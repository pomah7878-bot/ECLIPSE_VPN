#!/usr/bin/env python3
"""
Генератор КОНФИГУРАЦИИ для изолированного stealth-узла ECLIPSE.

Важно: скрипт НЕ трогает существующие конфиги Xray / 3x-ui. Он только
пишет новый JSON по пути, который вы явно передали в --out. По умолчанию
создаётся один простой инбаунд VLESS + Reality (RAW-транспорт) — самый
предсказуемый вариант для первого canary-теста.

Hysteria2 / MASQUE намеренно НЕ включаются автоматически: они требуют
сертификатов и отдельной проверки. Их можно добавить позже, после того
как простой канал пройдёт canary (см. docs/STEALTH_NODE.md).
"""
import argparse
import base64
import json
import secrets
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit


def _decode_b64(raw: str) -> str:
    """Декодирование userinfo в ss:// (добавляем падding при необходимости)."""
    raw = unquote(raw)
    try:
        return base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8")
    except Exception as exc:
        raise ValueError(f"не удалось декодировать ss:// userinfo: {exc}") from exc


def build_outbound(link: str, inbound_tag: str = "stealth-reality") -> dict:
    """Строит outbound по VLESS/SS-ссылке RO-ноды (каскад RU → RO).

    Ссылка НЕ логгируется и никуда не отправляется — только разбирается
    локально и превращается в Xray-outbound.
    """
    link = (link or "").strip()
    if not link:
        raise ValueError("пустая outbound-ссылка")
    parts = urlsplit(link)
    if parts.scheme == "vless":
        uuid = unquote(parts.username)
        host = parts.hostname
        port = parts.port
        if not uuid or not host or not port:
            raise ValueError("VLESS-ссылка должна содержать uuid@host:port")
        q = parse_qs(parts.query, keep_blank_values=True)
        param = lambda key, default="": (q.get(key) or [default])[0]
        network = param("type", "raw") or "raw"
        security = param("security", "none") or "none"
        stream: dict = {"network": network}
        if network == "raw":
            stream["rawSettings"] = {}
        elif network == "ws":
            stream["wsSettings"] = {
                "path": param("path", "/") or "/",
                "headers": {"Host": param("host", "")},
            }
        elif network == "xhttp":
            stream["xhttpSettings"] = {
                "path": param("path", "/") or "/",
                "host": param("host", ""),
            }
        elif network == "grpc":
            stream["grpcSettings"] = {"serviceName": param("serviceName", "")}
        if security == "reality":
            stream["security"] = "reality"
            stream["realitySettings"] = {
                "serverName": param("sni", host),
                "publicKey": param("pbk", ""),
                "fingerprint": param("fp", "chrome") or "chrome",
                "shortId": param("sid", ""),
                "spiderX": param("spiderX", "/") or "/",
            }
        elif security == "tls":
            stream["security"] = "tls"
            stream["tlsSettings"] = {
                "serverName": param("sni", host),
                "alpn": (q.get("alpn") or ["h3"]),
            }
        else:
            stream["security"] = "none"
        # Xray 26.x требует encryption:none у каждого VLESS-пользователя,
        # иначе outbound не собирается ("please add/set encryption:none").
        user: dict = {"id": uuid, "email": "ro-exit", "encryption": "none"}
        if param("flow", ""):
            user["flow"] = param("flow")
        return {
            "tag": "ro-exit",
            "protocol": "vless",
            "settings": {"vnext": [{"address": host, "port": port, "users": [user]}]},
            "streamSettings": stream,
        }
    if parts.scheme == "ss":
        decoded = _decode_b64(parts.netloc.split("@")[0])
        host = parts.hostname
        port = parts.port
        if not host or not port or ":" not in decoded:
            raise ValueError("SS-ссылка должна содержать method:password@host:port")
        method, password = decoded.split(":", 1)
        return {
            "tag": "ro-exit",
            "protocol": "shadowsocks",
            "settings": {
                "servers": [{
                    "address": host, "port": port,
                    "method": method, "password": password,
                }]
            },
            "streamSettings": {"network": "raw", "rawSettings": {}, "security": "none"},
        }
    raise ValueError("поддерживаются только vless:// и ss:// ссылки RO-ноды")


def build_config(*, target: str, port: int, private_key: str, uuids: list[str],
                 short_id: str | None, spider_x: str | None,
                 listen: str, log_file: str, outbound_link: str | None = None) -> dict:
    """Собирает минимальный валидный Xray-конфиг для нового узла."""
    if not target or ":" not in target:
        raise ValueError("--target должен быть в формате host:port, например example.com:443")
    if not 1 <= port <= 65535:
        raise ValueError("порт должен быть в диапазоне 1..65535")
    if not uuids:
        raise ValueError("нужен хотя бы один --uuid клиента")
    if not private_key:
        raise ValueError("нужен --private-key (от xray x25519)")

    server_name = target.split(":", 1)[0]
    short_id = short_id or secrets.token_hex(8)   # 16 hex-символов = 8 байт
    spider_x = spider_x or "/" + secrets.token_hex(4)

    clients = [
        {"id": uid, "flow": "xtls-rprx-vision", "email": f"stealth-{idx + 1}"}
        for idx, uid in enumerate(uuids)
    ]

    cfg = {
        "log": {
            "loglevel": "warning",
            "access": "/dev/null",
            "error": log_file,
        },
        "inbounds": [{
            "tag": "stealth-reality",
            "listen": listen,
            "port": port,
            "protocol": "vless",
            "settings": {
                "clients": clients,
                "decryption": "none",
            },
            "streamSettings": {
                "network": "raw",
                "rawSettings": {},
                "security": "reality",
                "realitySettings": {
                    "show": False,
                    "target": target,
                    "serverNames": [server_name],
                    "privateKey": private_key,
                    "shortIds": [short_id],
                    "spiderX": spider_x,
                },
            },
            "sniffing": {
                "enabled": True,
                "destOverride": ["http", "tls"],
            },
        }],
        # Отсутствие "api" исключает конфликт портов с основным Xray/3x-ui.
    }
    if outbound_link:
        cfg["outbounds"] = [
            build_outbound(outbound_link, "stealth-reality"),
            {"tag": "direct", "protocol": "freedom", "settings": {}},
        ]
        cfg["routing"] = {
            "rules": [{
                "inboundTag": ["stealth-reality"],
                "outboundTag": "ro-exit",
            }]
        }
    return cfg


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="цель REALITY, host:443 (из того же ASN, что и VPS)")
    parser.add_argument("--port", type=int, default=2096, help="новый TCP-порт (не порт основного Xray)")
    parser.add_argument("--listen", default="0.0.0.0")
    parser.add_argument("--uuid", action="append", required=True, help="UUID клиента, можно повторить")
    parser.add_argument("--private-key", required=True, help="приватный ключ x25519")
    parser.add_argument("--short-id", default=None)
    parser.add_argument("--spider-x", default=None)
    parser.add_argument("--log-file", default="/var/log/eclipse-stealth/xray.log")
    parser.add_argument(
        "--outbound-link", default=None,
        help="VLESS/SS-ссылка RO-ноды для каскада RU → RO (парсится локально, не логгируется)",
    )
    parser.add_argument("--out", required=True, help="путь к НОВОМУ конфигу (не к рабочему!)")
    args = parser.parse_args()

    cfg = build_config(
        target=args.target,
        port=args.port,
        private_key=args.private_key,
        uuids=args.uuid,
        short_id=args.short_id,
        spider_x=args.spider_x,
        listen=args.listen,
        log_file=args.log_file,
        outbound_link=args.outbound_link,
    )

    out = Path(args.out)
    if out.exists():
        raise SystemExit(f"Файл {out} уже существует — не перезаписываю. Удалите его вручную.")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    reality = cfg["inbounds"][0]["streamSettings"]["realitySettings"]
    print("✅ Конфиг создан:", out)
    print("   port:     ", args.port)
    print("   target:   ", args.target)
    print("   shortId:  ", reality["shortIds"][0])
    print("   spiderX:  ", reality["spiderX"])
    if args.outbound_link:
        print("   каскад:   RU → RO (outbound ro-exit по переданной ссылке)")
    print("   ВАЖНО: это НЕ рабочий конфиг 3x-ui. Старые ключи и подписки не изменены.")


if __name__ == "__main__":
    main()
