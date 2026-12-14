"""Shared enums, the LangGraph `CampaignState` contract, and the REST API schemas
(DESIGN.md sections 3, 4 and 5).
"""

from __future__ import annotations

import operator
import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, NotRequired, Required, TypedDict

from pydantic import BaseModel, ConfigDict, Field, field_validator

# --- Enums (stored as strings in PostgreSQL, sent as strings over the API) -------------


class CampaignFormat(StrEnum):
    REEL = "REEL"
    STATIC_POST = "STATIC_POST"
    TWEET = "TWEET"


class CampaignStatus(StrEnum):
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"


class CampaignTrigger(StrEnum):
    MANUAL = "MANUAL"
    SCHEDULED = "SCHEDULED"


class ScheduleFrequency(StrEnum):
    DAILY = "DAILY"
    TWICE_WEEKLY = "TWICE_WEEKLY"
    THRICE_WEEKLY = "THRICE_WEEKLY"


# --- Platform limits (used by the worker's QA critic and the API's edit endpoint) -----------

TWEET_LIMIT = 280  # X counts the text plus the hashtags
CAPTION_LIMIT = 2200  # Instagram


def tweet_length(text: str, hashtags: list[str]) -> int:
    """What X counts: the text, a space, then the hashtags separated by spaces."""
    return len(text) + (1 + len(" ".join(hashtags)) if hashtags else 0)


# --- Per-layer outputs ------------------------------------------------------------------


class CalendarContext(TypedDict):
    date: str
    upcoming_festival: str
    days_away: int


class NewsTrendContext(TypedDict):
    local_hook: str
    weather: str
    safe_to_use: bool


class BrandCatalog(TypedDict):
    name: str
    colors: list[str]
    font: str
    offer: str
    asset_keys: list[str]  # featured product first
    # Extra shop context for the creative director (optional, added in Step 4)
    category: NotRequired[str]
    city: NotRequired[str]
    tone: NotRequired[str]
    featured_product_id: NotRequired[str | None]
    logo_key: NotRequired[str | None]  # the shop's uploaded logo, if any
    font_pairing: NotRequired[str | None]  # brand_presets id, or None (pair by tone)


class CreativeBrief(TypedDict):
    hook: str
    script: str
    caption: str
    hashtags: list[str]
    cta: str
    theme: str


class LLMUsage(TypedDict):
    agent: str
    prompt_version: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    duration_ms: int
    model: NotRequired[str]  # absent for mock-mode records
    reasoning_tokens: NotRequired[int]  # "thinking" tokens, included in output_tokens


# --- The state passed between LangGraph nodes --------------------------------------------


class CampaignState(TypedDict, total=False):
    """Each node returns a partial dict containing only the keys it owns.

    `total=False` because the graph starts with just the three required keys and the
    rest are filled in as nodes run.
    """

    campaign_id: Required[str]
    shop_id: Required[str]
    target_format: Required[CampaignFormat]

    # Intelligence layer (parallel): each agent writes only its own key, so no reducer.
    calendar_context: CalendarContext
    news_trend_context: NewsTrendContext
    brand_catalog: BrandCatalog

    # Strategy layer
    creative_brief: CreativeBrief

    # Production layer: None for TWEET (text only)
    artifact_minio_key: str | None
    # Every rendered option, the chosen one first (posts get alternative layouts)
    variant_keys: list[str]

    # Owner's choices when drafting by hand (None: rotation / nothing specific)
    requested_product_id: str | None
    owner_note: str | None

    # Verification layer
    qa_passed: bool
    qa_feedback: str
    retry_count: int

    # Set by any node on an unrecoverable failure
    error: str | None

    # LLMOps metadata. Several nodes append to this key, so it needs a reducer:
    # LangGraph combines updates with `operator.add` (list concatenation).
    llm_usage: Annotated[list[LLMUsage], operator.add]


# --- REST API schemas (DESIGN.md section 5) ------------------------------------------------

HexColor = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$", examples=["#7B3F00"])]


def check_text(value: str) -> str:
    """PostgreSQL text cannot hold NUL bytes, and UTF-8 cannot encode a lone surrogate
    (half an emoji, e.g. JSON "\\ud800"). Both used to reach commit() and turn into an
    HTTP 500; raising here makes FastAPI answer 422 with the field's name instead."""
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("must be valid Unicode text (no unpaired surrogates)") from exc
    return value


