import csv
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from src import rules
from src.copy_generator import CopyResult
from src.export import (
    EXPIRED,
    MISSING_AD,
    NOT_APPROVED,
    PRICE_MISMATCH,
    TIER_CHANGED,
    check_entry,
    export_approved,
)
from src.loader import CampaignItem
from src.review_queue import approve, entry_from, new_queue, reject

BUILD_DAY = date(2026, 12, 12)
NOW = datetime(2026, 12, 12, 18, 30, 0)


def make_entry(root, sku, price, cost, expiry, name="منتج", approved=True, ack=False):
    price, cost = Decimal(price), Decimal(cost) if cost else None
    expiry_date = date.fromisoformat(expiry)
    days = rules.days_left(expiry_date, BUILD_DAY)
    item = CampaignItem(sku, name, price, cost, expiry_date, days, Path("x.jpg"),
                        rules.final_price(price, rules.discount_percent(days), cost))
    ad = root / "output" / "ads" / f"{sku}.png"
    ad.parent.mkdir(parents=True, exist_ok=True)
    ad.write_bytes(b"png-" + sku.encode())
    entry = entry_from(item, f"output/ads/{sku}.png",
                       CopyResult(sku, f"عنوان {name}", f"نص {name}", "gemini-4-hydrogen", []))
    if approved:
        approve(entry, acknowledge=ack)
    return entry


@pytest.fixture
def root(tmp_path):
    return tmp_path


def run(root, entries, today=BUILD_DAY, now=NOW):
    return export_approved(new_queue(entries, BUILD_DAY), root, root / "exports", today, now)


# --- check_entry -------------------------------------------------------------------

def test_approved_valid_entry_passes(root):
    assert check_entry(make_entry(root, "A", "6.50", "4.00", "2026-12-15"), BUILD_DAY, root) is None


def test_pending_and_rejected_are_not_exported(root):
    pending = make_entry(root, "A", "6.50", "4.00", "2026-12-15", approved=False)
    rejected = make_entry(root, "B", "6.50", "4.00", "2026-12-15", approved=False)
    reject(rejected)
    assert check_entry(pending, BUILD_DAY, root)[0] == NOT_APPROVED
    assert check_entry(rejected, BUILD_DAY, root)[0] == NOT_APPROVED


@pytest.mark.parametrize("today", [date(2026, 12, 13), date(2026, 12, 14)])
def test_product_expired_since_review_is_skipped(root, today):
    entry = make_entry(root, "A", "5.00", "3.00", "2026-12-13")  # 1 day left at build
    assert check_entry(entry, today, root)[0] == EXPIRED


def test_discount_tier_changed_since_build_is_skipped(root):
    entry = make_entry(root, "A", "6.50", "4.00", "2026-12-15")  # built with 3 days -> 20%
    reason, detail = check_entry(entry, date(2026, 12, 13), root)  # now 2 days -> 30%
    assert reason == TIER_CHANGED
    assert "20%" in detail and "30%" in detail


def test_hand_edited_price_is_skipped(root):
    entry = make_entry(root, "A", "6.50", "4.00", "2026-12-15")
    entry.final_price = "3.00"
    assert check_entry(entry, BUILD_DAY, root)[0] == PRICE_MISMATCH


def test_missing_ad_image_is_skipped(root):
    entry = make_entry(root, "A", "6.50", "4.00", "2026-12-15")
    (root / entry.ad_image).unlink()
    assert check_entry(entry, BUILD_DAY, root)[0] == MISSING_AD


def test_cost_floor_entry_passes_and_keeps_its_prices(root):
    entry = make_entry(root, "A", "18.00", "15.00", "2026-12-13", ack=True)
    assert check_entry(entry, BUILD_DAY, root) is None
    assert (entry.final_price, entry.effective_percent) == ("15.00", 16)


# --- export_approved ---------------------------------------------------------------

