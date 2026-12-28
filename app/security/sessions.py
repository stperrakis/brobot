"""Login sessions and login rate limiting."""
import hashlib
import secrets
import threading
import time
from datetime import timedelta

from sqlalchemy.orm import Session

from app.database import utcnow
from app.models import LoginSession

COOKIE = "pa_session"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Session, hours: int) -> str:
    token = secrets.token_urlsafe(32)
    db.add(LoginSession(token_hash=_digest(token), expires_at=utcnow() + timedelta(hours=hours)))
    return token


def is_valid(db: Session, token: str | None) -> bool:
    row = db.get(LoginSession, _digest(token)) if token else None
    return row is not None and row.expires_at > utcnow()


def end_session(db: Session, token: str | None) -> None:
    row = db.get(LoginSession, _digest(token)) if token else None
    if row:
        db.delete(row)


class LoginLimiter:
    """At most `limit` attempts per window over all clients: there is only one user."""

    def __init__(self, limit: int = 8, window: float = 600):
        self._limit, self._window = limit, window
        self._attempts: tuple[float, ...] = ()
        self._lock = threading.Lock()

    def allow(self) -> bool:
        """Counts the attempt before the password is checked, so parallel tries count too."""
        now = time.monotonic()
        with self._lock:
            self._attempts = tuple(t for t in self._attempts if now - t < self._window)
            if len(self._attempts) >= self._limit:
                return False
            self._attempts = (*self._attempts, now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._attempts = ()
