from __future__ import annotations

from html import escape
from typing import Any

from app.seo.catalog import accepted_currency_codes, load_seo_store_bundle
from app.seo.html import (
    SEO_DESCRIPTION_MAX_LENGTH,
    discounted_price,
    format_price,
    meta_head,
    normalize_site_url,
    seo_document,
    truncate,
)
from app.seo.slugs import product_municipality_path


def _store_location_label(bundle: dict[str, Any]) -> str | None:
    area = bundle["business_area"]
    if area is None:
        return None
    return f"{area.municipality_name}, {area.province_name}"


def build_store_meta_description(bundle: dict[str, Any]) -> str:
    store_name = bundle["store"].store_name
    location = _store_location_label(bundle)
    biography = str(bundle["profile"].get("biography") or "").strip()
    product_count = bundle["product_count"]
    category_count = bundle["category_count"]

    if biography:
        base = truncate(biography, SEO_DESCRIPTION_MAX_LENGTH)
    else:
        base = (
            f"Catálogo de {store_name} en Pa' La Jaba. "
            f"{product_count} productos y {category_count} categorías."
        )

    if location and location not in base:
        suffix = f" Ubicación: {location}."
        room = SEO_DESCRIPTION_MAX_LENGTH - len(suffix)
        if room > 40:
            base = truncate(base, room) + suffix

    return truncate(base, SEO_DESCRIPTION_MAX_LENGTH)


def build_store_page_title(bundle: dict[str, Any]) -> str:
    return f"{bundle['store'].store_name} | Catálogo en Pa' La Jaba"


def build_store_canonical_url(site_url: str, slug: str) -> str:
    return f"{normalize_site_url(site_url)}/{slug}"


def _area_label(area: dict[str, Any]) -> str:
    return f"{area['municipality_name']}, {area['province_name']}"


def build_store_json_ld(bundle: dict[str, Any], *, site_url: str) -> list[dict[str, Any]]:
    store = bundle["store"]
    canonical = build_store_canonical_url(site_url, store.store_slug)
    store_block: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Store",
        "name": store.store_name,
        "url": canonical,
        "description": build_store_meta_description(bundle),
        "numberOfItems": bundle["product_count"],
    }
    if store.phone:
        store_block["telephone"] = store.phone
    if store.profile_photo_url:
        store_block["image"] = store.profile_photo_url
    area = bundle["business_area"]
    if area is not None:
        store_block["address"] = {
            "@type": "PostalAddress",
            "addressLocality": area.municipality_name,
            "addressRegion": area.province_name,
            "addressCountry": "CU",
        }
    served = [
        {
            "@type": "AdministrativeArea",
            "name": _area_label(item),
        }
        for item in bundle["service_areas"]
    ]
    if served:
        store_block["areaServed"] = served

    products: list[dict[str, Any]] = []
    position = 1
    site = normalize_site_url(site_url)
    for item in bundle["products"]:
        product = item["public"]
        urls = [
            f"{site}{product_municipality_path(store.store_slug, product.id, area)}"
            for area in item["areas"]
        ]
        offer: dict[str, Any] = {
            "@type": "Offer",
            "price": discounted_price(product.base_price, product.discount_percent),
            "priceCurrency": product.base_currency.upper(),
            "availability": "https://schema.org/InStock"
            if product.is_available and not product.view_only
            else "https://schema.org/OutOfStock",
        }
        currencies = accepted_currency_codes(product)
        if currencies:
            offer["acceptedPaymentMethod"] = currencies
        entry: dict[str, Any] = {
            "@type": "Product",
            "name": product.name,
            "image": product.image_url,
            "offers": offer,
        }
        if urls:
            entry["url"] = urls[0]
            entry["sameAs"] = urls
        if product.description:
            entry["description"] = truncate(product.description, 240)
        products.append({"@type": "ListItem", "position": position, "item": entry})
        position += 1

    blocks: list[dict[str, Any]] = [store_block]
    if products:
        blocks.append(
            {
                "@context": "https://schema.org",
                "@type": "ItemList",
                "name": f"Productos de {store.store_name}",
                "numberOfItems": len(products),
                "itemListElement": products,
            }
        )
    return blocks


