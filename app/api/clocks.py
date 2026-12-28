"""The extra clocks on the overview. The browser knows the time zones and shows the time."""
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deps import Db
from app.models import Setting

router = APIRouter(prefix="/clocks")
_KEY = "clocks"
MAX_CLOCKS = 12


class Clock(BaseModel):
    place: Annotated[str, Field(min_length=1, max_length=60, pattern=r"\S")]
    zone: Annotated[str, Field(pattern=r"^[A-Za-z0-9_+/-]{1,60}$")]


class Clocks(BaseModel):
    clocks: Annotated[list[Clock], Field(max_length=MAX_CLOCKS)]


@router.get("")
def list_clocks(db: Db) -> list[dict]:
    saved = db.get(Setting, _KEY)
    return saved.value if saved else []


@router.put("")
def save_clocks(body: Clocks, db: Db) -> list[dict]:
    clocks = [clock.model_dump() for clock in body.clocks]
    db.merge(Setting(key=_KEY, value=clocks))
    return clocks
