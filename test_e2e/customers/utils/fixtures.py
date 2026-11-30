"""Datos y limpieza del E2E de compra y envío de SMS en avisos a clientes."""

from __future__ import annotations

from datetime import timedelta

from bson import ObjectId

from app.database import (
    get_customer_notifications_collection,
    get_customers_collection,
    get_orders_collection,
    get_registrations_collection,
    get_store_sms_purchases_collection,
)
from app.utils.datetime import to_utc_naive, utc_now
from test_e2e.utils.locations import PROVINCE_ID, SELLER_MUNICIPALITY_ID

MARKER = "store_notice_sms_e2e_v1"


async def cleanup() -> None:
    seller_ids = [
        str(doc["_id"])
        for doc in await get_registrations_collection().find({MARKER: True}, {"_id": 1}).to_list(length=None)
    ]
    if seller_ids:
        await get_store_sms_purchases_collection().delete_many({"seller_id": {"$in": seller_ids}})
    await get_store_sms_purchases_collection().delete_many({MARKER: True})
    await get_customer_notifications_collection().delete_many({MARKER: True})
    await get_orders_collection().delete_many({MARKER: True})
    await get_customers_collection().delete_many({MARKER: True})
    await get_registrations_collection().delete_many({MARKER: True})


def cleanup_db() -> None:
    from test_e2e.utils.database import run_db

    run_db(cleanup)


async def seed_notice_seller(*, sms_credits: int = 0) -> dict[str, str]:
    seller_id = ObjectId()
    customer_id = ObjectId()
    order_id = ObjectId()
    now = to_utc_naive(utc_now())
    phone = f"{(int(str(customer_id), 16) % 90000000) + 10000000:08d}"
    store_name = f"TEST Avisos SMS {seller_id}"
    await get_registrations_collection().insert_one(
        {
            "_id": seller_id,
            "status": "approved",
            "store_name": store_name,
            "store_slug": f"test-avisos-sms-{seller_id}",
            "transfer_id": f"TEST-SMS-{seller_id}",
            "phone": f"{(int(str(seller_id), 16) % 90000000) + 10000000:08d}",
            "email": f"seller-{seller_id}@notice-sms-e2e.test",
            "billing_period": "monthly",
            "plan_tier": "standard",
            "is_trial": False,
            "category_ids": ["otros"],
            "offers_delivery": False,
            "business_area": {
                "province_id": PROVINCE_ID,
                "province_name": "La Habana",
                "municipality_id": SELLER_MUNICIPALITY_ID,
                "municipality_name": "Playa",
            },
            "subscription_starts_at": now - timedelta(days=3),
            "subscription_ends_at": now + timedelta(days=27),
            "customer_notice_sms_credits": max(0, int(sms_credits)),
            "created_at": now,
            "updated_at": now,
            MARKER: True,
        }
    )
    await get_customers_collection().insert_one(
        {
            "_id": customer_id,
            "full_name": "Cliente Avisos SMS",
            "email": f"customer-{customer_id}@notice-sms-e2e.test",
            "phone": phone,
            "identity_card": f"CI{str(customer_id)[-10:]}",
            MARKER: True,
        }
    )
    await get_orders_collection().insert_one(
        {
            "_id": order_id,
            "seller_id": str(seller_id),
            "store_id": str(seller_id),
            "store_name": store_name,
            "status": "completed",
            "items": [],
            "subtotals": [{"currency": "CUP", "amount": 100}],
            "buyer_id": str(customer_id),
            "buyer_name": "Cliente Avisos SMS",
            "buyer_phone": phone,
            "created_at": now,
            "updated_at": now,
            MARKER: True,
        }
    )
    return {
        "seller_id": str(seller_id),
        "store_name": store_name,
        "customer_id": str(customer_id),
        "customer_phone": phone,
    }