class ApiInput(BaseModel):
    """Base for request bodies: every string (also inside lists) must be storable text."""

    @field_validator("*", mode="after")
    @classmethod
    def _storable_text(cls, value: object) -> object:
        if isinstance(value, str):
            return check_text(value)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    check_text(item)
        return value


FontPairingId = Literal[
    "friendly", "premium", "playful", "bold", "modern", "traditional", "custom"
]  # common/brand_presets.py FONT_PAIRINGS + CUSTOM_PAIRING (a test keeps them in sync)


class ShopCreate(ApiInput):
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=60, examples=["cafe"])
    city: str = Field(min_length=1, max_length=80, examples=["Bengaluru"])
    brand_primary_color: HexColor
    brand_secondary_color: HexColor = "#FFFFFF"
    brand_font: str = Field(default="Poppins", max_length=60)
    tone: str = Field(default="friendly", max_length=60)
    font_pairing: FontPairingId | None = None
    schedule_frequency: ScheduleFrequency = ScheduleFrequency.DAILY


class ShopUpdate(ApiInput):
    """PATCH body: only the fields sent are changed (`model_dump(exclude_unset=True)`)."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    category: str | None = Field(default=None, min_length=1, max_length=60)
    city: str | None = Field(default=None, min_length=1, max_length=80)
    brand_primary_color: HexColor | None = None
    brand_secondary_color: HexColor | None = None
    brand_font: str | None = Field(default=None, max_length=60)
    tone: str | None = Field(default=None, max_length=60)
    font_pairing: FontPairingId | None = None
    schedule_frequency: ScheduleFrequency | None = None


class AssetResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    shop_id: uuid.UUID
    title: str
    discount_text: str | None
    minio_image_key: str
    is_active: bool
    last_featured_at: datetime | None = None  # rotation: least recently featured goes next
    image_url: str | None = None  # presigned, public endpoint; filled by the API


class ShopResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)  # build directly from ORM objects

    id: uuid.UUID
    name: str
    category: str
    city: str
    brand_primary_color: str
    brand_secondary_color: str
    brand_font: str
    tone: str
    font_pairing: str | None = None
    logo_minio_key: str | None
    schedule_frequency: ScheduleFrequency
    created_at: datetime
    products: list[AssetResponse] = []
    logo_url: str | None = None  # presigned, public endpoint; filled by the API


OWNER_NOTE_LIMIT = 300


class CampaignGenerateRequest(ApiInput):
    shop_id: uuid.UUID
    format: CampaignFormat
    product_id: uuid.UUID | None = Field(
        default=None, description="Feature this product; default: the next one in rotation"
    )
    note: str | None = Field(
        default=None, max_length=OWNER_NOTE_LIMIT,
        description="Anything specific the owner wants in this draft",
    )  # fmt: skip


class CampaignQueuedResponse(BaseModel):
    campaign_id: uuid.UUID
    status: CampaignStatus


class CampaignVariantRequest(ApiInput):
    key: str = Field(description="One of the campaign's variant_keys")


class CampaignUpdate(ApiInput):
    """Reviewer edits before approval. Only the fields sent are changed."""

    caption: str | None = Field(default=None, min_length=1, max_length=CAPTION_LIMIT)
    hashtags: list[Annotated[str, Field(pattern=r"^#\w+$", max_length=60)]] | None = Field(
        default=None, max_length=10
    )


class CampaignReviewRequest(ApiInput):
    note: str | None = Field(default=None, max_length=500)


class CampaignResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    shop_id: uuid.UUID
    format: CampaignFormat
    status: CampaignStatus
    trigger: CampaignTrigger
    caption: str | None
    hashtags: list[str]
    minio_output_key: str | None
    media_url: str | None = None  # presigned, public endpoint; None for TWEET / not ready
    variant_keys: list[str] = []  # every rendered option; minio_output_key is the chosen one
    product_id: uuid.UUID | None = None  # the featured product
    owner_note: str | None = None  # what the owner asked for in this draft
    variant_urls: list[str] = []  # presigned, same order as variant_keys
    qa_feedback: str | None
    retry_count: int
    error_message: str | None
    scheduled_for: datetime | None
    review_note: str | None = None
    reviewed_at: datetime | None = None
    published_at: datetime | None = None
    created_at: datetime
    updated_at: datetime | None = None
    updated_at: datetime
