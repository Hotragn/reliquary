"""Tests for reliquary.manifest.

Property 26 (status computation) lives here. Other manifest tests are added by
later tasks in this same module.
"""

from __future__ import annotations

import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from reliquary import manifest
from reliquary.manifest import (
    Manifest,
    Status,
    StatusReason,
    check_status_reasons,
    compute_status,
    no_candidates_reason,
    to_json,
)


@pytest.fixture(autouse=True, scope="module")
def _isolated_store_root(tmp_path_factory: pytest.TempPathFactory):
    """Point RELIQUARY_HOME at a tmp path for the whole module.

    Module scoped so hypothesis does not flag a function-scoped fixture.
    """
    home = tmp_path_factory.mktemp("reliquary_home")
    mp = pytest.MonkeyPatch()
    mp.setenv("RELIQUARY_HOME", str(home))
    try:
        yield home
    finally:
        mp.undo()


# ---------------------------------------------------------------------------
# Local strategies
# ---------------------------------------------------------------------------

_counts = st.integers(min_value=0, max_value=200)


@st.composite
def consistent_counts(draw) -> tuple[int, int, int]:
    """(candidates, captured, skipped) with candidates == captured + skipped."""
    captured = draw(_counts)
    skipped = draw(_counts)
    return captured + skipped, captured, skipped


_reason_codes = st.text(
    alphabet=st.characters(whitelist_categories=("Ll", "Nd"), whitelist_characters="_:"),
    min_size=1,
    max_size=20,
)


@st.composite
def status_reasons(draw, min_size: int = 0) -> list[StatusReason]:
    codes = draw(st.lists(_reason_codes, min_size=min_size, max_size=4))
    return [StatusReason(code=c, message="synthetic reason") for c in codes]


def _expected_status(candidates: int, captured: int, skipped: int, failed: bool) -> Status:
    """Independent restatement of Requirement 13 / Property 26."""
    if failed:
        return Status.NOT_PROTECTED
    if candidates == 0:
        return Status.NOTHING_AT_RISK
    if captured == candidates:
        return Status.PROTECTED
    if captured == 0:
        return Status.NOT_PROTECTED
    return Status.PARTIAL


def _manifest_with(status: Status, reasons: list[StatusReason]) -> Manifest:
    return Manifest(
        event_id="01TESTEVENT",
        created_at="2026-01-01T00:00:00.000Z",
        command="rm synthetic.txt",
        workspace="/tmp/synthetic-workspace",
        status=status,
        status_reasons=reasons,
    )


# ---------------------------------------------------------------------------
# Property 26: Status is a pure function of the final counts
# ---------------------------------------------------------------------------


# Feature: reliquary-core, Property 26: Status is a pure function of the final counts
# **Validates: Requirements 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 13.7, 13.8**
@settings(max_examples=200, deadline=None)
@given(counts=consistent_counts(), failed=st.booleans())
def test_status_matches_the_four_way_rule(counts, failed):
    candidates, captured, skipped = counts
    status = compute_status(candidates, captured, skipped, failed)
    assert status is _expected_status(candidates, captured, skipped, failed)


# Feature: reliquary-core, Property 26: Status is a pure function of the final counts
# **Validates: Requirements 13.1, 13.2, 13.3, 13.4, 13.7, 13.8**
@settings(max_examples=200, deadline=None)
@given(counts=consistent_counts(), failed=st.booleans())
def test_each_status_holds_if_and_only_if_its_condition(counts, failed):
    candidates, captured, skipped = counts
    status = compute_status(candidates, captured, skipped, failed)

    protected = (not failed) and candidates >= 1 and captured == candidates
    partial = (not failed) and captured >= 1 and skipped >= 1
    nothing = (not failed) and candidates == 0
    not_protected = failed or (candidates >= 1 and captured == 0)

    assert (status is Status.PROTECTED) == protected
    assert (status is Status.PARTIAL) == partial
    assert (status is Status.NOTHING_AT_RISK) == nothing
    assert (status is Status.NOT_PROTECTED) == not_protected
    # Exactly one status applies.
    assert sum([protected, partial, nothing, not_protected]) == 1


