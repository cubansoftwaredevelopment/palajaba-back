"""Recuperación de contraseña del mensajero por SMS."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from bson import ObjectId
from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.auth.utils import hash_password
from app.config import settings
from app.database import get_mensajero_password_reset_challenges_collection, get_mensajeros_collection
from app.mensajeros.utils import normalize_username
from app.notifications.otp_manager import OTP_EXPIRES_IN_SECONDS, send_otp, verify_otp
from app.utils.datetime import to_utc_naive, utc_now
from app.utils.phone import to_e164


class MensajeroPasswordResetStartRequest(BaseModel):
    username: str = Field(min_length=2, max_length=32)


class MensajeroPasswordResetStartResponse(BaseModel):
    challenge_id: str
    phone_hint: str
    expires_at: str | None = None
    message: str
    otp_bypassed: bool = False


class MensajeroPasswordResetResendRequest(BaseModel):
    challenge_id: str = Field(..., min_length=1, max_length=40)


class MensajeroPasswordResetConfirmRequest(BaseModel):
    challenge_id: str = Field(..., min_length=1, max_length=40)
    code: str = Field(..., min_length=4, max_length=8)


class MensajeroPasswordResetCompleteRequest(BaseModel):
    challenge_id: str = Field(..., min_length=1, max_length=40)
    password: str = Field(..., min_length=6, max_length=128)


class MensajeroPasswordResetConfirmResponse(BaseModel):
    challenge_id: str
    message: str


class MensajeroPasswordResetCompleteResponse(BaseModel):
    message: str


def _mask_phone(phone: str) -> str:
    digits = "".join(character for character in str(phone or "") if character.isdigit())[-8:]
    return f"{digits[:2]}****{digits[-2:]}" if len(digits) == 8 else "***"


async def _challenge(challenge_id: str) -> dict[str, Any]:
    try:
        oid = ObjectId(challenge_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="La verificación expiró. Solicita un código nuevo.") from exc
    collection = get_mensajero_password_reset_challenges_collection()
    doc = await collection.find_one({"_id": oid})
    if not doc or to_utc_naive(doc["expires_at"]) <= to_utc_naive(utc_now()):
        if doc:
            await collection.delete_one({"_id": oid})
        raise HTTPException(status_code=404, detail="La verificación expiró. Solicita un código nuevo.")
    return doc


async def _active_messenger(username: str) -> dict[str, Any]:
    normalized = normalize_username(username)
    doc = await get_mensajeros_collection().find_one({"username": normalized})
    if not doc or doc.get("is_active", True) is False:
        raise HTTPException(status_code=404, detail="No encontramos ese mensajero.")
    if not doc.get("password_hash"):
        raise HTTPException(status_code=409, detail="Esta cuenta todavía no tiene contraseña. Entra para crearla.")
    if not doc.get("phone"):
        raise HTTPException(status_code=400, detail="Esta cuenta no tiene teléfono. Pídele a la tienda que lo actualice.")
    return doc


def _start_response(challenge_id: str, phone: str, expires_at: str | None, message: str) -> MensajeroPasswordResetStartResponse:
    return MensajeroPasswordResetStartResponse(
        challenge_id=challenge_id,
        phone_hint=_mask_phone(phone),
        expires_at=expires_at,
        message=message,
        otp_bypassed=settings.otp_verification_bypassed,
    )


async def start_password_reset(username: str) -> MensajeroPasswordResetStartResponse:
    messenger = await _active_messenger(username)
    sent = await send_otp(phone_e164=to_e164(messenger["phone"]))
    collection = get_mensajero_password_reset_challenges_collection()
    mensajero_id = str(messenger["_id"])
    await collection.delete_many({"mensajero_id": mensajero_id})
    now = to_utc_naive(utc_now())
    result = await collection.insert_one({
        "mensajero_id": mensajero_id,
        "username": messenger["username"],
        "phone": messenger["phone"],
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
    return _start_response(str(result.inserted_id), messenger["phone"], sent.expires_at, message)


async def resend_password_reset(challenge_id: str) -> MensajeroPasswordResetStartResponse:
    doc = await _challenge(challenge_id)
    sent = await send_otp(phone_e164=to_e164(doc["phone"]))
    now = to_utc_naive(utc_now())
    await get_mensajero_password_reset_challenges_collection().update_one(
        {"_id": doc["_id"]},
        {"$set": {
            "otp_hash": sent.hash,
            "verified": False,
            "created_at": now,
            "expires_at": now + timedelta(seconds=OTP_EXPIRES_IN_SECONDS),
        }},
    )
    return _start_response(challenge_id, doc["phone"], sent.expires_at, "Te enviamos un nuevo código por SMS.")


async def confirm_password_reset(challenge_id: str, code: str) -> MensajeroPasswordResetConfirmResponse:
    doc = await _challenge(challenge_id)
    await verify_otp(otp_hash=doc.get("otp_hash") or "", code=code)
    await get_mensajero_password_reset_challenges_collection().update_one(
        {"_id": doc["_id"]},
        {"$set": {"verified": True}},
    )
    return MensajeroPasswordResetConfirmResponse(
        challenge_id=challenge_id,
        message="Identidad confirmada. Elige una nueva contraseña.",
    )


async def complete_password_reset(challenge_id: str, password: str) -> MensajeroPasswordResetCompleteResponse:
    doc = await _challenge(challenge_id)
    if not doc.get("verified"):
        raise HTTPException(status_code=400, detail="Primero confirma el código SMS.")
    try:
        mensajero_oid = ObjectId(doc["mensajero_id"])
    except Exception as exc:
        raise HTTPException(status_code=404, detail="No encontramos ese mensajero.") from exc
    result = await get_mensajeros_collection().update_one(
        {"_id": mensajero_oid, "is_active": {"$ne": False}},
        {"$set": {"password_hash": hash_password(password), "updated_at": to_utc_naive(utc_now())}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="No encontramos ese mensajero.")
    await get_mensajero_password_reset_challenges_collection().delete_one({"_id": doc["_id"]})
    return MensajeroPasswordResetCompleteResponse(message="Contraseña actualizada. Ya puedes iniciar sesión.")
