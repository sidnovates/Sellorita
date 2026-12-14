"""API gateway tests: real FastAPI app, real PostgreSQL and MinIO (test DB and bucket from
conftest.py), and a fake task dispatcher, so no Celery worker or Redis is needed for
everything except the readiness check.
"""

from __future__ import annotations

import io
import json
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from app.deps import get_dispatcher
from app.main import app
from app.routers import health
from common.logger import configure_logging
from common.schemas import CampaignStatus

PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0f01f0005000201e2213bc8"
    "0000000049454e44ae426082"
)

SHOP = {
    "name": "Chai Corner",
    "category": "cafe",
    "city": "Bengaluru",
    "brand_primary_color": "#7B3F00",
    "schedule_frequency": "TWICE_WEEKLY",
}


class FakeDispatcher:
    def __init__(self) -> None:
        self.dispatched: list[uuid.UUID] = []
        self.fail = False

    async def dispatch(self, campaign_id: uuid.UUID) -> None:
        if self.fail:
            raise ConnectionError("redis down")
        self.dispatched.append(campaign_id)


@pytest.fixture
def dispatcher() -> FakeDispatcher:
    return FakeDispatcher()


@pytest.fixture
def client(clean_tables, test_bucket, dispatcher):
    app.dependency_overrides[get_dispatcher] = lambda: dispatcher
    with TestClient(app) as c:  # `with` runs the lifespan (startup/shutdown)
        yield c
    app.dependency_overrides.clear()


def create_shop(client: TestClient, **overrides) -> dict:
    response = client.post("/api/v1/shops", json=SHOP | overrides)
    assert response.status_code == 201, response.text
    return response.json()


def upload(client: TestClient, shop_id: str, data: bytes = PNG_1PX, **form):
    return client.post(
        f"/api/v1/shops/{shop_id}/assets",
        files={"file": ("chai.png", io.BytesIO(data), "image/png")},
        data={"title": "Masala chai", **form},
    )


# --- Health ------------------------------------------------------------------------------------


def test_healthz_needs_no_dependencies():
    with TestClient(app) as c:
        assert c.get("/api/v1/healthz").json() == {"status": "ok"}


def test_readyz_all_up(client):
    response = client.get("/api/v1/readyz")
    if response.json().get("redis") == "down":
        pytest.skip("Redis not running (docker/docker-compose.dev.yml)")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "up", "redis": "up", "minio": "up"}


async def _down() -> bool:
    raise ConnectionError("refused")


