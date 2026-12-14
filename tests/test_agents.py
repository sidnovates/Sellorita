"""LangGraph pipeline + Celery task tests (MOCK_MODE=true).

Tasks run in-process with `.apply()` (Celery's eager call: no broker, no worker), against
the real test database and test bucket from conftest.py and a real FFmpeg encode.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from redis.exceptions import RedisError

from common.db import session_scope
from common.logger import configure_logging
from common.models import Campaign, ProductOffer, Shop
from common.schemas import (
    CampaignFormat,
    CampaignStatus,
    CampaignTrigger,
    ScheduleFrequency,
)
from common.settings import get_settings
from worker import tasks
from worker.agents import intelligence
from worker.graph import build_graph
from worker.renderers.mock_media import probe
from worker.tasks import run_campaign_pipeline, schedule_due_campaigns

# --- Fixtures ---------------------------------------------------------------------------------


@pytest.fixture
def settings_env(monkeypatch, tmp_path):
    """Set env vars for one test and rebuild the cached Settings around it."""

    def apply(**values):
        for key, value in values.items():
            monkeypatch.setenv(key.upper(), str(value))
        get_settings.cache_clear()

    apply(mock_mode="true", mock_reel_seconds=1, render_scratch_dir=tmp_path / "scratch")
    yield apply
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture
def shop(clean_tables, test_bucket, settings_env) -> Shop:
    with session_scope() as session:
        shop = Shop(
            name="Chai Corner",
            category="cafe",
            city="Bengaluru",
            brand_primary_color="#7B3F00",
            brand_secondary_color="#F5DEB3",
            brand_font="Poppins",
            tone="friendly",
            schedule_frequency=ScheduleFrequency.DAILY,
            products=[
                ProductOffer(title="Masala chai", discount_text="20% off", minio_image_key="a.jpg"),
                ProductOffer(title="Samosa", minio_image_key="b.jpg"),
            ],
        )
        session.add(shop)
    return shop


def make_campaign(shop: Shop, fmt: CampaignFormat, **fields) -> str:
    with session_scope() as session:
        campaign = Campaign(id=uuid.uuid4(), shop_id=shop.id, format=fmt, **fields)
        session.add(campaign)
    return str(campaign.id)


def run(campaign_id: str) -> Campaign:
    result = run_campaign_pipeline.apply(args=[campaign_id])
    assert result.successful(), result.traceback
    with session_scope() as session:
        return session.get(Campaign, uuid.UUID(campaign_id))


# --- Pure units -------------------------------------------------------------------------------


def test_graph_has_design_nodes():
    nodes = set(build_graph().compile().get_graph().nodes)
    assert {"calendar", "news", "brand", "creative_director", "reel", "static_post",
            "tweet", "qa_critic", "mark_failed"} <= nodes  # fmt: skip


def test_calendar_picks_next_festival_or_weekend():
    assert intelligence.calendar_context_for(date(2026, 11, 1)) == {
        "date": "2026-11-01",
        "upcoming_festival": "Diwali",
        "days_away": 7,
    }
    # Nothing in the table within 45 days of this date: fall back to the next Saturday.
    ctx = intelligence.calendar_context_for(date(2026, 6, 10))  # a Wednesday
    assert ctx["upcoming_festival"] == "Weekend" and ctx["days_away"] == 3


# --- Pipeline outcomes ------------------------------------------------------------------------


def test_tweet_reaches_pending_review_with_llmops_metadata(shop):
    campaign = run(make_campaign(shop, CampaignFormat.TWEET))

    assert campaign.status is CampaignStatus.PENDING_REVIEW
    assert campaign.minio_output_key is None
    assert "Chai Corner" in campaign.caption
    assert len(campaign.caption) + 1 + len(" ".join(campaign.hashtags)) <= 280
    assert campaign.retry_count == 0 and campaign.error_message is None

    meta = campaign.agent_metadata
    assert {u["agent"] for u in meta["llm_usage"]} == {"CreativeDirectorAgent", "CopyTweetAgent"}
    assert all(u["input_tokens"] > 0 for u in meta["llm_usage"])
    assert meta["prompt_versions"]["CreativeDirectorAgent"] == "mock"
    assert meta["brand_catalog"]["offer"] == "Masala chai - 20% off"
    assert meta["calendar_context"]["date"] == datetime.now(UTC).date().isoformat()


def test_featured_product_rotates_between_campaigns(shop):
    first = run(make_campaign(shop, CampaignFormat.TWEET)).agent_metadata["brand_catalog"]
    second = run(make_campaign(shop, CampaignFormat.TWEET)).agent_metadata["brand_catalog"]
    assert first["offer"].startswith("Masala chai")
    assert second["offer"] == "Samosa"


def test_picked_product_is_featured_instead_of_the_next_in_line(shop):
    samosa = next(p for p in shop.products if p.title == "Samosa")
    campaign = run(make_campaign(shop, CampaignFormat.TWEET, product_id=samosa.id))
    assert campaign.agent_metadata["brand_catalog"]["offer"] == "Samosa"
    # Rotation carries on: Samosa was just featured, so Masala chai is next.
    following = run(make_campaign(shop, CampaignFormat.TWEET))
    assert following.agent_metadata["brand_catalog"]["offer"].startswith("Masala chai")
    assert following.product_id is not None  # the rotation's pick is recorded too


def test_owner_note_steers_the_mock_brief(shop):
    campaign = run(make_campaign(shop, CampaignFormat.TWEET, owner_note="Open till midnight!"))
    assert campaign.agent_metadata["creative_brief"]["hook"] == "Open till midnight!"


def test_reel_uploads_playable_1080x1920_mp4_and_cleans_scratch(shop, test_bucket, tmp_path):
    campaign_id = make_campaign(shop, CampaignFormat.REEL)
    campaign = run(campaign_id)

    assert campaign.status is CampaignStatus.PENDING_REVIEW
    assert campaign.minio_output_key == f"shops/{shop.id}/outputs/{campaign_id}.mp4"
    local = tmp_path / "check.mp4"
    test_bucket.download_file(campaign.minio_output_key, local)
    assert probe(local) == {"codec_name": "h264", "width": 1080, "height": 1920}
    assert not (tmp_path / "scratch" / campaign_id).exists()


def test_static_post_uploads_1080x1080_png(shop, test_bucket, tmp_path):
    campaign = run(make_campaign(shop, CampaignFormat.STATIC_POST))
    assert campaign.minio_output_key.endswith(".png")
    local = tmp_path / "check.png"
    test_bucket.download_file(campaign.minio_output_key, local)
    assert probe(local) == {"codec_name": "png", "width": 1080, "height": 1080}


# --- QA retry loop and failure paths -------------------------------------------------------------


def test_qa_rejection_retries_with_feedback_then_passes(shop, settings_env):
    settings_env(mock_qa_failures=1)
    campaign = run(make_campaign(shop, CampaignFormat.TWEET))

    assert campaign.status is CampaignStatus.PENDING_REVIEW
    assert campaign.retry_count == 1
    assert campaign.caption.startswith("[Revised]")  # the director saw the feedback
    agents = [u["agent"] for u in campaign.agent_metadata["llm_usage"]]
    assert agents.count("CreativeDirectorAgent") == 2


def test_qa_retries_are_bounded_then_campaign_fails(shop, settings_env):
    settings_env(mock_qa_failures=99)
    campaign = run(make_campaign(shop, CampaignFormat.REEL))

    assert campaign.status is CampaignStatus.FAILED
    assert campaign.retry_count == 2  # 3 attempts in total, then mark_failed
    assert "after 2 retries" in campaign.error_message
    assert campaign.minio_output_key is None  # rejected media is not offered for review


def test_render_failure_is_retried_then_fails_with_reason(shop, settings_env):
    settings_env(ffmpeg_binary="definitely-not-ffmpeg")
    campaign = run(make_campaign(shop, CampaignFormat.REEL))
    assert campaign.status is CampaignStatus.FAILED
    assert "not found" in campaign.error_message
    assert campaign.retry_count == 2


def test_fatal_pipeline_error_marks_failed_instead_of_stuck(shop, monkeypatch):
    class Broken:
        def invoke(self, _):
            raise RuntimeError("boom")

    monkeypatch.setattr(tasks, "get_pipeline", lambda: Broken())
    campaign = run(make_campaign(shop, CampaignFormat.TWEET))
    assert campaign.status is CampaignStatus.FAILED
    assert "boom" in campaign.error_message


def _flaky_pipeline(monkeypatch, failures: int) -> list[int]:
    """get_pipeline() whose first `failures` runs hit a (simulated) DB outage."""
    from sqlalchemy.exc import OperationalError

    real, calls = tasks.get_pipeline, []

    class Flaky:
        def invoke(self, state):
            calls.append(1)
            if len(calls) <= failures:
                raise OperationalError("SELECT 1", {}, ConnectionError("server closed"))
            return real().invoke(state)

    monkeypatch.setattr(tasks, "get_pipeline", lambda: Flaky())
    return calls


def test_transient_db_error_is_retried_not_failed(shop, monkeypatch):
    calls = _flaky_pipeline(monkeypatch, failures=1)
    campaign_id = make_campaign(shop, CampaignFormat.TWEET)
    run_campaign_pipeline.apply(args=[campaign_id])  # eager mode runs retries inline
    with session_scope() as session:
        assert session.get(Campaign, uuid.UUID(campaign_id)).status is CampaignStatus.PENDING_REVIEW
    assert len(calls) == 2


def test_exhausted_retries_mark_campaign_failed(shop, monkeypatch):
    calls = _flaky_pipeline(monkeypatch, failures=99)
    campaign_id = make_campaign(shop, CampaignFormat.TWEET)
    run_campaign_pipeline.apply(args=[campaign_id])
    with session_scope() as session:
        campaign = session.get(Campaign, uuid.UUID(campaign_id))
        assert campaign.status is CampaignStatus.FAILED
        assert "OperationalError" in campaign.error_message
    assert len(calls) == 6  # first attempt + max_retries=5


def test_optional_agents_degrade_instead_of_failing(shop, monkeypatch):
    def no_news(*_):
        raise TimeoutError("news API down")

    monkeypatch.setattr(intelligence, "mock_trends", no_news)
    monkeypatch.setattr(intelligence, "today", lambda: date(2031, 1, 1))  # cache miss
    campaign = run(make_campaign(shop, CampaignFormat.TWEET))
    assert campaign.status is CampaignStatus.PENDING_REVIEW
    assert campaign.agent_metadata["news_trend_context"]["safe_to_use"] is False


def test_pipeline_works_without_redis_cache(shop, monkeypatch):
    class DeadRedis:
        def get(self, *_):
            raise RedisError("connection refused")

        set = get

    monkeypatch.setattr("worker.cache.get_cache", lambda: DeadRedis())
    assert run(make_campaign(shop, CampaignFormat.TWEET)).status is CampaignStatus.PENDING_REVIEW


# --- Idempotency ---------------------------------------------------------------------------------


def test_finished_campaign_is_not_regenerated_on_redelivery(shop):
    campaign_id = make_campaign(shop, CampaignFormat.TWEET, status=CampaignStatus.APPROVED)
    assert run_campaign_pipeline.apply(args=[campaign_id]).get() == "APPROVED"
    with session_scope() as session:
        assert session.get(Campaign, uuid.UUID(campaign_id)).caption is None


def test_unknown_campaign_is_ignored(shop):
    assert run_campaign_pipeline.apply(args=[str(uuid.uuid4())]).get() == "NOT_FOUND"


# --- Scheduler -----------------------------------------------------------------------------------


@pytest.fixture
def enqueued(monkeypatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(
        run_campaign_pipeline, "apply_async", lambda args, task_id: calls.append(task_id)
    )
    return calls


def test_scheduler_creates_one_campaign_per_due_shop(shop, enqueued):
    assert schedule_due_campaigns.apply().get() == 1
    assert schedule_due_campaigns.apply().get() == 0  # just scheduled: not due again yet

    with session_scope() as session:
        (campaign,) = session.query(Campaign).all()
        assert str(campaign.id) == enqueued[0]
        assert campaign.trigger is CampaignTrigger.SCHEDULED
        assert campaign.format is CampaignFormat.REEL  # first in the rotation
        assert campaign.status is CampaignStatus.QUEUED


def test_scheduler_respects_frequency_and_rotates_format(shop, enqueued):
    now = datetime.now(UTC)
    make_campaign(shop, CampaignFormat.REEL, trigger=CampaignTrigger.SCHEDULED,
                  scheduled_for=now - timedelta(hours=25))  # fmt: skip
    with session_scope() as session:
        weekly = Shop(name="Slow Salon", category="salon", city="Pune",
                      brand_primary_color="#000000", brand_secondary_color="#FFFFFF",
                      brand_font="Inter", tone="premium",
                      schedule_frequency=ScheduleFrequency.TWICE_WEEKLY)  # fmt: skip
        session.add(weekly)
        session.flush()
        session.add(Campaign(shop_id=weekly.id, format=CampaignFormat.REEL,
                             trigger=CampaignTrigger.SCHEDULED,
                             scheduled_for=now - timedelta(days=1)))  # fmt: skip

    assert schedule_due_campaigns.apply().get() == 1  # only the DAILY shop is due
    with session_scope() as session:
        newest = session.get(Campaign, uuid.UUID(enqueued[0]))
        assert newest.shop_id == shop.id
        assert newest.format is CampaignFormat.STATIC_POST  # second in the rotation


# --- Observability -------------------------------------------------------------------------------


def test_every_agent_logs_a_structured_line(shop, capsys):
    configure_logging(service_name="agent-worker", json_logs=True)
    campaign_id = make_campaign(shop, CampaignFormat.STATIC_POST)
    capsys.readouterr()
    run(campaign_id)

    records = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    nodes = [r for r in records if r["event"] == "agent_node_completed"]
    assert {r["agent_name"] for r in nodes} == {
        "CalendarCulturalAgent", "NewsTrendAgent", "BrandCatalogAgent",
        "CreativeDirectorAgent", "StaticPostAgent", "QACriticAgent",
    }  # fmt: skip
    assert all(r["campaign_id"] == campaign_id and "duration_ms" in r for r in nodes)
    assert all(r["service"] == "agent-worker" for r in nodes)

    (done,) = [r for r in records if r["event"] == "campaign_completed"]
    assert done["status"] == "PENDING_REVIEW" and done["total_input_tokens"] > 0


# --- Real-LLM mode (MOCK_MODE=false) with a scripted fake API ---------------------------------
#
# Everything outside the process is faked: the LLM API (httpx.MockTransport), weather and
# headlines (monkeypatched sources), and HyperFrames/Chrome (render functions replaced by
# the FFmpeg mock renderers). The graph, DB, MinIO and the agents' own logic are real.


def _brief(caption: str = "Diwali is near! Masala chai at 20% off at Chai Corner. Drop by today!"):
    return {"hook": "Diwali is near!", "script": "Lamps / Chai pour / Visit today",
            "caption": caption, "hashtags": ["#Diwali", "chai lovers"],
            "cta": "Drop by today", "theme": "warm amber festive"}  # fmt: skip


SAFE_TREND = {"local_hook": "the first cool evening in Bengaluru", "safe_to_use": True,
              "reason": "pleasant weather"}  # fmt: skip
POST = {"css": "#t{position:absolute;top:600px;color:#fff;font-size:80px}",
        "body": '<img src="product.jpg" alt=""><div id="t">Chai Corner: 20% off</div>'}  # fmt: skip
POST_SLOTS = {"layout": "split", "scheme": "brand", "headline": "Diwali chai, 20% off",
              "emphasis": "20% off", "subline": "Masala chai with fresh ginger, all week.",
              "badge": "20% OFF", "cta": "Drop by today"}  # fmt: skip
REEL_SLOTS = {"layout": "kinetic", "scheme": "dark", "hook": "Diwali is near, chai is ready",
              "emphasis": "chai", "detail": "Masala chai at 20% off all week",
              "badge": "20% OFF", "cta": "Drop by today"}  # fmt: skip
REEL = {
    "css": "#hook{top:200px;font-size:96px}",
    "body": '<h1 id="hook" class="clip" data-start="0" data-duration="5" '
    'data-track-index="0">Chai Corner</h1>',
    "timeline_js": 'tl.from("#hook", {opacity: 0, duration: 1}, 0);',
}


class FakeLLM:
    """Replies come from `script[<output schema name>]`, in order. A schema with an empty
    list falls back to `defaults`. Each request body is kept in `requests[schema]`."""

    def __init__(self) -> None:
        self.script: dict[str, list] = {}
        self.defaults = {"NewsTrendOut": SAFE_TREND, "CreativeBriefOut": _brief()}
        self.requests: dict[str, list[dict]] = {}

    def handler(self, request):
        import httpx

        body = json.loads(request.content)
        name = body["response_format"]["json_schema"]["name"]
        self.requests.setdefault(name, []).append(body)
        queue = self.script.get(name) or []
        reply = queue.pop(0) if queue else self.defaults[name]
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(reply)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 400, "completion_tokens": 90, "cost": 0.0005},
        })  # fmt: skip

    def user_prompt(self, name: str, index: int = 0) -> str:
        return self.requests[name][index]["messages"][1]["content"]


@pytest.fixture
def fake_llm(settings_env, monkeypatch, tmp_path) -> FakeLLM:
    import httpx

    import worker.llm
    from worker import sources
    from worker.llm import LLMClient

    gsap = tmp_path / "gsap.min.js"
    gsap.write_text("/* stand-in */")
    settings_env(mock_mode="false", llm_api_key="sk-test", llm_max_attempts=1,
                 gsap_js_path=gsap, reel_seconds=5)  # fmt: skip
    monkeypatch.setattr(sources, "fetch_weather", lambda city: "clear sky, 18-27°C")
    monkeypatch.setattr(sources, "fetch_headlines", lambda city, day: ["Bengaluru FC win derby"])

    from worker.cache import get_cache

    try:
        get_cache().flushdb()  # the cache is per session; each test starts without trends
    except Exception:
        pass
    fake = FakeLLM()
    transport = httpx.MockTransport(fake.handler)
    client = LLMClient(get_settings(), transport=transport, sleep=lambda _: None)
    monkeypatch.setattr(worker.llm, "get_llm_client", lambda: client)
    return fake


@pytest.fixture
def product_photo(shop):
    """The shop fixture's featured product, as a real object in the test bucket."""
    from common.storage import get_storage

    get_storage().upload_bytes("a.jpg", b"\xff\xd8\xff fake jpeg", "image/jpeg")


