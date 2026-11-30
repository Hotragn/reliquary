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

The capture step classifies every Candidate into exactly one Captured_File or
Skipped_File, and the Status is computed from those final lists, so a Manifest
can only say PROTECTED when every Candidate was copied and nothing failed.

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
REASON_CWD_INVALID = "cwd_invalid"
REASON_CD_TARGET_MISSING = "cd_target_missing"
REASON_CD_TARGET_UNRESOLVABLE = "cd_target_unresolvable"
REASON_NOT_A_GIT_REPO = "not_a_git_repo"

# (code, message, detail). Plain tuples keep the event free of manifest imports.
_Reason = tuple[str, str, "str | None"]

# Where a Candidate came from. Task 6.5 uses the origin to classify (for example
# to apply the ignored-file rule of Requirements 8.1 to 8.3 to every origin
# alike), and task 6.4 adds its own files under ORIGIN_EXPLICIT.
ORIGIN_GIT_UNTRACKED = "git_untracked"
ORIGIN_GIT_IGNORED = "git_ignored"
ORIGIN_GIT_MODIFIED = "git_modified"
ORIGIN_GIT_STAGED_NEW = "git_staged_new"
ORIGIN_EXPLICIT = "explicit"  # named by the command text (task 6.4)
ORIGIN_UNRESOLVABLE = "unresolvable"  # the scope could not be worked out


@dataclass(frozen=True)
class _Candidate:
    """One file a destructive command could destroy, before classification.

    ``path`` is relative to the Workspace, with forward slashes and no trailing
    slash. It can start with ``..`` when the command reaches outside the
    Workspace (for example ``git -C ../other clean -fd``). The capture step
    skips it as ``outside_workspace``. A directory the command would remove
    inside the Workspace is skipped as ``not_regular_file``.

    ``origin`` is one of the ``ORIGIN_*`` constants. ``pattern_id`` is the
    matched Pattern_Id value that produced the Candidate. When ``unresolvable``
    is true, ``path`` is the raw token that could not be resolved (a variable,
    a command substitution, or the directory of an unresolvable ``cd`` or
    ``-C``), or the Workspace-relative path of a directory whose files could not
    be listed (unreadable, or a walk or ``find`` stopped by the Time_Budget).
    Task 6.5 records it as a Skipped_File with ``unresolvable_target``.

    A ``.git`` directory found by ``rm -r`` or ``find`` is one Candidate for the
    whole directory (path ending in ``.git``), and so is a directory that
    ``rm -r`` removes outside the Workspace. The capture step classifies the
    first as ``git_internal`` and the second as ``outside_workspace`` before it looks
    at the file type.
    """

    path: str
    origin: str
    pattern_id: str
    unresolvable: bool = False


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
    candidates: list[str] = field(default_factory=list)  # unique paths, for the Manifest
    # The same Candidates with their origin, for classification (task 6.5).
    candidate_items: list[_Candidate] = field(default_factory=list)
    # Git root per directory already asked about, so each directory costs one probe.
    git_roots: dict[str, str | None] = field(default_factory=dict)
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
# Steps 5 to 7: cwd resolution (task 6.2), stubs for tasks 6.3 to 6.5
# ---------------------------------------------------------------------------


def _pick_base_cwd(ev: _Event) -> tuple[str, str] | None:
    """Choose the Base_Cwd source (Requirements 1.6, 1.7, 1.12, 1.13).

    Returns ``(source, value)``, or None after recording the failure on the
    event. ``tool_input.cwd`` wins when it is a string. When it is null or
    absent (null is normal on kiro-cli 3.8.0), the top-level ``cwd`` is used.
    A ``tool_input.cwd`` of some other type is ignored with a warning when the
    top-level ``cwd`` can stand in.

    When neither field is a string: a field that is present with the wrong type
    is ``malformed_field`` and names that field, and no field at all is
    ``missing_field`` naming ``cwd``. A top-level ``cwd`` of null counts as
    present with the wrong type, the same rule the input validator applies.
    """
    payload = ev.payload or {}
    raw_tool, raw_top = _raw_cwd_fields(ev)

    if isinstance(raw_tool, str):
        return "tool_input.cwd", raw_tool
    if isinstance(raw_top, str):
        if raw_tool is not None:
            ev.warnings.append("tool_input.cwd is not a string, the top-level cwd was used")
        return "top_level_cwd", raw_top

    if raw_tool is not None:
        ev.fail(REASON_MALFORMED_FIELD, "field must be a string", "tool_input.cwd")
    elif "cwd" in payload:
        ev.fail(REASON_MALFORMED_FIELD, "field must be a string", "cwd")
    else:
        ev.fail(REASON_MISSING_FIELD, "no working directory was given", "cwd")
    return None


def _probe_git_root(ev: _Event, cwd: str) -> tuple[str | None, bool]:
    """Ask git for the work tree root of ``cwd``. Returns ``(root, probe_ok)``.

    The probe is bounded by the remaining Time_Budget (Requirement 3.2). A probe
    that cannot answer (timeout, git missing) records ``git_failed`` and returns
    ``(None, False)`` so the caller continues with what it has (Requirement 3.3).

    ``git_failed`` fails the event without halting it. The Workspace is then a
    guess, and the git state of the Candidates is unknown, so the Status must
    not read PROTECTED even if later steps capture every file they can find.
    """
    from . import manifest

    try:
        root = manifest.git_root_for(cwd, min(ev.remaining(), 1.0))
    except manifest.GitProbeError:
        ev.fail(REASON_GIT_FAILED, "git could not report the work tree root", None, halt=False)
        return None, False
    return root, True


def _set_workspace(ev: _Event, cwd: str) -> tuple[str | None, bool]:
    """Set ``git_root`` and ``workspace`` for ``cwd`` (Requirements 6.1, 6.2).

    The Workspace is the git root inside a work tree, else ``cwd`` itself, and
    ``git_root`` is null outside a work tree. Returns the ``_probe_git_root``
    result.
    """
    root, probe_ok = _probe_git_root(ev, cwd)
    ev.git_root = root
    ev.workspace = root if root is not None else os.path.abspath(cwd)
    return root, probe_ok


# Pattern_Ids whose Candidates come from git state alone (Requirement 6.3).
_GIT_ONLY_PATTERNS = frozenset(
    {
        detect.PatternId.GIT_CLEAN,
        detect.PatternId.GIT_RESET_HARD,
        detect.PatternId.GIT_CHECKOUT,
        detect.PatternId.GIT_RESTORE,
        detect.PatternId.GIT_STASH_UNTRACKED,
    }
)


def _has_explicit_target(match: detect.PatternMatch) -> bool:
    """True when a git match names a path other than the current directory.

    ``git checkout .`` and ``git clean -f .`` name the directory the command
    runs in. That is not an Explicit_Target: without a work tree there is no git
    state to say which files it would destroy.
    """
    return any(target not in ("", ".", "./") for target in match.raw_targets)


