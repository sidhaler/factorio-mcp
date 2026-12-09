"""ASGI middleware that throttles clients producing repeated HTTP 401 responses.

Threat model notes:

* The client address is the TCP peer. ``X-Forwarded-For`` is honoured only when
  the peer lies inside ``trusted_proxy_cidr``, and then only its rightmost entry
  (the one appended by our own proxy) is used: entries to its left are client
  controlled. A malformed rightmost entry falls back to the peer address.
* IPv6 clients are bucketed by their /64 prefix, since a single host commonly
  controls a whole /64 and could otherwise rotate addresses for free.
* Memory is bounded: at most ``limit`` timestamps per bucket and at most
  ``max_tracked_ips`` buckets (least recently failing evicted first).
* Header values and credentials are never logged.
* A locked bucket is not rejected up front, so a valid token keeps working while
  someone else behind the same address guesses wrong. The request goes to the auth
  layer; only a 401 answer is replaced by the 429 lockout response (the original
  body is dropped) and it still counts as a failure.
* At most ``max_in_flight`` requests per bucket run concurrently; more get a 429
  with their own error body (``too_many_concurrent_requests``). This bounds how far
  concurrency can overshoot the failure limit (requests already in flight when it is
  reached still complete) and how many long-lived streams one client can hold open. All of this is
  defence in depth on top of 256-bit tokens, not the primary control.
* Entering a lockout is logged once, with the bucket only.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable

from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger("factorio_mcp.http_guard")

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

_UNKNOWN_CLIENT = "unknown"
_IPV6_BUCKET_PREFIX = 64
_MAX_XFF_ENTRY_LEN = 64  # longest textual IPv6 incl. zone id is far below this
_LOCKOUT_BODY = json.dumps(
    {"error": "too_many_failed_auth_attempts"}, separators=(",", ":")
).encode()
_BUSY_BODY = json.dumps({"error": "too_many_concurrent_requests"}, separators=(",", ":")).encode()


def _parse_ip(raw: str) -> IPAddress | None:
    raw = raw.strip()
    if not raw or len(raw) > _MAX_XFF_ENTRY_LEN:
        return None
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.scope_id is not None:
            return None  # zone ids are link-local noise, never a real client
        if addr.ipv4_mapped is not None:
            return addr.ipv4_mapped
    return addr


def _bucket(addr: IPAddress) -> str:
    if isinstance(addr, ipaddress.IPv6Address):
        net = ipaddress.IPv6Network((addr, _IPV6_BUCKET_PREFIX), strict=False)
        return str(net)
    return str(addr)


class FailedAuthLimiter:
    def __init__(
        self,
        app: ASGIApp,
        trusted_proxy_cidr: IPNetwork,
        limit: int = 20,
        window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        max_tracked_ips: int = 10_000,
        max_in_flight: int = 8,
    ) -> None:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        if not window_s > 0:
            raise ValueError("window_s must be > 0")
        if max_tracked_ips < 1:
            raise ValueError("max_tracked_ips must be >= 1")
        if max_in_flight < 1:
            raise ValueError("max_in_flight must be >= 1")
        self._app = app
        self._trusted = trusted_proxy_cidr
        self._limit = limit
        self._window = window_s
        self._clock = clock
        self._max_tracked = max_tracked_ips
        # bucket -> timestamps of recent 401s; ordered by most recent failure last.
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()
        # bucket -> requests currently being served; entries are removed at zero.
        self._max_in_flight = max_in_flight
        self._in_flight: dict[str, int] = {}

    @property
    def tracked_ip_count(self) -> int:
        return len(self._failures)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        key = self._client_key(scope)
        # Decided once, before the app runs: a locked bucket still reaches the auth layer.
        locked_for = self._retry_after(key, self._clock())

        active = self._in_flight.get(key, 0)
        if active >= self._max_in_flight:
            await self._reject(send, 1, _BUSY_BODY)
            return

        replaced = False

        async def send_wrapper(message: Message) -> None:
            nonlocal replaced
            if replaced:
                return  # the rest of the original 401 response (body chunks) is dropped
            if message["type"] == "http.response.start" and message.get("status") == 401:
                self._record_failure(key, self._clock())
                if locked_for is not None:
                    replaced = True
                    await self._reject(send, locked_for, _LOCKOUT_BODY)
                    return
            await send(message)

        self._in_flight[key] = active + 1
        try:
            await self._app(scope, receive, send_wrapper)
        finally:
            remaining = self._in_flight[key] - 1
            if remaining > 0:
                self._in_flight[key] = remaining
            else:
                del self._in_flight[key]

    def _client_key(self, scope: Scope) -> str:
        client = scope.get("client")
        peer = _parse_ip(str(client[0])) if client else None
        if peer is None:
            return _UNKNOWN_CLIENT
        if peer.version == self._trusted.version and peer in self._trusted:
            forwarded = self._rightmost_forwarded(scope)
            if forwarded is not None:
                return _bucket(forwarded)
        return _bucket(peer)

    @staticmethod
    def _rightmost_forwarded(scope: Scope) -> IPAddress | None:
        last_value: bytes | None = None
        for name, value in scope.get("headers", ()):
            if name.lower() == b"x-forwarded-for":
                last_value = value
        if last_value is None:
            return None
        entry = last_value.rsplit(b",", 1)[-1]
        try:
            text = entry.decode("ascii")
        except UnicodeDecodeError:
            return None
        return _parse_ip(text)

    def _prune(self, key: str, now: float) -> deque[float] | None:
        stamps = self._failures.get(key)
        if stamps is None:
            return None
        cutoff = now - self._window
        while stamps and stamps[0] <= cutoff:
            stamps.popleft()
        if not stamps:
            del self._failures[key]
            return None
        return stamps

    def _retry_after(self, key: str, now: float) -> int | None:
        stamps = self._prune(key, now)
        if stamps is None or len(stamps) < self._limit:
            return None
        return max(1, math.ceil(stamps[0] + self._window - now))

    def _record_failure(self, key: str, now: float) -> None:
        self._evict_stale(now)
        stamps = self._prune(key, now)
        if stamps is None:
            stamps = deque(maxlen=self._limit)
            self._failures[key] = stamps
        was_locked = len(stamps) >= self._limit
        stamps.append(now)
        if not was_locked and len(stamps) >= self._limit:
            log.warning("auth lockout for client bucket %s", key)
        self._failures.move_to_end(key)
        while len(self._failures) > self._max_tracked:
            self._failures.popitem(last=False)

    def _evict_stale(self, now: float) -> None:
        # Buckets are ordered by most recent failure, so stale ones sit at the front.
        cutoff = now - self._window
        while self._failures:
            key, stamps = next(iter(self._failures.items()))
            if stamps and stamps[-1] > cutoff:
                break
            del self._failures[key]

    async def _reject(self, send: Send, retry_after: int, body: bytes) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 429,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"retry-after", str(retry_after).encode()),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
