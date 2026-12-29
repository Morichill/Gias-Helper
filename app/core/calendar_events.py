"""События закупок и совместимый с календарями экспорт iCalendar."""

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

from icalendar import Calendar, Event

from app.core.config import MINSK
from app.core.portfolio import FollowUp
from app.database.models import Tender

DEADLINES = {
    "submission_deadline": "Подача предложений",
    "auction_at": "Торги",
    "clarification_deadline": "Запрос разъяснений",
}
FOLLOW_UP = "follow_up"


@dataclass(frozen=True)
class Deadline:
    tender_id: int
    number: str
    portal: str
    title: str
    url: str
    kind: str
    time: datetime
    action: str = ""

    @property
    def caption(self) -> str:
        if self.kind == FOLLOW_UP:
            return self.action or "Личное действие"
        return DEADLINES[self.kind]

    def color(self, now: datetime) -> str:
        remaining = self.time - now
        if remaining <= timedelta():
            return "#64748b"
        if remaining < timedelta(days=1):
            return "#b42318"
        if remaining <= timedelta(days=3):
            return "#855800"
        return "#087354"


def deadlines(rows: list[Tender]) -> list[Deadline]:
    events = []
    for row in rows:
        for field in DEADLINES:
            if moment := getattr(row, field):
                events.append(
                    Deadline(
                        row.id, row.external_id, row.portal.value, row.title, row.url, field, moment
                    )
                )
        if row.follow_up is not None:
            tracking = FollowUp.model_validate(row.follow_up)
            if tracking.due is not None:
                events.append(Deadline(
                    row.id, row.external_id, row.portal.value, row.title, row.url, FOLLOW_UP,
                    datetime.combine(tracking.due, time.max, tzinfo=MINSK), tracking.action,
                ))
    return sorted(events, key=lambda e: e.time)


def export_ics(events: list[Deadline], path: Path) -> None:
    calendar = Calendar()
    calendar.add("prodid", "-//RB Tender Monitor//Tender deadlines//RU")
    calendar.add("version", "2.0")
    for item in events:
        event = Event()
        event.add("uid", f"{item.portal}-{item.number}-{item.kind}@rb-tender-monitor.local")
        event.add("dtstamp", datetime.now(UTC))
        start = (item.time.astimezone(MINSK).date() if item.kind == FOLLOW_UP
                 else item.time.astimezone(UTC))
        event.add("dtstart", start)
        event.add("summary", f"{item.caption} · № {item.number} · {item.title}")
        event.add("url", item.url)
        calendar.add_component(event)
    path.write_bytes(calendar.to_ical())
