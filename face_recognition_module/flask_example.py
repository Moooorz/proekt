"""
Пример интеграции face_recognizer.py в Flask-бэкенд.
Показывает, как команда подключает ступень [DeepFace] -> [Flask].
"""

from __future__ import annotations

import cv2
import numpy as np
from flask import Flask, jsonify, request

from face_recognizer import (
    FaceRecognitionError,
    add_person,
    find_person,
    load_database,
    save_database,
)

app = Flask(__name__)
DB_PATH = "face_db.json"
database = load_database(DB_PATH)


def _decode_upload(file_storage) -> np.ndarray:
    raw_bytes = np.frombuffer(file_storage.read(), np.uint8)
    image = cv2.imdecode(raw_bytes, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Не удалось прочитать изображение из запроса.")
    return image


@app.post("/api/recognize")
def api_recognize():
    if "image" not in request.files:
        return jsonify({"error": "Передайте файл в поле 'image'"}), 400
    try:
        frame = _decode_upload(request.files["image"])
        result = find_person(frame, database)
        return jsonify(result.to_dict()), 200
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/enroll")
def api_enroll():
    name = request.form.get("name", "").strip()
    if not name or "image" not in request.files:
        return jsonify({"error": "Нужны поля 'name' и 'image'"}), 400
    try:
        frame = _decode_upload(request.files["image"])
        add_person(name, frame, database)
        save_database(database, DB_PATH)
        return jsonify({"status": "ok", "name": name, "total_people": len(database)}), 201
    except FaceRecognitionError as exc:
        return jsonify({"error": str(exc)}), 422


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
