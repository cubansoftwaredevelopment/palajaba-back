from typing import Any, Literal

from pydantic import BaseModel, Field

from app.products.schemas import CatalogPalette, CatalogProductImagePublic
from app.auth.profile_schemas import (
    BusinessArea,
    BusinessLocation,
    SellerSocialLink,
    StoreBannerPublic,
    StorePageAvailabilityPublic,
    StorePageKey,
)
from app.categories.schemas import CategoryPublic


class MarketplaceCheckoutPhonePublic(BaseModel):
    """Opción de WhatsApp en el checkout del catálogo del negocio (no catálogo de gestor)."""

    key: str
    kind: Literal["store", "gestor"]
    label: str
    phone: str
    username: str | None = None


class MarketplaceStorePublic(BaseModel):
    id: str
    store_name: str
    store_slug: str
    phone: str
    qvapay_enabled: bool = False
    whatsapp_orders_enabled: bool = True
    profile_photo_url: str | None = None
    business_area: BusinessArea | None = None
    cup_per_unit: dict[str, float] = Field(default_factory=dict)
    checkout_phones: list[MarketplaceCheckoutPhonePublic] = Field(default_factory=list)
    store_pages: StorePageAvailabilityPublic = Field(default_factory=StorePageAvailabilityPublic)


class MarketplaceBusinessPublic(BaseModel):
    store: MarketplaceStorePublic
    business_area: BusinessArea | None = None
    offers_delivery: bool | None = None
    categories: list[CategoryPublic] = Field(default_factory=list)
    popularity: int = 0
    is_local: bool = False
    published_product_count: int = 0
    pickup_required: bool = False
    pickup_municipality_name: str | None = None
    pickup_notice: str | None = None


class MarketplaceBusinessesPublic(BaseModel):
    province_id: str
    province_name: str
    municipality_id: str
    municipality_name: str
    query: str = ""
    category_id: str | None = None
    category_name: str | None = None
    businesses: list[MarketplaceBusinessPublic] = Field(default_factory=list)
    total_businesses: int = 0
    limit: int
    offset: int
    has_more: bool = False


class MarketplaceProductPublic(BaseModel):
    id: str
    global_category_id: str
    name: str
    description: str | None = None
    image_url: str
    images: list[CatalogProductImagePublic] = Field(default_factory=list)
    base_price: float
    base_currency: str
    service_fee_percent: float = 0
    discount_percent: int | None = None
    accepted_currencies: list[str] = Field(default_factory=list)
    offers_delivery: bool
    popularity: int = 0
    stock_quantity: int | None = None
    stock_unit: str = "U"
    unit_amount: float | None = None
    is_available: bool = True
    view_only: bool = False
    pickup_required: bool = False
    pickup_municipality_name: str | None = None
    pickup_notice: str | None = None
    store: MarketplaceStorePublic
    category_name: str
    gestor_id: str | None = None
    gestor_username: str | None = None


class MarketplaceSharedProductsPublic(BaseModel):
    products: list[MarketplaceProductPublic] = Field(default_factory=list)
    unavailable: list[str] = Field(default_factory=list)


class MarketplaceGestorPublic(BaseModel):
    """Referencia pública del gestor en catálogos atribuidos (no marketplace general)."""

    id: str
    username: str
    phone: str


class MarketplaceGestorProductPublic(MarketplaceProductPublic):
    """Producto del catálogo público de un gestor (precio con margen + atribución)."""

    gestor_id: str
    gestor_username: str


class MarketplaceCategorySectionPublic(BaseModel):
    category_id: str
    category_name: str
    products: list[MarketplaceProductPublic] = Field(default_factory=list)
    stores: list[MarketplaceBusinessPublic] = Field(default_factory=list)
    total_products: int = 0
    has_more: bool = False


class MarketplaceHomeFeedPublic(BaseModel):
    province_id: str
    province_name: str
    municipality_id: str
    municipality_name: str
    products: list[MarketplaceProductPublic] = Field(default_factory=list)
    sections: list[MarketplaceCategorySectionPublic] = Field(default_factory=list)
    total_products: int = 0
    total_sections: int = 0
    limit: int = 0
    offset: int = 0
    has_more: bool = False


class MarketplaceCategoryHint(BaseModel):
    id: str
    name: str


class MarketplaceAvailabilityHintsPublic(BaseModel):
    currencies: list[str] = Field(default_factory=list)
    categories: list[MarketplaceCategoryHint] = Field(default_factory=list)


class MarketplaceSearchPublic(BaseModel):
    query: str = ""
    category_id: str | None = None
    category_name: str | None = None
    products: list[MarketplaceProductPublic] = Field(default_factory=list)
    total_products: int = 0
    limit: int
    offset: int
    has_more: bool = False


