"""Strategy layer: CreativeDirectorAgent turns the three intelligence outputs into one
creative brief (hook, script, caption, hashtags, CTA, theme).

It is also where the QA retry loop re-enters the graph: when it runs after a failed QA
check, it receives `qa_feedback`, counts the retry, and must produce a revised brief.

MOCK_MODE=true builds the brief from a template; otherwise the LLM writes it, as JSON
validated against `CreativeBriefOut` (prompt: prompts/creative_director/v{N}.md).
"""

from __future__ import annotations

import json
from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field

from common.schemas import CampaignState, CreativeBrief
from common.settings import get_settings
from worker import llm
from worker.agents.base import USAGE, agent_node, estimate_tokens, simulate_llm_latency

MOCK_PROMPT_VERSION = "mock"
PROMPT_NAME = "creative_director"


def normalize_hashtag(tag: str) -> str:
    """'#chai lovers' / 'chai lovers' -> '#chailovers'. Models get this slightly wrong
    often enough that fixing it beats sending the reply back for a repair."""
    tag = "".join(tag.split()).lstrip("#")
    if not tag:
        raise ValueError("empty hashtag")
    return f"#{tag}"


Hashtag = Annotated[str, AfterValidator(normalize_hashtag)]


class CreativeBriefOut(BaseModel):
    """The LLM's output contract. Field descriptions end up in the JSON Schema that the
    model sees, so they double as instructions."""

    hook: str = Field(min_length=3, max_length=100, description="Opening line, <= 12 words")
    script: str = Field(min_length=10, max_length=1000, description="3 scenes, ' / ' separated")
    caption: str = Field(min_length=20, max_length=2200, description="Post caption with CTA")
    hashtags: list[Hashtag] = Field(min_length=2, max_length=5)
    cta: str = Field(min_length=3, max_length=60, description="Call to action, in the caption")
    theme: str = Field(min_length=3, max_length=80, description="Visual mood and colours")


def revision_notes(state: CampaignState) -> str:
    """Tell the model what QA rejected, so a retry is a revision rather than a re-roll."""
    if state.get("qa_passed") is not False:
        return ""
    previous = json.dumps(state.get("creative_brief", {}), ensure_ascii=False)
    return (
        "This is a revision. Quality review rejected the previous attempt because:\n"
        f"{state.get('qa_feedback') or 'unspecified'}\n"
        f"Previous brief:\n{previous}\nFix every listed problem."
    )


def _hashtag(text: str) -> str:
    return "#" + "".join(
        word.capitalize() for word in text.replace("/", " ").split() if word.isalnum()
    )


def mock_brief(state: CampaignState) -> dict:
    """Template-based brief built from the real intelligence outputs (no LLM call)."""
    brand = state["brand_catalog"]
    calendar = state.get("calendar_context", {})
    news = state.get("news_trend_context", {})
    festival = calendar.get("upcoming_festival") or "this week"
    offer = brand["offer"] or f"our {brand.get('category', 'shop')} favourites"

    hook = f"{festival} is {calendar.get('days_away', 0)} days away!"
    if news.get("safe_to_use") and news.get("local_hook"):
        hook += f" Plus {news['local_hook']}."
    cta = f"Visit {brand['name']} today"
    if note := (state.get("owner_note") or "").strip():
        hook = note  # mock mode has no model to interpret it: show it verbatim
    caption = f"{hook} Celebrate with {offer} at {brand['name']}, {brand.get('city', '')}. {cta}!"
    if state.get("qa_feedback"):
        caption = f"[Revised] {caption}"
    hashtags = [_hashtag(festival), _hashtag(brand["name"]), _hashtag(brand.get("city", ""))]
    return {
        "hook": hook,
        "script": f"Scene 1: {hook} / Scene 2: {offer} / Scene 3: {cta}",
        "caption": caption,
        "hashtags": [h for h in hashtags if len(h) > 1],
        "cta": cta,
        "theme": f"{festival} x {brand.get('tone', 'friendly')}",
    }


# Storage paths and render settings: meaningless (or misleading) to the model.
_NOT_FOR_LLM = {"asset_keys", "logo_key", "font_pairing", "featured_product_id"}


def owner_note_line(state: CampaignState) -> str:
    note = (state.get("owner_note") or "").strip()
    if not note:
        return "Owner's request for this draft: none."
    return f"Owner's request for this draft (follow it unless it breaks a rule above):\n{note}"


def as_json(value: object) -> str:
    return json.dumps(value or {}, ensure_ascii=False, indent=2)


def llm_brief(state: CampaignState) -> tuple[CreativeBrief, dict]:
    settings = get_settings()
    result = llm.get_llm_client().structured(
        llm.load_prompt(PROMPT_NAME),
        CreativeBriefOut,
        model=settings.llm_model_smart,
        variables={
            "target_format": state["target_format"],
            # asset_keys are storage paths: meaningless to the model, so left out.
            "brand_catalog": as_json(
                {k: v for k, v in state["brand_catalog"].items() if k not in _NOT_FOR_LLM}
            ),
            "calendar_context": as_json(state.get("calendar_context")),
            "news_trend_context": as_json(state.get("news_trend_context")),
            "owner_note": owner_note_line(state),
            "revision_notes": revision_notes(state),
        },
    )
    return CreativeBrief(**result.data.model_dump()), result.usage.as_record()


@agent_node("CreativeDirectorAgent")
def creative_director(state: CampaignState) -> dict:
    update: dict = {}
    if state.get("qa_passed") is False:
        # Re-entered from the QA critic: this is a retry.
        update["retry_count"] = state.get("retry_count", 0) + 1

    if not get_settings().mock_mode:
        brief, usage = llm_brief(state)
        return update | {"creative_brief": brief, "error": None, USAGE: usage}

    simulate_llm_latency()
    brief = mock_brief(state)
    prompt_text = json.dumps(
        {
            k: state.get(k)
            for k in ("calendar_context", "news_trend_context", "brand_catalog", "qa_feedback")
        }
    )
    update |= {
        "creative_brief": brief,
        "error": None,  # clear a production error from the previous attempt
        USAGE: {
            "prompt_version": MOCK_PROMPT_VERSION,
            "input_tokens": estimate_tokens(prompt_text),
            "output_tokens": estimate_tokens(json.dumps(brief)),
        },
    }
    return update
