#!/usr/bin/env bash
# Подъём ИЗОЛИРОВАННОГО stealth-узла на НОВОМ VPS.
#
# Гарантии безопасности:
#   - не трогает /usr/local/etc/xray/config.json и 3x-ui;
#   - не меняет БД, ссылки и подписки существующих клиентов;
#   - использует отдельный конфиг и отдельный systemd-юнит;
#   - повторный запуск НЕ перезаписывает существующий конфиг.
#
# Перед запуском:
#   export TARGET="example.com:443"      # цель REALITY из того же ASN, что и VPS
#   export CLIENT_UUID="uuid-клиента[,второй-uuid]"
#   export PORT=2096                     # НОВЫЙ порт, не порт основного Xray
#   export OUTBOUND_LINK="vless://... или ss://..."   # RO-нода для каскада RU → RO
#   [опционально] export SHORT_ID=... SPIDER_X=/... NO_INSTALL=1
#
# Запуск:  bash scripts/stealth_node_setup.sh

set -euo pipefail

TARGET="${TARGET:-}"
CLIENT_UUID="${CLIENT_UUID:-}"
PORT="${PORT:-2096}"
SHORT_ID="${SHORT_ID:-}"
SPIDER_X="${SPIDER_X:-}"
OUTBOUND_LINK="${OUTBOUND_LINK:-}"   # НЕ выводим в лог и не сохраняем в отчёт
CONFIG_DIR="${CONFIG_DIR:-/etc/eclipse-stealth}"
LOG_DIR="${LOG_DIR:-/var/log/eclipse-stealth}"
XRAY_BIN="${XRAY_BIN:-/usr/local/bin/xray}"
UNIT="eclipse-stealth.service"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

