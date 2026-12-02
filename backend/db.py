"""
Слой работы с базой данных (`backend/db.py`).
=============================================

Зачем нужен этот файл (простыми словами):
Здесь хранятся ВСЕ таблички нашей системы:
1. `users`         — администраторы, которые заходят в веб-панель (`login.html`, `profile.html`, `settings.html`).
2. `sessions`      — токены входа (чтобы сервер знал, кто сейчас залогинен).
3. `people`        — люди в базе (`people.html`: имя, фамилия, группа, email, телефон, активен ли).
4. `attendance`    — журнал посещений (`attendance.html`, `index.html`: кто во сколько вошёл/вышел, статус).
5. `notifications` — лента уведомлений (`notifications.html`: опоздания, неизвестные лица, системные события).
6. `reports`       — история сгенерированных отчётов (`reports.html`).
7. `settings`      — все настройки системы и шаблоны уведомлений (`settings.html`).
8. `admin_audit`   — журнал действий админов (`profile.html`: кто кого добавил или поменял настройки).

Безопасность:
- Все SQL-запросы параметризованные (через `?`), поэтому SQL-инъекции невозможны.
- Пароли НИКОГДА не хранятся в открытом виде — только хэш `scrypt` со случайной солью.
- Из коробки работает встроенный SQLite (файл `faceaccess.db`). Для переключения на MySQL
  достаточно задать `DB_BACKEND=mysql` и установить `pymysql` (см. комментарий ниже).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("backend.db")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso() -> str:
    return _utc_now().isoformat()


def hash_password(password: str) -> str:
    """
    Превращает пароль в безопасный необратимый хэш `scrypt` со случайной солью.
    Даже если кто-то украдёт файл базы, пароль он прочитать не сможет.
    """
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Проверяет пароль за постоянное время (защита от атак по времени)."""
    try:
        alg, salt_hex, dk_hex = stored_hash.split("$")
        if alg != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(dk_hex)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


# Дефолтные настройки (совпадают с тем, что нарисовано в settings.html и notifications.html)
DEFAULT_SETTINGS: Dict[str, Any] = {
    "camera": {
        "device": "Камера #1 (USB 2.0)",
        "resolution": "1280x720",
        "scan_fps": 10,
        "max_faces": 10,
    },
    "recognition": {
        "threshold_pct": 85,
        "model_name": "ArcFace",
        "liveness_check": True,
        "anti_spoof": True,
        "emotion_detect": True,
        "demographics_detect": True,
    },
    "notifications": {
        "max_bot": True,
        "telegram": False,
        "email": False,
        "browser_push": True,
        "on_late": True,
        "on_absent": True,
        "on_error": True,
        "on_unknown": True,
    },
    "notification_templates": {
        "late": "Опоздание: {name}, вход в {time}",
        "absent": "{name} отсутствует сегодня",
        "system": "Система: {event}",
        "unknown": "Неизвестное лицо на камере {camera}",
    },
    "appearance": {
        "theme": "light",
        "language": "ru",
        "accent_color": "#0d6efd",
    },
    "backup": {
        "auto_backup": True,
        "schedule": "03:00",
        "last_backup_at": None,
    },
}


