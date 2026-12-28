import calendar
from datetime import UTC, date, datetime

from datetime import timedelta

from fastapi import APIRouter, Depends, Query

from app.auth.utils import require_admin
from app.seller_statistics.stats import Granularity
from app.statistics_admin import devices as devices_service
from app.statistics_admin import orders as order_stats_service
from app.statistics_admin import products as product_stats_service
from app.statistics_admin import stats as stats_service
from app.statistics_admin import traffic as traffic_service
from app.statistics_admin.schemas import (
    AdminBusinessesByProvince,
    AdminDeliveryMap,
    AdminDeviceStats,
    AdminOrdersByLocation,
    AdminOrdersChart,
    AdminRevenueChart,
    AdminSalesChart,
    AdminStatsSummary,
    AdminTopBusinesses,
    AdminTopPopularProducts,
    AdminTopSoldProducts,
    AdminTrafficByLocation,
    AdminTrafficChart,
    AdminTrafficPatterns,
    DevicePresenceRequest,
    DevicePresenceResult,
    MarketplaceVisitRecordResult,
    MarketplaceVisitRequest,
    OrdersGranularity,
    TrafficGranularity,
)
from app.statistics_admin.utils import parse_inclusive_dates
from app.utils.rate_limit import rate_limit

router = APIRouter(prefix="/api/admin", tags=["statistics"])
public_router = APIRouter(prefix="/api/marketplace", tags=["statistics"])
_analytics_limit = Depends(rate_limit("public-analytics", limit=60, window=timedelta(seconds=30)))


def _resolved_window(start: date | None, end: date | None):
    return parse_inclusive_dates(start, end)


def _chart_bounds(granularity: str, year: int | None, month: int | None, start: date | None, end: date | None):
    window = _resolved_window(start, end)
    now = datetime.now(UTC)
    target_year = year if year is not None else now.year
    target_month = month if month is not None else now.month
    use_default_month = window is None and granularity != "monthly"
    return (
        None if not use_default_month else target_year,
        None if not use_default_month else target_month,
        None if window is None else window[0],
        None if window is None else window[1],
    )


