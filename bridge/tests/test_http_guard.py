from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
from dataclasses import dataclass, field
from typing import Any

import pytest

from factorio_mcp.http_guard import FailedAuthLimiter

TRUSTED = ipaddress.ip_network("172.16.0.0/12")
PROXY = "172.18.0.2"


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class InnerApp:
    """Answers 401 unless the request carries the header ``x-ok``."""

    calls: int = 0
    scopes: list[dict[str, Any]] = field(default_factory=list)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        self.calls += 1
        self.scopes.append(scope)
        if scope["type"] != "http":
            return
        ok = any(k == b"x-ok" for k, _ in scope["headers"])
        await send({"type": "http.response.start", "status": 200 if ok else 401, "headers": []})
        await send({"type": "http.response.body", "body": b""})


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes


async def request(
    app: Any,
    peer: str | None = "203.0.113.7",
    headers: list[tuple[str, str]] | None = None,
) -> Response:
    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers or []],
        "client": (peer, 50000) if peer is not None else None,
    }
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    hdrs = {k.decode("latin-1"): v.decode("latin-1") for k, v in start.get("headers", [])}
    return Response(start["status"], hdrs, body)


def make(
    limit: int = 20, window_s: float = 60.0, max_tracked_ips: int = 10_000
) -> tuple[FailedAuthLimiter, InnerApp, FakeClock]:
    inner = InnerApp()
    clock = FakeClock()
    limiter = FailedAuthLimiter(
        inner,
        TRUSTED,
        limit=limit,
        window_s=window_s,
        clock=clock,
        max_tracked_ips=max_tracked_ips,
    )
    return limiter, inner, clock


async def test_limiter_429_after_20_failures() -> None:
    limiter, inner, _ = make()
    for _ in range(20):
        assert (await request(limiter)).status == 401
    assert inner.calls == 20
    resp = await request(limiter)
    assert resp.status == 429
    assert inner.calls == 21  # the request still reaches the auth layer
    assert json.loads(resp.body) == {"error": "too_many_failed_auth_attempts"}
    assert resp.headers["content-type"] == "application/json"
    assert resp.headers["retry-after"] == "60"
    assert int(resp.headers["content-length"]) == len(resp.body)
    assert "www-authenticate" not in resp.headers  # the original 401 is fully replaced


async def test_locked_bucket_valid_token_still_served() -> None:
    limiter, _, _ = make()
    for _ in range(25):
        await request(limiter)
    assert (await request(limiter)).status == 429
    # A valid token from a locked bucket gets its normal response.
    assert (await request(limiter, headers=[("x-ok", "1")])).status == 200
    assert (await request(limiter)).status == 429


async def test_locked_bucket_invalid_token_gets_429_with_retry_after() -> None:
    limiter, _, clock = make()
    for _ in range(20):
        await request(limiter)
    clock.now += 10
    resp = await request(limiter, headers=[("authorization", "Bearer nope")])
    assert resp.status == 429
    assert resp.headers["retry-after"] == "50"
    assert json.loads(resp.body) == {"error": "too_many_failed_auth_attempts"}


@dataclass
class ChunkedRejectApp:
    """Answers 401 with a body split into several ``more_body`` chunks."""

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [(b"www-authenticate", b"Bearer"), (b"content-length", b"9")],
            }
        )
        await send({"type": "http.response.body", "body": b"abc", "more_body": True})
        await send({"type": "http.response.body", "body": b"def", "more_body": True})
        await send({"type": "http.response.body", "body": b"ghi", "more_body": False})


async def test_replaced_401_swallows_all_body_chunks() -> None:
    limiter = FailedAuthLimiter(ChunkedRejectApp(), TRUSTED, limit=1)
    await request(limiter)  # first failure: unlocked, passes through as 401
    resp = await request(limiter)
    assert resp.status == 429
    assert (
        resp.body
        == json.dumps({"error": "too_many_failed_auth_attempts"}, separators=(",", ":")).encode()
    )
    assert "www-authenticate" not in resp.headers
    assert int(resp.headers["content-length"]) == len(resp.body)


async def test_failures_while_locked_keep_counting() -> None:
    limiter, _, clock = make()
    for _ in range(20):
        await request(limiter)
        clock.now += 1.0
    # t=1020: locked. Keep failing; the lockout must not end early.
    for _ in range(5):
        assert (await request(limiter)).status == 429
    clock.now = 1000.0 + 60.0  # the original first failure has aged out...
    assert (await request(limiter)).status == 429  # ...but the later ones keep it locked


async def test_successes_do_not_count() -> None:
    limiter, _, _ = make()
    for _ in range(50):
        assert (await request(limiter, headers=[("x-ok", "1")])).status == 200
    assert limiter.tracked_ip_count == 0


