import re
from typing import Any

from fastapi import HTTPException, status

from app.config import settings
from app.database import get_registrations_collection
from app.auth.schemas import SubscriptionExpiredPublic
from app.auth.utils import verify_password
from app.admin.service import get_renewal_contact_phone
from app.auth.registrations import mark_registration_expired_if_needed
from app.subscriptions.service import is_subscription_active, subscription_expired_detail
from app.payments import subscription_service



async def _subscription_expired_public(doc: dict[str, Any]) -> SubscriptionExpiredPublic:
    detail = subscription_expired_detail(doc)
    detail["renewal_contact_phone"] = await get_renewal_contact_phone()
    return SubscriptionExpiredPublic(**detail)


async def login_seller(
    *,
    method: str,
    password: str,
    phone: str | None = None,
    store_name: str | None = None,
) -> dict[str, Any] | SubscriptionExpiredPublic:
    collection = get_registrations_collection()

    if method == "phone":
        doc = await collection.find_one({"phone": phone, "deleted_at": None})
    else:
        doc = await collection.find_one(
            {
                "store_name": {"$regex": f"^{re.escape(store_name or '')}$", "$options": "i"},
                "deleted_at": None,
            }
        )

    if doc is None or not verify_password(password, doc["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales incorrectas.",
        )

    if doc["status"] == "pending":
        if doc.get("owner_portal_enabled"):
            return doc
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Tu solicitud está en revisión. Te notificaremos cuando "
                "verifiquemos tu pago."
            ),
        )

    if doc["status"] == "rejected":
        reason = doc.get("rejection_reason") or "No pudimos confirmar tu pago."
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Solicitud rechazada: {reason}",
        )

    if doc["status"] == "expired":
        return doc

    if doc["status"] != "approved":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tu cuenta no está activa.",
        )

    if not is_subscription_active(doc):
        await mark_registration_expired_if_needed(doc)
        refreshed = await collection.find_one({"_id": doc["_id"]})
        return refreshed or doc

    return doc


async def authenticate_seller(
    *,
    method: str,
    password: str,
    phone: str | None = None,
    store_name: str | None = None,
) -> dict[str, Any]:
    result = await login_seller(
        method=method,
        password=password,
        phone=phone,
        store_name=store_name,
    )
    return result


from datetime import timedelta

from bson import ObjectId
from fastapi import HTTPException, status

from app.admin.pending_confirmations import (
    forget_pending_from_challenge,
    remember_pending_from_seller_challenge,
)
from app.database import get_registration_otp_challenges_collection
from app.auth.utils import (
    create_seller_token,
    hash_password,
)
from app.notifications.otp_manager import (
    OTP_EXPIRES_IN_SECONDS,
    send_otp,
    verify_otp,
)
from app.auth.schemas import (
    RegisterPaymentCompleteRequest,
    RegisterOtpConfirmResponse,
    RegisterOtpStartResponse,
    RegisterRequest,
)
from app.platform_terms import acceptance_record, stored_acceptance
from app.auth.registrations import (
    assert_contact_available,
    create_registration,
    phone_e164,
    TRIAL_DAYS,
)
from app.utils.datetime import to_utc_naive, utc_now

CHALLENGE_TTL_SECONDS = OTP_EXPIRES_IN_SECONDS


def _challenge_object_id(challenge_id: str) -> ObjectId:
    try:
        return ObjectId(challenge_id)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="La verificación expiró. Vuelve a enviar tus datos.",
        ) from exc


async def ensure_registration_otp_indexes() -> None:
    collection = get_registration_otp_challenges_collection()
    await collection.create_index("expires_at", expireAfterSeconds=0)
    await collection.create_index("email")
    await collection.create_index("phone")
    from app.notifications.otp_manager import ensure_sms_cooldown_indexes

    await ensure_sms_cooldown_indexes()


async def _get_challenge(challenge_id: str) -> dict:
    collection = get_registration_otp_challenges_collection()
    doc = await collection.find_one({"_id": _challenge_object_id(challenge_id)})
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="La verificación expiró. Vuelve a enviar tus datos.",
        )
    expires_at = doc.get("expires_at")
    if expires_at and to_utc_naive(expires_at) <= to_utc_naive(utc_now()):
        await collection.delete_one({"_id": doc["_id"]})
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="La verificación expiró. Vuelve a enviar tus datos.",
        )
    return doc


