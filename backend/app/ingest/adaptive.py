# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""How many chunks of a source database one run reads at once (additive increase, multiplicative decrease).

A run starts at 2. Every `GROW_AFTER` healthy chunks in a row it may read one more at once, up to the pipeline's ceiling. A timeout, a lost connection, or a chunk that took
more than 3 times the running median halves the level (never below 1) and starts the count again. The level never goes above the ceiling, and the ceiling never above
`HARD_MAX`; the source connection pool of the next batch is sized from the level, so the number of connections a run holds follows it.
"""
from collections import deque
from statistics import median

START = 2
GROW_AFTER = 5
SLOW_FACTOR = 3.0
SLOW_FLOOR_SECONDS = 2.0  # a chunk that finishes in a couple of seconds is never "slow", whatever the median is
MIN_SAMPLES = 5  # chunks needed before the median means anything
WINDOW = 20  # chunks the running median is taken over
HARD_MAX = 32


class Controller:
    def __init__(self, ceiling: int, start: int = START, grow_after: int = GROW_AFTER) -> None:
        self.ceiling = max(1, min(int(ceiling), HARD_MAX))
        self.level = max(1, min(start, self.ceiling))
        self.peak = self.level
        self.grow_after = grow_after
        self._healthy = 0
        self._seconds: deque[float] = deque(maxlen=WINDOW)
        self._rows: deque[int] = deque(maxlen=WINDOW)

    def healthy(self, seconds: float, rows: int) -> str | None:
        """A chunk finished. Returns "slow" when it was slow enough to halve the level, "grew" when the level went up, else None. A chunk with far more rows than usual is
        expected to take longer, so it only counts as slow when it did not bring more rows than twice the median."""
        if len(self._seconds) >= MIN_SAMPLES and seconds >= SLOW_FLOOR_SECONDS and seconds > SLOW_FACTOR * median(self._seconds) and rows <= 2 * max(1, median(self._rows)):
            self.failed()
            return "slow"
        self._seconds.append(seconds)
        self._rows.append(rows)
        self._healthy += 1
        if self._healthy >= self.grow_after and self.level < self.ceiling:
            self.level += 1
            self.peak = max(self.peak, self.level)
            self._healthy = 0
            return "grew"
        return None

    def failed(self) -> bool:
        """A timeout or connection error (or a slow chunk): halve the level. True when it changed."""
        before = self.level
        self.level = max(1, self.level // 2)
        self._healthy = 0
        return self.level != before
