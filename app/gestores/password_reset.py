"""Recuperación de contraseña del gestor por SMS."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from bson import ObjectId
from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.auth.utils import hash_password
from app.config import settings
from app.database import get_gestor_password_reset_challenges_collection, get_gestores_collection
from app.gestores.service import (
    _find_seller_by_store_name,
    gestor_is_active,
    seller_has_gestores_enabled,
    validate_gestor_username,
)
from app.notifications.otp_manager import OTP_EXPIRES_IN_SECONDS, send_otp, verify_otp
from app.utils.datetime import to_utc_naive, utc_now
from app.utils.phone import to_e164


class GestorPasswordResetStartRequest(BaseModel):
    store_name: str = Field(min_length=1, max_length=120)
    username: str = Field(min_length=2, max_length=32)


class GestorPasswordResetStartResponse(BaseModel):
    challenge_id: str
    phone_hint: str
    expires_at: str | None = None
    message: str
    otp_bypassed: bool = False


class GestorPasswordResetResendRequest(BaseModel):
    challenge_id: str = Field(..., min_length=1, max_length=40)


class GestorPasswordResetConfirmRequest(BaseModel):
    challenge_id: str = Field(..., min_length=1, max_length=40)
    code: str = Field(..., min_length=4, max_length=8)


class GestorPasswordResetCompleteRequest(BaseModel):
    challenge_id: str = Field(..., min_length=1, max_length=40)
    password: str = Field(..., min_length=6, max_length=128)


class GestorPasswordResetConfirmResponse(BaseModel):
    challenge_id: str
    message: str


class GestorPasswordResetCompleteResponse(BaseModel):
    message: str


def _mask_phone(phone: str) -> str:
    digits = "".join(character for character in str(phone or "") if character.isdigit())[-8:]
    return f"{digits[:2]}****{digits[-2:]}" if len(digits) == 8 else "***"


async def _challenge(challenge_id: str) -> dict[str, Any]:
    try:
        oid = ObjectId(challenge_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="La verificación expiró. Solicita un código nuevo.") from exc
    collection = get_gestor_password_reset_challenges_collection()
    doc = await collection.find_one({"_id": oid})
    if not doc or to_utc_naive(doc["expires_at"]) <= to_utc_naive(utc_now()):
        if doc:
            await collection.delete_one({"_id": oid})
        raise HTTPException(status_code=404, detail="La verificación expiró. Solicita un código nuevo.")
    return doc


async def _active_gestor(store_name: str, username: str) -> dict[str, Any]:
    try:
        seller = await _find_seller_by_store_name(store_name)
    except HTTPException as exc:
        raise HTTPException(status_code=404, detail="No encontramos ese gestor.") from exc
    if not seller_has_gestores_enabled(seller):
        raise HTTPException(status_code=404, detail="No encontramos ese gestor.")
    try:
        normalized = validate_gestor_username(username)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="No encontramos ese gestor.") from exc
    doc = await get_gestores_collection().find_one({"seller_id": seller["_id"], "username": normalized})
    if not doc:
        raise HTTPException(status_code=404, detail="No encontramos ese gestor.")
    if not gestor_is_active(doc):
        raise HTTPException(status_code=403, detail="Esta cuenta de gestor está desactivada.")
    if not doc.get("password_hash"):
        raise HTTPException(status_code=409, detail="Esta cuenta todavía no tiene contraseña. Entra para crearla.")
    if not doc.get("phone"):
        raise HTTPException(status_code=400, detail="Esta cuenta no tiene teléfono. Completa tu primer ingreso.")
    return doc


def _start_response(challenge_id: str, phone: str, expires_at: str | None, message: str) -> GestorPasswordResetStartResponse:
    return GestorPasswordResetStartResponse(
        challenge_id=challenge_id,
        phone_hint=_mask_phone(phone),
        expires_at=expires_at,
        message=message,
        otp_bypassed=settings.otp_verification_bypassed,
    )


async def start_password_reset(store_name: str, username: str) -> GestorPasswordResetStartResponse:
    gestor = await _active_gestor(store_name, username)
    sent = await send_otp(phone_e164=to_e164(gestor["phone"]))
    collection = get_gestor_password_reset_challenges_collection()
    gestor_id = str(gestor["_id"])
    await collection.delete_many({"gestor_id": gestor_id})
    now = to_utc_naive(utc_now())
    result = await collection.insert_one({
        "gestor_id": gestor_id,
        "seller_id": str(gestor["seller_id"]),
        "username": gestor["username"],
        "phone": gestor["phone"],
        "otp_hash": sent.hash,
        "verified": False,
        "created_at": now,
        "expires_at": now + timedelta(seconds=OTP_EXPIRES_IN_SECONDS),
    })
    message = (
        "Modo desarrollo: verificación OTP omitida."
        if settings.otp_verification_bypassed
        else "Te enviamos un código por SMS al teléfono de tu cuenta."
    )
    return _start_response(str(result.inserted_id), gestor["phone"], sent.expires_at, message)


async def resend_password_reset(challenge_id: str) -> GestorPasswordResetStartResponse:
    doc = await _challenge(challenge_id)
    sent = await send_otp(phone_e164=to_e164(doc["phone"]))
    now = to_utc_naive(utc_now())
    await get_gestor_password_reset_challenges_collection().update_one(
        {"_id": doc["_id"]},
        {"$set": {
            "otp_hash": sent.hash,
            "verified": False,
            "created_at": now,
            "expires_at": now + timedelta(seconds=OTP_EXPIRES_IN_SECONDS),
        }},
    )
    return _start_response(challenge_id, doc["phone"], sent.expires_at, "Te enviamos un nuevo código por SMS.")


async def confirm_password_reset(challenge_id: str, code: str) -> GestorPasswordResetConfirmResponse:
    doc = await _challenge(challenge_id)
    await verify_otp(otp_hash=doc.get("otp_hash") or "", code=code)
    await get_gestor_password_reset_challenges_collection().update_one(
        {"_id": doc["_id"]},
        {"$set": {"verified": True}},
    )
    return GestorPasswordResetConfirmResponse(
        challenge_id=challenge_id,
        message="Identidad confirmada. Elige una nueva contraseña.",
    )


async def complete_password_reset(challenge_id: str, password: str) -> GestorPasswordResetCompleteResponse:
    doc = await _challenge(challenge_id)
    if not doc.get("verified"):
        raise HTTPException(status_code=400, detail="Primero confirma el código SMS.")
    try:
        gestor_oid = ObjectId(doc["gestor_id"])
    except Exception as exc:
        raise HTTPException(status_code=404, detail="No encontramos ese gestor.") from exc
    result = await get_gestores_collection().update_one(
        {"_id": gestor_oid, "is_active": {"$ne": False}},
        {"$set": {"password_hash": hash_password(password), "updated_at": to_utc_naive(utc_now())}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="No encontramos ese gestor.")
    await get_gestor_password_reset_challenges_collection().delete_one({"_id": doc["_id"]})
    return GestorPasswordResetCompleteResponse(message="Contraseña actualizada. Ya puedes iniciar sesión.")
