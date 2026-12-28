"""Command line entry point.

    python -m src.cli build [--date YYYY-MM-DD] [--force] [--csv PATH]
    python -m src.cli review
    python -m src.cli export [--date YYYY-MM-DD]
    python -m src.cli refresh-ads
    python -m src.cli retry-copy
"""

import argparse
import sys
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.config import load_settings, today_in
from src.copy_generator import CredentialsError, generate_all, make_client
from src.brand import brand_settings
from src.export import export_approved
from src.image_builder import save_ad
from src.loader import CampaignItem, find_product_image, load_products, write_error_report
from src.review_queue import (
    APPROVED,
    PENDING,
    REJECTED,
    ReviewEntry,
    entry_from,
    load_queue,
    new_queue,
    save_queue,
    update_copy,
)

ROOT = Path(__file__).resolve().parent.parent


class QueueHasDecisions(RuntimeError):
    """Building would overwrite review decisions; pass force=True to do it anyway."""


@dataclass
class BuildSummary:
    reference_date: date
    in_review: int
    data_errors: int
    skipped: int
    copy_failures: int       # products left without text
    copy_reused: list[str]   # SKUs whose earlier text was kept because generation failed


def _earlier_copy(queue_path: Path) -> dict[str, ReviewEntry]:
    """Entries of the queue about to be replaced that have usable text."""
    if not queue_path.exists():
        return {}
    try:
        entries = load_queue(queue_path).entries
    except (ValueError, KeyError, TypeError):  # unreadable queue: nothing to reuse
        return {}
    return {e.sku: e for e in entries if e.headline and e.body and e.status != REJECTED}


def _reuse_copy(entry: ReviewEntry, old: ReviewEntry | None, copy_cfg: dict[str, Any]) -> bool:
    """Give a product whose generation failed its earlier text, if every fact
    the text could mention is unchanged. The entry still needs review."""
    if (old is None or entry.name_ar != old.name_ar or entry.days_left != old.days_left
            or entry.pricing() != old.pricing()):
        return False
    update_copy(entry, old.headline, old.body, copy_cfg)  # also repeats the copy checks
    entry.edited, entry.copy_model = old.edited, old.copy_model
    return True


def build(settings: dict[str, Any], root: Path, today: date, client, force: bool = False) -> BuildSummary:
    """Load products, build ads, generate copy and write a fresh review queue."""
    paths = settings["paths"]
    queue_path = root / paths["review_queue"]
    if queue_path.exists() and not force and load_queue(queue_path).has_decisions():
        raise QueueHasDecisions(
            f"{queue_path} already has review decisions; use --force to replace it"
        )

    loaded = load_products(root / paths["input_csv"], root / paths["product_images"], today)
    write_error_report(loaded.errors, root / paths["error_report"])

    # Copy first: a credentials problem stops the build before anything is written
    results, failures = generate_all(loaded.items, settings["copy_generator"], client)
    earlier = _earlier_copy(queue_path)
    copy_by_sku = {r.sku: r for r in results}
    failure_by_sku = {f.sku: f for f in failures}

    # Ads from earlier builds (e.g. products that have since expired) would be
    # confusing next to the new queue; this folder only holds generated files.
    ads_dir = root / paths["ads_output"]
    current = {f"{item.sku}.png" for item in loaded.items}
    if ads_dir.is_dir():
        for old in ads_dir.glob("*.png"):
            if old.name not in current:
                old.unlink()

    entries, reused = [], []
    for item in loaded.items:
        ad = save_ad(item, settings, root)
        entries.append(
            entry_from(
                item,
                ad.relative_to(root).as_posix(),
                copy_by_sku.get(item.sku),
                failure_by_sku.get(item.sku),
            )
        )
        if item.sku in failure_by_sku and _reuse_copy(entries[-1], earlier.get(item.sku), settings["copy_generator"]):
            reused.append(item.sku)
    save_queue(new_queue(entries, today), queue_path)
    return BuildSummary(today, len(entries), len(loaded.errors), len(loaded.skipped),
                        len(failures) - len(reused), reused)


