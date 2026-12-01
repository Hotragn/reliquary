"""Manifest schema, closed-set enums, serialization and status computation.

One Manifest is written per Event. It is the core artifact: it records what a
destructive command could have destroyed, what was captured, what was skipped
and why, and what every restore did.

A Manifest never holds file contents. Only paths, sizes, digests, modes,
timestamps, command text, counts, status values and reason codes appear here.

This module depends on the standard library only. It does not import
``detect`` (pattern ids are plain strings). It imports ``store`` for paths and
private file modes only. It also holds the pieces the hook, the CLI and the MCP
server share: event ids, atomic Manifest IO, Workspace lookup and listing.
Manifest files are never deleted here; only ``store.prune`` does that.
"""

from __future__ import annotations

import itertools
import json
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from . import store

SCHEMA_VERSION = 1

# Shared user-facing texts. The CLI and the MCP server both read these so that
# neither needs to import the other, and so the wording cannot drift.
NOTHING_AT_RISK_TEXT = "no files were at risk, nothing was captured"
NOTHING_TO_RESTORE_TEXT = "no files were at risk, nothing to restore"
VERIFICATION_SCOPE_NOTE = "SHA-256 verifies file bytes only"
IDENTICAL_TO_HEAD_NOTE = (
    "The file on disk now is identical to the last commit. The captured copy "
    "holds your uncommitted version. Restoring with replace_committed swaps "
    "them, and the committed version stays in git."
)

# Status_Reason code and restore note that go with NOTHING_AT_RISK.
REASON_NO_CANDIDATES = "no_candidates"
NOTE_NOTHING_TO_RESTORE = "nothing_to_restore"


# ---------------------------------------------------------------------------
# Closed sets
# ---------------------------------------------------------------------------


class Status(str, Enum):
    PROTECTED = "PROTECTED"
    PARTIAL = "PARTIAL"
    NOT_PROTECTED = "NOT_PROTECTED"
    NOTHING_AT_RISK = "NOTHING_AT_RISK"


class ReasonCode(str, Enum):
    TOO_LARGE = "too_large"
    EVENT_SIZE_CAP = "event_size_cap"
    IGNORED = "ignored"
    UNREADABLE = "unreadable"
    OUTSIDE_WORKSPACE = "outside_workspace"
    SYMLINK = "symlink"
    NOT_REGULAR_FILE = "not_regular_file"
    GIT_INTERNAL = "git_internal"
    WRITE_FAILED = "write_failed"
    TIME_BUDGET = "time_budget"
    UNRESOLVABLE_TARGET = "unresolvable_target"


class Outcome(str, Enum):
    RESTORED_VERIFIED = "restored_verified"
    RESTORED_HASH_MISMATCH = "restored_hash_mismatch"
    REFUSED_EXISTS = "refused_exists"
    NOT_REQUESTED = "not_requested"
    FAILED = "failed"


class OutcomeReason(str, Enum):
    TARGET_EXISTS = "target_exists"
    TARGET_IS_SYMLINK = "target_is_symlink"
    TARGET_IS_DIRECTORY = "target_is_directory"
    TARGET_NOT_REGULAR = "target_not_regular"
    OUTSIDE_WORKSPACE = "outside_workspace"
    BLOB_MISSING = "blob_missing"
    WRITE_FAILED = "write_failed"
    OVERWRITE_CAPTURE_FAILED = "overwrite_capture_failed"
    HASH_MISMATCH = "hash_mismatch"
    NOT_SELECTED = "not_selected"
    NOT_CAPTURED = "not_captured"
    NOT_IN_GRAVE = "not_in_grave"
    NOT_IN_HEAD = "not_in_head"  # replace_committed: git HEAD has no regular file at the path
    HEAD_UNAVAILABLE = "head_unavailable"  # replace_committed: git could not answer


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ManifestParseError(ValueError):
    """A Manifest could not be parsed.

    Names the file path and the offending value or field. The message never
    contains more than a short, truncated rendering of the offending value.
    """

    def __init__(self, path: str, reason: str, value: object = None) -> None:
        self.path = path
        self.reason = reason
        self.value = value
        text = f"{path}: {reason}"
        if value is not None:
            text += f": {_short_repr(value)}"
        super().__init__(text)


