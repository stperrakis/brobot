"""Examples for fine-tuning a model later: what it saw, what it said, what the user made of it.

Everything stays in the local database until the user downloads it.
"""
import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.database import utcnow
from app.models import (
    AuditLog, CalendarProposal, Deadline, Email, EmailAnalysis, EmailClassification, Setting,
    Task, TrainingExample,
)
from app.services.policy import CALM

SORTING, REPLY = "sorting", "reply"
SENT_STATE = "sent_replies"  # where to look for sent messages next, and which ones wait
_DECIDED = ("APPROVED", "CREATED", "REJECTED")
_ROWS_AT_ONCE = 50

log = logging.getLogger(__name__)


def record(sessions: sessionmaker, kind: str, email_id: int, model: str, prompt: list[dict],
           answer: str) -> None:
    """A problem here must not stop the work on the email itself."""
    try:
        with sessions.begin() as db:
            db.add(TrainingExample(kind=kind, email_id=email_id, model=model, prompt=prompt,
                                   answer=answer))
    except Exception as problem:
        log.error("example for email %s was not saved: %s", email_id, type(problem).__name__)


def forget_sent(db: Session) -> None:
    """Only messages sent from now on are collected."""
    db.merge(Setting(key=SENT_STATE, value={"since": utcnow().isoformat(), "waiting": []}))


def latest_reply(db: Session, email_id: int) -> TrainingExample | None:
    return db.scalar(select(TrainingExample).where(
        TrainingExample.kind == REPLY, TrainingExample.email_id == email_id)
        .order_by(TrainingExample.id.desc()).limit(1))


def note_edit(db: Session, email_id: int, text: str) -> None:
    """The user improved a draft. A reply that was really sent counts more."""
    example = latest_reply(db, email_id)
    if example and example.better_from != "sent":
        example.better, example.better_from = text, "edited"


def _event_facts(proposal: CalendarProposal, tz: ZoneInfo) -> dict:
    """What the model should have said about the event."""
    if proposal.status == "REJECTED":
        return dict.fromkeys(("event_title", "event_start", "event_end", "event_location"))
    start, end = proposal.start_at.astimezone(tz), proposal.end_at.astimezone(tz)
    if proposal.all_day:  # the model names the last day, the calendar the day after it
        last = end - timedelta(days=1)
        shown = [f"{start:%Y-%m-%d}", f"{last:%Y-%m-%d}" if last.date() > start.date() else None]
    else:
        shown = [f"{start:%Y-%m-%dT%H:%M}", f"{end:%Y-%m-%dT%H:%M}"]
    return {"event_title": proposal.title, "event_location": proposal.location,
            "event_start": shown[0], "event_end": shown[1]}


def _class_facts(result: EmailClassification) -> dict:
    facts: dict = {}
    if result.user_classification:
        facts = {"classification": result.user_classification}
        if result.user_classification in CALM:
            facts |= {"action_required": False, "reply_required": False, "deadline": None,
                      "suggested_task": None, "importance": "low"}
    if result.importance_chosen_at:
        facts = {**facts, "importance": result.chosen_importance}
    return facts


def _decisions(db: Session, tz: ZoneInfo) -> dict[int, dict]:
    """For each email the user judged: the facts to change. Empty if everything was right."""
    decided: dict[int, dict] = {
        result.email_id: _class_facts(result) for result in db.scalars(
            select(EmailClassification).where(or_(
                EmailClassification.user_classification.is_not(None),
                EmailClassification.importance_chosen_at.is_not(None))))}

    def add(email_id: int, facts: dict) -> None:
        decided[email_id] = {**decided.get(email_id, {}), **facts}

    for table, name in ((Task, "suggested_task"), (Deadline, "deadline")):
        states: dict[int, set[str]] = {}
        for email_id, status in db.execute(
                select(table.email_id, table.status).where(table.email_id.is_not(None))):
            states.setdefault(email_id, set()).add(status)
        for email_id, found in states.items():
            if found == {"dismissed"}:
                add(email_id, {name: None})
            elif "done" in found:
                add(email_id, {})
    for proposal in db.scalars(select(CalendarProposal).where(
            CalendarProposal.email_id.is_not(None), CalendarProposal.from_deadline.is_(False),
            CalendarProposal.status.in_(_DECIDED)).order_by(CalendarProposal.id)):
        add(proposal.email_id, _event_facts(proposal, tz))
    return decided


def _sorting_answer(example: TrainingExample, changes: dict) -> str:
    answer = {**json.loads(example.answer), **changes}
    if changes:  # the model's reasons do not fit an answer that it did not give
        answer |= {"explanation": "", "confidence": 1.0}
    return EmailAnalysis.model_validate(answer).model_dump_json()


def _reply_answer(example: TrainingExample) -> str:
    try:
        questions = json.loads(example.answer)["questions"]
    except (ValueError, KeyError, TypeError):
        questions = []
    return json.dumps({"questions": questions, "reply": example.better}, ensure_ascii=False)


def export(db: Session, kind: str, tz: ZoneInfo) -> Iterator[dict]:
    """Chat examples with the answer the model should have given.

    Only emails about which the user decided something: training on the model's own unchecked
    answers would teach it to repeat its mistakes.
    """
    decided = _decisions(db, tz) if kind == SORTING else {}
    query = select(TrainingExample).where(TrainingExample.kind == kind).order_by(TrainingExample.id)
    if kind == REPLY:
        query = query.where(TrainingExample.better.is_not(None))
    for example in db.scalars(query.execution_options(yield_per=_ROWS_AT_ONCE)):
        if kind == REPLY:
            answer, source = _reply_answer(example), example.better_from
        elif example.email_id in decided:
            changes = decided[example.email_id]
            answer = _sorting_answer(example, changes)
            source = "corrected" if changes else "confirmed"
        else:
            continue
        yield {"messages": [*example.prompt, {"role": "assistant", "content": answer}],
               "source": source}


def export_actions(db: Session) -> Iterator[dict]:
    """Everything the user did in the dashboard, and the class and sender of the email."""
    rows = db.execute(
        select(AuditLog, Email.sender, EmailClassification.classification)
        .outerjoin(Email, Email.gmail_id == AuditLog.target)
        .outerjoin(EmailClassification, EmailClassification.email_id == Email.id)
        .where(AuditLog.actor == "user").order_by(AuditLog.id))
    for row, sender, classification in rows:
        yield {"at": row.at.isoformat(), "action": row.action, "target": row.target,
               "detail": row.detail, "sender": sender, "ai_classification": classification}


def counts(db: Session, tz: ZoneInfo) -> dict:
    """Without reading the examples themselves, which would be slow on the Pi."""
    decided = _decisions(db, tz)
    sorting = db.scalars(select(TrainingExample.email_id).where(TrainingExample.kind == SORTING))
    return {
        "collected": db.scalar(select(func.count(TrainingExample.id))),
        "sorting": sum(email_id in decided for email_id in sorting),
        "replies": db.scalar(select(func.count(TrainingExample.id)).where(
            TrainingExample.kind == REPLY, TrainingExample.better.is_not(None))),
        "actions": db.scalar(select(func.count(AuditLog.id)).where(AuditLog.actor == "user"))}
