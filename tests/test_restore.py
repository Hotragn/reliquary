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
import json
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

from hypothesis import assume, given, settings  # noqa: E402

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


# ---------------------------------------------------------------------------
# Property 40: Preview predicts without mutating, and matches a real restore's decision (task 7.10)
# ---------------------------------------------------------------------------

_PREVIEW_KINDS = (
    "absent",
    "missing_blob",
    "file",
    "symlink",
    "dangling_symlink",
    "directory",
    "fifo",
)
_PREVIEW_PREFIXES = ("", "sub/", "sub/deep/")


def _preview_tree_snapshot(root: Path) -> dict:
    """Everything under ``root`` without following links or reading a FIFO.

    Regular files map to their bytes and mtime, links to their target, other
    entries to their file type. Directories are listed too, so a created parent
    directory shows up as a difference.
    """
    snap: dict[str, object] = {}
    for current, dirs, files in os.walk(root, followlinks=False):
        for name in [*dirs, *files]:
            path = Path(current) / name
            rel = path.relative_to(root).as_posix()
            st_ = os.lstat(path)
            if stat.S_ISLNK(st_.st_mode):
                snap[rel] = ("link", os.readlink(path))
            elif stat.S_ISREG(st_.st_mode):
                snap[rel] = ("file", path.read_bytes(), st_.st_mtime_ns)
            else:
                snap[rel] = ("other", stat.S_IFMT(st_.st_mode))
    return snap


def _store_snapshot(home: Path) -> dict[str, bytes]:
    """Every file in the Store (blobs, manifests, anything else) to its bytes."""
    if not home.exists():
        return {}
    return {
        p.relative_to(home).as_posix(): p.read_bytes() for p in home.rglob("*") if p.is_file()
    }


def _decision(entry) -> tuple:
    """The parts of a Restore_Entry that a preview must predict exactly."""
    return (
        entry.path,
        entry.outcome,
        entry.outcome_reason,
        entry.skip_reason_code,
        entry.error_class,
    )


# Feature: reliquary-core, Property 40: Preview predicts without mutating, and matches a real restore's decision
@settings(max_examples=150, deadline=None)
@given(
    data=st.data(),
    kinds=st.lists(st.sampled_from(_PREVIEW_KINDS), min_size=1, max_size=7),
    prefixes=st.lists(st.sampled_from(_PREVIEW_PREFIXES), min_size=7, max_size=7),
    contents=st.lists(st.binary(max_size=40), min_size=7, max_size=7),
    skipped_codes=st.lists(st.sampled_from(list(ReasonCode)), max_size=3),
    overwrite=st.booleans(),
)
def test_property_40_preview_predicts_without_mutating(
    data, kinds, prefixes, contents, skipped_codes, overwrite
):
    """**Validates: Requirements 15.1, 15.2, 15.3, 15.7**

    One grave mixes captured files whose targets are absent, an existing file,
    a symlink, a dangling symlink, a directory or a FIFO, or whose Blob is
    missing, plus skipped files and requested paths that are not in the grave.
    The caller gives no selection or an arbitrary one, with or without the
    Overwrite_Flag. Preview returns one entry per captured, skipped and unknown
    requested path, each with a closed-set Outcome, a reason unless it predicts
    restored_verified, and verified null. It leaves the Workspace, every Blob and
    every Manifest byte-identical and appends no Restore_Record. A real restore
    afterward makes the same decision for every file, and verifies exactly the
    files the preview predicted would be restored.
    """
    with grave_env() as env:
        captured: dict[str, bytes] = {}
        rel_by_kind: list[tuple[str, str]] = []
        for i, kind in enumerate(kinds):
            rel = f"{prefixes[i]}f{i}.bin"
            # The index byte keeps every digest distinct, so removing one Blob
            # cannot affect another file.
            captured[rel] = contents[i] + bytes([i])
            rel_by_kind.append((kind, rel))
        skipped = {f"skipped{i}.bin": code for i, code in enumerate(skipped_codes)}
        grave = make_grave(env, captured, skipped=skipped)

        for kind, rel in rel_by_kind:
            if kind == "missing_blob":
                store.blob_path(grave.digest(rel)).unlink()
            elif kind != "absent":
                _make_target(env, kind, rel, b"current synthetic bytes")

        unknown = ["not-in-grave.txt", "../outside.txt"]
        pool = [*captured, *skipped, *unknown]
        selection = data.draw(
            st.one_of(st.none(), st.lists(st.sampled_from(pool), max_size=len(pool) + 2)),
            label="selection",
        )

        ws_before = _preview_tree_snapshot(env.workspace)
        store_before = _store_snapshot(env.home)

        previewed = restore.preview(grave.event_id, selection, overwrite)

        # Preview changes nothing and records nothing (Requirement 15.7).
        assert _preview_tree_snapshot(env.workspace) == ws_before
        assert _store_snapshot(env.home) == store_before
        assert grave.manifest().restore_records == []

        # One entry per captured file, skipped file and unknown requested path (15.1).
        requested = set(selection) if selection is not None else set()
        expected_paths = [*captured, *skipped, *(p for p in dict.fromkeys(selection or []) if p in unknown)]
        assert previewed.is_preview is True
        assert previewed.note is None
        assert [e.path for e in previewed.entries] == expected_paths
        assert len(set(expected_paths)) == len(expected_paths)

        # Closed-set Outcomes, a reason unless restored_verified, verified null (15.2, 15.3).
        for entry in previewed.entries:
            assert entry.outcome in set(Outcome)
            if entry.outcome == Outcome.RESTORED_VERIFIED:
                assert entry.outcome_reason is None
            else:
                assert entry.outcome_reason in set(OutcomeReason)
            assert entry.verified is None
        assert previewed.summary == {
            o.value: sum(1 for e in previewed.entries if e.outcome == o) for o in Outcome
        }

        # The predictions for files that need no real work are fixed by the inputs.
        for kind, rel in rel_by_kind:
            entry = entry_for(previewed, rel)
            if selection is not None and rel not in requested:
                expect = (Outcome.NOT_REQUESTED, OutcomeReason.NOT_SELECTED)
            elif kind == "absent":
                expect = (Outcome.RESTORED_VERIFIED, None)
            elif kind == "missing_blob":
                expect = (Outcome.FAILED, OutcomeReason.BLOB_MISSING)
            elif kind == "file" and overwrite:
                expect = (Outcome.RESTORED_VERIFIED, None)
            else:
                expect = (Outcome.REFUSED_EXISTS, _EXPECTED_REFUSAL[kind])
            assert (entry.outcome, entry.outcome_reason) == expect, (kind, rel)
        for rel in skipped:
            entry = entry_for(previewed, rel)
            if selection is not None and rel not in requested:
                assert (entry.outcome, entry.outcome_reason) == (
                    Outcome.NOT_REQUESTED,
                    OutcomeReason.NOT_SELECTED,
                )
            else:
                assert (entry.outcome, entry.outcome_reason) == (
                    Outcome.FAILED,
                    OutcomeReason.NOT_CAPTURED,
                )
                assert entry.skip_reason_code == skipped[rel]

        # A real restore with the same arguments makes the same decision for every file.
        result = restore.restore(grave.event_id, selection, overwrite)

        assert result.is_preview is False
        assert result.recorded is True
        assert [_decision(e) for e in result.entries] == [_decision(e) for e in previewed.entries]
        for predicted, actual in zip(previewed.entries, result.entries):
            if predicted.outcome == Outcome.RESTORED_VERIFIED:
                assert actual.verified is True
                assert (env.workspace / actual.path).read_bytes() == captured[actual.path]
            else:
                assert actual.verified in (False, None)
            assert (actual.displaced_blob is not None) == (actual.path in previewed.would_displace)
        assert previewed.would_displace == [
            e.path for e in result.entries if e.displaced_blob is not None
        ]
        assert result.summary == previewed.summary
        assert result.all_selected_verified is previewed.all_selected_verified

        # Exactly one Restore_Record was appended, with the same entries.
        records = grave.manifest().restore_records
        assert len(records) == 1
        assert [_decision(e) for e in records[0].entries] == [_decision(e) for e in previewed.entries]


