"""Display formatting shared by the image builder and the copy generator."""

from datetime import date
from decimal import Decimal


def format_price(amount: Decimal) -> str:
    return f"{amount:.2f}"


def format_date(value: date) -> str:
    """DD/MM/YYYY, the usual format in Saudi Arabia."""
    return f"{value.day:02d}/{value.month:02d}/{value.year}"
