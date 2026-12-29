import hashlib
import json
import re
import uuid
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import HTTPException, UploadFile, status

from app.constants import CURRENCY_CODES, SUPPORTED_CURRENCIES
from app.database import (
    get_catalog_categories_collection,
    get_catalog_products_collection,
    get_orders_collection,
    get_registrations_collection,
)
from app.categories.service import (
    business_category_name,
    normalize_business_category_id,
    parse_product_global_category_id,
)
from app.catalogs.catalog_theme import map_local_category_name_to_business_category
from app.products.schemas import (
    CatalogCategoryCreate,
    CatalogCategoryProductSortUpdate,
    CatalogCategoryPublic,
    CatalogCategoryReorder,
    CatalogProductImagePublic,
    CatalogProductPublic,
    CatalogProductReorder,
    CatalogProductSearchPublic,
    CatalogProductSuggestion,
    CatalogSummaryPublic,
    CurrencyPublic,
)
from app.products.sales_areas import parse_sales_areas, seller_service_areas
from app.products.utils import (
    DEFAULT_PRODUCT_SORT_MODE,
    normalize_product_sort_mode,
    sort_product_docs,
)
from app.catalogs.media_storage import read_image_upload, remove_image, store_image
from app.subscriptions.service import feature_plan_tier, plan_rank, seller_has_product_discounts
from app.products.utils import (
    PRODUCT_DISCOUNT_PLAN_REQUIRED_MESSAGE,
    parse_discount_percent,
    parse_stock_fields,
    parse_unit_amount,
    public_discount_percent,
    public_stock,
    public_unit_amount,
    stored_discount_percent,
)
from app.utils.datetime import to_utc_naive, utc_now

MAX_PRODUCTS_PER_CATEGORY = 100
MAX_PRODUCT_IMAGES = 6
MAX_PRODUCT_DESCRIPTION = 1000
ORDERED_PRODUCT_PREVIEW_LIMIT = 12
ORDERED_PRODUCT_SEARCH_LIMIT = 40


async def _seller_doc(seller_id: str) -> dict[str, Any]:
    try:
        oid = ObjectId(seller_id)
    except InvalidId as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tienda no encontrada.",
        ) from exc
    doc = await get_registrations_collection().find_one({"_id": oid})
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tienda no encontrada.",
        )
    return doc


async def _require_discount_slot(seller_doc: dict[str, Any]) -> None:
    from app.subscriptions.plugins import require_quantity_slot

    current = await get_catalog_products_collection().count_documents(
        {"seller_id": str(seller_doc["_id"]), "discount_percent": {"$gt": 0}}
    )
    require_quantity_slot(
        seller_doc,
        "discounts",
        current,
        legacy_limit=None,
        legacy_included=seller_doc.get("plan_tier") != "custom" and plan_rank(feature_plan_tier(seller_doc)) >= 1,
    )


def _discount_percent_for_write(raw: object, seller_doc: dict[str, Any]) -> int | None:
    percent = parse_discount_percent(raw)
    if percent and not seller_has_product_discounts(seller_doc):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=PRODUCT_DISCOUNT_PLAN_REQUIRED_MESSAGE,
        )
    if not seller_has_product_discounts(seller_doc):
        return None
    return percent


def _normalize_name(name: str) -> str:
    cleaned = re.sub(r"\s+", " ", name.strip())
    if len(cleaned) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El nombre de la categoría debe tener al menos 2 caracteres.",
        )
    return cleaned


def _normalize_product_name(name: str) -> str:
    cleaned = re.sub(r"\s+", " ", name.strip())
    if len(cleaned) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El nombre del producto debe tener al menos 2 caracteres.",
        )
    if len(cleaned) > 120:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El nombre del producto no puede superar 120 caracteres.",
        )
    return cleaned


def _parse_category_id(category_id: str) -> ObjectId:
    try:
        return ObjectId(category_id)
    except InvalidId as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Categoría no encontrada.",
        ) from exc


def _validate_currency(code: str, field_name: str) -> str:
    normalized = code.strip().upper()
    if normalized not in CURRENCY_CODES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{field_name} no es una moneda válida.",
        )
    return normalized


def _parse_accepted_currencies(raw: str, base_currency: str) -> list[str]:
    try:
        parsed = json.loads(raw or "[]")
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Las monedas aceptadas tienen un formato inválido.",
        ) from exc

    if not isinstance(parsed, list):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Las monedas aceptadas deben ser una lista.",
        )

    accepted: list[str] = []
    for item in parsed:
        if not isinstance(item, str):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Las monedas aceptadas deben ser códigos válidos.",
            )
        normalized = item.strip().upper()
        if normalized == "MLC":
            continue
        code = _validate_currency(normalized, "Una moneda aceptada")
        if code == base_currency:
            continue
        if code not in accepted:
            accepted.append(code)
    return accepted


def document_to_product(
    doc: dict[str, Any],
    seller_doc: dict[str, Any] | None = None,
) -> CatalogProductPublic:
    global_category_id = str(doc.get("global_category_id") or "otros").strip().lower()
    images = public_product_images(doc)
    frontal_url = next((image.image_url for image in images if image.is_frontal), None)
    return CatalogProductPublic(
        id=str(doc["_id"]),
        category_id=str(doc.get("category_id") or ""),
        global_category_id=global_category_id,
        global_category_name=business_category_name(global_category_id),
        name=doc["name"],
        description=doc.get("description"),
        image_url=frontal_url or str(doc.get("image_url") or ""),
        images=images,
        base_price=float(doc["base_price"]),
        base_currency=doc["base_currency"],
        discount_percent=public_discount_percent(doc, seller_doc),
        accepted_currencies=list(doc.get("accepted_currencies") or []),
        offers_delivery=bool(doc.get("offers_delivery")),
        sales_areas=list(doc.get("sales_areas") or []),
        view_only=bool(doc.get("view_only")),
        is_available=bool(doc.get("is_available", True)),
        popularity=int(doc.get("popularity") or 0),
        sort_order=int(doc.get("sort_order") or 0),
        stock_quantity=public_stock(doc)[0],
        stock_unit=public_stock(doc)[1],
        unit_amount=public_unit_amount(doc),
    )


