"""PreToolUse entry point for Reliquary.

Kiro runs this module before a shell tool call: ``python -m reliquary.hook``.
It reads the hook JSON from stdin, decides whether the command is destructive,
and (when it is) records one Manifest for the event.

Hard rules, from the product and tech steering files:

- ``main()`` never raises and always returns 0. It never blocks the command and
  never emits a deny decision.
- Nothing is written to stdout. stderr gets at most one short line, and only as
  the last resort when neither the Manifest nor the fallback record can be
  written. No line ever carries file contents.
- Imports on the hot path stay tiny. A command that matches no Pattern_Id
  returns before ``store``, ``manifest``, ``hashlib``, ``shutil`` or
  ``subprocess`` are imported, and it creates nothing under the Store_Root.

Pipeline
--------
``_run`` walks an ordered tuple of steps over one ``_Event``:

    read_input -> validate_input -> match -> load_config -> resolve_cwd
        -> resolve_candidates -> capture -> (finish: status and Manifest)

A step may do three things to the event:

- ``ev.fail(code, message, detail)`` records a Status_Reason, marks the event
  failed (Status NOT_PROTECTED) and halts the pipeline. The Manifest is still
  written, so a failure is never silent.
- ``ev.discard()`` stops the pipeline and writes nothing. Only the match step
  and the candidate step use it: a command that matches nothing, and (task 6.4)
  an ``mv_overwrite`` or ``truncate_redirect`` match whose target does not
  exist, so that no Manifest is created for a command that cannot destroy
  anything.
- Neither: the next step runs.

Steps marked TASK 6.x are stubs that later tasks replace. Each stub states the
contract it must keep. Until task 6.5 wires capture, the capture stub fails the
event with a clear reason, so an interim build can never report PROTECTED.

Tested on kiro-cli 3.8.0 (V3) on Linux only.
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import detect

if TYPE_CHECKING:  # type checking only, never imported at run time on the hot path
    from . import manifest as manifest_mod

SHELL_TOOL_NAME = "execute_bash"

# Stdin larger than this is treated as a parse failure instead of being read
# whole, so a hostile or broken producer cannot stall the hook.
_MAX_STDIN_BYTES = 8 * 1024 * 1024

_DEFAULT_BUDGET_SECONDS = 0.3  # store.DEFAULT_TIME_BUDGET_MS, before config is loaded

# Status_Reason codes owned by this module.
REASON_PARSE_FAILURE = "parse_failure"
REASON_MISSING_FIELD = "missing_field"
REASON_MALFORMED_FIELD = "malformed_field"
REASON_INTERNAL_ERROR = "internal_error"
REASON_GIT_FAILED = "git_failed"
REASON_CAPTURE_NOT_WIRED = "capture_not_wired"

# (code, message, detail). Plain tuples keep the event free of manifest imports.
_Reason = tuple[str, str, "str | None"]


# ---------------------------------------------------------------------------
# Event state
# ---------------------------------------------------------------------------


@dataclass
class _Event:
    """Everything the pipeline learns about one hook invocation.

    Fields are filled in step order. Anything the Manifest needs but a step did
    not reach stays at its default, and ``_build_manifest`` turns defaults into
    honest nulls.
    """

    started: float = field(default_factory=time.monotonic)

    # Input (steps 1 and 2)
    payload: dict[str, Any] | None = None
    command: str = ""

    # Match (step 3)
    command_match: detect.CommandMatch | None = None
    # Mutable on purpose: task 6.4 drops mv_overwrite and truncate_redirect
    # matches whose target does not exist before any Manifest is written.
    matches: list[detect.PatternMatch] = field(default_factory=list)

    # Config (step 4). None until loaded, which gives the default budget.
    config: Any = None

    # Working directory and workspace (step 5, task 6.2)
    base_cwd_source: str = "process_cwd"
    base_cwd: str | None = None
    effective_cwd: str | None = None
    git_root: str | None = None
    workspace: str | None = None

    # Candidates and capture (steps 6 and 7, tasks 6.3 to 6.5)
    candidates: list[str] = field(default_factory=list)
    captured: list[Any] = field(default_factory=list)  # manifest.CapturedFile
    skipped: list[Any] = field(default_factory=list)  # manifest.SkippedFile

    # Outcome
    reasons: list[_Reason] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    failed: bool = False
    halted: bool = False
    silent: bool = False

    # -- control ---------------------------------------------------------

    def fail(self, code: str, message: str, detail: str | None = None, *, halt: bool = True) -> None:
        """Record a failure. The Status becomes NOT_PROTECTED and a Manifest is written."""
        self.reasons.append((code, message, detail))
        self.failed = True
        if halt:
            self.halted = True

    def discard(self) -> None:
        """Stop the pipeline and write no Manifest."""
        self.silent = True

    # -- derived values --------------------------------------------------

    @property
    def pattern_ids(self) -> list[str]:
        """Matched Pattern_Ids, each once, in first-seen order, as plain strings."""
        seen: list[str] = []
        for match in self.matches:
            value = match.pattern_id.value
            if value not in seen:
                seen.append(value)
        return seen

    def budget_seconds(self) -> float:
        if self.config is None:
            return _DEFAULT_BUDGET_SECONDS
        return self.config.time_budget_ms / 1000.0

    def remaining(self) -> float:
        """Seconds left in the Time_Budget, never negative."""
        return max(0.0, self.budget_seconds() - (time.monotonic() - self.started))


# ---------------------------------------------------------------------------
# Small helpers (no manifest import)
# ---------------------------------------------------------------------------


def _safe_name(exc: BaseException) -> str:
    """Exception class name only. Messages and tracebacks can echo file content."""
    name = type(exc).__name__
    cleaned = "".join(c for c in name if c.isalnum() or c in "_.")[:80]
    return cleaned or "Exception"


def _utc_now_iso() -> str:
    now = time.time()
    seconds = int(now)
    millis = int((now - seconds) * 1000)
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)) + f".{millis:03d}Z"


def _process_cwd() -> str:
    """The process working directory, even when it has been deleted."""
    try:
        return os.getcwd()
    except OSError:
        pwd = os.environ.get("PWD")
        if pwd and os.path.isabs(pwd):
            return pwd
        return "/"


def _fallback_event_id() -> str:
    """An id for the fallback record when the manifest module cannot be used."""
    return f"{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}Z-nomanifest-{os.getpid()}"


def _stderr_line(text: str) -> None:
    """Write one line to stderr. Last resort only, and never with file contents."""
    try:
        sys.stderr.write(" ".join(text.split()) + "\n")
    except Exception:
        pass


def _record_fallback(event_id: str, created_at: str, reason: str) -> None:
    """Write the one-line fallback record, else one stderr line. Never raises."""
    try:
        from . import store

        store.write_fallback_line(event_id, created_at, reason)
        return
    except Exception:
        pass
    _stderr_line(f"reliquary: NOT_PROTECTED event {event_id}: {reason}")


# ---------------------------------------------------------------------------
# Step 1 and 2: read and validate input
# ---------------------------------------------------------------------------


def _read_stdin_text() -> str:
    """Read stdin as text. Raises on an unreadable stream or oversized input."""
    stream = sys.stdin
    buffer = getattr(stream, "buffer", None)
    if buffer is not None:
        data = buffer.read(_MAX_STDIN_BYTES + 1)
        if len(data) > _MAX_STDIN_BYTES:
            raise _InputTooLarge()
        return data.decode("utf-8", errors="replace")
    data = stream.read(_MAX_STDIN_BYTES + 1)
    if isinstance(data, bytes):
        if len(data) > _MAX_STDIN_BYTES:
            raise _InputTooLarge()
        return data.decode("utf-8", errors="replace")
    if len(data) > _MAX_STDIN_BYTES:
        raise _InputTooLarge()
    return data


class _InputTooLarge(Exception):
    pass


def _step_read_input(ev: _Event) -> None:
    """Read and parse stdin defensively (Requirements 2.6, 1.x input rules).

    Unreadable, oversized, invalid or non-object input becomes a NOT_PROTECTED
    Manifest with ``parse_failure``. The message never repeats the input.
    """
    try:
        text = _read_stdin_text()
    except _InputTooLarge:
        ev.fail(REASON_PARSE_FAILURE, "hook input was too large to parse", "stdin_too_large")
        return
    except Exception as exc:
        ev.fail(
            REASON_PARSE_FAILURE,
            "hook input could not be read",
            f"stdin_unreadable:{_safe_name(exc)}",
        )
        return

    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        ev.fail(REASON_PARSE_FAILURE, "hook input was not valid JSON", "invalid_json")
        return

    if not isinstance(parsed, dict):
        ev.fail(REASON_PARSE_FAILURE, "hook input was not a JSON object", "not_a_json_object")
        return
    ev.payload = parsed


def _step_validate_input(ev: _Event) -> None:
    """Check ``tool_name`` and ``tool_input.command`` (Requirements 1.3, 1.15, 1.16).

    Only these fields are read here. No cwd field is touched before the command
    has been matched (Requirement 1.5).

    A JSON null counts as present with the wrong type, so it is reported as
    ``malformed_field``. Only a missing key is ``missing_field``.
    """
    payload = ev.payload
    if payload is None:
        return

    if "tool_name" not in payload:
        ev.fail(REASON_MISSING_FIELD, "required field is missing", "tool_name")
        return
    tool_name = payload["tool_name"]
    if not isinstance(tool_name, str):
        ev.fail(REASON_MALFORMED_FIELD, "field must be a string", "tool_name")
        return
    if tool_name != SHELL_TOOL_NAME:
        ev.discard()  # some other tool: not our business, no Manifest
        return

    if "tool_input" not in payload:
        ev.fail(REASON_MISSING_FIELD, "required field is missing", "tool_input")
        return
    tool_input = payload["tool_input"]
    if not isinstance(tool_input, dict):
        ev.fail(REASON_MALFORMED_FIELD, "field must be a JSON object", "tool_input")
        return
    if "command" not in tool_input:
        ev.fail(REASON_MISSING_FIELD, "required field is missing", "tool_input.command")
        return
    command = tool_input["command"]
    if not isinstance(command, str):
        ev.fail(REASON_MALFORMED_FIELD, "field must be a string", "tool_input.command")
        return
    ev.command = command


# ---------------------------------------------------------------------------
# Step 3: match
# ---------------------------------------------------------------------------


def _step_match(ev: _Event) -> None:
    """Match the command text against the Pattern_Ids (Requirements 1.1, 1.2, 5.7).

    No match: discard, so no Manifest and no file under the Store_Root. A
    command that cannot be tokenized but contains a word that begins a pattern
    is a ``parse_failure`` (NOT_PROTECTED), never a silent skip.
    """
    result = detect.match_command(ev.command)
    ev.command_match = result
    ev.matches = list(result.matches)

    if result.parse_failure:
        ev.fail(
            REASON_PARSE_FAILURE,
            "command text could not be parsed and mentions a protected command",
            "command_unparsable",
        )
        return
    if not ev.matches:
        ev.discard()
        return
    if result.tokenize_failed:
        ev.warnings.append("command_partially_unparsable: some command text could not be tokenized")


# ---------------------------------------------------------------------------
# Step 4: configuration
# ---------------------------------------------------------------------------


def _step_load_config(ev: _Event) -> None:
    """Load config.json (Requirement 10). Runs only for matched events.

    ``store.load_config`` never raises. Its warnings go into the Manifest.
    """
    from . import store

    config = store.load_config()
    ev.config = config
    ev.warnings.extend(config.warnings)


# ---------------------------------------------------------------------------
# Steps 5 to 7: stubs for tasks 6.2 to 6.5
# ---------------------------------------------------------------------------


def _step_resolve_cwd(ev: _Event) -> None:
    """TASK 6.2 replaces this body.

    Contract for the replacement:
    - Resolve Base_Cwd (``tool_input.cwd`` when a string, else top-level
      ``cwd``), apply Leading_Cd through ``detect.resolve_cd_chain``, and set
      ``base_cwd_source``, ``base_cwd``, ``effective_cwd``, ``git_root`` and
      ``workspace`` on the event.
    - On a bad cd or cwd call ``ev.fail(...)`` with ``cd_target_missing``,
      ``cd_target_unresolvable``, ``missing_field``, ``malformed_field`` or
      ``cwd_invalid``, and use the process cwd as the Effective_Cwd.
    - Bound every git call by ``ev.remaining()``. A git probe that cannot
      answer adds the Status_Reason ``git_failed`` and the step continues.

    Interim behavior: the process working directory is used as is.
    """
    _use_process_workspace(ev)


def _step_resolve_candidates(ev: _Event) -> None:
    """TASKS 6.3 and 6.4 replace this body.

    Contract for the replacement:
    - Fill ``ev.candidates`` with unique Workspace-relative paths.
    - Drop from ``ev.matches`` every ``mv_overwrite`` and ``truncate_redirect``
      match whose target does not exist (``detect`` only extracts operands, the
      existence check belongs here). If ``ev.matches`` is then empty and nothing
      has failed, call ``ev.discard()`` so no Manifest is written.
    - Bound every git call by ``ev.remaining()``.
    """


def _step_capture(ev: _Event) -> None:
    """TASK 6.5 replaces this body.

    Contract for the replacement:
    - Classify each candidate, copy passing files with ``store.write_blob``
      within the Time_Budget, and fill ``ev.captured`` and ``ev.skipped`` so
      that ``len(ev.captured) + len(ev.skipped)`` equals the candidate count.
    - Never put file contents in a Manifest or a message.

    Interim behavior: nothing is captured, and the event says so. This keeps an
    unfinished build from ever reporting a safety net it does not provide.
    """
    ev.fail(
        REASON_CAPTURE_NOT_WIRED,
        "file capture is not implemented in this build, nothing was captured",
        halt=False,
    )


def _use_process_workspace(ev: _Event) -> None:
    """Set the cwd fields from the process cwd and resolve the Workspace.

    Used by the interim cwd step and by Manifests written for early failures
    (parse failure, missing or malformed fields), which have no usable cwd
    (Requirement 2.6). The git probe is bounded by the remaining Time_Budget.
    A probe that cannot answer is recorded as ``git_failed`` and the Workspace
    falls back to the process cwd.
    """
    from . import manifest

    cwd = _process_cwd()
    ev.base_cwd_source = "process_cwd"
    ev.base_cwd = cwd
    ev.effective_cwd = cwd
    try:
        root = manifest.git_root_for(cwd, min(ev.remaining(), 1.0))
    except manifest.GitProbeError:
        root = None
        ev.reasons.append((REASON_GIT_FAILED, "git could not report the work tree root", None))
    ev.git_root = root
    ev.workspace = root if root is not None else cwd


# ---------------------------------------------------------------------------
# Finish: status, Manifest build and write
# ---------------------------------------------------------------------------

# Step names, not function objects, so tests can replace a step with
# ``monkeypatch.setattr(hook, "_step_capture", ...)`` to inject a failure.
_STEP_NAMES = (
    "_step_read_input",
    "_step_validate_input",
    "_step_match",
    "_step_load_config",
    "_step_resolve_cwd",
    "_step_resolve_candidates",
    "_step_capture",
)


def _identity_fields(ev: _Event) -> tuple[dict[str, Any], list[str]]:
    """tool_name, hook_event_name and session_id, plus warnings (Requirements 1.17, 1.18).

    A field is recorded only when it is a string. An absent or non-string
    ``hook_event_name`` or ``session_id`` becomes null plus one warning. Reads
    nothing but those three keys, so it is safe on any payload. Does not touch
    the event, so calling it again after an internal error adds no duplicates.
    """
    out: dict[str, Any] = {"tool_name": None, "hook_event_name": None, "session_id": None}
    warnings: list[str] = []
    payload = ev.payload
    if payload is None:
        return out, warnings
    tool_name = payload.get("tool_name")
    if isinstance(tool_name, str):
        out["tool_name"] = tool_name
    for key in ("hook_event_name", "session_id"):
        if key not in payload:
            warnings.append(f"{key} is absent, recorded as null")
        elif not isinstance(payload[key], str):
            warnings.append(f"{key} is not a string, recorded as null")
        else:
            out[key] = payload[key]
    return out, warnings


def _raw_cwd_fields(ev: _Event) -> tuple[object, object]:
    """The raw ``tool_input.cwd`` and top-level ``cwd`` values, for the Manifest."""
    payload = ev.payload
    if payload is None:
        return None, None
    tool_input = payload.get("tool_input")
    raw_tool = tool_input.get("cwd") if isinstance(tool_input, dict) else None
    return raw_tool, payload.get("cwd")


def _status_reasons(ev: _Event, status: Any, manifest: Any) -> list[Any]:
    """Status_Reasons for the Manifest: the event's own, plus skip summaries.

    PARTIAL and NOT_PROTECTED get one summary per Reason_Code with a count, so a
    reader sees why files were left out. NOTHING_AT_RISK gets ``no_candidates``.
    A non-PROTECTED Status can never end up without a reason.
    """
    reasons = [manifest.StatusReason(code=c, message=m, detail=d) for c, m, d in ev.reasons]

    if status in (manifest.Status.PARTIAL, manifest.Status.NOT_PROTECTED) and ev.skipped:
        counts: dict[str, int] = {}
        for item in ev.skipped:
            code = manifest.ReasonCode(item.reason_code).value
            counts[code] = counts.get(code, 0) + 1
        for code, count in counts.items():
            reasons.append(manifest.StatusReason(code=code, message=f"{count} file(s) skipped", detail=None))

    if status is manifest.Status.NOTHING_AT_RISK:
        reasons.append(manifest.no_candidates_reason())

    if status is not manifest.Status.PROTECTED and not any(r.code for r in reasons):
        reasons.append(
            manifest.StatusReason(
                code="unspecified",
                message="the event was not fully protected and no specific reason was recorded",
                detail=None,
            )
        )
    return reasons


def _build_manifest(ev: _Event, manifest: Any, *, minimal: bool = False) -> Any:
    """Build the Manifest for an event.

    ``minimal`` keeps only simple scalar fields. It is used after an internal
    error, where the richer fields may be the cause.
    """
    captured = list(ev.captured)
    skipped = list(ev.skipped)
    # Requirement 13.6: the status counts come from the final lists, so the
    # candidate count always equals captured plus skipped.
    status = manifest.compute_status(len(captured) + len(skipped), len(captured), len(skipped), ev.failed)

    identity, identity_warnings = _identity_fields(ev)
    if minimal:
        raw_tool_cwd = raw_top_cwd = None
    else:
        raw_tool_cwd, raw_top_cwd = _raw_cwd_fields(ev)

    workspace = ev.workspace if ev.workspace is not None else _process_cwd()
    return manifest.Manifest(
        event_id=manifest.new_event_id(),
        created_at=_utc_now_iso(),
        command=ev.command,
        workspace=workspace,
        status=status,
        pattern_ids=ev.pattern_ids,
        tool_name=identity["tool_name"],
        hook_event_name=identity["hook_event_name"],
        session_id=identity["session_id"],
        raw_tool_input_cwd=raw_tool_cwd,
        raw_top_level_cwd=raw_top_cwd,
        base_cwd_source=ev.base_cwd_source,
        base_cwd=ev.base_cwd,
        effective_cwd=ev.effective_cwd,
        git_root=ev.git_root,
        status_reasons=_status_reasons(ev, status, manifest),
        warnings=list(ev.warnings) + identity_warnings,
        candidates=[] if minimal else list(ev.candidates),
        captured_files=captured,
        skipped_files=skipped,
    )


def _primary_reason(ev: _Event) -> str:
    return ev.reasons[0][0] if ev.reasons else "no_reason"


def _persist(ev: _Event, manifest: Any, built: Any) -> None:
    """Write the Manifest atomically. On failure, fall back. Never raises.

    Requirements 2.4 and 2.5: a failed Manifest write becomes a one-line record
    in the Store_Root, and a failed record becomes one stderr line. The record
    always says NOT_PROTECTED, because without a Manifest nothing can be
    restored from this event.
    """
    try:
        manifest.write(built)
        return
    except Exception as exc:
        write_reason = f"manifest_write_failed:{_safe_name(exc)}"
    _record_fallback(built.event_id, built.created_at, f"{_primary_reason(ev)}; {write_reason}")


def _finish(ev: _Event) -> None:
    """Resolve any missing workspace, build the Manifest and write it."""
    from . import manifest

    if ev.workspace is None:
        _use_process_workspace(ev)  # early failures: process cwd, per Requirement 2.6
    built = _build_manifest(ev, manifest)
    _persist(ev, manifest, built)


def _run(ev: _Event) -> None:
    """Run the pipeline, then write the Manifest unless a step discarded the event."""
    namespace = globals()
    for name in _STEP_NAMES:
        namespace[name](ev)
        if ev.silent:
            return
        if ev.halted:
            break
    _finish(ev)


def _record_internal_error(ev: _Event, exc: BaseException) -> None:
    """Write NOT_PROTECTED with ``internal_error:<ExcClass>``. Never raises.

    Only the exception class name is recorded. Messages and tracebacks can echo
    file content. Order of attempts: full Manifest, minimal Manifest, one-line
    fallback record, one stderr line.
    """
    code = f"{REASON_INTERNAL_ERROR}:{_safe_name(exc)}"
    ev.fail(code, "an internal error stopped capture, nothing is known to be captured")

    try:
        from . import manifest
    except Exception:
        _record_fallback(_fallback_event_id(), _utc_now_iso(), code)
        return

    if ev.workspace is None:
        ev.workspace = _process_cwd()  # no git call on the error path

    for minimal in (False, True):
        try:
            built = _build_manifest(ev, manifest, minimal=minimal)
        except Exception:
            continue
        _persist(ev, manifest, built)
        return
    _record_fallback(_fallback_event_id(), _utc_now_iso(), code)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> int:
    """Hook entry point. Always returns 0 and writes nothing to stdout."""
    ev = _Event()
    try:
        _run(ev)
    except Exception as exc:
        try:
            _record_internal_error(ev, exc)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