def _short_repr(value: object, limit: int = 80) -> str:
    text = repr(value)
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class CapturedFile:
    path: str  # relative to the Workspace
    digest: str  # SHA-256 hex of the copied bytes
    size: int
    mode: int
    mtime: str  # UTC ISO 8601


@dataclass
class SkippedFile:
    path: str
    reason_code: ReasonCode


@dataclass
class StatusReason:
    code: str  # e.g. "no_candidates", "parse_failure", "internal_error:<ExcClass>"
    message: str
    detail: str | None = None  # e.g. an offending field or token, never file content


@dataclass
class RestoreEntry:
    path: str
    outcome: Outcome
    outcome_reason: OutcomeReason | None = None  # None iff RESTORED_VERIFIED
    verified: bool | None = None  # None on preview, true or false on a real restore
    error_class: str | None = None
    skip_reason_code: ReasonCode | None = None  # set when reason is NOT_CAPTURED
    displaced_blob: str | None = None  # sha256 digest, set when an existing file was replaced
    leftover_temp_path: str | None = None  # set when a temp file could not be removed
    # Head_Match (Requirement 29). Both are optional so older Manifests still parse.
    # current_file_matches_head is about the file on disk now, not the captured copy.
    # true or false when git answered, None when not checked or not applicable.
    current_file_matches_head: bool | None = None
    replace_committed_used: bool | None = None  # true when replace_committed authorized the replacement

    @property
    def matches_head(self) -> bool | None:
        """Deprecated alias of ``current_file_matches_head``, removed in the next version."""
        return self.current_file_matches_head

    @matches_head.setter
    def matches_head(self, value: bool | None) -> None:
        self.current_file_matches_head = value


@dataclass
class RestoreRecord:
    restore_id: str
    created_at: str
    overwrite: bool
    requested_paths: list[str] | None
    summary: dict[str, int]  # count per Outcome value
    entries: list[RestoreEntry] = field(default_factory=list)
    replace_committed: bool = False  # optional on disk, absent means false


@dataclass(kw_only=True)
class Manifest:
    event_id: str
    created_at: str  # UTC ISO 8601
    command: str
    workspace: str
    status: Status
    schema_version: int = SCHEMA_VERSION
    pattern_ids: list[str] = field(default_factory=list)
    tool_name: str | None = None
    hook_event_name: str | None = None
    session_id: str | None = None
    raw_tool_input_cwd: object = None
    raw_top_level_cwd: object = None
    base_cwd_source: str = "process_cwd"  # "tool_input.cwd" | "top_level_cwd" | "process_cwd"
    base_cwd: str | None = None
    effective_cwd: str | None = None
    git_root: str | None = None
    status_reasons: list[StatusReason] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)
    captured_files: list[CapturedFile] = field(default_factory=list)
    skipped_files: list[SkippedFile] = field(default_factory=list)
    restore_records: list[RestoreRecord] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Status computation
# ---------------------------------------------------------------------------


def compute_status(candidates: int, captured: int, skipped: int, failed: bool) -> Status:
    """Return the Status as a pure function of the final counts.

    ``candidates`` must equal ``captured + skipped`` (Requirement 13.6). Counts
    that violate that rule are a programming error and raise ``ValueError``, so
    an inconsistent tally can never be turned into a safety claim.

    - failure                                        -> NOT_PROTECTED
    - no failure, zero candidates                    -> NOTHING_AT_RISK
    - no failure, every candidate captured           -> PROTECTED
    - no failure, candidates but nothing captured    -> NOT_PROTECTED
    - no failure, some captured and some skipped     -> PARTIAL
    """
    if min(candidates, captured, skipped) < 0:
        raise ValueError("counts must not be negative")
    if candidates != captured + skipped:
        raise ValueError("candidates must equal captured plus skipped")
    if failed:
        return Status.NOT_PROTECTED
    if candidates == 0:
        return Status.NOTHING_AT_RISK
    if captured == candidates:
        return Status.PROTECTED
    if captured == 0:
        return Status.NOT_PROTECTED
    return Status.PARTIAL


