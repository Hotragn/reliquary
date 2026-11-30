"""Tests for reliquary.restore (the only restore logic).

Layout of this module:

- Helpers: ``grave_env`` builds an isolated Store plus Workspace in a fresh temp
  directory and points RELIQUARY_HOME at it. It is a plain context manager, not a
  function-scoped pytest fixture, so Hypothesis tests (tasks 7.5 to 7.18) can call
  it inside an ``@given`` body without tripping the function-scoped fixture
  health check. ``make_grave`` writes blobs and a Manifest directly with
  ``store.write_blob`` and ``manifest.write``, so these tests never depend on the
  hook. The ``env`` fixture is a thin wrapper for ordinary example tests.
- Unit tests for restore edge cases (task 7.4).

All data is synthetic. Nothing here touches the real ~/.reliquary.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from reliquary import manifest, restore, store
from reliquary.manifest import (
    CapturedFile,
    Outcome,
    OutcomeReason,
    ReasonCode,
    SkippedFile,
    Status,
    StatusReason,
)

TMP_PREFIX = ".reliquary-restore-"
DEFAULT_MTIME = "2001-02-03T04:05:06Z"
DEFAULT_MTIME_EPOCH = 981173106.0


# ---------------------------------------------------------------------------
# Helpers (reusable by later restore tasks)
# ---------------------------------------------------------------------------


@dataclass
class Env:
    """An isolated Store and Workspace under one temp directory."""

    base: Path
    home: Path
    workspace: Path


@contextmanager
def grave_env():
    """Yield an ``Env`` with RELIQUARY_HOME set to a fresh temp Store.

    Safe inside Hypothesis tests: every call makes a new temp directory and
    restores the previous environment on exit. The Workspace directory exists
    and is empty. Paths are resolved so symlinked temp roots do not matter.
    """
    previous = os.environ.get(store.ENV_HOME)
    with tempfile.TemporaryDirectory(prefix="rq-restore-") as raw:
        base = Path(os.path.realpath(raw))
        home = base / "home"
        workspace = base / "ws"
        workspace.mkdir()
        os.environ[store.ENV_HOME] = str(home)
        try:
            yield Env(base=base, home=home, workspace=workspace)
        finally:
            if previous is None:
                os.environ.pop(store.ENV_HOME, None)
            else:
                os.environ[store.ENV_HOME] = previous


@dataclass
class Grave:
    """A Manifest written to the Store plus the content it captured."""

    event_id: str
    workspace: Path
    contents: dict[str, bytes] = field(default_factory=dict)  # relative path to captured bytes

    def digest(self, rel: str) -> str:
        return hashlib.sha256(self.contents[rel]).hexdigest()

    def manifest(self) -> manifest.Manifest:
        return manifest.read(self.event_id)


def make_grave(
    env: Env,
    files: dict[str, bytes],
    *,
    skipped: dict[str, ReasonCode] | None = None,
    mode: int = 0o644,
    mtime: str = DEFAULT_MTIME,
    status: Status | None = None,
) -> Grave:
    """Write blobs and a Manifest for ``files`` and return a ``Grave``.

    The files are recorded as captured but are not written into the Workspace,
    which models the state after a destructive command ran. Use ``put`` to put a
    file at a target path. Skipped files get Status PARTIAL with a reason.
    """
    captured = []
    for rel, data in files.items():
        digest = store.write_blob(data)
        captured.append(CapturedFile(path=rel, digest=digest, size=len(data), mode=mode, mtime=mtime))
    skipped_files = [SkippedFile(path=p, reason_code=code) for p, code in (skipped or {}).items()]
    if status is None:
        status = Status.PARTIAL if skipped_files else Status.PROTECTED
    reasons = []
    if status == Status.PARTIAL:
        reasons = [StatusReason(code="skipped", message="synthetic skipped files")]
    event_id = manifest.new_event_id()
    manifest.write(
        manifest.Manifest(
            event_id=event_id,
            created_at="2026-01-02T03:04:05.000Z",
            command="rm -rf synthetic",
            workspace=str(env.workspace),
            status=status,
            pattern_ids=["rm"],
            status_reasons=reasons,
            candidates=[*files, *(skipped or {})],
            captured_files=captured,
            skipped_files=skipped_files,
        )
    )
    return Grave(event_id=event_id, workspace=env.workspace, contents=dict(files))


def put(env: Env, rel: str, data: bytes) -> Path:
    """Write a synthetic file into the Workspace and return its path."""
    path = env.workspace / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def blob_files() -> list[str]:
    """Sorted list of every blob file path in the Store (empty when none)."""
    root = store.blobs_dir()
    if not root.exists():
        return []
    return sorted(str(p) for p in root.rglob("*") if p.is_file())


def restore_temp_files(directory: Path) -> list[str]:
    """Names of restore temp files left in a directory."""
    return sorted(p.name for p in directory.iterdir() if p.name.startswith(TMP_PREFIX))


def entry_for(result: restore.RestoreResult, rel: str):
    matches = [e for e in result.entries if e.path == rel]
    assert len(matches) == 1
    return matches[0]


@pytest.fixture
def env():
    """Example-test wrapper around ``grave_env``. Not for use inside @given tests."""
    with grave_env() as e:
        yield e


# ---------------------------------------------------------------------------
# Helper sanity
# ---------------------------------------------------------------------------


def test_plain_restore_round_trip_uses_helpers(env):
    grave = make_grave(env, {"dir/a.txt": b"alpha bytes", "b.bin": b""})
    result = restore.restore(grave.event_id)

    assert result.recorded is True
    assert result.all_selected_verified is True
    assert (env.workspace / "dir" / "a.txt").read_bytes() == b"alpha bytes"
    assert (env.workspace / "b.bin").read_bytes() == b""
    assert all(e.verified is True for e in result.entries)
    assert len(grave.manifest().restore_records) == 1


# ---------------------------------------------------------------------------
# Overwrite preview prediction (Requirement 15.5)
# ---------------------------------------------------------------------------


def test_overwrite_preview_predicts_displace_and_replace_without_writing(env):
    grave = make_grave(env, {"a.txt": b"old captured bytes"})
    target = put(env, "a.txt", b"current bytes")
    blobs_before = blob_files()

    result = restore.preview(grave.event_id, overwrite=True)

    entry = entry_for(result, "a.txt")
    assert result.is_preview is True
    assert entry.outcome == Outcome.RESTORED_VERIFIED
    assert entry.outcome_reason is None
    assert entry.verified is None
    assert entry.displaced_blob is None
    assert result.would_displace == ["a.txt"]
    assert result.to_dict()["would_displace"] == ["a.txt"]
    # A preview changes nothing: file, blobs and Manifest records.
    assert target.read_bytes() == b"current bytes"
    assert blob_files() == blobs_before
    assert grave.manifest().restore_records == []


def test_preview_without_overwrite_refuses_existing_file(env):
    grave = make_grave(env, {"a.txt": b"old captured bytes"})
    put(env, "a.txt", b"current bytes")

    result = restore.preview(grave.event_id, overwrite=False)

    entry = entry_for(result, "a.txt")
    assert entry.outcome == Outcome.REFUSED_EXISTS
    assert entry.outcome_reason == OutcomeReason.TARGET_EXISTS
    assert result.would_displace == []


def test_overwrite_preview_still_refuses_symlink_target(env):
    grave = make_grave(env, {"a.txt": b"old captured bytes"})
    other = put(env, "elsewhere.txt", b"other bytes")
    os.symlink(other, env.workspace / "a.txt")

    result = restore.preview(grave.event_id, overwrite=True)

    entry = entry_for(result, "a.txt")
    assert entry.outcome == Outcome.REFUSED_EXISTS
    assert entry.outcome_reason == OutcomeReason.TARGET_IS_SYMLINK
    assert result.would_displace == []


def test_real_overwrite_matches_preview_and_keeps_displaced_bytes(env):
    grave = make_grave(env, {"a.txt": b"old captured bytes"})
    target = put(env, "a.txt", b"current bytes")

    predicted = restore.preview(grave.event_id, overwrite=True)
    actual = restore.restore(grave.event_id, overwrite=True)

    assert entry_for(actual, "a.txt").outcome == entry_for(predicted, "a.txt").outcome
    entry = entry_for(actual, "a.txt")
    assert entry.verified is True
    assert target.read_bytes() == b"old captured bytes"
    assert entry.displaced_blob == hashlib.sha256(b"current bytes").hexdigest()
    assert store.read_blob(entry.displaced_blob) == b"current bytes"


# ---------------------------------------------------------------------------
# Forced write failure (Requirement 19.7)
# ---------------------------------------------------------------------------


def test_temp_write_failure_is_recorded_and_cleaned_up(env, monkeypatch):
    grave = make_grave(env, {"a.txt": b"alpha bytes"})

    def disk_full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", disk_full)
    result = restore.restore(grave.event_id)

    entry = entry_for(result, "a.txt")
    assert entry.outcome == Outcome.FAILED
    assert entry.outcome_reason == OutcomeReason.WRITE_FAILED
    assert entry.verified is False
    assert entry.error_class == "OSError"
    assert entry.leftover_temp_path is None
    assert not (env.workspace / "a.txt").exists()
    assert restore_temp_files(env.workspace) == []
    assert result.all_selected_verified is False
    assert result.recorded is True


def test_placement_failure_leaves_target_unchanged_and_other_files_restore(env, monkeypatch):
    grave = make_grave(env, {"a.txt": b"alpha bytes", "b.txt": b"beta bytes"})
    real_place = restore._place_exclusive

    def flaky_place(tmp, target, data, expected, captured):
        if captured.path == "a.txt":
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_place(tmp, target, data, expected, captured)

    monkeypatch.setattr(restore, "_place_exclusive", flaky_place)
    result = restore.restore(grave.event_id)

    failed = entry_for(result, "a.txt")
    assert failed.outcome == Outcome.FAILED
    assert failed.outcome_reason == OutcomeReason.WRITE_FAILED
    assert failed.verified is False
    assert failed.error_class == "PermissionError"
    assert not (env.workspace / "a.txt").exists()
    assert restore_temp_files(env.workspace) == []

    ok = entry_for(result, "b.txt")
    assert ok.outcome == Outcome.RESTORED_VERIFIED
    assert (env.workspace / "b.txt").read_bytes() == b"beta bytes"

    # The failure is written to the Manifest like any other result.
    recorded = grave.manifest().restore_records[0]
    recorded_entry = {e.path: e for e in recorded.entries}["a.txt"]
    assert recorded_entry.outcome == Outcome.FAILED
    assert recorded_entry.error_class == "PermissionError"


# ---------------------------------------------------------------------------
# Target appears between the check and the placement (Requirement 19.8)
# ---------------------------------------------------------------------------


def test_target_appearing_before_placement_is_refused_not_clobbered(env, monkeypatch):
    grave = make_grave(env, {"a.txt": b"alpha bytes"})
    real_place = restore._place_exclusive
    racing_bytes = b"bytes written by someone else"

    def racing_place(tmp, target, data, expected, captured):
        target.write_bytes(racing_bytes)  # appears after planning and the existence check
        return real_place(tmp, target, data, expected, captured)

    monkeypatch.setattr(restore, "_place_exclusive", racing_place)
    result = restore.restore(grave.event_id)

    entry = entry_for(result, "a.txt")
    assert entry.outcome == Outcome.REFUSED_EXISTS
    assert entry.outcome_reason == OutcomeReason.TARGET_EXISTS
    assert entry.verified is False
    assert (env.workspace / "a.txt").read_bytes() == racing_bytes
    assert restore_temp_files(env.workspace) == []
    assert result.all_selected_verified is False


# ---------------------------------------------------------------------------
# Failed Manifest update gives recorded false (Requirement 19.11)
# ---------------------------------------------------------------------------


def test_failed_manifest_update_sets_recorded_false_and_restore_stands(env, monkeypatch):
    grave = make_grave(env, {"a.txt": b"alpha bytes"})

    def broken_write(m):
        raise OSError(errno.EROFS, "Read-only file system")

    monkeypatch.setattr(manifest, "write", broken_write)
    result = restore.restore(grave.event_id)

    assert result.recorded is False
    assert result.message == restore.RECORD_FAILED_MESSAGE
    assert result.to_dict()["recorded"] is False
    assert result.to_dict()["message"] == restore.RECORD_FAILED_MESSAGE
    # The restore itself worked and says so.
    assert entry_for(result, "a.txt").outcome == Outcome.RESTORED_VERIFIED
    assert (env.workspace / "a.txt").read_bytes() == b"alpha bytes"
    monkeypatch.undo()
    # Nothing was recorded, and the Manifest is intact and readable.
    assert grave.manifest().restore_records == []
    manifests = sorted(os.listdir(store.manifests_dir()))
    assert manifests == [grave.event_id + ".json"]


def test_preview_and_successful_restore_report_recorded_true(env):
    grave = make_grave(env, {"a.txt": b"alpha bytes"})

    assert restore.preview(grave.event_id).recorded is True
    result = restore.restore(grave.event_id)

    assert result.recorded is True
    assert result.message is None
    assert len(grave.manifest().restore_records) == 1


# ---------------------------------------------------------------------------
# Best-effort mode and mtime are not verified (Requirement 19.13)
# ---------------------------------------------------------------------------


def test_recorded_mode_and_mtime_are_applied_when_possible(env):
    grave = make_grave(env, {"a.txt": b"alpha bytes"}, mode=0o640, mtime=DEFAULT_MTIME)

    result = restore.restore(grave.event_id)

    st = os.stat(env.workspace / "a.txt")
    assert stat.S_IMODE(st.st_mode) == 0o640
    assert st.st_mtime == DEFAULT_MTIME_EPOCH
    assert entry_for(result, "a.txt").verified is True


def test_metadata_failure_does_not_change_the_verified_result(env, monkeypatch):
    grave = make_grave(env, {"a.txt": b"alpha bytes"}, mode=0o640, mtime=DEFAULT_MTIME)

    def refuse(*args, **kwargs):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "chmod", refuse)
    monkeypatch.setattr(os, "utime", refuse)
    result = restore.restore(grave.event_id)

    entry = entry_for(result, "a.txt")
    assert entry.outcome == Outcome.RESTORED_VERIFIED
    assert entry.verified is True
    assert entry.error_class is None
    assert (env.workspace / "a.txt").read_bytes() == b"alpha bytes"
    monkeypatch.undo()
    # The recorded metadata was not applied, and the result says nothing about it.
    st = os.stat(env.workspace / "a.txt")
    assert stat.S_IMODE(st.st_mode) != 0o640
    assert st.st_mtime != DEFAULT_MTIME_EPOCH


def test_unparsable_recorded_mtime_is_ignored(env):
    grave = make_grave(env, {"a.txt": b"alpha bytes"}, mtime="not a timestamp")

    result = restore.restore(grave.event_id)

    assert entry_for(result, "a.txt").outcome == Outcome.RESTORED_VERIFIED
    assert (env.workspace / "a.txt").read_bytes() == b"alpha bytes"


def test_every_result_says_verification_covers_bytes_only(env):
    grave = make_grave(env, {"a.txt": b"alpha bytes"})

    for result in (restore.preview(grave.event_id), restore.restore(grave.event_id)):
        assert "bytes only" in result.verification_scope_note
        assert result.to_dict()["verification_scope_note"] == result.verification_scope_note


# ---------------------------------------------------------------------------
# Temp file cannot be removed after a mismatch (Requirement 19.5)
# ---------------------------------------------------------------------------


def _corrupt_blob(digest: str) -> None:
    """Alter stored blob bytes after capture, as a damaged Store would."""
    store.blob_path(digest).write_bytes(b"damaged synthetic bytes")


def test_hash_mismatch_removes_temp_file_and_writes_nothing(env):
    grave = make_grave(env, {"a.txt": b"alpha bytes"})
    _corrupt_blob(grave.digest("a.txt"))

    result = restore.restore(grave.event_id)

    entry = entry_for(result, "a.txt")
    assert entry.outcome == Outcome.RESTORED_HASH_MISMATCH
    assert entry.outcome_reason == OutcomeReason.HASH_MISMATCH
    assert entry.verified is False
    assert entry.leftover_temp_path is None
    assert not (env.workspace / "a.txt").exists()
    assert restore_temp_files(env.workspace) == []


def test_unremovable_temp_file_keeps_mismatch_and_records_leftover_path(env, monkeypatch):
    grave = make_grave(env, {"a.txt": b"alpha bytes"})
    _corrupt_blob(grave.digest("a.txt"))
    real_unlink = os.unlink

    def stubborn_unlink(path, *args, **kwargs):
        if os.path.basename(os.fspath(path)).startswith(TMP_PREFIX):
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", stubborn_unlink)
    result = restore.restore(grave.event_id)
    monkeypatch.undo()

    entry = entry_for(result, "a.txt")
    assert entry.outcome == Outcome.RESTORED_HASH_MISMATCH
    assert entry.outcome_reason == OutcomeReason.HASH_MISMATCH
    assert entry.verified is False
    # The leftover path is named, lies next to the target, and really exists.
    assert entry.leftover_temp_path is not None
    leftover = Path(entry.leftover_temp_path)
    assert leftover.parent == env.workspace
    assert leftover.name.startswith(TMP_PREFIX)
    assert leftover.exists()
    assert not (env.workspace / "a.txt").exists()
    # The same path survives serialization and the Manifest round trip.
    assert result.to_dict()["entries"][0]["leftover_temp_path"] == entry.leftover_temp_path
    recorded = grave.manifest().restore_records[0]
    assert recorded.entries[0].leftover_temp_path == entry.leftover_temp_path
    assert recorded.entries[0].outcome == Outcome.RESTORED_HASH_MISMATCH


# ---------------------------------------------------------------------------
# Failed Displaced_Blob capture (Requirement 17.3)
# ---------------------------------------------------------------------------


def test_failed_displaced_capture_leaves_existing_file_unchanged(env, monkeypatch):
    grave = make_grave(env, {"a.txt": b"old captured bytes"})
    target = put(env, "a.txt", b"current bytes")

    def full_store(data):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(store, "write_blob", full_store)
    result = restore.restore(grave.event_id, overwrite=True)
    monkeypatch.undo()

    entry = entry_for(result, "a.txt")
    assert entry.outcome == Outcome.FAILED
    assert entry.outcome_reason == OutcomeReason.OVERWRITE_CAPTURE_FAILED
    assert entry.verified is False
    assert entry.error_class == "PermissionError"
    assert entry.displaced_blob is None
    assert target.read_bytes() == b"current bytes"
    assert restore_temp_files(env.workspace) == []
    assert hashlib.sha256(b"current bytes").hexdigest() not in {
        Path(p).name for p in blob_files()
    }
    # The failure is recorded in the Manifest.
    recorded = grave.manifest().restore_records[0]
    assert recorded.entries[0].outcome_reason == OutcomeReason.OVERWRITE_CAPTURE_FAILED
    assert recorded.overwrite is True


# ---------------------------------------------------------------------------
# Property 35: Snapshot and restore round trip (task 7.5)
# ---------------------------------------------------------------------------

from hypothesis import given, settings  # noqa: E402

from strategies import file_sets  # noqa: E402


# Feature: reliquary-core, Property 35: Snapshot and restore round trip
@settings(max_examples=150, deadline=None)
@given(files=file_sets(max_files=8))
def test_property_35_snapshot_and_restore_round_trip(files):
    """**Validates: Requirements 16.5, 19.1, 19.2**

    Capture a synthetic file set, leave the Workspace without those files, restore,
    and check every file is back byte-identical and verified, with missing parent
    directories created inside the Workspace and the result written back.
    """
    with grave_env() as env:
        grave = make_grave(env, files)
        # The originals are gone: nothing exists in the Workspace.
        assert list(env.workspace.iterdir()) == []

        result = restore.restore(grave.event_id)

        # One entry per captured file, all verified.
        assert sorted(e.path for e in result.entries) == sorted(files)
        for entry in result.entries:
            assert entry.outcome == Outcome.RESTORED_VERIFIED
            assert entry.outcome_reason is None
            assert entry.verified is True
        assert result.all_selected_verified is True
        assert result.recorded is True
        assert result.summary[Outcome.RESTORED_VERIFIED.value] == len(files)

        workspace_root = env.workspace.resolve()
        recorded_digests = {c.path: c.digest for c in grave.manifest().captured_files}
        for rel, data in files.items():
            target = env.workspace / rel
            assert target.is_file() and not target.is_symlink()
            # Parent directories were created inside the Workspace.
            assert target.resolve().is_relative_to(workspace_root)
            restored = target.read_bytes()
            assert restored == data
            assert hashlib.sha256(restored).hexdigest() == recorded_digests[rel]

        # Nothing but the captured files exists in the Workspace, and no temp files remain.
        on_disk = sorted(
            p.relative_to(env.workspace).as_posix()
            for p in env.workspace.rglob("*")
            if p.is_file()
        )
        assert on_disk == sorted(files)
        for directory in {env.workspace, *(p.parent for p in env.workspace.rglob("*") if p.is_file())}:
            assert restore_temp_files(directory) == []

        # The Restore_Record was written back with the same verified entries.
        records = grave.manifest().restore_records
        assert len(records) == 1
        assert records[0].overwrite is False
        assert sorted(e.path for e in records[0].entries) == sorted(files)
        assert all(
            e.outcome == Outcome.RESTORED_VERIFIED and e.verified is True
            for e in records[0].entries
        )


# ---------------------------------------------------------------------------
# Property 36: Corrupted blobs are always caught, never reported as success (task 7.6)
# ---------------------------------------------------------------------------

from hypothesis import strategies as st  # noqa: E402


def _apply_corruption(original: bytes, kind: str, noise: bytes, index: int) -> bytes:
    """Return bytes that differ from ``original`` using one corruption style."""
    if kind == "flip" and original:
        pos = index % len(original)
        altered = bytearray(original)
        altered[pos] ^= 0xFF
        damaged = bytes(altered)
    elif kind == "truncate" and original:
        damaged = original[: index % len(original)]
    elif kind == "extend":
        damaged = original + (noise or b"\x00")
    else:  # "replace", or a style that cannot apply to an empty blob
        damaged = noise
    if damaged == original:
        damaged = original + b"\x01"
    return damaged


# Feature: reliquary-core, Property 36: Corrupted blobs are always caught, never reported as success
@settings(max_examples=150, deadline=None)
@given(
    files=file_sets(max_files=6),
    data=st.data(),
)
def test_property_36_corrupted_blobs_are_caught_never_success(files, data):
    """**Validates: Requirements 19.3, 19.9**

    Alter the stored bytes of some blobs after capture (flip, truncate, extend or
    replace). Every file backed by an altered blob must be recorded as
    ``restored_hash_mismatch`` with ``verified`` false, leave no bytes at the target
    (and leave a pre-existing target file unchanged), and leave no temp file.
    Files backed by intact blobs in the same grave still restore verified, and the
    result never claims the whole selection was verified.
    """
    with grave_env() as env:
        grave = make_grave(env, files)

        # Files with identical bytes share one blob, so corrupt by digest.
        digests = sorted({grave.digest(rel) for rel in files})
        corrupt_digests = set(
            data.draw(st.lists(st.sampled_from(digests), min_size=1, unique=True), label="corrupt")
        )
        corrupted_bytes: dict[str, bytes] = {}
        for digest in sorted(corrupt_digests):
            original = next(files[r] for r in files if grave.digest(r) == digest)
            kind = data.draw(st.sampled_from(["flip", "truncate", "extend", "replace"]))
            noise = data.draw(st.binary(max_size=64))
            index = data.draw(st.integers(min_value=0, max_value=1_000_000))
            damaged = _apply_corruption(original, kind, noise, index)
            assert damaged != original
            store.blob_path(digest).write_bytes(damaged)
            corrupted_bytes[digest] = damaged

        bad = {rel for rel in files if grave.digest(rel) in corrupt_digests}
        good = set(files) - bad

        # Some corrupted targets already hold a file, restored with overwrite on.
        overwrite = data.draw(st.booleans(), label="overwrite")
        existing: dict[str, bytes] = {}
        if overwrite:
            for rel in sorted(bad):
                if data.draw(st.booleans(), label=f"existing:{rel}"):
                    existing[rel] = b"current synthetic bytes for " + rel.encode("utf-8")
                    put(env, rel, existing[rel])

        result = restore.restore(grave.event_id, overwrite=overwrite)

        by_path = {e.path: e for e in result.entries}
        assert sorted(by_path) == sorted(files)

        for rel in bad:
            entry = by_path[rel]
            assert entry.outcome == Outcome.RESTORED_HASH_MISMATCH
            assert entry.outcome_reason == OutcomeReason.HASH_MISMATCH
            assert entry.verified is False
            assert entry.leftover_temp_path is None
            target = env.workspace / rel
            if rel in existing:
                # A pre-existing file is left exactly as it was, and not displaced.
                assert target.read_bytes() == existing[rel]
                assert entry.displaced_blob is None
            else:
                # No bytes from this restore reached the target path.
                assert not target.exists() and not target.is_symlink()

        for rel in good:
            entry = by_path[rel]
            assert entry.outcome == Outcome.RESTORED_VERIFIED
            assert entry.outcome_reason is None
            assert entry.verified is True
            assert (env.workspace / rel).read_bytes() == files[rel]

        # Never reported as success overall, and the counts say so.
        assert result.all_selected_verified is False
        assert result.summary[Outcome.RESTORED_HASH_MISMATCH.value] == len(bad)
        assert result.summary[Outcome.RESTORED_VERIFIED.value] == len(good)
        assert {e.path for e in result.entries if e.verified is True} == good

        # `verified` is true only on restored_verified entries.
        for entry in result.entries:
            assert (entry.verified is True) == (entry.outcome == Outcome.RESTORED_VERIFIED)

        # The restore removed its own temp files everywhere.
        for directory in {env.workspace, *(p.parent for p in env.workspace.rglob("*"))}:
            if directory.is_dir():
                assert restore_temp_files(directory) == []

        # The damaged blobs were left alone: restore deletes nothing from the Store.
        for digest, damaged in corrupted_bytes.items():
            assert store.blob_path(digest).read_bytes() == damaged

        # The mismatch is written back to the Manifest as well.
        assert result.recorded is True
        record = grave.manifest().restore_records[-1]
        recorded = {e.path: e for e in record.entries}
        for rel in bad:
            assert recorded[rel].outcome == Outcome.RESTORED_HASH_MISMATCH
            assert recorded[rel].verified is False
        for rel in good:
            assert recorded[rel].outcome == Outcome.RESTORED_VERIFIED
            assert recorded[rel].verified is True


# ---------------------------------------------------------------------------
# Property 37: Existing targets are refused by type, overwrite changes only the
# regular-file case (task 7.7)
# ---------------------------------------------------------------------------

_TARGET_KINDS = ["file", "symlink", "dangling_symlink", "directory", "fifo"]

_EXPECTED_REFUSAL = {
    "file": OutcomeReason.TARGET_EXISTS,
    "symlink": OutcomeReason.TARGET_IS_SYMLINK,
    "dangling_symlink": OutcomeReason.TARGET_IS_SYMLINK,
    "directory": OutcomeReason.TARGET_IS_DIRECTORY,
    "fifo": OutcomeReason.TARGET_NOT_REGULAR,
}


def _make_target(env: Env, kind: str, rel: str, current: bytes) -> None:
    """Create an existing target of the given type at ``rel`` in the Workspace."""
    path = env.workspace / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "file":
        path.write_bytes(current)
    elif kind == "symlink":
        dest = env.workspace / (rel + ".linked")
        dest.write_bytes(current)
        os.symlink(dest, path)
    elif kind == "dangling_symlink":
        os.symlink(env.workspace / "no-such-destination", path)
    elif kind == "directory":
        path.mkdir()
        (path / "child.bin").write_bytes(current)
    elif kind == "fifo":
        os.mkfifo(path)
    else:  # pragma: no cover
        raise AssertionError(kind)


def _snapshot_target(env: Env, kind: str, rel: str):
    """Everything observable about a target and what it points at, without reading a FIFO."""
    path = env.workspace / rel
    st_ = os.lstat(path)
    snap = [stat.S_IFMT(st_.st_mode)]
    if kind == "file":
        snap.append(path.read_bytes())
        snap.append(st_.st_mtime_ns)
    elif kind == "symlink":
        snap.append(os.readlink(path))
        snap.append((env.workspace / (rel + ".linked")).read_bytes())
    elif kind == "dangling_symlink":
        snap.append(os.readlink(path))
    elif kind == "directory":
        snap.append(sorted(p.name for p in path.iterdir()))
        snap.append((path / "child.bin").read_bytes())
    return snap


def _grave_from_digest(env: Env, rel: str, digest: str, size: int) -> str:
    """Write a Manifest whose one Captured_File points at an existing Blob digest."""
    event_id = manifest.new_event_id()
    manifest.write(
        manifest.Manifest(
            event_id=event_id,
            created_at="2026-01-02T03:04:05.000Z",
            command="rm -rf synthetic",
            workspace=str(env.workspace),
            status=Status.PROTECTED,
            pattern_ids=["rm"],
            candidates=[rel],
            captured_files=[
                CapturedFile(path=rel, digest=digest, size=size, mode=0o644, mtime=DEFAULT_MTIME)
            ],
        )
    )
    return event_id


# Feature: reliquary-core, Property 37: Existing targets are refused by type, overwrite changes only the regular-file case
@settings(max_examples=150, deadline=None)
@given(
    kinds=st.sets(st.sampled_from(_TARGET_KINDS), min_size=1).map(sorted),
    nested=st.booleans(),
    overwrite=st.booleans(),
    captured_bytes=st.binary(max_size=64),
    current_bytes=st.binary(max_size=64),
)
def test_property_37_existing_targets_refused_by_type(
    kinds, nested, overwrite, captured_bytes, current_bytes
):
    """**Validates: Requirements 15.4, 15.5, 16.1, 16.2, 16.3, 16.4, 17.1, 17.2, 17.3, 17.4, 17.5**

    One grave holds a file for each drawn target type, and every target already
    exists as that type. Without the Overwrite_Flag every target is refused with
    the type-specific reason and left untouched. With it, only the regular-file
    target is replaced, after its bytes were captured as a Displaced_Blob, and
    the other types are refused the same way. Preview predicts the same Outcomes.
    The displaced bytes can then be restored from the Displaced_Blob.
    """
    with grave_env() as env:
        prefix = "sub/dir/" if nested else ""
        rels = {kind: f"{prefix}{kind}.bin" for kind in kinds}
        grave = make_grave(env, {rel: captured_bytes for rel in rels.values()})
        for kind, rel in rels.items():
            _make_target(env, kind, rel, current_bytes)
        before = {kind: _snapshot_target(env, kind, rel) for kind, rel in rels.items()}
        blobs_before = blob_files()

        preview = restore.preview(grave.event_id, overwrite=overwrite)

        # Preview changes nothing and records nothing.
        assert blob_files() == blobs_before
        assert grave.manifest().restore_records == []
        for kind, rel in rels.items():
            assert _snapshot_target(env, kind, rel) == before[kind]

        result = restore.restore(grave.event_id, overwrite=overwrite)

        by_path = {e.path: e for e in result.entries}
        assert sorted(by_path) == sorted(rels.values())
        replaced = [kind for kind in kinds if kind == "file" and overwrite]

        for kind, rel in rels.items():
            entry = by_path[rel]
            predicted = entry_for(preview, rel)
            # Preview and restore decide the same way (Requirements 15.4, 15.5).
            assert predicted.outcome == entry.outcome
            assert predicted.outcome_reason == entry.outcome_reason
            assert predicted.verified is None

            if kind == "file" and overwrite:
                # Only the regular-file case changes (Requirement 17.1, 17.5).
                assert entry.outcome == Outcome.RESTORED_VERIFIED
                assert entry.outcome_reason is None
                assert entry.verified is True
                assert (env.workspace / rel).read_bytes() == captured_bytes
                assert not (env.workspace / rel).is_symlink()
                # The existing bytes were captured first and the digest recorded (17.2).
                assert entry.displaced_blob == hashlib.sha256(current_bytes).hexdigest()
                assert store.read_blob(entry.displaced_blob) == current_bytes
            else:
                # Refused by type, untouched, nothing displaced (16.1 to 16.4, 17.4).
                assert entry.outcome == Outcome.REFUSED_EXISTS
                assert entry.outcome_reason == _EXPECTED_REFUSAL[kind]
                assert entry.verified is False
                assert entry.displaced_blob is None
                assert _snapshot_target(env, kind, rel) == before[kind]

        assert preview.would_displace == [rels[k] for k in replaced]
        assert result.summary[Outcome.RESTORED_VERIFIED.value] == len(replaced)
        assert result.summary[Outcome.REFUSED_EXISTS.value] == len(kinds) - len(replaced)
        assert result.all_selected_verified is (len(replaced) == len(kinds))
        for rel in rels.values():
            assert restore_temp_files((env.workspace / rel).parent) == []

        # Only a displaced regular file adds a Blob, and nothing is ever removed (17.1).
        blobs_after = blob_files()
        assert set(blobs_before) <= set(blobs_after)
        added = {Path(p).name for p in set(blobs_after) - set(blobs_before)}
        if replaced and hashlib.sha256(current_bytes).hexdigest() not in {
            Path(p).name for p in blobs_before
        }:
            assert added == {hashlib.sha256(current_bytes).hexdigest()}
        else:
            assert added == set()

        # The result is written back to the Manifest with the same decisions.
        assert result.recorded is True
        recorded = {e.path: e for e in grave.manifest().restore_records[-1].entries}
        for rel, entry in by_path.items():
            assert recorded[rel].outcome == entry.outcome
            assert recorded[rel].outcome_reason == entry.outcome_reason
            assert recorded[rel].displaced_blob == entry.displaced_blob

        # The displaced bytes can themselves be restored from their Displaced_Blob.
        if replaced:
            rel = rels["file"]
            digest = by_path[rel].displaced_blob
            assert digest is not None
            displaced_grave = _grave_from_digest(env, rel, digest, len(current_bytes))

            # Refused by default because the replacement now sits at the path.
            refused = restore.restore(displaced_grave)
            assert entry_for(refused, rel).outcome == Outcome.REFUSED_EXISTS
            assert (env.workspace / rel).read_bytes() == captured_bytes

            # With the Overwrite_Flag the original current bytes come back, verified.
            back = restore.restore(displaced_grave, overwrite=True)
            entry = entry_for(back, rel)
            assert entry.outcome == Outcome.RESTORED_VERIFIED
            assert entry.verified is True
            assert (env.workspace / rel).read_bytes() == current_bytes


# ---------------------------------------------------------------------------
# Property 38: Restore is idempotent (task 7.8)
# ---------------------------------------------------------------------------


def _workspace_state(env: Env) -> dict[str, tuple[bytes, int]]:
    """Relative path to (bytes, mtime_ns) for every file in the Workspace."""
    return {
        p.relative_to(env.workspace).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in env.workspace.rglob("*")
        if p.is_file()
    }


# Feature: reliquary-core, Property 38: Restore is idempotent
@settings(max_examples=150, deadline=None)
@given(data=st.data(), files=file_sets(max_files=8))
def test_property_38_restore_is_idempotent(data, files):
    """**Validates: Requirements 16.6**

    Restore the same grave and selection twice. The second restore leaves every
    byte (and mtime) written by the first unchanged, records refused_exists with
    target_exists for each file the first restored_verified, adds nothing to the
    Store, and appends a second Restore_Record without disturbing the first.
    """
    rels = sorted(files)
    # Some targets already exist before the first restore, so it refuses those.
    preexisting = set(data.draw(st.sets(st.sampled_from(rels)), label="preexisting"))
    selection = data.draw(
        st.one_of(st.none(), st.sets(st.sampled_from(rels), min_size=1).map(sorted)),
        label="selection",
    )

    with grave_env() as env:
        grave = make_grave(env, files)
        for rel in preexisting:
            put(env, rel, b"current bytes that must survive")

        first = restore.restore(grave.event_id, selection)
        assert first.recorded is True

        selected = set(rels) if selection is None else set(selection)
        first_by_path = {e.path: e for e in first.entries}
        assert sorted(first_by_path) == rels
        first_restored = {
            rel for rel, e in first_by_path.items() if e.outcome == Outcome.RESTORED_VERIFIED
        }
        # Sanity on the setup: exactly the selected, absent targets were restored.
        assert first_restored == selected - preexisting

        state_after_first = _workspace_state(env)
        blobs_after_first = blob_files()
        record_after_first = grave.manifest().restore_records[0]
        assert len(grave.manifest().restore_records) == 1
        for rel in first_restored:
            assert state_after_first[rel][0] == files[rel]

        second = restore.restore(grave.event_id, selection)

        # The workspace is identical to the state after the first restore.
        assert _workspace_state(env) == state_after_first
        # Nothing was displaced or added to the Store.
        assert blob_files() == blobs_after_first

        second_by_path = {e.path: e for e in second.entries}
        assert sorted(second_by_path) == rels
        for rel in rels:
            entry = second_by_path[rel]
            if rel in selected:
                # Every selected file now exists, so every one is refused.
                assert entry.outcome == Outcome.REFUSED_EXISTS
                assert entry.outcome_reason == OutcomeReason.TARGET_EXISTS
                assert entry.verified is False
                assert entry.displaced_blob is None
            else:
                assert entry.outcome == Outcome.NOT_REQUESTED
                assert entry.outcome_reason == OutcomeReason.NOT_SELECTED
        for rel in first_restored:
            assert second_by_path[rel].outcome == Outcome.REFUSED_EXISTS
        assert second.summary[Outcome.REFUSED_EXISTS.value] == len(selected)
        assert second.summary[Outcome.RESTORED_VERIFIED.value] == 0
        assert second.all_selected_verified is False
        assert second.recorded is True

        # A second Restore_Record was appended and the first is undisturbed.
        records = grave.manifest().restore_records
        assert len(records) == 2
        assert records[0] == record_after_first
        assert {e.path: e.outcome for e in records[1].entries} == {
            rel: e.outcome for rel, e in second_by_path.items()
        }
        for directory in {env.workspace, *(p.parent for p in env.workspace.rglob("*") if p.is_file())}:
            assert restore_temp_files(directory) == []


# ---------------------------------------------------------------------------
# Property 39: Workspace containment is absolute and request-independent (task 7.9)
# ---------------------------------------------------------------------------

import contextlib  # noqa: E402

_ESCAPE_KINDS = (
    "absolute_outside",
    "absolute_inside",
    "dotdot_out",
    "dotdot_mid",
    "dotdot_deep",
    "symlink_top",
    "symlink_nested",
    "symlink_parent",
    "symlink_chain",
)

_NAME = st.text(alphabet="abcdefgh", min_size=1, max_size=6).map(lambda s: s + ".txt")


def _escape_path(env: Env, kind: str, name: str) -> str:
    """A Manifest-recorded path that tries to leave the Workspace (or is not relative)."""
    outside = env.base / "outside"
    return {
        "absolute_outside": str(outside / name),
        "absolute_inside": str(env.workspace / name),
        "dotdot_out": f"../outside/{name}",
        "dotdot_mid": f"sub/../{name}",
        "dotdot_deep": f"a/b/../../../outside/{name}",
        "symlink_top": f"link/{name}",
        "symlink_nested": f"d/link2/sub/{name}",
        "symlink_parent": f"uplink/outside/{name}",
        "symlink_chain": f"chain/{name}",
    }[kind]


def _build_escape_infrastructure(env: Env) -> None:
    """Create the sibling outside directory and the symlinked ancestors inside the Workspace."""
    outside = env.base / "outside"
    outside.mkdir()
    (outside / "seed.bin").write_bytes(b"outside seed bytes")
    (env.base / "sentinel.txt").write_bytes(b"sibling sentinel bytes")
    ws = env.workspace
    os.symlink(outside, ws / "link")
    (ws / "d").mkdir()
    os.symlink(outside, ws / "d" / "link2")
    os.symlink(env.base, ws / "uplink")
    os.symlink(ws / "hop", ws / "chain")
    os.symlink(outside, ws / "hop")


def _tree_snapshot(root: Path, skip: frozenset[str] = frozenset()) -> dict:
    """Map every entry under ``root`` (not following links) to what it is.

    Files map to their bytes and mtime, links to their target, directories to a
    marker. Top-level names in ``skip`` are ignored.
    """
    snap: dict[str, object] = {}
    for current, dirs, files in os.walk(root, followlinks=False):
        here = Path(current)
        if here == root:
            dirs[:] = [d for d in dirs if d not in skip]
            files = [f for f in files if f not in skip]
        for name in [*dirs, *files]:
            path = here / name
            rel = path.relative_to(root).as_posix()
            mode = os.lstat(path).st_mode
            if stat.S_ISLNK(mode):
                snap[rel] = ("link", os.readlink(path))
            elif stat.S_ISDIR(mode):
                snap[rel] = ("dir",)
            else:
                snap[rel] = ("file", path.read_bytes(), os.lstat(path).st_mtime_ns)
    # os.walk lists a symlink to a directory under dirs but does not descend.
    return snap


def _outside_snapshot(env: Env) -> dict:
    """Everything beside the Workspace and the Store under the shared temp base."""
    return _tree_snapshot(env.base, skip=frozenset({"ws", "home"}))


# Feature: reliquary-core, Property 39: Workspace containment is absolute and request-independent
@settings(max_examples=150, deadline=None)
@given(
    data=st.data(),
    escapes=st.dictionaries(
        st.tuples(st.sampled_from(_ESCAPE_KINDS), _NAME),
        st.binary(max_size=48),
        min_size=1,
        max_size=6,
    ),
    safe=st.dictionaries(_NAME, st.binary(max_size=48), max_size=3),
    overwrite=st.booleans(),
    outside_collisions=st.booleans(),
)
def test_property_39_workspace_containment_is_absolute(
    data, escapes, safe, overwrite, outside_collisions
):
    """**Validates: Requirements 18.1, 18.2, 18.3**

    A Manifest whose recorded paths are absolute, contain "..", or run through a
    symlinked ancestor is contained. In preview and in a real restore, with or
    without the Overwrite_Flag and whatever selection the caller gives, each such
    path is failed/outside_workspace, nothing is written, replaced or created
    outside the Workspace (a sibling directory and the shared base are
    snapshotted), and no Displaced_Blob is made. Paths that are safe still
    restore. The decision uses the Workspace in the Manifest, so it does not
    depend on the process working directory.
    """
    with grave_env() as env:
        _build_escape_infrastructure(env)

        files: dict[str, bytes] = {}
        for (kind, name), content in escapes.items():
            files[_escape_path(env, kind, name)] = content
        escape_paths = set(files)
        safe_paths = {f"safe/{n}": c for n, c in safe.items()}
        files.update(safe_paths)

        if outside_collisions:
            # Existing files at the escape targets, which a bug would clobber.
            for (kind, name), _content in escapes.items():
                if kind in ("absolute_outside", "dotdot_out", "dotdot_deep"):
                    (env.base / "outside" / name).write_bytes(b"pre-existing outside bytes")

        grave = make_grave(env, files)
        keys = sorted(files)
        extras = sorted({
            f"../outside/unlisted-{n}" for n in ("a", "b")
        } | {str(env.base / "outside" / "unlisted-abs.txt")})
        selection = data.draw(
            st.one_of(
                st.none(),
                st.lists(st.sampled_from(keys + extras), unique=True, max_size=len(keys) + len(extras)),
            ),
            label="selection",
        )
        selected = None if selection is None else set(selection)

        outside_before = _outside_snapshot(env)
        ws_before = _tree_snapshot(env.workspace)
        blobs_before = blob_files()

        def expected(rel: str):
            if rel in extras:
                return Outcome.FAILED, OutcomeReason.NOT_IN_GRAVE
            if selected is not None and rel not in selected:
                return Outcome.NOT_REQUESTED, OutcomeReason.NOT_SELECTED
            if rel in escape_paths:
                return Outcome.FAILED, OutcomeReason.OUTSIDE_WORKSPACE
            return Outcome.RESTORED_VERIFIED, None

        expected_paths = set(keys) | (set(extras) & (selected or set()))

        def check_entries(result, is_preview: bool):
            assert sorted(e.path for e in result.entries) == sorted(expected_paths)
            for entry in result.entries:
                outcome, reason = expected(entry.path)
                assert (entry.outcome, entry.outcome_reason) == (outcome, reason), entry.path
                if is_preview:
                    assert entry.verified is None
                else:
                    assert (entry.verified is True) == (outcome == Outcome.RESTORED_VERIFIED)
                assert entry.displaced_blob is None
            assert result.would_displace == []

        # The caller's working directory is the outside directory: if the engine
        # took any base from the process rather than the Manifest, this exposes it.
        with contextlib.chdir(env.base / "outside"):
            previewed = restore.preview(grave.event_id, selection, overwrite)
            check_entries(previewed, is_preview=True)
            assert _outside_snapshot(env) == outside_before
            assert _tree_snapshot(env.workspace) == ws_before
            assert blob_files() == blobs_before
            assert grave.manifest().restore_records == []

            result = restore.restore(grave.event_id, selection, overwrite)

        check_entries(result, is_preview=False)
        assert result.recorded is True
        assert _outside_snapshot(env) == outside_before
        assert blob_files() == blobs_before

        # Inside the Workspace only the selected safe files appeared.
        ws_after = _tree_snapshot(env.workspace)
        for rel, content in safe_paths.items():
            if selected is None or rel in selected:
                assert (env.workspace / rel).read_bytes() == content
        new_entries = set(ws_after) - set(ws_before)
        allowed_new = {"safe"} | {
            rel for rel in safe_paths if selected is None or rel in selected
        }
        assert new_entries <= allowed_new
        assert {k: v for k, v in ws_after.items() if k in ws_before and v != ws_before[k]} == {}

        # The recorded history reflects the refusals without naming file bytes.
        record = grave.manifest().restore_records[-1]
        by_path = {e.path: e for e in record.entries}
        for rel in escape_paths:
            if selected is None or rel in selected:
                assert by_path[rel].outcome == Outcome.FAILED
                assert by_path[rel].outcome_reason == OutcomeReason.OUTSIDE_WORKSPACE