def _item_from(entry: ReviewEntry, image_path: Path) -> CampaignItem:
    return CampaignItem(
        sku=entry.sku,
        name_ar=entry.name_ar,
        price=Decimal(entry.original_price),
        cost=Decimal(entry.cost) if entry.cost is not None else None,
        expiry_date=date.fromisoformat(entry.expiry_date),
        days_left=entry.days_left,
        image_path=image_path,
        pricing=entry.pricing(),
    )


@dataclass
class RefreshSummary:
    rebuilt: list[str]
    reapprove: list[str]      # were approved, but their ad changed: back to pending
    missing_image: list[str]  # no product image found; ad left as it was


def refresh_ads(settings: dict[str, Any], root: Path) -> RefreshSummary:
    """Rebuild every ad in the review queue from the current product images.

    Copy, prices and review decisions stay. The one exception: an approved ad
    whose image changed goes back to pending, because what the reviewer
    approved is no longer what would be published.
    """
    paths = settings["paths"]
    queue_path = root / paths["review_queue"]
    queue = load_queue(queue_path)
    summary = RefreshSummary([], [], [])
    for entry in queue.entries:
        image = find_product_image(root / paths["product_images"], entry.sku)
        if image is None:
            summary.missing_image.append(entry.sku)
            continue
        item = _item_from(entry, image)
        old_ad = root / entry.ad_image
        before = old_ad.read_bytes() if old_ad.is_file() else None
        new_ad = save_ad(item, settings, root)
        entry.ad_image = new_ad.relative_to(root).as_posix()
        summary.rebuilt.append(entry.sku)
        if entry.status == APPROVED and new_ad.read_bytes() != before:
            entry.status = PENDING
            entry.reviewed_at = None
            summary.reapprove.append(entry.sku)
    save_queue(queue, queue_path)
    return summary


@dataclass
class RetrySummary:
    written: list[str]
    failed: list[tuple[str, str]]  # (sku, error)


def needs_copy(entry: ReviewEntry) -> bool:
    """No text at all, and not rejected. Text the reviewer started is left alone."""
    return entry.status != REJECTED and not entry.headline.strip() and not entry.body.strip()


def retry_copy(settings: dict[str, Any], root: Path, client) -> RetrySummary:
    """Generate copy only for queue entries that have none; the rest is untouched."""
    queue_path = root / settings["paths"]["review_queue"]
    items = [_item_from(e, root / e.ad_image) for e in load_queue(queue_path).entries if needs_copy(e)]
    results, failures = generate_all(items, settings["copy_generator"], client)

    # Generating takes a while and the review page may have saved meanwhile:
    # apply to the current queue, and only where the text is still missing.
    asked = {i.sku: i.pricing for i in items}
    queue = load_queue(queue_path)
    current = {e.sku: e for e in queue.entries
               if e.sku in asked and needs_copy(e) and e.pricing() == asked[e.sku]}
    summary = RetrySummary([], [])
    for r in results:
        entry = current.get(r.sku)
        if entry is None:
            continue
        entry.headline, entry.body, entry.copy_model = r.headline, r.body, r.model
        entry.copy_issues = list(r.issues)
        entry.copy_error = None
        summary.written.append(r.sku)
    for f in failures:
        summary.failed.append((f.sku, f.error))
        if f.sku in current:
            current[f.sku].copy_error = f.error
    save_queue(queue, queue_path)
    return summary