@pytest.fixture
def fake_renderers(monkeypatch):
    """Replace HyperFrames/Chrome with the FFmpeg mock renderers; record each job folder
    (its index.html and files) at the moment of rendering."""
    from worker.renderers import html_media
    from worker.renderers.mock_media import RenderError, render_mock_post, render_mock_reel

    seen: list[dict] = []
    failures = {"count": 0}

    def recorder(mock_render):
        def render(job_dir, out_path):
            seen.append({"html": (job_dir / "index.html").read_text(encoding="utf-8"),
                         "files": sorted(p.name for p in job_dir.iterdir())})  # fmt: skip
            if failures["count"]:
                failures["count"] -= 1
                raise RenderError("chrome exited 1: boom")
            return mock_render(out_path, "#7B3F00", "#F5DEB3")

        return render

    monkeypatch.setattr(html_media, "render_post", recorder(render_mock_post))
    monkeypatch.setattr(html_media, "render_reel", recorder(render_mock_reel))
    # Chrome may not be installed here, and the mock renders are flat colour on purpose.
    from worker.renderers import visual_qa

    monkeypatch.setattr(visual_qa, "audit_page", lambda job, size, times=None: [])
    monkeypatch.setattr(visual_qa, "blank_problems", lambda media, times=None: [])
    return seen, failures