EXISTING_OTP_MESSAGE = "Ya existen códigos para este correo y este número."


def _otp_still_open(doc: dict) -> bool:
    if doc.get("payment_pending"):
        return False
    if doc.get("email_verified") and doc.get("phone_verified"):
        return False
    now = to_utc_naive(utc_now())
    expires_at = doc.get("expires_at")
    return bool(expires_at) and to_utc_naive(expires_at) > now


async def _open_pair_challenge(collection, email: str, phone: str) -> dict | None:
    return await _open_channel_challenge(collection, email=email, phone=phone)


async def _open_channel_challenge(
    collection,
    *,
    email: str | None = None,
    phone: str | None = None,
) -> dict | None:
    query: dict = {}
    if email is not None:
        query["email"] = email
    if phone is not None:
        query["phone"] = phone
    if not query:
        return None
    cursor = collection.find(query).sort("created_at", -1).limit(5)
    async for doc in cursor:
        if _otp_still_open(doc):
            return doc
    return None


async def start_registration_otp(payload: RegisterRequest) -> RegisterOtpStartResponse:
    now = to_utc_naive(utc_now())
    accepted = acceptance_record(payload.accepted_terms, now)
    custom_purchase = None
    if payload.kind == "custom":
        if not payload.qvapay_purchase_id:
            raise HTTPException(status_code=400, detail="Confirma el pago del plan personalizado antes de continuar.")
        custom_purchase = await subscription_service.load_open_custom_purchase(payload.qvapay_purchase_id)
    if payload.kind == "account":
        if not payload.qvapay_purchase_id:
            raise HTTPException(status_code=400, detail="Debes pagar el plan QvaPay antes de crear la tienda.")
        await subscription_service.validate_initial_subscription_checkout(
            purchase_id=payload.qvapay_purchase_id,
            plan_tier=payload.plan_tier,
            billing_period=payload.billing_period,
        )
    await assert_contact_available(
        phone=payload.phone,
        email=payload.email,
        store_name=payload.store_name,
    )
    collection = get_registration_otp_challenges_collection()
    existing = await _open_pair_challenge(collection, payload.email, payload.phone)
    if existing:
        await collection.update_one(
            {"_id": existing["_id"]},
            {"$set": {
                "kind": payload.kind,
                "transfer_id": (custom_purchase or {}).get("transfer_id") or payload.transfer_id,
                **accepted,
                "store_name": payload.store_name,
                "password_hash": hash_password(payload.password),
                "billing_period": (custom_purchase or {}).get("billing_period") or payload.billing_period,
                "plan_tier": "custom" if custom_purchase else payload.plan_tier,
                "plan_plugins": (custom_purchase or {}).get("plan_plugins") or {},
                "discount_code": payload.discount_code,
                "qvapay_purchase_id": payload.qvapay_purchase_id,
                "custom_payment_method": (custom_purchase or {}).get("payment_method"),
                **({"device_id": payload.device_id} if payload.device_id else {}),
            }},
        )
        existing["store_name"] = payload.store_name
        if payload.device_id:
            existing["device_id"] = payload.device_id
        await remember_pending_from_seller_challenge(existing)
        return RegisterOtpStartResponse(
            challenge_id=str(existing["_id"]),
            email_expires_at=existing.get("email_expires_at"),
            phone_expires_at=existing.get("phone_expires_at"),
            message=EXISTING_OTP_MESSAGE,
            otp_bypassed=False,
            codes_already_sent=True,
        )
    same_phone = await _open_channel_challenge(collection, phone=payload.phone)
    same_email = await _open_channel_challenge(collection, email=payload.email)
    if same_phone and same_phone.get("phone_hash"):
        phone_hash = same_phone["phone_hash"]
        phone_expires_at = same_phone.get("phone_expires_at")
        phone_verified = bool(same_phone.get("phone_verified"))
    else:
        phone_result = await send_otp(phone_e164=phone_e164(payload.phone))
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
        "kind": payload.kind,
        "transfer_id": payload.transfer_id,
        **accepted,
        "store_name": payload.store_name,
        "email": payload.email,
        "phone": payload.phone,
        "password_hash": hash_password(payload.password),
        "billing_period": payload.billing_period,
        "plan_tier": "custom" if custom_purchase else payload.plan_tier,
        "plan_plugins": (custom_purchase or {}).get("plan_plugins") or {},
        "billing_period": (custom_purchase or {}).get("billing_period") or payload.billing_period,
        "discount_code": payload.discount_code,
        "qvapay_purchase_id": payload.qvapay_purchase_id,
        "custom_payment_method": (custom_purchase or {}).get("payment_method"),
        "transfer_id": (custom_purchase or {}).get("transfer_id") or payload.transfer_id,
        "email_hash": email_hash,
        "phone_hash": phone_hash,
        "email_verified": email_verified,
        "phone_verified": phone_verified,
        "email_expires_at": email_expires_at,
        "phone_expires_at": phone_expires_at,
        "created_at": now,
        "expires_at": now + timedelta(seconds=CHALLENGE_TTL_SECONDS),
        **({"device_id": payload.device_id} if payload.device_id else {}),
    }
    result = await collection.insert_one(document)
    document["_id"] = result.inserted_id
    await remember_pending_from_seller_challenge(document)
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
        message = EXISTING_OTP_MESSAGE
    return RegisterOtpStartResponse(
        challenge_id=str(result.inserted_id),
        email_expires_at=email_expires_at,
        phone_expires_at=phone_expires_at,
        message=message,
        otp_bypassed=settings.otp_verification_bypassed,
        codes_already_sent=not sent_email and not sent_phone,
    )


