"""Heartbeat files for the Kubernetes liveness/readiness probes of the worker and Beat.

A probe that only checks "is a celery process running?" cannot see a hung worker, and a
`grep celery /proc/*/cmdline` probe even matches its own shell. Instead each process
touches a file from its own main loop; the probe checks that the file is fresh:

    find /tmp/sellorita-worker.heartbeat -mmin -2 | grep -q .

* **Worker:** a bootstep schedules the touch on the worker's event-loop timer. With the
  prefork pool the task runs in a child process, so a long render does not stop the
  heartbeat, but a wedged consumer (lost broker connection loop, deadlock) does.
* **Beat:** `HeartbeatScheduler.tick()` touches the file on every scheduler loop, and
  `beat_max_loop_interval` keeps that loop at least once a minute.

No dependency (Redis, Postgres) is checked here on purpose: liveness must not restart
pods because a backing service is down; the tasks already retry for that.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from celery import bootsteps
from celery.beat import PersistentScheduler

HEARTBEAT_INTERVAL_SECONDS = 15.0
WORKER_HEARTBEAT_FILE = Path(tempfile.gettempdir()) / "sellorita-worker.heartbeat"
BEAT_HEARTBEAT_FILE = Path(tempfile.gettempdir()) / "sellorita-beat.heartbeat"


def touch(path: Path) -> None:
    path.touch(exist_ok=True)


class WorkerHeartbeat(bootsteps.StartStopStep):
    """Touch WORKER_HEARTBEAT_FILE every HEARTBEAT_INTERVAL_SECONDS from the worker's timer."""

    requires = {"celery.worker.components:Timer"}

    def __init__(self, parent: Any, **kwargs: Any) -> None:
        super().__init__(parent, **kwargs)
        self.tref = None

    def start(self, parent: Any) -> None:
        touch(WORKER_HEARTBEAT_FILE)  # ready as soon as the worker is up
        self.tref = parent.timer.call_repeatedly(
            HEARTBEAT_INTERVAL_SECONDS, touch, (WORKER_HEARTBEAT_FILE,), priority=10
        )

    def stop(self, parent: Any) -> None:
        if self.tref is not None:
            self.tref.cancel()
            self.tref = None
        WORKER_HEARTBEAT_FILE.unlink(missing_ok=True)  # a stopping worker is not ready


class HeartbeatScheduler(PersistentScheduler):
    """The default Beat scheduler, plus a heartbeat on every loop iteration."""

    def tick(self, *args: Any, **kwargs: Any) -> float:
        touch(BEAT_HEARTBEAT_FILE)
        return super().tick(*args, **kwargs)
