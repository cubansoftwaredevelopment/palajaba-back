import asyncio
from datetime import datetime
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId

from app.database import get_catalog_products_collection, get_customers_collection, get_orders_collection, get_registrations_collection
from app.notifications import service as notification_service
from app.orders.constants import InvoiceType
from fastapi import HTTPException

from app.orders.schemas import (
    CreateOrderRequest,
    CreateSellerManualOrderRequest,
    DeliveryInfo,
    DeliveryInfoPublic,
    OrderAgreementsPublic,
    OrderItemPublic,
    OrderPublic,
    OrderSubtotalPublic,
    UpdateOrderRequest,
)
from app.orders.utils import compute_order_products_revenue
from app.platform_terms import platform_terms_snapshot
from app.products.utils import bump_products_on_order_completed, discounted_amount, public_discount_percent
from app.auth.store_pages import (
    STORE_PAGE_TITLES,
    sanitize_store_page_content,
    store_page_has_content,
    store_pages_from_document,
)
from app.subscriptions.service import is_publicly_listed
from app.exchange_rates.service import resolve_seller_cup_per_unit
from app.utils.currency_conversion import VALID_CURRENCIES
from app.utils.datetime import APP_DISPLAY_TZ, to_utc_naive, utc_now

_DOLLAR_CURRENCIES = {"USD", "QUSD"}


def _calc_subtotals(items: list[dict[str, Any]]) -> list[OrderSubtotalPublic]:
    totals: dict[str, float] = {}
    for item in items:
        currency = item["currency"]
        amount = float(item["unit_price"]) * int(item["quantity"])
        totals[currency] = totals.get(currency, 0.0) + amount

    return [
        OrderSubtotalPublic(currency=currency, amount=round(amount, 2))
        for currency, amount in sorted(totals.items())
    ]


def _image_urls_from_product(product: dict[str, Any] | None) -> list[str]:
    if not product:
        return []
    from app.products.service import product_images_from_document

    urls = []
    for image in product_images_from_document(product):
        url = str(image.get("image_url") or "").strip()
        if url and url not in urls:
            urls.append(url)
    return urls


def apply_order_item_catalog_state(item: dict[str, Any], product: dict[str, Any] | None) -> None:
    if not product or product.get("deleted_at"):
        item["product_deleted"] = True
        item["image_urls"] = []
        item["image_url"] = None
        return
    urls = _image_urls_from_product(product)
    item["product_deleted"] = False
    item["image_urls"] = urls
    item["image_url"] = urls[0] if urls else None


async def _attach_item_photos(docs: list[dict[str, Any]]) -> None:
    product_ids: list[ObjectId] = []
    seen: set[str] = set()
    for doc in docs:
        for item in doc.get("items") or []:
            product_id = str(item.get("product_id") or "")
            if not product_id or product_id in seen:
                continue
            try:
                product_ids.append(ObjectId(product_id))
            except (InvalidId, TypeError):
                continue
            seen.add(product_id)
    products_by_id: dict[str, dict[str, Any]] = {}
    if product_ids:
        products = await get_catalog_products_collection().find(
            {"_id": {"$in": product_ids}, "deleted_at": None},
            {"image_url": 1, "images": 1, "image_public_id": 1, "deleted_at": 1},
        ).to_list(length=len(product_ids))
        products_by_id = {str(product["_id"]): product for product in products}
    for doc in docs:
        for item in doc.get("items") or []:
            apply_order_item_catalog_state(
                item,
                products_by_id.get(str(item.get("product_id") or "")),
            )


def _public_items(items: list[dict[str, Any]]) -> list[OrderItemPublic]:
    public = []
    for item in _normalize_items(items):
        source = next((raw for raw in items if str(raw.get("product_id")) == item["product_id"]), {})
        product_deleted = bool(source.get("product_deleted"))
        urls = [] if product_deleted else [str(url) for url in (source.get("image_urls") or []) if url]
        image_url = "" if product_deleted else str(source.get("image_url") or "").strip()
        if image_url and image_url not in urls:
            urls.insert(0, image_url)
        public.append(OrderItemPublic(
            **item,
            image_url=urls[0] if urls else None,
            image_urls=urls,
            product_deleted=product_deleted,
        ))
    return public


def _normalize_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized = []
    for item in items:
        quantity = int(item["quantity"])
        unit_price = float(item["unit_price"])
        normalized.append(
            {
                "product_id": str(item["product_id"]),
                "name": item["name"],
                "quantity": quantity,
                "unit_price": unit_price,
                "currency": item["currency"],
                "line_total": round(unit_price * quantity, 2),
            }
        )
    return normalized


