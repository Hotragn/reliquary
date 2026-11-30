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


# ---------------------------------------------------------------------------
# Property 34: Closed-set violations are rejected by name
# ---------------------------------------------------------------------------

from strategies import closed_set_violations  # noqa: E402

# The error reason each violation family must produce.
_EXPECTED_REASONS = {
    "schema_version": {"unsupported schema_version"},
    "status": {"unknown status"},
    "outcome": {"unknown outcome"},
    "outcome_reason": {"unknown outcome_reason"},
    "reason_code": {"unknown reason_code", "unknown skip_reason_code"},
}


def _assert_rejected_by_name(err: manifest.ManifestParseError, bad, path: str) -> None:
    """The error names the file and the offending value, with the right reason."""
    assert err.path == path
    assert path in str(err)
    assert err.reason in _EXPECTED_REASONS[bad.kind], (bad.kind, err.reason)
    if bad.named_value is not None:
        # The offending value, as repr shows it, is in the message.
        assert bad.named_value in str(err)
        assert repr(err.value) == bad.named_value
    else:
        # Null or absent: there is no value to print, but the field is still named.
        assert err.value is None


# Feature: reliquary-core, Property 34: Closed-set violations are rejected by name
# **Validates: Requirements 12.8**
@settings(max_examples=300, deadline=None)
@given(bad=closed_set_violations, name=st.sampled_from(["m1.json", "dir/m2.json", "/x/y/z.json"]))
def test_from_json_rejects_closed_set_violations_naming_path_and_value(bad, name):
    with pytest.raises(manifest.ManifestParseError) as caught:
        manifest.from_json(bad.text, name)
    _assert_rejected_by_name(caught.value, bad, name)


# Feature: reliquary-core, Property 34: Closed-set violations are rejected by name
# **Validates: Requirements 12.8**
@settings(max_examples=100, deadline=None)
@given(bad=closed_set_violations)
def test_closed_set_violation_on_disk_is_named_by_read_and_read_all(bad):
    mp = pytest.MonkeyPatch()
    with tempfile.TemporaryDirectory() as home:
        mp.setenv("RELIQUARY_HOME", home)
        try:
            event_id = json.loads(bad.text)["event_id"]
            directory = store.ensure_manifests_dir()
            path = directory / (event_id + ".json")
            path.write_bytes(bad.text.encode("utf-8"))
            os.chmod(path, 0o600)

            with pytest.raises(manifest.ManifestParseError) as caught:
                manifest.read(event_id)
            _assert_rejected_by_name(caught.value, bad, str(path))

            items = list(manifest.read_all())
            assert len(items) == 1
            assert isinstance(items[0], manifest.ManifestParseError)
            _assert_rejected_by_name(items[0], bad, str(path))
            # The bad file is reported, never deleted or changed.
            assert path.read_bytes() == bad.text.encode("utf-8")
        finally:
            mp.undo()


def _valid_document() -> dict:
    """A small valid Manifest document that holds one of each closed-set field."""
    m = _manifest_with(Status.PARTIAL, [StatusReason(code="too_large", message="synthetic")])
    m.event_id = "20260101T000000000000000Z-0badc0de"
    m.captured_files = [
        CapturedFile(path="a.txt", digest="0" * 64, size=1, mode=0o644, mtime="2026-01-01T00:00:00Z")
    ]
    m.skipped_files = [manifest.SkippedFile(path="b.txt", reason_code=manifest.ReasonCode.TOO_LARGE)]
    m.candidates = ["a.txt", "b.txt"]
    m.restore_records = [
        RestoreRecord(
            restore_id="r1",
            created_at="2026-01-01T00:00:00Z",
            overwrite=False,
            requested_paths=None,
            summary={o.value: 0 for o in Outcome} | {"failed": 1},
            entries=[
                RestoreEntry(
                    path="b.txt",
                    outcome=Outcome.FAILED,
                    outcome_reason=manifest.OutcomeReason.NOT_CAPTURED,
                    verified=False,
                    skip_reason_code=manifest.ReasonCode.TOO_LARGE,
                )
            ],
        )
    ]
    return json.loads(to_json(m))


