"""What the running synchronization is doing, for the progress bar. Kept in memory only."""
import time
from dataclasses import dataclass, field

# While an email is being read, the bar moves by its usual time but never claims it is done.
_MAX_SHARE = 0.95


@dataclass(frozen=True)
class Progress:
    """Stage: idle, calendar, mailbox, emails, drafts or spam. Replaced as a whole, never changed."""

    stage: str = "idle"
    done: int = 0
    total: int = 0
    since: float = field(default_factory=time.monotonic)

    def view(self, seconds_per_email: float) -> dict:
        view = {"running": self.stage != "idle", "stage": self.stage, "done": self.done,
                "total": self.total, "percent": None, "seconds_left": None}
        if self.stage != "emails" or not self.total:
            return view
        share = min((time.monotonic() - self.since) / seconds_per_email, _MAX_SHARE)
        finished = self.done + share
        return {**view, "percent": round(100 * finished / self.total, 1),
                "seconds_left": round((self.total - finished) * seconds_per_email)}
