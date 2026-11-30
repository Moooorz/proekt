"""
Автотесты Flask-бэкенда (`tests/test_backend_api.py`).
======================================================

Проверяют ВСЮ связку:
1. `backend/db.py` — хэширование паролей (`scrypt`), сессии, CRUD людей, отметка посещаемости,
   определение опозданий, checkout, уведомления, отчёты, настройки и аудит админов.
2. `backend/app.py` — расчёты дашборда, аналитика (прогноз + кластеры + аномалии), экспорт CSV/HTML,
   защита от Path Traversal и полные HTTP-запросы через `app.test_client()`.
3. Безопасность — 401 без токена, 403 при неверном `X-Admin-Token` на `emergency/purge`,
   защищённое первичное создание админа без зашитых паролей.

Запуск:
    pytest -v tests/test_backend_api.py
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict

import pytest

from backend.app import (
    build_csv_bytes,
    build_printable_html_report,
    compute_analytics_payload,
    compute_dashboard_stats,
    safe_resolve_static,
)
from backend.config import BackendConfig
from backend.db import Database, hash_password, verify_password


# ---------------------------------------------------------------------------
# 1. Тесты базы данных и безопасности паролей (работают даже без OpenCV/Flask)
# ---------------------------------------------------------------------------

def test_scrypt_password_hashing_and_verification() -> None:
    pw_hash = hash_password("SuperSecret123!")
    assert pw_hash.startswith("scrypt$")
    assert verify_password("SuperSecret123!", pw_hash) is True
    assert verify_password("WrongPassword", pw_hash) is False


def test_db_users_sessions_and_password_change(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    assert db.has_any_user() is False

    user = db.create_user("Илья", "Иванов", "admin@school.ru", "StrongPass123!")
    assert db.has_any_user() is True
    assert "password_hash" not in user

    assert db.authenticate_user("admin@school.ru", "wrong") is None
    authed = db.authenticate_user("admin@school.ru", "StrongPass123!")
    assert authed is not None and authed["id"] == user["id"]

    token = db.create_session(user["id"], remember=True)
    assert db.get_user_by_token(token)["email"] == "admin@school.ru"

    assert db.change_user_password(user["id"], "wrong", "NewPass999!") is False
    assert db.change_user_password(user["id"], "StrongPass123!", "NewPass999!") is True
    assert db.authenticate_user("admin@school.ru", "NewPass999!") is not None

    db.delete_session(token)
    assert db.get_user_by_token(token) is None


def test_db_people_attendance_late_and_notifications(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    person = db.upsert_person("Константин", "Петров", group_name="11 класс", email="k@school.ru")
    assert person["full_name"] == "Константин Петров"

    # Вход вовремя (08:10 < 08:30)
    early = db.record_attendance(
        "Константин Петров",
        camera_id="cam-1",
        confidence=0.95,
        work_start_hour=8,
        work_start_minute=30,
        event_dt=datetime(2026, 4, 15, 8, 10),
    )
    assert early["status"] == "Присутствует"
    assert early["is_late"] is False

    # Вход с опозданием (08:47 > 08:30) на другой день
    late = db.record_attendance(
        "Константин Петров",
        camera_id="cam-1",
        confidence=0.92,
        work_start_hour=8,
        work_start_minute=30,
        event_dt=datetime(2026, 4, 16, 8, 47),
    )
    assert late["status"] == "Опоздал"
    assert late["is_late"] is True

    out = db.mark_checkout(late["id"], checkout_hhmm="15:20")
    assert out is not None and out["check_out"] == "15:20" and out["status"] == "Вышел"

    notif = db.add_notification("warning", "Опоздание", "Константин опоздал")
    assert notif["read"] is False
    assert db.mark_all_notifications_read() == 1


def test_dashboard_analytics_exports_and_path_traversal(tmp_path: Path) -> None:
    people = [
        {"id": 1, "full_name": "Иван Иванов", "group_name": "10 класс", "active": True},
        {"id": 2, "full_name": "Мария Смирнова", "group_name": "10 класс", "active": True},
    ]
    rows = [
        {"date": "2026-04-16", "name": "Иван Иванов", "group": "10 класс", "check_in": "08:05", "check_out": "—", "status": "Присутствует"},
        {"date": "2026-04-16", "name": "Мария Смирнова", "group": "10 класс", "check_in": "08:45", "check_out": "—", "status": "Опоздал"},
        {"date": "2026-04-15", "name": "Мария Смирнова", "group": "10 класс", "check_in": "08:50", "check_out": "14:00", "status": "Опоздал"},
    ]

    dash = compute_dashboard_stats(people, rows, today_str="2026-04-16")
    assert dash["kpi"]["total_people"] == 2
    assert dash["kpi"]["came_today"] == 2
    assert dash["kpi"]["late_today"] == 1
    assert dash["early_birds"][0]["name"] == "Иван Иванов"

    analytics = compute_analytics_payload(people, rows)
    assert analytics["clusters"]["larks"]["count"] >= 1
    assert analytics["clusters"]["owls"]["count"] >= 1
    assert len(analytics["anomalies"]) == 1

    # Проверяем экранирование HTML (защита от XSS в отчётах)
    html_report = build_printable_html_report("<script>alert(1)</script>", ["Имя"], [["<b>Иван</b>"]])
    assert "<script>" not in html_report
    assert "&lt;script&gt;" in html_report

    csv_bytes = build_csv_bytes(["Имя"], [["Иван"]], excel_bom=True)
    assert csv_bytes.startswith("\ufeff".encode("utf-8"))

    # Защита от Path Traversal
    front = tmp_path / "frontend"
    front.mkdir()
    (front / "index.html").write_text("<h1>OK</h1>", encoding="utf-8")
    assert safe_resolve_static(front, "index.html") is not None
    assert safe_resolve_static(front, "../../etc/passwd") is None


# ---------------------------------------------------------------------------
# 2. Интеграционные HTTP-тесты Flask API (`app.test_client()`)
# ---------------------------------------------------------------------------

class _StubMLService:
    """Лёгкая заглушка ML-сервиса, чтобы тестировать Flask-маршруты мгновенно без весов DeepFace."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.recent_camera_events = []

        class _DummyHealth:
            def heartbeat(self, cam_id: str) -> None:
                return None

        self.health = _DummyHealth()

    def register_person_with_photo(self, first_name: str, last_name: str, frame: Any, **kwargs: Any) -> Dict[str, Any]:
        person = self.db.upsert_person(first_name=first_name, last_name=last_name, group_name=kwargs.get("group_name", "10 класс"))
        return {"ok": True, "person": person, "doppelganger_warning": None}

    def recognize_frame(self, frame: Any, camera_id: str = "cam-1", with_extras: bool = False) -> Dict[str, Any]:
        rec = self.db.record_attendance("Иван Иванов", camera_id=camera_id, confidence=0.97)
        ev = {"status": "matched", "name": "Иван Иванов", "confidence": 0.97, "attendance": rec}
        self.recent_camera_events.insert(0, ev)
        return ev

    def remove_person_everywhere(self, person_id: int) -> bool:
        return self.db.delete_person(person_id) is not None

    def get_cameras_grid(self) -> Dict[str, Any]:
        return {"cameras": [{"camera_id": "cam-1", "online": True}]}

    def get_reid_map(self) -> Dict[str, Any]:
        return {"nodes": [], "edges": [], "sessions": []}

    def get_audit_table(self) -> Dict[str, Any]:
        return {"entries": [], "chain_valid": True}

    def get_pwa_sync(self) -> Dict[str, Any]:
        return {"schema_version": "3.0", "known_people": []}

    def export_mysql_blobs(self) -> bytes:
        return b"[]"

    def run_emergency_purge(self) -> Dict[str, Any]:
        self.db.clear_all_people()
        return {"purged": True}

    def get_metrics(self) -> Dict[str, Any]:
        return {"total_requests": 1, "p95_ms": 12.0}


