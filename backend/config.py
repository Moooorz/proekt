"""
Настройки всего бэкенда (`backend/config.py`).
=============================================

Зачем нужен этот файл (простыми словами):
Чтобы НЕ искать по всему коду, где лежит база данных, на каком порту запущен сервер
и во сколько начинается рабочий день (чтобы считать опоздания).
Всё собрано в одном месте и читается из файла `.env` (его нельзя загружать в Git!).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import List


def load_dotenv_file(env_path: Path) -> None:
    """
    Читает файл `.env` строчка за строчкой (вида КЛЮЧ=ЗНАЧЕНИЕ) и кладёт в `os.environ`.
    Сделано без сторонних библиотек, чтобы работало сразу из коробки.
    """
    if not env_path.exists() or not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        # Если переменная уже задана в системе — не перезаписываем её
        if key and key not in os.environ:
            os.environ[key] = value


# Определяем корневую папку проекта:
# Ожидаемая структура репозитория:
#   repo_root/
#     ├── frontend/          <- папка Ильи (index.html, camera.html, css/, js/)
#     ├── face_recognizer/   <- ML-модуль Александра (core.py, multicam.py, ...)
#     ├── backend/           <- ЭТА папка (Flask-сервер и база данных)
#     └── .env               <- секретные ключи (создаётся из .env.example)
BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent

# Автоматически подхватываем .env из корня репозитория (если он создан)
load_dotenv_file(PROJECT_ROOT / ".env")
load_dotenv_file(BACKEND_DIR / ".env")


@dataclass(frozen=True)
class BackendConfig:
    """Все главные настройки сервера в одном аккуратном объекте."""

    # --- 1. Где лежат папки ---
    project_root: Path
    frontend_dir: Path
    data_dir: Path

    # --- 2. Веб-сервер Flask ---
    host: str
    port: int
    debug: bool
    max_upload_mb: int
    cors_allowed_origins: List[str]

    # --- 3. База данных (SQLite из коробки, либо MySQL по флагу DB_BACKEND=mysql) ---
    # === [ЧТО НУЖНО ПОДКЛЮЧИТЬ / ОБВЕС: MySQL] ===
    # По умолчанию работает встроенный SQLite (файл backend/data/faceaccess.db) —
    # ничего устанавливать не нужно, запускается сразу на любом компьютере.
    # Когда Матвей поднимет MySQL в облаке, просто поставьте в `.env`:
    #   DB_BACKEND=mysql
    #   MYSQL_HOST=адрес_сервера
    #   MYSQL_PORT=3306
    #   MYSQL_USER=имя_пользователя
    #   MYSQL_PASSWORD=пароль
    #   MYSQL_DATABASE=faceaccess
    # и установите драйвер: pip install pymysql==1.1.1
    db_backend: str
    sqlite_path: Path
    mysql_host: str
    mysql_port: int
    mysql_user: str
    mysql_password: str
    mysql_database: str

    # --- 4. База эмбеддингов (лиц) для ML-модуля ---
    faces_db_path: Path
    use_aes_encryption: bool

    # --- 5. Правила посещаемости ---
    # После этого времени вход считается «Опоздал» (например, 08:30)
    work_start_hour: int
    work_start_minute: int

    # --- 6. Внешние каналы (уведомления и боты) ---
    # === [ЧТО НУЖНО ПОДКЛЮЧИТЬ / ОБВЕС: MAX-бот / Telegram / Email SMTP] ===
    # - Для MAX-бота: получить токен бота в платформе MAX и записать MAX_BOT_TOKEN=... в `.env`
    # - Для Telegram (если нужен): получить токен у @BotFather -> TELEGRAM_BOT_TOKEN=... и TELEGRAM_CHAT_ID=...
    # - Для Email: данные почтового сервера (Яндекс/Mail.ru/корпоративный) -> SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD
    # - Для быстрого ONNX вместо TensorFlow: скачать arcface.onnx -> ONNX_MODEL_PATH=./weights/arcface.onnx
    max_bot_token: str
    telegram_bot_token: str
    telegram_chat_id: str
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    onnx_model_path: str


def get_config() -> BackendConfig:
    """Собирает объект настроек из переменных окружения (с безопасными значениями по умолчанию)."""
    default_frontend = PROJECT_ROOT / "frontend"
    frontend_dir = Path(os.environ.get("FRONTEND_DIR", str(default_frontend))).resolve()

    data_dir = Path(os.environ.get("BACKEND_DATA_DIR", str(BACKEND_DIR / "data"))).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    use_aes = bool(os.environ.get("FACECORE_AES_KEY", "").strip())
    default_faces_file = "faces_db.json.enc" if use_aes else "faces_db.json"

    raw_origins = os.environ.get(
        "CORS_ALLOWED_ORIGINS",
        "http://127.0.0.1:5000,http://localhost:5000,http://127.0.0.1:5500,http://localhost:5500",
    )
    origins = [o.strip() for o in raw_origins.split(",") if o.strip()]

    start_hhmm = os.environ.get("WORK_START_TIME", "08:30").strip()
    try:
        hh_str, mm_str = start_hhmm.split(":")
        work_h, work_m = int(hh_str), int(mm_str)
    except ValueError:
        work_h, work_m = 8, 30

    return BackendConfig(
        project_root=PROJECT_ROOT,
        frontend_dir=frontend_dir,
        data_dir=data_dir,
        host=os.environ.get("FLASK_HOST", "127.0.0.1"),
        port=int(os.environ.get("FLASK_PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG", "false").lower() == "true",
        max_upload_mb=int(os.environ.get("MAX_UPLOAD_MB", "10")),
        cors_allowed_origins=origins,
        db_backend=os.environ.get("DB_BACKEND", "sqlite").strip().lower(),
        sqlite_path=Path(os.environ.get("SQLITE_PATH", str(data_dir / "faceaccess.db"))),
        mysql_host=os.environ.get("MYSQL_HOST", "127.0.0.1"),
        mysql_port=int(os.environ.get("MYSQL_PORT", "3306")),
        mysql_user=os.environ.get("MYSQL_USER", ""),
        mysql_password=os.environ.get("MYSQL_PASSWORD", ""),
        mysql_database=os.environ.get("MYSQL_DATABASE", "faceaccess"),
        faces_db_path=Path(os.environ.get("FACES_DB_PATH", str(data_dir / default_faces_file))),
        use_aes_encryption=use_aes,
        work_start_hour=work_h,
        work_start_minute=work_m,
        max_bot_token=os.environ.get("MAX_BOT_TOKEN", ""),
        telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID", ""),
        smtp_host=os.environ.get("SMTP_HOST", ""),
        smtp_port=int(os.environ.get("SMTP_PORT", "587")),
        smtp_user=os.environ.get("SMTP_USER", ""),
        smtp_password=os.environ.get("SMTP_PASSWORD", ""),
        onnx_model_path=os.environ.get("ONNX_MODEL_PATH", ""),
    )