async def resend_registration_otp(*, challenge_id: str, channel: str) -> RegisterOtpStartResponse:
    doc = await _get_challenge(challenge_id)
    collection = get_registration_otp_challenges_collection()
    updates: dict = {}
    email_expires_at = doc.get("email_expires_at")
    phone_expires_at = doc.get("phone_expires_at")

    if channel == "email":
        sent = await send_otp(email=doc["email"])
        updates = {
            "email_hash": sent.hash,
            "email_verified": False,
            "email_expires_at": sent.expires_at,
        }
        email_expires_at = sent.expires_at
    elif channel == "phone":
        sent = await send_otp(phone_e164=phone_e164(doc["phone"]))
        updates = {
            "phone_hash": sent.hash,
            "phone_verified": False,
            "phone_expires_at": sent.expires_at,
        }
        phone_expires_at = sent.expires_at
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Indica si quieres reenviar el código de correo o de teléfono.",
        )

    await collection.update_one({"_id": doc["_id"]}, {"$set": updates})
    doc.update(updates)
    await remember_pending_from_seller_challenge(doc)
    return RegisterOtpStartResponse(
        challenge_id=challenge_id,
        email_expires_at=email_expires_at,
        phone_expires_at=phone_expires_at,
        message="Código reenviado.",
        otp_bypassed=settings.otp_verification_bypassed,
    )


