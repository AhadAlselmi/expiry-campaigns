"""Discount rules for expiry campaigns.

This module is the single source of truth for every discount formula.
Do not duplicate these rules anywhere else in the codebase.
"""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Optional

# Days left -> discount percentage. Products outside this table get no campaign.
DISCOUNT_BY_DAYS_LEFT = {
    3: 20,
    2: 30,
    1: 40,
}

MAX_CAMPAIGN_DAYS = max(DISCOUNT_BY_DAYS_LEFT)

_CENT = Decimal("0.01")


def days_left(expiry_date: date, today: date) -> int:
    """Whole days between today and the expiry date (negative if already expired).

    `today` must already be the current date in the configured timezone
    (Asia/Riyadh); this function does no timezone conversion itself.
    """
    return (expiry_date - today).days


def is_expired(days: int) -> bool:
    """0 or fewer days left: excluded and listed in the error report."""
    return days <= 0


def discount_percent(days: int) -> Optional[int]:
    """Discount percentage for the given days left, or None if not in a campaign."""
    return DISCOUNT_BY_DAYS_LEFT.get(days)


@dataclass(frozen=True)
class PriceResult:
    original_price: Decimal
    discount_percent: int
    discounted_price: Decimal  # price after discount, before the cost floor
    final_price: Decimal       # price shown in the campaign
    cost_floor_applied: bool   # True if the cost floor raised the price; flag in review
    effective_percent: int     # real discount after the cost floor, rounded down (shown in ads)


def final_price(price: Decimal, percent: int, cost: Optional[Decimal] = None) -> PriceResult:
    """Apply the discount, never going below cost (when cost is provided).

    If cost is above the original price, the original price is kept and the
    result is still flagged, so the campaign never raises the price.
    """
    if price <= 0:
        raise ValueError("price must be positive")
    if not 0 < percent < 100:
        raise ValueError("percent must be between 0 and 100")

    discounted = (price * (Decimal(100) - Decimal(percent)) / Decimal(100)).quantize(
        _CENT, rounding=ROUND_HALF_UP
    )
    final = discounted
    floor_applied = False
    if cost is not None and discounted < cost:
        final = min(cost, price)
        floor_applied = True

    return PriceResult(
        original_price=price,
        discount_percent=percent,
        discounted_price=discounted,
        final_price=final,
        cost_floor_applied=floor_applied,
        effective_percent=effective_percent(price, final),
    )


def effective_percent(original: Decimal, final: Decimal) -> int:
    """Real discount from original to final price, rounded down so ads never overstate it."""
    if original <= 0:
        raise ValueError("original price must be positive")
    if final >= original:
        return 0
    pct = (original - final) * Decimal(100) / original
    return int(pct.to_integral_value(rounding=ROUND_FLOOR))
