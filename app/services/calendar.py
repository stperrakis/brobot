"""Google Calendar operations. Only ever called for writes from a user's click."""
import html
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

from app.models import CalendarProposal
from app.services.gmail import WriteBlocked
from app.services.google_auth import GoogleApi, GoogleError
from app.services.task_extractor import parse_moment

_MAX_EVENTS = 500
UPCOMING = timedelta(days=60)  # how far ahead the local copy goes


@dataclass(frozen=True)
class Event:
    google_id: str
    series_id: str | None
    title: str
    start_at: datetime
    end_at: datetime
    all_day: bool
    busy: bool
    location: str | None
    link: str | None
    created_at: datetime | None = None


def _to_event(item: dict, tz: ZoneInfo) -> Event | None:
    start = parse_moment(item.get("start", {}).get("dateTime") or
                         item.get("start", {}).get("date"), tz)
    end = parse_moment(item.get("end", {}).get("dateTime") or item.get("end", {}).get("date"), tz)
    if item.get("status") == "cancelled" or not start or not end:
        return None
    declined = any(a.get("self") and a.get("responseStatus") == "declined"
                   for a in item.get("attendees", []))
    return Event(
        google_id=item["id"], series_id=item.get("recurringEventId") or (item["id"] if "recurrence" in item else None),
        title=item.get("summary", "(no title)"), start_at=start.at, end_at=end.at,
        all_day=start.all_day, busy=item.get("transparency") != "transparent" and not declined,
        location=item.get("location"), link=item.get("htmlLink"),
        created_at=created.at if (created := parse_moment(item.get("created"), tz)) else None)


def find_conflicts(events: list, start: datetime, end: datetime,
                   ignore_id: str | None = None) -> list:
    """Busy events that overlap. Back-to-back events do not conflict."""
    return [e for e in events
            if e.busy and e.google_id != ignore_id and e.start_at < end and e.end_at > start]


def times_body(start: datetime, end: datetime, all_day: bool, tz: ZoneInfo) -> dict:
    if all_day:
        return {"start": {"date": start.astimezone(tz).date().isoformat(), "dateTime": None},
                "end": {"date": end.astimezone(tz).date().isoformat(), "dateTime": None}}
    return {key: {"dateTime": value.astimezone(tz).isoformat(), "timeZone": tz.key, "date": None}
            for key, value in (("start", start), ("end", end))}


def proposal_body(proposal: CalendarProposal, tz: ZoneInfo) -> dict:
    # Participants go in the description. As attendees, Google could contact them.
    # Escaped because Google shows descriptions as HTML and senders choose their own names.
    people = html.escape(", ".join(proposal.participants))
    body = {"id": proposal.google_id, "summary": proposal.title,
            "location": proposal.location or "",
            "description": f"Participants: {people}" if people else "",
            **{key: {k: v for k, v in value.items() if v is not None} for key, value in
               times_body(proposal.start_at, proposal.end_at, proposal.all_day, tz).items()}}
    if proposal.recurrence:
        body["recurrence"] = [proposal.recurrence]
    if proposal.reminder_minutes is not None:
        body["reminders"] = {"useDefault": False, "overrides": [
            {"method": "popup", "minutes": proposal.reminder_minutes}]}
    return body


class CalendarClient:
    def __init__(self, api: GoogleApi, calendar_id: str, tz: ZoneInfo,
                 can_write: Callable[[], bool]):
        self._api = api
        self._url = ("https://www.googleapis.com/calendar/v3/calendars/"
                     f"{quote(calendar_id, safe='')}/events")
        self._tz = tz
        self._can_write = can_write

    def upcoming(self, until: datetime) -> list[Event]:
        return self.between(datetime.now(timezone.utc), until)

    def created_since(self, moment: datetime) -> list[Event]:
        """New events, however far ahead. A recurring event is one event here."""
        events = self._list({"updatedMin": moment.isoformat(), "singleEvents": "false",
                             "timeMin": datetime.now(timezone.utc).isoformat()})
        return [e for e in events if e.created_at and e.created_at >= moment]

    def between(self, start: datetime, end: datetime) -> list[Event]:
        """Events in a period; recurring events are expanded into single occurrences."""
        return self._list({"timeMin": start.isoformat(), "timeMax": end.isoformat(),
                           "singleEvents": "true", "orderBy": "startTime"})

    def _list(self, query: dict) -> list[Event]:
        events: list[Event] = []
        page: str | None = None
        while len(events) < _MAX_EVENTS:
            params = {**query, "maxResults": 250, **({"pageToken": page} if page else {})}
            reply = self._api.request("GET", self._url, params=params)
            events += [e for item in reply.get("items", []) if (e := _to_event(item, self._tz))]
            page = reply.get("nextPageToken")
            if not page:
                break
        return events

    def _write(self, method: str, event_id: str | None, body: dict | None = None) -> dict:
        if not self._can_write():
            raise WriteBlocked("dry-run mode: Google Calendar was not changed")
        url = f"{self._url}/{quote(event_id, safe='')}" if event_id else self._url
        return self._api.request(method, url, params={"sendUpdates": "none"}, body=body)

    def create(self, proposal: CalendarProposal) -> None:
        try:
            self._write("POST", None, proposal_body(proposal, self._tz))
        except GoogleError as error:
            if error.status != 409:  # 409: our id exists, so an earlier attempt worked
                raise

    def update(self, event_id: str, changes: dict) -> None:
        self._write("PATCH", event_id, changes)

    def delete(self, event_id: str) -> None:
        try:
            self._write("DELETE", event_id)
        except GoogleError as error:
            if error.status not in (404, 410):  # already gone
                raise
