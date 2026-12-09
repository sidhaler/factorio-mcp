"""Tests for chat sanitization and the rate limiter."""

from __future__ import annotations

import pytest

from factorio_mcp.chat import RateLimiter, clean_text, sanitize


def test_rich_text_tags_neutralized() -> None:
    out = sanitize("[gps=0,0] go [img=item/iron-plate]")
    assert "[" not in out and "]" not in out
    assert out == "(gps=0,0) go (img=item/iron-plate)"


def test_fullwidth_brackets_neutralized_after_nfkc() -> None:
    out = sanitize("\uff3bgps=1,1\uff3d")
    assert "[" not in out and "]" not in out
    assert out == "(gps=1,1)"


def test_newlines_and_bidi_removed() -> None:
    assert sanitize("a\nb‮c") == "a bc"


def test_whitespace_collapsed_and_stripped() -> None:
    assert sanitize("  a \t\r\n  b  ") == "a b"


def test_10k_truncated_to_300() -> None:
    out = sanitize("x" * 10_000)
    assert len(out) == 300
    assert out.endswith("…")


def test_exactly_300_untouched() -> None:
    assert sanitize("y" * 300) == "y" * 300


def test_empty_after_cleanup_rejected() -> None:
    with pytest.raises(ValueError, match="empty message"):
        sanitize("​\n")


def test_rate_limiter_burst_3_then_6_per_min() -> None:
    now = [0.0]
    limiter = RateLimiter(rate_per_min=6, burst=3, clock=lambda: now[0])
    assert [limiter.try_acquire() for _ in range(4)] == [True, True, True, False]
    now[0] = 9.0
    assert limiter.try_acquire() is False
    now[0] = 10.0
    assert limiter.try_acquire() is True
    assert limiter.try_acquire() is False
    now[0] = 1000.0
    assert [limiter.try_acquire() for _ in range(4)] == [True, True, True, False]


def test_clean_text_drops_bidi_and_tag_chars() -> None:
    # U+202E RIGHT-TO-LEFT OVERRIDE and U+E0041 TAG LATIN CAPITAL LETTER A are both Cf.
    assert clean_text("\u202eevil\U000e0041", 64) == "evil"


def test_clean_text_nfkc_collapses_whitespace_and_strips() -> None:
    assert clean_text("  \uff21\u3000b\n\tc\u2028d  ", 64) == "A b c d"


def test_clean_text_truncates_to_max_len() -> None:
    assert clean_text("x" * 500, 80) == "x" * 80


def test_clean_text_empty_after_cleanup_rejected() -> None:
    with pytest.raises(ValueError, match=r"^label is empty"):
        clean_text("\u200b\u202e \n", 80, what="label")


def test_clean_text_keeps_brackets() -> None:
    # Brackets only matter for game.print (sanitize); untrusted names keep them.
    assert clean_text("[a]", 10) == "[a]"