def _use_base_failure(ev: _Event, code: str, message: str, detail: str | None) -> None:
    """Fail on an unusable Base_Cwd and fall back to the process cwd.

    Requirements 1.12 to 1.14. Nothing is captured: the Workspace would be a
    guess. The Base_Cwd, the Effective_Cwd and the Workspace all come from the
    process working directory, and the bad value is kept in the raw cwd fields
    and in the Status_Reason.
    """
    ev.fail(code, message, detail)
    _use_process_workspace(ev)


def _apply_leading_cds(ev: _Event, base: str) -> str | None:
    """Apply each Leading_Cd to ``base`` in order. Returns the Effective_Cwd.

    Returns None after recording ``cd_target_unresolvable`` or
    ``cd_target_missing`` on the event (Requirements 1.8, 1.10, 1.11). Each
    directory is resolved against the result of the previous one, the way the
    shell does. A ``~`` is expanded here, because ``detect`` stays out of the
    environment. A directory that exists but is not a directory is missing.
    """
    chain = detect.resolve_cd_chain(ev.command)
    current = base
    for token in chain.leading:
        shown = token.token or "(no directory operand)"
        if not token.resolvable:
            ev.fail(
                REASON_CD_TARGET_UNRESOLVABLE,
                "the directory in a leading cd cannot be resolved from the command text",
                shown,
            )
            return None
        expanded = os.path.expanduser(token.token)
        candidate = os.path.normpath(detect.join_dir(current, expanded))
        # An unexpanded "~name" stays relative. Never test it against the
        # process cwd.
        if not os.path.isabs(candidate) or not os.path.isdir(candidate):
            ev.fail(REASON_CD_TARGET_MISSING, "the directory in a leading cd does not exist", shown)
            return None
        current = candidate
    return current


def _check_git_requirement(ev: _Event, probe_ok: bool) -> None:
    """Fail git-only matches that have no work tree and no Explicit_Target (Requirement 6.3).

    Runs only when the Effective_Cwd is outside a work tree, or git could not
    say. The event halts when every match is of that kind, since nothing is left
    to capture. With a mix (``git clean -f && rm file``), the event fails but
    keeps going so the ``rm`` target can still be captured. Later steps must
    skip git-only matches while ``ev.git_root`` is None.

    A match that has ``-C <dir>`` is not needy either: it names the directory it
    works in, and ``_resolve_git_match`` decides whether that directory is in a
    work tree.

    When the probe itself failed, ``git_failed`` is already recorded and is the
    truthful reason, so ``not_a_git_repo`` is not added.
    """
    needy = [
        m
        for m in ev.matches
        if m.pattern_id in _GIT_ONLY_PATTERNS and not _has_explicit_target(m) and not m.git_dirs
    ]
    if not needy:
        return
    halt = len(needy) == len(ev.matches)
    if probe_ok:
        ids = sorted({m.pattern_id.value for m in needy})
        ev.fail(
            REASON_NOT_A_GIT_REPO,
            "the working directory is not inside a git work tree",
            ",".join(ids),
            halt=halt,
        )
    elif halt:
        ev.halted = True


def _step_resolve_cwd(ev: _Event) -> None:
    """Resolve Base_Cwd, Effective_Cwd and the Workspace (Requirements 1.6 to 1.14, 6.1 to 6.3).

    Order: pick the Base_Cwd source, check it is an absolute path to an existing
    directory, apply the Leading_Cd chain, then ask git for the Workspace.

    Sets ``base_cwd_source`` (``tool_input.cwd``, ``top_level_cwd`` or
    ``process_cwd``), ``base_cwd``, ``effective_cwd``, ``git_root`` and
    ``workspace``. The raw cwd fields come from the payload when the Manifest is
    built.

    Failures, all NOT_PROTECTED with nothing captured:

    - ``missing_field``, ``malformed_field`` (also a relative path) and
      ``cwd_invalid`` (not an existing directory): the process cwd becomes the
      Base_Cwd, the Effective_Cwd and the Workspace source.
    - ``cd_target_missing`` and ``cd_target_unresolvable``: the Base_Cwd is
      kept, the Effective_Cwd stays null because no directory was reached, and
      the Workspace is that of the Base_Cwd.

    A git probe that cannot answer adds ``git_failed`` (see ``_probe_git_root``)
    and the step goes on. Git-only matches outside a work tree are handled by
    ``_check_git_requirement``.
    """
    picked = _pick_base_cwd(ev)
    if picked is None:
        _use_process_workspace(ev)
        return
    source, value = picked

    if not os.path.isabs(value):
        _use_base_failure(ev, REASON_MALFORMED_FIELD, "field must be an absolute path", source)
        return
    if not os.path.isdir(value):
        _use_base_failure(ev, REASON_CWD_INVALID, "the working directory is not an existing directory", source)
        return

    ev.base_cwd_source = source
    ev.base_cwd = value

    effective = _apply_leading_cds(ev, value)
    if effective is None:
        _set_workspace(ev, value)
        return
    ev.effective_cwd = effective

    root, probe_ok = _set_workspace(ev, effective)
    if root is None:
        _check_git_requirement(ev, probe_ok)


def _step_resolve_candidates(ev: _Event) -> None:
    """Resolve Candidates for every matched pattern (Requirement 7).

    Each PatternMatch is resolved on its own, together with the directory its
    segment runs in (see ``_matches_with_bases``), and dispatched by family:

    - the five git patterns go to ``_resolve_git_match`` (task 6.3, below);
    - the rest go to ``_resolve_explicit_match`` (task 6.4, below).

    Both return ``_Candidate`` lists. ``_add_candidates`` keeps one Candidate
    per path, so ``ev.candidates`` is unique and Workspace-relative
    (Requirement 7.11), and ``ev.candidate_items`` keeps the origin for task 6.5.

    ``detect`` only extracts the operands of ``mv`` and of a redirection, so the
    existence check belongs here. A ``mv_overwrite`` or ``truncate_redirect``
    match that would replace nothing (no existing target) is dropped from
    ``ev.matches``. If ``ev.matches`` is then empty and nothing has failed,
    the event is discarded and no Manifest is written (Requirements 4.8, 4.9).

    Every git call and every filesystem walk is bounded by ``ev.remaining()``.
    """
    dropped: list[detect.PatternMatch] = []
    for match, base, bad_token in _matches_with_bases(ev):
        if match.pattern_id in _GIT_ONLY_PATTERNS:
            found = _resolve_git_match(ev, match, base, bad_token)
        else:
            found = _resolve_explicit_match(ev, match, base, bad_token)
            if not found and match.pattern_id in _OVERWRITE_PATTERNS:
                dropped.append(match)
                continue
        _add_candidates(ev, found)

    if dropped:
        ev.matches = [m for m in ev.matches if not any(m is d for d in dropped)]
        if not ev.matches and not ev.failed:
            ev.discard()


def _add_candidates(ev: _Event, found: list[_Candidate]) -> None:
    """Add Candidates, keeping the first one seen for each path."""
    known = set(ev.candidates)
    for item in found:
        if item.path in known:
            continue
        known.add(item.path)
        ev.candidates.append(item.path)
        ev.candidate_items.append(item)


