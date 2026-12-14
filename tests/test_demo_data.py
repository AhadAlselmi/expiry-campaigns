from datetime import date
from pathlib import Path

import pytest

from src import rules
from src.demo_data import make_demo_csv, shift_rows
from src.loader import load_products

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "data" / "sample_products.csv"
REFERENCE = date(2026, 12, 12)
DEMO_DAY = date(2027, 3, 1)


def images_for_all(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    for n in range(1, 11):
        (images / f"SKU-10{n:02d}.jpg").write_bytes(b"x")
    return images


def test_all_mode_puts_every_product_in_the_campaign(tmp_path):
    out = tmp_path / "demo.csv"
    assert make_demo_csv(SAMPLE, out, DEMO_DAY, "all", REFERENCE) == 10
    result = load_products(out, images_for_all(tmp_path), DEMO_DAY)
    assert len(result.items) == 10 and result.errors == [] and result.skipped == []
    assert {i.days_left for i in result.items} == {1, 2, 3}


def test_mixed_mode_keeps_the_sample_cases_on_any_day(tmp_path):
    out = tmp_path / "demo.csv"
    make_demo_csv(SAMPLE, out, DEMO_DAY, "mixed", REFERENCE)
    on_demo_day = load_products(out, images_for_all(tmp_path), DEMO_DAY)
    on_reference_day = load_products(SAMPLE, tmp_path / "images", REFERENCE)

    def summary(r):
        return (
            [(i.sku, i.days_left, i.pricing.final_price) for i in r.items],
            [(e.sku, e.reason) for e in r.errors],
            [(s.sku, s.days_left) for s in r.skipped],
        )

    assert summary(on_demo_day) == summary(on_reference_day)


def test_other_columns_are_unchanged_and_sample_untouched(tmp_path):
    before = SAMPLE.read_bytes()
    out = tmp_path / "demo.csv"
    make_demo_csv(SAMPLE, out, DEMO_DAY, "all", REFERENCE)
    assert SAMPLE.read_bytes() == before
    sample_lines = SAMPLE.read_text(encoding="utf-8").splitlines()
    demo_lines = out.read_text(encoding="utf-8").splitlines()
    assert demo_lines[0] == sample_lines[0]
    for s, d in zip(sample_lines[1:], demo_lines[1:]):
        assert s.rsplit(",", 1)[0] == d.rsplit(",", 1)[0]  # everything but expiry_date


def test_refuses_to_overwrite_the_sample():
    with pytest.raises(ValueError, match="sample"):
        make_demo_csv(SAMPLE, SAMPLE, DEMO_DAY, "all", REFERENCE)


def test_unknown_mode():
    with pytest.raises(ValueError, match="mode"):
        shift_rows([], DEMO_DAY, "some", REFERENCE)


def test_all_mode_cycles_three_two_one():
    rows = [{"sku": str(n), "expiry_date": "2000-01-01"} for n in range(4)]
    days = [(date.fromisoformat(r["expiry_date"]) - DEMO_DAY).days for r in shift_rows(rows, DEMO_DAY, "all", REFERENCE)]
    assert days == [3, 2, 1, 3]
    assert all(rules.discount_percent(d) is not None for d in days)
