from __future__ import annotations

import re
import unicodedata
from typing import Any

from app.constants import MUNICIPALITIES_BY_PROVINCE, PROVINCE_NAMES

PRODUCT_PATH_SEGMENT = "producto"


def slugify_label(value: str | None) -> str:
    text = unicodedata.normalize("NFD", str(value or "").strip())
    text = "".join(char for char in text if unicodedata.category(char) != "Mn")
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def location_slugs(area: dict[str, Any]) -> tuple[str, str]:
    province_slug = slugify_label(area.get("province_name")) or str(area.get("province_id") or "").strip()
    municipality_slug = slugify_label(area.get("municipality_name")) or str(area.get("municipality_id") or "").strip()
    return province_slug, municipality_slug


def product_municipality_path(store_slug: str, product_id: str, area: dict[str, Any]) -> str:
    province_slug, municipality_slug = location_slugs(area)
    return (
        f"/{store_slug}/{PRODUCT_PATH_SEGMENT}/{product_id}/"
        f"{province_slug}/{municipality_slug}"
    )


def resolve_location_slugs(province_slug: str, municipality_slug: str) -> dict[str, str] | None:
    wanted_province = slugify_label(province_slug)
    wanted_municipality = slugify_label(municipality_slug)
    if not wanted_province or not wanted_municipality:
        return None

    for province_id, province_name in PROVINCE_NAMES.items():
        province_keys = {province_id, slugify_label(province_name)}
        if wanted_province not in province_keys:
            continue
        municipalities = MUNICIPALITIES_BY_PROVINCE.get(province_id, {})
        for municipality_id, municipality_name in municipalities.items():
            municipality_keys = {municipality_id, slugify_label(municipality_name)}
            if wanted_municipality not in municipality_keys:
                continue
            return {
                "province_id": province_id,
                "province_name": province_name,
                "municipality_id": municipality_id,
                "municipality_name": municipality_name,
            }
    return None