# Feature: reliquary-core, Property 26: Status is a pure function of the final counts
# **Validates: Requirements 13.6**
@settings(max_examples=100, deadline=None)
@given(counts=consistent_counts(), failed=st.booleans())
def test_compute_status_is_pure(counts, failed):
    candidates, captured, skipped = counts
    first = compute_status(candidates, captured, skipped, failed)
    second = compute_status(candidates, captured, skipped, failed)
    assert first is second


# Feature: reliquary-core, Property 26: Status is a pure function of the final counts
# **Validates: Requirements 13.6**
@settings(max_examples=200, deadline=None)
@given(
    candidates=_counts,
    captured=_counts,
    skipped=_counts,
    failed=st.booleans(),
)
def test_inconsistent_counts_raise_value_error(candidates, captured, skipped, failed):
    if candidates == captured + skipped:
        # Consistent tuple: must not raise.
        compute_status(candidates, captured, skipped, failed)
    else:
        with pytest.raises(ValueError):
            compute_status(candidates, captured, skipped, failed)


# Feature: reliquary-core, Property 26: Status is a pure function of the final counts
# **Validates: Requirements 13.6**
@settings(max_examples=100, deadline=None)
@given(
    candidates=st.integers(min_value=-50, max_value=-1) | _counts,
    captured=st.integers(min_value=-50, max_value=-1),
    skipped=_counts,
    failed=st.booleans(),
)
def test_negative_counts_raise_value_error(candidates, captured, skipped, failed):
    with pytest.raises(ValueError):
        compute_status(candidates, captured, skipped, failed)


# Feature: reliquary-core, Property 26: Status is a pure function of the final counts
# **Validates: Requirements 13.5, 13.7**
@settings(max_examples=200, deadline=None)
@given(counts=consistent_counts(), failed=st.booleans(), data=st.data())
def test_non_protected_statuses_require_a_reason_with_a_code(counts, failed, data):
    candidates, captured, skipped = counts
    status = compute_status(candidates, captured, skipped, failed)

    if status is Status.PROTECTED:
        # PROTECTED needs no reason, with or without one.
        check_status_reasons(status, [])
        check_status_reasons(status, data.draw(status_reasons()))
        return

    # No reason at all is refused for every other status.
    with pytest.raises(ValueError):
        check_status_reasons(status, [])
    # A reason whose code is empty does not count as a reason with a code.
    with pytest.raises(ValueError):
        check_status_reasons(status, [StatusReason(code="", message="no code")])

    if status is Status.NOTHING_AT_RISK:
        # Any other code is not enough, the code must be no_candidates.
        other = [r for r in data.draw(status_reasons(min_size=1)) if r.code != "no_candidates"]
        if other:
            with pytest.raises(ValueError):
                check_status_reasons(status, other)
        check_status_reasons(status, [no_candidates_reason()])
    else:
        check_status_reasons(status, data.draw(status_reasons(min_size=1)))


# Feature: reliquary-core, Property 26: Status is a pure function of the final counts
# **Validates: Requirements 13.5**
@settings(max_examples=100, deadline=None)
@given(counts=consistent_counts(), failed=st.booleans(), data=st.data())
def test_to_json_enforces_the_reason_requirement(counts, failed, data):
    candidates, captured, skipped = counts
    status = compute_status(candidates, captured, skipped, failed)

    if status is Status.PROTECTED:
        text = to_json(_manifest_with(status, []))
        assert json.loads(text)["status"] == "PROTECTED"
        return

    with pytest.raises(ValueError):
        to_json(_manifest_with(status, []))

    if status is Status.NOTHING_AT_RISK:
        reasons = [no_candidates_reason()]
    else:
        reasons = data.draw(status_reasons(min_size=1))
    parsed = json.loads(to_json(_manifest_with(status, reasons)))
    assert parsed["status"] == status.value
    assert [r["code"] for r in parsed["status_reasons"]] == [r.code for r in reasons]


