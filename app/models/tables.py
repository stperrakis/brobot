from datetime import datetime

from sqlalchemy import JSON, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base, UTCDateTime, utcnow


class Email(Base):
    """Status: PENDING -> CLASSIFIED -> DONE, or FAILED / MISSING.

    COMMAND is an instruction from the user, REPORT a message from this app.
    """

    __tablename__ = "emails"
    id: Mapped[int] = mapped_column(primary_key=True)
    gmail_id: Mapped[str] = mapped_column(String(64), unique=True)
    thread_id: Mapped[str] = mapped_column(String(64))
    sender: Mapped[str] = mapped_column(Text, default="")
    recipient: Mapped[str] = mapped_column(Text, default="")
    subject: Mapped[str] = mapped_column(Text, default="")
    received_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    is_unread: Mapped[bool] = mapped_column(default=True)
    protected: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(String(16), default="PENDING", index=True)
    attempts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    result: Mapped["EmailClassification | None"] = relationship(back_populates="email")
    draft: Mapped["Draft | None"] = relationship(back_populates="email")


class EmailClassification(Base):
    __tablename__ = "email_classifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    email_id: Mapped[int] = mapped_column(ForeignKey("emails.id"), unique=True)
    classification: Mapped[str] = mapped_column(String(24), index=True)
    user_classification: Mapped[str | None] = mapped_column(String(24))
    corrected_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    topic: Mapped[str] = mapped_column(String(24))
    academic: Mapped[bool] = mapped_column(default=False)
    importance: Mapped[str] = mapped_column(String(8))
    # Set by the user, or copied from the user's last choice for this sender (then without a time).
    chosen_importance: Mapped[str | None] = mapped_column(String(8))
    importance_chosen_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    model_confidence: Mapped[float]
    confidence: Mapped[float]
    action_required: Mapped[bool]
    reply_required: Mapped[bool]
    needs_review: Mapped[bool]
    may_mark_read: Mapped[bool]
    summary: Mapped[str] = mapped_column(Text)
    explanation: Mapped[str] = mapped_column(Text)
    reasons: Mapped[list] = mapped_column(JSON)
    model: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    email: Mapped[Email] = relationship(back_populates="result")

    @property
    def effective(self) -> str:
        return self.user_classification or self.classification

    @property
    def effective_importance(self) -> str:
        return self.chosen_importance or self.importance


class Draft(Base):
    """A reply for the user to check. Origin: user or assistant.

    Status: QUEUED -> READY (written) -> SAVING -> SAVED (in Gmail), or FAILED / NOT_NEEDED.
    """

    __tablename__ = "drafts"
    id: Mapped[int] = mapped_column(primary_key=True)
    email_id: Mapped[int] = mapped_column(ForeignKey("emails.id"), unique=True)
    origin: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(12), default="QUEUED", index=True)
    recipients: Mapped[str] = mapped_column(Text, default="")
    text: Mapped[str] = mapped_column(Text, default="")
    # Drafts that were in the conversation before ours: any other one there is ours.
    earlier_drafts: Mapped[list] = mapped_column(JSON, default=list)
    # Gmail gives a draft a new message id at every change, so we notice changes made there.
    gmail_draft_id: Mapped[str | None] = mapped_column(String(64))
    gmail_message_id: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    email: Mapped[Email] = relationship(back_populates="draft")


class TrainingExample(Base):
    """What the model saw and answered. Kind: sorting or reply.

    `better` is the user's own text of a reply; better_from tells if it was edited or sent.
    """

    __tablename__ = "training_examples"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(12), index=True)
    email_id: Mapped[int] = mapped_column(ForeignKey("emails.id"), index=True)
    model: Mapped[str] = mapped_column(String(100))
    prompt: Mapped[list] = mapped_column(JSON)
    answer: Mapped[str] = mapped_column(Text)
    better: Mapped[str | None] = mapped_column(Text)
    better_from: Mapped[str | None] = mapped_column(String(12))
    sent_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ProcessingHistory(Base):
    """One row per synchronization run."""

    __tablename__ = "processing_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[str] = mapped_column(String(16), default="running")
    trigger: Mapped[str] = mapped_column(String(16))
    discovered: Mapped[int] = mapped_column(default=0)
    processed: Mapped[int] = mapped_column(default=0)
    failed: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(Text)


