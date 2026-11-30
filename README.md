# FaceAccess v3.0 — единый проект (`frontend/` + `backend/` + `face_recognizer/`)

Полная связка из трёх частей:
1. **`frontend/`** (папка Ильи) — 10 готовых HTML-страниц интерфейса на Bootstrap 5.3 + PWA.
2. **`backend/`** (новая папка) — Flask REST API, авторизация админов (`scrypt`), SQLite/MySQL, аналитика, отчёты, уведомления и безопасная раздача фронтенда.
3. **`face_recognizer/`** (папка Александра) — ML-модуль v3.0 (OpenCV + DeepFace / ONNX, мульти-камера Re-ID, 152-ФЗ AES-256-GCM/HMAC, MAX-бот).

---

## Что добавить в ваш Git-репозиторий (рядом с 2 существующими папками)

```text
ваш-репозиторий/
├── frontend/                        # ← УЖЕ ЕСТЬ (страницы Ильи)
│   └── js/
│       └── api.js                   # ← ДОБАВИТЬ (скопировать из backend/frontend_api_bridge.js)
├── face_recognizer/                 # ← УЖЕ ЕСТЬ (ML-модуль Александра v3.0)
├── backend/                         # ← ДОБАВИТЬ (новая папка бэкенда)
│   ├── __init__.py
│   ├── config.py                    # Настройки, пути и чтение .env
│   ├── db.py                        # 8 SQL-таблиц (SQLite из коробки, готово под MySQL)
│   ├── ml_service.py                # Мост Flask <-> face_recognizer v3.0
│   ├── app.py                       # Все REST API маршруты + раздача frontend/
│   └── frontend_api_bridge.js       # Готовый клиент window.FaceAccessAPI для фронта
├── tests/
│   ├── test_face_recognizer.py      # 43 теста ядра ML
│   ├── test_v3_extensions.py        # 14 тестов ML v3.0
│   └── test_backend_api.py          # 5 тестов БД, безопасности и Flask API
├── run.py                           # ← ДОБАВИТЬ (запуск всего проекта одной командой)
├── .env.example                     # ← ОБНОВИТЬ (шаблон ключей; реальный .env не коммитить!)
├── requirements.txt                 # Зависимости Python
└── .gitignore                       # Исключает .env, *.db, *.enc, venv/, веса моделей
```

---

## Запуск всего проекта одной командой

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env

# 1. Прогон всех автотестов (62 теста: ML + Backend)
pytest -v

# 2. Запуск всего FaceAccess (Фронтенд + Бэкенд + ML)
python run.py
# Откройте в браузере: http://127.0.0.1:5000/
```

---

## Что нужно подключить дополнительно (внешние API и обвес)

Бэкенд запускается и работает **сразу локально** (веб-камера браузера, SQLite, JSON/AES-база, CSV/Excel/печать PDF).
Когда команда будет готова к продакшену, подключите по желанию:

| Обвес / API | Что нужно добыть | Куда вписать |
| :--- | :--- | :--- |
| **Облачная БД MySQL** | Хост, порт, логин, пароль, имя БД + `pip install pymysql==1.1.1` | `DB_BACKEND=mysql` и `MYSQL_*` в `.env` (см. комментарий в `backend/db.py`) |
| **Шифрование 152-ФЗ** | Сгенерировать ключи через `generate_aes256_key_b64()` | `FACECORE_AES_KEY`, `FACECORE_HMAC_KEY`, `FACECORE_ADMIN_TOKEN` в `.env` |
| **Бот в мессенджере MAX** | Токен бота MAX + указать webhook `https://домен/api/bot/max/webhook` | `MAX_BOT_TOKEN` в `.env` |
| **Уведомления в Telegram** | Токен от `@BotFather` + `chat_id` группы | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` в `.env` |
| **Почтовые рассылки (Email)** | Пароль приложения SMTP (Яндекс / Mail.ru / корпоративный) | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` в `.env` |
| **Ускорение ONNX (CPU ×3)** | Файл весов `arcface.onnx` (InsightFace / ONNX Model Zoo) | `ONNX_MODEL_PATH=./weights/arcface.onnx` в `.env` |
| **Стационарные IP-камеры** | RTSP-ссылка камеры (`rtsp://user:pass@ip:554/stream1`) | Отдельный OpenCV-воркер шлёт кадры в `POST /api/camera/recognize` |
| **Нативные `.xlsx` / `.pdf`** | `pip install openpyxl weasyprint` (сейчас работают Excel-CSV и печатный HTML→PDF) | `backend/app.py` (см. пометку `[ОБВЕС]`) |