async def test_window_slides() -> None:
    limiter, _, clock = make()
    for _ in range(20):
        await request(limiter)
        clock.now += 1.0
    # Oldest failure at t=1000, now t=1020 -> blocked for another 40 s.
    resp = await request(limiter)
    assert resp.status == 429
    assert resp.headers["retry-after"] == "40"
    clock.now = 1000.0 + 80.0  # every recorded failure has aged out
    assert (await request(limiter)).status == 401  # one attempt allowed
    assert (await request(limiter)).status == 401


async def test_ips_are_independent() -> None:
    limiter, _, _ = make()
    for _ in range(20):
        await request(limiter, peer="203.0.113.7")
    assert (await request(limiter, peer="203.0.113.7")).status == 429
    assert (await request(limiter, peer="203.0.113.8")).status == 401


async def test_limiter_ignores_xff_from_untrusted_peer() -> None:
    limiter, _, _ = make()
    for i in range(20):
        # An attacker rotating X-Forwarded-For must not escape its own bucket.
        resp = await request(
            limiter, peer="198.51.100.9", headers=[("x-forwarded-for", f"10.0.0.{i}")]
        )
        assert resp.status == 401
    resp = await request(limiter, peer="198.51.100.9", headers=[("x-forwarded-for", "10.0.0.250")])
    assert resp.status == 429


async def test_untrusted_peer_cannot_frame_victim_via_xff() -> None:
    limiter, _, _ = make()
    for _ in range(25):
        await request(limiter, peer="198.51.100.9", headers=[("x-forwarded-for", "192.0.2.1")])
    # The victim named in the spoofed header is unaffected.
    assert (await request(limiter, peer="192.0.2.1")).status == 401


async def test_trusted_proxy_uses_rightmost_xff() -> None:
    limiter, _, _ = make()
    for i in range(20):
        # Client-supplied leftmost entries vary; the proxy-appended rightmost does not.
        xff = f"10.9.9.{i}, 192.0.2.10"
        assert (
            await request(limiter, peer=PROXY, headers=[("x-forwarded-for", xff)])
        ).status == 401
    blocked = await request(limiter, peer=PROXY, headers=[("x-forwarded-for", "192.0.2.10")])
    assert blocked.status == 429
    # Another client behind the same proxy is not affected.
    other = await request(limiter, peer=PROXY, headers=[("x-forwarded-for", "192.0.2.11")])
    assert other.status == 401


async def test_multiple_xff_headers_use_last_entry() -> None:
    limiter, _, _ = make(limit=1)
    headers = [("x-forwarded-for", "192.0.2.50"), ("x-forwarded-for", "10.0.0.1, 192.0.2.60")]
    await request(limiter, peer=PROXY, headers=headers)
    assert (
        await request(limiter, peer=PROXY, headers=[("x-forwarded-for", "192.0.2.60")])
    ).status == 429
    assert (
        await request(limiter, peer=PROXY, headers=[("x-forwarded-for", "192.0.2.50")])
    ).status == 401


@pytest.mark.parametrize(
    "xff",
    [
        "",
        "not-an-ip",
        "192.0.2.1, ",
        "192.0.2.1:8080",
        "999.1.1.1",
        "192.0.2.1, garbage",
        "x" * 5000,
    ],
)
async def test_malformed_xff_from_trusted_peer_falls_back_to_peer(xff: str) -> None:
    limiter, _, _ = make(limit=1)
    await request(limiter, peer=PROXY, headers=[("x-forwarded-for", xff)])
    # The failure was attributed to the proxy peer itself.
    assert (await request(limiter, peer=PROXY)).status == 429


async def test_ipv4_mapped_peer_is_treated_as_ipv4() -> None:
    limiter, _, _ = make(limit=1)
    await request(limiter, peer="::ffff:" + PROXY, headers=[("x-forwarded-for", "192.0.2.77")])
    assert (await request(limiter, peer="192.0.2.77")).status == 429


async def test_ipv6_clients_bucketed_by_64() -> None:
    limiter, _, _ = make(limit=2)
    await request(limiter, peer="2001:db8:1:2::1")
    await request(limiter, peer="2001:db8:1:2:ffff::9")
    assert (await request(limiter, peer="2001:db8:1:2::abcd")).status == 429
    assert (await request(limiter, peer="2001:db8:1:3::1")).status == 401


async def test_missing_client_uses_shared_bucket() -> None:
    limiter, _, _ = make(limit=1)
    await request(limiter, peer=None)
    assert (await request(limiter, peer=None)).status == 429