def test_real_mode_owner_note_reaches_the_creative_director(shop, fake_llm):
    run(make_campaign(shop, CampaignFormat.TWEET, owner_note="Make it about Christmas"))
    prompt = fake_llm.user_prompt("CreativeBriefOut")
    assert "Owner's request for this draft" in prompt and "Make it about Christmas" in prompt
    assert "asset_keys" not in prompt and "logo_key" not in prompt  # no storage paths


def test_real_mode_tweet_uses_llm_output_and_records_cost(shop, fake_llm):
    fake_llm.script["TweetOut"] = [{"text": "Diwali glow + 20% off masala chai at Chai Corner ☕",
                                    "hashtags": ["#Diwali", "#ChaiCorner"]}]  # fmt: skip
    campaign = run(make_campaign(shop, CampaignFormat.TWEET))

    assert campaign.status is CampaignStatus.PENDING_REVIEW, campaign.error_message
    assert campaign.caption == "Diwali glow + 20% off masala chai at Chai Corner ☕"
    assert campaign.hashtags == ["#Diwali", "#ChaiCorner"]
    usage = {u["agent"]: u for u in campaign.agent_metadata["llm_usage"]}
    assert set(usage) == {"NewsTrendAgent", "CreativeDirectorAgent", "CopyTweetAgent"}
    assert all(u["cost_usd"] == 0.0005 for u in usage.values())
    assert {a: u["prompt_version"] for a, u in usage.items()} == {
        "NewsTrendAgent": "v1", "CreativeDirectorAgent": "v2", "CopyTweetAgent": "v1",
    }  # fmt: skip
    assert usage["CreativeDirectorAgent"]["model"] == get_settings().llm_model_smart
    # The director saw the shop, the date context and the trend, but no storage keys.
    director_prompt = fake_llm.user_prompt("CreativeBriefOut")
    assert "Chai Corner" in director_prompt and "Masala chai" in director_prompt
    assert "the first cool evening in Bengaluru" in director_prompt
    assert "asset_keys" not in director_prompt


