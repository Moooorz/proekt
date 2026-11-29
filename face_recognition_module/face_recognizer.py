"""
ML-модуль распознавания лиц (OpenCV + DeepFace).

Конвейер проекта:
    [Камера] -> [OpenCV] -> [DeepFace] -> [Flask] -> [MySQL] -> [Веб-панель]
                ^^^^^^^^^^^^^^^^^^^^^^
                Зона ответственности этого модуля

Основные функции MVP:
    1. detect_face(image)              -> (found, boxes, quality)
    2. encode_face(image)              -> np.ndarray (вектор-эмбеддинг)
    3. find_person(image, database)    -> MatchResult (имя, уверенность, дистанция)
    4. add_person(name, image, db)     -> обновлённая база данных

Работает полностью локально (Python 3.10+), без облачных API и ключей.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import cv2
import numpy as np
from deepface import DeepFace
from PIL import Image

# Конфигурация по умолчанию по итогам бенчмарка моделей DeepFace
DEFAULT_MODEL = "ArcFace"
DEFAULT_DETECTOR = "opencv"

# Откалиброванные косинусные пороги для моделей DeepFace
MODEL_THRESHOLDS: Dict[str, float] = {
    "ArcFace": 0.68,
    "Facenet512": 0.30,
    "VGG-Face": 0.68,
    "DeepFace": 0.23,
}

# Пороги контроля качества входного кадра
MIN_LAPLACIAN_VARIANCE = 42.0   # Ниже этого значения кадр считается размытым
MIN_BRIGHTNESS = 38.0           # Ниже этого значения кадр слишком тёмный
MIN_FACE_SIZE_PX = 48           # Минимальный размер лица (ширина/высота)

ImageInput = Union[str, Path, np.ndarray, Image.Image]
FaceDatabase = Dict[str, List[List[float]]]


class FaceRecognitionError(Exception):
    """Базовое исключение модуля распознавания лиц."""


class NoFaceDetectedError(FaceRecognitionError):
    """На изображении не найдено ни одного лица."""


class MultipleFacesError(FaceRecognitionError):
    """На изображении найдено более одного лица в строгом режиме."""


class LowImageQualityError(FaceRecognitionError):
    """Изображение слишком размытое или тёмное для надёжного эмбеддинга."""


@dataclass
class FaceBox:
    x: int
    y: int
    w: int
    h: int
    confidence: float = 1.0


@dataclass
class QualityMetrics:
    laplacian_variance: float
    brightness: float
    passed: bool
    reason: str


@dataclass
class DetectionOutput:
    found: bool
    faces: List[FaceBox]
    quality: QualityMetrics
    elapsed_ms: float
    status: str  # "ok" | "no_face" | "multiple_faces" | "low_quality"


@dataclass
class MatchResult:
    matched: bool
    name: Optional[str]
    confidence: float        # 0.0 .. 1.0 (удобно отображать в процентах)
    distance: Optional[float]
    threshold: float
    model: str
    elapsed_ms: float
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _load_bgr_image(image: ImageInput) -> np.ndarray:
    """Приводит путь, PIL.Image или numpy-массив к OpenCV BGR uint8."""
    if isinstance(image, (str, Path)):
        path = Path(image)
        if not path.exists():
            raise FileNotFoundError(f"Файл изображения не найден: {path}")
        bgr = cv2.imread(str(path))
        if bgr is None:
            raise ValueError(f"Не удалось декодировать изображение: {path}")
        return bgr

    if isinstance(image, Image.Image):
        rgb = np.array(image.convert("RGB"))
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)

    if isinstance(image, np.ndarray):
        if image.ndim == 2:
            return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        if image.ndim == 3 and image.shape[2] == 4:
            return cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
        if image.ndim == 3 and image.shape[2] == 3:
            return image.copy()

    raise TypeError("Ожидается путь к файлу, PIL.Image или OpenCV numpy.ndarray.")


def _check_quality(bgr: np.ndarray) -> QualityMetrics:
    """Оценка резкости (дисперсия Лапласиана) и средней яркости кадра."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    brightness = float(np.mean(gray))

    if lap_var < MIN_LAPLACIAN_VARIANCE:
        return QualityMetrics(
            laplacian_variance=round(lap_var, 2),
            brightness=round(brightness, 2),
            passed=False,
            reason=f"Размытое фото (Laplacian={lap_var:.1f} < {MIN_LAPLACIAN_VARIANCE})",
        )
    if brightness < MIN_BRIGHTNESS:
        return QualityMetrics(
            laplacian_variance=round(lap_var, 2),
            brightness=round(brightness, 2),
            passed=False,
            reason=f"Недостаточное освещение (brightness={brightness:.1f} < {MIN_BRIGHTNESS})",
        )

    return QualityMetrics(
        laplacian_variance=round(lap_var, 2),
        brightness=round(brightness, 2),
        passed=True,
        reason="Качество в норме",
    )


