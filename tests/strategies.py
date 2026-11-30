"""Shared Hypothesis strategies for the Reliquary test suite.

This module is test support, not part of the package. It uses synthetic data
only: file names, file contents, paths and session ids are all made up.

Contents:
- `file_sets`: dicts of workspace-relative path to bytes (nested, unicode,
  binary and empty contents, bounded total size).
- `valid_hook_inputs`, `corruptible_hook_inputs`, `raw_stdin_texts`: Hook_Input
  dictionaries and raw stdin text, shaped as observed on kiro-cli 3.8.0 (V3).
- Shell command text fragments for each Pattern_Id family, plus fragments that
  must not match.

- `manifests` and friends: valid Manifest instances, and `corrupted_manifests`:
  Manifest JSON that the parser must reject, with the value it must name.

Pattern ids are plain strings here so this module does not import
`reliquary.detect`.
"""

from __future__ import annotations

import json
import string
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from hypothesis import strategies as st

from reliquary import manifest as _manifest
from reliquary.manifest import (
    CapturedFile,
    Manifest,
    Outcome,
    OutcomeReason,
    ReasonCode,
    RestoreEntry,
    RestoreRecord,
    SkippedFile,
    Status,
    StatusReason,
)

# ---------------------------------------------------------------------------
# Synthetic file sets
# ---------------------------------------------------------------------------

_UNICODE_CHARS = "\u00e9\u00fc\u00f1\u00df\u3042\u65e5\u672c\u8a9e\u03a9\u0436"
_NAME_ALPHABET = string.ascii_letters + string.digits + "_-. " + _UNICODE_CHARS


def _clean_component(raw: str) -> str:
    """Turn arbitrary alphabet text into a safe single path component.

    Strips surrounding spaces, avoids empty names, `.` and `..`, and avoids
    names starting with `.git` so a generated file can never change git's own
    behaviour (`.gitignore`, `.gitattributes`) or collide with `.git`.
    """
    name = raw.strip(" ")
    if not name:
        name = "x"
    if set(name) == {"."}:
        name = "d" + name
    if name.lower().startswith(".git"):
        name = "x" + name
    return name


path_components = st.text(alphabet=_NAME_ALPHABET, min_size=1, max_size=16).map(
    _clean_component
)

# Workspace-relative paths, one to three components deep.
relative_paths = st.lists(path_components, min_size=1, max_size=3).map("/".join)


def _conflicts(path: str, other: str) -> bool:
    """True when one path is the same as, or a parent directory of, the other."""
    return (
        path == other
        or path.startswith(other + "/")
        or other.startswith(path + "/")
    )


def _drop_conflicts_and_bound(
    pairs: list[tuple[str, bytes]], max_total_bytes: int
) -> dict[str, bytes]:
    """Keep the first pairs that form a valid tree within the total byte bound.

    A path is dropped when it is a duplicate, when it would need a regular file
    to also be a directory, or when it would push the total over the bound.
    """
    kept: dict[str, bytes] = {}
    total = 0
    for path, data in pairs:
        if any(_conflicts(path, other) for other in kept):
            continue
        if total + len(data) > max_total_bytes:
            continue
        kept[path] = data
        total += len(data)
    return kept


def file_sets(
    *,
    allow_empty: bool = False,
    max_files: int = 8,
    max_file_bytes: int = 256,
    max_total_bytes: int = 2048,
) -> st.SearchStrategy[dict[str, bytes]]:
    """Strategy for sets of files: relative path (str) to contents (bytes).

    Names may be unicode and nested up to three levels. Contents may be binary
    or empty. No path is both a file and a directory of another path, no name
    starts with `.git`, and the total size never exceeds `max_total_bytes`.
    With `allow_empty=False` (the default) the set holds at least one file.
    """
    if max_file_bytes > max_total_bytes:
        raise ValueError("max_file_bytes must not exceed max_total_bytes")
    contents = st.one_of(st.just(b""), st.binary(max_size=max_file_bytes))
    pairs = st.lists(
        st.tuples(relative_paths, contents),
        min_size=0 if allow_empty else 1,
        max_size=max_files,
    )
    # The first pair always survives the filter because it cannot conflict with
    # anything and max_file_bytes <= max_total_bytes, so a non-empty request
    # stays non-empty.
    return pairs.map(lambda p: _drop_conflicts_and_bound(p, max_total_bytes))


# ---------------------------------------------------------------------------
# Shell command text fragments, one family per Pattern_Id
# ---------------------------------------------------------------------------

PATTERN_IDS: tuple[str, ...] = (
    "git_clean",
    "git_reset_hard",
    "git_checkout",
    "git_restore",
    "git_stash_untracked",
    "rm",
    "mv_overwrite",
    "truncate_redirect",
    "find_delete",
)

_SHELL_SAFE_CHARS = string.ascii_lowercase + string.digits + "_"

# One shell-safe name: starts with a letter, no quoting needed, never an option.
_shell_names = st.text(alphabet=_SHELL_SAFE_CHARS, min_size=0, max_size=8).map(
    lambda s: "f" + s
)
_shell_extensions = st.sampled_from(["", ".txt", ".md", ".py", ".tmp", ".log"])

