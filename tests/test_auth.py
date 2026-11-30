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
import json

from hypothesis import given, settings
from hypothesis import strategies as st

from reliquary.crypt import auth

from crypt_helpers import (
    MAX_BODY_BYTES,
    HeaderCase,
    encode_body,
    header_cases,
    oversized_body,
    raw_post_bodies,
    request_bodies,
)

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
# 3. Token comparison
# ---------------------------------------------------------------------------

# Any text, including lone surrogates, so the comparison is shown not to raise.
ANY_TEXT = st.text(alphabet=st.characters(blacklist_categories=()), max_size=64)
# Realistic run tokens: non-empty hex, as new_session_token produces.
REAL_TOKENS = st.binary(min_size=1, max_size=64).map(lambda b: b.hex())
WHITESPACE = st.sampled_from([" ", "\t", "\n", "\r", "\x0b", "\x0c", "\u00a0", "\u2003"])


# Feature: crypt-dashboard, Property 25: Token comparison is exact
# **Validates: Requirements 12.5**
@settings(max_examples=200, deadline=None)
@given(a=ANY_TEXT, b=ANY_TEXT)
def test_tokens_match_is_true_iff_equal(a: str, b: str) -> None:
    assert auth.tokens_match(a, b) is (a == b)
    assert auth.tokens_match(b, a) is (a == b)


# Feature: crypt-dashboard, Property 25: Token comparison is exact
# **Validates: Requirements 12.5**
@settings(max_examples=200, deadline=None)
@given(a=ANY_TEXT)
def test_tokens_match_accepts_an_equal_copy(a: str) -> None:
    assert auth.tokens_match(a, "".join(list(a))) is True


# Feature: crypt-dashboard, Property 25: Token comparison is exact
# **Validates: Requirements 12.5**
@settings(max_examples=200, deadline=None)
@given(
    real=REAL_TOKENS,
    index=st.integers(min_value=0, max_value=10_000),
    replacement=st.characters(blacklist_categories=("Cs",)),
    extra=st.text(min_size=1, max_size=8),
    ws=WHITESPACE,
    cut=st.integers(min_value=0, max_value=10_000),
)
def test_tokens_match_rejects_near_misses(
    real: str, index: int, replacement: str, extra: str, ws: str, cut: int
) -> None:
    i = index % len(real)
    k = cut % len(real)  # strictly shorter than real, so never equal
    variants = {
        "single_char_change": real[:i] + replacement + real[i + 1 :],
        "prefix_of_real": real[:k],
        "extra_suffix": real + extra,
        "extra_prefix": extra + real,
        "upper_case": real.upper(),
        "swap_case": real.swapcase(),
        "leading_whitespace": ws + real,
        "trailing_whitespace": real + ws,
        "inner_whitespace": real[:i] + ws + real[i:],
        "dropped_char": real[:i] + real[i + 1 :],
    }
    for name, variant in variants.items():
        assert auth.tokens_match(variant, real) is (variant == real), name
    # The unmodified token always matches itself.
    assert auth.tokens_match(real, real) is True
    # Variants that are certainly different must be rejected.
    for name in (
        "prefix_of_real",
        "extra_suffix",
        "extra_prefix",
        "leading_whitespace",
        "trailing_whitespace",
        "inner_whitespace",
        "dropped_char",
    ):
        assert auth.tokens_match(variants[name], real) is False, name


# Feature: crypt-dashboard, Property 25: Token comparison is exact
# **Validates: Requirements 12.5**
@settings(max_examples=100, deadline=None)
@given(real=REAL_TOKENS)
def test_tokens_match_is_case_sensitive_for_letters(real: str) -> None:
    flipped = real.swapcase()
    assert auth.tokens_match(flipped, real) is (flipped == real)
    if flipped != real:
        assert auth.tokens_match(flipped, real) is False


# Feature: crypt-dashboard, Property 25: Token comparison is exact
# **Validates: Requirements 12.5**
@settings(max_examples=100, deadline=None)
@given(value=ANY_TEXT)
def test_tokens_match_missing_values_are_never_a_match(value: str) -> None:
    assert auth.tokens_match(None, value) is False
    assert auth.tokens_match(value, None) is False
    assert auth.tokens_match(None, None) is False