# ---------------------------------------------------------------------------
# Property 41: NOTHING_AT_RISK short-circuits cleanly (task 7.11)
# ---------------------------------------------------------------------------


def _make_nothing_at_risk_grave(env: Env) -> str:
    """Write a NOTHING_AT_RISK Manifest (zero candidates) and return its Event_Id."""
    event_id = manifest.new_event_id()
    manifest.write(
        manifest.Manifest(
            event_id=event_id,
            created_at="2026-01-02T03:04:05.000Z",
            command="rm -rf synthetic",
            workspace=str(env.workspace),
            status=Status.NOTHING_AT_RISK,
            pattern_ids=["rm"],
            status_reasons=[
                StatusReason(
                    code=manifest.REASON_NO_CANDIDATES,
                    message=manifest.NOTHING_AT_RISK_TEXT,
                )
            ],
            candidates=[],
            captured_files=[],
            skipped_files=[],
        )
    )
    return event_id


_NAR_PATH_POOL = (
    "a.txt",
    "dir/b.bin",
    "../outside.txt",
    "/etc/synthetic-absolute",
    "not-in-grave.txt",
    "",
)


# Feature: reliquary-core, Property 41: NOTHING_AT_RISK short-circuits cleanly
@settings(max_examples=150, deadline=None)
@given(
    existing=st.dictionaries(
        st.sampled_from(["a.txt", "dir/b.bin", "dir/sub/c.txt", "d.txt"]),
        st.binary(max_size=40),
        max_size=4,
    ),
    orphan_blobs=st.lists(st.binary(max_size=40), max_size=3),
    selection=st.one_of(
        st.none(), st.lists(st.sampled_from(_NAR_PATH_POOL), max_size=5)
    ),
    overwrite=st.booleans(),
)
def test_property_41_nothing_at_risk_short_circuits(existing, orphan_blobs, selection, overwrite):
    """**Validates: Requirements 15.8, 20.7**

    The Workspace holds arbitrary files and the Store holds unrelated Blobs.
    Preview of a NOTHING_AT_RISK Event returns zero entries and the note
    ``nothing_to_restore`` for any selection and either Overwrite_Flag. Restore
    does the same when no selection is given. Neither performs a file operation:
    the Workspace tree (files, links, directories) and every file in the Store,
    Manifest included, are byte-identical afterward, and no Restore_Record is
    appended. Results carry the bytes-only verification note.
    """
    with grave_env() as env:
        for rel, data in existing.items():
            put(env, rel, data)
        for data in orphan_blobs:
            store.write_blob(data)
        event_id = _make_nothing_at_risk_grave(env)

        ws_before = _preview_tree_snapshot(env.workspace)
        store_before = _store_snapshot(env.home)

        def check(result: restore.RestoreResult, *, is_preview: bool) -> None:
            assert result.event_id == event_id
            assert result.is_preview is is_preview
            assert result.entries == []
            assert result.note == manifest.NOTE_NOTHING_TO_RESTORE == "nothing_to_restore"
            assert result.summary == {o.value: 0 for o in Outcome}
            assert result.recorded is True
            assert result.verification_scope_note == manifest.VERIFICATION_SCOPE_NOTE
            as_dict = result.to_dict()
            assert as_dict["entries"] == []
            assert as_dict["note"] == "nothing_to_restore"
            assert as_dict["verification_scope_note"] == manifest.VERIFICATION_SCOPE_NOTE
            # Nothing changed anywhere.
            assert _preview_tree_snapshot(env.workspace) == ws_before
            assert _store_snapshot(env.home) == store_before
            assert manifest.read(event_id).restore_records == []

        # Preview short-circuits whatever the selection and flag (Requirement 15.8).
        check(restore.preview(event_id, selection, overwrite), is_preview=True)

        # Restore short-circuits when no path list is given (Requirement 20.7).
        check(restore.restore(event_id, None, overwrite), is_preview=False)
        # Repeating it changes nothing either.
        check(restore.restore(event_id, None, overwrite), is_preview=False)


# ---------------------------------------------------------------------------
# Property 42: Selection partitions files exactly (task 7.12)
# ---------------------------------------------------------------------------

_SEL_CAPTURED_POOL = ("a.txt", "dir/b.bin", "dir/sub/c.txt", "d.txt", "e.txt")
_SEL_SKIPPED_POOL = ("s1.txt", "dir/s2.txt")
_SEL_UNKNOWN_POOL = ("u1.txt", "dir/u2.txt")


def _workspace_files(root: Path) -> set[str]:
    """Relative paths of every regular file under the Workspace."""
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


