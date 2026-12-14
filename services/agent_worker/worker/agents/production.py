"""Production layer: one agent per output format, chosen by the router on target_format.

* ReelProductionAgent -> 1080x1920 MP4 in MinIO (layout + GSAP -> HyperFrames)
* StaticPostAgent     -> 1080x1080 PNG in MinIO (layout -> headless Chrome)
* CopyTweetAgent      -> text only (artifact_minio_key = None)

Visuals come in two modes (VISUAL_MODE):
* "template" (default): the LLM picks one of our designed layouts and a colour scheme and
  writes short text for its slots (renderers/templates.py). Fonts and colours come from
  code, so even a small free model produces polished, readable media.
* "freeform": the LLM writes the HTML/CSS (and GSAP) fragments itself (the original
  path, prompts static_post/ and reel/), still with the bundled fonts.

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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from common.logger import get_logger
from common.schemas import TWEET_LIMIT, CampaignState, tweet_length
from common.settings import get_settings
from common.storage import get_storage, output_key, variant_key
from worker import llm
from worker.agents.base import USAGE, agent_node, estimate_tokens, simulate_llm_latency
from worker.agents.creative import Hashtag, as_json, revision_notes
from worker.renderers import fonts, html_media, music, templates, visual_qa
from worker.renderers.mock_media import RenderError, render_mock_post, render_mock_reel
from worker.renderers.music import Mood as MusicMood
from worker.renderers.palette import VARIANTS, Palette
from worker.renderers.photo import PreparedLogo, PreparedPhoto

log = get_logger(__name__)

TWEET_PROMPT = "copy_tweet"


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
        if not html_media.PRESET_CALL.search(self.timeline_js):
            problems.append(
                "timeline_js must animate with the presets (enter, exit, words, pulse, "
                "kenburns, float) or add tweens to the existing `tl` timeline"
            )
        if 'class="clip' not in self.body and "class='clip" not in self.body:
            problems.append('timed elements in body need class="clip"')
        if problems:
            raise ValueError("; ".join(problems))
        return self


PostLayoutName = Literal[tuple(templates.POST_LAYOUTS)]  # type: ignore[valid-type]
ReelLayoutName = Literal[tuple(templates.REEL_LAYOUTS)]  # type: ignore[valid-type]
Scheme = Literal[VARIANTS]  # type: ignore[valid-type]


@dataclass(frozen=True)
class JobAssets:
    """What was staged next to index.html before the LLM call."""

    photo: PreparedPhoto | None = None
    logo: PreparedLogo | None = None


class _SlotsOut(BaseModel):
    """Shared slot rules. Limits are generous on purpose: the layouts shrink text to fit,
    and every rejected reply costs another call against the free model's rate limit."""

    scheme: Scheme = Field(description="brand = shop colour background, light = pale, dark = deep")
    emphasis: str = Field(
        default="",
        max_length=40,
        description="1-3 words copied exactly from the headline/hook to highlight; empty for none",
    )
    badge: str = Field(
        default="",
        max_length=24,
        description="Tiny offer sticker from the "
        "brief, e.g. '20% OFF', 'NEW', '2 FOR 1'; empty if there is no offer",
    )
    cta: str = Field(min_length=2, max_length=36, description="Call to action, 2-5 words")

    def _drop_stray_emphasis(self, text: str) -> None:
        # Not a repairable error: the emphasis only decorates, so ignore a bad one.
        self.emphasis = self.emphasis.strip()
        if self.emphasis and self.emphasis.lower() not in " ".join(text.split()).lower():
            self.emphasis = ""


class PostLayoutOut(_SlotsOut):
    layout: PostLayoutName = Field(description="One of the layouts listed in the prompt")
    headline: str = Field(min_length=3, max_length=80, description="Big headline, <= 8 words")
    subline: str = Field(default="", max_length=140, description="One supporting line, <= 16 words")

    @model_validator(mode="after")
    def _emphasis(self) -> PostLayoutOut:
        self._drop_stray_emphasis(self.headline)
        return self


class ReelLayoutOut(_SlotsOut):
    layout: ReelLayoutName = Field(description="One of the layouts listed in the prompt")
    hook: str = Field(min_length=3, max_length=80, description="Opening line, <= 8 words")
    detail: str = Field(
        min_length=3,
        max_length=110,
        description="Product/offer line shown with the photo, <= 12 words",
    )

    music: MusicMood = Field(
        default="upbeat",
        description="Background music mood: upbeat, chill, festive, elegant or none",
    )

    @model_validator(mode="after")
    def _emphasis(self) -> ReelLayoutOut:
        self._drop_stray_emphasis(self.hook)
        return self


