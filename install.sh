#!/bin/bash

# ECLIPSE Unlimited VPN — скрипт установки и управления
# Запуск: bash <(curl -sL https://raw.githubusercontent.com/pomah7878-bot/ECLIPSE_VPN/main/install.sh)
# 
# === АВТОМАТИЧЕСКИЙ ЗАПУСК (БЕЗ ДИАЛОГОВ) ===
#
# 1. Запуск прямо с GitHub (для чистой установки или если папки ещё нет):
# bash <(curl -sL https://raw.githubusercontent.com/pomah7878-bot/ECLIPSE_VPN/main/install.sh) install <BOT_TOKEN> <ADMIN_ID>
# bash <(curl -sL https://raw.githubusercontent.com/pomah7878-bot/ECLIPSE_VPN/main/install.sh) update [COMMIT_OR_BRANCH]
# bash <(curl -sL https://raw.githubusercontent.com/pomah7878-bot/ECLIPSE_VPN/main/install.sh) reset [COMMIT_OR_BRANCH]
#
# 2. Локальный запуск (если репозиторий уже установлен и нужно просто обновить/сбросить):
# bash install.sh update [COMMIT_OR_BRANCH]
# bash install.sh reset [COMMIT_OR_BRANCH]

set -e

INSTALL_DIR="/root/EclipseVPN"
REPO_URL="https://github.com/pomah7878-bot/ECLIPSE_VPN.git"
VENV_DIR="$INSTALL_DIR/venv"
SERVICE_FILE="eclipse-vpn.service"

# Цвета для вывода
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

print_header() {
    echo -e "\n${CYAN}========================================${NC}"
    echo -e "${CYAN}  $1${NC}"
    echo -e "${CYAN}========================================${NC}\n"
}

print_ok() {
    echo -e "${GREEN}[✓]${NC} $1"
}

print_warn() {
    echo -e "${YELLOW}[!]${NC} $1"
}

print_err() {
    echo -e "${RED}[✗]${NC} $1"
}

# Запрос настроек у пользователя
ask_config() {
    print_header "Настройка конфигурации"

    if [ "$AUTO_MODE" = "1" ]; then
        NEED_WRITE_CONFIG=1
        print_ok "Автоматический режим: используем переданные параметры"
        return 0
    fi

    if [ -f "$INSTALL_DIR/config.py" ]; then
        echo -e "${YELLOW}Обнаружен существующий config.py${NC}"
        read -r -p "Использовать существующие настройки? (Y/n): " use_existing
        use_existing=${use_existing:-Y}
        if [[ "$use_existing" =~ ^[YyДд]$ ]]; then
            print_ok "Используем существующий config.py"
            return 0
        fi
    fi

    echo ""
    echo -e "${CYAN}Введите данные для настройки бота:${NC}"
    echo ""

    while true; do
        read -r -p "BOT_TOKEN (от @BotFather): " bot_token
        if [ -n "$bot_token" ]; then
            break
        fi
        print_err "BOT_TOKEN не может быть пустым!"
    done

    while true; do
        read -r -p "ADMIN_IDS (ваш Telegram ID): " admin_id
        if [ -n "$admin_id" ] && [[ "$admin_id" =~ ^[0-9]+$ ]]; then
            break
        fi
        print_err "ADMIN_IDS должен быть числом!"
    done

    BOT_TOKEN="$bot_token"
    ADMIN_ID="$admin_id"
    NEED_WRITE_CONFIG=1
    print_ok "Данные получены"

    echo ""
    echo -e "${CYAN}Необязательные настройки — можно пропустить (просто нажмите Enter)${NC}"
    echo -e "${CYAN}и настроить позже прямо в боте: Админ-панель → Настройки бота → 🌐 Интеграции${NC}"
    echo ""

    read -r -p "Домен сайта, например https://мой-домен.ru (Enter — пропустить): " webapp_url
    WEBAPP_URL_INPUT="$webapp_url"

    read -r -p "Ключ AI Groq, console.groq.com (Enter — пропустить): " groq_key
    GROQ_KEY_INPUT="$groq_key"

    read -r -p "Ключ веб-поиска Tavily, tavily.com (Enter — пропустить): " tavily_key
    TAVILY_KEY_INPUT="$tavily_key"

    read -r -p "Ключ AI NVIDIA NIM, build.nvidia.com (Enter — пропустить): " nvidia_key
    NVIDIA_KEY_INPUT="$nvidia_key"

    echo ""
    read -r -p "Настроить вход через Google/Яндекс/VK сейчас? (y/N): " setup_oauth
    GOOGLE_CLIENT_ID_INPUT=""
    GOOGLE_CLIENT_SECRET_INPUT=""
    YANDEX_CLIENT_ID_INPUT=""
    YANDEX_CLIENT_SECRET_INPUT=""
    VK_CLIENT_ID_INPUT=""
    VK_CLIENT_SECRET_INPUT=""
    if [[ "$setup_oauth" =~ ^[YyДд]$ ]]; then
        echo -e "${CYAN}Для каждого провайдера можно пропустить обе строки (Enter, Enter)${NC}"
        echo ""
        echo "-- Google --"
        read -r -p "  Client ID (Enter — пропустить): " GOOGLE_CLIENT_ID_INPUT
        if [ -n "$GOOGLE_CLIENT_ID_INPUT" ]; then
            read -r -p "  Client Secret: " GOOGLE_CLIENT_SECRET_INPUT
        fi
        echo "-- Яндекс --"
        read -r -p "  Client ID (Enter — пропустить): " YANDEX_CLIENT_ID_INPUT
        if [ -n "$YANDEX_CLIENT_ID_INPUT" ]; then
            read -r -p "  Client Secret: " YANDEX_CLIENT_SECRET_INPUT
        fi
        echo "-- VK --"
        read -r -p "  Client ID (Enter — пропустить): " VK_CLIENT_ID_INPUT
        if [ -n "$VK_CLIENT_ID_INPUT" ]; then
            read -r -p "  Client Secret: " VK_CLIENT_SECRET_INPUT
        fi
    fi

}