def document_to_category(doc: dict[str, Any], products: list[CatalogProductPublic] | None = None) -> CatalogCategoryPublic:
    return CatalogCategoryPublic(
        id=str(doc["_id"]),
        name=doc["name"],
        product_count=int(doc.get("product_count") or 0),
        product_sort_mode=normalize_product_sort_mode(doc.get("product_sort_mode")),
        products=products or [],
    )


def get_supported_currencies() -> list[CurrencyPublic]:
    return [CurrencyPublic(**item) for item in SUPPORTED_CURRENCIES]


async def _renormalize_category_sort_orders(seller_id: str) -> None:
    collection = get_catalog_categories_collection()
    docs = await collection.find({"seller_id": seller_id}).sort(
        [("sort_order", 1), ("created_at", 1)]
    ).to_list(length=None)
    now = to_utc_naive(utc_now())
    for index, doc in enumerate(docs):
        if doc.get("sort_order") != index:
            await collection.update_one(
                {"_id": doc["_id"]},
                {"$set": {"sort_order": index, "updated_at": now}},
            )


async def _backfill_category_sort_orders() -> None:
    categories = get_catalog_categories_collection()
    seller_ids = await categories.distinct("seller_id")
    for seller_id in seller_ids:
        if seller_id:
            await _renormalize_category_sort_orders(seller_id)


async def ensure_catalog_indexes() -> None:
    categories = get_catalog_categories_collection()
    products = get_catalog_products_collection()
    await categories.create_index([("seller_id", 1), ("name", 1)], unique=True)
    await categories.create_index([("seller_id", 1), ("sort_order", 1)])
    await products.create_index([("seller_id", 1), ("category_id", 1), ("sort_order", 1)])
    await products.create_index([("seller_id", 1), ("global_category_id", 1), ("sort_order", 1)])
    await _backfill_category_sort_orders()
    await _backfill_product_categories()

    from app.products.utils import ensure_popularity_field

    await ensure_popularity_field()


async def _backfill_product_categories() -> None:
    products_col = get_catalog_products_collection()
    categories_col = get_catalog_categories_collection()
    registrations_col = get_registrations_collection()

    cursor = products_col.find({"global_category_id": {"$exists": False}})
    async for product in cursor:
        global_category_id = "otros"
        category_oid = product.get("category_id")
        if isinstance(category_oid, ObjectId):
            seller_category = await categories_col.find_one({"_id": category_oid})
            global_category_id = map_local_category_name_to_business_category(
                seller_category.get("name") if seller_category else None
            )
        await products_col.update_one(
            {"_id": product["_id"]},
            {"$set": {"global_category_id": global_category_id}},
        )

    cursor = products_col.find({"category_id": {"$exists": False}})
    async for product in cursor:
        seller_id = product.get("seller_id")
        if not seller_id:
            continue
        local_category = await categories_col.find_one({"seller_id": seller_id})
        if not local_category:
            continue
        await products_col.update_one(
            {"_id": product["_id"]},
            {"$set": {"category_id": local_category["_id"]}},
        )

    category_docs = await categories_col.find({}).to_list(length=None)
    for category_doc in category_docs:
        seller_id = category_doc.get("seller_id")
        category_oid = category_doc.get("_id")
        if not seller_id or not category_oid:
            continue
        count = await products_col.count_documents(
            {"seller_id": seller_id, "category_id": category_oid, "deleted_at": None}
        )
        await categories_col.update_one(
            {"_id": category_oid},
            {"$set": {"product_count": count}},
        )


def _validate_global_category_for_seller(seller_id: str, global_category_id: str) -> str:
    del seller_id
    try:
        return parse_product_global_category_id(global_category_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


async def _refresh_seller_global_categories(seller_id: str) -> None:
    try:
        seller_oid = ObjectId(seller_id)
    except InvalidId:
        return

    product_ids = await get_catalog_products_collection().distinct(
        "global_category_id",
        {"seller_id": seller_id, "deleted_at": None},
    )
    category_ids = sorted(
        {
            normalize_business_category_id(str(item))
            for item in product_ids
            if item
        }
    )
    await get_registrations_collection().update_one(
        {"_id": seller_oid},
        {"$set": {"category_ids": category_ids, "updated_at": to_utc_naive(utc_now())}},
    )


async def _validate_local_category_id(seller_id: str, category_id: str) -> ObjectId:
    oid = _parse_category_id(category_id)
    collection = get_catalog_categories_collection()
    doc = await collection.find_one({"_id": oid, "seller_id": seller_id})
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Selecciona una categoría local válida de tu catálogo.",
        )
    return oid


async def _set_categories_alphabetical_sort(seller_id: str, category_oids: list[ObjectId]) -> None:
    unique_oids = list(dict.fromkeys(category_oids))
    if not unique_oids:
        return
    await get_catalog_categories_collection().update_many(
        {"seller_id": seller_id, "_id": {"$in": unique_oids}},
        {"$set": {"product_sort_mode": "alphabetical", "updated_at": to_utc_naive(utc_now())}},
    )


async def _sync_local_category_product_count(seller_id: str, category_oid: ObjectId) -> None:
    products_col = get_catalog_products_collection()
    categories_col = get_catalog_categories_collection()
    count = await products_col.count_documents(
        {"seller_id": seller_id, "category_id": category_oid, "deleted_at": None}
    )
    await categories_col.update_one(
        {"_id": category_oid, "seller_id": seller_id},
        {"$set": {"product_count": count}},
    )


def catalog_product_search_limit(query: str) -> int:
    if query.strip():
        return ORDERED_PRODUCT_SEARCH_LIMIT
    return ORDERED_PRODUCT_PREVIEW_LIMIT


def catalog_product_search_filter(
    seller_id: str,
    query: str,
    category_ids: list[ObjectId],
) -> dict[str, Any]:
    """Todo el catálogo del seller (incl. no disponibles / solo consulta)."""
    product_filter: dict[str, Any] = {
        "seller_id": seller_id,
        "deleted_at": None,
    }
    normalized = query.strip()
    if not normalized:
        return product_filter

    regex = {"$regex": re.escape(normalized), "$options": "i"}
    clauses: list[dict[str, Any]] = [{"name": regex}]
    if category_ids:
        clauses.append({"category_id": {"$in": category_ids}})
    product_filter["$or"] = clauses
    return product_filter


