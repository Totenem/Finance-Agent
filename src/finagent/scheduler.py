from __future__ import annotations

import logging
from datetime import datetime, timezone

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from .engine import Engine
from .logging_setup import log_error
from .sessions import NY, parse_times

log = logging.getLogger(__name__)


def _safe(engine: Engine, name: str, fn, *args):
    def runner():
        try:
            fn(*args)
        except Exception as exc:  # a failing job must never kill the scheduler
            eid = log_error(log, f"job {name}", exc)
            engine.d.alert(f"job {name} failed [{eid}]")
    runner.__name__ = name
    return runner


def build_scheduler(engine: Engine) -> BlockingScheduler:
    s = engine.s
    sched = BlockingScheduler(timezone=s.timezone, job_defaults={"coalesce": True, "misfire_grace_time": 900})

    for slot, hhmm in enumerate(s.news_time_list[:2]):
        h, m = hhmm.split(":")
        sched.add_job(_safe(engine, f"news{slot + 1}", engine.news_job, slot), CronTrigger(hour=int(h), minute=int(m)),
                      id=f"news{slot}")
    h, m = s.recap_time.split(":")
    sched.add_job(_safe(engine, "recap", engine.recap_job), CronTrigger(hour=int(h), minute=int(m)), id="recap")
    sched.add_job(_safe(engine, "heartbeat", engine.heartbeat_job), CronTrigger(hour=6, minute=0), id="heartbeat")
    sched.add_job(_safe(engine, "scan", engine.scan_job), CronTrigger(minute=1), id="scan")  # just after each 1h close
    for i, t in enumerate(parse_times(s.flatten_times)):   # time-stop, NY clock, weekdays
        sched.add_job(_safe(engine, "flatten", engine.flatten_job),
                      CronTrigger(day_of_week="mon-fri", hour=t.hour, minute=t.minute, timezone=NY), id=f"flatten{i}")
    sched.add_job(_safe(engine, "monitor", engine.monitor_job), CronTrigger(minute="*/5"), id="monitor")
    sched.add_job(_safe(engine, "followup", engine.followup_job), CronTrigger(minute="*/15"), id="followup")
    sched.add_job(_safe(engine, "weekly_report", engine.report_job, "week"),
                  CronTrigger(day_of_week="mon", hour=8, minute=0), id="weekly_report")
    sched.add_job(lambda: engine.store.set_kv("last_tick", datetime.now(timezone.utc).isoformat()),
                  "interval", seconds=60, id="tick")
    return sched
