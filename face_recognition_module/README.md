# ML-модуль распознавания лиц (OpenCV + DeepFace)

Автономный Python-модуль — сердце системы распознавания лиц (ступени **OpenCV** и **DeepFace**):

```
[Камера] → [OpenCV] → [DeepFace] → [Flask] → [MySQL] → [Веб-панель]
           ^^^^^^^^^^^^^^^^^^^^^
              этот модуль
```

Работает полностью локально на Python 3.10+, без интернета и API-ключей (после первой загрузки весов DeepFace).

---

## 1. Установка

```bash
# 1. Создайте виртуальное окружение (не отправляйте папку venv/ в чат)
python -m venv venv
source venv/bin/activate      # Linux / macOS
# venv\Scripts\activate       # Windows

# 2. Установите зависимости
pip install -r requirements.txt
```

> При первом вызове `encode_face()` библиотека DeepFace автоматически скачает веса `ArcFace` (~137 МБ) в `~/.deepface/weights/`.

---

## 2. Быстрый старт (4 функции MVP)

```python
from face_recognizer import (
    detect_face,
    encode_face,
    find_person,
    add_person,
    save_database,
    load_database,
)

# 1. Проверка наличия лица и качества кадра
det = detect_face("photos/alex_1.jpg")
print(det.found, det.faces, det.quality)

# 2. Извлечение вектора (эмбеддинга 512-d)
vector = encode_face("photos/alex_1.jpg")
print("Размер вектора:", vector.shape)

# 3. Добавление участников в базу
db = load_database("face_db.json")
add_person("Александр", "photos/alex_1.jpg", db)
add_person("Илья", "photos/ilya_1.jpg", db)
save_database(db, "face_db.json")

# 4. Поиск человека по новому фото
match = find_person("photos/alex_test.jpg", db)
print(match.name, f"{match.confidence * 100:.1f}%", f"{match.elapsed_ms} мс")
```

---

## 3. Обработка ошибок

Модуль безопасно обрабатывает все граничные случаи:
- **Нет лица на фото**: `detect_face` возвращает `found=False`, `find_person` возвращает `matched=False` с понятным `error`.
- **Плохое качество / размытие / темнота**: встроенный фильтр Лапласа (`cv2.Laplacian`) отклоняет смазанные кадры до запуска нейросети.
- **Несколько лиц в кадре**: `add_person` требует одиночный портрет (защита от «загрязнения» базы), а `find_person` по умолчанию берёт крупнейшее лицо на переднем плане.

---

## 4. Тесты и бенчмарк моделей

```bash
# Автотесты модуля
pytest -v

# Сравнение 4 моделей DeepFace на вашей папке с фото
python benchmark_models.py --dataset ./dataset --output MODEL_COMPARISON.md
```

## 5. Что НЕ отправляем в группу

Согласно правилам проекта, в чат и репозиторий отправляются только лёгкие файлы (`face_recognizer.py`, `benchmark_models.py`, `tests/`, `requirements.txt`, `README.md`, `MODEL_COMPARISON.md`). Тяжёлые веса моделей (`~/.deepface`), `venv/`, `__pycache__/` и фото-датасеты > 50 МБ исключены через `.gitignore`.