def check_status_reasons(status: Status | str, reasons: list[StatusReason]) -> None:
    """Raise ``ValueError`` if ``reasons`` is not acceptable for ``status``.

    Every Status except PROTECTED needs at least one Status_Reason with a code.
    NOTHING_AT_RISK needs the code ``no_candidates``.
    """
    status = Status(status)
    if status is Status.PROTECTED:
        return
    if not any(r.code for r in reasons):
        raise ValueError(f"status {status.value} requires at least one status reason with a code")
    if status is Status.NOTHING_AT_RISK and not any(r.code == REASON_NO_CANDIDATES for r in reasons):
        raise ValueError(f"status NOTHING_AT_RISK requires the reason code {REASON_NO_CANDIDATES}")


def no_candidates_reason() -> StatusReason:
    """The Status_Reason that accompanies NOTHING_AT_RISK."""
    return StatusReason(code=REASON_NO_CANDIDATES, message=NOTHING_AT_RISK_TEXT)


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def _enum_value(value: object) -> object:
    return value.value if isinstance(value, Enum) else value


def _status_reason_to_dict(r: StatusReason) -> dict:
    return {"code": r.code, "message": r.message, "detail": r.detail}


def _captured_to_dict(c: CapturedFile) -> dict:
    return {"path": c.path, "digest": c.digest, "size": c.size, "mode": c.mode, "mtime": c.mtime}


def _skipped_to_dict(s: SkippedFile) -> dict:
    return {"path": s.path, "reason_code": ReasonCode(s.reason_code).value}


def _entry_to_dict(e: RestoreEntry) -> dict:
    return {
        "path": e.path,
        "outcome": Outcome(e.outcome).value,
        "outcome_reason": None if e.outcome_reason is None else OutcomeReason(e.outcome_reason).value,
        "verified": e.verified,
        "error_class": e.error_class,
        "skip_reason_code": None if e.skip_reason_code is None else ReasonCode(e.skip_reason_code).value,
        "displaced_blob": e.displaced_blob,
        "leftover_temp_path": e.leftover_temp_path,
        "current_file_matches_head": e.current_file_matches_head,
        # Deprecated alias, same value, removed in the next version (Requirement 29.18).
        "matches_head": e.current_file_matches_head,
        "replace_committed_used": e.replace_committed_used,
    }


def _record_to_dict(r: RestoreRecord) -> dict:
    return {
        "restore_id": r.restore_id,
        "created_at": r.created_at,
        "overwrite": r.overwrite,
        "requested_paths": None if r.requested_paths is None else list(r.requested_paths),
        "summary": dict(r.summary),
        "entries": [_entry_to_dict(e) for e in r.entries],
        "replace_committed": r.replace_committed,
    }


def manifest_to_dict(m: Manifest) -> dict:
    """Return the JSON-ready dict for a Manifest, enums as their string values."""
    return {
        "schema_version": m.schema_version,
        "event_id": m.event_id,
        "created_at": m.created_at,
        "command": m.command,
        "pattern_ids": list(m.pattern_ids),
        "tool_name": m.tool_name,
        "hook_event_name": m.hook_event_name,
        "session_id": m.session_id,
        "raw_tool_input_cwd": m.raw_tool_input_cwd,
        "raw_top_level_cwd": m.raw_top_level_cwd,
        "base_cwd_source": m.base_cwd_source,
        "base_cwd": m.base_cwd,
        "effective_cwd": m.effective_cwd,
        "git_root": m.git_root,
        "workspace": m.workspace,
        "status": Status(m.status).value,
        "status_reasons": [_status_reason_to_dict(r) for r in m.status_reasons],
        "warnings": list(m.warnings),
        "candidates": list(m.candidates),
        "captured_files": [_captured_to_dict(c) for c in m.captured_files],
        "skipped_files": [_skipped_to_dict(s) for s in m.skipped_files],
        "restore_records": [_record_to_dict(r) for r in m.restore_records],
    }


