from __future__ import annotations

from html import escape
from typing import Any

from app.seo.catalog import (
    accepted_currency_codes,
    load_seo_product_bundle,
    load_seo_store_bundle,
    product_bundle_from_store,
)
from app.seo.html import (
    SEO_DESCRIPTION_MAX_LENGTH,
    discounted_price,
    format_price,
    meta_head,
    normalize_site_url,
    seo_document,
    truncate,
)
from app.seo.slugs import product_municipality_path, resolve_location_slugs


def build_product_canonical_url(site_url: str, store_slug: str, product_id: str, area: dict[str, Any]) -> str:
    return f"{normalize_site_url(site_url)}{product_municipality_path(store_slug, product_id, area)}"


def build_product_page_title(bundle: dict[str, Any]) -> str:
    area = bundle["area"]
    return (
        f"{bundle['product'].name} en {area['municipality_name']} | "
        f"{bundle['store'].store_name} | Pa' La Jaba"
    )


def build_product_meta_description(bundle: dict[str, Any]) -> str:
    product = bundle["product"]
    area = bundle["area"]
    price = format_price(discounted_price(product.base_price, product.discount_percent), product.base_currency)
    currencies = ", ".join(accepted_currency_codes(product))
    base = (
        f"{product.name} de {bundle['store'].store_name} en "
        f"{area['municipality_name']}, {area['province_name']}. {price}."
    )
    if currencies:
        base += f" Monedas: {currencies}."
    if product.description:
        base = f"{base} {product.description.strip()}"
    return truncate(base, SEO_DESCRIPTION_MAX_LENGTH)


def build_product_json_ld(bundle: dict[str, Any], *, site_url: str) -> list[dict[str, Any]]:
    product = bundle["product"]
    store = bundle["store"]
    area = bundle["area"]
    canonical = build_product_canonical_url(site_url, store.store_slug, product.id, area)
    price = discounted_price(product.base_price, product.discount_percent)
    currencies = accepted_currency_codes(product)
    offer: dict[str, Any] = {
        "@type": "Offer",
        "url": canonical,
        "price": price,
        "priceCurrency": product.base_currency.upper(),
        "availability": "https://schema.org/InStock"
        if product.is_available and not product.view_only
        else "https://schema.org/OutOfStock",
        "areaServed": {
            "@type": "AdministrativeArea",
            "name": f"{area['municipality_name']}, {area['province_name']}",
        },
        "seller": {
            "@type": "Store",
            "name": store.store_name,
            "url": f"{normalize_site_url(site_url)}/{store.store_slug}",
        },
    }
    if currencies:
        offer["acceptedPaymentMethod"] = currencies

    images = [image.image_url for image in product.images if image.image_url]
    if product.image_url and product.image_url not in images:
        images.insert(0, product.image_url)

    block: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": product.name,
        "url": canonical,
        "image": images or product.image_url,
        "sku": product.id,
        "category": bundle["category_name"] or product.category_name,
        "offers": offer,
        "brand": {"@type": "Brand", "name": store.store_name},
    }
    if product.description:
        block["description"] = product.description.strip()
    return [block]


