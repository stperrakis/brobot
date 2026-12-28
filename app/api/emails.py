from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update

from app.api.deps import Db, ServicesDep, found
from app.database import utcnow
from app.models import Classification, Draft, Email, EmailClassification, Importance
from app.scheduler.sync import is_protected, labels_for
from app.services import audit
from app.services.replies import envelope_of
from app.services.text import extract_body, headers_of
from app.services.training import note_edit
from app.services.user_settings import load_settings

router = APIRouter(prefix="/emails")
PAGE_SIZE = 25
MAX_SHOWN_CHARS = 50_000
EFFECTIVE = func.coalesce(EmailClassification.user_classification,
                          EmailClassification.classification)


def _editable(draft: Draft) -> bool:
    """Not while it is being written or saved, or if we do not know which draft in Gmail it is."""
    in_gmail = draft.status == "SAVED" and draft.gmail_draft_id is not None
    return bool(draft.text) and (in_gmail or draft.status in {"READY", "FAILED"})


def draft_view(draft: Draft | None) -> dict | None:
    if draft is None or draft.status == "NOT_NEEDED":
        return None
    return {"status": draft.status, "origin": draft.origin, "to": draft.recipients,
            "text": draft.text, "updated_at": draft.updated_at, "editable": _editable(draft)}


def _importance_from(result: EmailClassification) -> str:
    if result.importance_chosen_at:
        return "you"
    return "learned" if result.chosen_importance else "ai"


def email_view(email: Email) -> dict:
    result = email.result
    return {
        "id": email.id, "sender": email.sender, "subject": email.subject,
        "received_at": email.received_at, "is_unread": email.is_unread,
        "protected": email.protected, "status": email.status,
        "gmail_url": f"https://mail.google.com/mail/#all/{email.thread_id}",
        "classification": result.effective, "ai_classification": result.classification,
        "corrected": result.user_classification is not None, "topic": result.topic,
        "academic": result.academic,
        "importance": result.effective_importance, "importance_from": _importance_from(result),
        "confidence": result.confidence,
        "model_confidence": result.model_confidence, "needs_review": result.needs_review,
        "action_required": result.action_required, "reply_required": result.reply_required,
        "may_mark_read": result.may_mark_read, "summary": result.summary,
        "explanation": result.explanation, "reasons": result.reasons, "model": result.model,
        "draft": draft_view(email.draft),
    }


