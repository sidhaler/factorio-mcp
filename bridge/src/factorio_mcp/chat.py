"""Sanitization and rate limiting for messages sent to the in-game chat."""

from __future__ import annotations

import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable

MAX_CHARS = 300


def _normalize(text: str) -> str:
    """NFKC, whitespace controls to spaces, every ``C*`` char dropped, whitespace collapsed.

    Dropping the whole ``C`` category removes control, format (bidi overrides, zero-width and
    tag characters), surrogate, private-use and unassigned code points.
    """
    text = unicodedata.normalize("NFKC", text)
    for ch in "\r\n\t":
        text = text.replace(ch, " ")
    text = "".join(c for c in text if not unicodedata.category(c).startswith("C"))
    return " ".join(text.split())


def clean_text(text: str, max_len: int, what: str = "text") -> str:
    """Normalize untrusted text (labels, player names) for display; at most ``max_len`` chars.

    Raises ValueError when nothing printable is left.
    """
    text = _normalize(text)[:max_len].rstrip()
    if not text:
        raise ValueError(f"{what} is empty")
    return text


def sanitize(text: str) -> str:
    """Make text safe for ``game.print``: no rich text, control or invisible characters."""
    # NFKC first: fullwidth brackets fold to ASCII ones before they are neutralized.
    text = _normalize(text).replace("[", "(").replace("]", ")")
    if not text:
        raise ValueError("empty message")
    if len(text) > MAX_CHARS:
        text = text[: MAX_CHARS - 1] + "…"
    return text


class RateLimiter:
    """Token bucket: starts full with ``burst`` tokens, refills ``rate_per_min`` per minute."""

    def __init__(
        self,
        rate_per_min: float = 6,
        burst: int = 3,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._capacity = float(burst)
        self._refill_per_s = rate_per_min / 60
        self._clock = clock
        self._tokens = self._capacity
        self._last = clock()

    def try_acquire(self) -> bool:
        now = self._clock()
        elapsed = max(0.0, now - self._last)
        self._last = now
        self._tokens = min(self._capacity, self._tokens + elapsed * self._refill_per_s)
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return True
        return False


class ClientRateLimiter:
    """One token bucket per client id, in a bounded dict (oldest-used client evicted first)."""

    def __init__(
        self,
        rate_per_min: float = 60,
        burst: int = 20,
        max_clients: int = 1000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_clients < 1:
            raise ValueError("max_clients must be >= 1")
        self._rate = rate_per_min
        self._burst = burst
        self._max = max_clients
        self._clock = clock
        self._buckets: OrderedDict[str, RateLimiter] = OrderedDict()

    def try_acquire(self, client_id: str) -> bool:
        bucket = self._buckets.get(client_id)
        if bucket is None:
            bucket = RateLimiter(self._rate, self._burst, self._clock)
            self._buckets[client_id] = bucket
            while len(self._buckets) > self._max:
                self._buckets.popitem(last=False)
        else:
            self._buckets.move_to_end(client_id)
        return bucket.try_acquire()