# ---------------------------------------------------------------------------
# Example tests that pin the boundaries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("counts", "failed", "expected"),
    [
        ((3, 3, 0), False, Status.PROTECTED),
        ((3, 2, 1), False, Status.PARTIAL),
        ((3, 1, 2), False, Status.PARTIAL),
        ((3, 0, 3), False, Status.NOT_PROTECTED),
        ((0, 0, 0), False, Status.NOTHING_AT_RISK),
        ((3, 3, 0), True, Status.NOT_PROTECTED),
        ((0, 0, 0), True, Status.NOT_PROTECTED),
        ((3, 2, 1), True, Status.NOT_PROTECTED),
    ],
)
def test_status_examples(counts, failed, expected):
    assert compute_status(*counts, failed) is expected


def test_nothing_at_risk_reason_uses_the_shared_text_and_code():
    reason = no_candidates_reason()
    assert reason.code == manifest.REASON_NO_CANDIDATES == "no_candidates"
    assert reason.message == manifest.NOTHING_AT_RISK_TEXT


# ---------------------------------------------------------------------------
# Property 30: No file contents in a Manifest
# ---------------------------------------------------------------------------

import base64  # noqa: E402
import hashlib  # noqa: E402
import re  # noqa: E402

from reliquary.manifest import (  # noqa: E402
    CapturedFile,
    Outcome,
    RestoreEntry,
    RestoreRecord,
)
from strategies import event_ids, file_sets, iso_timestamps  # noqa: E402

# Distinctive synthetic marker. It cannot come from the path strategies because
# `RQ-CONTENT-MARKER` is never generated as a path component, and each file
# gets its own random tail so two files never share one marker.
_MARKER_PREFIX = "RQ-CONTENT-MARKER-"


@st.composite
def _files_with_markers(draw) -> dict[str, bytes]:
    """Path to bytes, where every file holds a unique synthetic marker.

    The bytes are a random binary prefix, the marker (ASCII, so it would show
    up verbatim in JSON text if it ever leaked), and a random binary suffix.
    """
    base = draw(file_sets(max_file_bytes=64, max_total_bytes=512))
    files: dict[str, bytes] = {}
    for index, (path, body) in enumerate(sorted(base.items())):
        tail = draw(st.text(alphabet="0123456789abcdef", min_size=12, max_size=24))
        marker = f"{_MARKER_PREFIX}{index}-{tail}".encode("ascii")
        cut = len(body) // 2
        files[path] = body[:cut] + marker + body[cut:]
    return files


def _manifest_for(files: dict[str, bytes], event_id: str, created_at: str) -> Manifest:
    """A PROTECTED Manifest that records `files` the way the hook would.

    Only the path, SHA-256 digest, size, mode and mtime are recorded. The
    bytes themselves exist only in `files`.
    """
    captured = [
        CapturedFile(
            path=path,
            digest=hashlib.sha256(data).hexdigest(),
            size=len(data),
            mode=0o644,
            mtime=created_at,
        )
        for path, data in sorted(files.items())
    ]
    entries = [
        RestoreEntry(
            path=c.path,
            outcome=Outcome.RESTORED_VERIFIED,
            outcome_reason=None,
            verified=True,
        )
        for c in captured
    ]
    record = RestoreRecord(
        restore_id="restore-1",
        created_at=created_at,
        overwrite=False,
        requested_paths=None,
        summary={o.value: 0 for o in Outcome} | {Outcome.RESTORED_VERIFIED.value: len(entries)},
        entries=entries,
    )
    return Manifest(
        event_id=event_id,
        created_at=created_at,
        command="rm -rf synthetic-dir",
        workspace="/reliquary-synthetic/workspace",
        status=Status.PROTECTED,
        pattern_ids=["rm"],
        candidates=[c.path for c in captured],
        captured_files=captured,
        restore_records=[record] if entries else [],
    )


def _leak_forms(data: bytes) -> list[str]:
    """Text forms in which `data` could show up inside serialized JSON."""
    forms = [
        data.hex(),
        base64.b64encode(data).decode("ascii"),
        base64.urlsafe_b64encode(data).decode("ascii"),
    ]
    # The ASCII marker is the part that would be readable in the text.
    found = re.search(rb"RQ-CONTENT-MARKER-[0-9a-f-]+", data)
    if found:
        forms.append(found.group(0).decode("ascii"))
    try:
        decoded = data.decode("utf-8")
    except UnicodeDecodeError:
        decoded = None
    if decoded is not None:
        forms.append(decoded)
        forms.append(json.dumps(decoded)[1:-1])
    return forms


