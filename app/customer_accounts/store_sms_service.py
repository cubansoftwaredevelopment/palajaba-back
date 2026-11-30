from __future__ import annotations

import logging
from typing import Any

from bson import ObjectId
from fastapi import HTTPException

from app.admin.service import get_platform_settings
from app.auth.registrations import phone_e164
from app.database import get_registrations_collection, get_store_sms_purchases_collection
from app.payments.qvapay import create_invoice, qvapay_configured
from app.utils.datetime import to_utc_naive, utc_now


def _oid(value: str, message: str = "Identificador no válido.") -> ObjectId:
    try:
        return ObjectId(value)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=message) from exc

logger = logging.getLogger(__name__)

SMS_PURCHASE_MAX_QUANTITY = 100
SMS_REMOTE_PREFIX = "store-sms-"


async def ensure_store_sms_purchase_indexes() -> None:
    collection = get_store_sms_purchases_collection()
    await collection.create_index("seller_id")
    await collection.create_index("remote_id", unique=True)
    await collection.create_index([("seller_id", 1), ("created_at", -1)])


def _phone_e164_cuba(raw: str | None) -> str | None:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if digits.startswith("53") and len(digits) == 10:
        digits = digits[2:]
    if len(digits) != 8:
        return None
    return phone_e164(digits)


async def get_notice_sms_unit_price_usd() -> float:
    stored = await get_platform_settings()
    try:
        value = float(stored.notice_sms_unit_price_usd)
    except (TypeError, ValueError):
        value = 0.0
    return max(0.0, value)


async def get_seller_sms_balance(seller_id: str) -> dict[str, Any]:
    seller = await get_registrations_collection().find_one(
        {"_id": _oid(seller_id, "Tienda no encontrada.")},
        {"customer_notice_sms_credits": 1},
    )
    if not seller:
        raise HTTPException(status_code=404, detail="Tienda no encontrada.")
    credits = int(seller.get("customer_notice_sms_credits") or 0)
    unit = await get_notice_sms_unit_price_usd()
    return {
        "sms_credits": credits,
        "unit_price_usd": unit,
        "max_purchase_quantity": SMS_PURCHASE_MAX_QUANTITY,
        "qvapay_available": qvapay_configured() and unit > 0,
    }


def _purchase_public(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "purchase_id": str(doc["_id"]),
        "quantity": int(doc.get("quantity") or 0),
        "unit_price_usd": float(doc.get("unit_price_usd") or 0),
        "invoice_amount_usd": float(doc.get("invoice_amount_usd") or 0),
        "status": str(doc.get("status") or "pending"),
        "payment_url": doc.get("payment_url") or "",
    }


async def create_sms_purchase(*, seller_id: str, quantity: int) -> dict[str, Any]:
    if quantity < 1 or quantity > SMS_PURCHASE_MAX_QUANTITY:
        raise HTTPException(
            status_code=400,
            detail=f"Puedes comprar entre 1 y {SMS_PURCHASE_MAX_QUANTITY} SMS por factura.",
        )
    if not qvapay_configured():
        raise HTTPException(status_code=503, detail="QvaPay no está configurado.")
    unit = await get_notice_sms_unit_price_usd()
    if unit <= 0:
        raise HTTPException(status_code=503, detail="La compra de SMS no está habilitada.")

    seller = await get_registrations_collection().find_one(
        {"_id": _oid(seller_id, "Tienda no encontrada.")},
        {"store_name": 1},
    )
    if not seller:
        raise HTTPException(status_code=404, detail="Tienda no encontrada.")

    amount = round(unit * quantity, 2)
    now = to_utc_naive(utc_now())
    purchase_id = ObjectId()
    remote_id = f"{SMS_REMOTE_PREFIX}{purchase_id}"
    store_name = str(seller.get("store_name") or "Tienda").strip() or "Tienda"
    document = {
        "_id": purchase_id,
        "remote_id": remote_id,
        "seller_id": str(seller_id),
        "store_name": store_name,
        "quantity": quantity,
        "unit_price_usd": unit,
        "invoice_amount_usd": amount,
        "currency": "USD",
        "status": "creating_invoice",
        "created_at": now,
        "updated_at": now,
    }
    collection = get_store_sms_purchases_collection()
    await collection.insert_one(document)
    description = f"{quantity} SMS para avisos · {store_name}"
    try:
        invoice = await create_invoice(amount=amount, description=description, remote_id=remote_id)
    except Exception:
        await collection.update_one(
            {"_id": purchase_id, "status": "creating_invoice"},
            {"$set": {"status": "failed", "updated_at": to_utc_naive(utc_now())}},
        )
        raise
    await collection.update_one(
        {"_id": purchase_id, "status": "creating_invoice"},
        {
            "$set": {
                "transaction_uuid": invoice.transaction_uuid,
                "status": "pending",
                "payment_url": invoice.url,
                "updated_at": to_utc_naive(utc_now()),
            }
        },
    )
    document.update(
        {
            "transaction_uuid": invoice.transaction_uuid,
            "status": "pending",
            "payment_url": invoice.url,
        }
    )
    return _purchase_public(document)