# Создание/обновление config.py
write_config() {
    if [ "$NEED_WRITE_CONFIG" != "1" ]; then
        return 0
    fi

    cp "$INSTALL_DIR/config.py.example" "$INSTALL_DIR/config.py"

    sed -i "s|\"ВАШ_ТОКЕН_БОТА\"|\"$BOT_TOKEN\"|g" "$INSTALL_DIR/config.py"
    sed -i "s|12345678|$ADMIN_ID|g" "$INSTALL_DIR/config.py"

    if [ -n "$WEBAPP_URL_INPUT" ]; then
        sed -i "s|\"https://ваш-домен.example.com\"|\"$WEBAPP_URL_INPUT\"|g" "$INSTALL_DIR/config.py"
        print_ok "Домен сайта сохранён в config.py"
    else
        print_warn "Домен сайта пропущен — настройте позже в боте (Интеграции) или в config.py"
    fi

    print_ok "config.py создан с вашими настройками"

    # secrets.env — генерируем из шаблона и заполняем то, что ввёл пользователь
    if [ ! -f "$INSTALL_DIR/secrets.env" ]; then
        cp "$INSTALL_DIR/secrets.env.example" "$INSTALL_DIR/secrets.env"
    fi

    chmod 600 "$INSTALL_DIR/config.py" "$INSTALL_DIR/secrets.env" 2>/dev/null || true

    # Значения ключей вводит человек. Символы, значимые для sed, иначе
    # ломают secrets.env: & подставляет совпадение, | рвёт шаблон.
    sed_safe() {
        local value="$1"
        local out="${value//&/\\&}"
        out="${out//|/\\|}"
        printf '%s' "$out"
    }

    if [ -n "$GROQ_KEY_INPUT" ]; then
        groq_safe=$(sed_safe "$GROQ_KEY_INPUT")
        sed -i "s|^GROQ_API_KEY=.*|GROQ_API_KEY=$groq_safe|" "$INSTALL_DIR/secrets.env"
        print_ok "Ключ AI (Groq) сохранён в secrets.env"
    else
        print_warn "Ключ AI пропущен — настройте позже в боте (Интеграции) или в secrets.env"
    fi

    if [ -n "$TAVILY_KEY_INPUT" ]; then
        tavily_safe=$(sed_safe "$TAVILY_KEY_INPUT")
        sed -i "s|^TAVILY_API_KEY=.*|TAVILY_API_KEY=$tavily_safe|" "$INSTALL_DIR/secrets.env"
        print_ok "Ключ веб-поиска (Tavily) сохранён в secrets.env"
    else
        print_warn "Ключ веб-поиска пропущен — настройте позже в боте (Интеграции) или в secrets.env"
    fi

    if [ -n "$NVIDIA_KEY_INPUT" ]; then
        nvidia_safe=$(sed_safe "$NVIDIA_KEY_INPUT")
        sed -i "s|^NVIDIA_API_KEY=.*|NVIDIA_API_KEY=$nvidia_safe|" "$INSTALL_DIR/secrets.env"
        print_ok "Ключ AI (NVIDIA NIM) сохранён в secrets.env"
    fi

    # Генерируем случайный SUPPORT_API_TOKEN, если он ещё не задан
    if grep -q "^SUPPORT_API_TOKEN=ваш_support_api_token" "$INSTALL_DIR/secrets.env" 2>/dev/null; then
        random_token=$(python3 -c "import secrets; print(secrets.token_hex(32))" 2>/dev/null || echo "$(date +%s)$(shuf -i 1000-9999 -n1)")
        sed -i "s|^SUPPORT_API_TOKEN=.*|SUPPORT_API_TOKEN=$random_token|" "$INSTALL_DIR/secrets.env"
        print_ok "SUPPORT_API_TOKEN сгенерирован автоматически"
    fi

    # Пароль шифрования архива бэкапа. Без него бот не отправляет архив в Telegram.
    if ! grep -q "^BACKUP_ARCHIVE_PASSPHRASE=." "$INSTALL_DIR/secrets.env" 2>/dev/null; then
        backup_pass=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))" 2>/dev/null || echo "$(date +%s)$(shuf -i 1000-9999 -n1)")
        if grep -q "^BACKUP_ARCHIVE_PASSPHRASE=" "$INSTALL_DIR/secrets.env" 2>/dev/null; then
            sed -i "s|^BACKUP_ARCHIVE_PASSPHRASE=.*|BACKUP_ARCHIVE_PASSPHRASE=$backup_pass|" "$INSTALL_DIR/secrets.env"
        else
            printf '\nBACKUP_ARCHIVE_PASSPHRASE=%s\n' "$backup_pass" >> "$INSTALL_DIR/secrets.env"
        fi
        print_ok "Пароль шифрования бэкапа сгенерирован (хранится в secrets.env)"
    fi

    for provider in GOOGLE YANDEX VK; do
        id_var="${provider}_CLIENT_ID_INPUT"
        secret_var="${provider}_CLIENT_SECRET_INPUT"
        id_val="${!id_var}"
        secret_val="${!secret_var}"
        if [ -n "$id_val" ] && [ -n "$secret_val" ]; then
            id_safe=$(sed_safe "$id_val")
            secret_safe=$(sed_safe "$secret_val")
            sed -i "s|^${provider}_OAUTH_CLIENT_ID=.*|${provider}_OAUTH_CLIENT_ID=$id_safe|" "$INSTALL_DIR/secrets.env"
            sed -i "s|^${provider}_OAUTH_CLIENT_SECRET=.*|${provider}_OAUTH_CLIENT_SECRET=$secret_safe|" "$INSTALL_DIR/secrets.env"
            print_ok "$provider OAuth сохранён в secrets.env"
        fi
    done
}

