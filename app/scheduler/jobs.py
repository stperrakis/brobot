"""Runs the synchronization in one background thread."""
from datetime import datetime, timedelta, timezone

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.background import BackgroundScheduler

from app.scheduler.sync import SyncService

_JOB = "sync"


class SyncScheduler:
    def __init__(self, sync: SyncService, interval_minutes: int):
        self._sync = sync
        self._scheduler = BackgroundScheduler(
            timezone=timezone.utc, executors={"default": ThreadPoolExecutor(1)},
            job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": None})
        self._scheduler.add_job(sync.run, "interval", minutes=interval_minutes, id=_JOB,
                                next_run_time=datetime.now(timezone.utc) + timedelta(seconds=15))

    def start(self) -> None:
        self._scheduler.start()

    def stop(self) -> None:
        self._scheduler.shutdown(wait=False)

    def set_interval(self, minutes: int) -> None:
        self._scheduler.reschedule_job(_JOB, trigger="interval", minutes=minutes)

    def next_run(self) -> datetime | None:
        return getattr(self._scheduler.get_job(_JOB), "next_run_time", None)

    def write_drafts(self) -> None:
        """Runs at once, or right after the current synchronization: there is only one thread."""
        self._scheduler.add_job(self._sync.write_drafts, id="drafts", replace_existing=True)

    def run_now(self) -> bool:
        """Start a sync at once. False if one is already running."""
        if self._sync.running:
            return False
        self._scheduler.add_job(self._sync.run, args=["manual"], id="manual",
                                replace_existing=True)
        return True