def test_real_mode_qa_feedback_reaches_the_llm_on_retry(shop, fake_llm):
    fake_llm.script["TweetOut"] = [
        {"text": "Big Diwali chai offer, today only!", "hashtags": []},  # no brand name
        {"text": "Big Diwali chai offer at Chai Corner, today only!", "hashtags": []},
    ]
    campaign = run(make_campaign(shop, CampaignFormat.TWEET))

    assert campaign.status is CampaignStatus.PENDING_REVIEW
    assert campaign.retry_count == 1
    retry_prompt = fake_llm.user_prompt("CreativeBriefOut", 1)
    assert "Quality review rejected" in retry_prompt
    assert "does not mention the brand name" in retry_prompt


def test_real_mode_llm_outage_retries_the_task(shop, fake_llm):
    import httpx

    fake_llm.script["CreativeBriefOut"] = [httpx.Response(503, text="overloaded")]
    fake_llm.script["TweetOut"] = [{"text": "Chai Corner: Diwali chai, 20% off!", "hashtags": []}]
    campaign = run(make_campaign(shop, CampaignFormat.TWEET))
    assert campaign.status is CampaignStatus.PENDING_REVIEW  # retried, not FAILED


def test_real_mode_unfixable_output_fails_tweet_via_qa(shop, fake_llm):
    fake_llm.script["TweetOut"] = [{"oops": 1}] * 6  # invalid, and invalid again after repair
    campaign = run(make_campaign(shop, CampaignFormat.TWEET))
    assert campaign.status is CampaignStatus.FAILED
    assert "CopyTweetAgent" in campaign.error_message


