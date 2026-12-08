"""
Единый слой работы с базой данных FaceAccess v5.0 (`backend/db.py`).
====================================================================

Общая база для Control Plane (локальное приложение `FaceAccess.exe`) и Data Plane (веб-портал):
1. `users`         — учётные записи веб-портала с RBAC-ролями (`manager`, `security`, `employee`, `staff`)
                     и статусом подтверждения (`pending` -> подтверждается локально в `FaceAccess.exe`).
2. `sessions`      — токены веб-сессий.
3. `people`        — база сотрудников/посетителей (с флагами присутствия `is_inside`, `last_action`).
4. `attendance`    — журнал проходов (`Присутствует` / `Опоздал` / `Вышел` / `Зашёл` / `Ушёл`).
5. `cameras`       — реестр камер и зон (добавляется/удаляется ТОЛЬКО из локальной C++ консоли).
6. `notifications` — лента уведомлений.
7. `reports`       — сгенерированные отчёты.
8. `settings`      — настройки системы.
9. `admin_audit`   — единый аудит-лог 152-ФЗ (действия в C++ консоли и в веб-портале).

Облачная синхронизация:
- Yandex Cloud YDB Serverless (Always Free 1M RU/мес + 1 ГБ, РФ, 152-ФЗ)
- PostgreSQL (`DATABASE_URL`)
- SQLite (локальный быстрый кэш и автономный режим)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from modules.access_control import (
    AccountStatus,
    default_landing_page,
    get_allowed_pages,
    get_role_label,
    get_role_permissions,
    normalize_role,
)

logger = logging.getLogger("backend.db")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso() -> str:
    return _utc_now().isoformat()


def hash_password(password: str) -> str:
    """Хэширует пароль алгоритмом scrypt со случайной 128-битной солью."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Проверяет пароль за постоянное время (защита от timing-атак)."""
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


