"""Create clearly labeled PLACEHOLDER product images for development.

These are not product photos. Replace every file with the real product photo
before running any real campaign. Paths come from settings.yaml.

Usage:
    .venv\\Scripts\\python scripts\\make_placeholder_images.py [--font PATH] [--overwrite]
"""

import argparse
import csv
import sys
from pathlib import Path

import arabic_reshaper
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config import load_settings  # noqa: E402

SIZE = 800
PALETTE = ["#4E79A7", "#59A14F", "#B07AA1", "#F28E2B", "#76B7B2", "#9C755F", "#E15759", "#EDC948"]
LABEL = "صورة مؤقتة للاختبار"


def ar(text: str) -> str:
    """Shape and reorder Arabic so Pillow draws it correctly."""
    return get_display(arabic_reshaper.reshape(text))


def draw_centered(draw: ImageDraw.ImageDraw, y: int, text: str, font, fill) -> None:
    left, _, right, _ = draw.textbbox((0, 0), text, font=font)
    draw.text(((SIZE - (right - left)) / 2, y), text, font=font, fill=fill)


def make_image(sku: str, name_ar: str, color: str, font_path: str) -> Image.Image:
    img = Image.new("RGB", (SIZE, SIZE), color)
    draw = ImageDraw.Draw(img)
    big = ImageFont.truetype(font_path, 72)
    mid = ImageFont.truetype(font_path, 48)
    small = ImageFont.truetype(font_path, 36)

    draw.rectangle([20, 20, SIZE - 20, SIZE - 20], outline="white", width=6)
    draw_centered(draw, 280, ar(name_ar), big, "white")
    draw_centered(draw, 400, sku, mid, "white")
    draw.rectangle([0, SIZE - 120, SIZE, SIZE], fill="#222222")
    draw_centered(draw, SIZE - 95, ar(LABEL) + "  PLACEHOLDER", small, "#FFD24D")
    return img


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", default="C:/Windows/Fonts/tahoma.ttf",
                        help="TTF font that supports Arabic")
    parser.add_argument("--overwrite", action="store_true",
                        help="replace existing images (off by default to protect real photos)")
    args = parser.parse_args()

    settings = load_settings(ROOT / "settings.yaml")
    csv_path = ROOT / settings["paths"]["input_csv"]
    out_dir = ROOT / settings["paths"]["product_images"]
    out_dir.mkdir(parents=True, exist_ok=True)

    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if (r.get("sku") or "").strip()]

    for i, row in enumerate(rows):
        sku = row["sku"].strip()
        target = out_dir / f"{sku}.jpg"
        if target.exists() and not args.overwrite:
            print(f"skip (exists): {target.name}")
            continue
        img = make_image(sku, row["name_ar"].strip(), PALETTE[i % len(PALETTE)], args.font)
        img.save(target, "JPEG", quality=90)
        print(f"created: {target.name}")


if __name__ == "__main__":
    main()