def build_product_body_html(bundle: dict[str, Any], *, site_url: str) -> str:
    product = bundle["product"]
    store = bundle["store"]
    area = bundle["area"]
    site = normalize_site_url(site_url)
    store_url = f"{site}/{store.store_slug}"
    price = format_price(discounted_price(product.base_price, product.discount_percent), product.base_currency)
    currencies = accepted_currency_codes(product)
    lines = [
        '<article class="seo-product-page">',
        f"  <p><a href=\"{escape(store_url)}\">{escape(store.store_name)}</a></p>",
        f"  <h1>{escape(product.name)}</h1>",
        f"  <p><strong>Disponible en:</strong> {escape(area['municipality_name'])}, {escape(area['province_name'])}</p>",
        f"  <p><strong>Precio:</strong> {escape(price)}</p>",
        f"  <p><strong>Moneda base:</strong> {escape(product.base_currency.upper())}</p>",
    ]
    if product.discount_percent:
        lines.append(
            f"  <p><strong>Precio base:</strong> {escape(format_price(product.base_price, product.base_currency))}. "
            f"<strong>Descuento:</strong> {product.discount_percent}%.</p>"
        )
    if currencies:
        lines.append(f"  <p><strong>Monedas aceptadas:</strong> {escape(', '.join(currencies))}</p>")
    lines.append(f"  <p><strong>Categoría:</strong> {escape(bundle['category_name'] or product.category_name)}</p>")
    if product.description:
        lines.append(f"  <p>{escape(product.description.strip())}</p>")
    if product.images:
        for image in product.images:
            if image.image_url:
                lines.append(
                    f'  <p><img src="{escape(image.image_url)}" alt="{escape(product.name)}" /></p>'
                )
    elif product.image_url:
        lines.append(f'  <p><img src="{escape(product.image_url)}" alt="{escape(product.name)}" /></p>')

    status_bits = []
    status_bits.append("Disponible" if product.is_available else "Agotado")
    if product.view_only:
        status_bits.append("Solo consulta")
    lines.append(f"  <p><strong>Estado:</strong> {escape(', '.join(status_bits))}</p>")
    if product.stock_quantity is not None:
        unit_amount = f" de {product.unit_amount}" if product.unit_amount else ""
        lines.append(
            f"  <p><strong>Stock:</strong> {product.stock_quantity} {escape(product.stock_unit)}{escape(unit_amount)}</p>"
        )
    if product.offers_delivery and not product.pickup_required:
        lines.append("  <p><strong>Entrega:</strong> domicilio en este municipio.</p>")
    else:
        pickup = product.pickup_notice or "recogida en la tienda"
        lines.append(f"  <p><strong>Entrega:</strong> {escape(pickup)}.</p>")

    other_areas = [
        item
        for item in bundle["product_areas"]
        if not (
            item["province_id"] == area["province_id"]
            and item["municipality_id"] == area["municipality_id"]
        )
    ]
    if other_areas:
        lines.append("  <p><strong>También se vende en:</strong></p><ul>")
        for item in other_areas:
            href = f"{site}{product_municipality_path(store.store_slug, product.id, item)}"
            label = f"{item['municipality_name']}, {item['province_name']}"
            lines.append(f'    <li><a href="{escape(href)}">{escape(label)}</a></li>')
        lines.append("  </ul>")

    lines.append("</article>")
    return "\n".join(lines)


def build_product_head_html(bundle: dict[str, Any], *, site_url: str) -> str:
    product = bundle["product"]
    og_image = product.image_url or bundle["store"].profile_photo_url or f"{normalize_site_url(site_url)}/logo.png"
    return meta_head(
        title=build_product_page_title(bundle),
        description=build_product_meta_description(bundle),
        canonical=build_product_canonical_url(
            site_url,
            bundle["store"].store_slug,
            product.id,
            bundle["area"],
        ),
        og_image=og_image,
        json_ld_blocks=build_product_json_ld(bundle, site_url=site_url),
        og_type="product",
    )


async def load_seo_product_page(
    store_slug: str,
    product_id: str,
    province_slug: str,
    municipality_slug: str,
) -> dict[str, Any]:
    area = resolve_location_slugs(province_slug, municipality_slug)
    if area is None:
        raise ValueError("Municipio no válido.")
    return await load_seo_product_bundle(
        store_slug,
        product_id,
        area["province_id"],
        area["municipality_id"],
    )


async def list_store_product_pages(store_slug: str, *, site_url: str) -> list[dict[str, Any]]:
    store_bundle = await load_seo_store_bundle(store_slug)
    pages: list[dict[str, Any]] = []
    for item in store_bundle["products"]:
        product = item["public"]
        for area in item["areas"]:
            bundle = product_bundle_from_store(store_bundle, item, area)
            path = product_municipality_path(store_slug, product.id, area).lstrip("/")
            pages.append(
                {
                    "path": path,
                    "title": build_product_page_title(bundle),
                    "description": build_product_meta_description(bundle),
                    "canonical": build_product_canonical_url(
                        site_url, store_slug, product.id, area
                    ),
                    "og_image": product.image_url
                    or store_bundle["store"].profile_photo_url
                    or f"{normalize_site_url(site_url)}/logo.png",
                    "head_html": build_product_head_html(bundle, site_url=site_url),
                    "body_html": build_product_body_html(bundle, site_url=site_url),
                }
            )
    return pages


async def build_product_page_document(
    store_slug: str,
    product_id: str,
    province_slug: str,
    municipality_slug: str,
    *,
    site_url: str,
    asset_tags: str = "",
) -> str:
    bundle = await load_seo_product_page(store_slug, product_id, province_slug, municipality_slug)
    return seo_document(
        head=build_product_head_html(bundle, site_url=site_url),
        body=build_product_body_html(bundle, site_url=site_url),
        asset_tags=asset_tags,
    )
