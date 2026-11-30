"""
Главный Flask-сервер FaceAccess (`backend/app.py`).
===================================================

Зачем нужен этот файл (простыми словами, как для детского сада):
У нас в репозитории есть 2 готовые части:
  1. `frontend/`        — красивые HTML-страницы Ильи (кнопки, графики, веб-камера).
  2. `face_recognizer/` — умный ML-модуль Александра (узнаёт лица по фото/видео).

Сам браузер НЕ умеет напрямую запускать Python-нейросеть и писать в базу данных.
Этот файл `backend/app.py` — «почтальон и диспетчер» между ними:
- Когда человек открывает `http://127.0.0.1:5000/`, сервер отдаёт `frontend/index.html`.
- Когда страница нажимает кнопку (войти, распознать кадр с камеры, добавить человека,
  скачать отчёт, поменять настройки), она шлёт запрос на `/api/...`.
- Сервер проверяет, кто зашёл (токен авторизации), вызывает ML-модуль или базу данных,
  и возвращает аккуратный JSON-ответ обратно на экран.

Закрытые страницы фронтенда (10 из 10):
- `login.html`         -> /api/auth/status, /api/auth/setup-admin, /api/auth/login, /api/auth/logout, /api/auth/me
- `index.html`         -> /api/dashboard
- `camera.html`        -> /api/camera/recognize, /api/camera/log, /api/cameras, /api/cameras/heartbeat, /api/reid/map
- `attendance.html`    -> /api/attendance, /api/attendance/<id>/checkout, /api/attendance/bulk-delete, /api/attendance/export
- `people.html`        -> /api/people, /api/people/<id>, /api/people/export, /api/people/export-mysql, /api/guests
- `analytics.html`     -> /api/analytics
- `reports.html`       -> /api/reports, /api/reports/generate, /api/reports/<id>/download
- `notifications.html` -> /api/notifications, /api/notifications/read-all, /api/notifications/templates
- `settings.html`      -> /api/settings, /api/backup/export, /api/backup/restore, /api/users, /api/audit, /api/system/about, /api/metrics, /api/openapi.json, /api/emergency/purge
- `profile.html`       -> /api/profile, /api/auth/change-password, /api/profile/audit
"""

from __future__ import annotations

import csv
import hmac
import html
import io
import json
import logging
import os
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

# Чтобы Python находил `face_recognizer` и в корне, и внутри `face_recognition_module/`
_ROOT = Path(__file__).resolve().parent.parent
for _candidate in (_ROOT, _ROOT / "face_recognition_module"):
    if _candidate.exists() and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

from .config import BackendConfig, get_config
from .db import Database

logger = logging.getLogger("backend.app")


# ============================================================================
# ЧИСТЫЕ ФУНКЦИИ ДЛЯ РАСЧЁТОВ И ЭКСПОРТА (работают даже без Flask — легко тестировать)
# ============================================================================

def _parse_hhmm_to_minutes(hhmm: str) -> Optional[int]:
    """Переводит время вида '08:25' в число минут с полуночи (505)."""
    try:
        h, m = hhmm.strip().split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return None


def _minutes_to_hhmm(total_minutes: float) -> str:
    """Переводит минуты обратно в красивую строку '08:25'."""
    mins = max(0, int(round(total_minutes)))
    return f"{(mins // 60) % 24:02d}:{mins % 60:02d}"