# Установка системных пакетов
install_system_deps() {
    print_header "Установка системных зависимостей"

    export DEBIAN_FRONTEND=noninteractive
    export NEEDRESTART_MODE=a

    apt-get update -qq
    apt-get install -y -qq \
        python3-venv \
        python3-pip \
        git \
        > /dev/null 2>&1

    print_ok "Системные пакеты обновлены"
    print_ok "python3-venv, python3-pip, git установлены"
}

# Создание виртуального окружения и установка зависимостей
setup_venv() {
    print_header "Настройка виртуального окружения Python"

    python3 -m venv "$VENV_DIR"
    print_ok "Виртуальное окружение создано: $VENV_DIR"

    source "$VENV_DIR/bin/activate"
    pip install --upgrade pip -q
    pip install --upgrade -r "$INSTALL_DIR/requirements.txt" -q
    deactivate

    print_ok "Зависимости Python установлены в venv"
}

# Настройка systemd сервиса
setup_systemd() {
    print_header "Настройка автозапуска (systemd)"

    cat > "$INSTALL_DIR/$SERVICE_FILE" << EOF
[Unit]
Description=ECLIPSE Unlimited VPN Bot
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=$INSTALL_DIR
EnvironmentFile=-$INSTALL_DIR/secrets.env
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
TimeoutStopSec=30
ExecStart=$VENV_DIR/bin/python main.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

    cp "$INSTALL_DIR/$SERVICE_FILE" /etc/systemd/system/
    systemctl daemon-reload
    systemctl enable eclipse-vpn > /dev/null 2>&1

    print_ok "systemd сервис установлен и включён в автозапуск"

    # AI-консультант — отдельный сервис (FastAPI на порту 8086), работает
    # только если задан GROQ_API_KEY. Файл сервиса уже есть в репозитории.
    if [ -f "$INSTALL_DIR/eclipse-ai.service" ]; then
        cp "$INSTALL_DIR/eclipse-ai.service" /etc/systemd/system/
        systemctl daemon-reload
        systemctl enable eclipse-ai > /dev/null 2>&1
        print_ok "AI-сервис установлен и включён в автозапуск"
    fi
}