def _doc_to_public(doc: dict[str, Any]) -> OrderPublic:
    delivery = doc.get("delivery")
    buyer_zone = doc.get("buyer_zone")

    return OrderPublic(
        id=str(doc["_id"]),
        store_id=doc["seller_id"],
        store_name=doc["store_name"],
        status=doc["status"],
        items=_public_items(doc.get("items") or []),
        subtotals=[OrderSubtotalPublic(**entry) for entry in doc.get("subtotals") or []],
        delivery_requested=bool(doc.get("delivery_requested")),
        delivery=DeliveryInfoPublic(**delivery) if delivery else None,
        delivery_price=doc.get("delivery_price"),
        delivery_currency=doc.get("delivery_currency"),
        payment_currency=doc.get("payment_currency"),
        buyer_zone=buyer_zone,
        origin=doc.get("origin") or "platform",
        gestor_id=doc.get("gestor_id"),
        gestor_username=doc.get("gestor_username"),
        buyer_id=doc.get("buyer_id"),
        buyer_name=doc.get("buyer_name"),
        buyer_email=doc.get("buyer_email"),
        buyer_phone=doc.get("buyer_phone"),
        created_at=doc["created_at"],
        updated_at=doc["updated_at"],
        completed_at=doc.get("completed_at"),
        payment_method=doc.get("payment_method") or "contact",
        qvapay=_public_qvapay(doc.get("qvapay")),
        store_agreements=_public_store_agreements(doc.get("store_agreements")),
        platform_terms=_public_platform_terms(doc.get("platform_terms")),
        mensajeria=doc.get("mensajeria"),
    )


_AGREEMENT_REQUIRED = {
    "delivery_policy": "Debes aceptar la política de entrega de la tienda.",
    "terms": "Debes aceptar los términos y condiciones de la tienda.",
}


def _public_store_agreements(value: Any) -> OrderAgreementsPublic | None:
    if not isinstance(value, dict) or not value:
        return None
    return OrderAgreementsPublic(**value)


def _store_agreements_snapshot(
    seller: dict[str, Any],
    *,
    accepted_delivery_policy: bool,
    accepted_terms: bool,
    now,
    required: bool,
) -> dict[str, Any] | None:
    pages = store_pages_from_document(seller)
    accepted = {
        "delivery_policy": accepted_delivery_policy,
        "terms": accepted_terms,
    }
    recorded: dict[str, Any] = {}
    for key, was_accepted in accepted.items():
        content = pages.get(key)
        if not store_page_has_content(content):
            continue
        if not was_accepted:
            if required:
                raise ValueError(_AGREEMENT_REQUIRED[key])
            continue
        try:
            clean = sanitize_store_page_content(content)
        except HTTPException as exc:
            raise ValueError("La tienda tiene una página que no se puede registrar en el pedido.") from exc
        recorded[key] = {
            "title": STORE_PAGE_TITLES[key],
            "content": clean,
            "accepted_at": now,
        }
    return recorded or None