def _template_brand(job: Path, brand: dict, assets: JobAssets) -> templates.Brand:
    primary, secondary = brand["colors"]
    pair = fonts.pick_fonts(brand["font"], brand.get("tone", ""), brand.get("font_pairing"))
    photo, logo = assets.photo, assets.logo
    return templates.Brand(
        name=brand["name"],
        palette=Palette.from_brand(primary, secondary),
        fonts=pair,
        font_css=fonts.stage_fonts(job, pair.families),
        photo=photo.photo if photo else None,
        cutout=photo.cutout if photo else None,
        focus=photo.focus if photo else (50.0, 50.0),
        logo=logo.file if logo else None,
        logo_on_dark=bool(logo and logo.light),
    )


def build_template_post(data: PostLayoutOut, *, job: Path, brand: dict, assets: JobAssets) -> str:
    log.info("post_layout", layout=data.layout, scheme=data.scheme)
    copy = templates.PostCopy(headline=data.headline, emphasis=data.emphasis,
                              subline=data.subline, badge=data.badge, cta=data.cta)  # fmt: skip
    return templates.build_post(data.layout, data.scheme, copy, _template_brand(job, brand, assets))


def alternate_posts(data: PostLayoutOut, *, job: Path, brand: dict, assets: JobAssets) -> list[str]:
    """The same text in other layouts, for the reviewer to choose from (no extra LLM call)."""
    count = get_settings().post_variants - 1
    if count < 1:
        return []
    copy = templates.PostCopy(headline=data.headline, emphasis=data.emphasis,
                              subline=data.subline, badge=data.badge, cta=data.cta)  # fmt: skip
    template_brand = _template_brand(job, brand, assets)
    return [
        templates.build_post(layout, scheme, copy, template_brand)
        for layout, scheme in templates.alternate_layouts(
            data.layout, data.scheme, copy, template_brand, count
        )
    ]


def build_template_reel(data: ReelLayoutOut, *, job: Path, brand: dict, assets: JobAssets,
                        seconds: int) -> str:  # fmt: skip
    log.info("reel_layout", layout=data.layout, scheme=data.scheme, music=data.music)
    copy = templates.ReelCopy(hook=data.hook, detail=data.detail, cta=data.cta,
                              emphasis=data.emphasis, badge=data.badge)  # fmt: skip
    return templates.build_reel(data.layout, data.scheme, copy,
                                _template_brand(job, brand, assets), seconds=seconds)  # fmt: skip


def _freeform_fonts(job: Path, brand: dict) -> dict[str, str]:
    pair = fonts.pick_fonts(brand["font"], brand.get("tone", ""), brand.get("font_pairing"))
    primary, secondary = brand["colors"]
    return {"primary": primary, "secondary": secondary, "font": pair.display,
            "font_css": fonts.stage_fonts(job, pair.families)}  # fmt: skip


def build_freeform_post(data: PostDesignOut, *, job: Path, brand: dict, assets: JobAssets) -> str:
    return html_media.build_post_html(**data.model_dump(), **_freeform_fonts(job, brand))


def build_freeform_reel(data: ReelSceneOut, *, job: Path, brand: dict, assets: JobAssets,
                        seconds: int) -> str:  # fmt: skip
    return html_media.build_reel_html(**data.model_dump(), **_freeform_fonts(job, brand),
                                      seconds=seconds)  # fmt: skip


def with_music(data: BaseModel, video: Path, *, brand: dict, seconds: int) -> Path:
    """Mux a music bed under a rendered Reel, timed to its act changes."""
    mood = getattr(data, "music", None) or music.mood_for_tone(brand.get("tone", ""))
    if not get_settings().reel_music or mood == "none":
        return video
    beats = templates.Beats.for_length(seconds)
    return music.add_music(video, video.with_name("output-music.mp4"), mood=mood,
                           seconds=seconds, cues=[beats.t1, beats.t2])  # fmt: skip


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
    finish: Callable[..., Path] | None = None,
    audit_times: list[float] | None = None,
    alternates: Callable[..., list[str]] | None = None,
) -> dict:
    """LLM writes the slots/fragments -> page -> render -> upload, in the scratch dir."""
    settings = get_settings()
    brand = state["brand_catalog"]
    primary, secondary = brand["colors"]
    key = output_key(state["shop_id"], state["campaign_id"], ext)
    size = html_media.REEL_SIZE if ext == "mp4" else html_media.POST_SIZE

    with scratch_dir(state["campaign_id"]) as tmp:
        job = tmp / "composition"  # only index.html + its assets: HyperFrames scans it
        job.mkdir(exist_ok=True)
        # Local preparation first: if it fails, no LLM tokens were spent.
        if needs_gsap:
            html_media.stage_gsap(job)
        photo = html_media.stage_product_image(job, brand["asset_keys"])
        assets = JobAssets(photo, html_media.stage_logo(job, brand.get("logo_key")))
        image = photo.photo if photo else None

        result = llm.get_llm_client().structured(
            llm.load_prompt(prompt_name),
            output_model,
            model=settings.llm_model_smart,
            variables={
                "shop_name": brand["name"],
                "tone": brand.get("tone", "friendly"),
                "primary": primary,
                "secondary": secondary,
                "font": brand["font"],
                "image_line": f"Product photo file: {image} (use exactly this name)"
                if image
                else "No product photo is available; use typography and shapes.",
                "photo_line": _photo_line(photo),
                "creative_brief": as_json(state["creative_brief"]),
                "revision_notes": revision_notes(state),
                **(extra_variables or {}),
            },
        )
        usage = result.usage.as_record()
        try:
            html = build_html(result.data, job=job, brand=brand, assets=assets)
            (job / "index.html").write_text(html, encoding="utf-8")
            _visual_check(job, size, audit_times)  # before spending time on the render
            out = render(job, tmp / f"output.{ext}")
            _blank_check(out, audit_times)
            if finish:
                out = finish(result.data, out)
            get_storage().upload_file(key, out, content_type)
            keys = [key]
            pages = []
            if alternates:
                pages = alternates(result.data, job=job, brand=brand, assets=assets)
            for n, page in enumerate(pages, start=2):
                alt = _render_alternate(page, job, tmp / f"output-v{n}.{ext}", size, render)
                if alt:
                    alt_key = variant_key(state["shop_id"], state["campaign_id"], n, ext)
                    get_storage().upload_file(alt_key, alt, content_type)
                    keys.append(alt_key)
        except Exception as exc:
            # The tokens were spent even though the render failed: keep them on the
            # exception so agent_node still records the usage (and cost) of this attempt.
            exc.usage = usage  # type: ignore[attr-defined]
            raise
    return {"artifact_minio_key": key, "variant_keys": keys, USAGE: usage}