def to_json(manifest: Manifest) -> str:
    """Serialize a Manifest to JSON text.

    Raises ``ValueError`` if the Status does not come with the Status_Reasons it
    requires, so a non-PROTECTED Manifest can never be written without a reason.
    """
    check_status_reasons(manifest.status, manifest.status_reasons)
    return json.dumps(manifest_to_dict(manifest), indent=2)


# --- parsing helpers -------------------------------------------------------


class _Ctx:
    """Carries the file path so every error can name it."""

    def __init__(self, path: str) -> None:
        self.path = path

    def err(self, reason: str, value: object = None) -> ManifestParseError:
        return ManifestParseError(self.path, reason, value)

    def obj(self, value: object, where: str) -> dict:
        if not isinstance(value, dict):
            raise self.err(f"{where} must be a JSON object", value)
        return value

    def get(self, d: dict, key: str, where: str, *, required: bool = True, default: object = None) -> object:
        if key not in d:
            if required:
                raise self.err(f"missing field {where}{key}")
            return default
        return d[key]

    def str_(self, d: dict, key: str, where: str, *, required: bool = True, nullable: bool = False) -> str | None:
        v = self.get(d, key, where, required=required, default=None)
        if v is None and (nullable or not required):
            return None
        if not isinstance(v, str):
            raise self.err(f"field {where}{key} must be a string", v)
        return v

    def int_(self, d: dict, key: str, where: str) -> int:
        v = self.get(d, key, where)
        if isinstance(v, bool) or not isinstance(v, int):
            raise self.err(f"field {where}{key} must be an integer", v)
        return v

    def bool_(self, d: dict, key: str, where: str, *, nullable: bool = False, required: bool = True) -> bool | None:
        v = self.get(d, key, where, required=required, default=None)
        if v is None and (nullable or not required):
            return None
        if not isinstance(v, bool):
            raise self.err(f"field {where}{key} must be a boolean", v)
        return v

    def str_list(self, d: dict, key: str, where: str, *, required: bool = False, nullable: bool = False) -> list[str] | None:
        v = self.get(d, key, where, required=required, default=None)
        if v is None:
            if nullable:
                return None
            if required:
                raise self.err(f"field {where}{key} must be a list of strings", v)
            return []
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise self.err(f"field {where}{key} must be a list of strings", v)
        return list(v)

    def enum(self, cls: type[Enum], value: object, what: str) -> Enum:
        try:
            return cls(value)
        except (ValueError, TypeError):
            raise self.err(f"unknown {what}", value) from None

    def items(self, d: dict, key: str, where: str) -> list:
        v = self.get(d, key, where, required=False, default=None)
        if v is None:
            return []
        if not isinstance(v, list):
            raise self.err(f"field {where}{key} must be a list", v)
        return v


def _parse_status_reason(ctx: _Ctx, raw: object) -> StatusReason:
    d = ctx.obj(raw, "status_reasons entry")
    return StatusReason(
        code=ctx.str_(d, "code", "status_reasons.") or "",
        message=ctx.str_(d, "message", "status_reasons.") or "",
        detail=ctx.str_(d, "detail", "status_reasons.", required=False, nullable=True),
    )


def _parse_captured(ctx: _Ctx, raw: object) -> CapturedFile:
    d = ctx.obj(raw, "captured_files entry")
    return CapturedFile(
        path=ctx.str_(d, "path", "captured_files.") or "",
        digest=ctx.str_(d, "digest", "captured_files.") or "",
        size=ctx.int_(d, "size", "captured_files."),
        mode=ctx.int_(d, "mode", "captured_files."),
        mtime=ctx.str_(d, "mtime", "captured_files.") or "",
    )


