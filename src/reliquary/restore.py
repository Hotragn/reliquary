"""Restore engine: preview and restore of files captured in a Manifest.

This is the only restore logic in the package. The MCP server, the CLI and the
dashboard call it and add none of their own.

Preview and restore share one decision path, ``_plan_and_maybe_execute``. The
planner decides, for every file of an Event, what a restore would do and
returns one Restore_Entry per file. A preview stops there. A real restore
takes the same plan, carries out the writes, and appends one Restore_Record to
the Manifest, so the outcome a preview predicts and the outcome a restore
records cannot drift apart.

Public API (the only entry points the MCP server and CLI use):
``preview(event_id, paths, overwrite)``, ``restore(event_id, paths, overwrite)``
and ``RestoreResult`` (with ``to_dict()``).

Decision order for a selected Captured_File:

1. The target must resolve inside the Workspace recorded in the Manifest
   (``outside_workspace`` otherwise). The Workspace is never taken from the
   request.
2. An existing target is refused (``refused_exists``) with a reason that names
   its type. Only an existing regular file can be replaced, and only when the
   Overwrite_Flag is set. Links, directories and other types are always refused.
3. A missing Blob gives ``failed`` with ``blob_missing``.
4. Otherwise the file is predicted as ``restored_verified``.

Safety notes:
- Nothing here deletes from the Store. Planning and preview write nothing.
- Errors and entries carry paths, digests, counts and error class names only,
  never file contents.
- SHA-256 verifies file bytes only. Permissions, ownership and timestamps are
  not verified.
"""

from __future__ import annotations

import dataclasses
import hashlib
import itertools
import os
import stat
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path

from . import manifest, store
from .manifest import (
    CapturedFile,
    Outcome,
    OutcomeReason,
    RestoreEntry,
    Status,
)

# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------


@dataclass
class RestoreResult:
    """What a preview or a restore returns.

    ``entries`` holds one Restore_Entry for every Captured_File and every
    Skipped_File of the Event, plus one for each requested path that is neither.
    A preview leaves ``verified`` null on every entry because it writes and
    verifies nothing.

    ``recorded`` is False only when a real restore could not append its
    Restore_Record to the Manifest. A preview and a ``nothing_to_restore``
    result write no record, so nothing was lost and it stays True. When it is
    False, ``message`` says the restore results were not recorded. The files that
    were restored stay restored.

    ``summary`` holds a count for every Outcome value, zero included.
    ``verification_scope_note`` is present in every result and says that
    verification covers file bytes only. ``note`` is ``nothing_to_restore`` for
    an Event with Status NOTHING_AT_RISK and no selection (or any preview).
    Call ``to_dict()`` for a JSON-ready form.

    ``all_selected_verified`` follows Requirement 20.8: true when every selected
    Captured_File has the Outcome ``restored_verified``. On a preview that
    Outcome is a prediction, so read it together with ``is_preview``.

    ``would_displace`` lists the paths whose existing regular file would first
    be captured as a Displaced_Blob and then replaced (overwrite case). It is
    filled on a preview only.
    """

    event_id: str
    is_preview: bool
    overwrite: bool = False
    requested_paths: list[str] | None = None
    entries: list[RestoreEntry] = field(default_factory=list)
    summary: dict[str, int] = field(default_factory=dict)
    all_selected_verified: bool = False
    note: str | None = None
    recorded: bool = True
    message: str | None = None
    would_displace: list[str] = field(default_factory=list)
    verification_scope_note: str = manifest.VERIFICATION_SCOPE_NOTE

    def to_dict(self) -> dict:
        """Return a JSON-serializable dict of the result.

        Enums appear as their string values. The dict holds paths, Outcomes,
        reasons, digests, counts and error class names only, never file
        contents. Keys: ``event_id``, ``is_preview``, ``overwrite``,
        ``requested_paths``, ``entries`` (each with ``path``, ``outcome``,
        ``outcome_reason``, ``verified``, ``error_class``, ``skip_reason_code``,
        ``displaced_blob``, ``leftover_temp_path``), ``summary`` (a count for
        every Outcome), ``all_selected_verified``, ``note``, ``recorded``,
        ``message``, ``would_displace`` and ``verification_scope_note``.
        """
        return {
            "event_id": self.event_id,
            "is_preview": self.is_preview,
            "overwrite": self.overwrite,
            "requested_paths": None if self.requested_paths is None else list(self.requested_paths),
            "entries": [manifest._entry_to_dict(e) for e in self.entries],
            "summary": dict(self.summary),
            "all_selected_verified": self.all_selected_verified,
            "note": self.note,
            "recorded": self.recorded,
            "message": self.message,
            "would_displace": list(self.would_displace),
            "verification_scope_note": self.verification_scope_note,
        }


