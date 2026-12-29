"""Расписание мониторинга в цикле asyncio рабочего потока."""

from collections.abc import Awaitable, Callable

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .config import MINSK, Schedule


class MonitorScheduler:
    def __init__(self, cycle: Callable[[], Awaitable[None]]) -> None:
        self.scheduler = AsyncIOScheduler(timezone=MINSK)
        self.cycle = cycle
        self.scheduler.start()

    def configure(self, schedule: Schedule) -> None:
        self.scheduler.remove_all_jobs()
        if not schedule.enabled:
            return
        if schedule.interval_minutes is not None:
            triggers = [IntervalTrigger(minutes=schedule.interval_minutes, timezone=MINSK)]
        else:
            triggers = [
                CronTrigger(hour=t.hour, minute=t.minute, timezone=MINSK)
                for t in schedule.daily_times
            ]
        for trigger in triggers:
            self.scheduler.add_job(
                self.cycle, trigger, coalesce=True, max_instances=1, misfire_grace_time=120
            )

    def next_run(self) -> str:
        dates = [job.next_run_time for job in self.scheduler.get_jobs() if job.next_run_time]
        return (
            min(dates).astimezone(MINSK).strftime("%d.%m.%Y %H:%M (Минск)")
            if dates
            else "Выключено"
        )

    def pause(self) -> None:
        self.scheduler.pause()

    def close(self) -> None:
        self.scheduler.shutdown(wait=False)
