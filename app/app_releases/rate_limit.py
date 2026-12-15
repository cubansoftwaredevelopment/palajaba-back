"""Tres descargas de la app por minuto para cada usuario."""

from datetime import datetime, timedelta

from fastapi import HTTPException, Request, status

from app.auth.utils import (
    decode_customer_token,
    decode_gestor_token,
    decode_mensajero_token,
    decode_seller_token,
)
from app.database import get_app_download_attempts_collection
from app.utils.datetime import to_utc_naive, utc_now

APP_DOWNLOADS_PER_MINUTE = 3
APP_DOWNLOAD_WINDOW = timedelta(minutes=1)
APP_DOWNLOAD_LIMIT_MESSAGE = (
    "Puedes descargar la app 3 veces por minuto. Espera un momento para intentarlo de nuevo."
)


def _account_key(token: str) -> str | None:
    customer = decode_customer_token(token)
    customer_id = str((customer or {}).get("customer_id") or "").strip()
    if customer_id:
        return f"customer:{customer_id}"
    seller = decode_seller_token(token)
    seller_id = str((seller or {}).get("seller_id") or "").strip()
    if seller_id:
        return f"seller:{seller_id}"
    gestor = decode_gestor_token(token)
    gestor_id = str((gestor or {}).get("gestor_id") or "").strip()
    if gestor_id:
        return f"gestor:{gestor_id}"
    mensajero = decode_mensajero_token(token)
    mensajero_id = str((mensajero or {}).get("mensajero_id") or "").strip()
    if mensajero_id:
        return f"mensajero:{mensajero_id}"
    return None


def _client_address(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def app_download_actor_key(request: Request) -> str:
    """Cuenta autenticada, o la dirección de quien pide el archivo si no hay sesión."""
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        account = _account_key(authorization.split(" ", 1)[1].strip())
        if account:
            return account
    return f"ip:{_client_address(request)}"


def _recent_attempts(attempts: list, cutoff: datetime) -> list[datetime]:
    recent: list[datetime] = []
    for attempt in attempts:
        if not isinstance(attempt, datetime):
            continue
        moment = to_utc_naive(attempt) if attempt.tzinfo is not None else attempt
        if moment >= cutoff:
            recent.append(moment)
    return recent


async def enforce_app_download_rate_limit(user_key: str) -> None:
    now = to_utc_naive(utc_now())
    cutoff = now - APP_DOWNLOAD_WINDOW
    collection = get_app_download_attempts_collection()
    current = await collection.find_one({"user_key": user_key}, {"attempts": 1})
    attempts = _recent_attempts((current or {}).get("attempts") or [], cutoff)
    if len(attempts) >= APP_DOWNLOADS_PER_MINUTE:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=APP_DOWNLOAD_LIMIT_MESSAGE,
            headers={"Retry-After": "60"},
        )
    attempts.append(now)
    await collection.update_one(
        {"user_key": user_key},
        {
            "$set": {
                "user_key": user_key,
                "attempts": attempts,
                "expires_at": now + timedelta(minutes=2),
            }
        },
        upsert=True,
    )