def test_readyz_returns_503_only_when_postgres_is_down(client, monkeypatch):
    monkeypatch.setitem(health.CHECKS, "db", _down)
    monkeypatch.setitem(health.CHECKS, "redis", lambda: _true())
    response = client.get("/api/v1/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "down", "db": "down", "redis": "up", "minio": "up"}


@pytest.mark.parametrize("optional", ["redis", "minio"])
def test_readyz_stays_ready_but_degraded_without_redis_or_minio(client, monkeypatch, optional):
    # R1: a Redis or MinIO blip must not pull every API pod out of the Service.
    for name in ("redis", "minio"):
        monkeypatch.setitem(health.CHECKS, name, lambda: _true())
    monkeypatch.setitem(health.CHECKS, optional, _down)
    response = client.get("/api/v1/readyz")
    assert response.status_code == 200
    assert response.json()["status"] == "degraded" and response.json()[optional] == "down"


async def _true() -> bool:
    return True


# --- Shops & assets ----------------------------------------------------------------------------


def test_create_and_get_shop_applies_defaults(client):
    shop = create_shop(client)
    assert shop["brand_secondary_color"] == "#FFFFFF"
    assert shop["schedule_frequency"] == "TWICE_WEEKLY"
    assert shop["products"] == []

    fetched = client.get(f"/api/v1/shops/{shop['id']}").json()
    assert fetched["id"] == shop["id"] and fetched["name"] == "Chai Corner"


@pytest.mark.parametrize(
    "bad", [{"brand_primary_color": "brown"}, {"schedule_frequency": "HOURLY"}, {"name": ""}]
)
def test_create_shop_validates_input(client, bad):
    assert client.post("/api/v1/shops", json=SHOP | bad).status_code == 422


def test_brand_presets_for_the_shop_form(client):
    response = client.get("/api/v1/brand-presets")
    assert response.status_code == 200 and "max-age" in response.headers["cache-control"]
    body = response.json()
    assert [p["id"] for p in body["font_pairings"]][0] == "friendly"
    assert len(body["palettes"]) >= 8 and body["tones"] and body["categories"]


def test_shop_keeps_its_font_pairing(client):
    shop = create_shop(client, font_pairing="premium")
    assert shop["font_pairing"] == "premium"
    changed = client.patch(f"/api/v1/shops/{shop['id']}", json={"font_pairing": "custom"})
    assert changed.json()["font_pairing"] == "custom"
    assert create_shop(client)["font_pairing"] is None  # API default: pair fonts by tone
    bad = client.post("/api/v1/shops", json=SHOP | {"font_pairing": "comic"})
    assert bad.status_code == 422


# M2: PostgreSQL cannot store NUL, and UTF-8 cannot encode a lone surrogate (JSON
# "\ud800"); both used to reach commit() and come back as HTTP 500.
@pytest.mark.parametrize("bad", ["Chai\\u0000Corner", "\\ud800"], ids=["nul", "lone-surrogate"])
def test_unstorable_text_is_a_422_not_a_500(client, bad):
    raw = json.dumps(SHOP)[:-1] + f', "city": "{bad}"}}'  # raw JSON escapes, as a client sends
    response = client.post(
        "/api/v1/shops", content=raw, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422, response.text


def test_upload_form_text_with_nul_is_a_422(client):
    shop = create_shop(client)
    assert upload(client, shop["id"], title="Tea\x00pot").status_code == 422


def test_api_responses_carry_browser_safety_headers(client):
    # M5: the API is also reached directly through the ingress, not only via nginx.
    headers = client.get("/api/v1/healthz").headers
    assert headers["x-frame-options"] == "DENY" and headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_frontend_nginx_sends_security_headers():
    from pathlib import Path

    conf = (Path(__file__).parent.parent / "docker" / "nginx.conf").read_text(encoding="utf-8")
    for header in ("X-Frame-Options", "X-Content-Type-Options", "Referrer-Policy"):
        assert f"add_header {header}" in conf
    assert "frame-ancestors 'none'" in conf and "${MEDIA_ORIGIN}" in conf


def test_unknown_shop_is_404(client):
    assert client.get(f"/api/v1/shops/{uuid.uuid4()}").status_code == 404
    assert upload(client, str(uuid.uuid4())).status_code == 404


def test_upload_asset_stores_object_and_returns_working_url(client, test_bucket):
    shop = create_shop(client)
    response = upload(client, shop["id"], discount="20% off")
    assert response.status_code == 201, response.text
    asset = response.json()

    assert asset["minio_image_key"] == f"shops/{shop['id']}/products/{asset['id']}.png"
    assert asset["discount_text"] == "20% off"
    head = test_bucket.head(asset["minio_image_key"])
    assert head["ContentType"] == "image/png" and head["ContentLength"] == len(PNG_1PX)

    # The presigned URL works without credentials (what the browser does).
    assert httpx.get(asset["image_url"]).content == PNG_1PX
    # And the product shows up on the shop.
    products = client.get(f"/api/v1/shops/{shop['id']}").json()["products"]
    assert [p["id"] for p in products] == [asset["id"]]


def put_logo(client: TestClient, shop_id: str, data: bytes):
    files = {"file": ("logo.bin", io.BytesIO(data), "image/png")}
    return client.put(f"/api/v1/shops/{shop_id}/logo", files=files)


JPEG_MAGIC = bytes.fromhex("ffd8ffe0") + b" not really a jpeg, but the magic bytes say so"


def test_logo_upload_replace_and_delete(client, test_bucket):
    shop = create_shop(client)
    response = put_logo(client, shop["id"], PNG_1PX)
    assert response.status_code == 200, response.text
    body = response.json()
    png_key = f"shops/{shop['id']}/brand/logo.png"
    assert body["logo_minio_key"] == png_key and httpx.get(body["logo_url"]).content == PNG_1PX
    assert client.get(f"/api/v1/shops/{shop['id']}").json()["logo_url"]

    # Replacing a PNG logo with a JPEG one leaves no orphaned logo.png behind.
    body = put_logo(client, shop["id"], JPEG_MAGIC).json()
    assert body["logo_minio_key"].endswith("logo.jpg") and test_bucket.head(png_key) is None

    assert client.delete(f"/api/v1/shops/{shop['id']}/logo").status_code == 204
    shop_now = client.get(f"/api/v1/shops/{shop['id']}").json()
    assert shop_now["logo_minio_key"] is None and shop_now["logo_url"] is None
    assert test_bucket.head(body["logo_minio_key"]) is None


def test_logo_rejects_non_images(client):
    shop = create_shop(client)
    assert put_logo(client, shop["id"], b"<svg onload=alert(1)>").status_code == 415
    assert put_logo(client, str(uuid.uuid4()), PNG_1PX).status_code == 404


def test_upload_rejects_non_images_by_content_not_header(client):
    shop = create_shop(client)
    # Claims image/png, but the bytes are an HTML file.
    response = upload(client, shop["id"], data=b"<html><script>alert(1)</script></html>")
    assert response.status_code == 415


def test_upload_rejects_files_over_limit(client, monkeypatch):
    from app.routers import shops

    monkeypatch.setattr(shops, "MAX_UPLOAD_BYTES", 10)
    shop = create_shop(client)
    assert upload(client, shop["id"]).status_code == 413


# --- Campaigns ---------------------------------------------------------------------------------


def test_generate_campaign_queues_task_and_returns_202(client, dispatcher):
    shop = create_shop(client)
    response = client.post(
        "/api/v1/campaigns/generate", json={"shop_id": shop["id"], "format": "REEL"}
    )
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "QUEUED"
    assert dispatcher.dispatched == [uuid.UUID(body["campaign_id"])]

    campaign = client.get(f"/api/v1/campaigns/{body['campaign_id']}").json()
    assert campaign["status"] == "QUEUED" and campaign["trigger"] == "MANUAL"
    assert campaign["format"] == "REEL" and campaign["media_url"] is None


def test_generate_keeps_the_owners_product_and_note(client, dispatcher):
    shop = create_shop(client)
    product = upload(client, shop["id"]).json()
    url = "/api/v1/campaigns/generate"
    body = {"shop_id": shop["id"], "format": "STATIC_POST", "product_id": product["id"],
            "note": "  Mention we're open till midnight  "}  # fmt: skip
    response = client.post(url, json=body)
    assert response.status_code == 202
    campaign = client.get(f"/api/v1/campaigns/{response.json()['campaign_id']}").json()
    assert campaign["product_id"] == product["id"]
    assert campaign["owner_note"] == "Mention we're open till midnight"

    other = create_shop(client, name="Other")
    assert client.post(url, json=body | {"shop_id": other["id"]}).status_code == 422
    assert client.post(url, json=body | {"note": "x" * 301}).status_code == 422
    empty = client.post(url, json=body | {"product_id": None, "note": "   "})
    stored = client.get(f"/api/v1/campaigns/{empty.json()['campaign_id']}").json()
    assert stored["product_id"] is None and stored["owner_note"] is None


def test_generate_marks_campaign_failed_when_queue_is_down(client, dispatcher):
    dispatcher.fail = True
    shop = create_shop(client)
    response = client.post(
        "/api/v1/campaigns/generate", json={"shop_id": shop["id"], "format": "TWEET"}
    )
    assert response.status_code == 503

    from common.db import session_scope
    from common.models import Campaign

    with session_scope() as session:
        (campaign,) = session.query(Campaign).all()
        assert campaign.status is CampaignStatus.FAILED
        assert "redis down" in campaign.error_message


def test_generate_validates_shop_and_format(client):
    url = "/api/v1/campaigns/generate"
    assert (
        client.post(url, json={"shop_id": str(uuid.uuid4()), "format": "REEL"}).status_code == 404
    )
    shop = create_shop(client)
    assert client.post(url, json={"shop_id": shop["id"], "format": "GIF"}).status_code == 422


def test_get_unknown_campaign_is_404(client):
    assert client.get(f"/api/v1/campaigns/{uuid.uuid4()}").status_code == 404


# --- Shops: list and update ---------------------------------------------------------------------


def test_list_shops_newest_first(client):
    first = create_shop(client, name="First")
    second = create_shop(client, name="Second")
    names = [s["name"] for s in client.get("/api/v1/shops").json()]
    assert names == ["Second", "First"]
    assert {first["id"], second["id"]} == {s["id"] for s in client.get("/api/v1/shops").json()}


def test_patch_shop_changes_only_sent_fields(client):
    shop = create_shop(client)
    changes = {"tone": "playful", "brand_secondary_color": "#112233"}
    response = client.patch(f"/api/v1/shops/{shop['id']}", json=changes)
    assert response.status_code == 200
    body = response.json()
    assert body["tone"] == "playful" and body["brand_secondary_color"] == "#112233"
    assert body["name"] == "Chai Corner" and body["schedule_frequency"] == "TWICE_WEEKLY"
    bad = client.patch(f"/api/v1/shops/{shop['id']}", json={"brand_primary_color": "red"})
    assert bad.status_code == 422
    assert client.patch(f"/api/v1/shops/{uuid.uuid4()}", json={}).status_code == 404


# --- Review queue -------------------------------------------------------------------------------


def make_campaign(shop_id: str, status: CampaignStatus, fmt: str = "TWEET", **fields) -> str:
    """A campaign row as the worker would leave it (no pipeline needed). Each one is its
    own transaction, so created_at (the transaction's now()) increases call by call."""
    from common.db import session_scope
    from common.models import Campaign

    defaults = {"caption": "Diwali chai at Chai Corner!", "hashtags": ["#Diwali"]}
    with session_scope() as session:
        campaign = Campaign(id=uuid.uuid4(), shop_id=uuid.UUID(shop_id), format=fmt,
                            status=status, **(defaults | fields))  # fmt: skip
        session.add(campaign)
    return str(campaign.id)


def test_shop_campaigns_filter_by_status_newest_first(client, test_bucket):
    shop = create_shop(client)["id"]
    other = create_shop(client, name="Other")["id"]
    failed = make_campaign(shop, CampaignStatus.FAILED)
    draft = make_campaign(shop, CampaignStatus.PENDING_REVIEW)
    test_bucket.upload_bytes("out/reel.mp4", b"mp4", "video/mp4")
    reel = make_campaign(shop, CampaignStatus.PENDING_REVIEW, "REEL",
                         minio_output_key="out/reel.mp4")  # fmt: skip
    make_campaign(other, CampaignStatus.PENDING_REVIEW)  # another shop's: never listed

    url = f"/api/v1/shops/{shop}/campaigns"
    assert [c["id"] for c in client.get(url).json()] == [reel, draft, failed]
    queue = client.get(url, params={"status": "PENDING_REVIEW"}).json()
    assert [c["id"] for c in queue] == [reel, draft]
    assert httpx.get(queue[0]["media_url"]).content == b"mp4"  # presigned, playable
    both = client.get(url, params=[("status", "FAILED"), ("status", "PENDING_REVIEW")]).json()
    assert len(both) == 3
    assert [c["id"] for c in client.get(url, params={"limit": 1, "offset": 1}).json()] == [draft]
    assert client.get(url, params={"status": "NOPE"}).status_code == 422
    assert client.get(f"/api/v1/shops/{uuid.uuid4()}/campaigns").status_code == 404


def test_reviewer_can_edit_a_draft(client):
    shop = create_shop(client)["id"]
    draft = make_campaign(shop, CampaignStatus.PENDING_REVIEW)
    response = client.patch(f"/api/v1/campaigns/{draft}",
                            json={"caption": "Hot chai at Chai Corner!"})  # fmt: skip
    assert response.status_code == 200
    assert response.json()["caption"] == "Hot chai at Chai Corner!"
    assert response.json()["hashtags"] == ["#Diwali"]  # not sent, so unchanged


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"caption": "x" * 280}, 422),  # 280 + " #Diwali" is over the tweet limit
        ({"hashtags": ["no hash"]}, 422),
        ({"caption": ""}, 422),
    ],
)
def test_edit_validation(client, body, code):
    draft = make_campaign(create_shop(client)["id"], CampaignStatus.PENDING_REVIEW)
    assert client.patch(f"/api/v1/campaigns/{draft}", json=body).status_code == code