class Database:
    """
    Удобный потокобезопасный класс для всех операций с таблицами.

    === [ЧТО НУЖНО ПОДКЛЮЧИТЬ / ОБВЕС: Переезд на MySQL] ===
    Сейчас по умолчанию используется SQLite (встроен в Python, работает без установки СУБД).
    Если нужно переехать на MySQL (этап облака Матвея):
    1. Установите `pip install pymysql==1.1.1`.
    2. Пропишите `DB_BACKEND=mysql` и параметры `MYSQL_*` в `.env`.
    3. Замените подключение `_connect()` ниже на `pymysql.connect(...)` (а `?` в SQL на `%s`) —
       вся бизнес-логика и эндпоинты в `app.py` менять НЕ придётся!
    """

    def __init__(self, sqlite_path: Path) -> None:
        self.sqlite_path = Path(sqlite_path)
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()
        self._seed_defaults()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.sqlite_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row  # Чтобы обращаться к колонкам по имени: row["email"]
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        """Создаёт все 8 таблиц при первом запуске, если их ещё нет."""
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    first_name TEXT NOT NULL,
                    last_name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    phone TEXT DEFAULT '',
                    role TEXT NOT NULL DEFAULT 'admin',
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS people (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    first_name TEXT NOT NULL,
                    last_name TEXT NOT NULL,
                    full_name TEXT NOT NULL UNIQUE,
                    group_name TEXT DEFAULT '10 класс',
                    email TEXT DEFAULT '',
                    phone TEXT DEFAULT '',
                    notes TEXT DEFAULT '',
                    aliases_json TEXT DEFAULT '[]',
                    active INTEGER NOT NULL DEFAULT 1,
                    is_guest INTEGER NOT NULL DEFAULT 0,
                    expires_at TEXT,
                    reference_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS attendance (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    person_id INTEGER,
                    person_name TEXT NOT NULL,
                    group_name TEXT DEFAULT '',
                    event_date TEXT NOT NULL,
                    check_in TEXT NOT NULL,
                    check_out TEXT,
                    status TEXT NOT NULL,
                    camera_id TEXT DEFAULT 'cam-1',
                    confidence REAL DEFAULT 0.0,
                    emotion TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (person_id) REFERENCES people(id) ON DELETE SET NULL
                );

                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    type TEXT NOT NULL,
                    icon TEXT NOT NULL,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    is_read INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    report_type TEXT NOT NULL,
                    date_from TEXT NOT NULL,
                    date_to TEXT NOT NULL,
                    group_name TEXT DEFAULT 'Все группы',
                    total_records INTEGER NOT NULL DEFAULT 0,
                    attendance_pct REAL NOT NULL DEFAULT 0.0,
                    late_count INTEGER NOT NULL DEFAULT 0,
                    rows_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS admin_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_email TEXT NOT NULL,
                    action TEXT NOT NULL,
                    icon TEXT DEFAULT 'bi-info-circle-fill',
                    color TEXT DEFAULT 'primary',
                    created_at TEXT NOT NULL
                );
                """
            )

    def _seed_defaults(self) -> None:
        """Заполняет базовые настройки и (если задан в .env) создаёт первого админа."""
        now = _utc_iso()
        with self._lock, self._connect() as conn:
            for key, val in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                    (key, json.dumps(val, ensure_ascii=False), now),
                )

            # Создаём первого администратора ТОЛЬКО если таблица пуста И задан пароль в `.env`
            # (либо через маршрут первичной настройки POST /api/auth/setup-admin)
            count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            env_email = os.environ.get("FACEACCESS_ADMIN_EMAIL", "").strip()
            env_pass = os.environ.get("FACEACCESS_ADMIN_PASSWORD", "").strip()
            if count == 0 and env_email and env_pass:
                conn.execute(
                    """
                    INSERT INTO users (first_name, last_name, email, phone, role, password_hash, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "Илья",
                        "Админов",
                        env_email.lower(),
                        "+7 900 111-22-33",
                        "admin",
                        hash_password(env_pass),
                        now,
                    ),
                )
                logger.info("Создан начальный администратор из .env: %s", env_email.lower())

    # ------------------------------------------------------------------
    # 1. Пользователи и авторизация (login.html, profile.html, settings.html)
    # ------------------------------------------------------------------

    def has_any_user(self) -> bool:
        with self._lock, self._connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0

    def create_user(
        self,
        first_name: str,
        last_name: str,
        email: str,
        password: str,
        role: str = "admin",
        phone: str = "",
    ) -> Dict[str, Any]:
        now = _utc_iso()
        clean_email = email.strip().lower()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO users (first_name, last_name, email, phone, role, password_hash, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (first_name.strip(), last_name.strip(), clean_email, phone.strip(), role, hash_password(password), now),
            )
            uid = cur.lastrowid
            row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            return self._user_public(row)

    def authenticate_user(self, email: str, password: str) -> Optional[Dict[str, Any]]:
        clean_email = email.strip().lower()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (clean_email,)).fetchone()
            if row is None or not verify_password(password, row["password_hash"]):
                return None
            return self._user_public(row)

    def create_session(self, user_id: int, remember: bool = False) -> str:
        token = secrets.token_urlsafe(32)
        now = _utc_now()
        ttl = timedelta(days=14 if remember else 1)
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (token, user_id, now.isoformat(), (now + ttl).isoformat()),
            )
        return token

    def get_user_by_token(self, token: str) -> Optional[Dict[str, Any]]:
        if not token:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT u.*, s.expires_at
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token = ?
                """,
                (token,),
            ).fetchone()
            if row is None:
                return None
            if datetime.fromisoformat(row["expires_at"]) < _utc_now():
                conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                return None
            return self._user_public(row)

    def delete_session(self, token: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))

    def list_users(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY id ASC").fetchall()
            return [self._user_public(r) for r in rows]

    def update_user_profile(
        self,
        user_id: int,
        first_name: str,
        last_name: str,
        email: str,
        phone: str,
    ) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE users SET first_name=?, last_name=?, email=?, phone=? WHERE id=?",
                (first_name.strip(), last_name.strip(), email.strip().lower(), phone.strip(), user_id),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return self._user_public(row) if row else None

    def change_user_password(self, user_id: int, old_password: str, new_password: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None or not verify_password(old_password, row["password_hash"]):
                return False
            conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(new_password), user_id))
            return True

    def delete_user(self, user_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
            return cur.rowcount > 0

    @staticmethod
    def _user_public(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "first_name": row["first_name"],
            "last_name": row["last_name"],
            "full_name": f"{row['first_name']} {row['last_name']}".strip(),
            "email": row["email"],
            "phone": row["phone"],
            "role": row["role"],
            "created_at": row["created_at"],
        }

    # ------------------------------------------------------------------
    # 2. База людей (`people.html`)
    # ------------------------------------------------------------------

    def upsert_person(
        self,
        first_name: str,
        last_name: str,
        group_name: str = "10 класс",
        email: str = "",
        phone: str = "",
        notes: str = "",
        aliases: Optional[Sequence[str]] = None,
        active: bool = True,
        is_guest: bool = False,
        expires_at: Optional[str] = None,
        reference_count: int = 1,
    ) -> Dict[str, Any]:
        full_name = f"{first_name.strip()} {last_name.strip()}".strip()
        aliases_json = json.dumps(list(aliases or []), ensure_ascii=False)
        now = _utc_iso()
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT id FROM people WHERE full_name = ?", (full_name,)).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE people
                    SET first_name=?, last_name=?, group_name=?, email=?, phone=?, notes=?,
                        aliases_json=?, active=?, is_guest=?, expires_at=?, reference_count=?
                    WHERE id=?
                    """,
                    (
                        first_name.strip(),
                        last_name.strip(),
                        group_name.strip(),
                        email.strip(),
                        phone.strip(),
                        notes.strip(),
                        aliases_json,
                        1 if active else 0,
                        1 if is_guest else 0,
                        expires_at,
                        int(reference_count),
                        existing["id"],
                    ),
                )
                pid = existing["id"]
            else:
                cur = conn.execute(
                    """
                    INSERT INTO people
                    (first_name, last_name, full_name, group_name, email, phone, notes,
                     aliases_json, active, is_guest, expires_at, reference_count, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        first_name.strip(),
                        last_name.strip(),
                        full_name,
                        group_name.strip(),
                        email.strip(),
                        phone.strip(),
                        notes.strip(),
                        aliases_json,
                        1 if active else 0,
                        1 if is_guest else 0,
                        expires_at,
                        int(reference_count),
                        now,
                    ),
                )
                pid = cur.lastrowid
            row = conn.execute("SELECT * FROM people WHERE id = ?", (pid,)).fetchone()
            return self._person_dict(row)

    def list_people(
        self,
        group_name: Optional[str] = None,
        active: Optional[bool] = None,
        search: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if group_name and group_name not in {"Все", "Все группы"}:
            clauses.append("group_name = ?")
            params.append(group_name)
        if active is not None:
            clauses.append("active = ?")
            params.append(1 if active else 0)
        if search:
            like = f"%{search.strip().lower()}%"
            clauses.append("(LOWER(full_name) LIKE ? OR LOWER(email) LIKE ? OR LOWER(aliases_json) LIKE ?)")
            params.extend([like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock, self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM people {where_sql} ORDER BY id DESC", params).fetchall()
            return [self._person_dict(r) for r in rows]

    def get_person(self, person_id: int) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM people WHERE id = ?", (person_id,)).fetchone()
            return self._person_dict(row) if row else None

    def get_person_by_name(self, full_name: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM people WHERE LOWER(full_name) = ?",
                (full_name.strip().lower(),),
            ).fetchone()
            return self._person_dict(row) if row else None

    def update_person_meta(self, person_id: int, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        existing = self.get_person(person_id)
        if not existing:
            return None
        first_name = str(fields.get("first_name", existing["first_name"])).strip()
        last_name = str(fields.get("last_name", existing["last_name"])).strip()
        full_name = f"{first_name} {last_name}".strip()
        aliases = fields.get("aliases", existing["aliases"])
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE people
                SET first_name=?, last_name=?, full_name=?, group_name=?, email=?, phone=?, notes=?,
                    aliases_json=?, active=?, reference_count=?
                WHERE id=?
                """,
                (
                    first_name,
                    last_name,
                    full_name,
                    str(fields.get("group_name", existing["group_name"])),
                    str(fields.get("email", existing["email"])),
                    str(fields.get("phone", existing["phone"])),
                    str(fields.get("notes", existing["notes"])),
                    json.dumps(list(aliases), ensure_ascii=False),
                    1 if fields.get("active", existing["active"]) else 0,
                    int(fields.get("reference_count", existing["reference_count"])),
                    person_id,
                ),
            )
            row = conn.execute("SELECT * FROM people WHERE id = ?", (person_id,)).fetchone()
            return self._person_dict(row)

    def delete_person(self, person_id: int) -> Optional[str]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT full_name FROM people WHERE id = ?", (person_id,)).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM people WHERE id = ?", (person_id,))
            return str(row["full_name"])

    def clear_all_people(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM people")

    @staticmethod
    def _person_dict(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "first_name": row["first_name"],
            "last_name": row["last_name"],
            "full_name": row["full_name"],
            "group_name": row["group_name"],
            "email": row["email"],
            "phone": row["phone"],
            "notes": row["notes"],
            "aliases": json.loads(row["aliases_json"] or "[]"),
            "active": bool(row["active"]),
            "is_guest": bool(row["is_guest"]),
            "expires_at": row["expires_at"],
            "reference_count": row["reference_count"],
            "added": row["created_at"][:10],
            "created_at": row["created_at"],
        }

    # ------------------------------------------------------------------
    # 3. Журнал посещений (`attendance.html`, `index.html`, `analytics.html`)
    # ------------------------------------------------------------------

    def record_attendance(
        self,
        person_name: str,
        camera_id: str = "cam-1",
        confidence: float = 0.0,
        emotion: str = "",
        work_start_hour: int = 8,
        work_start_minute: int = 30,
        event_dt: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """
        Умная отметка посещения:
        - Если человек зашёл впервые сегодня -> ставим `check_in` и статус «Присутствует» или «Опоздал».
        - Если уже есть запись за сегодня без `check_out` (и прошло > 2 минут) -> можно обновить выход.
        """
        dt = event_dt or datetime.now()
        event_date = dt.strftime("%Y-%m-%d")
        hhmm = dt.strftime("%H:%M")
        person = self.get_person_by_name(person_name)
        person_id = person["id"] if person else None
        group_name = person["group_name"] if person else "Гость"

        is_late = (dt.hour > work_start_hour) or (
            dt.hour == work_start_hour and dt.minute > work_start_minute
        )
        status = "Опоздал" if is_late else "Присутствует"

        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM attendance WHERE LOWER(person_name) = ? AND event_date = ? ORDER BY id DESC LIMIT 1",
                (person_name.strip().lower(), event_date),
            ).fetchone()
            if existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO attendance
                    (person_id, person_name, group_name, event_date, check_in, check_out, status, camera_id, confidence, emotion, created_at)
                    VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)
                    """,
                    (
                        person_id,
                        person_name,
                        group_name,
                        event_date,
                        hhmm,
                        status,
                        camera_id,
                        round(float(confidence), 4),
                        emotion,
                        _utc_iso(),
                    ),
                )
                row = conn.execute("SELECT * FROM attendance WHERE id = ?", (cur.lastrowid,)).fetchone()
                return {**self._attendance_dict(row), "is_new_today": True, "is_late": is_late}

            # Повторный проход сегодня — обновляем уверенность/камеру (а check_out ставится отдельной кнопкой или по выходу)
            conn.execute(
                "UPDATE attendance SET camera_id=?, confidence=?, emotion=? WHERE id=?",
                (camera_id, round(float(confidence), 4), emotion or existing["emotion"], existing["id"]),
            )
            row = conn.execute("SELECT * FROM attendance WHERE id = ?", (existing["id"],)).fetchone()
            return {**self._attendance_dict(row), "is_new_today": False, "is_late": existing["status"] == "Опоздал"}

    def mark_checkout(self, attendance_id: int, checkout_hhmm: Optional[str] = None) -> Optional[Dict[str, Any]]:
        hhmm = checkout_hhmm or datetime.now().strftime("%H:%M")
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE attendance SET check_out=?, status='Вышел' WHERE id=?",
                (hhmm, attendance_id),
            )
            row = conn.execute("SELECT * FROM attendance WHERE id = ?", (attendance_id,)).fetchone()
            return self._attendance_dict(row) if row else None

    def list_attendance(
        self,
        event_date: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        search: Optional[str] = None,
        group_name: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if event_date:
            clauses.append("event_date = ?")
            params.append(event_date)
        if date_from:
            clauses.append("event_date >= ?")
            params.append(date_from)
        if date_to:
            clauses.append("event_date <= ?")
            params.append(date_to)
        if search:
            clauses.append("LOWER(person_name) LIKE ?")
            params.append(f"%{search.strip().lower()}%")
        if group_name and group_name not in {"Все", "Все группы"}:
            clauses.append("group_name = ?")
            params.append(group_name)
        if status and status != "Все":
            clauses.append("status = ?")
            params.append(status)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(int(limit))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM attendance {where_sql} ORDER BY event_date DESC, check_in DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._attendance_dict(r) for r in rows]

    def delete_attendance_ids(self, ids: Sequence[int]) -> int:
        clean_ids = [int(i) for i in ids]
        if not clean_ids:
            return 0
        placeholders = ",".join("?" for _ in clean_ids)
        with self._lock, self._connect() as conn:
            cur = conn.execute(f"DELETE FROM attendance WHERE id IN ({placeholders})", clean_ids)
            return cur.rowcount

    @staticmethod
    def _attendance_dict(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "person_id": row["person_id"],
            "name": row["person_name"],
            "group": row["group_name"],
            "date": row["event_date"],
            "check_in": row["check_in"],
            "check_out": row["check_out"] or "—",
            "status": row["status"],
            "camera_id": row["camera_id"],
            "confidence": row["confidence"],
            "emotion": row["emotion"],
            "created_at": row["created_at"],
        }

    # ------------------------------------------------------------------
    # 4. Уведомления (`notifications.html`)
    # ------------------------------------------------------------------

    def add_notification(self, notif_type: str, title: str, message: str, icon: Optional[str] = None) -> Dict[str, Any]:
        default_icons = {
            "warning": "bi-exclamation-triangle-fill",
            "danger": "bi-shield-exclamation",
            "success": "bi-check-circle-fill",
            "info": "bi-info-circle-fill",
        }
        chosen_icon = icon or default_icons.get(notif_type, "bi-bell-fill")
        now = _utc_iso()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO notifications (type, icon, title, message, is_read, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                (notif_type, chosen_icon, title, message, now),
            )
            row = conn.execute("SELECT * FROM notifications WHERE id = ?", (cur.lastrowid,)).fetchone()
            return self._notif_dict(row)

    def list_notifications(self, notif_type: str = "all", search: str = "") -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if notif_type and notif_type != "all":
            clauses.append("type = ?")
            params.append(notif_type)
        if search:
            like = f"%{search.strip().lower()}%"
            clauses.append("(LOWER(title) LIKE ? OR LOWER(message) LIKE ?)")
            params.extend([like, like])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM notifications {where_sql} ORDER BY id DESC LIMIT 200",
                params,
            ).fetchall()
            return [self._notif_dict(r) for r in rows]

    def mark_all_notifications_read(self) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE notifications SET is_read = 1 WHERE is_read = 0")
            return cur.rowcount

    def clear_notifications(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM notifications")

    @staticmethod
    def _notif_dict(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "type": row["type"],
            "icon": row["icon"],
            "title": row["title"],
            "message": row["message"],
            "read": bool(row["is_read"]),
            "time": row["created_at"][11:16],
            "created_at": row["created_at"],
        }

    # ------------------------------------------------------------------
    # 5. Отчёты, Настройки, Аудит админов (`reports.html`, `settings.html`, `profile.html`)
    # ------------------------------------------------------------------

    def save_report(
        self,
        title: str,
        report_type: str,
        date_from: str,
        date_to: str,
        group_name: str,
        rows: List[Dict[str, Any]],
        attendance_pct: float,
        late_count: int,
    ) -> Dict[str, Any]:
        now = _utc_iso()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO reports
                (title, report_type, date_from, date_to, group_name, total_records, attendance_pct, late_count, rows_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    title,
                    report_type,
                    date_from,
                    date_to,
                    group_name,
                    len(rows),
                    round(attendance_pct, 1),
                    late_count,
                    json.dumps(rows, ensure_ascii=False),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM reports WHERE id = ?", (cur.lastrowid,)).fetchone()
            return self._report_dict(row)

    def list_reports(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM reports ORDER BY id DESC LIMIT 50").fetchall()
            return [self._report_dict(r) for r in rows]

    def get_report(self, report_id: int) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
            return self._report_dict(row) if row else None

    @staticmethod
    def _report_dict(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "report_type": row["report_type"],
            "date_from": row["date_from"],
            "date_to": row["date_to"],
            "group_name": row["group_name"],
            "total_records": row["total_records"],
            "attendance_pct": row["attendance_pct"],
            "late_count": row["late_count"],
            "rows": json.loads(row["rows_json"] or "[]"),
            "created_at": row["created_at"],
        }

    def get_all_settings(self) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value_json FROM settings").fetchall()
            out = dict(DEFAULT_SETTINGS)
            for r in rows:
                out[r["key"]] = json.loads(r["value_json"])
            return out

    def update_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        now = _utc_iso()
        current = self.get_all_settings()
        with self._lock, self._connect() as conn:
            for key, val in patch.items():
                if isinstance(current.get(key), dict) and isinstance(val, dict):
                    merged = {**current[key], **val}
                else:
                    merged = val
                conn.execute(
                    """
                    INSERT INTO settings (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
                    """,
                    (key, json.dumps(merged, ensure_ascii=False), now),
                )
        return self.get_all_settings()

    def log_admin_action(self, user_email: str, action: str, icon: str = "bi-gear-fill", color: str = "primary") -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO admin_audit (user_email, action, icon, color, created_at) VALUES (?, ?, ?, ?, ?)",
                (user_email, action, icon, color, _utc_iso()),
            )

    def list_admin_actions(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM admin_audit ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
            return [
                {
                    "id": r["id"],
                    "user_email": r["user_email"],
                    "action": r["action"],
                    "icon": r["icon"],
                    "color": r["color"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]
