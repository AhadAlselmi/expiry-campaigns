"""Build a demo products CSV whose expiry dates are relative to a chosen day.

The sample CSV has fixed dates, so it goes stale after a few days. This makes
a copy (the sample itself is never changed) with expiry dates moved so that,
on the demo day, the products are in the intended state.

Modes:
- "all":   every product gets 1-3 days left (cycling 3, 2, 1), so every
           product with an image gets an ad.
- "mixed": keeps each product's offset from the sample's reference date, so
           the demo shows every case: 3/2/1 days, expired (error report) and
           more than 3 days (skipped).
Discount rules are untouched: they still come from src/rules.py at build time.
"""

import csv
from datetime import date, timedelta
from pathlib import Path

MODES = ("all", "mixed")
ALL_MODE_OFFSETS = (3, 2, 1)


def shift_rows(rows: list[dict[str, str]], demo_day: date, mode: str,
               sample_reference: date) -> list[dict[str, str]]:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    out = []
    for i, row in enumerate(rows):
        if mode == "all":
            offset = ALL_MODE_OFFSETS[i % len(ALL_MODE_OFFSETS)]
        else:
            offset = (date.fromisoformat(row["expiry_date"].strip()) - sample_reference).days
        out.append({**row, "expiry_date": (demo_day + timedelta(days=offset)).isoformat()})
    return out


def make_demo_csv(sample_csv: Path, out_csv: Path, demo_day: date, mode: str,
                  sample_reference: date) -> int:
    """Write the demo CSV; returns the number of products written."""
    if sample_csv.resolve() == out_csv.resolve():
        raise ValueError("the demo CSV must not overwrite the sample CSV")
    with open(sample_csv, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = [c.strip() for c in reader.fieldnames or []]
        reader.fieldnames = fieldnames
        rows = [{k: (v or "").strip() for k, v in r.items()} for r in reader]

    shifted = shift_rows(rows, demo_day, mode, sample_reference)
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with open(out_csv, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(shifted)
    return len(shifted)
