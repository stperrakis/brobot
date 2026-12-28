"""The to-do list: open tasks and deadlines from emails."""
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import Db, ServicesDep, found
from app.database import utcnow
from app.models import Deadline, Task
from app.services import audit

router = APIRouter()
_MAX_ITEMS = 200
_FORGET_DEADLINES = timedelta(days=7)


@router.get("/todo")
def list_todo(db: Db, services: ServicesDep) -> list[dict]:
    """An email often gives a task and a deadline for the same thing. They are one item here."""
    now, tz = utcnow(), services.config.tz
    tasks = list(db.scalars(select(Task).where(Task.status == "open")
                            .order_by(Task.due_at.is_(None), Task.due_at, Task.id.desc())
                            .limit(_MAX_ITEMS)))
    deadlines = {(d.email_id or f"deadline {d.id}", d.title): d for d in db.scalars(
        select(Deadline).where(Deadline.status == "open", Deadline.due_at > now - _FORGET_DEADLINES)
        .order_by(Deadline.due_at).limit(_MAX_ITEMS))}
    pairs = [(task, deadlines.pop((task.email_id, task.title), None)) for task in tasks]
    pairs += [(None, deadline) for deadline in deadlines.values()]
    items = []
    for task, deadline in pairs:
        due = deadline.due_at if deadline else task.due_at
        local = due.astimezone(tz) if due else None
        items.append({
            "task_id": task.id if task else None, "deadline_id": deadline.id if deadline else None,
            "title": (task or deadline).title, "day": local.date().isoformat() if local else None,
            # The end of the day stands for a whole day.
            "time": f"{local:%H:%M}" if local and f"{local:%H:%M}" != "23:59" else None,
            "overdue": due is not None and due < now})
    return sorted(items, key=lambda i: (i["day"] is None, i["day"] or "", i["time"] or "24"))


class Status(BaseModel):
    status: Literal["open", "done", "dismissed"]


@router.put("/{kind}/{item_id}/status")
def set_status(kind: Literal["tasks", "deadlines"], item_id: int, body: Status, db: Db) -> dict:
    row = found(db.get(Task if kind == "tasks" else Deadline, item_id))
    row.status = body.status
    audit.record(db, "user", f"{kind}_{body.status}", str(item_id))
    return {"status": row.status}
