# Design Document

## Overview

Reliquary-core is the undo layer behind the product: the Hook that snapshots files before a destructive shell command runs, the Store that holds the bytes, the Manifest that records what happened, the Restore_Engine that brings files back, and the two surfaces an agent or a developer actually touches, the MCP_Server and the CLI. The crypt dashboard and the Kiro Power packaging are separate specs and are not designed here.

The design follows the module layout in `structure.md` exactly: `detect.py` is a pure function module with no filesystem writes, `restore.py` holds the only restore logic, and the dependency direction is one-way: `hook.py` depends on `detect.py`, `store.py` and `manifest.py`; `cli.py` and `mcp_server.py` depend on `restore.py`, `manifest.py` and `store.py`; nothing imports `cli.py`, `hook.py` or the (out of scope) `crypt/` package.

Three properties drive every design decision below:

1. **Speed and safety on the hot path.** The Hook runs on every shell tool call Kiro makes. It must decide "not destructive" in well under a millisecond for the common case, and must never raise, never block, and never print file bytes. Requirements 1 to 3 and 28.
2. **Honesty of the Manifest.** The Status a Manifest reports must be computable purely from the final counts of Candidates, Captured_Files and Skipped_Files (Requirement 13), so no code path can special-case a status value by hand.
3. **One restore implementation.** All restore safety guarantees, no-overwrite by default, workspace containment, SHA-256 verification, write-back, live only in `restore.py` (Requirements 15 to 20), and the MCP_Server and CLI are thin callers.

## Architecture

### Module dependency graph

```mermaid
graph TD
    hook[hook.py] --> detect[detect.py]
    hook --> store[store.py]
    hook --> manifest[manifest.py]
    cli[cli.py] --> restore[restore.py]
    cli --> manifest
    cli --> store
    mcp[mcp_server.py] --> restore
    mcp --> manifest
    mcp --> store
    restore --> store
    restore --> manifest
    detect -.pure, no FS writes.-> detect
```

`detect.py` has no outgoing arrow to `store.py` or `manifest.py`: it is pure text-in, structured-data-out, which is what makes it safe to drive with Hypothesis without a temp filesystem.

### Hook capture flow (sequence)

```mermaid
sequenceDiagram
    participant Kiro
    participant hook as hook.py
    participant detect as detect.py
    participant git as git subprocess
    participant store as store.py
    participant manifest as manifest.py

    Kiro->>hook: stdin JSON (Hook_Input)
    hook->>hook: parse JSON defensively
    hook->>detect: match(command_text)
    alt no Pattern_Id matched
        hook->>Kiro: exit 0, no Manifest
    else at least one Pattern_Id matched
        hook->>hook: resolve Base_Cwd, Leading_Cd, Effective_Cwd
        hook->>git: git rev-parse --show-toplevel (bounded timeout)
        hook->>detect: resolve_candidates(pattern, effective_cwd, git state)
        loop each Candidate, within Time_Budget
            hook->>hook: classify (ignored, size cap, symlink, ...)
            hook->>store: write_blob(bytes) for files that pass
        end
        hook->>manifest: write(event) atomically
        hook->>Kiro: exit 0
    end
```

### Restore flow (sequence)

```mermaid
sequenceDiagram
    participant Caller as CLI or MCP_Server
    participant restore as restore.py
    participant manifest as manifest.py
    participant store as store.py

    Caller->>restore: preview_or_restore(event_id, paths, overwrite)
    restore->>manifest: read(event_id)
    loop each selected Captured_File
        restore->>restore: resolve target path, containment check
        alt target exists and not overwrite
            restore->>restore: Outcome = refused_exists
        else
            alt overwrite and target exists
                restore->>store: write_blob(existing bytes) as Displaced_Blob
            end
            restore->>store: read_blob(digest)
            restore->>restore: write temp file, sha256, compare
            restore->>restore: atomic rename to target, Outcome = restored_verified or restored_hash_mismatch
        end
    end
    restore->>manifest: append Restore_Record atomically
    restore->>Caller: Restore_Result
```

## Components and Interfaces

### `detect.py` (pure)

No filesystem access, no imports beyond the standard library's text and regex facilities. Every function takes strings or already-resolved values and returns plain data (dataclasses, tuples, lists). This is what the module guarantee in `structure.md` buys: it can be fuzzed with Hypothesis on raw strings without a temp directory.

Key functions:

- `split_segments(command: str) -> list[str]`: splits on `;`, `&&`, `||`, `|`, `&`, newline, and descends into `sh -c "..."` / `bash -c "..."` / `zsh -c "..."` string arguments (Requirement 5.1, 5.2). Never raises; unparsable input yields a best-effort token list plus a flag `parse_failure: bool`.
- `match_segment(segment: str) -> list[PatternMatch]`: returns zero or more `PatternMatch(pattern_id, raw_targets, flags)` for one segment (Requirement 4). Pure string/regex matching, no filesystem checks (an existing-path check such as "mv destination exists" is deferred to Candidate resolution in `hook.py`, which does touch the filesystem; `detect.py` only extracts the operand).
- `resolve_cd_chain(command: str) -> CdResolution`: extracts Leading_Cd segments and any non-leading `cd` segments, returning directory tokens and a per-segment resolvability flag (variable reference, command substitution, glob, missing operand, `-` operand) without touching the filesystem (Requirement 1.8 to 1.11, 5.4, 5.8).
- `is_glob(token: str) -> bool`, `is_unresolvable_token(token: str) -> bool`: small pure predicates shared by the above.

`detect.py` never imports `subprocess`, `os.path.exists`, or anything that touches disk. Filesystem-dependent resolution (existing file checks for `mv`/`truncate_redirect`, git status for git patterns, glob expansion) happens in `hook.py`, which calls into `detect.py` for the pure parsing step first.

### `hook.py`

The PreToolUse entry point. Structure:

```python
def main() -> int:
    try:
        raw = sys.stdin.read()
    except Exception:
        _write_fallback_or_stderr(...)
        return 0
    try:
        _run(raw)
    except Exception as exc:
        _safe_not_protected(reason=f"internal_error:{type(exc).__name__}")
    return 0
```

`main()` never lets an exception escape; `_run` holds the real logic and every step inside it is wrapped so a failure degrades the Status rather than raising. Heavy imports (`hashlib`, `shutil`, `subprocess`, `json` manifest writer) are imported inside `_run`, after `detect.split_segments`/`match_segment` have confirmed at least one Pattern_Id matched, so a non-destructive command returns in microseconds without importing anything beyond `sys` and a tiny JSON pre-check.

