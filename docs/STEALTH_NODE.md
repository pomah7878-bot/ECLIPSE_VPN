# Изолированный stealth-узел ECLIPSE: RU-вход → RO-выход

Runbook для первого anti-TSPU/DPI канала. Выбранный вариант:

- **вход (Reality)** — на вашем текущем сервере/ноде RU, но **на новом порту**;
- **выход** — через вашу RO-ноду (каскад RU → RO);
- **изоляция** — отдельный Xray-процесс и отдельный конфиг; штатный `xray.service`/3x-ui не трогается.

> Главное правило: **ни один рабочий инбаунд, ни одна выданная ссылка, ни одна подписка, ни APK не изменяются.**

---

## Почему это безопасно для текущих клиентов

1. Новый inbound слушает **другой порт** (по умолчанию `2096`) и живёт в отдельном юните `eclipse-stealth.service`.
2. Конфиг лежит в `/etc/eclipse-stealth/config.json`, а не в `/usr/local/etc/xray/config.json`.
3. Скрипт **никогда не останавливает** `xray.service` — он остаётся включённым и продолжает обслуживать клиентов. Явный `DISABLE_DEFAULT_XRAY=1` существовать может, но по умолчанию выключен.
4. Уникальные `shortId`/`spiderX` и свой приватный ключ x25519 — пересечений с рабочими ключами нет.
5. Откат = `systemctl disable --now eclipse-stealth` + удаление `/etc/eclipse-stealth`. Старый сервер даже не перезапускается.

Единственный остаточный риск: **IP RU-ноды может уже быть помечен чебурчеком**. Это не ломает старых клиентов, но может снизить пользу new канала. Если проверка IP покажет блок — повторите установку на чистом RU VPS.

---

## Компоненты

| Компонент | Роль |
|---|---|
| `scripts/stealth_config.py` | Генерация нового конфига; парсит VLESS/SS-ссылку RO-ноды в outbound, добавляет `routing` |
| `scripts/stealth_node_setup.sh` | Подъём отдельного юнита; не трогает штатный Xray |
| `scripts/stealth_canary.ps1` | Canary через `pwnnex/ByeByeVPN` (проверка с Windows-ПК без VPN) |
| `scripts/reality_scan.py` + `xray tls ping` | Подбор цели REALITY из того же ASN, что и RU-нода |
| `saitkul/tspu-class-test`, `DanielLavrushin/tspu-docs` | Разведка: класс ТСПУ у провайдера |

Hysteria2/MASQUE намеренно не включаются в первом шаге — сначала один простой канал и canary.

---

## Шаг 1. Разведка (read-only)

На ПК/роутере в сети клиентов запустить `saitkul/tspu-class-test` и записать вердикт «КЛАСС ТСПУ». Если вердикт `ipdrop` (блок по адресу) — DPI-трюки не помогут, нужен чистый IP. Если `sni`/`freeze` — хватит Reality + каскада.

---

## Шаг 2. Цель REALITY

Цель должна быть **из того же ASN, что и RU-нода** — так рекомендует документация Xray. Цель на Cloudflare превращает сервер в порт-форвардер и открывает для сканирования.

```bash
python3 scripts/reality_scan.py ...
xray tls ping example.com
```

Смотреть: SAN, размер сертификата, поддержку X25519MLKEM768.

---

## Шаг 3. Установка на RU-ноде

RO-ноду передаём **ссылкой** — она разбирается локально и не попадает в логи:

```bash
export TARGET="example.com:443"                       # цель REALITY
export CLIENT_UUID="<uuid-нового-тестового-ключа>"
export PORT=2096                                      # новый порт
export OUTBOUND_LINK="vless://...@<RO-IP>:<port>?security=...#ro"   # или ss://
bash scripts/stealth_node_setup.sh
```

Скрипт:
- проверит, что порт не занят (`ss -ltnp`), и оставит `xray.service` включённым;
- сгенерирует x25519-ключи, конфиг и отдельный юнит;
- добавит outbound `ro-exit` и правило `routing`: весь трафик `stealth-reality` идёт через RO;
- проверит конфиг через `xray -test -config`;
- напечатает готовую ссылку (с `pbk`, `sni`, `shortId`) — **без самих ключей RO в выводе**.

Если конфиг уже существует — скрипт не перезаписывает его.

---

## Шаг 4. Canary (обязательно)

Скачать `byebyevpn.exe` с <https://github.com/pwnnex/ByeByeVPN/releases/latest> и на Windows-ПК **без включённого VPN/zapret**:

```powershell
.\scripts\stealth_canary.ps1 -Node <IP_RU_ноды> -Exe C:\tools\byebyevpn.exe
```

Сканер смотрит на IP глазами цензора: порты, TLS/JA4, active-probing, UDP/WireGuard/QUIC. Пока вердикт не устраивает — новый ключ никому не показываем.

---

## Шаг 5. Opt-in (позже, отдельным релизом)

Только после canary:

- в боте/кабинете появится кнопка «Добавить stealth-канал»;
- клиенту выдаётся **вторая отдельная ссылка**; старый ключ остаётся;
- инструкции по `romanvht/ByeByeDPI` (Android) и `bol-van/zapret` (Windows) — как опция.

До этого бота, БД, генератор ссылок и APK не меняем вообще.

---

## Откат

```bash
systemctl disable --now eclipse-stealth.service
rm -rf /etc/eclipse-stealth /var/log/eclipse-stealth
```

Штатный `xray.service` и 3x-ui не перезапускались — откатывать нечего.

---

## Чего НЕ делать

- Не останавливать `xray.service` и не трогать `/usr/local/etc/xray/config.json`.
- Не менять `target`/`serverNames`/`shortIds`/`flow` на рабочих инбаундах.
- Не перегенерировать чужие подписки.
- Не включать фрагментацию глобально — она уже опция в админке.
- Не переводить текущий домен за CDN.
- Не обновлять APK ради первого теста.