def compute_dashboard_stats(
    people: Sequence[Dict[str, Any]],
    attendance_rows: Sequence[Dict[str, Any]],
    today_str: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Считает ВСЕ цифры и графики для главной страницы `index.html`:
    - 6 верхних KPI-карточек (всего людей, пришли сегодня, опоздали, не пришли, среднее время, в здании)
    - График по дням недели (Пн–Вс)
    - Круговая диаграмма статусов
    - Тепловая карта пиковых часов входа (07:00–13:00)
    - Топ-5 «жаворонков» (кто пришёл раньше всех)
    - Таблица сегодняшних посещений
    """
    today = today_str or date.today().isoformat()
    active_people = [p for p in people if p.get("active", True)]
    total_people = len(active_people)

    today_rows = [r for r in attendance_rows if r.get("date") == today]
    unique_today = {r["name"] for r in today_rows}
    came_today = len(unique_today)
    late_today = sum(1 for r in today_rows if r.get("status") == "Опоздал")
    in_building = sum(1 for r in today_rows if r.get("check_out") in (None, "", "—"))
    absent_today = max(0, total_people - came_today)

    # Среднее время прихода за сегодня
    in_minutes = [m for r in today_rows if (m := _parse_hhmm_to_minutes(str(r.get("check_in", "")))) is not None]
    avg_time = _minutes_to_hhmm(sum(in_minutes) / len(in_minutes)) if in_minutes else "—"

    # Динамика по текущей и прошлой неделе (для графика на дашборде)
    base_day = date.fromisoformat(today)
    weekday_names = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    weekly_series = []
    prev_weekly_series = []
    for offset in range(6, -1, -1):
        d = base_day - timedelta(days=offset)
        d_iso = d.isoformat()
        day_rows = [r for r in attendance_rows if r.get("date") == d_iso]
        weekly_series.append(
            {
                "date": d_iso,
                "label": weekday_names[d.weekday()],
                "present": sum(1 for r in day_rows if r.get("status") in {"Присутствует", "Вышел"}),
                "late": sum(1 for r in day_rows if r.get("status") == "Опоздал"),
                "total": len(day_rows),
            }
        )
        prev_d = base_day - timedelta(days=offset + 7)
        prev_iso = prev_d.isoformat()
        prev_rows = [r for r in attendance_rows if r.get("date") == prev_iso]
        prev_weekly_series.append(
            {
                "date": prev_iso,
                "label": weekday_names[prev_d.weekday()],
                "present": sum(1 for r in prev_rows if r.get("status") in {"Присутствует", "Вышел"}),
                "late": sum(1 for r in prev_rows if r.get("status") == "Опоздал"),
                "total": len(prev_rows),
            }
        )

    # Динамика по последним 14 дням (для месячного графика тренда)
    monthly_series = []
    for offset in range(13, -1, -1):
        d = base_day - timedelta(days=offset)
        d_iso = d.isoformat()
        day_rows = [r for r in attendance_rows if r.get("date") == d_iso]
        monthly_series.append(
            {
                "date": d_iso,
                "label": d.strftime("%d.%m"),
                "total": len(day_rows),
                "late": sum(1 for r in day_rows if r.get("status") == "Опоздал"),
            }
        )

    # Пиковые часы прихода (07:00..13:00)
    hour_counts: Dict[int, int] = {h: 0 for h in range(7, 14)}
    for r in attendance_rows:
        mins = _parse_hhmm_to_minutes(str(r.get("check_in", "")))
        if mins is not None:
            hr = mins // 60
            if hr in hour_counts:
                hour_counts[hr] += 1
    peak_hours = [{"hour": f"{h:02d}:00", "count": hour_counts[h]} for h in range(7, 14)]

    # Топ-5 «жаворонков» за сегодня (самый ранний check_in)
    sorted_early = sorted(
        today_rows,
        key=lambda r: _parse_hhmm_to_minutes(str(r.get("check_in", "23:59"))) or 9999,
    )[:5]
    early_birds = [
        {"name": r["name"], "group": r["group"], "check_in": r["check_in"], "status": r["status"]}
        for r in sorted_early
    ]

    status_pie = {
        "present": max(0, came_today - late_today),
        "late": late_today,
        "absent": absent_today,
    }

    return {
        "date": today,
        "kpi": {
            "total_people": total_people,
            "came_today": came_today,
            "late_today": late_today,
            "absent_today": absent_today,
            "avg_check_in": avg_time,
            "in_building": in_building,
            "attendance_pct": round((came_today / total_people) * 100.0, 1) if total_people > 0 else 0.0,
        },
        "weekly_series": weekly_series,
        "prev_weekly_series": prev_weekly_series,
        "monthly_series": monthly_series,
        "status_pie": status_pie,
        "peak_hours": peak_hours,
        "early_birds": early_birds,
        "today_attendance": today_rows,
    }


def compute_analytics_payload(
    people: Sequence[Dict[str, Any]],
    attendance_rows: Sequence[Dict[str, Any]],
    work_start_hour: int = 8,
    work_start_minute: int = 30,
) -> Dict[str, Any]:
    """
    Считает умную аналитику для страницы `analytics.html`:
    1. Прогноз явки на завтра (скользящее среднее по последним дням).
    2. Поведенческие кластеры людей: «Жаворонки» (< 08:15), «Совы» (опоздания > 30%), «Нестабильные».
    3. Список аномалий (частые опоздания, пропуски).
    4. Динамика по месяцам (последние 7 месяцев).
    """
    active_people = [p for p in people if p.get("active", True)]
    total_active = max(1, len(active_people))

    # Группируем по датам для прогноза на завтра
    by_day: Dict[str, int] = defaultdict(int)
    by_person: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_month: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for row in attendance_rows:
        d_str = str(row.get("date", ""))
        if len(d_str) >= 10:
            by_day[d_str] += 1
            by_month[d_str[:7]].append(row)
        by_person[str(row.get("name", ""))].append(row)

    recent_days = sorted(by_day.keys())[-7:]
    if recent_days:
        avg_daily = sum(by_day[d] for d in recent_days) / len(recent_days)
        forecast_pct = min(100.0, round((avg_daily / total_active) * 100.0, 1))
        forecast_count = int(round(avg_daily))
    else:
        forecast_pct = 0.0
        forecast_count = 0

    # Кластеры поведения («Жаворонки», «Совы», «Нестабильные»)
    early_threshold = work_start_hour * 60 + work_start_minute - 15
    larks: List[str] = []
    owls: List[str] = []
    unstable: List[str] = []
    anomalies: List[Dict[str, Any]] = []

    for name, rows in by_person.items():
        mins_list = [m for r in rows if (m := _parse_hhmm_to_minutes(str(r.get("check_in", "")))) is not None]
        late_cnt = sum(1 for r in rows if r.get("status") == "Опоздал")
        late_ratio = late_cnt / max(1, len(rows))

        if mins_list:
            avg_m = sum(mins_list) / len(mins_list)
            spread = max(mins_list) - min(mins_list)
            if avg_m <= early_threshold and late_cnt == 0:
                larks.append(name)
            elif late_ratio >= 0.3:
                owls.append(name)
            elif spread >= 35:
                unstable.append(name)
            else:
                larks.append(name)

        if late_cnt >= 2:
            anomalies.append(
                {
                    "severity": "warning",
                    "person": name,
                    "title": f"Систематические опоздания ({late_cnt} раз)",
                    "details": f"Доля опозданий: {round(late_ratio * 100)}%",
                }
            )

    # Помесячная динамика (до 7 последних месяцев)
    monthly_dynamics = []
    for ym in sorted(by_month.keys())[-7:]:
        m_rows = by_month[ym]
        late_m = sum(1 for r in m_rows if r.get("status") == "Опоздал")
        monthly_dynamics.append(
            {
                "month": ym,
                "total_visits": len(m_rows),
                "late_visits": late_m,
                "on_time_pct": round(((len(m_rows) - late_m) / max(1, len(m_rows))) * 100.0, 1),
            }
        )

    # Групповое сравнение
    group_counts = Counter(str(r.get("group", "Без группы")) for r in attendance_rows)
    group_comparison = [{"group": g, "visits": c} for g, c in group_counts.most_common(8)]

    return {
        "forecast_tomorrow": {
            "expected_count": forecast_count,
            "expected_pct": forecast_pct,
            "basis_days": len(recent_days),
        },
        "clusters": {
            "larks": {"label": "Жаворонки", "count": len(larks), "members": larks[:10]},
            "owls": {"label": "Совы", "count": len(owls), "members": owls[:10]},
            "unstable": {"label": "Нестабильные", "count": len(unstable), "members": unstable[:10]},
        },
        "anomalies": anomalies[:20],
        "monthly_dynamics": monthly_dynamics,
        "group_comparison": group_comparison,
    }


def build_csv_bytes(headers: Sequence[str], rows: Sequence[Sequence[Any]], excel_bom: bool = False) -> bytes:
    """
    Собирает CSV-файл в памяти.
    Если `excel_bom=True`, добавляет UTF-8 BOM (`\ufeff`) и разделитель `;`,
    чтобы русский Excel открывал кириллицу красиво с первого клика без кракозябр!
    """
    buf = io.StringIO()
    if excel_bom:
        buf.write("\ufeff")
    writer = csv.writer(buf, delimiter=";" if excel_bom else ",")
    writer.writerow(headers)
    for row in rows:
        writer.writerow(["" if v is None else str(v) for v in row])
    return buf.getvalue().encode("utf-8")


def build_printable_html_report(title: str, headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    """
    Строит аккуратную печатную HTML-таблицу (сохраняется в PDF через Ctrl+P в браузере).
    Все значения экранируются через `html.escape`, чтобы исключить XSS.

    === [ЧТО НУЖНО ПОДКЛЮЧИТЬ / ОБВЕС: Нативный PDF / Excel] ===
    Сейчас выгрузка работает на чистом Python без тяжёлых зависимостей:
    - CSV и Excel-CSV (`;` + UTF-8 BOM) открываются сразу в Microsoft Excel / LibreOffice.
    - PDF отдаётся как готовая к печати HTML-страница (или можно подключить `weasyprint` / `reportlab`
      и `openpyxl` через `pip install openpyxl weasyprint` для нативных бинарных `.xlsx` и `.pdf`).
    """
    safe_title = html.escape(title)
    th_cells = "".join(f"<th>{html.escape(str(h))}</th>" for h in headers)
    tr_rows = []
    for row in rows:
        tds = "".join(f"<td>{html.escape('' if v is None else str(v))}</td>" for v in row)
        tr_rows.append(f"<tr>{tds}</tr>")
    body_rows = "\n".join(tr_rows) or f"<tr><td colspan='{len(headers)}'>Нет данных за период</td></tr>"
    return (
        "<!DOCTYPE html><html lang='ru'><head><meta charset='utf-8'>"
        f"<title>{safe_title}</title>"
        "<style>body{font-family:system-ui,sans-serif;padding:24px;color:#0f172a;}"
        "h1{font-size:20px;margin-bottom:12px;}table{width:100%;border-collapse:collapse;font-size:13px;}"
        "th,td{border:1px solid #cbd5e1;padding:8px 10px;text-align:left;}th{background:#f1f5f9;}</style>"
        f"</head><body><h1>{safe_title}</h1>"
        f"<table><thead><tr>{th_cells}</tr></thead><tbody>{body_rows}</tbody></table>"
        "</body></html>"
    )


def safe_resolve_static(base_dir: Path, requested_path: str) -> Optional[Path]:
    """
    Защита от Path Traversal (`../../etc/passwd`):
    проверяет, что запрошенный файл СТРОГО лежит внутри папки `frontend/`.
    """
    clean = requested_path.lstrip("/") or "index.html"
    base_resolved = base_dir.resolve()
    candidate = (base_resolved / clean).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError:
        return None
    if candidate.is_file():
        return candidate
    return None


# ============================================================================
# ФАБРИКА FLASK-ПРИЛОЖЕНИЯ (`create_app`)
# ============================================================================

def create_app(
    config: Optional[BackendConfig] = None,
    db: Optional[Database] = None,
    ml: Optional[Any] = None,
):
    """
    Создаёт и настраивает Flask-сервер.
    Параметры `config`, `db`, `ml` можно подменять в автотестах pytest!
    """
    from flask import Flask, Response, g, jsonify, request, send_file

    from face_recognizer import get_openapi_spec

    cfg = config or get_config()
    database = db or Database(cfg.sqlite_path)

    # Лениво инициализируем MLService (в тестах можно передать мок/тестовый MLService)
    if ml is None:
        from .ml_service import MLService

        ml_service = MLService(cfg, database)
    else:
        ml_service = ml

    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = cfg.max_upload_mb * 1024 * 1024
    app.config["JSON_AS_ASCII"] = False

    # Сохраняем ссылки на сервисы, чтобы к ним можно было обращаться в тестах и скриптах
    app.extensions["faceaccess_config"] = cfg
    app.extensions["faceaccess_db"] = database
    app.extensions["faceaccess_ml"] = ml_service

    # ------------------------------------------------------------------
    # CORS: разрешаем запросы ТОЛЬКО с доверенных адресов из `.env`
    # ------------------------------------------------------------------
    @app.after_request
    def _apply_cors_and_security_headers(response):
        origin = request.headers.get("Origin", "")
        if origin and origin in cfg.cors_allowed_origins:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Admin-Token"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        return response

    @app.before_request
    def _handle_options_preflight():
        if request.method == "OPTIONS":
            return Response(status=204)
        return None

    # ------------------------------------------------------------------
    # ДЕКОРАТОР АВТОРИЗАЦИИ (`@require_auth`)
    # ------------------------------------------------------------------
    def _extract_bearer_token() -> str:
        header = request.headers.get("Authorization", "")
        if header.lower().startswith("bearer "):
            return header[7:].strip()
        return ""

    def require_auth(roles: Optional[Sequence[str]] = None) -> Callable:
        """
        Охранник маршрутов: проверяет заголовок `Authorization: Bearer <токен>`.
        Если пользователь не вошёл — отвечает 401 Unauthorized.
        """

        def decorator(fn: Callable) -> Callable:
            @wraps(fn)
            def wrapper(*args, **kwargs):
                token = _extract_bearer_token()
                user = database.get_user_by_token(token)
                if user is None:
                    return jsonify({"error": "Требуется вход в систему (Authorization: Bearer <token>)"}), 401
                if roles and user["role"] not in roles:
                    return jsonify({"error": "Недостаточно прав для этого действия"}), 403
                g.current_user = user
                g.current_token = token
                return fn(*args, **kwargs)

            return wrapper

        return decorator

    # ------------------------------------------------------------------
    # 0. ЗДОРОВЬЕ СЕРВЕРА И СПИСОК ПОДКЛЮЧЁННЫХ/НЕПОДКЛЮЧЁННЫХ ОБВЕСОВ
    # ------------------------------------------------------------------
    @app.get("/api/health")
    def api_health():
        return jsonify(
            {
                "status": "ok",
                "service": "FaceAccess Backend",
                "version": "3.0.0",
                "db_backend": cfg.db_backend,
                "aes_encryption_enabled": cfg.use_aes_encryption,
                "integrations": {
                    "mysql_configured": cfg.db_backend == "mysql" and bool(cfg.mysql_user),
                    "max_bot_configured": bool(cfg.max_bot_token),
                    "telegram_configured": bool(cfg.telegram_bot_token and cfg.telegram_chat_id),
                    "smtp_configured": bool(cfg.smtp_host and cfg.smtp_user),
                    "onnx_configured": bool(cfg.onnx_model_path),
                },
            }
        )

    # ------------------------------------------------------------------
    # 1. АВТОРИЗАЦИЯ И ПРОФИЛЬ (`login.html`, `profile.html`)
    # ------------------------------------------------------------------
    @app.get("/api/auth/status")
    def api_auth_status():
        """Подсказывает `login.html`, создан ли уже первый администратор."""
        return jsonify({"needs_setup": not database.has_any_user()})

    @app.post("/api/auth/setup-admin")
    def api_setup_admin():
        """
        Первичное создание главного администратора (работает ТОЛЬКО когда таблица `users` пустая).
        Никаких зашитых паролей в коде — админ сам придумывает свой пароль при первом входе!
        """
        if database.has_any_user():
            return jsonify({"error": "Администратор уже создан. Используйте /api/auth/login"}), 409
        payload = request.get_json(silent=True) or {}
        email = str(payload.get("email", "")).strip()
        password = str(payload.get("password", ""))
        first_name = str(payload.get("first_name", "Администратор")).strip() or "Администратор"
        last_name = str(payload.get("last_name", "Системы")).strip()
        if not email or "@" not in email:
            return jsonify({"error": "Укажите корректный email"}), 400
        if len(password) < 8:
            return jsonify({"error": "Пароль должен быть не короче 8 символов"}), 400
        user = database.create_user(first_name, last_name, email, password, role="admin")
        token = database.create_session(user["id"], remember=True)
        database.log_admin_action(user["email"], "Первичная настройка главного администратора", "bi-shield-check", "success")
        return jsonify({"user": user, "token": token}), 201

    @app.post("/api/auth/login")
    def api_login():
        payload = request.get_json(silent=True) or {}
        email = str(payload.get("email", "")).strip()
        password = str(payload.get("password", ""))
        remember = bool(payload.get("remember", False))
        user = database.authenticate_user(email, password)
        if user is None:
            return jsonify({"error": "Неверный email или пароль"}), 401
        token = database.create_session(user["id"], remember=remember)
        database.log_admin_action(user["email"], "Вход в веб-панель", "bi-box-arrow-in-right", "primary")
        return jsonify({"user": user, "token": token})

    @app.post("/api/auth/logout")
    @require_auth()
    def api_logout():
        database.delete_session(g.current_token)
        return jsonify({"ok": True})

    @app.get("/api/auth/me")
    @require_auth()
    def api_me():
        return jsonify({"user": g.current_user})

    @app.put("/api/profile")
    @require_auth()
    def api_update_profile():
        payload = request.get_json(silent=True) or {}
        updated = database.update_user_profile(
            user_id=g.current_user["id"],
            first_name=str(payload.get("first_name", g.current_user["first_name"])),
            last_name=str(payload.get("last_name", g.current_user["last_name"])),
            email=str(payload.get("email", g.current_user["email"])),
            phone=str(payload.get("phone", g.current_user["phone"])),
        )
        database.log_admin_action(g.current_user["email"], "Обновил данные профиля", "bi-person-check", "info")
        return jsonify({"user": updated})

    @app.post("/api/auth/change-password")
    @require_auth()
    def api_change_password():
        payload = request.get_json(silent=True) or {}
        old_pw = str(payload.get("old_password", ""))
        new_pw = str(payload.get("new_password", ""))
        if len(new_pw) < 8:
            return jsonify({"error": "Новый пароль должен быть не короче 8 символов"}), 400
        ok = database.change_user_password(g.current_user["id"], old_pw, new_pw)
        if not ok:
            return jsonify({"error": "Старый пароль введён неверно"}), 400
        database.log_admin_action(g.current_user["email"], "Сменил пароль учётной записи", "bi-key-fill", "warning")
        return jsonify({"ok": True})

    @app.get("/api/profile/audit")
    @require_auth()
    def api_profile_audit():
        return jsonify({"items": database.list_admin_actions(limit=30)})

    # ------------------------------------------------------------------
    # 2. ГЛАВНЫЙ ДАШБОРД (`index.html`)
    # ------------------------------------------------------------------
    @app.get("/api/dashboard")
    @require_auth()
    def api_dashboard():
        people = database.list_people()
        rows = database.list_attendance(limit=2000)
        stats = compute_dashboard_stats(people, rows)
        stats["cameras"] = ml_service.get_cameras_grid()
        stats["unread_notifications"] = sum(
            1 for n in database.list_notifications() if not n["read"]
        )
        return jsonify(stats)

    # ------------------------------------------------------------------
    # 3. КАМЕРА, ПОТОКОВОЕ РАСПОЗНАВАНИЕ И МУЛЬТИ-КАМЕРА (`camera.html`)
    # ------------------------------------------------------------------
    def _extract_frame_from_request():
        """Умеет читать картинку и из `multipart/form-data` (файл `image`/`photo`), и из JSON `image_base64`."""
        from .ml_service import decode_base64_image, decode_image_bytes

        for field in ("image", "photo", "file"):
            if field in request.files:
                return decode_image_bytes(request.files[field].read())
        payload = request.get_json(silent=True) or {}
        b64 = payload.get("image_base64") or payload.get("photo_base64") or ""
        if b64:
            return decode_base64_image(str(b64))
        return None

    @app.post("/api/camera/recognize")
    @require_auth()
    def api_camera_recognize():
        """
        Принимает кадр с веб-камеры `camera.html` (или RTSP-скрипта), прогоняет через
        `face_recognizer` v3.0, отмечает посещаемость и возвращает карточку для интерфейса.

        === [ЧТО НУЖНО ПОДКЛЮЧИТЬ / ОБВЕС: IP / RTSP-камеры] ===
        Для браузерной веб-камеры ничего дополнительно не нужно (`camera.html` шлёт кадры сам).
        Если захотите подключить стационарные IP-камеры на входе (Hikvision/Dahua):
        1. Узнайте RTSP-ссылку камеры (например `rtsp://user:pass@192.168.1.50:554/stream1`).
        2. Запустите простой воркер на OpenCV (`cv2.VideoCapture(rtsp_url)`), который раз в 0.5 сек
           отправляет кадр сюда же на `POST /api/camera/recognize` с полем `camera_id="cam-1"`.
        """
        frame = _extract_frame_from_request()
        if frame is None:
            return jsonify({"error": "Не передано изображение (`image` в form-data или `image_base64` в JSON)"}), 400

        payload = request.get_json(silent=True) or {}
        camera_id = str(request.form.get("camera_id") or payload.get("camera_id") or "cam-1").strip()
        with_extras = str(request.form.get("with_extras") or payload.get("with_extras") or "false").lower() in {
            "1",
            "true",
            "yes",
        }
        result = ml_service.recognize_frame(frame, camera_id=camera_id, with_extras=with_extras)
        status_code = 429 if result.get("status") == "rate_limited" else 200
        return jsonify(result), status_code

    @app.get("/api/camera/log")
    @require_auth()
    def api_camera_log():
        return jsonify({"events": ml_service.recent_camera_events})

    @app.get("/api/cameras")
    @require_auth()
    def api_cameras_grid():
        return jsonify(ml_service.get_cameras_grid())

    @app.post("/api/cameras/heartbeat")
    @require_auth()
    def api_camera_heartbeat():
        payload = request.get_json(silent=True) or {}
        cam_id = str(payload.get("camera_id", "cam-1"))
        ml_service.health.heartbeat(cam_id)
        return jsonify({"ok": True, "camera_id": cam_id})

    @app.get("/api/reid/map")
    @require_auth()
    def api_reid_map():
        return jsonify(ml_service.get_reid_map())

    # ------------------------------------------------------------------
    # 4. ЖУРНАЛ ПОСЕЩЕНИЙ (`attendance.html`)
    # ------------------------------------------------------------------
    @app.get("/api/attendance")
    @require_auth()
    def api_attendance_list():
        rows = database.list_attendance(
            event_date=request.args.get("date") or None,
            date_from=request.args.get("date_from") or None,
            date_to=request.args.get("date_to") or None,
            search=request.args.get("search") or None,
            group_name=request.args.get("group") or None,
            status=request.args.get("status") or None,
            limit=int(request.args.get("limit", 500)),
        )
        return jsonify({"items": rows, "total": len(rows)})

    @app.post("/api/attendance/<int:attendance_id>/checkout")
    @require_auth()
    def api_attendance_checkout(attendance_id: int):
        updated = database.mark_checkout(attendance_id)
        if updated is None:
            return jsonify({"error": "Запись посещения не найдена"}), 404
        return jsonify({"item": updated})

    @app.post("/api/attendance/bulk-delete")
    @require_auth(roles=["admin"])
    def api_attendance_bulk_delete():
        payload = request.get_json(silent=True) or {}
        ids = payload.get("ids") or []
        if not isinstance(ids, list) or not ids:
            return jsonify({"error": "Передайте непустой список `ids`"}), 400
        deleted = database.delete_attendance_ids(ids)
        database.log_admin_action(
            g.current_user["email"],
            f"Удалил записи посещений ({deleted} шт.)",
            "bi-trash-fill",
            "danger",
        )
        return jsonify({"deleted": deleted})

    @app.get("/api/attendance/export")
    @require_auth()
    def api_attendance_export():
        fmt = request.args.get("format", "csv").strip().lower()
        rows = database.list_attendance(
            event_date=request.args.get("date") or None,
            date_from=request.args.get("date_from") or None,
            date_to=request.args.get("date_to") or None,
            search=request.args.get("search") or None,
            group_name=request.args.get("group") or None,
            status=request.args.get("status") or None,
            limit=5000,
        )
        headers = ["Дата", "ФИО", "Группа", "Вход", "Выход", "Статус", "Камера", "Уверенность"]
        table = [
            [r["date"], r["name"], r["group"], r["check_in"], r["check_out"], r["status"], r["camera_id"], r["confidence"]]
            for r in rows
        ]
        if fmt == "pdf":
            html_doc = build_printable_html_report("Журнал посещений FaceAccess", headers, table)
            return Response(html_doc, mimetype="text/html; charset=utf-8")
        excel_mode = fmt in {"excel", "xlsx"}
        raw = build_csv_bytes(headers, table, excel_bom=excel_mode)
        filename = "attendance_excel.csv" if excel_mode else "attendance.csv"
        return Response(
            raw,
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    # ------------------------------------------------------------------
    # 5. БАЗА ЛЮДЕЙ И ВРЕМЕННЫЕ ГОСТИ (`people.html`)
    # ------------------------------------------------------------------
    @app.get("/api/people")
    @require_auth()
    def api_people_list():
        active_param = request.args.get("active")
        active_filter = None
        if active_param in {"true", "1"}:
            active_filter = True
        elif active_param in {"false", "0"}:
            active_filter = False
        items = database.list_people(
            group_name=request.args.get("group") or None,
            active=active_filter,
            search=request.args.get("search") or None,
        )
        return jsonify({"items": items, "total": len(items)})

    @app.post("/api/people")
    @require_auth(roles=["admin", "operator"])
    def api_people_create():
        """
        Добавляет человека:
        - Если приложено фото (`photo` / `image` / `photo_base64`) -> извлекает вектор через ML-модуль + пишет в SQL.
        - Если фото пока нет -> сохраняет карточку в SQL с `reference_count=0` (фото можно догрузить позже).
        """
        payload = request.get_json(silent=True) or {}
        first_name = str(request.form.get("first_name") or payload.get("first_name") or "").strip()
        last_name = str(request.form.get("last_name") or payload.get("last_name") or "").strip()
        if not first_name:
            return jsonify({"error": "Поле `first_name` обязательно"}), 400

        group_name = str(request.form.get("group_name") or payload.get("group_name") or "10 класс").strip()
        email = str(request.form.get("email") or payload.get("email") or "").strip()
        phone = str(request.form.get("phone") or payload.get("phone") or "").strip()
        notes = str(request.form.get("notes") or payload.get("notes") or "").strip()
        raw_aliases = request.form.get("aliases") or payload.get("aliases") or []
        if isinstance(raw_aliases, str):
            aliases = [a.strip() for a in raw_aliases.split(",") if a.strip()]
        else:
            aliases = [str(a).strip() for a in raw_aliases if str(a).strip()]

        frame = _extract_frame_from_request()
        if frame is not None:
            res = ml_service.register_person_with_photo(
                first_name=first_name,
                last_name=last_name,
                frame=frame,
                group_name=group_name,
                email=email,
                phone=phone,
                notes=notes,
                aliases=aliases,
            )
            if not res.get("ok"):
                return jsonify(res), 422
            database.log_admin_action(
                g.current_user["email"],
                f"Добавил в базу с фото: {first_name} {last_name}".strip(),
                "bi-person-plus-fill",
                "success",
            )
            return jsonify(res), 201

        person = database.upsert_person(
            first_name=first_name,
            last_name=last_name,
            group_name=group_name,
            email=email,
            phone=phone,
            notes=notes,
            aliases=aliases,
            reference_count=0,
        )
        database.log_admin_action(
            g.current_user["email"],
            f"Создал карточку (без фото): {person['full_name']}",
            "bi-person-plus",
            "primary",
        )
        return jsonify({"ok": True, "person": person, "doppelganger_warning": None}), 201

    @app.put("/api/people/<int:person_id>")
    @require_auth(roles=["admin", "operator"])
    def api_people_update(person_id: int):
        payload = request.get_json(silent=True) or {}
        if not payload and request.form:
            payload = dict(request.form)
            if "active" in payload:
                payload["active"] = str(payload["active"]).lower() in {"1", "true", "yes"}

        updated = database.update_person_meta(person_id, payload)
        if updated is None:
            return jsonify({"error": "Человек не найден"}), 404

        frame = _extract_frame_from_request()
        if frame is not None:
            ml_service.update_person_photo(updated["full_name"], frame, replace=False)

        database.log_admin_action(
            g.current_user["email"],
            f"Обновил карточку: {updated['full_name']}",
            "bi-pencil-square",
            "info",
        )
        return jsonify({"ok": True, "person": updated})

    @app.delete("/api/people/<int:person_id>")
    @require_auth(roles=["admin"])
    def api_people_delete(person_id: int):
        ok = ml_service.remove_person_everywhere(person_id)
        if not ok:
            return jsonify({"error": "Человек не найден"}), 404
        database.log_admin_action(
            g.current_user["email"],
            f"Удалил человека ID={person_id} из SQL и ML-базы",
            "bi-person-x-fill",
            "danger",
        )
        return jsonify({"ok": True})

    @app.post("/api/guests")
    @require_auth(roles=["admin", "operator"])
    def api_guest_create():
        frame = _extract_frame_from_request()
        payload = request.get_json(silent=True) or {}
        name = str(request.form.get("name") or payload.get("name") or "").strip()
        ttl_hours = float(request.form.get("ttl_hours") or payload.get("ttl_hours") or 24.0)
        if not name or frame is None:
            return jsonify({"error": "Для временного гостя нужны `name` и фото"}), 400
        res = ml_service.register_guest_with_photo(name, frame, ttl_hours=ttl_hours)
        if not res.get("ok"):
            return jsonify(res), 422
        return jsonify(res), 201

    @app.get("/api/people/export")
    @require_auth()
    def api_people_export():
        items = database.list_people()
        headers = ["ID", "Имя", "Фамилия", "Группа", "Email", "Телефон", "Активен", "Гость", "Эталонов фото"]
        rows = [
            [p["id"], p["first_name"], p["last_name"], p["group_name"], p["email"], p["phone"], p["active"], p["is_guest"], p["reference_count"]]
            for p in items
        ]
        raw = build_csv_bytes(headers, rows, excel_bom=True)
        return Response(
            raw,
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": "attachment; filename=people_export.csv"},
        )

    @app.get("/api/people/export-mysql")
    @require_auth(roles=["admin"])
    def api_people_export_mysql():
        """Готовый JSON/BLOB экспорт эмбеддингов для импорта в MySQL."""
        blob = ml_service.export_mysql_blobs()
        return Response(
            blob,
            mimetype="application/json; charset=utf-8",
            headers={"Content-Disposition": "attachment; filename=embeddings_mysql.json"},
        )

    # ------------------------------------------------------------------
    # 6. АНАЛИТИКА (`analytics.html`)
    # ------------------------------------------------------------------
    @app.get("/api/analytics")
    @require_auth()
    def api_analytics():
        people = database.list_people()
        rows = database.list_attendance(limit=5000)
        analytics = compute_analytics_payload(
            people,
            rows,
            work_start_hour=cfg.work_start_hour,
            work_start_minute=cfg.work_start_minute,
        )
        analytics["spatial_reid"] = ml_service.get_reid_map()
        return jsonify(analytics)

    # ------------------------------------------------------------------
    # 7. КОНСТРУКТОР ОТЧЁТОВ (`reports.html`)
    # ------------------------------------------------------------------
    @app.get("/api/reports")
    @require_auth()
    def api_reports_list():
        return jsonify({"items": database.list_reports()})

    @app.post("/api/reports/generate")
    @require_auth()
    def api_reports_generate():
        payload = request.get_json(silent=True) or {}
        date_from = str(payload.get("date_from") or (date.today() - timedelta(days=7)).isoformat())
        date_to = str(payload.get("date_to") or date.today().isoformat())
        report_type = str(payload.get("report_type") or "summary")
        group_name = str(payload.get("group") or "Все группы")
        status_filter = payload.get("status") or None

        rows = database.list_attendance(
            date_from=date_from,
            date_to=date_to,
            group_name=group_name,
            status=status_filter,
            limit=5000,
        )
        late_count = sum(1 for r in rows if r.get("status") == "Опоздал")
        total_people = max(1, len(database.list_people(group_name=group_name, active=True)))
        unique_names = len({r["name"] for r in rows})
        attendance_pct = min(100.0, round((unique_names / total_people) * 100.0, 1))
        title = str(payload.get("title") or f"Отчёт ({report_type}) {date_from} — {date_to}")

        report = database.save_report(
            title=title,
            report_type=report_type,
            date_from=date_from,
            date_to=date_to,
            group_name=group_name,
            rows=rows,
            attendance_pct=attendance_pct,
            late_count=late_count,
        )
        database.log_admin_action(g.current_user["email"], f"Сформировал отчёт: {title}", "bi-file-earmark-bar-graph", "primary")
        return jsonify({"report": report}), 201

    @app.get("/api/reports/<int:report_id>/download")
    @require_auth()
    def api_reports_download(report_id: int):
        report = database.get_report(report_id)
        if report is None:
            return jsonify({"error": "Отчёт не найден"}), 404
        fmt = request.args.get("format", "csv").strip().lower()
        headers = ["Дата", "ФИО", "Группа", "Вход", "Выход", "Статус", "Камера"]
        table = [
            [r["date"], r["name"], r["group"], r["check_in"], r["check_out"], r["status"], r["camera_id"]]
            for r in report["rows"]
        ]
        if fmt == "pdf":
            return Response(build_printable_html_report(report["title"], headers, table), mimetype="text/html; charset=utf-8")
        excel_mode = fmt in {"excel", "xlsx"}
        raw = build_csv_bytes(headers, table, excel_bom=excel_mode)
        return Response(
            raw,
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename=report_{report_id}.csv"},
        )

    # ------------------------------------------------------------------
    # 8. УВЕДОМЛЕНИЯ И ШАБЛОНЫ (`notifications.html`)
    # ------------------------------------------------------------------
    @app.get("/api/notifications")
    @require_auth()
    def api_notifications_list():
        items = database.list_notifications(
            notif_type=request.args.get("type", "all"),
            search=request.args.get("search", ""),
        )
        unread = sum(1 for n in items if not n["read"])
        return jsonify({"items": items, "unread": unread})

    @app.post("/api/notifications/read-all")
    @require_auth()
    def api_notifications_read_all():
        updated = database.mark_all_notifications_read()
        return jsonify({"marked_read": updated})

    @app.delete("/api/notifications")
    @require_auth(roles=["admin"])
    def api_notifications_clear():
        database.clear_notifications()
        return jsonify({"ok": True})

    @app.get("/api/notifications/templates")
    @require_auth()
    def api_notifications_templates_get():
        return jsonify({"templates": database.get_all_settings().get("notification_templates", {})})

    @app.put("/api/notifications/templates")
    @require_auth(roles=["admin"])
    def api_notifications_templates_put():
        payload = request.get_json(silent=True) or {}
        updated = database.update_settings({"notification_templates": payload})
        return jsonify({"templates": updated.get("notification_templates", {})})

    # ------------------------------------------------------------------
    # 9. НАСТРОЙКИ, РЕЗЕРВНЫЕ КОПИИ, ПОЛЬЗОВАТЕЛИ, АУДИТ И 152-ФЗ (`settings.html`)
    # ------------------------------------------------------------------
    @app.get("/api/settings")
    @require_auth()
    def api_settings_get():
        return jsonify({"settings": database.get_all_settings()})

    @app.put("/api/settings")
    @require_auth(roles=["admin"])
    def api_settings_put():
        payload = request.get_json(silent=True) or {}
        updated = database.update_settings(payload)
        database.log_admin_action(g.current_user["email"], "Обновил системные настройки", "bi-sliders", "primary")
        return jsonify({"settings": updated})

    @app.get("/api/backup/export")
    @require_auth(roles=["admin"])
    def api_backup_export():
        snapshot = {
            "exported_at": datetime.utcnow().isoformat() + "Z",
            "people": database.list_people(),
            "attendance": database.list_attendance(limit=10000),
            "settings": database.get_all_settings(),
            "reports": database.list_reports(),
        }
        database.update_settings({"backup": {"last_backup_at": snapshot["exported_at"]}})
        raw = json.dumps(snapshot, ensure_ascii=False, indent=2).encode("utf-8")
        return Response(
            raw,
            mimetype="application/json; charset=utf-8",
            headers={"Content-Disposition": "attachment; filename=faceaccess_backup.json"},
        )

    @app.post("/api/backup/restore")
    @require_auth(roles=["admin"])
    def api_backup_restore():
        payload = request.get_json(silent=True) or {}
        if "settings" in payload and isinstance(payload["settings"], dict):
            database.update_settings(payload["settings"])
        restored_people = 0
        for p in payload.get("people", []):
            if isinstance(p, dict) and p.get("first_name"):
                database.upsert_person(
                    first_name=str(p["first_name"]),
                    last_name=str(p.get("last_name", "")),
                    group_name=str(p.get("group_name", "10 класс")),
                    email=str(p.get("email", "")),
                    phone=str(p.get("phone", "")),
                    notes=str(p.get("notes", "")),
                    aliases=p.get("aliases", []),
                    active=bool(p.get("active", True)),
                    reference_count=int(p.get("reference_count", 0)),
                )
                restored_people += 1
        database.log_admin_action(
            g.current_user["email"],
            f"Восстановил резервную копию (людей: {restored_people})",
            "bi-cloud-arrow-up",
            "warning",
        )
        return jsonify({"ok": True, "restored_people": restored_people})

    @app.get("/api/users")
    @require_auth(roles=["admin"])
    def api_users_list():
        return jsonify({"items": database.list_users()})

    @app.post("/api/users")
    @require_auth(roles=["admin"])
    def api_users_create():
        payload = request.get_json(silent=True) or {}
        email = str(payload.get("email", "")).strip()
        password = str(payload.get("password", ""))
        if not email or "@" not in email or len(password) < 8:
            return jsonify({"error": "Нужен корректный email и пароль >= 8 символов"}), 400
        try:
            user = database.create_user(
                first_name=str(payload.get("first_name", "Оператор")),
                last_name=str(payload.get("last_name", "")),
                email=email,
                password=password,
                role=str(payload.get("role", "operator")),
                phone=str(payload.get("phone", "")),
            )
        except Exception:
            return jsonify({"error": "Пользователь с таким email уже существует"}), 409
        database.log_admin_action(g.current_user["email"], f"Создал учётную запись {email}", "bi-person-badge", "success")
        return jsonify({"user": user}), 201

    @app.delete("/api/users/<int:user_id>")
    @require_auth(roles=["admin"])
    def api_users_delete(user_id: int):
        if user_id == g.current_user["id"]:
            return jsonify({"error": "Нельзя удалить самого себя"}), 400
        ok = database.delete_user(user_id)
        if not ok:
            return jsonify({"error": "Пользователь не найден"}), 404
        return jsonify({"ok": True})

    @app.get("/api/audit")
    @require_auth(roles=["admin"])
    def api_audit():
        return jsonify(
            {
                "ml_audit": ml_service.get_audit_table(),
                "admin_audit": database.list_admin_actions(limit=50),
            }
        )

    @app.delete("/api/camera/log")
    @require_auth(roles=["admin"])
    def api_camera_log_clear():
        ml_service.recent_camera_events.clear()
        return jsonify({"ok": True})

    @app.get("/api/system/about")
    @require_auth()
    def api_system_about():
        all_rows = database.list_attendance(limit=10000)
        confs = [float(r["confidence"]) for r in all_rows if r.get("confidence")]
        avg_conf_pct = round((sum(confs) / len(confs)) * 100.0, 1) if confs else 0.0
        return jsonify(
            {
                "app_name": "FaceAccess",
                "version": "3.0.0",
                "ml_version": "face_recognizer 3.0.0",
                "db_backend": cfg.db_backend,
                "aes_encryption": cfg.use_aes_encryption,
                "people_count": len(database.list_people()),
                "total_attendance": len(all_rows),
                "avg_confidence_pct": avg_conf_pct,
                "metrics": ml_service.get_metrics(),
            }
        )

    @app.get("/api/metrics")
    @require_auth()
    def api_metrics():
        return jsonify(ml_service.get_metrics())

    @app.get("/api/openapi.json")
    def api_openapi():
        return jsonify(get_openapi_spec())

    @app.get("/api/pwa/sync")
    @require_auth()
    def api_pwa_sync():
        return jsonify(ml_service.get_pwa_sync())

    @app.post("/api/bot/max/webhook")
    def api_max_bot_webhook():
        """
        Вебхук для мессенджера MAX (`/add`, `/delete`, `/status`, `/audit`, `/purge`).
        === [ЧТО НУЖНО ПОДКЛЮЧИТЬ / ОБВЕС: MAX-бот] ===
        1. Зарегистрируйте бота в платформе MAX и положите токен в `.env` -> `MAX_BOT_TOKEN=...`.
        2. Укажите URL вебхука в настройках бота: `https://ваш-домен/api/bot/max/webhook`.
        """
        expected_secret = os.environ.get("MAX_BOT_TOKEN", "").strip()
        provided_secret = request.headers.get("X-Max-Bot-Token", "").strip()
        if not expected_secret or not hmac.compare_digest(provided_secret, expected_secret):
            return jsonify({"error": "Неверный или не настроенный MAX_BOT_TOKEN"}), 403
        payload = request.get_json(silent=True) or {}
        reply = ml_service.bot_router.handle_command(
            chat_id=str(payload.get("chat_id", "")),
            text=str(payload.get("text", "")),
            admin_token=str(payload.get("admin_token", "")),
        )
        return jsonify({"reply": reply})

    @app.post("/api/emergency/purge")
    @require_auth(roles=["admin"])
    def api_emergency_purge():
        """
        «Красная кнопка» 152-ФЗ: полностью стирает биометрическую базу с диска и из памяти.
        Требует ДВОЙНОЙ защиты: Bearer-сессию админа + заголовок `X-Admin-Token` из `.env`.
        """
        expected = os.environ.get("FACECORE_ADMIN_TOKEN", "").strip()
        provided = request.headers.get("X-Admin-Token", "").strip()
        if not expected or not hmac.compare_digest(provided, expected):
            return jsonify({"error": "Неверный X-Admin-Token (проверьте FACECORE_ADMIN_TOKEN в .env)"}), 403
        res = ml_service.run_emergency_purge()
        database.log_admin_action(g.current_user["email"], "ВЫПОЛНЕНА ЭКСТРЕННАЯ ОЧИСТКА (152-ФЗ)", "bi-exclamation-octagon", "danger")
        return jsonify(res)

    # ------------------------------------------------------------------
    # 10. РАЗДАЧА ФРОНТЕНДА ИЛЬИ (`frontend/*.html`, `manifest.json`, `sw.js`, `css/`, `js/`)
    # ------------------------------------------------------------------
    @app.get("/")
    @app.get("/<path:req_path>")
    def serve_frontend(req_path: str = "index.html"):
        if req_path.startswith("api/"):
            return jsonify({"error": "API маршрут не найден"}), 404

        resolved = safe_resolve_static(cfg.frontend_dir, req_path)
        if resolved is not None:
            return send_file(resolved)

        # Если страница не найдена — показываем красивую `404.html` Ильи
        not_found_page = safe_resolve_static(cfg.frontend_dir, "404.html")
        if not_found_page is not None:
            return send_file(not_found_page), 404
        return jsonify({"error": "Файл фронтенда не найден. Положите папку frontend/ рядом с backend/."}), 404

    return app
