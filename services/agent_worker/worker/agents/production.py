"""Production layer: one agent per output format, chosen by the router on target_format.

* ReelProductionAgent -> 1080x1920 MP4 in MinIO (LLM HTML/CSS/GSAP -> HyperFrames)
* StaticPostAgent     -> 1080x1080 PNG in MinIO (LLM HTML/CSS -> headless Chrome)
* CopyTweetAgent      -> text only (artifact_minio_key = None)

With MOCK_MODE=true there is no LLM call: the media is a brand-coloured FFmpeg encode and
the tweet is the brief's caption, trimmed. Prompts: prompts/{reel,static_post,copy_tweet}/.

Rendering happens in `{RENDER_SCRATCH_DIR}/{campaign_id}/`, the only local disk a worker
pod may use (stateless pods, DESIGN.md rule 1). The directory is removed afterwards, even
on failure, so a long-running pod does not slowly fill its disk.

Errors are written to state (`on_error="state"`) so the QA critic can trigger a retry.
"""

from __future__ import annotations

import functools
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_validator

from common.schemas import CampaignState
from common.settings import get_settings
from common.storage import get_storage, output_key
from worker import llm
from worker.agents.base import USAGE, agent_node, estimate_tokens
from worker.agents.creative import Hashtag, as_json, revision_notes
from worker.renderers import html_media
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


# --- Visual formats -----------------------------------------------------------------------


class PostDesignOut(BaseModel):
    css: str = Field(max_length=15000, description="Plain CSS for the elements in body")
    body: str = Field(min_length=20, max_length=15000, description="HTML inside #stage")

    @model_validator(mode="after")
    def _safe(self) -> PostDesignOut:
        problems = html_media.unsafe_fragment_problems(css=self.css, body=self.body)
        if problems:
            raise ValueError("; ".join(problems))
        return self


class ReelSceneOut(BaseModel):
    css: str = Field(max_length=15000, description="Plain CSS for the clips")
    body: str = Field(min_length=20, max_length=15000, description="Timed .clip elements")
    timeline_js: str = Field(min_length=10, max_length=15000, description="tl.from/to calls")

    @model_validator(mode="after")
    def _safe(self) -> ReelSceneOut:
        problems = html_media.unsafe_fragment_problems(
            css=self.css, body=self.body, js=self.timeline_js
        )
        if "tl." not in self.timeline_js:
            problems.append("timeline_js must add tweens to the existing `tl` timeline")
        if 'class="clip' not in self.body and "class='clip" not in self.body:
            problems.append('timed elements in body need class="clip"')
        if problems:
            raise ValueError("; ".join(problems))
        return self


def _mock_media(state: CampaignState, ext: str, content_type: str,
                render: Callable[[Path, str, str], Path]) -> dict:  # fmt: skip
    primary, secondary = state["brand_catalog"]["colors"]
    key = output_key(state["shop_id"], state["campaign_id"], ext)
    with scratch_dir(state["campaign_id"]) as tmp:
        out = render(tmp / f"output.{ext}", primary, secondary)
        # Retries reuse the same key, so a retry overwrites the rejected attempt.
        get_storage().upload_file(key, out, content_type)
    return {"artifact_minio_key": key}


def _llm_media(
    state: CampaignState,
    *,
    prompt_name: str,
    output_model: type[BaseModel],
    build_html: Callable[..., str],
    render: Callable[[Path, Path], Path],
    ext: str,
    content_type: str,
    needs_gsap: bool = False,
    extra_variables: dict[str, Any] | None = None,
) -> dict:
    """LLM writes the fragments -> template -> render -> upload, in the scratch dir."""
    settings = get_settings()
    brand = state["brand_catalog"]
    primary, secondary = brand["colors"]
    key = output_key(state["shop_id"], state["campaign_id"], ext)

    with scratch_dir(state["campaign_id"]) as tmp:
        job = tmp / "composition"  # only index.html + its assets: HyperFrames scans it
        job.mkdir(exist_ok=True)
        # Local preparation first: if it fails, no LLM tokens were spent.
        if needs_gsap:
            html_media.stage_gsap(job)
        image = html_media.stage_product_image(job, brand["asset_keys"])

        result = llm.get_llm_client().structured(
            llm.load_prompt(prompt_name),
            output_model,
            model=settings.llm_model_smart,
            variables={
                "shop_name": brand["name"],
                "primary": primary,
                "secondary": secondary,
                "font": brand["font"],
                "image_line": f"Product photo file: {image} (use exactly this name)"
                if image
                else "No product photo is available; use typography and shapes.",
                "creative_brief": as_json(state["creative_brief"]),
                "revision_notes": revision_notes(state),
                **(extra_variables or {}),
            },
        )
        usage = result.usage.as_record()
        try:
            html = build_html(**result.data.model_dump(), primary=primary,
                              secondary=secondary, font=brand["font"])  # fmt: skip
            (job / "index.html").write_text(html, encoding="utf-8")
            out = render(job, tmp / f"output.{ext}")
            get_storage().upload_file(key, out, content_type)
        except Exception as exc:
            # The tokens were spent even though the render failed: keep them on the
            # exception so agent_node still records the usage (and cost) of this attempt.
            exc.usage = usage  # type: ignore[attr-defined]
            raise
    return {"artifact_minio_key": key, USAGE: usage}


@agent_node("ReelProductionAgent", on_error="state")
def reel_agent(state: CampaignState) -> dict:
    if get_settings().mock_mode:
        return _mock_media(state, "mp4", "video/mp4", render_mock_reel)
    seconds = get_settings().reel_seconds
    return _llm_media(
        state,
        prompt_name="reel",
        output_model=ReelSceneOut,
        build_html=functools.partial(html_media.build_reel_html, seconds=seconds),
        render=html_media.render_reel,
        ext="mp4",
        content_type="video/mp4",
        needs_gsap=True,
        extra_variables={"seconds": seconds},
    )


@agent_node("StaticPostAgent", on_error="state")
def static_post_agent(state: CampaignState) -> dict:
    if get_settings().mock_mode:
        return _mock_media(state, "png", "image/png", render_mock_post)
    return _llm_media(
        state,
        prompt_name="static_post",
        output_model=PostDesignOut,
        build_html=html_media.build_post_html,
        render=html_media.render_post,
        ext="png",
        content_type="image/png",
    )


# --- Tweet -----------------------------------------------------------------------------------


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
