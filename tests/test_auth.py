"""Tests for reliquary.crypt.auth (pure request validation).

Sections:
1. Session tokens (Property 23)
2. Host and Origin checks (examples and generated header sets)
3. Token comparison (task 2.3, added later)
4. POST gating order (task 2.4, added later)

Everything here is synthetic and pure: no sockets, no Store, no real
~/.reliquary.
"""

from __future__ import annotations

import binascii

from hypothesis import given, settings
from hypothesis import strategies as st

from reliquary.crypt import auth

from crypt_helpers import header_cases

PORTS = st.integers(min_value=0, max_value=65535)

# ---------------------------------------------------------------------------
# 1. Session tokens
# ---------------------------------------------------------------------------


# Feature: crypt-dashboard, Property 23: Session tokens are strong and distinct
# **Validates: Requirements 12.1**
@settings(max_examples=100, deadline=None)
@given(count=st.integers(min_value=2, max_value=64))
def test_session_tokens_are_strong_and_distinct(count: int) -> None:
    tokens = [auth.new_session_token() for _ in range(count)]

    for token in tokens:
        assert isinstance(token, str)
        # The token is hex text, so it must decode to raw bytes.
        raw = binascii.unhexlify(token)
        assert len(raw) >= 32

    assert len(set(tokens)) == count


def test_session_token_has_no_trivial_structure() -> None:
    token = auth.new_session_token()
    raw = binascii.unhexlify(token)
    assert len(set(raw)) > 1  # not a single repeated byte
    assert raw != bytes(len(raw))


# ---------------------------------------------------------------------------
# 2. Host and Origin checks
# ---------------------------------------------------------------------------


def test_host_is_allowed_accepts_both_loopback_names() -> None:
    assert auth.host_is_allowed("127.0.0.1:8765", 8765)
    assert auth.host_is_allowed("localhost:8765", 8765)


def test_host_is_allowed_rejects_near_miss_ports() -> None:
    for host in (
        "127.0.0.1:8766",
        "127.0.0.1:876",
        "127.0.0.1:87650",
        "127.0.0.1:08765",
        "127.0.0.1:",
        "127.0.0.1",
        "localhost:8766",
        "localhost",
        "127.0.0.1:8765:8765",
    ):
        assert not auth.host_is_allowed(host, 8765), host


def test_host_is_allowed_rejects_near_miss_hosts() -> None:
    for host in (
        "127.0.0.2:8765",
        "127.0.0.1.evil.test:8765",
        "127.0.0.1:8765.evil.test",
        "evil.test:8765",
        "localhost.evil.test:8765",
        "evil-localhost:8765",
        "LOCALHOST:8765",
        "0.0.0.0:8765",
        "[::1]:8765",
        " 127.0.0.1:8765",
        "127.0.0.1:8765 ",
        "",
    ):
        assert not auth.host_is_allowed(host, 8765), host


def test_host_is_allowed_rejects_missing_header() -> None:
    assert not auth.host_is_allowed(None, 8765)


def test_origin_is_allowed_accepts_both_loopback_names() -> None:
    assert auth.origin_is_allowed("http://127.0.0.1:8765", 8765)
    assert auth.origin_is_allowed("http://localhost:8765", 8765)


def test_origin_is_allowed_rejects_near_miss_ports() -> None:
    for origin in (
        "http://127.0.0.1:8766",
        "http://127.0.0.1:876",
        "http://127.0.0.1:87650",
        "http://127.0.0.1",
        "http://localhost:8766",
        "http://localhost",
    ):
        assert not auth.origin_is_allowed(origin, 8765), origin


def test_origin_is_allowed_rejects_near_miss_hosts_and_schemes() -> None:
    for origin in (
        "https://127.0.0.1:8765",
        "https://localhost:8765",
        "HTTP://127.0.0.1:8765",
        "http://127.0.0.1:8765/",
        "http://127.0.0.1:8765.evil.test",
        "http://127.0.0.1.evil.test:8765",
        "http://localhost.evil.test:8765",
        "http://evil.test:8765",
        "http://0.0.0.0:8765",
        "127.0.0.1:8765",
        "null",
        "",
    ):
        assert not auth.origin_is_allowed(origin, 8765), origin


def test_origin_is_allowed_rejects_missing_header() -> None:
    assert not auth.origin_is_allowed(None, 8765)


def test_allowed_sets_name_exactly_two_values_each() -> None:
    assert auth.allowed_hosts(1234) == {"127.0.0.1:1234", "localhost:1234"}
    assert auth.allowed_origins(1234) == {
        "http://127.0.0.1:1234",
        "http://localhost:1234",
    }


@settings(max_examples=100, deadline=None)
@given(data=PORTS.flatmap(lambda p: st.tuples(st.just(p), header_cases(port=p))))
def test_host_and_origin_checks_agree_with_generated_headers(data: tuple) -> None:
    port, case = data
    assert auth.host_is_allowed(case.headers.get("Host"), port) is case.host_ok
    assert auth.origin_is_allowed(case.headers.get("Origin"), port) is case.origin_ok


@settings(max_examples=100, deadline=None)
@given(port=PORTS, other=PORTS)
def test_a_value_for_another_port_is_never_allowed(port: int, other: int) -> None:
    if port == other:
        return
    assert not auth.host_is_allowed(f"127.0.0.1:{other}", port)
    assert not auth.host_is_allowed(f"localhost:{other}", port)
    assert not auth.origin_is_allowed(f"http://127.0.0.1:{other}", port)
    assert not auth.origin_is_allowed(f"http://localhost:{other}", port)


# ---------------------------------------------------------------------------
# 3. Token comparison (task 2.3 appends here)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 4. POST gating order (task 2.4 appends here)
# ---------------------------------------------------------------------------