async def search_seller_ordered_products(seller_id: str, query: str) -> CatalogProductSearchPublic:
    products_col = get_catalog_products_collection()
    catalog_filter = {"seller_id": seller_id, "deleted_at": None}
    has_catalog = await products_col.find_one(catalog_filter, {"_id": 1}) is not None
    if not has_catalog:
        return CatalogProductSearchPublic(has_ordered_products=False)

    normalized = query.strip()
    category_ids: list[ObjectId] = []
    if normalized:
        category_ids = await get_catalog_categories_collection().distinct(
            "_id",
            {
                "seller_id": seller_id,
                "name": {"$regex": re.escape(normalized), "$options": "i"},
            },
        )

    product_filter = catalog_product_search_filter(seller_id, normalized, category_ids)
    total = await products_col.count_documents(product_filter)
    limit = catalog_product_search_limit(normalized)
    docs = await products_col.find(product_filter).sort("name", 1).limit(limit).to_list(length=limit)

    category_oids = [doc["category_id"] for doc in docs if doc.get("category_id") is not None]
    category_docs = []
    if category_oids:
        category_docs = await get_catalog_categories_collection().find(
            {"_id": {"$in": category_oids}}
        ).to_list(length=None)
    category_names = {doc["_id"]: doc.get("name") or "" for doc in category_docs}
    seller_doc = await _seller_doc(seller_id)

    suggestions = [
        CatalogProductSuggestion(
            id=str(doc["_id"]),
            name=doc["name"],
            category_name=category_names.get(doc.get("category_id"), ""),
            base_price=float(doc["base_price"]),
            base_currency=doc["base_currency"],
            discount_percent=public_discount_percent(doc, seller_doc),
            stock_quantity=public_stock(doc)[0],
            stock_unit=public_stock(doc)[1],
            unit_amount=public_unit_amount(doc),
        )
        for doc in docs
    ]
    return CatalogProductSearchPublic(
        products=suggestions,
        total=total,
        # Campo legacy: indica si hay productos en el catálogo.
        has_ordered_products=True,
    )


async def get_catalog_summary(seller_id: str) -> CatalogSummaryPublic:
    categories_col = get_catalog_categories_collection()
    products_col = get_catalog_products_collection()

    seller_doc = await _seller_doc(seller_id)
    category_docs = await categories_col.find({"seller_id": seller_id}).sort("sort_order", 1).to_list(length=None)
    product_docs = await products_col.find({"seller_id": seller_id, "deleted_at": None}).to_list(length=None)

    products_by_category: dict[str, list[dict[str, Any]]] = {}
    for doc in product_docs:
        category_key = str(doc.get("category_id") or "")
        products_by_category.setdefault(category_key, []).append(doc)

    categories: list[CatalogCategoryPublic] = []
    for category_doc in category_docs:
        category_id = str(category_doc["_id"])
        mode = normalize_product_sort_mode(category_doc.get("product_sort_mode"))
        raw_products = sort_product_docs(products_by_category.get(category_id, []), mode)
        products = [document_to_product(doc, seller_doc) for doc in raw_products]
        categories.append(
            document_to_category(
                {**category_doc, "product_count": len(products)},
                products=products,
            )
        )

    return CatalogSummaryPublic(categories=categories, total_products=len(product_docs))


async def create_catalog_category(seller_id: str, payload: CatalogCategoryCreate) -> CatalogCategoryPublic:
    name = _normalize_name(payload.name)
    collection = get_catalog_categories_collection()
    existing_count = await collection.count_documents({"seller_id": seller_id})

    duplicate = await collection.find_one({"seller_id": seller_id, "name": {"$regex": f"^{re.escape(name)}$", "$options": "i"}})
    if duplicate:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ya tienes una categoría con ese nombre.",
        )

    now = to_utc_naive(utc_now())
    doc = {
        "seller_id": seller_id,
        "name": name,
        "product_count": 0,
        "sort_order": existing_count,
        "product_sort_mode": DEFAULT_PRODUCT_SORT_MODE,
        "created_at": now,
        "updated_at": now,
    }
    result = await collection.insert_one(doc)
    doc["_id"] = result.inserted_id
    return document_to_category(doc)


MIN_CATALOG_PRODUCTS = 5
MIN_CATALOG_PRODUCTS_DETAIL = (
    "No puedes tener menos de 5 productos. Si quieres modificarlos, entra a editar."
)


async def _active_product_count(seller_id: str) -> int:
    return await get_catalog_products_collection().count_documents(
        {"seller_id": seller_id, "deleted_at": None}
    )


def _reject_if_below_minimum_products(remaining: int) -> None:
    if remaining < MIN_CATALOG_PRODUCTS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=MIN_CATALOG_PRODUCTS_DETAIL,
        )


async def delete_catalog_category(seller_id: str, category_id: str) -> None:
    oid = _parse_category_id(category_id)
    categories_col = get_catalog_categories_collection()
    doc = await categories_col.find_one({"_id": oid, "seller_id": seller_id})
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Categoría no encontrada.",
        )

    products_col = get_catalog_products_collection()
    active_in_category = await products_col.count_documents(
        {"seller_id": seller_id, "category_id": oid, "deleted_at": None}
    )
    if active_in_category:
        total = await _active_product_count(seller_id)
        _reject_if_below_minimum_products(total - active_in_category)

    product_docs = await products_col.find(
        {"seller_id": seller_id, "category_id": oid},
    ).to_list(length=None)

    for product_doc in product_docs:
        await _delete_product_image_file(
            product_doc.get("image_url"),
            public_id=product_doc.get("image_public_id"),
        )

    if product_docs:
        from app.products.utils import delete_popularity_events_for_products

        await delete_popularity_events_for_products(
            [str(product_doc["_id"]) for product_doc in product_docs]
        )
        await products_col.delete_many({"seller_id": seller_id, "category_id": oid})

    await categories_col.delete_one({"_id": oid})
    await _renormalize_category_sort_orders(seller_id)
    await _refresh_seller_global_categories(seller_id)