def _set_path(doc: dict, where: tuple, value: object) -> dict:
    node = doc
    for step in where[:-1]:
        node = node[step]
    node[where[-1]] = value
    return doc


_FIELD_LOCATIONS = {
    "status": (("status",), manifest.Status),
    "skipped reason_code": (("skipped_files", 0, "reason_code"), manifest.ReasonCode),
    "outcome": (("restore_records", 0, "entries", 0, "outcome"), manifest.Outcome),
    "outcome_reason": (("restore_records", 0, "entries", 0, "outcome_reason"), manifest.OutcomeReason),
    "skip_reason_code": (("restore_records", 0, "entries", 0, "skip_reason_code"), manifest.ReasonCode),
}


@pytest.mark.parametrize("field", sorted(_FIELD_LOCATIONS))
def test_every_member_of_each_closed_set_parses_and_a_stranger_does_not(field):
    where, enum_cls = _FIELD_LOCATIONS[field]
    for member in enum_cls:
        doc = _set_path(_valid_document(), where, member.value)
        assert manifest.from_json(json.dumps(doc), "ok.json") is not None

    doc = _set_path(_valid_document(), where, "not_a_member")
    with pytest.raises(manifest.ManifestParseError) as caught:
        manifest.from_json(json.dumps(doc), "bad.json")
    assert caught.value.path == "bad.json"
    assert "bad.json" in str(caught.value)
    assert "'not_a_member'" in str(caught.value)


@pytest.mark.parametrize("version", [0, 2, 99, "1", 1.5, True, None])
def test_unsupported_schema_version_is_named_example(version):
    doc = _valid_document()
    doc["schema_version"] = version
    with pytest.raises(manifest.ManifestParseError) as caught:
        manifest.from_json(json.dumps(doc), "v.json")
    assert caught.value.path == "v.json"
    assert caught.value.reason == "unsupported schema_version"
    if version is not None:
        assert repr(version) in str(caught.value)


# ---------------------------------------------------------------------------
# Manifest IO unit tests (task 4.10)
#
# Covers atomic writes (12.4), append_restore_record failure handling (19.11),
# list_graves ordering, limit and status filter (22.1), and the lookups the
# hook, CLI and MCP server share. Every test uses the function scoped
# reliquary_home fixture, so nothing touches the real ~/.reliquary.
# ---------------------------------------------------------------------------

import stat  # noqa: E402
import subprocess  # noqa: E402

_IO_REASONS = {
    Status.PROTECTED: [],
    Status.PARTIAL: [manifest.StatusReason("too_large", "one file exceeded the cap", "big.bin")],
    Status.NOT_PROTECTED: [manifest.StatusReason("parse_failure", "command could not be parsed")],
    Status.NOTHING_AT_RISK: [manifest.no_candidates_reason()],
}


def _io_manifest(
    event_id: str,
    created_at: str = "2026-01-01T00:00:00Z",
    status: Status = Status.PROTECTED,
    workspace: str = "/reliquary-synthetic/ws",
) -> Manifest:
    captured = []
    if status in (Status.PROTECTED, Status.PARTIAL):
        captured = [
            manifest.CapturedFile(
                path="notes/a.txt",
                digest=hashlib.sha256(b"synthetic").hexdigest(),
                size=9,
                mode=0o644,
                mtime=created_at,
            )
        ]
    return Manifest(
        event_id=event_id,
        created_at=created_at,
        command="rm -rf synthetic",
        workspace=workspace,
        status=status,
        pattern_ids=["rm"],
        status_reasons=list(_IO_REASONS[status]),
        candidates=[c.path for c in captured],
        captured_files=captured,
    )


def _io_record(restore_id: str = "r1") -> manifest.RestoreRecord:
    entry = manifest.RestoreEntry(
        path="notes/a.txt",
        outcome=manifest.Outcome.RESTORED_VERIFIED,
        outcome_reason=None,
        verified=True,
    )
    summary = {o.value: 0 for o in manifest.Outcome}
    summary["restored_verified"] = 1
    return manifest.RestoreRecord(
        restore_id=restore_id,
        created_at="2026-01-02T00:00:00Z",
        overwrite=False,
        requested_paths=None,
        summary=summary,
        entries=[entry],
    )