# Feature: reliquary-core, Property 30: No file contents in a Manifest
# **Validates: Requirements 12.2**
@settings(max_examples=200, deadline=None)
@given(
    files=_files_with_markers(),
    event_id=event_ids,
    created_at=iso_timestamps,
)
def test_serialized_manifest_never_contains_file_bytes(files, event_id, created_at):
    m = _manifest_for(files, event_id, created_at)
    text = to_json(m)

    for path, data in files.items():
        for form in _leak_forms(data):
            assert form not in text, f"content form leaked for {path!r}"
    assert _MARKER_PREFIX not in text

    # What the Manifest does hold: paths, sizes and digests.
    parsed = json.loads(text)
    recorded = {c["path"]: c for c in parsed["captured_files"]}
    assert set(recorded) == set(files)
    for path, data in files.items():
        assert recorded[path]["size"] == len(data)
        assert recorded[path]["digest"] == hashlib.sha256(data).hexdigest()
    assert parsed["candidates"] == sorted(files)

    # The text round trips without gaining content.
    assert manifest.from_json(text) == m


# Feature: reliquary-core, Property 30: No file contents in a Manifest
# **Validates: Requirements 12.2**
@settings(max_examples=100, deadline=None)
@given(
    files=_files_with_markers(),
    event_id=event_ids,
    created_at=iso_timestamps,
)
def test_manifest_file_on_disk_never_contains_file_bytes(files, event_id, created_at):
    m = _manifest_for(files, event_id, created_at)
    path = manifest.write(m)

    raw = path.read_bytes()
    assert _MARKER_PREFIX.encode("ascii") not in raw
    for data in files.values():
        assert data not in raw
        for form in _leak_forms(data):
            assert form.encode("utf-8") not in raw

    # The file read back is the Manifest that was written, and it holds digests
    # and sizes only.
    loaded = manifest.read(event_id)
    assert loaded == m
    for c in loaded.captured_files:
        assert len(c.digest) == 64
        assert c.size == len(files[c.path])


# Feature: reliquary-core, Property 30: No file contents in a Manifest
# **Validates: Requirements 12.2**
@settings(max_examples=100, deadline=None)
@given(
    body=st.binary(min_size=0, max_size=4096),
    event_id=event_ids,
    created_at=iso_timestamps,
)
def test_large_binary_content_stays_out_of_the_manifest(body, event_id, created_at):
    marker = b"RQ-CONTENT-MARKER-large-blob-0123456789"
    data = marker + body + marker
    m = _manifest_for({"data/blob.bin": data}, event_id, created_at)
    text = to_json(m)

    assert marker.decode("ascii") not in text
    assert data.hex() not in text
    assert base64.b64encode(data).decode("ascii") not in text
    # Manifest size stays independent of the file size.
    assert len(text) < 4000


def test_manifest_example_holds_path_size_digest_but_not_bytes():
    secret = b"RQ-CONTENT-MARKER-example synthetic payload"
    m = _manifest_for({"notes/todo.md": secret}, "01EXAMPLE", "2026-01-01T00:00:00Z")
    text = to_json(m)

    assert "notes/todo.md" in text
    assert str(len(secret)) in text
    assert hashlib.sha256(secret).hexdigest() in text
    assert "RQ-CONTENT-MARKER" not in text
    assert "synthetic payload" not in text


# ---------------------------------------------------------------------------
# Property 31: Event_Id is unique and sorts in creation order
# ---------------------------------------------------------------------------

_EVENT_ID_SHAPE = re.compile(r"^\d{8}T\d{6}\d{9}Z-[0-9a-f]{8}$")

# Nanosecond clock readings from 1970 up to about year 2096, so that gmtime and
# the 4 digit year in the id stay in range.
_clock_ns = st.integers(min_value=0, max_value=4_000_000_000 * 1_000_000_000)