# Shell-safe workspace-relative paths such as `src/f12ab.py`. Plain ASCII so a
# fragment needs no quoting and the tokenizer sees exactly one word.
shell_safe_paths = st.builds(
    lambda parts, ext: "/".join(parts) + ext,
    st.lists(_shell_names, min_size=1, max_size=3),
    _shell_extensions,
)

_path_args = st.lists(shell_safe_paths, min_size=1, max_size=3).map(" ".join)


def _join(*parts: str) -> str:
    return " ".join(p for p in parts if p)


_git_clean_force = st.sampled_from(
    ["-f", "--force", "-fd", "-fx", "-fdx", "-df", "-xf", "-xdf", "-fX", "-fdX"]
)
_git_clean_extra = st.sampled_from(["", "-d", "-x", "-q"])
git_clean_fragments = st.builds(
    lambda force, extra, paths: _join("git clean", force, extra, paths),
    _git_clean_force,
    _git_clean_extra,
    st.one_of(st.just(""), _path_args),
)

git_reset_hard_fragments = st.builds(
    lambda rev: _join("git reset --hard", rev),
    st.sampled_from(["", "HEAD", "HEAD~1", "origin/main"]),
)

git_checkout_fragments = st.one_of(
    st.just("git checkout ."),
    st.just("git checkout -- ."),
    _path_args.map(lambda paths: _join("git checkout --", paths)),
)

git_restore_fragments = st.one_of(
    st.just("git restore ."),
    st.just("git restore --worktree ."),
    _path_args.map(lambda paths: _join("git restore", paths)),
    _path_args.map(lambda paths: _join("git restore --worktree", paths)),
)

git_stash_untracked_fragments = st.builds(
    lambda verb, flag: _join("git stash", verb, flag),
    st.sampled_from(["", "push"]),
    st.sampled_from(["-u", "--include-untracked"]),
)

_rm_flags = st.sampled_from(
    [
        "",
        "-f",
        "-r",
        "-R",
        "-rf",
        "-fr",
        "-Rf",
        "--force",
        "--recursive",
        "--recursive --force",
        "-r -f",
    ]
)
rm_fragments = st.builds(
    lambda flags, paths: _join("rm", flags, paths), _rm_flags, _path_args
)

mv_overwrite_fragments = st.builds(
    lambda force, src, dst: _join("mv", force, src, dst),
    st.sampled_from(["", "-f"]),
    shell_safe_paths,
    shell_safe_paths,
)

# The Detector only extracts the redirection operand. Whether the target exists
# is decided later, by the hook.
truncate_redirect_fragments = st.builds(
    lambda prefix, path: _join(prefix, ">", path),
    st.sampled_from(["", ":", "echo hi", "printf x", "cat other_file"]),
    shell_safe_paths,
)

find_delete_fragments = st.builds(
    lambda start, test, delete_at_end: (
        _join("find", start, test, "-delete")
        if delete_at_end
        else _join("find", start, "-delete", test)
    ),
    st.one_of(st.just("."), shell_safe_paths),
    st.one_of(
        shell_safe_paths.map(lambda p: "-name '*" + p.rsplit("/", 1)[-1] + "'"),
        st.sampled_from(["-name '*.tmp'", "-type f", "-empty -type f"]),
    ),
    st.booleans(),
)

# Pattern_Id to a strategy for one command segment the Detector must match
# with exactly that Pattern_Id.
matching_fragments: dict[str, st.SearchStrategy[str]] = {
    "git_clean": git_clean_fragments,
    "git_reset_hard": git_reset_hard_fragments,
    "git_checkout": git_checkout_fragments,
    "git_restore": git_restore_fragments,
    "git_stash_untracked": git_stash_untracked_fragments,
    "rm": rm_fragments,
    "mv_overwrite": mv_overwrite_fragments,
    "truncate_redirect": truncate_redirect_fragments,
    "find_delete": find_delete_fragments,
}

# Any segment that matches one of the nine families.
any_matching_fragments = st.one_of(*matching_fragments.values())

# Segments that must match no Pattern_Id: dry-run clean, append-only
# redirection, and ordinary read-only commands.
non_matching_fragments = st.one_of(
    st.sampled_from(
        [
            "git clean -n",
            "git clean -nd",
            "git clean -dn",
            "git clean --dry-run",
            "git clean -f --dry-run",
            "git clean -n -f",
            "git status",
            "git log --oneline",
            "git diff",
            "ls -la",
            "echo hello",
            "pwd",
        ]
    ),
    st.builds(
        lambda prefix, path: _join(prefix, ">>", path),
        st.sampled_from(["", "echo hi", "printf x"]),
        shell_safe_paths,
    ),
    st.builds(lambda p: _join("cat", p), shell_safe_paths),
)

# Mixed pool for tests that only need "some command text".
command_texts = st.one_of(any_matching_fragments, non_matching_fragments)


# ---------------------------------------------------------------------------
# Hook_Input dictionaries and raw stdin text
# ---------------------------------------------------------------------------

# Marks a field that a corruptible generator leaves out of the dictionary.
MISSING = object()

