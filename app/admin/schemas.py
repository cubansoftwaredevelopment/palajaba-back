from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.constants import CURRENCY_CODES, DEFAULT_ADVERTISING_PRICES, DEFAULT_PLAN_PRICES
from app.utils.email import normalize_permanent_email
from app.utils.phone import normalize_admin_phone, normalize_phone_digits

PlanCurrency = Literal["CUP", "USD", "EUR", "QUSD"]
PlanTierKey = Literal["standard", "pro", "premium"]
BillingPeriodKey = Literal["monthly", "quarterly", "yearly"]
AdvertisingPlanId = Literal["ads-10", "ads-20", "ads-30"]


class AdminLoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)


class AdminLoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class PlanPriceConfig(BaseModel):
    amount: float = Field(..., ge=0)
    currency: PlanCurrency = "USD"

    @field_validator("currency", mode="before")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        code = str(value or "").strip().upper()
        if code not in CURRENCY_CODES:
            raise ValueError("Moneda no soportada.")
        return code


class PlanPeriodPrices(BaseModel):
    monthly: PlanPriceConfig
    quarterly: PlanPriceConfig
    yearly: PlanPriceConfig


class PlanPricesSettings(BaseModel):
    standard: PlanPeriodPrices
    pro: PlanPeriodPrices
    premium: PlanPeriodPrices

    def get_price(self, tier: str, period: str) -> PlanPriceConfig:
        if tier == "premium":
            tier_prices = self.premium
        elif tier == "pro":
            tier_prices = self.pro
        else:
            tier_prices = self.standard
        if period == "yearly":
            return tier_prices.yearly
        if period == "quarterly":
            return tier_prices.quarterly
        return tier_prices.monthly


def default_plan_prices() -> PlanPricesSettings:
    return PlanPricesSettings.model_validate(DEFAULT_PLAN_PRICES)


class AdvertisingPlanPrice(BaseModel):
    amount: float = Field(..., ge=0)


class AdvertisingPricesSettings(BaseModel):
    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)

    ads_10: AdvertisingPlanPrice = Field(alias="ads-10")
    ads_20: AdvertisingPlanPrice = Field(alias="ads-20")
    ads_30: AdvertisingPlanPrice = Field(alias="ads-30")

    def get_amount(self, plan_id: str) -> float:
        if plan_id == "ads-20":
            return float(self.ads_20.amount)
        if plan_id == "ads-30":
            return float(self.ads_30.amount)
        return float(self.ads_10.amount)


def default_advertising_prices() -> AdvertisingPricesSettings:
    return AdvertisingPricesSettings.model_validate(
        {
            plan_id: {"amount": amount}
            for plan_id, amount in DEFAULT_ADVERTISING_PRICES.items()
        }
    )


def normalize_admin_email(value: str | None) -> str | None:
    if value is None:
        return None
    email = str(value).strip()
    if not email:
        return None
    return normalize_permanent_email(email)


class PlatformAdminContact(BaseModel):
    email: str
    phone: str

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        email = normalize_admin_email(value)
        if not email:
            raise ValueError("Indica un correo válido.")
        return email

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        phone = normalize_admin_phone(value)
        if not phone:
            raise ValueError("Indica un teléfono válido.")
        return phone


class PluginPrices(BaseModel):
    whatsapp_orders: float = Field(default=1, ge=0)
    gestores: float = Field(default=1, ge=0)
    catalog_palette: float = Field(default=2, ge=0)
    recommendation_boost: float = Field(default=1, ge=0)
    mensajeros: float = Field(default=1, ge=0)
    customers: float = Field(default=1, ge=0)
    customer_notices: float = Field(default=1, ge=0)
    automatic_orders: float = Field(default=1, ge=0)
    manual_orders: float = Field(default=1, ge=0)
    statistics: float = Field(default=2, ge=0)
    discounts: float = Field(default=1, ge=0)
    banners: float = Field(default=1, ge=0)


class PlatformSettingsPublic(BaseModel):
    renewal_contact_phone: str | None = None
    transaction_fee_percent: float = 0
    qvapay_plan_discount_percent: float = 0
    notice_sms_unit_price_usd: float = Field(default=0.1, ge=0)
    plan_prices: PlanPricesSettings = Field(default_factory=default_plan_prices)
    plugin_prices: PluginPrices = Field(default_factory=PluginPrices)
    advertising_prices: AdvertisingPricesSettings = Field(
        default_factory=default_advertising_prices
    )
    admins: list[PlatformAdminContact] = Field(default_factory=list)
    admin_email: str | None = None
    admin_phone: str | None = None


class PlatformSettingsUpdate(BaseModel):
    renewal_contact_phone: str | None = None
    transaction_fee_percent: float | None = Field(default=None, ge=0, le=100)
    qvapay_plan_discount_percent: float | None = Field(default=None, ge=0, le=100)
    notice_sms_unit_price_usd: float | None = Field(default=None, ge=0)
    plan_prices: PlanPricesSettings | None = None
    plugin_prices: PluginPrices | None = None
    advertising_prices: AdvertisingPricesSettings | None = None
    admins: list[PlatformAdminContact] | None = None
    admin_email: str | None = None
    admin_phone: str | None = None

    @field_validator("renewal_contact_phone")
    @classmethod
    def validate_renewal_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        raw = str(value).strip()
        if not raw:
            return None
        return normalize_phone_digits(raw)

    @field_validator("admin_email")
    @classmethod
    def validate_admin_email(cls, value: str | None) -> str | None:
        return normalize_admin_email(value)

    @field_validator("admin_phone")
    @classmethod
    def validate_admin_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_admin_phone(value)


class PlatformRenewalContactPublic(BaseModel):
    renewal_contact_phone: str | None = None


class PlatformPlanPricesPublic(BaseModel):
    plan_prices: PlanPricesSettings
    plugin_prices: PluginPrices = Field(default_factory=PluginPrices)
    qvapay_plan_discount_percent: float = 0


class AdvertisingPlanPublic(BaseModel):
    id: str
    name: str
    eyebrow: str
    features: list[str]
    recommended: bool
    amount_usd: float
    exchange_fee_usd: float
    invoice_amount_usd: float


class AdvertisingPlansPublic(BaseModel):
    plans: list[AdvertisingPlanPublic]


class AdminAppDownloadInfo(BaseModel):
    platform: Literal["android", "ios"]
    version: str


class AdminCustomerPublic(BaseModel):
    id: str
    full_name: str
    email: str
    phone: str
    identity_card: str
    qvapay_username: str | None = None
    created_at: datetime | None = None
    order_count: int = 0
    purchase_revoked: bool = False
    app_downloads: list[AdminAppDownloadInfo] = Field(default_factory=list)
    has_valid_token: bool = False


class AdminCustomerAccessUpdate(BaseModel):
    purchase_revoked: bool


class AdminPendingConfirmationPublic(BaseModel):
    id: str
    kind: Literal["customer", "seller"]
    display_name: str
    full_name: str | None = None
    store_name: str | None = None
    email: str
    phone: str
    identity_card: str | None = None
    email_verified: bool = False
    phone_verified: bool = False
    payment_pending: bool = False
    status_label: str
    has_valid_token: bool = False
    last_access_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