def _parse_skipped(ctx: _Ctx, raw: object) -> SkippedFile:
    d = ctx.obj(raw, "skipped_files entry")
    code = ctx.enum(ReasonCode, ctx.get(d, "reason_code", "skipped_files."), "reason_code")
    return SkippedFile(path=ctx.str_(d, "path", "skipped_files.") or "", reason_code=code)  # type: ignore[arg-type]


def _parse_entry(ctx: _Ctx, raw: object) -> RestoreEntry:
    d = ctx.obj(raw, "restore entry")
    outcome = ctx.enum(Outcome, ctx.get(d, "outcome", "entries."), "outcome")
    reason_raw = ctx.get(d, "outcome_reason", "entries.", required=False, default=None)
    reason = None if reason_raw is None else ctx.enum(OutcomeReason, reason_raw, "outcome_reason")
    skip_raw = ctx.get(d, "skip_reason_code", "entries.", required=False, default=None)
    skip = None if skip_raw is None else ctx.enum(ReasonCode, skip_raw, "skip_reason_code")
    # The new key wins when both are present. An older Manifest holds only the alias.
    head_key = "current_file_matches_head" if "current_file_matches_head" in d else "matches_head"
    head_match = ctx.bool_(d, head_key, "entries.", nullable=True, required=False)
    return RestoreEntry(
        path=ctx.str_(d, "path", "entries.") or "",
        outcome=outcome,  # type: ignore[arg-type]
        outcome_reason=reason,  # type: ignore[arg-type]
        verified=ctx.bool_(d, "verified", "entries.", nullable=True, required=False),
        error_class=ctx.str_(d, "error_class", "entries.", required=False, nullable=True),
        skip_reason_code=skip,  # type: ignore[arg-type]
        displaced_blob=ctx.str_(d, "displaced_blob", "entries.", required=False, nullable=True),
        leftover_temp_path=ctx.str_(d, "leftover_temp_path", "entries.", required=False, nullable=True),
        current_file_matches_head=head_match,
        replace_committed_used=ctx.bool_(d, "replace_committed_used", "entries.", nullable=True, required=False),
    )


def _parse_record(ctx: _Ctx, raw: object) -> RestoreRecord:
    d = ctx.obj(raw, "restore_records entry")
    summary_raw = ctx.get(d, "summary", "restore_records.", required=False, default={})
    summary = ctx.obj(summary_raw, "restore_records.summary")
    for k, v in summary.items():
        if isinstance(v, bool) or not isinstance(v, int):
            raise ctx.err(f"summary count for {k!r} must be an integer", v)
    return RestoreRecord(
        restore_id=ctx.str_(d, "restore_id", "restore_records.") or "",
        created_at=ctx.str_(d, "created_at", "restore_records.") or "",
        overwrite=bool(ctx.bool_(d, "overwrite", "restore_records.")),
        requested_paths=ctx.str_list(d, "requested_paths", "restore_records.", nullable=True),
        summary=dict(summary),
        entries=[_parse_entry(ctx, e) for e in ctx.items(d, "entries", "restore_records.")],
        replace_committed=bool(ctx.bool_(d, "replace_committed", "restore_records.", required=False)),
    )