RECORD_FAILED_MESSAGE = "the restore results were not recorded in the manifest"


# ---------------------------------------------------------------------------
# Containment
# ---------------------------------------------------------------------------


def _is_within(root: str, path: str) -> bool:
    """True when ``path`` equals ``root`` or lies beneath it. Both must be resolved."""
    if path == root:
        return True
    return path.startswith(root.rstrip("/") + "/")


def _resolve_target(workspace: str, rel: str) -> Path | None:
    """Return the absolute target path for a Manifest-relative path, or None.

    None means the path must be refused as ``outside_workspace``. That covers an
    absolute path, a ``..`` component, an empty path, and a parent directory
    that resolves outside the resolved Workspace, including through a symbolic
    link in any ancestor directory.

    ``workspace`` must be the value stored in the Manifest. The returned path is
    built from the resolved parent, so a symlinked ancestor cannot redirect the
    write after this check. The final component is not followed: an existing
    link there is classified and refused by the caller.
    """
    if not isinstance(workspace, str) or not workspace or not os.path.isabs(workspace):
        return None
    if not isinstance(rel, str) or not rel or "\x00" in rel:
        return None
    if rel.startswith("/") or os.path.isabs(rel):
        return None
    parts = rel.split("/")
    if ".." in parts:
        return None
    parts = [p for p in parts if p not in ("", ".")]
    if not parts:
        return None
    try:
        real_ws = os.path.realpath(workspace)
        parent = os.path.realpath(os.path.join(real_ws, *parts[:-1]))
    except (OSError, ValueError, RuntimeError):
        return None
    if not _is_within(real_ws, parent):
        return None
    return Path(parent) / parts[-1]


# Target kinds, as seen without following a final symbolic link.
_ABSENT = "absent"
_FILE = "file"
_SYMLINK = "symlink"
_DIRECTORY = "directory"
_OTHER = "other"
_ERROR = "error"

_REFUSAL_REASON = {
    _FILE: OutcomeReason.TARGET_EXISTS,
    _SYMLINK: OutcomeReason.TARGET_IS_SYMLINK,
    _DIRECTORY: OutcomeReason.TARGET_IS_DIRECTORY,
    _OTHER: OutcomeReason.TARGET_NOT_REGULAR,
}


def _classify_target(target: Path) -> tuple[str, str | None]:
    """Classify what is at ``target`` without following a final symbolic link.

    Returns ``(kind, error_class)``. A dangling link is a ``symlink``. When the
    path cannot be examined (for example an ancestor is a regular file, or a
    directory is not searchable) the kind is ``error`` and ``error_class`` names
    the exception class.
    """
    try:
        mode = os.lstat(target).st_mode
    except FileNotFoundError:
        return _ABSENT, None
    except OSError as exc:
        return _ERROR, type(exc).__name__
    if stat.S_ISLNK(mode):
        return _SYMLINK, None
    if stat.S_ISREG(mode):
        return _FILE, None
    if stat.S_ISDIR(mode):
        return _DIRECTORY, None
    return _OTHER, None


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


@dataclass
class _PendingFile:
    """A selected Captured_File that the plan expects to restore.

    The execution step (task 7.2) works through these. ``entry_index`` points at
    the Restore_Entry in ``_Plan.entries`` that it must update in place.
    """

    entry_index: int
    captured: CapturedFile
    target: Path
    replace_existing: bool  # an existing regular file is there and overwrite is set


@dataclass
class _Plan:
    manifest: manifest.Manifest
    overwrite: bool
    requested: list[str] | None
    entries: list[RestoreEntry]
    pending: list[_PendingFile]
    would_displace: list[str]
    nothing_to_restore: bool


def _entry(
    path: str,
    outcome: Outcome,
    reason: OutcomeReason | None,
    *,
    error_class: str | None = None,
    skip_reason_code=None,
) -> RestoreEntry:
    return RestoreEntry(
        path=path,
        outcome=outcome,
        outcome_reason=reason,
        verified=None,
        error_class=error_class,
        skip_reason_code=skip_reason_code,
    )


