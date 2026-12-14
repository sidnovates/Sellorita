"""Tests for the load test script's polling/error handling and mock LLM latency helper."""

import importlib.util
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

from worker.agents import base

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "load_test.py"


@pytest.fixture
def load_test():
    spec = importlib.util.spec_from_file_location("load_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_poll_retries_on_transient_errors_until_settled(load_test, monkeypatch, capsys):
    monkeypatch.setattr(load_test.time, "sleep", lambda _: None)
    attempts = 0

    def fake_request(method, url):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TimeoutError("timed out")
        if attempts == 2:
            raise urllib.error.URLError("connection refused")
        return 200, {"id": "c1", "status": "PENDING_REVIEW"}

    monkeypatch.setattr(load_test, "request", fake_request)
    final: dict[str, dict] = {}
    load_test.poll_until_settled(
        "http://localhost/api/v1",
        ["c1"],
        final,
        poll_seconds=1,
        deadline=load_test.time.monotonic() + 60,
    )
    out = capsys.readouterr().out
    assert out.count("VM slow, retrying") == 2
    assert final["c1"]["status"] == "PENDING_REVIEW"


def test_poll_stops_when_timeout_expires(load_test, monkeypatch, capsys):
    monkeypatch.setattr(load_test.time, "sleep", lambda _: None)
    clock = iter([0.0, 1.0, 11.0])
    monkeypatch.setattr(load_test.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(
        load_test,
        "request",
        lambda method, url: (_ for _ in ()).throw(TimeoutError("stalled")),
    )
    final: dict[str, dict] = {}
    load_test.poll_until_settled(
        "http://localhost/api/v1",
        ["c1"],
        final,
        poll_seconds=1,
        deadline=10.0,
    )
    assert final == {}
    assert "VM slow, retrying" in capsys.readouterr().out


def test_run_returns_zero_when_all_campaigns_reach_pending_review(load_test, monkeypatch):
    monkeypatch.setattr(load_test, "create_shop", lambda api: "shop-1")
    counter = 0

    def fake_post_json(url, payload):
        nonlocal counter
        counter += 1
        return 202, {"campaign_id": f"cid-{counter}", "status": "QUEUED"}

    monkeypatch.setattr(load_test, "post_json", fake_post_json)
    monkeypatch.setattr(
        load_test,
        "request",
        lambda method, url: (200, {"id": url.rsplit("/", 1)[-1], "status": "PENDING_REVIEW"}),
    )
    args = SimpleNamespace(
        base_url="http://localhost",
        count=3,
        formats="TWEET,STATIC_POST,REEL",
        shop_id=None,
        timeout=60,
        poll=1,
    )
    assert load_test.run(args) == 0


def test_run_returns_one_when_burst_requests_fail(load_test, monkeypatch):
    monkeypatch.setattr(load_test, "create_shop", lambda api: "shop-1")
    monkeypatch.setattr(
        load_test,
        "post_json",
        lambda url, payload: (_ for _ in ()).throw(TimeoutError("api slow")),
    )
    args = SimpleNamespace(
        base_url="http://localhost",
        count=2,
        formats="TWEET",
        shop_id=None,
        timeout=60,
        poll=1,
    )
    assert load_test.run(args) == 1


def test_mock_llm_latency_sleeps_only_when_configured(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(base.time, "sleep", slept.append)
    monkeypatch.setattr(base, "get_settings", lambda: SimpleNamespace(mock_llm_latency_seconds=0))
    base.simulate_llm_latency()
    assert slept == []
    monkeypatch.setattr(base, "get_settings", lambda: SimpleNamespace(mock_llm_latency_seconds=2.5))
    base.simulate_llm_latency()
    assert slept == [2.5]
