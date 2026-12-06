from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Iterable

from app.utils.datetime import APP_DISPLAY_TZ


def _datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _date(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    parsed = _datetime(value)
    return parsed.date() if parsed else None


def _completion_date(value: Any) -> date | None:
    """Mongo stores completion timestamps as UTC-naive; chart days use Cuba time."""
    parsed = _datetime(value)
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(APP_DISPLAY_TZ).date()


def local_date_in_range(value: Any, start: datetime | str | None, end: datetime | str | None) -> bool:
    day = _completion_date(value)
    if day is None:
        return False
    start_day = _date(start)
    end_day = _date(end)
    return not ((start_day and day < start_day) or (end_day and day > end_day))


def _add_value(series: dict[str, dict[str, dict[str, Any]]], currency: str, day: str, field: str, value: float | None) -> None:
    if value is None:
        return
    point = series.setdefault(currency, {}).setdefault(day, {
        "date": day,
        "label": day,
        "store_gain": None,
        "courier_expense": None,
        "total": None,
    })
    point[field] = round(float(point[field] or 0) + value, 2)


def completed_delivery_chart(
    orders: Iterable[dict[str, Any]],
    *,
    start: datetime | str | None = None,
    end: datetime | str | None = None,
) -> dict[str, Any]:
    """Daily delivered-order amounts, split into separate currency series."""
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    start_date = _date(start)
    end_date = _date(end)
    mixed_currency_orders = 0

    for order in orders:
        if order.get("assignment_status") != "closed" or order.get("status") != "completed":
            continue
        completed_day = _completion_date(order.get("completed_at"))
        if not completed_day:
            continue
        if (start_date and completed_day < start_date) or (end_date and completed_day > end_date):
            continue

        day = completed_day.isoformat()
        delivery_currency = str(order.get("delivery_currency") or "CUP").strip().upper() or "CUP"
        fee_currency = str(order.get("fee_currency") or delivery_currency).strip().upper() or delivery_currency
        delivery_price = float(order.get("delivery_price") or 0)
        fee_amount = float(order.get("fee_amount") or 0)
        same_currency = delivery_currency == fee_currency
        is_qvapay = order.get("payment_method") == "qvapay"

        if same_currency:
            # QvaPay's delivery price is the gross amount charged to the buyer.
            store_gain = delivery_price - fee_amount if is_qvapay else delivery_price
            # The total is always the store gain plus the courier's expense.
            # For QvaPay, store_gain is net of the fee, so this still equals the
            # gross delivery price. For other methods it adds the two amounts.
            total = store_gain + fee_amount
        else:
            mixed_currency_orders += 1
            # A QvaPay net gain cannot be calculated across currencies without conversion.
            store_gain = None if is_qvapay else delivery_price
            total = None

        _add_value(grouped, delivery_currency, day, "store_gain", store_gain)
        _add_value(grouped, fee_currency, day, "courier_expense", fee_amount)
        _add_value(grouped, delivery_currency, day, "total", total)

    return {
        "series": [
            {
                "currency": currency,
                "points": [points[day] for day in sorted(points)],
            }
            for currency, points in sorted(grouped.items())
        ],
        "mixed_currency_orders": mixed_currency_orders,
    }