async def reorder_catalog_categories(
    seller_id: str,
    payload: CatalogCategoryReorder,
) -> CatalogSummaryPublic:
    collection = get_catalog_categories_collection()
    existing_docs = await collection.find({"seller_id": seller_id}).to_list(length=None)
    existing_ids = {str(doc["_id"]) for doc in existing_docs}

    if not existing_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Aún no tienes categorías para ordenar.",
        )

    if len(payload.category_ids) != len(existing_ids):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La lista debe incluir todas tus categorías.",
        )

    if set(payload.category_ids) != existing_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La lista contiene categorías inválidas o duplicadas.",
        )

    now = to_utc_naive(utc_now())
    for index, category_id in enumerate(payload.category_ids):
        category_oid = _parse_category_id(category_id)
        await collection.update_one(
            {"_id": category_oid, "seller_id": seller_id},
            {"$set": {"sort_order": index, "updated_at": now}},
        )

    return await get_catalog_summary(seller_id)


async def _apply_product_sort_order(
    seller_id: str,
    category_oid: ObjectId,
    ordered_product_ids: list[str],
) -> None:
    products_col = get_catalog_products_collection()
    now = to_utc_naive(utc_now())
    for index, product_id in enumerate(ordered_product_ids):
        try:
            product_oid = ObjectId(product_id)
        except InvalidId as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="La lista contiene productos inválidos.",
            ) from exc
        result = await products_col.update_one(
            {
                "_id": product_oid,
                "seller_id": seller_id,
                "category_id": category_oid,
            },
            {"$set": {"sort_order": index, "updated_at": now}},
        )
        if result.matched_count == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="La lista contiene productos inválidos o duplicados.",
            )


async def _snapshot_category_product_order(
    seller_id: str,
    category_doc: dict[str, Any],
) -> None:
    products_col = get_catalog_products_collection()
    category_oid = category_doc["_id"]
    mode = normalize_product_sort_mode(category_doc.get("product_sort_mode"))
    product_docs = await products_col.find(
        {"seller_id": seller_id, "category_id": category_oid},
    ).to_list(length=None)
    if not product_docs:
        return
    ordered_ids = [str(doc["_id"]) for doc in sort_product_docs(product_docs, mode)]
    await _apply_product_sort_order(seller_id, category_oid, ordered_ids)


async def update_category_product_sort_mode(
    seller_id: str,
    category_id: str,
    payload: CatalogCategoryProductSortUpdate,
) -> CatalogSummaryPublic:
    category_oid = _parse_category_id(category_id)
    categories_col = get_catalog_categories_collection()
    category_doc = await categories_col.find_one({"_id": category_oid, "seller_id": seller_id})
    if not category_doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Categoría no encontrada.",
        )

    current_mode = normalize_product_sort_mode(category_doc.get("product_sort_mode"))
    next_mode = normalize_product_sort_mode(payload.product_sort_mode)
    now = to_utc_naive(utc_now())

    if next_mode == "manual" and current_mode != "manual":
        await _snapshot_category_product_order(seller_id, category_doc)

    await categories_col.update_one(
        {"_id": category_oid, "seller_id": seller_id},
        {"$set": {"product_sort_mode": next_mode, "updated_at": now}},
    )

    return await get_catalog_summary(seller_id)


async def reorder_catalog_products(
    seller_id: str,
    category_id: str,
    payload: CatalogProductReorder,
) -> CatalogSummaryPublic:
    category_oid = _parse_category_id(category_id)
    categories_col = get_catalog_categories_collection()
    category_doc = await categories_col.find_one({"_id": category_oid, "seller_id": seller_id})
    if not category_doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Categoría no encontrada.",
        )

    mode = normalize_product_sort_mode(category_doc.get("product_sort_mode"))
    if mode != "manual":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Solo puedes reordenar productos cuando el modo es manual.",
        )

    products_col = get_catalog_products_collection()
    existing_docs = await products_col.find(
        {"seller_id": seller_id, "category_id": category_oid},
    ).to_list(length=None)
    existing_ids = {str(doc["_id"]) for doc in existing_docs}

    if not existing_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Esta categoría no tiene productos para ordenar.",
        )

    if len(payload.product_ids) != len(existing_ids):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La lista debe incluir todos los productos de la categoría.",
        )

    if set(payload.product_ids) != existing_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La lista contiene productos inválidos o duplicados.",
        )

    await _apply_product_sort_order(seller_id, category_oid, payload.product_ids)
    return await get_catalog_summary(seller_id)


def product_images_from_document(doc: dict[str, Any]) -> list[dict[str, Any]]:
    raw_images = doc.get("images")
    images: list[dict[str, Any]] = []
    if isinstance(raw_images, list):
        for item in raw_images:
            if not isinstance(item, dict):
                continue
            image_url = str(item.get("image_url") or "").strip()
            image_id = str(item.get("id") or "").strip()
            if not image_url or not image_id:
                continue
            images.append(
                {
                    "id": image_id,
                    "image_url": image_url,
                    "image_public_id": item.get("image_public_id"),
                    "is_frontal": bool(item.get("is_frontal")),
                    **(
                        {"content_hash": str(item.get("content_hash"))}
                        if item.get("content_hash")
                        else {}
                    ),
                }
            )
    if images:
        return _with_single_frontal(images)
    image_url = str(doc.get("image_url") or "").strip()
    if not image_url:
        return []
    return [
        {
            "id": "legacy",
            "image_url": image_url,
            "image_public_id": doc.get("image_public_id"),
            "is_frontal": True,
        }
    ]


def public_product_images(doc: dict[str, Any]) -> list[CatalogProductImagePublic]:
    images = product_images_from_document(doc)
    frontal = [image for image in images if image["is_frontal"]]
    rest = [image for image in images if not image["is_frontal"]]
    return [
        CatalogProductImagePublic(
            id=image["id"],
            image_url=image["image_url"],
            is_frontal=image["is_frontal"],
        )
        for image in [*frontal, *rest]
    ]


