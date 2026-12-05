"""Production layer: one agent per output format, chosen by the router on target_format.

* ReelProductionAgent -> 1080x1920 MP4 in MinIO
* StaticPostAgent     -> 1080x1080 PNG in MinIO
* CopyTweetAgent      -> text only (artifact_minio_key = None); written by the LLM
                         unless MOCK_MODE=true (prompt: prompts/copy_tweet/v{N}.md)

Rendering happens in `{RENDER_SCRATCH_DIR}/{campaign_id}/`, the only local disk a worker
pod may use (stateless pods, DESIGN.md rule 1). The directory is removed afterwards, even
on failure, so a long-running pod does not slowly fill its disk.

Errors are written to state (`on_error="state"`) so the QA critic can trigger a retry.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from common.schemas import CampaignState
from common.settings import get_settings
from common.storage import get_storage, output_key
from worker import llm
from worker.agents.base import USAGE, agent_node, estimate_tokens
from worker.agents.creative import Hashtag, as_json, revision_notes
from worker.renderers.mock_media import render_mock_post, render_mock_reel

TWEET_LIMIT = 280
TWEET_PROMPT = "copy_tweet"


def tweet_length(text: str, hashtags: list[str]) -> int:
    """What X counts: the text, a space, then the hashtags separated by spaces."""
    return len(text) + (1 + len(" ".join(hashtags)) if hashtags else 0)


class TweetOut(BaseModel):
    text: str = Field(min_length=10, max_length=TWEET_LIMIT)
    hashtags: list[Hashtag] = Field(default_factory=list, max_length=2)

    @model_validator(mode="after")
    def _fits(self) -> TweetOut:
        # The exact count goes back to the model in the repair turn, so it knows by
        # how much to shorten instead of guessing.
        total = tweet_length(self.text, self.hashtags)
        if total > TWEET_LIMIT:
            raise ValueError(
                f"text + hashtags is {total} characters; shorten by at least "
                f"{total - TWEET_LIMIT} to fit the {TWEET_LIMIT} limit"
            )
        return self


@contextmanager
def scratch_dir(campaign_id: str) -> Iterator[Path]:
    path = Path(get_settings().render_scratch_dir) / campaign_id
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _render_and_upload(
    state: CampaignState, ext: str, content_type: str, render: Callable[[Path, str, str], Path]
) -> str:
    if not get_settings().mock_mode:
        raise NotImplementedError("LLM-authored HTML rendering arrives in Phase 2")
    primary, secondary = state["brand_catalog"]["colors"]
    key = output_key(state["shop_id"], state["campaign_id"], ext)
    with scratch_dir(state["campaign_id"]) as tmp:
        out = render(tmp / f"output.{ext}", primary, secondary)
        # Retries reuse the same key, so a retry overwrites the rejected attempt.
        get_storage().upload_file(key, out, content_type)
    return key


@agent_node("ReelProductionAgent", on_error="state")
def reel_agent(state: CampaignState) -> dict:
    return {"artifact_minio_key": _render_and_upload(state, "mp4", "video/mp4", render_mock_reel)}


@agent_node("StaticPostAgent", on_error="state")
def static_post_agent(state: CampaignState) -> dict:
    return {"artifact_minio_key": _render_and_upload(state, "png", "image/png", render_mock_post)}


def llm_tweet(state: CampaignState) -> dict:
    brand = state["brand_catalog"]
    result = llm.get_llm_client().structured(
        llm.load_prompt(TWEET_PROMPT),
        TweetOut,
        model=get_settings().llm_model_fast,
        variables={
            "shop_name": brand["name"],
            "tone": brand.get("tone", "friendly"),
            "creative_brief": as_json(state["creative_brief"]),
            "revision_notes": revision_notes(state),
        },
    )
    brief = dict(state["creative_brief"])
    brief["caption"], brief["hashtags"] = result.data.text, result.data.hashtags
    return {"creative_brief": brief, "artifact_minio_key": None,
            USAGE: result.usage.as_record()}  # fmt: skip


@agent_node("CopyTweetAgent", on_error="state")
def tweet_agent(state: CampaignState) -> dict:
    if not get_settings().mock_mode:
        return llm_tweet(state)
    brief = dict(state["creative_brief"])
    tags = " ".join(brief["hashtags"])
    room = TWEET_LIMIT - len(tags) - 1
    text = brief["caption"]
    if len(text) > room:
        text = text[: room - 1].rstrip() + "…"
    brief["caption"] = text
    return {
        "creative_brief": brief,
        "artifact_minio_key": None,
        USAGE: {
            "prompt_version": "mock",
            "input_tokens": estimate_tokens(state["creative_brief"]["caption"]),
            "output_tokens": estimate_tokens(text),
        },
    }
