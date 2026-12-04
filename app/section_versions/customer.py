from datetime import datetime
from typing import Any

from bson import ObjectId

from app.database import get_customers_collection
from app.utils.datetime import to_utc_naive, utc_now


SECTIONS = ("perfil", "direcciones", "favoritos", "pedidos", "avisos")


async def touch_customer(customer_id: str, *sections: str) -> datetime:
    now = to_utc_naive(utc_now())
    fields: dict[str, Any] = {"updated_at": now}
    for name in sections:
        if name in SECTIONS:
            fields[f"section_updated_at.{name}"] = now
    await get_customers_collection().update_one({"_id": ObjectId(customer_id)}, {"$set": fields})
    return now
