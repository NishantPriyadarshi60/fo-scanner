from __future__ import annotations

import random
from typing import Callable, Sequence

RECONNECT_SCHEDULE: tuple[float, ...] = (2, 5, 10, 30, 60)


class Backoff:
    """2, 5, 10, 30, 60, 60… seconds plus 0–25% jitter."""

    def __init__(self, schedule: Sequence[float] = RECONNECT_SCHEDULE, jitter: float = 0.25,
                 rand: Callable[[], float] = random.random) -> None:
        self.schedule = tuple(schedule)
        self.jitter = jitter
        self._rand = rand
        self.index = 0

    def reset(self) -> None:
        self.index = 0

    def next_delay(self) -> float:
        base = self.schedule[min(self.index, len(self.schedule) - 1)]
        self.index += 1
        return base * (1.0 + self.jitter * self._rand())
