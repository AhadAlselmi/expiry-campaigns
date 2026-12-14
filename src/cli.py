"""Command line entry point.

    python -m src.cli build [--date YYYY-MM-DD] [--force] [--csv PATH]
    python -m src.cli review
"""

import argparse
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from src.config import load_settings, today_in
from src.copy_generator import CredentialsError, generate_all, make_client
from src.image_builder import save_ad
from src.loader import load_products, write_error_report
from src.review_queue import entry_from, load_queue, new_queue, save_queue

ROOT = Path(__file__).resolve().parent.parent


class QueueHasDecisions(RuntimeError):
    """Building would overwrite review decisions; pass force=True to do it anyway."""


@dataclass
class BuildSummary:
    reference_date: date
    in_review: int
    data_errors: int
    skipped: int
    copy_failures: int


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

    entries = []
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
    save_queue(new_queue(entries, today), queue_path)
    return BuildSummary(today, len(entries), len(loaded.errors), len(loaded.skipped), len(failures))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="build ads and copy, then write the review queue")
    b.add_argument("--date", type=date.fromisoformat,
                   help="treat this date as today (default: today in the configured timezone)")
    b.add_argument("--force", action="store_true", help="replace a queue that has review decisions")
    b.add_argument("--csv", help="products CSV to use instead of paths.input_csv (e.g. data/demo_products.csv)")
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
        print(f"data errors: {s.data_errors} -> {settings['paths']['error_report']}")
        print(f"skipped (more than 3 days left): {s.skipped}")
        return 0

    from src.review_app import serve
    serve(settings, ROOT, open_browser=not args.no_browser)
    return 0


if __name__ == "__main__":
    sys.exit(main())
