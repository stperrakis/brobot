"""Which Google account the emails in the database belong to."""
from typing import TYPE_CHECKING

from app.models import Setting
from app.services.google_auth import GoogleError, GoogleNotConnected
from app.services.retry import TemporaryError

if TYPE_CHECKING:
    from app.container import Services

_ACCOUNT = "google_account"


def _saved(services: "Services") -> str | None:
    with services.sessions() as db:
        row = db.get(Setting, _ACCOUNT)
        return row.value if row else None


def save_address(services: "Services", address: str) -> None:
    with services.sessions.begin() as db:
        db.merge(Setting(key=_ACCOUNT, value=address))


def remember_account(services: "Services") -> None:
    """While Google is connected: once it expired, the address cannot be asked any more."""
    if not _saved(services):
        save_address(services, services.gmail.own_address())


def known_address(services: "Services") -> str | None:
    if saved := _saved(services):
        return saved
    try:
        return services.gmail.own_address()
    except (GoogleNotConnected, GoogleError, TemporaryError):
        return None
