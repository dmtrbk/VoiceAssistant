#!/bin/bash
# ==============================================================================
# setup.sh — Скрипт автоматической установки и настройки ассистента Джарвис
# Платформа: Manjaro Linux (GNOME / PipeWire / Wayland / XWayland)
# ==============================================================================

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$PROJECT_DIR/.venv"
SERVICE_DIR="$HOME/.config/systemd/user"
# Пользовательский юнит: ~/.config/systemd/user/voice-assistant.service
SERVICE_FILE="$SERVICE_DIR/voice-assistant.service"
UID_NUM="$(id -u)"

echo "=================================================================="
echo "    🚀 Установка и настройка голосового ассистента «Джарвис»     "
echo "=================================================================="
echo "[+] Каталог проекта: $PROJECT_DIR"

# 1. Установка системных пакетов
echo "[+] Шаг 1/7: Установка системных зависимостей через pacman..."
CORE_PKGS=(
    python python-pip
    portaudio alsa-utils
    git wget unzip tar
    pipewire pipewire-pulse wireplumber libpulse webrtc-audio-processing
    audacious audacious-plugins
    mpv yt-dlp ffmpeg
    cmatrix
    gnome-terminal nautilus gnome-system-monitor
    htop neofetch
    libxcb xcb-util-cursor tk xorg-xhost
    xdotool wmctrl
    conky librsvg
)
sudo pacman -Syu --needed --noconfirm "${CORE_PKGS[@]}"

for opt in telegram-desktop; do
    if pacman -Si "$opt" >/dev/null 2>&1; then
        sudo pacman -S --needed --noconfirm "$opt" || echo "[!] Пакет $opt пропущен."
    fi
done

# 2. Создание каталогов
echo "[+] Шаг 2/7: Подготовка каталогов..."
mkdir -p "$PROJECT_DIR/model"
mkdir -p "$PROJECT_DIR/piper/models"
mkdir -p "$PROJECT_DIR/.tts_cache"
mkdir -p "$HOME/.scripts"
mkdir -p "$SERVICE_DIR"

# 3. Настройка файла конфигурации (.env)
echo "[+] Шаг 3/7: Проверка конфигурации .env..."
ENV_EXAMPLE="$PROJECT_DIR/.env.example"
if [ ! -f "$ENV_EXAMPLE" ]; then
    cat << 'EOF' > "$ENV_EXAMPLE"
# Groq — облачный диалог и аналитика ИИ
# Старт — быстрая 20B. Сильную 120B выбери в настройках (когда Cursor закрыт).
GROQ_API_KEY=
GROQ_MODEL=openai/gpt-oss-20b
# Режим распознавания речи: hybrid (Vosk + Groq Whisper Turbo) или vosk (только оффлайн)
STT_MODE=hybrid
# Характер ассистента: jarvis, sarcastic, brutal, buddy, custom
PERSONA_PRESET=jarvis

# T-Invest — навык «Биржа и портфель»
# Сделки голосом по умолчанию выкл (тумблер или TINKOFF_VOICE_TRADE=true).
# Фон сам торгует только при TINKOFF_AUTO_TRADE=true.
# Пустой флаг — автоторговля лишь в песочнице (TINKOFF_SANDBOX=true).
TINKOFF_TOKEN=
TINKOFF_ACCOUNT_ID=
TINKOFF_SANDBOX=false
TINKOFF_VOICE_TRADE=
TINKOFF_AUTO_TRADE=
TINKOFF_WATCHLIST=SBER,LKOH,YDEX,VTBR
# Крипта — Bybit. Курс без ключа. Спот-автостол снят.
# Голосовые заявки: тумблер «Сделки голосом» или CRYPTO_VOICE_TRADE=true.
# Фон — linear USDT-perpetual, paper по умолчанию (jarvis_linear_settings.json).
BYBIT_API_KEY=
BYBIT_API_SECRET=
BYBIT_TESTNET=false
CRYPTO_VOICE_TRADE=
CRYPTO_WATCHLIST=BTC,ETH,SOL

# Telegram-бот: управление и снимки охраны
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=

# Охрана: камера OpenCV (число или /dev/videoN)
# CAMERA_INDEX=0

# Голос синтеза Piper TTS: ru_RU-dmitri-medium.onnx
PIPER_MODEL=ru_RU-dmitri-medium.onnx
VOICE_SPEED=1.0