def test_tokens_match_empty_strings_are_strictly_equal() -> None:
    # Strict equality by design. The empty run token guard lives in validate_post.
    assert auth.tokens_match("", "") is True
    assert auth.tokens_match("", "x") is False
    assert auth.tokens_match("x", "") is False


def test_tokens_match_non_string_values_are_never_a_match() -> None:
    for bad in (b"abc", 0, 1, 1.5, [], ["abc"], {}, object()):
        assert auth.tokens_match(bad, "abc") is False  # type: ignore[arg-type]
        assert auth.tokens_match("abc", bad) is False  # type: ignore[arg-type]

# ---------------------------------------------------------------------------
# 4. POST gating order
# ---------------------------------------------------------------------------

GATE_TOKEN = "ab" * 32
OVERSIZED = oversized_body()  # valid JSON, one byte over 1 MiB, built once

# Fixed reasons for each status, so a reason can never carry caller data.
GATE_PORTS = st.integers(min_value=1, max_value=65535)


def _expected_gate(case: HeaderCase, raw: bytes):
    """Independent model of the gate: (status, reason_hint) or ("ok", parsed)."""
    if not case.origin_ok:
        return 403, "origin"
    if not case.content_type_ok:
        return 415, "content type"
    if len(raw) > MAX_BODY_BYTES:
        return 413, "larger"
    if not case.token_ok:
        return 403, "token"
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except ValueError:
        return 400, "valid JSON"
    if not isinstance(parsed, dict):
        return 400, "JSON object"
    if "paths" not in parsed:
        return 400, "paths"
    return "ok", parsed


GATE_BODIES = st.one_of(
    raw_post_bodies,
    request_bodies(allow_missing_paths=False).map(encode_body),
    st.just(OVERSIZED),
)


# Feature: crypt-dashboard, Property 26: Both authenticated POST routes enforce identical gating, in order
# **Validates: Requirements 12.6, 12.7, 12.8, 12.9, 12.10, 12.11, 12.12**
@settings(max_examples=200, deadline=None)
@given(
    data=GATE_PORTS.flatmap(
        lambda p: st.tuples(st.just(p), header_cases(port=p, token=GATE_TOKEN))
    ),
    raw=GATE_BODIES,
)
def test_first_failing_check_decides_the_status(data: tuple, raw: bytes) -> None:
    port, case = data
    result = auth.validate_post(case.headers, raw, GATE_TOKEN, port)
    expected, detail = _expected_gate(case, raw)

    if expected == "ok":
        assert isinstance(result, dict)
        assert result == detail
    else:
        assert isinstance(result, auth.PostValidationError)
        assert result.status == expected
        assert detail in result.reason
        if detail == "paths":
            assert "paths" in result.reason

    # Both POST routes call the same function with the same inputs, so the
    # decision is identical and repeatable.
    assert auth.validate_post(case.headers, raw, GATE_TOKEN, port) == result


# Feature: crypt-dashboard, Property 26: Both authenticated POST routes enforce identical gating, in order
# **Validates: Requirements 12.6, 12.7, 12.8, 12.9, 12.10, 12.11, 12.12**
@settings(max_examples=100, deadline=None)
@given(
    port=GATE_PORTS,
    origin_ok=st.booleans(),
    ctype_ok=st.booleans(),
    big=st.booleans(),
    token_ok=st.booleans(),
    json_ok=st.booleans(),
    field_ok=st.booleans(),
)
def test_every_combination_of_failures_reports_the_earliest_check(
    port: int,
    origin_ok: bool,
    ctype_ok: bool,
    big: bool,
    token_ok: bool,
    json_ok: bool,
    field_ok: bool,
) -> None:
    headers = {
        "Origin": f"http://127.0.0.1:{port}" if origin_ok else "http://evil.test",
        "Content-Type": "application/json" if ctype_ok else "text/plain",
        auth.TOKEN_HEADER: GATE_TOKEN if token_ok else "wrong",
    }
    if big:
        raw = OVERSIZED
    elif not json_ok:
        raw = b"{not json"
    elif not field_ok:
        raw = b'{"other": 1}'
    else:
        raw = b'{"paths": ["a.txt"]}'

    result = auth.validate_post(headers, raw, GATE_TOKEN, port)

    ladder = [
        (origin_ok, 403),
        (ctype_ok, 415),
        (not big, 413),
        (token_ok, 403),
        (json_ok or big, 400),
        (field_ok or big or not json_ok, 400),
    ]
    for passed, status in ladder:
        if not passed:
            assert isinstance(result, auth.PostValidationError)
            assert result.status == status
            break
    else:
        assert result == {"paths": ["a.txt"]}