def from_json(text: str, path: str = "<string>") -> Manifest:
    """Parse Manifest JSON text.

    ``path`` is the file the text came from and is named in every error. Raises
    ``ManifestParseError`` for invalid JSON, a non-object document, an
    unsupported ``schema_version``, a ``status``, ``outcome``, ``outcome_reason``
    or ``reason_code`` outside its closed set, or a missing or mistyped field.
    """
    ctx = _Ctx(path)
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ctx.err(f"invalid JSON ({type(exc).__name__})") from None
    d = ctx.obj(data, "manifest")

    version = d.get("schema_version")
    if isinstance(version, bool) or version != SCHEMA_VERSION:
        raise ctx.err("unsupported schema_version", version)

    status = ctx.enum(Status, ctx.get(d, "status", ""), "status")

    return Manifest(
        schema_version=SCHEMA_VERSION,
        event_id=ctx.str_(d, "event_id", "") or "",
        created_at=ctx.str_(d, "created_at", "") or "",
        command=ctx.str_(d, "command", "") or "",
        pattern_ids=ctx.str_list(d, "pattern_ids", "") or [],
        tool_name=ctx.str_(d, "tool_name", "", required=False, nullable=True),
        hook_event_name=ctx.str_(d, "hook_event_name", "", required=False, nullable=True),
        session_id=ctx.str_(d, "session_id", "", required=False, nullable=True),
        raw_tool_input_cwd=d.get("raw_tool_input_cwd"),
        raw_top_level_cwd=d.get("raw_top_level_cwd"),
        base_cwd_source=ctx.str_(d, "base_cwd_source", "", required=False) or "process_cwd",
        base_cwd=ctx.str_(d, "base_cwd", "", required=False, nullable=True),
        effective_cwd=ctx.str_(d, "effective_cwd", "", required=False, nullable=True),
        git_root=ctx.str_(d, "git_root", "", required=False, nullable=True),
        workspace=ctx.str_(d, "workspace", "") or "",
        status=status,  # type: ignore[arg-type]
        status_reasons=[_parse_status_reason(ctx, r) for r in ctx.items(d, "status_reasons", "")],
        warnings=ctx.str_list(d, "warnings", "") or [],
        candidates=ctx.str_list(d, "candidates", "") or [],
        captured_files=[_parse_captured(ctx, c) for c in ctx.items(d, "captured_files", "")],
        skipped_files=[_parse_skipped(ctx, s) for s in ctx.items(d, "skipped_files", "")],
        restore_records=[_parse_record(ctx, r) for r in ctx.items(d, "restore_records", "")],
    )


# ---------------------------------------------------------------------------
# Event ids
# ---------------------------------------------------------------------------

_ID_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")
_ID_MAX_LEN = 200
_last_id_ns = 0
_tmp_counter = itertools.count()


def new_event_id() -> str:
    """Return a new Event_Id that sorts in creation order.

    Format: ``YYYYMMDDTHHMMSS`` + 9 digit nanosecond fraction + ``Z`` + ``-`` +
    8 random hex characters, all UTC. The timestamp is forced to be strictly
    increasing inside one process, so ids made in the same instant or after a
    clock step backwards still sort in the order they were made. Ids from
    different processes sort by timestamp, and the random suffix keeps them
    distinct.
    """
    global _last_id_ns
    ns = time.time_ns()
    if ns <= _last_id_ns:
        ns = _last_id_ns + 1
    _last_id_ns = ns
    seconds, fraction = divmod(ns, 1_000_000_000)
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(seconds))
    return f"{stamp}{fraction:09d}Z-{os.urandom(4).hex()}"


def is_valid_event_id(event_id: object) -> bool:
    """True when the id is safe to use as a file name inside the manifests directory.

    Event ids reach this module from MCP and CLI arguments, which are untrusted,
    so anything with a path separator, a leading dot or an odd character is
    refused before a path is built.
    """
    return (
        isinstance(event_id, str)
        and 0 < len(event_id) <= _ID_MAX_LEN
        and event_id[0] not in "._-"
        and all(c in _ID_CHARS for c in event_id)
    )


# ---------------------------------------------------------------------------
# Manifest IO
# ---------------------------------------------------------------------------

_MANIFEST_SUFFIX = ".json"


class ManifestNotFoundError(LookupError):
    """No Manifest exists for an Event_Id. The message names the Event_Id."""

    def __init__(self, event_id: str) -> None:
        self.event_id = event_id
        super().__init__(f"no manifest for event id {_short_repr(event_id)}")