# A synthetic absolute path. Tests that need a real directory pass
# `st.just(str(tmp_path))` as `cwds` instead.
DEFAULT_CWD = "/reliquary-synthetic/work"

_session_ids = st.text(alphabet=string.ascii_lowercase + string.digits, min_size=4, max_size=12)

# JSON values that are never a string.
_non_strings = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-5, max_value=5),
    st.lists(st.integers(min_value=0, max_value=3), max_size=2),
    st.dictionaries(st.sampled_from(["a", "b"]), st.integers(min_value=0, max_value=3), max_size=2),
)

# Values that are not an absolute path string: relative, empty, or non-string.
_malformed_cwds = st.one_of(
    st.sampled_from(["", "relative/dir", "./here", "~/home-ish"]),
    _non_strings,
)

# Absolute path strings for a directory that does not exist.
_missing_dir_cwds = st.sampled_from(
    ["/reliquary-no-such-dir", "/reliquary-no-such-dir/nested"]
)


def _fieldwise(
    valid: st.SearchStrategy[Any],
    malformed: st.SearchStrategy[Any],
    *,
    allow_missing: bool = True,
) -> st.SearchStrategy[Any]:
    """One field: usually valid, sometimes absent, sometimes malformed.

    Valid appears twice so most generated fields stay usable and corruption
    stays spread across fields instead of ruining every example.
    """
    options = [valid, valid, malformed]
    if allow_missing:
        options.append(st.just(MISSING))
    return st.one_of(*options)


def _drop_missing(fields: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in fields.items() if v is not MISSING}


def valid_hook_inputs(
    commands: st.SearchStrategy[str] = command_texts,
    cwds: st.SearchStrategy[str] = st.just(DEFAULT_CWD),
) -> st.SearchStrategy[dict[str, Any]]:
    """Hook_Input dictionaries with every field present and well-formed.

    `tool_input.cwd` is a string or null, as observed on kiro-cli 3.8.0 (V3).
    """
    tool_input = st.builds(
        lambda command, cwd: {"command": command, "cwd": cwd},
        commands,
        st.one_of(cwds, st.none()),
    )
    return st.builds(
        lambda session_id, cwd, ti: {
            "hook_event_name": "PreToolUse",
            "cwd": cwd,
            "session_id": session_id,
            "tool_name": "execute_bash",
            "tool_input": ti,
        },
        _session_ids,
        cwds,
        tool_input,
    )


def corruptible_hook_inputs(
    commands: st.SearchStrategy[str] = command_texts,
    cwds: st.SearchStrategy[str] = st.just(DEFAULT_CWD),
) -> st.SearchStrategy[dict[str, Any]]:
    """Hook_Input dictionaries whose fields are corrupted independently.

    Each of these fields is valid, absent, or malformed on its own:
    `hook_event_name`, `session_id`, `cwd`, `tool_name`, `tool_input`,
    `tool_input.command` and `tool_input.cwd`. A malformed `tool_name` is a
    non-string. An other-string `tool_name` such as `fs_read` is also possible
    and is not a corruption, only a different tool. A malformed `cwd` is a
    relative path, an empty string or a non-string, and an absolute path to a
    directory that does not exist can also appear. `tool_input.cwd` may also be
    null, which is the observed valid shape.
    """
    cwd_values = _fieldwise(
        cwds, st.one_of(_malformed_cwds, _missing_dir_cwds)
    )
    tool_input_cwd = _fieldwise(
        st.one_of(cwds, st.none()),
        st.one_of(_malformed_cwds, _missing_dir_cwds),
    )
    tool_input_command = _fieldwise(
        commands,
        _non_strings,
    )
    tool_input_dict = st.builds(
        lambda command, cwd: _drop_missing({"command": command, "cwd": cwd}),
        tool_input_command,
        tool_input_cwd,
    )
    tool_input = _fieldwise(
        tool_input_dict,
        st.one_of(_non_strings, st.text(max_size=8)),
    )
    tool_name = st.one_of(
        st.just("execute_bash"),
        st.just("execute_bash"),
        st.just("execute_bash"),
        st.sampled_from(["fs_read", "fs_write", "grep", "other_tool"]),
        _non_strings,
        st.just(MISSING),
    )
    hook_event_name = _fieldwise(st.just("PreToolUse"), _non_strings)
    session_id = _fieldwise(_session_ids, _non_strings)

    return st.builds(
        lambda name, cwd, sid, tn, ti: _drop_missing(
            {
                "hook_event_name": name,
                "cwd": cwd,
                "session_id": sid,
                "tool_name": tn,
                "tool_input": ti,
            }
        ),
        hook_event_name,
        cwd_values,
        session_id,
        tool_name,
        tool_input,
    )


_json_non_objects = st.builds(
    json.dumps,
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(),
        st.text(max_size=10),
        st.lists(st.integers(), max_size=3),
    ),
)