Responsibilities, in order:
1. Parse stdin defensively (`json.loads`; catch `json.JSONDecodeError` and non-dict results) -> Requirement 2.6.
2. Validate/extract `tool_name`; if not `execute_bash`, exit 0 with no Manifest (Requirement 1.3). If absent or malformed, fall through to a `NOT_PROTECTED` Manifest path (Requirement 1.15, 1.16) **only if** a later check needs a Manifest, since per Requirement 1.5 the Hook matches the command text before it looks at cwd fields, so a structurally-broken but non-matching event still creates no Manifest. Concretely: `tool_name`/`tool_input.command` must be read and `detect.match_segment` run before any cwd field is inspected; a missing/malformed `tool_input.command` is itself treated as "cannot determine a match" only after confirming `tool_name == execute_bash`, in which case Requirement 1.15/1.16 applies.
3. Run `detect.split_segments` + `detect.match_segment` on the command text. No match -> exit 0, no Manifest (Requirement 1.1, 1.5).
4. At least one match: start the Time_Budget clock, resolve Base_Cwd / Leading_Cd / Effective_Cwd (Requirement 1.6 to 1.14), resolve the Workspace via a bounded `git rev-parse --show-toplevel --is-inside-work-tree` subprocess (Requirement 6, 3.2, 3.3).
5. For each matched Pattern_Id, resolve Candidates (`_candidates.py`-style private helpers inside `hook.py`, or a small internal submodule; kept inside `hook.py`'s private namespace since `structure.md` does not list a separate module and introducing one is unwarranted for this scope) per Requirement 7.
6. Classify each Candidate (ignored/allowlist, size caps, symlink, not-regular, outside workspace, `.git` internal, unresolvable) per Requirements 8 and 9, respecting the remaining Time_Budget (Requirement 3.1).
7. Call `store.write_blob(bytes)` for every Candidate that passes classification; a write failure yields Reason_Code `write_failed` and the loop continues (Requirement 11.6).
8. Compute Status purely from final counts (Requirement 13.6, 13.8) and call `manifest.write(event)`.
9. On any failure writing the Manifest, fall back to `store.write_fallback_line(...)`; if that also fails, print one reason line to stderr (Requirement 2.4, 2.5).

### `store.py`

```python
STORE_ROOT: Path  # from RELIQUARY_HOME or ~/.reliquary

def ensure_store_root() -> Path: ...
def write_blob(data: bytes) -> str:              # returns sha256 hex digest, dedups automatically
def read_blob(digest: str) -> bytes: ...
def blob_exists(digest: str) -> bool: ...
def write_fallback_line(event_id: str, ts: str, reason: str) -> None: ...
def load_config() -> Config: ...                 # reads config.json, returns defaults on any failure
def prune(older_than_days: int, confirm: bool) -> PruneResult: ...
```

`write_blob` writes to `blobs/<digest[:2]>/<digest>.tmp-<pid>-<counter>` in the same directory as the final name, then `os.replace`s it onto `blobs/<digest[:2]>/<digest>` (Requirement 11.4). Directories are created with mode `0700`, blob files with mode `0600` (Requirement 11.1). Deduplication is automatic: if the final path already exists, the temp file is discarded (same bytes, same digest, so no correctness loss) rather than treated as an error (Requirement 11.3).

`prune` is the only function anywhere in the package that unlinks a Blob or a Manifest file (Requirement 27.5), and it defaults to a dry-run `PruneResult` unless `confirm=True` (Requirement 27.1 to 27.4).

### `manifest.py`

```python
@dataclass
class Manifest:
    schema_version: int
    event_id: str
    created_at: str          # UTC ISO 8601
    command: str
    pattern_ids: list[str]
    tool_name: str | None
    hook_event_name: str | None
    session_id: str | None
    raw_tool_input_cwd: object
    raw_top_level_cwd: object
    base_cwd_source: str      # "tool_input.cwd" | "top_level_cwd" | "process_cwd"
    base_cwd: str | None
    effective_cwd: str | None
    git_root: str | None
    workspace: str
    status: str               # Status
    status_reasons: list[StatusReason]
    warnings: list[str]
    candidates: list[str]
    captured_files: list[CapturedFile]
    skipped_files: list[SkippedFile]
    restore_records: list[RestoreRecord]

def new_event_id() -> str: ...          # ULID-like: UTC timestamp prefix + random suffix, sorts in creation order
def write(manifest: Manifest) -> None: ...     # atomic temp-file + os.replace, same directory
def read(event_id: str) -> Manifest: ...
def read_all(workspace: str | None) -> Iterator[Manifest | ManifestReadError]: ...
def append_restore_record(event_id: str, record: RestoreRecord) -> bool: ...  # atomic rewrite; False if it could not be written
def to_json(manifest: Manifest) -> str: ...
def from_json(text: str) -> Manifest: ...       # raises ManifestParseError naming file + reason on bad schema_version/closed-set violation
```

`write`/`read` round-trip through `to_json`/`from_json`; Requirement 12.6's round-trip property is a direct test of these two functions. `from_json` is where the closed-set validation of Requirement 12.8 lives, so a corrupted or hand-edited Manifest fails loudly for that one file while `read_all` (used by `list`/`list_graves`) continues with the rest (Requirement 12.7).

### `restore.py`

The only restore logic in the codebase (Requirement 20.9, 26.9, 22.7).

```python
def preview(event_id: str, paths: list[str] | None, overwrite: bool, replace_committed: bool = False) -> RestoreResult: ...
def restore(event_id: str, paths: list[str] | None, overwrite: bool, replace_committed: bool = False) -> RestoreResult: ...
```

Both share a private `_plan_and_maybe_execute(event_id, paths, overwrite, execute: bool, replace_committed: bool = False)` so the Outcome-prediction logic in preview can never drift from the Outcome logic in a real restore; `execute=False` skips every filesystem write and leaves `verified` null (Requirement 15.2, 15.3). The Head_Match of Requirement 29 is one more private step of the same planner (`_HeadProber`), so the preview prediction and the real decision cannot drift. Containment (`_resolve_target`), the write-verify-rename sequence (`_restore_one_file`), and the "no-op for `NOTHING_AT_RISK`" short-circuit are each a single private function so Requirements 16 to 20 are implemented once and exercised by both call paths.

#### Head_Match and `replace_committed` (Requirement 29)

The default stays as it was: an existing target is refused. `replace_committed` adds one more way for an existing **regular file** to be replaceable: its bytes equal the blob of the same path in git HEAD of the recorded Workspace. This targets the observed `git reset --hard` case, where the files survive with their committed bytes and the captured edits are the data worth restoring. It does not enable a general overwrite.

Decision for an existing target (the new column is the only change):

| Target kind | Flags | Result |
|---|---|---|
| symlink, directory, other | any | refused with the type reason, git is not queried |
| regular file | none | `refused_exists` / `target_exists` (preview still reports `current_file_matches_head`) |
| regular file | `overwrite` | replaced after the Displaced_Blob capture, as before |
| regular file | `replace_committed`, identical to HEAD | replaced after the Displaced_Blob capture |
| regular file | `replace_committed`, differs from HEAD | `refused_exists` / `target_exists` |
| regular file | `replace_committed`, HEAD has no regular blob at the path | `refused_exists` / `not_in_head` |
| regular file | `replace_committed`, git cannot answer | `refused_exists` / `head_unavailable` |
| regular file | both | replaced, `replace_committed_used` true when it matched HEAD |

`_HeadProber` (private, one per plan, created lazily):

- Runs `git ls-tree -z -l HEAD -- <relpath>` and, only when the HEAD blob size equals the file size, `git cat-file blob <oid>`. Both are read-only, run without a shell with `cwd` set to the real Workspace, the path made relative to the Workspace from the resolved target (so a symlinked directory inside the Workspace cannot make the lookup and the file read disagree), and `stdin` closed.
- Environment: inherited, minus `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_COMMON_DIR`, `GIT_OBJECT_DIRECTORY`, `GIT_ALTERNATE_OBJECT_DIRECTORIES`, `GIT_NAMESPACE` and `GIT_PREFIX`. Added: `GIT_OPTIONAL_LOCKS=0`, `GIT_TERMINAL_PROMPT=0`, `GIT_NO_REPLACE_OBJECTS=1` and `GIT_CEILING_DIRECTORIES=<parent of the Workspace>`, so git never discovers a repository above the Workspace.
- Each call has a timeout of `GIT_TIMEOUT_SECONDS` (10 s) capped by an overall `HEAD_PROBE_DEADLINE_SECONDS` (30 s) per plan. Any failure (git missing, timeout, a non-zero exit such as no repository or no HEAD) marks the prober dead, so the remaining files of that plan get `head_unavailable` without further spawns.
- Only a mode `100644` or `100755` blob entry counts. A tree, a symlink (`120000`) or a submodule entry is `not_in_head`. An empty `ls-tree` result is `not_in_head`.
- Bytes are compared by SHA-256 (file read with `O_NOFOLLOW`, then the `cat-file` output), never by printing. The comparison is on stored blob bytes, so a work tree file that differs only through line ending conversion is not identical and is refused.
- The probe returns the SHA-256 of the HEAD blob. At execution, after the file's bytes are captured as the Displaced_Blob, the digest of the captured bytes must equal that value. If it does not (the file changed between the check and the capture) and `overwrite` is not set, the file is left unchanged and refused as `target_exists` with `current_file_matches_head` false. This closes the check-then-act gap without a second git call.

When the probe runs: always in `preview` for existing regular-file targets, because it is cheap and helps the agent decide, but acted on only when `replace_committed` is true. In a real `restore` the prober is created only when `replace_committed` is true, so a restore without the flag spawns no git process (Requirement 29.11).

**Field name and alias.** The per-file finding is named `current_file_matches_head` because it describes the file that is on disk now, not the captured copy. A fresh agent in a real `git reset --hard` trial (`eval/results/reset3-*/git_reset_hard-2`) read the old name `matches_head` as a statement about the captured bytes, judged the preview wrong because the captured bytes differ from HEAD, and did not restore. The old name `matches_head` stays for one version as a deprecated alias with the same value. It is written next to the new key in `RestoreEntry` output, `RestoreResult.to_dict()` and the Manifest JSON, so the MCP results and the CLI `show --json` output carry both. It is written to disk on purpose: a Manifest then stays readable by an older Reliquary, and the round trip is stable because the parser reads either key, prefers `current_file_matches_head` when both are present, and re-serializes both from the one value. In code `RestoreEntry.matches_head` is a property over the new field. The alias is deprecated and will be removed in the next version.

`RestoreResult` gains `replace_committed` (the requested flag), `identical_to_head` (paths whose `current_file_matches_head` is true) and `head_note` (the plain-words text of Requirement 29.10, set only when the flag is set and `identical_to_head` is not empty). The text is the constant `manifest.IDENTICAL_TO_HEAD_NOTE`, exactly: "The file on disk now is identical to the last commit. The captured copy holds your uncommitted version. Restoring with replace_committed swaps them, and the committed version stays in git.". Output names `identical_to_head` and `head_note` are unchanged. `would_displace` also lists the files that would be replaced under the flag.

### `mcp_server.py`

A hand-rolled stdio JSON-RPC 2.0 loop (`for line in sys.stdin: ...`, `json.dumps(...)` to stdout), no SDK. Exposes exactly four tools (Requirement 21.3): `list_graves`, `show_manifest`, `preview_restore`, `restore`. `preview_restore` and `restore` take an additional optional boolean `replace_committed` (default false), validated like `overwrite` (a non-boolean gives `-32602`) and passed through to `restore.preview` and `restore.restore`. Their descriptions carry the guidance of Requirement 29.15 so an agent that meets `target_exists` after `git reset --hard` knows what to do next. They name the per-file field `current_file_matches_head`, say that it describes the file currently on disk and not the captured copy (which holds the uncommitted version), give the plain meaning of the preview message, and say that `matches_head` is a deprecated alias. Each tool handler is a thin wrapper: parse/validate arguments (invalid -> `-32602`), call into `manifest.py`/`restore.py`, serialize the result. No restore logic lives here (Requirement 22.7).

### `cli.py`

`argparse`-based with subcommands `install`, `list`, `show`, `restore`, `prune`, mapping 1:1 to Requirements 23 to 27. `restore` has the extra flag `--replace-committed`, which works with `--preview` and is passed to the Restore_Engine as `replace_committed=True`. Entry lines gain `current_file_matches_head=true|false` when the value is not null, and `replace_committed_used=true` when set. For each path in `identical_to_head` the CLI prints the plain-words note. The CLI computes none of it. Every subcommand is a thin wrapper over `manifest.py`, `store.py` and `restore.py`; `install` is the only subcommand with CLI-specific logic (merging into Kiro's hook/MCP config files) since no other module needs to know about Kiro's config file formats.

#### `install` and Kiro configuration shapes

Based on the current Kiro CLI V3 hook and MCP configuration formats:

- Hook file: a standalone JSON file at `.kiro/hooks/reliquary.json` (workspace scope) or `~/.kiro/hooks/reliquary.json` (global scope), schema `{"version": "v1", "hooks": [{"name": "reliquary-capture", "trigger": "PreToolUse", "matcher": "execute_bash", "action": {"type": "command", "command": "<python> -m reliquary.hook"}}]}`. `install` writes or merges this file without disturbing any other hook entries in it (Requirement 24.4).
- MCP file: `.kiro/settings/mcp.json` (workspace) or `~/.kiro/settings/mcp.json` (global), schema `{"mcpServers": {"reliquary": {"command": "<python>", "args": ["-m", "reliquary.mcp_server"]}}}`, merged the same way.
- `install` run twice with the same scope reads the existing file, checks whether the `reliquary` entries already match, and writes only when they do not, so a byte-for-byte second run is idempotent (Requirement 24.6).

## Data Models

### Enumerations (closed sets from the Glossary)

```python
class PatternId(str, Enum):
    GIT_CLEAN = "git_clean"
    GIT_RESET_HARD = "git_reset_hard"
    GIT_CHECKOUT = "git_checkout"
    GIT_RESTORE = "git_restore"
    GIT_STASH_UNTRACKED = "git_stash_untracked"
    RM = "rm"
    MV_OVERWRITE = "mv_overwrite"
    TRUNCATE_REDIRECT = "truncate_redirect"
    FIND_DELETE = "find_delete"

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
    NOT_IN_HEAD = "not_in_head"            # replace_committed: HEAD has no regular blob at the path
    HEAD_UNAVAILABLE = "head_unavailable"  # replace_committed: git could not answer
```

### Candidate, Captured_File, Skipped_File

```python
@dataclass
class CapturedFile:
    path: str          # relative to Workspace
    digest: str        # sha256 hex
    size: int
    mode: int
    mtime: str         # UTC ISO 8601

@dataclass
class SkippedFile:
    path: str
    reason_code: ReasonCode
```

### Status_Reason

```python
@dataclass
class StatusReason:
    code: str          # e.g. "no_candidates", "cd_target_missing", "parse_failure", "git_failed", "internal_error:<ExcClass>"
    message: str
    detail: str | None  # e.g. the offending field or directory token name, never file content
```

### Restore_Entry, Restore_Record, Restore_Result

```python
@dataclass
class RestoreEntry:
    path: str
    outcome: Outcome
    outcome_reason: OutcomeReason | None   # null iff outcome is RESTORED_VERIFIED
    verified: bool | None                   # null on preview; true/false on a real restore
    error_class: str | None
    skip_reason_code: ReasonCode | None     # set when outcome_reason is NOT_CAPTURED
    displaced_blob: str | None              # sha256 digest, set only when an existing file was replaced
    leftover_temp_path: str | None
    current_file_matches_head: bool | None = None  # Head_Match of the file on disk now, null when not checked or not applicable
    # matches_head is a deprecated read and write alias of current_file_matches_head, same value,
    # written next to it in to_dict() and in the Manifest JSON, removed in the next version
    replace_committed_used: bool | None = None  # true when the Replace_Committed_Flag authorized the replacement

@dataclass
class RestoreRecord:
    restore_id: str
    created_at: str
    overwrite: bool
    requested_paths: list[str] | None
    summary: dict[str, int]                 # count per Outcome
    replace_committed: bool = False         # optional on disk, absent means false
    entries: list[RestoreEntry]

@dataclass
class RestoreResult:
    is_preview: bool
    recorded: bool                          # false if the Manifest could not be updated after a real restore
    note: str | None                        # e.g. "nothing_to_restore"
    summary: dict[str, int]
    all_selected_verified: bool
    entries: list[RestoreEntry]
    verification_scope_note: str = "SHA-256 verifies file bytes only"
    replace_committed: bool = False
    identical_to_head: list[str] = field(default_factory=list)
    head_note: str | None = None            # manifest.IDENTICAL_TO_HEAD_NOTE, only with the flag and a match
```

### Config

```python
@dataclass
class Config:
    time_budget_ms: int = 300
    per_file_cap_bytes: int = 5 * 1024 * 1024
    per_event_cap_bytes: int = 50 * 1024 * 1024
    allowlist: list[str] = field(default_factory=list)
```

### Hook_Input (external shape, not owned by Reliquary)

```python
# As observed on kiro-cli 3.8.0 (V3) on Linux only.
{
  "hook_event_name": "PreToolUse",
  "cwd": "/abs/path/or/absent",
  "session_id": "abc123",
  "tool_name": "execute_bash",
  "tool_input": {
    "command": "rm -rf build/",
    "cwd": "/abs/path/or/null"
  }
}
```

### Manifest JSON shape (serialized form of the `Manifest` dataclass)

The on-disk JSON mirrors the dataclass field-for-field (Requirement 12.1), with enum values serialized as their string value and nested dataclasses as JSON objects. `schema_version` starts at `1`. Example (abbreviated):

```json
{
  "schema_version": 1,
  "event_id": "01J8X9ZC3K7Q9R2M4N6P8T0VWY",
  "created_at": "2026-11-30T16:40:12.345Z",
  "command": "git clean -fdx",
  "pattern_ids": ["git_clean"],
  "status": "PARTIAL",
  "status_reasons": [{"code": "too_large", "message": "1 file exceeded the per-file size cap", "detail": "vendor/dump.sql"}],
  "captured_files": [{"path": "notes/todo.md", "digest": "9f86...", "size": 42, "mode": 420, "mtime": "2026-11-30T16:40:12Z"}],
  "skipped_files": [{"path": "vendor/dump.sql", "reason_code": "too_large"}],
  "restore_records": []
}
```

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system, essentially a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

The acceptance criteria prework identified many closely related criteria that are different facets of the same underlying rule (for example, the four non-overwrite refusal reasons in Requirements 15 to 17 are branches of one target-state decision, and the Status computation in Requirement 13 is a single pure function of four counts). The properties below consolidate those facets so each property exercises a distinct code path rather than restating a neighbor with a different label.

**`detect.py` (pure, no filesystem)**

### Property 1: Detect never raises

*For any* text, however malformed, oversized, or strangely quoted, `split_segments` and `match_segment` return a result without raising an exception.

**Validates: Requirements 5.6**

### Property 2: Pattern families are matched precisely

*For all* syntactically valid variants of each supported Pattern_Id's command shape (`git clean` with a force option and no dry-run flag, `git reset --hard`, `git checkout -- <paths>`/`git checkout .`, `git restore` of the work tree, `git stash -u`/`--include-untracked`, `rm` with any combination of `-r`/`-R`/`--recursive`/`-f`/`--force`, `mv` onto an existing path, a `>` redirection onto an existing regular file, `find ... -delete`), `match_segment` returns exactly that Pattern_Id for the segment; *for all* variants of the explicitly excluded shapes (`git clean -n`/`--dry-run`, a `>>` append with no other pattern present), it returns no Pattern_Id.

**Validates: Requirements 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7, 4.8, 4.9, 4.10, 4.11**

### Property 3: Segment splitting preserves independent segments

*For any* list of segment strings joined with a random choice of `;`, `&&`, `||`, `|`, `&`, or a newline between each pair, `split_segments` recovers the same number of segments with the same content, in the same order.

**Validates: Requirements 5.1**

### Property 4: Shell wrapper is transparent to matching

*For any* command string and any of `sh -c`, `bash -c`, `zsh -c`, matching the wrapped command `<shell> -c "<command>"` yields the same set of Pattern_Ids as matching `<command>` directly.

**Validates: Requirements 5.2**

### Property 5: `-C` and non-leading `cd` redirect path resolution

*For any* git segment using `-C <dir>` and any later segment preceded by a non-leading `cd <dir>`, resolving that segment's relative paths against `<dir>` is equivalent to resolving the same segment, without the prefix, with its effective directory set to `<dir>`.

**Validates: Requirements 5.3, 5.4**

### Property 6: All matched patterns in a command are reported

*For any* command built by concatenating segments that individually match different Pattern_Ids, the set of Pattern_Ids `match_segment` reports across all segments equals the union of the per-segment matches, with no duplicates and none dropped.

**Validates: Requirements 5.5**

### Property 7: Untokenizable but pattern-looking command text is flagged

*For any* command text that breaks shell tokenization (unbalanced quotes, stray escapes) and still contains a token that begins a supported pattern keyword, `split_segments`/`match_segment` set a `parse_failure` flag rather than silently matching or silently matching nothing.

**Validates: Requirements 5.7**

### Property 8: Unresolvable directory and target tokens are classified consistently

*For any* token that contains a variable reference, a command substitution, or a glob, or a `cd` segment with no operand or the operand `-`, `resolve_cd_chain`'s pure classification marks it unresolvable, with the same classification rule applied whether the token appears as a Leading_Cd directory, a non-leading `cd` directory, or an Explicit_Target.

**Validates: Requirements 1.11, 5.8, 7.9**

**`hook.py` (integration, temp git repos and temp directories)**

### Property 9: A Manifest exists if and only if the event matched

*For any* Hook_Input, however the cwd-related and optional fields are populated or malformed, exactly one Manifest is created when the command text matches at least one Pattern_Id and `tool_name` is `execute_bash`, and no Manifest is created otherwise; matching is evaluated before any cwd field is inspected.

**Validates: Requirements 1.1, 1.2, 1.3, 1.5**

### Property 10: Base_Cwd and Effective_Cwd resolution

*For any* Hook_Input where `tool_input.cwd` is a string, Base_Cwd equals that string; otherwise it equals the top-level `cwd`. *For any* chain of valid Leading_Cd directories, Effective_Cwd is the result of applying each directory in order starting from Base_Cwd; with no Leading_Cd, Effective_Cwd equals Base_Cwd.

**Validates: Requirements 1.6, 1.7, 1.8, 1.9**

### Property 11: Bad Leading_Cd yields NOT_PROTECTED with no capture

*For any* Leading_Cd directory that does not exist, is not a directory, or is classified unresolvable by Property 8, the Hook writes a Manifest with Status `NOT_PROTECTED`, the matching Status_Reason (`cd_target_missing` or `cd_target_unresolvable`) naming the token, and zero Captured_Files.

**Validates: Requirements 1.10, 1.11**

### Property 12: Bad Base_Cwd falls back to the process cwd

*For any* Hook_Input where neither cwd source is a string, or the supplying field is not an absolute-path string, or the resulting path does not exist as a directory, the Hook writes `NOT_PROTECTED` with the matching reason (`missing_field`, `malformed_field`, or `cwd_invalid`) and uses the process working directory as the Effective_Cwd.

**Validates: Requirements 1.12, 1.13, 1.14**

### Property 13: Missing or malformed required fields are named

*For any* Hook_Input missing `tool_name`, or with `tool_name == "execute_bash"` and `tool_input` or `tool_input.command` absent or wrong-typed, the Hook writes `NOT_PROTECTED` with `missing_field` or `malformed_field` naming the exact field path.

**Validates: Requirements 1.15, 1.16**

### Property 14: Optional fields round-trip or warn

*For any* Hook_Input, when `hook_event_name` and `session_id` are present as strings the Manifest records those exact values; when either is absent or not a string, the Manifest records null for that field and adds a warning, and processing continues.

**Validates: Requirements 1.17, 1.18**

### Property 15: The Hook always exits 0 and prints nothing to stdout

*For any* stdin content, including empty input, arbitrary bytes, invalid JSON, and valid JSON that is not an object, `hook.main()` returns 0 and nothing is written to stdout; invalid or non-object JSON additionally produces a Manifest with `NOT_PROTECTED`/`parse_failure`.

**Validates: Requirements 2.1, 2.2, 2.6**

### Property 16: Time budget expiry is honest

*For any* ordered list of Candidates and a Time_Budget forced to expire after processing some prefix of them, every Candidate after that point is recorded as a Skipped_File with Reason_Code `time_budget`, and the resulting Status follows Property 29 given the final counts.

**Validates: Requirements 3.1**

### Property 17: Workspace resolution

*For any* Effective_Cwd inside a temporary git work tree, Workspace equals that work tree's root and the git root is recorded; *for any* Effective_Cwd not inside a git work tree, Workspace equals the Effective_Cwd and the git root is recorded as null.

**Validates: Requirements 6.1, 6.2**

### Property 18: Git-only patterns need a repo or an explicit target

*For any* of `git_clean`, `git_reset_hard`, `git_checkout`, `git_restore`, `git_stash_untracked` run outside a git work tree with no Explicit_Target, the Hook writes `NOT_PROTECTED`/`not_a_git_repo`; *for any* of `rm`, `mv_overwrite`, `truncate_redirect`, `find_delete` run outside a git work tree, Explicit_Targets that exist inside the Workspace are still captured.

**Validates: Requirements 6.3, 6.4**

### Property 19: Candidate selection matches git and filesystem state

*For any* generated repository state (untracked, modified, staged-new, and ignored files in random combinations) and the corresponding command for each Pattern_Id, the resolved Candidate set equals the set defined by Requirement 7 for that pattern: untracked plus (if `-x`/`-X`) ignored files for `git_clean`; modified-plus-staged-new for `git_reset_hard`; modified files matching the path arguments (or all, for `.`) for `git_checkout`/`git_restore`; modified-plus-untracked for `git_stash_untracked`; existing regular files named by `rm` operands, recursively for directory operands; the existing destination file for `mv_overwrite`; the existing redirection target for `truncate_redirect`; and the files a read-only `find` evaluation matches for `find_delete`.

**Validates: Requirements 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7, 7.8**

### Property 20: Glob operands expand to filesystem matches

*For any* path operand containing a glob pattern and any set of files in the Workspace, the resolved Candidates equal exactly the filesystem's glob matches for that pattern.

**Validates: Requirements 7.10**

### Property 21: Candidates are unique and workspace-relative

*For any* command whose operands or glob expansions overlap, the recorded Candidate list contains no duplicate paths and every path is relative to the Workspace.

**Validates: Requirements 7.11**

### Property 22: Ignored files are skipped unless allowlisted, uniformly by origin

*For any* Candidate matched by the Workspace's git-ignore rules, it is a Skipped_File with Reason_Code `ignored` unless an Allowlist pattern matches it, in which case it is captured; this holds whether the Candidate arose from git state (for example `git_clean`) or from an Explicit_Target (for example `rm` on an ignored file).

**Validates: Requirements 8.1, 8.2, 8.3**

### Property 23: Size caps are enforced in order

*For any* sequence of Candidate sizes and configured per-file and per-event caps, a Candidate larger than the per-file cap is skipped `too_large`; among the rest, once the running total of captured bytes plus the next Candidate would exceed the per-event cap, that Candidate and every later one are skipped `event_size_cap`.

**Validates: Requirements 9.1, 9.2**

### Property 24: Non-capturable Candidates get the correct closed-set reason

*For any* mix of Candidates that are unreadable, resolve outside the Workspace (including through a symlink in an ancestor directory), are themselves symbolic links, exist as a non-regular non-symlink file (for example a FIFO), or lie beneath the Workspace's `.git` directory, each is recorded as a Skipped_File with exactly one Reason_Code from the closed set (`unreadable`, `outside_workspace`, `symlink`, `not_regular_file`, `git_internal` respectively), and every Skipped_File produced anywhere in the Hook carries exactly one such code.

**Validates: Requirements 9.3, 9.4, 9.5, 9.6, 9.7, 9.8**

### Property 25: Configuration load, defaults, and per-field fallback

*For any* Config_File content, absence, or JSON that is unparsable or holds invalid values for some fields, the effective Config uses the file's value for every valid field, the hardcoded default (300 ms, 5 MiB, 50 MiB, empty Allowlist) for every invalid or missing field, and records a warning for each field that fell back due to an invalid value.

**Validates: Requirements 10.1, 10.2, 10.3**

### Property 26: Status is a pure function of the final counts

*For any* combination of candidate count, captured count, skipped count (with candidates = captured + skipped), and an internal-failure flag, the Status is `PROTECTED` if and only if there was no failure, at least one Candidate, and captured equals candidates; `PARTIAL` if and only if there was no failure and both captured and skipped are at least one; `NOT_PROTECTED` if and only if there was a failure, or there is at least one Candidate and zero captured; `NOTHING_AT_RISK` if and only if there was no failure and zero Candidates. *For all* Statuses other than `PROTECTED` and `NOTHING_AT_RISK` resulting from this function, at least one Status_Reason with a code is present, and the `NOTHING_AT_RISK` reason code is exactly `no_candidates`.

**Validates: Requirements 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 13.7, 13.8**

### Property 27: A Blob write failure is skipped, not fatal

*For any* batch of Candidates where one `write_blob` call is forced to fail, that one Candidate is recorded as a Skipped_File with Reason_Code `write_failed`, and every other Candidate in the batch is captured or skipped normally.

**Validates: Requirements 11.6**

**`store.py`**

### Property 28: Store permissions

*For any* sequence of blob writes, every directory created under Store_Root has mode 0700 and every blob file has mode 0600.

**Validates: Requirements 11.1**

### Property 29: Content addressing and deduplication round trip

*For any* bytes, `write_blob` names the resulting file with the SHA-256 hex digest of those bytes, and `read_blob` of that digest returns the same bytes back; *for any* two writes of byte-identical content, only one Blob file exists under that digest afterward, and the digest recorded for a Captured_File always equals the SHA-256 of the exact bytes that were copied.

**Validates: Requirements 11.2, 11.3, 11.5**

**`manifest.py`**

### Property 30: No file contents in a Manifest

*For any* Captured_File with arbitrary (including large, binary, or unicode) byte content, the serialized Manifest JSON text never contains those bytes as a substring.

**Validates: Requirements 12.2**

### Property 31: Event_Id is unique and sorts in creation order

*For any* sequence of `new_event_id()` calls, all returned ids are distinct, and sorting them lexicographically reproduces the order in which they were generated.

**Validates: Requirements 12.3**

### Property 32: Manifest serialization round trip

*For any* valid Manifest, `from_json(to_json(m))` equals `m`, and parsing, printing, then parsing again produces a Manifest equivalent to the first parse.

**Validates: Requirements 12.1, 12.5, 12.6**

### Property 33: Corrupted Manifest files are isolated, not fatal

*For any* set of Manifest files where some are well-formed and some are truncated, non-JSON, or hold an unsupported `schema_version`, `read_all` yields a named error (file path and reason) for each bad file and a parsed Manifest for every good one, without stopping at the first bad file.

**Validates: Requirements 12.7**

### Property 34: Closed-set violations are rejected by name

*For any* otherwise-valid Manifest JSON where `status`, a Restore_Entry's `outcome`, or a Restore_Entry's `outcome_reason` is set to a value outside its closed set, the parser raises or returns an error naming the file path and the offending value.

**Validates: Requirements 12.8**

**`restore.py` (the single restore implementation, shared by CLI and MCP)**

### Property 35: Snapshot and restore round trip

*For any* generated set of files (varied names, nested directories, binary and empty contents), capturing them, deleting the originals, and restoring produces files byte-identical to the originals, each recorded with `verified: true`, with any missing parent directories created inside the Workspace.

**Validates: Requirements 16.5, 19.1, 19.2**

### Property 36: Corrupted blobs are always caught, never reported as success

*For any* Captured_File whose stored Blob bytes are altered after capture, a restore detects the digest mismatch, writes no bytes at the target path, leaves any file that existed at the target before the restore unchanged, removes its own temporary file, and records `restored_hash_mismatch` with `verified: false`; `verified` is `true` only on an entry whose Outcome is `restored_verified`.

**Validates: Requirements 19.3, 19.9**

### Property 37: Existing targets are refused by type, overwrite changes only the regular-file case

*For any* existing target that is a regular file, a symbolic link (including dangling), a directory, or another non-regular type, a restore or preview without the Overwrite_Flag leaves it byte-identical and predicts or records `refused_exists` with the Outcome_Reason matching that type; with the Overwrite_Flag, only the regular-file case changes: the existing bytes are captured as a Displaced_Blob (digest recorded on the entry) before replacement, replacement happens only after the new bytes verify, and a failure to capture the existing file leaves it unchanged with `failed`/`overwrite_capture_failed`; the other three target types are refused the same way regardless of the flag.

**Validates: Requirements 15.4, 15.5, 15.6, 16.1, 16.2, 16.3, 16.4, 17.1, 17.2, 17.3, 17.4, 17.5**

### Property 38: Restore is idempotent

*For any* Event and selection, restoring twice in succession leaves the bytes written by the first restore unchanged, and the second restore records `refused_exists` for every file the first restore recorded as `restored_verified`.

**Validates: Requirements 16.6**

### Property 39: Workspace containment is absolute and request-independent

*For any* Manifest-recorded path that is absolute, contains a `..` component, or whose resolved parent escapes the Workspace through a symbolic link in an ancestor directory, a restore or preview records `failed`/`outside_workspace` and writes nothing; this decision always uses the Workspace recorded in the Manifest, never a Workspace value supplied by the caller.

**Validates: Requirements 18.1, 18.2, 18.3**

### Property 40: Preview predicts without mutating, and matches a real restore's decision

*For any* Event, selection, and Overwrite_Flag, `preview` returns exactly one Restore_Entry for every Captured_File, Skipped_File, and extra requested path, with a predicted Outcome from the closed set and (for every Outcome but `restored_verified`) a non-null Outcome_Reason, leaves every file, Blob, and Manifest byte-for-byte unchanged, and appends no Restore_Record; the predicted Outcome for each file equals the Outcome a real `restore` call with the same arguments would record, except that `verified` stays null and no bytes are written.

**Validates: Requirements 15.1, 15.2, 15.3, 15.7**

### Property 41: NOTHING_AT_RISK short-circuits cleanly

*For any* Manifest with Status `NOTHING_AT_RISK`, both `preview` (always) and `restore` (when called with no path list) return zero Restore_Entries and the note `nothing_to_restore`, perform no file operation, and append no Restore_Record.

**Validates: Requirements 15.8, 20.7**

### Property 42: Selection partitions files exactly

*For any* Event and any subset of its Captured_File paths given as a selection, `restore`/`preview` performs a file operation only on Captured_Files in that subset, records `not_requested`/`not_selected` for every Captured_File and Skipped_File of the Event not in the subset, and processes every Captured_File when no selection is given.

**Validates: Requirements 20.1, 20.2, 20.3**

### Property 43: Skipped files and unknown paths are reported, not silently dropped

*For any* Skipped_File of the Event that is named in the selection (or no selection is given), the entry is `failed`/`not_captured` carrying the file's original Reason_Code; *for any* requested path that is neither a Captured_File nor a Skipped_File of the Event, its entry is `failed`/`not_in_grave` and processing continues with the remaining requested paths.

**Validates: Requirements 20.4, 20.5**

### Property 44: Unknown Event_Id performs no file operation

*For any* Event_Id that matches no Manifest, `preview`/`restore` return a named error referencing that Event_Id and perform zero filesystem operations.

**Validates: Requirements 20.6**

### Property 45: Summary and verification-completeness are correctly derived

*For any* RestoreResult produced by any restore or preview call, the per-Outcome counts in its summary equal the actual tally of its entries by Outcome, and `all_selected_verified` is true if and only if every selected Captured_File's entry has Outcome `restored_verified`.

**Validates: Requirements 20.8**

### Property 46: Restore_Records accumulate without disturbing history

*For any* sequence of restore calls against the same Event with varying selections, each call appends exactly one new Restore_Record holding one entry for every Captured_File and Skipped_File of the Event (including `not_requested` ones), and every previously recorded Captured_File, Skipped_File, and Restore_Record remains present and unchanged afterward.

**Validates: Requirements 19.10**

### Property 47: A missing Blob is reported, not silently skipped

*For any* Captured_File whose Blob is absent from the Store at restore time, the entry is `failed`/`blob_missing` with `verified: false`.

**Validates: Requirements 19.6**

### Property 48: No stray temporary files survive a restore

*For any* restore call that completes normally (verified success or hash mismatch with successful cleanup), no `.tmp-*`-style file created by that call remains in the target directory afterward.

**Validates: Requirements 19.4**

**`mcp_server.py`**

### Property 49: The read loop survives garbage and reports it correctly

*For any* line that is not valid JSON, the server responds with JSON-RPC error code -32700 for that line and continues reading subsequent lines; this holds when invalid lines are interleaved with otherwise-valid requests.

**Validates: Requirements 21.4**

### Property 50: Unknown methods and invalid tool arguments are rejected by code

*For any* request naming a method the server does not implement, the response is error code -32601; *for any* `tools/call` request with a missing required argument or a wrong-typed argument for one of the four tools, the response is error code -32602.

**Validates: Requirements 21.5, 21.6**

### Property 51: Notifications draw no response

*For any* otherwise-valid JSON-RPC request object with the `id` field omitted, the server writes no corresponding response line.

**Validates: Requirements 21.7**

### Property 52: stdout carries only JSON-RPC

*For any* sequence of valid, invalid, and mixed input lines, every line the server writes to stdout parses as JSON and is a well-formed JSON-RPC 2.0 message.

**Validates: Requirements 21.1, 21.8**

### Property 53: Tool failures never leak file content

*For any* of the four tools forced to raise while handling a request whose underlying data includes arbitrary file content, the result has `isError: true` and its message contains none of that content.

**Validates: Requirements 21.9**

### Property 54: `list_graves` shape, scope, and filtering

*For any* set of Manifests for a Workspace with randomized creation times and Statuses, `list_graves` returns them newest-first, truncated to the requested limit (default 50), with the specified fields; omitting the Workspace argument yields the same result as passing the server's own working directory; passing one of the four Status values filters to exactly that subset, and any other string yields error code -32602.

**Validates: Requirements 22.1, 22.2, 22.8, 22.9**

### Property 55: MCP tools surface the lower layers unchanged

*For any* Event_Id, `show_manifest` returns a structure equal to `manifest.read(event_id)`; *for any* Event_Id, selection, and Overwrite_Flag, `preview_restore`/`restore` return the Outcome, Outcome_Reason, verified value, summary, and `recorded` flag that calling `restore.preview`/`restore.restore` directly with the same arguments would produce.

**Validates: Requirements 22.3, 22.4, 22.5**

### Property 56: No MCP tool call ever deletes a Manifest or a Blob

*For any* sequence of calls across the four exposed tools with any arguments, no Manifest file or Blob file present before the sequence is absent afterward.

**Validates: Requirements 22.6**

**`cli.py`**

### Property 57: `--json` output is faithful

*For any* set of Graves or a Manifest, the `--json` rendering parses as JSON and is structurally equivalent to the underlying Manifest/Grave data the non-JSON rendering uses.

**Validates: Requirements 23.4**

### Property 58: `install` writes the right files, merges safely, and is idempotent

*For any* starting state of the workspace and global Kiro hook and MCP configuration files (absent, empty, or holding arbitrary unrelated keys) and any of the three scope choices (explicit `workspace`, explicit `global`, omitted), `install` writes or merges the Reliquary hook entry and MCP server entry into exactly the file pair for that scope (omitted behaving as `workspace`), leaves every unrelated existing key untouched, and running it twice with the same scope leaves the files identical to the result of the first run.

**Validates: Requirements 24.1, 24.2, 24.3, 24.4, 24.6**

### Property 59: `install` refuses to touch an unparsable config

*For any* existing configuration file content that is not valid JSON, `install` leaves the file byte-identical, reports its path, and exits with a non-zero code.

**Validates: Requirements 24.5**

### Property 60: `list` and `show` reflect the Store faithfully

*For any* set of Manifests across one or more Workspaces, `reliquary list` (default) matches `list_graves(workspace=cwd)`, `--all` matches the union across every Workspace in the Store, and an unreadable Manifest file produces one reported line (path and reason) while listing continues with the rest.

**Validates: Requirements 25.1, 25.2, 25.3**

### Property 61: `show` renders every field

*For any* Manifest with an arbitrary mix of Captured_Files, Skipped_Files (with their Reason_Codes), and Restore_Records (with their Restore_Entries), `reliquary show` renders a representation that includes every one of those fields.

**Validates: Requirements 25.4**

### Property 62: Event_Id prefix resolution

*For any* set of Event_Ids, a prefix that uniquely matches exactly one of them resolves to that Event; a prefix matching zero or more than one Event produces an error naming the argument and a non-zero exit code.

**Validates: Requirements 25.5, 25.6**

### Property 63: Non-protected Statuses always show their reasons; `--status` filters exactly

*For any* set of Graves spanning all four Statuses, a printed Grave with Status `PARTIAL`, `NOT_PROTECTED`, or `NOTHING_AT_RISK` includes its Status_Reasons; `--status` with one of the four values filters to exactly that subset, and any other value produces an error listing the accepted values and a non-zero exit code.

**Validates: Requirements 25.7, 25.8, 25.9**

### Property 64: `restore` CLI output matches the engine result

*For any* RestoreResult, `reliquary restore` prints, per entry, its path, Outcome, Outcome_Reason (when present), and verified value, and a summary line whose per-Outcome counts match the result's summary plus the fixed bytes-only statement; `--preview` reproduces what `restore.preview` would return and performs no restore; `--overwrite` and trailing path arguments pass through to the engine unchanged.

**Validates: Requirements 26.1, 26.2, 26.3, 26.4, 26.5**

### Property 65: CLI exit codes reflect restore outcomes honestly

*For any* RestoreResult, the CLI exits non-zero if and only if it contains a `restored_hash_mismatch` entry, a `failed` entry whose Outcome_Reason is not `not_captured`, or has `recorded: false`; a zero-entry result with note `nothing_to_restore` prints "no files were at risk, nothing to restore" and exits 0.

**Validates: Requirements 26.6, 26.7, 26.8**

### Property 66: `prune` previews by default and deletes exactly the right set

*For any* Store state with Manifests of varied ages and Blobs shared across Manifests in varied patterns, `prune --older-than <days>` without `--confirm` prints the Manifests, Blob count, and bytes that would be deleted and deletes nothing; without `--older-than` it errors and deletes nothing; with `--confirm` it deletes exactly the Manifests older than the threshold and exactly the Blobs no surviving Manifest references (as a Captured_File or a Displaced_Blob), reports counts and bytes matching that difference, and a Manifest that cannot be parsed is kept, together with every Blob it references, with its path reported.

**Validates: Requirements 27.1, 27.2, 27.3, 27.4, 27.6**

**Cross-cutting**

### Property 67: No file contents ever appear in any output surface

*For any* Captured_File with arbitrary byte content, that content never appears as a substring of the Hook's stderr output, a Manifest's serialized JSON, any CLI output line, or any MCP response.

**Validates: Requirements 2.7, 12.2, 14.1, 14.2**

### Property 68: NOTHING_AT_RISK is never described as protection

*For any* Grave with Status `NOTHING_AT_RISK`, the CLI and MCP renderings use the phrase "no files were at risk, nothing was captured" (or, for a restore attempt, "no files were at risk, nothing to restore"), report a restorable file count of 0, and never describe the Grave as protected or as a safety net.

**Validates: Requirements 13.9, 26.8**

### Property 69: Only `prune` ever shrinks the Store

*For any* sequence of hook invocations, `list`/`show`/MCP read-tool calls, and preview or restore calls against a fixed Store, the set of Manifest and Blob files present on disk never loses a member; a member is removed only by a `prune --confirm` call.

**Validates: Requirements 22.6, 27.5**

### Property 70: `replace_committed` replaces exactly the files identical to HEAD

*For any* temporary git repository with a few commits and any set of files whose current states are chosen independently as identical to HEAD, modified, untracked or absent, a restore with `replace_committed` true and `overwrite` false replaces exactly the existing regular files that are byte-identical to their HEAD blob and refuses every other existing file unchanged (`target_exists` for a modified file, `not_in_head` for an untracked one), restores every absent file, and for every replaced file stores the displaced bytes as a Blob whose digest is recorded on the entry and that can itself be restored afterward. *For all* such restores, each replaced or created file has the captured bytes and `verified: true`, the entry records `current_file_matches_head` true (and the deprecated alias `matches_head` with the same value) and `replace_committed_used` true for replaced files, the Restore_Record holds the flag, and a preview made before the restore predicts the same Outcome and Outcome_Reason for every file while writing nothing. *For the same states without the flag*, every existing file is refused and left byte-identical.

**Validates: Requirements 29.1, 29.2, 29.3, 29.4, 29.7, 29.9, 29.12**

## Error Handling

Error handling in Reliquary is organized by how far an input has already been trusted, since the product's central promise is that a Reliquary fault must never become a second data-loss event on top of the one it was trying to prevent.

**Hook boundary (untrusted input, must never raise or block).** `hook.py`'s `main()` wraps the entire run in one `try`/`except Exception` that can only ever return 0 (Requirement 2.1). Inside that boundary, every distinguishable failure degrades to a specific `Status_Reason` rather than an undifferentiated catch-all, so the Manifest still tells a developer what went wrong: stdin that is not valid JSON or not a JSON object becomes `parse_failure`; a missing or wrong-typed required field becomes `missing_field`/`malformed_field` naming the field path; a cwd that cannot be resolved becomes `cwd_invalid`, `cd_target_missing`, or `cd_target_unresolvable`; a git subprocess that times out or exits non-zero becomes `git_failed`; a blob write that fails from a full disk or a permission error becomes a `write_failed` Skipped_File rather than aborting the whole Event; and any exception that reaches `main()`'s outer boundary despite all of the above becomes `internal_error:<ExceptionClassName>`, which is the only place a raw Python exception's name (never its message or traceback, which could echo file content) reaches a Manifest. If the Manifest itself cannot be written, `store.write_fallback_line` appends one line (Event_Id, UTC time, `NOT_PROTECTED`, reason) to a file in the Store_Root; if even that fails, one line naming the reason goes to stderr, and `main()` still returns 0 (Requirements 2.3, 2.4, 2.5).

**Restore boundary (trusted Manifest data, writes must be reversible or refused).** `restore.py` never lets a partially-written file become visible: every restored byte sequence is written to a temporary file in the target's directory, hashed, and only `os.replace`d onto the target after the hash matches the Manifest's recorded digest (Requirement 19.1, 19.2). A hash mismatch, a missing Blob, or a write failure each removes the temporary file, leaves the target path exactly as it was, and records a distinct Outcome/Outcome_Reason pair (`restored_hash_mismatch`/`hash_mismatch`, `failed`/`blob_missing`, `failed`/`write_failed` with the error class) rather than ever reporting a partial write as success. Containment errors (`outside_workspace`) and overwrite refusals (`refused_exists` with a type-specific reason) are checked before any byte is written, so the failure mode for an unsafe request is "nothing happened" rather than "something happened and was then undone." If the Manifest cannot be updated with the new Restore_Record after a restore completes, the function still returns its `RestoreResult`, but with `recorded: false` and an explanatory message, so a caller can distinguish "the restore worked but the record of it may be lost" from "the restore itself failed" (Requirement 19.11).

**Head_Match failures never loosen a refusal.** Every way the check can fail (no repository, no HEAD, git missing, a timeout, a non-zero exit, an unreadable file, an unexpected `ls-tree` shape, a size mismatch between the listing and the `cat-file` output) yields `current_file_matches_head` null and, under `replace_committed`, `refused_exists` with `head_unavailable`. The default restore never reaches this code in a real restore. A path git answers for but that has no regular blob in HEAD gives `not_in_head`. A file that differs from HEAD keeps the old `target_exists`. A leaked exception from the prober is caught per file and treated as `head_unavailable`, so one bad file cannot stop the rest of the restore.

**MCP and CLI boundary (surfacing errors to an agent or a human).** `mcp_server.py` maps malformed JSON-RPC input to standard error codes (-32700 for unparsable lines, -32601 for unknown methods, -32602 for missing/invalid tool arguments) and never lets a tool's internal exception propagate as a protocol-level crash: a tool handler catches its own exceptions and returns `isError: true` with a message built only from paths, counts, and Reason_Codes (Requirement 21.9, 14.1). `cli.py` mirrors this with process exit codes: 0 for success, non-zero with a stderr message for any failure, including an ambiguous or unknown Event_Id argument (Requirement 25.6), an unparsable `install` target config (Requirement 24.5), a `prune` call missing `--older-than` (Requirement 27.3), and a restore result containing a hash mismatch, a non-`not_captured` failure, or `recorded: false` (Requirement 26.6, 26.7).

**Parsing errors are isolated, not fatal to the whole operation.** `manifest.read_all`, used by `list`/`list_graves`/`prune`, treats one corrupted Manifest file as a per-file error (naming the path and the reason) and continues with every other file in the Store (Requirement 12.7); `prune` additionally refuses to delete a Manifest it cannot parse, or any Blob that Manifest might reference, erring on the side of keeping data rather than losing it on an ambiguous read (Requirement 27.6).

## Testing Strategy

**Dual approach.** Unit and integration tests cover the specific scenarios, fixed-shape outputs, and narrow failure-injection cases the prework marked as not profitably randomized (for example, the exact JSON shape of an `initialize` response, or a mocked `os.replace` failure mid-restore). Hypothesis property tests, implementing the 70 properties above, cover every rule that is supposed to hold across a wide input space, matching the pattern already set by `testing.md`'s round-trip, no-overwrite, and idempotence invariants.

**Library and configuration.** Property tests use `hypothesis` (already a declared dev dependency in `tech.md`/`pyproject.toml`'s `dev` extra). Every property test is configured for a minimum of 100 examples (`@settings(max_examples=100)` or higher where the input space is large, such as Property 2's pattern-family generators or Property 35's file-set generator) and is tagged with a comment naming the feature and the property it implements, for example:

```python
# Feature: reliquary-core, Property 35: Snapshot and restore round trip
@settings(max_examples=100)
@given(file_sets())
def test_snapshot_restore_round_trip(file_sets, tmp_path, monkeypatch):
    ...
```

**Module boundaries drive test boundaries**, per `structure.md`: one test module per source module (`tests/test_detect.py`, `tests/test_store.py`, `tests/test_manifest.py`, `tests/test_restore.py`, `tests/test_hook.py`, `tests/test_mcp_server.py`, `tests/test_cli.py`), each holding both the unit/example tests and the property tests for that module. `detect.py`'s tests (Properties 1 to 8) run on raw strings with no filesystem at all, which keeps them fast enough to run every Hypothesis example without a temp directory. Every other test module sets `RELIQUARY_HOME` to `tmp_path` per `testing.md` and never touches the real `~/.reliquary`; tests that need a git work tree create one with `git init` in `tmp_path` and synthetic commits, never the real repository.

**Generators.** A shared `tests/strategies.py` (imported by multiple test modules, not itself a `src/reliquary` module) provides Hypothesis strategies for: file sets (names including unicode and path separators, nested directory depth, binary and empty content, up to a bounded total size to keep examples fast), Hook_Input dictionaries (with independently-corruptible fields for Properties 9 to 14), Manifest instances (for Properties 30 to 34, covering every closed-set enum and optional field), and Candidate/Skipped_File/Outcome combinations (for Properties 26, 42, 45). Centralizing these avoids seven slightly different ad hoc generators drifting apart as the properties they are shared across (for example Property 24's reason-code generator and Property 43's Skipped_File generator) evolve.

**Example-based and smoke tests** cover, per `testing.md`: one test per documented destructive pattern against a real temp git repo (the nine Pattern_Ids), a hook timing test against a small temp repo with a budget near 300 ms (marked skippable on slow CI, Requirement 3.5), the fixed-shape MCP responses for `initialize` and `tools/list` (Requirements 21.2, 21.3), the fixed CLI `--version` output (Requirement 23.3), and the narrow failure-injection scenarios the prework marked as edge cases rather than properties: a forced internal exception at each of the Hook's processing steps (Requirement 2.3), a Manifest write failure falling back to the single-line record and then to stderr (Requirement 2.4, 2.5), a git subprocess timeout or non-zero exit (Requirement 3.2, 3.3), a non-atomic blob/manifest write interrupted before the final rename (Requirement 11.4, 12.4), a restore write or placement failure (Requirement 19.7), a target-appears-mid-restore race (Requirement 19.8), and a Manifest update failure after a successful restore (Requirement 19.11).

**Static/structural checks**, not Hypothesis targets: an AST-based test over each `src/reliquary/*.py` module's import statements, asserting no import outside the standard library (Requirement 28.1), and a lazy-import check that runs the Hook against a non-matching command in a subprocess and asserts `hashlib`, `shutil`, and the Manifest-writing machinery are absent from `sys.modules` afterward (Requirement 3.4).

**Out of scope for this spec's test suite**: the crypt dashboard and the Kiro Power packaging, which are separate specs with their own design and testing strategy.
