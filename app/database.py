from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection, AsyncIOMotorGridFSBucket

from app.config import settings

client: AsyncIOMotorClient | None = None
db = None


async def connect_to_mongo():
    global client, db
    client = AsyncIOMotorClient(
        settings.mongodb_url,
        serverSelectionTimeoutMS=5000,
    )
    db = client[settings.database_name]

    from app.admin.service import ensure_admin_indexes, seed_default_admin
    from app.products.service import ensure_catalog_indexes
    from app.categories.service import ensure_category_seed
    from app.catalogs.catalog_theme import ensure_product_category_seed
    from app.notifications.service import (
        ensure_notification_indexes,
        ensure_pending_order_notifications,
        ensure_subscription_expiring_notifications,
    )
    from app.orders.service import ensure_order_indexes
    from app.auth.service import (
        ensure_password_reset_indexes,
        ensure_registration_otp_indexes,
    )
    from app.customer_accounts.services import ensure_customer_indexes
    from app.auth.contact_changes import ensure_seller_contact_otp_indexes
    from app.auth.registrations import ensure_registration_indexes
    from app.catalogs.media_storage import init_cloudinary
    from app.seller_statistics.stats import ensure_seller_stats_indexes
    from app.subscriptions.service import ensure_subscription_payment_indexes
    from app.statistics_admin.traffic import ensure_marketplace_visit_indexes
    from app.exchange_rates.service import ensure_exchange_rates_indexes, ensure_exchange_rates_ready
    from app.advertising.service import ensure_advertising_indexes
    from app.payments.subscription_service import ensure_subscription_qvapay_indexes
    from app.customer_accounts.store_sms_service import ensure_store_sms_purchase_indexes
    from app.admin.service import ensure_platform_settings_indexes
    from app.banners.service import ensure_banner_indexes
    from app.auth.seller_profile import ensure_uploads_dir

    init_cloudinary()

    await ensure_registration_indexes()
    await ensure_registration_otp_indexes()
    await ensure_customer_indexes()
    from app.admin.pending_confirmations import ensure_pending_confirmation_indexes

    await ensure_pending_confirmation_indexes()
    await ensure_seller_contact_otp_indexes()
    await ensure_password_reset_indexes()
    await ensure_order_indexes()
    await ensure_admin_indexes()
    await ensure_platform_settings_indexes()
    await ensure_advertising_indexes()
    await ensure_subscription_qvapay_indexes()
    await ensure_store_sms_purchase_indexes()
    await ensure_banner_indexes()
    from app.app_releases.service import ensure_app_release_indexes

    await ensure_app_release_indexes()
    await ensure_exchange_rates_indexes()
    await ensure_notification_indexes()
    await ensure_pending_order_notifications()
    await ensure_catalog_indexes()
    from app.catalogs.store_catalog_repair import ensure_store_catalog_repairs_on_startup
    from app.catalogs.catalog_theme import ensure_catalog_theme_defaults_on_startup
    from app.discount_codes.service import ensure_discount_code_indexes
    from app.gestores.service import (
        ensure_gestor_indexes,
        ensure_seller_gestor_catalog_defaults,
    )

    await ensure_discount_code_indexes()
    await ensure_gestor_indexes()
    from app.mensajeros.service import ensure_mensajero_indexes

    await ensure_mensajero_indexes()
    await ensure_seller_gestor_catalog_defaults()
    await ensure_catalog_theme_defaults_on_startup()
    await ensure_store_catalog_repairs_on_startup()
    await ensure_seller_stats_indexes()
    await ensure_subscription_payment_indexes()
    await ensure_marketplace_visit_indexes()
    from app.statistics_admin.devices import ensure_app_device_indexes
    from app.finance_admin.service import ensure_finance_indexes

    await ensure_app_device_indexes()
    await ensure_finance_indexes()
    from app.payments.disputes import ensure_dispute_indexes

    await ensure_dispute_indexes()
    await ensure_category_seed()
    await ensure_product_category_seed()
    await seed_default_admin()
    await ensure_subscription_expiring_notifications()
    await get_customer_devices_collection().create_index("token", unique=True)
    await get_customer_devices_collection().create_index("customer_id")
    await get_app_push_devices_collection().create_index("token", unique=True)
    await get_app_push_devices_collection().create_index("platform")
    await get_customer_notifications_collection().create_index([("customer_id", 1), ("created_at", -1)])
    await get_customer_notifications_collection().create_index([("seller_id", 1), ("kind", 1), ("created_at", -1)])
    await ensure_idempotency_indexes()
    await ensure_request_rate_limit_indexes()
    await ensure_exchange_rates_ready()
    ensure_uploads_dir()