def manifest_path(event_id: str) -> Path:
    """Return the path of the Manifest file for an Event_Id.

    Raises ``ManifestNotFoundError`` for an id that cannot be a Manifest name, so
    a crafted id can never point outside the manifests directory.
    """
    if not is_valid_event_id(event_id):
        raise ManifestNotFoundError(event_id)
    return store.manifests_dir() / (event_id + _MANIFEST_SUFFIX)


def write(manifest: Manifest) -> Path:
    """Write a Manifest atomically and return its path.

    The JSON goes to a temporary file in the manifests directory (mode 0600) and
    is moved onto ``<event_id>.json`` with ``os.replace``, so a reader sees the
    old file or the new one and never a partial one. The temporary name does not
    end in ``.json``, so listing never picks up a leftover. On failure the
    temporary file is removed and the error propagates, leaving any existing
    Manifest as it was.

    Raises ``ValueError`` for an unusable Event_Id or a Status without its
    required Status_Reasons. The file is not fsynced, to keep the hook fast.
    """
    if not is_valid_event_id(manifest.event_id):
        raise ValueError("manifest event_id is not usable as a file name")
    text = to_json(manifest)
    directory = store.ensure_manifests_dir()
    final = directory / (manifest.event_id + _MANIFEST_SUFFIX)
    tmp = directory / f".{manifest.event_id}.tmp-{os.getpid()}-{next(_tmp_counter)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, store.FILE_MODE)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, final)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return final


def _load(path: Path, expected_event_id: str | None = None) -> Manifest:
    """Read and parse one Manifest file. Raises ``ManifestParseError`` naming the path."""
    where = str(path)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ManifestParseError(where, f"unreadable ({type(exc).__name__})") from None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ManifestParseError(where, "not valid UTF-8") from None
    manifest = from_json(text, where)
    expected = expected_event_id if expected_event_id is not None else path.name[: -len(_MANIFEST_SUFFIX)]
    if manifest.event_id != expected:
        raise ManifestParseError(where, "event_id does not match the file name", manifest.event_id)
    return manifest


def read(event_id: str) -> Manifest:
    """Return the Manifest of an Event.

    Raises ``ManifestNotFoundError`` (naming the Event_Id) when there is none,
    and ``ManifestParseError`` (naming the file path) when the file is unreadable,
    malformed, of an unsupported schema version or outside a closed set.
    """
    path = manifest_path(event_id)
    try:
        return _load(path, event_id)
    except FileNotFoundError:
        raise ManifestNotFoundError(event_id) from None


def read_all(workspace: str | None = None):
    """Yield every Manifest in the Store, oldest event id first.

    A file that cannot be read or parsed yields a ``ManifestParseError`` (which
    names the path and the reason) in its place, and iteration continues with the
    remaining files. With ``workspace`` set, only Manifests of that Workspace are
    yielded. A file that cannot be parsed has no known Workspace, so its error is
    yielded whatever the filter, so a broken file is never hidden.
    """
    directory = store.manifests_dir()
    try:
        names = sorted(
            name
            for name in os.listdir(directory)
            if name.endswith(_MANIFEST_SUFFIX) and not name.startswith(".")
        )
    except OSError:
        return
    wanted = None if workspace is None else _norm_workspace(workspace)
    for name in names:
        path = directory / name
        try:
            manifest = _load(path)
        except ManifestParseError as err:
            yield err
            continue
        except FileNotFoundError:
            continue  # removed between listing and reading
        if wanted is not None and _norm_workspace(manifest.workspace) != wanted:
            continue
        yield manifest


def append_restore_record(event_id: str, record: RestoreRecord) -> bool:
    """Append one Restore_Record to an Event's Manifest and report success.

    Reads the Manifest, adds the record at the end of ``restore_records`` and
    rewrites the file atomically through ``write``. Everything else in the
    Manifest (captured files, skipped files, earlier records) is carried over
    unchanged. Returns False, with the file left as it was, when the Manifest
    cannot be read, parsed or written. There is no lock, so two restores of the
    same Event at the same instant can lose one record; the caller sees True for
    both, which is a known limit of this single-user tool.
    """
    try:
        manifest = read(event_id)
        manifest.restore_records.append(record)
        write(manifest)
    except Exception:
        return False
    return True


