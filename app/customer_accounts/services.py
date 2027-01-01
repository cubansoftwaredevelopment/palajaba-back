import asyncio
from datetime import date, datetime, timedelta, timezone
import uuid
from typing import Any

from bson import ObjectId
from fastapi import HTTPException, UploadFile

from app.admin.pending_confirmations import (
    forget_pending_from_challenge,
    remember_pending_from_customer_challenge,
)
from app.auth.utils import create_customer_token, hash_password, verify_password
from app.config import settings
from app.database import (
    get_customer_contact_otp_challenges_collection,
    get_customer_devices_collection,
    get_customer_notifications_collection,
    get_customer_otp_challenges_collection,
    get_customer_password_reset_challenges_collection,
    get_customers_collection,
    get_catalog_products_collection,
    get_disputes_collection,
    get_orders_collection,
    get_registrations_collection,
)
from app.notifications.otp_manager import OTP_EXPIRES_IN_SECONDS, send_custom_sms, send_otp, verify_otp
from app.customer_accounts import store_sms_service
from app.platform_terms import acceptance_record, stored_acceptance
from app.catalogs.media_storage import read_image_upload, remove_image, store_image
from app.marketplace.utils import _search_text_filter
from app.utils.dates import created_at_bounds
from app.utils.datetime import APP_DISPLAY_TZ, to_utc_naive, utc_now

from .schema import (
    CustomerAddressRequest,
    CustomerContactOtpConfirmRequest,
    CustomerContactOtpStartResponse,
    CustomerEmailUpdateRequest,
    CustomerIdentityCardUpdateRequest,
    CustomerLoginRequest,
    CustomerLoginResponse,
    CustomerOtpConfirmRequest,
    CustomerOtpResendRequest,
    CustomerOtpStartResponse,
    CustomerPasswordResetCompleteRequest,
    CustomerPasswordResetCompleteResponse,
    CustomerPasswordResetConfirmRequest,
    CustomerPasswordResetConfirmResponse,
    CustomerPasswordResetResendRequest,
    CustomerPasswordResetStartRequest,
    CustomerPasswordResetStartResponse,
    CustomerPhoneUpdateRequest,
    CustomerRegisterRequest,
    StoreCustomerNoticeRequest,
)
from .utils import customer_public, mask_customer_phone, store_customer_order_location

STORE_TIMEZONE = APP_DISPLAY_TZ


async def ensure_customer_indexes() -> None:
    customers = get_customers_collection()
    await customers.create_index("email", unique=True)
    await customers.create_index("phone", unique=True)
    await customers.create_index("identity_card", unique=True)
    await get_customer_otp_challenges_collection().create_index("expires_at", expireAfterSeconds=0)
    contact_challenges = get_customer_contact_otp_challenges_collection()
    await contact_challenges.create_index("expires_at", expireAfterSeconds=0)
    await contact_challenges.create_index([("customer_id", 1), ("kind", 1)])
    reset_challenges = get_customer_password_reset_challenges_collection()
    await reset_challenges.create_index("expires_at", expireAfterSeconds=0)
    await reset_challenges.create_index("customer_id")


async def _get_registration_challenge(challenge_id: str) -> dict[str, Any]:
    try:
        oid = ObjectId(challenge_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="La verificación expiró. Vuelve a enviar tus datos.") from exc
    collection = get_customer_otp_challenges_collection()
    doc = await collection.find_one({"_id": oid})
    if not doc or to_utc_naive(doc["expires_at"]) <= to_utc_naive(utc_now()):
        if doc:
            await collection.delete_one({"_id": oid})
        raise HTTPException(status_code=404, detail="La verificación expiró. Vuelve a enviar tus datos.")
    return doc


async def start_customer_registration(payload: CustomerRegisterRequest) -> CustomerOtpStartResponse:
    now = to_utc_naive(utc_now())
    accepted = acceptance_record(payload.accepted_terms, now)
    customers = get_customers_collection()
    for field, value in (("email", payload.email), ("phone", payload.phone), ("identity_card", payload.identity_card)):
        if await customers.find_one({field: value}):
            labels = {"email": "correo", "phone": "teléfono", "identity_card": "carnet de identidad"}
            raise HTTPException(status_code=409, detail=f"Ya existe una cuenta con ese {labels[field]}.")

    challenges = get_customer_otp_challenges_collection()
    open_filter = {
        "expires_at": {"$gt": now},
        "$or": [
            {"email_verified": {"$ne": True}},
            {"phone_verified": {"$ne": True}},
        ],
    }
    existing = await challenges.find_one(
        {**open_filter, "email": payload.email, "phone": payload.phone},
        sort=[("created_at", -1)],
    )
    if existing:
        await challenges.update_one(
            {"_id": existing["_id"]},
            {"$set": {
                "full_name": payload.full_name,
                "identity_card": payload.identity_card,
                "password_hash": hash_password(payload.password),
                **accepted,
                **({"device_id": payload.device_id} if payload.device_id else {}),
            }},
        )
        existing.update({
            "full_name": payload.full_name,
            "identity_card": payload.identity_card,
            **({"device_id": payload.device_id} if payload.device_id else {}),
        })
        await remember_pending_from_customer_challenge(existing)
        return CustomerOtpStartResponse(
            challenge_id=str(existing["_id"]),
            email_expires_at=existing.get("email_expires_at"),
            phone_expires_at=existing.get("phone_expires_at"),
            message="Ya existen códigos para este correo y este número.",
            otp_bypassed=False,
            codes_already_sent=True,
        )

    same_phone = await challenges.find_one({**open_filter, "phone": payload.phone}, sort=[("created_at", -1)])
    same_email = await challenges.find_one({**open_filter, "email": payload.email}, sort=[("created_at", -1)])
    if same_phone and same_phone.get("phone_hash"):
        phone_hash = same_phone["phone_hash"]
        phone_expires_at = same_phone.get("phone_expires_at")
        phone_verified = bool(same_phone.get("phone_verified"))
    else:
        phone_result = await send_otp(phone_e164=f"+53{payload.phone}")
        phone_hash = phone_result.hash
        phone_expires_at = phone_result.expires_at
        phone_verified = False
    if same_email and same_email.get("email_hash"):
        email_hash = same_email["email_hash"]
        email_expires_at = same_email.get("email_expires_at")
        email_verified = bool(same_email.get("email_verified"))
    else:
        email_result = await send_otp(email=payload.email)
        email_hash = email_result.hash
        email_expires_at = email_result.expires_at
        email_verified = False
    document = {
        "full_name": payload.full_name,
        "email": payload.email,
        "phone": payload.phone,
        "identity_card": payload.identity_card,
        "password_hash": hash_password(payload.password),
        **accepted,
        "email_hash": email_hash,
        "phone_hash": phone_hash,
        "email_verified": email_verified,
        "phone_verified": phone_verified,
        "email_expires_at": email_expires_at,
        "phone_expires_at": phone_expires_at,
        "created_at": now,
        "expires_at": now + timedelta(seconds=OTP_EXPIRES_IN_SECONDS),
        **({"device_id": payload.device_id} if payload.device_id else {}),
    }
    result = await get_customer_otp_challenges_collection().insert_one(document)
    document["_id"] = result.inserted_id
    await remember_pending_from_customer_challenge(document)
    sent_email = not (same_email and same_email.get("email_hash"))
    sent_phone = not (same_phone and same_phone.get("phone_hash"))
    if settings.otp_verification_bypassed:
        message = "Modo desarrollo: verificación OTP omitida."
    elif sent_email and sent_phone:
        message = "Te enviamos un código al correo y otro por SMS."
    elif sent_email:
        message = "Te enviamos un código nuevo al correo. El código del teléfono sigue siendo el anterior."
    elif sent_phone:
        message = "Te enviamos un código nuevo por SMS. El código del correo sigue siendo el anterior."
    else:
        message = "Ya existen códigos para este correo y este número."
    return CustomerOtpStartResponse(
        challenge_id=str(result.inserted_id),
        email_expires_at=email_expires_at,
        phone_expires_at=phone_expires_at,
        message=message,
        otp_bypassed=settings.otp_verification_bypassed,
        codes_already_sent=not sent_email and not sent_phone,
    )