def _with_single_frontal(images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not images:
        return []
    if len(images) == 1:
        images[0]["is_frontal"] = True
        return images
    frontal_indexes = [index for index, image in enumerate(images) if image["is_frontal"]]
    chosen = frontal_indexes[0] if frontal_indexes else 0
    for index, image in enumerate(images):
        image["is_frontal"] = index == chosen
    return images


def _frontal_fields(images: list[dict[str, Any]]) -> dict[str, Any]:
    frontal = next((image for image in images if image["is_frontal"]), images[0])
    return {
        "image_url": frontal["image_url"],
        "image_public_id": frontal.get("image_public_id"),
        "images": images,
    }


def _named_uploads(
    photo: UploadFile | None,
    photos: list[UploadFile] | None,
) -> list[UploadFile]:
    uploads: list[UploadFile] = []
    if photo is not None and photo.filename:
        uploads.append(photo)
    for item in photos or []:
        if item is not None and item.filename:
            uploads.append(item)
    return uploads


def _parse_remove_image_ids(raw: str | None) -> list[str]:
    if raw is None or not str(raw).strip():
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La lista de fotos a quitar no es válida.",
        ) from exc
    if not isinstance(parsed, list) or any(not isinstance(item, str) for item in parsed):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La lista de fotos a quitar no es válida.",
        )
    return [item.strip() for item in parsed if item.strip()]


async def _delete_stored_images(images: list[dict[str, Any]]) -> None:
    for image in images:
        await _delete_product_image_file(
            image.get("image_url"),
            public_id=image.get("image_public_id"),
        )


async def _save_product_photo(seller_id: str, file: UploadFile):
    content, content_type = await read_image_upload(file)
    return await store_image(
        content,
        content_type,
        scope="products",
        owner_id=seller_id,
    )


def _area_keys(areas: list[dict[str, Any]] | None) -> list[tuple[str, str]]:
    keys = []
    for area in areas or []:
        if not isinstance(area, dict):
            continue
        keys.append((str(area.get("province_id") or ""), str(area.get("municipality_id") or "")))
    return sorted(keys)


def _same_catalog_product(
    doc: dict[str, Any],
    *,
    name: str,
    description: str | None,
    base_price: float,
    base_currency: str,
    discount_percent: int | None,
    accepted_currencies: list[str],
    global_category_id: str,
    offers_delivery: bool,
    sales_areas: list[dict[str, Any]],
    view_only: bool,
    is_available: bool,
    stock_quantity: int | None,
    stock_unit: str,
    unit_amount: float | None,
    images: list[dict[str, Any]],
) -> bool:
    if str(doc.get("name") or "") != name:
        return False
    if (doc.get("description") or None) != description:
        return False
    try:
        same_price = round(float(doc.get("base_price")), 2) == round(float(base_price), 2)
    except (TypeError, ValueError):
        return False
    if not same_price or str(doc.get("base_currency") or "") != base_currency:
        return False
    stored_discount = doc.get("discount_percent")
    if stored_discount is not None:
        stored_discount = int(stored_discount)
    if stored_discount != discount_percent:
        return False
    if list(doc.get("accepted_currencies") or []) != list(accepted_currencies):
        return False
    if str(doc.get("global_category_id") or "") != global_category_id:
        return False
    if bool(doc.get("offers_delivery")) != bool(offers_delivery):
        return False
    if bool(doc.get("view_only")) != bool(view_only):
        return False
    if bool(doc.get("is_available")) != bool(is_available):
        return False
    stored_stock, stored_unit = public_stock(doc)
    if stored_stock != stock_quantity or stored_unit != stock_unit:
        return False
    if public_unit_amount(doc) != unit_amount:
        return False
    if _area_keys(doc.get("sales_areas")) != _area_keys(sales_areas):
        return False
    stored_images = doc.get("images") if isinstance(doc.get("images"), list) else []
    if len(stored_images) != len(images):
        return False
    for stored, incoming in zip(stored_images, images):
        if not isinstance(stored, dict):
            return False
        if str(stored.get("content_hash") or "") != incoming["content_hash"]:
            return False
        if bool(stored.get("is_frontal")) != bool(incoming["is_frontal"]):
            return False
    return True


