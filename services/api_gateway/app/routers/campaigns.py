"""Campaign generation (async, via Celery), status polling, and human review.

Review is a small state machine. Only these transitions exist:

    PENDING_REVIEW --approve--> APPROVED --publish--> PUBLISHED
    PENDING_REVIEW --reject---> REJECTED
    APPROVED       --reject---> REJECTED

Anything else (approving a FAILED campaign, publishing twice) is 409 Conflict. The row
is read with SELECT ... FOR UPDATE, so two reviewers clicking at the same moment are
serialized: the second sees the first one's result and gets a 409 instead of silently
overwriting it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.deps import DbSession, DispatcherDep, StorageDep
from common.logger import bind_context, get_logger
from common.models import Campaign, ProductOffer, Shop
from common.schemas import (
    TWEET_LIMIT,
    CampaignFormat,
    CampaignGenerateRequest,
    CampaignQueuedResponse,
    CampaignResponse,
    CampaignReviewRequest,
    CampaignStatus,
    CampaignTrigger,
    CampaignUpdate,
    CampaignVariantRequest,
    tweet_length,
)
from common.storage import Storage

router = APIRouter(prefix="/campaigns", tags=["campaigns"])
log = get_logger(__name__)

# action -> (statuses it may start from, status it leads to)
TRANSITIONS: dict[str, tuple[frozenset[CampaignStatus], CampaignStatus]] = {
    "approve": (frozenset({CampaignStatus.PENDING_REVIEW}), CampaignStatus.APPROVED),
    "reject": (
        frozenset({CampaignStatus.PENDING_REVIEW, CampaignStatus.APPROVED}),
        CampaignStatus.REJECTED,
    ),
    "publish": (frozenset({CampaignStatus.APPROVED}), CampaignStatus.PUBLISHED),
}
EDITABLE = frozenset({CampaignStatus.PENDING_REVIEW})
CONFLICT = {409: {"description": "Not allowed in the campaign's current status"}}


def campaign_response(campaign: Campaign, storage: Storage) -> CampaignResponse:
    response = CampaignResponse.model_validate(campaign)
    if campaign.minio_output_key:
        response.media_url = storage.presigned_url(campaign.minio_output_key)
    response.variant_urls = [storage.presigned_url(key) for key in campaign.variant_keys]
    return response


@router.post(
    "/generate",
    status_code=status.HTTP_202_ACCEPTED,
    responses={503: {"description": "Task queue unavailable"}},
)
async def generate_campaign(
    body: CampaignGenerateRequest, session: DbSession, dispatcher: DispatcherDep
) -> CampaignQueuedResponse:
    """Create a QUEUED campaign and hand it to the worker. Returns immediately (202);
    the client polls `GET /campaigns/{id}` until the status leaves QUEUED/PROCESSING."""
    if await session.get(Shop, body.shop_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Shop {body.shop_id} not found")
    if body.product_id is not None:
        product = await session.get(ProductOffer, body.product_id)
        if product is None or product.shop_id != body.shop_id or not product.is_active:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "Not an active product of this shop"
            )

    campaign = Campaign(
        id=uuid.uuid4(),
        shop_id=body.shop_id,
        format=body.format,
        status=CampaignStatus.QUEUED,
        trigger=CampaignTrigger.MANUAL,
        product_id=body.product_id,
        owner_note=(body.note or "").strip() or None,
    )
    session.add(campaign)
    # Commit *before* enqueueing: a fast worker could otherwise pick up the task and
    # look for a row that is not visible yet.
    await session.commit()
    bind_context(campaign_id=str(campaign.id), shop_id=str(body.shop_id))

    try:
        await dispatcher.dispatch(campaign.id)
    except Exception as exc:
        # The row exists but no task does; mark it so it never sits in QUEUED forever.
        campaign.status = CampaignStatus.FAILED
        campaign.error_message = f"Could not enqueue task: {exc!r}"
        await session.commit()
        log.error("campaign_enqueue_failed", error=repr(exc))
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Task queue unavailable, try again later"
        ) from exc

    log.info(
        "campaign_queued",
        format=body.format,
        trigger=CampaignTrigger.MANUAL,
        picked_product=body.product_id is not None,
        with_note=bool(campaign.owner_note),
    )
    return CampaignQueuedResponse(campaign_id=campaign.id, status=campaign.status)


@router.get("/{campaign_id}")
async def get_campaign(
    campaign_id: uuid.UUID, session: DbSession, storage: StorageDep
) -> CampaignResponse:
    campaign = await session.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Campaign {campaign_id} not found")
    return campaign_response(campaign, storage)


async def lock_campaign(session: DbSession, campaign_id: uuid.UUID) -> Campaign:
    """Read the row with FOR UPDATE: concurrent reviews of one campaign run one by one."""
    campaign = await session.scalar(
        select(Campaign).where(Campaign.id == campaign_id).with_for_update()
    )
    if campaign is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Campaign {campaign_id} not found")
    bind_context(campaign_id=str(campaign_id), shop_id=str(campaign.shop_id))
    return campaign


async def commit_and_refresh(session: DbSession, campaign: Campaign) -> None:
    """After an UPDATE, `updated_at` is set by the database (onupdate=now()), so the ORM
    marks it expired. Reading an expired attribute would lazy-load, which an async
    session refuses (MissingGreenlet): reload the row explicitly instead."""
    await session.commit()
    await session.refresh(campaign)


@router.patch("/{campaign_id}", responses=CONFLICT)
async def update_campaign(
    campaign_id: uuid.UUID, body: CampaignUpdate, session: DbSession, storage: StorageDep
) -> CampaignResponse:
    """Reviewer edits to the caption/hashtags, only while the draft is in review."""
    campaign = await lock_campaign(session, campaign_id)
    if campaign.status not in EDITABLE:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Only PENDING_REVIEW campaigns can be edited, "
            f"this one is {campaign.status}",
        )  # fmt: skip
    caption = body.caption if body.caption is not None else campaign.caption or ""
    hashtags = body.hashtags if body.hashtags is not None else campaign.hashtags
    if campaign.format == CampaignFormat.TWEET and tweet_length(caption, hashtags) > TWEET_LIMIT:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Tweet is {tweet_length(caption, hashtags)} characters with hashtags, "
            f"limit is {TWEET_LIMIT}",
        )
    campaign.caption, campaign.hashtags = caption, hashtags
    await commit_and_refresh(session, campaign)
    log.info("campaign_edited", fields=sorted(body.model_dump(exclude_none=True)))
    return campaign_response(campaign, storage)


@router.post("/{campaign_id}/variant", responses=CONFLICT)
async def select_variant(
    campaign_id: uuid.UUID, body: CampaignVariantRequest, session: DbSession, storage: StorageDep
) -> CampaignResponse:
    """Reviewer picks one of the rendered layouts; it becomes the campaign's media."""
    campaign = await lock_campaign(session, campaign_id)
    if campaign.status not in EDITABLE:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Only PENDING_REVIEW campaigns can change layout, "
            f"this one is {campaign.status}",
        )  # fmt: skip
    if body.key not in campaign.variant_keys:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Not one of this campaign's variants"
        )
    campaign.minio_output_key = body.key
    await commit_and_refresh(session, campaign)
    log.info("campaign_variant_selected", index=campaign.variant_keys.index(body.key))
    return campaign_response(campaign, storage)