# Feature: reliquary-core, Property 42: Selection partitions files exactly
@settings(max_examples=150, deadline=None)
@given(
    data=st.data(),
    captured=st.dictionaries(
        st.sampled_from(_SEL_CAPTURED_POOL), st.binary(max_size=40), min_size=1, max_size=5
    ),
    skipped=st.dictionaries(
        st.sampled_from(_SEL_SKIPPED_POOL), st.sampled_from(list(ReasonCode)), max_size=2
    ),
    mode=st.sampled_from(["none", "empty", "subset"]),
)
def test_property_42_selection_partitions_files_exactly(data, captured, skipped, mode):
    """**Validates: Requirements 20.1, 20.2, 20.3**

    With no selection every Captured_File is processed. With a list, only the
    Captured_Files named in it are processed and every other Captured_File and
    Skipped_File is ``not_requested`` / ``not_selected`` with no file operation,
    so an empty list selects nothing. Every file of the Event appears in exactly
    one entry, a duplicated request path never duplicates an entry, and a path
    that is not in the Event gets one ``not_in_grave`` entry. A preview decides
    the same way and writes nothing.
    """
    grave_paths = [*captured, *skipped]
    if mode == "none":
        selection = None
    elif mode == "empty":
        selection = []
    else:
        picked = data.draw(
            st.lists(st.sampled_from([*grave_paths, *_SEL_UNKNOWN_POOL]), min_size=1, max_size=8),
            label="picked",
        )
        # Duplicates are allowed on purpose: the request may repeat a path.
        selection = picked

    with grave_env() as env:
        grave = make_grave(env, captured, skipped=skipped)
        manifest_before = grave.manifest()

        selected = set(grave_paths) if selection is None else set(selection)
        expected_unknown = (
            [] if selection is None else [p for p in dict.fromkeys(selection) if p not in grave_paths]
        )

        def check_entries(result: restore.RestoreResult, *, executed: bool) -> None:
            paths = [e.path for e in result.entries]
            # Every grave file once, every unknown requested path once, nothing else.
            assert len(paths) == len(set(paths))
            assert set(paths) == {*grave_paths, *expected_unknown}
            assert [p for p in paths if p not in grave_paths] == expected_unknown
            assert result.is_preview is (not executed)

            for rel in captured:
                entry = entry_for(result, rel)
                if rel in selected:
                    assert entry.outcome == Outcome.RESTORED_VERIFIED
                    assert entry.outcome_reason is None
                    assert entry.verified is (True if executed else None)
                else:
                    assert entry.outcome == Outcome.NOT_REQUESTED
                    assert entry.outcome_reason == OutcomeReason.NOT_SELECTED
                    assert entry.verified is None
            for rel, code in skipped.items():
                entry = entry_for(result, rel)
                if rel in selected:
                    assert entry.outcome == Outcome.FAILED
                    assert entry.outcome_reason == OutcomeReason.NOT_CAPTURED
                    assert entry.skip_reason_code == code
                else:
                    assert entry.outcome == Outcome.NOT_REQUESTED
                    assert entry.outcome_reason == OutcomeReason.NOT_SELECTED
                    assert entry.verified is None
            for rel in expected_unknown:
                entry = entry_for(result, rel)
                assert entry.outcome == Outcome.FAILED
                assert entry.outcome_reason == OutcomeReason.NOT_IN_GRAVE

            tally = {o.value: 0 for o in Outcome}
            for entry in result.entries:
                tally[Outcome(entry.outcome).value] += 1
            assert result.summary == tally
            # Every selected Captured_File restores here, so completeness holds.
            assert result.all_selected_verified is True

        # Preview first: it decides the same way and touches nothing.
        previewed = restore.preview(grave.event_id, selection)
        check_entries(previewed, executed=False)
        assert _workspace_files(env.workspace) == set()
        assert grave.manifest().restore_records == []

        result = restore.restore(grave.event_id, selection)
        check_entries(result, executed=True)
        assert result.recorded is True
        assert [(e.path, e.outcome, e.outcome_reason) for e in result.entries] == [
            (e.path, e.outcome, e.outcome_reason) for e in previewed.entries
        ]

        # Only selected Captured_Files were written, with their exact bytes.
        wanted = {rel for rel in captured if rel in selected}
        assert _workspace_files(env.workspace) == wanted
        for rel in wanted:
            assert (env.workspace / rel).read_bytes() == captured[rel]
        for rel in set(captured) - wanted:
            assert not os.path.lexists(env.workspace / rel)

        # One Restore_Record holds one entry for every file of the result,
        # and the Event's own captured and skipped data is unchanged.
        after = grave.manifest()
        assert len(after.restore_records) == 1
        record = after.restore_records[0]
        assert [e.path for e in record.entries] == [e.path for e in result.entries]
        assert after.captured_files == manifest_before.captured_files
        assert after.skipped_files == manifest_before.skipped_files

        if selection is None:
            assert wanted == set(captured)
        if selection == []:
            assert wanted == set()
            assert {e.outcome for e in result.entries} == {Outcome.NOT_REQUESTED}


# ---------------------------------------------------------------------------
# Property 43: Skipped files and unknown paths are reported, not silently dropped (task 7.13)
# ---------------------------------------------------------------------------

_SKIP_CAPTURED_POOL = ("a.txt", "dir/b.bin", "dir/sub/c.txt", "d.txt")
_SKIP_SKIPPED_POOL = ("s1.txt", "dir/s2.txt", "dir/sub/s3.bin", "s4.log")
_SKIP_UNKNOWN_POOL = (
    "u1.txt",
    "dir/u2.txt",
    "dir/sub/u3.txt",
    "../escape.txt",
    "a/../b.txt",
    "a.txt.other",
    "with space.txt",
    "ABSOLUTE",  # replaced by an absolute path inside the test
)