async def create_catalog_product(
    seller_id: str,
    *,
    name: str,
    description: str | None,
    base_price: float,
    base_currency: str,
    accepted_currencies_raw: str,
    category_id: str,
    global_category_id: str,
    offers_delivery: bool,
    view_only: bool,
    is_available: bool,
    photo: UploadFile | None = None,
    photos: list[UploadFile] | None = None,
    frontal_index: int = 0,
    discount_percent: object = None,
    sales_areas_raw: str | None = None,
    stock_quantity: object = None,
    stock_unit: object = None,
    unit_amount: object = None,
) -> tuple[CatalogProductPublic, bool]:
    seller_doc = await _seller_doc(seller_id)
    normalized_discount = _discount_percent_for_write(discount_percent, seller_doc)
    if normalized_discount:
        await _require_discount_slot(seller_doc)
    local_category_oid = await _validate_local_category_id(seller_id, category_id)
    normalized_global_category_id = _validate_global_category_for_seller(
        seller_id,
        global_category_id,
    )
    products = get_catalog_products_collection()

    normalized_name = _normalize_product_name(name)
    normalized_currency = _validate_currency(base_currency, "La moneda base")
    accepted_currencies = _parse_accepted_currencies(accepted_currencies_raw, normalized_currency)

    if base_price <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El precio base debe ser mayor que cero.",
        )
    if base_price > 999_999_999:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El precio base es demasiado alto.",
        )

    cleaned_description = None
    if description:
        cleaned_description = description.strip() or None
        if cleaned_description and len(cleaned_description) > MAX_PRODUCT_DESCRIPTION:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"La descripción no puede superar {MAX_PRODUCT_DESCRIPTION} caracteres.",
            )

    uploads = _named_uploads(photo, photos)
    if not uploads:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sube al menos una foto del producto.",
        )
    if len(uploads) > MAX_PRODUCT_IMAGES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Un producto puede tener hasta {MAX_PRODUCT_IMAGES} fotos.",
        )
    if len(uploads) == 1:
        frontal_index = 0
    elif frontal_index < 0 or frontal_index >= len(uploads):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Elige una foto frontal válida.",
        )
    prepared_images: list[dict[str, Any]] = []
    for index, upload in enumerate(uploads):
        content, content_type = await read_image_upload(upload)
        prepared_images.append(
            {
                "content": content,
                "content_type": content_type,
                "content_hash": hashlib.sha256(content).hexdigest(),
                "is_frontal": index == frontal_index,
            }
        )
    sales_areas = parse_sales_areas(
        sales_areas_raw,
        seller_doc,
        offers_delivery=bool(offers_delivery),
    )
    normalized_stock, normalized_unit = parse_stock_fields(stock_quantity, stock_unit)
    normalized_unit_amount = parse_unit_amount(unit_amount, normalized_unit)
    available = bool(is_available) and (normalized_stock is None or normalized_stock > 0)
    candidates = await products.find(
        {
            "seller_id": seller_id,
            "deleted_at": None,
            "category_id": local_category_oid,
            "name": normalized_name,
        }
    ).to_list(length=100)
    for candidate in candidates:
        if _same_catalog_product(
            candidate,
            name=normalized_name,
            description=cleaned_description,
            base_price=float(base_price),
            base_currency=normalized_currency,
            discount_percent=normalized_discount,
            accepted_currencies=accepted_currencies,
            global_category_id=normalized_global_category_id,
            offers_delivery=bool(offers_delivery),
            sales_areas=sales_areas,
            view_only=bool(view_only),
            is_available=available,
            stock_quantity=normalized_stock,
            stock_unit=normalized_unit,
            unit_amount=normalized_unit_amount,
            images=prepared_images,
        ):
            return document_to_product(candidate, seller_doc), False

    product_count = await products.count_documents(
        {"seller_id": seller_id, "category_id": local_category_oid, "deleted_at": None}
    )
    if product_count >= MAX_PRODUCTS_PER_CATEGORY:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"No puedes agregar más de {MAX_PRODUCTS_PER_CATEGORY} productos en una categoría.",
        )

    stored_images: list[dict[str, Any]] = []
    for prepared in prepared_images:
        stored = await store_image(
            prepared["content"],
            prepared["content_type"],
            scope="products",
            owner_id=seller_id,
        )
        stored_images.append(
            {
                "id": uuid.uuid4().hex,
                "image_url": stored.url,
                "image_public_id": stored.public_id,
                "content_hash": prepared["content_hash"],
                "is_frontal": prepared["is_frontal"],
            }
        )
    now = to_utc_naive(utc_now())
    doc = {
        "seller_id": seller_id,
        "category_id": local_category_oid,
        "global_category_id": normalized_global_category_id,
        "name": normalized_name,
        "description": cleaned_description,
        **_frontal_fields(stored_images),
        "base_price": float(base_price),
        "base_currency": normalized_currency,
        "discount_percent": normalized_discount,
        "accepted_currencies": accepted_currencies,
        "offers_delivery": bool(offers_delivery),
        "sales_areas": sales_areas,
        "view_only": bool(view_only),
        "is_available": available,
        "stock_quantity": normalized_stock,
        "stock_unit": normalized_unit,
        "unit_amount": normalized_unit_amount,
        "sort_order": product_count,
        "popularity": 0,
        "created_at": now,
        "updated_at": now,
    }
    result = await products.insert_one(doc)
    doc["_id"] = result.inserted_id
    await _sync_local_category_product_count(seller_id, local_category_oid)
    await _refresh_seller_global_categories(seller_id)

    return document_to_product(doc, seller_doc), True


async def _delete_product_image_file(
    image_url: str | None,
    *,
    public_id: str | None = None,
) -> None:
    await remove_image(image_url, public_id=public_id)


async def _get_product_doc(seller_id: str, product_id: str) -> dict[str, Any]:
    try:
        oid = ObjectId(product_id)
    except InvalidId as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Producto no encontrado.",
        ) from exc

    collection = get_catalog_products_collection()
    doc = await collection.find_one({"_id": oid, "seller_id": seller_id, "deleted_at": None})
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Producto no encontrado.",
        )
    return doc


def _validate_product_payload(
    *,
    name: str,
    description: str | None,
    base_price: float,
    base_currency: str,
    accepted_currencies_raw: str,
) -> tuple[str, str | None, float, str, list[str]]:
    normalized_name = _normalize_product_name(name)
    normalized_currency = _validate_currency(base_currency, "La moneda base")
    accepted_currencies = _parse_accepted_currencies(accepted_currencies_raw, normalized_currency)

    if base_price <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El precio base debe ser mayor que cero.",
        )
    if base_price > 999_999_999:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El precio base es demasiado alto.",
        )

    cleaned_description = None
    if description:
        cleaned_description = description.strip() or None
        if cleaned_description and len(cleaned_description) > MAX_PRODUCT_DESCRIPTION:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"La descripción no puede superar {MAX_PRODUCT_DESCRIPTION} caracteres.",
            )

    return normalized_name, cleaned_description, float(base_price), normalized_currency, accepted_currencies


def _choose_frontal_image(
    images: list[dict[str, Any]],
    *,
    frontal_image_id: str | None,
    frontal_new_index: int | None,
    new_images: list[dict[str, Any]],
) -> None:
    if len(images) == 1:
        images[0]["is_frontal"] = True
        return
    chosen_id = None
    if frontal_new_index is not None:
        if frontal_new_index < 0 or frontal_new_index >= len(new_images):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Elige una foto frontal válida.",
            )
        chosen_id = new_images[frontal_new_index]["id"]
    elif frontal_image_id:
        chosen_id = frontal_image_id.strip()
    else:
        current = next((image for image in images if image["is_frontal"]), None)
        chosen_id = current["id"] if current else images[0]["id"]
    if not any(image["id"] == chosen_id for image in images):
        chosen_id = next((image["id"] for image in images if image["is_frontal"]), images[0]["id"])
    for image in images:
        image["is_frontal"] = image["id"] == chosen_id