async def test_memory_cap_evicts_oldest() -> None:
    limiter, _, clock = make(limit=1, max_tracked_ips=3)
    for i in range(1, 5):
        await request(limiter, peer=f"192.0.2.{i}")
        clock.now += 1
    assert limiter.tracked_ip_count == 3
    # 192.0.2.1 was evicted (oldest); the others are still blocked.
    assert (await request(limiter, peer="192.0.2.1")).status == 401
    assert (await request(limiter, peer="192.0.2.4")).status == 429


async def test_stale_entries_pruned_before_eviction() -> None:
    limiter, _, clock = make(limit=1, max_tracked_ips=100)
    await request(limiter, peer="192.0.2.1")
    await request(limiter, peer="192.0.2.2")
    clock.now += 61
    await request(limiter, peer="192.0.2.3")
    assert limiter.tracked_ip_count == 1


async def test_non_http_scope_passes_through() -> None:
    limiter, inner, _ = make()
    sent: list[Any] = []

    async def receive() -> dict[str, Any]:
        return {"type": "lifespan.startup"}

    async def send(message: Any) -> None:
        sent.append(message)

    await limiter({"type": "lifespan"}, receive, send)
    assert inner.calls == 1


def test_rejects_bad_parameters() -> None:
    with pytest.raises(ValueError):
        FailedAuthLimiter(InnerApp(), TRUSTED, limit=0)
    with pytest.raises(ValueError):
        FailedAuthLimiter(InnerApp(), TRUSTED, window_s=0)
    with pytest.raises(ValueError):
        FailedAuthLimiter(InnerApp(), TRUSTED, max_tracked_ips=0)
    with pytest.raises(ValueError):
        FailedAuthLimiter(InnerApp(), TRUSTED, max_in_flight=0)


@dataclass
class BlockingApp:
    """Answers 200, but requests carrying ``x-block`` wait for ``release`` first."""

    release: asyncio.Event = field(default_factory=asyncio.Event)
    active: int = 0
    fail_with: BaseException | None = None

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        self.active += 1
        try:
            if any(k == b"x-block" for k, _ in scope["headers"]):
                await self.release.wait()
            if self.fail_with is not None:
                raise self.fail_with
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b""})
        finally:
            self.active -= 1


async def wait_active(app: BlockingApp, n: int) -> None:
    for _ in range(200):
        if app.active >= n:
            return
        await asyncio.sleep(0)
    raise AssertionError(f"only {app.active} active requests")


async def test_in_flight_cap_per_bucket() -> None:
    inner = BlockingApp()
    limiter = FailedAuthLimiter(inner, TRUSTED)
    blocked = [asyncio.create_task(request(limiter, headers=[("x-block", "1")])) for _ in range(8)]
    await wait_active(inner, 8)
    ninth = await request(limiter)
    assert ninth.status == 429
    assert json.loads(ninth.body) == {"error": "too_many_concurrent_requests"}
    assert ninth.headers["retry-after"] == "1"
    # Another client is not affected.
    assert (await request(limiter, peer="198.51.100.9")).status == 200
    inner.release.set()
    assert [r.status for r in await asyncio.gather(*blocked)] == [200] * 8
    assert limiter._in_flight == {}
    assert (await request(limiter)).status == 200


async def test_in_flight_counter_released_on_exception_and_cancel() -> None:
    inner = BlockingApp(fail_with=RuntimeError("boom"))
    limiter = FailedAuthLimiter(inner, TRUSTED)
    for _ in range(10):
        with pytest.raises(RuntimeError):
            await request(limiter)
    assert limiter._in_flight == {}
    inner.fail_with = None
    tasks = [asyncio.create_task(request(limiter, headers=[("x-block", "1")])) for _ in range(8)]
    await wait_active(inner, 8)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert limiter._in_flight == {}
    assert (await request(limiter)).status == 200


async def test_lockout_logged_once_per_lockout(caplog: pytest.LogCaptureFixture) -> None:
    limiter, _, clock = make()
    marker = "fmcp_MARKER-NOT-A-TOKEN-123"
    with caplog.at_level(logging.WARNING, logger="factorio_mcp.http_guard"):
        for _ in range(25):
            await request(limiter, headers=[("authorization", f"Bearer {marker}")])
        clock.now += 61
        for _ in range(20):
            await request(limiter)
    records = [r for r in caplog.records if r.name == "factorio_mcp.http_guard"]
    assert [r.getMessage() for r in records] == [
        "auth lockout for client bucket 203.0.113.7",
        "auth lockout for client bucket 203.0.113.7",
    ]
    assert all(r.levelno == logging.WARNING for r in records)
    assert marker not in caplog.text
    assert "/mcp" not in caplog.text
