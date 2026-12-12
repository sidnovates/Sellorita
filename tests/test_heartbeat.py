"""Heartbeat files behind the worker/Beat Kubernetes probes, and the shutdown budget."""

from pathlib import Path

import yaml

from common.settings import get_settings
from worker import heartbeat
from worker.celery_app import celery_app
from worker.heartbeat import HeartbeatScheduler, WorkerHeartbeat

ROOT = Path(__file__).resolve().parent.parent


class FakeTimer:
    def __init__(self):
        self.calls = []

    def call_repeatedly(self, secs, fun, args=(), priority=0):
        self.calls.append((secs, fun, args))

        class Ref:
            cancelled = False

            def cancel(self):
                Ref.cancelled = True

        self.ref = Ref()
        return self.ref


def test_worker_heartbeat_touches_file_and_schedules_refresh(tmp_path, monkeypatch):
    path = tmp_path / "worker.heartbeat"
    monkeypatch.setattr(heartbeat, "WORKER_HEARTBEAT_FILE", path)

    class Worker:
        timer = FakeTimer()

    step = WorkerHeartbeat(Worker())
    step.start(Worker)
    assert path.exists()  # ready right away
    secs, fun, args = Worker.timer.calls[0]
    assert secs == heartbeat.HEARTBEAT_INTERVAL_SECONDS and fun is heartbeat.touch
    assert args == (path,)

    step.stop(Worker)
    assert Worker.timer.ref.cancelled
    assert not path.exists()  # a stopping worker is not ready


def test_worker_heartbeat_step_is_registered():
    assert WorkerHeartbeat in celery_app.steps["worker"]


def test_beat_scheduler_touches_heartbeat_on_every_tick(tmp_path, monkeypatch):
    path = tmp_path / "beat.heartbeat"
    monkeypatch.setattr(heartbeat, "BEAT_HEARTBEAT_FILE", path)
    scheduler = HeartbeatScheduler(
        app=celery_app, schedule_filename=str(tmp_path / "schedule"), lazy=True
    )
    monkeypatch.setattr(HeartbeatScheduler.__mro__[1], "tick", lambda self, *a, **k: 5.0)
    assert scheduler.tick() == 5.0
    assert path.exists()
    assert celery_app.conf.beat_scheduler == "worker.heartbeat:HeartbeatScheduler"
    assert celery_app.conf.beat_max_loop_interval == 60


def test_task_time_limit_fits_inside_worker_shutdown_grace_period():
    """A KEDA scale-down must let the running campaign finish (or time out) before the
    pod is SIGKILLed, or the task hangs in PROCESSING until Redis redelivers it."""
    deployment = yaml.safe_load((ROOT / "k8s/deployments/agent-worker.yaml").read_text())
    grace = deployment["spec"]["template"]["spec"]["terminationGracePeriodSeconds"]
    hard_limit = get_settings().task_soft_time_limit_seconds + 60
    assert hard_limit < grace
    from worker.tasks import run_campaign_pipeline as task

    assert task.soft_time_limit == get_settings().task_soft_time_limit_seconds
    assert task.time_limit == hard_limit
