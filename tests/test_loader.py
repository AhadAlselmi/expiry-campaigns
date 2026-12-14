from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from src import loader
from src.config import load_settings, today_in
from src.loader import CsvFormatError, load_products, write_error_report

TODAY = date(2026, 12, 12)
SAMPLE_CSV = Path(__file__).resolve().parent.parent / "data" / "sample_products.csv"
HEADER = "sku,name_ar,price,cost,expiry_date\n"


def make_csv(tmp_path: Path, body: str, header: str = HEADER) -> Path:
    path = tmp_path / "products.csv"
    path.write_text(header + body, encoding="utf-8")
    return path


def make_images(tmp_path: Path, *skus: str) -> Path:
    images = tmp_path / "images"
    images.mkdir(exist_ok=True)
    for sku in skus:
        (images / f"{sku}.jpg").write_bytes(b"fake")
    return images


def reasons(result) -> dict[str, str]:
    return {e.sku: e.reason for e in result.errors}


# --- campaign items --------------------------------------------------------

def test_campaign_item_is_priced_through_rules(tmp_path):
    csv_path = make_csv(tmp_path, "SKU-1,حليب,6.50,4.00,2026-12-15\n")
    result = load_products(csv_path, make_images(tmp_path, "SKU-1"), TODAY)

    assert result.errors == [] and result.skipped == []
    item = result.items[0]
    assert item.sku == "SKU-1"
    assert item.name_ar == "حليب"
    assert item.days_left == 3
    assert item.pricing.discount_percent == 20
    assert item.pricing.final_price == Decimal("5.20")
    assert item.image_path.name == "SKU-1.jpg"


def test_empty_cost_becomes_none(tmp_path):
    csv_path = make_csv(tmp_path, "SKU-1,عصير,9.00,,2026-12-14\n")
    item = load_products(csv_path, make_images(tmp_path, "SKU-1"), TODAY).items[0]
    assert item.cost is None
    assert item.pricing.final_price == Decimal("6.30")


def test_cost_column_is_optional(tmp_path):
    csv_path = make_csv(
        tmp_path, "SKU-1,عصير,9.00,2026-12-14\n", header="sku,name_ar,price,expiry_date\n"
    )
    result = load_products(csv_path, make_images(tmp_path, "SKU-1"), TODAY)
    assert result.items[0].cost is None


def test_cost_floor_is_flagged(tmp_path):
    csv_path = make_csv(tmp_path, "SKU-1,جبنة,18.00,15.00,2026-12-13\n")
    item = load_products(csv_path, make_images(tmp_path, "SKU-1"), TODAY).items[0]
    assert item.pricing.final_price == Decimal("15.00")
    assert item.pricing.cost_floor_applied is True


# --- skipped and errors ----------------------------------------------------

def test_more_than_three_days_is_skipped_not_error(tmp_path):
    csv_path = make_csv(tmp_path, "SKU-1,تمر,30,20,2026-12-16\n")
    result = load_products(csv_path, make_images(tmp_path, "SKU-1"), TODAY)
    assert result.items == [] and result.errors == []
    assert result.skipped[0].days_left == 4


@pytest.mark.parametrize("expiry", ["2026-12-12", "2026-12-01"])
def test_zero_or_negative_days_is_error(tmp_path, expiry):
    csv_path = make_csv(tmp_path, f"SKU-1,قشطة,7.50,5,{expiry}\n")
    result = load_products(csv_path, make_images(tmp_path, "SKU-1"), TODAY)
    assert result.items == []
    assert reasons(result) == {"SKU-1": loader.EXPIRED}


def test_missing_image_is_error_and_not_processed(tmp_path):
    csv_path = make_csv(tmp_path, "SKU-1,زبدة,12,,2026-12-13\n")
    result = load_products(csv_path, make_images(tmp_path), TODAY)
    assert result.items == []
    assert reasons(result) == {"SKU-1": loader.MISSING_IMAGE}


def test_image_only_checked_for_campaign_products(tmp_path):
    csv_path = make_csv(tmp_path, "SKU-1,تمر,30,20,2026-12-20\n")
    result = load_products(csv_path, make_images(tmp_path), TODAY)
    assert result.errors == []
    assert len(result.skipped) == 1


@pytest.mark.parametrize(
    "row, reason",
    [
        (",حليب,6.5,4,2026-12-15", loader.MISSING_SKU),
        ("SKU-1,,6.5,4,2026-12-15", loader.MISSING_NAME),
        ("SKU-1,حليب,abc,4,2026-12-15", loader.INVALID_PRICE),
        ("SKU-1,حليب,0,4,2026-12-15", loader.INVALID_PRICE),
        ("SKU-1,حليب,NaN,4,2026-12-15", loader.INVALID_PRICE),
        ("SKU-1,حليب,6.5,-1,2026-12-15", loader.INVALID_COST),
        ("SKU-1,حليب,6.5,x,2026-12-15", loader.INVALID_COST),
        ("SKU-1,حليب,6.5,4,15/12/2026", loader.INVALID_DATE),
    ],
)
def test_invalid_rows_go_to_error_report(tmp_path, row, reason):
    csv_path = make_csv(tmp_path, row + "\n")
    result = load_products(csv_path, make_images(tmp_path, "SKU-1"), TODAY)
    assert result.items == []
    assert [e.reason for e in result.errors] == [reason]
    assert result.errors[0].row == 2


