"""The eval runner itself, in mock mode against the test database and bucket."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from common.settings import get_settings

RUNNER = Path(__file__).resolve().parent.parent / "evals" / "run_evals.py"
ONE_PER_FORMAT = ["cafe-bengaluru-tweet", "sweets-jaipur-post", "icecream-kochi-reel"]


@pytest.fixture
def runner(clean_tables, test_bucket, monkeypatch, tmp_path):
    for key, value in {"MOCK_MODE": "true", "MOCK_REEL_SECONDS": "1",
                       "RENDER_SCRATCH_DIR": str(tmp_path / "scratch")}.items():  # fmt: skip
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    spec = importlib.util.spec_from_file_location("run_evals", RUNNER)
    module = importlib.util.module_from_spec(spec)
    # Dataclasses resolve their annotations through sys.modules: register first.
    monkeypatch.setitem(sys.modules, "run_evals", module)
    spec.loader.exec_module(module)
    yield module
    monkeypatch.undo()
    get_settings.cache_clear()


def test_golden_set_is_well_formed():
    cases = json.loads((RUNNER.parent / "golden_set.json").read_text(encoding="utf-8"))["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    assert {c["format"] for c in cases} == {"TWEET", "STATIC_POST", "REEL"}


def test_passing_run_writes_report_and_cleans_up(runner, tmp_path, test_bucket):
    def keys() -> set[str]:
        listing = test_bucket.internal.list_objects_v2(Bucket=test_bucket.bucket)
        return {o["Key"] for o in listing.get("Contents", [])}

    before = keys()  # the bucket is shared by the whole test session
    report_path = tmp_path / "report.json"
    code = runner.main(["--cases", *ONE_PER_FORMAT, "--report", str(report_path)])

    assert code == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["gate"]["passed"] and report["mode"] == "mock"
    assert report["summary"]["overall"]["qa_pass_rate"] == 1.0
    assert set(report["summary"]["by_format"]) == {"TWEET", "STATIC_POST", "REEL"}
    reel = next(c for c in report["cases"] if c["format"] == "REEL")
    assert reel["checks"]["media_present"] and reel["checks"]["brand_named"]

    from common.db import session_scope
    from common.models import Shop

    with session_scope() as session:
        assert session.query(Shop).count() == 0  # eval shops removed
    assert keys() <= before  # product photos and renders removed too


def test_gate_fails_when_qa_rejects_everything(runner, monkeypatch, tmp_path):
    monkeypatch.setenv("MOCK_QA_FAILURES", "99")
    get_settings.cache_clear()
    code = runner.main(["--formats", "TWEET", "--report", str(tmp_path / "r.json")])
    assert code == 1
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert report["summary"]["overall"]["qa_pass_rate"] == 0.0
    assert report["cases"][0]["retries"] == get_settings().qa_max_retries


def test_no_matching_cases_is_a_setup_error(runner):
    assert runner.main(["--cases", "does-not-exist"]) == 2