def _matches_with_bases(ev: _Event) -> list[tuple[detect.PatternMatch, str | None, str | None]]:
    """Pair each match in ``ev.matches`` with the directory its segment runs in.

    Returns ``(match, base, bad_token)`` in ``ev.matches`` order. ``base`` is the
    Effective_Cwd plus any non-leading ``cd`` before the segment (Requirement
    5.4), or None when one of those ``cd`` directories cannot be resolved, in
    which case ``bad_token`` names it (Requirement 5.8). The segments come from
    the same ``split_command`` that ``match_command`` used, so matching them
    again gives the same matches in the same order.
    """
    effective = ev.effective_cwd
    pairs: list[tuple[detect.PatternMatch, str | None, str | None]] = []
    try:
        split = detect.split_command(ev.command)
        cds = detect.resolve_cd_chain(ev.command)
        for index, segment in enumerate(split.segments):
            seg_cd = cds.segments[index] if index < len(cds.segments) else None
            if seg_cd is None:
                base, bad = effective, None
            else:
                base = detect.resolve_segment_base(effective, seg_cd)
                bad = next((t.token or "cd" for t in seg_cd.cds if not t.resolvable), None)
                if base is None and bad is None:
                    bad = "cd"
            for match in detect.match_segment(segment):
                pairs.append((match, base, bad))
    except Exception:
        pairs = []

    # ev.matches may have been filtered since matching. Take the first unused
    # pair that equals each remaining match.
    out: list[tuple[detect.PatternMatch, str | None, str | None]] = []
    for match in ev.matches:
        for position, (candidate, base, bad) in enumerate(pairs):
            if candidate == match:
                out.append((match, base, bad))
                del pairs[position]
                break
        else:
            out.append((match, effective, None))
    return out


# -- explicit-target patterns (task 6.4) ------------------------------------

# Matches that replace one existing file: with no existing target they are not
# destructive, and the event is dropped (Requirements 4.8, 4.9).
_OVERWRITE_PATTERNS = frozenset(
    {detect.PatternId.MV_OVERWRITE, detect.PatternId.TRUNCATE_REDIRECT}
)

# Directory name that holds git's own data. A walk never descends into it: the
# directory is listed once, and task 6.5 skips it as ``git_internal``.
_GIT_DIR_NAME = ".git"

_MAX_GLOB_MATCHES = 10000
_WALK_CHECK_EVERY = 256


def _unresolvable_candidate(raw: str, pid: str) -> _Candidate:
    return _Candidate(raw, ORIGIN_UNRESOLVABLE, pid, True)


def _lexical_abs(path: str) -> str:
    """Absolute, normalized form of ``path`` that never follows the last component.

    Without ``..`` this is ``normpath``. With ``..`` the lexical collapse can
    name a different file than the shell would (a symlinked directory before a
    ``..``), so the parent directory is resolved on disk instead and the final
    component is kept as written, so a symlink target is never swapped for the
    link.
    """
    if ".." not in path.split("/"):
        return os.path.normpath(path)
    head, tail = os.path.split(path.rstrip("/"))
    if tail in ("", ".", ".."):
        return os.path.realpath(path)
    return os.path.join(os.path.realpath(head or "/"), tail)


def _under(path: str, root: str) -> bool:
    root = root.rstrip("/")
    return path == root or path.startswith(root + "/")


def _workspace_rel(ev: _Event, abs_path: str) -> str:
    """Path relative to the Workspace, ``..`` first when it lies outside.

    A path is inside when it is under the Workspace as written, or under the
    resolved Workspace once its parent directory is resolved. Anything else
    keeps a leading ``..`` and task 6.5 skips it as ``outside_workspace``.
    """
    workspace = ev.workspace or ev.effective_cwd or _process_cwd()
    roots = [workspace]
    real_root = os.path.realpath(workspace)
    if real_root != workspace:
        roots.append(real_root)
    forms = [abs_path]
    resolved = os.path.join(
        os.path.realpath(os.path.dirname(abs_path) or "/"), os.path.basename(abs_path)
    )
    if resolved != abs_path:
        forms.append(resolved)
    for form in forms:
        for root in roots:
            if _under(form, root):
                return os.path.relpath(form, root)
    return os.path.relpath(abs_path, workspace)


def _is_outside(rel: str) -> bool:
    return rel == ".." or rel.startswith("../")


def _expand_target(
    target: detect.ResolvedTarget, base: str | None, pid: str
) -> tuple[list[str], list[_Candidate]]:
    """Absolute paths for one operand, plus an unresolvable Candidate if it has none.

    A variable, command substitution or brace expansion, a relative operand with
    no known directory, and an unexpandable ``~name`` are unresolvable
    (Requirement 7.9). A glob is expanded against the filesystem and every match
    is returned (Requirement 7.10). A glob with no match gives nothing, as in
    the shell. The base directory is escaped so a name with ``[`` in it is never
    read as a pattern.
    """
    bad = [_unresolvable_candidate(target.raw, pid)]
    if target.path is None:
        return [], bad
    path = os.path.expanduser(target.path) if target.path.startswith("~") else target.path
    if not os.path.isabs(path):
        return [], bad
    if not target.glob:
        return [path], []

    import glob

    raw = target.raw
    if raw.startswith(("/", "~")):
        pattern = os.path.expanduser(raw)
    else:
        pattern = detect.join_dir(glob.escape(os.path.expanduser(base or "")), raw)
    try:
        matches = sorted(glob.glob(pattern))[:_MAX_GLOB_MATCHES]
    except (OSError, ValueError):
        return [], bad
    return matches, []


def _existing_file_candidates(ev: _Event, path: str, pid: str) -> list[_Candidate]:
    """One Candidate for an existing non-directory at ``path``, else none.

    Regular files, symbolic links and other special files all count: task 6.5
    lists the last two as Skipped_Files (``symlink``, ``not_regular_file``).
    A directory is not a Candidate, only the files inside it are.
    """
    import stat

    absolute = _lexical_abs(path)
    try:
        mode = os.lstat(absolute).st_mode
    except OSError:
        return []
    if stat.S_ISDIR(mode):
        return []
    return [_Candidate(_workspace_rel(ev, absolute), ORIGIN_EXPLICIT, pid)]


def _walk_files(ev: _Event, directory: str, pid: str) -> list[_Candidate]:
    """Every non-directory beneath ``directory``, without following symlinks.

    Read-only and bounded by the Time_Budget. A directory outside the Workspace
    and every ``.git`` directory is listed once instead of being walked. A
    directory that cannot be read, or a walk stopped by the budget, adds an
    unresolvable Candidate for the directory so the gap is reported, and a
    budget stop adds a warning.
    """
    absolute = _lexical_abs(directory)
    root_rel = _workspace_rel(ev, absolute)
    if _is_outside(root_rel) or os.path.basename(absolute) == _GIT_DIR_NAME:
        return [_Candidate(root_rel, ORIGIN_EXPLICIT, pid)]

    def rel_of(path: str) -> str:
        sub = os.path.relpath(path, absolute)
        return sub if root_rel == "." else os.path.join(root_rel, sub)

    out: list[_Candidate] = []
    stack = [absolute]
    seen = 0
    while stack:
        current = stack.pop()
        if ev.remaining() <= 0:
            ev.warnings.append("file listing stopped at the time budget")
            out.append(_unresolvable_candidate(root_rel, pid))
            return out
        try:
            iterator = os.scandir(current)
        except OSError:
            out.append(_unresolvable_candidate(rel_of(current), pid))
            continue
        with iterator:
            for entry in iterator:
                seen += 1
                if seen % _WALK_CHECK_EVERY == 0 and ev.remaining() <= 0:
                    ev.warnings.append("file listing stopped at the time budget")
                    out.append(_unresolvable_candidate(root_rel, pid))
                    return out
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    is_dir = False
                if is_dir and entry.name != _GIT_DIR_NAME:
                    stack.append(entry.path)
                else:
                    out.append(_Candidate(rel_of(entry.path), ORIGIN_EXPLICIT, pid))
    return out