def _public_platform_terms(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not isinstance(value.get("sections"), list) or not value.get("version"):
        return None
    return value


def _public_qvapay(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    return {
        "request_status": value.get("request_status"),
        "payment_status": value.get("payment_status"),
        "invoice_url": value.get("invoice_url"),
        "invoice_amount_usd": value.get("invoice_amount_usd"),
        "products_amount_usd": value.get("products_amount_usd"),
        "delivery_amount_usd": value.get("delivery_amount_usd"),
        "fee_usd": value.get("fee_usd"),
        "refund_amount_usd": value.get("refund_amount_usd"),
        "store_payout_usd": value.get("store_payout_usd"),
        "evidence": value.get("evidence"),
        "evidence_history": value.get("evidence_history") if isinstance(value.get("evidence_history"), list) else [],
        "buyer_support_reported": bool(value.get("buyer_support_reported")),
        "seller_support_reported": bool(value.get("seller_support_reported")),
        "dispute_winner": value.get("dispute_winner") if value.get("dispute_winner") in {"buyer", "seller"} else None,
        "release_status": value.get("release_status"),
        "release_notice": value.get("release_notice") or None,
        "refund_notice": value.get("refund_notice") or None,
    }


async def ensure_order_indexes() -> None:
    collection = get_orders_collection()
    await collection.create_index([("seller_id", 1), ("created_at", -1)])
    await collection.create_index([("seller_id", 1), ("status", 1), ("created_at", -1)])


async def _get_seller_doc(store_id: str) -> dict[str, Any]:
    try:
        seller_oid = ObjectId(store_id.strip())
    except InvalidId as exc:
        raise ValueError("Tienda no válida.") from exc

    seller = await get_registrations_collection().find_one({"_id": seller_oid})
    if seller is None or not is_publicly_listed(seller):
        raise ValueError("Tienda no encontrada o no disponible.")

    return seller


async def _get_order_doc(seller_id: str, order_id: str) -> dict[str, Any]:
    try:
        order_oid = ObjectId(order_id.strip())
    except InvalidId as exc:
        raise ValueError("Pedido no válido.") from exc

    doc = await get_orders_collection().find_one({"_id": order_oid, "seller_id": seller_id})
    if doc is None:
        raise ValueError("Pedido no encontrado.")

    return doc


def _items_from_create_payload(items: list) -> list[dict[str, Any]]:
    return [
        {
            "product_id": item.product_id,
            "name": item.name,
            "quantity": item.quantity,
            "unit_price": float(item.unit_price),
            "currency": item.currency,
        }
        for item in items
    ]


def _same_payment_currency(left: str, right: str) -> bool:
    a = str(left or "").strip().upper()
    b = str(right or "").strip().upper()
    if not a or not b:
        return False
    if a == b:
        return True
    return a in _DOLLAR_CURRENCIES and b in _DOLLAR_CURRENCIES


def _product_accepted_currencies(product: dict[str, Any], seller: dict[str, Any]) -> set[str]:
    codes = {
        str(code or "").strip().upper()
        for code in [product.get("base_currency"), *(product.get("accepted_currencies") or [])]
        if str(code or "").strip() and str(code or "").strip().upper() != "MLC"
    }
    from app.payments.qvapay import qvapay_escrow_configured

    if bool(seller.get("qvapay_username")) and qvapay_escrow_configured() and ({"USD", "QUSD"} & codes):
        codes.add("QUSD")
    return codes


def _convert_catalog_amount(
    amount: float,
    from_currency: str,
    to_currency: str,
    rates: dict[str, float],
) -> float | None:
    if _same_payment_currency(from_currency, to_currency):
        return float(amount)
    from_rate = rates.get(from_currency)
    to_rate = rates.get(to_currency)
    if not from_rate or not to_rate:
        return None
    converted = float(amount) * float(from_rate) / float(to_rate)
    if to_currency == "CUP":
        return float(round(converted))
    return float(round(converted, 2))


async def _price_items_from_catalog(
    seller: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    require_available: bool,
) -> list[dict[str, Any]]:
    seller_id = str(seller["_id"])
    product_oids: list[ObjectId] = []
    for item in items:
        try:
            product_oids.append(ObjectId(str(item["product_id"])))
        except (InvalidId, TypeError) as exc:
            raise ValueError("Producto no válido.") from exc

    products = await get_catalog_products_collection().find(
        {"_id": {"$in": product_oids}},
    ).to_list(length=len(product_oids))
    docs_by_id = {str(doc["_id"]): doc for doc in products}
    rates = resolve_seller_cup_per_unit(seller)
    priced: list[dict[str, Any]] = []

    for item in items:
        product_id = str(item["product_id"])
        doc = docs_by_id.get(product_id)
        if doc is None:
            raise ValueError("Producto no encontrado.")
        if doc.get("seller_id") != seller_id:
            raise ValueError("No puedes registrar productos de otra tienda.")
        if doc.get("deleted_at") is not None:
            raise ValueError(f"«{doc.get('name', 'Producto')}» ya no está en el catálogo.")
        if require_available and (not doc.get("is_available", True) or doc.get("view_only")):
            raise ValueError(f"«{doc.get('name', 'Producto')}» no está disponible para la venta.")

        base_currency = str(doc.get("base_currency") or "CUP").strip().upper() or "CUP"
        requested = str(item.get("currency") or base_currency).strip().upper() or base_currency
        accepted = _product_accepted_currencies(doc, seller)
        currency = requested if requested in accepted or any(_same_payment_currency(requested, code) for code in accepted) else base_currency
        if currency == "QUSD" and "QUSD" not in accepted:
            currency = base_currency

        sale_amount = discounted_amount(
            float(doc.get("base_price") or 0),
            public_discount_percent(doc, seller),
            currency=base_currency,
        )
        unit_price = _convert_catalog_amount(sale_amount, base_currency, currency, rates)
        if unit_price is None:
            currency = base_currency
            unit_price = sale_amount
        if unit_price <= 0:
            raise ValueError(f"«{doc.get('name', 'Producto')}» no tiene un precio válido.")

        priced.append(
            {
                "product_id": product_id,
                "name": str(doc.get("name") or item.get("name") or "Producto"),
                "quantity": int(item["quantity"]),
                "unit_price": float(unit_price),
                "currency": currency,
            }
        )
    return priced


def _resolve_payment_currency(
    normalized_items: list[dict[str, Any]],
    payment_currency: str | None,
) -> str | None:
    item_currencies = {item["currency"] for item in normalized_items}
    resolved = payment_currency
    if resolved is None and len(item_currencies) == 1:
        resolved = next(iter(item_currencies))
    if resolved and resolved not in VALID_CURRENCIES:
        raise ValueError("Moneda de pago no válida.")
    return resolved


def _build_order_document(
    seller: dict[str, Any],
    *,
    normalized_items: list[dict[str, Any]],
    payment_currency: str | None,
    delivery: DeliveryInfo | None,
    buyer_zone,
    origin: str,
    now,
    gestor_id: str | None = None,
    gestor_username: str | None = None,
    buyer: dict[str, Any] | None = None,
) -> dict[str, Any]:
    document = {
        "seller_id": str(seller["_id"]),
        "store_name": seller["store_name"],
        "status": "pending_confirmation",
        "items": normalized_items,
        "subtotals": [entry.model_dump() for entry in _calc_subtotals(normalized_items)],
        "delivery_requested": delivery is not None,
        "delivery": delivery.model_dump() if delivery else None,
        "delivery_price": None,
        "delivery_currency": None,
        "payment_currency": payment_currency,
        "buyer_zone": buyer_zone.model_dump() if buyer_zone else None,
        "origin": origin,
        "gestor_id": gestor_id,
        "gestor_username": gestor_username,
        "created_at": now,
        "updated_at": now,
        "completed_at": None,
    }
    if buyer:
        document.update(
            {
                "buyer_id": str(buyer["_id"]),
                "buyer_name": buyer["full_name"],
                "buyer_email": buyer["email"],
                "buyer_phone": f"+53{buyer['phone']}",
            }
        )
    return document


async def _rollback_stock_decrements(
    adjustments: list[tuple[ObjectId, int]],
) -> None:
    if not adjustments:
        return

    products_col = get_catalog_products_collection()
    now = to_utc_naive(utc_now())
    for product_oid, quantity in reversed(adjustments):
        await products_col.update_one(
            {"_id": product_oid},
            {
                "$inc": {"stock_quantity": quantity},
                "$set": {"is_available": True, "updated_at": now},
            },
        )


async def _decrement_product_stock(
    seller_id: str,
    normalized_items: list[dict[str, Any]],
    *,
    require_available: bool = True,
) -> list[tuple[ObjectId, int]]:
    products_col = get_catalog_products_collection()
    now = to_utc_naive(utc_now())
    qty_by_product: dict[str, int] = {}
    for item in normalized_items:
        product_id = str(item["product_id"])
        qty_by_product[product_id] = qty_by_product.get(product_id, 0) + int(item["quantity"])

    product_oids: list[ObjectId] = []
    for product_id in qty_by_product:
        try:
            product_oids.append(ObjectId(product_id))
        except InvalidId as exc:
            raise ValueError("Producto no válido.") from exc

    product_docs = await products_col.find(
        {"_id": {"$in": product_oids}},
    ).to_list(length=len(product_oids))
    docs_by_id = {str(doc["_id"]): doc for doc in product_docs}

    for product_id in qty_by_product:
        doc = docs_by_id.get(product_id)
        if doc is None:
            raise ValueError("Producto no encontrado.")
        if doc.get("seller_id") != seller_id:
            raise ValueError("No puedes registrar productos de otra tienda.")
        if doc.get("deleted_at") is not None:
            raise ValueError(f"«{doc.get('name', 'Producto')}» ya no está en el catálogo.")
        # Pedidos del marketplace: solo productos visibles/disponibles.
        # Venta manual: permite todo el catálogo (agotados / solo consulta).
        if require_available and (not doc.get("is_available", True) or doc.get("view_only")):
            raise ValueError(f"«{doc.get('name', 'Producto')}» no está disponible para la venta.")

    applied: list[tuple[ObjectId, int]] = []
    try:
        for product_id, quantity in qty_by_product.items():
            doc = docs_by_id[product_id]
            product_oid = ObjectId(product_id)
            raw_stock = doc.get("stock_quantity")
            if raw_stock is None:
                # Stock ausente significa cantidad ilimitada: no se descuenta.
                continue

            result = await products_col.update_one(
                {
                    "_id": product_oid,
                    "seller_id": seller_id,
                    "stock_quantity": {"$gte": quantity},
                },
                [
                    {
                        "$set": {
                            "stock_quantity": {"$subtract": ["$stock_quantity", quantity]},
                            "updated_at": now,
                        }
                    },
                    {
                        "$set": {
                            "is_available": {"$gt": ["$stock_quantity", 0]},
                        }
                    },
                ],
            )
            if result.modified_count != 1:
                raise ValueError(
                    f"Stock insuficiente para «{doc.get('name', 'producto')}»."
                )
            applied.append((product_oid, quantity))
    except Exception:
        await _rollback_stock_decrements(applied)
        raise

    return applied


async def create_order(payload: CreateOrderRequest, *, customer_id: str) -> OrderPublic:
    try:
        customer_oid = ObjectId(customer_id)
    except Exception as exc:
        raise ValueError("Cuenta de cliente no válida.") from exc
    customer = await get_customers_collection().find_one({"_id": customer_oid})
    if customer is None:
        raise ValueError("Cuenta de cliente no encontrada.")
    if customer.get("purchase_revoked"):
        raise ValueError(
            "Tu acceso para comprar está revocado. Puedes entrar a tu cuenta, pero no puedes hacer pedidos."
        )
    seller = await _get_seller_doc(payload.store_id)
    from app.subscriptions.plugins import seller_has_plugin

    if payload.payment_method == "contact" and not seller_has_plugin(seller, "whatsapp_orders"):
        raise ValueError("Esta tienda solo acepta pagos por QvaPay.")
    priced_items = await _price_items_from_catalog(
        seller,
        _items_from_create_payload(payload.items),
        require_available=True,
    )
    normalized_items = _normalize_items(priced_items)
    payment_currency = _resolve_payment_currency(normalized_items, payload.payment_currency)
    now = to_utc_naive(utc_now())

    doc = _build_order_document(
        seller,
        normalized_items=normalized_items,
        payment_currency=payment_currency,
        delivery=payload.delivery,
        buyer_zone=payload.buyer_zone,
        origin="platform",
        now=now,
        gestor_id=payload.gestor_id,
        gestor_username=payload.gestor_username,
        buyer=customer,
    )
    doc["store_agreements"] = _store_agreements_snapshot(
        seller,
        accepted_delivery_policy=payload.accepted_delivery_policy,
        accepted_terms=payload.accepted_terms,
        now=now,
        required=payload.payment_method == "qvapay",
    )
    doc["platform_terms"] = platform_terms_snapshot(now)
    doc["payment_method"] = payload.payment_method
    if payload.payment_method == "qvapay":
        if not seller.get("qvapay_username"):
            raise ValueError("Esta tienda no tiene QvaPay configurado.")
        if not customer.get("qvapay_username"):
            raise ValueError("Configura tu usuario QvaPay en tu perfil para pagar por QvaPay.")
        from app.payments.qvapay import qvapay_escrow_configured

        if not qvapay_escrow_configured():
            raise ValueError("El pago con QvaPay no está disponible ahora.")
        doc["qvapay"] = {
            "request_status": "pending_seller",
            "payment_status": "not_invoiced",
            "release_status": "held",
            "evidence": None,
            "evidence_history": [],
            "buyer_support_reported": False,
            "seller_support_reported": False,
            "buyer_username": customer["qvapay_username"],
        }

    result = await get_orders_collection().insert_one(doc)
    doc["_id"] = result.inserted_id

    item_count = sum(int(item["quantity"]) for item in normalized_items)
    await notification_service.notify_seller_new_order(
        seller["_id"],
        result.inserted_id,
        item_count=item_count,
        delivery_requested=bool(doc["delivery_requested"]),
    )
    from app.live.hub import publish_seller_data_update
    await publish_seller_data_update(str(seller["_id"]), "orders", "products")

    await _attach_item_photos([doc])
    return _doc_to_public(doc)


async def create_seller_manual_order(
    seller_id: str,
    payload: CreateSellerManualOrderRequest,
) -> OrderPublic:
    try:
        seller_oid = ObjectId(seller_id.strip())
    except InvalidId as exc:
        raise ValueError("Tienda no válida.") from exc

    seller = await get_registrations_collection().find_one({"_id": seller_oid})
    if seller is None:
        raise ValueError("Tienda no encontrada o no disponible.")
    from app.subscriptions.plugins import require_plugin

    require_plugin(seller, "manual_orders")

    priced_items = await _price_items_from_catalog(
        seller,
        _items_from_create_payload(payload.items),
        require_available=False,
    )
    normalized_items = _normalize_items(priced_items)
    payment_currency = _resolve_payment_currency(normalized_items, payload.payment_currency)
    stock_adjustments = await _decrement_product_stock(
        seller_id,
        normalized_items,
        require_available=False,
    )
    now = to_utc_naive(utc_now())
    created_at = now
    if payload.sold_at is not None:
        created_at = to_utc_naive(
            datetime(
                payload.sold_at.year,
                payload.sold_at.month,
                payload.sold_at.day,
                tzinfo=APP_DISPLAY_TZ,
            )
        )

    doc = _build_order_document(
        seller,
        normalized_items=normalized_items,
        payment_currency=payment_currency,
        delivery=payload.delivery,
        buyer_zone=payload.buyer_zone,
        origin="manual",
        now=now,
    )
    if payload.delivery is not None:
        doc["delivery_price"] = float(payload.delivery_price)
        doc["delivery_currency"] = payload.delivery_currency
    doc["created_at"] = created_at
    doc["platform_terms"] = platform_terms_snapshot(now)

    try:
        result = await get_orders_collection().insert_one(doc)
    except Exception:
        await _rollback_stock_decrements(stock_adjustments)
        raise

    doc["_id"] = result.inserted_id
    from app.live.hub import publish_seller_data_update
    await publish_seller_data_update(seller_id, "orders", "products")
    await _attach_item_photos([doc])
    return _doc_to_public(doc)


async def list_seller_orders(seller_id: str, *, offset: int = 0, limit: int = 25) -> dict[str, Any]:
    collection = get_orders_collection()
    base_query = {
        "seller_id": seller_id,
        "$or": [
            {"status": {"$ne": "cancelled"}},
            {"status": "cancelled", "payment_method": "qvapay"},
        ],
    }
    docs = await (
        collection.find(base_query)
        .sort([("created_at", -1), ("_id", -1)])
        .skip(offset)
        .limit(limit)
        .to_list(length=limit)
    )
    total = await collection.count_documents(base_query)
    from app.mensajeros.service import assignment_map, mark_started_orders_in_transit
    summaries = await assignment_map([doc["_id"] for doc in docs])
    transit_ids = await mark_started_orders_in_transit([doc["_id"] for doc in docs if doc.get("status") == "pending_confirmation"])
    for doc in docs:
        if doc["_id"] in transit_ids:
            doc["status"] = "in_transit"
    for doc in docs:
        doc["mensajeria"] = summaries.get(str(doc["_id"]))
    from app.orders.constants import OPEN_ORDER_STATUSES
    pending_count = await collection.count_documents({**base_query, "status": {"$in": list(OPEN_ORDER_STATUSES)}})
    completed_count = await collection.count_documents({**base_query, "status": "completed"})
    await _attach_item_photos(docs)
    return {
        "items": [_doc_to_public(doc) for doc in docs],
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(docs) < total,
        "pending_count": pending_count,
        "completed_count": completed_count,
    }


async def update_seller_order(
    seller_id: str,
    order_id: str,
    payload: UpdateOrderRequest,
) -> OrderPublic:
    doc = await _get_order_doc(seller_id, order_id)

    if doc["status"] == "cancelled" or payload.status == "cancelled":
        raise ValueError("Los pedidos cancelados no se pueden editar.")

    if doc["status"] == "completed" and payload.status == "pending_confirmation":
        raise ValueError("No puedes volver un pedido a pendiente.")

    if payload.items is not None:
        if doc["status"] == "completed":
            raise ValueError("No puedes editar productos de un pedido ya realizado.")
        if not payload.items:
            raise ValueError("El pedido debe tener al menos un producto.")

        raw_items = [
            {
                "product_id": item.product_id,
                "name": item.name,
                "quantity": item.quantity,
                "unit_price": float(item.unit_price),
                "currency": item.currency.strip().upper(),
            }
            for item in payload.items
        ]
        normalized_items = _normalize_items(raw_items)
        doc["items"] = normalized_items
        doc["subtotals"] = [entry.model_dump() for entry in _calc_subtotals(normalized_items)]

    updates: dict[str, Any] = {}
    now = to_utc_naive(utc_now())
    updates["updated_at"] = now

    if payload.items is not None:
        updates["items"] = doc["items"]
        updates["subtotals"] = doc["subtotals"]

    if payload.delivery_price is not None:
        updates["delivery_price"] = float(payload.delivery_price)

    if payload.delivery_currency is not None:
        updates["delivery_currency"] = payload.delivery_currency

    if payload.payment_currency is not None:
        if payload.payment_currency not in VALID_CURRENCIES:
            raise ValueError("Moneda de pago no válida.")
        updates["payment_currency"] = payload.payment_currency

    if payload.status is not None:
        if payload.status == "completed" and doc.get("status") == "in_transit":
            raise ValueError("No puedes marcar como realizado un pedido que está en tránsito.")
        if payload.status == "completed":
            if doc.get("delivery_requested"):
                resolved_delivery_price = (
                    payload.delivery_price
                    if payload.delivery_price is not None
                    else doc.get("delivery_price")
                )
                if resolved_delivery_price is None:
                    raise ValueError(
                        "Indica el precio del domicilio antes de marcar el pedido como realizado."
                    )

            resolved_payment_currency = (
                payload.payment_currency
                if payload.payment_currency is not None
                else doc.get("payment_currency")
            )
            if not resolved_payment_currency:
                raise ValueError(
                    "Selecciona la moneda de pago antes de marcar el pedido como realizado."
                )

            updates["status"] = "completed"
            updates["completed_at"] = now
            merged_doc = {**doc, **updates}
            revenue = compute_order_products_revenue(merged_doc)
            if revenue is not None:
                _, collected_total = revenue
                updates["collected_total"] = collected_total
            else:
                updates["collected_total"] = None
        else:
            updates["status"] = payload.status
            updates["completed_at"] = None
            updates["collected_total"] = None

    if len(updates) == 1 and updates.get("updated_at"):
        await _attach_item_photos([doc])
        return _doc_to_public(doc)

    completing_order = (
        payload.status == "completed"
        and doc["status"] != "completed"
    )
    items_for_popularity = updates.get("items") or doc.get("items") or []

    await get_orders_collection().update_one(
        {"_id": doc["_id"]},
        {"$set": updates},
    )

    if completing_order:
        await bump_products_on_order_completed(items_for_popularity)
        from app.mensajeros.service import release_order_assignments
        await release_order_assignments([doc["_id"]], status="closed")

    updated = await get_orders_collection().find_one({"_id": doc["_id"]})
    from app.live.hub import publish_seller_data_update
    await publish_seller_data_update(seller_id, "orders", "products")
    if doc.get("buyer_id") and doc.get("payment_method") != "qvapay":
        from app.payments.service import _notify_customer
        order_code = str(doc["_id"])[-6:].upper()
        if updated.get("status") == "cancelled" and doc.get("status") != "cancelled":
            await _notify_customer(doc["buyer_id"], str(doc["_id"]), "Pedido cancelado",
                                   f"La tienda canceló el pedido #{order_code}.", "order_cancelled")
        elif updated.get("status") != "completed" and any(updated.get(field) != doc.get(field) for field in updates if field != "updated_at"):
            await _notify_customer(doc["buyer_id"], str(doc["_id"]), "Pedido actualizado",
                                   f"La tienda actualizó los detalles del pedido #{order_code}. Revisa los cambios en tu cuenta.", "order_updated")
    await _attach_item_photos([updated])
    return _doc_to_public(updated)


async def delete_seller_order(seller_id: str, order_id: str) -> None:
    doc = await _get_order_doc(seller_id, order_id)

    from app.orders.constants import OPEN_ORDER_STATUSES
    if doc["status"] not in OPEN_ORDER_STATUSES:
        raise ValueError("Solo puedes cancelar pedidos pendientes de confirmar.")

    now = to_utc_naive(utc_now())
    if doc.get("origin") == "manual":
        adjustments = []
        for item in doc.get("items") or []:
            try:
                adjustments.append((ObjectId(str(item["product_id"])), int(item["quantity"])))
            except (KeyError, TypeError, ValueError, InvalidId):
                continue
        await _rollback_stock_decrements(adjustments)
    await get_orders_collection().update_one(
        {"_id": doc["_id"], "status": {"$in": list(OPEN_ORDER_STATUSES)}},
        {"$set": {"status": "cancelled", "cancelled_at": now, "updated_at": now}},
    )
    from app.mensajeros.service import (
        couriers_on_open_assignment,
        notify_couriers_of_store_cancel,
        release_order_assignments,
    )
    active_couriers = await couriers_on_open_assignment(doc["_id"])
    await release_order_assignments([doc["_id"]], status="cancelled")
    await notify_couriers_of_store_cancel(doc["_id"], active_couriers)
    from app.live.hub import publish_seller_data_update
    await publish_seller_data_update(seller_id, "orders", "products")
    if doc.get("buyer_id") and doc.get("payment_method") != "qvapay":
        from app.payments.service import _notify_customer
        await _notify_customer(doc["buyer_id"], str(doc["_id"]), "Pedido cancelado",
                               f"La tienda canceló el pedido #{str(doc['_id'])[-6:].upper()}.", "order_cancelled")


async def generate_order_invoice_pdf(
    seller_id: str,
    order_id: str,
    invoice_type: InvoiceType,
) -> tuple[bytes, str]:
    doc = await _get_order_doc(seller_id, order_id)
    seller = await get_registrations_collection().find_one({"_id": ObjectId(seller_id)})
    if seller is None:
        raise ValueError("Tienda no encontrada.")

    from app.orders.invoice import build_order_invoice_pdf

    pdf_bytes = await asyncio.to_thread(build_order_invoice_pdf, doc, seller, invoice_type)
    order_code = str(doc["_id"])[-6:].upper()
    suffix = "tienda" if invoice_type == "store" else "transportista"
    filename = f"pedido-{order_code}-{suffix}.pdf"
    return pdf_bytes, filename


async def _seller_store_name(seller_id: str) -> str:
    seller = await get_registrations_collection().find_one({"_id": ObjectId(seller_id)}, {"store_name": 1})
    if seller is None:
        raise ValueError("Tienda no encontrada.")
    return str(seller.get("store_name") or "")


async def generate_order_agreement_pdf(seller_id: str, order_id: str, kind: str) -> tuple[bytes, str]:
    doc = await _get_order_doc(seller_id, order_id)
    agreements = doc.get("store_agreements") if isinstance(doc.get("store_agreements"), dict) else {}
    page = agreements.get(kind) if isinstance(agreements, dict) else None
    if not isinstance(page, dict) or not page.get("content"):
        raise ValueError("Este pedido no tiene ese documento.")
    store_name = await _seller_store_name(seller_id)
    from app.payments.dispute_report import build_agreement_pdf

    return await asyncio.to_thread(build_agreement_pdf, doc, kind, store_name=store_name)


async def generate_order_evidence_pdf(seller_id: str, order_id: str) -> tuple[bytes, str]:
    doc = await _get_order_doc(seller_id, order_id)
    return await _evidence_pdf(doc, await _seller_store_name(seller_id))


async def _get_customer_order_doc(customer_id: str, order_id: str) -> dict[str, Any]:
    try:
        order_oid = ObjectId(order_id.strip())
    except InvalidId as exc:
        raise ValueError("Pedido no válido.") from exc
    doc = await get_orders_collection().find_one({"_id": order_oid, "buyer_id": customer_id})
    if doc is None:
        raise ValueError("Pedido no encontrado.")
    return doc


async def generate_customer_order_agreement_pdf(customer_id: str, order_id: str, kind: str) -> tuple[bytes, str]:
    doc = await _get_customer_order_doc(customer_id, order_id)
    agreements = doc.get("store_agreements") if isinstance(doc.get("store_agreements"), dict) else {}
    page = agreements.get(kind) if isinstance(agreements, dict) else None
    if not isinstance(page, dict) or not page.get("content"):
        raise ValueError("Este pedido no tiene ese documento.")
    from app.payments.dispute_report import build_agreement_pdf

    return await asyncio.to_thread(build_agreement_pdf, doc, kind, store_name=str(doc.get("store_name") or ""))


async def generate_customer_order_evidence_pdf(customer_id: str, order_id: str) -> tuple[bytes, str]:
    doc = await _get_customer_order_doc(customer_id, order_id)
    return await _evidence_pdf(doc, str(doc.get("store_name") or ""))


async def _evidence_pdf(doc: dict[str, Any], store_name: str) -> tuple[bytes, str]:
    qvapay = doc.get("qvapay") if isinstance(doc.get("qvapay"), dict) else {}
    evidence = qvapay.get("evidence") if isinstance(qvapay.get("evidence"), dict) else {}
    if not isinstance(evidence.get("content"), dict):
        raise ValueError("Este pedido no tiene evidencia.")
    from app.payments.dispute_report import build_evidence_pdf

    return await asyncio.to_thread(build_evidence_pdf, doc, store_name=store_name)