# Feature: reliquary-core, Property 43: Skipped files and unknown paths are reported, not silently dropped
@settings(max_examples=150, deadline=None)
@given(
    data=st.data(),
    captured=st.dictionaries(
        st.sampled_from(_SKIP_CAPTURED_POOL), st.binary(max_size=40), min_size=0, max_size=4
    ),
    skipped=st.dictionaries(
        st.sampled_from(_SKIP_SKIPPED_POOL), st.sampled_from(list(ReasonCode)), min_size=1, max_size=4
    ),
    requested_unknown=st.lists(st.sampled_from(_SKIP_UNKNOWN_POOL), min_size=1, max_size=6),
    use_selection=st.booleans(),
    existing_bytes=st.binary(max_size=24),
)
def test_property_43_skipped_files_and_unknown_paths_are_reported(
    data, captured, skipped, requested_unknown, use_selection, existing_bytes
):
    """**Validates: Requirements 20.4, 20.5**

    Every Skipped_File that is selected (or all of them, when no list is given)
    gets one ``failed`` / ``not_captured`` entry that carries its original
    Reason_Code. Every requested path that is neither captured nor skipped gets
    exactly one ``failed`` / ``not_in_grave`` entry, including a repeated path and
    a path that looks like a Workspace escape. Processing continues past them, so
    selected Captured_Files still restore. None of these paths gets a file, a
    Blob or a changed file, whether a file already sits there or not, and
    preview and restore decide the same way.
    """
    with grave_env() as env:
        absolute = str(env.base / "outside" / "abs.txt")
        unknown_pool = [absolute if p == "ABSOLUTE" else p for p in requested_unknown]
        grave_paths = [*captured, *skipped]
        unknown = [p for p in unknown_pool if p not in grave_paths]
        assume(unknown)

        if use_selection:
            from_grave = data.draw(
                st.lists(st.sampled_from(grave_paths), max_size=len(grave_paths)), label="from_grave"
            )
            selection = [*from_grave, *unknown]
            shuffled = data.draw(st.permutations(selection), label="order")
            # Repeat one path on purpose: the request may name a path twice.
            selection = [*shuffled, shuffled[0]]
        else:
            # Without a list, unknown paths cannot be requested at all.
            selection = None

        grave = make_grave(env, captured, skipped=skipped)
        manifest_before = grave.manifest()

        # Files that already sit at skipped or relative unknown paths must stay as they are.
        preexisting: dict[str, bytes] = {}
        for rel in [*skipped, *unknown]:
            if os.path.isabs(rel) or ".." in rel.split("/") or rel in preexisting:
                continue
            if data.draw(st.booleans(), label=f"exists:{rel}"):
                preexisting[rel] = existing_bytes + rel.encode("utf-8")
                put(env, rel, preexisting[rel])

        selected = set(grave_paths) if selection is None else set(selection)
        expected_unknown = [] if selection is None else list(dict.fromkeys(unknown))
        blobs_before = blob_files()
        base_listing = sorted(p.name for p in env.base.iterdir())

        def check(result: restore.RestoreResult, *, executed: bool) -> None:
            paths = [e.path for e in result.entries]
            # Nothing dropped, nothing duplicated, nothing invented.
            assert len(paths) == len(set(paths))
            assert set(paths) == {*grave_paths, *expected_unknown}

            for rel, code in skipped.items():
                entry = entry_for(result, rel)
                if rel in selected:
                    assert entry.outcome == Outcome.FAILED
                    assert entry.outcome_reason == OutcomeReason.NOT_CAPTURED
                    assert entry.skip_reason_code == code
                    assert entry.verified is not True
                    assert entry.displaced_blob is None
                else:
                    assert entry.outcome == Outcome.NOT_REQUESTED
                    assert entry.outcome_reason == OutcomeReason.NOT_SELECTED
            for rel in expected_unknown:
                entry = entry_for(result, rel)
                assert entry.outcome == Outcome.FAILED
                assert entry.outcome_reason == OutcomeReason.NOT_IN_GRAVE
                assert entry.skip_reason_code is None
                assert entry.verified is not True
                assert entry.displaced_blob is None
            # Processing continued: selected Captured_Files are still handled.
            for rel in captured:
                entry = entry_for(result, rel)
                if rel in selected:
                    assert entry.outcome == Outcome.RESTORED_VERIFIED
                    assert entry.verified is (True if executed else None)
                else:
                    assert entry.outcome == Outcome.NOT_REQUESTED

            # The summary counts the failures too.
            failed = sum(1 for e in result.entries if e.outcome == Outcome.FAILED)
            assert result.summary[Outcome.FAILED.value] == failed
            assert failed == len(expected_unknown) + sum(1 for rel in skipped if rel in selected)
            assert result.is_preview is (not executed)

        def untouched() -> None:
            # No file, link or directory appeared for a skipped or unknown path.
            for rel in [*skipped, *unknown]:
                if os.path.isabs(rel) or ".." in rel.split("/"):
                    continue
                path = env.workspace / rel
                if rel in preexisting:
                    assert path.read_bytes() == preexisting[rel]
                else:
                    assert not os.path.lexists(path)
            # Nothing was created outside the Workspace and Store.
            assert sorted(p.name for p in env.base.iterdir()) == base_listing
            assert not os.path.lexists(absolute)
            assert blob_files() == blobs_before

        previewed = restore.preview(grave.event_id, selection)
        check(previewed, executed=False)
        untouched()
        assert _workspace_files(env.workspace) == set(preexisting)
        assert grave.manifest().restore_records == []

        result = restore.restore(grave.event_id, selection)
        check(result, executed=True)
        untouched()
        assert result.recorded is True
        assert [(e.path, e.outcome, e.outcome_reason, e.skip_reason_code) for e in result.entries] == [
            (e.path, e.outcome, e.outcome_reason, e.skip_reason_code) for e in previewed.entries
        ]

        # Only selected Captured_Files were written, besides the pre-existing files.
        wanted = {rel for rel in captured if rel in selected}
        assert _workspace_files(env.workspace) == wanted | set(preexisting)
        for rel in wanted:
            assert (env.workspace / rel).read_bytes() == captured[rel]

        # The reported entries are written back, with the Reason_Code kept.
        after = grave.manifest()
        assert len(after.restore_records) == 1
        recorded = {e.path: e for e in after.restore_records[0].entries}
        assert set(recorded) == {*grave_paths, *expected_unknown}
        for rel, code in skipped.items():
            if rel in selected:
                assert recorded[rel].outcome_reason == OutcomeReason.NOT_CAPTURED
                assert recorded[rel].skip_reason_code == code
        for rel in expected_unknown:
            assert recorded[rel].outcome == Outcome.FAILED
            assert recorded[rel].outcome_reason == OutcomeReason.NOT_IN_GRAVE
        assert after.captured_files == manifest_before.captured_files
        assert after.skipped_files == manifest_before.skipped_files


# ---------------------------------------------------------------------------
# Property 44: Unknown Event_Id performs no file operation (task 7.14)
# ---------------------------------------------------------------------------

_UNKNOWN_ID_STATIC = (
    "",
    ".",
    "..",
    "../x",
    "../../etc/passwd",
    "/abs/path",
    "a/b",
    "a\\b",
    "x\x00y",
    "..%2f..%2fx",
    "-rf",
    ".hidden",
    "no-such-event",
    "01JZZZZZZZZZZZZZZZZZZZZZZZ",
    "a" * 300,
)
_UNKNOWN_ID_DERIVED = ("prefix", "suffix_json", "upper", "extra_char", "fresh", "traverse_real", "abs_real")


def _expected_id_text(event_id: str) -> str:
    """How the error message is expected to show an id: its repr, cut at 80 characters."""
    text = repr(event_id)
    return text if len(text) <= 80 else text[:77] + "..."