def _listing(directory: Path) -> list[str]:
    return sorted(os.listdir(directory)) if directory.exists() else []


def _boom(*_args, **_kwargs):
    raise OSError("synthetic rename failure")


# -- atomic write (12.4) -----------------------------------------------------


def test_write_then_read_round_trips_through_the_store(reliquary_home):
    m = _io_manifest("20260101T000000000000001Z-aaaaaaaa")
    path = manifest.write(m)
    assert path == store.manifests_dir() / f"{m.event_id}.json"
    assert manifest.read(m.event_id) == m


def test_interrupted_write_leaves_no_partial_manifest(reliquary_home, monkeypatch):
    m = _io_manifest("20260101T000000000000002Z-bbbbbbbb")
    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", _boom)
        with pytest.raises(OSError):
            manifest.write(m)

    directory = store.manifests_dir()
    assert _listing(directory) == []  # no final file and no leftover temp file
    with pytest.raises(manifest.ManifestNotFoundError):
        manifest.read(m.event_id)
    assert list(manifest.read_all()) == []


def test_interrupted_write_leaves_the_old_manifest_intact(reliquary_home, monkeypatch):
    old = _io_manifest("20260101T000000000000003Z-cccccccc")
    path = manifest.write(old)
    before = path.read_bytes()

    newer = _io_manifest(old.event_id, status=Status.NOT_PROTECTED)
    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", _boom)
        with pytest.raises(OSError):
            manifest.write(newer)

    assert path.read_bytes() == before
    assert _listing(path.parent) == [path.name]
    assert manifest.read(old.event_id) == old


def test_write_refuses_a_status_without_its_reasons_and_writes_nothing(reliquary_home):
    m = _io_manifest("20260101T000000000000004Z-dddddddd", status=Status.PARTIAL)
    m.status_reasons = []
    with pytest.raises(ValueError):
        manifest.write(m)
    assert _listing(store.manifests_dir()) == []


def test_manifest_file_is_mode_0600_and_directory_0700(reliquary_home):
    path = manifest.write(_io_manifest("20260101T000000000000005Z-eeeeeeee"))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(store.store_root().stat().st_mode) == 0o700


def test_rewrite_keeps_mode_0600(reliquary_home):
    m = _io_manifest("20260101T000000000000006Z-ffffffff")
    manifest.write(m)
    path = manifest.write(m)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


# -- append_restore_record (19.11) -------------------------------------------


def test_append_restore_record_adds_one_record_and_keeps_the_rest(reliquary_home):
    m = _io_manifest("20260101T000000000000010Z-aaaaaaaa")
    manifest.write(m)
    assert manifest.append_restore_record(m.event_id, _io_record("r1")) is True
    assert manifest.append_restore_record(m.event_id, _io_record("r2")) is True

    after = manifest.read(m.event_id)
    assert [r.restore_id for r in after.restore_records] == ["r1", "r2"]
    after.restore_records = []
    assert after == m  # captured files, skipped files and everything else unchanged


def test_append_restore_record_returns_false_when_the_write_fails(reliquary_home, monkeypatch):
    m = _io_manifest("20260101T000000000000011Z-bbbbbbbb")
    path = manifest.write(m)
    before = path.read_bytes()

    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", _boom)
        assert manifest.append_restore_record(m.event_id, _io_record()) is False

    assert path.read_bytes() == before
    assert _listing(path.parent) == [path.name]
    assert manifest.read(m.event_id).restore_records == []


def test_append_restore_record_returns_false_for_unknown_and_invalid_ids(reliquary_home):
    assert manifest.append_restore_record("20260101T000000000000012Z-cccccccc", _io_record()) is False
    assert manifest.append_restore_record("../escape", _io_record()) is False
    assert _listing(store.manifests_dir()) == []


def test_append_restore_record_returns_false_for_an_unparsable_manifest(reliquary_home):
    store.ensure_manifests_dir()
    bad = store.manifests_dir() / "20260101T000000000000013Z-dddddddd.json"
    bad.write_text("{not json", encoding="utf-8")
    assert manifest.append_restore_record("20260101T000000000000013Z-dddddddd", _io_record()) is False
    assert bad.read_text(encoding="utf-8") == "{not json"


