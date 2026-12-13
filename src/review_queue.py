"""Human review queue: one entry per campaign item, stored as JSON.

Nothing is exported unless a person approved it here. Entries with flags
(price raised to cost, copy issues, failed copy generation) can only be
approved when the reviewer explicitly acknowledges them.
"""

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from src import rules
from src.copy_generator import CopyFailure, CopyResult, check_copy_facts
from src.formatting import format_price
from src.loader import CampaignItem

PENDING, APPROVED, REJECTED = "pending", "approved", "rejected"
STATUSES = (PENDING, APPROVED, REJECTED)
SCHEMA_VERSION = 1


class ReviewError(ValueError):
    """A review action is not allowed in the entry's current state."""


@dataclass
class ReviewEntry:
    sku: str
    name_ar: str
    expiry_date: str            # ISO date
    days_left: int              # at build time
    cost: Optional[str]
    original_price: str
    tier_percent: int           # discount tier from rules (before the cost floor)
    discounted_price: str
    final_price: str
    effective_percent: int      # discount shown in the ad
    cost_floor_applied: bool
    ad_image: str               # path relative to the project root (posix)
    headline: str = ""
    body: str = ""
    copy_model: str = ""
    copy_issues: list[str] = field(default_factory=list)
    copy_error: Optional[str] = None
    status: str = PENDING
    note: str = ""
    edited: bool = False
    reviewed_at: Optional[str] = None

    def pricing(self) -> rules.PriceResult:
        return rules.PriceResult(
            original_price=Decimal(self.original_price),
            discount_percent=self.tier_percent,
            discounted_price=Decimal(self.discounted_price),
            final_price=Decimal(self.final_price),
            cost_floor_applied=self.cost_floor_applied,
            effective_percent=self.effective_percent,
        )

    def flags(self) -> list[str]:
        """Points the reviewer must acknowledge before approving (shown in the UI)."""
        out = []
        if self.cost_floor_applied:
            out.append(
                f"رُفع السعر إلى التكلفة: الإعلان يعرض خصم {self.effective_percent}% "
                f"بدل {self.tier_percent}%"
            )
        if self.copy_error:
            out.append(f"تعذّر توليد النص تلقائيًا، اكتبه يدويًا ({self.copy_error})")
        out += [f"ملاحظة على النص: {issue}" for issue in self.copy_issues]
        return out


@dataclass
class ReviewQueue:
    built_at: str
    reference_date: str
    entries: list[ReviewEntry]

    def get(self, sku: str) -> ReviewEntry:
        for entry in self.entries:
            if entry.sku == sku:
                return entry
        raise KeyError(sku)

    def counts(self) -> dict[str, int]:
        return {s: sum(1 for e in self.entries if e.status == s) for s in STATUSES}

    def has_decisions(self) -> bool:
        return any(e.status != PENDING or e.edited for e in self.entries)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def entry_from(
    item: CampaignItem,
    ad_image: str,
    copy: Optional[CopyResult] = None,
    failure: Optional[CopyFailure] = None,
) -> ReviewEntry:
    p = item.pricing
    return ReviewEntry(
        sku=item.sku,
        name_ar=item.name_ar,
        expiry_date=item.expiry_date.isoformat(),
        days_left=item.days_left,
        cost=format_price(item.cost) if item.cost is not None else None,
        original_price=format_price(p.original_price),
        tier_percent=p.discount_percent,
        discounted_price=format_price(p.discounted_price),
        final_price=format_price(p.final_price),
        effective_percent=p.effective_percent,
        cost_floor_applied=p.cost_floor_applied,
        ad_image=ad_image,
        headline=copy.headline if copy else "",
        body=copy.body if copy else "",
        copy_model=copy.model if copy else "",
        copy_issues=list(copy.issues) if copy else [],
        copy_error=failure.error if failure else (None if copy else "no copy generated"),
    )


# --- review actions ------------------------------------------------------------

def update_copy(entry: ReviewEntry, headline: str, body: str, copy_cfg: dict[str, Any]) -> bool:
    """Apply the reviewer's text. Returns True if the text changed.

    Changed text is re-checked, marked as edited and sent back to pending."""
    headline, body = headline.strip(), body.strip()
    if (headline, body) == (entry.headline, entry.body):
        return False
    entry.headline, entry.body = headline, body
    entry.copy_issues = check_copy_facts(headline, body, entry.name_ar, entry.pricing(), copy_cfg)
    if headline and body:
        entry.copy_error = None
    entry.edited = True
    entry.status = PENDING
    entry.reviewed_at = None
    return True


def approve(entry: ReviewEntry, acknowledge: bool = False) -> None:
    if not entry.headline.strip() or not entry.body.strip():
        raise ReviewError("empty_copy")
    if entry.flags() and not acknowledge:
        raise ReviewError("needs_ack")
    entry.status = APPROVED
    entry.reviewed_at = _now()


def reject(entry: ReviewEntry) -> None:
    entry.status = REJECTED
    entry.reviewed_at = _now()


# --- storage -------------------------------------------------------------------

def new_queue(entries: list[ReviewEntry], reference_date: date) -> ReviewQueue:
    return ReviewQueue(built_at=_now(), reference_date=reference_date.isoformat(), entries=entries)


def save_queue(queue: ReviewQueue, path: Path) -> None:
    """Write atomically, so a crash never leaves a half-written queue."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": SCHEMA_VERSION, **asdict(queue)}
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def load_queue(path: Path) -> ReviewQueue:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if data.get("version") != SCHEMA_VERSION:
        raise ValueError(f"unsupported review queue version: {data.get('version')}")
    entries = [ReviewEntry(**e) for e in data["entries"]]
    for e in entries:
        if e.status not in STATUSES:
            raise ValueError(f"invalid status {e.status!r} for {e.sku}")
    return ReviewQueue(built_at=data["built_at"], reference_date=data["reference_date"], entries=entries)
