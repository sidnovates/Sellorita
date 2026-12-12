"""The load test must run the cluster's workers in mock mode and always restore them,
and the mock pipeline can simulate LLM latency so the queue builds up for KEDA."""

import importlib.util
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from worker.agents import base

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "load_test.py"


@pytest.fixture
def load_test(monkeypatch):
    spec = importlib.util.spec_from_file_location("load_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls: list[list[str]] = []
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/local/bin/kubectl")
    monkeypatch.setattr(module.subprocess, "run", lambda cmd, check: calls.append(cmd[1:]))
    module.calls = calls
    return module


def test_workers_switch_to_mock_and_back(load_test):
    with load_test.mock_workers("sellorita", 15):
        assert load_test.calls[0] == [
            "set", "env", "deployment/agent-worker", "-n", "sellorita",
            "MOCK_MODE=true", "MOCK_LLM_LATENCY_SECONDS=15",
        ]  # fmt: skip
        assert load_test.calls[1][:2] == ["rollout", "status"]
    assert load_test.calls[2] == [
        "set", "env", "deployment/agent-worker", "-n", "sellorita",
        "MOCK_MODE-", "MOCK_LLM_LATENCY_SECONDS-",
    ]  # fmt: skip
    assert load_test.calls[3][:2] == ["rollout", "status"]


def test_workers_are_restored_even_when_the_run_fails(load_test):
    with pytest.raises(KeyboardInterrupt), load_test.mock_workers("sellorita", 15):
        raise KeyboardInterrupt
    assert "MOCK_MODE-" in load_test.calls[2]


def test_failed_restore_prints_the_manual_command(load_test, monkeypatch, capsys):
    def run(cmd, check):
        if "MOCK_MODE-" in cmd:
            raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(load_test.subprocess, "run", run)
    with load_test.mock_workers("sellorita", 15):
        pass
    err = capsys.readouterr().err
    assert "kubectl set env deployment/agent-worker -n sellorita MOCK_MODE-" in err


def test_mock_llm_latency_sleeps_only_when_configured(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(base.time, "sleep", slept.append)
    monkeypatch.setattr(base, "get_settings", lambda: SimpleNamespace(mock_llm_latency_seconds=0))
    base.simulate_llm_latency()
    assert slept == []
    monkeypatch.setattr(base, "get_settings", lambda: SimpleNamespace(mock_llm_latency_seconds=2.5))
    base.simulate_llm_latency()
    assert slept == [2.5]
