import asyncio
import io
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import cloudinary
import cloudinary.uploader
from fastapi import HTTPException, UploadFile, status
from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import settings

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000
IMAGE_TOO_LARGE_MESSAGE = (
    "La foto pesa demasiado. Puedes hacerle captura de pantalla y recortarla para disminuir el peso."
)
IMAGE_INVALID_MESSAGE = "La imagen debe ser JPG, PNG o WebP."
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}

LOCAL_UPLOADS_ROOT = Path(__file__).resolve().parents[2] / "uploads"
ImageScope = Literal["products", "profiles", "banners", "store-banners", "order-evidence", "store-pages", "dispute-reports", "refund-reasons", "mensajeros"]
CLOUDINARY_FOLDER_PREFIX = "pala-jaba/"

# Incoming transformation al subir: limita tamaño y comprime antes de guardar.
_MAX_CLOUDINARY_EDGE: dict[ImageScope, int] = {
    "products": 1600,
    "profiles": 800,
    "banners": 1920,
    "store-banners": 1920,
    "order-evidence": 1920,
    "store-pages": 1920,
    "dispute-reports": 1920,
    "refund-reasons": 1920,
    "mensajeros": 1200,
}

_EXTENSION_BY_TYPE = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}

Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS


@dataclass(frozen=True)
class StoredImage:
    url: str
    public_id: str | None = None


def init_cloudinary() -> None:
    if not settings.cloudinary_enabled:
        return
    cloudinary.config(
        cloud_name=settings.cloudinary_cloud_name,
        api_key=settings.cloudinary_api_key,
        api_secret=settings.cloudinary_api_secret,
        secure=True,
    )


def _extension_for(content_type: str) -> str:
    return _EXTENSION_BY_TYPE.get(content_type, ".jpg")


def _public_id_from_url(url: str) -> str | None:
    for scope in ("products", "profiles", "banners", "store-banners", "order-evidence", "store-pages", "dispute-reports", "refund-reasons", "mensajeros"):
        marker = f"{CLOUDINARY_FOLDER_PREFIX}{scope}/"
        start = url.find(marker)
        if start == -1:
            continue
        public_id = url[start:]
        return re.sub(r"\.[a-zA-Z0-9]+$", "", public_id)

    match = re.search(r"/upload/(?:v\d+/)?(.+?)(?:\.[a-zA-Z0-9]+)?$", url)
    if not match:
        return None
    return match.group(1)


def detect_image_type(content: bytes) -> str | None:
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def sanitize_image_bytes(content: bytes) -> tuple[bytes, str]:
    detected = detect_image_type(content)
    if detected is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=IMAGE_INVALID_MESSAGE,
        )

    try:
        with Image.open(io.BytesIO(content)) as image:
            image.load()
            image = ImageOps.exif_transpose(image)
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="La imagen es demasiado grande.",
                )
            output = io.BytesIO()
            if detected == "image/jpeg":
                image.convert("RGB").save(output, format="JPEG", quality=88, optimize=True)
            elif detected == "image/png":
                converted = image.convert("RGBA") if image.mode in {"P", "LA"} else image
                converted.save(output, format="PNG", optimize=True)
            else:
                image.save(output, format="WEBP", quality=88, method=4)
            encoded = output.getvalue()
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=IMAGE_INVALID_MESSAGE,
        ) from exc

    if not encoded:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=IMAGE_INVALID_MESSAGE,
        )
    if len(encoded) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=IMAGE_TOO_LARGE_MESSAGE,
        )
    if detect_image_type(encoded) != detected:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=IMAGE_INVALID_MESSAGE,
        )
    return encoded, detected


async def read_image_upload(file: UploadFile) -> tuple[bytes, str]:
    content = await file.read()
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La imagen está vacía.",
        )
    if len(content) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=IMAGE_TOO_LARGE_MESSAGE,
        )

    return await asyncio.to_thread(sanitize_image_bytes, content)


async def store_image(
    content: bytes,
    content_type: str,
    *,
    scope: ImageScope,
    owner_id: str,
) -> StoredImage:
    return await asyncio.to_thread(
        _store_image_sync,
        content,
        content_type,
        scope,
        owner_id,
    )


def _store_image_sync(
    content: bytes,
    content_type: str,
    scope: ImageScope,
    owner_id: str,
) -> StoredImage:
    if content_type not in ALLOWED_IMAGE_TYPES or detect_image_type(content) != content_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=IMAGE_INVALID_MESSAGE,
        )
    if settings.cloudinary_enabled:
        return _upload_to_cloudinary(content, scope=scope, owner_id=owner_id)

    return StoredImage(
        url=_save_local_image(content, content_type, scope=scope, owner_id=owner_id),
    )


async def remove_image(url: str | None, *, public_id: str | None = None) -> None:
    await asyncio.to_thread(_remove_image_sync, url, public_id)


def _contained_upload_path(url: str) -> Path | None:
    relative = url.removeprefix("/uploads/").replace("\\", "/")
    if not relative or relative.startswith("/") or ".." in Path(relative).parts:
        return None
    root = LOCAL_UPLOADS_ROOT.resolve()
    filepath = (LOCAL_UPLOADS_ROOT / relative).resolve()
    try:
        filepath.relative_to(root)
    except ValueError:
        return None
    return filepath


def _remove_image_sync(url: str | None, public_id: str | None) -> None:
    if not url and not public_id:
        return

    if public_id and settings.cloudinary_enabled:
        try:
            cloudinary.uploader.destroy(public_id, resource_type="image")
        except Exception:
            return
        return

    if not url:
        return

    if url.startswith("http://") or url.startswith("https://"):
        if "res.cloudinary.com" not in url or not settings.cloudinary_enabled:
            return
        resolved_public_id = _public_id_from_url(url)
        if not resolved_public_id:
            return
        try:
            cloudinary.uploader.destroy(resolved_public_id, resource_type="image")
        except Exception:
            return
        return

    if url.startswith("/uploads/"):
        filepath = _contained_upload_path(url)
        if filepath is None:
            return
        filepath.unlink(missing_ok=True)


def _cloudinary_incoming_transformation(scope: ImageScope) -> list[dict[str, int | str]]:
    max_edge = _MAX_CLOUDINARY_EDGE[scope]
    return [
        {"width": max_edge, "height": max_edge, "crop": "limit"},
        {"quality": "auto:good"},
        {"fetch_format": "auto"},
    ]


def _upload_to_cloudinary(content: bytes, *, scope: ImageScope, owner_id: str) -> StoredImage:
    folder = f"pala-jaba/{scope}"
    public_id = f"{owner_id}-{uuid.uuid4().hex[:12]}"
    try:
        result = cloudinary.uploader.upload(
            io.BytesIO(content),
            folder=folder,
            public_id=public_id,
            resource_type="image",
            overwrite=False,
            transformation=_cloudinary_incoming_transformation(scope),
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="No se pudo subir la imagen a Cloudinary.",
        ) from exc

    secure_url = result.get("secure_url")
    if not secure_url:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Cloudinary no devolvió una URL válida.",
        )
    return StoredImage(
        url=secure_url,
        public_id=result.get("public_id"),
    )


def _save_local_image(
    content: bytes,
    content_type: str,
    *,
    scope: ImageScope,
    owner_id: str,
) -> str:
    dest_dir = LOCAL_UPLOADS_ROOT / scope
    dest_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{owner_id}-{uuid.uuid4().hex[:8]}{_extension_for(content_type)}"
    filepath = dest_dir / filename
    filepath.write_bytes(content)
    return f"/uploads/{scope}/{filename}"