def _visual_check(job: Path, size: tuple[int, int], times: list[float] | None) -> None:
    if not get_settings().visual_qa:
        return
    problems = visual_qa.audit_page(job, size, times)
    if problems:
        raise RenderError(
            "Visual QA: " + "; ".join(problems) + ". Use shorter text so everything fits."
        )


def _blank_check(media: Path, times: list[float] | None) -> None:
    if get_settings().visual_qa and (problems := visual_qa.blank_problems(media, times)):
        raise RenderError("Visual QA: " + "; ".join(problems))


def _render_alternate(page: str, job: Path, out: Path, size: tuple[int, int],
                      render: Callable[[Path, Path], Path]) -> Path | None:  # fmt: skip
    """An optional extra layout: dropped (never retried) if it fails QA or rendering."""
    try:
        (job / "index.html").write_text(page, encoding="utf-8")
        _visual_check(job, size, None)
        result = render(job, out)
        _blank_check(result, None)
        return result
    except Exception as exc:
        log.info("variant_dropped", reason=str(exc)[:300])
        return None


def _photo_line(photo: PreparedPhoto | None) -> str:
    if photo is None:
        return ("No product photo is available (layouts show the shop's initial instead), "
                "so prefer layouts that do not depend on the photo.")  # fmt: skip
    if photo.cutout:
        return (
            "A product photo is available, and a clean cutout of the product, so layouts "
            "can float the product on the brand colours (showcase is ideal)."
        )
    return "A product photo is available (no clean cutout, so prefer photo layouts)."


@agent_node("ReelProductionAgent", on_error="state")
def reel_agent(state: CampaignState) -> dict:
    settings = get_settings()
    if settings.mock_mode:
        simulate_llm_latency()
        return _mock_media(state, "mp4", "video/mp4", render_mock_reel)
    seconds = settings.reel_seconds
    if settings.visual_mode == "freeform":
        prompt, model, build = "reel", ReelSceneOut, build_freeform_reel
        times = [round(seconds * f, 2) for f in (0.25, 0.55, 0.9)]
    else:
        prompt, model, build = "reel_layout", ReelLayoutOut, build_template_reel
        times = templates.Beats.for_length(seconds).audit_times()
    return _llm_media(
        state,
        prompt_name=prompt,
        output_model=model,
        build_html=functools.partial(build, seconds=seconds),
        render=html_media.render_reel,
        ext="mp4",
        content_type="video/mp4",
        needs_gsap=True,
        finish=functools.partial(with_music, brand=state["brand_catalog"], seconds=seconds),
        audit_times=times,
        extra_variables={
            "seconds": seconds,
            "layouts": templates.layout_menu(templates.REEL_LAYOUTS),
        },  # fmt: skip
    )


@agent_node("StaticPostAgent", on_error="state")
def static_post_agent(state: CampaignState) -> dict:
    settings = get_settings()
    if settings.mock_mode:
        simulate_llm_latency()
        return _mock_media(state, "png", "image/png", render_mock_post)
    alternates = None
    if settings.visual_mode == "freeform":
        prompt, model, build = "static_post", PostDesignOut, build_freeform_post
    else:
        prompt, model, build = "post_layout", PostLayoutOut, build_template_post
        alternates = alternate_posts
    return _llm_media(
        state,
        prompt_name=prompt,
        output_model=model,
        build_html=build,
        render=html_media.render_post,
        ext="png",
        content_type="image/png",
        alternates=alternates,
        extra_variables={"layouts": templates.layout_menu(templates.POST_LAYOUTS)},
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
    simulate_llm_latency()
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
