"""Audit trail. Never put message bodies, tokens or passwords in it."""
from sqlalchemy.orm import Session

from app.models import AuditLog


def record(db: Session, actor: str, action: str, target: str = "", *, dry_run: bool = False,
           **detail) -> None:
    db.add(AuditLog(actor=actor, action=action, target=target, detail=detail, dry_run=dry_run))