def _resolve_rm(ev: _Event, match: detect.PatternMatch, base: str | None, pid: str) -> list[_Candidate]:
    """Candidates for ``rm`` (Requirement 7.5).

    Each operand is expanded (globs) and checked on disk. A file or a link is a
    Candidate. A directory gives every file beneath it, but only with a
    recursive option, as ``rm`` refuses it otherwise. ``.``, ``..`` and ``/`` are
    refused by ``rm`` too and give nothing. A missing operand gives nothing.
    """
    import stat

    recursive = "--recursive" in match.flags
    out: list[_Candidate] = []
    for target in detect.resolve_match_targets(match, base):
        paths, bad = _expand_target(target, base, pid)
        out.extend(bad)
        for path in paths:
            trimmed = path.rstrip("/")
            if trimmed.rsplit("/", 1)[-1] in ("", ".", ".."):
                continue
            absolute = _lexical_abs(trimmed)
            try:
                mode = os.lstat(absolute).st_mode
            except OSError:
                continue
            if stat.S_ISDIR(mode):
                if recursive:
                    out.extend(_walk_files(ev, absolute, pid))
            else:
                out.append(_Candidate(_workspace_rel(ev, absolute), ORIGIN_EXPLICIT, pid))
    return out


def _resolve_mv(ev: _Event, match: detect.PatternMatch, base: str | None, pid: str) -> list[_Candidate]:
    """Candidates for ``mv``: the existing files it would replace (Requirement 7.6).

    Into an existing directory (or with ``-t``) a move replaces the file with
    the source's name inside that directory, one per source. Otherwise it
    replaces the destination itself when that exists and is not a directory.
    With ``-n`` nothing is replaced. When the replaced names depend on a source
    that cannot be resolved, that source is listed as unresolvable.
    """
    if "--no-clobber" in match.flags:
        return []
    forced_directory = "--target-directory" in match.flags
    no_target_directory = "-T" in match.flags or "--no-target-directory" in match.flags
    out: list[_Candidate] = []
    for target in detect.resolve_match_targets(match, base):
        destinations, bad = _expand_target(target, base, pid)
        out.extend(bad)
        for destination in destinations:
            if os.path.isdir(destination) and not no_target_directory:
                for source in detect.resolve_targets(base, match.sources):
                    names, bad_sources = _expand_target(source, base, pid)
                    out.extend(bad_sources)
                    for name_path in names:
                        name = os.path.basename(name_path.rstrip("/"))
                        if name in ("", ".", ".."):
                            continue
                        out.extend(_existing_file_candidates(ev, os.path.join(destination, name), pid))
            elif forced_directory or os.path.isdir(destination) or len(match.sources) > 1:
                continue  # mv fails here, nothing is replaced
            else:
                out.extend(_existing_file_candidates(ev, destination, pid))
    return out


def _resolve_redirect(
    ev: _Event, match: detect.PatternMatch, base: str | None, pid: str
) -> list[_Candidate]:
    """Candidates for ``>``: the existing files a redirection would truncate (Requirement 7.7)."""
    out: list[_Candidate] = []
    for target in detect.resolve_match_targets(match, base):
        paths, bad = _expand_target(target, base, pid)
        out.extend(bad)
        for path in paths:
            out.extend(_existing_file_candidates(ev, path, pid))
    return out