# -- list_graves (22.1) ------------------------------------------------------


def test_list_graves_orders_by_creation_time_newest_first(reliquary_home):
    # Event ids sort in the opposite order to created_at, so only created_at can explain the result.
    manifest.write(_io_manifest("20260101T000000000000030Z-aaaaaaaa", created_at="2026-03-01T00:00:00Z"))
    manifest.write(_io_manifest("20260101T000000000000031Z-bbbbbbbb", created_at="2026-01-01T00:00:00Z"))
    manifest.write(_io_manifest("20260101T000000000000032Z-cccccccc", created_at="2026-02-01T00:00:00Z"))
    got = [g.created_at for g in manifest.list_graves()]
    assert got == ["2026-03-01T00:00:00Z", "2026-02-01T00:00:00Z", "2026-01-01T00:00:00Z"]


def test_list_graves_breaks_creation_time_ties_by_event_id_newest_first(reliquary_home):
    ids = [f"20260101T0000000000000{n}Z-aaaaaaaa" for n in (40, 41, 42)]
    for event_id in ids:
        manifest.write(_io_manifest(event_id, created_at="2026-01-01T00:00:00Z"))
    assert [g.event_id for g in manifest.list_graves()] == sorted(ids, reverse=True)


def test_list_graves_limit_keeps_the_newest(reliquary_home):
    for day in range(1, 6):
        manifest.write(
            _io_manifest(f"2026010{day}T000000000000000Z-aaaaaaaa", created_at=f"2026-01-0{day}T00:00:00Z")
        )
    newest_two = [g.created_at for g in manifest.list_graves(limit=2)]
    assert newest_two == ["2026-01-05T00:00:00Z", "2026-01-04T00:00:00Z"]
    assert manifest.list_graves(limit=0) == []
    assert len(manifest.list_graves(limit=None)) == 5
    assert len(manifest.list_graves(limit=99)) == 5


def test_list_graves_default_limit_is_50(reliquary_home):
    assert manifest.DEFAULT_LIST_LIMIT == 50
    for n in range(55):
        manifest.write(_io_manifest(f"20260101T0000000000{n:05d}Z-aaaaaaaa", created_at=f"2026-01-01T00:{n // 60:02d}:{n % 60:02d}Z"))
    assert len(manifest.list_graves()) == 50
    assert len(manifest.list_graves(limit=None)) == 55


@pytest.mark.parametrize("bad_limit", [-1, True, False, "3", 1.5])
def test_list_graves_rejects_a_bad_limit(reliquary_home, bad_limit):
    with pytest.raises(ValueError):
        manifest.list_graves(limit=bad_limit)


def test_list_graves_status_filter_returns_exactly_that_status(reliquary_home):
    for n, status in enumerate(Status):
        manifest.write(_io_manifest(f"20260101T00000000000005{n}Z-aaaaaaaa", status=status))
        manifest.write(_io_manifest(f"20260101T00000000000006{n}Z-bbbbbbbb", status=status))
    for status in Status:
        by_enum = manifest.list_graves(status=status)
        by_text = manifest.list_graves(status=status.value)
        assert len(by_enum) == 2
        assert {g.status for g in by_enum} == {status}
        assert [g.event_id for g in by_enum] == [g.event_id for g in by_text]
    assert len(manifest.list_graves()) == 8


def test_list_graves_status_filter_applies_before_the_limit(reliquary_home):
    manifest.write(_io_manifest("20260101T000000000000070Z-aaaaaaaa", created_at="2026-01-01T00:00:00Z", status=Status.PARTIAL))
    for n in range(3):
        manifest.write(
            _io_manifest(f"20260101T00000000000008{n}Z-bbbbbbbb", created_at=f"2026-02-0{n + 1}T00:00:00Z")
        )
    got = manifest.list_graves(status=Status.PARTIAL, limit=1)
    assert [g.status for g in got] == [Status.PARTIAL]