def _plan_one(captured: CapturedFile, workspace: str, overwrite: bool):
    """Decide the predicted result for one selected Captured_File.

    Returns ``(entry, target, replace_existing)``. ``target`` and
    ``replace_existing`` are set only when the entry is predicted
    ``restored_verified``.
    """
    path = captured.path
    target = _resolve_target(workspace, path)
    if target is None:
        return _entry(path, Outcome.FAILED, OutcomeReason.OUTSIDE_WORKSPACE), None, False

    kind, error_class = _classify_target(target)
    if kind == _ERROR:
        return (
            _entry(path, Outcome.FAILED, OutcomeReason.WRITE_FAILED, error_class=error_class),
            None,
            False,
        )

    replace_existing = False
    if kind != _ABSENT:
        if kind == _FILE and overwrite:
            replace_existing = True
        else:
            return _entry(path, Outcome.REFUSED_EXISTS, _REFUSAL_REASON[kind]), None, False

    if not store.blob_exists(captured.digest):
        return _entry(path, Outcome.FAILED, OutcomeReason.BLOB_MISSING), None, False

    return _entry(path, Outcome.RESTORED_VERIFIED, None), target, replace_existing


def _build_plan(m: manifest.Manifest, paths: list[str] | None, overwrite: bool, execute: bool) -> _Plan:
    """Build the per-file plan for an Event. Writes nothing.

    One Restore_Entry is produced for every Captured_File and every Skipped_File
    of the Event, in Manifest order, followed by one ``failed`` / ``not_in_grave``
    entry for each requested path that is neither (in request order, without
    duplicates). A list of paths selects exactly those files, so an empty list
    selects nothing. No list selects every file.
    """
    # Requirement 15.8 and 20.7: an Event with nothing at risk has nothing to
    # restore. A preview says so whatever the selection. A restore says so when
    # no selection was given.
    if m.status == Status.NOTHING_AT_RISK and (not execute or paths is None):
        return _Plan(m, overwrite, paths, [], [], [], True)

    selected = None if paths is None else set(paths)

    def is_selected(path: str) -> bool:
        return selected is None or path in selected

    entries: list[RestoreEntry] = []
    pending: list[_PendingFile] = []
    would_displace: list[str] = []
    known: set[str] = set()

    for captured in m.captured_files:
        known.add(captured.path)
        if not is_selected(captured.path):
            entries.append(_entry(captured.path, Outcome.NOT_REQUESTED, OutcomeReason.NOT_SELECTED))
            continue
        entry, target, replace_existing = _plan_one(captured, m.workspace, overwrite)
        if target is not None:
            pending.append(_PendingFile(len(entries), captured, target, replace_existing))
            if replace_existing:
                would_displace.append(captured.path)
        entries.append(entry)

    for skipped in m.skipped_files:
        known.add(skipped.path)
        if not is_selected(skipped.path):
            entries.append(_entry(skipped.path, Outcome.NOT_REQUESTED, OutcomeReason.NOT_SELECTED))
        else:
            entries.append(
                _entry(
                    skipped.path,
                    Outcome.FAILED,
                    OutcomeReason.NOT_CAPTURED,
                    skip_reason_code=skipped.reason_code,
                )
            )

    if paths is not None:
        for path in dict.fromkeys(paths):
            if path not in known:
                entries.append(_entry(path, Outcome.FAILED, OutcomeReason.NOT_IN_GRAVE))

    return _Plan(m, overwrite, paths, entries, pending, would_displace, False)


# ---------------------------------------------------------------------------
# Result building
# ---------------------------------------------------------------------------


def _summarize(entries: list[RestoreEntry]) -> dict[str, int]:
    """Count entries per Outcome. Every Outcome value is present, zero included."""
    counts = {o.value: 0 for o in Outcome}
    for entry in entries:
        counts[Outcome(entry.outcome).value] += 1
    return counts


def _all_selected_verified(plan: _Plan) -> bool:
    """True when every selected Captured_File has the Outcome ``restored_verified``."""
    selected = None if plan.requested is None else set(plan.requested)
    captured_paths = {c.path for c in plan.manifest.captured_files}
    for entry in plan.entries:
        if entry.path not in captured_paths:
            continue
        if selected is not None and entry.path not in selected:
            continue
        if entry.outcome != Outcome.RESTORED_VERIFIED:
            return False
    return True