def test_only_drafts_are_editable(client):
    approved = make_campaign(create_shop(client)["id"], CampaignStatus.APPROVED)
    response = client.patch(f"/api/v1/campaigns/{approved}", json={"caption": "Changed"})
    assert response.status_code == 409
    assert "PENDING_REVIEW" in response.json()["detail"]


def test_reviewer_picks_one_of_the_layouts(client):
    shop = create_shop(client)["id"]
    keys = [f"shops/{shop}/outputs/x.png", f"shops/{shop}/outputs/x-v2.png"]
    draft = make_campaign(shop, CampaignStatus.PENDING_REVIEW, "STATIC_POST",
                          minio_output_key=keys[0], variant_keys=keys)  # fmt: skip
    body = client.get(f"/api/v1/campaigns/{draft}").json()
    assert body["variant_keys"] == keys and len(body["variant_urls"]) == 2

    url = f"/api/v1/campaigns/{draft}/variant"
    picked = client.post(url, json={"key": keys[1]})
    assert picked.status_code == 200 and picked.json()["minio_output_key"] == keys[1]
    assert client.post(url, json={"key": "shops/other/outputs/y.png"}).status_code == 422

    client.post(f"/api/v1/campaigns/{draft}/approve")
    assert client.post(url, json={"key": keys[0]}).status_code == 409


