"""Validate dates suggested by the model and turn them into tasks, deadlines and proposals."""
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.models import CalendarProposal, Deadline, Email, EmailAnalysis, Task

_MAX_AHEAD = timedelta(days=730)
_DEFAULT_LENGTH = timedelta(hours=1)
_RELATIVE = re.compile(
    r"(?<!\w)(today|tonight|tomorrow|aujourd'hui|ce soir|demain|next week|semaine prochaine|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day|lundi|mardi|mercredi|jeudi|vendredi|samedi|"
    r"dimanche|(?:in|within|dans|sous) \w+ (?:hours?|days?|weeks?|heures?|jours?|semaines?))(?!\w)",
    re.I)


@dataclass(frozen=True)
class Moment:
    at: datetime  # UTC
    all_day: bool


def local_midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time(), tzinfo=tz).astimezone(timezone.utc)


def next_midnight(moment: datetime, tz: ZoneInfo) -> datetime:
    """Calendars store all-day events up to the start of the following day."""
    return local_midnight(moment.astimezone(tz).date() + timedelta(days=1), tz)


def _end_of_day(moment: datetime, tz: ZoneInfo) -> datetime:
    return next_midnight(moment, tz) - timedelta(minutes=1)


def parse_moment(text: str | None, tz: ZoneInfo) -> Moment | None:
    """Read an ISO date or datetime. Without an offset it is local time (Europe/Paris)."""
    if not text:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text.strip()):
            return Moment(local_midnight(date.fromisoformat(text.strip()), tz), True)
        value = datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=tz)
    return Moment(value.astimezone(timezone.utc), False)


def _is_grounded(moment: Moment, text: str, tz: ZoneInfo) -> bool:
    """Models invent dates. The day must appear in the email, or a word like "tomorrow"."""
    day = moment.at.astimezone(tz).day
    return bool(re.search(rf"(?<!\d)0?{day}(?!\d)", text) or _RELATIVE.search(text))


def checked_moment(value: str | None, *, text: str, received: datetime,
                   tz: ZoneInfo) -> Moment | None:
    moment = parse_moment(value, tz)
    if moment is None or not _is_grounded(moment, text, tz):
        return None
    earliest = received - timedelta(days=1)
    return moment if earliest <= moment.at <= received + _MAX_AHEAD else None


def new_google_id() -> str:
    """Our own event id, so approving twice can never create two events."""
    return "pa" + uuid.uuid4().hex


def store_extraction(db: Session, email: Email, analysis: EmailAnalysis, *, text: str,
                     participants: list[str], tz: ZoneInfo) -> bool:
    """Save what was found. Returns True if there is a valid deadline."""
    received = email.received_at or datetime.now(timezone.utc)
    title = analysis.suggested_task or email.subject or analysis.summary
    deadline = checked_moment(analysis.deadline, text=text, received=received, tz=tz)
    if deadline:
        due = _end_of_day(deadline.at, tz) if deadline.all_day else deadline.at
        db.add(Deadline(email_id=email.id, title=title, due_at=due, all_day=deadline.all_day))
    if analysis.suggested_task or analysis.action_required:
        db.add(Task(email_id=email.id, title=title, due_at=due if deadline else None))

    start = checked_moment(analysis.event_start, text=text, received=received, tz=tz)
    if start:
        end = parse_moment(analysis.event_end, tz)
        if end and end.all_day:
            end = Moment(next_midnight(end.at, tz), True)  # the model names the last day
        default_end = next_midnight(start.at, tz) if start.all_day else start.at + _DEFAULT_LENGTH
        valid_end = end and end.all_day == start.all_day and end.at > start.at
        db.add(CalendarProposal(
            google_id=new_google_id(), email_id=email.id,
            title=analysis.event_title or email.subject or "Event",
            start_at=start.at, end_at=end.at if valid_end else default_end,
            all_day=start.all_day, location=analysis.event_location,
            participants=participants, reminder_minutes=30))
    return deadline is not None
