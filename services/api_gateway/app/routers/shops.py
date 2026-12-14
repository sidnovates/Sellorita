"""Shop profile, logo and product photo uploads, and the shop's campaign list."""

from __future__ import annotations

import asyncio
import uuid
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile, status
from pydantic import AfterValidator
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.deps import DbSession, StorageDep
from common.logger import bind_context, get_logger
from common.models import Campaign, ProductOffer, Shop
from common.schemas import (
    AssetResponse,
    CampaignResponse,
    CampaignStatus,
    ShopCreate,
    ShopResponse,
    ShopUpdate,
    check_text,
)
from common.storage import Storage, logo_key, product_image_key

router = APIRouter(prefix="/shops", tags=["shops"])
log = get_logger(__name__)

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB


def _optional_text(value: str | None) -> str | None:
    return None if value is None else check_text(value)


def sniff_image(data: bytes) -> tuple[str, str] | None:
    """(extension, content type) from the file's magic bytes, or None if not an image.

    The browser-supplied Content-Type is just a claim; the first bytes of the file are
    what it actually is. Only JPEG, PNG and WebP are accepted.
    """
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


def shop_response(shop: Shop, storage: Storage) -> ShopResponse:
    response = ShopResponse.model_validate(shop)
    response.products = [asset_response(p, storage) for p in shop.products]
    if shop.logo_minio_key:
        response.logo_url = storage.presigned_url(shop.logo_minio_key)
    return response


async def read_image_upload(file: UploadFile) -> tuple[bytes, str, str]:
    """The upload's bytes, extension and content type; 413/415 if too big or no image."""
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "File larger than 10 MB")
    sniffed = sniff_image(data)
    if sniffed is None:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Upload a JPEG, PNG or WebP image"
        )
    return data, *sniffed


def asset_response(product: ProductOffer, storage: Storage) -> AssetResponse:
    asset = AssetResponse.model_validate(product)
    asset.image_url = storage.presigned_url(product.minio_image_key)
    return asset


async def get_shop_or_404(session: DbSession, shop_id: uuid.UUID) -> Shop:
    shop = await session.scalar(
        select(Shop).options(selectinload(Shop.products)).where(Shop.id == shop_id)
    )
    if shop is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Shop {shop_id} not found")
    return shop


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_shop(body: ShopCreate, session: DbSession) -> ShopResponse:
    shop = Shop(**body.model_dump(), products=[])
    session.add(shop)
    await session.commit()
    bind_context(shop_id=str(shop.id))
    log.info("shop_created", city=shop.city, category=shop.category)
    return ShopResponse.model_validate(shop)


@router.get("")
async def list_shops(session: DbSession, storage: StorageDep) -> list[ShopResponse]:
    """All shops, newest first (the dashboard's shop picker).

    selectinload fetches every shop's products in ONE extra query (`WHERE shop_id IN
    (...)`). Without it, reading `shop.products` would lazy-load per shop (the N+1
    problem), which async SQLAlchemy refuses to do implicitly anyway (MissingGreenlet).
    """
    shops = await session.scalars(
        select(Shop).options(selectinload(Shop.products)).order_by(Shop.created_at.desc())
    )
    return [shop_response(shop, storage) for shop in shops]


@router.patch("/{shop_id}")
async def update_shop(
    shop_id: uuid.UUID, body: ShopUpdate, session: DbSession, storage: StorageDep
) -> ShopResponse:
    shop = await get_shop_or_404(session, shop_id)
    # exclude_unset: a field the client did not send stays as it is (PATCH semantics),
    # while an explicit value replaces it.
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    for field, value in changes.items():
        setattr(shop, field, value)
    await session.commit()
    bind_context(shop_id=str(shop_id))
    log.info("shop_updated", fields=sorted(changes))
    return await get_shop(shop_id, session, storage)


