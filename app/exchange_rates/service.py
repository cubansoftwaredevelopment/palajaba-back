from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

import httpx

from app.config import settings
from app.database import get_exchange_rates_collection
from app.exchange_rates.schemas import ExchangeRatesPublic
from app.utils.datetime import to_utc_naive, utc_now

logger = logging.getLogger(__name__)

CACHE_DOCUMENT_ID = "eltoque_trmi"
ELTOQUE_CURRENCIES = ("USD", "EUR")
SUPPORTED_CURRENCIES = ("CUP", "USD", "EUR", "QUSD")
ELTOQUE_CURRENCY_MAP = {
    "USD": "USD",
    "ECU": "EUR",
}

_cup_per_unit_cache: dict[str, float] = {"CUP": 1.0}
_rates_available: bool = False
_cache_meta: dict[str, Any] = {
    "updated_at": None,
    "reference_date": None,
    "reference_time": None,
    "stale": True,
}
_refresh_lock = asyncio.Lock()
_refresh_task: asyncio.Task | None = None


def _with_qusd(cup_per_unit: dict[str, float]) -> dict[str, float]:
    """QUSD es la moneda de QvaPay y se cotiza 1 a 1 con el USD."""
    usd = cup_per_unit.get("USD")
    if usd:
        cup_per_unit["QUSD"] = float(usd)
    return cup_per_unit


def get_cup_per_unit() -> dict[str, float]:
    return _with_qusd(dict(_cup_per_unit_cache))


