import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response as StarletteResponse
from starlette.types import Scope

from app.config import settings
from app.database import close_mongo_connection, connect_to_mongo
from app.observability.telemetry import (
    request_telemetry_middleware,
    setup_telemetry,
    shutdown_telemetry,
)
from app.observability.utils import exclude_health_request, otlp_auth_headers
from app.idempotency import idempotency_middleware
from app.live.routes import router as live_router
from app.notifications.routes import router as notifications_router
from app.auth.routes import router as account_router
from app.customer_accounts.routes import router as customer_accounts_router
from app.orders.routes import router as orders_router
from app.products.routes import router as products_router
from app.app_releases.routes import router as app_releases_router
from app.admin.routes import router as admin_router
from app.seller_statistics.routes import router as seller_statistics_router
from app.statistics_admin.routes import public_router as statistics_public_router
from app.advertising.routes import platform_router as advertising_platform_router
from app.advertising.routes import router as advertising_router
from app.payments.routes import account_router as payment_workflow_router
from app.payments.routes import router as payments_router
from app.payments.evidence_clock import start_evidence_clock_task, stop_evidence_clock_task
from app.payments.service import start_expiry_task, stop_expiry_task
from app.auth.seller_routes import router as seller_account_router
from app.catalogs.routes import router as product_categories_router
from app.categories.routes import router as categories_router
from app.discount_codes.routes import router as discount_codes_router
from app.exchange_rates.routes import router as exchange_rates_router
from app.exchange_rates.service import (
    start_exchange_rates_refresh_task,
    stop_exchange_rates_refresh_task,
)
from app.gestores.routes import router as gestores_router
from app.marketplace.routes import router as marketplace_router
from app.seo.routes import router as seo_router
from app.mensajeros.routes import router as mensajeros_router
from app.notifications.service import (
    start_subscription_reminder_task,
    stop_subscription_reminder_task,
)

mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/jpeg", ".jpg")
mimetypes.add_type("image/jpeg", ".jpeg")
mimetypes.add_type("image/png", ".png")

UPLOADS_ROOT = Path(__file__).resolve().parent.parent / "uploads"
_telemetry = setup_telemetry(
    settings.otel_exporter_otlp_endpoint,
    otlp_auth_headers(settings.otel_exporter_otlp_headers),
    service_name=settings.otel_service_name,
    resource_attributes=settings.otel_resource_attributes,
    protocol=settings.otel_exporter_otlp_protocol,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await connect_to_mongo()
    start_exchange_rates_refresh_task()
    start_subscription_reminder_task()
    start_evidence_clock_task()
    start_expiry_task()
    try:
        yield
    finally:
        try:
            await stop_subscription_reminder_task()
            await stop_evidence_clock_task()
            await stop_expiry_task()
            await stop_exchange_rates_refresh_task()
            await close_mongo_connection()
        finally:
            shutdown_telemetry()


app = FastAPI(
    title="Pa' La Jaba API",
    lifespan=lifespan,
    # FastAPI's native log adapter returns 500 when the LoggerProvider is not the SDK's.
    # Request logs are emitted by app.observability instead.
    telemetry={
        "logs": False,
        "auto_configure": False,
        "tracer_provider": _telemetry.tracer_provider,
        "meter_provider": _telemetry.meter_provider,
        "exclude": exclude_health_request,
    },
    max_body_size=40 * 1024 * 1024,
    form_limits={"max_files": 12, "max_fields": 40},
)

app.middleware("http")(idempotency_middleware)
app.middleware("http")(request_telemetry_middleware)

_INVALID_SIGNUP_PATHS = {
    "/api/register/otp/start": "seller",
    "/api/customers/register/otp/start": "customer",
}


@app.exception_handler(RequestValidationError)
async def remember_invalid_signup_validation(request, exc: RequestValidationError):
    kind = _INVALID_SIGNUP_PATHS.get(request.url.path)
    if kind:
        try:
            body = await request.json()
        except Exception:
            body = {}
        if isinstance(body, dict):
            from app.admin.pending_confirmations import remember_invalid_signup_attempt

            await remember_invalid_signup_attempt(
                kind=kind,
                email=str(body.get("email") or ""),
                phone=str(body.get("phone") or ""),
                display_name=str(body.get("full_name") or body.get("store_name") or ""),
                full_name=str(body.get("full_name") or "") or None,
                store_name=str(body.get("store_name") or "") or None,
                identity_card=str(body.get("identity_card") or "") or None,
                device_id=str(body.get("device_id") or "") or None,
            )
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Trace-Id"],
)

app.include_router(account_router)
app.include_router(seller_account_router)
app.include_router(customer_accounts_router)
app.include_router(products_router)
app.include_router(app_releases_router)
app.include_router(orders_router)
app.include_router(gestores_router)
app.include_router(mensajeros_router)
app.include_router(categories_router)
app.include_router(product_categories_router)
app.include_router(marketplace_router)
app.include_router(exchange_rates_router)
app.include_router(discount_codes_router)
app.include_router(advertising_platform_router)
app.include_router(advertising_router)
app.include_router(payments_router)
app.include_router(payment_workflow_router)
app.include_router(seo_router)
app.include_router(admin_router)
app.include_router(statistics_public_router)
app.include_router(seller_statistics_router)
app.include_router(notifications_router)
app.include_router(live_router)

class UploadsStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> StarletteResponse:
        response = await super().get_response(path, scope)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


UPLOADS_ROOT.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", UploadsStaticFiles(directory=UPLOADS_ROOT), name="uploads")


# 1×1 PNG: rutas legacy de banners locales; evita 404 + reintentos infinitos del navegador (ceRetry).
_LEGACY_BANNER_PIXEL = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f"
    b"\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


@app.get("/api/catalog/banners/{banner_id}/file")
async def legacy_catalog_banner_file(banner_id: str):
    return Response(
        content=_LEGACY_BANNER_PIXEL,
        media_type="image/png",
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Legacy-Banner": banner_id,
        },
    )


@app.get("/api/health")
async def health_check():
    return {"status": "ok"}


@app.head("/api/health", include_in_schema=False)
async def health_check_head():
    return Response(status_code=204)