# ---------------------------------------------------------------------------
# Workspace lookup
# ---------------------------------------------------------------------------


class GitProbeError(Exception):
    """The git probe could not give an answer (timeout, git missing, OS error).

    Not raised when git simply says the directory is not in a work tree.
    """


def git_root_for(cwd: str, timeout: float = 1.0) -> str | None:
    """Return the git work tree root of ``cwd``, or None when it is not in a work tree.

    Runs one ``git rev-parse --show-toplevel`` bounded by ``timeout`` seconds.
    Raises ``GitProbeError`` when the answer is unknown: the timeout has run out
    (or is not positive), git is missing, or the process failed to start. The
    hook records that as ``git_failed`` and continues with what it has.
    """
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        return None
    if timeout <= 0:
        raise GitProbeError("timeout")
    import subprocess

    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["LC_ALL"] = "C"
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise GitProbeError("timeout") from None
    except OSError as exc:
        raise GitProbeError(type(exc).__name__) from None
    if result.returncode != 0:
        return None
    root = os.fsdecode(result.stdout).rstrip("\n")
    return root or None


def workspace_for(cwd: str, timeout: float = 1.0) -> str:
    """Return the Workspace for a directory: the git root, else the directory itself.

    A git probe that cannot answer is treated like "not in a work tree", so this
    never raises for git trouble. Callers that must tell the two apart (the hook,
    which records ``git_failed``) call ``git_root_for`` directly.
    """
    try:
        root = git_root_for(cwd, timeout)
    except GitProbeError:
        root = None
    return root if root is not None else os.path.abspath(cwd)


def _norm_workspace(path: str) -> str:
    """Normalize a Workspace path for comparison, resolving symlinks."""
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------

DEFAULT_LIST_LIMIT = 50


def _created_key(manifest: Manifest) -> tuple:
    """Sort key: parsed creation time first, then the raw text and event id as tie breakers."""
    from datetime import datetime, timezone

    try:
        when = datetime.fromisoformat(manifest.created_at)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        when = datetime.min.replace(tzinfo=timezone.utc)
    return (when, manifest.created_at, manifest.event_id)


def list_graves_and_errors(
    workspace: str | None = None,
    status: Status | str | None = None,
    limit: int | None = DEFAULT_LIST_LIMIT,
) -> tuple[list[Manifest], list[ManifestParseError]]:
    """Return the Graves (Manifests) of a Workspace, newest first, plus unreadable files.

    ``workspace`` None means every Workspace in the Store. ``status`` keeps only
    Graves with that Status. ``limit`` caps the number of Graves, with None for
    no cap. Every Manifest that cannot be parsed is returned in the second list,
    named by path and reason, whatever the filters, and does not count toward
    the limit. Raises ``ValueError`` for an unknown status or a bad limit.
    """
    wanted = None if status is None else _coerce_status(status)
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0):
        raise ValueError("limit must be a non-negative integer or None")
    graves: list[Manifest] = []
    errors: list[ManifestParseError] = []
    for item in read_all(workspace):
        if isinstance(item, ManifestParseError):
            errors.append(item)
        elif wanted is None or item.status is wanted:
            graves.append(item)
    graves.sort(key=_created_key, reverse=True)
    if limit is not None:
        graves = graves[:limit]
    return graves, errors


def list_graves(
    workspace: str | None = None,
    status: Status | str | None = None,
    limit: int | None = DEFAULT_LIST_LIMIT,
) -> list[Manifest]:
    """Return the Graves of a Workspace, newest first. See ``list_graves_and_errors``."""
    return list_graves_and_errors(workspace, status, limit)[0]


def _coerce_status(status: Status | str) -> Status:
    try:
        return Status(status)
    except ValueError:
        accepted = ", ".join(s.value for s in Status)
        raise ValueError(f"unknown status {_short_repr(status)}; accepted values: {accepted}") from None