# Feature: reliquary-core, Property 44: Unknown Event_Id performs no file operation
@settings(max_examples=150, deadline=None)
@given(
    candidate=st.one_of(
        st.text(max_size=100).map(lambda s: ("raw", s)),
        st.sampled_from(_UNKNOWN_ID_STATIC).map(lambda s: ("raw", s)),
        st.sampled_from(_UNKNOWN_ID_DERIVED).map(lambda s: ("derived", s)),
    ),
    graves=st.lists(
        st.dictionaries(
            st.sampled_from(("a.txt", "dir/b.bin", "dir/sub/c.txt")), st.binary(max_size=30), min_size=1
        ),
        max_size=2,
    ),
    existing=st.dictionaries(
        st.sampled_from(("a.txt", "dir/b.bin", "keep.txt")), st.binary(max_size=30), max_size=3
    ),
    paths=st.one_of(
        st.none(),
        st.lists(st.sampled_from(("a.txt", "dir/b.bin", "../escape", "nope.txt")), max_size=4),
    ),
    overwrite=st.booleans(),
)
def test_property_44_unknown_event_id_performs_no_file_operation(
    candidate, graves, existing, paths, overwrite
):
    """**Validates: Requirements 20.6**

    For an Event_Id that matches no Manifest, whether it is plausible, empty,
    malformed or a traversal attempt, or a near miss of a real id, both
    ``preview`` and ``restore`` raise ManifestNotFoundError naming the id. Before
    and after, the Workspace, the whole Store (every Blob and every Manifest, so
    no Restore_Record is appended to another Event) and the process working
    directory tree are identical. With an empty Store no Store directory is
    created either.
    """
    with grave_env() as env:
        real = [make_grave(env, files) for files in graves]
        real_ids = [g.event_id for g in real]
        for rel, data in existing.items():
            put(env, rel, data)
        cwd_dir = env.base / "cwd"
        (cwd_dir / "sub").mkdir(parents=True)
        (cwd_dir / "note.txt").write_bytes(b"synthetic cwd file")
        (cwd_dir / "sub" / "a.txt").write_bytes(b"synthetic nested")

        kind, value = candidate
        if kind == "raw":
            event_id = value
        elif value == "fresh":
            event_id = manifest.new_event_id()
        else:
            base_id = real_ids[0] if real_ids else manifest.new_event_id()
            event_id = {
                "prefix": base_id[:10],
                "suffix_json": base_id + ".json",
                "upper": base_id.upper(),
                "extra_char": base_id + "x",
                "traverse_real": "../manifests/" + base_id,
                "abs_real": str(store.manifests_dir() / base_id),
            }[value]
        assume(event_id not in real_ids)

        before_all = _preview_tree_snapshot(env.base)
        before_store = _store_snapshot(env.home)
        before_cwd = _preview_tree_snapshot(cwd_dir)
        expected_text = _expected_id_text(event_id)

        previous_cwd = os.getcwd()
        os.chdir(cwd_dir)
        try:
            for call in (restore.preview, restore.restore):
                with pytest.raises(manifest.ManifestNotFoundError) as info:
                    call(event_id, paths, overwrite)
                assert info.value.event_id == event_id
                assert expected_text in str(info.value)
                # Nothing changed, as seen from the first call onward.
                assert _preview_tree_snapshot(env.base) == before_all
                assert _store_snapshot(env.home) == before_store
                assert _preview_tree_snapshot(cwd_dir) == before_cwd
        finally:
            os.chdir(previous_cwd)

        # Other Events gained no Restore_Record and kept their data.
        for grave in real:
            after = grave.manifest()
            assert after.restore_records == []
            assert {c.path for c in after.captured_files} == set(grave.contents)
        assert _workspace_files(env.workspace) == set(existing)
        for rel, data in existing.items():
            assert (env.workspace / rel).read_bytes() == data


# ---------------------------------------------------------------------------
# replace_committed (Requirement 29, task 13.1)
# ---------------------------------------------------------------------------

import subprocess  # noqa: E402

_GIT_ISOLATION = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM", "GIT_TERMINAL_PROMPT")
_GIT_IDENTITY = ["-c", "user.name=Reliquary Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class GitEnv:
    """A grave Env whose Workspace is a git work tree with isolated git config."""

    def __init__(self, env: Env) -> None:
        self.env = env

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", *_GIT_IDENTITY, *args],
            cwd=str(self.env.workspace),
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return done.stdout

    def commit(self, files: dict[str, bytes], message: str = "synthetic") -> None:
        for rel, data in files.items():
            put(self.env, rel, data)
        self.git("add", "--", *files)
        self.git("commit", "-q", "-m", message)


@contextmanager
def git_env(init_repo: bool = True):
    """Yield a ``GitEnv``: a temp Store plus a temp git repo as the Workspace.

    The git configuration is isolated (global and system config point at an
    empty file) and the previous environment is restored on exit, so it is safe
    inside Hypothesis tests. With ``init_repo`` false the Workspace is a plain
    directory.
    """
    saved = {k: os.environ.get(k) for k in _GIT_ISOLATION}
    with grave_env() as env:
        empty = env.base / "empty_gitconfig"
        empty.write_text("", encoding="utf-8")
        os.environ.update(
            GIT_CONFIG_GLOBAL=str(empty), GIT_CONFIG_SYSTEM=str(empty),
            GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
        )
        try:
            g = GitEnv(env)
            if init_repo:
                g.git("init", "-q")
            yield g
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


@pytest.fixture
def genv():
    with git_env() as g:
        yield g


HEAD_BYTES = b"committed bytes\n"
EDIT_BYTES = b"captured edit bytes\n"


def _reset_like_grave(g: GitEnv, rel: str = "a.txt"):
    """Commit HEAD_BYTES, capture EDIT_BYTES, leave HEAD_BYTES in the work tree."""
    g.commit({rel: HEAD_BYTES})
    return make_grave(g.env, {rel: EDIT_BYTES})


EXACT_HEAD_NOTE = (
    "The file on disk now is identical to the last commit. The captured copy holds your uncommitted version. "
    "Restoring with replace_committed swaps them, and the committed version stays in git."
)


def test_replace_committed_replaces_file_identical_to_head(genv):
    grave = _reset_like_grave(genv)
    target = genv.env.workspace / "a.txt"

    result = restore.restore(grave.event_id, replace_committed=True)

    entry = entry_for(result, "a.txt")
    assert entry.outcome == Outcome.RESTORED_VERIFIED
    assert entry.outcome_reason is None
    assert entry.verified is True
    assert entry.current_file_matches_head is True
    assert entry.replace_committed_used is True
    assert target.read_bytes() == EDIT_BYTES
    # The current (committed) bytes were saved first and can be read back.
    assert entry.displaced_blob == _sha(HEAD_BYTES)
    assert store.read_blob(entry.displaced_blob) == HEAD_BYTES
    assert result.replace_committed is True
    assert result.identical_to_head == ["a.txt"]
    assert result.head_note == manifest.IDENTICAL_TO_HEAD_NOTE
    assert result.recorded is True and result.all_selected_verified is True
    assert restore_temp_files(genv.env.workspace) == []
    # The outcome is written to the Manifest and survives the JSON round trip.
    record = grave.manifest().restore_records[0]
    assert record.replace_committed is True and record.overwrite is False
    recorded = record.entries[0]
    assert (recorded.current_file_matches_head, recorded.replace_committed_used) == (True, True)
    assert recorded.displaced_blob == _sha(HEAD_BYTES)
    again = manifest.from_json(manifest.to_json(grave.manifest()))
    assert again.restore_records[0].entries[0].current_file_matches_head is True


def test_replace_committed_refuses_file_modified_since_head(genv):
    grave = _reset_like_grave(genv)
    target = put(genv.env, "a.txt", b"my newer uncommitted work\n")

    result = restore.restore(grave.event_id, replace_committed=True)

    entry = entry_for(result, "a.txt")
    assert entry.outcome == Outcome.REFUSED_EXISTS
    assert entry.outcome_reason == OutcomeReason.TARGET_EXISTS
    assert entry.current_file_matches_head is False
    assert entry.replace_committed_used is None
    assert entry.displaced_blob is None
    assert result.head_note is None and result.identical_to_head == []
    assert target.read_bytes() == b"my newer uncommitted work\n"


def test_replace_committed_same_size_modification_is_refused(genv):
    grave = _reset_like_grave(genv)
    flipped = bytes([HEAD_BYTES[0] ^ 1]) + HEAD_BYTES[1:]
    target = put(genv.env, "a.txt", flipped)

    entry = entry_for(restore.restore(grave.event_id, replace_committed=True), "a.txt")

    assert entry.outcome_reason == OutcomeReason.TARGET_EXISTS and entry.current_file_matches_head is False
    assert target.read_bytes() == flipped


def test_replace_committed_still_refuses_symlink_and_directory(genv):
    genv.commit({"link.txt": HEAD_BYTES, "dir.txt": HEAD_BYTES, "other.txt": HEAD_BYTES})
    grave = make_grave(genv.env, {"link.txt": EDIT_BYTES, "dir.txt": EDIT_BYTES})
    (genv.env.workspace / "link.txt").unlink()
    (genv.env.workspace / "link.txt").symlink_to("other.txt")
    (genv.env.workspace / "dir.txt").unlink()
    (genv.env.workspace / "dir.txt").mkdir()

    for call in (restore.preview, restore.restore):
        result = call(grave.event_id, replace_committed=True)
        link, directory = entry_for(result, "link.txt"), entry_for(result, "dir.txt")
        assert (link.outcome, link.outcome_reason) == (Outcome.REFUSED_EXISTS, OutcomeReason.TARGET_IS_SYMLINK)
        assert (directory.outcome, directory.outcome_reason) == (Outcome.REFUSED_EXISTS, OutcomeReason.TARGET_IS_DIRECTORY)
        assert link.current_file_matches_head is None and directory.current_file_matches_head is None
    assert (genv.env.workspace / "link.txt").is_symlink()
    assert (genv.env.workspace / "other.txt").read_bytes() == HEAD_BYTES


def test_replace_committed_untracked_path_is_not_in_head(genv):
    genv.commit({"tracked.txt": HEAD_BYTES})
    grave = make_grave(genv.env, {"new.txt": EDIT_BYTES})
    target = put(genv.env, "new.txt", b"untracked current bytes\n")

    result = restore.restore(grave.event_id, replace_committed=True)

    entry = entry_for(result, "new.txt")
    assert entry.outcome == Outcome.REFUSED_EXISTS
    assert entry.outcome_reason == OutcomeReason.NOT_IN_HEAD
    assert entry.current_file_matches_head is False
    assert target.read_bytes() == b"untracked current bytes\n"


def test_replace_committed_without_any_commit_is_head_unavailable():
    with git_env() as g:  # a repo with no commit: HEAD does not exist
        grave = make_grave(g.env, {"a.txt": EDIT_BYTES})
        target = put(g.env, "a.txt", HEAD_BYTES)
        preview = restore.preview(grave.event_id, replace_committed=True)
        result = restore.restore(grave.event_id, replace_committed=True)
    for r in (preview, result):
        entry = entry_for(r, "a.txt")
        assert entry.outcome == Outcome.REFUSED_EXISTS
        assert entry.outcome_reason == OutcomeReason.HEAD_UNAVAILABLE
        assert entry.current_file_matches_head is None
    assert target.name == "a.txt"


def test_replace_committed_outside_a_git_repo_is_head_unavailable():
    with git_env(init_repo=False) as g:
        grave = make_grave(g.env, {"a.txt": EDIT_BYTES})
        target = put(g.env, "a.txt", HEAD_BYTES)
        entry = entry_for(restore.restore(grave.event_id, replace_committed=True), "a.txt")
        assert entry.outcome_reason == OutcomeReason.HEAD_UNAVAILABLE
        assert target.read_bytes() == HEAD_BYTES


def test_replace_committed_ignores_a_repository_above_the_workspace():
    with git_env() as g:  # the outer directory is a repo, the Workspace is a plain subdirectory
        g.commit({"sub/a.txt": HEAD_BYTES})
        inner = g.env.workspace / "sub"
        env2 = Env(base=g.env.base, home=g.env.home, workspace=inner)
        grave = make_grave(env2, {"a.txt": EDIT_BYTES})
        entry = entry_for(restore.restore(grave.event_id, replace_committed=True), "a.txt")
        assert entry.outcome_reason == OutcomeReason.HEAD_UNAVAILABLE
        assert (inner / "a.txt").read_bytes() == HEAD_BYTES


def test_default_restore_is_unchanged_and_runs_no_git(genv, monkeypatch):
    grave = _reset_like_grave(genv)
    calls = []
    real_run = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a) or real_run(*a, **k))

    result = restore.restore(grave.event_id)

    entry = entry_for(result, "a.txt")
    assert (entry.outcome, entry.outcome_reason) == (Outcome.REFUSED_EXISTS, OutcomeReason.TARGET_EXISTS)
    assert entry.current_file_matches_head is None and entry.replace_committed_used is None
    assert result.replace_committed is False and result.head_note is None
    assert calls == []  # a restore without the option spawns no process
    assert (genv.env.workspace / "a.txt").read_bytes() == HEAD_BYTES
    assert grave.manifest().restore_records[0].replace_committed is False


