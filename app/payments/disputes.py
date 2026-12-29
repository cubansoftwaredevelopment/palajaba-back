"""Una disputa por pedido de evidencia QvaPay rechazada."""

from __future__ import annotations

import logging
from typing import Any, Literal
from urllib.parse import urlparse

from bson import ObjectId
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from app.database import (
    get_catalog_products_collection,
    get_customers_collection,
    get_disputes_collection,
    get_orders_collection,
    get_registrations_collection,
)
from app.payments.qvapay import transfer_to_user
from app.utils.datetime import to_utc_naive, utc_now
from app.utils.store_slug import store_name_to_slug

logger = logging.getLogger(__name__)

Party = Literal["buyer", "seller"]
Winner = Literal["buyer", "seller"]
ACCEPTANCE_REASON = "El comprador aceptó la evidencia."


async def ensure_dispute_indexes() -> None:
    collection = get_disputes_collection()
    await collection.create_index("order_id", unique=True)
    await collection.create_index("status")


def _oid(value: str, message: str) -> ObjectId:
    try:
        return ObjectId(str(value).strip())
    except Exception as exc:
        raise HTTPException(status_code=404, detail=message) from exc


def _public(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(doc["_id"]),
        "order_id": str(doc["order_id"]),
        "status": doc["status"],
        "opened_by": list(doc.get("opened_by") or []),
        "winner": doc.get("winner"),
        "reason": doc.get("reason"),
        "reports": _public_reports(doc.get("reports")),
        "rulings": _public_rulings(doc.get("rulings")),
        "resolution": doc.get("resolution"),
        "created_at": doc.get("created_at"),
        "resolved_at": doc.get("resolved_at"),
    }


def _eligible(order: dict[str, Any]) -> bool:
    qvapay = order.get("qvapay") if isinstance(order.get("qvapay"), dict) else {}
    evidence = qvapay.get("evidence") if isinstance(qvapay.get("evidence"), dict) else {}
    return (
        order.get("payment_method") == "qvapay"
        and qvapay.get("payment_status") == "paid"
        and qvapay.get("release_status") == "held"
        and evidence.get("status") == "rejected"
    )


async def _order_for_party(order_id: str, party: Party, actor_id: str) -> dict[str, Any]:
    order = await get_orders_collection().find_one({"_id": _oid(order_id, "Pedido no encontrado.")})
    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")
    if party == "buyer" and str(order.get("buyer_id") or "") != str(actor_id):
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")
    if party == "seller" and str(order.get("seller_id") or "") != str(actor_id):
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")
    return order


