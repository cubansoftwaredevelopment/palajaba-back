import asyncio
import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Request, Response
from pymongo.errors import DuplicateKeyError

from app.database import get_idempotency_requests_collection


PROCESSING_TTL = timedelta(minutes=2)
RESULT_TTL = timedelta(days=30)
WAIT_FOR_RESULT_SECONDS = 28


def _request_key(request: Request, key: str) -> str:
    authorization = request.headers.get("authorization", "")
    raw = f"{authorization}\n{request.method}\n{request.url.path}\n{key}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _stored_response(record: dict[str, Any]) -> Response:
    headers = dict(record.get("headers") or {})
    headers["Idempotency-Replayed"] = "true"
    return Response(
        content=record.get("body") or b"",
        status_code=int(record.get("status_code") or 200),
        headers=headers,
    )


async def idempotency_middleware(request: Request, call_next):
    key = request.headers.get("Idempotency-Key", "").strip()
    if not key or request.method in {"GET", "HEAD", "OPTIONS"}:
        return await call_next(request)

    collection = get_idempotency_requests_collection()
    request_id = _request_key(request, key)
    now = datetime.now(timezone.utc)
    try:
        await collection.insert_one({
            "_id": request_id,
            "state": "processing",
            "created_at": now,
            "expires_at": now + PROCESSING_TTL,
        })
    except DuplicateKeyError:
        deadline = asyncio.get_running_loop().time() + WAIT_FOR_RESULT_SECONDS
        while asyncio.get_running_loop().time() < deadline:
            record = await collection.find_one({"_id": request_id})
            if record is None:
                try:
                    await collection.insert_one({
                        "_id": request_id,
                        "state": "processing",
                        "created_at": now,
                        "expires_at": now + PROCESSING_TTL,
                    })
                    break
                except DuplicateKeyError:
                    continue
            if record.get("state") == "complete":
                return _stored_response(record)
            await asyncio.sleep(0.25)
        else:
            return Response(
                content=b'{"detail":"La operaci\u00f3n sigue proces\u00e1ndose."}',
                status_code=503,
                media_type="application/json",
                headers={"Retry-After": "30"},
            )

    try:
        response = await call_next(request)
        body = b"".join([chunk async for chunk in response.body_iterator])
        stored_headers = {
            name: response.headers[name]
            for name in ("content-type", "location")
            if name in response.headers
        }
        if response.status_code >= 500:
            await collection.delete_one({"_id": request_id})
        else:
            await collection.update_one(
                {"_id": request_id},
                {"$set": {
                    "state": "complete",
                    "status_code": response.status_code,
                    "headers": stored_headers,
                    "body": body,
                    "expires_at": datetime.now(timezone.utc) + RESULT_TTL,
                }},
            )
        return Response(
            content=body,
            status_code=response.status_code,
            headers=stored_headers,
        )
    except Exception:
        await collection.update_one(
            {"_id": request_id},
            {"$set": {"expires_at": datetime.now(timezone.utc) + PROCESSING_TTL}},
        )
        raise
