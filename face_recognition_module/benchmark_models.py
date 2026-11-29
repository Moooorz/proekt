#!/usr/bin/env python3
"""
DeepFace Model Benchmark Script (Facenet512, VGG-Face, ArcFace, DeepFace)
=========================================================================

Запускает локальный бенчмарк 4 моделей DeepFace на наборе фото и выводит
сводную таблицу (модель, среднее время инференса, точность распознавания)
для выбора оптимальной конфигурации MVP (>90% точность, <2.0 с).

Структура локальной папки dataset/:
    dataset/
      alexander/
        01.jpg   # эталон (добавляется в базу)
        02.jpg   # тест
        03.jpg   # тест
      ilya/
        01.jpg
        02.jpg
      matvey/
        01.jpg
        02.jpg

Запуск:
    python benchmark_models.py --dataset ./dataset --output MODEL_COMPARISON.md
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
from deepface import DeepFace

CANDIDATE_MODELS: List[str] = [
    "Facenet512",
    "VGG-Face",
    "ArcFace",
    "DeepFace",
]

COSINE_THRESHOLDS: Dict[str, float] = {
    "Facenet512": 0.30,
    "VGG-Face": 0.68,
    "ArcFace": 0.68,
    "DeepFace": 0.23,
}

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
MVP_MIN_SUCCESS_RATE = 90.0
MVP_MAX_INFERENCE_SEC = 2.0


@dataclass
class ModelBenchmarkResult:
    model_name: str
    avg_inference_sec: float
    avg_inference_ms: float
    p95_inference_ms: float
    success_rate_pct: float
    matched_count: int
    total_tests: int
    failed_detections: int
    embedding_dim: int
    threshold: float
    meets_mvp: bool


def cosine_distance(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
    denom = float(np.linalg.norm(vec_a) * np.linalg.norm(vec_b))
    if denom == 0.0:
        return 1.0
    similarity = float(np.dot(vec_a, vec_b) / denom)
    return float(max(0.0, min(2.0, 1.0 - similarity)))


def collect_local_dataset(dataset_dir: Path) -> Dict[str, List[Path]]:
    if not dataset_dir.exists() or not dataset_dir.is_dir():
        raise FileNotFoundError(f"Папка с датасетом не найдена: {dataset_dir}")

    people: Dict[str, List[Path]] = {}
    for subdir in sorted(dataset_dir.iterdir()):
        if not subdir.is_dir() or subdir.name.startswith("."):
            continue
        images = [
            p for p in sorted(subdir.iterdir())
            if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
        ]
        if len(images) >= 2:
            people[subdir.name] = images
        elif len(images) == 1:
            print(f"[warn] Пропуск '{subdir.name}': нужно минимум 2 фото (эталон + тест).")

    if not people:
        raise RuntimeError(
            f"Не найдены подпапки с >= 2 изображениями в '{dataset_dir}'."
        )
    return people


def extract_embedding(
    image_path: Path,
    model_name: str,
    detector_backend: str,
) -> Optional[np.ndarray]:
    bgr = cv2.imread(str(image_path))
    if bgr is None:
        return None
    try:
        reps = DeepFace.represent(
            img_path=bgr,
            model_name=model_name,
            detector_backend=detector_backend,
            enforce_detection=True,
        )
    except ValueError:
        return None

    if not reps:
        return None

    vec = np.asarray(reps[0]["embedding"], dtype=np.float32)
    norm = float(np.linalg.norm(vec))
    return (vec / norm) if norm > 0 else vec


def benchmark_single_model(
    model_name: str,
    people_images: Dict[str, List[Path]],
    detector_backend: str,
    refs_per_person: int = 1,
) -> ModelBenchmarkResult:
    threshold = COSINE_THRESHOLDS.get(model_name, 0.68)
    print(f"\n>>> Бенчмарк модели: {model_name} (detector={detector_backend}, threshold={threshold})")

    # Прогрев весов, чтобы первичная загрузка TensorFlow не искажала среднее время
    first_person = next(iter(people_images))
    _ = extract_embedding(people_images[first_person][0], model_name, detector_backend)

    database: Dict[str, List[np.ndarray]] = {}
    test_pairs: List[Tuple[str, Path]] = []
    embedding_dim = 0

    for person_name, paths in people_images.items():
        for ref in paths[:refs_per_person]:
            vec = extract_embedding(ref, model_name, detector_backend)
            if vec is not None:
                embedding_dim = int(vec.shape[0])
                database.setdefault(person_name, []).append(vec)
        for test_img in paths[refs_per_person:]:
            test_pairs.append((person_name, test_img))

    latencies_ms: List[float] = []
    matched_count = 0
    failed_detections = 0

    for expected_person, img_path in test_pairs:
        t0 = time.perf_counter()
        query_vec = extract_embedding(img_path, model_name, detector_backend)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

        if query_vec is None:
            failed_detections += 1
            continue

        best_person: Optional[str] = None
        best_dist = float("inf")
        for candidate_name, ref_vecs in database.items():
            for ref_vec in ref_vecs:
                dist = cosine_distance(query_vec, ref_vec)
                if dist < best_dist:
                    best_dist = dist
                    best_person = candidate_name

        if best_person == expected_person and best_dist <= threshold:
            matched_count += 1

    total_tests = len(test_pairs)
    avg_ms = statistics.mean(latencies_ms) if latencies_ms else 0.0
    sorted_lat = sorted(latencies_ms)
    p95_ms = sorted_lat[min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))] if sorted_lat else 0.0
    avg_sec = avg_ms / 1000.0
    success_rate = (matched_count / total_tests * 100.0) if total_tests > 0 else 0.0
    meets_mvp = (success_rate > MVP_MIN_SUCCESS_RATE) and (avg_sec < MVP_MAX_INFERENCE_SEC)

    return ModelBenchmarkResult(
        model_name=model_name,
        avg_inference_sec=round(avg_sec, 3),
        avg_inference_ms=round(avg_ms, 1),
        p95_inference_ms=round(p95_ms, 1),
        success_rate_pct=round(success_rate, 1),
        matched_count=matched_count,
        total_tests=total_tests,
        failed_detections=failed_detections,
        embedding_dim=embedding_dim,
        threshold=threshold,
        meets_mvp=meets_mvp,
    )


def select_optimal_model(results: List[ModelBenchmarkResult]) -> Optional[ModelBenchmarkResult]:
    passing = [r for r in results if r.meets_mvp]
    pool = passing if passing else results
    if not pool:
        return None
    return max(pool, key=lambda r: r.success_rate_pct - (r.avg_inference_sec * 3.0))


def format_console_table(results: List[ModelBenchmarkResult], winner: Optional[ModelBenchmarkResult]) -> str:
    headers = ["Model", "Avg Time (s)", "Avg Time (ms)", "Success Rate", "Matched", "Vector", "MVP Ready"]
    rows = []
    for r in results:
        tag = "YES (Optimal)" if winner and r.model_name == winner.model_name else ("YES" if r.meets_mvp else "NO")
        rows.append([
            r.model_name,
            f"{r.avg_inference_sec:.3f} s",
            f"{r.avg_inference_ms:.1f} ms",
            f"{r.success_rate_pct:.1f}%",
            f"{r.matched_count}/{r.total_tests}",
            f"{r.embedding_dim}-d",
            tag,
        ])

    widths = [max(len(headers[i]), *(len(row[i]) for row in rows)) for i in range(len(headers))]
    fmt = lambda cols: "| " + " | ".join(cols[i].ljust(widths[i]) for i in range(len(cols))) + " |"
    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    lines = ["", sep, fmt(headers), sep, *(fmt(row) for row in rows), sep]
    if winner:
        lines.append(f"Optimal MVP: {winner.model_name} ({winner.success_rate_pct:.1f}%, {winner.avg_inference_sec:.3f}s)")
    return "\n".join(lines)


def format_markdown_report(results: List[ModelBenchmarkResult], winner: Optional[ModelBenchmarkResult]) -> str:
    lines = [
        "# Сравнение моделей DeepFace",
        "",
        "| Модель | Среднее время | Точность | Успешно | Вектор | Порог | Критерии MVP |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for r in results:
        status = "Оптимальная" if winner and r.model_name == winner.model_name else ("Да" if r.meets_mvp else "Нет")
        lines.append(
            f"| **{r.model_name}** | {r.avg_inference_sec:.3f} с ({r.avg_inference_ms:.0f} мс) "
            f"| {r.success_rate_pct:.1f}% | {r.matched_count}/{r.total_tests} "
            f"| {r.embedding_dim}-d | {r.threshold:.2f} | {status} |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Бенчмарк моделей DeepFace на локальных фото.")
    parser.add_argument("--dataset", type=Path, default=Path("dataset"))
    parser.add_argument("--detector", type=str, default="opencv")
    parser.add_argument("--refs-per-person", type=int, default=1)
    parser.add_argument("--output", type=Path, default=Path("MODEL_COMPARISON.md"))
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()

    try:
        people_images = collect_local_dataset(args.dataset)
    except Exception as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1

    results = [
        benchmark_single_model(m, people_images, args.detector, args.refs_per_person)
        for m in CANDIDATE_MODELS
    ]
    winner = select_optimal_model(results)
    print(format_console_table(results, winner))
    args.output.write_text(format_markdown_report(results, winner), encoding="utf-8")
    if args.json_out:
        args.json_out.write_text(json.dumps([asdict(r) for r in results], indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