# Запуск сервиса
start_service() {
    systemctl start eclipse-vpn
    if [ -f /etc/systemd/system/eclipse-ai.service ]; then
        systemctl start eclipse-ai
    fi
    sleep 2

    if systemctl is-active --quiet eclipse-vpn; then
        print_ok "Бот запущен и работает!"
    else
        print_err "Бот не запустился. Проверьте логи:"
        echo "  systemctl status eclipse-vpn"
        echo "  journalctl -u eclipse-vpn -n 50"
    fi
}

# ============================================================
# ПУНКТ 1: УСТАНОВКА
# ============================================================
do_install() {
    print_header "🚀 Установка ECLIPSE Unlimited VPN"

    # Проверяем, не установлен ли уже
    if [ -d "$INSTALL_DIR" ] && [ -d "$INSTALL_DIR/.git" ]; then
        print_warn "ECLIPSE Unlimited VPN уже установлен в $INSTALL_DIR"
        if [ "$AUTO_MODE" = "1" ]; then
            print_warn "Автоматический режим: принудительная переустановка"
            reinstall_choice="1"
        else
            echo ""
            echo "  1) Переустановить (удалить и установить заново)"
            echo "  2) Отмена"
            read -r -p "Выберите [1-2]: " reinstall_choice
        fi
        if [ "$reinstall_choice" != "1" ]; then
            echo "Установка отменена."
            return 0
        fi
        systemctl stop eclipse-vpn 2>/dev/null || true
        # Сохраняем config.py и базу данных
        if [ -f "$INSTALL_DIR/config.py" ]; then
            cp "$INSTALL_DIR/config.py" /tmp/eclipse_config_backup.py
            BACKUP_CONFIG=1
        fi
        REINSTALL_SAVE="/root/eclipse_reinstall_backup_$(date +%Y%m%d_%H%M%S)"
        mkdir -p "$REINSTALL_SAVE"
        for f in secrets.env database/vpn_bot.db database/vpn_bot.db-wal database/vpn_bot.db-shm database/ai_history.db \
                 bot/webapp/static/logo.png bot/webapp/static/favicon.ico bot/webapp/static/favicon-32x32.png \
                 bot/webapp/static/favicon-16x16.png custom_extensions; do
            if [ -e "$INSTALL_DIR/$f" ]; then
                (cd "$INSTALL_DIR" && cp -a --parents "$f" "$REINSTALL_SAVE/")
            fi
        done
        BACKUP_DB=1
        rm -rf "$INSTALL_DIR"
    fi

    # Запрашиваем настройки до начала установки
    ask_config

    # Установка системных зависимостей
    install_system_deps

    # Клонирование репозитория
    print_header "Загрузка ECLIPSE Unlimited VPN"
    git clone "$REPO_URL" "$INSTALL_DIR" -q
    cd "$INSTALL_DIR"
    print_ok "Репозиторий клонирован"

    # Восстановление backup'ов при переустановке
    if [ "$BACKUP_CONFIG" = "1" ] && [ -f "/tmp/eclipse_config_backup.py" ]; then
        cp /tmp/eclipse_config_backup.py "$INSTALL_DIR/config.py"
        rm /tmp/eclipse_config_backup.py
        print_ok "config.py восстановлен из резервной копии"
        NEED_WRITE_CONFIG=0
    fi
    if [ "$BACKUP_DB" = "1" ] && [ -d "$REINSTALL_SAVE" ]; then
        cp -a "$REINSTALL_SAVE/." "$INSTALL_DIR/"
        print_ok "База, secrets.env, брендинг и расширения восстановлены (копия осталась в $REINSTALL_SAVE)"
    fi

    # Запись config.py
    write_config

    # Виртуальное окружение и зависимости
    setup_venv

    # Настройка автозапуска
    setup_systemd

    # Запуск
    print_header "Запуск бота"
    start_service

    print_header "✅ Установка завершена!"
    echo -e "  Директория: ${GREEN}$INSTALL_DIR${NC}"
    echo -e "  Виртуальное окружение: ${GREEN}$VENV_DIR${NC}"
    echo -e "  Управление сервисом:"
    echo -e "    ${CYAN}systemctl status eclipse-vpn${NC}   — статус"
    echo -e "    ${CYAN}systemctl restart eclipse-vpn${NC}  — перезапуск"
    echo -e "    ${CYAN}systemctl stop eclipse-vpn${NC}     — остановка"
    echo -e "    ${CYAN}journalctl -u eclipse-vpn -f${NC}   — логи"
}