async def close_mongo_connection():
    global client
    if client:
        client.close()


def get_registration_otp_challenges_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["registration_otp_challenges"]


async def ensure_idempotency_indexes() -> None:
    collection = get_idempotency_requests_collection()
    await collection.create_index("expires_at", expireAfterSeconds=0)


def get_idempotency_requests_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["idempotency_requests"]


def get_registration_otp_sms_cooldowns_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["registration_otp_sms_cooldowns"]


def get_customers_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["customers"]


def get_customer_otp_challenges_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["customer_otp_challenges"]


def get_pending_confirmations_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["pending_confirmations"]


def get_customer_contact_otp_challenges_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["customer_contact_otp_challenges"]


def get_customer_password_reset_challenges_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["customer_password_reset_challenges"]


def get_seller_contact_otp_challenges_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["seller_contact_otp_challenges"]


def get_password_reset_challenges_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["password_reset_challenges"]


def get_mensajero_password_reset_challenges_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["mensajero_password_reset_challenges"]


def get_gestor_password_reset_challenges_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["gestor_password_reset_challenges"]


def get_registrations_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["registrations"]


def get_admins_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["admins"]


def get_categories_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["categories"]


def get_notifications_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["seller_notifications"]


def get_catalog_categories_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["catalog_categories"]


def get_catalog_products_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["catalog_products"]


def get_product_popularity_events_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["product_popularity_events"]


def get_product_categories_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["product_categories"]


def get_orders_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["seller_orders"]


def get_disputes_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["disputes"]


def get_seller_profile_views_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["seller_profile_views"]


def get_platform_settings_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["platform_settings"]


def get_server_heartbeat_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["server_heartbeat"]


def get_exchange_rates_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["exchange_rates"]


def get_discount_codes_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["discount_codes"]


def get_gestores_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["gestores"]


def get_mensajeros_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["mensajeros"]


def get_mensajeria_batches_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["mensajeria_batches"]


def get_mensajeria_asignaciones_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["mensajeria_asignaciones"]


def get_mensajeria_puntos_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["mensajeria_puntos"]


def get_mensajero_devices_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["mensajero_devices"]


def get_mensajero_notifications_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["mensajero_notifications"]


def get_subscription_payments_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["subscription_payments"]


def get_subscription_qvapay_purchases_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["subscription_qvapay_purchases"]


def get_store_sms_purchases_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["store_sms_purchases"]


def get_seller_devices_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["seller_devices"]


def get_customer_devices_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["customer_devices"]


def get_app_push_devices_collection() -> AsyncIOMotorCollection:
    """Tokens FCM de la app nativa (con o sin cuenta)."""
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["app_push_devices"]


def get_customer_notifications_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["customer_notifications"]


def get_marketplace_visits_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["marketplace_visits"]


def get_app_devices_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["app_devices"]


def get_app_device_days_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["app_device_days"]


def get_marketplace_banners_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["marketplace_banners"]


def get_app_releases_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["app_releases"]


def get_app_release_gridfs() -> AsyncIOMotorGridFSBucket:
    """Binarios APK en GridFS (sobreviven deploys en Render)."""
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return AsyncIOMotorGridFSBucket(db, bucket_name="app_release_files")


def get_app_download_records_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["app_download_records"]


def get_app_download_attempts_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["app_download_attempts"]


async def ensure_request_rate_limit_indexes() -> None:
    collection = get_request_rate_limits_collection()
    await collection.create_index("user_key", unique=True)
    await collection.create_index("expires_at", expireAfterSeconds=0)


def get_request_rate_limits_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["request_rate_limits"]


def get_platform_expenses_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["platform_expenses"]


def get_platform_debts_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["platform_debts"]


def get_finance_ledger_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["finance_ledger"]


def get_advertising_purchases_collection() -> AsyncIOMotorCollection:
    if db is None:
        raise RuntimeError("MongoDB no está conectado")
    return db["advertising_purchases"]
