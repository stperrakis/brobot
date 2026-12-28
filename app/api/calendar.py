"""Upcoming events and the approval workflow. Nothing is written without a user's request."""
import logging
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.api.deps import Db, ServicesDep, found
from app.container import Services
from app.database import utcnow
from app.models import CalendarEvent, CalendarProposal, Deadline, Email
from app.services import audit
from app.services.calendar import UPCOMING, find_conflicts, times_body
from app.services.google_auth import GoogleError, GoogleNotConnected
from app.services.reports import replace_calendar_copy, reports_on
from app.services.retry import TemporaryError
from app.services.task_extractor import local_midnight, new_google_id, next_midnight, parse_moment
from app.services.user_settings import load_settings

log = logging.getLogger(__name__)
router = APIRouter(prefix="/calendar")
RRULE = r"^RRULE:FREQ=(DAILY|WEEKLY|MONTHLY|YEARLY)(;[A-Z]+=[A-Z0-9,+-]+){0,6}$"
_OPEN = {"PENDING", "APPROVED"}
MAX_RANGE_DAYS = 62


class EventTimes(BaseModel):
    """`start` and `end` are local times, or dates for all-day events (end date included)."""

    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=300)
    start: str = Field(max_length=40)
    end: str = Field(max_length=40)
    location: str | None = Field(default=None, max_length=300)

    def moments(self, services: Services) -> tuple[datetime, datetime, bool]:
        tz = services.config.tz
        start, end = parse_moment(self.start, tz), parse_moment(self.end, tz)
        if not start or not end or start.all_day != end.all_day:
            raise HTTPException(422, "Start and end must both be dates, or both be times")
        last = end.at
        if end.all_day:  # calendars store the day after the last one
            last = next_midnight(end.at, tz)
        if last <= start.at:
            raise HTTPException(422, "The end must be after the start")
        return start.at, last, start.all_day


class ProposalInput(EventTimes):
    recurrence: str | None = Field(default=None, pattern=RRULE, max_length=200)
    reminder_minutes: int | None = Field(default=30, ge=0, le=40320)

    @model_validator(mode="before")
    @classmethod
    def _blank_to_none(cls, data):
        return {k: (None if v == "" else v) for k, v in data.items()} if isinstance(data, dict) \
            else data


def event_view(event, services: Services) -> dict:
    tz = services.config.tz
    start, end = event.start_at.astimezone(tz), event.end_at.astimezone(tz)
    if event.all_day:
        local = {"start": start.date().isoformat(),
                 "end": (end - timedelta(hours=12)).date().isoformat()}
    else:
        local = {"start": start.strftime("%Y-%m-%dT%H:%M"), "end": end.strftime("%Y-%m-%dT%H:%M")}
    return {**local, "title": event.title, "all_day": event.all_day, "location": event.location}


def _cached_event_view(event: CalendarEvent, others: list, services: Services) -> dict:
    clashes = find_conflicts(others, event.start_at, event.end_at, event.google_id) \
        if event.busy else []
    return {**event_view(event, services), "id": event.google_id, "link": event.link,
            "recurring": event.series_id is not None, "conflicts": [c.title for c in clashes]}


def proposal_view(db: Db, proposal: CalendarProposal, services: Services) -> dict:
    clashes = find_conflicts(list(db.scalars(select(CalendarEvent))), proposal.start_at,
                             proposal.end_at, proposal.google_id)
    email = db.get(Email, proposal.email_id) if proposal.email_id else None
    return {**event_view(proposal, services), "id": proposal.id, "status": proposal.status,
            "participants": proposal.participants, "recurrence": proposal.recurrence,
            "reminder_minutes": proposal.reminder_minutes,
            "email_subject": email.subject if email else None,
            "conflicts": [c.title for c in clashes]}


@router.get("/events")
def list_events(db: Db, services: ServicesDep) -> list[dict]:
    events = list(db.scalars(select(CalendarEvent).where(CalendarEvent.end_at > utcnow())
                             .order_by(CalendarEvent.start_at).limit(200)))
    return [_cached_event_view(event, events, services) for event in events]


