"""События закупок и совместимый с календарями экспорт iCalendar."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from icalendar import Calendar, Event

from app.database.models import Tender

DEADLINES = {
    "submission_deadline": "Подача предложений",
    "auction_at": "Торги",
    "clarification_deadline": "Запрос разъяснений",
}


@dataclass(frozen=True)
class Deadline:
    tender_id: int
    number: str
    portal: str
    title: str
    url: str
    kind: str
    time: datetime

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
    return sorted(events, key=lambda e: e.time)


def export_ics(events: list[Deadline], path: Path) -> None:
    calendar = Calendar()
    calendar.add("prodid", "-//RB Tender Monitor//Tender deadlines//RU")
    calendar.add("version", "2.0")
    for item in events:
        event = Event()
        event.add("uid", f"{item.portal}-{item.number}-{item.kind}@rb-tender-monitor.local")
        event.add("dtstamp", datetime.now(UTC))
        event.add("dtstart", item.time.astimezone(UTC))
        event.add("summary", f"{DEADLINES[item.kind]} · № {item.number} · {item.title}")
        event.add("url", item.url)
        calendar.add_component(event)
    path.write_bytes(calendar.to_ical())