async def resend_customer_registration(payload: CustomerOtpResendRequest) -> CustomerOtpStartResponse:
    doc = await _get_registration_challenge(payload.challenge_id)
    if payload.channel == "email":
        sent = await send_otp(email=doc["email"])
        updates = {"email_hash": sent.hash, "email_verified": False, "email_expires_at": sent.expires_at}
        email_expiry, phone_expiry = sent.expires_at, doc.get("phone_expires_at")
    else:
        sent = await send_otp(phone_e164=f"+53{doc['phone']}")
        updates = {"phone_hash": sent.hash, "phone_verified": False, "phone_expires_at": sent.expires_at}
        email_expiry, phone_expiry = doc.get("email_expires_at"), sent.expires_at
    await get_customer_otp_challenges_collection().update_one({"_id": doc["_id"]}, {"$set": updates})
    doc.update(updates)
    await remember_pending_from_customer_challenge(doc)
    return CustomerOtpStartResponse(
        challenge_id=payload.challenge_id,
        email_expires_at=email_expiry,
        phone_expires_at=phone_expiry,
        message="Código reenviado.",
        otp_bypassed=settings.otp_verification_bypassed,
    )


async def confirm_customer_registration(payload: CustomerOtpConfirmRequest) -> CustomerLoginResponse:
    doc = await _get_registration_challenge(payload.challenge_id)
    challenges = get_customer_otp_challenges_collection()
    if not doc.get("email_verified"):
        await verify_otp(otp_hash=doc["email_hash"], code=payload.email_code)
        await challenges.update_one({"_id": doc["_id"]}, {"$set": {"email_verified": True}})
        doc["email_verified"] = True
        await remember_pending_from_customer_challenge(doc)
    if not doc.get("phone_verified"):
        await verify_otp(otp_hash=doc["phone_hash"], code=payload.phone_code)
        await challenges.update_one({"_id": doc["_id"]}, {"$set": {"phone_verified": True}})
        doc["phone_verified"] = True
        await remember_pending_from_customer_challenge(doc)
    customer = {
        "full_name": doc["full_name"],
        "email": doc["email"],
        "phone": doc["phone"],
        "identity_card": doc["identity_card"],
        "password_hash": doc["password_hash"],
        **stored_acceptance(doc),
        "profile_photo_url": None,
        "addresses": [],
        "favorite_product_ids": [],
        "favorites": [],
        "created_at": to_utc_naive(utc_now()),
        "updated_at": to_utc_naive(utc_now()),
        "section_updated_at": {"perfil": to_utc_naive(utc_now())},
    }
    try:
        result = await get_customers_collection().insert_one(customer)
    except Exception as exc:
        raise HTTPException(status_code=409, detail="El correo, teléfono o carnet ya pertenece a una cuenta.") from exc
    customer["_id"] = result.inserted_id
    await challenges.delete_one({"_id": doc["_id"]})
    await forget_pending_from_challenge("customer", doc)
    return CustomerLoginResponse(
        access_token=create_customer_token(customer_id=str(result.inserted_id), full_name=customer["full_name"]),
        customer=customer_public(customer),
    )


async def customer_login(payload: CustomerLoginRequest) -> CustomerLoginResponse:
    customer = await get_customers_collection().find_one({"phone": payload.phone})
    if not customer or not verify_password(payload.password, customer["password_hash"]):
        raise HTTPException(status_code=401, detail="Credenciales incorrectas.")
    return CustomerLoginResponse(
        access_token=create_customer_token(customer_id=str(customer["_id"]), full_name=customer["full_name"]),
        customer=customer_public(customer),
    )


async def _assert_customer_account_can_be_deleted(customer_id: str) -> None:
    pending = await get_orders_collection().count_documents(
        {"buyer_id": customer_id, "status": {"$in": ["pending_confirmation", "in_transit"]}}
    )
    if pending:
        raise HTTPException(
            status_code=400,
            detail="No puedes eliminar la cuenta mientras tengas pedidos pendientes de confirmación.",
        )

    open_disputes = await get_disputes_collection().count_documents(
        {"customer_id": customer_id, "status": "open"}
    )
    if open_disputes:
        raise HTTPException(
            status_code=400,
            detail="No puedes eliminar la cuenta mientras tengas disputas abiertas.",
        )

    open_qvapay = await get_orders_collection().count_documents(
        {
            "buyer_id": customer_id,
            "payment_method": "qvapay",
            "status": {"$nin": ["completed", "cancelled"]},
        }
    )
    if open_qvapay:
        raise HTTPException(
            status_code=400,
            detail="No puedes eliminar la cuenta mientras tengas pagos QvaPay en curso.",
        )