def test_export_writes_only_approved_campaigns(root):
    milk = make_entry(root, "SKU-1", "6.50", "4.00", "2026-12-15", name="حليب")
    cheddar = make_entry(root, "SKU-4", "18.00", "15.00", "2026-12-13", name="جبنة شيدر", ack=True)
    pending = make_entry(root, "SKU-9", "12.00", None, "2026-12-13", approved=False)
    result = run(root, [milk, cheddar, pending])

    assert result.folder == root / "exports" / "2026-12-12_183000"
    assert result.exported == ["SKU-1", "SKU-4"]
    assert result.skipped == [("SKU-9", NOT_APPROVED, "status: pending")]
    assert sorted(p.name for p in (result.folder / "ads").iterdir()) == ["SKU-1.png", "SKU-4.png"]
    assert (result.folder / "ads" / "SKU-4.png").read_bytes() == b"png-SKU-4"

    with open(result.folder / "campaigns.csv", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert [r["sku"] for r in rows] == ["SKU-1", "SKU-4"]
    assert rows[1]["name_ar"] == "جبنة شيدر"
    assert (rows[1]["final_price"], rows[1]["discount_percent"], rows[1]["price_raised_to_cost"]) == ("15.00", "16", "True")
    assert rows[0]["ad_image"] == "ads/SKU-1.png"
    assert rows[0]["approved_at"]

    data = json.loads((result.folder / "campaigns.json").read_text(encoding="utf-8"))
    assert data["export_date"] == "2026-12-12"
    assert [c["sku"] for c in data["campaigns"]] == ["SKU-1", "SKU-4"]
    assert data["campaigns"][0]["days_left"] == 3

    with open(result.folder / "skipped.csv", encoding="utf-8-sig", newline="") as f:
        assert list(csv.reader(f)) == [["sku", "reason", "detail"], ["SKU-9", "not_approved", "status: pending"]]


def test_each_export_gets_a_new_folder(root):
    entries = [make_entry(root, "A", "6.50", "4.00", "2026-12-15")]
    first = run(root, entries)
    second = run(root, entries)
    assert first.folder != second.folder
    assert second.folder.name == "2026-12-12_183000_2"
    assert (first.folder / "campaigns.csv").is_file()


def test_nothing_approved_still_writes_empty_files(root):
    result = run(root, [make_entry(root, "A", "6.50", "4.00", "2026-12-15", approved=False)])
    assert result.exported == []
    with open(result.folder / "campaigns.csv", encoding="utf-8-sig") as f:
        assert len(f.read().splitlines()) == 1  # header only


def test_export_does_not_change_the_queue_or_ads(root):
    entry = make_entry(root, "A", "6.50", "4.00", "2026-12-15")
    before = (root / entry.ad_image).read_bytes(), entry.status
    run(root, [entry])
    assert ((root / entry.ad_image).read_bytes(), entry.status) == before


# --- preview.html ------------------------------------------------------------------

BRAND = {
    "name": "كيو", "logo": "brand/logo.png", "font_family": "Tahoma",
    "colors": {"primary": "#74C7D0", "primary_dark": "#18656E", "on_primary": "#0B3A40",
               "background": "#EAF7F8", "text": "#1F2D30"},
}


def test_preview_shows_only_exported_ads_with_brand(root):
    (root / "brand").mkdir()
    (root / "brand" / "logo.png").write_bytes(b"logo")
    milk = make_entry(root, "SKU-1", "6.50", "4.00", "2026-12-15", name="حليب")
    pending = make_entry(root, "SKU-9", "12.00", None, "2026-12-13", name="زبدة", approved=False)
    result = export_approved(new_queue([milk, pending], BUILD_DAY), root, root / "exports",
                             BUILD_DAY, NOW, BRAND, "ر.س")

    page = (result.folder / "preview.html").read_text(encoding="utf-8")
    assert 'src="ads/SKU-1.png"' in page and "عنوان حليب" in page and "نص حليب" in page
    assert "<s>6.50</s>" in page and "5.20 ر.س" in page
    assert "SKU-9" not in page and "زبدة" not in page
    assert "#74C7D0" in page and 'src="logo.png"' in page
    assert (result.folder / "logo.png").read_bytes() == b"logo"


def test_preview_without_logo_or_approved_ads(root):
    result = run(root, [make_entry(root, "A", "6.50", "4.00", "2026-12-15", approved=False)])
    page = (result.folder / "preview.html").read_text(encoding="utf-8")
    assert "لا توجد إعلانات معتمدة" in page
    assert "<img" not in page