async def get_sms_purchase(*, seller_id: str, purchase_id: str) -> dict[str, Any]:
    doc = await get_store_sms_purchases_collection().find_one(
        {
            "_id": _oid(purchase_id, "Factura no encontrada."),
            "seller_id": str(seller_id),
        }
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Factura no encontrada.")
    return _purchase_public(doc)


async def mark_store_sms_invoice_paid(
    *, remote_id: str | None, transaction_uuid: str | None, status_value: str
) -> bool:
    if not remote_id or not remote_id.startswith(SMS_REMOTE_PREFIX):
        return False
    purchase_id = remote_id.removeprefix(SMS_REMOTE_PREFIX)
    collection = get_store_sms_purchases_collection()
    purchase = await collection.find_one(
        {"_id": _oid(purchase_id, "Factura no encontrada."), "remote_id": remote_id}
    )
    if not purchase:
        return False

    if transaction_uuid and purchase.get("transaction_uuid") != transaction_uuid:
        return True
    webhook_status = status_value.strip().lower()
    if webhook_status in {"cancelled", "canceled", "expired", "failed"}:
        await collection.update_one(
            {"_id": purchase["_id"], "status": "pending"},
            {"$set": {"status": "cancelled", "updated_at": to_utc_naive(utc_now())}},
        )
        return True
    if webhook_status not in {"paid", "completed", "success"}:
        return True
    if purchase.get("status") == "paid":
        return True

    now = to_utc_naive(utc_now())
    claimed = await collection.update_one(
        {"_id": purchase["_id"], "status": {"$in": ["pending", "paid"]}},
        {"$set": {"status": "processing", "processing_at": now, "updated_at": now}},
    )
    if claimed.modified_count != 1:
        return True

    quantity = int(purchase.get("quantity") or 0)
    seller_oid = _oid(purchase["seller_id"], "Tienda no encontrada.")
    await get_registrations_collection().update_one(
        {"_id": seller_oid},
        {"$inc": {"customer_notice_sms_credits": quantity}},
    )
    await collection.update_one(
        {"_id": purchase["_id"], "status": "processing"},
        {"$set": {"status": "paid", "paid_at": now, "updated_at": now}},
    )
    return True


async def count_sms_recipients(customers: list[dict[str, Any]]) -> int:
    seen: set[str] = set()
    count = 0
    for customer in customers:
        phone = _phone_e164_cuba(customer.get("phone"))
        if not phone or phone in seen:
            continue
        seen.add(phone)
        count += 1
    return count


def build_store_notice_sms_body(*, store_name: str, title: str, content: str) -> str:
    title_clean = " ".join(str(title or "").split())
    content_clean = " ".join(str(content or "").split())
    base = title_clean if not content_clean else f"{title_clean}\n{content_clean}"
    prefix = f"{store_name}: "
    body = f"{prefix}{base}".strip()
    if len(body) > 480:
        body = body[:477].rstrip() + "..."
    return body