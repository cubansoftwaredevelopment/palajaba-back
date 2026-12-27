"""Datos, cliente parcheado y limpieza del e2e de cancelación del cliente."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

from bson import ObjectId

from app.database import (
    get_customer_notifications_collection,
    get_customers_collection,
    get_mensajeria_asignaciones_collection,
    get_mensajeria_batches_collection,
    get_mensajero_notifications_collection,
    get_mensajeros_collection,
    get_notifications_collection,
    get_orders_collection,
    get_registrations_collection,
)
from app.utils.datetime import to_utc_naive, utc_now
from test_e2e.utils.api import api_client

MARKER = "customer_cancel_e2e_v1"
MESSENGER_PHONE = "59990077"


@contextmanager
def patched_client():
    with patch("app.payments.refunds.transfer_to_user", new_callable=AsyncMock, return_value="customer-cancel-tx") as transfer, \
         patch("app.payments.service.send_custom_sms", new_callable=AsyncMock) as sms, \
         patch("app.mensajeros.service.notify_device_tokens", new_callable=AsyncMock) as push, \
         patch("app.payments.service.publish_seller_notification", new_callable=AsyncMock), \
         patch("app.live.hub.publish_customer_notification", new_callable=AsyncMock), \
         patch("app.live.hub.publish_seller_data_update", new_callable=AsyncMock), \
         patch("app.live.hub.publish_mensajero_notification", new_callable=AsyncMock), \
         api_client() as client:
        yield client, transfer, push, sms


def sms_phones(sms) -> list[str]:
    return [str(call.kwargs.get("phone_e164") or "") for call in sms.await_args_list]


async def customer_phone(customer_id: str) -> str:
    doc = await get_customers_collection().find_one({"_id": ObjectId(customer_id)}, {"phone": 1})
    return str((doc or {}).get("phone") or "")


async def seller_phone(seller_id: str) -> str:
    doc = await get_registrations_collection().find_one({"_id": ObjectId(seller_id)}, {"phone": 1})
    return str((doc or {}).get("phone") or "")


def customer_order(client, headers, order_id: str) -> dict:
    listed = client.get("/api/customers/me/orders?limit=50", headers=headers)
    assert listed.status_code == 200, listed.text
    return next(item for item in listed.json()["items"] if item["id"] == order_id)


async def seed_customer() -> str:
    customer_id = ObjectId()
    now = to_utc_naive(utc_now())
    await get_customers_collection().insert_one({
        "_id": customer_id,
        "full_name": "Cliente Cancelación E2E",
        "email": f"customer-{customer_id}@cancel-e2e.test",
        "phone": f"{(int(str(customer_id), 16) % 90000000) + 10000000:08d}",
        "identity_card": f"CI{str(customer_id)[-10:]}",
        "qvapay_username": "cliente2e",
        "created_at": now,
        "updated_at": now,
        MARKER: True,
    })
    return str(customer_id)


async def seed_order(seller: dict[str, str], customer_id: str, *, payment: str, paid: bool = False, evidence: str | None = None) -> str:
    order_id = ObjectId()
    now = to_utc_naive(utc_now())
    document = {
        "_id": order_id,
        "seller_id": seller["seller_id"],
        "store_id": seller["seller_id"],
        "store_name": seller["store_name"],
        "status": "pending_confirmation",
        "items": [{
            "product_id": "producto-e2e",
            "name": "Arroz",
            "quantity": 2,
            "unit_price": 40,
            "currency": "USD",
            "line_total": 80,
        }],
        "subtotals": [{"currency": "USD", "amount": 80}],
        "delivery_requested": True,
        "delivery": {
            "recipient_name": "Cliente Cancelación E2E",
            "address": "Calle E2E",
            "phone_primary": "51234567",
        },
        "delivery_price": 20,
        "delivery_currency": "USD",
        "payment_currency": "USD",
        "buyer_id": customer_id,
        "buyer_name": "Cliente Cancelación E2E",
        "payment_method": payment,
        "created_at": now,
        "updated_at": now,
        MARKER: True,
    }
    if payment == "qvapay":
        qvapay = {
            "request_status": "accepted" if paid else "pending_seller",
            "payment_status": "paid" if paid else "awaiting_payment",
            "release_status": "held",
            "buyer_username": "cliente2e",
            "payout_username": "tiendae2e",
            "products_amount_usd": 80,
            "delivery_amount_usd": 20,
            "fee_usd": 10,
            "invoice_amount_usd": 110,
            "evidence": None,
            "evidence_history": [],
        }
        if evidence:
            qvapay["evidence"] = {
                "content": {"type": "doc"},
                "status": evidence,
                "sent_at": now,
            }
        document["qvapay"] = qvapay
    await get_orders_collection().insert_one(document)
    return str(order_id)


async def seed_messenger(seller_id: str) -> str:
    messenger_id = ObjectId()
    now = to_utc_naive(utc_now())
    await get_mensajeros_collection().insert_one({
        "_id": messenger_id,
        "seller_id": ObjectId(seller_id),
        "first_name": "Ruta",
        "last_name": "E2E",
        "phone": MESSENGER_PHONE,
        "username": f"ruta{str(messenger_id)[-8:]}",
        "is_active": True,
        "created_at": now,
        "updated_at": now,
        MARKER: True,
    })
    return str(messenger_id)


async def seed_route(seller_id: str, order_id: str, *, started: bool, messenger_id: str | None = None) -> str:
    now = to_utc_naive(utc_now())
    batch_id = ObjectId()
    messenger_oid = ObjectId(messenger_id) if messenger_id else ObjectId()
    await get_mensajeria_batches_collection().insert_one({
        "_id": batch_id,
        "seller_id": ObjectId(seller_id),
        "mensajero_id": messenger_oid,
        "status": "in_progress" if started else "assigned",
        "created_at": now,
        "updated_at": now,
        MARKER: True,
    })
    await get_mensajeria_asignaciones_collection().insert_one({
        "order_id": ObjectId(order_id),
        "batch_id": batch_id,
        "seller_id": ObjectId(seller_id),
        "mensajero_id": messenger_oid,
        "status": "in_route" if started else "assigned",
        "created_at": now,
        "updated_at": now,
        MARKER: True,
    })
    return str(messenger_oid)


async def cleanup_case(seller_id: str) -> None:
    seller_oid = ObjectId(seller_id)
    orders = get_orders_collection()
    buyer_ids = []
    async for doc in orders.find({"seller_id": seller_id}, {"buyer_id": 1}):
        try:
            buyer_ids.append(ObjectId(str(doc.get("buyer_id") or "")))
        except Exception:
            continue
    marked_buyers = [doc["_id"] async for doc in get_customers_collection().find({MARKER: True}, {"_id": 1})]
    buyer_ids.extend(marked_buyers)
    await get_mensajeria_asignaciones_collection().delete_many({"$or": [{"seller_id": seller_oid}, {MARKER: True}]})
    await get_mensajeria_batches_collection().delete_many({"$or": [{"seller_id": seller_oid}, {MARKER: True}]})
    await orders.delete_many({"$or": [{"seller_id": seller_id}, {MARKER: True}]})
    if buyer_ids:
        await get_customer_notifications_collection().delete_many({"customer_id": {"$in": buyer_ids}})
        await get_customers_collection().delete_many({"_id": {"$in": buyer_ids}})
    await get_notifications_collection().delete_many({"seller_id": seller_oid})
    messenger_ids = [
        doc["_id"]
        async for doc in get_mensajeros_collection().find({"$or": [{"seller_id": seller_oid}, {MARKER: True}]}, {"_id": 1})
    ]
    if messenger_ids:
        await get_mensajero_notifications_collection().delete_many({"mensajero_id": {"$in": messenger_ids}})
    await get_mensajeros_collection().delete_many({"$or": [{"seller_id": seller_oid}, {MARKER: True}]})
    await get_registrations_collection().delete_many({"_id": seller_oid})
