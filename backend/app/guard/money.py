"""Amounts and currencies. Money is counted in whole paise (or cents), never as a fraction."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

CURRENCIES = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "AUD": "A$", "CAD": "C$", "SGD": "S$", "AED": "AED "}

SPOKEN = {
    "RS": "INR",
    "RUPEE": "INR",
    "RUPEES": "INR",
    "₹": "INR",
    "€": "EUR",
    "£": "GBP",
}  # "$" can mean four of them


class PaymentProblem(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def to_minor(amount: Any) -> int:
    """Rupees to paise. Refuses fractions of a paisa instead of rounding them away."""
    try:
        minor = Decimal(str(amount)) * 100
    except InvalidOperation:
        raise PaymentProblem("the amount is not a number", 422) from None
    if not minor.is_finite() or minor <= 0 or minor != minor.to_integral_value() or minor > 10**12:
        raise PaymentProblem("the amount must be positive, with at most two decimals", 422)
    return int(minor)


def fmt(minor: int, currency: str) -> str:
    return f"{CURRENCIES.get(currency, currency + ' ')}{minor // 100:,}.{minor % 100:02d}"


def currency_of(args: dict[str, Any]) -> str:
    """Only currencies with two decimals. 500 yen is 500, not 50000: counted like rupees, a customer would
    be charged a hundred times too much."""
    c = str(args.get("currency") or "INR").strip().upper()
    c = SPOKEN.get(c.rstrip("."), c)
    if c not in CURRENCIES:
        raise PaymentProblem(f"that currency is not supported; use one of {', '.join(CURRENCIES)}", 422)
    return c
