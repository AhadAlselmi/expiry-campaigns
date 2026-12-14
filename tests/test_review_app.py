import io
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

import pytest

from src import rules
from src.copy_generator import CopyFailure, CopyResult
from src.loader import CampaignItem
from src.review_app import ReviewApp
from src.review_queue import APPROVED, PENDING, REJECTED, entry_from, load_queue, new_queue, save_queue

TOKEN = "test-token"
COPY_CFG = {"max_body_words": 40, "forbidden_phrases": ["الأرخص"], "avoid_phrases": []}
PNG = b"\x89PNG fake"


def make_item(sku, price, cost, percent, name):
    price, cost = Decimal(price), Decimal(cost)
    return CampaignItem(sku, name, price, cost, date(2026, 12, 13), 1, Path("x.jpg"),
                        rules.final_price(price, percent, cost))


@pytest.fixture
def app(tmp_path):
    (tmp_path / "output" / "ads").mkdir(parents=True)
    for sku in ("SKU-1", "SKU-4", "SKU-9"):
        (tmp_path / "output" / "ads" / f"{sku}.png").write_bytes(PNG)
    milk = entry_from(
        make_item("SKU-1", "6.50", "4.00", 20, "حليب"), "output/ads/SKU-1.png",
        CopyResult("SKU-1", "حليب الصباح", "بسعر 5.20 ريال <b>طازج</b>", "gemini-4-hydrogen", []),
    )
    cheddar = entry_from(
        make_item("SKU-4", "18.00", "15.00", 40, "جبنة شيدر"), "output/ads/SKU-4.png",
        CopyResult("SKU-4", "شيدر", "بخصم 16% بسعر 15.00 ريال.", "m", []),
    )
    failed = entry_from(
        make_item("SKU-9", "12.00", "5.00", 40, "زبدة"), "output/ads/SKU-9.png",
        failure=CopyFailure("SKU-9", "API error 503: busy"),
    )
    queue_path = tmp_path / "output" / "review_queue.json"
    save_queue(new_queue([milk, cheddar, failed], date(2026, 12, 12)), queue_path)
    return ReviewApp(queue_path, tmp_path, COPY_CFG, "ر.س", token=TOKEN)


def call(app, method="GET", path="/", form=None, host="127.0.0.1:8765", origin=None, query=""):
    environ = {}
    setup_testing_defaults(environ)
    body = urlencode(form or {}).encode("utf-8")
    environ.update({
        "REQUEST_METHOD": method,
        "PATH_INFO": path.encode("utf-8").decode("latin-1"),
        "QUERY_STRING": query,
        "HTTP_HOST": host,
        "CONTENT_LENGTH": str(len(body)),
        "wsgi.input": io.BytesIO(body),
    })
    if origin:
        environ["HTTP_ORIGIN"] = origin
    result = {}

    def start_response(status, headers):
        result["status"], result["headers"] = status, dict(headers)

    result["body"] = b"".join(app(environ, start_response))
    return result


def post(app, sku, **fields):
    entry = load_queue(app.queue_path).get(sku)
    form = {"token": TOKEN, "headline": entry.headline, "body": entry.body, "note": ""}
    form.update(fields)
    return call(app, "POST", f"/entries/{sku}", form)


def status_of(app, sku):
    return load_queue(app.queue_path).get(sku)


# --- page --------------------------------------------------------------------------

def test_page_lists_entries_in_arabic_rtl(app):
    r = call(app)
    page = r["body"].decode("utf-8")
    assert r["status"] == "200 OK"
    assert 'dir="rtl"' in page and "جبنة شيدر" in page and "حليب" in page
    assert "بانتظار المراجعة: 3" in page
    assert 'src="/ads/SKU-4"' in page
    assert TOKEN in page


def test_page_escapes_copy_text(app):
    page = call(app)["body"].decode("utf-8")
    assert "<b>طازج</b>" not in page
    assert "&lt;b&gt;طازج&lt;/b&gt;" in page


def test_flags_and_acknowledge_box_shown_only_for_flagged_entries(app):
    page = call(app)["body"].decode("utf-8")
    assert page.count('name="acknowledge"') == 2  # cheddar (cost floor) and butter (failed copy)
    assert "رُفع السعر إلى التكلفة" in page
    assert "تعذّر توليد النص" in page


def test_message_is_shown_inside_its_card(app):
    page = call(app, query="msg=needs_ack&sku=SKU-4")["body"].decode("utf-8")
    card = page.split('id="SKU-4"')[1].split("</section>")[0]
    assert "راجعت التنبيهات" in card and 'class="msg err"' in card
    assert page.count('class="msg') == 1


def test_message_is_from_fixed_list_only(app):
    page = call(app, query="msg=approved")["body"].decode("utf-8")
    assert "تم اعتماد الإعلان." in page
    page = call(app, query="msg=%3Cscript%3E")["body"].decode("utf-8")
    assert "<script>" not in page


# --- images ------------------------------------------------------------------------

def test_ad_image_is_served(app):
    r = call(app, path="/ads/SKU-1")
    assert r["status"] == "200 OK" and r["body"] == PNG
    assert r["headers"]["Content-Type"] == "image/png"


@pytest.mark.parametrize("path", ["/ads/SKU-404", "/ads/../settings.yaml", "/nope"])
def test_unknown_paths_are_404(app, path):
    assert call(app, path=path)["status"] == "404 Not Found"


# --- security ------------------------------------------------------------------------

def test_non_local_host_is_refused(app):
    assert call(app, host="evil.example.com")["status"] == "403 Forbidden"


def test_post_without_valid_token_is_refused(app):
    r = call(app, "POST", "/entries/SKU-1", {"token": "wrong", "action": "approve"})
    assert r["status"] == "403 Forbidden"
    assert status_of(app, "SKU-1").status == PENDING


