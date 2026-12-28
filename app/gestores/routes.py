from datetime import timedelta

from fastapi import APIRouter, Depends, status

from app.auth.utils import require_gestor
from app.gestores.schemas import (
    GestorAllowedProductPublic,
    GestorLoginRequest,
    GestorLoginResponse,
    GestorPublic,
    GestorSelectedProductsUpdate,
    GestorSetupRequest,
)
from app.gestores import password_reset, service as gestores_service
from app.utils.rate_limit import rate_limit

router = APIRouter(prefix="/api/gestores", tags=["gestores"])
_login_limit = Depends(rate_limit("gestor-login", limit=10, window=timedelta(seconds=30)))
_reset_limit = Depends(rate_limit("gestor-reset", limit=8, window=timedelta(seconds=30)))


@router.post("/login", response_model=GestorLoginResponse)
async def gestor_login(payload: GestorLoginRequest, _: None = _login_limit):
    return await gestores_service.login_gestor(
        store_name=payload.store_name,
        username=payload.username,
        password=payload.password,
    )


@router.post("/setup", response_model=GestorLoginResponse)
async def gestor_setup(payload: GestorSetupRequest):
    return await gestores_service.complete_gestor_setup(
        setup_token=payload.setup_token,
        password=payload.password,
        phone=payload.phone,
    )


@router.post("/password-reset/start", response_model=password_reset.GestorPasswordResetStartResponse)
async def start_password_reset(payload: password_reset.GestorPasswordResetStartRequest, _: None = _reset_limit):
    return await password_reset.start_password_reset(payload.store_name, payload.username)


@router.post("/password-reset/otp/resend", response_model=password_reset.GestorPasswordResetStartResponse)
async def resend_password_reset(payload: password_reset.GestorPasswordResetResendRequest, _: None = _reset_limit):
    return await password_reset.resend_password_reset(payload.challenge_id)


@router.post("/password-reset/otp/confirm", response_model=password_reset.GestorPasswordResetConfirmResponse)
async def confirm_password_reset(payload: password_reset.GestorPasswordResetConfirmRequest, _: None = _reset_limit):
    return await password_reset.confirm_password_reset(payload.challenge_id, payload.code)


@router.post("/password-reset/complete", response_model=password_reset.GestorPasswordResetCompleteResponse)
async def complete_password_reset(payload: password_reset.GestorPasswordResetCompleteRequest, _: None = _reset_limit):
    return await password_reset.complete_password_reset(payload.challenge_id, payload.password)


@router.get("/me", response_model=GestorPublic)
async def gestor_me(gestor_payload: dict = Depends(require_gestor)):
    return await gestores_service.get_gestor_public(
        gestor_payload["gestor_id"],
        gestor_payload["seller_id"],
    )


@router.get("/me/allowed-products", response_model=list[GestorAllowedProductPublic])
async def gestor_allowed_products(gestor_payload: dict = Depends(require_gestor)):
    return await gestores_service.list_allowed_products_for_gestor(
        gestor_payload["gestor_id"],
        gestor_payload["seller_id"],
    )


@router.put("/me/selected-products", response_model=GestorPublic)
async def update_gestor_selected_products(
    payload: GestorSelectedProductsUpdate,
    gestor_payload: dict = Depends(require_gestor),
):
    return await gestores_service.update_gestor_selected_products(
        gestor_payload["gestor_id"],
        gestor_payload["seller_id"],
        payload,
    )
