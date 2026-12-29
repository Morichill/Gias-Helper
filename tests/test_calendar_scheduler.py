import asyncio
import unittest
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from icalendar import Calendar

from app.core.calendar_events import Deadline, export_ics
from app.core.config import MINSK, Schedule
from app.core.scheduler import MonitorScheduler


class CalendarTests(unittest.TestCase):
    def test_deadlines_export_and_urgency(self) -> None:
        now = datetime(2027, 1, 1, tzinfo=MINSK)
        kinds = ("submission_deadline", "auction_at", "clarification_deadline")
        events = [
            Deadline(1, "4991996", "gias", "Закупка", "https://gias.by", k, now + offset)
            for k, offset in zip(
                kinds, (timedelta(hours=23), timedelta(days=2), timedelta(days=4)), strict=True
            )
        ]
        self.assertEqual(len({e.color(now) for e in events}), 3)
        with TemporaryDirectory() as work:
            path = Path(work) / "Торги.ics"
            export_ics(events, path)
            records = Calendar.from_ical(path.read_bytes()).walk("VEVENT")
            self.assertEqual(len(records), 3)
            self.assertEqual(len({str(r["UID"]) for r in records}), 3)
            self.assertEqual(records[0].decoded("DTSTART"), events[0].time.astimezone(UTC))


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_daily_interval_disable(self) -> None:
        fired = asyncio.Event()

        async def cycle() -> None:
            fired.set()

        scheduler = MonitorScheduler(cycle)
        try:
            scheduler.configure(
                Schedule(enabled=True, interval_minutes=None, daily_times=(time(9), time(14)))
            )
            jobs = scheduler.scheduler.get_jobs()
            self.assertEqual(len(jobs), 2)
            self.assertEqual({j.next_run_time.astimezone(MINSK).hour for j in jobs}, {9, 14})
            scheduler.configure(Schedule(enabled=True, interval_minutes=15))
            jobs = scheduler.scheduler.get_jobs()
            self.assertEqual(len(jobs), 1)
            jobs[0].modify(next_run_time=datetime.now(UTC))
            await asyncio.wait_for(fired.wait(), 5)
            scheduler.configure(Schedule())
            self.assertEqual(scheduler.next_run(), "Выключено")
        finally:
            scheduler.close()