# find primaries that take one argument, so an argument such as ``-print`` is
# never read as an action. ``-newerXY`` forms are caught by prefix.
_FIND_ONE_ARG = frozenset(
    {
        "-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename",
        "-regex", "-iregex", "-lname", "-ilname", "-type", "-xtype", "-user",
        "-group", "-perm", "-size", "-newer", "-mtime", "-atime", "-ctime",
        "-mmin", "-amin", "-cmin", "-links", "-inum", "-samefile", "-fstype",
        "-uid", "-gid", "-context", "-maxdepth", "-mindepth", "-regextype",
        "-used", "-anewer", "-cnewer", "-files0-from",
    }
)  # fmt: skip
# Primaries that run programs or write files. A find expression holding one is
# never evaluated, because evaluating it could change something.
_FIND_UNSAFE = frozenset(
    {"-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
)
_FIND_PRINT_ACTIONS = frozenset({"-delete", "-print", "-print0", "-ls"})


def _find_read_only(expression: list[str]) -> list[str] | None:
    """Rewrite a find expression so that it only lists what ``-delete`` would remove.

    ``-delete`` and the print actions become ``-print0`` (all are true, so the
    walk is the same). ``-printf`` and its format become ``-print0``. Returns
    None when the expression runs a program or writes a file, or has no action
    left, in which case it is not evaluated.
    """
    out: list[str] = []
    i = 0
    n = len(expression)
    while i < n:
        word = expression[i]
        i += 1
        if word in _FIND_UNSAFE:
            return None
        if word in _FIND_PRINT_ACTIONS:
            out.append("-print0")
        elif word == "-printf":
            out.append("-print0")
            i += 1
        elif word in _FIND_ONE_ARG or (word.startswith("-newer") and len(word) > 6):
            out.append(word)
            if i < n:
                out.append(expression[i])
                i += 1
        else:
            out.append(word)
    return out if "-print0" in out else None


def _find_start_candidates(ev: _Event, starts: list[str], pid: str) -> list[_Candidate]:
    """Unresolvable Candidates for start paths whose contents could not be listed."""
    return [_unresolvable_candidate(_workspace_rel(ev, _lexical_abs(p)), pid) for p in starts]


def _find_start_arg(target: detect.ResolvedTarget, path: str, run_dir: str) -> str:
    """The start path to hand to the read-only find, as the command wrote it.

    GNU find matches ``-path``, ``-wholename`` and ``-regex`` against the path as
    printed, which begins with the start path as written, so a relative start
    path must stay relative and find must run in the directory the real command
    runs in. A glob operand is expanded by the shell before find sees it, so each
    match is made relative to that directory again when the operand was relative.
    ``~`` is expanded by the shell, so the expanded form is used. A name that
    begins with ``-`` gets a ``./`` prefix so find does not read it as an option.
    """
    if target.raw.startswith("~"):
        arg = path
    elif target.glob and not os.path.isabs(target.raw):
        prefix = run_dir.rstrip("/") + "/"
        arg = path[len(prefix) :] if path.startswith(prefix) else path
    else:
        arg = target.raw
    return "./" + arg if arg.startswith("-") else arg


def _resolve_find(ev: _Event, match: detect.PatternMatch, base: str | None, pid: str) -> list[_Candidate]:
    """Candidates for ``find ... -delete`` by a read-only evaluation (Requirement 7.8).

    The expression is rewritten by ``_find_read_only`` and run with ``find`` on
    the existing start paths, as written in the command and from the directory
    the command runs in, bounded by the remaining Time_Budget. Nothing is
    deleted or executed: an expression with ``-exec``, ``-ok`` or a file-writing
    action is not run at all. Directories in the output are dropped, since
    ``-delete`` removes only empty ones and the files inside are listed on their
    own. A match inside a ``.git`` directory is reported as that directory, once.

    A start path that cannot be resolved, an expression that cannot be run
    safely, ``find`` missing, or a time out gives unresolvable Candidates for
    the start paths, so the loss is reported and never silently dropped.
    """
    import stat

    argv = list(match.argv)
    index = 1
    while index < len(argv) and (argv[index] in ("-H", "-L", "-P") or argv[index].startswith(("-D", "-O"))):
        index += 1
    options = argv[1:index]
    expression = argv[index + len(match.raw_targets) :]

    cwd = os.path.expanduser(base) if base else None
    if cwd is not None and not os.path.isdir(cwd):
        cwd = None
    run_dir = cwd if cwd is not None else _process_cwd()

    out: list[_Candidate] = []
    starts: list[str] = []  # absolute forms, for existence checks and gap reports
    start_args: list[str] = []  # forms handed to find, as the command wrote them
    raw_starts = match.raw_targets or (".",)
    for target in detect.resolve_targets(base, raw_starts):
        if target.raw == "":
            continue  # find rejects an empty start path, so nothing is deleted for it
        paths, bad = _expand_target(target, base, pid)
        out.extend(bad)
        for path in paths:
            if not os.path.lexists(path):
                continue
            starts.append(path)
            start_args.append(_find_start_arg(target, path, run_dir))
    if not starts:
        return out

    rewritten = _find_read_only(expression)
    if rewritten is None:
        ev.warnings.append("find expression was not evaluated because it runs a program or writes a file")
        return out + _find_start_candidates(ev, starts, pid)

    timeout = ev.remaining()
    if timeout <= 0:
        ev.warnings.append("find evaluation skipped, the time budget is used up")
        return out + _find_start_candidates(ev, starts, pid)

    import subprocess

    env = dict(os.environ)
    env["LC_ALL"] = "C"
    command = ["find", *options, *start_args, "-depth", *rewritten]
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        ev.warnings.append("find evaluation stopped at the time budget")
        return out + _find_start_candidates(ev, starts, pid)
    except OSError as exc:
        ev.warnings.append(f"find could not be run: {_safe_name(exc)}")
        return out + _find_start_candidates(ev, starts, pid)

    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        printed = os.fsdecode(raw)
        if not os.path.isabs(printed):
            printed = os.path.join(run_dir, printed)  # find ran in run_dir
        absolute = _lexical_abs(printed)
        try:
            if stat.S_ISDIR(os.lstat(absolute).st_mode):
                continue
        except OSError:
            continue
        rel = _workspace_rel(ev, absolute)
        parts = rel.split("/")
        if _GIT_DIR_NAME in parts:
            rel = "/".join(parts[: parts.index(_GIT_DIR_NAME) + 1])
        out.append(_Candidate(rel, ORIGIN_EXPLICIT, pid))
    return out


def _resolve_explicit_match(
    ev: _Event, match: detect.PatternMatch, base: str | None, bad_token: str | None
) -> list[_Candidate]:
    """Candidates for ``rm``, ``mv_overwrite``, ``truncate_redirect`` and ``find_delete``.

    Read-only: the tree is only listed, never changed. ``base`` is the
    directory the segment runs in. When it is None (a non-leading ``cd`` that
    cannot be resolved), every relative target becomes an unresolvable
    Candidate named by its raw token (Requirement 5.8), and absolute targets are
    still resolved. Paths are Workspace-relative, with a leading ``..`` when
    outside. Works the same inside and outside a git work tree
    (Requirement 6.4).

    Files named by the command have origin ``ORIGIN_EXPLICIT``. Gaps (variables,
    command substitutions, a directory that could not be listed, a walk or a
    ``find`` stopped by the budget) have origin ``ORIGIN_UNRESOLVABLE``, which
    task 6.5 records as ``unresolvable_target``. Two kinds of entry stand for
    a whole directory: a ``.git`` directory (task 6.5 skips it as
    ``git_internal``) and a directory outside the Workspace (``outside_workspace``).
    """
    pid = match.pattern_id.value
    pattern = match.pattern_id
    if pattern is detect.PatternId.RM:
        return _resolve_rm(ev, match, base, pid)
    if pattern is detect.PatternId.MV_OVERWRITE:
        return _resolve_mv(ev, match, base, pid)
    if pattern is detect.PatternId.TRUNCATE_REDIRECT:
        return _resolve_redirect(ev, match, base, pid)
    if pattern is detect.PatternId.FIND_DELETE:
        return _resolve_find(ev, match, base, pid)
    return []


# -- git patterns (task 6.3) ------------------------------------------------

_GIT_ENV_OVERRIDES = {"GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}


def _git_failed(ev: _Event, detail: str) -> None:
    """Record ``git_failed`` once and let the pipeline go on (Requirement 3.3)."""
    if any(code == REASON_GIT_FAILED for code, _m, _d in ev.reasons):
        return
    ev.fail(
        REASON_GIT_FAILED,
        "git could not list the files the command would affect",
        detail,
        halt=False,
    )


def _run_git(ev: _Event, cwd: str, args: list[str]) -> bytes | None:
    """Run one read-only git command bounded by the remaining Time_Budget.

    Returns stdout, or None after recording ``git_failed`` when the budget is
    gone, the call times out, git is missing or git exits non-zero
    (Requirements 3.2, 3.3). Only ``status`` is used, with
    ``GIT_OPTIONAL_LOCKS=0`` so git never writes to the repository. stderr is
    discarded, so no file name or content can leak from it.
    """
    timeout = ev.remaining()
    if timeout <= 0:
        _git_failed(ev, "timeout")
        return None
    import subprocess

    env = dict(os.environ)
    env.update(_GIT_ENV_OVERRIDES)
    try:
        result = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        _git_failed(ev, "timeout")
        return None
    except OSError as exc:
        _git_failed(ev, _safe_name(exc))
        return None
    if result.returncode != 0:
        _git_failed(ev, f"exit_{result.returncode}")
        return None
    return result.stdout


def _parse_status_z(data: bytes) -> list[tuple[str, str]]:
    """Parse ``git status --porcelain=v1 -z`` into ``(XY, path)`` pairs.

    Paths are relative to the repository root. A rename or copy carries the
    original path as an extra record, which is skipped here: the new path is the
    one that exists on disk.
    """
    parts = data.split(b"\0")
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(parts):
        record = parts[i]
        i += 1
        if len(record) < 4:
            continue
        xy = record[:2].decode("ascii", errors="replace")
        out.append((xy, os.fsdecode(record[3:])))
        if "R" in xy or "C" in xy:
            i += 1
    return out


def _git_status(
    ev: _Event, gdir: str, *, untracked: str, ignored: bool, pathspecs: list[str]
) -> list[tuple[str, str]] | None:
    """Run ``git status`` in ``gdir``. ``untracked`` is ``no``, ``normal`` or ``all``."""
    args = ["status", "--porcelain=v1", "-z", f"--untracked-files={untracked}"]
    if ignored:
        args.append("--ignored=traditional")
    if pathspecs:
        args.append("--")
        args.extend(pathspecs)
    data = _run_git(ev, gdir, args)
    return None if data is None else _parse_status_z(data)


def _repo_root(ev: _Event, directory: str) -> str | None:
    """Work tree root of ``directory``, or None when it has none or git failed.

    The root of the Effective_Cwd is already known. Any other directory (a
    ``-C`` target or a non-leading ``cd``) costs one bounded probe, remembered
    in ``ev.git_roots``.
    """
    if ev.effective_cwd is not None and os.path.realpath(directory) == os.path.realpath(ev.effective_cwd):
        return ev.git_root
    if directory in ev.git_roots:
        return ev.git_roots[directory]
    from . import manifest

    try:
        root = manifest.git_root_for(directory, min(ev.remaining(), 1.0))
    except manifest.GitProbeError:
        _git_failed(ev, "root_probe_failed")
        return None
    ev.git_roots[directory] = root
    return root


def _workspace_relative(ev: _Event, root: str, path: str) -> str:
    """Turn a repository-root-relative path into a Workspace-relative one."""
    path = path.rstrip("/")
    workspace = ev.workspace
    if workspace is None or os.path.realpath(root) == os.path.realpath(workspace):
        return path
    return os.path.relpath(os.path.join(root, path), workspace)


def _checkout_has_source(argv: tuple[str, ...]) -> bool:
    """True when ``git checkout`` restores from a tree-ish instead of the index."""
    words = list(argv)
    if "checkout" not in words:
        return False
    rest = words[words.index("checkout") + 1 :]
    before = []
    for word in rest:
        if word == "--":
            break
        if not word.startswith("-"):
            before.append(word)
    if "--" in rest:
        return bool(before)
    return any(word != "." for word in before)


def _git_pathspecs(
    match: detect.PatternMatch, pid: str
) -> tuple[list[str], list[_Candidate]]:
    """Split a git match's path arguments into pathspecs and unresolvable tokens.

    A token with a variable, command substitution or brace expansion cannot be
    handed to git, so it becomes an unresolvable Candidate (Requirement 7.9).
    The rest go to git as pathspecs, relative to the directory git runs in, so
    git does its own glob and magic handling.
    """
    specs: list[str] = []
    bad: list[_Candidate] = []
    for raw in match.raw_targets:
        if detect.has_dynamic_expansion(raw):
            bad.append(_Candidate(raw, ORIGIN_UNRESOLVABLE, pid, True))
        else:
            specs.append(os.path.expanduser(raw) if raw.startswith("~") else raw)
    return specs, bad


def _resolve_git_match(
    ev: _Event, match: detect.PatternMatch, base: str | None, bad_token: str | None
) -> list[_Candidate]:
    """Candidates for one git match (Requirements 7.1 to 7.4, 5.3).

    Scope. Git runs in the segment directory with every ``-C <dir>`` applied.
    A directory that cannot be resolved gives one unresolvable Candidate, so
    the loss is reported instead of dropped. A directory that does not exist, or
    that is not in a work tree, gives none: the real command would fail there.
    This also skips every git match while the Effective_Cwd is outside a work
    tree (the note from task 6.2).

    Which files, by pattern (``XY`` is the porcelain status code):

    - ``git_clean``: untracked files under the path arguments (the current
      directory when there are none), plus ignored files with ``-x``, and only
      ignored files with ``-X``. Without ``-d`` git leaves untracked
      directories alone, so files inside them are not Candidates.
    - ``git_reset_hard``: tracked files that differ from HEAD (work tree
      modifications, staged changes and files staged as new). A hard reset
      resets the whole work tree, whatever the current directory is.
    - ``git_checkout``, ``git_restore``: tracked files whose work tree copy
      differs from the index, under the path arguments (``.`` is the current
      directory). With a source (``git checkout <tree-ish> -- p``,
      ``git restore --source`` or ``--staged``) the comparison is with HEAD.
    - ``git_stash_untracked``: tracked files that differ from HEAD plus
      untracked files, under the path arguments when given.

    A file whose work tree copy is already deleted is not a Candidate, since
    there is nothing on disk to lose.
    """
    pid = match.pattern_id.value
    if base is None:
        return [_Candidate(bad_token or "cd", ORIGIN_UNRESOLVABLE, pid, True)]

    dirs = [d for d in match.git_dirs if d != ""]
    for directory in dirs:
        if detect.is_unresolvable_token(directory) or directory == "-":
            return [_Candidate(directory, ORIGIN_UNRESOLVABLE, pid, True)]
    gdir = detect.resolve_dirs(base, dirs)
    if gdir is None:
        return [_Candidate(dirs[0] if dirs else "cd", ORIGIN_UNRESOLVABLE, pid, True)]
    gdir = os.path.expanduser(gdir)
    if not os.path.isabs(gdir) or not os.path.isdir(gdir):
        return []

    root = _repo_root(ev, gdir)
    if root is None:
        return []

    specs, unresolvable = _git_pathspecs(match, pid)
    if match.raw_targets and not specs:
        return unresolvable  # every path argument was unresolvable: never widen the scope

    entries = _git_entries(ev, match, gdir, specs)
    out = list(unresolvable)
    if entries is None:
        return out
    for path, origin in entries:
        out.append(_Candidate(_workspace_relative(ev, root, path), origin, pid))
    return out


def _git_entries(
    ev: _Event, match: detect.PatternMatch, gdir: str, specs: list[str]
) -> list[tuple[str, str]] | None:
    """``(root-relative path, origin)`` for one git match, or None on a git failure."""
    pattern = match.pattern_id
    flags = match.flags

    if pattern is detect.PatternId.GIT_CLEAN:
        with_dirs = "-d" in flags
        only_ignored = "-X" in flags
        with_ignored = only_ignored or "-x" in flags
        # With -d every file is listed one by one (-uall). Without -d git lists
        # an untracked or ignored directory as one entry, dropped below.
        status = _git_status(
            ev,
            gdir,
            untracked="all" if with_dirs else "normal",
            ignored=with_ignored,
            pathspecs=specs or ["."],
        )
        if status is None:
            return None
        out: list[tuple[str, str]] = []
        for xy, path in status:
            if xy == "??" and not only_ignored:
                origin = ORIGIN_GIT_UNTRACKED
            elif xy == "!!" and with_ignored:
                origin = ORIGIN_GIT_IGNORED
            else:
                continue
            if path.endswith("/") and not with_dirs:
                continue  # git clean without -d leaves directories alone
            out.append((path, origin))
        return out

    if pattern is detect.PatternId.GIT_STASH_UNTRACKED:
        status = _git_status(ev, gdir, untracked="all", ignored=False, pathspecs=specs)
        if status is None:
            return None
        out = []
        for xy, path in status:
            if xy == "??":
                out.append((path, ORIGIN_GIT_UNTRACKED))
            else:
                origin = _tracked_origin(xy, against_head=True)
                if origin is not None:
                    out.append((path, origin))
        return out

    if pattern is detect.PatternId.GIT_RESET_HARD:
        status = _git_status(ev, gdir, untracked="no", ignored=False, pathspecs=[])
        against_head = True
    else:
        if pattern is detect.PatternId.GIT_CHECKOUT:
            against_head = _checkout_has_source(match.argv)
        else:
            against_head = "--source" in flags or "--staged" in flags
        status = _git_status(ev, gdir, untracked="no", ignored=False, pathspecs=specs)
    if status is None:
        return None
    out = []
    for xy, path in status:
        origin = _tracked_origin(xy, against_head=against_head)
        if origin is not None:
            out.append((path, origin))
    return out


def _tracked_origin(xy: str, *, against_head: bool) -> str | None:
    """Origin of a tracked file with status ``xy``, or None when it is not at risk.

    ``against_head`` compares the work tree copy with HEAD (reset, stash, and
    restore from a source). Otherwise it is compared with the index
    (``git checkout -- p`` and ``git restore p``). A copy that is deleted from
    the work tree, a file that is untracked or ignored, and a clean file are
    not Candidates.
    """
    if len(xy) != 2 or xy in ("??", "!!"):
        return None
    index, tree = xy
    if tree == "D":
        return None
    if against_head:
        if index in "ARC":
            return ORIGIN_GIT_STAGED_NEW
        if index != " " or tree != " ":
            return ORIGIN_GIT_MODIFIED
        return None
    if tree in "MTU" or xy in ("AA", "DD"):
        return ORIGIN_GIT_MODIFIED
    return None


# -- classification and capture (task 6.5) ----------------------------------

_READ_CHUNK = 1024 * 1024


def _skip(ev: _Event, manifest: Any, path: str, code: str) -> None:
    """Record one Skipped_File with exactly one Reason_Code."""
    ev.skipped.append(manifest.SkippedFile(path=path, reason_code=manifest.ReasonCode(code)))


def _allowlisted(rel: str, patterns: list[str]) -> bool:
    """True when an Allowlist pattern matches the Workspace-relative path.

    Patterns are ``fnmatch`` style and relative to the Workspace, and ``*``
    also matches ``/``. A leading ``./`` or ``/`` is ignored. A pattern matches
    when it matches the whole path, when it names a directory above the path
    (``build``, ``build/`` and ``build/*`` all cover ``build/x/y.o``), or, for a
    pattern with no slash, when it matches the file name alone (``.env``
    covers ``app/.env``).
    """
    import fnmatch

    base = rel.rsplit("/", 1)[-1]
    for raw in patterns:
        pattern = raw
        while pattern.startswith("./"):
            pattern = pattern[2:]
        pattern = pattern.lstrip("/")
        if not pattern:
            continue
        if pattern.endswith("/"):
            pattern += "*"
        if fnmatch.fnmatchcase(rel, pattern):
            return True
        if "/" not in pattern and fnmatch.fnmatchcase(base, pattern):
            return True
        if fnmatch.fnmatchcase(rel, pattern.rstrip("/") + "/*"):
            return True
    return False


def _classify_static(workspace: str, workspace_real: str, rel: str) -> str | None:
    """Reason_Code for a Candidate that fails a check made on the path and its type alone.

    Order (Requirement 9): ``git_internal``, ``outside_workspace`` (a path that
    leaves the Workspace, or whose parent directory resolves outside it through
    a symbolic link in any ancestor), ``symlink``, ``not_regular_file``. A
    vanished or unstat-able file is ``unreadable``. Returns None when the
    Candidate passes. Reads metadata only, never file contents. The directory
    checks come before the file type check, so a ``.git`` directory is
    ``git_internal`` and a directory outside the Workspace is
    ``outside_workspace``, not ``not_regular_file``.
    """
    import stat

    parts = rel.split("/")
    absolute = os.path.join(workspace, rel)

    if _GIT_DIR_NAME in parts[:-1]:
        return "git_internal"
    if parts[-1] == _GIT_DIR_NAME:
        # A ``.git`` gitfile (a regular file, as in a submodule) holds no object
        # data and is treated like any other file. A directory is git internal.
        try:
            if not stat.S_ISREG(os.lstat(absolute).st_mode):
                return "git_internal"
        except OSError:
            return "git_internal"

    if os.path.isabs(rel) or ".." in parts:
        return "outside_workspace"
    parent_real = os.path.realpath(os.path.dirname(absolute))
    if not _under(parent_real, workspace_real):
        return "outside_workspace"

    try:
        mode = os.lstat(absolute).st_mode
    except OSError:
        return "unreadable"
    if stat.S_ISLNK(mode):
        return "symlink"
    if not stat.S_ISREG(mode):
        return "not_regular_file"
    return None


def _git_check_ignore_batch(ev: _Event, workspace: str, rels: list[str]) -> tuple[set[str], bool | None]:
    """One ``git check-ignore`` call for many paths.

    Returns ``(ignored, ok)``. ``ok`` is True when git answered, False when it
    failed in a way the per-path fallback can resolve (exit 128, for example a
    path in a nested repository or behind a symbolic link), and None when the
    answer is unknown (time out, git missing). Read-only. stderr is discarded.
    """
    timeout = ev.remaining()
    if timeout <= 0:
        return set(), None
    import subprocess

    env = dict(os.environ)
    env.update(_GIT_ENV_OVERRIDES)
    try:
        result = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "check-ignore", "-z", "--stdin"],
            cwd=workspace,
            env=env,
            input=b"\0".join(os.fsencode(r) for r in rels) + b"\0",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return set(), None
    if result.returncode == 0:
        return {os.fsdecode(p) for p in result.stdout.split(b"\0") if p}, True
    if result.returncode == 1:
        return set(), True
    return set(), False


def _git_check_ignore_one(ev: _Event, workspace: str, rel: str) -> bool | None:
    """Ask git about one path from its own directory. None when the answer is unknown.

    Used when the batch call fails. Running in the file's own directory lets git
    pick the right repository (a nested one has its own rules). A path that no
    work tree governs has no ignore rules, so any exit other than 0 is "not
    ignored".
    """
    timeout = ev.remaining()
    if timeout <= 0:
        return None
    import subprocess

    absolute = os.path.join(workspace, rel)
    directory = os.path.dirname(absolute)
    env = dict(os.environ)
    env.update(_GIT_ENV_OVERRIDES)
    try:
        result = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "check-ignore", "-q", "--", os.path.basename(absolute)],
            cwd=directory,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    return result.returncode == 0