async def _updated_product_images(
    seller_id: str,
    doc: dict[str, Any],
    *,
    photo: UploadFile | None,
    photos: list[UploadFile] | None,
    remove_image_ids_raw: str | None,
    frontal_image_id: str | None,
    frontal_new_index: int | None,
) -> dict[str, Any] | None:
    extra_uploads = _named_uploads(None, photos)
    legacy_photo = photo if photo is not None and photo.filename else None
    remove_ids = _parse_remove_image_ids(remove_image_ids_raw)
    touches_gallery = bool(
        extra_uploads
        or remove_ids
        or (frontal_image_id and frontal_image_id.strip())
        or frontal_new_index is not None
    )
    if legacy_photo is not None and not touches_gallery:
        stored = await _save_product_photo(seller_id, legacy_photo)
        replacement = [
            {
                "id": uuid.uuid4().hex,
                "image_url": stored.url,
                "image_public_id": stored.public_id,
                "is_frontal": True,
            }
        ]
        await _delete_stored_images(product_images_from_document(doc))
        return _frontal_fields(replacement)
    if not touches_gallery:
        return None

    current = product_images_from_document(doc)
    remove_set = set(remove_ids)
    kept = [image for image in current if image["id"] not in remove_set]
    removed = [image for image in current if image["id"] in remove_set]
    uploads = [*([legacy_photo] if legacy_photo is not None else []), *extra_uploads]
    if len(kept) + len(uploads) > MAX_PRODUCT_IMAGES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Un producto puede tener hasta {MAX_PRODUCT_IMAGES} fotos.",
        )
    new_images: list[dict[str, Any]] = []
    for upload in uploads:
        stored = await _save_product_photo(seller_id, upload)
        new_images.append(
            {
                "id": uuid.uuid4().hex,
                "image_url": stored.url,
                "image_public_id": stored.public_id,
                "is_frontal": False,
            }
        )
    combined = [*kept, *new_images]
    if not combined:
        for image in new_images:
            await _delete_product_image_file(
                image.get("image_url"),
                public_id=image.get("image_public_id"),
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El producto debe conservar al menos una foto.",
        )
    _choose_frontal_image(
        combined,
        frontal_image_id=frontal_image_id,
        frontal_new_index=frontal_new_index,
        new_images=new_images,
    )
    for image in combined:
        if image["id"] == "legacy":
            image["id"] = uuid.uuid4().hex
    await _delete_stored_images(removed)
    return _frontal_fields(combined)


async def update_catalog_product(
    seller_id: str,
    product_id: str,
    *,
    name: str,
    description: str | None,
    base_price: float,
    base_currency: str,
    accepted_currencies_raw: str,
    category_id: str,
    global_category_id: str,
    offers_delivery: bool,
    view_only: bool,
    is_available: bool,
    photo: UploadFile | None = None,
    photos: list[UploadFile] | None = None,
    remove_image_ids_raw: str | None = None,
    frontal_image_id: str | None = None,
    frontal_new_index: int | None = None,
    discount_percent: object = None,
    sales_areas_raw: str | None = None,
    stock_quantity: object = None,
    stock_unit: object = None,
    unit_amount: object = None,
) -> CatalogProductPublic:
    doc = await _get_product_doc(seller_id, product_id)
    seller_doc = await _seller_doc(seller_id)
    if discount_percent is None:
        normalized_discount = (
            stored_discount_percent(doc)
            if seller_has_product_discounts(seller_doc)
            else None
        )
    else:
        normalized_discount = _discount_percent_for_write(discount_percent, seller_doc)
        if normalized_discount and not stored_discount_percent(doc):
            await _require_discount_slot(seller_doc)
    local_category_oid = await _validate_local_category_id(seller_id, category_id)
    normalized_global_category_id = _validate_global_category_for_seller(
        seller_id,
        global_category_id,
    )
    previous_category_oid = doc.get("category_id")

    normalized_name, cleaned_description, price, normalized_currency, accepted_currencies = _validate_product_payload(
        name=name,
        description=description,
        base_price=base_price,
        base_currency=base_currency,
        accepted_currencies_raw=accepted_currencies_raw,
    )

    normalized_stock, normalized_unit = parse_stock_fields(stock_quantity, stock_unit)
    normalized_unit_amount = parse_unit_amount(unit_amount, normalized_unit)
    available = bool(is_available) and (normalized_stock is None or normalized_stock > 0)
    now = to_utc_naive(utc_now())
    update_fields: dict[str, Any] = {
        "name": normalized_name,
        "description": cleaned_description,
        "base_price": price,
        "base_currency": normalized_currency,
        "discount_percent": normalized_discount,
        "accepted_currencies": accepted_currencies,
        "category_id": local_category_oid,
        "global_category_id": normalized_global_category_id,
        "offers_delivery": bool(offers_delivery),
        "sales_areas": parse_sales_areas(
            sales_areas_raw,
            seller_doc,
            offers_delivery=bool(offers_delivery),
            fallback=doc.get("sales_areas"),
        ),
        "view_only": bool(view_only),
        "is_available": available,
        "stock_quantity": normalized_stock,
        "stock_unit": normalized_unit,
        "unit_amount": normalized_unit_amount,
        "updated_at": now,
    }

    image_fields = await _updated_product_images(
        seller_id,
        doc,
        photo=photo,
        photos=photos,
        remove_image_ids_raw=remove_image_ids_raw,
        frontal_image_id=frontal_image_id,
        frontal_new_index=frontal_new_index,
    )
    if image_fields is not None:
        update_fields.update(image_fields)

    products = get_catalog_products_collection()
    try:
        current_name = _normalize_product_name(str(doc.get("name") or ""))
    except HTTPException:
        current_name = str(doc.get("name") or "").strip()
    name_changed = normalized_name != current_name
    product_oid = doc["_id"]
    if name_changed:
        replacement = {**doc, **update_fields}
        replacement.pop("_id", None)
        replacement["deleted_at"] = None
        replacement["created_at"] = doc.get("created_at") or now
        inserted = await products.insert_one(replacement)
        product_oid = inserted.inserted_id
        await products.update_one(
            {"_id": doc["_id"]},
            {"$set": {
                "deleted_at": now,
                "updated_at": now,
                "replaced_by": str(product_oid),
            }},
        )
        await _remap_gestor_product_id(seller_id, str(doc["_id"]), str(product_oid))
    else:
        await products.update_one({"_id": doc["_id"]}, {"$set": update_fields})
    await _sync_local_category_product_count(seller_id, local_category_oid)
    if isinstance(previous_category_oid, ObjectId) and previous_category_oid != local_category_oid:
        await _sync_local_category_product_count(seller_id, previous_category_oid)
        await _set_categories_alphabetical_sort(
            seller_id,
            [previous_category_oid, local_category_oid],
        )
    await _refresh_seller_global_categories(seller_id)
    updated = await products.find_one({"_id": product_oid})
    return document_to_product(updated, seller_doc)