die() { echo "❌ $*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "нужен root"
[ -n "$TARGET" ] || die "задайте TARGET (например example.com:443)"
[[ "$TARGET" == *:* ]] || die "TARGET должен быть host:port"
[[ "$CLIENT_UUID" =~ ^[0-9a-fA-F-]{36}(,[0-9a-fA-F-]{36})*$ ]] || die "CLIENT_UUID: один или несколько UUID через запятую"
[[ "$PORT" =~ ^[0-9]+$ ]] && [ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || die "некорректный PORT"
command -v python3 >/dev/null || die "нужен python3"

if [ ! -x "$XRAY_BIN" ]; then
  if [ "${NO_INSTALL:-0}" = "1" ]; then
    die "Xray не найден, а NO_INSTALL=1"
  fi
  echo "▶ Устанавливаю Xray (официальный Xray-install)..."
  bash -c "$(curl -fsSL https://github.com/XTLS/Xray-install/raw/main/install-release.sh)" @ install
fi

# На свежем VPS по умолчанию стартует штатный xray.service с дефолтным
# конфигом. Останавливаем и отключаем ТОЛЬКО его, чтобы не было конфликта
# портов. На вашем рабочем сервере этот скрипт не запускается.
# ВАЖНО: штатный xray.service НЕ трогаем вообще. На вашем сервере он
# обслуживает существующих клиентов. Новый узел живёт в отдельном юните
# eclipse-stealth.service на другом порту. Проверяем только конфликт порта.
if [ "${DISABLE_DEFAULT_XRAY:-0}" = "1" ]; then
  echo "⚠ DISABLE_DEFAULT_XRAY=1 — по явной команде останавливаю xray.service"
  systemctl disable --now xray.service >/dev/null 2>&1 || true
elif systemctl is-active --quiet xray.service 2>/dev/null; then
  echo "  Штатный xray.service оставлен включённым (клиенты не затронуты)."
  echo "  Убедитесь, что порт $PORT не занят: ss -ltnp | grep ':$PORT'"
fi

echo "▶ Проверяю цель REALITY (рекомендуется цель из того же ASN)..."
if "$XRAY_BIN" tls ping "${TARGET%%:*}" >/dev/null 2>&1; then
  echo "  цель отвечает: $TARGET"
else
  echo "  ⚠  xray tls ping не прошёл — проверьте TARGET вручную"
fi

echo "▶ Генерирую ключ x25519..."
# Xray 26.x печатает "PrivateKey:" и "Password (PublicKey):" — учитываем оба написания.
PRIVATE_KEY="$("$XRAY_BIN" x25519 | awk -F': ' '/PrivateKey|Private key/{print $2}')"
PUBLIC_KEY="$("$XRAY_BIN" x25519 -i "$PRIVATE_KEY" | awk -F': ' '/PublicKey|Public key/{print $2}')"
[ -n "$PRIVATE_KEY" ] && [ -n "$PUBLIC_KEY" ] || die "не удалось получить ключи x25519"

mkdir -p "$CONFIG_DIR" "$LOG_DIR"
CONFIG_FILE="$CONFIG_DIR/config.json"

IFS=',' read -r -a UUIDS <<< "$CLIENT_UUID"
GEN_ARGS=(--target "$TARGET" --port "$PORT" --private-key "$PRIVATE_KEY" --out "$CONFIG_FILE" --log-file "$LOG_DIR/xray.log")
for u in "${UUIDS[@]}"; do GEN_ARGS+=(--uuid "$u"); done
[ -n "$SHORT_ID" ] && GEN_ARGS+=(--short-id "$SHORT_ID")
[ -n "$SPIDER_X" ] && GEN_ARGS+=(--spider-x "$SPIDER_X")
# Ссылка НЕ попадает в логи и в вывод — только в сгенерированный конфиг.
[ -n "$OUTBOUND_LINK" ] && GEN_ARGS+=(--outbound-link "$OUTBOUND_LINK")

python3 "$REPO_DIR/scripts/stealth_config.py" "${GEN_ARGS[@]}"
"$XRAY_BIN" -test -config "$CONFIG_FILE" || die "сгенерированный конфиг не прошёл проверку xray -test"

echo "▶ Создаю отдельный systemd-юнит $UNIT..."
cat > "/etc/systemd/system/$UNIT" <<EOF
[Unit]
Description=ECLIPSE stealth Xray (isolated node)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=$XRAY_BIN run -config $CONFIG_FILE
Restart=on-failure
RestartSec=5
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now "$UNIT"
sleep 2
systemctl is-active --quiet "$UNIT" || die "$UNIT не запустился — смотрите journalctl -u $UNIT"

if command -v ufw >/dev/null 2>&1 && ufw status | grep -q '^Status: active'; then
  ufw allow "${PORT}/tcp" comment 'eclipse-stealth' >/dev/null
  echo "  ufw: порт $PORT/tcp открыт"
else
  echo "  ⚠ Откройте порт $PORT/tcp в файрволе провайдера вручную"
fi

echo
echo "════════ ГОТОВО ════════"
echo "Узел:        $UNIT (отдельный от xray/3x-ui)"
echo "Порт:        $PORT/tcp"
echo "Цель:        $TARGET"
echo "Public key:  $PUBLIC_KEY"
echo "shortId:     $(python3 -c "import json;print(json.load(open('$CONFIG_FILE'))['inbounds'][0]['streamSettings']['realitySettings']['shortIds'][0])")"
echo "spiderX:     $(python3 -c "import json;print(json.load(open('$CONFIG_FILE'))['inbounds'][0]['streamSettings']['realitySettings']['spiderX'])")"
echo "UUID:        ${UUIDS[*]}"
if [ -n "$OUTBOUND_LINK" ]; then
  echo "Каскад:      RU (вход) → RO (outbound ro-exit)"
else
  echo "Каскад:      НЕТ — прямой выход. Задайте OUTBOUND_LINK для RU → RO."
fi
echo "Юнит:        $UNIT (штатный xray.service НЕ трогался)"
echo
echo "Ссылка для НОВОГО (opt-in) клиента:"
echo "vless://${UUIDS[0]}@<IP_ЭТОГО_VPS>:${PORT}?security=reality&type=raw&flow=xtls-rprx-vision&fp=chrome&pbk=${PUBLIC_KEY}&sni=${TARGET%%:*}#ECLIPSE-stealth"
echo
echo "Дальше: прогнать canary (docs/STEALTH_NODE.md) и только потом показывать ключ клиентам."
