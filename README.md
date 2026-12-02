# FaceAccess v4.1 — Нативное C++17 GDI+ приложение + Встроенный Python ML + Бэкенд + Фронтенд

Полная готовая версия проекта для GitHub с **плавным современным десктоп-интерфейсом на C++17 (GDI+)**, **страницами прямо внутри окна без браузера**, **кнопкой тёмной/светлой темы**, **живой камерой** и **базой людей с фото прямо с веб-камеры**.

---

## Из чего состоит проект

1. **`cpp_app/`** — нативное приложение на **C++17** (`FaceAccess.exe`, Win32 + GDI+ двойная буферизация + DWM + Windows Job Object):
   - запускается двойным кликом по ярлыку **«FaceAccess FaceID»** на рабочем столе (со своей иконкой, без чёрного окна консоли и **без открытия браузера/сайта**);
   - имеет узкую левую панель навигации по 4 страницам прямо внутри окна: **Главная / Живая камера**, **База людей**, **Журнал посещений**, **Настройки**;
   - мгновенно переключает **Тёмную (графитовую)** и **Светлую** темы (кнопка-иконка внизу сайдбара и в Настройках);
   - общается с встроенным **`cpp_app/scripts/ml_worker.py`** напрямую по stdin/stdout JSON-потоку (автоматически находит настоящий Python, обходя фейковую заглушку Microsoft Store `WindowsApps`, умеет ставить OpenCV в 1 клик и автоматически гасит дочерний процесс через Windows Job Object при закрытии).
2. **`frontend/`** — 10 очищенных HTML-страниц + `js/api.js` + `js/live-app.js`:
   - полностью убраны все заглушки (`DEMO_*`, `admin123`, фейковые цифры);
   - на всех страницах работает кнопка переключения тёмной/светлой темы;
   - на странице `people.html` в окне «Добавить человека» есть кнопка **«Сфотать с камеры»** — можно сразу сфотографировать человека с веб-камеры и обучить ML.
3. **`backend/`** — Flask REST API, 8 SQL-таблиц (SQLite из коробки, готово к MySQL), `scrypt`-пароли, аналитика, отчёты, уведомления и мост к ML (`face_recognizer/` и `face_recognition_module/`).
4. **`face_recognizer/`** — ML-модуль v3.0 (OpenCV + DeepFace / ONNX, мульти-камера Re-ID, 152-ФЗ AES-256-GCM/HMAC, MAX-бот).
5. **`desktop_app.py`** — резервное автономное Tkinter-окно (работает без браузера и без БД).

---

## Быстрая сборка и установка ярлыка на Windows (1 раз)

```bat
REM 1. Установить Python-зависимости
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env

REM 2. Собрать C++17 приложение FaceAccess.exe + иконку + ярлык на Рабочем столе
cpp_app\build_windows.bat
```

После выполнения скрипта:
- на Рабочем столе появится ярлык **«FaceAccess FaceID»** с иконкой;
- скомпилированный `FaceAccess.exe` окажется в папке `cpp_app\build\FaceAccess.exe` (и копия рядом для удобства);
- просто дважды кликните по ярлыку на рабочем столе!

> Нужен любой компилятор C++17 для Windows: **MinGW-w64 (`g++`)** (например из MSYS2 / WinLibs) или **Visual Studio Build Tools (`cmake`)**. Скрипт `build_windows.bat` сам найдёт установленный компилятор.

---

## Структура репозитория для GitHub

```text
FaceAccess/
├── cpp_app/                         # ← НОВОЕ v4.1: Плавное C++17 GDI+ приложение без браузера
│   ├── src/
│   │   ├── main.cpp                 # Frameless GDI+ окно: 4 страницы, живая камера, база, журнал, тема
│   │   ├── python_bridge.hpp/.cpp   # Двусторонний канал stdin/stdout <-> ml_worker.py + Job Object
│   │   ├── json_mini.hpp            # Лёгкий C++17 парсер/генератор JSON без зависимостей
│   │   ├── theme.hpp                # Тёмная графитовая и светлая палитры v4.1
│   │   └── config_store.hpp         # Настройки INI + умный поиск Python (без WindowsApps stub)
│   ├── assets/app_icon.rc           # Вшивает иконку FaceID в FaceAccess.exe
│   ├── scripts/
│   │   ├── ml_worker.py             # Встроенный Python ML-движок (камера, база, журнал, CSV, pip)
│   │   ├── generate_icon.py         # Генерирует 64×64 PNG-in-ICO иконку щита FaceID
│   │   └── create_shortcut.vbs      # Создаёт ярлык «FaceAccess FaceID» на Рабочем столе
│   ├── tests/test_cpp_core.cpp      # C++17 юнит-тесты темы, конфигурации и JSON-парсера
│   ├── CMakeLists.txt               # Сборка CMake (Windows GDI+ / Linux / macOS)
│   └── build_windows.bat            # Сборка FaceAccess.exe + ярлык в 1 клик
├── frontend/                        # 10 живых HTML-страниц + api.js + live-app.js (тема + фото с камеры)
├── backend/                         # Flask API + SQLite/MySQL + мост к ML
├── face_recognizer/                 # ML-модуль v3.0 (или ваша папка face_recognition_module/)
├── tests/                           # 62 автотеста pytest (ML + Backend)
├── desktop_app.py                   # Резервное Tkinter-окно без браузера
├── run.py                           # Единая точка входа Python (`python run.py` / `python run.py --gui`)
├── .env.example                     # Шаблон ключей (реальный .env не коммитить!)
├── .gitignore                       # Исключает .env, *.db, *.exe, cpp_app/build/, venv/
└── requirements.txt                 # Зафиксированные зависимости Python
```

---

## Проверка автотестами перед `git push`

```bash
# Python-тесты (ML + Backend)
pytest -v

# C++17 тесты (MinGW / Linux / macOS)
g++ -std=c++17 -Icpp_app/src cpp_app/tests/test_cpp_core.cpp -o test_cpp_core && ./test_cpp_core
```

---

## Дополнительные внешние интеграции (опционально)

Всё работает **сразу локально** (веб-камера, SQLite, JSON/AES-база, CSV/Excel/PDF). При желании подключите в `.env`:

| Обвес / API | Что нужно добыть | Куда вписать |
| :--- | :--- | :--- |
| **Облачная БД MySQL** | Хост, порт, логин, пароль + `pip install pymysql==1.1.1` | `DB_BACKEND=mysql` и `MYSQL_*` в `.env` |
| **Шифрование 152-ФЗ** | Ключи через `generate_aes256_key_b64()` | `FACECORE_AES_KEY`, `FACECORE_HMAC_KEY` в `.env` |
| **Бот MAX / Telegram** | Токен бота + `chat_id` | `MAX_BOT_TOKEN`, `TELEGRAM_BOT_TOKEN` в `.env` |
| **Почта (SMTP)** | Пароль приложения SMTP | `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD` в `.env` |
| **Ускорение ONNX (CPU ×3)** | Файл весов `arcface.onnx` | `ONNX_MODEL_PATH=./weights/arcface.onnx` в `.env` |