def _make_ids(clock_values, urandom=None):
    """Generate one id per clock value with time.time_ns replaced by a fake.

    The in-process "last id" state is reset so the fake clock is the only input.
    Everything patched here is restored on exit.
    """
    values = iter(clock_values)
    mp = pytest.MonkeyPatch()
    try:
        mp.setattr(manifest, "_last_id_ns", 0)
        mp.setattr(manifest.time, "time_ns", lambda: next(values))
        if urandom is not None:
            mp.setattr(manifest.os, "urandom", urandom)
        return [manifest.new_event_id() for _ in clock_values]
    finally:
        mp.undo()


def _assert_unique_sorted_valid(ids):
    assert len(set(ids)) == len(ids), "Event_Ids must be unique"
    assert ids == sorted(ids), "lexicographic order must equal creation order"
    for event_id in ids:
        assert _EVENT_ID_SHAPE.match(event_id), event_id
        assert manifest.is_valid_event_id(event_id)


# Feature: reliquary-core, Property 31: Event_Id is unique and sorts in creation order
# **Validates: Requirements 12.3**
@settings(max_examples=100, deadline=None)
@given(count=st.integers(min_value=2, max_value=300))
def test_real_clock_ids_are_unique_and_sort_in_creation_order(count):
    ids = [manifest.new_event_id() for _ in range(count)]
    _assert_unique_sorted_valid(ids)


# Feature: reliquary-core, Property 31: Event_Id is unique and sorts in creation order
# **Validates: Requirements 12.3**
@settings(max_examples=200, deadline=None)
@given(clock=st.lists(_clock_ns, min_size=2, max_size=60))
def test_ids_sort_in_creation_order_for_any_clock_including_backward_steps(clock):
    ids = _make_ids(clock)
    _assert_unique_sorted_valid(ids)


# Feature: reliquary-core, Property 31: Event_Id is unique and sorts in creation order
# **Validates: Requirements 12.3**
@settings(max_examples=100, deadline=None)
@given(instant=_clock_ns, count=st.integers(min_value=2, max_value=100))
def test_ids_made_in_the_same_instant_are_distinct_and_ordered(instant, count):
    ids = _make_ids([instant] * count)
    _assert_unique_sorted_valid(ids)


# Feature: reliquary-core, Property 31: Event_Id is unique and sorts in creation order
# **Validates: Requirements 12.3**
@settings(max_examples=100, deadline=None)
@given(
    start=st.integers(min_value=10**18, max_value=3 * 10**18),
    steps=st.lists(st.integers(min_value=1, max_value=10**12), min_size=2, max_size=40),
)
def test_a_clock_stepping_backwards_never_reorders_ids(start, steps):
    """Each reading is earlier than the one before it."""
    clock = []
    now = start
    for step in steps:
        clock.append(now)
        now -= step
    ids = _make_ids(clock)
    _assert_unique_sorted_valid(ids)


# Feature: reliquary-core, Property 31: Event_Id is unique and sorts in creation order
# **Validates: Requirements 12.3**
@settings(max_examples=100, deadline=None)
@given(clock=st.lists(_clock_ns, min_size=2, max_size=40), data=st.data())
def test_order_does_not_depend_on_the_random_suffix(clock, data):
    """A random suffix that falls as time rises must not change the order."""
    suffixes = iter(
        data.draw(
            st.lists(st.binary(min_size=4, max_size=4), min_size=len(clock), max_size=len(clock))
        )
    )
    ids = _make_ids(clock, urandom=lambda n: next(suffixes))
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)


# Feature: reliquary-core, Property 31: Event_Id is unique and sorts in creation order
# **Validates: Requirements 12.3**
@settings(max_examples=100, deadline=None)
@given(count=st.integers(min_value=2, max_value=80), seed=st.randoms(use_true_random=False))
def test_sorting_a_shuffled_id_list_recovers_creation_order(count, seed):
    ids = [manifest.new_event_id() for _ in range(count)]
    shuffled = list(ids)
    seed.shuffle(shuffled)
    assert sorted(shuffled) == ids


def test_event_id_example_shape_and_validity():
    first = manifest.new_event_id()
    second = manifest.new_event_id()
    assert _EVENT_ID_SHAPE.match(first)
    assert first < second
    assert manifest.is_valid_event_id(first)