def run_export(settings: dict[str, Any], root: Path, today: date) -> int:
    paths = settings["paths"]
    queue_path = root / paths["review_queue"]
    if not queue_path.exists():
        print(f"error: no review queue at {paths['review_queue']}; run build first", file=sys.stderr)
        return 1
    result = export_approved(
        load_queue(queue_path), root, root / paths["exports"], today,
        datetime.now(ZoneInfo(settings["timezone"])),
        brand_settings(settings), settings["image"].get("currency_label", ""),
    )
    folder = result.folder.relative_to(root).as_posix()
    print(f"date: {today}")
    print(f"exported: {len(result.exported)} -> {folder}")
    not_approved = sum(1 for _, reason, _ in result.skipped if reason == "not_approved")
    print(f"not approved yet: {not_approved}")
    for sku, reason, detail in result.skipped:
        if reason != "not_approved":
            print(f"  skipped {sku}: {reason} ({detail})")
    print(f"preview: {folder}/preview.html")
    print(f"details: {folder}/skipped.csv")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="build ads and copy, then write the review queue")
    b.add_argument("--date", type=date.fromisoformat,
                   help="treat this date as today (default: today in the configured timezone)")
    b.add_argument("--force", action="store_true", help="replace a queue that has review decisions")
    b.add_argument("--csv", help="products CSV to use instead of paths.input_csv (e.g. data/demo_products.csv)")
    e = sub.add_parser("export", help="export approved campaigns to a new folder")
    e.add_argument("--date", type=date.fromisoformat,
                   help="treat this date as today (default: today in the configured timezone)")
    sub.add_parser("refresh-ads", help="rebuild the queue's ad images from the current product images")
    sub.add_parser("retry-copy", help="generate copy only for queued products that have none")
    r = sub.add_parser("review", help="open the review page")
    r.add_argument("--no-browser", action="store_true", help="do not open the page automatically")
    args = parser.parse_args(argv)

    settings = load_settings(ROOT / "settings.yaml")

    if args.command == "build":
        today = args.date or today_in(settings["timezone"])
        if args.csv:
            if not (ROOT / args.csv).is_file():
                print(f"error: CSV not found: {args.csv}", file=sys.stderr)
                return 1
            settings["paths"]["input_csv"] = args.csv
        try:
            s = build(settings, ROOT, today, make_client(settings["copy_generator"]), args.force)
        except (QueueHasDecisions, CredentialsError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"products: {settings['paths']['input_csv']}")
        print(f"date: {s.reference_date}")
        print(f"in review: {s.in_review} (copy failed for {s.copy_failures}; write it in the review page)")
        if s.copy_reused:
            print(f"earlier text reused for {len(s.copy_reused)} (generation failed, same prices and days left): "
                  + ", ".join(s.copy_reused))
        print(f"data errors: {s.data_errors} -> {settings['paths']['error_report']}")
        print(f"skipped (more than 3 days left): {s.skipped}")
        return 0

    if args.command == "refresh-ads":
        if not (ROOT / settings["paths"]["review_queue"]).exists():
            print("error: no review queue; run build first", file=sys.stderr)
            return 1
        s = refresh_ads(settings, ROOT)
        print(f"ads rebuilt: {len(s.rebuilt)} -> {settings['paths']['ads_output']}")
        if s.reapprove:
            print(f"approved ads that changed, back to pending (approve them again): {', '.join(s.reapprove)}")
        if s.missing_image:
            print(f"no product image, ad not changed: {', '.join(s.missing_image)}")
        return 0

    if args.command == "retry-copy":
        queue_path = ROOT / settings["paths"]["review_queue"]
        if not queue_path.exists():
            print("error: no review queue; run build first", file=sys.stderr)
            return 1
        if not any(needs_copy(e) for e in load_queue(queue_path).entries):
            print("nothing to do: no queued product is missing its copy")
            return 0
        try:
            s = retry_copy(settings, ROOT, make_client(settings["copy_generator"]))
        except CredentialsError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"copy written: {len(s.written)} {', '.join(s.written)}".rstrip())
        for sku, error in s.failed:
            print(f"  failed {sku}: {error}")
        return 0

    if args.command == "export":
        return run_export(settings, ROOT, args.date or today_in(settings["timezone"]))

    from src.review_app import serve
    serve(settings, ROOT, open_browser=not args.no_browser)
    return 0


if __name__ == "__main__":
    sys.exit(main())
