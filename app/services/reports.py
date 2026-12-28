"""Reports that the assistant places in the user's own inbox.

What is worth reporting is first stored in `report_items`, and then put into one message. So a
report survives an outage and nothing is reported twice.
"""
import re
import uuid
from datetime import datetime, timedelta
from email.utils import parseaddr
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.container import Services
from app.database import utcnow
from app.models import (
    CalendarEvent, CalendarProposal, Classification, Deadline, Email, EmailClassification,
    ReportItem, Setting, Task,
)
from app.services import audit
from app.services.calendar import Event
from app.services.user_settings import UserSettings

ATTENTION = frozenset({Classification.URGENT, Classification.ACTION_REQUIRED,
                       Classification.REPLY_REQUIRED, Classification.DEADLINE})
_TITLES = {
    "answer": ("Answer to your message", "answer to your message"),
    "email": ("Needs your attention", "needs your attention"),
    "event": ("New in your calendar", "new in your calendar"),
    "proposal": ("Events found in emails, waiting for your approval in the dashboard",
                 "to approve"),
}
_SEEN_UNTIL = "calendar_seen_until"
_LINK = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+(?:\.[\w-]+)+/\S*", re.I)
_DOT = re.compile(r"(?<=[\w-])\.(?=[^\W\d_]{2})")  # mail programs turn "word.word" into a link
_ADDRESS = re.compile(r"[\w.+-]+@[\w.-]+")
_COPIED = tuple(name for name in Event.__dataclass_fields__ if name != "created_at")
_MAX_ITEMS, _MAX_LISTED, _KEEP_DAYS = 50, 8, 90


def reports_on(services: Services, settings: UserSettings) -> bool:
    return settings.email_reports and services.auth.can_report()


def plain(text: str) -> str:
    """Text from an email, on one line and without links: a report looks trustworthy."""
    return _DOT.sub("[.]", _LINK.sub("[link]", " ".join(text.split())[:300]))


def when(start: datetime, end: datetime | None, all_day: bool, tz: ZoneInfo) -> str:
    first = start.astimezone(tz)
    if all_day:
        last = (end - timedelta(hours=12)).astimezone(tz) if end else first
        day = f"{first:%a %d %b %Y}"
        return day if last.date() <= first.date() else f"{day} to {last:%a %d %b %Y}"
    text = f"{first:%a %d %b %Y, %H:%M}"
    if not end:
        return text
    last = end.astimezone(tz)
    return f"{text} to {last:%H:%M}" if last.date() == first.date() else \
        f"{text} to {last:%a %d %b, %H:%M}"


def event_text(event, tz: ZoneInfo) -> str:
    place = f" ({plain(event.location)})" if event.location else ""
    return f"{when(event.start_at, event.end_at, event.all_day, tz)}: {plain(event.title)}{place}"


def email_text(email: Email, kind: str, summary: str) -> str:
    name, address = parseaddr(email.sender)
    address = address if _ADDRESS.fullmatch(address) else plain(address)
    return (f"{kind.replace('_', ' ').capitalize()}: {plain(email.subject)}\n"
            f"  From {plain(name)} <{address}>\n  {plain(summary)}\n"
            f"  https://mail.google.com/mail/#all/{email.thread_id}")


def note(db: Session, kind: str, key: str, text: str) -> None:
    """Only once for each key, also if the dashboard and the sync notice it together."""
    db.execute(insert(ReportItem).values(kind=kind, key=key, text=text, created_at=utcnow())
               .on_conflict_do_nothing())


def note_email(db: Session, email: Email, classification: str, summary: str, tz: ZoneInfo) -> None:
    """Report a new email if the user has something to do, and any event that was found in it."""
    if classification in ATTENTION:
        note(db, "email", f"email-{email.id}", email_text(email, classification, summary))
    for proposal in db.scalars(select(CalendarProposal).where(
            CalendarProposal.email_id == email.id, CalendarProposal.status == "PENDING")):
        note(db, "proposal", f"proposal-{proposal.id}", event_text(proposal, tz))


def replace_calendar_copy(db: Session, events: list[Event], until: datetime, *, tz: ZoneInfo,
                          report: bool) -> None:
    """Store the upcoming events, and report those that were not there before.

    Every day, later events come into view. They are not new, so only the period that was
    already visible last time counts. `created_since` finds new events further ahead.
    """
    known = {row.series_id or row.google_id for row in db.scalars(select(CalendarEvent))}
    seen = db.get(Setting, _SEEN_UNTIL)
    if seen and report:
        limit = datetime.fromisoformat(seen.value)
        note_events(db, [e for e in events if e.start_at < limit
                         and (e.series_id or e.google_id) not in known], tz)
    db.execute(delete(CalendarEvent))
    db.add_all(CalendarEvent(**{name: getattr(event, name) for name in _COPIED})
               for event in events)
    db.merge(Setting(key=_SEEN_UNTIL, value=until.isoformat()))


