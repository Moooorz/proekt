"""Иконки Cerberus из логотипа (три wireframe-головы, синий неон). Нужен Pillow."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend" / "assets" / "cerberus-logo.jpg"


def main() -> None:
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        print("Pillow не установлен: оставлены готовые иконки из репозитория.")
        return
    img = Image.open(SRC).convert("RGBA").resize((1024, 1024), Image.LANCZOS)
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((3, 3, 1020, 1020), radius=232, fill=255)
    img.putalpha(mask)
    sizes = [(s, s) for s in (16, 24, 32, 48, 64, 128, 256)]
    assets = ROOT / "cpp_app" / "assets"
    targets = [assets / "faceaccess.ico", assets / "cerberus.ico", ROOT / "frontend" / "favicon.ico"]
    if len(sys.argv) > 1:
        targets.append(Path(sys.argv[1]))
    for t in targets:
        img.save(t, format="ICO", sizes=sizes)
    for t, s in ((assets / "cerberus.png", 256), (ROOT / "frontend" / "favicon.png", 192),
                 (ROOT / "frontend" / "assets" / "cerberus.png", 512)):
        img.resize((s, s), Image.LANCZOS).save(t)
    print("OK: иконки созданы")


if __name__ == "__main__":
    main()