def _currency_choice(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        source = raw.get("source")
        try:
            amount = float(raw.get("amount"))
        except (TypeError, ValueError):
            amount = 0
        if source == "manual" and amount > 0:
            return {"source": "manual", "amount": amount}
        if source in {"above", "below"} and amount >= 0.01:
            return {"source": source, "amount": amount}
    if isinstance(raw, (int, float)) and float(raw) > 0:
        return {"source": "manual", "amount": float(raw)}
    return {"source": "eltoque", "amount": None}


def apply_seller_rate_choice(platform_rate: float, choice: dict[str, Any]) -> float:
    source = choice.get("source")
    amount = float(choice.get("amount") or 0)
    if source == "manual" and amount > 0:
        return amount
    if source == "above" and amount >= 0.01:
        return platform_rate + amount
    if source == "below" and amount >= 0.01:
        return max(0.01, platform_rate - amount)
    return platform_rate


def normalize_seller_exchange_choices(seller: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Cada moneda puede usar elTOQUE o una tasa manual. Por defecto, elTOQUE."""
    stored = seller.get("exchange_rate_choices")
    if isinstance(stored, dict):
        return {code: _currency_choice(stored.get(code)) for code in ELTOQUE_CURRENCIES}

    if seller.get("exchange_rate_source") == "manual":
        raw = seller.get("exchange_rates") or {}
        if isinstance(raw, dict):
            return {code: _currency_choice(raw.get(code)) for code in ELTOQUE_CURRENCIES}
    return {code: {"source": "eltoque", "amount": None} for code in ELTOQUE_CURRENCIES}


def resolve_seller_cup_per_unit(seller: dict[str, Any]) -> dict[str, float]:
    """Mezcla la tasa de elTOQUE con la manual o el margen de cada moneda."""
    merged = get_cup_per_unit()
    merged["CUP"] = 1.0
    for code, choice in normalize_seller_exchange_choices(seller).items():
        platform_rate = float(merged.get(code) or 0)
        if platform_rate > 0 or choice["source"] == "manual":
            merged[code] = apply_seller_rate_choice(platform_rate, choice)
    usd = merged.get("USD")
    if usd:
        merged["QUSD"] = float(usd)
    return merged


def snapshot_cup_per_unit() -> dict[str, float]:
    live = get_cup_per_unit()
    snapshot: dict[str, float] = {"CUP": 1.0}
    for code in SUPPORTED_CURRENCIES:
        value = live.get(code)
        if value:
            snapshot[code] = float(value)
    return snapshot


def rates_are_available() -> bool:
    return _rates_available


def _format_reference_time(payload: dict[str, Any]) -> str | None:
    hour = payload.get("hour")
    minutes = payload.get("minutes")
    seconds = payload.get("seconds")
    if hour is None or minutes is None or seconds is None:
        return None
    return f"{int(hour):02d}:{int(minutes):02d}:{int(seconds):02d}"


def _normalize_eltoque_payload(payload: dict[str, Any]) -> tuple[dict[str, float], str | None, str | None]:
    tasas = payload.get("tasas")
    if not isinstance(tasas, dict):
        raise ValueError("Respuesta de elTOQUE sin campo tasas.")

    cup_per_unit: dict[str, float] = {"CUP": 1.0}
    for source_code, target_code in ELTOQUE_CURRENCY_MAP.items():
        raw_value = tasas.get(source_code)
        if raw_value is None:
            continue
        cup_per_unit[target_code] = float(raw_value)

    missing = [code for code in ELTOQUE_CURRENCIES if code not in cup_per_unit]
    if missing:
        raise ValueError(f"Faltan tasas requeridas de elTOQUE: {', '.join(missing)}")

    reference_date = str(payload.get("date") or "") or None
    reference_time = _format_reference_time(payload)
    return _with_qusd(cup_per_unit), reference_date, reference_time


async def _fetch_eltoque_trmi(client: httpx.AsyncClient) -> dict[str, Any]:
    if not settings.eltoque_api_key.strip():
        raise RuntimeError("ELTOQUE_API_KEY no configurada.")

    today = utc_now().date().isoformat()
    response = await client.get(
        f"{settings.eltoque_api_base_url.rstrip('/')}/v1/trmi",
        params={"dateFrom": today, "dateTo": today},
        headers={
            "Authorization": f"Bearer {settings.eltoque_api_key.strip()}",
            "Accept": "application/json",
            "User-Agent": settings.eltoque_user_agent,
        },
        timeout=settings.eltoque_request_timeout_seconds,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Respuesta de elTOQUE inválida.")
    return payload


async def _persist_rates(
    cup_per_unit: dict[str, float],
    *,
    reference_date: str | None,
    reference_time: str | None,
    stale: bool,
    rates_available: bool,
) -> None:
    global _cup_per_unit_cache, _cache_meta, _rates_available

    updated_at = to_utc_naive(utc_now())
    _cup_per_unit_cache = dict(cup_per_unit)
    _rates_available = rates_available
    _cache_meta = {
        "updated_at": updated_at,
        "reference_date": reference_date,
        "reference_time": reference_time,
        "stale": stale,
    }

    collection = get_exchange_rates_collection()
    await collection.update_one(
        {"_id": CACHE_DOCUMENT_ID},
        {
            "$set": {
                "cup_per_unit": cup_per_unit,
                "currencies": list(SUPPORTED_CURRENCIES),
                "source": "elTOQUE",
                "attribution": "Tasas de elTOQUE (TRMI)",
                "reference_date": reference_date,
                "reference_time": reference_time,
                "stale": stale,
                "updated_at": updated_at,
            }
        },
        upsert=True,
    )


async def _load_persisted_rates() -> bool:
    global _cup_per_unit_cache, _cache_meta, _rates_available

    doc = await get_exchange_rates_collection().find_one({"_id": CACHE_DOCUMENT_ID})
    if not doc:
        return False

    stored = doc.get("cup_per_unit")
    if not isinstance(stored, dict):
        return False

    cup_per_unit = {"CUP": 1.0}
    for code in ELTOQUE_CURRENCIES:
        value = stored.get(code)
        if value is None:
            return False
        cup_per_unit[code] = float(value)

    _cup_per_unit_cache = _with_qusd(cup_per_unit)
    _rates_available = True
    _cache_meta = {
        "updated_at": doc.get("updated_at"),
        "reference_date": doc.get("reference_date"),
        "reference_time": doc.get("reference_time"),
        "stale": bool(doc.get("stale")),
    }
    return True


def _needs_refresh(updated_at: datetime | None) -> bool:
    if updated_at is None:
        return True
    normalized = to_utc_naive(updated_at) if updated_at.tzinfo else updated_at
    age_seconds = (to_utc_naive(utc_now()) - normalized).total_seconds()
    return age_seconds >= settings.exchange_rates_refresh_seconds


async def refresh_exchange_rates(*, force: bool = False) -> ExchangeRatesPublic:
    async with _refresh_lock:
        if not force and not _needs_refresh(_cache_meta.get("updated_at")):
            return build_exchange_rates_public()

        try:
            async with httpx.AsyncClient() as client:
                payload = await _fetch_eltoque_trmi(client)
            cup_per_unit, reference_date, reference_time = _normalize_eltoque_payload(payload)
            await _persist_rates(
                cup_per_unit,
                reference_date=reference_date,
                reference_time=reference_time,
                stale=False,
                rates_available=True,
            )
            logger.info(
                "Tasas elTOQUE actualizadas (USD=%s, EUR=%s)",
                cup_per_unit["USD"],
                cup_per_unit["EUR"],
            )
        except Exception as exc:
            logger.warning("No se pudieron refrescar tasas de elTOQUE: %s", exc)
            if not await _load_persisted_rates():
                global _rates_available
                _rates_available = False

        return build_exchange_rates_public()


def build_exchange_rates_public() -> ExchangeRatesPublic:
    updated_at = _cache_meta.get("updated_at")
    return ExchangeRatesPublic(
        cup_per_unit=get_cup_per_unit() if _rates_available else {"CUP": 1.0},
        currencies=list(SUPPORTED_CURRENCIES),
        updated_at=updated_at,
        source="elTOQUE",
        attribution="Tasas de elTOQUE (TRMI)",
        reference_date=_cache_meta.get("reference_date"),
        reference_time=_cache_meta.get("reference_time"),
        stale=bool(_cache_meta.get("stale")),
        rates_available=_rates_available,
    )


async def ensure_exchange_rates_ready() -> None:
    loaded = await _load_persisted_rates()
    if not loaded or _needs_refresh(_cache_meta.get("updated_at")):
        await refresh_exchange_rates(force=True)


async def _periodic_refresh_loop() -> None:
    while True:
        await asyncio.sleep(settings.exchange_rates_refresh_seconds)
        try:
            await refresh_exchange_rates()
        except Exception as exc:
            logger.warning("Error en refresco periódico de tasas: %s", exc)


def start_exchange_rates_refresh_task() -> asyncio.Task:
    global _refresh_task
    if _refresh_task is None or _refresh_task.done():
        _refresh_task = asyncio.create_task(_periodic_refresh_loop())
    return _refresh_task


async def stop_exchange_rates_refresh_task() -> None:
    global _refresh_task
    if _refresh_task is None:
        return
    _refresh_task.cancel()
    try:
        await _refresh_task
    except asyncio.CancelledError:
        pass
    _refresh_task = None


async def ensure_exchange_rates_indexes() -> None:
    await get_exchange_rates_collection().create_index("updated_at")
