from datetime import date

import pytest

from src import rules
from src.brand import DEFAULT_BRAND
from src.review_queue import APPROVED, PENDING, REJECTED, ReviewEntry
from src.site_page import floor_example, rules_table, showable, site_page

SITE = {"title": "عنوان", "tagline": "وصف", "disclaimer": "نموذج غير رسمي", "future": "خطط قادمة",
        "roadmap": [{"topic": "البيانات", "today": "ملف", "later": "نظام <b>"}],
        "font_family": "Tahoma", "font_url": "https://example.com/f.css"}


def entry(sku="A", **kw):
    base = dict(sku=sku, name_ar="جبنة", expiry_date="2026-12-31", days_left=3, cost="15.55",
                original_price="18.00", tier_percent=20, discounted_price="14.40", final_price="15.55",
                effective_percent=13, cost_floor_applied=True, ad_image=f"output/ads/{sku}.png",
                headline="عنوان الإعلان", body="نص الإعلان", status=PENDING)
    return ReviewEntry(**{**base, **kw})


def page(entries):
    return site_page(entries, DEFAULT_BRAND, SITE, lambda e: f"ads/{e.sku}.jpg", "", "", "ر.س", date(2026, 12, 28))


@pytest.mark.parametrize("change", [
    {"headline": ""}, {"body": ""}, {"copy_issues": ["forbidden"]}, {"status": REJECTED},
])
def test_unfit_ads_are_left_out(change):
    assert [e.sku for e in showable([entry("OK", status=APPROVED), entry("BAD", **change)])] == ["OK"]


def test_rules_table_shows_every_rule():
    table = rules_table()
    for percent in rules.DISCOUNT_BY_DAYS_LEFT.values():
        assert f"<td>{percent}%</td>" in table


def test_floor_example_only_when_the_floor_changed_a_price():
    assert "15.55" in floor_example([entry()], "ر.س")
    assert floor_example([entry(cost_floor_applied=False)], "ر.س") == ""


def test_page_has_disclaimer_date_and_ad():
    out = page([entry()])
    assert "نموذج غير رسمي" in out and "28/12/2026" in out and "ads/A.jpg" in out


def test_page_does_not_expose_internal_data():
    out = page([entry(note="ملاحظة داخلية", cost="11.11", copy_model="model-x")])
    for private in ("ملاحظة داخلية", "11.11", "model-x"):
        assert private not in out


def test_roadmap_separates_today_from_later():
    out = page([entry()])
    assert '<th scope="row">البيانات</th><td>ملف</td><td>نظام &lt;b&gt;</td>' in out
    assert "خطط قادمة" in out


def test_text_is_escaped():
    assert "<script>" not in page([entry(headline="<script>")])
