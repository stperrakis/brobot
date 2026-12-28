"""Overview, notifications, settings and the audit log."""
from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import func, or_, select

from app.api.deps import Db, ServicesDep
from app.api.emails import EFFECTIVE, email_view
from app.api.spam import TO_SHOW
from app.database import utcnow
from app.models import (
    AuditLog, CalendarProposal, Deadline, Email, EmailClassification, ProcessingHistory,
    SpamCheck,
)
from app.services import audit
from app.services.ollama import OllamaUnavailable
from app.services.spam import LIKELY_OK
from app.services.system import read_system
from app.services.training import forget_sent
from app.services.user_settings import UserSettings, load_settings, save_settings

router = APIRouter()
_WAITING = Email.status.in_(("PENDING", "CLASSIFIED"))
_CHOSEN = func.coalesce(EmailClassification.chosen_importance, "")
_IMPORTANT = or_(_CHOSEN == "high", EFFECTIVE == "URGENT",
                 (EFFECTIVE == "IMPORTANT") & _CHOSEN.not_in(("low", "medium")))
_ACTIVE = Email.is_unread & (Email.status != "MISSING")


def _emails(db: Db, *conditions, limit: int = 8) -> list[dict]:
    rows = db.scalars(select(Email).join(EmailClassification).where(*conditions)
                      .order_by(Email.received_at.desc()).limit(limit))
    return [email_view(row) for row in rows]


def _ollama_status(services: ServicesDep, model: str) -> dict:
    try:
        models = services.ollama.models()
    except OllamaUnavailable:
        return {"ok": False, "text": "Not reachable", "models": []}
    ready = model in models
    return {"ok": ready, "text": f"Ready ({model})" if ready else f"{model} is not installed",
            "models": models}


@router.get("/overview")
def overview(request: Request, db: Db, services: ServicesDep) -> dict:
    settings = load_settings(db, services.config.ollama_model)
    runs = select(ProcessingHistory).order_by(ProcessingHistory.started_at.desc()).limit(1)
    last = db.scalar(runs.where(ProcessingHistory.status != "running"))
    last_ok = db.scalar(runs.where(ProcessingHistory.status.in_(("ok", "partial"))))
    return {
        "processed": db.scalar(select(func.count()).where(Email.status == "DONE")),
        "waiting": db.scalar(select(func.count()).where(_WAITING)),
        "failed": db.scalar(select(func.count()).where(Email.status == "FAILED")),
        "important": _emails(db, _ACTIVE, _IMPORTANT),
        "action": _emails(db, _ACTIVE, EFFECTIVE.in_(
            ("URGENT", "ACTION_REQUIRED", "REPLY_REQUIRED", "DEADLINE"))),
        "last_success": last_ok.started_at if last_ok else None,
        "last_error": last.error if last else None,
        "syncing": request.app.state.sync.running,
        "google_connected": services.auth.is_connected(),
        "google_can_write": services.auth.can_write(),
        "google_can_report": services.auth.can_report(),
        "dry_run_configured": services.config.dry_run, "live": services.live,
        "monitoring_enabled": settings.monitoring_enabled,
        "name": settings.assistant_name, "signature": settings.page_signature,
        "ollama": _ollama_status(services, settings.ollama_model),
    }


@router.get("/progress")
def progress(request: Request, db: Db, services: ServicesDep) -> dict:
    settings = load_settings(db, services.config.ollama_model)
    sync = request.app.state.sync
    return {**sync.progress.view(sync.seconds_per_email), "last_finished": sync.last_finished,
            "waiting": db.scalar(select(func.count()).where(_WAITING)),
            "monitoring_enabled": settings.monitoring_enabled,
            "next_check": request.app.state.scheduler.next_run(),
            "interval_seconds": settings.interval_minutes * 60, "now": utcnow(),
            "version": request.app.state.version}


@router.get("/system")
def system() -> dict:
    return read_system()


@router.post("/sync", status_code=202)
def sync_now(request: Request, services: ServicesDep) -> dict:
    if not services.auth.is_connected():
        raise HTTPException(409, "Google is not connected yet. Connect it in the settings.")
    if not request.app.state.scheduler.run_now():
        raise HTTPException(409, "A synchronization is already running")
    return {"started": True}


@router.get("/notifications")
def notifications(db: Db, services: ServicesDep) -> list[dict]:
    settings = load_settings(db, services.config.ollama_model)
    items: list[dict] = []
    if settings.notify_urgent:
        items += [{"key": f"email-{e['id']}", "text": f"Urgent: {e['subject']}"}
                  for e in _emails(db, _ACTIVE, EFFECTIVE == "URGENT")]
    if settings.notify_deadlines:
        limit = utcnow() + timedelta(hours=settings.deadline_notice_hours)
        rows = db.scalars(select(Deadline).where(
            Deadline.status == "open", Deadline.due_at.between(utcnow(), limit)))
        items += [{"key": f"deadline-{d.id}", "text": f"Due soon: {d.title}"} for d in rows]
    if settings.notify_proposals:
        rows = db.scalars(select(CalendarProposal).where(CalendarProposal.status == "PENDING"))
        items += [{"key": f"proposal-{p.id}", "text": f"Event to review: {p.title}"} for p in rows]
    rows = db.scalars(select(SpamCheck).where(TO_SHOW, SpamCheck.verdict == LIKELY_OK))
    items += [{"key": f"spam-{s.id}", "text": f"Maybe not spam: {s.subject}"} for s in rows]
    return items


@router.get("/settings")
def get_settings(db: Db, services: ServicesDep) -> UserSettings:
    return load_settings(db, services.config.ollama_model)


@router.put("/settings")
def put_settings(body: UserSettings, request: Request, db: Db, services: ServicesDep) -> UserSettings:
    before = load_settings(db, services.config.ollama_model).model_dump()
    changed = {k: v for k, v in body.model_dump().items() if before[k] != v}
    save_settings(db, body)
    audit.record(db, "user", "change_settings", changed=changed)
    if "interval_minutes" in changed:
        request.app.state.scheduler.set_interval(body.interval_minutes)
    if "collect_training" in changed:
        forget_sent(db)
    return body


@router.get("/audit")
def audit_log(db: Db) -> list[dict]:
    rows = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(100))
    return [{"at": a.at, "actor": a.actor, "action": a.action, "target": a.target,
             "detail": a.detail, "dry_run": a.dry_run} for a in rows]
