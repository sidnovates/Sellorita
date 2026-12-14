"""Tests for the shared settings and logging utilities."""

import json

import pytest

from common.logger import bind_context, clear_context, configure_logging, get_logger
from common.schemas import CampaignFormat, CampaignState, CampaignStatus
from common.settings import MissingConfigError, Settings


def make_settings(**overrides) -> Settings:
    # _env_file=None: ignore any developer .env so tests are deterministic.
    return Settings(_env_file=None, **overrides)


def test_derived_urls_use_correct_drivers_and_redis_dbs(monkeypatch):
    monkeypatch.delenv("REDIS_CACHE_DB", raising=False)  # set by the test-cache fixture
    s = make_settings(postgres_password="p@ss/word", redis_host="redis")
    assert s.database_url.startswith("postgresql+asyncpg://sellorita:p%40ss%2Fword@")
    assert s.database_url_sync.startswith("postgresql+psycopg://")
    assert s.celery_broker_url == "redis://redis:6379/0"
    assert s.celery_result_backend == "redis://redis:6379/1"
    assert s.redis_cache_url == "redis://redis:6379/2"


def test_redis_urls_include_escaped_password(monkeypatch):
    monkeypatch.delenv("REDIS_CACHE_DB", raising=False)
    s = make_settings(redis_host="redis", redis_password="p@ss/word")
    assert s.celery_broker_url == "redis://:p%40ss%2Fword@redis:6379/0"
    assert s.celery_result_backend == "redis://:p%40ss%2Fword@redis:6379/1"
    assert s.redis_cache_url == "redis://:p%40ss%2Fword@redis:6379/2"


def test_secrets_are_masked_when_printed():
    s = make_settings(postgres_password="super-secret")
    assert "super-secret" not in repr(s)
    assert "super-secret" not in str(s.model_dump())


def test_real_mode_without_api_key_fails_fast_only_where_the_llm_is_used():
    s = make_settings(mock_mode=False)  # loading settings alone never fails
    with pytest.raises(MissingConfigError, match="LLM_API_KEY"):
        s.require(llm=True)  # the worker
    s.require(db=True, storage=True)  # the API pod does not need (or get) the LLM key
    make_settings(mock_mode=True).require(llm=True)  # mock mode makes no LLM calls


def test_prod_requires_only_the_secrets_each_process_asks_for():
    s = make_settings(app_env="prod", postgres_password="pw")
    s.require(db=True)  # migration Job: DB password only
    with pytest.raises(MissingConfigError, match="MINIO_ROOT_USER, MINIO_ROOT_PASSWORD"):
        s.require(db=True, storage=True)
    with pytest.raises(MissingConfigError, match="POSTGRES_PASSWORD"):
        make_settings(app_env="prod").require(db=True)
    make_settings(app_env="local").require(db=True, storage=True)  # dev defaults are fine


def test_logs_are_single_line_json_with_bound_context(capsys):
    configure_logging(service_name="agent-worker", level="INFO", json_logs=True)
    clear_context()
    bind_context(campaign_id="c-123", shop_id="s-456")
    get_logger("test").info(
        "agent_node_completed", agent_name="CalendarCulturalAgent", duration_ms=12
    )
    clear_context()

    line = capsys.readouterr().out.strip().splitlines()[-1]
    record = json.loads(line)
    assert record["event"] == "agent_node_completed"
    assert record["level"] == "INFO"
    assert record["service"] == "agent-worker"
    assert record["campaign_id"] == "c-123"
    assert record["shop_id"] == "s-456"
    assert record["duration_ms"] == 12
    assert record["timestamp"].endswith("Z")


def test_stdlib_library_logs_are_also_json(capsys):
    import logging

    configure_logging(service_name="api-gateway", level="INFO", json_logs=True)
    logging.getLogger("uvicorn.error").info(
        "Application startup complete.", extra={"color_message": "\x1b[1mstartup\x1b[0m"}
    )

    record = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert record["event"] == "Application startup complete."
    assert "color_message" not in record
    assert record["service"] == "api-gateway"
    assert record["logger"] == "uvicorn.error"


def test_campaign_state_minimal_construction():
    state: CampaignState = {
        "campaign_id": "c-1",
        "shop_id": "s-1",
        "target_format": CampaignFormat.TWEET,
    }
    assert state["target_format"] == "TWEET"  # StrEnum compares equal to its string
    assert CampaignStatus.FAILED == "FAILED"


def test_exception_logs_never_include_frame_locals(capsys):
    configure_logging(service_name="api-gateway", level="INFO", json_logs=True)

    def connect():
        password = "hunter2-db-secret"  # noqa: F841  (a local that must not be logged)
        raise ConnectionError("db down")

    try:
        connect()
    except ConnectionError:
        get_logger("test").exception("db_failed")

    out = capsys.readouterr().out
    assert "hunter2-db-secret" not in out
    record = json.loads(out.strip().splitlines()[-1])
    assert record["exception"][0]["exc_type"] == "ConnectionError"