def _events_between(db: Db, services: Services, start: datetime, end: datetime) -> tuple[list, bool]:
    """From Google, or from the local copy (only upcoming events) if Google does not answer."""
    try:
        return services.calendar.between(start, end), True
    except (GoogleError, GoogleNotConnected, TemporaryError) as error:
        log.warning("calendar period not loaded, using the local copy: %s", error)
    return list(db.scalars(select(CalendarEvent).where(
        CalendarEvent.start_at < end, CalendarEvent.end_at > start)
        .order_by(CalendarEvent.start_at))), False


@router.get("/range")
def list_range(start: date, end: date, db: Db, services: ServicesDep) -> dict:
    """Everything from `start` up to, not including, `end`, for the month and week views."""
    if not 0 < (end - start).days <= MAX_RANGE_DAYS:
        raise HTTPException(422, f"Choose a period of 1 to {MAX_RANGE_DAYS} days")
    tz = services.config.tz
    since, until = local_midnight(start, tz), local_midnight(end, tz)
    events, complete = _events_between(db, services, since, until)
    editable = set(db.scalars(select(CalendarEvent.google_id)))
    items = [{**_cached_event_view(event, events, services), "kind": "event",
              "editable": event.google_id in editable} for event in events]
    proposals = db.scalars(select(CalendarProposal).where(
        CalendarProposal.status.in_(_OPEN), CalendarProposal.start_at < until,
        CalendarProposal.end_at > since))
    items += [{**event_view(p, services), "kind": "proposal", "id": p.id} for p in proposals]
    deadlines = db.scalars(select(Deadline).where(
        Deadline.status == "open", Deadline.due_at >= since, Deadline.due_at < until))
    for deadline in deadlines:
        due = deadline.due_at.astimezone(tz).strftime("%Y-%m-%d" if deadline.all_day
                                                      else "%Y-%m-%dT%H:%M")
        items.append({"kind": "deadline", "id": deadline.id, "title": deadline.title,
                      "start": due, "end": due, "all_day": deadline.all_day, "location": None})
    return {"items": sorted(items, key=lambda i: (i["start"][:10], not i["all_day"], i["start"])),
            "complete": complete}


def refresh_cache(db: Db, services: Services) -> None:
    """Runs after a change that Google already accepted, so a failure here must not undo it."""
    until = utcnow() + UPCOMING
    try:
        events = services.calendar.upcoming(until)
    except (GoogleError, GoogleNotConnected, TemporaryError) as error:
        log.warning("calendar copy not refreshed, the next sync will do it: %s", error)
        return
    settings = load_settings(db, services.config.ollama_model)
    replace_calendar_copy(db, events, until, tz=services.config.tz,
                          report=reports_on(services, settings))


@router.patch("/events/{event_id}")
def update_event(event_id: str, body: EventTimes, db: Db, services: ServicesDep) -> dict:
    """Changes one event, or one occurrence of a recurring event."""
    found(db.get(CalendarEvent, event_id))
    start, end, all_day = body.moments(services)
    services.calendar.update(event_id, {
        "summary": body.title, "location": body.location or "",
        **times_body(start, end, all_day, services.config.tz)})
    audit.record(db, "user", "update_event", event_id, title=body.title)
    refresh_cache(db, services)
    return {"updated": True}


@router.delete("/events/{event_id}")
def delete_event(event_id: str, db: Db, services: ServicesDep, confirm: bool = False,
                 whole_series: bool = False) -> dict:
    event = found(db.get(CalendarEvent, event_id))
    if not confirm:
        raise HTTPException(400, "Deleting an event needs explicit confirmation")
    target = event.series_id if whole_series and event.series_id else event_id
    title = event.title
    services.calendar.delete(target)
    audit.record(db, "user", "delete_event", target, title=title)
    refresh_cache(db, services)
    return {"deleted": True}


@router.get("/proposals")
def list_proposals(db: Db, services: ServicesDep) -> list[dict]:
    rows = db.scalars(select(CalendarProposal).where(CalendarProposal.status.in_(_OPEN))
                      .order_by(CalendarProposal.start_at))
    return [proposal_view(db, row, services) for row in rows]