# ============================================================
# ПУНКТ 2: МЯГКОЕ ОБНОВЛЕНИЕ (git pull)
# ============================================================
do_soft_update() {
    print_header "🔄 Мягкое обновление"

    if [ ! -d "$INSTALL_DIR/.git" ]; then
        print_err "ECLIPSE Unlimited VPN не установлен в $INSTALL_DIR"
        return 1
    fi

    cd "$INSTALL_DIR" || return 1

    local prev_commit
    prev_commit="$(git rev-parse HEAD 2>/dev/null)"

    # 1. Копия базы до миграций. Миграции применяются при старте бота, и
    # неудачная миграция без копии оставляет установку без данных.
    local db_backup=""
    if [ -f "$INSTALL_DIR/database/vpn_bot.db" ]; then
        local stamp
        stamp="$(date -u +%Y%m%dT%H%M%SZ)"
        db_backup="$INSTALL_DIR/backup/pre-update-$stamp.db"
        mkdir -p "$INSTALL_DIR/backup"
        if python3 - "$INSTALL_DIR/database/vpn_bot.db" "$db_backup" <<'PY'
import sqlite3, sys
source = sqlite3.connect(sys.argv[1])
target = sqlite3.connect(sys.argv[2])
with target:
    source.backup(target)
target.close()
source.close()
PY
        then
            print_ok "Копия базы перед обновлением: $db_backup"
        else
            db_backup=""
            print_warn "Не удалось скопировать базу — продолжаю без копии"
        fi
    fi

    # 2. Локальные правки откладываем, иначе reset их потеряет.
    local stashed=0
    if [ -n "$(git status --porcelain 2>/dev/null)" ]; then
        print_warn "Есть локальные изменения — откладываю в git stash"
        if git stash push -u -q -m "auto-stash before install.sh update"; then
            stashed=1
        else
            print_err "Не удалось отложить локальные изменения — обновление остановлено"
            return 1
        fi
    fi

    # 3. fetch + reset, как в кнопке «Обновить бота». Обычный pull падает,
    # если локальная история хоть немного разошлась с origin.
    local target="origin/main"
    if [ -n "$TARGET_COMMIT" ]; then
        target="$TARGET_COMMIT"
    fi
    if ! git fetch -q origin; then
        [ "$stashed" = "1" ] && git stash pop -q 2>/dev/null
        print_err "Не удалось получить обновления с GitHub"
        return 1
    fi
    if ! git reset --hard -q "$target"; then
        [ "$stashed" = "1" ] && git stash pop -q 2>/dev/null
        print_err "Не удалось переключить код на $target"
        return 1
    fi
    print_ok "Код обновлён ($target)"

    # 4. Возвращаем правки. При конфликте рабочая копия остаётся на origin,
    # а правки — в stash: иначе бот стартует с маркерами конфликта.
    if [ "$stashed" = "1" ]; then
        if ! git stash pop -q 2>/dev/null; then
            git reset --hard -q "$target"
            print_warn "Правки не вернулись из-за конфликта и остались в git stash (git stash list)"
        fi
    fi

    # 5. Зависимости
    if ! "$VENV_DIR/bin/pip" install --upgrade -r requirements.txt -q; then
        print_err "Не удалось обновить зависимости — откатываю код"
        [ -n "$prev_commit" ] && git reset --hard -q "$prev_commit"
        return 1
    fi
    print_ok "Зависимости обновлены"

    # 6. Проверяем импорт нового кода до перезапуска сервиса.
    local import_log="$INSTALL_DIR/logs/update_import_check.log"
    mkdir -p "$INSTALL_DIR/logs"
    if ! (
        set -a
        [ -f "$INSTALL_DIR/secrets.env" ] && . "$INSTALL_DIR/secrets.env"
        set +a
        cd "$INSTALL_DIR" || exit 1
        "$VENV_DIR/bin/python" -c "import sys; sys.path.insert(0, '.'); import bot.handlers.admin"
    ) >"$import_log" 2>&1; then
        print_err "Новый код не импортируется — откатываю на предыдущую версию"
        tail -n 20 "$import_log"
        [ -n "$prev_commit" ] && git reset --hard -q "$prev_commit"
        "$VENV_DIR/bin/pip" install --upgrade -r requirements.txt -q
        return 1
    fi
    print_ok "Код проверен: импорт работает"

    # 7. Перезапуск с проверкой; при неудаче — откат и повторный старт.
    systemctl restart eclipse-vpn
    if [ -f /etc/systemd/system/eclipse-ai.service ]; then
        systemctl restart eclipse-ai
    fi
    local waited=0
    while [ "$waited" -lt 20 ]; do
        sleep 1
        waited=$((waited + 1))
        systemctl is-active --quiet eclipse-vpn && break
    done

    if systemctl is-active --quiet eclipse-vpn; then
        print_ok "Бот перезапущен и работает"
        return 0
    fi

    print_err "Бот не запустился — откатываю на предыдущую версию"
    [ -n "$prev_commit" ] && git reset --hard -q "$prev_commit"
    "$VENV_DIR/bin/pip" install --upgrade -r requirements.txt -q
    systemctl restart eclipse-vpn
    if [ -n "$db_backup" ]; then
        echo "  Если база повреждена миграцией, восстановите копию: $db_backup"
    fi
    echo "  Диагностика: systemctl status eclipse-vpn; journalctl -u eclipse-vpn -n 50"
    return 1
}