def _public_reports(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    reports = []
    for item in value:
        if not isinstance(item, dict) or item.get("party") not in {"buyer", "seller"}:
            continue
        reports.append({
            "party": item.get("party"),
            "text": item.get("text") or "",
            "images": [str(src) for src in item.get("images") or [] if src],
            "created_at": item.get("created_at"),
        })
    return reports


def _clean_report_images(images: list[str]) -> list[str]:
    clean = []
    for raw in images:
        src = str(raw or "").strip()
        if not src or ".." in src.split("/"):
            raise HTTPException(status_code=400, detail="La imagen del motivo no es válida.")
        parsed = urlparse(src)
        allowed = src.startswith("/uploads/dispute-reports/") or parsed.hostname == "res.cloudinary.com"
        if not allowed:
            raise HTTPException(status_code=400, detail="La imagen del motivo no es válida.")
        clean.append(src)
    if len(clean) > 6:
        raise HTTPException(status_code=400, detail="Puedes adjuntar hasta 6 imágenes.")
    return clean


def _party_report(party: Party, text: str, images: list[str], now) -> dict[str, Any]:
    return {"party": party, "text": text, "images": images, "created_at": now}


def _party_has_report(dispute: dict[str, Any] | None, party: Party) -> bool:
    reports = dispute.get("reports") if isinstance(dispute, dict) else None
    return any(isinstance(item, dict) and item.get("party") == party for item in reports or [])


def _with_existing_report(dispute: dict[str, Any], party: Party) -> dict[str, Any]:
    public = _public(dispute)
    public["already_reported"] = _party_has_report(dispute, party)
    return public


async def _mark_support_reported(order_id: ObjectId, party: Party, now) -> None:
    field = "qvapay.buyer_support_reported" if party == "buyer" else "qvapay.seller_support_reported"
    await get_orders_collection().update_one({"_id": order_id}, {"$set": {field: True, "updated_at": now}})


async def _save_party_report(order: dict[str, Any], dispute: dict[str, Any], party: Party, report: dict[str, Any], now) -> None:
    reports = [item for item in dispute.get("reports") or [] if isinstance(item, dict)]
    reports.append(report)
    await get_disputes_collection().update_one(
        {"_id": dispute["_id"], "status": "open"},
        {"$addToSet": {"opened_by": party}, "$set": {"reports": reports, "updated_at": now}},
    )
    await _mark_support_reported(order["_id"], party, now)


async def upload_dispute_image(order_id: str, party: Party, actor_id: str, file) -> dict[str, str]:
    from app.catalogs.media_storage import read_image_upload, store_image

    order = await _order_for_party(order_id, party, actor_id)
    existing = await get_disputes_collection().find_one({"order_id": order["_id"]})
    if _party_has_report(existing, party):
        raise HTTPException(status_code=409, detail="Ya enviaste el motivo de esta disputa.")
    if not (existing and existing.get("status") == "open") and not _eligible(order):
        raise HTTPException(status_code=409, detail="No hay una evidencia rechazada con el pago retenido.")
    content, content_type = await read_image_upload(file)
    stored = await store_image(content, content_type, scope="dispute-reports", owner_id=actor_id)
    return {"url": stored.url}


async def open_dispute(order_id: str, party: Party, actor_id: str, *, text: str, images: list[str]) -> dict[str, Any]:
    order = await _order_for_party(order_id, party, actor_id)
    collection = get_disputes_collection()
    existing = await collection.find_one({"order_id": order["_id"]})
    now = to_utc_naive(utc_now())
    if existing and (_party_has_report(existing, party) or existing.get("status") != "open"):
        return _with_existing_report(existing, party)
    report = _party_report(party, text, _clean_report_images(images), now)
    if existing:
        await _save_party_report(order, existing, party, report, now)
        saved = await collection.find_one({"_id": existing["_id"]})
        return _public(saved or existing)
    if not _eligible(order):
        raise HTTPException(status_code=409, detail="No hay una evidencia rechazada con el pago retenido.")
    document = {
        "_id": ObjectId(),
        "order_id": order["_id"],
        "customer_id": str(order.get("buyer_id") or ""),
        "seller_id": str(order.get("seller_id") or ""),
        "opened_by": [party],
        "status": "open",
        "winner": None,
        "reason": None,
        "reports": [report],
        "resolution": None,
        "created_at": now,
        "updated_at": now,
        "resolved_at": None,
    }
    try:
        await collection.insert_one(document)
        await _mark_support_reported(order["_id"], party, now)
    except DuplicateKeyError:
        existing = await collection.find_one({"order_id": order["_id"]})
        if existing and existing.get("status") == "open" and not _party_has_report(existing, party):
            await _save_party_report(order, existing, party, report, now)
            existing = await collection.find_one({"_id": existing["_id"]})
        if not existing:
            raise HTTPException(status_code=409, detail="No se pudo abrir la disputa.")
        return _public(existing)
    return _public(document)


async def close_dispute_on_acceptance(order_id: str) -> None:
    now = to_utc_naive(utc_now())
    try:
        order_oid = ObjectId(str(order_id))
    except Exception:
        return
    result = await get_disputes_collection().update_one(
        {"order_id": order_oid, "status": "open"},
        {"$set": {
            "status": "resolved",
            "resolution": "acceptance",
            "winner": "seller",
            "reason": ACCEPTANCE_REASON,
            "resolved_at": now,
            "updated_at": now,
        }},
    )
    if result.modified_count != 1:
        return
    order = await get_orders_collection().find_one({"_id": order_oid})
    if not order:
        return
    await _apply_resolved_order_status(order_oid, "seller")
    await _notify_resolution(order, "seller", ACCEPTANCE_REASON)
    from app.live.hub import publish_seller_data_update
    await publish_seller_data_update(str(order.get("seller_id") or ""), "orders")


async def count_open_disputes() -> int:
    return await get_disputes_collection().count_documents({"status": "open"})


def _parties_label(opened_by: list[str]) -> str:
    parties = set(opened_by)
    if "buyer" in parties and "seller" in parties:
        return "Disputan ambas partes"
    if "seller" in parties:
        return "Disputa la tienda"
    return "Disputa el comprador"


def _order_summary(doc: dict[str, Any], disputed_id: ObjectId) -> dict[str, Any]:
    subtotals = doc.get("subtotals") or []
    total = ""
    if subtotals and isinstance(subtotals[0], dict):
        total = f"{subtotals[0].get('amount')} {subtotals[0].get('currency') or ''}".strip()
    qvapay = doc.get("qvapay") if isinstance(doc.get("qvapay"), dict) else {}
    evidence = qvapay.get("evidence") if isinstance(qvapay.get("evidence"), dict) else {}
    items = []
    for item in doc.get("items") or []:
        if not isinstance(item, dict):
            continue
        items.append({
            "product_id": str(item.get("product_id") or ""),
            "name": item.get("name") or "",
            "quantity": item.get("quantity") or 0,
            "unit_price": item.get("unit_price"),
            "currency": item.get("currency") or "",
            "line_total": item.get("line_total"),
        })
    delivery = doc.get("delivery") if isinstance(doc.get("delivery"), dict) else None
    return {
        "id": str(doc["_id"]),
        "code": str(doc["_id"])[-6:].upper(),
        "created_at": doc.get("created_at"),
        "status": doc.get("status"),
        "store_name": doc.get("store_name") or "",
        "buyer_name": doc.get("buyer_name") or "",
        "buyer_phone": doc.get("buyer_phone") or "",
        "payment_method": doc.get("payment_method") or "contact",
        "payment_currency": doc.get("payment_currency") or "",
        "origin": doc.get("origin") or "platform",
        "total": total,
        "subtotals": subtotals if isinstance(subtotals, list) else [],
        "items": items,
        "delivery_requested": bool(doc.get("delivery_requested")),
        "delivery": delivery,
        "delivery_price": doc.get("delivery_price"),
        "delivery_currency": doc.get("delivery_currency") or "",
        "evidence_status": evidence.get("status"),
        "release_status": qvapay.get("release_status"),
        "products_amount_usd": qvapay.get("products_amount_usd"),
        "delivery_amount_usd": qvapay.get("delivery_amount_usd"),
        "fee_usd": qvapay.get("fee_usd"),
        "invoice_amount_usd": qvapay.get("invoice_amount_usd"),
        "disputed": doc["_id"] == disputed_id,
        "platform_terms": doc.get("platform_terms") if isinstance(doc.get("platform_terms"), dict) else None,
    }


def _product_status(doc: dict[str, Any]) -> str:
    if doc.get("deleted_at"):
        return "borrado"
    if not doc.get("is_available", True):
        return "agotado"
    return "publico"


def _product_image(doc: dict[str, Any]) -> str:
    images = doc.get("images") or []
    frontal = next((image for image in images if isinstance(image, dict) and image.get("is_frontal") and image.get("image_url")), None)
    any_image = next((image for image in images if isinstance(image, dict) and image.get("image_url")), None)
    return str((frontal or any_image or {}).get("image_url") or doc.get("image_url") or "")


async def list_disputes() -> list[dict[str, Any]]:
    docs = await get_disputes_collection().find({}).sort([("status", 1), ("created_at", -1)]).to_list(length=200)
    if not docs:
        return []
    order_ids = [doc["order_id"] for doc in docs if isinstance(doc.get("order_id"), ObjectId)]
    orders = await get_orders_collection().find({"_id": {"$in": order_ids}}).to_list(length=len(order_ids))
    orders_by_id = {doc["_id"]: doc for doc in orders}
    customer_ids = []
    for doc in docs:
        try:
            customer_ids.append(ObjectId(doc.get("customer_id")))
        except Exception:
            continue
    customers = await get_customers_collection().find({"_id": {"$in": customer_ids}}, {"full_name": 1}).to_list(length=len(customer_ids) or 1)
    names = {str(doc["_id"]): doc.get("full_name") or "" for doc in customers}
    rows = []
    for doc in docs:
        order = orders_by_id.get(doc.get("order_id")) or {}
        rows.append({
            **_public(doc),
            "order_code": str(doc["order_id"])[-6:].upper(),
            "store_name": order.get("store_name") or "",
            "buyer_name": names.get(str(doc.get("customer_id") or ""), order.get("buyer_name") or ""),
            "parties_label": _parties_label(list(doc.get("opened_by") or [])),
        })
    rows.sort(key=lambda item: (item["status"] != "open",))
    return rows


async def agreement_pdf(dispute_id: str, kind: str) -> tuple[bytes, str]:
    import asyncio

    from app.payments.dispute_report import AGREEMENT_DOCUMENTS, build_agreement_pdf

    if kind not in AGREEMENT_DOCUMENTS:
        raise HTTPException(status_code=404, detail="Documento no encontrado.")
    dispute = await get_disputes_collection().find_one({"_id": _oid(dispute_id, "Disputa no encontrada.")})
    if not dispute:
        raise HTTPException(status_code=404, detail="Disputa no encontrada.")
    order = await get_orders_collection().find_one({"_id": dispute["order_id"]})
    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")
    seller = None
    try:
        seller = await get_registrations_collection().find_one({"_id": ObjectId(str(order.get("seller_id") or ""))})
    except Exception:
        seller = None
    return await asyncio.to_thread(
        build_agreement_pdf,
        order,
        kind,
        store_name=(seller or {}).get("store_name") or order.get("store_name") or "",
    )


async def get_dispute_detail(dispute_id: str) -> dict[str, Any]:
    dispute = await get_disputes_collection().find_one({"_id": _oid(dispute_id, "Disputa no encontrada.")})
    if not dispute:
        raise HTTPException(status_code=404, detail="Disputa no encontrada.")
    order = await get_orders_collection().find_one({"_id": dispute["order_id"]})
    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")
    customer = None
    try:
        customer = await get_customers_collection().find_one({"_id": ObjectId(str(dispute.get("customer_id") or ""))})
    except Exception:
        customer = None
    seller = None
    try:
        seller = await get_registrations_collection().find_one({"_id": ObjectId(str(order.get("seller_id") or ""))})
    except Exception:
        seller = None
    buyer_orders = await get_orders_collection().find({"buyer_id": str(order.get("buyer_id") or "")}).sort("created_at", -1).to_list(length=300)
    seller_orders = await get_orders_collection().find({"seller_id": str(order.get("seller_id") or "")}).sort("created_at", -1).to_list(length=300)
    products = await get_catalog_products_collection().find({"seller_id": str(order.get("seller_id") or "")}).sort("name", 1).to_list(length=500)
    slug = ""
    if seller:
        slug = str(seller.get("store_slug") or store_name_to_slug(str(seller.get("store_name") or "")) or "")
    qvapay = order.get("qvapay") if isinstance(order.get("qvapay"), dict) else {}
    return {
        **_public(dispute),
        "order_code": str(order["_id"])[-6:].upper(),
        "parties_label": _parties_label(list(dispute.get("opened_by") or [])),
        "buyer_username": qvapay.get("buyer_username") or (customer or {}).get("qvapay_username"),
        "buyer": {
            "full_name": (customer or {}).get("full_name") or order.get("buyer_name") or "",
            "phone": (customer or {}).get("phone") or order.get("buyer_phone") or "",
            "identity_card": (customer or {}).get("identity_card") or "",
            "email": (customer or {}).get("email") or order.get("buyer_email") or "",
            "profile_photo_url": (customer or {}).get("profile_photo_url"),
            "orders": [_order_summary(item, order["_id"]) for item in buyer_orders],
        },
        "store": {
            "name": (seller or {}).get("store_name") or order.get("store_name") or "",
            "phone": (seller or {}).get("phone") or "",
            "email": (seller or {}).get("email") or "",
            "sales_url": f"/{slug}" if slug else "",
            "products": [
                {
                    "id": str(item["_id"]),
                    "name": item.get("name") or "",
                    "status": _product_status(item),
                    "image_url": _product_image(item),
                }
                for item in products
            ],
            "orders": [_order_summary(item, order["_id"]) for item in seller_orders],
        },
        "order": _order_summary(order, order["_id"]),
        "evidence_status": (qvapay.get("evidence") or {}).get("status") if isinstance(qvapay.get("evidence"), dict) else None,
        "release_status": qvapay.get("release_status"),
        "pending_store_payout_usd": qvapay.get("pending_store_payout_usd"),
    }


async def _buyer_qvapay_username(order: dict[str, Any]) -> str:
    buyer_id = str(order.get("buyer_id") or "").strip()
    if not buyer_id:
        return ""
    try:
        customer = await get_customers_collection().find_one(
            {"_id": ObjectId(buyer_id)},
            {"qvapay_username": 1},
        )
    except Exception:
        return ""
    return str((customer or {}).get("qvapay_username") or "").strip()


def _money(order: dict[str, Any], *, refund: bool) -> tuple[float, str]:
    qvapay = order.get("qvapay") or {}
    if refund:
        amount = qvapay.get("invoice_amount_usd")
        if amount is None:
            amount = float(qvapay.get("products_amount_usd") or 0) + float(qvapay.get("delivery_amount_usd") or 0)
        username = str(qvapay.get("buyer_username") or "").strip()
        return round(float(amount or 0), 2), username
    amount = round(float(qvapay.get("products_amount_usd") or 0) + float(qvapay.get("delivery_amount_usd") or 0), 2)
    username = str(qvapay.get("payout_username") or "").strip()
    return amount, username


def _resolution_message(order: dict[str, Any], winner: Winner, reason: str) -> str:
    code = str(order["_id"])[-6:].upper()
    if winner == "seller":
        outcome = f"La disputa del pedido #{code} se resolvió a favor de la tienda. El pedido quedó realizado."
    else:
        outcome = f"La disputa del pedido #{code} se resolvió a favor del cliente. El pedido quedó cancelado."
    detail = " ".join(str(reason or "").split())
    if detail and detail not in outcome:
        return f"{outcome} {detail}"
    return outcome


async def _apply_resolved_order_status(order_id: ObjectId, winner: Winner) -> None:
    now = to_utc_naive(utc_now())
    marker = {"qvapay.dispute_winner": winner, "updated_at": now}
    if winner == "seller":
        result = await get_orders_collection().update_one(
            {"_id": order_id, "status": {"$ne": "completed"}},
            {"$set": {**marker, "status": "completed", "completed_at": now}},
        )
        if result.matched_count == 0:
            await get_orders_collection().update_one({"_id": order_id}, {"$set": marker})
        return
    result = await get_orders_collection().update_one(
        {"_id": order_id, "status": {"$ne": "cancelled"}},
        {"$set": {**marker, "status": "cancelled", "cancelled_at": now}},
    )
    if result.matched_count == 0:
        await get_orders_collection().update_one({"_id": order_id}, {"$set": marker})


async def _notify_resolution(order: dict[str, Any], winner: Winner, reason: str) -> None:
    from app.payments.service import _notify_customer, _notify_seller

    order_id = str(order["_id"])
    content = _resolution_message(order, winner, reason)
    title = "Resolución de tu disputa"
    await _notify_seller(order["seller_id"], order_id, title, content, "dispute_resolved")
    await _notify_customer(order["buyer_id"], order_id, title, content, "dispute_resolved")


async def _finish_resolution(dispute_id: ObjectId, order: dict[str, Any], winner: Winner, reason: str) -> dict[str, Any]:
    await _apply_resolved_order_status(order["_id"], winner)
    await _resolve(dispute_id, winner=winner, reason=reason, resolution="admin")
    latest = await get_orders_collection().find_one({"_id": order["_id"]})
    await _notify_resolution(latest or order, winner, reason)
    from app.live.hub import publish_seller_data_update
    await publish_seller_data_update(str(order["seller_id"]), "orders")
    fresh = await get_disputes_collection().find_one({"_id": dispute_id})
    return _public(fresh)


async def _resolve(dispute_id: ObjectId, *, winner: Winner, reason: str, resolution: str) -> None:
    now = to_utc_naive(utc_now())
    await get_disputes_collection().update_one(
        {"_id": dispute_id, "status": "open"},
        {"$set": {
            "status": "resolved",
            "winner": winner,
            "reason": reason,
            "resolution": resolution,
            "resolved_at": now,
            "updated_at": now,
        }},
    )


def _quantity_map(items: list[dict[str, Any]] | None) -> dict[str, int] | None:
    if items is None:
        return None
    return {str(item["product_id"]): int(item["quantity"]) for item in items}


def _public_rulings(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    rulings = []
    for item in value:
        if not isinstance(item, dict):
            continue
        row: dict[str, Any] = {
            "at": item.get("at"),
            "kind": item.get("kind") or "ruling",
            "winner": item.get("winner"),
            "reason": item.get("reason") or "",
            "outcome": item.get("outcome") or "",
        }
        for key in (
            "buyer_amount_usd",
            "store_payout_usd",
            "products_amount_usd",
            "delivery_amount_usd",
            "fee_usd",
            "invoice_amount_usd",
            "buyer_transfer_id",
            "store_transfer_id",
            "error",
        ):
            if item.get(key) not in (None, ""):
                row[key] = item.get(key)
        if "refund_delivery" in item:
            row["refund_delivery"] = bool(item.get("refund_delivery"))
        lines = []
        for line in item.get("items") or []:
            if not isinstance(line, dict):
                continue
            lines.append({
                "product_id": str(line.get("product_id") or ""),
                "name": line.get("name") or "",
                "quantity_before": int(line.get("quantity_before") or 0),
                "quantity_after": int(line.get("quantity_after") or 0),
            })
        if lines:
            row["items"] = lines
        rulings.append(row)
    return rulings


def _adjustment_lines(order: dict[str, Any], plan: dict[str, Any]) -> list[dict[str, Any]]:
    kept = {str(item.get("product_id") or ""): item for item in plan.get("items") or [] if isinstance(item, dict)}
    lines = []
    for item in order.get("items") or []:
        if not isinstance(item, dict):
            continue
        product_id = str(item.get("product_id") or "")
        after = kept.get(product_id)
        lines.append({
            "product_id": product_id,
            "name": item.get("name") or "",
            "quantity_before": int(item.get("quantity") or 0),
            "quantity_after": int(after.get("quantity") or 0) if after else 0,
        })
    return lines


def _buyer_ruling(
    order: dict[str, Any],
    plan: dict[str, Any],
    *,
    reason: str,
    outcome: str,
    error: str | None = None,
    buyer_transfer_id: str | None = None,
    store_transfer_id: str | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "kind": "ruling",
        "winner": "buyer",
        "reason": reason,
        "outcome": outcome,
        "refund_delivery": bool(plan.get("refund_delivery")),
        "buyer_amount_usd": plan.get("buyer_amount_usd"),
        "store_payout_usd": plan.get("store_payout_usd"),
        "products_amount_usd": plan.get("products_amount_usd"),
        "delivery_amount_usd": plan.get("delivery_amount_usd"),
        "fee_usd": plan.get("fee_usd"),
        "invoice_amount_usd": plan.get("invoice_amount_usd"),
        "items": _adjustment_lines(order, plan),
    }
    if error:
        entry["error"] = error
    if buyer_transfer_id:
        entry["buyer_transfer_id"] = buyer_transfer_id
    if store_transfer_id:
        entry["store_transfer_id"] = store_transfer_id
    return entry


async def _append_ruling(dispute_id: ObjectId, entry: dict[str, Any], *, reason: str | None = None) -> None:
    now = to_utc_naive(utc_now())
    entry["at"] = now
    updates: dict[str, Any] = {"updated_at": now}
    if reason:
        updates["reason"] = reason
    await get_disputes_collection().update_one(
        {"_id": dispute_id},
        {"$push": {"rulings": entry}, "$set": updates},
    )


async def _stored_reason(dispute_id: ObjectId, fallback: str) -> str:
    dispute = await get_disputes_collection().find_one({"_id": dispute_id}, {"reason": 1})
    stored = " ".join(str((dispute or {}).get("reason") or "").split())
    return stored or fallback


async def _notify_store_payout_failure(order: dict[str, Any], cause: BaseException | None = None, *, account_missing: bool = False) -> None:
    from app.payments.qvapay import qvapay_account_missing
    from app.payments.service import QvaPayReleaseError, notify_transfer_failure

    account = "store"
    missing = account_missing
    if isinstance(cause, QvaPayReleaseError):
        account = cause.account
        cause = cause.cause
    if cause is not None and not missing:
        missing = qvapay_account_missing(cause)
    await notify_transfer_failure(
        order,
        recipient="seller",
        account_missing=missing,
        account=account,
        title="No se pudo liberar el pago",
        kind="qvapay_release_failed",
        notice_field="release_notice",
    )


async def _finish_pending_store_payout(dispute_id: ObjectId, order: dict[str, Any], reason: str) -> dict[str, Any]:
    from app.payments.refunds import store_payout_username

    qvapay = order["qvapay"]
    amount = round(float(qvapay.get("pending_store_payout_usd") or 0), 2)
    username = await store_payout_username(order)
    stored_reason = await _stored_reason(dispute_id, reason)
    if amount <= 0:
        raise HTTPException(status_code=409, detail="No hay un pago pendiente para la tienda.")
    if not username:
        await _append_ruling(dispute_id, {
            "kind": "store_payout_retry",
            "winner": "buyer",
            "reason": stored_reason,
            "outcome": "failed",
            "store_payout_usd": amount,
            "error": "La tienda no tiene usuario QvaPay.",
        })
        await _notify_store_payout_failure(order, account_missing=True)
        raise HTTPException(status_code=503, detail="El comprador ya recibió la devolución. La tienda no tiene usuario QvaPay.")
    if qvapay.get("release_status") == "transferring":
        raise HTTPException(status_code=409, detail="El pago se está transfiriendo.")
    now = to_utc_naive(utc_now())
    claim = await get_orders_collection().update_one(
        {"_id": order["_id"], "qvapay.release_status": {"$in": ["held", "retry"]}},
        {"$set": {"qvapay.release_status": "transferring", "updated_at": now}},
    )
    if claim.modified_count != 1:
        raise HTTPException(status_code=409, detail="El pago ya no está retenido.")
    try:
        transaction = await transfer_to_user(
            amount=amount,
            username=username,
            description=f"Liquidación pedido {str(order['_id'])[-6:].upper()}",
            idempotency_key=f"store-order-{order['_id']}-release",
        )
    except Exception as exc:
        logger.exception("No se pudo completar el pago a la tienda de la disputa %s", dispute_id)
        await get_orders_collection().update_one(
            {"_id": order["_id"], "qvapay.release_status": "transferring"},
            {"$set": {"qvapay.release_status": "retry", "updated_at": to_utc_naive(utc_now())}},
        )
        await _notify_store_payout_failure(order, exc)
        await _append_ruling(dispute_id, {
            "kind": "store_payout_retry",
            "winner": "buyer",
            "reason": stored_reason,
            "outcome": "failed",
            "store_payout_usd": amount,
            "error": "No pudimos pagar a la tienda. Reintenta el fallo.",
        })
        raise HTTPException(status_code=503, detail="No pudimos pagar a la tienda. Reintenta el fallo.")
    finished = to_utc_naive(utc_now())
    finished_set = {
        "qvapay.release_status": "released",
        "qvapay.transfer_id": transaction,
        "qvapay.store_payout_usd": amount,
        "status": "cancelled",
        "cancelled_at": order.get("cancelled_at") or finished,
        "updated_at": finished,
    }
    if isinstance(qvapay.get("evidence"), dict):
        finished_set["qvapay.evidence.status"] = "closed"
    await get_orders_collection().update_one(
        {"_id": order["_id"]},
        {"$set": finished_set, "$unset": {"qvapay.pending_store_payout_usd": "", "qvapay.release_notice": ""}},
    )
    await _append_ruling(dispute_id, {
        "kind": "store_payout_retry",
        "winner": "buyer",
        "reason": stored_reason,
        "outcome": "completed",
        "store_payout_usd": amount,
        "store_transfer_id": transaction,
    })
    return await _finish_resolution(dispute_id, order, "buyer", stored_reason)


async def rule_dispute(
    dispute_id: str,
    *,
    winner: Winner,
    reason: str,
    items: list[dict[str, Any]] | None = None,
    refund_delivery: bool = False,
) -> dict[str, Any]:
    dispute = await get_disputes_collection().find_one({"_id": _oid(dispute_id, "Disputa no encontrada.")})
    if not dispute:
        raise HTTPException(status_code=404, detail="Disputa no encontrada.")
    if dispute.get("status") != "open":
        raise HTTPException(status_code=409, detail="La disputa ya fue resuelta.")
    order = await get_orders_collection().find_one({"_id": dispute["order_id"]})
    if not order or not isinstance(order.get("qvapay"), dict):
        raise HTTPException(status_code=409, detail="El pedido no tiene un pago QvaPay.")
    qvapay = order["qvapay"]
    release_status = qvapay.get("release_status")
    if winner == "seller" and release_status == "released":
        return await _finish_resolution(dispute["_id"], order, "seller", reason)
    if winner == "buyer" and release_status == "refunded":
        return await _finish_resolution(dispute["_id"], order, "buyer", reason)
    if release_status == "released":
        raise HTTPException(status_code=409, detail="El pago ya fue liberado a la tienda.")
    if release_status == "refunded":
        raise HTTPException(status_code=409, detail="El pago ya fue devuelto al comprador.")
    if release_status == "transferring":
        raise HTTPException(status_code=409, detail="El pago se está transfiriendo.")
    if winner == "buyer" and float(qvapay.get("pending_store_payout_usd") or 0) > 0:
        return await _finish_pending_store_payout(dispute["_id"], order, reason)
    if winner == "seller" and qvapay.get("refund_transfer_id"):
        raise HTTPException(status_code=409, detail="El comprador ya recibió una devolución.")

    previous_evidence = (qvapay.get("evidence") or {}).get("status") if isinstance(qvapay.get("evidence"), dict) else None
    plan = None
    courier_user = ""
    if winner == "buyer":
        from app.payments.refunds import plan_adjustment

        plan = plan_adjustment(order, _quantity_map(items), refund_delivery)
        amount = plan["buyer_amount_usd"]
        username = await _buyer_qvapay_username(order) or str(qvapay.get("buyer_username") or "").strip()
        sequence = int(qvapay.get("refund_count") or 0) + 1
        idempotency = f"store-order-{order['_id']}-refund-{sequence}"
    else:
        amount, username = _money(order, refund=False)
        from app.mensajeros.payout import courier_qvapay_share
        cut, courier_user, _already = await courier_qvapay_share(order)
        if courier_user:
            amount = round(max(0.0, amount - cut), 2)
        if not username:
            seller = await get_registrations_collection().find_one({"_id": _oid(order["seller_id"], "Tienda no encontrada.")})
            username = str((seller or {}).get("qvapay_username") or "").strip()
        idempotency = f"store-order-{order['_id']}-release"
    if winner == "buyer" and not username:
        from app.payments.service import notify_customer_refund_failure
        await notify_customer_refund_failure(order, account_missing=True)
        raise HTTPException(status_code=409, detail="El comprador no tiene un usuario QvaPay.")
    courier_only = winner == "seller" and bool(courier_user) and amount <= 0
    if not courier_only and (not username or amount <= 0):
        if winner == "seller" and not username:
            await _notify_store_payout_failure(order, account_missing=True)
        raise HTTPException(status_code=409, detail="No hay un destino o un monto para transferir.")

    now = to_utc_naive(utc_now())
    claim_set: dict[str, Any] = {"qvapay.release_status": "transferring", "updated_at": now}
    if winner == "seller":
        claim_set["qvapay.evidence.status"] = "accepted"
    else:
        claim_set["qvapay.buyer_username"] = username
    claim = await get_orders_collection().update_one(
        {"_id": order["_id"], "qvapay.payment_status": "paid", "qvapay.release_status": {"$in": ["held", "retry"]}},
        {"$set": claim_set},
    )
    if claim.modified_count != 1:
        raise HTTPException(status_code=409, detail="El pago ya no está retenido.")
    description = f"{'Devolución' if winner == 'buyer' else 'Liquidación'} pedido {str(order['_id'])[-6:].upper()}"
    try:
        transaction = ""
        if amount > 0:
            transaction = await transfer_to_user(
                amount=amount,
                username=username,
                description=description,
                idempotency_key=idempotency,
            )
        if winner == "seller":
            from app.mensajeros.payout import pay_courier_share
            await pay_courier_share(order)
    except Exception as exc:
        logger.exception("No se pudo transferir la disputa %s", dispute_id)
        if winner == "buyer":
            from app.payments.service import notify_customer_refund_failure
            await notify_customer_refund_failure(order, exc)
        else:
            await _notify_store_payout_failure(order, exc)
        restore = {"qvapay.release_status": "held", "updated_at": to_utc_naive(utc_now())}
        if winner == "seller" and previous_evidence:
            restore["qvapay.evidence.status"] = previous_evidence
        await get_orders_collection().update_one(
            {"_id": order["_id"], "qvapay.release_status": "transferring"},
            {"$set": restore},
        )
        failed: dict[str, Any] = {
            "kind": "ruling",
            "winner": winner,
            "reason": reason,
            "outcome": "failed",
            "error": "No pudimos mover el pago. La disputa sigue abierta.",
        }
        if winner == "seller":
            failed["store_payout_usd"] = amount
        elif plan is not None:
            failed = _buyer_ruling(
                order,
                plan,
                reason=reason,
                outcome="failed",
                error="No pudimos mover el pago. La disputa sigue abierta.",
            )
        await _append_ruling(dispute["_id"], failed, reason=reason)
        raise HTTPException(status_code=503, detail="No pudimos mover el pago. La disputa sigue abierta.")

    finished = to_utc_naive(utc_now())
    if winner == "seller":
        await get_orders_collection().update_one(
            {"_id": order["_id"], "qvapay.release_status": "transferring"},
            {"$set": {
                "qvapay.release_status": "released",
                "qvapay.transfer_id": transaction,
                "status": "completed",
                "payment_currency": "USD",
                "completed_at": finished,
                "updated_at": finished,
                "collected_total": amount,
            }, "$unset": {"qvapay.release_notice": ""}},
        )
        from app.products.utils import bump_products_on_order_completed
        await bump_products_on_order_completed(order.get("items") or [])
        await _append_ruling(dispute["_id"], {
            "kind": "ruling",
            "winner": "seller",
            "reason": reason,
            "outcome": "completed",
            "store_payout_usd": amount,
            "store_transfer_id": transaction,
        }, reason=reason)
        return await _finish_resolution(dispute["_id"], order, winner, reason)

    assert plan is not None
    buyer_update: dict[str, Any] = {
        "items": plan["items"],
        "qvapay.products_amount_usd": plan["products_amount_usd"],
        "qvapay.delivery_amount_usd": plan["delivery_amount_usd"],
        "qvapay.fee_usd": plan["fee_usd"],
        "qvapay.invoice_amount_usd": plan["invoice_amount_usd"],
        "qvapay.refund_amount_usd": plan["buyer_amount_usd"],
        "qvapay.refund_transfer_id": transaction,
            "qvapay.refund_count": int(qvapay.get("refund_count") or 0) + 1,
            "status": "cancelled",
        "cancelled_at": finished,
        "updated_at": finished,
    }
    if plan["refund_delivery"]:
        buyer_update["delivery_price"] = 0
    if isinstance(qvapay.get("evidence"), dict):
        buyer_update["qvapay.evidence.status"] = "closed"
    from app.payments.refunds import _subtotals
    buyer_update["subtotals"] = _subtotals(plan["items"])
    store_amount = float(plan["store_payout_usd"])
    if store_amount <= 0:
        buyer_update.update({
            "qvapay.release_status": "refunded",
            "qvapay.payment_status": "refunded",
            "qvapay.store_payout_usd": 0,
            "qvapay.invoice_amount_usd": 0,
        })
        await get_orders_collection().update_one(
            {"_id": order["_id"], "qvapay.release_status": "transferring"},
            {"$set": buyer_update, "$unset": {"qvapay.refund_notice": ""}},
        )
        await _append_ruling(
            dispute["_id"],
            _buyer_ruling(order, plan, reason=reason, outcome="completed", buyer_transfer_id=transaction),
            reason=reason,
        )
        return await _finish_resolution(dispute["_id"], order, winner, reason)

    from app.payments.refunds import store_payout_username
    store_username = await store_payout_username(order)
    if not store_username:
        buyer_update["qvapay.release_status"] = "retry"
        buyer_update["qvapay.pending_store_payout_usd"] = store_amount
        await get_orders_collection().update_one(
            {"_id": order["_id"]},
            {"$set": buyer_update, "$unset": {"qvapay.refund_notice": ""}},
        )
        await _notify_store_payout_failure(order, account_missing=True)
        await _append_ruling(
            dispute["_id"],
            _buyer_ruling(
                order,
                plan,
                reason=reason,
                outcome="buyer_paid_store_pending",
                error="El comprador ya recibió la devolución. La tienda no tiene usuario QvaPay.",
                buyer_transfer_id=transaction,
            ),
            reason=reason,
        )
        raise HTTPException(status_code=503, detail="El comprador ya recibió la devolución. La tienda no tiene usuario QvaPay.")
    try:
        store_transaction = await transfer_to_user(
            amount=store_amount,
            username=store_username,
            description=f"Liquidación pedido {str(order['_id'])[-6:].upper()}",
            idempotency_key=f"store-order-{order['_id']}-release",
        )
    except Exception as exc:
        logger.exception("La devolución del comprador salió, pero falló el pago a la tienda %s", dispute_id)
        buyer_update["qvapay.release_status"] = "retry"
        buyer_update["qvapay.pending_store_payout_usd"] = store_amount
        await get_orders_collection().update_one(
            {"_id": order["_id"]},
            {"$set": buyer_update, "$unset": {"qvapay.refund_notice": ""}},
        )
        await _notify_store_payout_failure(order, exc)
        await _append_ruling(
            dispute["_id"],
            _buyer_ruling(
                order,
                plan,
                reason=reason,
                outcome="buyer_paid_store_pending",
                error="El comprador ya recibió la devolución. Reintenta para pagar a la tienda.",
                buyer_transfer_id=transaction,
            ),
            reason=reason,
        )
        raise HTTPException(status_code=503, detail="El comprador ya recibió la devolución. Reintenta para pagar a la tienda.")
    buyer_update.update({
        "qvapay.release_status": "released",
        "qvapay.payment_status": "paid",
        "qvapay.transfer_id": store_transaction,
        "qvapay.store_payout_usd": store_amount,
    })
    await get_orders_collection().update_one(
        {"_id": order["_id"]},
        {"$set": buyer_update, "$unset": {"qvapay.pending_store_payout_usd": "", "qvapay.refund_notice": "", "qvapay.release_notice": ""}},
    )
    await _append_ruling(
        dispute["_id"],
        _buyer_ruling(
            order,
            plan,
            reason=reason,
            outcome="completed",
            buyer_transfer_id=transaction,
            store_transfer_id=store_transaction,
        ),
        reason=reason,
    )
    return await _finish_resolution(dispute["_id"], order, winner, reason)
