"""Usuarios que empezaron a crear cuenta y no terminaron la confirmación."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Literal

from bson import ObjectId
from fastapi import HTTPException

from app.admin.schemas import AdminPendingConfirmationPublic
from app.utils.email import is_permanent_email
from app.utils.phone import is_valid_cuban_phone
from app.database import (
    get_customer_otp_challenges_collection,
    get_customers_collection,
    get_pending_confirmations_collection,
    get_registration_otp_challenges_collection,
    get_registrations_collection,
)
from app.utils.datetime import to_utc_naive, utc_now

logger = logging.getLogger(__name__)

PendingKind = Literal["customer", "seller"]
INVALID_CONTACT_STATUS = "Email/número invalidado"


def contact_email_invalid(email: str) -> bool:
    value = _email(email)
    return bool(value) and not is_permanent_email(value)


def contact_phone_invalid(phone: str) -> bool:
    value = str(phone or "").strip()
    return bool(value) and not is_valid_cuban_phone(value)


def contact_invalidated(doc: dict[str, Any]) -> bool:
    return contact_email_invalid(str(doc.get("email") or "")) or contact_phone_invalid(
        str(doc.get("phone") or "")
    )


def _phone(value: str) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    if digits.startswith("53") and len(digits) == 10:
        digits = digits[2:]
    if len(digits) == 8:
        return f"+53{digits}"
    return str(value or "")


def _digits(value: str) -> str:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    if digits.startswith("53") and len(digits) == 10:
        return digits[2:]
    return digits


def _email(value: str) -> str:
    return str(value or "").strip().lower()


def _display_name(doc: dict[str, Any]) -> str:
    if doc.get("kind") == "seller":
        return str(doc.get("store_name") or doc.get("display_name") or "Negocio").strip() or "Negocio"
    return str(doc.get("full_name") or doc.get("display_name") or "Cliente").strip() or "Cliente"


def _status_label(doc: dict[str, Any]) -> str:
    if contact_invalidated(doc):
        return INVALID_CONTACT_STATUS
    if doc.get("payment_pending"):
        return "Pago pendiente"
    email_ok = bool(doc.get("email_verified"))
    phone_ok = bool(doc.get("phone_verified"))
    if email_ok and phone_ok:
        return "Falta terminar el alta"
    if email_ok:
        return "Falta confirmar el teléfono"
    if phone_ok:
        return "Falta confirmar el correo"
    return "Falta confirmar correo y teléfono"


def pending_public(doc: dict[str, Any]) -> AdminPendingConfirmationPublic:
    created_at = doc.get("created_at")
    updated_at = doc.get("updated_at")
    return AdminPendingConfirmationPublic(
        id=str(doc["_id"]),
        kind="seller" if doc.get("kind") == "seller" else "customer",
        display_name=_display_name(doc),
        full_name=str(doc.get("full_name") or "").strip() or None,
        store_name=str(doc.get("store_name") or "").strip() or None,
        email=str(doc.get("email") or ""),
        phone=_phone(doc.get("phone") or ""),
        identity_card=str(doc.get("identity_card") or "").strip() or None,
        email_verified=bool(doc.get("email_verified")),
        phone_verified=bool(doc.get("phone_verified")),
        payment_pending=bool(doc.get("payment_pending")),
        status_label=_status_label(doc),
        created_at=created_at if isinstance(created_at, datetime) else None,
        updated_at=updated_at if isinstance(updated_at, datetime) else None,
    )


async def ensure_pending_confirmation_indexes() -> None:
    collection = get_pending_confirmations_collection()
    await collection.create_index([("kind", 1), ("email", 1)], unique=True)
    await collection.create_index([("kind", 1), ("phone", 1)])
    await collection.create_index("updated_at")


async def _account_exists(kind: PendingKind, email: str, phone: str) -> bool:
    email_value = _email(email)
    phone_value = _digits(phone)
    clauses: list[dict[str, Any]] = []
    if email_value:
        clauses.append({"email": email_value})
    if phone_value:
        clauses.append({"phone": phone_value})
        clauses.append({"phone": f"+53{phone_value}"})
    if not clauses:
        return False
    if kind == "customer":
        return await get_customers_collection().find_one({"$or": clauses}) is not None
    return await get_registrations_collection().find_one(
        {"deleted_at": None, "$or": clauses},
    ) is not None


async def remember_pending_confirmation(
    *,
    kind: PendingKind,
    email: str,
    phone: str,
    display_name: str = "",
    full_name: str | None = None,
    store_name: str | None = None,
    identity_card: str | None = None,
    email_verified: bool = False,
    phone_verified: bool = False,
    payment_pending: bool = False,
) -> None:
    email_value = _email(email)
    phone_value = _digits(phone)
    if not email_value and not phone_value:
        return
    if await _account_exists(kind, email_value, phone_value):
        await forget_pending_confirmation(kind=kind, email=email_value, phone=phone_value)
        return

    now = to_utc_naive(utc_now())
    collection = get_pending_confirmations_collection()
    query: dict[str, Any] = {"kind": kind}
    or_filters: list[dict[str, Any]] = []
    if email_value:
        or_filters.append({"email": email_value})
    if phone_value:
        or_filters.append({"phone": phone_value})
    existing = await collection.find_one({**query, "$or": or_filters}) if or_filters else None
    payload = {
        "kind": kind,
        "email": email_value,
        "phone": phone_value,
        "display_name": (display_name or full_name or store_name or "").strip(),
        "full_name": (full_name or "").strip() or None,
        "store_name": (store_name or "").strip() or None,
        "identity_card": (identity_card or "").strip() or None,
        "email_verified": bool(email_verified),
        "phone_verified": bool(phone_verified),
        "payment_pending": bool(payment_pending),
        "updated_at": now,
    }
    if existing:
        await collection.update_one({"_id": existing["_id"]}, {"$set": payload})
        return
    payload["created_at"] = now
    await collection.insert_one(payload)


async def remember_invalid_signup_attempt(
    *,
    kind: PendingKind,
    email: str = "",
    phone: str = "",
    display_name: str = "",
    full_name: str | None = None,
    store_name: str | None = None,
    identity_card: str | None = None,
) -> None:
    if not contact_email_invalid(email) and not contact_phone_invalid(phone):
        return
    try:
        await remember_pending_confirmation(
            kind=kind,
            email=email,
            phone=phone,
            display_name=display_name,
            full_name=full_name,
            store_name=store_name,
            identity_card=identity_card,
        )
    except Exception:
        logger.exception("No se pudo guardar el alta con correo o teléfono invalidado")


async def remember_pending_from_customer_challenge(doc: dict[str, Any] | None) -> None:
    if not doc:
        return
    try:
        await remember_pending_confirmation(
            kind="customer",
            email=str(doc.get("email") or ""),
            phone=str(doc.get("phone") or ""),
            display_name=str(doc.get("full_name") or ""),
            full_name=str(doc.get("full_name") or ""),
            identity_card=str(doc.get("identity_card") or ""),
            email_verified=bool(doc.get("email_verified")),
            phone_verified=bool(doc.get("phone_verified")),
        )
    except Exception:
        logger.exception("No se pudo guardar el cliente pendiente de confirmación")


async def remember_pending_from_seller_challenge(doc: dict[str, Any] | None) -> None:
    if not doc:
        return
    try:
        await remember_pending_confirmation(
            kind="seller",
            email=str(doc.get("email") or ""),
            phone=str(doc.get("phone") or ""),
            display_name=str(doc.get("store_name") or ""),
            store_name=str(doc.get("store_name") or ""),
            email_verified=bool(doc.get("email_verified")),
            phone_verified=bool(doc.get("phone_verified")),
            payment_pending=bool(doc.get("payment_pending")),
        )
    except Exception:
        logger.exception("No se pudo guardar el negocio pendiente de confirmación")


async def forget_pending_confirmation(
    *,
    kind: PendingKind,
    email: str = "",
    phone: str = "",
) -> None:
    email_value = _email(email)
    phone_value = _digits(phone)
    or_filters: list[dict[str, Any]] = []
    if email_value:
        or_filters.append({"email": email_value})
    if phone_value:
        or_filters.append({"phone": phone_value})
    if not or_filters:
        return
    try:
        await get_pending_confirmations_collection().delete_many({"kind": kind, "$or": or_filters})
    except Exception:
        logger.exception("No se pudo quitar el usuario pendiente de confirmación")


async def forget_pending_from_challenge(kind: PendingKind, doc: dict[str, Any] | None) -> None:
    if not doc:
        return
    await forget_pending_confirmation(
        kind=kind,
        email=str(doc.get("email") or ""),
        phone=str(doc.get("phone") or ""),
    )


async def _sync_live_challenges() -> None:
    now = to_utc_naive(utc_now())
    customer_cursor = get_customer_otp_challenges_collection().find({"expires_at": {"$gt": now}})
    async for doc in customer_cursor:
        await remember_pending_from_customer_challenge(doc)

    seller_cursor = get_registration_otp_challenges_collection().find(
        {
            "$or": [
                {"expires_at": {"$gt": now}},
                {"payment_pending": True},
            ]
        }
    )
    async for doc in seller_cursor:
        await remember_pending_from_seller_challenge(doc)


async def _drop_completed_accounts(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    stale_ids: list[ObjectId] = []
    for doc in docs:
        kind: PendingKind = "seller" if doc.get("kind") == "seller" else "customer"
        if await _account_exists(kind, str(doc.get("email") or ""), str(doc.get("phone") or "")):
            stale_ids.append(doc["_id"])
            continue
        kept.append(doc)
    if stale_ids:
        await get_pending_confirmations_collection().delete_many({"_id": {"$in": stale_ids}})
    return kept


async def list_pending_confirmations() -> list[AdminPendingConfirmationPublic]:
    await _sync_live_challenges()
    docs = await get_pending_confirmations_collection().find({}).to_list(length=None)
    docs = await _drop_completed_accounts(docs)
    docs.sort(key=lambda doc: doc.get("updated_at") or doc.get("created_at") or datetime.min, reverse=True)
    return [pending_public(doc) for doc in docs]


async def load_pending_confirmations() -> list[dict[str, Any]]:
    await _sync_live_challenges()
    docs = await get_pending_confirmations_collection().find({}).to_list(length=None)
    return await _drop_completed_accounts(docs)


async def load_pending_confirmations_by_ids(pending_ids: list[str]) -> list[dict[str, Any]]:
    oids: list[ObjectId] = []
    for raw in pending_ids:
        try:
            oids.append(ObjectId(str(raw).strip()))
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Hay un usuario pendiente que no es válido.") from exc
    found = await get_pending_confirmations_collection().find({"_id": {"$in": oids}}).to_list(length=None)
    found = await _drop_completed_accounts(found)
    by_id = {str(doc["_id"]): doc for doc in found}
    missing = [item for item in pending_ids if item not in by_id]
    if missing:
        raise HTTPException(
            status_code=400,
            detail="Hay usuarios pendientes seleccionados que ya no están disponibles.",
        )
    return [by_id[item] for item in pending_ids]