# ============================================================
# ПУНКТ 3: ЖЁСТКАЯ ПЕРЕЗАПИСЬ (git fetch + reset)
# ============================================================
do_hard_reset() {
    print_header "⚠️  Жёсткая перезапись"

    if [ ! -d "$INSTALL_DIR/.git" ]; then
        print_err "ECLIPSE Unlimited VPN не установлен в $INSTALL_DIR"
        return 1
    fi

    echo -e "${RED}Внимание! Все локальные изменения в коде будут перезаписаны.${NC}"
    echo -e "${YELLOW}config.py и vpn_bot.db затронуты НЕ будут.${NC}"
    if [ "$AUTO_MODE" = "1" ]; then
        confirm="y"
    else
        read -r -p "Продолжить? (y/N): " confirm
    fi
    if [[ ! "$confirm" =~ ^[YyДд]$ ]]; then
        echo "Отменено."
        return 0
    fi

    cd "$INSTALL_DIR"

    # Жёсткая перезапись: config.py и vpn_bot.db в .gitignore — не затрагиваются
    git fetch origin -q
    local target="origin/main"
    if [ -n "$TARGET_COMMIT" ]; then
        target="$TARGET_COMMIT"
    fi
    git reset --hard "$target" -q
    git clean -fd -q
    print_ok "Код перезаписан ($target)"

    # Обновляем зависимости
    source "$VENV_DIR/bin/activate"
    pip install --upgrade -r requirements.txt -q
    deactivate
    print_ok "Зависимости обновлены"

    # Перезапуск
    systemctl restart eclipse-vpn
    if [ -f /etc/systemd/system/eclipse-ai.service ]; then
        systemctl restart eclipse-ai
    fi
    sleep 2

    if systemctl is-active --quiet eclipse-vpn; then
        print_ok "Бот перезапущен и работает!"
    else
        print_err "Бот не запустился после перезаписи"
        echo "  systemctl status eclipse-vpn"
    fi
}

