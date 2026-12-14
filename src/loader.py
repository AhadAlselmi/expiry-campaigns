"""Load the products CSV and split rows into campaign items, errors and skipped rows.

All discount math is delegated to src/rules.py.
"""

import csv
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

from src import rules

REQUIRED_COLUMNS = ("sku", "name_ar", "price", "expiry_date")
OPTIONAL_COLUMNS = ("cost",)
# A product image is <sku> plus one of these extensions, tried in this order.
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png")

# Error reasons (stable codes, used in the error report)
MISSING_SKU = "missing_sku"
DUPLICATE_SKU = "duplicate_sku"
MISSING_NAME = "missing_name"
INVALID_PRICE = "invalid_price"
INVALID_COST = "invalid_cost"
INVALID_DATE = "invalid_expiry_date"
EXPIRED = "expired"
MISSING_IMAGE = "missing_image"


def find_product_image(images_dir: Path, sku: str) -> Optional[Path]:
    for ext in IMAGE_EXTENSIONS:
        path = images_dir / f"{sku}{ext}"
        if path.is_file():
            return path
    return None


@dataclass(frozen=True)
class CampaignItem:
    sku: str
    name_ar: str
    price: Decimal
    cost: Optional[Decimal]
    expiry_date: date
    days_left: int
    image_path: Path
    pricing: rules.PriceResult


@dataclass(frozen=True)
class ErrorEntry:
    row: int  # line number in the CSV (header is line 1)
    sku: str
    reason: str
    detail: str


@dataclass(frozen=True)
class SkippedEntry:
    sku: str
    days_left: int


@dataclass
class LoadResult:
    items: list[CampaignItem] = field(default_factory=list)
    errors: list[ErrorEntry] = field(default_factory=list)
    skipped: list[SkippedEntry] = field(default_factory=list)


class CsvFormatError(ValueError):
    """The CSV file itself is unusable (e.g. required columns are missing)."""


def _parse_money(value: str) -> Decimal:
    amount = Decimal(value)
    if not amount.is_finite():
        raise InvalidOperation
    return amount


def load_products(csv_path: Path, images_dir: Path, today: date) -> LoadResult:
    """Read the CSV and classify each row.

    `today` must be the current date in the configured timezone (see config.today_in).
    """
    result = LoadResult()
    seen_skus: set[str] = set()

    # utf-8-sig accepts files saved by Excel with a BOM
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        columns = [c.strip() for c in (reader.fieldnames or [])]
        missing = [c for c in REQUIRED_COLUMNS if c not in columns]
        if missing:
            raise CsvFormatError(f"missing required columns: {', '.join(missing)}")
        reader.fieldnames = columns

        for row_number, raw in enumerate(reader, start=2):
            row = {k: (v or "").strip() for k, v in raw.items() if k is not None}

            def error(reason: str, detail: str = "") -> None:
                result.errors.append(ErrorEntry(row_number, row.get("sku", ""), reason, detail))

            sku = row.get("sku", "")
            if not sku:
                error(MISSING_SKU)
                continue
            if sku in seen_skus:
                error(DUPLICATE_SKU, "sku already appeared earlier in the file")
                continue
            seen_skus.add(sku)

            name = row.get("name_ar", "")
            if not name:
                error(MISSING_NAME)
                continue

            try:
                price = _parse_money(row["price"])
                if price <= 0:
                    raise InvalidOperation
            except (InvalidOperation, KeyError):
                error(INVALID_PRICE, f"value: {row.get('price', '')!r}")
                continue

            cost: Optional[Decimal] = None
            if row.get("cost"):
                try:
                    cost = _parse_money(row["cost"])
                    if cost < 0:
                        raise InvalidOperation
                except InvalidOperation:
                    error(INVALID_COST, f"value: {row['cost']!r}")
                    continue

            try:
                expiry = date.fromisoformat(row["expiry_date"])
            except ValueError:
                error(INVALID_DATE, f"value: {row['expiry_date']!r} (expected YYYY-MM-DD)")
                continue

            days = rules.days_left(expiry, today)
            if rules.is_expired(days):
                error(EXPIRED, f"days left: {days}")
                continue

            percent = rules.discount_percent(days)
            if percent is None:
                result.skipped.append(SkippedEntry(sku, days))
                continue

            image_path = find_product_image(images_dir, sku)
            if image_path is None:
                tried = " / ".join(IMAGE_EXTENSIONS)
                error(MISSING_IMAGE, f"expected: {(images_dir / sku).as_posix()} + {tried}")
                continue

            result.items.append(
                CampaignItem(
                    sku=sku,
                    name_ar=name,
                    price=price,
                    cost=cost,
                    expiry_date=expiry,
                    days_left=days,
                    image_path=image_path,
                    pricing=rules.final_price(price, percent, cost),
                )
            )

    return result


def write_error_report(errors: list[ErrorEntry], path: Path) -> None:
    """Write the error report as CSV (utf-8-sig so Excel shows Arabic correctly)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["row", "sku", "reason", "detail"])
        for e in errors:
            writer.writerow([e.row, e.sku, e.reason, e.detail])