# News / trends


def test_unsafe_news_is_dropped_but_weather_kept(shop, fake_llm):
    fake_llm.script["NewsTrendOut"] = [{"local_hook": "", "safe_to_use": False,
                                        "reason": "only crime news"}]  # fmt: skip
    fake_llm.script["TweetOut"] = [{"text": "Chai Corner: Diwali chai, 20% off!", "hashtags": []}]
    campaign = run(make_campaign(shop, CampaignFormat.TWEET))

    trend = campaign.agent_metadata["news_trend_context"]
    assert trend == {"local_hook": "", "weather": "clear sky, 18-27°C", "safe_to_use": False}
    news_prompt = fake_llm.user_prompt("NewsTrendOut")
    assert "- Bengaluru FC win derby" in news_prompt and "clear sky" in news_prompt


def test_news_is_cached_per_city_and_day(shop, fake_llm):
    fake_llm.script["TweetOut"] = [{"text": "Chai Corner: Diwali chai, 20% off!",
                                    "hashtags": []}] * 2  # fmt: skip
    run(make_campaign(shop, CampaignFormat.TWEET))
    second = run(make_campaign(shop, CampaignFormat.TWEET))

    assert len(fake_llm.requests["NewsTrendOut"]) == 1  # second run hit the Redis cache
    agents = [u["agent"] for u in second.agent_metadata["llm_usage"]]
    assert "NewsTrendAgent" not in agents  # no call, so no usage record
    assert second.agent_metadata["news_trend_context"]["safe_to_use"] is True


