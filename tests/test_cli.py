import json
import shutil
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from PIL import Image

from src.cli import QueueHasDecisions, build
from src.config import load_settings
from src.copy_generator import CredentialsError
from src.review_queue import approve, load_queue, save_queue

ROOT = Path(__file__).resolve().parent.parent
FONTS = [Path("C:/Windows/Fonts/tahoma.ttf"), Path("C:/Windows/Fonts/tahomabd.ttf")]


@pytest.fixture
def project(tmp_path):
    """A copy of the project layout in a temp dir, with the sample CSV and fake images."""
    if not all(f.is_file() for f in FONTS):
        pytest.skip("Arabic-capable test fonts not available on this machine")
    shutil.copy(ROOT / "data" / "sample_products.csv", tmp_path / "products.csv")
    images = tmp_path / "images"
    images.mkdir()
    for n in range(1, 11):
        Image.new("RGB", (200, 200), (200, 100, 50)).save(images / f"SKU-10{n:02d}.jpg", "JPEG")
    settings = load_settings(ROOT / "settings.yaml")
    settings["paths"].update({
        "input_csv": "products.csv",
        "product_images": "images",
        "output": "out",
        "ads_output": "out/ads",
        "error_report": "out/error_report.csv",
        "review_queue": "out/review_queue.json",
    })
    settings["copy_generator"]["provider"] = "gemini"
    settings["copy_generator"]["gemini"]["requests_per_minute"] = 0  # mocked client: no need to wait
    return tmp_path, settings


def gemini_ok(name="منتج"):
    text = json.dumps({"headline": "عرض اليوم", "body": "أضفه لسلتك اليوم."}, ensure_ascii=False)
    return SimpleNamespace(
        candidates=[SimpleNamespace(finish_reason=genai_types.FinishReason.STOP,
                                    content=SimpleNamespace(parts=[SimpleNamespace(text=text, thought=None)]))],
        prompt_feedback=None,
        model_version="gemini-4-hydrogen",
    )


def fake_client(n_ok=7, fail_first=False):
    client = MagicMock()
    responses = [gemini_ok() for _ in range(n_ok)]
    if fail_first:
        responses[0] = genai_errors.ServerError(503, {"error": {"code": 503, "message": "busy", "status": "UNAVAILABLE"}})
    client.models.generate_content.side_effect = responses
    return client


def test_build_writes_queue_ads_and_error_report(project):
    root, settings = project
    summary = build(settings, root, date(2026, 12, 12), fake_client())

    assert (summary.in_review, summary.data_errors, summary.skipped, summary.copy_failures) == (7, 2, 1, 0)
    queue = load_queue(root / "out" / "review_queue.json")
    assert [e.sku for e in queue.entries] == [
        "SKU-1001", "SKU-1002", "SKU-1003", "SKU-1004", "SKU-1005", "SKU-1006", "SKU-1010"]
    assert queue.reference_date == "2026-12-12"
    for e in queue.entries:
        assert (root / e.ad_image).is_file()
        assert e.headline == "عرض اليوم"
    report = (root / "out" / "error_report.csv").read_text(encoding="utf-8-sig")
    assert "SKU-1007" in report and "SKU-1008" in report


def test_copy_failure_still_queues_item_for_manual_copy(project):
    root, settings = project
    summary = build(settings, root, date(2026, 12, 12), fake_client(fail_first=True))
    assert summary.copy_failures == 1
    first = load_queue(root / "out" / "review_queue.json").entries[0]
    assert first.headline == "" and "503" in first.copy_error


def test_bad_credentials_write_nothing(project):
    root, settings = project
    client = MagicMock()
    client.models.generate_content.side_effect = genai_errors.ClientError(
        403, {"error": {"code": 403, "message": "denied", "status": "PERMISSION_DENIED"}})
    with pytest.raises(CredentialsError):
        build(settings, root, date(2026, 12, 12), client)
    assert not (root / "out" / "review_queue.json").exists()
    assert not (root / "out" / "ads").exists()