def _build_result(plan: _Plan, is_preview: bool) -> RestoreResult:
    result = RestoreResult(
        event_id=plan.manifest.event_id,
        is_preview=is_preview,
        overwrite=plan.overwrite,
        requested_paths=None if plan.requested is None else list(plan.requested),
        entries=plan.entries,
        summary=_summarize(plan.entries),
        all_selected_verified=_all_selected_verified(plan),
        would_displace=list(plan.would_displace) if is_preview else [],
    )
    if plan.nothing_to_restore:
        result.note = manifest.NOTE_NOTHING_TO_RESTORE
    return result


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

_tmp_counter = itertools.count()
_TMP_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class _NotRegularFile(OSError):
    """The file to displace is no longer a regular file."""


class _PlacementMismatch(Exception):
    """A copied file did not hash to the recorded digest after placement."""


def _tmp_path(directory: Path) -> Path:
    """Name for a temp file in ``directory``. Independent of the target name."""
    return directory / f".reliquary-restore-{os.getpid()}-{next(_tmp_counter)}.tmp"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _remove_own_temp(tmp: Path) -> str | None:
    """Remove a temp file this restore created.

    Returns None on success and the path as a string when it is left behind.
    This is not a Store deletion: the temp file is not a Blob or a Manifest.
    """
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        return None
    except OSError:
        return str(tmp)
    return None


def _apply_metadata(path: Path, captured: CapturedFile) -> None:
    """Apply the recorded mode and mtime, best effort. Never verified, never raises."""
    try:
        os.chmod(path, stat.S_IMODE(int(captured.mode)) & 0o777)
    except Exception:
        pass
    try:
        ts = datetime.fromisoformat(captured.mtime).timestamp()
        os.utime(path, (ts, ts))
    except Exception:
        pass


def _fail(
    entry: RestoreEntry,
    outcome: Outcome,
    reason: OutcomeReason,
    error_class: str | None = None,
) -> None:
    entry.outcome = outcome
    entry.outcome_reason = reason
    entry.verified = False
    entry.error_class = error_class


def _succeed(entry: RestoreEntry) -> None:
    entry.outcome = Outcome.RESTORED_VERIFIED
    entry.outcome_reason = None
    entry.verified = True
    entry.error_class = None