async def delete_customer_account(customer_id: str) -> dict[str, str]:
    await _assert_customer_account_can_be_deleted(customer_id)
    try:
        customer_oid = ObjectId(customer_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Cliente no encontrado.") from exc

    doc = await get_customers_collection().find_one({"_id": customer_oid})
    if not doc:
        raise HTTPException(status_code=404, detail="Cliente no encontrado.")

    photo_url = str(doc.get("profile_photo_url") or "").strip()
    email = str(doc.get("email") or "").strip().lower()
    phone = str(doc.get("phone") or "").strip()

    await get_customer_notifications_collection().delete_many({"customer_id": customer_oid})
    await get_customer_devices_collection().delete_many({"customer_id": customer_oid})
    await get_customer_contact_otp_challenges_collection().delete_many({"customer_id": customer_id})
    otp_filters = [{"customer_id": customer_id}]
    if email:
        otp_filters.append({"email": email})
    if phone:
        otp_filters.append({"phone": phone})
    await get_customer_otp_challenges_collection().delete_many({"$or": otp_filters})
    await get_customer_password_reset_challenges_collection().delete_many({"$or": otp_filters})

    await get_customers_collection().delete_one({"_id": customer_oid})
    if photo_url:
        await remove_image(photo_url)

    return {"id": customer_id, "message": "Cuenta eliminada."}


async def get_customer(customer_id: str):
    doc = await get_customers_collection().find_one({"_id": ObjectId(customer_id)})
    if not doc:
        raise HTTPException(status_code=401, detail="La cuenta de cliente ya no existe.")
    return customer_public(doc)


async def update_customer(customer_id: str, payload: dict[str, Any]):
    full_name = " ".join(str(payload.get("full_name") or "").split())
    if len(full_name) < 2 or len(full_name) > 120:
        raise HTTPException(status_code=422, detail="El nombre debe tener entre 2 y 120 caracteres.")
    from app.section_versions.customer import touch_customer
    await get_customers_collection().update_one({"_id": ObjectId(customer_id)}, {"$set": {"full_name": full_name}})
    await touch_customer(customer_id, "perfil")
    return await get_customer(customer_id)


async def start_customer_contact_change(*, customer_id: str, kind: str, value: str) -> CustomerContactOtpStartResponse:
    customer_oid = ObjectId(customer_id)
    customers = get_customers_collection()
    customer = await customers.find_one({"_id": customer_oid})
    if not customer:
        raise HTTPException(status_code=401, detail="La cuenta de cliente ya no existe.")
    if value == customer.get(kind):
        label = "correo" if kind == "email" else "teléfono"
        raise HTTPException(status_code=400, detail=f"Ese ya es tu {label}.")
    if await customers.find_one({kind: value, "_id": {"$ne": customer_oid}}):
        label = "correo" if kind == "email" else "teléfono"
        raise HTTPException(status_code=409, detail=f"Ese {label} ya está asociado a otra cuenta.")
    sent = await send_otp(email=value) if kind == "email" else await send_otp(phone_e164=f"+53{value}")
    collection = get_customer_contact_otp_challenges_collection()
    await collection.delete_many({"customer_id": customer_id, "kind": kind})
    now = to_utc_naive(utc_now())
    result = await collection.insert_one({
        "customer_id": customer_id,
        "kind": kind,
        kind: value,
        "otp_hash": sent.hash,
        "created_at": now,
        "expires_at": now + timedelta(seconds=OTP_EXPIRES_IN_SECONDS),
    })
    target = "nuevo correo" if kind == "email" else "nuevo número de teléfono"
    return CustomerContactOtpStartResponse(
        challenge_id=str(result.inserted_id),
        expires_at=sent.expires_at,
        message="Modo desarrollo: verificación OTP omitida." if settings.otp_verification_bypassed else f"Te enviamos un código al {target}.",
        otp_bypassed=settings.otp_verification_bypassed,
    )


async def confirm_customer_contact_change(payload: CustomerContactOtpConfirmRequest, customer_id: str):
    try:
        challenge_oid = ObjectId(payload.challenge_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="La verificación expiró. Vuelve a pedir el código.") from exc
    challenges = get_customer_contact_otp_challenges_collection()
    doc = await challenges.find_one({"_id": challenge_oid, "customer_id": customer_id})
    if not doc or to_utc_naive(doc["expires_at"]) <= to_utc_naive(utc_now()):
        if doc:
            await challenges.delete_one({"_id": challenge_oid})
        raise HTTPException(status_code=404, detail="La verificación expiró. Vuelve a pedir el código.")
    await verify_otp(otp_hash=doc.get("otp_hash") or "", code=payload.code)
    try:
        result = await get_customers_collection().update_one(
            {"_id": ObjectId(customer_id)},
            {"$set": {doc["kind"]: doc[doc["kind"]], "updated_at": to_utc_naive(utc_now())}},
        )
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Ese correo o teléfono ya está asociado a otra cuenta.") from exc
    if not result.matched_count:
        raise HTTPException(status_code=401, detail="La cuenta de cliente ya no existe.")
    await challenges.delete_one({"_id": challenge_oid})
    return await get_customer(customer_id)


async def update_customer_identity_card(payload: CustomerIdentityCardUpdateRequest, customer_id: str):
    customer_oid = ObjectId(customer_id)
    customers = get_customers_collection()
    if await customers.find_one({"identity_card": payload.identity_card, "_id": {"$ne": customer_oid}}):
        raise HTTPException(status_code=409, detail="Ese carnet ya está asociado a otra cuenta.")
    try:
        await customers.update_one(
            {"_id": customer_oid},
            {"$set": {"identity_card": payload.identity_card, "updated_at": to_utc_naive(utc_now())}},
        )
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Ese carnet ya está asociado a otra cuenta.") from exc
    return await get_customer(customer_id)


async def _get_password_reset_challenge(challenge_id: str) -> dict[str, Any]:
    try:
        challenge_oid = ObjectId(challenge_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="La verificación expiró. Solicita un código nuevo.") from exc
    collection = get_customer_password_reset_challenges_collection()
    doc = await collection.find_one({"_id": challenge_oid})
    if not doc or to_utc_naive(doc["expires_at"]) <= to_utc_naive(utc_now()):
        if doc:
            await collection.delete_one({"_id": challenge_oid})
        raise HTTPException(status_code=404, detail="La verificación expiró. Solicita un código nuevo.")
    return doc


async def start_customer_password_reset(payload: CustomerPasswordResetStartRequest) -> CustomerPasswordResetStartResponse:
    customer = await get_customers_collection().find_one({"phone": payload.phone})
    if not customer:
        raise HTTPException(status_code=404, detail="No encontramos una cuenta con ese teléfono.")
    sent = await send_otp(phone_e164=f"+53{payload.phone}")
    collection = get_customer_password_reset_challenges_collection()
    customer_id = str(customer["_id"])
    await collection.delete_many({"customer_id": customer_id})
    now = to_utc_naive(utc_now())
    result = await collection.insert_one({
        "customer_id": customer_id,
        "phone": payload.phone,
        "otp_hash": sent.hash,
        "verified": False,
        "created_at": now,
        "expires_at": now + timedelta(seconds=OTP_EXPIRES_IN_SECONDS),
    })
    return CustomerPasswordResetStartResponse(
        challenge_id=str(result.inserted_id),
        phone_hint=mask_customer_phone(payload.phone),
        expires_at=sent.expires_at,
        message="Modo desarrollo: verificación OTP omitida." if settings.otp_verification_bypassed else "Te enviamos un código por SMS al teléfono de tu cuenta.",
        otp_bypassed=settings.otp_verification_bypassed,
    )


async def resend_customer_password_reset(payload: CustomerPasswordResetResendRequest) -> CustomerPasswordResetStartResponse:
    doc = await _get_password_reset_challenge(payload.challenge_id)
    sent = await send_otp(phone_e164=f"+53{doc['phone']}")
    now = to_utc_naive(utc_now())
    await get_customer_password_reset_challenges_collection().update_one(
        {"_id": doc["_id"]},
        {"$set": {"otp_hash": sent.hash, "verified": False, "created_at": now, "expires_at": now + timedelta(seconds=OTP_EXPIRES_IN_SECONDS)}},
    )
    return CustomerPasswordResetStartResponse(
        challenge_id=payload.challenge_id,
        phone_hint=mask_customer_phone(doc["phone"]),
        expires_at=sent.expires_at,
        message="Te enviamos un nuevo código por SMS.",
        otp_bypassed=settings.otp_verification_bypassed,
    )


async def confirm_customer_password_reset(payload: CustomerPasswordResetConfirmRequest) -> CustomerPasswordResetConfirmResponse:
    doc = await _get_password_reset_challenge(payload.challenge_id)
    await verify_otp(otp_hash=doc.get("otp_hash") or "", code=payload.code)
    await get_customer_password_reset_challenges_collection().update_one({"_id": doc["_id"]}, {"$set": {"verified": True}})
    return CustomerPasswordResetConfirmResponse(
        challenge_id=payload.challenge_id,
        message="Identidad confirmada. Elige una nueva contraseña.",
    )


async def complete_customer_password_reset(payload: CustomerPasswordResetCompleteRequest) -> CustomerPasswordResetCompleteResponse:
    doc = await _get_password_reset_challenge(payload.challenge_id)
    if not doc.get("verified"):
        raise HTTPException(status_code=400, detail="Primero confirma el código SMS.")
    try:
        customer_oid = ObjectId(doc["customer_id"])
    except Exception as exc:
        raise HTTPException(status_code=404, detail="No encontramos una cuenta con ese teléfono.") from exc
    result = await get_customers_collection().update_one(
        {"_id": customer_oid},
        {"$set": {"password_hash": hash_password(payload.password), "updated_at": to_utc_naive(utc_now())}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="No encontramos una cuenta con ese teléfono.")
    await get_customer_password_reset_challenges_collection().delete_one({"_id": doc["_id"]})
    return CustomerPasswordResetCompleteResponse(message="Contraseña actualizada. Ya puedes iniciar sesión.")


async def upload_customer_photo(photo: UploadFile, customer_id: str):
    collection = get_customers_collection()
    doc = await collection.find_one({"_id": ObjectId(customer_id)})
    if not doc:
        raise HTTPException(status_code=401, detail="La cuenta de cliente ya no existe.")
    content, content_type = await read_image_upload(photo)
    image = await store_image(content, content_type, scope="profiles", owner_id=customer_id)
    await collection.update_one(
        {"_id": doc["_id"]},
        {"$set": {"profile_photo_url": image.url, "updated_at": to_utc_naive(utc_now())}},
    )
    if doc.get("profile_photo_url"):
        await remove_image(doc["profile_photo_url"])
    return await get_customer(customer_id)


async def add_customer_address(payload: CustomerAddressRequest, customer_id: str):
    from app.section_versions.customer import touch_customer
    address = {"id": str(uuid.uuid4()), **payload.model_dump()}
    await get_customers_collection().update_one({"_id": ObjectId(customer_id)}, {"$push": {"addresses": address}})
    await touch_customer(customer_id, "direcciones")
    return await get_customer(customer_id)


async def update_customer_address(address_id: str, payload: CustomerAddressRequest, customer_id: str):
    result = await get_customers_collection().update_one(
        {"_id": ObjectId(customer_id), "addresses.id": address_id},
        {"$set": {f"addresses.$.{field}": value for field, value in payload.model_dump().items()}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="No encontramos esa dirección guardada.")
    from app.section_versions.customer import touch_customer
    await touch_customer(customer_id, "direcciones")
    return await get_customer(customer_id)


async def delete_customer_address(address_id: str, customer_id: str):
    from app.section_versions.customer import touch_customer
    await get_customers_collection().update_one(
        {"_id": ObjectId(customer_id)}, {"$pull": {"addresses": {"id": address_id}}}
    )
    await touch_customer(customer_id, "direcciones")
    return await get_customer(customer_id)


async def add_customer_favorite(product_id: str, customer_id: str):
    try:
        product_oid = ObjectId(product_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Producto no encontrado.") from exc
    product = await get_catalog_products_collection().find_one({"_id": product_oid, "deleted_at": None})
    if product is None:
        raise HTTPException(status_code=404, detail="Producto no encontrado.")
    seller = None
    try:
        seller = await get_registrations_collection().find_one({"_id": ObjectId(str(product.get("seller_id")))} )
    except Exception:
        pass
    snapshot = {
        "id": str(product_oid),
        "name": product.get("name") or "Producto",
        "image_url": product.get("image_url") or "",
        "base_price": float(product.get("base_price") or 0),
        "base_currency": product.get("base_currency") or "CUP",
        "store": {
            "store_name": (seller or {}).get("store_name") or "Tienda",
            "store_slug": (seller or {}).get("store_slug") or "",
        },
    }
    from app.section_versions.customer import touch_customer
    await get_customers_collection().update_one(
        {"_id": ObjectId(customer_id)},
        {"$addToSet": {"favorite_product_ids": product_id, "favorites": snapshot}},
    )
    await touch_customer(customer_id, "favoritos")
    return await get_customer(customer_id)


async def remove_customer_favorite(product_id: str, customer_id: str):
    from app.section_versions.customer import touch_customer
    await get_customers_collection().update_one(
        {"_id": ObjectId(customer_id)},
        {"$pull": {"favorite_product_ids": product_id, "favorites": {"id": product_id}}},
    )
    await touch_customer(customer_id, "favoritos")
    return await get_customer(customer_id)


async def list_customer_orders(customer_id: str, *, offset: int = 0, limit: int = 10):
    page_size = max(1, min(limit, 50))
    safe_offset = max(0, offset)
    orders = get_orders_collection()
    query = {"buyer_id": customer_id}
    total = await orders.count_documents(query)
    docs = await orders.find(query).sort([("created_at", -1), ("_id", -1)]).skip(safe_offset).limit(page_size).to_list(length=page_size)
    from app.mensajeros.service import mark_started_orders_in_transit, route_started_order_ids
    transit_ids = await mark_started_orders_in_transit([doc["_id"] for doc in docs if doc.get("status") == "pending_confirmation"])
    started_routes = await route_started_order_ids([doc["_id"] for doc in docs])
    for doc in docs:
        if doc["_id"] in transit_ids:
            doc["status"] = "in_transit"
    attention = await orders.count_documents({
        "buyer_id": customer_id,
        "payment_method": "qvapay",
        "qvapay.evidence.status": {"$in": ["pending", "rejected"]},
    })
    processing = await orders.count_documents({
        "buyer_id": customer_id,
        "status": "pending_confirmation",
        "$nor": [
            {"payment_method": "qvapay", "qvapay.payment_status": "paid"},
            {"payment_method": "qvapay", "qvapay.evidence.status": {"$in": ["pending", "rejected"]}},
        ],
    })
    product_ids = set()
    for doc in docs:
        for item in doc.get("items") or []:
            try:
                product_ids.add(ObjectId(str(item.get("product_id") or "")))
            except Exception:
                continue
    products_by_id = {}
    if product_ids:
        products = await get_catalog_products_collection().find(
            {"_id": {"$in": list(product_ids)}, "deleted_at": None},
            {"image_url": 1, "images": 1, "image_public_id": 1, "deleted_at": 1},
        ).to_list(length=len(product_ids))
        products_by_id = {str(product["_id"]): product for product in products}

    from app.orders.service import apply_order_item_catalog_state

    def items_with_images(doc):
        items = []
        for item in doc.get("items") or []:
            item_data = dict(item)
            apply_order_item_catalog_state(
                item_data,
                products_by_id.get(str(item_data.get("product_id") or "")),
            )
            items.append(item_data)
        return items

    from app.database import get_mensajeria_asignaciones_collection, get_mensajeros_collection
    from app.utils.phone import to_e164
    fee_by_order = {}
    store_phone_by_id = {}
    messenger_phone_by_id = {}
    if docs:
        assignments = await get_mensajeria_asignaciones_collection().find(
            {"order_id": {"$in": [doc["_id"] for doc in docs]}, "status": {"$ne": "cancelled"}},
            {"order_id": 1, "fee_amount": 1, "fee_currency": 1, "mensajero_id": 1, "created_at": 1},
        ).sort("created_at", -1).to_list(length=500)
        for item in assignments:
            fee_by_order.setdefault(item["order_id"], item)
        seller_ids = []
        for doc in docs:
            try:
                seller_ids.append(ObjectId(str(doc.get("seller_id") or "")))
            except Exception:
                continue
        if seller_ids:
            sellers = await get_registrations_collection().find(
                {"_id": {"$in": seller_ids}},
                {"phone": 1},
            ).to_list(length=len(seller_ids))
            store_phone_by_id = {str(seller["_id"]): to_e164(seller.get("phone")) for seller in sellers}
        messenger_ids = list({item["mensajero_id"] for item in fee_by_order.values() if item.get("mensajero_id")})
        if messenger_ids:
            messengers = await get_mensajeros_collection().find(
                {"_id": {"$in": messenger_ids}},
                {"phone": 1},
            ).to_list(length=len(messenger_ids))
            messenger_phone_by_id = {messenger["_id"]: to_e164(messenger.get("phone")) for messenger in messengers}
    items = [
        {
            "id": str(doc["_id"]), "store_id": doc["seller_id"], "store_name": doc["store_name"],
            "status": doc["status"], "items": items_with_images(doc), "subtotals": doc.get("subtotals") or [],
            "delivery_requested": bool(doc.get("delivery_requested")), "delivery_price": doc.get("delivery_price"),
            "delivery_currency": doc.get("delivery_currency"),
            "courier_fee_amount": (fee_by_order.get(doc["_id"]) or {}).get("fee_amount"),
            "courier_fee_currency": (fee_by_order.get(doc["_id"]) or {}).get("fee_currency"),
            "store_phone": store_phone_by_id.get(str(doc.get("seller_id") or "")) or None,
            "messenger_phone": messenger_phone_by_id.get((fee_by_order.get(doc["_id"]) or {}).get("mensajero_id")) or None,
            "created_at": doc["created_at"],
            "updated_at": doc["updated_at"], "completed_at": doc.get("completed_at"),
            "payment_method": doc.get("payment_method") or "contact",
            "route_started": doc["_id"] in started_routes or doc.get("status") == "in_transit",
            "qvapay": _customer_order_qvapay_public(doc.get("qvapay")),
            "store_agreements": doc.get("store_agreements") if isinstance(doc.get("store_agreements"), dict) else None,
            "platform_terms": doc.get("platform_terms") if isinstance(doc.get("platform_terms"), dict) else None,
        }
        for doc in docs
    ]
    return {
        "items": items,
        "total": total,
        "offset": safe_offset,
        "limit": page_size,
        "has_more": safe_offset + len(items) < total,
        "has_attention": attention > 0,
        "has_processing": processing > 0,
        "pending_count": await orders.count_documents({
            "buyer_id": customer_id,
            "status": {"$in": ["pending_confirmation", "in_transit"]},
        }),
    }


def _evidence_delivered(order: dict[str, Any]) -> bool:
    qvapay = order.get("qvapay") if isinstance(order.get("qvapay"), dict) else {}
    evidence = qvapay.get("evidence") if isinstance(qvapay.get("evidence"), dict) else {}
    if evidence.get("sent_at") or evidence.get("status") in {"pending", "accepted", "rejected", "expired", "closed"}:
        return True
    history = qvapay.get("evidence_history")
    return isinstance(history, list) and bool(history)


async def _close_dispute_after_customer_cancel(order_id: ObjectId) -> None:
    now = to_utc_naive(utc_now())
    await get_disputes_collection().update_one(
        {"order_id": order_id, "status": "open"},
        {"$set": {
            "status": "resolved",
            "resolution": "customer_cancel",
            "winner": "buyer",
            "reason": "El cliente canceló el pedido antes de que comenzara la ruta.",
            "resolved_at": now,
            "updated_at": now,
        }},
    )


async def cancel_customer_order(customer_id: str, order_id: str) -> dict[str, Any]:
    try:
        order_oid = ObjectId(order_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.") from exc
    order = await get_orders_collection().find_one({"_id": order_oid, "buyer_id": str(customer_id)})
    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")
    if order.get("status") in {"completed", "cancelled", "in_transit"}:
        detail = "La ruta ya comenzó. Este pedido ya no se puede cancelar." if order.get("status") == "in_transit" else "Este pedido ya no se puede cancelar."
        raise HTTPException(status_code=409, detail=detail)

    from app.mensajeros.service import (
        couriers_assigned_before_start,
        notify_couriers_of_customer_cancel,
        release_order_assignments,
        route_started_order_ids,
    )

    if order_oid in await route_started_order_ids([order_oid]):
        raise HTTPException(status_code=409, detail="La ruta ya comenzó. Este pedido ya no se puede cancelar.")
    if _evidence_delivered(order):
        raise HTTPException(status_code=409, detail="La evidencia ya se entregó. Este pedido ya no se puede cancelar.")

    qvapay = order.get("qvapay") if isinstance(order.get("qvapay"), dict) else {}
    paid = order.get("payment_method") == "qvapay" and qvapay.get("payment_status") == "paid"
    refund_amount = None
    if paid:
        from app.payments.refunds import refund_charged_amount_for_customer_cancel

        refund_amount = await refund_charged_amount_for_customer_cancel(order)
    else:
        now = to_utc_naive(utc_now())
        updates: dict[str, Any] = {
            "status": "cancelled",
            "cancelled_at": now,
            "cancelled_by": "customer",
            "updated_at": now,
        }
        if order.get("payment_method") == "qvapay" and qvapay.get("payment_status") in {"not_invoiced", "awaiting_payment"}:
            updates["qvapay.payment_status"] = "cancelled"
        result = await get_orders_collection().update_one(
            {"_id": order_oid, "buyer_id": str(customer_id), "status": "pending_confirmation"},
            {"$set": updates},
        )
        if result.modified_count != 1:
            raise HTTPException(status_code=409, detail="Este pedido ya no se puede cancelar.")

    waiting_couriers = await couriers_assigned_before_start(order_oid)
    await release_order_assignments([order_oid], status="cancelled")
    await notify_couriers_of_customer_cancel(order_oid, waiting_couriers)
    await _close_dispute_after_customer_cancel(order_oid)

    order_code = str(order_oid)[-6:].upper()
    from app.payments.service import _notify_customer, _notify_seller

    if refund_amount is not None:
        amount_label = f"{refund_amount:.2f}"
        await _notify_customer(
            customer_id,
            str(order_oid),
            "Pedido cancelado",
            f"Cancelamos el pedido #{order_code} y devolvimos {amount_label} USD a tu QvaPay.",
            "order_cancelled",
            sms=False,
        )
        await _notify_seller(
            order.get("seller_id"),
            str(order_oid),
            "El cliente canceló el pedido",
            f"El cliente canceló el pedido #{order_code}. Se devolvió el pago completo.",
            "order_cancelled",
        )
    else:
        await _notify_customer(
            customer_id,
            str(order_oid),
            "Pedido cancelado",
            f"Cancelamos el pedido #{order_code}.",
            "order_cancelled",
            sms=False,
        )
        await _notify_seller(
            order.get("seller_id"),
            str(order_oid),
            "El cliente canceló el pedido",
            f"El cliente canceló el pedido #{order_code}.",
            "order_cancelled",
        )
    from app.live.hub import publish_seller_data_update
    await publish_seller_data_update(str(order.get("seller_id") or ""), "orders", "products")
    return {
        "cancelled": True,
        "refunded": refund_amount is not None,
        "refund_amount_usd": refund_amount,
    }


def _customer_order_qvapay_public(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    return {
        "request_status": value.get("request_status"),
        "payment_status": value.get("payment_status"),
        "invoice_url": value.get("invoice_url"),
        "invoice_amount_usd": value.get("invoice_amount_usd"),
        "products_amount_usd": value.get("products_amount_usd"),
        "delivery_amount_usd": value.get("delivery_amount_usd"),
        "fee_usd": value.get("fee_usd"),
        "evidence": value.get("evidence"),
        "evidence_history": value.get("evidence_history") if isinstance(value.get("evidence_history"), list) else [],
        "buyer_support_reported": bool(value.get("buyer_support_reported")),
        "seller_support_reported": bool(value.get("seller_support_reported")),
        "dispute_winner": value.get("dispute_winner") if value.get("dispute_winner") in {"buyer", "seller"} else None,
        "release_status": value.get("release_status"),
    }


async def list_store_customers(
    seller_id: str,
    *,
    offset: int = 0,
    limit: int = 20,
    orders_limit: int = 10,
    customer_id: str | None = None,
    orders_offset: int = 0,
    search: str = "",
    location: str = "",
    currency: str = "",
    date_from: date | None = None,
    date_to: date | None = None,
    products: list[str] | None = None,
):
    from app.subscriptions.plugins import require_plugin

    seller = await get_registrations_collection().find_one({"_id": ObjectId(seller_id)})
    require_plugin(seller, "customers")
    orders = await get_orders_collection().find(
        {"seller_id": seller_id, "buyer_id": {"$exists": True}}
    ).sort([("created_at", -1), ("_id", -1)]).to_list(length=None)
    summaries: dict[str, dict[str, Any]] = {}
    for order in orders:
        buyer_id = str(order.get("buyer_id") or "")
        if not buyer_id:
            continue
        summary = summaries.setdefault(buyer_id, {
            "id": buyer_id,
            "full_name": order.get("buyer_name") or "Cliente",
            "email": order.get("buyer_email") or "",
            "phone": order.get("buyer_phone") or "",
            "orders_count": 0,
            "last_order_at": order.get("created_at"),
            "orders": [],
        })
        summary["orders_count"] += 1
        summary["orders"].append({
            "id": str(order["_id"]),
            "status": order["status"],
            "created_at": order["created_at"],
            "subtotals": order.get("subtotals") or [],
            "payment_currency": order.get("payment_currency"),
            "buyer_zone": order.get("buyer_zone"),
            "products": [item.get("name") for item in order.get("items") or [] if item.get("name")],
        })

    all_customers = list(summaries.values())
    product_options = sorted({product for customer in all_customers for order in customer["orders"] for product in order["products"]}, key=str.casefold)
    currency_options = sorted({
        code for customer in all_customers for order in customer["orders"]
        for code in ([order.get("payment_currency")] + [item.get("currency") for item in order["subtotals"]]) if code
    })
    location_options = {}
    for customer in all_customers:
        for order in customer["orders"]:
            zone = order.get("buyer_zone") or {}
            province = str(zone.get("province_name") or "").strip()
            municipality = str(zone.get("municipality_name") or "").strip()
            if province or municipality:
                key = f"{zone.get('province_id') or province}|{zone.get('municipality_id') or municipality}"
                location_options[key] = ", ".join(part for part in (municipality, province) if part)

    selected_products = {value.strip().casefold() for value in (products or []) if value.strip()}
    query_text = search.strip().casefold()
    filtered_customers = []
    for customer in all_customers:
        matching_orders = customer["orders"]
        if date_from or date_to:
            def order_is_in_date_range(order):
                created_at = order.get("created_at")
                if isinstance(created_at, datetime):
                    aware_created_at = created_at.replace(tzinfo=timezone.utc) if created_at.tzinfo is None else created_at
                    order_date = aware_created_at.astimezone(STORE_TIMEZONE).date()
                elif isinstance(created_at, date):
                    order_date = created_at
                else:
                    try:
                        order_date = date.fromisoformat(str(created_at)[:10])
                    except (TypeError, ValueError):
                        return False
                return (date_from is None or order_date >= date_from) and (date_to is None or order_date <= date_to)

            matching_orders = [order for order in matching_orders if order_is_in_date_range(order)]
        if selected_products:
            matching_orders = [order for order in matching_orders if selected_products.intersection(product.casefold() for product in order["products"])]
        if location:
            matching_orders = [order for order in matching_orders if store_customer_order_location(order) == location]
        if currency:
            matching_orders = [order for order in matching_orders if currency == (order.get("payment_currency") or "") or any(item.get("currency") == currency for item in order["subtotals"])]
        if query_text:
            searchable = " ".join([
                customer["full_name"], customer["email"], customer["phone"],
                *[str(order["id"])[-6:] for order in matching_orders],
                *[product for order in matching_orders for product in order["products"]],
            ]).casefold()
            if query_text not in searchable:
                continue
        if not matching_orders:
            continue
        customer_copy = {**customer, "orders": matching_orders}
        if customer_id and customer["id"] == customer_id:
            customer_copy["orders"] = matching_orders[orders_offset:orders_offset + orders_limit]
            customer_copy["orders_offset"] = orders_offset
            customer_copy["orders_has_more"] = orders_offset + len(customer_copy["orders"]) < len(matching_orders)
            return {"customer": customer_copy}
        filtered_customers.append(customer_copy)

    total = len(filtered_customers)
    page = filtered_customers[offset:offset + limit]
    for customer in page:
        all_orders = customer["orders"]
        customer["orders"] = all_orders[:orders_limit]
        customer["orders_offset"] = 0
        customer["orders_has_more"] = len(all_orders) > orders_limit
    return {
        "items": page,
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(page) < total,
        "product_options": product_options,
        "currency_options": currency_options,
        "location_options": [
            {"value": key, "label": value}
            for key, value in sorted(location_options.items(), key=lambda item: item[1].casefold())
        ],
    }


async def suggest_store_customers(seller_id: str, query: str, *, limit: int = 8) -> dict[str, Any]:
    normalized = query.strip()
    if len(normalized) < 2:
        return {"items": []}
    text_filter = _search_text_filter(normalized)
    if not text_filter:
        return {"items": []}
    name_match = text_filter["$or"][0]["name"]
    buyer_ids = await get_orders_collection().distinct(
        "buyer_id",
        {"seller_id": seller_id, "buyer_id": {"$exists": True, "$nin": [None, ""]}},
    )
    customer_ids: list[ObjectId] = []
    for raw in buyer_ids:
        try:
            customer_ids.append(ObjectId(str(raw)))
        except Exception:
            continue
    if not customer_ids:
        return {"items": []}
    docs = await get_customers_collection().find(
        {"_id": {"$in": customer_ids}, "full_name": name_match},
        {"full_name": 1, "phone": 1, "email": 1},
    ).limit(max(1, min(limit, 20))).to_list(length=max(1, min(limit, 20)))
    return {
        "items": [
            {
                "id": str(doc["_id"]),
                "full_name": doc.get("full_name") or "Cliente",
                "phone": doc.get("phone") or "",
                "email": doc.get("email") or "",
            }
            for doc in docs
        ],
    }


async def send_store_customer_notice(seller_id: str, payload: StoreCustomerNoticeRequest) -> dict[str, int]:
    try:
        seller_oid = ObjectId(seller_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Tienda no encontrada.") from exc
    seller = await get_registrations_collection().find_one({"_id": seller_oid})
    if not seller:
        raise HTTPException(status_code=404, detail="Tienda no encontrada.")
    from app.subscriptions.plugins import require_plugin

    require_plugin(seller, "customer_notices")

    buyer_ids = await get_orders_collection().distinct(
        "buyer_id",
        {"seller_id": seller_id, "buyer_id": {"$exists": True, "$nin": [None, ""]}},
    )
    allowed: dict[str, ObjectId] = {}
    for raw in buyer_ids:
        try:
            oid = ObjectId(str(raw))
        except Exception:
            continue
        allowed[str(oid)] = oid
    if payload.all_customers:
        target_ids = list(allowed)
    else:
        unknown = [item for item in payload.customer_ids if item not in allowed]
        if unknown:
            raise HTTPException(status_code=400, detail="Solo puedes avisar a clientes que han pedido en tu tienda.")
        target_ids = list(payload.customer_ids)
    if not target_ids:
        raise HTTPException(status_code=400, detail="No hay clientes para recibir el aviso.")

    customers = await get_customers_collection().find(
        {"_id": {"$in": [allowed[item] for item in target_ids]}},
        {"_id": 1, "phone": 1},
    ).to_list(length=None)
    if not customers:
        raise HTTPException(status_code=400, detail="No hay clientes para recibir el aviso.")

    sms_sent = 0
    if payload.send_sms:
        sms_needed = await store_sms_service.count_sms_recipients(customers)
        if sms_needed < 1:
            raise HTTPException(
                status_code=400,
                detail="Ningún cliente seleccionado tiene un teléfono móvil cubano válido para SMS.",
            )
        credits = int(seller.get("customer_notice_sms_credits") or 0)
        if credits < sms_needed:
            raise HTTPException(
                status_code=402,
                detail=f"Necesitas {sms_needed} SMS y tienes {credits}. Compra más SMS en la pestaña Avisos.",
            )
        claimed = await get_registrations_collection().find_one_and_update(
            {"_id": seller_oid, "customer_notice_sms_credits": {"$gte": sms_needed}},
            {"$inc": {"customer_notice_sms_credits": -sms_needed}},
        )
        if not claimed:
            raise HTTPException(status_code=409, detail="No hay SMS suficientes. Actualiza la página e inténtalo de nuevo.")

    store_name = str(seller.get("store_name") or "Tu tienda").strip() or "Tu tienda"
    store_logo = seller.get("profile_photo_url") or None
    created_at = to_utc_naive(utc_now())
    batch_id = ObjectId()
    documents = [
        {
            "_id": ObjectId(),
            "customer_id": customer["_id"],
            "order_id": None,
            "title": payload.title,
            "content": payload.content,
            "kind": "store",
            "seller_id": seller_id,
            "batch_id": batch_id,
            "all_customers": bool(payload.all_customers),
            "store_name": store_name,
            "store_logo": store_logo,
            "images": [],
            "created_at": created_at,
            "read_at": None,
        }
        for customer in customers
    ]
    await get_customer_notifications_collection().insert_many(documents)
    from app.live.hub import publish_customer_notification
    for document in documents:
        await publish_customer_notification(
            str(document["customer_id"]),
            {
                "id": str(document["_id"]),
                "order_id": None,
                "title": payload.title,
                "content": payload.content,
                "kind": "store",
                "store_name": store_name,
                "store_logo": store_logo,
                "from_admin": False,
                "images": [],
                "created_at": created_at,
                "read_at": None,
            },
        )

    if payload.send_sms:
        phones_by_customer = {
            str(customer["_id"]): store_sms_service._phone_e164_cuba(customer.get("phone"))
            for customer in customers
        }
        sms_body = store_sms_service.build_store_notice_sms_body(
            store_name=store_name,
            title=payload.title,
            content=payload.content,
        )
        seen_phones: set[str] = set()
        for index, customer in enumerate(customers):
            phone = phones_by_customer.get(str(customer["_id"]))
            if not phone or phone in seen_phones:
                continue
            seen_phones.add(phone)
            if index:
                await asyncio.sleep(0.7)
            try:
                sent = await send_custom_sms(phone_e164=phone, message=sms_body)
                if isinstance(sent, dict) and sent.get("skipped"):
                    continue
                sms_sent += 1
            except Exception:
                continue
        refund = max(0, sms_needed - sms_sent)
        if refund:
            await get_registrations_collection().update_one(
                {"_id": seller_oid},
                {"$inc": {"customer_notice_sms_credits": refund}},
            )

    remaining = None
    if payload.send_sms:
        refreshed = await get_registrations_collection().find_one(
            {"_id": seller_oid},
            {"customer_notice_sms_credits": 1},
        )
        remaining = int((refreshed or {}).get("customer_notice_sms_credits") or 0)

    return {
        "sent_count": len(documents),
        "sms_sent": sms_sent,
        "sms_credits_remaining": remaining,
    }


async def list_store_customer_notices(
    seller_id: str,
    *,
    offset: int = 0,
    limit: int = 10,
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, Any]:
    try:
        seller_oid = ObjectId(seller_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Tienda no encontrada.") from exc
    seller = await get_registrations_collection().find_one({"_id": seller_oid}, {"store_name": 1})
    if not seller:
        raise HTTPException(status_code=404, detail="Tienda no encontrada.")
    store_name = str(seller.get("store_name") or "").strip()
    page_size = max(1, min(limit, 50))
    safe_offset = max(0, offset)
    match: dict[str, Any] = {
        "kind": "store",
        "$or": [
            {"seller_id": seller_id},
            {"seller_id": {"$exists": False}, "store_name": store_name},
        ],
    }
    created_bounds = created_at_bounds(date_from, date_to)
    if created_bounds:
        match["created_at"] = created_bounds
    grouped = await get_customer_notifications_collection().aggregate([
        {"$match": match},
        {"$group": {
            "_id": {
                "batch_id": "$batch_id",
                "created_at": "$created_at",
                "title": "$title",
                "content": "$content",
            },
            "created_at": {"$first": "$created_at"},
            "title": {"$first": "$title"},
            "content": {"$first": "$content"},
            "all_customers": {"$max": "$all_customers"},
            "customer_ids": {"$addToSet": "$customer_id"},
            "read_count": {"$sum": {"$cond": [{"$ifNull": ["$read_at", False]}, 1, 0]}},
        }},
        {"$sort": {"created_at": -1}},
        {"$facet": {
            "items": [{"$skip": safe_offset}, {"$limit": page_size}],
            "meta": [{"$count": "total"}],
        }},
    ]).to_list(length=1)
    page = grouped[0] if grouped else {"items": [], "meta": []}
    groups = page.get("items") or []
    total = int((page.get("meta") or [{}])[0].get("total") or 0)
    preview_ids: list[ObjectId] = []
    for group in groups:
        if group.get("all_customers"):
            continue
        for customer_id in (group.get("customer_ids") or [])[:8]:
            if isinstance(customer_id, ObjectId):
                preview_ids.append(customer_id)
    names: dict[str, str] = {}
    if preview_ids:
        customers = await get_customers_collection().find(
            {"_id": {"$in": preview_ids}},
            {"full_name": 1},
        ).to_list(length=len(preview_ids))
        names = {str(doc["_id"]): str(doc.get("full_name") or "Cliente") for doc in customers}
    items = []
    for group in groups:
        key = group.get("_id") or {}
        batch_id = key.get("batch_id")
        created_at = group.get("created_at")
        customer_ids = [item for item in (group.get("customer_ids") or []) if item is not None]
        recipients = [
            {"id": str(customer_id), "full_name": names.get(str(customer_id), "Cliente")}
            for customer_id in customer_ids[:8]
            if not group.get("all_customers")
        ]
        items.append({
            "id": str(batch_id) if batch_id else f"{created_at.isoformat() if hasattr(created_at, 'isoformat') else created_at}|{group.get('title') or ''}",
            "title": group.get("title") or "",
            "content": group.get("content") or "",
            "created_at": created_at,
            "all_customers": bool(group.get("all_customers")),
            "recipient_count": len(customer_ids),
            "read_count": int(group.get("read_count") or 0),
            "recipients": recipients,
        })
    return {
        "items": items,
        "total": total,
        "offset": safe_offset,
        "limit": page_size,
        "has_more": safe_offset + len(items) < total,
    }
