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
import json
import secrets
from pathlib import Path


def build_config(*, target: str, port: int, private_key: str, uuids: list[str],
                 short_id: str | None, spider_x: str | None,
                 listen: str, log_file: str) -> dict:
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

    return {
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
        # Outbound freedom не нужен: этот инбаунд работает как proxy,
        # а не как роутер. Отсутствие "api" исключает конфликт портов
        # с основным Xray/3x-ui.
    }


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
    print("   ВАЖНО: это НЕ рабочий конфиг 3x-ui. Старые ключи и подписки не изменены.")


if __name__ == "__main__":
    main()
