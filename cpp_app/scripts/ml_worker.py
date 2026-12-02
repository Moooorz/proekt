#!/usr/bin/env python3
"""
Фоновый Python-воркер для нативного C++17 приложения FaceAccess (`cpp_app/scripts/ml_worker.py`).
==================================================================================================

Зачем нужен этот файл (простыми словами):
C++ окно FaceAccess.exe запускает этот скрипт в фоне и общается с ним напрямую через
JSON-строки (stdin -> stdout) — БЕЗ запуска браузера и БЕЗ открытия сайта!

Что улучшено в версии v4.2:
1. Надёжное распознавание лиц (200-мерный освещённо-устойчивый дескриптор CLAHE + HOG-градиенты +
   структура лица + цвет + зеркальная проверка + 3 лёгких сдвига эталона при добавлении).
   Автоматически пересчитывает дескрипторы из сохранённых фото при старте.
2. Сохранение фото для КАЖДОЙ записи в журнале (как для узнанных, так и для «Неизвестных»!)
   через Unicode-безопасную запись `cv2.imencode` + `Path.write_bytes` (работает с русскими путями!).
3. Чёткая фиксация «Зашёл» + точное время входа (`HH:MM:SS`) и последнего прохода каждого человека.
4. Быстрая установка готовых бинарных пакетов (`--prefer-binary --only-binary=:all:`) с живым логом.
"""

from __future__ import annotations

import csv
import datetime as dt
import importlib
import json
import math
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Добавляем корень проекта и папку ML-модуля в sys.path
SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
for candidate in (REPO_ROOT, REPO_ROOT / "face_recognition_module", REPO_ROOT / "face_recognizer"):
    if candidate.exists() and str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

DATA_DIR = REPO_ROOT / "desktop_data"
PHOTOS_DIR = DATA_DIR / "photos"
JOURNAL_PHOTOS_DIR = DATA_DIR / "journal_photos"
STORE_FILE = DATA_DIR / "faceaccess_desktop.json"
FRAME_DIR = Path(tempfile.gettempdir()) / "faceaccess_live"

DESCRIPTOR_VERSION = 2

# Пробуем аккуратно подключить OpenCV / NumPy / Pillow / ML-модуль (если ещё не стоят — не падаем!)
CV2_OK = False
NP_OK = False
PIL_OK = False
ML_OK = False
ML_MODULE_NAME = "none"

try:
    import numpy as np  # type: ignore

    NP_OK = True
except Exception:
    np = None  # type: ignore

try:
    import cv2  # type: ignore

    CV2_OK = True
except Exception:
    cv2 = None  # type: ignore

try:
    from PIL import Image, ImageDraw, ImageFont  # type: ignore

    PIL_OK = True
except Exception:
    Image = ImageDraw = ImageFont = None  # type: ignore

ml_core = None
try:
    import face_recognizer as ml_core  # type: ignore

    ML_OK = True
    ML_MODULE_NAME = "face_recognizer"
except Exception:
    try:
        import face_recognition_module as ml_core  # type: ignore

        ML_OK = True
        ML_MODULE_NAME = "face_recognition_module"
    except Exception:
        ml_core = None

_STDOUT_LOCK = threading.Lock()


def emit(payload: Dict[str, Any]) -> None:
    """Отправляет одну JSON-строку в C++ приложение."""
    line = json.dumps(payload, ensure_ascii=False)
    with _STDOUT_LOCK:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def emit_log(message: str) -> None:
    emit({"event": "log", "message": message})


def now_date() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d")


def now_time() -> str:
    return dt.datetime.now().strftime("%H:%M:%S")


def save_bgr_unicode(path: Path, bgr_img: Any, quality: int = 90) -> bool:
    """
    Сохраняет изображение OpenCV в JPEG/PNG без багов с русскими путями на Windows
    (обычный `cv2.imwrite` ломается на путях с кириллицей вроде `C:\\Users\\Александр\\...`).
    """
    if not CV2_OK or bgr_img is None or bgr_img.size == 0:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        ext = path.suffix.lower() or ".jpg"
        params = [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)] if ext in (".jpg", ".jpeg") else []
        ok, buf = cv2.imencode(ext, bgr_img, params)
        if not ok:
            return False
        path.write_bytes(buf.tobytes())
        return True
    except Exception:
        return False


def read_bgr_unicode(path: str) -> Any:
    """Читает изображение с поддержкой кириллицы в пути на Windows."""
    if not CV2_OK or not NP_OK or not path or not Path(path).exists():
        return None
    try:
        raw = np.fromfile(path, dtype=np.uint8)
        if raw.size == 0:
            return None
        return cv2.imdecode(raw, cv2.IMREAD_COLOR)
    except Exception:
        return None


def make_portrait_crop(frame: Any, box: Optional[Tuple[int, int, int, int]]) -> Any:
    """Вырезает аккуратный квадратный портрет вокруг лица (с запасом 35% под голову и плечи)."""
    if frame is None or frame.size == 0:
        return frame
    fh, fw = frame.shape[:2]
    if box is None:
        side = min(fw, fh)
        x0 = (fw - side) // 2
        y0 = (fh - side) // 2
        return frame[y0 : y0 + side, x0 : x0 + side].copy()

    x, y, w, h = box
    cx = x + w * 0.5
    cy = y + h * 0.48
    side = max(w, h) * 1.65
    x1 = max(0, int(round(cx - side * 0.5)))
    y1 = max(0, int(round(cy - side * 0.5)))
    x2 = min(fw, int(round(cx + side * 0.5)))
    y2 = min(fh, int(round(cy + side * 0.5)))
    if x2 - x1 < 24 or y2 - y1 < 24:
        return frame.copy()
    return frame[y1:y2, x1:x2].copy()