# Погода по умолчанию: город (геокодинг) и/или точные координаты.
# Если заданы DEFAULT_LAT и DEFAULT_LON, «какая погода» без города идёт в эту точку.
# DEFAULT_CITY тогда только имя вслух; пустое имя озвучивается как «здесь».
DEFAULT_CITY=Москва
# DEFAULT_LAT=
# DEFAULT_LON=

# Лампа Xiaomi / Yeelight (опционально)
XIAOMI_BULB_IP=
XIAOMI_BULB_TOKEN=

# Cloudflare Workers AI — картинки (FLUX.1 schnell)
CLOUDFLARE_ACCOUNT_ID=
CLOUDFLARE_API_TOKEN=

# Home Assistant (умный дом, тумблер в настройках)
HA_URL=http://127.0.0.1:8123
HA_TOKEN=

# Сессия внимания (в секундах) — как в assistant.py
ATTENTION_TIMEOUT=12
ATTENTION_TIMEOUT_MUSIC=5

# Настройки приглушения звука (Ducking)
DUCKING_VOLUME=8
DUCKING_MODE=duck
MIN_SPEECH_RMS=200

# Поиск и карты: yandex или google
SEARCH_PROVIDER=yandex
MAPS_PROVIDER=yandex
AI_PROVIDER=yandex

# Консольный режим и GUI
CONSOLE_MODE=false
GUI_ENABLED=true
EOF
fi

if [ ! -f "$PROJECT_DIR/.env" ]; then
    echo "[+] Копирую .env.example -> .env"
    cp "$ENV_EXAMPLE" "$PROJECT_DIR/.env"
else
    echo "[+] Файл .env уже существует — пропускаю перезапись."
fi

# В .env лежат торговый токен и ключи API: читать может только владелец.
chmod 600 "$PROJECT_DIR/.env"

# 4. Создание виртуального окружения Python
echo "[+] Шаг 4/7: Настройка виртуального окружения Python..."
if [ ! -d "$VENV_DIR" ]; then
    python -m venv "$VENV_DIR"
fi

"$VENV_DIR/bin/pip" install --upgrade pip
"$VENV_DIR/bin/pip" install -r "$PROJECT_DIR/requirements.txt"

# Торговля — отдельный пакет. Нет пакета — ассистент всё равно ставится.
echo "[+] Торговый пакет jarvis-markets..."
MARKETS_SPEC="${JARVIS_MARKETS_SPEC:-}"
MARKETS_DIR="$(cd "$PROJECT_DIR/.." && pwd)/jarvis-markets"
if [ -z "$MARKETS_SPEC" ] && [ -f "$MARKETS_DIR/pyproject.toml" ]; then
    MARKETS_SPEC="$MARKETS_DIR"
fi
if [ -z "$MARKETS_SPEC" ]; then
    echo "[+] Клонирую https://github.com/dmtrbk/jarvis-markets.git"
    if git clone https://github.com/dmtrbk/jarvis-markets.git "$MARKETS_DIR"; then
        MARKETS_SPEC="$MARKETS_DIR"
    else
        echo "[!] Репозиторий не склонирован (он приватный: нужен gh auth login)."
        echo "    Ассистент встанет без торговли. Позже: JARVIS_MARKETS_SPEC=... ./setup.sh"
    fi
fi
if [ -n "$MARKETS_SPEC" ]; then
    echo "[+] pip install jarvis-markets: $MARKETS_SPEC"
    if [[ "$MARKETS_SPEC" == git+* || "$MARKETS_SPEC" == *"://"* ]]; then
        "$VENV_DIR/bin/pip" install "$MARKETS_SPEC" \
            || echo "[!] Пакет торговли не встал. Ассистент продолжит без него."
    else
        "$VENV_DIR/bin/pip" install -e "$MARKETS_SPEC" \
            || echo "[!] Пакет торговли не встал. Ассистент продолжит без него."
    fi
fi

# 5. Загрузка модели распознавания речи Vosk
echo "[+] Шаг 5/7: Проверка оффлайн-модели Vosk..."
if [ ! -d "$PROJECT_DIR/model/am" ]; then
    echo "[+] Скачиваю русскую модель Vosk (small-ru-0.22)..."
    tmpdir="$(mktemp -d)"
    (
        cd "$tmpdir"
        wget -q --show-progress "https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip"
        unzip -q vosk-model-small-ru-0.22.zip
        cp -a vosk-model-small-ru-0.22/. "$PROJECT_DIR/model/"
    )
    rm -rf "$tmpdir"