def test_preview_reports_current_file_matches_head_and_note_and_writes_nothing(genv):
    genv.commit({"b.txt": HEAD_BYTES})
    grave = make_grave(genv.env, {"a.txt": EDIT_BYTES, "b.txt": EDIT_BYTES, "c.txt": EDIT_BYTES})
    put(genv.env, "a.txt", HEAD_BYTES)  # untracked, differs in path only: not in HEAD
    put(genv.env, "b.txt", b"b changed\n")  # tracked and modified
    before_blobs, before_manifest = blob_files(), grave.manifest()
    before_files = {p.name: p.read_bytes() for p in genv.env.workspace.iterdir() if p.is_file()}

    plain = restore.preview(grave.event_id)
    flagged = restore.preview(grave.event_id, replace_committed=True)

    # current_file_matches_head is reported with or without the option, the note only with it.
    assert entry_for(plain, "b.txt").current_file_matches_head is False
    assert plain.head_note is None
    assert (entry_for(plain, "b.txt").outcome_reason) == OutcomeReason.TARGET_EXISTS
    assert entry_for(flagged, "a.txt").outcome_reason == OutcomeReason.NOT_IN_HEAD
    assert entry_for(flagged, "c.txt").current_file_matches_head is None  # absent target, nothing to compare
    assert entry_for(flagged, "c.txt").outcome == Outcome.RESTORED_VERIFIED
    assert flagged.head_note is None  # nothing is identical to HEAD here

    # An identical file gets the plain-words note, and the preview predicts the replacement.
    put(genv.env, "b.txt", HEAD_BYTES)
    identical = restore.preview(grave.event_id, ["b.txt"], replace_committed=True)
    entry = entry_for(identical, "b.txt")
    assert entry.outcome == Outcome.RESTORED_VERIFIED and entry.verified is None
    assert entry.current_file_matches_head is True and entry.replace_committed_used is True
    assert identical.identical_to_head == ["b.txt"] and identical.would_displace == ["b.txt"]
    assert identical.head_note == EXACT_HEAD_NOTE
    assert identical.to_dict()["head_note"] == identical.head_note
    assert [(e["current_file_matches_head"], e["matches_head"]) for e in identical.to_dict()["entries"] if e["path"] == "b.txt"] == [(True, True)]

    # Nothing was written: files, blobs and Manifest records are unchanged.
    after_files = {p.name: p.read_bytes() for p in genv.env.workspace.iterdir() if p.is_file()}
    assert after_files == {**before_files, "b.txt": HEAD_BYTES}
    assert blob_files() == before_blobs
    assert grave.manifest().restore_records == before_manifest.restore_records == []