def write_bgr_to_bmp(bgr_frame: Any, out_path: Path) -> bool:
    """
    Сохраняет OpenCV BGR-кадр в несжатый 24-битный BMP-файл без лишних зависимостей,
    чтобы C++ (GDI/GDI+) мог прочитать его за <1 мс и отрисовать в окне.
    """
    if not NP_OK or bgr_frame is None:
        return False
    h, w = bgr_frame.shape[:2]
    if w <= 0 or h <= 0:
        return False

    row_bytes = w * 3
    pad = (4 - (row_bytes % 4)) % 4
    stride = row_bytes + pad
    pixel_data_size = stride * h
    file_size = 54 + pixel_data_size

    flipped = np.ascontiguousarray(bgr_frame[::-1, :, :3], dtype=np.uint8)
    if pad:
        pad_col = np.zeros((h, pad), dtype=np.uint8)
        raw_pixels = np.hstack([flipped.reshape(h, row_bytes), pad_col]).tobytes()
    else:
        raw_pixels = flipped.tobytes()

    file_header = struct.pack("<2sIHHI", b"BM", file_size, 0, 0, 54)
    dib_header = struct.pack(
        "<IIIHHIIIIII",
        40,
        w,
        h,
        1,
        24,
        0,
        pixel_data_size,
        2835,
        2835,
        0,
        0,
    )

    tmp_path = out_path.with_suffix(".tmp")
    with open(tmp_path, "wb") as f:
        f.write(file_header)
        f.write(dib_header)
        f.write(raw_pixels)
    os.replace(tmp_path, out_path)
    return True


def _l2_norm(vec: Any) -> Any:
    norm = float(np.linalg.norm(vec))
    if norm < 1e-6:
        return np.zeros_like(vec, dtype=np.float32)
    return (vec / norm).astype(np.float32)


