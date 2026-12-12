import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image

from src import rules
from src.image_builder import (
    Box,
    build_ad,
    fit_product_image,
    format_date,
    format_price,
    layout,
    resolve_font,
    save_ad,
    shape_arabic,
)
from src.loader import CampaignItem

REGULAR = Path("C:/Windows/Fonts/tahoma.ttf")
BOLD = Path("C:/Windows/Fonts/tahomabd.ttf")
PRODUCT_COLOR = (10, 200, 30)
BACKGROUND = "#FFF8EE"
ACCENT = "#C62828"


@pytest.fixture
def fonts():
    if not (REGULAR.is_file() and BOLD.is_file()):
        pytest.skip("Arabic-capable test fonts not available on this machine")
    return REGULAR, BOLD


def image_cfg(**overrides):
    cfg = {
        "width": 1080,
        "height": 1080,
        "template": "",
        "font_regular": str(REGULAR),
        "font_bold": str(BOLD),
        "colors": {"background": BACKGROUND, "accent": ACCENT, "text": "#1F1F1F", "muted": "#7A7A7A"},
        "currency_label": "ر.س",
    }
    cfg.update(overrides)
    return cfg


def make_item(
    tmp_path: Path, size=(400, 400), name="حليب طازج", price="6.50", cost="4.00"
) -> CampaignItem:
    img_path = tmp_path / "SKU-1.jpg"
    Image.new("RGB", size, PRODUCT_COLOR).save(img_path, "PNG")
    price, cost = Decimal(price), Decimal(cost)
    return CampaignItem(
        sku="SKU-1",
        name_ar=name,
        price=price,
        cost=cost,
        expiry_date=date(2026, 12, 15),
        days_left=3,
        image_path=img_path,
        pricing=rules.final_price(price, 20, cost),
    )


def hex_rgb(value: str) -> tuple[int, int, int]:
    return tuple(int(value[i : i + 2], 16) for i in (1, 3, 5))


def close(a, b, tol=3) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b))


# --- pure helpers ----------------------------------------------------------

def test_format_price():
    assert format_price(Decimal("5.2")) == "5.20"
    assert format_price(Decimal("15")) == "15.00"


def test_format_date_is_day_month_year():
    assert format_date(date(2026, 12, 5)) == "05/12/2026"


def test_shape_arabic_joins_letters():
    shaped = shape_arabic("حليب")
    assert shaped != "حليب"
    assert any(0xFE70 <= ord(c) <= 0xFEFF for c in shaped)  # Arabic presentation forms


def test_layout_scales_with_size():
    small = layout(540, 540)
    full = layout(1080, 1080)
    assert small.product.width * 2 == full.product.width
    assert small.scale == 0.5


@pytest.mark.parametrize(
    "size, expected",
    [
        ((400, 100), (800, 200)),  # wide: limited by box width, upscaled
        ((100, 400), (135, 540)),  # tall: limited by box height
        ((1600, 1080), (800, 540)),  # large: downscaled
    ],
)
def test_fit_product_image_keeps_aspect_ratio(size, expected):
    out = fit_product_image(Image.new("RGB", size), Box(0, 0, 800, 540))
    assert out.size == expected


# --- fonts -----------------------------------------------------------------

def test_resolve_font_relative_name_uses_fonts_dir(tmp_path, fonts):
    shutil.copy(fonts[0], tmp_path / "custom.ttf")
    assert resolve_font("custom.ttf", tmp_path) == tmp_path / "custom.ttf"


def test_resolve_font_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError, match="font"):
        resolve_font("nope.ttf", tmp_path)


def test_resolve_font_empty_setting(tmp_path):
    with pytest.raises(ValueError, match="font"):
        resolve_font("", tmp_path)


# --- build_ad ----------------------------------------------------------------

def test_ad_has_configured_size(tmp_path, fonts):
    ad = build_ad(make_item(tmp_path), image_cfg(width=800, height=800), tmp_path, tmp_path)
    assert ad.size == (800, 800)
    assert ad.mode == "RGB"


def test_product_image_placed_unchanged(tmp_path, fonts):
    ad = build_ad(make_item(tmp_path), image_cfg(), tmp_path, tmp_path)
    center = layout(1080, 1080).product.center
    assert ad.getpixel(center) == PRODUCT_COLOR


def test_wide_product_not_cropped_or_stretched(tmp_path, fonts):
    # 400x100 fits as 800x200 centred in the 800x540 product box
    ad = build_ad(make_item(tmp_path, size=(400, 100)), image_cfg(), tmp_path, tmp_path)
    box = layout(1080, 1080).product
    cx, cy = box.center
    assert ad.getpixel((box.left + 2, cy)) == PRODUCT_COLOR  # full width used
    assert ad.getpixel((box.right - 3, cy)) == PRODUCT_COLOR
    assert close(ad.getpixel((cx, box.top + 5)), hex_rgb(BACKGROUND))  # not stretched vertically


def test_badge_uses_accent_color(tmp_path, fonts):
    ad = build_ad(make_item(tmp_path), image_cfg(), tmp_path, tmp_path)
    badge = layout(1080, 1080).badge
    # just inside the right end of the pill
    assert close(ad.getpixel((badge.right - 30, badge.center[1])), hex_rgb(ACCENT))


def test_no_badge_when_no_real_discount(tmp_path, fonts):
    # cost above price: the final price stays at the original, so no "discount" is shown
    item = make_item(tmp_path, price="10.00", cost="12.00")
    assert item.pricing.effective_percent == 0
    ad = build_ad(item, image_cfg(), tmp_path, tmp_path)
    badge = layout(1080, 1080).badge
    assert close(ad.getpixel((badge.right - 30, badge.center[1])), hex_rgb(BACKGROUND))


def test_long_name_still_renders(tmp_path, fonts):
    long_name = "عصير برتقال طبيعي طازج بدون سكر مضاف عبوة عائلية كبيرة الحجم"
    ad = build_ad(make_item(tmp_path, name=long_name), image_cfg(), tmp_path, tmp_path)
    assert ad.size == (1080, 1080)


def test_template_is_used_as_background(tmp_path, fonts):
    templates = tmp_path / "templates"
    templates.mkdir()
    Image.new("RGB", (1080, 1080), (0, 0, 255)).save(templates / "t.png")
    ad = build_ad(make_item(tmp_path), image_cfg(template="t.png"), tmp_path, templates)
    assert ad.getpixel((3, 3)) == (0, 0, 255)


def test_missing_template_raises(tmp_path, fonts):
    with pytest.raises(FileNotFoundError, match="template"):
        build_ad(make_item(tmp_path), image_cfg(template="missing.png"), tmp_path, tmp_path)


def test_save_ad_writes_png_per_sku(tmp_path, fonts):
    settings = {
        "image": image_cfg(),
        "paths": {"fonts": "fonts", "templates": "templates", "ads_output": "out/ads"},
    }
    out = save_ad(make_item(tmp_path), settings, tmp_path)
    assert out == tmp_path / "out" / "ads" / "SKU-1.png"
    with Image.open(out) as img:
        assert img.format == "PNG"
        assert img.size == (1080, 1080)