# Raw text for the hook stdin: arbitrary text, empty input, JSON that is not an
# object, and truncated JSON.
raw_stdin_texts = st.one_of(
    st.text(max_size=200),
    st.just(""),
    _json_non_objects,
    st.sampled_from(["{", '{"tool_name":', '{"tool_name": "execute_bash", "tool_input": {']),
    valid_hook_inputs().map(lambda d: json.dumps(d)[: max(1, len(json.dumps(d)) // 2)]),
)


# ---------------------------------------------------------------------------
# Manifest strategies
# ---------------------------------------------------------------------------

sha256_digests = st.text(alphabet="0123456789abcdef", min_size=64, max_size=64)

# Event_Ids and restore ids that are safe as file names.
event_ids = st.from_regex(r"[A-Za-z0-9][A-Za-z0-9._-]{0,40}", fullmatch=True)

iso_timestamps = st.datetimes(
    min_value=datetime(2020, 1, 1), max_value=datetime(2040, 1, 1)
).map(lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ"))

# Synthetic absolute paths. They need not exist: a Manifest only records them.
absolute_paths = relative_paths.map(lambda p: "/reliquary-synthetic/" + p)

_short_text = st.text(alphabet=_NAME_ALPHABET, max_size=30)
_optional_text = st.one_of(st.none(), _short_text)
_modes = st.sampled_from([0o400, 0o600, 0o644, 0o664, 0o700, 0o755])
_unverified = st.sampled_from([None, False])

# Status_Reason codes the hook can emit. Free-form on purpose: the schema does
# not close this set, only requires a non-empty code.
_STATUS_REASON_CODES = (
    "too_large",
    "event_size_cap",
    "time_budget",
    "parse_failure",
    "missing_field",
    "malformed_field",
    "cwd_invalid",
    "cd_target_missing",
    "cd_target_unresolvable",
    "not_a_git_repo",
    "git_failed",
    "internal_error:ValueError",
    "internal_error:OSError",
)

status_reasons = st.builds(
    StatusReason,
    code=st.sampled_from(_STATUS_REASON_CODES),
    message=_short_text,
    detail=_optional_text,
)

captured_files = st.builds(
    CapturedFile,
    path=relative_paths,
    digest=sha256_digests,
    size=st.integers(min_value=0, max_value=5 * 1024 * 1024),
    mode=_modes,
    mtime=iso_timestamps,
)

skipped_files = st.builds(
    SkippedFile, path=relative_paths, reason_code=st.sampled_from(list(ReasonCode))
)

# JSON-safe values for the raw cwd fields, which the Manifest keeps as received.
_raw_cwd_values = st.one_of(
    st.none(),
    absolute_paths,
    st.sampled_from(["", "relative/dir", "./here"]),
    st.integers(min_value=-5, max_value=5),
    st.booleans(),
    st.lists(st.integers(min_value=0, max_value=3), max_size=2),
)


def _counts_for(status: Status) -> st.SearchStrategy[tuple[int, int, bool]]:
    """(captured, skipped, failed) triples that compute_status maps to `status`."""
    some = st.integers(min_value=1, max_value=4)
    any_count = st.integers(min_value=0, max_value=4)
    if status is Status.PROTECTED:
        return st.tuples(some, st.just(0), st.just(False))
    if status is Status.PARTIAL:
        return st.tuples(some, some, st.just(False))
    if status is Status.NOT_PROTECTED:
        return st.one_of(
            st.tuples(st.just(0), some, st.just(False)),
            st.tuples(any_count, any_count, st.just(True)),
        )
    return st.tuples(st.just(0), st.just(0), st.just(False))


def _draw_entry(
    draw: Any, path: str, skip_code: ReasonCode | None, overwrite: bool
) -> RestoreEntry:
    """One consistent Restore_Entry for a selected file of the Event."""
    if skip_code is not None:
        return RestoreEntry(
            path=path,
            outcome=Outcome.FAILED,
            outcome_reason=OutcomeReason.NOT_CAPTURED,
            verified=draw(_unverified),
            skip_reason_code=skip_code,
        )
    kind = draw(st.sampled_from(["verified", "mismatch", "refused", "failed"]))
    if kind == "verified":
        displaced = draw(sha256_digests) if overwrite and draw(st.booleans()) else None
        return RestoreEntry(
            path=path,
            outcome=Outcome.RESTORED_VERIFIED,
            outcome_reason=None,
            verified=True,
            displaced_blob=displaced,
        )
    if kind == "mismatch":
        leftover = path + ".tmp-1234-0" if draw(st.booleans()) else None
        return RestoreEntry(
            path=path,
            outcome=Outcome.RESTORED_HASH_MISMATCH,
            outcome_reason=OutcomeReason.HASH_MISMATCH,
            verified=False,
            leftover_temp_path=leftover,
        )
    if kind == "refused":
        reasons = [
            OutcomeReason.TARGET_IS_SYMLINK,
            OutcomeReason.TARGET_IS_DIRECTORY,
            OutcomeReason.TARGET_NOT_REGULAR,
        ]
        if not overwrite:
            reasons.append(OutcomeReason.TARGET_EXISTS)
        return RestoreEntry(
            path=path,
            outcome=Outcome.REFUSED_EXISTS,
            outcome_reason=draw(st.sampled_from(reasons)),
            verified=draw(_unverified),
        )
    reasons = [
        OutcomeReason.OUTSIDE_WORKSPACE,
        OutcomeReason.BLOB_MISSING,
        OutcomeReason.WRITE_FAILED,
    ]
    if overwrite:
        reasons.append(OutcomeReason.OVERWRITE_CAPTURE_FAILED)
    reason = draw(st.sampled_from(reasons))
    error_class = None
    if reason is OutcomeReason.WRITE_FAILED:
        error_class = draw(st.sampled_from([None, "OSError", "PermissionError"]))
    return RestoreEntry(
        path=path,
        outcome=Outcome.FAILED,
        outcome_reason=reason,
        verified=False,
        error_class=error_class,
    )


def _draw_record(
    draw: Any, captured: list[CapturedFile], skipped: list[SkippedFile]
) -> RestoreRecord:
    """One Restore_Record whose entries cover every file of the Event."""
    overwrite = draw(st.booleans())
    skip_codes = {s.path: s.reason_code for s in skipped}
    all_paths = [c.path for c in captured] + [s.path for s in skipped]

    requested: list[str] | None = None
    if draw(st.booleans()) and all_paths:
        requested = draw(
            st.lists(st.sampled_from(all_paths), min_size=1, max_size=len(all_paths), unique=True)
        )
    unknown: list[str] = []
    if requested is not None and draw(st.booleans()):
        unknown = ["not-in-grave/" + draw(relative_paths)]
        requested = requested + unknown

    entries: list[RestoreEntry] = []
    for path in all_paths:
        if requested is not None and path not in requested:
            entries.append(
                RestoreEntry(
                    path=path,
                    outcome=Outcome.NOT_REQUESTED,
                    outcome_reason=OutcomeReason.NOT_SELECTED,
                    verified=None,
                )
            )
        else:
            entries.append(_draw_entry(draw, path, skip_codes.get(path), overwrite))
    for path in unknown:
        entries.append(
            RestoreEntry(
                path=path,
                outcome=Outcome.FAILED,
                outcome_reason=OutcomeReason.NOT_IN_GRAVE,
                verified=False,
            )
        )

    summary = {o.value: sum(1 for e in entries if e.outcome is o) for o in Outcome}
    return RestoreRecord(
        restore_id=draw(event_ids),
        created_at=draw(iso_timestamps),
        overwrite=overwrite,
        requested_paths=requested,
        summary=summary,
        entries=entries,
    )


@st.composite
def manifests(
    draw: Any,
    statuses: tuple[Status, ...] = tuple(Status),
    with_restore_records: bool = True,
) -> Manifest:
    """Valid Manifest instances.

    Covers every Status, every ReasonCode (as a Skipped_File reason), every
    Outcome and OutcomeReason (in Restore_Entries), and every optional field,
    set and unset. Invariants that hold for every drawn value:

    - candidates are unique and equal captured paths plus skipped paths, so the
      candidate count equals captured count plus skipped count;
    - `status` equals `compute_status` of the final counts;
    - every Status except PROTECTED has a Status_Reason with a code, and
      NOTHING_AT_RISK has exactly the `no_candidates` reason;
    - no Restore_Record exists for NOTHING_AT_RISK, and every record has one
      entry per captured and skipped file, with an Outcome_Reason on every
      entry except `restored_verified`;
    - `to_json` does not raise and `from_json(to_json(m)) == m`.

    `statuses` restricts which Status values may be drawn. Contents are
    synthetic: paths, digests and text are made up, and no file bytes appear.
    """
    status = draw(st.sampled_from(tuple(statuses)))
    n_captured, n_skipped, failed = draw(_counts_for(status))
    assert (
        _manifest.compute_status(n_captured + n_skipped, n_captured, n_skipped, failed)
        is status
    )

    total = n_captured + n_skipped
    paths = draw(st.lists(relative_paths, min_size=total, max_size=total, unique=True))
    captured = [
        CapturedFile(
            path=p,
            digest=draw(sha256_digests),
            size=draw(st.integers(min_value=0, max_value=5 * 1024 * 1024)),
            mode=draw(_modes),
            mtime=draw(iso_timestamps),
        )
        for p in paths[:n_captured]
    ]
    skipped = [
        SkippedFile(path=p, reason_code=draw(st.sampled_from(list(ReasonCode))))
        for p in paths[n_captured:]
    ]
    candidates = draw(st.permutations(paths))

    if status is Status.PROTECTED:
        reasons: list[StatusReason] = []
    elif status is Status.NOTHING_AT_RISK:
        reasons = [
            StatusReason(
                code=_manifest.REASON_NO_CANDIDATES,
                message=_manifest.NOTHING_AT_RISK_TEXT,
                detail=draw(_optional_text),
            )
        ]
    else:
        reasons = draw(st.lists(status_reasons, min_size=1, max_size=3))

    records: list[RestoreRecord] = []
    if with_restore_records and status is not Status.NOTHING_AT_RISK:
        for _ in range(draw(st.integers(min_value=0, max_value=3))):
            records.append(_draw_record(draw, captured, skipped))

    return Manifest(
        event_id=draw(event_ids),
        created_at=draw(iso_timestamps),
        command=draw(_short_text),
        workspace=draw(absolute_paths),
        status=status,
        pattern_ids=draw(st.lists(st.sampled_from(PATTERN_IDS), max_size=3, unique=True)),
        tool_name=draw(st.one_of(st.none(), st.just("execute_bash"), _short_text)),
        hook_event_name=draw(st.one_of(st.none(), st.just("PreToolUse"))),
        session_id=draw(st.one_of(st.none(), _session_ids)),
        raw_tool_input_cwd=draw(_raw_cwd_values),
        raw_top_level_cwd=draw(_raw_cwd_values),
        base_cwd_source=draw(
            st.sampled_from(["tool_input.cwd", "top_level_cwd", "process_cwd"])
        ),
        base_cwd=draw(st.one_of(st.none(), absolute_paths)),
        effective_cwd=draw(st.one_of(st.none(), absolute_paths)),
        git_root=draw(st.one_of(st.none(), absolute_paths)),
        status_reasons=reasons,
        warnings=draw(st.lists(_short_text, max_size=3)),
        candidates=list(candidates),
        captured_files=captured,
        skipped_files=skipped,
        restore_records=records,
    )


# Valid Manifest JSON text, as the writer would produce it.
manifest_texts = manifests().map(_manifest.to_json)


# ---------------------------------------------------------------------------
# Corrupted and closed-set-violating Manifest JSON
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CorruptedManifest:
    """Manifest JSON text that `from_json` must reject.

    `kind` names the corruption family. `named_value` is the text the
    `ManifestParseError` message must contain (the offending value as `repr`
    shows it, or the field name), or None when the value cannot appear in a
    message (an absent or null value, or malformed JSON).
    """

    text: str
    kind: str
    named_value: str | None


_ENUM_VALUES: dict[str, frozenset[str]] = {
    "status": frozenset(s.value for s in Status),
    "outcome": frozenset(o.value for o in Outcome),
    "outcome_reason": frozenset(o.value for o in OutcomeReason),
    "reason_code": frozenset(r.value for r in ReasonCode),
}

# Short printable text, so `repr` never gets long enough to be truncated.
_plain_text = st.text(alphabet=string.ascii_letters + string.digits + "_- ", max_size=20)
_near_misses = st.sampled_from(
    [
        "",
        "protected",
        "Protected",
        "PROTECTED ",
        "RESTORED_VERIFIED",
        "Failed",
        "target-exists",
        "Too_Large",
        "none",
        "null",
    ]
)


def _invalid_enum_values(closed_set: frozenset[str], *, allow_none: bool):
    """Offending values for a closed set: wrong text, near misses, numbers, booleans."""
    options = [
        _plain_text,
        _near_misses,
        st.integers(min_value=-1000, max_value=1000),
        st.booleans(),
    ]
    if allow_none:
        options.append(st.none())
    return st.one_of(*options).filter(
        lambda v: not (isinstance(v, str) and v in closed_set)
    )


def _named(value: object) -> str | None:
    """The text a parse error message holds for an offending value."""
    return None if value is None else repr(value)


def _dump(data: object) -> str:
    return json.dumps(data, indent=2)


# --- literal sections the mutators can add when the base lacks them ---------


def _lit_reason() -> dict:
    return {"code": "parse_failure", "message": "synthetic", "detail": None}


def _lit_captured() -> dict:
    return {"path": "a/b.txt", "digest": "0" * 64, "size": 3, "mode": 420, "mtime": "2026-01-01T00:00:00Z"}


def _lit_skipped() -> dict:
    return {"path": "c/d.txt", "reason_code": "too_large"}


def _lit_entry() -> dict:
    return {
        "path": "a/b.txt",
        "outcome": "failed",
        "outcome_reason": "blob_missing",
        "verified": False,
        "error_class": None,
        "skip_reason_code": None,
        "displaced_blob": None,
        "leftover_temp_path": None,
    }


def _lit_record() -> dict:
    return {
        "restore_id": "r1",
        "created_at": "2026-01-01T00:00:00Z",
        "overwrite": False,
        "requested_paths": None,
        "summary": {o.value: 0 for o in Outcome},
        "entries": [_lit_entry()],
    }


def _ensure_list(d: dict, key: str, literal: dict) -> dict:
    items = d.get(key)
    if not isinstance(items, list) or not items:
        d[key] = [literal]
    return d[key][-1]


def _ensure_reason(d: dict) -> dict:
    return _ensure_list(d, "status_reasons", _lit_reason())


def _ensure_captured(d: dict) -> dict:
    return _ensure_list(d, "captured_files", _lit_captured())


def _ensure_skipped(d: dict) -> dict:
    return _ensure_list(d, "skipped_files", _lit_skipped())


def _ensure_record(d: dict) -> dict:
    return _ensure_list(d, "restore_records", _lit_record())


def _ensure_entry(d: dict) -> dict:
    record = _ensure_record(d)
    if not record.get("entries"):
        record["entries"] = [_lit_entry()]
    return record["entries"][-1]


# Section name to (error message prefix, finder that returns the dict to mutate).
_SECTIONS = {
    "top": ("", lambda d: d),
    "reason": ("status_reasons.", _ensure_reason),
    "captured": ("captured_files.", _ensure_captured),
    "skipped": ("skipped_files.", _ensure_skipped),
    "record": ("restore_records.", _ensure_record),
    "entry": ("entries.", _ensure_entry),
}

_REQUIRED_KEYS = [
    ("top", "event_id"),
    ("top", "created_at"),
    ("top", "command"),
    ("top", "workspace"),
    ("top", "status"),
    ("reason", "code"),
    ("reason", "message"),
    ("captured", "path"),
    ("captured", "digest"),
    ("captured", "size"),
    ("captured", "mode"),
    ("captured", "mtime"),
    ("skipped", "path"),
    ("skipped", "reason_code"),
    ("record", "restore_id"),
    ("record", "created_at"),
    ("record", "overwrite"),
    ("entry", "path"),
    ("entry", "outcome"),
]

# Bad value families, by what the parser expects.
_BAD_VALUES: dict[str, st.SearchStrategy[Any]] = {
    # Never a string, and never null (null is valid for nullable string fields).
    "str": st.one_of(
        st.integers(min_value=-5, max_value=5),
        st.booleans(),
        st.lists(st.integers(min_value=0, max_value=3), max_size=2),
        st.dictionaries(st.sampled_from(["a", "b"]), st.integers(min_value=0, max_value=3), max_size=2),
    ),
    # Never an integer. Booleans count as wrong, and so do floats.
    "int": st.one_of(
        st.text(alphabet=string.ascii_letters, max_size=6),
        st.booleans(),
        st.none(),
        st.floats(min_value=0.5, max_value=9.5),
        st.lists(st.integers(min_value=0, max_value=3), max_size=2),
    ),
    # Never a boolean, and never null for a required boolean.
    "bool": st.one_of(
        st.integers(min_value=-5, max_value=5),
        st.text(alphabet=string.ascii_letters, max_size=6),
        st.none(),
        st.lists(st.integers(min_value=0, max_value=3), max_size=2),
    ),
    # Never a boolean or null for an optional boolean (None is valid there).
    "optional_bool": st.one_of(
        st.integers(min_value=-5, max_value=5),
        st.text(alphabet=string.ascii_letters, min_size=1, max_size=6),
        st.lists(st.integers(min_value=0, max_value=3), max_size=2),
    ),
    # Never a list, and never null (null reads as an empty list).
    "list": st.one_of(
        st.text(alphabet=string.ascii_letters, min_size=1, max_size=6),
        st.integers(min_value=-5, max_value=5),
        st.booleans(),
        st.dictionaries(st.sampled_from(["a", "b"]), st.integers(min_value=0, max_value=3), max_size=2),
    ),
    # Never an object, and never null.
    "obj": st.one_of(
        st.text(alphabet=string.ascii_letters, min_size=1, max_size=6),
        st.integers(min_value=-5, max_value=5),
        st.booleans(),
        st.lists(st.integers(min_value=0, max_value=3), max_size=2),
    ),
    # A list that holds non-strings, for lists of strings.
    "str_list": st.lists(st.integers(min_value=0, max_value=3), min_size=1, max_size=2),
}

_MISTYPED_FIELDS = [
    ("top", "event_id", "str"),
    ("top", "created_at", "str"),
    ("top", "command", "str"),
    ("top", "workspace", "str"),
    ("top", "tool_name", "str"),
    ("top", "hook_event_name", "str"),
    ("top", "session_id", "str"),
    ("top", "base_cwd_source", "str"),
    ("top", "base_cwd", "str"),
    ("top", "effective_cwd", "str"),
    ("top", "git_root", "str"),
    ("top", "pattern_ids", "list"),
    ("top", "pattern_ids", "str_list"),
    ("top", "warnings", "list"),
    ("top", "warnings", "str_list"),
    ("top", "candidates", "list"),
    ("top", "candidates", "str_list"),
    ("top", "status_reasons", "list"),
    ("top", "captured_files", "list"),
    ("top", "skipped_files", "list"),
    ("top", "restore_records", "list"),
    ("reason", "code", "str"),
    ("reason", "message", "str"),
    ("reason", "detail", "str"),
    ("captured", "path", "str"),
    ("captured", "digest", "str"),
    ("captured", "mtime", "str"),
    ("captured", "size", "int"),
    ("captured", "mode", "int"),
    ("skipped", "path", "str"),
    ("record", "restore_id", "str"),
    ("record", "created_at", "str"),
    ("record", "overwrite", "bool"),
    ("record", "requested_paths", "list"),
    ("record", "requested_paths", "str_list"),
    ("record", "summary", "obj"),
    ("entry", "path", "str"),
    ("entry", "verified", "optional_bool"),
    ("entry", "error_class", "str"),
    ("entry", "displaced_blob", "str"),
    ("entry", "leftover_temp_path", "str"),
]


def _base_dict(m: Manifest) -> dict:
    return _manifest.manifest_to_dict(m)


@st.composite
def _malformed_json(draw: Any) -> CorruptedManifest:
    """Text that is not JSON at all, or a truncated Manifest document."""
    options = [
        st.sampled_from(["", "{", "[", "not json", "{'a': 1}", '{"a": }', "{,}", "\x00"]),
        st.text(max_size=40).filter(_is_invalid_json),
    ]
    text = draw(st.one_of(*options))
    if draw(st.booleans()):
        # A strict prefix of a Manifest document is never valid JSON.
        full = _manifest.to_json(draw(manifests()))
        text = full[: draw(st.integers(min_value=0, max_value=len(full) - 1))]
    return CorruptedManifest(text=text, kind="malformed_json", named_value=None)


def _is_invalid_json(text: str) -> bool:
    try:
        json.loads(text)
    except ValueError:
        return True
    return False


@st.composite
def _not_an_object(draw: Any) -> CorruptedManifest:
    value = draw(
        st.one_of(
            st.none(),
            st.booleans(),
            st.integers(),
            st.text(max_size=10),
            st.lists(st.integers(), max_size=3),
        )
    )
    return CorruptedManifest(text=json.dumps(value), kind="not_object", named_value=None)


@st.composite
def _unsupported_schema_version(draw: Any) -> CorruptedManifest:
    base = _base_dict(draw(manifests()))
    # Not 1, and not 1.0 or True, which Python treats as equal to 1.
    bad = st.one_of(
        st.integers(min_value=-1000, max_value=1000).filter(lambda v: v != 1),
        st.floats(min_value=1.5, max_value=9.5),
        _plain_text,
        st.booleans(),
        st.lists(st.integers(min_value=0, max_value=3), max_size=2),
        st.just(None),
    )
    value = draw(bad)
    if draw(st.integers(min_value=0, max_value=5)) == 0:
        del base["schema_version"]
        return CorruptedManifest(_dump(base), "schema_version", None)
    base["schema_version"] = value
    return CorruptedManifest(_dump(base), "schema_version", _named(value))


def _closed_set_violation(kind: str, section: str, key: str, *, allow_none: bool):
    @st.composite
    def build(draw: Any) -> CorruptedManifest:
        base = _base_dict(draw(manifests()))
        target = _SECTIONS[section][1](base)
        value = draw(_invalid_enum_values(_ENUM_VALUES[kind], allow_none=allow_none))
        target[key] = value
        return CorruptedManifest(_dump(base), kind, _named(value))

    return build()


@st.composite
def _missing_field(draw: Any) -> CorruptedManifest:
    section, key = draw(st.sampled_from(_REQUIRED_KEYS))
    base = _base_dict(draw(manifests()))
    prefix, finder = _SECTIONS[section]
    del finder(base)[key]
    return CorruptedManifest(_dump(base), "missing_field", prefix + key)


@st.composite
def _mistyped_field(draw: Any) -> CorruptedManifest:
    section, key, family = draw(st.sampled_from(_MISTYPED_FIELDS))
    base = _base_dict(draw(manifests()))
    prefix, finder = _SECTIONS[section]
    finder(base)[key] = draw(_BAD_VALUES[family])
    return CorruptedManifest(_dump(base), "mistyped_field", prefix + key)


@st.composite
def _mistyped_summary_count(draw: Any) -> CorruptedManifest:
    base = _base_dict(draw(manifests()))
    record = _ensure_record(base)
    outcome = draw(st.sampled_from([o.value for o in Outcome]))
    record["summary"][outcome] = draw(_BAD_VALUES["int"])
    return CorruptedManifest(_dump(base), "mistyped_field", f"summary count for {outcome!r}")


@st.composite
def _non_object_item(draw: Any) -> CorruptedManifest:
    """A list item that should be an object but is not."""
    key, label = draw(
        st.sampled_from(
            [
                ("captured_files", "captured_files entry"),
                ("skipped_files", "skipped_files entry"),
                ("status_reasons", "status_reasons entry"),
                ("restore_records", "restore_records entry"),
            ]
        )
    )
    base = _base_dict(draw(manifests()))
    base[key] = [draw(st.one_of(st.integers(), st.text(max_size=5), st.none(), st.lists(st.integers(), max_size=2)))]
    return CorruptedManifest(_dump(base), "mistyped_field", label)


# Closed-set violations only: the cases of Requirement 12.8, plus the schema version.
closed_set_violations: st.SearchStrategy[CorruptedManifest] = st.one_of(
    _unsupported_schema_version(),
    _closed_set_violation("status", "top", "status", allow_none=True),
    _closed_set_violation("outcome", "entry", "outcome", allow_none=True),
    _closed_set_violation("outcome_reason", "entry", "outcome_reason", allow_none=False),
    _closed_set_violation("reason_code", "skipped", "reason_code", allow_none=True),
    _closed_set_violation("reason_code", "entry", "skip_reason_code", allow_none=False),
)

# Every kind of corrupted Manifest JSON the parser must reject.
corrupted_manifests: st.SearchStrategy[CorruptedManifest] = st.one_of(
    _malformed_json(),
    _not_an_object(),
    closed_set_violations,
    _missing_field(),
    _mistyped_field(),
    _mistyped_summary_count(),
    _non_object_item(),
)