def test_both_flags_replace_identical_under_either_and_others_only_under_overwrite(genv):
    genv.commit({"same.txt": HEAD_BYTES, "diff.txt": HEAD_BYTES})
    grave = make_grave(genv.env, {"same.txt": EDIT_BYTES, "diff.txt": EDIT_BYTES})
    put(genv.env, "diff.txt", b"changed\n")

    result = restore.restore(grave.event_id, overwrite=True, replace_committed=True)

    same, diff = entry_for(result, "same.txt"), entry_for(result, "diff.txt")
    assert same.outcome == diff.outcome == Outcome.RESTORED_VERIFIED
    assert (same.current_file_matches_head, same.replace_committed_used) == (True, True)
    assert (diff.current_file_matches_head, diff.replace_committed_used) == (False, None)
    assert store.read_blob(same.displaced_blob) == HEAD_BYTES
    assert store.read_blob(diff.displaced_blob) == b"changed\n"
    record = grave.manifest().restore_records[0]
    assert record.overwrite is True and record.replace_committed is True


def test_overwrite_alone_still_replaces_without_checking_head(genv, monkeypatch):
    grave = _reset_like_grave(genv)
    calls = []
    real_run = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a) or real_run(*a, **k))

    entry = entry_for(restore.restore(grave.event_id, overwrite=True), "a.txt")

    assert entry.outcome == Outcome.RESTORED_VERIFIED
    assert entry.current_file_matches_head is None and entry.replace_committed_used is None
    assert calls == []


def test_git_missing_is_head_unavailable_and_file_untouched(genv, monkeypatch, tmp_path):
    grave = _reset_like_grave(genv)
    nowhere = tmp_path / "no-git-here"
    nowhere.mkdir()
    monkeypatch.setenv("PATH", str(nowhere))

    result = restore.restore(grave.event_id, replace_committed=True)

    entry = entry_for(result, "a.txt")
    assert (entry.outcome, entry.outcome_reason) == (Outcome.REFUSED_EXISTS, OutcomeReason.HEAD_UNAVAILABLE)
    assert entry.current_file_matches_head is None
    assert (genv.env.workspace / "a.txt").read_bytes() == HEAD_BYTES


def test_git_timeout_is_head_unavailable_and_later_files_skip_git(genv, monkeypatch):
    genv.commit({"a.txt": HEAD_BYTES, "b.txt": HEAD_BYTES})
    grave = make_grave(genv.env, {"a.txt": EDIT_BYTES, "b.txt": EDIT_BYTES})
    monkeypatch.setattr(restore, "GIT_TIMEOUT_SECONDS", 1e-6)

    result = restore.restore(grave.event_id, replace_committed=True)

    for rel in ("a.txt", "b.txt"):
        entry = entry_for(result, rel)
        assert entry.outcome_reason == OutcomeReason.HEAD_UNAVAILABLE and entry.current_file_matches_head is None
        assert (genv.env.workspace / rel).read_bytes() == HEAD_BYTES


def test_file_changed_after_the_head_check_is_refused_without_overwrite(genv, monkeypatch):
    grave = _reset_like_grave(genv)
    target = put(genv.env, "a.txt", b"changed after the check\n")
    # Simulate a check that saw HEAD bytes, while the file now holds other bytes.
    monkeypatch.setattr(
        restore._HeadProber, "probe",
        lambda self, t: restore._HeadProbe(True, "identical", _sha(HEAD_BYTES)),
    )

    result = restore.restore(grave.event_id, replace_committed=True)

    entry = entry_for(result, "a.txt")
    assert (entry.outcome, entry.outcome_reason) == (Outcome.REFUSED_EXISTS, OutcomeReason.TARGET_EXISTS)
    assert entry.current_file_matches_head is False and entry.replace_committed_used is None
    assert entry.displaced_blob is None
    assert target.read_bytes() == b"changed after the check\n"
    assert restore_temp_files(genv.env.workspace) == []


def test_replace_committed_must_be_a_bool(genv):
    grave = _reset_like_grave(genv)
    with pytest.raises(TypeError):
        restore.preview(grave.event_id, replace_committed="yes")
    with pytest.raises(TypeError):
        restore.restore(grave.event_id, replace_committed=1)


def test_old_manifest_without_new_fields_parses_and_unknown_reason_is_rejected(genv):
    grave = _reset_like_grave(genv)
    restore.restore(grave.event_id, replace_committed=True)
    data = manifest.manifest_to_dict(grave.manifest())
    record = data["restore_records"][0]
    del record["replace_committed"]
    for e in record["entries"]:
        del e["current_file_matches_head"], e["matches_head"], e["replace_committed_used"]
    old = manifest.from_json(__import__("json").dumps(data))
    assert old.schema_version == 1
    assert old.restore_records[0].replace_committed is False
    assert old.restore_records[0].entries[0].current_file_matches_head is None
    record["entries"][0]["outcome_reason"] = "not_a_reason"
    with pytest.raises(manifest.ManifestParseError):
        manifest.from_json(__import__("json").dumps(data), "x.json")


def test_end_to_end_git_reset_hard_then_replace_committed(git_repo, reliquary_home, run_hook):
    """Mirrors the failed trials: capture, real `git reset --hard`, then recover."""
    from test_hook import capture_only, run_for_real, write_config

    write_config(reliquary_home, time_budget_ms=10_000)
    head = {"src/a.py": b"head a\n", "src/b.py": b"head b\n", "c.txt": b"head c\n"}
    edits = {rel: data.replace(b"head", b"edited") for rel, data in head.items()}
    git_repo.commit_files(head)
    git_repo.write(edits)
    root = Path(git_repo.path)

    m = capture_only(run_hook, git_repo, "git reset --hard")
    assert m.status == Status.PROTECTED and {c.path for c in m.captured_files} == set(head)
    run_for_real(git_repo, "git reset --hard")
    assert {rel: (root / rel).read_bytes() for rel in head} == head

    # The default restore refuses every file, as in the trials.
    default = restore.preview(m.event_id)
    assert {e.outcome_reason for e in default.entries} == {OutcomeReason.TARGET_EXISTS}

    preview = restore.preview(m.event_id, replace_committed=True)
    assert all(e.current_file_matches_head is True and e.outcome == Outcome.RESTORED_VERIFIED for e in preview.entries)
    assert sorted(preview.identical_to_head) == sorted(head) and preview.head_note
    assert {rel: (root / rel).read_bytes() for rel in head} == head  # preview wrote nothing

    result = restore.restore(m.event_id, replace_committed=True)
    assert result.recorded is True and result.all_selected_verified is True
    for entry in result.entries:
        assert entry.outcome == Outcome.RESTORED_VERIFIED and entry.verified is True
        assert entry.replace_committed_used is True
        assert store.read_blob(entry.displaced_blob) == head[entry.path]
    assert {rel: (root / rel).read_bytes() for rel in head} == edits


# --- Property 70 ------------------------------------------------------------