@router.get("/{shop_id}/campaigns")
async def list_shop_campaigns(
    shop_id: uuid.UUID,
    session: DbSession,
    storage: StorageDep,
    status_filter: Annotated[
        list[CampaignStatus] | None, Query(alias="status", description="Repeat to OR")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[CampaignResponse]:
    """The review queue: newest first. `?status=PENDING_REVIEW&status=FAILED` filters;
    served by the (shop_id, status) index."""
    from app.routers.campaigns import campaign_response  # avoids a circular import

    if await session.get(Shop, shop_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Shop {shop_id} not found")
    query = select(Campaign).where(Campaign.shop_id == shop_id)
    if status_filter:
        query = query.where(Campaign.status.in_(status_filter))
    query = query.order_by(Campaign.created_at.desc(), Campaign.id).limit(limit).offset(offset)
    return [campaign_response(c, storage) for c in await session.scalars(query)]


@router.get("/{shop_id}")
async def get_shop(shop_id: uuid.UUID, session: DbSession, storage: StorageDep) -> ShopResponse:
    return shop_response(await get_shop_or_404(session, shop_id), storage)


@router.post(
    "/{shop_id}/assets",
    status_code=status.HTTP_201_CREATED,
    responses={413: {"description": "File too large"}, 415: {"description": "Not an image"}},
)
async def upload_asset(
    shop_id: uuid.UUID,
    session: DbSession,
    storage: StorageDep,
    file: Annotated[UploadFile, File(description="Product photo (JPEG, PNG or WebP)")],
    title: Annotated[str, AfterValidator(check_text), Form(min_length=1, max_length=160)],
    discount: Annotated[str | None, AfterValidator(_optional_text), Form(max_length=160)] = None,
) -> AssetResponse:
    await get_shop_or_404(session, shop_id)
    bind_context(shop_id=str(shop_id))

    data, ext, content_type = await read_image_upload(file)

    # The ID is generated before the INSERT, so the object key is known up front.
    product = ProductOffer(
        id=uuid.uuid4(), shop_id=shop_id, title=title, discount_text=discount or None
    )
    product.minio_image_key = product_image_key(shop_id, product.id, ext)

    # Upload first, then write the row: a row never points at a missing object. If
    # the DB write fails, remove the object so storage does not collect orphans.
    await asyncio.to_thread(storage.upload_bytes, product.minio_image_key, data, content_type)
    try:
        session.add(product)
        await session.commit()
    except Exception:
        await asyncio.to_thread(storage.delete, product.minio_image_key)
        raise

    log.info("asset_uploaded", product_id=str(product.id), size_bytes=len(data), type=ext)
    return asset_response(product, storage)


@router.put(
    "/{shop_id}/logo",
    responses={413: {"description": "File too large"}, 415: {"description": "Not an image"}},
)
async def upload_logo(
    shop_id: uuid.UUID,
    session: DbSession,
    storage: StorageDep,
    file: Annotated[UploadFile, File(description="Logo (PNG with transparency is best)")],
) -> ShopResponse:
    """Set or replace the shop's logo; posts and Reels show it next to the shop name."""
    shop = await get_shop_or_404(session, shop_id)
    bind_context(shop_id=str(shop_id))
    data, ext, content_type = await read_image_upload(file)

    old_key, new_key = shop.logo_minio_key, logo_key(shop_id, ext)
    await asyncio.to_thread(storage.upload_bytes, new_key, data, content_type)
    shop.logo_minio_key = new_key
    await session.commit()
    if old_key and old_key != new_key:  # e.g. logo.jpg replaced by logo.png
        await asyncio.to_thread(storage.delete, old_key)
    log.info("logo_uploaded", size_bytes=len(data), type=ext)
    return shop_response(shop, storage)


@router.delete("/{shop_id}/logo", status_code=status.HTTP_204_NO_CONTENT)
async def delete_logo(shop_id: uuid.UUID, session: DbSession, storage: StorageDep) -> None:
    shop = await get_shop_or_404(session, shop_id)
    old_key, shop.logo_minio_key = shop.logo_minio_key, None
    await session.commit()
    if old_key:
        await asyncio.to_thread(storage.delete, old_key)
    log.info("logo_deleted", shop_id=str(shop_id))
