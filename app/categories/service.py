from typing import Any

from app.database import get_categories_collection
from app.categories.schemas import CategoryPublic

BUSINESS_CATEGORY_SORT_ORDER = {
    "comida": 1,
    "moda": 2,
    "belleza": 3,
    "hogar": 4,
    "electrodomestico": 5,
    "tecnologia": 6,
    "salud": 7,
    "artesanias": 8,
    "construccion": 9,
    "medios-transporte": 10,
    "servicios": 11,
    "articulos-limpieza": 12,
    "suplementos-gimnasio": 13,
    "otros": 99,
}

DEFAULT_CATEGORIES: list[dict[str, str]] = [
    {"id": "comida", "name": "Comida y bebidas"},
    {"id": "restaurant", "name": "Restaurant y cafeteria"},
    {"id": "energia", "name": "Paneles, EcoFlow y fuentes de energia"},
    {"id": "inmobiliaria", "name": "Inmobiliaria"},
    {"id": "medios-transporte", "name": "Medios de transporte"},
    {"id": "moda", "name": "Moda y accesorios"},
    {"id": "belleza", "name": "Belleza y cuidado personal"},
    {"id": "hogar", "name": "Hogar y decoración"},
    {"id": "electrodomestico", "name": "Electrodoméstico"},
    {"id": "tecnologia", "name": "Tecnología"},
    {"id": "salud", "name": "Salud y bienestar"},
    {"id": "artesanias", "name": "Artesanías"},
    {"id": "insumos-fiestas", "name": "Insumos para fiestas"},
    {"id": "construccion", "name": "Materiales y herramientas de construcción"},
    {"id": "articulos-adultos", "name": "Articulos +18"},
    {"id": "articulos-limpieza", "name": "Articulos de limpieza"},
    {"id": "suplementos-gimnasio", "name": "Suplementos y articulos de gimnasio"},
    {"id": "servicios", "name": "Servicios"},
    {"id": "otros", "name": "Otros"},
]

_BUSINESS_CATEGORY_BY_ID = {item["id"]: item["name"] for item in DEFAULT_CATEGORIES}

# IDs legacy o de backfills antiguos → id canónico de DEFAULT_CATEGORIES.
CATEGORY_ID_ALIASES: dict[str, str] = {
    "ferreteria": "construccion",
    "ferretería": "construccion",
    "construccion-herramientas": "construccion",
    "construcción-herramientas": "construccion",
    "alimentos": "comida",
    "ropa-zapato-accesorios": "moda",
    "muebles-decoracion": "hogar",
    "muebles-decoración": "hogar",
    "computadoras-celulares": "tecnologia",
    "electronica": "tecnologia",
    "electrónica": "tecnologia",
    "electrodomesticos": "electrodomestico",
    "electrodomésticos": "electrodomestico",
    "electrodoméstico": "electrodomestico",
    "salud-belleza": "belleza",
    "arte-antiguedades": "artesanias",
    "arte-antigüedades": "artesanias",
    "vehiculos-repuestos": "medios-transporte",
    "vehiculos": "medios-transporte",
    "vehículos": "medios-transporte",
    "transporte": "medios-transporte",
    "medios-de-transporte": "medios-transporte",
    "autos": "medios-transporte",
    "motos": "medios-transporte",
    "bicicletas": "medios-transporte",
}


def document_to_category(doc: dict[str, Any]) -> CategoryPublic:
    return CategoryPublic(id=doc["id"], name=doc["name"])


def normalize_business_category_id(category_id: str | None) -> str:
    normalized = (category_id or "otros").strip().lower()
    if normalized in _BUSINESS_CATEGORY_BY_ID:
        return normalized
    return CATEGORY_ID_ALIASES.get(normalized, "otros")


def business_category_source_ids(category_id: str) -> list[str]:
    canonical = normalize_business_category_id(category_id)
    source_ids = [canonical]
    for alias, target in CATEGORY_ID_ALIASES.items():
        if target == canonical and alias not in source_ids:
            source_ids.append(alias)
    return source_ids


def business_category_name(category_id: str) -> str:
    canonical = normalize_business_category_id(category_id)
    return _BUSINESS_CATEGORY_BY_ID.get(canonical, "Otros")


def business_category_sort_order(category_id: str) -> int:
    canonical = normalize_business_category_id(category_id)
    return BUSINESS_CATEGORY_SORT_ORDER.get(canonical, 99)


def parse_product_global_category_id(global_category_id: str) -> str:
    """El producto elige cualquier categoría global del catálogo de negocio."""
    normalized = (global_category_id or "").strip().lower()
    if not normalized:
        raise ValueError("Selecciona una categoría global.")
    if normalized in _BUSINESS_CATEGORY_BY_ID:
        return normalized
    aliased = CATEGORY_ID_ALIASES.get(normalized)
    if aliased:
        return aliased
    raise ValueError("La categoría global no es válida.")


def resolve_product_global_category_id(allowed_ids: list[str], global_category_id: str) -> str:
    del allowed_ids
    return parse_product_global_category_id(global_category_id)


async def ensure_category_seed() -> None:
    collection = get_categories_collection()
    await collection.create_index("id", unique=True)
    for category in DEFAULT_CATEGORIES:
        await collection.update_one(
            {"id": category["id"]},
            {"$set": category},
            upsert=True,
        )


async def list_categories() -> list[CategoryPublic]:
    return [
        CategoryPublic(id=item["id"], name=item["name"])
        for item in sorted(DEFAULT_CATEGORIES, key=lambda entry: entry["name"].lower())
    ]


async def validate_category_ids(category_ids: list[str]) -> None:
    from fastapi import HTTPException, status

    known_ids = {item["id"] for item in DEFAULT_CATEGORIES}
    invalid = [
        category_id
        for category_id in category_ids
        if category_id.strip().lower() not in known_ids
        and normalize_business_category_id(category_id) not in known_ids
    ]
    if invalid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Una o más categorías no son válidas.",
        )


def categories_for_profile(category_ids: list[str]) -> list[CategoryPublic]:
    seen: set[str] = set()
    result: list[CategoryPublic] = []
    for raw_id in category_ids:
        category_id = raw_id.strip().lower()
        if not category_id or category_id in seen:
            continue
        seen.add(category_id)
        if category_id in _BUSINESS_CATEGORY_BY_ID:
            result.append(CategoryPublic(id=category_id, name=_BUSINESS_CATEGORY_BY_ID[category_id]))
            continue
        canonical = normalize_business_category_id(category_id)
        result.append(
            CategoryPublic(
                id=category_id,
                name=_BUSINESS_CATEGORY_BY_ID.get(canonical, category_id),
            )
        )
    return result