else
    echo "[+] Модель Vosk уже установлена."
fi

# 6. Загрузка движка и модели голоса Piper TTS
echo "[+] Шаг 6/7: Проверка движка и моделей Piper TTS..."
if [ ! -x "$PROJECT_DIR/piper/piper" ]; then
    echo "[+] Скачиваю бинарник Piper TTS..."
    tmpdir="$(mktemp -d)"
    (
        cd "$tmpdir"
        wget -q --show-progress "https://github.com/rhasspy/piper/releases/download/v1.2.0/piper_amd64.tar.gz"
        tar -xf piper_amd64.tar.gz
        cp -a piper/. "$PROJECT_DIR/piper/"
    )
    rm -rf "$tmpdir"
    chmod +x "$PROJECT_DIR/piper/piper"
else
    echo "[+] Бинарник Piper уже установлен."
fi

PIPER_ONNX="$PROJECT_DIR/piper/models/ru_RU-dmitri-medium.onnx"
PIPER_JSON="$PIPER_ONNX.json"
if [ ! -s "$PIPER_ONNX" ]; then
    echo "[+] Скачиваю русскую голосовую модель Dmitri (Piper ONNX)..."
    wget -q --show-progress -O "$PIPER_ONNX" \
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx"
    wget -q --show-progress -O "$PIPER_JSON" \
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx.json"
else
    echo "[+] Голосовая модель Dmitri уже установлена."
fi

# Вспомогательные скрипты плеера
if [ ! -f "$HOME/.scripts/player_on.sh" ]; then
    cat << 'EOF' > "$HOME/.scripts/player_on.sh"
#!/bin/bash
xhost +local: >/dev/null 2>&1 || true
pgrep -x audacious >/dev/null || audacious -H --play &
command -v glava >/dev/null && { pgrep -x glava >/dev/null || glava --desktop & }
EOF
    chmod +x "$HOME/.scripts/player_on.sh"
fi

if [ ! -f "$HOME/.scripts/player_off.sh" ]; then
    cat << 'EOF' > "$HOME/.scripts/player_off.sh"
#!/bin/bash
audtool --playback-stop >/dev/null 2>&1 || true
pkill -x audacious || true
pkill -x glava || true
EOF
    chmod +x "$HOME/.scripts/player_off.sh"
fi

# Цифры рынков рисует сфера. Из автозапуска Conky их убираем, остальные виджеты живы.
echo "[+] Цифры рынков — на сфере, не в Conky..."
STARTUP="$HOME/.conky/conky-startup.sh"
if [ -f "$STARTUP" ] && grep -q 'conky_markets.conf' "$STARTUP"; then
    tmp_startup="$(mktemp)"
    grep -v 'conky_markets.conf' "$STARTUP" > "$tmp_startup"
    mv "$tmp_startup" "$STARTUP"
    chmod +x "$STARTUP"
    echo "    Строка conky_markets убрана из $STARTUP"
fi

# 7. Настройка службы systemd и расширения GNOME
echo "[+] Шаг 7/7: Настройка службы systemd..."
echo "    Юнит: $SERVICE_FILE"
cat << EOF > "$SERVICE_FILE"
[Unit]
Description=Voice Assistant Service (Jarvis)
# Не default.target: иначе Qt/xcb стартует до XWayland и падает ABRT.
After=graphical-session.target pipewire.service sound.target
Wants=graphical-session.target

[Service]
Type=simple
WorkingDirectory=$PROJECT_DIR
ExecStartPre=/bin/bash -c 'for i in \$(seq 1 90); do [ -S /tmp/.X11-unix/X0 ] && exit 0; sleep 1; done; echo "[voice-assistant] нет /tmp/.X11-unix/X0 за 90 с" >&2; exit 1'
ExecStart=$VENV_DIR/bin/python assistant.py
Restart=on-failure
RestartSec=5
TimeoutStopSec=5
StartLimitIntervalSec=120
StartLimitBurst=5

Environment=PYTHONUNBUFFERED=1
Environment=JARVIS_HOME=$PROJECT_DIR
Environment=LANG=ru_RU.UTF-8
Environment=LC_ALL=ru_RU.UTF-8
Environment=DISPLAY=:0
Environment=WAYLAND_DISPLAY=wayland-0
Environment=XDG_CURRENT_DESKTOP=GNOME
Environment=DESKTOP_SESSION=gnome
Environment=XDG_SESSION_TYPE=wayland
Environment=XDG_RUNTIME_DIR=/run/user/$UID_NUM
Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$UID_NUM/bus