def _cosine_distance(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
    """Косинусное расстояние (0.0 — идентичны, 1.0 — ортогональны)."""
    denom = float(np.linalg.norm(vec_a) * np.linalg.norm(vec_b))
    if denom == 0.0:
        return 1.0
    similarity = float(np.dot(vec_a, vec_b) / denom)
    return float(max(0.0, min(2.0, 1.0 - similarity)))


def detect_face(
    image: ImageInput,
    min_size: int = MIN_FACE_SIZE_PX,
) -> DetectionOutput:
    """
    1. Есть ли лицо на фото? Возвращает флаг наличия, координаты и оценку качества.

    Использует каскад Хаара OpenCV для быстрой локальной детекции прямоугольников (x, y, w, h).
    """
    t0 = time.perf_counter()
    bgr = _load_bgr_image(image)
    quality = _check_quality(bgr)

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    gray_eq = cv2.equalizeHist(gray)

    cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    detector = cv2.CascadeClassifier(cascade_path)
    raw_boxes = detector.detectMultiScale(
        gray_eq,
        scaleFactor=1.1,
        minNeighbors=5,
        minSize=(min_size, min_size),
    )

    faces = [
        FaceBox(x=int(x), y=int(y), w=int(w), h=int(h), confidence=0.98)
        for (x, y, w, h) in raw_boxes
    ]
    # Сортируем от самого крупного лица к меньшему
    faces.sort(key=lambda b: b.w * b.h, reverse=True)

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

    if len(faces) == 0:
        status = "no_face"
    elif not quality.passed:
        status = "low_quality"
    elif len(faces) > 1:
        status = "multiple_faces"
    else:
        status = "ok"

    return DetectionOutput(
        found=len(faces) > 0,
        faces=faces,
        quality=quality,
        elapsed_ms=elapsed_ms,
        status=status,
    )


def encode_face(
    image: ImageInput,
    model_name: str = DEFAULT_MODEL,
    detector_backend: str = DEFAULT_DETECTOR,
    allow_multiple: bool = False,
    enforce_quality: bool = True,
) -> np.ndarray:
    """
    2. Превращает лицо на изображении в L2-нормализованный вектор-эмбеддинг (DeepFace).

    Обрабатывает ошибки:
    - нет лица -> NoFaceDetectedError
    - размытый / тёмный кадр -> LowImageQualityError
    - несколько лиц (если allow_multiple=False) -> MultipleFacesError
    """
    bgr = _load_bgr_image(image)
    detection = detect_face(bgr)

    if not detection.found:
        raise NoFaceDetectedError("На фото не найдено ни одного лица.")

    if enforce_quality and not detection.quality.passed:
        raise LowImageQualityError(detection.quality.reason)

    if len(detection.faces) > 1 and not allow_multiple:
        raise MultipleFacesError(
            f"Найдено несколько лиц ({len(detection.faces)}). "
            "Используйте одиночный портрет или передайте allow_multiple=True."
        )

    # Вырезаем крупнейшее лицо с небольшим отступом (15%) для выравнивания в DeepFace
    box = detection.faces[0]
    h_img, w_img = bgr.shape[:2]
    pad_x = int(box.w * 0.15)
    pad_y = int(box.h * 0.15)
    x1 = max(0, box.x - pad_x)
    y1 = max(0, box.y - pad_y)
    x2 = min(w_img, box.x + box.w + pad_x)
    y2 = min(h_img, box.y + box.h + pad_y)
    crop = bgr[y1:y2, x1:x2]

    reps = DeepFace.represent(
        img_path=crop,
        model_name=model_name,
        detector_backend=detector_backend,
        enforce_detection=False,
    )
    if not reps:
        raise NoFaceDetectedError("DeepFace не смог извлечь эмбеддинг.")

    vector = np.asarray(reps[0]["embedding"], dtype=np.float32)
    norm = float(np.linalg.norm(vector))
    if norm > 0:
        vector = vector / norm
    return vector


def find_person(
    image: ImageInput,
    database: FaceDatabase,
    model_name: str = DEFAULT_MODEL,
    threshold: Optional[float] = None,
    allow_multiple: bool = True,
) -> MatchResult:
    """
    3. Находит человека в базе эмбеддингов. Возвращает имя, уверенность и косинусную дистанцию.
    """
    t0 = time.perf_counter()
    active_threshold = threshold if threshold is not None else MODEL_THRESHOLDS.get(model_name, 0.68)

    if not database:
        return MatchResult(
            matched=False,
            name=None,
            confidence=0.0,
            distance=None,
            threshold=active_threshold,
            model=model_name,
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
            error="База данных пуста. Сначала добавьте людей через add_person().",
        )

    try:
        query_vec = encode_face(
            image,
            model_name=model_name,
            allow_multiple=allow_multiple,
            enforce_quality=True,
        )
    except FaceRecognitionError as exc:
        return MatchResult(
            matched=False,
            name=None,
            confidence=0.0,
            distance=None,
            threshold=active_threshold,
            model=model_name,
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
            error=str(exc),
        )

    best_name: Optional[str] = None
    best_distance = float("inf")

    for person_name, embeddings in database.items():
        for ref_list in embeddings:
            ref_vec = np.asarray(ref_list, dtype=np.float32)
            dist = _cosine_distance(query_vec, ref_vec)
            if dist < best_distance:
                best_distance = dist
                best_name = person_name

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    matched = best_name is not None and best_distance <= active_threshold
    confidence = round(max(0.0, min(1.0, 1.0 - best_distance)), 4)

    return MatchResult(
        matched=matched,
        name=best_name if matched else None,
        confidence=confidence,
        distance=round(best_distance, 4),
        threshold=active_threshold,
        model=model_name,
        elapsed_ms=elapsed_ms,
    )


def add_person(
    name: str,
    image: ImageInput,
    database: FaceDatabase,
    model_name: str = DEFAULT_MODEL,
) -> FaceDatabase:
    """
    4. Добавляет нового человека (или дополнительный эталонный снимок) в базу эмбеддингов.
    """
    clean_name = name.strip()
    if len(clean_name) < 2:
        raise ValueError("Имя должно содержать минимум 2 символа.")

    embedding = encode_face(
        image,
        model_name=model_name,
        allow_multiple=False,
        enforce_quality=True,
    )
    database.setdefault(clean_name, []).append(embedding.tolist())
    return database


def save_database(database: FaceDatabase, path: Union[str, Path] = "face_db.json") -> None:
    """Сохраняет базу эмбеддингов на диск в компактный JSON (без хранения исходных фото)."""
    Path(path).write_text(
        json.dumps(database, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_database(path: Union[str, Path] = "face_db.json") -> FaceDatabase:
    """Загружает базу эмбеддингов с диска."""
    file_path = Path(path)
    if not file_path.exists():
        return {}
    return json.loads(file_path.read_text(encoding="utf-8"))