def test_approve_then_publish(client):
    draft = make_campaign(create_shop(client)["id"], CampaignStatus.PENDING_REVIEW)
    approved = client.post(f"/api/v1/campaigns/{draft}/approve", json={"note": "Looks great"})
    assert approved.status_code == 200
    assert approved.json()["status"] == "APPROVED"
    assert approved.json()["review_note"] == "Looks great" and approved.json()["reviewed_at"]

    published = client.post(f"/api/v1/campaigns/{draft}/publish")
    assert published.json()["status"] == "PUBLISHED" and published.json()["published_at"]
    assert client.post(f"/api/v1/campaigns/{draft}/publish").status_code == 409  # only once


def test_reject_without_body_and_from_approved(client):
    shop = create_shop(client)["id"]
    draft = make_campaign(shop, CampaignStatus.PENDING_REVIEW)
    assert client.post(f"/api/v1/campaigns/{draft}/reject").json()["status"] == "REJECTED"
    approved = make_campaign(shop, CampaignStatus.APPROVED)
    rejected = client.post(f"/api/v1/campaigns/{approved}/reject", json={"note": "Wrong offer"})
    assert rejected.json()["review_note"] == "Wrong offer"


@pytest.mark.parametrize(
    ("status", "action"),
    [
        (CampaignStatus.FAILED, "approve"),
        (CampaignStatus.PROCESSING, "approve"),
        (CampaignStatus.PENDING_REVIEW, "publish"),
        (CampaignStatus.REJECTED, "approve"),
        (CampaignStatus.PUBLISHED, "reject"),
    ],
)
def test_illegal_transitions_are_409(client, status, action):
    campaign = make_campaign(create_shop(client)["id"], status)
    response = client.post(f"/api/v1/campaigns/{campaign}/{action}")
    assert response.status_code == 409
    assert f"Cannot {action}" in response.json()["detail"]