async def _remap_gestor_product_id(seller_id: str, old_id: str, new_id: str) -> None:
    from app.gestores.service import gestor_catalog_access_to_document, parse_gestor_catalog_access

    try:
        seller_oid = ObjectId(seller_id)
    except InvalidId:
        return
    registrations = get_registrations_collection()
    seller = await registrations.find_one({"_id": seller_oid}, {"gestor_catalog_access": 1})
    if not seller:
        return
    access = parse_gestor_catalog_access(seller.get("gestor_catalog_access"))
    if access.mode != "selected" or old_id not in access.product_ids:
        return
    remapped = [new_id if product_id == old_id else product_id for product_id in access.product_ids]
    access = access.model_copy(update={"product_ids": remapped})
    await registrations.update_one(
        {"_id": seller_oid},
        {"$set": {"gestor_catalog_access": gestor_catalog_access_to_document(access)}},
    )


async def delete_catalog_product(seller_id: str, product_id: str) -> None:
    doc = await _get_product_doc(seller_id, product_id)
    remaining = await _active_product_count(seller_id) - 1
    _reject_if_below_minimum_products(remaining)
    products = get_catalog_products_collection()
    from app.products.utils import delete_popularity_events_for_products

    await delete_popularity_events_for_products([str(doc["_id"])])
    now = to_utc_naive(utc_now())
    await products.update_one(
        {"_id": doc["_id"]},
        {"$set": {"deleted_at": now, "updated_at": now}},
    )
    category_oid = doc.get("category_id")
    if isinstance(category_oid, ObjectId):
        await _sync_local_category_product_count(seller_id, category_oid)
    await _refresh_seller_global_categories(seller_id)



"""Listado de productos del admin: categoría, negocio, precio y zonas."""

from app.database import (
    get_catalog_products_collection,
    get_orders_collection,
    get_registrations_collection,
)
from app.products.schemas import AdminProductList, AdminProductRow
from app.categories.service import business_category_name
from app.subscriptions.service import is_subscription_active


def _area_label(area: dict[str, Any]) -> str | None:
    municipality = str(area.get("municipality_name") or "").strip()
    province = str(area.get("province_name") or "").strip()
    if municipality and province:
        return f"{municipality}, {province}"
    return municipality or province or None


def _locations(
    seller: dict[str, Any] | None,
    *,
    offers_delivery: bool,
    product: dict[str, Any] | None = None,
) -> list[str]:
    if not seller:
        return []
    stored = product.get("sales_areas") if isinstance(product, dict) else None
    if isinstance(stored, list) and stored:
        areas = [area for area in stored if isinstance(area, dict)]
    else:
        areas = seller_service_areas(seller, offers_delivery=offers_delivery)

    labels: list[str] = []
    seen: set[tuple[str, str]] = set()
    for area in areas:
        label = _area_label(area)
        if not label:
            continue
        key = (str(area.get("province_id") or ""), str(area.get("municipality_id") or label))
        if key in seen:
            continue
        seen.add(key)
        labels.append(label)
    return labels


async def _sales_counts_by_product() -> dict[str, int]:
    """Unidades vendidas en pedidos completados."""
    rows = await get_orders_collection().aggregate(
        [
            {"$match": {"status": "completed"}},
            {"$unwind": "$items"},
            {
                "$group": {
                    "_id": "$items.product_id",
                    "quantity": {"$sum": {"$ifNull": ["$items.quantity", 0]}},
                }
            },
        ]
    ).to_list(length=None)
    counts: dict[str, int] = {}
    for row in rows:
        product_id = str(row.get("_id") or "").strip()
        if not product_id:
            continue
        counts[product_id] = int(row.get("quantity") or 0)
    return counts


async def list_admin_products() -> AdminProductList:
    docs = await get_catalog_products_collection().find(
        {"deleted_at": None},
        projection={
            "name": 1,
            "seller_id": 1,
            "global_category_id": 1,
            "base_price": 1,
            "base_currency": 1,
            "offers_delivery": 1,
            "sales_areas": 1,
        },
    ).to_list(length=None)

    seller_ids: list[ObjectId] = []
    for doc in docs:
        try:
            seller_ids.append(ObjectId(str(doc.get("seller_id") or "")))
        except (InvalidId, TypeError):
            continue

    sellers: dict[str, dict[str, Any]] = {}
    if seller_ids:
        async for seller in get_registrations_collection().find(
            {"_id": {"$in": seller_ids}},
            projection={
                "store_name": 1,
                "business_area": 1,
                "delivery_areas": 1,
                "status": 1,
                "subscription_ends_at": 1,
            },
        ):
            sellers[str(seller["_id"])] = seller

    sales_by_product = await _sales_counts_by_product()
    rows: list[AdminProductRow] = []
    for doc in docs:
        name = str(doc.get("name") or "").strip()
        if not name:
            continue
        seller = sellers.get(str(doc.get("seller_id") or ""))
        offers_delivery = bool(doc.get("offers_delivery"))
        try:
            price = float(doc.get("base_price") or 0)
        except (TypeError, ValueError):
            price = 0
        rows.append(
            AdminProductRow(
                id=str(doc["_id"]),
                name=name,
                category_name=business_category_name(str(doc.get("global_category_id") or "")),
                store_name=str((seller or {}).get("store_name") or "Tienda").strip() or "Tienda",
                price=price,
                currency=str(doc.get("base_currency") or "CUP").strip().upper() or "CUP",
                offers_delivery=offers_delivery,
                subscription_active=bool(seller) and is_subscription_active(seller),
                sales_count=sales_by_product.get(str(doc["_id"]), 0),
                locations=_locations(seller, offers_delivery=offers_delivery, product=doc),
            )
        )

    rows.sort(key=lambda row: (row.name.casefold(), row.store_name.casefold()))
    return AdminProductList(products=rows, total=len(rows))