@router.get("/stats/summary", response_model=AdminStatsSummary)
async def stats_summary(
    granularity: Granularity | None = Query(default=None),
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    window = _resolved_window(start, end)
    bounds = await stats_service.resolve_admin_window(
        granularity=granularity,
        year=year,
        month=month,
        start=None if window is None else window[0],
        end=None if window is None else window[1],
    )
    if bounds is None:
        now = datetime.now(UTC)
        bounds = await stats_service.resolve_admin_window(
            granularity=None,
            year=now.year,
            month=now.month,
            start=None,
            end=None,
        )
    assert bounds is not None
    return await stats_service.get_stats_summary(bounds[0], bounds[1])


@router.get("/stats/businesses-by-province", response_model=AdminBusinessesByProvince)
async def businesses_by_province(
    granularity: Granularity | None = Query(default=None),
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    window = _resolved_window(start, end)
    bounds = await stats_service.resolve_admin_window(
        granularity=granularity,
        year=year,
        month=month,
        start=None if window is None else window[0],
        end=None if window is None else window[1],
    )
    if bounds is None:
        return await stats_service.get_businesses_by_province()
    return await stats_service.get_businesses_by_province(bounds[0], bounds[1])


@router.get("/stats/revenue", response_model=AdminRevenueChart)
async def stats_revenue(
    granularity: Granularity,
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    chart_year, chart_month, range_start, range_end = _chart_bounds(granularity, year, month, start, end)
    return await stats_service.get_revenue_chart(
        granularity=granularity,
        year=chart_year,
        month=chart_month,
        start=range_start,
        end=range_end,
    )


@router.get("/stats/traffic", response_model=AdminTrafficChart)
async def stats_traffic(
    granularity: TrafficGranularity,
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    chart_year, chart_month, range_start, range_end = _chart_bounds(granularity, year, month, start, end)
    return await traffic_service.get_traffic_chart(
        granularity=granularity,
        year=chart_year,
        month=chart_month,
        start=range_start,
        end=range_end,
    )


@router.get("/stats/traffic/locations", response_model=AdminTrafficByLocation)
async def stats_traffic_locations(
    granularity: TrafficGranularity = Query(default="daily"),
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    chart_year, chart_month, range_start, range_end = _chart_bounds(granularity, year, month, start, end)
    range_start, range_end, chart_year, chart_month = await traffic_service.resolve_traffic_window(
        granularity=granularity,
        year=chart_year,
        month=chart_month,
        start=range_start,
        end=range_end,
    )
    return await traffic_service.get_traffic_by_location(
        year=chart_year if chart_year is not None else range_start.year,
        month=chart_month if chart_month is not None else range_start.month,
        start=range_start,
        end=range_end,
    )


@router.get("/stats/traffic/patterns", response_model=AdminTrafficPatterns)
async def stats_traffic_patterns(
    granularity: TrafficGranularity = Query(default="daily"),
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    chart_year, chart_month, range_start, range_end = _chart_bounds(granularity, year, month, start, end)
    range_start, range_end, chart_year, chart_month = await traffic_service.resolve_traffic_window(
        granularity=granularity,
        year=chart_year,
        month=chart_month,
        start=range_start,
        end=range_end,
    )
    return await traffic_service.get_traffic_patterns(
        year=chart_year if chart_year is not None else range_start.year,
        month=chart_month if chart_month is not None else range_start.month,
        start=range_start,
        end=range_end,
    )


@router.get("/stats/orders", response_model=AdminOrdersChart)
async def stats_orders(
    granularity: OrdersGranularity,
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    chart_year, chart_month, range_start, range_end = _chart_bounds(granularity, year, month, start, end)
    return await order_stats_service.get_orders_chart(
        granularity=granularity,
        year=chart_year,
        month=chart_month,
        start=range_start,
        end=range_end,
    )


@router.get("/stats/orders/sales", response_model=AdminSalesChart)
async def stats_order_sales(
    granularity: OrdersGranularity,
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    chart_year, chart_month, range_start, range_end = _chart_bounds(granularity, year, month, start, end)
    return await order_stats_service.get_sales_chart(
        granularity=granularity,
        year=chart_year,
        month=chart_month,
        start=range_start,
        end=range_end,
    )


@router.get("/stats/devices", response_model=AdminDeviceStats)
async def stats_devices(
    granularity: OrdersGranularity,
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    window = _resolved_window(start, end)
    if window is None:
        window = devices_service.default_device_window(granularity, year, month)
    assert window is not None
    return await devices_service.get_device_stats(
        granularity=granularity,
        start=window[0],
        end=window[1],
    )


@router.get("/stats/orders/top-businesses", response_model=AdminTopBusinesses)
async def stats_orders_top_businesses(
    granularity: OrdersGranularity = Query(default="monthly"),
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    chart_year, chart_month, range_start, range_end = _chart_bounds(granularity, year, month, start, end)
    return await order_stats_service.get_top_businesses(
        granularity=granularity,
        year=chart_year,
        month=chart_month,
        start=range_start,
        end=range_end,
    )


@router.get("/stats/products/sold", response_model=AdminTopSoldProducts)
async def stats_top_sold_products(
    granularity: OrdersGranularity = Query(default="monthly"),
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    chart_year, chart_month, range_start, range_end = _chart_bounds(granularity, year, month, start, end)
    return await product_stats_service.get_top_sold_products(
        granularity=granularity,
        year=chart_year,
        month=chart_month,
        start=range_start,
        end=range_end,
    )


@router.get("/stats/products/popular", response_model=AdminTopPopularProducts)
async def stats_top_popular_products(
    granularity: OrdersGranularity = Query(default="monthly"),
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    chart_year, chart_month, range_start, range_end = _chart_bounds(granularity, year, month, start, end)
    return await product_stats_service.get_top_popular_products(
        granularity=granularity,
        year=chart_year,
        month=chart_month,
        start=range_start,
        end=range_end,
    )


@router.get("/stats/orders/delivery-map", response_model=AdminDeliveryMap)
async def stats_orders_delivery_map(
    granularity: OrdersGranularity = Query(default="monthly"),
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    chart_year, chart_month, range_start, range_end = _chart_bounds(granularity, year, month, start, end)
    return await order_stats_service.get_delivery_map(
        granularity=granularity,
        year=chart_year,
        month=chart_month,
        start=range_start,
        end=range_end,
    )


@router.get("/stats/orders/locations", response_model=AdminOrdersByLocation)
async def stats_orders_locations(
    granularity: OrdersGranularity = Query(default="monthly"),
    year: int | None = Query(default=None, ge=2020, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    _: dict = Depends(require_admin),
):
    chart_year, chart_month, range_start, range_end = _chart_bounds(granularity, year, month, start, end)
    return await order_stats_service.get_orders_by_location(
        granularity=granularity,
        year=chart_year,
        month=chart_month,
        start=range_start,
        end=range_end,
    )


@public_router.post("/visits", response_model=MarketplaceVisitRecordResult)
async def record_marketplace_visit(payload: MarketplaceVisitRequest, _: None = _analytics_limit):
    return await traffic_service.record_marketplace_visit(payload)


@public_router.post("/devices/presence", response_model=DevicePresenceResult)
async def record_device_presence(payload: DevicePresenceRequest, _: None = _analytics_limit):
    await devices_service.record_device_presence(payload)
    return DevicePresenceResult()
