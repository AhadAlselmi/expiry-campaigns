import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from src import rules
from src.copy_generator import CopyFailure, CopyResult
from src.loader import CampaignItem
from src.review_queue import (
    APPROVED,
    PENDING,
    REJECTED,
    ReviewError,
    approve,
    entry_from,
    load_queue,
    new_queue,
    reject,
    save_queue,
    update_copy,
)

COPY_CFG = {"max_body_words": 40, "forbidden_phrases": ["الأرخص"], "avoid_phrases": ["الصلاحية"]}


def make_item(sku="SKU-1", price="6.50", cost="4.00", percent=20, name="حليب"):
    price, cost = Decimal(price), Decimal(cost) if cost else None
    return CampaignItem(
        sku=sku, name_ar=name, price=price, cost=cost, expiry_date=date(2026, 12, 15), days_left=3,
        image_path=Path("unused.jpg"), pricing=rules.final_price(price, percent, cost),
    )


def clean_copy(sku="SKU-1"):
    return CopyResult(sku, "حليب الصباح", "كوب بارد بسعر 5.20 ريال بخصم 20%.", "gemini-4-hydrogen", [])


def cheddar_entry():
    # 18.00 -> 15.00 after the cost floor: flagged
    item = make_item(sku="SKU-4", price="18.00", cost="15.00", percent=40, name="جبنة شيدر")
    copy = CopyResult("SKU-4", "شيدر ذهبي", "بخصم 16% بسعر 15.00 ريال.", "m", [])
    return entry_from(item, "output/ads/SKU-4.png", copy)


# --- building entries --------------------------------------------------------

def test_entry_from_item_and_copy():
    e = entry_from(make_item(), "output/ads/SKU-1.png", clean_copy())
    assert (e.sku, e.status, e.edited) == ("SKU-1", PENDING, False)
    assert (e.original_price, e.final_price, e.tier_percent, e.effective_percent) == ("6.50", "5.20", 20, 20)
    assert e.expiry_date == "2026-12-15"
    assert e.headline == "حليب الصباح" and e.copy_model == "gemini-4-hydrogen"
    assert e.copy_error is None
    assert e.flags() == []


def test_pricing_round_trip_matches_rules():
    item = make_item(price="18.00", cost="15.00", percent=40)
    assert entry_from(item, "a.png", clean_copy()).pricing() == item.pricing


def test_failed_copy_is_flagged_and_empty():
    e = entry_from(make_item(), "a.png", failure=CopyFailure("SKU-1", "API error 503: busy"))
    assert e.headline == "" and e.copy_error == "API error 503: busy"
    assert any("503" in f for f in e.flags())


def test_cost_floor_is_flagged_with_both_percents():
    flags = cheddar_entry().flags()
    assert len(flags) == 1 and "16%" in flags[0] and "40%" in flags[0]


def test_copy_issues_are_flagged():
    copy = CopyResult("SKU-1", "h", "b", "m", ["forbidden phrase: الأرخص"])
    assert entry_from(make_item(), "a.png", copy).flags() == ["ملاحظة على النص: forbidden phrase: الأرخص"]


# --- approve / reject ----------------------------------------------------------

def test_approve_clean_entry():
    e = entry_from(make_item(), "a.png", clean_copy())
    approve(e)
    assert e.status == APPROVED and e.reviewed_at


def test_flagged_entry_needs_acknowledgement():
    e = cheddar_entry()
    with pytest.raises(ReviewError, match="needs_ack"):
        approve(e)
    assert e.status == PENDING
    approve(e, acknowledge=True)
    assert e.status == APPROVED


def test_empty_copy_cannot_be_approved_even_with_ack():
    e = entry_from(make_item(), "a.png", failure=CopyFailure("SKU-1", "x"))
    with pytest.raises(ReviewError, match="empty_copy"):
        approve(e, acknowledge=True)


def test_reject():
    e = entry_from(make_item(), "a.png", clean_copy())
    reject(e)
    assert e.status == REJECTED and e.reviewed_at


# --- editing ---------------------------------------------------------------------

def test_unchanged_text_is_not_an_edit():
    e = entry_from(make_item(), "a.png", clean_copy())
    assert update_copy(e, " حليب الصباح ", e.body, COPY_CFG) is False
    assert e.edited is False


def test_edit_is_rechecked_and_returns_to_pending():
    e = entry_from(make_item(), "a.png", clean_copy())
    approve(e)
    assert update_copy(e, "الأرخص", "خصم 40% قبل انتهاء الصلاحية", COPY_CFG) is True
    assert e.status == PENDING and e.edited and e.reviewed_at is None
    assert e.copy_issues == [
        "forbidden phrase: الأرخص",
        "phrase to avoid: الصلاحية",
        "numbers not in the product facts: 40",
    ]


def test_writing_copy_by_hand_clears_generation_error():
    e = entry_from(make_item(), "a.png", failure=CopyFailure("SKU-1", "busy"))
    update_copy(e, "حليب الصباح", "بسعر 5.20 ريال.", COPY_CFG)
    assert e.copy_error is None and e.flags() == []
    approve(e)
    assert e.status == APPROVED


# --- storage -----------------------------------------------------------------------

def test_save_and_load_round_trip(tmp_path):
    entries = [entry_from(make_item(), "a.png", clean_copy()), cheddar_entry()]
    approve(entries[0])
    path = tmp_path / "out" / "queue.json"
    save_queue(new_queue(entries, date(2026, 12, 12)), path)

    loaded = load_queue(path)
    assert loaded.reference_date == "2026-12-12"
    assert loaded.entries == entries
    assert loaded.counts() == {PENDING: 1, APPROVED: 1, REJECTED: 0}
    assert "حليب" in path.read_text(encoding="utf-8")  # readable Arabic, not \u escapes
    assert list(path.parent.glob("*.tmp")) == []


def test_has_decisions():
    e = entry_from(make_item(), "a.png", clean_copy())
    q = new_queue([e], date(2026, 12, 12))
    assert not q.has_decisions()
    update_copy(e, "عنوان جديد", e.body, COPY_CFG)
    assert q.has_decisions()


def test_load_rejects_unknown_version_and_status(tmp_path):
    path = tmp_path / "q.json"
    path.write_text(json.dumps({"version": 99, "built_at": "", "reference_date": "", "entries": []}))
    with pytest.raises(ValueError, match="version"):
        load_queue(path)

    save_queue(new_queue([entry_from(make_item(), "a.png", clean_copy())], date(2026, 12, 12)), path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["entries"][0]["status"] = "published"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="status"):
        load_queue(path)