def test_post_from_foreign_origin_is_refused(app):
    form = {"token": TOKEN, "action": "approve", "headline": "x", "body": "y"}
    r = call(app, "POST", "/entries/SKU-1", form, origin="https://evil.example.com")
    assert r["status"] == "403 Forbidden"
    assert status_of(app, "SKU-1").status == PENDING


# --- actions -------------------------------------------------------------------------

def test_approve_clean_entry(app):
    r = post(app, "SKU-1", action="approve")
    assert r["status"] == "303 See Other"
    assert r["headers"]["Location"] == "/?msg=approved&sku=SKU-1#SKU-1"
    assert status_of(app, "SKU-1").status == APPROVED


def test_flagged_entry_needs_acknowledgement(app):
    r = post(app, "SKU-4", action="approve")
    assert r["headers"]["Location"].startswith("/?msg=needs_ack")
    assert status_of(app, "SKU-4").status == PENDING

    post(app, "SKU-4", action="approve", acknowledge="1")
    assert status_of(app, "SKU-4").status == APPROVED


def test_failed_copy_cannot_be_approved_empty(app):
    r = post(app, "SKU-9", action="approve", acknowledge="1")
    assert r["headers"]["Location"].startswith("/?msg=empty_copy")
    assert status_of(app, "SKU-9").status == PENDING


def test_hand_written_copy_for_failed_item_can_be_approved(app):
    r = post(app, "SKU-9", action="approve", headline="زبدة ذهبية", body="بسعر 7.20 ريال.")
    assert r["headers"]["Location"].startswith("/?msg=approved")
    entry = status_of(app, "SKU-9")
    assert entry.status == APPROVED and entry.edited and entry.copy_error is None


def test_edit_with_new_issues_is_saved_but_not_approved(app):
    r = post(app, "SKU-1", action="approve", acknowledge="1", body="الأرخص بسعر 5.20 ريال")
    assert r["headers"]["Location"].startswith("/?msg=new_issues")
    entry = status_of(app, "SKU-1")
    assert entry.status == PENDING
    assert entry.body == "الأرخص بسعر 5.20 ريال"
    assert entry.copy_issues == ["forbidden phrase: الأرخص"]


def test_save_and_reject_with_note(app):
    r = post(app, "SKU-1", action="save", headline="حليب بارد")
    assert r["headers"]["Location"].startswith("/?msg=saved")
    assert status_of(app, "SKU-1").headline == "حليب بارد"

    post(app, "SKU-1", action="reject", note="الصورة غير واضحة")
    entry = status_of(app, "SKU-1")
    assert entry.status == REJECTED and entry.note == "الصورة غير واضحة"


def test_unknown_action_and_sku(app):
    assert post(app, "SKU-1", action="publish")["status"] == "400 Bad Request"
    r = call(app, "POST", "/entries/SKU-404", {"token": TOKEN, "action": "approve"})
    assert r["status"] == "404 Not Found"



# --- brand and preview -------------------------------------------------------------

BRAND = {"name": "كيو", "logo": "logo.png", "font_family": '"Sakkal Majalla", Tahoma',
         "colors": {"primary": "#74C7D0", "primary_dark": "#18656E", "on_primary": "#0B3A40",
                    "background": "#EAF7F8", "text": "#1F2D30"}}


def test_page_uses_brand_colors_font_and_logo(app, tmp_path):
    (tmp_path / "logo.png").write_bytes(b"logo-bytes")
    branded = ReviewApp(app.queue_path, tmp_path, COPY_CFG, "ر.س", token=TOKEN, brand=BRAND)
    r = call(branded)
    page = r["body"].decode("utf-8")
    assert r["status"].startswith("200")
    assert "--primary:#74C7D0" in page and "Sakkal Majalla" in page
    assert 'src="/brand/logo"' in page and 'href="/preview"' in page
    r = call(branded, path="/brand/logo")
    assert r["status"].startswith("200") and r["body"] == b"logo-bytes"


def test_missing_or_outside_logo_is_not_served(app, tmp_path):
    (tmp_path.parent / "outside.png").write_bytes(b"x")
    for logo in ("missing.png", "../outside.png"):
        branded = ReviewApp(app.queue_path, tmp_path, COPY_CFG, token=TOKEN, brand={**BRAND, "logo": logo})
        assert call(branded, path="/brand/logo")["status"].startswith("404")
        assert "/brand/logo" not in call(branded)["body"].decode("utf-8")


def test_preview_lists_only_approved_ads(app):
    assert "لا توجد إعلانات معتمدة" in call(app, path="/preview")["body"].decode("utf-8")
    post(app, "SKU-1", action="approve")
    r = call(app, path="/preview")
    page = r["body"].decode("utf-8")
    assert r["status"].startswith("200")
    assert 'src="/ads/SKU-1"' in page and "حليب الصباح" in page
    assert "&lt;b&gt;طازج&lt;/b&gt;" in page  # copy is escaped
    assert "/ads/SKU-4" not in page and "/ads/SKU-9" not in page


def test_second_review_server_on_same_port_is_refused(tmp_path):
    import socket
    from src.review_app import serve

    queue_path = tmp_path / "out" / "queue.json"
    queue_path.parent.mkdir()
    save_queue(new_queue([], date(2026, 12, 12)), queue_path)
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        settings = {"review": {"host": "127.0.0.1", "port": port}, "paths": {"review_queue": "out/queue.json"},
                    "copy_generator": COPY_CFG, "image": {}}
        with pytest.raises(SystemExit, match="already in use"):
            serve(settings, tmp_path, open_browser=False)
