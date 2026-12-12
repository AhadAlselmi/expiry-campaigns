from datetime import date
from decimal import Decimal

import pytest

from src.rules import (
    DISCOUNT_BY_DAYS_LEFT,
    days_left,
    discount_percent,
    effective_percent,
    final_price,
    is_expired,
)

TODAY = date(2026, 12, 12)


# --- days_left -------------------------------------------------------------

@pytest.mark.parametrize(
    "expiry, expected",
    [
        (date(2026, 12, 15), 3),
        (date(2026, 12, 13), 1),
        (date(2026, 12, 12), 0),
        (date(2026, 12, 10), -2),
        (date(2027, 1, 1), 20),  # crosses year boundary
    ],
)
def test_days_left(expiry, expected):
    assert days_left(expiry, TODAY) == expected


# --- is_expired ------------------------------------------------------------

@pytest.mark.parametrize("days, expected", [(1, False), (0, True), (-5, True)])
def test_is_expired(days, expected):
    assert is_expired(days) is expected


# --- discount_percent ------------------------------------------------------

@pytest.mark.parametrize("days, expected", [(3, 20), (2, 30), (1, 40)])
def test_discount_percent_campaign_days(days, expected):
    assert discount_percent(days) == expected


@pytest.mark.parametrize("days", [4, 10, 0, -1])
def test_discount_percent_outside_campaign_is_none(days):
    assert discount_percent(days) is None


def test_discount_table_matches_project_rules():
    assert DISCOUNT_BY_DAYS_LEFT == {3: 20, 2: 30, 1: 40}


# --- final_price -----------------------------------------------------------

def test_final_price_basic_discount():
    r = final_price(Decimal("6.50"), 20, Decimal("4.00"))
    assert r.discounted_price == Decimal("5.20")
    assert r.final_price == Decimal("5.20")
    assert r.cost_floor_applied is False


def test_final_price_without_cost():
    r = final_price(Decimal("9.00"), 30)
    assert r.final_price == Decimal("6.30")
    assert r.cost_floor_applied is False


def test_final_price_equal_to_cost_is_not_flagged():
    r = final_price(Decimal("5.00"), 40, Decimal("3.00"))
    assert r.final_price == Decimal("3.00")
    assert r.cost_floor_applied is False


def test_final_price_never_below_cost_and_flagged():
    r = final_price(Decimal("18.00"), 40, Decimal("15.00"))
    assert r.discounted_price == Decimal("10.80")
    assert r.final_price == Decimal("15.00")
    assert r.cost_floor_applied is True


def test_final_price_cost_above_price_keeps_original_price():
    r = final_price(Decimal("10.00"), 20, Decimal("12.00"))
    assert r.final_price == Decimal("10.00")
    assert r.cost_floor_applied is True


def test_final_price_rounds_half_up_to_cents():
    # 3.33 * 0.7 = 2.331 -> 2.33 ; 0.05 * 0.7 = 0.035 -> 0.04
    assert final_price(Decimal("3.33"), 30).final_price == Decimal("2.33")
    assert final_price(Decimal("0.05"), 30).final_price == Decimal("0.04")


@pytest.mark.parametrize("price", [Decimal("0"), Decimal("-1")])
def test_final_price_rejects_non_positive_price(price):
    with pytest.raises(ValueError):
        final_price(price, 20)


@pytest.mark.parametrize("percent", [0, 100, -10])
def test_final_price_rejects_invalid_percent(percent):
    with pytest.raises(ValueError):
        final_price(Decimal("10"), percent)


# --- effective_percent -----------------------------------------------------

def test_effective_percent_equals_tier_without_floor():
    assert final_price(Decimal("6.50"), 20, Decimal("4.00")).effective_percent == 20
    assert final_price(Decimal("12.00"), 40).effective_percent == 40


def test_effective_percent_after_cost_floor_is_real_discount():
    # 18.00 -> 15.00 is 16.67% off, rounded down to 16 (never overstated)
    assert final_price(Decimal("18.00"), 40, Decimal("15.00")).effective_percent == 16


def test_effective_percent_zero_when_cost_above_price():
    assert final_price(Decimal("10.00"), 20, Decimal("12.00")).effective_percent == 0


@pytest.mark.parametrize(
    "original, final, expected",
    [
        (Decimal("10"), Decimal("7"), 30),
        (Decimal("3"), Decimal("2"), 33),     # 33.33 -> 33
        (Decimal("10"), Decimal("10"), 0),
        (Decimal("10"), Decimal("11"), 0),
    ],
)
def test_effective_percent(original, final, expected):
    assert effective_percent(original, final) == expected


def test_effective_percent_rejects_non_positive_original():
    with pytest.raises(ValueError):
        effective_percent(Decimal("0"), Decimal("0"))