# Feature: crypt-dashboard, Property 26: Both authenticated POST routes enforce identical gating, in order
# **Validates: Requirements 12.6, 12.7, 12.8, 12.9, 12.10, 12.11, 12.12**
@settings(max_examples=100, deadline=None)
@given(
    port=GATE_PORTS,
    marker=st.text(alphabet="0123456789abcdef", min_size=16, max_size=24),
    token_guess=st.text(alphabet="0123456789abcdef", min_size=16, max_size=24),
    shape=st.sampled_from(
        ["bad_json", "not_object", "missing_field", "bad_token", "bad_origin", "bad_ctype"]
    ),
)
def test_reasons_never_echo_body_content_or_the_token(
    port: int, marker: str, token_guess: str, shape: str
) -> None:
    headers = {
        "Origin": f"http://localhost:{port}",
        "Content-Type": "application/json",
        auth.TOKEN_HEADER: GATE_TOKEN,
    }
    raw = encode_body({"paths": [marker]})
    if shape == "bad_json":
        raw = ('{"note": "%s", ' % marker).encode("utf-8")
    elif shape == "not_object":
        raw = encode_body([marker])
    elif shape == "missing_field":
        raw = encode_body({marker: marker, "note": marker})
    elif shape == "bad_token":
        headers[auth.TOKEN_HEADER] = token_guess
    elif shape == "bad_origin":
        headers["Origin"] = "http://" + marker
    elif shape == "bad_ctype":
        headers["Content-Type"] = "text/" + marker

    result = auth.validate_post(headers, raw, GATE_TOKEN, port)

    assert isinstance(result, auth.PostValidationError)
    for secret in (marker, token_guess, GATE_TOKEN):
        assert secret not in result.reason


def test_gate_order_examples() -> None:
    port = 8765
    good = {
        "Origin": "http://127.0.0.1:8765",
        "Content-Type": "application/json",
        auth.TOKEN_HEADER: GATE_TOKEN,
    }
    body = b'{"paths": []}'

    assert auth.validate_post(good, body, GATE_TOKEN, port) == {"paths": []}

    # Everything wrong at once: Origin is checked first.
    bad = {"Content-Type": "text/plain"}
    assert auth.validate_post(bad, OVERSIZED, GATE_TOKEN, port).status == 403
    # Origin fine, Content-Type wrong, body too large: 415 before 413.
    assert auth.validate_post({**good, "Content-Type": "text/plain"}, OVERSIZED, GATE_TOKEN, port).status == 415
    # Too large and wrong token: 413 before the token check.
    assert auth.validate_post({**good, auth.TOKEN_HEADER: "x"}, OVERSIZED, GATE_TOKEN, port).status == 413
    # Wrong token and broken JSON: token check first.
    assert auth.validate_post({**good, auth.TOKEN_HEADER: "x"}, b"{", GATE_TOKEN, port).status == 403
    # Broken JSON and missing field: parse failure is 400 and does not name the field.
    result = auth.validate_post(good, b"{", GATE_TOKEN, port)
    assert result.status == 400 and "paths" not in result.reason
    # Missing field names the field.
    result = auth.validate_post(good, b"{}", GATE_TOKEN, port)
    assert result.status == 400 and "paths" in result.reason
    # Missing Origin header is rejected, not skipped.
    no_origin = {k: v for k, v in good.items() if k != "Origin"}
    assert auth.validate_post(no_origin, body, GATE_TOKEN, port).status == 403


def test_body_size_boundary_is_exactly_one_mib() -> None:
    port = 8765
    headers = {
        "Origin": "http://127.0.0.1:8765",
        "Content-Type": "application/json",
        auth.TOKEN_HEADER: GATE_TOKEN,
    }
    prefix, suffix = b'{"paths": ["', b'"]}'
    exact = prefix + b"a" * (MAX_BODY_BYTES - len(prefix) - len(suffix)) + suffix
    assert len(exact) == MAX_BODY_BYTES
    assert isinstance(auth.validate_post(headers, exact, GATE_TOKEN, port), dict)
    over = auth.validate_post(headers, exact + b" ", GATE_TOKEN, port)
    assert isinstance(over, auth.PostValidationError) and over.status == 413