class Task(Base):
    __tablename__ = "tasks"
    id: Mapped[int] = mapped_column(primary_key=True)
    email_id: Mapped[int | None] = mapped_column(ForeignKey("emails.id"))
    title: Mapped[str] = mapped_column(Text)
    due_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[str] = mapped_column(String(12), default="open", index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Deadline(Base):
    __tablename__ = "deadlines"
    id: Mapped[int] = mapped_column(primary_key=True)
    email_id: Mapped[int | None] = mapped_column(ForeignKey("emails.id"))
    title: Mapped[str] = mapped_column(Text)
    due_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    all_day: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(String(12), default="open", index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class CalendarEvent(Base):
    """Local copy of upcoming Google Calendar events, replaced at every sync."""

    __tablename__ = "calendar_events"
    google_id: Mapped[str] = mapped_column(String(1024), primary_key=True)
    series_id: Mapped[str | None] = mapped_column(String(1024))
    title: Mapped[str] = mapped_column(Text)
    start_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    end_at: Mapped[datetime] = mapped_column(UTCDateTime)
    all_day: Mapped[bool] = mapped_column(default=False)
    busy: Mapped[bool] = mapped_column(default=True)
    location: Mapped[str | None] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(Text)


class CalendarProposal(Base):
    """Status: PENDING -> APPROVED (dry run) / CREATED / REJECTED."""

    __tablename__ = "calendar_proposals"
    id: Mapped[int] = mapped_column(primary_key=True)
    google_id: Mapped[str] = mapped_column(String(64), unique=True)
    email_id: Mapped[int | None] = mapped_column(ForeignKey("emails.id"))
    title: Mapped[str] = mapped_column(Text)
    start_at: Mapped[datetime] = mapped_column(UTCDateTime)
    end_at: Mapped[datetime] = mapped_column(UTCDateTime)
    all_day: Mapped[bool] = mapped_column(default=False)
    location: Mapped[str | None] = mapped_column(Text)
    participants: Mapped[list] = mapped_column(JSON, default=list)
    recurrence: Mapped[str | None] = mapped_column(Text)
    reminder_minutes: Mapped[int | None]
    status: Mapped[str] = mapped_column(String(12), default="PENDING", index=True)
    # A reminder that the user made from a deadline: it says nothing about events in the email.
    from_deadline: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class SpamCheck(Base):
    """One email in the Gmail Spam folder. Verdict: SPAM, MAYBE or LIKELY_OK."""

    __tablename__ = "spam_checks"
    id: Mapped[int] = mapped_column(primary_key=True)
    gmail_id: Mapped[str] = mapped_column(String(64), unique=True)
    thread_id: Mapped[str] = mapped_column(String(64))
    sender: Mapped[str] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime)
    verdict: Mapped[str] = mapped_column(String(12))
    reason: Mapped[str] = mapped_column(Text)
    dismissed: Mapped[bool] = mapped_column(default=False)


class ReportItem(Base):
    """One thing to report. Kind: answer, email, event or proposal."""

    __tablename__ = "report_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(1100), unique=True)
    kind: Mapped[str] = mapped_column(String(12))
    text: Mapped[str] = mapped_column(Text)
    message_id: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Setting(Base):
    __tablename__ = "user_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[object] = mapped_column(JSON)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(12))
    action: Mapped[str] = mapped_column(String(48))
    target: Mapped[str] = mapped_column(Text, default="")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    dry_run: Mapped[bool] = mapped_column(default=False)


class LoginSession(Base):
    __tablename__ = "login_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
