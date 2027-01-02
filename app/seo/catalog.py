from __future__ import annotations

from typing import Any

from app.database import get_catalog_categories_collection, get_catalog_products_collection
from app.marketplace.products import _product_to_public
from app.marketplace.schemas import MarketplaceProductPublic, MarketplaceStorePublic
from app.marketplace.sellers import _resolve_store_catalog_seller, _store_profile_fields, _store_to_public
from app.marketplace.utils import _parse_business_area
from app.products.sales_areas import product_covers_municipality, seller_service_areas
from app.products.service import MIN_CATALOG_PRODUCTS
from app.utils.reserved_store_slugs import is_reserved_store_slug


async def count_active_store_products(seller_id: str) -> int:
    return await get_catalog_products_collection().count_documents(
        {"seller_id": seller_id, "deleted_at": None}
    )


async def store_has_minimum_products(seller_id: str) -> bool:
    return await count_active_store_products(seller_id) >= MIN_CATALOG_PRODUCTS


def product_sale_areas(product: dict[str, Any], seller: dict[str, Any]) -> list[dict[str, str]]:
    service_areas = seller_service_areas(seller)
    allowed = {
        (area["province_id"], area["municipality_id"]): area
        for area in service_areas
    }
    raw_areas = product.get("sales_areas")
    if raw_areas is None:
        return list(allowed.values())
    if not isinstance(raw_areas, list) or not raw_areas:
        return []

    selected: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_areas:
        if not isinstance(item, dict):
            continue
        key = (
            str(item.get("province_id") or "").strip(),
            str(item.get("municipality_id") or "").strip(),
        )
        area = allowed.get(key)
        if area is None or key in seen:
            continue
        seen.add(key)
        selected.append(area)
    return selected


async def load_seo_store_bundle(store_slug: str) -> dict[str, Any]:
    if is_reserved_store_slug(store_slug):
        raise ValueError("Tienda no válida.")

    seller = await _resolve_store_catalog_seller(store_slug)
    seller_id = str(seller["_id"])
    if not str(seller.get("phone") or "").strip():
        raise ValueError("La tienda no tiene teléfono publicado.")
    business_area = _parse_business_area(seller.get("business_area"))
    if business_area is None:
        raise ValueError("La tienda no tiene ubicación publicada.")

    product_count = await count_active_store_products(seller_id)
    if product_count < MIN_CATALOG_PRODUCTS:
        raise ValueError("La tienda aún no tiene suficientes productos publicados.")

    categories = await get_catalog_categories_collection().find(
        {"seller_id": seller_id}
    ).sort("sort_order", 1).to_list(length=500)
    category_names = {
        str(category["_id"]): str(category.get("name") or "Catálogo")
        for category in categories
    }

    product_docs = await get_catalog_products_collection().find(
        {"seller_id": seller_id, "deleted_at": None}
    ).sort("sort_order", 1).to_list(length=5000)

    seller_by_id = {seller_id: seller}
    products: list[dict[str, Any]] = []
    for doc in product_docs:
        public = _product_to_public(doc, seller_by_id)
        if public is None:
            continue
        products.append(
            {
                "doc": doc,
                "public": public,
                "areas": product_sale_areas(doc, seller),
                "category_name": category_names.get(str(doc.get("category_id") or ""), public.category_name),
            }
        )

    profile = _store_profile_fields(seller)
    store: MarketplaceStorePublic = _store_to_public(seller)
    return {
        "seller": seller,
        "store": store,
        "profile": profile,
        "business_area": business_area,
        "service_areas": seller_service_areas(seller),
        "categories": categories,
        "products": products,
        "product_count": product_count,
        "category_count": len(categories),
    }


async def load_seo_product_bundle(
    store_slug: str,
    product_id: str,
    province_id: str,
    municipality_id: str,
) -> dict[str, Any]:
    bundle = await load_seo_store_bundle(store_slug)
    match = next((item for item in bundle["products"] if item["public"].id == product_id), None)
    if match is None:
        raise ValueError("Producto no encontrado.")
    if not product_covers_municipality(match["doc"], province_id, municipality_id):
        raise ValueError("El producto no se vende en ese municipio.")
    area = next(
        (
            item
            for item in match["areas"]
            if item["province_id"] == province_id and item["municipality_id"] == municipality_id
        ),
        None,
    )
    if area is None:
        raise ValueError("El producto no se vende en ese municipio.")

    seller = bundle["seller"]
    public = _product_to_public(
        match["doc"],
        {str(seller["_id"]): seller},
        buyer_province_id=province_id,
        buyer_municipality_id=municipality_id,
    )
    if public is None:
        raise ValueError("El producto no se vende en ese municipio.")

    return product_bundle_from_store(bundle, match, area, public)


def product_bundle_from_store(
    bundle: dict[str, Any],
    match: dict[str, Any],
    area: dict[str, str],
    public: MarketplaceProductPublic | None = None,
) -> dict[str, Any]:
    seller = bundle["seller"]
    product_public = public or _product_to_public(
        match["doc"],
        {str(seller["_id"]): seller},
        buyer_province_id=area["province_id"],
        buyer_municipality_id=area["municipality_id"],
    )
    if product_public is None:
        raise ValueError("El producto no se vende en ese municipio.")
    return {
        **bundle,
        "product": product_public,
        "product_doc": match["doc"],
        "product_areas": match["areas"],
        "category_name": match["category_name"],
        "area": area,
    }


def accepted_currency_codes(product: MarketplaceProductPublic) -> list[str]:
    codes: list[str] = []
    for code in [product.base_currency, *(product.accepted_currencies or [])]:
        normalized = str(code or "").strip().upper()
        if normalized and normalized not in codes:
            codes.append(normalized)
    return codes
