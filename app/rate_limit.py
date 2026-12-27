import time
from collections import deque
from math import ceil
from threading import Lock

from app.errors import CommerceError


class RateLimiter:
    """At most `limit` hits per key in any 60 seconds.

    shortcut: counts live in this process, move them to the database before running several workers
    """

    WINDOW = 60

    def __init__(self, limit: int):
        self.limit = limit
        self._hits: dict[str, deque[float]] = {}
        self._next_cleanup = 0.0
        self._lock = Lock()

    def hit(self, key: str, now: float | None = None) -> None:
        """Count one hit, or raise RATE_LIMITED when the key has none left."""
        now = time.monotonic() if now is None else now
        with self._lock:
            if now >= self._next_cleanup:
                # Forget idle keys, so made-up emails cannot fill the memory.
                self._hits = {k: h for k, h in self._hits.items() if h and h[-1] > now - self.WINDOW}
                self._next_cleanup = now + self.WINDOW
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - self.WINDOW:
                hits.popleft()
            if len(hits) >= self.limit:
                retry_after = max(1, ceil(hits[0] + self.WINDOW - now))
                raise CommerceError(
                    "RATE_LIMITED",
                    f"Too many attempts. Please try again in {retry_after} seconds.",
                    {"retry_after": retry_after},
                )
            hits.append(now)

    def undo(self, key: str) -> None:
        """Take back the latest hit."""
        with self._lock:
            if self._hits.get(key):
                self._hits[key].pop()

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()