def test_rebuild_removes_ads_of_products_no_longer_in_campaign(project):
    root, settings = project
    build(settings, root, date(2026, 12, 12), fake_client())
    assert (root / "out" / "ads" / "SKU-1004.png").is_file()
    (root / "out" / "ads" / "notes.txt").write_text("keep me")

    # Two days later only SKU-1001 and SKU-1006 are still in the campaign
    build(settings, root, date(2026, 12, 14), fake_client(n_ok=2))
    assert sorted(p.name for p in (root / "out" / "ads").glob("*.png")) == ["SKU-1001.png", "SKU-1006.png"]
    assert (root / "out" / "ads" / "notes.txt").is_file()
    assert (root / "images" / "SKU-1004.jpg").is_file()  # product photos are never touched


def test_cli_csv_option_rejects_missing_file(capsys):
    from src.cli import main
    assert main(["build", "--csv", "data/does_not_exist.csv"]) == 1
    assert "CSV not found" in capsys.readouterr().err


def test_rebuild_protects_review_decisions(project):
    root, settings = project
    build(settings, root, date(2026, 12, 12), fake_client())
    path = root / "out" / "review_queue.json"
    queue = load_queue(path)
    approve(queue.entries[0])
    save_queue(queue, path)

    with pytest.raises(QueueHasDecisions):
        build(settings, root, date(2026, 12, 12), fake_client())
    assert load_queue(path).entries[0].status == "approved"

    build(settings, root, date(2026, 12, 12), fake_client(), force=True)
    assert load_queue(path).entries[0].status == "pending"


# --- refresh-ads -------------------------------------------------------------------

def test_refresh_ads_uses_new_images_and_keeps_copy_and_decisions(project):
    from src.cli import refresh_ads
    from src.review_queue import APPROVED, PENDING, REJECTED, reject

    root, settings = project
    build(settings, root, date(2026, 12, 12), fake_client())
    queue_path = root / "out" / "review_queue.json"
    queue = load_queue(queue_path)
    approve(queue.get("SKU-1001"))
    approve(queue.get("SKU-1002"))
    reject(queue.get("SKU-1003"))
    queue.get("SKU-1005").headline = "عنوان عدّله المراجع"
    save_queue(queue, queue_path)
    unchanged_ad = (root / "out" / "ads" / "SKU-1002.png").read_bytes()
    old_ad = (root / "out" / "ads" / "SKU-1001.png").read_bytes()

    # New photo for SKU-1001 (as .jpeg, the old .jpg removed); SKU-1006 has no image at all
    (root / "images" / "SKU-1001.jpg").unlink()
    Image.new("RGB", (300, 300), (116, 199, 208)).save(root / "images" / "SKU-1001.jpeg", "JPEG")
    (root / "images" / "SKU-1006.jpg").unlink()

    summary = refresh_ads(settings, root)
    queue = load_queue(queue_path)

    assert summary.reapprove == ["SKU-1001"]
    assert summary.missing_image == ["SKU-1006"]
    assert len(summary.rebuilt) == 6
    assert (root / "out" / "ads" / "SKU-1001.png").read_bytes() != old_ad
    assert (root / "out" / "ads" / "SKU-1002.png").read_bytes() == unchanged_ad
    assert queue.get("SKU-1001").status == PENDING and queue.get("SKU-1001").reviewed_at is None
    assert queue.get("SKU-1002").status == APPROVED
    assert queue.get("SKU-1003").status == REJECTED
    assert queue.get("SKU-1005").headline == "عنوان عدّله المراجع"
    assert (root / "out" / "ads" / "SKU-1006.png").is_file()  # left as it was


# --- retry-copy --------------------------------------------------------------------

def _set(queue_path, sku, **fields):
    queue = load_queue(queue_path)
    for name, value in fields.items():
        setattr(queue.get(sku), name, value)
    save_queue(queue, queue_path)


def _queue_with_one_missing(project):
    root, settings = project
    build(settings, root, date(2026, 12, 12), fake_client(fail_first=True))  # SKU-1001 fails
    return root, settings, root / "out" / "review_queue.json"


def test_retry_copy_fills_only_missing_text(project):
    from src.cli import retry_copy

    root, settings, queue_path = _queue_with_one_missing(project)
    _set(queue_path, "SKU-1002", status="approved", headline="عنوان المراجع")
    before = {e.sku: e for e in load_queue(queue_path).entries}
    assert before["SKU-1001"].headline == "" and before["SKU-1001"].copy_error

    client = fake_client(1)
    summary = retry_copy(settings, root, client)

    assert (summary.written, summary.failed) == (["SKU-1001"], [])
    assert client.models.generate_content.call_count == 1
    after = {e.sku: e for e in load_queue(queue_path).entries}
    filled = after.pop("SKU-1001")
    before.pop("SKU-1001")
    assert filled.headline == "عرض اليوم" and filled.copy_error is None and filled.status == "pending"
    assert after == before


