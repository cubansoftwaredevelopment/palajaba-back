from datetime import datetime
from typing import Any, Literal, NamedTuple

from app.database import (
    get_catalog_products_collection,
    get_orders_collection,
    get_seller_profile_views_collection,
)
from app.seller_statistics.schemas import PeriodComparison
from app.orders.utils import compute_order_products_revenue
from app.utils.datetime import to_utc_naive, utc_now

Granularity = Literal["daily", "weekly", "monthly"]


async def ensure_seller_stats_indexes() -> None:
    views = get_seller_profile_views_collection()
    await views.create_index([("seller_id", 1), ("viewed_at", -1)])
    await views.create_index([("seller_id", 1), ("province_id", 1), ("municipality_id", 1)])

    orders = get_orders_collection()
    await orders.create_index([("seller_id", 1), ("status", 1), ("completed_at", -1)])
    await orders.create_index(
        [("seller_id", 1), ("status", 1), ("payment_currency", 1)],
        name="seller_completed_payment_currency",
    )

    products = get_catalog_products_collection()
    await products.create_index(
        [("seller_id", 1), ("is_available", 1), ("view_only", 1)],
        name="seller_active_products",
    )

    await backfill_order_collected_totals()


async def backfill_order_collected_totals() -> int:
    """Persiste collected_total en pedidos completados legacy (solo productos, sin domicilio)."""
    orders = get_orders_collection()
    cursor = orders.find(
        {
            "status": "completed",
            "$or": [
                {"collected_total": {"$exists": False}},
                {"collected_total": None},
            ],
        },
        projection={
            "status": 1,
            "items": 1,
            "payment_currency": 1,
        },
    )

    updated = 0
    async for doc in cursor:
        revenue = compute_order_products_revenue(doc)
        if revenue is None:
            continue
        _, amount = revenue
        await orders.update_one(
            {"_id": doc["_id"]},
            {"$set": {"collected_total": amount}},
        )
        updated += 1
    return updated


async def record_profile_view(
    seller_id: str,
    *,
    province_id: str | None = None,
    municipality_id: str | None = None,
) -> None:
    now = to_utc_naive(utc_now())
    document: dict[str, Any] = {"seller_id": seller_id, "viewed_at": now}
    if province_id:
        document["province_id"] = province_id
    if municipality_id:
        document["municipality_id"] = municipality_id
    await get_seller_profile_views_collection().insert_one(document)


class ComparisonWindow(NamedTuple):
    current_start: datetime
    current_end: datetime
    previous_start: datetime
    previous_end: datetime
    period_label: str
    previous_period_label: str
    comparison_label: str


def compute_change_percent(current: float, previous: float) -> float:
    if previous == 0:
        if current == 0:
            return 0.0
        return 100.0
    return round((current - previous) / previous * 100, 1)


def build_period_comparison(
    current_total: float,
    previous_total: float,
    window: ComparisonWindow,
    *,
    available: bool,
) -> PeriodComparison:
    if not available:
        return PeriodComparison(
            current_total=current_total,
            previous_total=previous_total,
            change_percent=None,
            comparison_available=False,
            period_label=window.period_label,
            previous_period_label=window.previous_period_label,
            comparison_label=window.comparison_label,
            direction="unavailable",
        )

    change_percent = compute_change_percent(current_total, previous_total)
    if change_percent > 0:
        direction: Literal["up", "down", "flat", "unavailable"] = "up"
    elif change_percent < 0:
        direction = "down"
    else:
        direction = "flat"

    return PeriodComparison(
        current_total=current_total,
        previous_total=previous_total,
        change_percent=change_percent,
        comparison_available=True,
        period_label=window.period_label,
        previous_period_label=window.previous_period_label,
        comparison_label=window.comparison_label,
        direction=direction,
    )
