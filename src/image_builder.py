"""Build the ad image for one campaign item.

The product image is placed as-is: it is only resized to fit its box (aspect
ratio kept, no cropping, no colour or content changes). Nothing here is
AI-generated. Prices and percentages come from item.pricing (src/rules.py);
no discount math is done in this module.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import arabic_reshaper
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont

from src.loader import CampaignItem

# Layout is defined as fractions of a 1080 x 1080 reference canvas so it
# scales with the width/height set in settings.yaml.
_REF = 1080
_MARGIN = 60


@dataclass(frozen=True)
class Box:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def center(self) -> tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)


@dataclass(frozen=True)
class Layout:
    badge: Box
    product: Box
    name: Box
    prices: Box
    validity: Box
    scale: float


def layout(width: int, height: int) -> Layout:
    sx, sy = width / _REF, height / _REF

    def box(l, t, r, b) -> Box:
        return Box(round(l * sx), round(t * sy), round(r * sx), round(b * sy))

    return Layout(
        badge=box(_MARGIN, 40, _REF - _MARGIN, 150),
        product=box(140, 180, _REF - 140, 720),
        name=box(_MARGIN, 740, _REF - _MARGIN, 830),
        prices=box(_MARGIN, 850, _REF - _MARGIN, 970),
        validity=box(_MARGIN, 985, _REF - _MARGIN, 1040),
        scale=min(sx, sy),
    )


def shape_arabic(text: str) -> str:
    """Join Arabic letters and order the text right-to-left for drawing."""
    return get_display(arabic_reshaper.reshape(text))


def format_price(amount: Decimal) -> str:
    return f"{amount:.2f}"


def format_date(value: date) -> str:
    """DD/MM/YYYY, the usual format in Saudi Arabia."""
    return f"{value.day:02d}/{value.month:02d}/{value.year}"


def resolve_font(value: str, fonts_dir: Path) -> Path:
    if not value:
        raise ValueError("font is not set in settings.yaml (image.font_regular / font_bold)")
    path = Path(value)
    if not path.is_absolute():
        path = fonts_dir / path
    if not path.is_file():
        raise FileNotFoundError(f"font file not found: {path}")
    return path


def fit_product_image(source: Image.Image, box: Box) -> Image.Image:
    """Resize to fit inside the box, keeping the aspect ratio. No cropping."""
    ratio = min(box.width / source.width, box.height / source.height)
    size = (max(1, round(source.width * ratio)), max(1, round(source.height * ratio)))
    return source.resize(size, Image.LANCZOS)


def _font(path: Path, size: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(path), max(8, round(size)))


def _text_width(draw: ImageDraw.ImageDraw, text: str, font) -> int:
    left, _, right, _ = draw.textbbox((0, 0), text, font=font)
    return right - left


def _fit_font(draw, text: str, path: Path, size: float, max_width: int, min_size: float):
    font = _font(path, size)
    while _text_width(draw, text, font) > max_width and size > min_size:
        size -= 2
        font = _font(path, size)
    return font


def _draw_centered(draw, box: Box, text: str, font, fill) -> None:
    draw.text(box.center, text, font=font, fill=fill, anchor="mm")


@dataclass(frozen=True)
class Run:
    """A piece of a line: Arabic runs are shaped, numeric runs are drawn as-is."""

    text: str
    font: ImageFont.FreeTypeFont
    fill: str
    arabic: bool = False

    @property
    def visual(self) -> str:
        return shape_arabic(self.text) if self.arabic else self.text


def _runs_width(draw, runs: list[Run], gap: int) -> int:
    return sum(_text_width(draw, r.visual, r.font) for r in runs) + gap * (len(runs) - 1)


def _draw_runs_rtl(draw, runs: list[Run], center_x: int, y: int, gap: int) -> list[Box]:
    """Draw runs right-to-left (first run on the right), centred on center_x.

    Mixing Arabic and numbers in one string lets the bidi algorithm reorder the
    numbers (e.g. dates, "20%"), so each number is drawn as its own run.
    Returns each run's bounding box, in the same order as `runs`.
    """
    x = center_x + _runs_width(draw, runs, gap) // 2
    boxes = []
    for run in runs:
        text = run.visual
        w = _text_width(draw, text, run.font)
        x -= w
        draw.text((x, y), text, font=run.font, fill=run.fill, anchor="lm")
        left, top, right, bottom = draw.textbbox((x, y), text, font=run.font, anchor="lm")
        boxes.append(Box(left, top, right, bottom))
        x -= gap
    return boxes


def _background(width: int, height: int, cfg: dict[str, Any], templates_dir: Path) -> Image.Image:
    template = cfg.get("template") or ""
    if template:
        path = templates_dir / template
        if not path.is_file():
            raise FileNotFoundError(f"template not found: {path}")
        with Image.open(path) as t:
            return t.convert("RGB").resize((width, height), Image.LANCZOS)
    return Image.new("RGB", (width, height), cfg["colors"]["background"])


def build_ad(
    item: CampaignItem, cfg: dict[str, Any], fonts_dir: Path, templates_dir: Path
) -> Image.Image:
    """Return the ad image for one item. `cfg` is the `image` section of settings.yaml."""
    width, height = int(cfg["width"]), int(cfg["height"])
    colors = cfg["colors"]
    regular = resolve_font(cfg.get("font_regular", ""), fonts_dir)
    bold = resolve_font(cfg.get("font_bold", ""), fonts_dir)
    lay = layout(width, height)
    s = lay.scale

    canvas = _background(width, height, cfg, templates_dir)
    draw = ImageDraw.Draw(canvas)

    # Product image, as-is
    with Image.open(item.image_path) as src:
        product = fit_product_image(src.convert("RGBA"), lay.product)
    px = lay.product.left + (lay.product.width - product.width) // 2
    py = lay.product.top + (lay.product.height - product.height) // 2
    canvas.paste(product, (px, py), product)

    # Discount badge (top right, pill shape): "خصم" then "16%".
    # Uses the effective percent so a cost-floored price is never overstated;
    # with no real discount there is no badge and no struck-through price.
    percent = item.pricing.effective_percent
    if percent > 0:
        badge_font = _font(bold, 56 * s)
        badge_runs = [
            Run("خصم", badge_font, "white", arabic=True),
            Run(f"{percent}%", badge_font, "white"),
        ]
        gap = round(16 * s)
        pad = round(40 * s)
        b = lay.badge
        pill = Box(b.right - _runs_width(draw, badge_runs, gap) - 2 * pad, b.top, b.right, b.bottom)
        draw.rounded_rectangle(
            [pill.left, pill.top, pill.right, pill.bottom], radius=pill.height // 2, fill=colors["accent"]
        )
        _draw_runs_rtl(draw, badge_runs, pill.center[0], pill.center[1], gap)

    # Product name
    name_text = shape_arabic(item.name_ar)
    name_font = _fit_font(draw, name_text, bold, 64 * s, lay.name.width, 32 * s)
    _draw_centered(draw, lay.name, name_text, name_font, colors["text"])

    # Prices, right to left: new price, currency, old price (struck through)
    new_font = _font(bold, 92 * s)
    price_runs = [Run(format_price(item.pricing.final_price), new_font, colors["accent"])]
    currency = cfg.get("currency_label", "")
    if currency:
        price_runs.append(Run(currency, _font(bold, 60 * s), colors["accent"], arabic=True))
    if percent > 0:
        price_runs.append(Run(format_price(item.pricing.original_price), _font(regular, 54 * s), colors["muted"]))
    boxes = _draw_runs_rtl(draw, price_runs, width // 2, lay.prices.center[1], round(28 * s))
    if percent > 0:
        old = boxes[-1]
        strike_y = (old.top + old.bottom) // 2
        draw.line([(old.left, strike_y), (old.right, strike_y)], fill=colors["muted"], width=max(2, round(4 * s)))

    # Validity line (a fact, not a claim): "صالح حتى" then the date
    validity_font = _font(regular, 36 * s)
    _draw_runs_rtl(
        draw,
        [
            Run("صالح حتى", validity_font, colors["muted"], arabic=True),
            Run(format_date(item.expiry_date), validity_font, colors["muted"]),
        ],
        width // 2,
        lay.validity.center[1],
        round(12 * s),
    )

    return canvas


def save_ad(item: CampaignItem, settings: dict[str, Any], root: Path) -> Path:
    """Build and save the ad as <ads_output>/<sku>.png; returns the file path."""
    paths = settings["paths"]
    image = build_ad(
        item,
        settings["image"],
        fonts_dir=root / paths["fonts"],
        templates_dir=root / paths["templates"],
    )
    out_dir = root / paths["ads_output"]
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{item.sku}.png"
    image.save(out, "PNG")
    return out
