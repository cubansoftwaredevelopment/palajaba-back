from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status

from app.auth.utils import require_active_seller, require_profile_seller, require_seller
from app.auth.schemas import SellerExchangeRatesUpdate, SellerPublic
from app.auth.profile_schemas import (
    SellerProfileUpdate,
    SellerStoreNameUpdate,
    StoreBannerUpdate,
    StorePageUpdate,
)
from app.categories.schemas import CategoryPublic
from app.gestores.schemas import (
    GestorAllowedProductPublic,
    GestorCatalogAccess,
    GestorCatalogAccessUpdate,
    GestorCheckoutPhones,
    GestorCheckoutPhonesUpdate,
    GestorCreateRequest,
    GestorDeleteResult,
    GestorPublic,
)
from app.gestores import service as gestores_service
from app.auth import seller_deletion as seller_deletion_service
from app.auth import seller_profile as profile_service

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_my_seller_account(seller_payload: dict = Depends(require_seller)):
    await seller_deletion_service.hard_delete_seller_account(seller_payload["seller_id"])


@router.get("/me/business-categories", response_model=list[CategoryPublic])
async def seller_business_categories(seller_payload: dict = Depends(require_seller)):
    return await profile_service.get_seller_business_categories(seller_payload["seller_id"])


@router.patch("/me/catalog/exchange-rates", response_model=SellerPublic)
async def update_my_catalog_exchange_rates(
    payload: SellerExchangeRatesUpdate,
    seller_payload: dict = Depends(require_active_seller),
):
    return await profile_service.update_seller_exchange_rates(seller_payload["seller_id"], payload)


@router.patch("/me/profile", response_model=SellerPublic)
async def update_seller_profile(
    payload: SellerProfileUpdate,
    seller_payload: dict = Depends(require_profile_seller),
):
    return await profile_service.update_seller_profile(seller_payload["seller_id"], payload)


@router.patch("/me/store-name", response_model=SellerPublic)
async def update_seller_store_name(
    payload: SellerStoreNameUpdate,
    seller_payload: dict = Depends(require_profile_seller),
):
    return await profile_service.update_seller_store_name(seller_payload["seller_id"], payload)


@router.post("/me/profile-photo", response_model=SellerPublic)
async def upload_profile_photo(
    photo: UploadFile = File(...),
    seller_payload: dict = Depends(require_profile_seller),
):
    return await profile_service.save_profile_photo(seller_payload["seller_id"], photo)


@router.post("/me/store-banners", response_model=SellerPublic, status_code=201)
async def upload_store_banner(
    photo: UploadFile = File(...),
    seller_payload: dict = Depends(require_profile_seller),
):
    seller, created = await profile_service.add_store_banner(seller_payload["seller_id"], photo)
    if created:
        from app.live.push import notify_seller_devices
        try:
            await notify_seller_devices(
                seller_payload["seller_id"],
                "Portada recibida",
                "Ya guardamos la portada de tu tienda.",
                kind="store_banner",
            )
        except Exception:
            pass
    return seller


@router.patch("/me/store-banners/{banner_id}", response_model=SellerPublic)
async def update_store_banner(
    banner_id: str,
    payload: StoreBannerUpdate,
    seller_payload: dict = Depends(require_profile_seller),
):
    return await profile_service.set_store_banner_active(
        seller_payload["seller_id"],
        banner_id,
        payload,
    )


@router.patch("/me/store-pages", response_model=SellerPublic)
async def update_store_page(
    payload: StorePageUpdate,
    seller_payload: dict = Depends(require_profile_seller),
):
    return await profile_service.update_store_page(seller_payload["seller_id"], payload)


@router.post("/me/store-pages/images")
async def upload_store_page_image(
    photo: UploadFile = File(...),
    seller_payload: dict = Depends(require_profile_seller),
):
    return await profile_service.upload_store_page_image(seller_payload["seller_id"], photo)


@router.delete("/me/store-banners/{banner_id}", response_model=SellerPublic)
async def remove_store_banner(
    banner_id: str,
    seller_payload: dict = Depends(require_profile_seller),
):
    return await profile_service.delete_store_banner(
        seller_payload["seller_id"],
        banner_id,
    )


@router.get("/me/gestores", response_model=list[GestorPublic])
async def list_my_gestores(seller_payload: dict = Depends(require_active_seller)):
    return await gestores_service.list_seller_gestores(seller_payload["seller_id"])


@router.post("/me/gestores", response_model=GestorPublic, status_code=201)
async def create_my_gestor(
    payload: GestorCreateRequest,
    seller_payload: dict = Depends(require_active_seller),
):
    return await gestores_service.create_seller_gestor(
        seller_payload["seller_id"],
        payload.username,
    )


@router.get("/me/gestores/catalog-access", response_model=GestorCatalogAccess)
async def get_my_gestor_catalog_access(seller_payload: dict = Depends(require_active_seller)):
    return await gestores_service.get_seller_gestor_catalog_access(seller_payload["seller_id"])


@router.put("/me/gestores/catalog-access", response_model=GestorCatalogAccess)
async def update_my_gestor_catalog_access(
    payload: GestorCatalogAccessUpdate,
    seller_payload: dict = Depends(require_active_seller),
):
    return await gestores_service.update_seller_gestor_catalog_access(
        seller_payload["seller_id"],
        payload,
    )


@router.get("/me/gestores/checkout-phones", response_model=GestorCheckoutPhones)
async def get_my_gestor_checkout_phones(seller_payload: dict = Depends(require_active_seller)):
    return await gestores_service.get_seller_checkout_phones(seller_payload["seller_id"])


@router.put("/me/gestores/checkout-phones", response_model=GestorCheckoutPhones)
async def update_my_gestor_checkout_phones(
    payload: GestorCheckoutPhonesUpdate,
    seller_payload: dict = Depends(require_active_seller),
):
    return await gestores_service.update_seller_checkout_phones(
        seller_payload["seller_id"],
        payload,
    )


@router.get("/me/gestores/network-products", response_model=list[GestorAllowedProductPublic])
async def list_my_gestor_network_products(seller_payload: dict = Depends(require_active_seller)):
    return await gestores_service.list_allowed_products_for_seller_network(
        seller_payload["seller_id"]
    )


@router.delete("/me/gestores/{gestor_id}", response_model=GestorDeleteResult)
async def delete_my_gestor(
    gestor_id: str,
    seller_payload: dict = Depends(require_active_seller),
):
    return await gestores_service.delete_seller_gestor(
        seller_payload["seller_id"],
        gestor_id,
    )