_P70_NAMES = ["a.txt", "dir/b.bin", "dir/sub/c", "d e.txt", "-dash.txt", "ünï.txt"]
_p70_bytes = st.binary(max_size=24)


@st.composite
def _p70_cases(draw):
    names = draw(st.lists(st.sampled_from(_P70_NAMES), min_size=1, max_size=5, unique=True))
    return [
        {
            "rel": rel,
            "state": draw(st.sampled_from(["identical", "modified", "untracked", "absent"])),
            "head": draw(_p70_bytes),
            "edit": draw(_p70_bytes),
            "other": draw(_p70_bytes),
            "flip": draw(st.booleans()),
        }
        for rel in names
    ]


# Feature: reliquary-core, Property 70: replace_committed replaces exactly the files identical to HEAD
@settings(max_examples=40, deadline=None)
@given(cases=_p70_cases())
def test_property_70_replace_committed_replaces_exactly_files_identical_to_head(cases):
    """**Validates: Requirements 29.1, 29.2, 29.3, 29.4, 29.7, 29.9, 29.12**"""
    with git_env() as g:
        env = g.env
        tracked = [c for c in cases if c["state"] != "untracked"]
        # Always commit something, so HEAD exists even when every file is untracked.
        g.commit({"seed.txt": b"seed\n", **{c["rel"]: c["head"] + b"v0" for c in tracked}}, "first")
        g.commit({"seed.txt": b"seed two\n", **{c["rel"]: c["head"] for c in tracked}}, "second")
        expected = {}  # rel -> (outcome, reason, matches_head, bytes after restore)
        for c in cases:
            rel, head = c["rel"], c["head"]
            modified = (head[:-1] + bytes([head[-1] ^ 1])) if (c["flip"] and head) else head + b"m"
            if c["state"] == "identical":
                expected[rel] = (Outcome.RESTORED_VERIFIED, None, True, c["edit"])
            elif c["state"] == "modified":
                put(env, rel, modified)
                expected[rel] = (Outcome.REFUSED_EXISTS, OutcomeReason.TARGET_EXISTS, False, modified)
            elif c["state"] == "untracked":
                put(env, rel, c["other"])
                expected[rel] = (Outcome.REFUSED_EXISTS, OutcomeReason.NOT_IN_HEAD, False, c["other"])
            else:  # absent: committed, then deleted
                (env.workspace / rel).unlink()
                expected[rel] = (Outcome.RESTORED_VERIFIED, None, None, c["edit"])
        grave = make_grave(env, {c["rel"]: c["edit"] for c in cases})

        def tree():
            return {
                p.relative_to(env.workspace).as_posix(): p.read_bytes()
                for p in env.workspace.rglob("*")
                if p.is_file() and ".git" not in p.relative_to(env.workspace).parts
            }

        before = tree()
        # Without the flag every existing file is refused. A preview writes nothing.
        plain = restore.preview(grave.event_id)
        for c in cases:
            e = entry_for(plain, c["rel"])
            if c["state"] == "absent":
                assert e.outcome == Outcome.RESTORED_VERIFIED
            else:
                assert (e.outcome, e.outcome_reason) == (Outcome.REFUSED_EXISTS, OutcomeReason.TARGET_EXISTS)
        preview = restore.preview(grave.event_id, replace_committed=True)
        assert tree() == before and grave.manifest().restore_records == []

        result = restore.restore(grave.event_id, replace_committed=True)

        assert result.recorded is True
        after = tree()
        for c in cases:
            rel = c["rel"]
            outcome, reason, matches, final = expected[rel]
            e, p = entry_for(result, rel), entry_for(preview, rel)
            assert (e.outcome, e.outcome_reason, e.current_file_matches_head) == (outcome, reason, matches)
            assert (p.outcome, p.outcome_reason, p.current_file_matches_head) == (outcome, reason, matches)  # preview agrees
            assert after[rel] == final
            if outcome == Outcome.RESTORED_VERIFIED:
                assert e.verified is True and _sha(after[rel]) == _sha(c["edit"])
            else:
                assert e.verified is False
            if c["state"] == "identical":
                # The displaced bytes are stored, recorded and readable.
                assert e.replace_committed_used is True and e.displaced_blob == _sha(c["head"])
                assert store.read_blob(e.displaced_blob) == c["head"]
            else:
                assert e.replace_committed_used is None and e.displaced_blob is None
        assert set(result.identical_to_head) == {c["rel"] for c in cases if c["state"] == "identical"}
        record = grave.manifest().restore_records[0]
        assert record.replace_committed is True and len(record.entries) == len(cases)
        for c in cases:  # recorded entries carry the same decision
            rec = next(x for x in record.entries if x.path == c["rel"])
            assert rec.outcome == expected[c["rel"]][0] and rec.current_file_matches_head == expected[c["rel"]][2]

        # Afterwards the default restore refuses every file and leaves the bytes alone.
        settled = tree()
        again = restore.restore(grave.event_id)
        assert {e.outcome for e in again.entries} == {Outcome.REFUSED_EXISTS}
        assert tree() == settled


def test_head_note_text_is_exact_and_has_no_dashes():
    assert manifest.IDENTICAL_TO_HEAD_NOTE == EXACT_HEAD_NOTE
    assert "\u2014" not in EXACT_HEAD_NOTE and "\u2013" not in EXACT_HEAD_NOTE


def test_deprecated_alias_is_present_and_equal_in_every_output(genv):
    grave = _reset_like_grave(genv)
    preview = restore.preview(grave.event_id, replace_committed=True)
    entry = entry_for(preview, "a.txt")
    assert entry.matches_head is entry.current_file_matches_head is True
    d = entry_for_dict(preview.to_dict(), "a.txt")
    assert d["current_file_matches_head"] is True and d["matches_head"] is True
    restore.restore(grave.event_id, replace_committed=True)
    on_disk = manifest.manifest_to_dict(grave.manifest())["restore_records"][0]["entries"][0]
    assert on_disk["current_file_matches_head"] is True and on_disk["matches_head"] is True
    # Both keys are written and read back to an equivalent Manifest (stable round trip).
    first = manifest.from_json(manifest.to_json(grave.manifest()))
    assert manifest.from_json(manifest.to_json(first)) == first


def entry_for_dict(result_dict, path):
    return next(e for e in result_dict["entries"] if e["path"] == path)


def test_old_manifest_with_only_matches_head_parses_and_new_name_wins(genv):
    grave = _reset_like_grave(genv)
    restore.restore(grave.event_id, replace_committed=True)
    data = manifest.manifest_to_dict(grave.manifest())
    e = data["restore_records"][0]["entries"][0]

    del e["current_file_matches_head"]  # older Manifest: only the alias
    assert e["matches_head"] is True
    old = manifest.from_json(json.dumps(data))
    assert old.restore_records[0].entries[0].current_file_matches_head is True

    e["current_file_matches_head"], e["matches_head"] = False, True  # both present: new name wins
    both = manifest.from_json(json.dumps(data))
    assert both.restore_records[0].entries[0].current_file_matches_head is False
    assert both.restore_records[0].entries[0].matches_head is False
