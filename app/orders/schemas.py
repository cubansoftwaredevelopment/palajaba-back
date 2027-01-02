from datetime import date, datetime

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from app.orders.constants import PAYMENT_CURRENCIES, OrderOrigin, OrderPaymentMethod, OrderStatus
from app.utils.datetime import APP_DISPLAY_TZ, UtcDateTime
from app.utils.phone import normalize_contact_phone


class OrderItemCreate(BaseModel):
    product_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1, max_length=200)
    quantity: int = Field(..., ge=1, le=99)
    unit_price: float = Field(..., gt=0)
    currency: str = Field(..., min_length=3, max_length=8)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("El nombre del producto es obligatorio.")
        return stripped

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return value.strip().upper()


class OrderItemUpdate(BaseModel):
    product_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1, max_length=200)
    quantity: int = Field(..., ge=1, le=99)
    unit_price: float = Field(..., gt=0)
    currency: str = Field(..., min_length=3, max_length=8)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("El nombre del producto es obligatorio.")
        return stripped

    @field_validator("currency")
    @classmethod
    def normalize_item_currency(cls, value: str) -> str:
        return value.strip().upper()


class DeliveryInfo(BaseModel):
    recipient_name: str = Field(..., min_length=1, max_length=120)
    address: str = Field(..., min_length=1, max_length=500)
    phone_primary: str = Field(..., min_length=8, max_length=20)
    phone_secondary: str | None = Field(default=None, max_length=20)
    notes: str | None = Field(default=None, max_length=500)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)

    @field_validator("phone_primary", mode="before")
    @classmethod
    def validate_phone_primary(cls, value: object) -> str:
        if not isinstance(value, str):
            raise PydanticCustomError(
                "phone_primary_invalid",
                "Ingresa un teléfono de contacto válido.",
            )
        stripped = value.strip()
        if len(stripped) < 8:
            raise PydanticCustomError(
                "phone_primary_too_short",
                "Ingresa un teléfono de contacto con al menos 8 caracteres.",
            )
        if len(stripped) > 20:
            raise PydanticCustomError(
                "phone_primary_too_long",
                "El teléfono de contacto no puede tener más de 20 caracteres.",
            )
        try:
            return normalize_contact_phone(stripped)
        except ValueError as exc:
            raise PydanticCustomError(
                "phone_primary_invalid",
                "Ingresa un teléfono de contacto válido.",
            ) from exc

    @field_validator("phone_secondary", mode="before")
    @classmethod
    def validate_phone_secondary(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise PydanticCustomError(
                "phone_secondary_invalid",
                "Ingresa un teléfono de contacto válido.",
            )
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return normalize_contact_phone(stripped)
        except ValueError as exc:
            raise PydanticCustomError(
                "phone_secondary_invalid",
                "Ingresa un teléfono de contacto válido.",
            ) from exc

    @field_validator("recipient_name", "address")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Este campo es obligatorio.")
        return stripped

    @field_validator("notes")
    @classmethod
    def strip_optional_notes(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @model_validator(mode="after")
    def keep_location_pair(self):
        if (self.latitude is None) != (self.longitude is None):
            self.latitude = None
            self.longitude = None
        return self


class DeliveryInfoPublic(BaseModel):
    """Datos de entrega ya guardados. No reaplica la validación de alta."""

    recipient_name: str = ""
    address: str = ""
    phone_primary: str = ""
    phone_secondary: str | None = None
    notes: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)

    @model_validator(mode="after")
    def keep_location_pair(self):
        if (self.latitude is None) != (self.longitude is None):
            self.latitude = None
            self.longitude = None
        return self


class BuyerZone(BaseModel):
    province_id: str
    province_name: str
    municipality_id: str
    municipality_name: str


class CreateOrderRequest(BaseModel):
    store_id: str = Field(..., min_length=1)
    items: list[OrderItemCreate] = Field(..., min_length=1)
    delivery: DeliveryInfo | None = None
    buyer_zone: BuyerZone | None = None
    payment_currency: str | None = Field(default=None, min_length=3, max_length=8)
    gestor_id: str | None = Field(default=None, min_length=1, max_length=64)
    gestor_username: str | None = Field(default=None, min_length=2, max_length=32)
    payment_method: OrderPaymentMethod = "contact"
    accepted_delivery_policy: bool = False
    accepted_terms: bool = False

    @field_validator("payment_currency")
    @classmethod
    def normalize_payment_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        if normalized not in PAYMENT_CURRENCIES:
            raise ValueError("Moneda de pago no válida.")
        return normalized

    @field_validator("gestor_username")
    @classmethod
    def normalize_gestor_username(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip().lower()
        return stripped or None

    @field_validator("gestor_id")
    @classmethod
    def strip_gestor_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class CreateSellerManualOrderRequest(BaseModel):
    items: list[OrderItemCreate] = Field(..., min_length=1)
    delivery: DeliveryInfo | None = None
    buyer_zone: BuyerZone | None = None
    payment_currency: str | None = Field(default=None, min_length=3, max_length=8)
    delivery_price: float | None = Field(default=None, ge=0)
    delivery_currency: str | None = Field(default=None, min_length=3, max_length=8)
    sold_at: date | None = None

    @field_validator("payment_currency", "delivery_currency")
    @classmethod
    def normalize_payment_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        if normalized not in PAYMENT_CURRENCIES:
            raise ValueError("Moneda de pago no válida.")
        return normalized

    @model_validator(mode="after")
    def delivery_cost_required(self):
        if self.delivery is None:
            return self
        if self.delivery_price is None or not self.delivery_currency:
            raise ValueError("Indica la moneda y el costo del domicilio.")
        return self

    @field_validator("sold_at")
    @classmethod
    def sold_at_not_in_the_future(cls, value: date | None) -> date | None:
        if value is None:
            return None
        today = datetime.now(APP_DISPLAY_TZ).date()
        if value > today:
            raise ValueError("La fecha de venta no puede ser futura.")
        if value.year < 2015:
            raise ValueError("La fecha de venta no es válida.")
        return value


class OrderItemPublic(BaseModel):
    product_id: str
    name: str
    quantity: int
    unit_price: float
    currency: str
    line_total: float
    image_url: str | None = None
    image_urls: list[str] = Field(default_factory=list)
    product_deleted: bool = False


class OrderSubtotalPublic(BaseModel):
    currency: str
    amount: float


class OrderAgreementPublic(BaseModel):
    title: str
    content: dict
    accepted_at: UtcDateTime


class OrderAgreementsPublic(BaseModel):
    delivery_policy: OrderAgreementPublic | None = None
    terms: OrderAgreementPublic | None = None


class OrderPublic(BaseModel):
    id: str
    store_id: str
    store_name: str
    status: OrderStatus
    items: list[OrderItemPublic]
    subtotals: list[OrderSubtotalPublic]
    delivery_requested: bool
    delivery: DeliveryInfoPublic | None = None
    delivery_price: float | None = None
    delivery_currency: str | None = None
    payment_currency: str | None = None
    buyer_zone: BuyerZone | None = None
    origin: OrderOrigin = "platform"
    gestor_id: str | None = None
    gestor_username: str | None = None
    buyer_id: str | None = None
    buyer_name: str | None = None
    buyer_email: str | None = None
    buyer_phone: str | None = None
    created_at: UtcDateTime
    updated_at: UtcDateTime
    completed_at: UtcDateTime | None = None
    payment_method: OrderPaymentMethod = "contact"
    qvapay: dict | None = None
    store_agreements: OrderAgreementsPublic | None = None
    platform_terms: dict | None = None
    mensajeria: dict | None = None


class UpdateOrderRequest(BaseModel):
    status: OrderStatus | None = None
    items: list[OrderItemUpdate] | None = None
    delivery_price: float | None = Field(default=None, ge=0)
    delivery_currency: str | None = Field(default=None, min_length=3, max_length=8)
    payment_currency: str | None = Field(default=None, min_length=3, max_length=8)

    @field_validator("payment_currency", "delivery_currency")
    @classmethod
    def normalize_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        if normalized not in PAYMENT_CURRENCIES:
            raise ValueError("Moneda no válida.")
        return normalized
