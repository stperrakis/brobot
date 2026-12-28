"""Shared request dependencies."""
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.container import Services
from app.security.sessions import COOKIE, is_valid


def get_services(request: Request) -> Services:
    return request.app.state.services


ServicesDep = Annotated[Services, Depends(get_services)]


def get_db(services: ServicesDep) -> Iterator[Session]:
    """One transaction per request: committed on success, rolled back on error."""
    with services.sessions.begin() as db:
        yield db


# "function" scope commits before the response is sent, so a reload always sees the change.
Db = Annotated[Session, Depends(get_db, scope="function")]


def require_login(request: Request, services: ServicesDep) -> None:
    with services.sessions() as db:
        if not is_valid(db, request.cookies.get(COOKIE)):
            raise HTTPException(401, "Please log in")


def found(row):
    if row is None:
        raise HTTPException(404, "Not found")
    return row