async def _review(
    action: str, campaign_id: uuid.UUID, body: CampaignReviewRequest | None,
    session: DbSession, storage: StorageDep,
) -> CampaignResponse:  # fmt: skip
    allowed_from, target = TRANSITIONS[action]
    campaign = await lock_campaign(session, campaign_id)
    if campaign.status not in allowed_from:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Cannot {action} a campaign that is {campaign.status}"
        )
    previous, now = campaign.status, datetime.now(UTC)
    campaign.status = target
    if action == "publish":
        # Simulated: a real integration would call the platform's API here (and only
        # mark PUBLISHED on success). The timestamp records when it went out.
        campaign.published_at = now
    else:
        campaign.reviewed_at = now
        if body is not None and body.note:
            campaign.review_note = body.note
    await commit_and_refresh(session, campaign)
    log.info("campaign_reviewed", action=action, from_status=previous, to_status=target,
             format=campaign.format)  # fmt: skip
    return campaign_response(campaign, storage)


@router.post("/{campaign_id}/approve", responses=CONFLICT)
async def approve_campaign(
    campaign_id: uuid.UUID, session: DbSession, storage: StorageDep,
    body: CampaignReviewRequest | None = None,
) -> CampaignResponse:  # fmt: skip
    return await _review("approve", campaign_id, body, session, storage)


@router.post("/{campaign_id}/reject", responses=CONFLICT)
async def reject_campaign(
    campaign_id: uuid.UUID, session: DbSession, storage: StorageDep,
    body: CampaignReviewRequest | None = None,
) -> CampaignResponse:  # fmt: skip
    return await _review("reject", campaign_id, body, session, storage)


@router.post("/{campaign_id}/publish", responses=CONFLICT)
async def publish_campaign(
    campaign_id: uuid.UUID, session: DbSession, storage: StorageDep
) -> CampaignResponse:
    return await _review("publish", campaign_id, None, session, storage)