class MarketplaceCategoryProductsPublic(BaseModel):
    category_id: str
    category_name: str
    products: list[MarketplaceProductPublic] = Field(default_factory=list)
    total_products: int = 0
    limit: int
    offset: int
    has_more: bool = False


class MarketplaceStoreLocalSectionPublic(BaseModel):
    category_id: str
    category_name: str
    products: list[MarketplaceProductPublic] = Field(default_factory=list)
    total_products: int = 0
    has_more: bool = False


class MarketplaceStoreCatalogPublic(BaseModel):
    store: MarketplaceStorePublic
    biography: str | None = None
    social_instagram: str | None = None
    social_facebook: str | None = None
    social_links: list[SellerSocialLink] = Field(default_factory=list)
    business_location: BusinessLocation | None = None
    business_area: BusinessArea | None = None
    delivery_areas: list[BusinessArea] = Field(default_factory=list)
    categories: list[CategoryPublic] = Field(default_factory=list)
    offers_delivery: bool | None = None
    sections: list[MarketplaceStoreLocalSectionPublic] = Field(default_factory=list)
    total_products: int = 0
    catalog_theme: str = "default"
    catalog_palette: CatalogPalette | None = None
    banners: list[StoreBannerPublic] = Field(default_factory=list)
    checkout_phones: list[MarketplaceCheckoutPhonePublic] = Field(default_factory=list)
    store_pages: StorePageAvailabilityPublic = Field(default_factory=StorePageAvailabilityPublic)


class MarketplaceGestorStoreLocalSectionPublic(BaseModel):
    category_id: str
    category_name: str
    products: list[MarketplaceGestorProductPublic] = Field(default_factory=list)
    total_products: int = 0
    has_more: bool = False


class MarketplaceGestorStoreCatalogPublic(BaseModel):
    """Catálogo público de un gestor: aislado del marketplace y de la tienda del negocio."""

    store: MarketplaceStorePublic
    biography: str | None = None
    social_instagram: str | None = None
    social_facebook: str | None = None
    social_links: list[SellerSocialLink] = Field(default_factory=list)
    business_location: BusinessLocation | None = None
    business_area: BusinessArea | None = None
    delivery_areas: list[BusinessArea] = Field(default_factory=list)
    categories: list[CategoryPublic] = Field(default_factory=list)
    offers_delivery: bool | None = None
    sections: list[MarketplaceGestorStoreLocalSectionPublic] = Field(default_factory=list)
    total_products: int = 0
    catalog_theme: str = "default"
    catalog_palette: CatalogPalette | None = None
    banners: list[StoreBannerPublic] = Field(default_factory=list)
    store_pages: StorePageAvailabilityPublic = Field(default_factory=StorePageAvailabilityPublic)
    gestor: MarketplaceGestorPublic


class MarketplaceStorePagePublic(BaseModel):
    store_name: str
    store_slug: str
    page: StorePageKey
    title: str
    content: dict[str, Any]
    catalog_theme: str = "default"
    catalog_palette: CatalogPalette | None = None
    store_pages: StorePageAvailabilityPublic = Field(default_factory=StorePageAvailabilityPublic)
    profile_photo_url: str | None = None
    province_name: str | None = None
    phone: str | None = None
    offers_delivery: bool | None = None


class MarketplaceStoreCategoryProductsPublic(BaseModel):
    category_id: str
    category_name: str
    products: list[MarketplaceProductPublic] = Field(default_factory=list)
    total_products: int = 0
    limit: int
    offset: int
    has_more: bool = False


class MarketplaceGestorStoreCategoryProductsPublic(BaseModel):
    category_id: str
    category_name: str
    products: list[MarketplaceGestorProductPublic] = Field(default_factory=list)
    total_products: int = 0
    limit: int
    offset: int
    has_more: bool = False
    gestor: MarketplaceGestorPublic


class JabaSyncItemRequest(BaseModel):
    product_id: str = Field(..., min_length=1)
    name: str = Field(default="Producto", min_length=1)


class JabaSyncRequest(BaseModel):
    items: list[JabaSyncItemRequest] = Field(default_factory=list, max_length=50)
    province_id: str | None = None
    municipality_id: str | None = None
    municipios_adicionales: list[str] | None = None


class JabaRemovedProductPublic(BaseModel):
    product_id: str
    name: str
    reason: str
    message: str


class JabaSyncPublic(BaseModel):
    valid: list[MarketplaceProductPublic] = Field(default_factory=list)
    removed: list[JabaRemovedProductPublic] = Field(default_factory=list)