def test_news_degrades_without_any_source(shop, fake_llm, monkeypatch):
    from worker import sources

    def down(*_):
        raise ConnectionError("offline")

    monkeypatch.setattr(sources, "fetch_weather", down)
    monkeypatch.setattr(sources, "fetch_headlines", down)
    fake_llm.script["TweetOut"] = [{"text": "Chai Corner: Diwali chai, 20% off!", "hashtags": []}]
    campaign = run(make_campaign(shop, CampaignFormat.TWEET))

    assert campaign.status is CampaignStatus.PENDING_REVIEW
    assert campaign.agent_metadata["news_trend_context"]["safe_to_use"] is False
    assert "NewsTrendOut" not in fake_llm.requests  # no data, so no LLM call


# Static post and reel


def test_real_mode_static_post_fills_a_designed_layout(
    shop, fake_llm, product_photo, fake_renderers, test_bucket
):
    seen, _ = fake_renderers
    fake_llm.script["PostLayoutOut"] = [POST_SLOTS]
    campaign = run(make_campaign(shop, CampaignFormat.STATIC_POST))

    assert campaign.status is CampaignStatus.PENDING_REVIEW, campaign.error_message
    assert campaign.minio_output_key.endswith(".png")
    job = seen[0]
    assert job["files"] == ["fonts", "index.html", "product.jpg"]  # photo + fonts staged
    html = job["html"]
    assert 'Diwali chai, <span class="em">20% off</span>' in html and "Chai Corner" in html
    assert 'src: url("fonts/poppins-latin-800-normal.woff2")' in html  # real Poppins
    assert "--bg: #7B3F00" in html and 'src="product.jpg"' in html
    prompt = fake_llm.user_prompt("PostLayoutOut")
    assert "A product photo is available" in prompt and "- showcase:" in prompt
    agents = [u["agent"] for u in campaign.agent_metadata["llm_usage"]]
    assert "StaticPostAgent" in agents