async def confirm_registration_otp(
    *,
    challenge_id: str,
    email_code: str,
    phone_code: str,
) -> RegisterOtpConfirmResponse:
    doc = await _get_challenge(challenge_id)
    collection = get_registration_otp_challenges_collection()

    if not doc.get("email_verified"):
        await verify_otp(otp_hash=doc.get("email_hash") or "", code=email_code)
        await collection.update_one({"_id": doc["_id"]}, {"$set": {"email_verified": True}})
        doc["email_verified"] = True
        await remember_pending_from_seller_challenge(doc)
    if not doc.get("phone_verified"):
        await verify_otp(otp_hash=doc.get("phone_hash") or "", code=phone_code)
        await collection.update_one({"_id": doc["_id"]}, {"$set": {"phone_verified": True}})
        doc["phone_verified"] = True
        await remember_pending_from_seller_challenge(doc)

    if doc.get("kind") == "paid":
        await collection.update_one(
            {"_id": doc["_id"]},
            {"$set": {"payment_pending": True, "expires_at": to_utc_naive(utc_now()) + timedelta(days=7)}},
        )
        doc["payment_pending"] = True
        doc["email_verified"] = True
        doc["phone_verified"] = True
        await remember_pending_from_seller_challenge(doc)
        return RegisterOtpConfirmResponse(
            id=challenge_id,
            status="pending",
            kind="paid",
            message="Tus datos están verificados. Ahora completa el pago del plan.",
        )

    is_trial = doc.get("kind") == "trial"
    is_account = doc.get("kind") == "account" or (
        doc.get("kind") == "custom" and doc.get("custom_payment_method") == "qvapay"
    )
    is_custom = doc.get("kind") == "custom"
    acceptance = stored_acceptance(doc)
    registration = await create_registration(
        transfer_id=doc.get("transfer_id"),
        store_name=doc["store_name"],
        phone=doc["phone"],
        email=doc["email"],
        password_hash=doc["password_hash"],
        billing_period=doc.get("billing_period") or "monthly",
        plan_tier=doc.get("plan_tier") or "standard",
        discount_code=doc.get("discount_code"),
        is_trial=is_trial,
        is_account=is_account,
        terms_accepted_at=acceptance["terms_accepted_at"],
        terms_version=acceptance["terms_version"],
        plan_plugins=doc.get("plan_plugins") if is_custom else None,
    )
    if is_account:
        await subscription_service.attach_paid_subscription_checkout(
            seller_id=registration.id,
            purchase_id=doc["qvapay_purchase_id"],
            store_name=registration.store_name,
        )
    await collection.delete_one({"_id": doc["_id"]})
    await forget_pending_from_challenge("seller", doc)

    access_token = None
    if is_trial or is_account or registration.status == "pending":
        access_token = create_seller_token(
            seller_id=registration.id,
            store_name=registration.store_name,
        )
        if is_trial:
            message = f"Tu prueba de {TRIAL_DAYS} días ya está activa. Puedes entrar a tu tienda."
        elif is_account:
            message = "Tu perfil de tienda está creado. Puedes completarlo y elegir un plan desde tu cuenta."
        else:
            message = "Recibimos tu pago CUP y está en verificación. Puedes entrar y completar tu tienda; el catálogo se activará cuando se apruebe el pago."
    else:
        message = "Solicitud recibida. Te notificaremos cuando verifiquemos tu pago."

    return RegisterOtpConfirmResponse(
        id=registration.id,
        status=registration.status,
        kind="trial" if is_trial else "custom" if is_custom else "account" if is_account else "paid",
        message=message,
        access_token=access_token,
    )


async def complete_registration_payment(
    payload: RegisterPaymentCompleteRequest,
) -> RegisterOtpConfirmResponse:
    challenge_id = payload.challenge_id
    collection = get_registration_otp_challenges_collection()
    doc = await _get_challenge(challenge_id)
    if doc.get("kind") != "paid" or not doc.get("payment_pending"):
        raise HTTPException(status_code=409, detail="Verifica tus datos antes de completar el pago.")

    is_qvapay = payload.payment_method == "qvapay"
    if is_qvapay:
        if not payload.qvapay_purchase_id:
            raise HTTPException(status_code=400, detail="No encontramos la factura QvaPay.")
        await subscription_service.validate_initial_subscription_checkout(
            purchase_id=payload.qvapay_purchase_id,
            plan_tier=doc["plan_tier"],
            billing_period=doc["billing_period"],
        )
    elif not payload.transfer_id:
        raise HTTPException(status_code=400, detail="El ID de la transferencia es obligatorio.")

    acceptance = stored_acceptance(doc)
    registration = await create_registration(
        transfer_id=payload.transfer_id,
        store_name=doc["store_name"],
        phone=doc["phone"],
        email=doc["email"],
        password_hash=doc["password_hash"],
        billing_period=doc["billing_period"],
        plan_tier=doc["plan_tier"],
        discount_code=doc.get("discount_code"),
        is_account=is_qvapay,
        terms_accepted_at=acceptance["terms_accepted_at"],
        terms_version=acceptance["terms_version"],
    )
    if is_qvapay:
        await subscription_service.attach_paid_subscription_checkout(
            seller_id=registration.id,
            purchase_id=payload.qvapay_purchase_id,
            store_name=registration.store_name,
        )
    await collection.delete_one({"_id": doc["_id"]})
    await forget_pending_from_challenge("seller", doc)
    token = create_seller_token(seller_id=registration.id, store_name=registration.store_name)
    message = (
        "Tu plan se pagó correctamente y tu tienda está activa."
        if is_qvapay
        else "Recibimos tu pago CUP y está en verificación. Puedes entrar y completar tu tienda."
    )
    return RegisterOtpConfirmResponse(
        id=registration.id,
        status=registration.status,
        kind="account" if is_qvapay else "paid",
        message=message,
        access_token=token,
    )