def test_event_id_example_second_boundary_and_fixed_clock():
    # 2026-01-01T00:00:00Z minus and plus one nanosecond, then a repeat.
    base = 1_767_225_600 * 1_000_000_000
    ids = _make_ids([base - 1, base, base, base - 5])
    assert ids[0].startswith("20251231T235959999999999Z-")
    assert ids[1].startswith("20260101T000000000000000Z-")
    assert ids[2].startswith("20260101T000000000000001Z-")
    assert ids[3].startswith("20260101T000000000000002Z-")
    _assert_unique_sorted_valid(ids)


# ---------------------------------------------------------------------------
# Property 32: Manifest serialization round trip
# ---------------------------------------------------------------------------

from strategies import manifests as valid_manifests  # noqa: E402

# Every top-level field Requirement 12.1 lists, as it appears in the JSON.
_REQUIREMENT_12_1_KEYS = {
    "schema_version",
    "event_id",
    "created_at",
    "command",
    "pattern_ids",
    "tool_name",
    "hook_event_name",
    "session_id",
    "raw_tool_input_cwd",
    "raw_top_level_cwd",
    "base_cwd_source",
    "base_cwd",
    "effective_cwd",
    "git_root",
    "workspace",
    "status",
    "status_reasons",
    "warnings",
    "candidates",
    "captured_files",
    "skipped_files",
    "restore_records",
}


# Feature: reliquary-core, Property 32: Manifest serialization round trip
# **Validates: Requirements 12.5, 12.6**
@settings(max_examples=200, deadline=None)
@given(m=valid_manifests())
def test_from_json_of_to_json_equals_the_original(m):
    assert manifest.from_json(to_json(m)) == m


# Feature: reliquary-core, Property 32: Manifest serialization round trip
# **Validates: Requirements 12.5, 12.6**
@settings(max_examples=200, deadline=None)
@given(m=valid_manifests())
def test_parse_print_parse_is_stable(m):
    text = to_json(m)
    first = manifest.from_json(text)
    reprinted = to_json(first)
    second = manifest.from_json(reprinted)

    assert second == first
    # Printing is a fixed point after one round: same text, not just same value.
    assert reprinted == text
    assert to_json(second) == text


# Feature: reliquary-core, Property 32: Manifest serialization round trip
# **Validates: Requirements 12.1**
@settings(max_examples=100, deadline=None)
@given(m=valid_manifests())
def test_serialized_form_holds_every_listed_field_and_schema_version_1(m):
    parsed = json.loads(to_json(m))

    assert set(parsed) == _REQUIREMENT_12_1_KEYS
    assert parsed["schema_version"] == 1
    assert manifest.from_json(to_json(m)).schema_version == 1
    assert parsed["status"] == m.status.value
    for entry in parsed["captured_files"]:
        assert set(entry) == {"path", "digest", "size", "mode", "mtime"}
    for entry in parsed["skipped_files"]:
        assert set(entry) == {"path", "reason_code"}
    for record in parsed["restore_records"]:
        assert {"restore_id", "created_at", "overwrite", "requested_paths", "summary", "entries"} <= set(
            record
        )
        for entry in record["entries"]:
            assert {"path", "outcome", "outcome_reason", "verified"} <= set(entry)


# Feature: reliquary-core, Property 32: Manifest serialization round trip
# **Validates: Requirements 12.1, 12.5, 12.6**
@settings(max_examples=100, deadline=None)
@given(m=valid_manifests())
def test_write_then_read_returns_the_same_manifest(m):
    path = manifest.write(m)

    assert path.name == m.event_id + ".json"
    assert path.read_text(encoding="utf-8") == to_json(m)
    loaded = manifest.read(m.event_id)
    assert loaded == m
    # Reading back and writing again does not change the file.
    manifest.write(loaded)
    assert path.read_text(encoding="utf-8") == to_json(m)
    assert manifest.read(m.event_id) == m


# Feature: reliquary-core, Property 32: Manifest serialization round trip
# **Validates: Requirements 12.5, 12.6**
@settings(max_examples=100, deadline=None)
@given(m=valid_manifests())
def test_read_all_yields_the_written_manifest_unchanged(m):
    manifest.write(m)

    found = [x for x in manifest.read_all() if not isinstance(x, manifest.ManifestParseError)]
    matching = [x for x in found if x.event_id == m.event_id]
    assert matching == [m]


