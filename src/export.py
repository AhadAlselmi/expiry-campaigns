"""Export approved campaigns.

Only entries a reviewer approved are exported, and each one is checked again
on the export day, because time passes between review and export:
- the product must not have expired (rules.is_expired)
- the discount tier for today's days left must still be the one the ad was
  built with; otherwise the ad shows an out-of-date discount and must be rebuilt
- the stored prices must match what rules.final_price gives for the stored
  price, tier and cost (guards against hand edits of the queue file)
- the ad image must exist

Every export goes to a new folder; earlier exports are never overwritten.
The folder also gets preview.html, which shows the exported ads the way
customers will see them (store logo, ad image, headline, text and price).
"""

import csv
import json
import shutil
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from typing import Any

from src import rules
from src.brand import DEFAULT_BRAND, final_ads_page
from src.review_queue import APPROVED, ReviewEntry, ReviewQueue

CAMPAIGN_FIELDS = [
    "sku", "name_ar", "original_price", "final_price", "discount_percent", "price_raised_to_cost",
    "expiry_date", "days_left", "headline", "body", "ad_image", "copy_model", "edited_by_reviewer",
    "reviewer_note", "approved_at",
]

# Skip reasons (stable codes)
NOT_APPROVED = "not_approved"
EXPIRED = "expired"
TIER_CHANGED = "discount_tier_changed"
PRICE_MISMATCH = "price_mismatch"
MISSING_AD = "missing_ad_image"


@dataclass
class ExportResult:
    folder: Path
    exported: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str, str]] = field(default_factory=list)  # (sku, reason, detail)


def check_entry(entry: ReviewEntry, today: date, root: Path) -> tuple[str, str] | None:
    """Return (reason, detail) if the entry must not be exported, else None."""
    if entry.status != APPROVED:
        return NOT_APPROVED, f"status: {entry.status}"

    days = rules.days_left(date.fromisoformat(entry.expiry_date), today)
    if rules.is_expired(days):
        return EXPIRED, f"days left: {days}"
    tier = rules.discount_percent(days)
    if tier != entry.tier_percent:
        return TIER_CHANGED, f"built with {entry.tier_percent}%, today's tier is {tier}% ({days} days left); rebuild"

    cost = Decimal(entry.cost) if entry.cost is not None else None
    expected = rules.final_price(Decimal(entry.original_price), entry.tier_percent, cost)
    if expected != entry.pricing():
        return PRICE_MISMATCH, f"stored {entry.final_price}, rules give {expected.final_price}"

    if not (root / entry.ad_image).is_file():
        return MISSING_AD, f"expected: {entry.ad_image}"
    return None


def _row(entry: ReviewEntry, days_left: int, ad_name: str) -> dict[str, object]:
    return {
        "sku": entry.sku,
        "name_ar": entry.name_ar,
        "original_price": entry.original_price,
        "final_price": entry.final_price,
        "discount_percent": entry.effective_percent,
        "price_raised_to_cost": entry.cost_floor_applied,
        "expiry_date": entry.expiry_date,
        "days_left": days_left,
        "headline": entry.headline,
        "body": entry.body,
        "ad_image": f"ads/{ad_name}",
        "copy_model": entry.copy_model,
        "edited_by_reviewer": entry.edited,
        "reviewer_note": entry.note,
        "approved_at": entry.reviewed_at,
    }


def _new_folder(exports_dir: Path, now: datetime) -> Path:
    base = now.strftime("%Y-%m-%d_%H%M%S")
    folder, n = exports_dir / base, 1
    while folder.exists():
        n += 1
        folder = exports_dir / f"{base}_{n}"
    folder.mkdir(parents=True)
    return folder


def export_approved(queue: ReviewQueue, root: Path, exports_dir: Path, today: date,
                    now: datetime, brand: dict[str, Any] | None = None, currency: str = "") -> ExportResult:
    folder = _new_folder(exports_dir, now)
    (folder / "ads").mkdir()
    result = ExportResult(folder)
    rows = []
    exported_entries = []

    for entry in queue.entries:
        problem = check_entry(entry, today, root)
        if problem:
            result.skipped.append((entry.sku, *problem))
            continue
        ad_name = f"{entry.sku}.png"
        shutil.copy2(root / entry.ad_image, folder / "ads" / ad_name)
        days = rules.days_left(date.fromisoformat(entry.expiry_date), today)
        rows.append(_row(entry, days, ad_name))
        result.exported.append(entry.sku)
        exported_entries.append(entry)

    # utf-8-sig so Excel shows Arabic correctly
    with open(folder / "campaigns.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CAMPAIGN_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    with open(folder / "campaigns.json", "w", encoding="utf-8") as f:
        json.dump({"export_date": today.isoformat(), "campaigns": rows}, f, ensure_ascii=False, indent=2)
    with open(folder / "skipped.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["sku", "reason", "detail"])
        writer.writerows(result.skipped)

    brand = brand or DEFAULT_BRAND
    logo_src = ""
    logo = (root / brand["logo"]) if brand.get("logo") else None
    if logo and logo.is_file():
        logo_src = "logo" + logo.suffix
        shutil.copy2(logo, folder / logo_src)
    page = final_ads_page(exported_entries, brand, lambda e: f"ads/{e.sku}.png", logo_src, currency,
                          "الإعلانات المعتمدة", f"<div>تاريخ التصدير: {today:%d/%m/%Y}</div>")
    (folder / "preview.html").write_text(page, encoding="utf-8")
    return result
