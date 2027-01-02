"""Tienda vencida con catálogo público para el e2e de acceso limitado."""

from __future__ import annotations

from datetime import timedelta
from io import BytesIO

from bson import ObjectId
from PIL import Image

from app.database import (
    get_catalog_categories_collection,
    get_catalog_products_collection,
    get_customers_collection,
    get_orders_collection,
    get_registrations_collection,
)
from app.utils.datetime import to_utc_naive, utc_now
from test_e2e.utils.api import seller_auth_headers
from test_e2e.utils.database import run_db
from test_e2e.utils.locations import PROVINCE_ID, SELLER_MUNICIPALITY_ID

MARKER = "expired_store_e2e_v1"


def _tiny_png() -> bytes:
    output = BytesIO()
    Image.new("RGB", (8, 8), color=(196, 48, 48)).save(output, format="PNG")
    return output.getvalue()


TINY_PNG = _tiny_png()


def store_name(seller_id: str) -> str:
    return f"TEST Vencida {seller_id}"


def store_slug(seller_id: str) -> str:
    return f"test-vencida-{seller_id}"


def photo_upload() -> tuple[str, BytesIO, str]:
    return ("photo.png", BytesIO(TINY_PNG), "image/png")


def headers_for(seller: dict[str, str]) -> dict[str, str]:
    return seller_auth_headers(seller_id=seller["seller_id"], store_name=seller["store_name"])


async def cleanup() -> None:
    registrations = get_registrations_collection()
    seller_ids = [
        str(doc["_id"])
        async for doc in registrations.find({MARKER: True}, {"_id": 1})
    ]
    if seller_ids:
        await get_catalog_products_collection().delete_many({"seller_id": {"$in": seller_ids}})
        await get_catalog_categories_collection().delete_many({"seller_id": {"$in": seller_ids}})
        await get_orders_collection().delete_many({"seller_id": {"$in": seller_ids}})
    await get_customers_collection().delete_many({MARKER: True})
    await registrations.delete_many({MARKER: True})


def cleanup_db() -> None:
    run_db(cleanup)


async def _seed_seller() -> dict[str, str]:
    seller_id = ObjectId()
    now = to_utc_naive(utc_now())
    await get_registrations_collection().insert_one(
        {
            "_id": seller_id,
            "status": "approved",
            "store_name": store_name(str(seller_id)),
            "store_slug": store_slug(str(seller_id)),
            "transfer_id": f"TEST-EXP-{seller_id}",
            "phone": f"5{(int(str(seller_id), 16) % 9000000) + 1000000:07d}",
            "billing_period": "monthly",
            "plan_tier": "standard",
            "is_trial": False,
            "profile_photo_url": "https://example.com/photo.jpg",
            "category_ids": ["otros"],
            "offers_delivery": False,
            "business_area": {
                "province_id": PROVINCE_ID,
                "province_name": "La Habana",
                "municipality_id": SELLER_MUNICIPALITY_ID,
                "municipality_name": "Playa",
            },
            "subscription_starts_at": now - timedelta(days=40),
            "subscription_ends_at": now + timedelta(days=20),
            "created_at": now,
            "updated_at": now,
            MARKER: True,
        }
    )
    return {
        "seller_id": str(seller_id),
        "store_name": store_name(str(seller_id)),
        "store_slug": store_slug(str(seller_id)),
    }


def seed_seller() -> dict[str, str]:
    return run_db(_seed_seller)


async def _expire_seller(seller_id: str) -> None:
    now = to_utc_naive(utc_now())
    await get_registrations_collection().update_one(
        {"_id": ObjectId(seller_id)},
        {
            "$set": {
                "status": "expired",
                "subscription_ends_at": now - timedelta(days=2),
                "updated_at": now,
            }
        },
    )


def expire_seller(seller_id: str) -> None:
    run_db(lambda: _expire_seller(seller_id))


async def _seed_customer() -> str:
    customer_id = ObjectId()
    await get_customers_collection().insert_one(
        {
            "_id": customer_id,
            "full_name": "Cliente Vencida",
            "email": f"vencida-{customer_id}@expired-e2e.test",
            "phone": f"5{(int(str(customer_id), 16) % 9000000) + 1000000:07d}",
            MARKER: True,
        }
    )
    return str(customer_id)


def seed_customer() -> str:
    return run_db(_seed_customer)
