from datetime import timedelta

from fastapi import HTTPException, Request, status

from app.database import get_request_rate_limits_collection
from app.utils.datetime import to_utc_naive, utc_now

RATE_LIMIT_MESSAGE = "Demasiados intentos. Espera un momento e inténtalo de nuevo."


def client_address(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


async def enforce_rate_limit(user_key: str, *, limit: int, window: timedelta) -> None:
    now = to_utc_naive(utc_now())
    cutoff = now - window
    collection = get_request_rate_limits_collection()
    current = await collection.find_one({"user_key": user_key}, {"attempts": 1})
    attempts = []
    for attempt in (current or {}).get("attempts") or []:
        if not hasattr(attempt, "year"):
            continue
        moment = to_utc_naive(attempt) if getattr(attempt, "tzinfo", None) is not None else attempt
        if moment >= cutoff:
            attempts.append(moment)
    if len(attempts) >= limit:
        retry_after = max(1, int(window.total_seconds()))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=RATE_LIMIT_MESSAGE,
            headers={"Retry-After": str(retry_after)},
        )
    attempts.append(now)
    await collection.update_one(
        {"user_key": user_key},
        {
            "$set": {
                "user_key": user_key,
                "attempts": attempts,
                "expires_at": now + window + timedelta(minutes=1),
            }
        },
        upsert=True,
    )


def rate_limit(bucket: str, *, limit: int, window: timedelta):
    async def dependency(request: Request) -> None:
        await enforce_rate_limit(
            f"{bucket}:{client_address(request)}",
            limit=limit,
            window=window,
        )

    return dependency