def _capture_displaced(target: Path) -> str:
    """Copy the existing regular file at ``target`` into the Store, return its digest."""
    fd = os.open(target, os.O_RDONLY | _NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise _NotRegularFile("target is not a regular file")
        data = handle.read()
    return store.write_blob(data)


def _place_exclusive(tmp: Path, target: Path, data: bytes, expected: str, captured: CapturedFile) -> None:
    """Put the verified temp file at ``target`` only if nothing is there.

    A hard link fails with FileExistsError when the target exists, which makes
    the placement atomic and non-clobbering. If the file system cannot link, the
    bytes are written to an exclusively created target and hashed again. Raises
    FileExistsError when the target appears, ``_PlacementMismatch`` when the
    fallback copy does not verify, and OSError otherwise.
    """
    try:
        os.link(tmp, target)
        return
    except FileExistsError:
        raise
    except OSError:
        pass
    fd = os.open(target, _TMP_FLAGS, 0o600)  # FileExistsError propagates untouched
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if _sha256_file(target) != expected:
            raise _PlacementMismatch()
    except BaseException:
        try:
            os.unlink(target)  # our own exclusively created file
        except OSError:
            pass
        raise
    _apply_metadata(target, captured)


def _refuse(entry: RestoreEntry, kind: str) -> None:
    entry.outcome = Outcome.REFUSED_EXISTS
    entry.outcome_reason = _REFUSAL_REASON.get(kind, OutcomeReason.TARGET_EXISTS)
    entry.verified = False
    entry.error_class = None


def _restore_one(plan: _Plan, pending: _PendingFile) -> None:
    """Restore one file and update its Restore_Entry in place."""
    entry = plan.entries[pending.entry_index]
    captured = pending.captured
    workspace = plan.manifest.workspace

    # Decide again at execution time: the file system may have changed since planning.
    target = _resolve_target(workspace, captured.path)
    if target is None:
        _fail(entry, Outcome.FAILED, OutcomeReason.OUTSIDE_WORKSPACE)
        return
    kind, error_class = _classify_target(target)
    replace = False
    if kind == _ERROR:
        _fail(entry, Outcome.FAILED, OutcomeReason.WRITE_FAILED, error_class)
        return
    if kind == _FILE and plan.overwrite:
        replace = True
    elif kind != _ABSENT:
        _refuse(entry, kind)
        return

    try:
        data = store.read_blob(captured.digest)
    except (FileNotFoundError, ValueError):
        _fail(entry, Outcome.FAILED, OutcomeReason.BLOB_MISSING)
        return
    except OSError as exc:
        _fail(entry, Outcome.FAILED, OutcomeReason.WRITE_FAILED, type(exc).__name__)
        return

    try:
        os.makedirs(target.parent, exist_ok=True)
    except OSError as exc:
        _fail(entry, Outcome.FAILED, OutcomeReason.WRITE_FAILED, type(exc).__name__)
        return
    if _resolve_target(workspace, captured.path) != target:
        _fail(entry, Outcome.FAILED, OutcomeReason.OUTSIDE_WORKSPACE)
        return

    # Write to a temp file next to the target and verify the bytes on disk.
    tmp = _tmp_path(target.parent)
    created = False
    try:
        fd = os.open(tmp, _TMP_FLAGS, 0o600)
        created = True
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        actual = _sha256_file(tmp)
    except OSError as exc:
        _fail(entry, Outcome.FAILED, OutcomeReason.WRITE_FAILED, type(exc).__name__)
        if created:
            entry.leftover_temp_path = _remove_own_temp(tmp)
        return

    if actual != captured.digest:
        _fail(entry, Outcome.RESTORED_HASH_MISMATCH, OutcomeReason.HASH_MISMATCH)
        entry.leftover_temp_path = _remove_own_temp(tmp)
        return

    _apply_metadata(tmp, captured)

    if replace:
        try:
            entry.displaced_blob = _capture_displaced(target)
        except Exception as exc:
            _fail(entry, Outcome.FAILED, OutcomeReason.OVERWRITE_CAPTURE_FAILED, type(exc).__name__)
            entry.leftover_temp_path = _remove_own_temp(tmp)
            return
        kind, _ = _classify_target(target)
        if kind != _FILE:
            entry.leftover_temp_path = _remove_own_temp(tmp)
            if kind == _ABSENT:
                _fail(entry, Outcome.FAILED, OutcomeReason.WRITE_FAILED, "TargetChanged")
            else:
                _refuse(entry, kind)
            return
        try:
            os.replace(tmp, target)  # the temp file is consumed by the rename
        except OSError as exc:
            _fail(entry, Outcome.FAILED, OutcomeReason.WRITE_FAILED, type(exc).__name__)
            entry.leftover_temp_path = _remove_own_temp(tmp)
            return
        _succeed(entry)
        return

    try:
        _place_exclusive(tmp, target, data, captured.digest, captured)
    except FileExistsError:
        kind, _ = _classify_target(target)
        _refuse(entry, kind)
    except _PlacementMismatch:
        _fail(entry, Outcome.RESTORED_HASH_MISMATCH, OutcomeReason.HASH_MISMATCH)
    except OSError as exc:
        _fail(entry, Outcome.FAILED, OutcomeReason.WRITE_FAILED, type(exc).__name__)
    else:
        _succeed(entry)
    entry.leftover_temp_path = _remove_own_temp(tmp)


def _execute_plan(plan: _Plan) -> None:
    """Carry out the writes of a plan and update its entries in place.

    Every entry that was attempted and did not end as ``restored_verified`` gets
    ``verified`` False. ``not_requested`` entries stay null because nothing was
    attempted. Nothing is deleted from the Store.
    """
    for entry in plan.entries:
        if entry.outcome not in (Outcome.NOT_REQUESTED, Outcome.RESTORED_VERIFIED):
            entry.verified = False
    for pending in plan.pending:
        try:
            _restore_one(plan, pending)
        except Exception as exc:  # last resort: record, never raise past one file
            _fail(
                plan.entries[pending.entry_index],
                Outcome.FAILED,
                OutcomeReason.WRITE_FAILED,
                type(exc).__name__,
            )


# ---------------------------------------------------------------------------
# Shared entry point
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    """Current UTC time as ISO 8601 with a trailing Z."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _build_record(plan: _Plan) -> manifest.RestoreRecord:
    """Build the Restore_Record for a finished restore.

    The record holds one Restore_Entry for every file in the result, including
    each ``not_requested`` file. Entries are copied so the record and the result
    do not share mutable objects.
    """
    return manifest.RestoreRecord(
        restore_id=manifest.new_event_id(),
        created_at=_utc_now(),
        overwrite=plan.overwrite,
        requested_paths=None if plan.requested is None else list(plan.requested),
        summary=_summarize(plan.entries),
        entries=[dataclasses.replace(e) for e in plan.entries],
    )


def _write_back(plan: _Plan, result: RestoreResult) -> None:
    """Append the Restore_Record to the Manifest and set ``recorded`` on the result.

    The Manifest write is atomic and leaves the Captured_File, Skipped_File and
    earlier Restore_Record data unchanged (``manifest.append_restore_record``).
    A failure never raises and never undoes the restore. The result then says
    the restore results were not recorded.
    """
    try:
        ok = manifest.append_restore_record(plan.manifest.event_id, _build_record(plan))
    except Exception:
        ok = False
    result.recorded = bool(ok)
    if not ok:
        result.message = RECORD_FAILED_MESSAGE


def _plan_and_maybe_execute(
    event_id: str,
    paths: list[str] | None,
    overwrite: bool,
    execute: bool,
) -> RestoreResult:
    """Plan a restore and, when ``execute`` is true, carry it out and record it.

    Preview (``execute=False``) and restore (``execute=True``) both go through
    here so they share every decision. A preview writes nothing, appends no
    Restore_Record and leaves ``verified`` null. A real restore appends exactly
    one Restore_Record, except for the ``nothing_to_restore`` short circuit,
    which does nothing and appends none.

    Raises ``manifest.ManifestNotFoundError`` (naming the Event_Id) when the
    Event has no Manifest, and ``manifest.ManifestParseError`` (naming the file)
    when the Manifest cannot be read. Both are raised before any file operation.
    Raises ``TypeError`` for an ``overwrite`` that is not a bool or ``paths`` that
    is not None or a list of strings.
    """
    if not isinstance(overwrite, bool):
        raise TypeError("overwrite must be a bool")
    if paths is not None:
        if isinstance(paths, (str, bytes)) or not all(isinstance(p, str) for p in paths):
            raise TypeError("paths must be None or a list of strings")
        paths = list(paths)

    m = manifest.read(event_id)
    plan = _build_plan(m, paths, overwrite, execute)
    if execute and not plan.nothing_to_restore:
        _execute_plan(plan)
    result = _build_result(plan, is_preview=not execute)
    if execute and not plan.nothing_to_restore:
        # The summary and all_selected_verified above are final: they were built
        # after execution from the entries as they now stand.
        _write_back(plan, result)
    return result


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def preview(event_id: str, paths: list[str] | None = None, overwrite: bool = False) -> RestoreResult:
    """Predict what ``restore`` would do for an Event, changing nothing.

    ``paths`` limits the selection to those Workspace-relative paths, None
    selects every Captured_File. ``overwrite`` predicts the Overwrite_Flag case.
    Every file in the Workspace, every Blob and every Manifest stays unchanged
    and no Restore_Record is appended. ``verified`` is None on every entry.

    Raises ``manifest.ManifestNotFoundError`` or ``manifest.ManifestParseError``
    for an Event that cannot be read, and ``TypeError`` for bad argument types.
    """
    return _plan_and_maybe_execute(event_id, paths, overwrite, execute=False)


def restore(event_id: str, paths: list[str] | None = None, overwrite: bool = False) -> RestoreResult:
    """Restore the captured files of an Event and record the result in its Manifest.

    Never overwrites an existing file unless ``overwrite`` is True, and then only
    an existing regular file, whose bytes are captured as a Displaced_Blob first.
    Every restored file is verified against its recorded SHA-256 digest. Exactly
    one Restore_Record is appended to the Manifest. When that cannot be done the
    result has ``recorded`` False and a message, and the restore itself stands.

    Raises the same errors as ``preview``, always before any file operation.
    """
    return _plan_and_maybe_execute(event_id, paths, overwrite, execute=True)