from datetime import timedelta

from bson import ObjectId
from fastapi import HTTPException, status

from app.database import get_password_reset_challenges_collection, get_registrations_collection
from app.auth.utils import hash_password
from app.notifications.otp_manager import OTP_EXPIRES_IN_SECONDS, send_otp, verify_otp
from app.auth.schemas import (
    PasswordResetCompleteResponse,
    PasswordResetConfirmResponse,
    PasswordResetStartResponse,
)
from app.auth.registrations import phone_e164
from app.utils.datetime import to_utc_naive, utc_now

CHALLENGE_TTL_SECONDS = OTP_EXPIRES_IN_SECONDS
ACCOUNT_NOT_FOUND = "No encontramos una cuenta con esos datos."


def mask_email(email: str) -> str:
    value = (email or "").strip()
    local, sep, domain = value.partition("@")
    if not sep or not domain:
        return "***"
    if len(local) <= 2:
        shown = f"{local[:1]}***"
    else:
        shown = f"{local[0]}***{local[-1]}"
    return f"{shown}@{domain}"


def mask_phone(phone: str) -> str:
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())[-8:]
    if len(digits) < 8:
        return "***"
    return f"{digits[:2]}****{digits[-2:]}"


def _password_reset_object_id(challenge_id: str) -> ObjectId:
    try:
        return ObjectId(challenge_id)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="La verificación expiró. Vuelve a solicitar los códigos.",
        ) from exc


async def ensure_password_reset_indexes() -> None:
    collection = get_password_reset_challenges_collection()
    await collection.create_index("expires_at", expireAfterSeconds=0)
    await collection.create_index("seller_id")


async def _get_password_reset_challenge(challenge_id: str) -> dict:
    collection = get_password_reset_challenges_collection()
    doc = await collection.find_one({"_id": _password_reset_object_id(challenge_id)})
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="La verificación expiró. Vuelve a solicitar los códigos.",
        )
    expires_at = doc.get("expires_at")
    if expires_at and to_utc_naive(expires_at) <= to_utc_naive(utc_now()):
        await collection.delete_one({"_id": doc["_id"]})
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="La verificación expiró. Vuelve a solicitar los códigos.",
        )
    return doc


def _start_response(doc: dict, *, message: str) -> PasswordResetStartResponse:
    return PasswordResetStartResponse(
        challenge_id=str(doc["_id"]),
        email_hint=mask_email(doc.get("email") or ""),
        phone_hint=mask_phone(doc.get("phone") or ""),
        email_expires_at=doc.get("email_expires_at"),
        phone_expires_at=doc.get("phone_expires_at"),
        message=message,
        otp_bypassed=settings.otp_verification_bypassed,
    )


async def _find_seller(*, method: str, phone: str | None, store_name: str | None) -> dict:
    collection = get_registrations_collection()
    if method == "phone":
        doc = await collection.find_one({"phone": phone, "deleted_at": None})
    else:
        doc = await collection.find_one(
            {
                "store_name": {"$regex": f"^{re.escape(store_name or '')}$", "$options": "i"},
                "deleted_at": None,
            }
        )
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ACCOUNT_NOT_FOUND)
    if doc.get("status") == "rejected":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ACCOUNT_NOT_FOUND)
    email = str(doc.get("email") or "").strip()
    if not email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Esta cuenta no tiene correo. Escríbenos para recuperar el acceso.",
        )
    return doc


