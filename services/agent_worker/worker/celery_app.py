"""Celery application for the agent worker and the Beat scheduler.

Run from the repo root (backing services from docker/docker-compose.dev.yml):

    # Worker. On Windows use --pool=solo (Celery's default prefork pool needs fork()).
    celery --workdir services/agent_worker -A worker.celery_app worker -Q campaigns --pool=solo
    # Beat: exactly ONE instance, it only *publishes* the periodic task.
    celery --workdir services/agent_worker -A worker.celery_app beat

In the container (Linux) the default prefork pool is fine:
    celery -A worker.celery_app worker -Q campaigns --concurrency=1
"""

from __future__ import annotations

from pathlib import Path

from celery.signals import setup_logging, worker_init, worker_process_init

from common import db
from common.logger import configure_logging, get_logger
from common.queue import SCHEDULE_DUE_CAMPAIGNS_TASK, create_celery_app
from common.settings import get_settings
from worker.heartbeat import WorkerHeartbeat

configure_logging(service_name="agent-worker")
log = get_logger(__name__)

settings = get_settings()
celery_app = create_celery_app("agent-worker")
# Liveness/readiness heartbeat file for the K8s probes (see worker/heartbeat.py).
celery_app.steps["worker"].add(WorkerHeartbeat)
celery_app.conf.update(
    # Same scheduler as the default, plus a heartbeat file touched on every loop; the
    # loop runs at least once a minute so the Beat probe can tell a hung process.
    beat_scheduler="worker.heartbeat:HeartbeatScheduler",
    beat_max_loop_interval=60,
    include=["worker.tasks"],  # modules whose @task functions the worker registers
    # Keep our JSON logging; by default Celery replaces the root logger's handlers.
    worker_hijack_root_logger=False,
    worker_redirect_stdouts=False,
    beat_schedule={
        "schedule-due-campaigns": {
            "task": SCHEDULE_DUE_CAMPAIGNS_TASK,
            "schedule": float(settings.schedule_check_interval_seconds),
        },
    },
    # Beat remembers when each entry last ran in a small file. Put it in scratch space,
    # which is writable in a read-only-rootfs container.
    beat_schedule_filename=str(Path(settings.render_scratch_dir) / "celerybeat-schedule"),
)


@setup_logging.connect
def _use_structlog(**_: object) -> None:
    """Connecting to this signal stops Celery from configuring logging itself."""
    configure_logging(service_name="agent-worker")


def _require_or_exit(**needs: bool) -> None:
    """Stop the process with a clear message when a secret it needs is missing.
    SystemExit, because Celery logs and swallows ordinary exceptions from signal handlers."""
    try:
        get_settings().require(**needs)
    except ValueError as exc:
        log.critical("missing_configuration", error=str(exc))
        raise SystemExit(str(exc)) from exc


@worker_init.connect
def _check_worker_config(**_: object) -> None:
    # Only the worker calls the LLM, so only its pod is given LLM_API_KEY.
    # Beat needs no secrets at all: it only publishes `schedule_due_campaigns` to Redis,
    # and the worker runs it against Postgres.
    _require_or_exit(db=True, storage=True, llm=True)


@worker_process_init.connect
def _fresh_db_pools(**_: object) -> None:
    """Each forked worker process must open its own DB connections: a connection pool
    inherited from the parent would share sockets between processes. The same goes for
    the LLM client's HTTP connection pool."""
    db.reset_engines()
    from worker.llm import client as llm_client  # local import: keeps startup light

    llm_client.get_llm_client.cache_clear()