@pytest.mark.parametrize("bad_status", ["protected", "BOGUS", "", 3])
def test_list_graves_unknown_status_raises_value_error_naming_accepted_values(reliquary_home, bad_status):
    with pytest.raises(ValueError) as caught:
        manifest.list_graves(status=bad_status)
    for status in Status:
        assert status.value in str(caught.value)


def test_list_graves_filters_by_workspace_and_none_means_all(reliquary_home, tmp_path):
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()
    link = tmp_path / "ws_a_link"
    link.symlink_to(ws_a, target_is_directory=True)
    manifest.write(_io_manifest("20260101T000000000000090Z-aaaaaaaa", workspace=str(ws_a)))
    manifest.write(_io_manifest("20260101T000000000000091Z-bbbbbbbb", workspace=str(ws_b)))

    assert [g.workspace for g in manifest.list_graves(str(ws_a))] == [str(ws_a)]
    assert [g.workspace for g in manifest.list_graves(str(link))] == [str(ws_a)]  # symlinks resolve
    assert len(manifest.list_graves(None)) == 2


def test_list_graves_on_an_empty_store_is_empty_and_creates_nothing(reliquary_home):
    assert manifest.list_graves() == []
    assert manifest.list_graves_and_errors() == ([], [])
    assert not reliquary_home.exists()


def test_list_graves_and_errors_reports_bad_files_without_counting_them_in_the_limit(reliquary_home):
    manifest.write(_io_manifest("20260101T000000000000100Z-aaaaaaaa"))
    bad = store.manifests_dir() / "20260101T000000000000101Z-bbbbbbbb.json"
    bad.write_text("{not json", encoding="utf-8")
    (store.manifests_dir() / ".hidden.tmp-1-1").write_text("partial", encoding="utf-8")

    graves, errors = manifest.list_graves_and_errors(limit=1, status=Status.PROTECTED)
    assert len(graves) == 1
    assert [e.path for e in errors] == [str(bad)]  # reported whatever the filters; temp file ignored
    assert manifest.list_graves(limit=1) == graves


# -- event ids and lookups ---------------------------------------------------


@pytest.mark.parametrize(
    "bad_id",
    ["", ".", "..", "../escape", "a/b", "a\\b", ".hidden", "-lead", "_lead", "a b", "a\x00b", "x" * 201, "caf\u00e9"],
)
def test_invalid_event_ids_are_rejected_before_a_path_is_built(reliquary_home, bad_id):
    assert manifest.is_valid_event_id(bad_id) is False
    with pytest.raises(manifest.ManifestNotFoundError):
        manifest.manifest_path(bad_id)
    with pytest.raises(manifest.ManifestNotFoundError):
        manifest.read(bad_id)
    assert not reliquary_home.exists()


@pytest.mark.parametrize("not_a_string", [None, 7, b"abc", ["a"]])
def test_non_string_event_ids_are_invalid(reliquary_home, not_a_string):
    assert manifest.is_valid_event_id(not_a_string) is False
    with pytest.raises(manifest.ManifestNotFoundError):
        manifest.read(not_a_string)


def test_write_rejects_an_unusable_event_id_and_creates_nothing(reliquary_home):
    m = _io_manifest("20260101T000000000000110Z-aaaaaaaa")
    m.event_id = "../escape"
    with pytest.raises(ValueError):
        manifest.write(m)
    assert not reliquary_home.exists()


def test_read_never_reads_outside_the_manifests_directory(reliquary_home):
    manifest.write(_io_manifest("20260101T000000000000111Z-aaaaaaaa"))
    outside = store.store_root() / "secret.json"
    outside.write_text(to_json(_io_manifest("secret")), encoding="utf-8")
    with pytest.raises(manifest.ManifestNotFoundError):
        manifest.read("../secret")


def test_read_of_a_missing_id_raises_not_found_naming_the_id(reliquary_home):
    manifest.write(_io_manifest("20260101T000000000000112Z-aaaaaaaa"))
    missing = "20260101T000000000000113Z-zzzzzzzz"
    with pytest.raises(manifest.ManifestNotFoundError) as caught:
        manifest.read(missing)
    assert caught.value.event_id == missing
    assert missing in str(caught.value)
    assert isinstance(caught.value, LookupError)


