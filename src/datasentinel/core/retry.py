"""Bounded retries with exponential backoff and jitter, for transient errors only."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass

from datasentinel.core.errors import TransientError


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 4
    base_delay_s: float = 0.05
    max_delay_s: float = 2.0
    jitter: float = 0.2

    def delay(self, attempt: int, rng: random.Random) -> float:
        """Delay before retry number ``attempt`` (1-based)."""
        raw = min(self.max_delay_s, self.base_delay_s * float(2 ** (attempt - 1)))
        return float(raw * (1 + rng.uniform(-self.jitter, self.jitter)))


def retry_transient[T](
    fn: Callable[[], T],
    policy: RetryPolicy,
    *,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    retry_on: tuple[type[BaseException], ...] = (TransientError,),
) -> T:
    rng = rng or random.Random()
    for attempt in range(1, policy.attempts + 1):
        try:
            return fn()
        except retry_on:
            if attempt == policy.attempts:
                raise
            sleep(policy.delay(attempt, rng))
    raise AssertionError("unreachable")  # pragma: no cover
