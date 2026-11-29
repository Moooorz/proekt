"""
Тесты для модуля face_recognizer.py.
Запуск: pytest -v
"""

from __future__ import annotations

import numpy as np
import pytest

import face_recognizer as fr


def _make_blank_frame(color: int = 180) -> np.ndarray:
    """Пустой кадр без лица (имитация пустой комнаты/стены)."""
    return np.full((320, 320, 3), color, dtype=np.uint8)


def _make_dark_frame() -> np.ndarray:
    """Очень тёмный кадр для проверки фильтра яркости."""
    return np.full((320, 320, 3), 10, dtype=np.uint8)


def test_detect_face_on_empty_frame_returns_false():
    frame = _make_blank_frame()
    result = fr.detect_face(frame)
    assert result.found is False
    assert result.faces == []
    assert result.status == "no_face"


def test_quality_check_rejects_blurry_and_dark_frames():
    blank = _make_blank_frame()
    q_blur = fr._check_quality(blank)
    assert q_blur.passed is False
    assert "Размытое" in q_blur.reason

    dark = _make_dark_frame()
    q_dark = fr._check_quality(dark)
    assert q_dark.passed is False


def test_encode_face_raises_when_no_face():
    frame = _make_blank_frame()
    with pytest.raises(fr.NoFaceDetectedError):
        fr.encode_face(frame)


def test_find_person_handles_empty_database():
    frame = _make_blank_frame()
    result = fr.find_person(frame, database={})
    assert result.matched is False
    assert result.name is None
    assert result.error is not None


def test_cosine_distance_matching_logic(monkeypatch):
    """Проверяем сопоставление векторов в find_person без скачивания весов."""
    vec_alex = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    vec_ilya = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)
    query_alex = np.array([0.98, 0.15, 0.0, 0.0], dtype=np.float32)
    query_alex /= np.linalg.norm(query_alex)

    db = {
        "Александр": [vec_alex.tolist()],
        "Илья": [vec_ilya.tolist()],
    }

    monkeypatch.setattr(fr, "encode_face", lambda *args, **kwargs: query_alex)
    match = fr.find_person(_make_blank_frame(), db, model_name="ArcFace")

    assert match.matched is True
    assert match.name == "Александр"
    assert match.confidence > 0.95
    assert match.elapsed_ms < 2000


def test_add_person_validates_short_name():
    with pytest.raises(ValueError):
        fr.add_person(" ", _make_blank_frame(), {})


def test_save_and_load_database_roundtrip(tmp_path):
    db_file = tmp_path / "face_db.json"
    sample_db = {"Матвей": [[0.1, 0.2, 0.3, 0.4]]}
    fr.save_database(sample_db, db_file)
    loaded = fr.load_database(db_file)
    assert loaded == sample_db