def test_post_offers_alternative_layouts_without_another_llm_call(
    shop, fake_llm, product_photo, fake_renderers, test_bucket
):
    from common.storage import get_storage

    seen, _ = fake_renderers
    fake_llm.script["PostLayoutOut"] = [POST_SLOTS]
    campaign = run(make_campaign(shop, CampaignFormat.STATIC_POST))

    assert campaign.status is CampaignStatus.PENDING_REVIEW, campaign.error_message
    assert len(campaign.variant_keys) == 3 and campaign.variant_keys[0] == campaign.minio_output_key
    assert all(get_storage().head(key) for key in campaign.variant_keys)
    assert len(fake_llm.requests["PostLayoutOut"]) == 1  # same text, other layouts
    assert len({job["html"] for job in seen}) == 3


def test_visual_qa_problem_goes_back_to_the_llm_before_rendering(
    shop, fake_llm, product_photo, fake_renderers, test_bucket, monkeypatch
):
    from worker.renderers import visual_qa

    audits = iter([['Text "Diwali chai, 20% off" runs off the canvas'], [], [], []])
    monkeypatch.setattr(visual_qa, "audit_page", lambda job, size, times=None: next(audits))
    seen, _ = fake_renderers
    fake_llm.script["PostLayoutOut"] = [POST_SLOTS, POST_SLOTS]
    campaign = run(make_campaign(shop, CampaignFormat.STATIC_POST))

    assert campaign.status is CampaignStatus.PENDING_REVIEW and campaign.retry_count == 1
    assert len(seen) == 3  # the broken page was never rendered
    assert "Visual QA" in fake_llm.user_prompt("PostLayoutOut", 1)


def test_shop_logo_is_staged_and_shown_next_to_the_name(
    shop, fake_llm, product_photo, fake_renderers, test_bucket
):
    import io

    from PIL import Image

    from common.storage import get_storage, logo_key

    buffer = io.BytesIO()
    Image.new("RGBA", (300, 120), (200, 30, 30, 255)).save(buffer, "PNG")
    key = logo_key(shop.id, "png")
    get_storage().upload_bytes(key, buffer.getvalue(), "image/png")
    with session_scope() as session:
        session.get(Shop, shop.id).logo_minio_key = key

    seen, _ = fake_renderers
    fake_llm.script["PostLayoutOut"] = [POST_SLOTS]
    campaign = run(make_campaign(shop, CampaignFormat.STATIC_POST))

    assert campaign.status is CampaignStatus.PENDING_REVIEW, campaign.error_message
    assert "logo.png" in seen[0]["files"]
    assert '<span class="logo-chip "><img src="logo.png"' in seen[0]["html"]


