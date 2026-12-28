"""Retry temporary failures with exponential backoff."""
import logging
import random
import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")
log = logging.getLogger(__name__)
MAX_DELAY = 60.0


class TemporaryError(Exception):
    """Worth retrying. `retry_after` is the wait the server asked for, in seconds."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def with_retry(call: Callable[[], T], *, attempts: int = 5, base_delay: float = 1.0,
               sleep: Callable[[float], None] = time.sleep) -> T:
    for attempt in range(1, attempts + 1):
        try:
            return call()
        except TemporaryError as error:
            if attempt == attempts:
                raise
            delay = error.retry_after or base_delay * 2 ** (attempt - 1) + random.uniform(0, 0.5)
            log.warning("%s; retry %d in %.1fs", error, attempt, min(delay, MAX_DELAY))
            sleep(min(delay, MAX_DELAY))
    raise AssertionError("unreachable")