def test_read_with_a_file_name_that_holds_another_event_id_is_rejected(reliquary_home):
    store.ensure_manifests_dir()
    file_id = "20260101T000000000000114Z-aaaaaaaa"
    inner_id = "20260101T000000000000115Z-bbbbbbbb"
    path = store.manifests_dir() / f"{file_id}.json"
    path.write_text(to_json(_io_manifest(inner_id)), encoding="utf-8")

    with pytest.raises(manifest.ManifestParseError) as caught:
        manifest.read(file_id)
    assert caught.value.path == str(path)
    assert "event_id" in caught.value.reason
    assert str(path) in str(caught.value)

    items = list(manifest.read_all())
    assert len(items) == 1
    assert isinstance(items[0], manifest.ManifestParseError)
    assert items[0].path == str(path)
    assert manifest.list_graves() == []


def test_read_of_a_corrupt_manifest_names_the_file_path(reliquary_home):
    store.ensure_manifests_dir()
    event_id = "20260101T000000000000116Z-aaaaaaaa"
    path = store.manifests_dir() / f"{event_id}.json"
    path.write_bytes(b"\xff\xfe not utf-8")
    with pytest.raises(manifest.ManifestParseError) as caught:
        manifest.read(event_id)
    assert caught.value.path == str(path)


def test_new_event_ids_are_valid_names(reliquary_home):
    assert all(manifest.is_valid_event_id(manifest.new_event_id()) for _ in range(20))


# -- workspace_for and git_root_for ------------------------------------------


def test_workspace_for_a_git_repo_is_the_git_root_from_any_subdirectory(git_repo):
    git_repo.commit_files({"src/pkg/mod.txt": "synthetic"})
    root = os.path.realpath(git_repo.path)
    nested = git_repo.path / "src" / "pkg"
    assert os.path.realpath(manifest.workspace_for(str(git_repo.path))) == root
    assert os.path.realpath(manifest.workspace_for(str(nested))) == root
    assert os.path.realpath(manifest.git_root_for(str(nested))) == root


def test_workspace_for_a_plain_directory_is_the_directory_itself(
    tmp_path, reliquary_home, monkeypatch
):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plain = tmp_path / "plain"
    plain.mkdir()
    assert manifest.git_root_for(str(plain)) is None
    assert manifest.workspace_for(str(plain)) == str(plain)


def test_git_root_for_a_missing_or_non_string_directory_is_none(tmp_path, reliquary_home):
    assert manifest.git_root_for(str(tmp_path / "does_not_exist")) is None
    assert manifest.git_root_for(None) is None  # type: ignore[arg-type]


def test_git_root_for_a_timeout_raises_git_probe_error(tmp_path, monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=kwargs.get("timeout", 0))

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(manifest.GitProbeError):
        manifest.git_root_for(str(tmp_path))


@pytest.mark.parametrize("timeout", [0, 0.0, -1])
def test_git_root_for_a_spent_budget_raises_before_running_git(tmp_path, monkeypatch, timeout):
    def forbidden(*args, **kwargs):
        raise AssertionError("git must not run when the time budget is spent")

    monkeypatch.setattr(subprocess, "run", forbidden)
    with pytest.raises(manifest.GitProbeError):
        manifest.git_root_for(str(tmp_path), timeout)


def test_git_root_for_passes_its_timeout_to_the_subprocess(tmp_path, monkeypatch):
    seen = {}

    def fake(*args, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(args[0], 128, stdout=b"")

    monkeypatch.setattr(subprocess, "run", fake)
    assert manifest.git_root_for(str(tmp_path), 0.25) is None
    assert seen["timeout"] == 0.25


def test_git_root_for_with_git_missing_raises_git_probe_error(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "no_such_bin"))
    with pytest.raises(manifest.GitProbeError):
        manifest.git_root_for(str(tmp_path))


def test_workspace_for_falls_back_to_the_directory_when_git_cannot_answer(tmp_path, monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=1)

    monkeypatch.setattr(subprocess, "run", slow)
    assert manifest.workspace_for(str(tmp_path)) == str(tmp_path)
