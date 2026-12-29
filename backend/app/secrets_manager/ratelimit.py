# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""In-process sliding-window limiter for actions that must stay rare (revealing a secret).

State lives in this API process (one per environment). That is enough for an interactive action; a restart resets it. The key table is
bounded, so callers cannot grow it by inventing keys.
"""
import threading
import time

MAX_KEYS = 10000


class SlidingWindow:
    def __init__(self, limit: int, seconds: float) -> None:
        self.limit, self.seconds = limit, seconds
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> int:
        """0 when the action is allowed (and counted), else the whole seconds until it would be."""
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._hits.get(key, []) if now - t < self.seconds]
            if len(recent) >= self.limit:
                self._hits[key] = recent
                return int(self.seconds - (now - recent[0])) + 1
            if key not in self._hits and len(self._hits) >= MAX_KEYS:
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] >= self.seconds] or [next(iter(self._hits))]:
                    del self._hits[k]
            self._hits[key] = [*recent, now]
            return 0
