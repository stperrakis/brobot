"""Connect the Google account from the dashboard."""
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import ServicesDep
from app.services import audit
from app.services.account import known_address, save_address

router = APIRouter(prefix="/google")
_LOCAL = {"localhost", "127.0.0.1"}  # the only addresses to which Google sends a desktop app back


class Connect(BaseModel):
    access: Literal["read", "reports", "live"]
    client: dict | None = None  # the content of the downloaded file; empty to use the saved one


class Finish(BaseModel):
    state: Annotated[str, Field(max_length=200)]
    code: Annotated[str, Field(min_length=1, max_length=2000)]


@router.get("")
def google_state(services: ServicesDep) -> dict:
    auth = services.auth
    access = "live" if auth.can_write() else "reports" if auth.can_report() else "read"
    return {"has_client": auth.has_client(), "dry_run": services.config.dry_run,
            "access": access if auth.is_connected() else None}


@router.post("/connect")
def connect(body: Connect, request: Request, services: ServicesDep) -> dict:
    if request.url.hostname not in _LOCAL:
        raise HTTPException(409, "Google only allows this if you open the dashboard as "
                                 "http://localhost. See “Connect Google” in docs/google.md.")
    redirect = f"{request.url.scheme}://{request.url.netloc}/"
    return {"url": services.connect.begin(body.access, redirect, body.client).url()}


@router.post("/finish")
def finish(body: Finish, services: ServicesDep) -> dict:
    address, access = services.connect.finish(body.state, body.code, known_address(services))
    save_address(services, address)
    with services.sessions.begin() as db:
        audit.record(db, "user", "connect_google", access=access)
    return {"address": address, "access": access}
