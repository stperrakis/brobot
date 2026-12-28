"""Download or remove the examples for fine-tuning."""
import json
from typing import Literal

from fastapi import APIRouter, Response
from sqlalchemy import delete

from app.api.deps import Db, ServicesDep
from app.models import TrainingExample
from app.services import audit
from app.services.training import (
    REPLY, SORTING, counts, export, export_actions, forget_sent,
)

router = APIRouter(prefix="/training")


@router.get("")
def training_counts(db: Db, services: ServicesDep) -> dict:
    return counts(db, services.config.tz)


@router.get("/{name}.jsonl")
def download(name: Literal["sorting", "replies", "actions"], db: Db,
             services: ServicesDep) -> Response:
    rows = export_actions(db) if name == "actions" else export(
        db, SORTING if name == "sorting" else REPLY, services.config.tz)
    lines = "".join(json.dumps(row, ensure_ascii=False, default=str) + "\n" for row in rows)
    audit.record(db, "user", "download_training_data", name)
    return Response(lines, media_type="application/x-ndjson", headers={
        "Content-Disposition": f'attachment; filename="{name}.jsonl"'})


@router.delete("")
def remove_all(db: Db) -> dict:
    removed = db.execute(delete(TrainingExample)).rowcount
    forget_sent(db)  # or the next check would collect the last replies again
    audit.record(db, "user", "remove_training_data", examples=removed)
    return {"removed": removed}