def _find_ignored(ev: _Event, workspace: str, items: list[_Candidate]) -> tuple[set[str], set[str]]:
    """Which of ``items`` git ignores. Returns ``(ignored paths, undetermined paths)``.

    Files git already reported as ignored (``git clean -x``) are ignored with no
    call. Files from git state (untracked, modified, staged) are not. Files
    named by the command are checked with a read-only ``git check-ignore``
    inside a work tree, bounded by the remaining Time_Budget. Outside a work
    tree no rules apply. Requirements 8.1 and 8.3: the rule is the same for every
    origin.
    """
    ignored: set[str] = set()
    to_check: list[str] = []
    for item in items:
        if item.origin == ORIGIN_GIT_IGNORED:
            ignored.add(item.path)
        elif item.origin == ORIGIN_EXPLICIT and ev.git_root is not None:
            to_check.append(item.path)
    if not to_check:
        return ignored, set()

    batch_ignored, ok = _git_check_ignore_batch(ev, workspace, to_check)
    if ok is None:
        return ignored, set(to_check)
    if ok:
        return ignored | batch_ignored, set()

    undetermined: set[str] = set()
    for path in to_check:
        answer = _git_check_ignore_one(ev, workspace, path)
        if answer is None:
            undetermined.add(path)
        elif answer:
            ignored.add(path)
    return ignored, undetermined


