from fastapi import APIRouter, HTTPException, status
from fastapi.responses import PlainTextResponse, Response

from app.config import settings
from app.seo.schemas import SeoIndexableUrlsPublic, SeoProductPagePublic, SeoStorePagePublic
from app.seo import product_page as seo_product_page_service
from app.seo import service as seo_service
from app.seo import store_page as seo_store_page_service

router = APIRouter(prefix="/api/platform/seo", tags=["seo"])


@router.get("/indexable-urls", response_model=SeoIndexableUrlsPublic)
async def get_indexable_urls():
    store_entries = await seo_service.list_indexable_store_entries()
    urls = seo_service.build_sitemap_url_entries(settings.public_site_url, store_entries)
    return SeoIndexableUrlsPublic(site_url=settings.public_site_url, urls=urls)


@router.get("/sitemap.xml")
async def get_sitemap_xml():
    store_entries = await seo_service.list_indexable_store_entries()
    xml = seo_service.build_sitemap_xml(settings.public_site_url, store_entries)
    return Response(content=xml, media_type="application/xml; charset=utf-8")


@router.get("/robots.txt", response_class=PlainTextResponse)
async def get_robots_txt():
    site_url = settings.public_site_url.rstrip("/")
    lines = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /tienda",
        "Disallow: /login",
        "Disallow: /registro/pago",
        "Disallow: /registro/verificacion",
        "Disallow: /registro/exito",
        "",
        f"Sitemap: {site_url}/sitemap.xml",
    ]
    return "\n".join(lines) + "\n"


@router.get("/store/{store_slug}/producto/{product_id}/{province_slug}/{municipality_slug}.html")
async def get_product_seo_html(
    store_slug: str,
    product_id: str,
    province_slug: str,
    municipality_slug: str,
):
    try:
        html = await seo_product_page_service.build_product_page_document(
            store_slug,
            product_id,
            province_slug,
            municipality_slug,
            site_url=settings.public_site_url,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return Response(content=html, media_type="text/html; charset=utf-8")


@router.get(
    "/store/{store_slug}/producto/{product_id}/{province_slug}/{municipality_slug}",
    response_model=SeoProductPagePublic,
)
async def get_product_seo_page(
    store_slug: str,
    product_id: str,
    province_slug: str,
    municipality_slug: str,
):
    try:
        bundle = await seo_product_page_service.load_seo_product_page(
            store_slug,
            product_id,
            province_slug,
            municipality_slug,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    site_url = settings.public_site_url
    product = bundle["product"]
    store = bundle["store"]
    area = bundle["area"]
    path = seo_product_page_service.build_product_canonical_url(
        site_url, store.store_slug, product.id, area
    ).replace(site_url.rstrip("/"), "").lstrip("/")
    return SeoProductPagePublic(
        path=path,
        title=seo_product_page_service.build_product_page_title(bundle),
        description=seo_product_page_service.build_product_meta_description(bundle),
        canonical=seo_product_page_service.build_product_canonical_url(
            site_url, store.store_slug, product.id, area
        ),
        og_image=product.image_url or store.profile_photo_url or f"{site_url.rstrip('/')}/logo.png",
        head_html=seo_product_page_service.build_product_head_html(bundle, site_url=site_url),
        body_html=seo_product_page_service.build_product_body_html(bundle, site_url=site_url),
    )


@router.get("/store/{store_slug}.html")
async def get_store_seo_html(store_slug: str):
    try:
        html = await seo_store_page_service.build_store_page_document(
            store_slug,
            site_url=settings.public_site_url,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return Response(content=html, media_type="text/html; charset=utf-8")


@router.get("/store/{store_slug}", response_model=SeoStorePagePublic)
async def get_store_seo_page(store_slug: str):
    if store_slug.endswith(".html"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tienda no encontrada.",
        )

    try:
        bundle = await seo_store_page_service.load_seo_store_catalog(store_slug)
        product_pages = await seo_product_page_service.list_store_product_pages(
            store_slug,
            site_url=settings.public_site_url,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    site_url = settings.public_site_url
    store = bundle["store"]
    return SeoStorePagePublic(
        slug=store.store_slug,
        title=seo_store_page_service.build_store_page_title(bundle),
        description=seo_store_page_service.build_store_meta_description(bundle),
        canonical=seo_store_page_service.build_store_canonical_url(site_url, store.store_slug),
        og_image=store.profile_photo_url or f"{site_url.rstrip('/')}/logo.png",
        head_html=seo_store_page_service.build_store_head_html(bundle, site_url=site_url),
        body_html=seo_store_page_service.build_store_body_html(bundle, site_url=site_url),
        product_pages=product_pages,
    )