def compute_face_descriptor(bgr_crop: Any) -> Optional[List[float]]:
    """
    Устойчивый к освещению, очкам и лёгкому повороту головы 200-мерный дескриптор лица:
      - Внутренний кроп лица (убирает фон за ушами и волосами)
      - CLAHE выравнивание освещённости (дневной свет / лампа / тень)
      - 64d: нормализованная карта яркости (8×8)
      - 96d: пространственные гистограммы градиентов HOG-lite (4×4 ячейки × 6 углов —
             форма бровей, глаз, переносицы, губ, не зависит от яркости!)
      - 16d: локальный контраст по сетке 4×4
      - 24d: нормализованный тон кожи/волос в пространстве Lab (a, b каналы)
    """
    if not CV2_OK or not NP_OK or bgr_crop is None or bgr_crop.size == 0:
        return None
    h, w = bgr_crop.shape[:2]
    if h < 20 or w < 20:
        return None

    # Берём центральную область лица (убираем лишний фон по бокам)
    mx = int(w * 0.12)
    my = int(h * 0.08)
    inner = bgr_crop[my : max(my + 16, h - my), mx : max(mx + 16, w - mx)]
    if inner.size == 0:
        inner = bgr_crop

    face_64 = cv2.resize(inner, (64, 64), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(face_64, cv2.COLOR_BGR2GRAY)

    # Локальное выравнивание освещения CLAHE (работает в разы лучше обычного equalizeHist!)
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(4, 4))
    norm_gray = clahe.apply(gray)
    blur = cv2.GaussianBlur(norm_gray, (3, 3), 0)

    # 1) 64d: сглаженная карта яркости 8×8 (вес 0.35)
    grid8 = cv2.resize(blur, (8, 8), interpolation=cv2.INTER_AREA).astype(np.float32).flatten()
    grid8 = grid8 - float(np.mean(grid8))
    f_app = _l2_norm(grid8) * 0.35

    # 2) 96d: HOG-lite (4×4 ячейки × 6 направлений градиента, вес 0.50)
    gx = cv2.Sobel(blur, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(blur, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.sqrt(gx * gx + gy * gy)
    ang = (np.arctan2(gy, gx) + math.pi) % math.pi  # 0..pi (независимо от инверсии тени)
    bins = np.clip((ang / math.pi * 6.0).astype(np.int32), 0, 5)

    hog_list: List[float] = []
    contrast_list: List[float] = []
    cell = 16
    for cy in range(4):
        for cx in range(4):
            m_cell = mag[cy * cell : (cy + 1) * cell, cx * cell : (cx + 1) * cell]
            b_cell = bins[cy * cell : (cy + 1) * cell, cx * cell : (cx + 1) * cell]
            g_cell = norm_gray[cy * cell : (cy + 1) * cell, cx * cell : (cx + 1) * cell]
            hist = np.zeros(6, dtype=np.float32)
            for k in range(6):
                hist[k] = float(np.sum(m_cell[b_cell == k]))
            hist = _l2_norm(hist)
            hog_list.extend(hist.tolist())
            contrast_list.append(float(np.std(g_cell)))

    f_hog = _l2_norm(np.array(hog_list, dtype=np.float32)) * 0.50
    f_con = _l2_norm(np.array(contrast_list, dtype=np.float32)) * 0.10

    # 3) 24d: Lab цветность (каналы a, b — устойчивы к яркости, вес 0.25)
    lab = cv2.cvtColor(face_64, cv2.COLOR_BGR2LAB)
    ha = cv2.calcHist([lab], [1], None, [12], [96, 176]).flatten().astype(np.float32)
    hb = cv2.calcHist([lab], [2], None, [12], [96, 176]).flatten().astype(np.float32)
    f_col = _l2_norm(np.concatenate([ha, hb])) * 0.25

    full = _l2_norm(np.concatenate([f_app, f_hog, f_con, f_col]))
    if float(np.linalg.norm(full)) < 1e-6:
        return None
    return [round(float(x), 5) for x in full.tolist()]


def compute_enrollment_descriptors(bgr_crop: Any) -> List[List[float]]:
    """
    При добавлении человека строит сразу набор из 4 эталонных векторов:
    оригинал + зеркальное отражение + лёгкий зум + лёгкий сдвиг.
    Благодаря этому человек узнаётся стабильно с первого раза даже при повороте головы!
    """
    if not CV2_OK or not NP_OK or bgr_crop is None or bgr_crop.size == 0:
        return []
    out: List[List[float]] = []
    h, w = bgr_crop.shape[:2]
    variants = [bgr_crop, cv2.flip(bgr_crop, 1)]
    if h >= 40 and w >= 40:
        dx = max(2, int(w * 0.06))
        dy = max(2, int(h * 0.06))
        variants.append(bgr_crop[dy : h - dy, dx : w - dx])
        variants.append(bgr_crop[0 : h - dy, dx : w])
    for v in variants:
        d = compute_face_descriptor(v)
        if d is not None:
            out.append(d)
    return out


def cosine_sim(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na < 1e-9 or nb < 1e-9:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


class FaceDetectorHelper:
    """Надёжный каскадный детектор лиц OpenCV (основной + alt2 fallback для очков и наклона)."""

    def __init__(self) -> None:
        self.cascades: List[Any] = []
        self.reload()

    def reload(self) -> None:
        self.cascades = []
        if not CV2_OK:
            return
        base = Path(cv2.data.haarcascades)
        for fname in (
            "haarcascade_frontalface_default.xml",
            "haarcascade_frontalface_alt2.xml",
        ):
            p = base / fname
            if p.exists():
                c = cv2.CascadeClassifier(str(p))
                if not c.empty():
                    self.cascades.append(c)

    def detect(self, bgr_img: Any, sensitive: bool = False) -> List[Tuple[int, int, int, int]]:
        if not CV2_OK or bgr_img is None or bgr_img.size == 0 or not self.cascades:
            return []
        fh, fw = bgr_img.shape[:2]
        scale = 1.0
        work = bgr_img
        # На HD 720p/1080p ищем лицо на быстрой уменьшенной копии (~640px), а координаты возвращаем в полном HD!
        if fw > 720:
            scale = 640.0 / float(fw)
            work = cv2.resize(bgr_img, (640, max(1, int(round(fh * scale)))), interpolation=cv2.INTER_AREA)

        gray = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
        gray = cv2.equalizeHist(gray)
        min_nb = 3 if sensitive else 4
        min_sz = (44, 44) if sensitive else (56, 56)
        inv = 1.0 / scale
        for casc in self.cascades:
            found = casc.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=min_nb, minSize=min_sz)
            if len(found) > 0:
                boxes = [
                    (
                        max(0, int(round(x * inv))),
                        max(0, int(round(y * inv))),
                        min(fw, int(round(w * inv))),
                        min(fh, int(round(h * inv))),
                    )
                    for (x, y, w, h) in found
                ]
                # Сортируем от самого крупного лица к меньшему
                boxes.sort(key=lambda b: b[2] * b[3], reverse=True)
                return boxes
        return []


class DesktopStore:
    """Хранит базу людей, их фото, эмбеддинги и журнал посещений с фото проходов."""

    def __init__(self, detector: FaceDetectorHelper) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
        JOURNAL_PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
        FRAME_DIR.mkdir(parents=True, exist_ok=True)
        self.detector = detector
        self.lock = threading.RLock()
        self.data: Dict[str, Any] = {"next_person_id": 1, "next_journal_id": 1, "people": [], "journal": []}
        self._load()
        self.upgrade_legacy_descriptors()

    def _load(self) -> None:
        with self.lock:
            if STORE_FILE.exists():
                try:
                    loaded = json.loads(STORE_FILE.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        self.data["people"] = loaded.get("people", [])
                        self.data["journal"] = loaded.get("journal", [])
                        self.data["next_person_id"] = int(loaded.get("next_person_id", len(self.data["people"]) + 1))
                        self.data["next_journal_id"] = int(loaded.get("next_journal_id", len(self.data["journal"]) + 1))
                except Exception as exc:
                    emit_log(f"[Хранилище] Ошибка чтения JSON, создана чистая база: {exc}")
            if not self.data["people"]:
                self._import_from_backend_sqlite()

    def upgrade_legacy_descriptors(self) -> None:
        """
        Если в базе остались старые записи (v1 64-мерный дескриптор или без дескриптора),
        автоматически пересчитывает новый 200-мерный набор дескрипторов прямо из фото!
        """
        if not CV2_OK or not NP_OK:
            return
        changed = False
        with self.lock:
            for p in self.data["people"]:
                if p.get("desc_ver") == DESCRIPTOR_VERSION and p.get("descriptors"):
                    continue
                photo = str(p.get("photo_path", ""))
                if not photo or not Path(photo).exists():
                    continue
                img = read_bgr_unicode(photo)
                if img is None:
                    continue
                boxes = self.detector.detect(img, sensitive=True)
                crop = img[boxes[0][1] : boxes[0][1] + boxes[0][3], boxes[0][0] : boxes[0][0] + boxes[0][2]] if boxes else img
                descs = compute_enrollment_descriptors(crop)
                if descs:
                    p["descriptors"] = descs
                    p["descriptor"] = descs[0]
                    p["desc_ver"] = DESCRIPTOR_VERSION
                    changed = True
            if changed:
                self._save()
                emit_log("[ML] Эталоны лиц обновлены до точного 200-мерного формата v4.2.")

    def _import_from_backend_sqlite(self) -> None:
        db_path = REPO_ROOT / "backend" / "data" / "faceaccess.db"
        if not db_path.exists():
            return
        try:
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, first_name, last_name, group_name, active, created_at FROM people ORDER BY id DESC"
            ).fetchall()
            for r in rows:
                full_name = f"{r['first_name']} {r['last_name']}".strip()
                self.data["people"].append(
                    {
                        "id": self.data["next_person_id"],
                        "name": full_name or f"Участник #{r['id']}",
                        "group": r["group_name"] or "Общая",
                        "active": bool(r["active"]),
                        "photo_count": 0,
                        "photo_path": "",
                        "added_at": str(r["created_at"] or now_date())[:10],
                        "last_seen": "",
                        "is_inside": False,
                        "last_action": "",
                        "desc_ver": DESCRIPTOR_VERSION,
                        "descriptors": [],
                        "descriptor": [],
                    }
                )
                self.data["next_person_id"] += 1
            conn.close()
            if self.data["people"]:
                self._save()
        except Exception:
            pass

    def _save(self) -> None:
        with self.lock:
            tmp = STORE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, STORE_FILE)

    def public_people(self) -> List[Dict[str, Any]]:
        with self.lock:
            out = []
            for p in self.data["people"]:
                out.append(
                    {
                        "id": int(p["id"]),
                        "name": str(p["name"]),
                        "group": str(p.get("group", "Общая")),
                        "active": bool(p.get("active", True)),
                        "photo_count": int(p.get("photo_count", 0)),
                        "photo_path": str(p.get("photo_path", "")),
                        "added_at": str(p.get("added_at", "")),
                        "last_seen": str(p.get("last_seen", "")),
                        "is_inside": bool(p.get("is_inside", False)),
                        "last_action": str(p.get("last_action", "")),
                    }
                )
            return out

    def public_journal(self, limit: int = 200) -> List[Dict[str, Any]]:
        with self.lock:
            out = []
            for e in self.data["journal"][:limit]:
                item = dict(e)
                item.setdefault("photo_path", "")
                out.append(item)
            return out

    def add_person(
        self,
        name: str,
        group: str,
        photo_path: str = "",
        descriptors: Optional[List[List[float]]] = None,
    ) -> Dict[str, Any]:
        with self.lock:
            pid = int(self.data["next_person_id"])
            self.data["next_person_id"] = pid + 1
            saved_photo = ""
            photo_count = 0
            if photo_path and Path(photo_path).exists():
                ext = Path(photo_path).suffix.lower() or ".jpg"
                dest = PHOTOS_DIR / f"person_{pid}{ext}"
                if Path(photo_path).resolve() != dest.resolve():
                    shutil.copy2(photo_path, dest)
                saved_photo = str(dest)
                photo_count = 1
            descs = descriptors or []
            rec = {
                "id": pid,
                "name": name.strip(),
                "group": group.strip() or "Общая",
                "active": True,
                "photo_count": photo_count,
                "photo_path": saved_photo,
                "added_at": now_date(),
                "last_seen": "",
                "is_inside": False,
                "last_action": "",
                "desc_ver": DESCRIPTOR_VERSION,
                "descriptors": descs,
                "descriptor": descs[0] if descs else [],
            }
            self.data["people"].insert(0, rec)
            self._save()
            return rec

    def delete_person(self, pid: int) -> bool:
        with self.lock:
            before = len(self.data["people"])
            self.data["people"] = [p for p in self.data["people"] if int(p["id"]) != pid]
            changed = len(self.data["people"]) != before
            if changed:
                self._save()
            return changed

    def toggle_person(self, pid: int) -> Optional[bool]:
        with self.lock:
            for p in self.data["people"]:
                if int(p["id"]) == pid:
                    p["active"] = not bool(p.get("active", True))
                    self._save()
                    return bool(p["active"])
            return None

    def inside_count(self) -> int:
        with self.lock:
            return sum(1 for p in self.data["people"] if bool(p.get("is_inside", False)))

    def record_person_pass(self, pid: int, when_str: str) -> str:
        """Переключает присутствие: 1-й проход -> 'Зашёл' (внутри), 2-й -> 'Ушёл' (снаружи)."""
        with self.lock:
            for p in self.data["people"]:
                if int(p["id"]) == pid:
                    currently_inside = bool(p.get("is_inside", False))
                    new_inside = not currently_inside
                    action = "Зашёл" if new_inside else "Ушёл"
                    p["is_inside"] = new_inside
                    p["last_action"] = action
                    p["last_seen"] = when_str
                    self._save()
                    return action
            return "Зашёл"

    def add_journal_entry(
        self,
        name: str,
        group: str,
        status: str,
        confidence_pct: int,
        latency_ms: int,
        camera_id: str = "Главный вход",
        photo_path: str = "",
        snapshot_bgr: Any = None,
        event_time: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self.lock:
            jid = int(self.data["next_journal_id"])
            self.data["next_journal_id"] = jid + 1
            final_photo = photo_path
            if snapshot_bgr is not None and CV2_OK:
                snap_dest = JOURNAL_PHOTOS_DIR / f"evt_{jid}.jpg"
                thumb = cv2.resize(snapshot_bgr, (256, 256), interpolation=cv2.INTER_AREA)
                if save_bgr_unicode(snap_dest, thumb, quality=94):
                    final_photo = str(snap_dest)

            t_now = event_time or now_time()
            d_now = now_date()
            entry = {
                "id": jid,
                "name": name,
                "group": group,
                "date": d_now,
                "time": t_now,
                "status": status,
                "confidence_pct": int(confidence_pct),
                "latency_ms": int(latency_ms),
                "camera_id": camera_id,
                "photo_path": final_photo,
            }
            self.data["journal"].insert(0, entry)
            self.data["journal"] = self.data["journal"][:500]
            self._save()
            return entry

    def match_descriptor(
        self,
        desc: List[float],
        desc_flip: Optional[List[float]],
        threshold_pct: int,
    ) -> Tuple[Optional[Dict[str, Any]], int]:
        threshold = max(0.45, min(0.96, threshold_pct / 100.0))
        best_person = None
        best_score = 0.0
        with self.lock:
            for p in self.data["people"]:
                if not p.get("active", True):
                    continue
                refs: List[List[float]] = []
                if isinstance(p.get("descriptors"), list) and p["descriptors"]:
                    refs = p["descriptors"]
                elif isinstance(p.get("descriptor"), list) and p["descriptor"]:
                    refs = [p["descriptor"]]
                if not refs:
                    continue
                for ref in refs:
                    s1 = cosine_sim(desc, ref)
                    if s1 > best_score:
                        best_score = s1
                        best_person = p
                    if desc_flip is not None:
                        s2 = cosine_sim(desc_flip, ref)
                        if s2 > best_score:
                            best_score = s2
                            best_person = p

        pct = int(round(best_score * 100))
        if best_person is not None and best_score >= threshold:
            return best_person, pct
        return None, pct

    def today_visits_count(self) -> int:
        today = now_date()
        with self.lock:
            return sum(1 for e in self.data["journal"] if e.get("date") == today)

    def export_csv(self, out_path: Path) -> int:
        with self.lock:
            rows = list(self.data["journal"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["ID", "Дата", "Время", "Кто", "Группа / Отдел", "Событие (Вход/Выход)", "Совпадение (%)", "Задержка (мс)", "Где (Камера)", "Фото"])
            for r in rows:
                writer.writerow(
                    [
                        r.get("id", ""),
                        r.get("date", ""),
                        r.get("time", ""),
                        r.get("name", ""),
                        r.get("group", ""),
                        r.get("status", ""),
                        r.get("confidence_pct", 0),
                        r.get("latency_ms", 0),
                        r.get("camera_id", "Главный вход"),
                        r.get("photo_path", ""),
                    ]
                )
        return len(rows)


class CameraEngine:
    """Живой захват веб-камеры OpenCV + детекция лиц + точное распознавание + BMP-кадры для C++ окна."""

    def __init__(self, store: DesktopStore, detector: FaceDetectorHelper) -> None:
        self.store = store
        self.detector = detector
        self.running = False
        self.camera_index = 0
        self.threshold_pct = 68
        self.thread: Optional[threading.Thread] = None
        self.last_raw_frame: Any = None
        self.last_face_box: Optional[Tuple[int, int, int, int]] = None
        self.frame_lock = threading.Lock()
        self.last_logged_at: Dict[str, float] = {}
        self.ping_pong = 0

    def start(self, camera_index: int = 0, threshold_pct: int = 68) -> bool:
        if not CV2_OK:
            emit(
                {
                    "event": "camera_error",
                    "message": "Библиотека OpenCV (cv2) ещё не установлена. Откройте Настройки -> Установить OpenCV.",
                }
            )
            return False
        self.stop()
        self.camera_index = int(camera_index)
        self.threshold_pct = int(threshold_pct)
        self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        return True

    def stop(self) -> None:
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=2.0)
        self.thread = None
        emit({"event": "camera_stopped"})

    def _draw_label(self, img: Any, text: str, x: int, y: int, color_bgr: Tuple[int, int, int]) -> Any:
        fw = img.shape[1] if img is not None else 640
        font_px = max(18, min(32, int(round(fw / 38.0))))
        if PIL_OK and Image is not None:
            try:
                rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
                pil_img = Image.fromarray(rgb)
                draw = ImageDraw.Draw(pil_img)
                font = None
                for fp in (
                    "C:/Windows/Fonts/segoeui.ttf",
                    "C:/Windows/Fonts/arial.ttf",
                    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                ):
                    if Path(fp).exists():
                        font = ImageFont.truetype(fp, font_px)
                        break
                if font is None:
                    font = ImageFont.load_default()
                bbox = draw.textbbox((0, 0), text, font=font)
                pad_x = max(8, font_px // 2)
                pad_y = max(5, font_px // 4)
                tw = bbox[2] - bbox[0] + pad_x * 2
                th = bbox[3] - bbox[1] + pad_y * 2
                top = max(0, y - th - 6)
                col_rgb = (color_bgr[2], color_bgr[1], color_bgr[0])
                draw.rounded_rectangle([x, top, x + tw, top + th], radius=8, fill=col_rgb)
                draw.text((x + pad_x, top + pad_y - 1), text, fill=(255, 255, 255), font=font)
                return cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
            except Exception:
                pass
        safe_txt = text.encode("ascii", "ignore").decode("ascii") or "FaceID"
        cv2.rectangle(img, (x, max(0, y - 30)), (x + 220, max(30, y)), color_bgr, -1)
        cv2.putText(img, safe_txt, (x + 8, max(20, y - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2, cv2.LINE_AA)
        return img

    def _detect_and_recognize(self, frame: Any, force_log: bool = False) -> Tuple[Any, int, str, str, int, int]:
        t0 = time.perf_counter()
        drawn = frame.copy()
        faces = self.detector.detect(frame, sensitive=force_log)

        matched_name = ""
        matched_action = ""
        matched_conf = 0
        best_box: Optional[Tuple[int, int, int, int]] = faces[0] if faces else None
        cam_label = f"Камера #{self.camera_index}"

        # Если нажали «Распознать кадр», а лицо чуть повернуто — используем центральный кроп кадра как запасной
        process_boxes = list(faces)
        if not process_boxes and force_log:
            fh, fw = frame.shape[:2]
            side = int(min(fw, fh) * 0.55)
            bx = (fw - side) // 2
            by = (fh - side) // 2
            process_boxes = [(bx, by, side, side)]

        for (x, y, w, h) in process_boxes:
            crop = frame[y : y + h, x : x + w]
            portrait = make_portrait_crop(frame, (x, y, w, h))
            desc = compute_face_descriptor(crop)
            desc_flip = compute_face_descriptor(cv2.flip(crop, 1)) if CV2_OK else None

            person, conf = (None, 0)
            if desc is not None:
                person, conf = self.store.match_descriptor(desc, desc_flip, self.threshold_pct)

            now_ts = time.time()
            if person is not None:
                matched_name = str(person["name"])
                matched_conf = conf
                action_to_show = str(person.get("last_action", ""))
                is_now_inside = bool(person.get("is_inside", False))

                if force_log or (now_ts - self.last_logged_at.get(matched_name, 0.0) > 12.0):
                    self.last_logged_at[matched_name] = now_ts
                    lat = max(1, int((time.perf_counter() - t0) * 1000))
                    t_now = now_time()
                    action_status = self.store.record_person_pass(int(person["id"]), t_now)
                    action_to_show = action_status
                    is_now_inside = action_status == "Зашёл"
                    entry = self.store.add_journal_entry(
                        name=matched_name,
                        group=str(person.get("group", "Общая")),
                        status=action_status,
                        confidence_pct=conf,
                        latency_ms=lat,
                        camera_id=cam_label,
                        photo_path=str(person.get("photo_path", "")),
                        snapshot_bgr=portrait,
                        event_time=t_now,
                    )
                    emit(
                        {
                            "event": "journal_added",
                            "entry": entry,
                            "today_visits": self.store.today_visits_count(),
                            "inside_count": self.store.inside_count(),
                        }
                    )
                    emit({"event": "people_list", "items": self.store.public_people()})

                matched_action = action_to_show or ("Зашёл" if is_now_inside else "Ушёл")
                if is_now_inside:
                    color = (94, 197, 34)  # BGR green (внутри)
                    label = f"{person['name']} · Внутри ({conf}%)"
                elif action_to_show == "Ушёл":
                    color = (11, 158, 245)  # BGR amber (ушёл)
                    label = f"{person['name']} · Ушёл ({conf}%)"
                else:
                    color = (94, 197, 34)
                    label = f"{person['name']} ({conf}%)"
            else:
                color = (68, 68, 239)  # BGR red
                label = f"Неизвестный ({conf}%)" if conf > 0 else "Неизвестный"
                matched_conf = max(matched_conf, conf)
                if force_log or (len(faces) > 0 and now_ts - self.last_logged_at.get("__unknown__", 0.0) > 20.0):
                    self.last_logged_at["__unknown__"] = now_ts
                    lat = max(1, int((time.perf_counter() - t0) * 1000))
                    entry = self.store.add_journal_entry(
                        name="Неизвестный посетитель",
                        group="Гость",
                        status="Неизвестный",
                        confidence_pct=conf,
                        latency_ms=lat,
                        camera_id=cam_label,
                        snapshot_bgr=portrait,
                    )
                    emit(
                        {
                            "event": "journal_added",
                            "entry": entry,
                            "today_visits": self.store.today_visits_count(),
                            "inside_count": self.store.inside_count(),
                        }
                    )

            box_thick = max(2, int(round(drawn.shape[1] / 420.0)))
            cv2.rectangle(drawn, (int(x), int(y)), (int(x + w), int(y + h)), color, box_thick)
            drawn = self._draw_label(drawn, label, int(x), int(y), color)

        with self.frame_lock:
            self.last_raw_frame = frame.copy()
            self.last_face_box = best_box

        latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
        return drawn, len(faces), matched_name, matched_action, matched_conf, latency_ms

    def _loop(self) -> None:
        backend = cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY
        cap = cv2.VideoCapture(self.camera_index, backend)
        if not cap.isOpened():
            cap = cv2.VideoCapture(self.camera_index)
        if not cap.isOpened():
            self.running = False
            emit(
                {
                    "event": "camera_error",
                    "message": f"Не удалось открыть веб-камеру #{self.camera_index}. Проверьте подключение или смените индекс в Настройках.",
                }
            )
            return

        # Запрашиваем чёткое HD 720p разрешение (на 2K/4K экранах камера не мылится; старые камеры сами опустятся до 640x480)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 640)
        actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 480)
        emit({"event": "camera_started", "camera_index": self.camera_index})
        emit_log(f"[Камера] Веб-камера #{self.camera_index} запущена ({actual_w}x{actual_h}, порог {self.threshold_pct}%).")

        last_emit = 0.0
        while self.running:
            ok, frame = cap.read()
            if not ok or frame is None:
                time.sleep(0.05)
                continue

            now_ts = time.time()
            if now_ts - last_emit < 0.06:
                continue
            last_emit = now_ts

            drawn, faces_n, matched_name, matched_action, conf, latency_ms = self._detect_and_recognize(frame, force_log=False)
            self.ping_pong ^= 1
            bmp_path = FRAME_DIR / f"frame_{self.ping_pong}.bmp"
            if write_bgr_to_bmp(drawn, bmp_path):
                emit(
                    {
                        "event": "frame",
                        "path": str(bmp_path),
                        "faces": faces_n,
                        "matched_name": matched_name,
                        "matched_action": matched_action,
                        "confidence_pct": conf,
                        "latency_ms": latency_ms,
                    }
                )

        cap.release()
        emit_log("[Камера] Поток веб-камеры остановлен.")

    def snap_recognize(self) -> Dict[str, Any]:
        with self.frame_lock:
            frame = None if self.last_raw_frame is None else self.last_raw_frame.copy()
        if frame is None:
            return {"ok": False, "message": "Сначала запустите камеру на вкладке Главная."}
        _, faces_n, matched_name, matched_action, conf, latency_ms = self._detect_and_recognize(frame, force_log=True)
        return {
            "ok": True,
            "faces": faces_n,
            "matched_name": matched_name,
            "matched_action": matched_action,
            "confidence_pct": conf,
            "latency_ms": latency_ms,
        }

    def capture_face_for_enrollment(self, camera_index: int) -> Tuple[str, List[List[float]], str]:
        """Снимает чёткий портрет лица с веб-камеры (с поддержкой русских путей) и строит 4 эталона ML."""
        frame = None
        box: Optional[Tuple[int, int, int, int]] = None
        with self.frame_lock:
            if self.last_raw_frame is not None:
                frame = self.last_raw_frame.copy()
                box = self.last_face_box

        if frame is None:
            if not CV2_OK:
                return "", [], "OpenCV (cv2) не установлен — карточка создана без фото."
            backend = cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY
            cap = cv2.VideoCapture(int(camera_index), backend)
            if not cap.isOpened():
                cap = cv2.VideoCapture(int(camera_index))
            if not cap.isOpened():
                return "", [], f"Камера #{camera_index} недоступна — карточка создана без фото."
            for _ in range(6):
                cap.read()
            ok, shot = cap.read()
            cap.release()
            if not ok or shot is None:
                return "", [], "Не удалось получить кадр с камеры."
            frame = shot

        # Обязательно ищем точный прямоугольник лица на кадре
        boxes = self.detector.detect(frame, sensitive=True)
        if boxes:
            box = boxes[0]

        if box is not None:
            x, y, w, h = box
            face_crop = frame[y : y + h, x : x + w]
            portrait = make_portrait_crop(frame, box)
        else:
            portrait = make_portrait_crop(frame, None)
            face_crop = portrait

        photo_path = PHOTOS_DIR / f"shot_{int(time.time() * 1000)}.jpg"
        saved = save_bgr_unicode(photo_path, portrait, quality=92)
        descs = compute_enrollment_descriptors(face_crop)
        if saved and descs:
            msg = "Фото лица снято с камеры и эталон ML обучен!" if box is not None else "Фото снято (держите лицо ровнее к камере для макс. точности)."
            return str(photo_path), descs, msg
        return (str(photo_path) if saved else ""), descs, "Человек добавлен в базу."

    def extract_from_photo_file(self, photo_path: str) -> Tuple[str, List[List[float]]]:
        img = read_bgr_unicode(photo_path)
        if img is None:
            return photo_path, []
        boxes = self.detector.detect(img, sensitive=True)
        if boxes:
            x, y, w, h = boxes[0]
            face_crop = img[y : y + h, x : x + w]
            portrait = make_portrait_crop(img, boxes[0])
            dest = PHOTOS_DIR / f"import_{int(time.time() * 1000)}.jpg"
            if save_bgr_unicode(dest, portrait, quality=92):
                return str(dest), compute_enrollment_descriptors(face_crop)
            return photo_path, compute_enrollment_descriptors(face_crop)
        return photo_path, compute_enrollment_descriptors(img)


def install_python_deps_async(on_reloaded: Any = None) -> None:
    """Устанавливает готовые бинарные колёса opencv-python, numpy и pillow с живым выводом прогресса."""

    def _run() -> None:
        global cv2, np, CV2_OK, NP_OK, Image, ImageDraw, ImageFont, PIL_OK
        emit({"event": "install_started"})
        emit_log(f"[Установка] Быстрая установка готовых пакетов через {sys.executable}...")
        cmd = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--prefer-binary",
            "--only-binary=:all:",
            "--disable-pip-version-check",
            "--progress-bar",
            "off",
            "opencv-python",
            "numpy",
            "pillow",
        ]
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PIP_PROGRESS_BAR"] = "off"
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                clean = line.strip()
                if clean:
                    emit_log("[pip] " + clean)
            rc = proc.wait()
            if rc != 0:
                emit_log("[Установка] Повтор без строгого фильтра binary-only...")
                fallback_cmd = [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--prefer-binary",
                    "--disable-pip-version-check",
                    "--progress-bar",
                    "off",
                    "opencv-python",
                    "numpy",
                    "pillow",
                ]
                proc2 = subprocess.Popen(
                    fallback_cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                )
                assert proc2.stdout is not None
                for line in proc2.stdout:
                    clean = line.strip()
                    if clean:
                        emit_log("[pip] " + clean)
                rc = proc2.wait()

            if rc == 0:
                importlib.invalidate_caches()
                try:
                    import cv2 as _cv2  # type: ignore
                    import numpy as _np  # type: ignore

                    cv2 = _cv2
                    np = _np
                    CV2_OK = True
                    NP_OK = True
                except Exception:
                    pass
                try:
                    from PIL import Image as _Img, ImageDraw as _Draw, ImageFont as _Font  # type: ignore

                    Image = _Img
                    ImageDraw = _Draw
                    ImageFont = _Font
                    PIL_OK = True
                except Exception:
                    pass
                if callable(on_reloaded):
                    on_reloaded()
                emit_log("[Установка] Готово! OpenCV/NumPy/Pillow активны — можно запускать камеру.")
                emit({"event": "install_done", "ok": True})
            else:
                emit_log(f"[Установка] Ошибка pip (код {rc}).")
                emit({"event": "install_done", "ok": False})
        except Exception as exc:
            emit_log(f"[Установка] Исключение: {exc}")
            emit({"event": "install_done", "ok": False})

    threading.Thread(target=_run, daemon=True).start()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")

    detector = FaceDetectorHelper()
    store = DesktopStore(detector)
    camera = CameraEngine(store, detector)

    def send_status() -> None:
        emit(
            {
                "event": "status",
                "python_exe": sys.executable,
                "python_version": sys.version.split()[0],
                "cv2_ok": CV2_OK,
                "ml_ok": ML_OK,
                "ml_module": ML_MODULE_NAME,
                "camera_running": camera.running,
                "people_count": len(store.public_people()),
                "inside_count": store.inside_count(),
                "today_visits": store.today_visits_count(),
                "journal_count": len(store.public_journal()),
            }
        )

    emit_log(
        f"[ML Worker v4.4] Готов! Python {sys.version.split()[0]} | OpenCV: {'ДА' if CV2_OK else 'НЕТ'} | ML: {ML_MODULE_NAME}"
    )
    send_status()
    emit({"event": "people_list", "items": store.public_people()})
    emit({"event": "journal_list", "items": store.public_journal()})

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue

        cmd = str(req.get("cmd", "")).strip()

        if cmd == "ping" or cmd == "status":
            send_status()

        elif cmd == "list_people":
            emit({"event": "people_list", "items": store.public_people()})

        elif cmd == "list_journal":
            emit({"event": "journal_list", "items": store.public_journal()})

        elif cmd == "set_threshold":
            camera.threshold_pct = max(45, min(96, int(req.get("threshold_pct", 68))))
            emit_log(f"[ML] Порог совпадения изменён на {camera.threshold_pct}%.")

        elif cmd == "add_person":
            name = str(req.get("name", "")).strip()
            group = str(req.get("group", "10 класс")).strip() or "Общая"
            photo_path = str(req.get("photo_path", "")).strip()
            from_camera = bool(req.get("from_camera", False))
            cam_idx = int(req.get("camera_index", 0))

            if not name:
                emit({"event": "toast", "kind": "error", "message": "Введите имя человека."})
                continue

            descs: List[List[float]] = []
            note = "Человек добавлен в базу."
            if from_camera:
                photo_path, descs, note = camera.capture_face_for_enrollment(cam_idx)
            elif photo_path:
                photo_path, descs = camera.extract_from_photo_file(photo_path)
                note = "Человек добавлен с фото (ML обучен)." if descs else "Человек добавлен с фото."

            store.add_person(name=name, group=group, photo_path=photo_path, descriptors=descs)
            emit_log(f"[База] Добавлен: {name} ({group}). {note}")
            emit({"event": "people_list", "items": store.public_people()})
            send_status()
            emit({"event": "toast", "kind": "success", "message": note})

        elif cmd == "delete_person":
            pid = int(req.get("id", 0))
            if store.delete_person(pid):
                emit_log(f"[База] Удалена запись #{pid}.")
                emit({"event": "people_list", "items": store.public_people()})
                send_status()

        elif cmd == "toggle_person":
            pid = int(req.get("id", 0))
            new_state = store.toggle_person(pid)
            if new_state is not None:
                emit_log(f"[База] Запись #{pid}: {'Активен' if new_state else 'Отключён'}.")
                emit({"event": "people_list", "items": store.public_people()})

        elif cmd == "start_camera":
            cam_idx = int(req.get("camera_index", 0))
            thr = int(req.get("threshold_pct", 68))
            camera.start(camera_index=cam_idx, threshold_pct=thr)
            send_status()

        elif cmd == "stop_camera":
            camera.stop()
            send_status()

        elif cmd == "snap_recognize":
            res = camera.snap_recognize()
            if res.get("ok"):
                emit({"event": "journal_list", "items": store.public_journal()})
                emit({"event": "people_list", "items": store.public_people()})
                send_status()
                if res.get("matched_name"):
                    act = str(res.get("matched_action") or "Зашёл")
                    emit(
                        {
                            "event": "toast",
                            "kind": "success" if act == "Зашёл" else "warning",
                            "message": f"{act}: {res['matched_name']} ({res.get('confidence_pct', 0)}%)",
                        }
                    )
                else:
                    emit(
                        {
                            "event": "toast",
                            "kind": "warning",
                            "message": f"Неизвестный ({res.get('confidence_pct', 0)}%) — фото сохранено в Журнал",
                        }
                    )
            else:
                emit({"event": "toast", "kind": "warning", "message": str(res.get("message", "Ошибка кадра"))})

        elif cmd == "export_csv":
            out = str(req.get("out_path", "")).strip()
            target = Path(out) if out else (DATA_DIR / f"journal_{now_date()}.csv")
            count = store.export_csv(target)
            emit_log(f"[Экспорт] Сохранено {count} записей -> {target}")
            emit({"event": "toast", "kind": "success", "message": f"Экспорт готов ({count} зап.): {target.name}"})

        elif cmd == "install_deps":
            def _after_install() -> None:
                detector.reload()
                store.upgrade_legacy_descriptors()
                send_status()

            install_python_deps_async(on_reloaded=_after_install)

        elif cmd == "quit":
            camera.stop()
            break

    camera.stop()


if __name__ == "__main__":
    main()