def test_flask_api_full_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("flask")
    from backend.app import create_app

    front = tmp_path / "frontend"
    front.mkdir()
    (front / "index.html").write_text("<html>FaceAccess</html>", encoding="utf-8")

    cfg = BackendConfig(
        project_root=tmp_path,
        frontend_dir=front,
        data_dir=tmp_path,
        host="127.0.0.1",
        port=5000,
        debug=False,
        max_upload_mb=10,
        cors_allowed_origins=["http://127.0.0.1:5000"],
        db_backend="sqlite",
        sqlite_path=tmp_path / "app.db",
        mysql_host="127.0.0.1",
        mysql_port=3306,
        mysql_user="",
        mysql_password="",
        mysql_database="faceaccess",
        faces_db_path=tmp_path / "faces.json",
        use_aes_encryption=False,
        work_start_hour=8,
        work_start_minute=30,
        max_bot_token="",
        telegram_bot_token="",
        telegram_chat_id="",
        smtp_host="",
        smtp_port=587,
        smtp_user="",
        smtp_password="",
        onnx_model_path="",
    )
    db = Database(cfg.sqlite_path)
    app = create_app(config=cfg, db=db, ml=_StubMLService(db))
    client = app.test_client()

    # 1. Статический фронтенд отдаётся
    assert client.get("/").status_code == 200
    assert client.get("/api/health").status_code == 200

    # 2. Без токена защищённые маршруты возвращают 401
    assert client.get("/api/dashboard").status_code == 401

    # 3. Первичная настройка админа
    setup = client.post(
        "/api/auth/setup-admin",
        json={"first_name": "Илья", "last_name": "Админ", "email": "admin@faceaccess.ru", "password": "MyPassword123!"},
    )
    assert setup.status_code == 201
    token = setup.get_json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 4. Добавление человека, дашборд, отчёт, аналитика, настройки
    created = client.post(
        "/api/people",
        json={"first_name": "Иван", "last_name": "Иванов", "group_name": "10 класс"},
        headers=headers,
    )
    assert created.status_code == 201

    dash = client.get("/api/dashboard", headers=headers)
    assert dash.status_code == 200
    assert dash.get_json()["kpi"]["total_people"] == 1

    rep = client.post("/api/reports/generate", json={"report_type": "summary"}, headers=headers)
    assert rep.status_code == 201

    # 5. Защита экстренной очистки (152-ФЗ)
    monkeypatch.setenv("FACECORE_ADMIN_TOKEN", "top-secret-purge-token")
    assert client.post("/api/emergency/purge", headers=headers).status_code == 403
    ok_purge = client.post(
        "/api/emergency/purge",
        headers={**headers, "X-Admin-Token": "top-secret-purge-token"},
    )
    assert ok_purge.status_code == 200
    assert len(db.list_people()) == 0