def build_store_body_html(bundle: dict[str, Any], *, site_url: str) -> str:
    store = bundle["store"]
    profile = bundle["profile"]
    location = _store_location_label(bundle)
    site = normalize_site_url(site_url)
    lines: list[str] = [
        '<article class="seo-store-page">',
        "  <header>",
        f"    <h1>{escape(store.store_name)}</h1>",
    ]

    if store.profile_photo_url:
        lines.append(
            f'    <p><img src="{escape(store.profile_photo_url)}" alt="{escape(store.store_name)}" /></p>'
        )
    biography = str(profile.get("biography") or "").strip()
    if biography:
        lines.append(f"    <p>{escape(biography)}</p>")
    if location:
        lines.append(f"    <p><strong>Ubicación:</strong> {escape(location)}</p>")
    if store.phone:
        lines.append(f"    <p><strong>Teléfono:</strong> {escape(store.phone)}</p>")

    socials: list[str] = []
    if profile.get("social_instagram"):
        socials.append(f"Instagram: {profile['social_instagram']}")
    if profile.get("social_facebook"):
        socials.append(f"Facebook: {profile['social_facebook']}")
    for link in profile.get("social_links") or []:
        label = getattr(link, "label", None) or getattr(link, "platform", None) or "Red"
        value = getattr(link, "value", None)
        if value:
            socials.append(f"{label}: {value}")
    if socials:
        lines.append(f"    <p><strong>Redes:</strong> {escape(' · '.join(str(item) for item in socials))}</p>")

    offers_delivery = profile.get("offers_delivery")
    if offers_delivery is True:
        lines.append("    <p><strong>Domicilio:</strong> sí</p>")
    elif offers_delivery is False:
        lines.append("    <p><strong>Domicilio:</strong> no</p>")

    service_areas = bundle["service_areas"]
    if service_areas:
        lines.append("    <p><strong>Municipios de venta:</strong></p>")
        lines.append("    <ul>")
        for area in service_areas:
            lines.append(f"      <li>{escape(_area_label(area))}</li>")
        lines.append("    </ul>")

    delivery_areas = profile.get("delivery_areas") or []
    if delivery_areas:
        lines.append("    <p><strong>Municipios de entrega:</strong></p>")
        lines.append("    <ul>")
        for area in delivery_areas:
            lines.append(
                f"      <li>{escape(area.municipality_name)}, {escape(area.province_name)}</li>"
            )
        lines.append("    </ul>")

    lines.append(
        f"    <p><strong>Productos:</strong> {bundle['product_count']}. "
        f"<strong>Categorías:</strong> {bundle['category_count']}.</p>"
    )
    category_names = [str(category.get("name") or "").strip() for category in bundle["categories"]]
    category_names = [name for name in category_names if name]
    if category_names:
        lines.append(f"    <p><strong>Categorías:</strong> {escape(', '.join(category_names))}</p>")

    lines.append(
        f'    <p>Catálogo en <a href="{escape(site)}">Pa\' La Jaba</a>. Pide por WhatsApp.</p>'
    )
    lines.append("  </header>")

    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in bundle["products"]:
        grouped.setdefault(item["category_name"] or "Catálogo", []).append(item)

    if not grouped:
        lines.append("  <p>Esta tienda aún no tiene productos publicados.</p>")
    else:
        for category_name, items in grouped.items():
            lines.append(f"  <section><h2>{escape(category_name)}</h2><ul>")
            for item in items:
                product = item["public"]
                price = format_price(
                    discounted_price(product.base_price, product.discount_percent),
                    product.base_currency,
                )
                currencies = ", ".join(accepted_currency_codes(product))
                status_bits = []
                if not product.is_available:
                    status_bits.append("Agotado")
                if product.view_only:
                    status_bits.append("Solo consulta")
                if product.offers_delivery:
                    status_bits.append("Domicilio")
                else:
                    status_bits.append("Recogida")
                if product.stock_quantity is not None:
                    status_bits.append(f"Stock: {product.stock_quantity} {product.stock_unit}")
                status = f" ({', '.join(status_bits)})" if status_bits else ""
                lines.append("    <li>")
                lines.append(
                    f"      <strong>{escape(product.name)}</strong> — {escape(price)}{escape(status)}"
                )
                if product.discount_percent:
                    lines.append(
                        f"      <span> Precio base {escape(format_price(product.base_price, product.base_currency))},"
                        f" descuento {product.discount_percent}%.</span>"
                    )
                if currencies:
                    lines.append(f"      <span> Monedas: {escape(currencies)}.</span>")
                if product.description:
                    lines.append(f"      <p>{escape(product.description.strip())}</p>")
                if item["areas"]:
                    lines.append("      <ul>")
                    for area in item["areas"]:
                        href = f"{site}{product_municipality_path(store.store_slug, product.id, area)}"
                        label = f"{product.name} en {_area_label(area)}"
                        lines.append(
                            f'        <li><a href="{escape(href)}">{escape(label)}</a></li>'
                        )
                    lines.append("      </ul>")
                lines.append("    </li>")
            lines.append("  </ul></section>")

    lines.append("</article>")
    return "\n".join(lines)


def build_store_head_html(bundle: dict[str, Any], *, site_url: str) -> str:
    title = build_store_page_title(bundle)
    description = build_store_meta_description(bundle)
    canonical = build_store_canonical_url(site_url, bundle["store"].store_slug)
    og_image = bundle["store"].profile_photo_url or f"{normalize_site_url(site_url)}/logo.png"
    return meta_head(
        title=title,
        description=description,
        canonical=canonical,
        og_image=og_image,
        json_ld_blocks=build_store_json_ld(bundle, site_url=site_url),
    )


async def load_seo_store_catalog(store_slug: str) -> dict[str, Any]:
    return await load_seo_store_bundle(store_slug)


async def build_store_page_document(
    store_slug: str,
    *,
    site_url: str,
    asset_tags: str = "",
) -> str:
    bundle = await load_seo_store_catalog(store_slug)
    return seo_document(
        head=build_store_head_html(bundle, site_url=site_url),
        body=build_store_body_html(bundle, site_url=site_url),
        asset_tags=asset_tags,
    )