def note_events(db: Session, events: list[Event], tz: ZoneInfo) -> None:
    """A recurring event is reported once, with its first date."""
    for event in events:
        repeats = " (repeats)" if event.series_id else ""
        note(db, "event", f"event-{event.series_id or event.google_id}",
             event_text(event, tz) + repeats)


def compose(items: list[ReportItem]) -> tuple[str, str]:
    """Subject and body. The subject never contains text from an email."""
    subjects, parts = [], []
    for kind, (title, short) in _TITLES.items():
        texts = [item.text for item in items if item.kind == kind]
        if texts:
            subjects.append(short if kind == "answer" else f"{len(texts)} {short}")
            parts.append(f"{title.upper()}\n\n" + "\n\n".join(texts))
    return "Assistant: " + ", ".join(subjects), "\n\n\n".join(parts) + (
        "\n\n--\nWritten by your assistant on the Raspberry Pi. To give it an instruction, send "
        "yourself an email without a subject.\n")


def _unsent(services: Services) -> list[ReportItem]:
    with services.sessions() as db:
        return list(db.scalars(select(ReportItem).where(ReportItem.sent_at.is_(None))
                               .order_by(ReportItem.id).limit(_MAX_ITEMS)))


def _mark_sent(services: Services, items: list[ReportItem], gmail_id: str, thread_id: str) -> None:
    with services.sessions.begin() as db:
        for item in items:
            db.get(ReportItem, item.id).sent_at = utcnow()
        # Known from now on, so the report itself is never analysed.
        if not db.scalar(select(Email.id).where(Email.gmail_id == gmail_id)):
            db.add(Email(gmail_id=gmail_id, thread_id=thread_id, status="REPORT"))
        audit.record(db, "assistant", "report", gmail_id, items=len(items))
        db.execute(delete(ReportItem).where(
            ReportItem.sent_at < utcnow() - timedelta(days=_KEEP_DAYS)))


def send_reports(services: Services) -> None:
    """Put everything that was not reported yet into one message."""
    # An earlier attempt may have arrived although its answer was lost.
    tried = _unsent(services)
    for message_id in sorted({item.message_id for item in tried if item.message_id}):
        found = services.gmail.list_ids(f"rfc822msgid:{message_id}")
        if found:
            _mark_sent(services, [i for i in tried if i.message_id == message_id], *found[0])
    items = _unsent(services)
    if not items:
        return
    message_id = f"{uuid.uuid4().hex}@brobot.invalid"
    with services.sessions.begin() as db:
        for item in items:
            db.get(ReportItem, item.id).message_id = message_id
    message = services.gmail.add_report(*compose(items), message_id)
    _mark_sent(services, items, message["id"], message["threadId"])


def is_own_report(db: Session, headers: dict[str, str]) -> bool:
    """A copy of a report. The random id cannot be guessed by others."""
    message_id = headers.get("message-id", "").strip(" <>")
    return bool(message_id) and db.scalar(
        select(ReportItem.id).where(ReportItem.message_id == message_id).limit(1)) is not None


def overview_text(db: Session, tz: ZoneInfo) -> str:
    """The answer to "status"."""
    now, week = utcnow(), utcnow() + timedelta(days=7)
    emails = db.scalars(select(Email).join(EmailClassification).where(
        Email.is_unread, Email.status == "DONE").order_by(Email.received_at.desc()).limit(200))
    urgent = [email_text(e, e.result.effective, e.result.summary) for e in emails
              if e.result.effective in ATTENTION]
    deadlines = [f"{when(d.due_at, None, d.all_day, tz)}: {plain(d.title)}" for d in db.scalars(
        select(Deadline).where(Deadline.status == "open", Deadline.due_at > now)
        .order_by(Deadline.due_at).limit(_MAX_LISTED))]
    events = [event_text(e, tz) for e in db.scalars(select(CalendarEvent).where(
        CalendarEvent.end_at > now, CalendarEvent.start_at < week)
        .order_by(CalendarEvent.start_at).limit(20))]
    tasks = [f"#{t.id} {plain(t.title)}" for t in db.scalars(select(Task).where(
        Task.status == "open").order_by(Task.id.desc()).limit(_MAX_LISTED))]
    sections = (("Unread and needs action", urgent[:_MAX_LISTED]), ("Next 7 days", events),
                ("Deadlines", deadlines), ("Tasks", tasks))
    return "\n\n".join(f"{title}:\n" + ("\n".join(lines) or "nothing")
                       for title, lines in sections)