def test_real_mode_reel_fills_an_animated_layout(
    shop, fake_llm, product_photo, fake_renderers, test_bucket
):
    seen, _ = fake_renderers
    fake_llm.script["ReelLayoutOut"] = [REEL_SLOTS]
    campaign = run(make_campaign(shop, CampaignFormat.REEL))

    assert campaign.status is CampaignStatus.PENDING_REVIEW, campaign.error_message
    job = seen[0]
    assert job["files"] == ["fonts", "gsap.min.js", "index.html", "product.jpg"]
    html = job["html"]
    assert 'data-composition-id="reel"' in html and 'data-duration="5"' in html
    assert 'window.__timelines["reel"] = tl' in html and "Masala chai at 20% off" in html
    assert "Video length: 5 seconds" in fake_llm.user_prompt("ReelLayoutOut")


def test_freeform_mode_renders_llm_html_with_local_photo(
    shop, fake_llm, product_photo, fake_renderers, test_bucket, settings_env
):
    settings_env(visual_mode="freeform")
    seen, _ = fake_renderers
    fake_llm.script["PostDesignOut"] = [POST]
    campaign = run(make_campaign(shop, CampaignFormat.STATIC_POST))

    assert campaign.status is CampaignStatus.PENDING_REVIEW, campaign.error_message
    job = seen[0]
    assert job["files"] == ["fonts", "index.html", "product.jpg"]
    assert POST["body"] in job["html"] and "--brand-primary: #7B3F00" in job["html"]
    assert '"Poppins", sans-serif' in job["html"]  # bundled font, loaded locally
    assert "Product photo file: product.jpg" in fake_llm.user_prompt("PostDesignOut")


def test_freeform_reel_uses_hyperframes_template(
    shop, fake_llm, product_photo, fake_renderers, test_bucket, settings_env
):
    settings_env(visual_mode="freeform")
    seen, _ = fake_renderers
    fake_llm.script["ReelSceneOut"] = [REEL]
    campaign = run(make_campaign(shop, CampaignFormat.REEL))

    assert campaign.status is CampaignStatus.PENDING_REVIEW, campaign.error_message
    job = seen[0]
    assert job["files"] == ["fonts", "gsap.min.js", "index.html", "product.jpg"]
    html = job["html"]
    assert 'data-composition-id="reel"' in html and 'data-duration="5"' in html
    assert REEL["timeline_js"] in html and 'window.__timelines["reel"] = tl' in html
    assert "Video length: 5 seconds" in fake_llm.user_prompt("ReelSceneOut")


def test_unsafe_llm_html_is_repaired_before_rendering(
    shop, fake_llm, product_photo, fake_renderers, test_bucket, settings_env
):
    settings_env(visual_mode="freeform")
    seen, _ = fake_renderers
    evil = POST | {"body": '<img src="http://minio:9000/sellorita-media/secret.png">'}
    fake_llm.script["PostDesignOut"] = [evil, POST]
    campaign = run(make_campaign(shop, CampaignFormat.STATIC_POST))

    assert campaign.status is CampaignStatus.PENDING_REVIEW
    assert "http://" not in seen[0]["html"]  # only the repaired version was rendered
    first, repair = fake_llm.requests["PostDesignOut"]  # one design call + one repair
    assert "external URLs are not allowed" in repair["messages"][-1]["content"]


def test_render_failure_is_retried_and_its_tokens_are_still_counted(
    shop, fake_llm, product_photo, fake_renderers, test_bucket
):
    seen, failures = fake_renderers
    failures["count"] = 1
    fake_llm.script["PostLayoutOut"] = [POST_SLOTS, POST_SLOTS]
    campaign = run(make_campaign(shop, CampaignFormat.STATIC_POST))

    assert campaign.status is CampaignStatus.PENDING_REVIEW
    assert campaign.retry_count == 1 and len(seen) == 1 + 3  # failed try, then 3 layouts
    retry_prompt = fake_llm.user_prompt("PostLayoutOut", 1)
    assert "chrome exited 1: boom" in retry_prompt  # the render error became QA feedback
    agents = [u["agent"] for u in campaign.agent_metadata["llm_usage"]]
    assert agents.count("StaticPostAgent") == 2  # the failed attempt's tokens are recorded too