@router.post("/proposals", status_code=201)
def add_proposal(body: ProposalInput, db: Db, services: ServicesDep) -> dict:
    start, end, all_day = body.moments(services)
    proposal = CalendarProposal(
        google_id=new_google_id(), title=body.title, start_at=start, end_at=end, all_day=all_day,
        location=body.location, recurrence=body.recurrence, participants=[],
        reminder_minutes=body.reminder_minutes)
    db.add(proposal)
    db.flush()
    audit.record(db, "user", "add_proposal", str(proposal.id), title=body.title)
    return proposal_view(db, proposal, services)


@router.post("/proposals/from-deadline/{deadline_id}", status_code=201)
def propose_deadline(deadline_id: int, db: Db, services: ServicesDep) -> dict:
    """Prepare an all-day reminder for a deadline. It still needs approval."""
    deadline = found(db.get(Deadline, deadline_id))
    tz = services.config.tz
    day = deadline.due_at.astimezone(tz).date()
    proposal = CalendarProposal(
        google_id=new_google_id(), email_id=deadline.email_id, title=f"Deadline: {deadline.title}",
        start_at=local_midnight(day, tz), end_at=local_midnight(day + timedelta(days=1), tz),
        all_day=True, participants=[], reminder_minutes=24 * 60, from_deadline=True)
    db.add(proposal)
    db.flush()
    audit.record(db, "user", "add_proposal", str(proposal.id), title=proposal.title)
    return proposal_view(db, proposal, services)


def _open_proposal(db: Db, proposal_id: int) -> CalendarProposal:
    proposal = found(db.get(CalendarProposal, proposal_id))
    if proposal.status not in _OPEN:
        raise HTTPException(409, f"This proposal is already {proposal.status.lower()}")
    return proposal


@router.patch("/proposals/{proposal_id}")
def edit_proposal(proposal_id: int, body: ProposalInput, db: Db, services: ServicesDep) -> dict:
    proposal = _open_proposal(db, proposal_id)
    proposal.start_at, proposal.end_at, proposal.all_day = body.moments(services)
    proposal.title, proposal.location = body.title, body.location
    proposal.recurrence, proposal.reminder_minutes = body.recurrence, body.reminder_minutes
    proposal.status = "PENDING"  # an earlier dry-run approval was for the old version
    audit.record(db, "user", "edit_proposal", str(proposal.id), title=proposal.title)
    return proposal_view(db, proposal, services)


class Approval(BaseModel):
    allow_conflicts: bool = False


@router.post("/proposals/{proposal_id}/approve")
def approve(proposal_id: int, body: Approval, db: Db, services: ServicesDep) -> dict:
    proposal = _open_proposal(db, proposal_id)
    if services.auth.is_connected():  # check the real calendar, not the copy
        margin = timedelta(minutes=1)
        events = services.calendar.between(proposal.start_at - margin, proposal.end_at + margin)
        clashes = find_conflicts(events, proposal.start_at, proposal.end_at, proposal.google_id)
        if clashes and not body.allow_conflicts:
            raise HTTPException(409, {"message": "This overlaps other events",
                                      "conflicts": [c.title for c in clashes]})
    live = services.live
    if live:
        services.calendar.create(proposal)
    proposal.status = "CREATED" if live else "APPROVED"
    proposal.decided_at = datetime.now(timezone.utc)
    audit.record(db, "user", "approve_proposal", str(proposal.id), dry_run=not live,
                 title=proposal.title)
    if live:
        refresh_cache(db, services)
    return proposal_view(db, proposal, services)


@router.post("/proposals/{proposal_id}/reject")
def reject(proposal_id: int, db: Db) -> dict:
    proposal = _open_proposal(db, proposal_id)
    proposal.status, proposal.decided_at = "REJECTED", utcnow()
    audit.record(db, "user", "reject_proposal", str(proposal.id), title=proposal.title)
    return {"status": proposal.status}
