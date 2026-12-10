"""A small in-process rate limiter: a sliding window of hit times per key.

drexapi runs as one uvicorn process (railway.json), so counts kept in memory are the whole
picture. Behind several processes each would count on its own, letting a client through up to
`limit` times the number of processes; move the windows to Redis then.
"""

import threading
import time
from collections import deque


class RateLimited(Exception):
    def __init__(self, retry_after: int):
        super().__init__(f"retry after {retry_after}s")
        self.retry_after = retry_after


class SlidingWindow:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._calls = 0

    def hit(self, key: str, limit: int, window: float) -> None:
        """Count one hit for `key`; raise RateLimited when it is over `limit` in `window` seconds."""
        now = time.monotonic()
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= limit:
                raise RateLimited(max(1, int(q[0] + window - now) + 1))
            q.append(now)
            self._calls += 1
            if self._calls % 5000 == 0:
                self._sweep(now)

    def _sweep(self, now: float, keep: float = 86_400) -> None:
        """Forget keys idle for a day, so the map doesn't grow without end."""
        for k in [k for k, q in self._hits.items() if not q or q[-1] < now - keep]:
            del self._hits[k]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = SlidingWindow()