[Install]
WantedBy=graphical-session.target
EOF

EXT_UUID="jarvis-windows@voiceassistant"
EXT_SRC="$PROJECT_DIR/gnome/$EXT_UUID"
EXT_DST="$HOME/.local/share/gnome-shell/extensions/$EXT_UUID"
if [ -d "$EXT_SRC" ]; then
    mkdir -p "$HOME/.local/share/gnome-shell/extensions"
    ln -sfn "$EXT_SRC" "$EXT_DST"
    gnome-extensions enable "$EXT_UUID" 2>/dev/null || true
fi

systemctl --user daemon-reload
systemctl --user enable voice-assistant.service

echo ""
echo "=================================================================="
echo "    ✅ Установка завершена успешно!                              "
echo "=================================================================="
echo "1. Ключи в $PROJECT_DIR/.env:"
echo "   GROQ_API_KEY — облачный диалог и гибридное STT Groq Whisper Turbo"
echo "   STT_MODE — режим распознавания: hybrid (Vosk + Whisper) или vosk"
echo "   TINKOFF_TOKEN — биржа (сводка; сделки — тумблер «Сделки голосом»)"
echo "   TINKOFF_VOICE_TRADE=true — заявки голосом (по умолчанию выкл)"
echo "   TINKOFF_AUTO_TRADE=true — фоновые заявки на живом счёте"
echo "   TINKOFF_SANDBOX=true — песочница без реальных денег"
echo "   BYBIT_API_KEY / BYBIT_API_SECRET — Bybit (курс без ключа)"
echo "   BYBIT_TESTNET=true — бумажный счёт api-testnet.bybit.com"
echo "   CRYPTO_VOICE_TRADE=true — спот-заявки голосом (по умолчанию выкл)"
echo "   Linear — paper, пока в настройках стола не выключить paper"
echo "   Торговля: тумблер в настройках, пакет jarvis-markets"
echo "   CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN — картинки Flux"
echo "   CAMERA_INDEX — камера охраны (по умолчанию 0)"
echo "   Тумблеры: правый клик по сфере или «открой настройки»"
echo ""
echo "2. Служба systemd --user:"
echo "   Юнит: $SERVICE_FILE"
echo "   TimeoutStopSec=5 (SIGTERM сразу os._exit, без ожидания TTS)"
echo "   systemctl --user start voice-assistant.service    # Запуск"
echo "   systemctl --user restart voice-assistant.service  # Перезапуск"
echo "   systemctl --user status voice-assistant.service   # Статус"
echo "   journalctl --user -u voice-assistant.service -f   # Логи"
echo "   После ручной правки юнита: systemctl --user daemon-reload"
echo ""
echo "3. Консольный текстовый режим:"
echo "   $VENV_DIR/bin/python cli.py          # Интерактивный диалог в терминале"
echo "   $VENV_DIR/bin/python cli.py --mute   # Режим без звука"
echo ""
echo "4. Настройка аппаратного эхоподавления (AEC):"
echo "   ./setup_echo_cancel.sh"
echo "   Микрофон AEC по умолчанию; опорный сигнал — текущий выход (колонки или Bluetooth)."
echo ""
echo "5. Справочник команд и диалога: $PROJECT_DIR/commands.txt"
echo "   Голый глагол («включи») уточняет объект; «что?» повторяет последнюю мысль."
echo ""
echo "6. Переезд со старого ПК (не копировать .venv):"
echo "   scp старый:~/VoiceAssistant/.env $PROJECT_DIR/.env"
echo "   scp старый:~/VoiceAssistant/skills_enabled.json $PROJECT_DIR/"
echo "   scp старый:~/VoiceAssistant/jarvis_holds.json $PROJECT_DIR/"
echo "   scp старый:~/VoiceAssistant/jarvis_bought.json $PROJECT_DIR/"
echo "   scp старый:~/VoiceAssistant/jarvis_trades.json $PROJECT_DIR/"
echo "   scp старый:~/VoiceAssistant/jarvis_crypto_holds.json $PROJECT_DIR/"
echo "   scp старый:~/VoiceAssistant/jarvis_crypto_bought.json $PROJECT_DIR/"
echo "   scp старый:~/VoiceAssistant/jarvis_crypto_trades.json $PROJECT_DIR/"
echo "=================================================================="
