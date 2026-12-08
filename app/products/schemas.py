from typing import Literal

from pydantic import BaseModel, Field, field_validator


class CatalogCategoryCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=60)


class CatalogCategoryReorder(BaseModel):
    category_ids: list[str] = Field(..., min_length=1)

    @field_validator("category_ids")
    @classmethod
    def normalize_category_ids(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for item in value:
            category_id = item.strip()
            if not category_id or category_id in seen:
                continue
            seen.add(category_id)
            normalized.append(category_id)
        if not normalized:
            raise ValueError("Debes enviar al menos una categoría.")
        return normalized


class CatalogCategoryProductSortUpdate(BaseModel):
    product_sort_mode: str = Field(..., min_length=1, max_length=32)

    @field_validator("product_sort_mode")
    @classmethod
    def normalize_mode(cls, value: str) -> str:
        from app.products.utils import normalize_product_sort_mode

        return normalize_product_sort_mode(value.strip().lower())


class CatalogProductReorder(BaseModel):
    product_ids: list[str] = Field(..., min_length=1)

    @field_validator("product_ids")
    @classmethod
    def normalize_product_ids(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for item in value:
            product_id = item.strip()
            if not product_id or product_id in seen:
                continue
            seen.add(product_id)
            normalized.append(product_id)
        if not normalized:
            raise ValueError("Debes enviar al menos un producto.")
        return normalized


class CatalogProductSuggestion(BaseModel):
    id: str
    name: str
    category_name: str
    base_price: float
    base_currency: str
    discount_percent: int | None = None
    stock_quantity: int | None = None
    stock_unit: str = "U"
    unit_amount: float | None = None


class CatalogProductSearchPublic(BaseModel):
    products: list[CatalogProductSuggestion] = Field(default_factory=list)
    total: int = 0
    has_ordered_products: bool = False


class CatalogProductImagePublic(BaseModel):
    id: str
    image_url: str
    is_frontal: bool = False


class CatalogProductPublic(BaseModel):
    id: str
    category_id: str
    global_category_id: str
    global_category_name: str | None = None
    name: str
    description: str | None = None
    image_url: str
    images: list[CatalogProductImagePublic] = Field(default_factory=list)
    base_price: float
    base_currency: str
    discount_percent: int | None = None
    accepted_currencies: list[str] = Field(default_factory=list)
    offers_delivery: bool
    view_only: bool = False
    is_available: bool = True
    sales_areas: list[dict[str, str]] = Field(default_factory=list)
    popularity: int = 0
    sort_order: int = 0
    stock_quantity: int | None = None
    stock_unit: str = "U"
    unit_amount: float | None = None


class CatalogCategoryPublic(BaseModel):
    id: str
    name: str
    product_count: int = 0
    product_sort_mode: str = "popularity"
    products: list[CatalogProductPublic] = Field(default_factory=list)


class CatalogSummaryPublic(BaseModel):
    categories: list[CatalogCategoryPublic]
    total_products: int = 0


class CatalogPaletteColor(BaseModel):
    hex: str
    opacity: int = 100

    @field_validator("hex")
    @classmethod
    def validate_hex(cls, value: str) -> str:
        from app.catalogs.catalog_theme import parse_hex_color

        return parse_hex_color(value)

    @field_validator("opacity")
    @classmethod
    def validate_opacity(cls, value: int) -> int:
        from app.catalogs.catalog_theme import parse_opacity

        return parse_opacity(value)


class CatalogPalette(BaseModel):
    primary: CatalogPaletteColor
    background: CatalogPaletteColor
    accent: CatalogPaletteColor
    secondary: CatalogPaletteColor


class CatalogThemeUpdate(BaseModel):
    catalog_theme: str = Field(..., min_length=1, max_length=32)
    catalog_palette: CatalogPalette | None = None

    @field_validator("catalog_theme")
    @classmethod
    def validate_theme(cls, value: str) -> str:
        from app.catalogs.catalog_theme import parse_catalog_theme

        return parse_catalog_theme(value)


class CatalogThemePublic(BaseModel):
    catalog_theme: str
    catalog_palette: CatalogPalette | None = None


class CurrencyPublic(BaseModel):
    code: str
    label: str
    symbol: str


from pydantic import BaseModel, Field


class AdminProductRow(BaseModel):
    id: str
    name: str
    category_name: str
    store_name: str
    price: float
    currency: str
    offers_delivery: bool
    subscription_active: bool
    sales_count: int = 0
    locations: list[str] = Field(default_factory=list)


class AdminProductList(BaseModel):
    products: list[AdminProductRow] = Field(default_factory=list)
    total: int = 0


ProductPopularityEvent = Literal["view", "jaba"]


class ProductPopularityEventRequest(BaseModel):
    event: ProductPopularityEvent