def test_retry_copy_failure_leaves_entry_empty(project):
    from src.cli import retry_copy

    root, settings, queue_path = _queue_with_one_missing(project)
    summary = retry_copy(settings, root, fake_client(1, fail_first=True))
    assert summary.written == [] and summary.failed[0][0] == "SKU-1001"
    entry = load_queue(queue_path).get("SKU-1001")
    assert entry.headline == "" and "503" in entry.copy_error


@pytest.mark.parametrize("fields", [{"status": "rejected"}, {"headline": "بدأ المراجع الكتابة"}])
def test_retry_copy_skips_rejected_and_partly_written(project, fields):
    from src.cli import retry_copy

    root, settings, queue_path = _queue_with_one_missing(project)
    _set(queue_path, "SKU-1001", **fields)
    client = fake_client(1)
    assert retry_copy(settings, root, client).written == []
    client.models.generate_content.assert_not_called()


def test_retry_copy_keeps_text_the_reviewer_wrote_meanwhile(project):
    from src.cli import retry_copy

    root, settings, queue_path = _queue_with_one_missing(project)
    client = MagicMock()

    def answer(*args, **kwargs):
        _set(queue_path, "SKU-1001", headline="عنوان بيدي", body="نص بيدي")
        return gemini_ok()

    client.models.generate_content.side_effect = answer
    assert retry_copy(settings, root, client).written == []
    entry = load_queue(queue_path).get("SKU-1001")
    assert (entry.headline, entry.body) == ("عنوان بيدي", "نص بيدي")


# --- reuse of earlier copy when generation fails -------------------------------

DAY = date(2026, 12, 12)


def _rebuild_with_first_failing(project, day=DAY, **old_fields):
    """Build, optionally change the old SKU-1001 entry, rebuild with its copy failing."""
    root, settings = project
    path = root / "out" / "review_queue.json"
    build(settings, root, DAY, fake_client())
    queue = load_queue(path)
    for key, value in {"headline": "نص سابق", **old_fields}.items():
        setattr(queue.get("SKU-1001"), key, value)
    save_queue(queue, path)
    summary = build(settings, root, day, fake_client(fail_first=True), force=True)
    return summary, load_queue(path)


def test_failed_copy_reuses_matching_earlier_text(project):
    summary, queue = _rebuild_with_first_failing(project, status="approved", edited=True)
    first = queue.get("SKU-1001")
    assert (summary.copy_reused, summary.copy_failures) == (["SKU-1001"], 0)
    assert (first.headline, first.copy_error, first.edited) == ("نص سابق", None, True)
    assert first.copy_model == "gemini-4-hydrogen"
    assert first.status == "pending"  # an earlier approval never carries over
    assert queue.get("SKU-1002").headline == "عرض اليوم"  # new text wins when generation works


@pytest.mark.parametrize("changed", [
    {"name_ar": "اسم آخر"}, {"original_price": "99.00"}, {"final_price": "1.00"},
    {"effective_percent": 5}, {"days_left": 9}, {"status": "rejected"}, {"headline": ""}, {"body": ""},
])
def test_earlier_text_is_not_reused_when_it_does_not_match(project, changed):
    summary, queue = _rebuild_with_first_failing(project, **changed)
    first = queue.get("SKU-1001")
    assert (summary.copy_reused, summary.copy_failures) == ([], 1)
    assert first.headline == "" and "503" in first.copy_error


def test_reused_text_is_checked_again(project):
    _, queue = _rebuild_with_first_failing(project, body="أفضل سعر في المملكة")
    assert queue.get("SKU-1001").copy_issues


def test_unreadable_earlier_queue_does_not_stop_a_forced_build(project):
    root, settings = project
    path = root / "out" / "review_queue.json"
    path.parent.mkdir()
    path.write_text("not json", encoding="utf-8")
    summary = build(settings, root, DAY, fake_client(fail_first=True), force=True)
    assert (summary.copy_reused, summary.copy_failures) == ([], 1)
