from datetime import datetime

from apscheduler.schedulers.background import BackgroundScheduler

from app.config import settings
from app.core import pipeline, store

_scheduler: BackgroundScheduler | None = None


def tick() -> None:
    now = datetime.now()
    for sub in store.list_subscriptions(enabled=True):
        try:
            due = sub.frequency.next_run(sub.last_run_at)
        except Exception:
            continue
        if due is None or due <= now:
            _scheduler.add_job(
                pipeline.run_subscription,
                args=[sub.id],
                id=f"run-{sub.id}",
                replace_existing=False,
            )


def start() -> None:
    global _scheduler
    _scheduler = BackgroundScheduler()
    _scheduler.add_job(
        tick,
        "interval",
        seconds=settings.scheduler_tick_seconds,
        id="apr-tick",
        max_instances=1,
        coalesce=True,
    )
    _scheduler.start()


def shutdown() -> None:
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