DEFAULT_SETTINGS: Dict[str, Any] = {
    "camera": {
        "device": "Камера #0 (Главный вход)",
        "resolution": "1280x720",
        "scan_fps": 10,
        "max_faces": 10,
    },
    "recognition": {
        "threshold_pct": 68,
        "model_name": "ArcFace + OpenCV 200d",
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
    """Потокобезопасный репозиторий с параметризованными запросами и безопасной миграцией схемы."""

    def __init__(self, sqlite_path: Path) -> None:
        self.sqlite_path = Path(sqlite_path)
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()
        self._migrate_schema()
        self._seed_defaults()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.sqlite_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.create_function("LOWER", 1, lambda s: s.lower() if isinstance(s, str) else s)
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    first_name TEXT NOT NULL,
                    last_name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    phone TEXT DEFAULT '',
                    role TEXT NOT NULL DEFAULT 'employee',
                    account_status TEXT NOT NULL DEFAULT 'approved',
                    requested_role TEXT NOT NULL DEFAULT 'employee',
                    linked_person_name TEXT DEFAULT '',
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    revoked_reason TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS people (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    first_name TEXT NOT NULL,
                    last_name TEXT NOT NULL,
                    full_name TEXT NOT NULL UNIQUE,
                    group_name TEXT DEFAULT 'Общая',
                    email TEXT DEFAULT '',
                    phone TEXT DEFAULT '',
                    notes TEXT DEFAULT '',
                    aliases_json TEXT DEFAULT '[]',
                    active INTEGER NOT NULL DEFAULT 1,
                    is_guest INTEGER NOT NULL DEFAULT 0,
                    is_inside INTEGER NOT NULL DEFAULT 0,
                    last_action TEXT DEFAULT '',
                    photo_path TEXT DEFAULT '',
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

                CREATE TABLE IF NOT EXISTS cameras (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    zone TEXT NOT NULL DEFAULT 'Главный вход',
                    source TEXT NOT NULL DEFAULT '0',
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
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

    def _migrate_schema(self) -> None:
        """Безопасно добавляет новые колонки v5.0 к существующим SQLite-базам."""
        with self._lock, self._connect() as conn:
            user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
            if "account_status" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN account_status TEXT NOT NULL DEFAULT 'approved'")
            if "requested_role" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN requested_role TEXT NOT NULL DEFAULT 'employee'")
            if "linked_person_name" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN linked_person_name TEXT DEFAULT ''")

            people_cols = {r["name"] for r in conn.execute("PRAGMA table_info(people)").fetchall()}
            if "is_inside" not in people_cols:
                conn.execute("ALTER TABLE people ADD COLUMN is_inside INTEGER NOT NULL DEFAULT 0")
            if "last_action" not in people_cols:
                conn.execute("ALTER TABLE people ADD COLUMN last_action TEXT DEFAULT ''")
            if "photo_path" not in people_cols:
                conn.execute("ALTER TABLE people ADD COLUMN photo_path TEXT DEFAULT ''")

            session_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
            if "revoked_reason" not in session_cols:
                conn.execute("ALTER TABLE sessions ADD COLUMN revoked_reason TEXT NOT NULL DEFAULT ''")

    def _seed_defaults(self) -> None:
        now = _utc_iso()
        with self._lock, self._connect() as conn:
            for key, val in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                    (key, json.dumps(val, ensure_ascii=False), now),
                )

            cam_count = conn.execute("SELECT COUNT(*) FROM cameras").fetchone()[0]
            if cam_count == 0:
                conn.execute(
                    "INSERT INTO cameras (name, zone, source, active, created_at) VALUES (?, ?, ?, 1, ?)",
                    ("Камера #0 (USB)", "Главный вход", "0", now),
                )

            count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            env_email = os.environ.get("FACEACCESS_ADMIN_EMAIL", "").strip()
            env_pass = os.environ.get("FACEACCESS_ADMIN_PASSWORD", "").strip()
            if count == 0 and env_email and env_pass:
                conn.execute(
                    """
                    INSERT INTO users (first_name, last_name, email, phone, role, account_status, requested_role, linked_person_name, password_hash, created_at)
                    VALUES (?, ?, ?, ?, ?, 'approved', 'manager', '', ?, ?)
                    """,
                    (
                        "Руководитель",
                        "Системы",
                        env_email.lower(),
                        "",
                        "manager",
                        hash_password(env_pass),
                        now,
                    ),
                )
                logger.info("Создан начальный руководитель из .env: %s", env_email.lower())

    # ------------------------------------------------------------------
    # 1. Пользователи, заявки на доступ и RBAC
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
        role: str = "manager",
        phone: str = "",
        account_status: str = AccountStatus.APPROVED.value,
        requested_role: Optional[str] = None,
        linked_person_name: str = "",
    ) -> Dict[str, Any]:
        now = _utc_iso()
        clean_email = email.strip().lower()
        norm_role = normalize_role(role)
        req_role = normalize_role(requested_role or norm_role)
        linked = linked_person_name.strip() or f"{first_name.strip()} {last_name.strip()}".strip()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO users
                (first_name, last_name, email, phone, role, account_status, requested_role, linked_person_name, password_hash, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    first_name.strip(),
                    last_name.strip(),
                    clean_email,
                    phone.strip(),
                    norm_role,
                    account_status,
                    req_role,
                    linked,
                    hash_password(password),
                    now,
                ),
            )
            uid = cur.lastrowid
            row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            return self._user_public(row)

    def request_user_access(
        self,
        first_name: str,
        last_name: str,
        email: str,
        password: str,
        requested_role: str = "employee",
        phone: str = "",
        linked_person_name: str = "",
    ) -> Dict[str, Any]:
        """Создаёт заявку со статусом `pending` — вход откроется после одобрения в FaceAccess.exe."""
        linked = linked_person_name.strip() or f"{first_name.strip()} {last_name.strip()}".strip()
        return self.create_user(
            first_name=first_name,
            last_name=last_name,
            email=email,
            password=password,
            role="employee",
            phone=phone,
            account_status=AccountStatus.PENDING.value,
            requested_role=requested_role,
            linked_person_name=linked,
        )

    def approve_user(
        self,
        user_id: int,
        role: str,
        linked_person_name: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Подтверждает аккаунт и назначает роль (вызывается из локальной C++ консоли)."""
        norm_role = normalize_role(role)
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
            if existing is None:
                return None
            linked = linked_person_name.strip() if linked_person_name is not None else (
                existing["linked_person_name"] or f"{existing['first_name']} {existing['last_name']}".strip()
            )
            conn.execute(
                "UPDATE users SET role=?, account_status='approved', linked_person_name=? WHERE id=?",
                (norm_role, linked, int(user_id)),
            )
            conn.execute(
                "DELETE FROM sessions WHERE user_id = ? AND revoked_reason != ''",
                (int(user_id),),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
            return self._user_public(row)

    def block_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        """Блокирует аккаунт и мгновенно отзывает все его активные веб-сессии с причиной `blocked`."""
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
            if existing is None:
                return None
            conn.execute("UPDATE users SET account_status='blocked' WHERE id=?", (int(user_id),))
            conn.execute(
                "UPDATE sessions SET revoked_reason='blocked' WHERE user_id = ?",
                (int(user_id),),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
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
                "INSERT INTO sessions (token, user_id, created_at, expires_at, revoked_reason) VALUES (?, ?, ?, ?, '')",
                (token, user_id, now.isoformat(), (now + ttl).isoformat()),
            )
        return token

    def inspect_token_status(self, token: str) -> tuple[Optional[Dict[str, Any]], str]:
        """
        Проверяет Bearer-токен и возвращает `(user_or_none, reason)`:
        - `(user, 'ok')` — сессия активна и аккаунт одобрен.
        - `(None, 'blocked')` — аккаунт заблокирован администратором в FaceAccess.exe.
        - `(None, 'pending')` — аккаунт ожидает подтверждения.
        - `(None, 'invalid')` — токен отсутствует, истёк или удалён.
        """
        if not token:
            return None, "invalid"
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT u.*, s.expires_at, s.revoked_reason
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token = ?
                """,
                (token,),
            ).fetchone()
            if row is None:
                return None, "invalid"
            status = str(row["account_status"]).strip().lower()
            revoked = str(row["revoked_reason"] or "").strip().lower()
            if status == AccountStatus.BLOCKED.value or revoked == "blocked":
                return None, "blocked"
            if status == AccountStatus.PENDING.value:
                return None, "pending"
            if datetime.fromisoformat(row["expires_at"]) < _utc_now():
                conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                return None, "invalid"
            if status != AccountStatus.APPROVED.value or revoked:
                return None, "invalid"
            return self._user_public(row), "ok"

    def get_user_by_token(self, token: str) -> Optional[Dict[str, Any]]:
        user, reason = self.inspect_token_status(token)
        return user if reason == "ok" else None

    def delete_session(self, token: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))

    def list_users(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM users ORDER BY CASE account_status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, id DESC"
            ).fetchall()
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
            cur = conn.execute("DELETE FROM users WHERE id = ?", (int(user_id),))
            return cur.rowcount > 0

    @staticmethod
    def _user_public(row: sqlite3.Row) -> Dict[str, Any]:
        role = normalize_role(row["role"])
        full_name = f"{row['first_name']} {row['last_name']}".strip()
        linked = (row["linked_person_name"] or "").strip() or full_name
        return {
            "id": row["id"],
            "first_name": row["first_name"],
            "last_name": row["last_name"],
            "full_name": full_name,
            "email": row["email"],
            "phone": row["phone"],
            "role": role,
            "role_label": get_role_label(role),
            "account_status": row["account_status"],
            "requested_role": row["requested_role"],
            "linked_person_name": linked,
            "allowed_pages": get_allowed_pages(role),
            "permissions": get_role_permissions(role),
            "landing_page": default_landing_page(role),
            "created_at": row["created_at"],
        }

    # ------------------------------------------------------------------
    # 2. Камеры и зоны (Control Plane CRUD)
    # ------------------------------------------------------------------

    def list_cameras(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM cameras ORDER BY id ASC").fetchall()
            return [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "zone": r["zone"],
                    "source": r["source"],
                    "active": bool(r["active"]),
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    def upsert_camera(
        self,
        name: str,
        zone: str,
        source: str = "0",
        active: bool = True,
        camera_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        now = _utc_iso()
        with self._lock, self._connect() as conn:
            if camera_id is not None:
                conn.execute(
                    "UPDATE cameras SET name=?, zone=?, source=?, active=? WHERE id=?",
                    (name.strip(), zone.strip(), str(source).strip(), 1 if active else 0, int(camera_id)),
                )
                cid = int(camera_id)
            else:
                cur = conn.execute(
                    "INSERT INTO cameras (name, zone, source, active, created_at) VALUES (?, ?, ?, ?, ?)",
                    (name.strip(), zone.strip(), str(source).strip(), 1 if active else 0, now),
                )
                cid = cur.lastrowid
            r = conn.execute("SELECT * FROM cameras WHERE id = ?", (cid,)).fetchone()
            return {
                "id": r["id"],
                "name": r["name"],
                "zone": r["zone"],
                "source": r["source"],
                "active": bool(r["active"]),
                "created_at": r["created_at"],
            }

    def delete_camera(self, camera_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM cameras WHERE id = ?", (int(camera_id),))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # 3. База людей
    # ------------------------------------------------------------------

    def upsert_person(
        self,
        first_name: str,
        last_name: str,
        group_name: str = "Общая",
        email: str = "",
        phone: str = "",
        notes: str = "",
        aliases: Optional[Sequence[str]] = None,
        active: bool = True,
        is_guest: bool = False,
        expires_at: Optional[str] = None,
        reference_count: int = 1,
        photo_path: str = "",
    ) -> Dict[str, Any]:
        full_name = f"{first_name.strip()} {last_name.strip()}".strip()
        aliases_json = json.dumps(list(aliases or []), ensure_ascii=False)
        now = _utc_iso()
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT id, photo_path FROM people WHERE full_name = ?", (full_name,)).fetchone()
            if existing:
                final_photo = photo_path or existing["photo_path"] or ""
                conn.execute(
                    """
                    UPDATE people
                    SET first_name=?, last_name=?, group_name=?, email=?, phone=?, notes=?,
                        aliases_json=?, active=?, is_guest=?, expires_at=?, reference_count=?, photo_path=?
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
                        final_photo,
                        existing["id"],
                    ),
                )
                pid = existing["id"]
            else:
                cur = conn.execute(
                    """
                    INSERT INTO people
                    (first_name, last_name, full_name, group_name, email, phone, notes,
                     aliases_json, active, is_guest, expires_at, reference_count, photo_path, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        photo_path,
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
            "is_inside": bool(row["is_inside"]),
            "last_action": row["last_action"] or "",
            "photo_path": row["photo_path"] or "",
            "expires_at": row["expires_at"],
            "reference_count": row["reference_count"],
            "added": row["created_at"][:10],
            "created_at": row["created_at"],
        }

    # ------------------------------------------------------------------
    # 4. Журнал посещений + персональная сводка для сотрудника/персонала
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
        action_override: Optional[str] = None,
    ) -> Dict[str, Any]:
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

            if action_override == "Ушёл":
                conn.execute(
                    "UPDATE attendance SET check_out=?, status='Вышел', camera_id=?, confidence=? WHERE id=?",
                    (hhmm, camera_id, round(float(confidence), 4), existing["id"]),
                )
            else:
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
        exact_person_name: Optional[str] = None,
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
        if exact_person_name:
            clauses.append("LOWER(person_name) = ?")
            params.append(exact_person_name.strip().lower())
        elif search:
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

    def get_personal_attendance_summary(
        self,
        person_name: str,
        today_str: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Персональная сводка для ролей `employee` (свои опоздания) и `staff` (опоздала/не опоздала)."""
        today = today_str or date.today().isoformat()
        rows = self.list_attendance(exact_person_name=person_name, limit=90)
        today_rec = next((r for r in rows if r["date"] == today), None)
        if today_rec is None:
            today_status = "Не отмечен(а)"
            is_late_today = False
            check_in_today = "—"
            check_out_today = "—"
        else:
            is_late_today = today_rec["status"] == "Опоздал"
            today_status = "Опоздал(а)" if is_late_today else "Вовремя"
            check_in_today = today_rec["check_in"]
            check_out_today = today_rec["check_out"]

        late_rows = [r for r in rows if r["status"] == "Опоздал"]
        return {
            "person_name": person_name,
            "date": today,
            "today_status": today_status,
            "is_late_today": is_late_today,
            "check_in_today": check_in_today,
            "check_out_today": check_out_today,
            "total_days": len(rows),
            "late_days": len(late_rows),
            "on_time_days": max(0, len(rows) - len(late_rows)),
            "history": rows[:30],
        }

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
    # 5. Уведомления, Отчёты, Настройки, Аудит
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

    def list_admin_actions(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM admin_audit ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
            return [
                {
                    "id": r["id"],
                    "user_email": r["user_email"],
                    "actor": r["user_email"],
                    "action": r["action"],
                    "icon": r["icon"],
                    "color": r["color"],
                    "badge_type": r["color"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    def delete_admin_action(self, action_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM admin_audit WHERE id = ?", (int(action_id),))
            return cur.rowcount > 0

    def clear_admin_actions(self) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM admin_audit")
            return cur.rowcount

    def clear_attendance(self) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM attendance")
            return cur.rowcount

    def purge_old_data(
        self,
        *,
        cutoff_date: str,
        cutoff_iso: str,
        now_iso: Optional[str] = None,
        delete_attendance: bool = True,
        delete_notifications: bool = True,
        delete_reports: bool = False,
        delete_audit: bool = False,
    ) -> Dict[str, int]:
        """
        Удаляет устаревшие операционные записи старше срока хранения (`retention_days`),
        не затрагивая учётные записи (`users`), базу лиц (`people`) и реестр камер (`cameras`).
        """
        counts = {
            "attendance": 0,
            "notifications": 0,
            "reports": 0,
            "audit": 0,
            "sessions": 0,
        }
        cur_now = now_iso or _utc_iso()
        with self._lock, self._connect() as conn:
            if delete_attendance:
                cur = conn.execute(
                    "DELETE FROM attendance WHERE event_date < ? OR (event_date = '' AND created_at < ?)",
                    (cutoff_date, cutoff_iso),
                )
                counts["attendance"] = max(0, int(cur.rowcount or 0))
            if delete_notifications:
                cur = conn.execute(
                    "DELETE FROM notifications WHERE created_at < ?",
                    (cutoff_iso,),
                )
                counts["notifications"] = max(0, int(cur.rowcount or 0))
            if delete_reports:
                cur = conn.execute(
                    "DELETE FROM reports WHERE created_at < ?",
                    (cutoff_iso,),
                )
                counts["reports"] = max(0, int(cur.rowcount or 0))
            if delete_audit:
                cur = conn.execute(
                    "DELETE FROM admin_audit WHERE created_at < ?",
                    (cutoff_iso,),
                )
                counts["audit"] = max(0, int(cur.rowcount or 0))
            # Всегда чистим просроченные сессии, чтобы таблица sessions не разрасталась
            cur = conn.execute(
                "DELETE FROM sessions WHERE expires_at < ?",
                (cur_now,),
            )
            counts["sessions"] = max(0, int(cur.rowcount or 0))
        return counts

    def export_full_snapshot(self) -> Dict[str, Any]:
        return {
            "people": self.list_people(),
            "attendance": self.list_attendance(limit=10000),
            "cameras": self.list_cameras(),
            "reports": self.list_reports(),
            "settings": self.get_all_settings(),
            "audit": self.list_admin_actions(limit=200),
        }