def _iso_utc(timestamp: float) -> str:
    from datetime import datetime, timezone

    stamp = datetime.fromtimestamp(timestamp, tz=timezone.utc)
    return stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class _Skip(Exception):
    """Internal control flow: the Candidate becomes a Skipped_File with ``code``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _read_file_bytes(absolute: str, per_file_cap: int, room: int) -> tuple[bytes, Any]:
    """Open without following links, check type and size, and read the bytes.

    Returns ``(data, stat_result)`` where ``stat_result`` is from the open file.
    Raises ``_Skip`` with ``symlink``, ``not_regular_file``, ``unreadable``,
    ``too_large`` or ``event_size_cap``. ``room`` is what is left of the
    per-event cap. The size is checked before any byte is read, and again on the
    bytes actually read, since the file can change between the two.
    """
    import errno
    import stat

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(absolute, flags)
    except OSError as exc:
        raise _Skip("symlink" if exc.errno == errno.ELOOP else "unreadable") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _Skip("not_regular_file")
        if info.st_size > per_file_cap:
            raise _Skip("too_large")
        if info.st_size > room:
            raise _Skip("event_size_cap")
        chunks: list[bytes] = []
        total = 0
        try:
            while True:
                chunk = os.read(fd, _READ_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > per_file_cap:
                    raise _Skip("too_large")
                if total > room:
                    raise _Skip("event_size_cap")
                chunks.append(chunk)
        except OSError:
            raise _Skip("unreadable") from None
        return b"".join(chunks), info
    finally:
        os.close(fd)


def _step_capture(ev: _Event) -> None:
    """Classify every Candidate and copy the ones that pass (Requirements 3.1, 8, 9, 11).

    Every Candidate ends as exactly one Captured_File or one Skipped_File, so
    ``len(captured) + len(skipped)`` equals the Candidate count and the Status
    (computed in ``_finish``) is honest.

    Checks, in order, stopping at the first that fires:

    1. ``unresolvable_target``: the scope could not be worked out.
    2. ``git_internal``, ``outside_workspace``, ``symlink``,
       ``not_regular_file`` (``_classify_static``, metadata only).
    3. ``ignored`` unless an Allowlist pattern matches (``_find_ignored``).
    4. ``time_budget``: when the budget is gone, every Candidate that has not
       been copied yet is skipped with this code, before any file is opened.
    5. ``unreadable``, ``too_large`` (per-file cap), ``event_size_cap`` (once
       the next file would push the event total over the cap, it and every later
       file that passes the earlier checks), read from one open file so the type
       and size checks and the copy see the same file.
    6. ``write_failed`` when the Store refuses the Blob. Capture continues.

    The digest comes from ``store.write_blob``, which hashes the exact bytes it
    writes, so it is the digest of the bytes copied (Requirement 11.5). The
    Manifest holds the digest, size, mode and mtime and never the bytes.
    """
    items = ev.candidate_items
    if not items:
        return
    from . import manifest, store

    config = ev.config if ev.config is not None else store.Config()
    workspace = ev.workspace or ev.effective_cwd or _process_cwd()
    workspace_real = os.path.realpath(workspace)

    survivors: list[_Candidate] = []
    for item in items:
        if item.unresolvable:
            _skip(ev, manifest, item.path, "unresolvable_target")
            continue
        code = _classify_static(workspace, workspace_real, item.path)
        if code is not None:
            _skip(ev, manifest, item.path, code)
        else:
            survivors.append(item)
    if not survivors:
        return

    ignored, undetermined = _find_ignored(ev, workspace, survivors)
    if undetermined:
        ev.warnings.append("git could not say whether some files are ignored, they were not captured")

    remaining_items: list[_Candidate] = []
    for item in survivors:
        if item.path in undetermined:
            _skip(ev, manifest, item.path, "time_budget")
        elif item.path in ignored and not _allowlisted(item.path, config.allowlist):
            _skip(ev, manifest, item.path, "ignored")
        else:
            remaining_items.append(item)

    total = 0
    cap_hit = False
    write_errors: list[str] = []
    for item in remaining_items:
        if ev.remaining() <= 0:
            _skip(ev, manifest, item.path, "time_budget")
            continue
        room = max(0, config.per_event_cap_bytes - total)
        try:
            data, info = _read_file_bytes(
                os.path.join(workspace, item.path),
                config.per_file_cap_bytes,
                -1 if cap_hit else room,  # -1: every later file is over the event cap
            )
        except _Skip as skip:
            if skip.code == "event_size_cap":
                cap_hit = True
            _skip(ev, manifest, item.path, skip.code)
            continue
        try:
            digest = store.write_blob(data)
        except Exception as exc:
            name = _safe_name(exc)
            if name not in write_errors:
                write_errors.append(name)
            _skip(ev, manifest, item.path, "write_failed")
            continue
        total += len(data)
        ev.captured.append(
            manifest.CapturedFile(
                path=item.path,
                digest=digest,
                size=len(data),
                mode=info.st_mode & 0o7777,
                mtime=_iso_utc(info.st_mtime),
            )
        )
    for name in write_errors:
        ev.warnings.append(f"blob write failed: {name}")


def _use_process_workspace(ev: _Event) -> None:
    """Set the cwd fields from the process cwd and resolve the Workspace.

    Used by the cwd step when the Base_Cwd is unusable and by Manifests written
    for early failures (parse failure, missing or malformed fields), which have
    no usable cwd (Requirement 2.6). The git probe is bounded by the remaining
    Time_Budget. A probe that cannot answer is recorded as ``git_failed`` and
    the Workspace falls back to the process cwd.
    """
    cwd = _process_cwd()
    ev.base_cwd_source = "process_cwd"
    ev.base_cwd = cwd
    ev.effective_cwd = cwd
    _set_workspace(ev, cwd)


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
