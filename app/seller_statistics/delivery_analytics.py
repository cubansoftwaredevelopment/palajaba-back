from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable

from app.mensajeros.analytics import completed_delivery_chart


def completed_delivery_chart_for_seller(
    orders: Iterable[dict[str, Any]],
    assignments: Iterable[dict[str, Any]],
    *,
    seller_id: str,
    start: datetime | str | None = None,
    end: datetime | str | None = None,
) -> dict[str, Any]:
    """Build the delivery chart from completed orders assigned by this seller."""
    expected_seller_id = str(seller_id)
    assignments_by_order: dict[str, dict[str, Any]] = {}

    for assignment in assignments:
        if str(assignment.get("seller_id") or "") != expected_seller_id:
            continue
        if assignment.get("status") != "closed":
            continue
        order_id = str(assignment.get("order_id") or "")
        if order_id:
            assignments_by_order.setdefault(order_id, assignment)

    chart_orders: list[dict[str, Any]] = []
    for order in orders:
        if order.get("status") != "completed" or not order.get("delivery_requested"):
            continue
        order_seller_id = order.get("seller_id")
        if order_seller_id is not None and str(order_seller_id) != expected_seller_id:
            continue
        assignment = assignments_by_order.get(str(order.get("_id") or order.get("id") or ""))
        if not assignment:
            continue
        chart_orders.append({
            **order,
            "assignment_status": assignment.get("status"),
            "fee_amount": assignment.get("fee_amount"),
            "fee_currency": assignment.get("fee_currency"),
        })

    return completed_delivery_chart(chart_orders, start=start, end=end)
