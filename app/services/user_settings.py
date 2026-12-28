"""Settings the user can change in the dashboard, stored one row per key."""
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.models import Setting


ACADEMIC_SENDERS = [
    "openreview.net", "msr-cmt.org", "easychair.org",
    "editorialmanager.com", "manuscriptcentral.com", "neurips.cc", "icml.cc", "iclr.cc",
    "thecvf.com", "ecva.net", "aaai.org", "ijcai.org", "aclweb.org", "miccai.org", "jmlr.org"]


class UserSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    assistant_name: str = Field(default="BroBot", max_length=30, pattern=r"\S")
    page_signature: str = Field(default="", max_length=100)
    monitoring_enabled: bool = True
    interval_minutes: int = Field(default=10, ge=5, le=1440)
    confidence_threshold: float = Field(default=0.95, ge=0.8, le=1)
    auto_mark_read: bool = True
    ollama_model: str = Field(default="qwen2.5:3b", pattern=r"^[\w.:/-]{1,100}$")
    protected_senders: list[str] = Field(default=[], max_length=200)
    academic_senders: list[str] = Field(default=ACADEMIC_SENDERS, max_length=200)
    extra_keywords: list[str] = Field(default=[], max_length=200)
    about_me: str = Field(default="", max_length=500)
    check_spam: bool = True
    auto_drafts: bool = True
    collect_training: bool = True
    email_reports: bool = True
    remote_commands: bool = True
    notify_urgent: bool = True
    notify_deadlines: bool = True
    notify_proposals: bool = True
    deadline_notice_hours: int = Field(default=48, ge=1, le=720)


def load_settings(db: Session, default_model: str) -> UserSettings:
    stored = {row.key: row.value for row in db.query(Setting)}
    known = {k: v for k, v in stored.items() if k in UserSettings.model_fields}
    return UserSettings(**{"ollama_model": default_model, **known})


def save_settings(db: Session, settings: UserSettings) -> None:
    for key, value in settings.model_dump().items():
        db.merge(Setting(key=key, value=value))