def test_round_trip_example_with_every_section_filled():
    m = Manifest(
        event_id="20260101T000000000000000Z-0badc0de",
        created_at="2026-01-01T00:00:00Z",
        command="git clean -fd",
        workspace="/reliquary-synthetic/ws",
        status=Status.PARTIAL,
        pattern_ids=["git_clean"],
        tool_name="execute_bash",
        hook_event_name="PreToolUse",
        session_id="abc123",
        raw_tool_input_cwd=None,
        raw_top_level_cwd="/reliquary-synthetic/ws",
        base_cwd_source="top_level_cwd",
        base_cwd="/reliquary-synthetic/ws",
        effective_cwd="/reliquary-synthetic/ws",
        git_root="/reliquary-synthetic/ws",
        status_reasons=[StatusReason(code="too_large", message="one file too big", detail="big.bin")],
        warnings=["config.time_budget_ms invalid, default used"],
        candidates=["a.txt", "big.bin"],
        captured_files=[
            CapturedFile(path="a.txt", digest="0" * 64, size=3, mode=0o644, mtime="2026-01-01T00:00:00Z")
        ],
        skipped_files=[manifest.SkippedFile(path="big.bin", reason_code=manifest.ReasonCode.TOO_LARGE)],
        restore_records=[
            RestoreRecord(
                restore_id="r1",
                created_at="2026-01-01T00:01:00Z",
                overwrite=False,
                requested_paths=None,
                summary={o.value: 0 for o in Outcome} | {"restored_verified": 1, "failed": 1},
                entries=[
                    RestoreEntry(
                        path="a.txt", outcome=Outcome.RESTORED_VERIFIED, outcome_reason=None, verified=True
                    ),
                    RestoreEntry(
                        path="big.bin",
                        outcome=Outcome.FAILED,
                        outcome_reason=manifest.OutcomeReason.NOT_CAPTURED,
                        verified=False,
                        skip_reason_code=manifest.ReasonCode.TOO_LARGE,
                    ),
                ],
            )
        ],
    )

    text = to_json(m)
    assert manifest.from_json(text) == m
    assert to_json(manifest.from_json(text)) == text
    assert json.loads(text)["schema_version"] == 1


# ---------------------------------------------------------------------------
# Property 33: Corrupted Manifest files are isolated, not fatal
# ---------------------------------------------------------------------------

import os  # noqa: E402
import tempfile  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from pathlib import Path  # noqa: E402

from reliquary import store  # noqa: E402
from strategies import corrupted_manifests  # noqa: E402


@dataclass(frozen=True)
class _MixedStore:
    """A set of valid Manifests and a set of corrupt files to put side by side."""

    good: list[Manifest]
    bad: list[tuple[str, bytes]]  # (event id used as the file name, file bytes)


@st.composite
def mixed_stores(draw) -> _MixedStore:
    good = draw(st.lists(valid_manifests(), min_size=0, max_size=4, unique_by=lambda m: m.event_id))
    n_bad = draw(st.integers(min_value=1, max_value=5))
    taken = {m.event_id for m in good}
    bad_ids = draw(
        st.lists(
            event_ids.filter(lambda e: e not in taken),
            min_size=n_bad,
            max_size=n_bad,
            unique=True,
        )
    )
    bad: list[tuple[str, bytes]] = []
    for event_id in bad_ids:
        if draw(st.integers(min_value=0, max_value=5)) == 0:
            # Raw bytes: often not even UTF-8.
            data = draw(st.binary(max_size=64))
        else:
            data = draw(corrupted_manifests).text.encode("utf-8")
        bad.append((event_id, data))
    return _MixedStore(good=good, bad=bad)


def _snapshot(directory: Path) -> dict[str, tuple[bytes, int, int]]:
    """Name to (bytes, mtime_ns, mode) for every file in a directory."""
    seen = {}
    for entry in sorted(os.listdir(directory)):
        info = (directory / entry).stat()
        seen[entry] = ((directory / entry).read_bytes(), info.st_mtime_ns, info.st_mode)
    return seen


