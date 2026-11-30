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