@router.get("")
def list_emails(db: Db, classification: Classification | None = None, review: bool = False,
                academic: bool = False,
                q: Annotated[str, Query(max_length=100)] = "",
                page: Annotated[int, Query(ge=1, le=10000)] = 1) -> dict:
    query = select(Email).join(EmailClassification)
    if classification:
        query = query.where(EFFECTIVE == classification.value)
    if review:
        query = query.where(EmailClassification.needs_review,
                            EmailClassification.user_classification.is_(None))
    if academic:
        query = query.where(EmailClassification.academic)
    if q.strip():
        query = query.where(or_(*(column.icontains(q.strip(), autoescape=True) for column in
                                  (Email.subject, Email.sender, EmailClassification.summary))))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(Email.received_at.desc())
                      .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE))
    return {"total": total, "page": page, "pages": max(1, -(-total // PAGE_SIZE)),
            "items": [email_view(row) for row in rows]}


def _classified(db: Db, email_id: int) -> Email:
    email = found(db.get(Email, email_id))
    found(email.result)
    return email


class ReadState(BaseModel):
    read: bool


@router.post("/{email_id}/read")
def set_read(email_id: int, body: ReadState, db: Db, services: ServicesDep) -> dict:
    email = _classified(db, email_id)
    services.gmail.modify(email.gmail_id, unread=not body.read)
    email.is_unread = not body.read
    audit.record(db, "user", "mark_read" if body.read else "mark_unread", email.gmail_id)
    return email_view(email)


class Correction(BaseModel):
    classification: Classification | None  # null goes back to the AI's answer


@router.put("/{email_id}/classification")
def correct(email_id: int, body: Correction, db: Db, services: ServicesDep) -> dict:
    email = _classified(db, email_id)
    email.result.user_classification = body.classification
    email.result.corrected_at = utcnow()
    _update_labels(email, db, services)
    audit.record(db, "user", "correct_classification", email.gmail_id,
                 before=email.result.classification, after=body.classification)
    return email_view(email)


def _update_labels(email: Email, db: Db, services: ServicesDep) -> None:
    # Without autoflush: the database must not stay locked while we wait for Gmail.
    with db.no_autoflush:
        labels = labels_for(db, email)
        settings = load_settings(db, services.config.ollama_model)
    if services.live and email.status == "DONE" and not is_protected(email, settings):
        services.gmail.modify(email.gmail_id, ai_labels=labels)


class AcademicMark(BaseModel):
    academic: bool


@router.put("/{email_id}/academic")
def mark_academic(email_id: int, body: AcademicMark, db: Db, services: ServicesDep) -> dict:
    email = _classified(db, email_id)
    email.result.academic = body.academic
    _update_labels(email, db, services)
    audit.record(db, "user", "mark_academic" if body.academic else "mark_not_academic",
                 email.gmail_id)
    return email_view(email)


class ImportanceChoice(BaseModel):
    importance: Importance | None  # null goes back to the AI's answer


@router.put("/{email_id}/importance")
def choose_importance(email_id: int, body: ImportanceChoice, db: Db,
                      services: ServicesDep) -> dict:
    """Also remembered for new emails from the same sender."""
    email = _classified(db, email_id)
    email.result.chosen_importance = body.importance
    email.result.importance_chosen_at = utcnow() if body.importance else None
    _update_labels(email, db, services)
    audit.record(db, "user", "choose_importance", email.gmail_id, importance=body.importance)
    return email_view(email)


class Protection(BaseModel):
    protected: bool


@router.put("/{email_id}/protection")
def protect(email_id: int, body: Protection, db: Db) -> dict:
    email = _classified(db, email_id)
    if email.protected == body.protected:
        raise HTTPException(409, "Nothing to change")
    email.protected = body.protected
    audit.record(db, "user", "protect" if body.protected else "unprotect", email.gmail_id)
    return email_view(email)


@router.get("/{email_id}/body")
def read_body(email_id: int, db: Db, services: ServicesDep) -> dict:
    """The text of the email, read from Gmail each time and not stored here."""
    email = _classified(db, email_id)
    body = extract_body(services.gmail.get_message(email.gmail_id)["payload"])
    return {"text": body.text[:MAX_SHOWN_CHARS], "shortened": len(body.text) > MAX_SHOWN_CHARS,
            "attachments": body.attachments}


@router.get("/{email_id}/draft")
def get_draft(email_id: int, db: Db) -> dict | None:
    return draft_view(_classified(db, email_id).draft)


@router.post("/{email_id}/draft", status_code=202)
def request_draft(email_id: int, db: Db, services: ServicesDep, request: Request,
                  after: BackgroundTasks) -> dict:
    """Ask for a draft reply. It takes the model a few minutes."""
    email = _classified(db, email_id)
    if not services.auth.is_connected():
        raise HTTPException(409, "Google is not connected yet. Connect it in the settings.")
    draft = email.draft or Draft(email_id=email.id)
    if draft.status == "QUEUED" or draft.status == "SAVING" and services.live:
        raise HTTPException(409, "This draft is already being written")
    draft.origin, draft.status, draft.text = "user", "QUEUED", ""
    draft.recipients = ""
    db.add(draft)
    audit.record(db, "user", "request_draft", email.gmail_id)
    db.flush()
    after.add_task(request.app.state.scheduler.write_drafts)  # once the request is saved
    return draft_view(draft)


class DraftText(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=10_000, pattern=r"\S")]


@router.put("/{email_id}/draft")
def edit_draft(email_id: int, body: DraftText, db: Db, services: ServicesDep) -> dict:
    """Change the text here, and in Gmail if the draft is already there."""
    email = _classified(db, email_id)
    draft = found(email.draft)
    if draft.status == "SAVED" and not draft.gmail_draft_id:
        raise HTTPException(409, "Please change this draft in Gmail")
    if not _editable(draft):
        raise HTTPException(409, "This draft is not ready yet")
    unchanged = (Draft.id == draft.id, Draft.status == draft.status,
                 Draft.updated_at == draft.updated_at)
    if draft.status == "SAVED":
        headers = headers_of(services.gmail.get_message(email.gmail_id)["payload"])
        values = {"gmail_message_id": services.gmail.change_draft(
            draft.gmail_draft_id, draft.gmail_message_id, envelope_of(headers), body.text,
            email.thread_id)}
    else:
        # The next check saves it in Gmail, unless in dry run. From now on it is the user's own
        # text, so it is kept even if there is another draft in the conversation.
        values = {"status": "READY", "origin": "user"}
    # The assistant may be saving this draft, or the user may have asked for another one.
    if not db.execute(update(Draft).where(*unchanged).values(text=body.text, **values)
                      .execution_options(synchronize_session=False)).rowcount:
        raise HTTPException(409, "This draft has just changed. Copy your text and try again.")
    if load_settings(db, services.config.ollama_model).collect_training:
        note_edit(db, email.id, body.text)
    audit.record(db, "user", "edit_draft", email.gmail_id)
    db.refresh(draft)
    return draft_view(draft)