# Feature: reliquary-core, Property 33: Corrupted Manifest files are isolated, not fatal
# **Validates: Requirements 12.7**
@settings(max_examples=150, deadline=None)
@given(mixed=mixed_stores())
def test_corrupted_files_yield_named_errors_and_good_manifests_survive(mixed):
    mp = pytest.MonkeyPatch()
    with tempfile.TemporaryDirectory() as home:
        mp.setenv("RELIQUARY_HOME", home)
        try:
            for m in mixed.good:
                manifest.write(m)
            directory = store.ensure_manifests_dir()
            bad_paths = set()
            for event_id, data in mixed.bad:
                path = directory / (event_id + ".json")
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                bad_paths.add(str(path))
            before = _snapshot(directory)

            items = list(manifest.read_all())
            good_found = [x for x in items if not isinstance(x, manifest.ManifestParseError)]
            errors = [x for x in items if isinstance(x, manifest.ManifestParseError)]

            # Every good Manifest is returned, unchanged, even after bad files.
            assert sorted(good_found, key=lambda m: m.event_id) == sorted(
                mixed.good, key=lambda m: m.event_id
            )
            # Exactly one named error per bad file, and none for a good file.
            assert sorted(e.path for e in errors) == sorted(bad_paths)
            for err in errors:
                assert err.path in str(err)
                assert err.reason
                # The file was rejected for its own content, not by the name check.
                assert err.reason != "event_id does not match the file name"

            # The listing API agrees, and an error is never hidden by a filter.
            graves, list_errors = manifest.list_graves_and_errors(limit=None)
            assert sorted(g.event_id for g in graves) == sorted(m.event_id for m in mixed.good)
            assert sorted(e.path for e in list_errors) == sorted(bad_paths)
            for m in mixed.good[:1]:
                f_graves, f_errors = manifest.list_graves_and_errors(
                    workspace=m.workspace, status=m.status, limit=None
                )
                assert sorted(e.path for e in f_errors) == sorted(bad_paths)
                assert m.event_id in {g.event_id for g in f_graves}
            assert [g.event_id for g in manifest.list_graves(limit=None)] == [g.event_id for g in graves]

            # Reading never deletes or modifies any file, bad or good.
            assert _snapshot(directory) == before
        finally:
            mp.undo()


# Feature: reliquary-core, Property 33: Corrupted Manifest files are isolated, not fatal
# **Validates: Requirements 12.7**
@settings(max_examples=100, deadline=None)
@given(bad=corrupted_manifests, good=valid_manifests())
def test_single_read_of_a_corrupted_file_names_its_path(bad, good):
    mp = pytest.MonkeyPatch()
    with tempfile.TemporaryDirectory() as home:
        mp.setenv("RELIQUARY_HOME", home)
        try:
            manifest.write(good)
            directory = store.ensure_manifests_dir()
            # A name that sorts before and after nothing in particular: reuse the
            # good id with a suffix so ordering mixes the two files.
            bad_id = good.event_id + "x"
            path = directory / (bad_id + ".json")
            path.write_bytes(bad.text.encode("utf-8"))
            os.chmod(path, 0o600)

            with pytest.raises(manifest.ManifestParseError) as caught:
                manifest.read(bad_id)
            assert caught.value.path == str(path)
            assert str(path) in str(caught.value)
            assert manifest.read(good.event_id) == good
            assert path.read_bytes() == bad.text.encode("utf-8")
        finally:
            mp.undo()


def test_unsupported_schema_version_file_is_isolated_example(tmp_path, monkeypatch):
    monkeypatch.setenv("RELIQUARY_HOME", str(tmp_path))
    good = _manifest_with(Status.NOTHING_AT_RISK, [no_candidates_reason()])
    good.event_id = "20260101T000000000000000Z-0badc0de"
    manifest.write(good)
    broken = json.loads(to_json(good))
    broken["schema_version"] = 99
    path = store.manifests_dir() / "20250101T000000000000000Z-0badc0de.json"
    path.write_text(json.dumps(broken), encoding="utf-8")

    items = list(manifest.read_all())
    assert items[0].path == str(path)
    assert "99" in str(items[0])
    assert items[1] == good
