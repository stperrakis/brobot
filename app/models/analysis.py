"""The structured answer required from the language model."""
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Classification(StrEnum):
    URGENT = "URGENT"
    ACTION_REQUIRED = "ACTION_REQUIRED"
    REPLY_REQUIRED = "REPLY_REQUIRED"
    DEADLINE = "DEADLINE"
    IMPORTANT = "IMPORTANT"
    INFORMATIONAL = "INFORMATIONAL"
    NEWSLETTER = "NEWSLETTER"
    PROMOTIONAL = "PROMOTIONAL"
    SPAM_LIKE = "SPAM_LIKE"


class Topic(StrEnum):
    OTHER = "other"
    RESEARCH = "research_academic"
    FINANCE = "finance"
    ADMINISTRATION = "administration"
    MEDICAL = "medical"
    PERSONAL = "personal"


class Importance(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class EmailAnalysis(BaseModel):
    """Flat on purpose: small models fill flat schemas more reliably, with fewer tokens."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    topic: Topic
    action_required: bool
    reply_required: bool
    deadline: str | None
    suggested_task: str | None
    event_title: str | None
    event_start: str | None
    event_end: str | None
    event_location: str | None
    classification: Classification
    importance: Importance
    confidence: float = Field(ge=0, le=1)
    explanation: str

    @field_validator("summary", "explanation")
    @classmethod
    def _shorten(cls, value: str) -> str:
        return " ".join(value.split())[:400]

    @field_validator("deadline", "suggested_task", "event_title", "event_start", "event_end",
                     "event_location")
    @classmethod
    def _empty_to_none(cls, value: str | None) -> str | None:
        text = " ".join((value or "").split())[:200]
        return None if text.lower() in {"", "null", "none", "n/a"} else text


def ollama_schema(model: type[BaseModel] = EmailAnalysis) -> dict:
    """JSON schema for Ollama, with $ref entries inlined."""
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def inline(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return inline(definitions[node["$ref"].rsplit("/", 1)[-1]])
            return {k: inline(v) for k, v in node.items() if k not in {"title", "description"} or
                    isinstance(v, dict)}
        return [inline(v) for v in node] if isinstance(node, list) else node

    return inline(schema)
