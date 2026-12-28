"""Possible real emails in the Spam folder."""
from fastapi import APIRouter
from sqlalchemy import func, select

from app.api.deps import Db, found
from app.models import SpamCheck
from app.services import audit
from app.services.spam import SPAM

router = APIRouter(prefix="/spam")
TO_SHOW = (SpamCheck.verdict != SPAM) & ~SpamCheck.dismissed


@router.get("")
def list_spam(db: Db) -> dict:
    rows = db.scalars(select(SpamCheck).where(TO_SHOW)
                      .order_by(SpamCheck.verdict, SpamCheck.received_at.desc()).limit(50))
    return {
        "checked": db.scalar(select(func.count(SpamCheck.id))),
        "items": [{"id": r.id, "sender": r.sender, "subject": r.subject, "verdict": r.verdict,
                   "reason": r.reason, "received_at": r.received_at,
                   "gmail_url": f"https://mail.google.com/mail/#spam/{r.thread_id}"}
                  for r in rows]}


@router.put("/{check_id}/dismiss")
def dismiss(check_id: int, db: Db) -> dict:
    row = found(db.get(SpamCheck, check_id))
    row.dismissed = True
    audit.record(db, "user", "dismiss_spam_suggestion", row.gmail_id)
    return {"dismissed": True}