def test_review_unknown_campaign_is_404(client):
    assert client.post(f"/api/v1/campaigns/{uuid.uuid4()}/approve").status_code == 404


def test_concurrent_reviews_are_serialized(client):
    """Two reviewers approve one draft at the same instant. Without the row lock both
    would read PENDING_REVIEW and both succeed (the later note silently overwriting the
    earlier). FOR UPDATE makes the second wait, then see APPROVED and get a 409."""
    import asyncio

    from common.db import reset_engines

    shop = create_shop(client)["id"]
    draft = make_campaign(shop, CampaignStatus.PENDING_REVIEW)

    async def both() -> list[int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            responses = await asyncio.gather(
                c.post(f"/api/v1/campaigns/{draft}/approve", json={"note": "first"}),
                c.post(f"/api/v1/campaigns/{draft}/approve", json={"note": "second"}),
            )
        return sorted(r.status_code for r in responses)

    reset_engines()  # a fresh async pool for this event loop
    try:
        assert asyncio.run(both()) == [200, 409]
    finally:
        reset_engines()


# --- Logging -----------------------------------------------------------------------------------


def test_request_id_header_and_structured_access_log(client, capsys):
    configure_logging(service_name="api-gateway", json_logs=True)  # .env may say console
    shop = create_shop(client)
    capsys.readouterr()  # drop earlier output
    response = client.get(f"/api/v1/shops/{shop['id']}", headers={"X-Request-ID": "req-42"})
    assert response.headers["X-Request-ID"] == "req-42"

    lines = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")
    ]
    access = [r for r in lines if r["event"] == "http_request"]
    assert access, "no access log line"
    record = access[-1]
    assert record["request_id"] == "req-42"
    assert record["route"] == "/api/v1/shops/{shop_id}"  # template, not the raw path
    assert record["status_code"] == 200 and record["method"] == "GET"
    assert record["service"] == "api-gateway"
    assert isinstance(record["duration_ms"], int)