async def start_password_reset(
    *,
    method: str,
    phone: str | None = None,
    store_name: str | None = None,
) -> PasswordResetStartResponse:
    seller = await _find_seller(method=method, phone=phone, store_name=store_name)
    now = to_utc_naive(utc_now())
    collection = get_password_reset_challenges_collection()
    await collection.delete_many({"seller_id": str(seller["_id"])})

    phone_result = await send_otp(phone_e164=phone_e164(seller["phone"]))
    email_result = await send_otp(email=str(seller["email"]).strip())
    document = {
        "seller_id": str(seller["_id"]),
        "email": str(seller["email"]).strip(),
        "phone": seller["phone"],
        "email_hash": email_result.hash,
        "phone_hash": phone_result.hash,
        "email_verified": False,
        "phone_verified": False,
        "email_expires_at": email_result.expires_at,
        "phone_expires_at": phone_result.expires_at,
        "created_at": now,
        "expires_at": now + timedelta(seconds=CHALLENGE_TTL_SECONDS),
    }
    result = await collection.insert_one(document)
    document["_id"] = result.inserted_id
    return _start_response(
        document,
        message="Te enviamos un código al correo y otro por SMS de la cuenta.",
    )


async def resend_password_reset_otp(*, challenge_id: str, channel: str) -> PasswordResetStartResponse:
    doc = await _get_password_reset_challenge(challenge_id)
    collection = get_password_reset_challenges_collection()
    updates: dict = {}
    email_expires_at = doc.get("email_expires_at")
    phone_expires_at = doc.get("phone_expires_at")

    if channel == "email":
        sent = await send_otp(email=doc["email"])
        updates = {
            "email_hash": sent.hash,
            "email_verified": False,
            "email_expires_at": sent.expires_at,
        }
        email_expires_at = sent.expires_at
    elif channel == "phone":
        sent = await send_otp(phone_e164=phone_e164(doc["phone"]))
        updates = {
            "phone_hash": sent.hash,
            "phone_verified": False,
            "phone_expires_at": sent.expires_at,
        }
        phone_expires_at = sent.expires_at
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Indica si quieres reenviar el código de correo o de teléfono.",
        )

    await collection.update_one({"_id": doc["_id"]}, {"$set": updates})
    doc.update(updates)
    doc["email_expires_at"] = email_expires_at
    doc["phone_expires_at"] = phone_expires_at
    return _start_response(doc, message="Código reenviado.")


async def confirm_password_reset_otp(
    *,
    challenge_id: str,
    email_code: str,
    phone_code: str,
) -> PasswordResetConfirmResponse:
    doc = await _get_password_reset_challenge(challenge_id)
    await verify_otp(otp_hash=doc.get("email_hash") or "", code=email_code)
    await verify_otp(otp_hash=doc.get("phone_hash") or "", code=phone_code)
    await get_password_reset_challenges_collection().update_one(
        {"_id": doc["_id"]},
        {"$set": {"email_verified": True, "phone_verified": True}},
    )
    return PasswordResetConfirmResponse(
        challenge_id=challenge_id,
        message="Identidad confirmada. Elige una nueva contraseña.",
    )


async def complete_password_reset(
    *,
    challenge_id: str,
    password: str,
) -> PasswordResetCompleteResponse:
    doc = await _get_password_reset_challenge(challenge_id)
    if not doc.get("email_verified") or not doc.get("phone_verified"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Primero confirma el correo y el SMS.",
        )

    try:
        seller_oid = ObjectId(doc["seller_id"])
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ACCOUNT_NOT_FOUND,
        ) from exc

    now = to_utc_naive(utc_now())
    result = await get_registrations_collection().update_one(
        {"_id": seller_oid},
        {"$set": {"password_hash": hash_password(password), "updated_at": now}},
    )
    await get_password_reset_challenges_collection().delete_one({"_id": doc["_id"]})
    if result.matched_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ACCOUNT_NOT_FOUND)
    return PasswordResetCompleteResponse(
        message="Contraseña actualizada. Ya puedes iniciar sesión.",
    )