def test_duplicate_sku_keeps_first_and_reports_second(tmp_path):
    csv_path = make_csv(
        tmp_path,
        "SKU-1,حليب,6.50,4,2026-12-15\nSKU-1,حليب مكرر,7.00,4,2026-12-14\n",
    )
    result = load_products(csv_path, make_images(tmp_path, "SKU-1"), TODAY)
    assert [i.name_ar for i in result.items] == ["حليب"]
    assert [(e.row, e.reason) for e in result.errors] == [(3, loader.DUPLICATE_SKU)]


def test_missing_required_column_raises(tmp_path):
    csv_path = make_csv(tmp_path, "SKU-1,حليب,2026-12-15\n", header="sku,name_ar,expiry_date\n")
    with pytest.raises(CsvFormatError, match="price"):
        load_products(csv_path, make_images(tmp_path), TODAY)


def test_excel_bom_and_spaces_are_handled(tmp_path):
    path = tmp_path / "products.csv"
    path.write_text(
        " sku , name_ar , price , cost , expiry_date \n SKU-1 , حليب , 6.50 , 4 , 2026-12-15 \n",
        encoding="utf-8-sig",
    )
    result = load_products(path, make_images(tmp_path, "SKU-1"), TODAY)
    assert result.items[0].sku == "SKU-1"


# --- sample data file ------------------------------------------------------

def test_sample_csv_classification_on_reference_date(tmp_path):
    all_skus = [f"SKU-10{n:02d}" for n in range(1, 11)]
    result = load_products(SAMPLE_CSV, make_images(tmp_path, *all_skus), TODAY)

    prices = {i.sku: (i.pricing.discount_percent, i.pricing.final_price) for i in result.items}
    assert prices == {
        "SKU-1001": (20, Decimal("5.20")),
        "SKU-1002": (30, Decimal("2.80")),
        "SKU-1003": (40, Decimal("3.00")),
        "SKU-1004": (40, Decimal("15.00")),
        "SKU-1005": (30, Decimal("6.30")),
        "SKU-1006": (20, Decimal("20.00")),
        "SKU-1010": (40, Decimal("7.20")),
    }
    flagged = {i.sku for i in result.items if i.pricing.cost_floor_applied}
    assert flagged == {"SKU-1004"}
    assert reasons(result) == {"SKU-1007": loader.EXPIRED, "SKU-1008": loader.EXPIRED}
    assert [s.sku for s in result.skipped] == ["SKU-1009"]


# --- error report ----------------------------------------------------------

def test_write_error_report(tmp_path):
    errors = [loader.ErrorEntry(3, "SKU-1", loader.MISSING_IMAGE, "expected: a.jpg")]
    out = tmp_path / "out" / "error_report.csv"
    write_error_report(errors, out)
    text = out.read_text(encoding="utf-8-sig")
    assert text.splitlines() == ["row,sku,reason,detail", "3,SKU-1,missing_image,expected: a.jpg"]


# --- config ----------------------------------------------------------------

def test_today_in_riyadh_after_utc_evening():
    # 22:00 UTC on Dec 12 is 01:00 on Dec 13 in Riyadh (UTC+3)
    now = datetime(2026, 12, 12, 22, 0, tzinfo=timezone.utc)
    assert today_in("Asia/Riyadh", now) == date(2026, 12, 13)


def test_project_settings_load():
    settings = load_settings(Path(__file__).resolve().parent.parent / "settings.yaml")
    assert settings["timezone"] == "Asia/Riyadh"
    assert "api_key" not in str(settings).replace("api_key_env", "")


def test_settings_without_timezone_raise(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text("currency: SAR\n", encoding="utf-8")
    with pytest.raises(ValueError, match="timezone"):
        load_settings(path)


@pytest.mark.parametrize("ext", [".jpg", ".jpeg", ".png"])
def test_image_found_with_any_supported_extension(tmp_path, ext):
    images = tmp_path / "images"
    images.mkdir()
    (images / f"SKU-1{ext}").write_bytes(b"fake")
    result = load_products(make_csv(tmp_path, "SKU-1,زبدة,12,,2026-12-13\n"), images, TODAY)
    assert [i.image_path.name for i in result.items] == [f"SKU-1{ext}"]


def test_unsupported_image_extension_is_missing(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    (images / "SKU-1.gif").write_bytes(b"fake")
    result = load_products(make_csv(tmp_path, "SKU-1,زبدة,12,,2026-12-13\n"), images, TODAY)
    assert reasons(result) == {"SKU-1": loader.MISSING_IMAGE}