def test_unmatched_paths_share_one_route_value():
    from app.middleware import route_template

    assert route_template({"path": "/wp-admin/login.php"}) == "<unmatched>"


def test_oversized_json_body_returns_413_before_parsing():
    big_json = json.dumps({"name": "x" * (1024 * 1024 + 64)}).encode()
    with TestClient(app) as c:
        response = c.post(
            "/api/v1/shops",
            content=big_json,
            headers={"Content-Type": "application/json"},
        )
    assert response.status_code == 413
    assert "X-Request-ID" in response.headers


def test_chunked_oversized_body_without_content_length_returns_413():
    import asyncio

    async def send_chunked() -> httpx.Response:
        async def chunks():
            for _ in range(5):
                yield b"a" * (256 * 1024)  # 1.25 MiB streamed without Content-Length

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            return await c.post(
                "/api/v1/shops",
                content=chunks(),
                headers={"Content-Type": "application/json"},
            )

    response = asyncio.run(send_chunked())
    assert response.status_code == 413


def test_invalid_content_length_returns_400():
    with TestClient(app) as c:
        response = c.post(
            "/api/v1/shops",
            content=b"{}",
            headers={"Content-Type": "application/json", "Content-Length": "abc"},
        )
    assert response.status_code == 400


def test_asset_upload_limit_exceeding_12mib_returns_413(monkeypatch):
    from app import middleware

    monkeypatch.setattr(middleware, "UPLOAD_MAX_BODY_BYTES", 200)
    with TestClient(app) as c:
        response = upload(c, str(uuid.uuid4()), data=PNG_1PX + b"0" * 300)
    assert response.status_code == 413