# ============================================================
# ПУНКТ 2.1: АВТООБНОВЛЕНИЕ ЧЕРЕЗ CRON
# ============================================================
do_install_autoupdate() {
    print_header "⏱ Автообновление через cron"

    local deploy_script="$INSTALL_DIR/auto_deploy.sh"
    if [ ! -f "$deploy_script" ]; then
        print_err "Не найден $deploy_script"
        return 1
    fi
    chmod +x "$deploy_script"

    if crontab -l 2>/dev/null | grep -q "auto_deploy.sh"; then
        crontab -l 2>/dev/null | grep -v "auto_deploy.sh" | crontab -
        print_warn "Прежнее расписание автообновления удалено, ставлю заново"
    fi

    local line="*/5 * * * * $deploy_script >> $INSTALL_DIR/logs/auto_deploy.log 2>&1"
    if ( crontab -l 2>/dev/null; echo "$line" ) | crontab -; then
        print_ok "Автообновление включено: проверка каждые 5 минут"
        echo "  Лог:      $INSTALL_DIR/logs/auto_deploy.log"
        echo "  Отключить: crontab -e и удалить строку с auto_deploy.sh"
        return 0
    fi
    print_err "Не удалось изменить crontab"
    return 1
}

# ============================================================
# ГЛАВНОЕ МЕНЮ
# ============================================================
show_menu() {
    clear
    echo -e "${CYAN}"
    echo "  ╔═══════════════════════════════════════╗"
    echo "  ║       🌐 ECLIPSE Unlimited VPN Manager         ║"
    echo "  ╚═══════════════════════════════════════╝"
    echo -e "${NC}"
    echo "  1) 🚀 Установка"
    echo "  2) 🔄 Мягкое обновление (git pull)"
    echo "  3) ⚠️  Жёсткая перезапись (с GitHub)"
    echo "  4) ⏱  Автообновление через cron (включить)"
    echo ""
    echo "  0) Выход"
    echo ""
    read -r -p "  Выберите действие [0-4]: " choice

    case $choice in
        1) do_install ;;
        2) do_soft_update ;;
        3) do_hard_reset ;;
        4) do_install_autoupdate ;;
        0) echo "Пока! 👋"; exit 0 ;;
        *) echo "Неверный выбор"; return 1 ;;
    esac
}

# Проверка root-прав
if [ "$EUID" -ne 0 ]; then
    print_err "Скрипт должен быть запущен от root (sudo)"
    exit 1
fi

# Проверка на автоматический режим (передан аргумент действия)
if [ -n "$1" ]; then
    ACTION="$1"
    export AUTO_MODE="1"
    
    RC=0
    case "$ACTION" in
        install)
            if [ -z "$2" ] || [ -z "$3" ]; then
                print_err "Для автоматической установки требуются BOT_TOKEN и ADMIN_ID"
                echo "Использование: bash install.sh install <BOT_TOKEN> <ADMIN_ID>"
                exit 1
            fi
            export BOT_TOKEN="$2"
            export ADMIN_ID="$3"
            do_install || RC=$?
            ;;
        update)
            export TARGET_COMMIT="$2"
            do_soft_update || RC=$?
            ;;
        reset)
            export TARGET_COMMIT="$2"
            do_hard_reset || RC=$?
            ;;
        autoupdate)
            do_install_autoupdate || RC=$?
            ;;
        *)
            print_err "Неизвестное действие: $ACTION. Доступно: install, update, reset, autoupdate"
            exit 1
            ;;
    esac
    exit "$RC"
fi

show_menu
