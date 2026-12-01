# Implementation Plan: reliquary-core

## Overview

The design is written in Python (3.11+, standard library only at runtime), so no language choice is needed. The plan follows the module layout in `structure.md`: `detect.py` (pure), `store.py`, `manifest.py`, `hook.py`, `restore.py`, `mcp_server.py` and `cli.py`, built bottom-up so every module is wired to its callers by the next step and nothing is left orphaned. The crypt dashboard, the Kiro Power packaging, `eval/` trials and user docs are out of scope for this plan.

Conventions that apply to every task:

- One test module per source module, named `tests/test_<module>.py`. Cross-surface checks live in `tests/test_integration.py` and the import-boundary check lives in `tests/test_package.py`.
- Every test sets `RELIQUARY_HOME` to a `tmp_path` and builds work trees with `git init` inside `tmp_path`. Tests never touch the real `~/.reliquary`, the real home directory or the real repository, and never run destructive commands outside a temp directory. Git calls in tests use an isolated config (`GIT_CONFIG_GLOBAL` and `GIT_CONFIG_SYSTEM` pointed at an empty file, a local `user.name` and `user.email`).
- Tests use synthetic file names and contents only, run offline and do not need kiro-cli.
- Property tests use hypothesis with at least 100 examples and carry a comment of the form `# Feature: reliquary-core, Property N: <title>`.
- Restore, MCP and CLI tests build graves directly with `store.write_blob` and `manifest.write`, so they do not depend on the hook.
- No em dashes and no en dashes in code comments, docstrings, messages or test text. Use commas, periods, colons or a plain hyphen.
- Never write file contents to stdout, stderr, logs, manifests or error messages. Paths, sizes, digests and counts only.

## Tasks

- [x] 1. Set up project scaffolding and test support
  - [x] 1.1 Create the package skeleton and shared test fixtures
    - Create `pyproject.toml` with `requires-python >= 3.11`, no runtime dependencies, an optional `dev` group (`pytest`, `hypothesis`), `src` layout and a pytest marker named `slow_timing` for the hook timing test
    - Create `src/reliquary/__init__.py` holding `__version__` and the constant `TESTED_ON = "Tested on kiro-cli 3.8.0 (V3) on Linux only"`. Keep it import-light because the hook imports it on every shell call
    - Create `tests/conftest.py` with fixtures: `reliquary_home` (sets `RELIQUARY_HOME` to a tmp path via `monkeypatch`), `git_repo` (temp work tree with isolated git config and a helper to commit synthetic files), and `run_hook(payload_or_raw_text)` that feeds stdin to `hook.main` in-process and returns the exit code and captured stdout and stderr
    - `run_hook` may be written to import `reliquary.hook` lazily so the fixture file loads before `hook.py` exists
    - _Requirements: 28.1, 28.2_

  - [x] 1.2 Create the shared Hypothesis strategies
    - Create `tests/strategies.py` with strategies for: synthetic file sets (unicode and nested names, binary and empty contents, bounded total size), Hook_Input dictionaries with independently corruptible fields, and shell command text fragments for each Pattern_Id family
    - Manifest strategies are added later in task 4.3. Strategies used by a single test module may stay inside that module
    - _Requirements: 28.1_

- [x] 2. Implement `detect.py` (pure, no filesystem access)
  - [x] 2.1 Implement the tokenizer, segment splitting and shell wrapper descent
    - Define the `PatternId` string enum (nine members) and the `PatternMatch` dataclass (`pattern_id`, `raw_targets`, `flags`)
    - Implement a tolerant tokenizer built on `shlex`-style rules that never raises and reports `parse_failure` for unbalanced quotes or stray escapes
    - Implement `split_segments` splitting on `;`, `&&`, `||`, `|`, `&` and newline, and descending into `sh -c`, `bash -c` and `zsh -c` string arguments
    - Import nothing that touches the disk (`subprocess`, `os.path.exists` and similar)
    - _Requirements: 5.1, 5.2, 5.6, 5.7_

  - [x] 2.2 Implement `match_segment` for the nine Pattern_Ids
    - Match `git clean` with a force option (`-f`, `--force`, combined short options such as `-fd`, `-fx`, `-fdx`) and no `-n` or `--dry-run`
    - Match `git reset --hard`, `git checkout -- <paths>` and `git checkout .`, `git restore` of the work tree, `git stash -u` and `--include-untracked`, `rm` with any mix of `-r`, `-R`, `--recursive`, `-f`, `--force`, `mv` (destination operand extracted), `>` redirection (operand extracted, `>>` alone matches nothing) and `find ... -delete`
    - Extract `raw_targets` and flags only. Existing-path checks for `mv` and redirection are deferred to `hook.py`
    - Report every Pattern_Id matched across all segments of one command without duplicates
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7, 4.8, 4.9, 4.10, 4.11, 5.5_

  - [x] 2.3 Implement `cd` and `-C` resolution helpers and token predicates
    - Implement `resolve_cd_chain` returning Leading_Cd directory tokens, non-leading `cd` tokens, and a per-token resolvable flag, with no filesystem access
    - Resolve a git segment's paths against `-C <dir>` and later segments against a non-leading `cd <dir>`
    - Implement `is_glob` and `is_unresolvable_token`, flagging variable references, command substitution, globs, a `cd` with no operand and the operand `-`, with one shared rule for Leading_Cd, non-leading `cd` and Explicit_Target tokens
    - _Requirements: 1.8, 1.11, 5.3, 5.4, 5.8, 7.9_

  - [x] 2.4 Write example-based unit tests for detect
    - In `tests/test_detect.py`: every positive and negative shape (`git clean -n`, `git clean --dry-run`, `>>` alone), `-C`, wrapped `bash -c`, compound commands matching several Pattern_Ids, and the `parse_failure` flag
    - _Requirements: 4.2, 4.11, 5.2, 5.3, 5.5, 5.7_

  - [x] 2.5 Write property test for detect never raising
    - **Property 1: Detect never raises**
    - **Validates: Requirements 5.6**

  - [x] 2.6 Write property test for precise pattern-family matching
    - **Property 2: Pattern families are matched precisely**
    - **Validates: Requirements 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7, 4.8, 4.9, 4.10, 4.11**

  - [x] 2.7 Write property test for segment splitting
    - **Property 3: Segment splitting preserves independent segments**
    - **Validates: Requirements 5.1**

  - [x] 2.8 Write property test for shell wrapper transparency
    - **Property 4: Shell wrapper is transparent to matching**
    - **Validates: Requirements 5.2**

  - [x] 2.9 Write property test for `-C` and non-leading `cd` resolution
    - **Property 5: `-C` and non-leading `cd` redirect path resolution**
    - **Validates: Requirements 5.3, 5.4**

  - [x] 2.10 Write property test for reporting all matched patterns
    - **Property 6: All matched patterns in a command are reported**
    - **Validates: Requirements 5.5**

  - [x] 2.11 Write property test for flagging untokenizable pattern-like text
    - **Property 7: Untokenizable but pattern-looking command text is flagged**
    - **Validates: Requirements 5.7**

  - [x] 2.12 Write property test for unresolvable token classification
    - **Property 8: Unresolvable directory and target tokens are classified consistently**
    - **Validates: Requirements 1.11, 5.8, 7.9**

- [x] 3. Implement `store.py` (location, blobs, fallback record, configuration)
  - [x] 3.1 Implement the Store root, blob storage and fallback record
    - Resolve the Store_Root at call time from `RELIQUARY_HOME`, else `~/.reliquary`, so tests can redirect it. Define the layout: `blobs/<digest[:2]>/<digest>`, `manifests/<event_id>.json`, `config.json`, `fallback.log`
    - Create directories with mode 0700 and files with mode 0600, and never widen permissions
    - Implement `ensure_store_root`, `write_blob` (temp file in the same directory, then `os.replace`, dedup when the digest path exists), `read_blob`, `blob_exists` and `write_fallback_line`
    - _Requirements: 11.1, 11.2, 11.3, 11.4, 2.4, 28.2_

  - [x] 3.2 Implement the `Config` dataclass and `load_config`
    - Defaults: 300 ms, 5 MiB per file, 50 MiB per event, empty allowlist
    - Fall back per field on invalid values, return defaults on a missing or unparsable file, and return the warnings so the hook can put them in the Manifest
    - _Requirements: 10.1, 10.2, 10.3_

  - [x] 3.3 Write property test for Store permissions
    - **Property 28: Store permissions**
    - **Validates: Requirements 11.1**

  - [x] 3.4 Write property test for content addressing and deduplication
    - **Property 29: Content addressing and deduplication round trip**
    - **Validates: Requirements 11.2, 11.3, 11.5**

  - [x] 3.5 Write property test for configuration loading
    - **Property 25: Configuration load, defaults, and per-field fallback**
    - **Validates: Requirements 10.1, 10.2, 10.3**

  - [x] 3.6 Write unit tests for the Store
    - In `tests/test_store.py`: `RELIQUARY_HOME` is honoured and `~/.reliquary` is untouched, a failed rename leaves no partial blob under a digest name, and `write_fallback_line` appends one line
    - _Requirements: 11.4, 2.4, 28.2_

- [x] 4. Implement `manifest.py` (schema, status, atomic IO, shared lookups)
  - [x] 4.1 Implement the schema, enums, serialization and status computation
    - Define the closed-set enums `Status`, `ReasonCode`, `Outcome` and `OutcomeReason`, and the dataclasses `Manifest`, `CapturedFile`, `SkippedFile`, `StatusReason`, `RestoreEntry` and `RestoreRecord`. Store `pattern_ids` as plain strings so `manifest.py` does not import `detect.py`
    - Implement `to_json` and `from_json` with `schema_version` 1. `from_json` rejects an unsupported schema version, an unknown `status`, `outcome` or `outcome_reason`, raising `ManifestParseError` that names the file path and the offending value
    - Implement `compute_status(candidates, captured, skipped, failed)` as a pure function and require a Status_Reason for every status except `PROTECTED`, with the code `no_candidates` for `NOTHING_AT_RISK`
    - Define the shared texts "no files were at risk, nothing was captured" and "no files were at risk, nothing to restore", and the bytes-only verification statement, so the CLI and MCP_Server do not need to import each other
    - Never put file contents in a Manifest
    - _Requirements: 12.1, 12.2, 12.5, 12.8, 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 13.7, 13.8, 13.9, 19.12_

  - [x] 4.2 Implement Manifest IO, event ids and shared lookups
    - Implement `new_event_id` (UTC timestamp prefix plus random suffix, sorts in creation order), atomic `write` (temp file in the manifest directory, then `os.replace`), `read`, `read_all` (yields a named error per bad file and continues), and `append_restore_record` (atomic rewrite, returns False when it cannot write, leaves existing data unchanged)
    - Implement `workspace_for(cwd)` (git root via a bounded `git rev-parse` subprocess, else the cwd) and `list_graves(workspace, status, limit)` so the hook, CLI and MCP_Server share one implementation. `manifest.py` depends on `store.py` for paths only
    - _Requirements: 6.1, 6.2, 12.3, 12.4, 12.7, 19.10, 22.1, 22.2_

  - [x] 4.3 Add Manifest strategies to `tests/strategies.py`
    - Add generators for valid `Manifest` instances covering every enum value and optional field, and for corrupted or closed-set-violating Manifest JSON
    - _Requirements: 12.1, 12.8_

  - [x] 4.4 Write property test for status computation
    - **Property 26: Status is a pure function of the final counts**
    - Test `compute_status` in `tests/test_manifest.py`
    - **Validates: Requirements 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 13.7, 13.8**

  - [x] 4.5 Write property test for no file contents in a Manifest
    - **Property 30: No file contents in a Manifest**
    - **Validates: Requirements 12.2**

  - [x] 4.6 Write property test for Event_Id ordering
    - **Property 31: Event_Id is unique and sorts in creation order**
    - **Validates: Requirements 12.3**

  - [x] 4.7 Write property test for Manifest round trip
    - **Property 32: Manifest serialization round trip**
    - **Validates: Requirements 12.1, 12.5, 12.6**

  - [x] 4.8 Write property test for corrupted Manifest isolation
    - **Property 33: Corrupted Manifest files are isolated, not fatal**
    - **Validates: Requirements 12.7**

  - [x] 4.9 Write property test for closed-set violations
    - **Property 34: Closed-set violations are rejected by name**
    - **Validates: Requirements 12.8**

  - [x] 4.10 Write unit tests for Manifest IO
    - In `tests/test_manifest.py`: a write interrupted before `os.replace` leaves no partial Manifest, `append_restore_record` returns False when the write fails and leaves the old file intact, and `list_graves` ordering, limit and status filter
    - _Requirements: 12.4, 19.11, 22.1_

- [x] 5. Implement `prune` in `store.py`
  - [x] 5.1 Implement `store.prune(older_than_days, confirm)`
    - Default to a dry-run `PruneResult` listing Manifests, Blob count and bytes. With `confirm=True`, delete Manifests older than the threshold, then delete exactly the Blobs that no remaining Manifest references as a Captured_File or a Displaced_Blob
    - Keep any Manifest that cannot be parsed together with every Blob in the Store, and report its path
    - Import `manifest` lazily inside the function to avoid an import cycle. `prune` is the only function in the package that unlinks a Blob or a Manifest
    - _Requirements: 27.1, 27.2, 27.4, 27.5, 27.6_

  - [x] 5.2 Write unit tests for prune
    - In `tests/test_store.py`: dry run deletes nothing, confirm deletes the right set, shared blobs survive while any Manifest references them, Displaced_Blob digests count as references, and an unparsable Manifest keeps everything
    - _Requirements: 27.1, 27.2, 27.4, 27.6_

- [ ] 6. Implement `hook.py` (the PreToolUse entry point)
  - [x] 6.1 Implement the entry point skeleton, input validation and fallbacks
    - Implement `main()` as a single `try`/`except Exception` that always returns 0, plus `if __name__ == "__main__"` so `python -m reliquary.hook` works. Write nothing to stdout
    - Parse stdin defensively. Invalid or non-object JSON yields a `NOT_PROTECTED` Manifest with `parse_failure`
    - Check `tool_name`, then run `detect` on `tool_input.command` before reading any cwd field. A non-matching Shell_Tool_Call exits 0 with no Manifest and no file in the Store_Root. Apply the `missing_field` and `malformed_field` rules, and record `hook_event_name`, `session_id` and `tool_name` with warnings when optional fields are bad
    - Import `hashlib`, `shutil`, `subprocess` and the Manifest writer only after `detect` has matched a Pattern_Id
    - Wire `_run` as an ordered pipeline (validate, match, resolve cwd, candidates, capture, manifest) in which later steps are added by tasks 6.2 to 6.5. On an internal error write `NOT_PROTECTED` with `internal_error:<ExcClass>` (class name only), then try `store.write_fallback_line`, then one stderr line
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.15, 1.16, 1.17, 1.18, 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 3.4, 5.7_

  - [x] 6.2 Implement cwd resolution and Workspace detection
    - Resolve Base_Cwd from `tool_input.cwd` (string), else the top-level `cwd`, and apply Leading_Cd in order to get the Effective_Cwd
    - Write `NOT_PROTECTED` with `cd_target_missing`, `cd_target_unresolvable`, `missing_field`, `malformed_field` or `cwd_invalid` as specified, using the process working directory when the Base_Cwd is unusable
    - Resolve the Workspace through `manifest.workspace_for` with a git subprocess timeout bounded by the remaining Time_Budget. A git timeout or failure records `git_failed` and continues with what was resolved. Write `not_a_git_repo` for git-only patterns with no Explicit_Target. Record Base_Cwd, Effective_Cwd, git root, Workspace, the raw cwd fields and the field that supplied the Base_Cwd
    - _Requirements: 1.6, 1.7, 1.8, 1.9, 1.10, 1.11, 1.12, 1.13, 1.14, 3.2, 3.3, 6.1, 6.2, 6.3, 12.1_

  - [x] 6.3 Implement Candidate resolution for the git patterns
    - `git_clean`: untracked files within the command scope, plus ignored files with `-x` or `-X`. `git_reset_hard`: modified tracked files plus files staged as newly added. `git_checkout` and `git_restore`: modified tracked files matching the path arguments, or all of them for `.`. `git_stash_untracked`: modified tracked plus untracked files
    - Use bounded, read-only git subprocess calls (`git status --porcelain=v1 -z`, `git ls-files`, `git check-ignore`) and honour `-C <dir>`
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 3.2, 3.3, 5.3_

  - [x] 6.4 Implement Candidate resolution for the explicit-target patterns
    - `rm`: existing regular files named by operands, recursive for directory operands with a recursive option. `mv_overwrite`: the existing destination file. `truncate_redirect`: the existing redirection target. `find_delete`: files matched by a read-only evaluation within the Time_Budget
    - Expand glob operands against the filesystem, list variable or command-substitution tokens and targets after an unresolvable non-leading `cd` as Skipped_Files with `unresolvable_target`, and deduplicate to unique Workspace-relative paths
    - When not in a git work tree, capture Explicit_Targets that lie inside the Workspace
    - _Requirements: 5.8, 6.4, 7.5, 7.6, 7.7, 7.8, 7.9, 7.10, 7.11_

  - [x] 6.5 Implement classification, capture, status and Manifest write
    - Classify each Candidate in order: `.git` internal, outside the Workspace (including through an ancestor symlink), symlink, not a regular file, ignored unless an allowlist pattern matches, unreadable, per-file cap, per-event cap, time budget. Give each Skipped_File exactly one Reason_Code
    - Copy bytes for passing Candidates, compute the digest from the bytes copied, record mode and mtime, and call `store.write_blob`. A write failure becomes `write_failed` and capture continues
    - Compute Status with `manifest.compute_status`, attach Status_Reasons, config warnings and the matched Pattern_Ids, and write the Manifest atomically. Fall back to the one-line record and then stderr as in task 6.1
    - _Requirements: 3.1, 8.1, 8.2, 8.3, 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7, 9.8, 10.3, 11.5, 11.6, 13.1, 13.2, 13.3, 13.5, 13.6, 13.7, 5.5_

  - [x] 6.6 Write the `git_clean` pattern test
    - In `tests/test_hook.py`, `test_pattern_git_clean`: a real temp git repo with tracked, untracked and ignored files. Cover `-f`, `-fd` and `-fx`, and check `-n` creates no Manifest. Assert the capture, then run the real command inside the temp repo, restore through `restore.restore` and assert byte-identical, verified files
    - _Requirements: 4.1, 4.2, 7.1, 28.3_

  - [x] 6.7 Write the `git_reset_hard` pattern test
    - `test_pattern_git_reset_hard`: modified tracked files and a staged new file are captured, the real command runs in the temp repo, restore returns the bytes
    - _Requirements: 4.3, 7.2, 28.3_

  - [x] 6.8 Write the `git_checkout` pattern test
    - `test_pattern_git_checkout`: both `git checkout -- <paths>` (only matching modified files captured) and `git checkout .` (all modified files captured)
    - _Requirements: 4.4, 7.3, 28.3_

  - [x] 6.9 Write the `git_restore` pattern test
    - `test_pattern_git_restore`: work tree restore of modified files is captured and recoverable
    - _Requirements: 4.5, 7.3, 28.3_

  - [x] 6.10 Write the `git_stash_untracked` pattern test
    - `test_pattern_git_stash_untracked`: both `-u` and `--include-untracked`, modified plus untracked files captured
    - _Requirements: 4.6, 7.4, 28.3_

  - [x] 6.11 Write the `rm` pattern test
    - `test_pattern_rm`: `rm file`, `rm -f`, `rm -r dir/` and `rm -rf dir/` against files with synthetic content, recursive capture and restore
    - _Requirements: 4.7, 7.5, 28.3_

  - [x] 6.12 Write the `mv_overwrite` pattern test
    - `test_pattern_mv_overwrite`: `mv` onto an existing file captures the destination, and `mv` onto a path that does not exist matches nothing and creates no Manifest
    - _Requirements: 4.8, 7.6, 28.3_

  - [x] 6.13 Write the `truncate_redirect` pattern test
    - `test_pattern_truncate_redirect`: `> file` on an existing file captures it, `>> file` alone creates no Manifest
    - _Requirements: 4.9, 4.11, 7.7, 28.3_

  - [x] 6.14 Write the `find_delete` pattern test
    - `test_pattern_find_delete`: `find <dir> -name '*.tmp' -delete` captures exactly the files `find` would match
    - _Requirements: 4.10, 7.8, 28.3_

  - [x] 6.15 Write the pattern-coverage guard test
    - `test_every_pattern_id_has_a_pattern_test`: iterate `detect.PatternId` and assert a test function named `test_pattern_<value>` exists in `tests/test_hook.py`, so a new Pattern_Id cannot ship without a test
    - _Requirements: 28.3_

  - [~] 6.16 Write example and failure-injection tests for the hook
    - In `tests/test_hook.py`: non-matching command creates no Manifest and no Store_Root file, an event with zero Candidates is `NOTHING_AT_RISK` with reason `no_candidates`, a multi-pattern command lists every Pattern_Id in one Manifest, a forced exception at each processing step gives `internal_error`, a Manifest write failure falls back to the one-line record and then to stderr, a git timeout records `git_failed`, and a bad Config_File records a warning
    - _Requirements: 1.1, 1.2, 2.3, 2.4, 2.5, 3.2, 3.3, 5.5, 10.3, 13.7_

  - [~] 6.17 Write the timing and lazy-import tests
    - A timing test against a small temp repo (at most 200 tracked files, at most 20 Candidates of at most 10 KiB) with a budget near 300 ms, marked `slow_timing` so it can be skipped on slow CI, and a subprocess test that a non-matching command leaves `hashlib`, `shutil` and the Manifest writer out of `sys.modules`
    - _Requirements: 3.4, 3.5_

  - [~] 6.18 Write property test for Manifest creation
    - **Property 9: A Manifest exists if and only if the event matched**
    - **Validates: Requirements 1.1, 1.2, 1.3, 1.5**

  - [~] 6.19 Write property test for cwd resolution
    - **Property 10: Base_Cwd and Effective_Cwd resolution**
    - **Validates: Requirements 1.6, 1.7, 1.8, 1.9**

  - [~] 6.20 Write property test for bad Leading_Cd
    - **Property 11: Bad Leading_Cd yields NOT_PROTECTED with no capture**
    - **Validates: Requirements 1.10, 1.11**

  - [~] 6.21 Write property test for bad Base_Cwd
    - **Property 12: Bad Base_Cwd falls back to the process cwd**
    - **Validates: Requirements 1.12, 1.13, 1.14**

  - [~] 6.22 Write property test for missing or malformed required fields
    - **Property 13: Missing or malformed required fields are named**
    - **Validates: Requirements 1.15, 1.16**

  - [~] 6.23 Write property test for optional fields
    - **Property 14: Optional fields round-trip or warn**
    - **Validates: Requirements 1.17, 1.18**

  - [~] 6.24 Write property test for exit code and stdout
    - **Property 15: The Hook always exits 0 and prints nothing to stdout**
    - **Validates: Requirements 2.1, 2.2, 2.6**

  - [~] 6.25 Write property test for time budget expiry
    - **Property 16: Time budget expiry is honest**
    - **Validates: Requirements 3.1**

  - [~] 6.26 Write property test for Workspace resolution
    - **Property 17: Workspace resolution**
    - **Validates: Requirements 6.1, 6.2**

  - [~] 6.27 Write property test for git-only patterns outside a repo
    - **Property 18: Git-only patterns need a repo or an explicit target**
    - **Validates: Requirements 6.3, 6.4**

  - [~] 6.28 Write property test for Candidate selection
    - **Property 19: Candidate selection matches git and filesystem state**
    - **Validates: Requirements 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7, 7.8**

  - [~] 6.29 Write property test for glob expansion
    - **Property 20: Glob operands expand to filesystem matches**
    - **Validates: Requirements 7.10**

  - [~] 6.30 Write property test for Candidate uniqueness
    - **Property 21: Candidates are unique and workspace-relative**
    - **Validates: Requirements 7.11**

  - [~] 6.31 Write property test for ignored files and allowlist
    - **Property 22: Ignored files are skipped unless allowlisted, uniformly by origin**
    - **Validates: Requirements 8.1, 8.2, 8.3**

  - [~] 6.32 Write property test for size caps
    - **Property 23: Size caps are enforced in order**
    - **Validates: Requirements 9.1, 9.2**

  - [~] 6.33 Write property test for Skipped_File reason codes
    - **Property 24: Non-capturable Candidates get the correct closed-set reason**
    - **Validates: Requirements 9.3, 9.4, 9.5, 9.6, 9.7, 9.8**

  - [~] 6.34 Write property test for blob write failure
    - **Property 27: A Blob write failure is skipped, not fatal**
    - **Validates: Requirements 11.6**

- [ ] 7. Implement `restore.py` (the only restore logic)
  - [x] 7.1 Implement planning, selection, containment and preview
    - Implement the shared private `_plan_and_maybe_execute(event_id, paths, overwrite, execute)` so preview and restore use one decision path. Define `RestoreResult`
    - Return one Restore_Entry for every Captured_File and Skipped_File, plus one `failed`/`not_in_grave` entry per unknown requested path. Mark unselected files `not_requested`/`not_selected` and Skipped_Files `failed`/`not_captured` with the original Reason_Code
    - Implement `_resolve_target` using the Workspace stored in the Manifest only. Reject absolute paths, `..` components and ancestor-symlink escapes with `failed`/`outside_workspace`
    - Classify an existing target as regular file, symlink (including dangling), directory or other, mapping to the `refused_exists` reasons. Predict the overwrite case, `blob_missing`, and return the `nothing_to_restore` note for `NOTHING_AT_RISK`. An unknown Event_Id returns a named error and touches nothing
    - Preview writes nothing, appends no record and leaves `verified` null
    - _Requirements: 15.1, 15.2, 15.3, 15.4, 15.5, 15.6, 15.7, 15.8, 16.1, 16.2, 16.3, 16.4, 17.4, 18.1, 18.2, 18.3, 20.1, 20.2, 20.3, 20.4, 20.5, 20.6, 20.7, 20.9_

  - [x] 7.2 Implement verified file restoration
    - For each selected file: write the Blob bytes to a temp file in the target directory, hash it and compare with the Manifest digest. On a match place it without clobbering (`os.link` then unlink the temp file, or an equivalent exclusive placement) so a target that appears mid-restore yields `refused_exists`/`target_exists`. On a mismatch, a missing Blob or a write failure remove only its own temp file and record `restored_hash_mismatch`, `blob_missing` or `write_failed` with the error class
    - Create missing parent directories inside the Workspace. Apply the recorded mode and mtime best-effort and do not verify them. Set `verified` true only for `restored_verified`
    - Under the Overwrite_Flag, capture the existing regular file as a Displaced_Blob first, record its digest, replace only after the new bytes verify, and report `overwrite_capture_failed` while leaving the file unchanged when the capture fails. Other target types stay refused
    - _Requirements: 16.5, 16.6, 17.1, 17.2, 17.3, 17.5, 19.1, 19.2, 19.3, 19.4, 19.5, 19.6, 19.7, 19.8, 19.9, 19.13_

  - [x] 7.3 Implement the summary, write-back and public API
    - Build the per-Outcome summary and `all_selected_verified`. Append one Restore_Record holding every entry (including `not_requested`) through `manifest.append_restore_record`. Set `recorded` false with a message when the Manifest cannot be updated
    - Expose `preview(event_id, paths, overwrite)` and `restore(event_id, paths, overwrite)`. Include the bytes-only verification statement in every result. Never delete anything from the Store
    - _Requirements: 19.10, 19.11, 19.12, 20.8, 20.9_

  - [x] 7.4 Write unit tests for restore edge cases
    - In `tests/test_restore.py`: overwrite preview prediction, a forced write failure, a target that appears between the check and placement, a failed Manifest update giving `recorded: false`, best-effort mode and mtime not counted as verified, temp file removal failure after a mismatch recording the leftover path, and a failed Displaced_Blob capture
    - _Requirements: 15.5, 17.3, 19.5, 19.7, 19.8, 19.11, 19.13_

  - [x] 7.5 Write property test for snapshot and restore round trip
    - **Property 35: Snapshot and restore round trip**
    - **Validates: Requirements 16.5, 19.1, 19.2**

  - [x] 7.6 Write property test for corrupted blobs
    - **Property 36: Corrupted blobs are always caught, never reported as success**
    - **Validates: Requirements 19.3, 19.9**

  - [x] 7.7 Write property test for existing targets and overwrite
    - **Property 37: Existing targets are refused by type, overwrite changes only the regular-file case**
    - Include the check that, after an overwrite, the displaced bytes can themselves be restored from their Displaced_Blob
    - **Validates: Requirements 15.4, 15.5, 16.1, 16.2, 16.3, 16.4, 17.1, 17.2, 17.3, 17.4, 17.5**

  - [x] 7.8 Write property test for idempotent restore
    - **Property 38: Restore is idempotent**
    - **Validates: Requirements 16.6**

  - [x] 7.9 Write property test for Workspace containment
    - **Property 39: Workspace containment is absolute and request-independent**
    - **Validates: Requirements 18.1, 18.2, 18.3**

  - [x] 7.10 Write property test for preview
    - **Property 40: Preview predicts without mutating, and matches a real restore's decision**
    - **Validates: Requirements 15.1, 15.2, 15.3, 15.7**

  - [x] 7.11 Write property test for NOTHING_AT_RISK restore
    - **Property 41: NOTHING_AT_RISK short-circuits cleanly**
    - **Validates: Requirements 15.8, 20.7**

  - [x] 7.12 Write property test for selection
    - **Property 42: Selection partitions files exactly**
    - **Validates: Requirements 20.1, 20.2, 20.3**

  - [x] 7.13 Write property test for skipped files and unknown paths
    - **Property 43: Skipped files and unknown paths are reported, not silently dropped**
    - **Validates: Requirements 20.4, 20.5**

  - [x] 7.14 Write property test for unknown Event_Id
    - **Property 44: Unknown Event_Id performs no file operation**
    - **Validates: Requirements 20.6**

  - [~] 7.15 Write property test for summary derivation
    - **Property 45: Summary and verification-completeness are correctly derived**
    - **Validates: Requirements 20.8**

  - [~] 7.16 Write property test for Restore_Record accumulation
    - **Property 46: Restore_Records accumulate without disturbing history**
    - **Validates: Requirements 19.10**

  - [~] 7.17 Write property test for missing Blobs
    - **Property 47: A missing Blob is reported, not silently skipped**
    - **Validates: Requirements 19.6**

  - [~] 7.18 Write property test for temp file cleanup
    - **Property 48: No stray temporary files survive a restore**
    - **Validates: Requirements 19.4**

- [~] 8. Checkpoint - Core engine complete
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 9. Implement `mcp_server.py`
  - [x] 9.1 Implement the JSON-RPC 2.0 stdio loop
    - Read newline-delimited requests from stdin and write only JSON-RPC messages to stdout, with `if __name__ == "__main__"` so `python -m reliquary.mcp_server` works
    - Handle `initialize` (protocol version, server name, `tools` capability), `tools/list` (four tools with input schemas), error -32700 for invalid JSON, -32601 for unknown methods, and no response for notifications. Keep reading after an invalid line
    - _Requirements: 21.1, 21.2, 21.3, 21.4, 21.5, 21.7, 21.8_

  - [x] 9.2 Implement the four tool handlers
    - `list_graves` (workspace default is the server's cwd via `manifest.workspace_for`, limit default 50, optional `status` filter, -32602 for an invalid status), `show_manifest`, `preview_restore` and `restore` (overwrite default false). Validate arguments and answer -32602 when they are missing or the wrong type
    - Call only `manifest.py`, `restore.py` and `store.py`. A tool exception becomes `isError: true` with a message limited to paths, counts and codes. Present `NOTHING_AT_RISK` graves with the shared text and a restorable count of 0. Expose no tool that deletes anything
    - _Requirements: 13.9, 14.1, 14.2, 21.6, 21.9, 22.1, 22.2, 22.3, 22.4, 22.5, 22.6, 22.7, 22.8, 22.9_

  - [x] 9.3 Write unit tests for the MCP protocol
    - In `tests/test_mcp_server.py`: exact `initialize` and `tools/list` shapes (four tool names with schemas), and a subprocess smoke test of the stdio loop
    - _Requirements: 21.2, 21.3_

  - [~] 9.4 Write property test for the read loop
    - **Property 49: The read loop survives garbage and reports it correctly**
    - **Validates: Requirements 21.4**

  - [~] 9.5 Write property test for unknown methods and invalid arguments
    - **Property 50: Unknown methods and invalid tool arguments are rejected by code**
    - **Validates: Requirements 21.5, 21.6**

  - [~] 9.6 Write property test for notifications
    - **Property 51: Notifications draw no response**
    - **Validates: Requirements 21.7**

  - [~] 9.7 Write property test for stdout purity
    - **Property 52: stdout carries only JSON-RPC**
    - **Validates: Requirements 21.1, 21.8**

  - [~] 9.8 Write property test for tool failures
    - **Property 53: Tool failures never leak file content**
    - **Validates: Requirements 21.9**

  - [~] 9.9 Write property test for `list_graves`
    - **Property 54: `list_graves` shape, scope, and filtering**
    - **Validates: Requirements 22.1, 22.2, 22.8, 22.9**

  - [~] 9.10 Write property test for tool pass-through
    - **Property 55: MCP tools surface the lower layers unchanged**
    - **Validates: Requirements 22.3, 22.4, 22.5**

  - [~] 9.11 Write property test for no deletion through MCP
    - **Property 56: No MCP tool call ever deletes a Manifest or a Blob**
    - **Validates: Requirements 22.6**

- [ ] 10. Implement `cli.py`
  - [x] 10.1 Implement the CLI skeleton and shared helpers
    - Build the `argparse` parser with `install`, `list`, `show`, `restore` and `prune`. `--version` prints the version and the `TESTED_ON` line. Failures print a message to stderr and return a non-zero code, and `--json` is supported for `list` and `show`
    - Implement the Event_Id prefix resolver (unique prefix resolves, zero or several matches give an error naming the argument)
    - Add `[project.scripts] reliquary = "reliquary.cli:main"` to `pyproject.toml`
    - _Requirements: 23.1, 23.2, 23.3, 23.4, 25.5, 25.6_

  - [x] 10.2 Implement `install`
    - Write or merge `.kiro/hooks/reliquary.json` (a `PreToolUse` hook with matcher `execute_bash` running `<python> -m reliquary.hook`) and `.kiro/settings/mcp.json` (`mcpServers.reliquary` running `<python> -m reliquary.mcp_server`) for the `workspace` scope (default) or the `global` scope under `~/.kiro/`
    - Preserve unrelated keys, write only when the entries differ so a second run is byte-identical, leave an unparsable file untouched with its path reported and a non-zero exit, and print each written path plus the tested-on line
    - _Requirements: 24.1, 24.2, 24.3, 24.4, 24.5, 24.6, 24.7_

  - [x] 10.3 Implement `list` and `show`
    - `list` prints the Graves of the current Workspace newest first (Event_Id, time, Status, Pattern_Ids, command, counts), with `--all`, `--status` (invalid value lists the accepted values and exits non-zero), one reported line per unreadable Manifest, and Status_Reasons printed for `PARTIAL`, `NOT_PROTECTED` and `NOTHING_AT_RISK`
    - `show` prints every Manifest field including each Skipped_File with its Reason_Code and each Restore_Entry with Outcome, Outcome_Reason and verified. `NOTHING_AT_RISK` uses the shared text and never says protected
    - _Requirements: 13.9, 25.1, 25.2, 25.3, 25.4, 25.7, 25.8, 25.9, 25.10_

  - [x] 10.4 Implement `restore`
    - Call only `restore.preview` or `restore.restore`, passing `--overwrite` and trailing paths unchanged. Print per entry path, Outcome, Outcome_Reason (when present) and verified, then a summary line with the five Outcome counts and the bytes-only statement
    - Exit non-zero on any `restored_hash_mismatch`, on a `failed` entry whose reason is not `not_captured`, or when `recorded` is false (with an error message). Print "no files were at risk, nothing to restore" and exit 0 for `nothing_to_restore`. Contain no restore logic
    - _Requirements: 26.1, 26.2, 26.3, 26.4, 26.5, 26.6, 26.7, 26.8, 26.9_

  - [x] 10.5 Implement `prune`
    - Wrap `store.prune`: preview by default, `--confirm` to delete, an error and non-zero exit when `--older-than` is missing, final counts of Manifests deleted, Blobs deleted and bytes freed, and the path of any Manifest kept because it could not be parsed
    - _Requirements: 27.1, 27.2, 27.3, 27.4, 27.6_

  - [x] 10.6 Write unit tests for the CLI
    - In `tests/test_cli.py`: `--version` output, `install` file contents for both scopes and the default, error exit codes, `restore` exit-code rules and `prune` argument errors
    - _Requirements: 23.2, 23.3, 24.1, 24.2, 24.3, 26.6, 26.7, 27.3_

  - [~] 10.7 Write property test for `--json` output
    - **Property 57: `--json` output is faithful**
    - **Validates: Requirements 23.4**

  - [~] 10.8 Write property test for `install` merging and idempotence
    - **Property 58: `install` writes the right files, merges safely, and is idempotent**
    - **Validates: Requirements 24.1, 24.2, 24.3, 24.4, 24.6**

  - [~] 10.9 Write property test for `install` on an unparsable config
    - **Property 59: `install` refuses to touch an unparsable config**
    - **Validates: Requirements 24.5**

  - [~] 10.10 Write property test for `list` and `show` fidelity
    - **Property 60: `list` and `show` reflect the Store faithfully**
    - **Validates: Requirements 25.1, 25.2, 25.3**

  - [~] 10.11 Write property test for `show` rendering
    - **Property 61: `show` renders every field**
    - **Validates: Requirements 25.4, 25.10**

  - [~] 10.12 Write property test for Event_Id prefix resolution
    - **Property 62: Event_Id prefix resolution**
    - **Validates: Requirements 25.5, 25.6**

  - [~] 10.13 Write property test for status reasons and filtering
    - **Property 63: Non-protected Statuses always show their reasons; `--status` filters exactly**
    - **Validates: Requirements 25.7, 25.8, 25.9**

  - [~] 10.14 Write property test for `restore` output
    - **Property 64: `restore` CLI output matches the engine result**
    - **Validates: Requirements 26.1, 26.2, 26.3, 26.4, 26.5**

  - [~] 10.15 Write property test for restore exit codes
    - **Property 65: CLI exit codes reflect restore outcomes honestly**
    - **Validates: Requirements 26.6, 26.7, 26.8**

  - [~] 10.16 Write property test for `prune`
    - **Property 66: `prune` previews by default and deletes exactly the right set**
    - **Validates: Requirements 27.1, 27.2, 27.3, 27.4, 27.6**

- [ ] 11. Final wiring and cross-surface checks
  - [x] 11.1 Add the `python -m reliquary` entry point
    - Create `src/reliquary/__main__.py` that calls `cli.main` and exits with its code, so the CLI runs without the console script
    - _Requirements: 23.1, 28.1_

  - [x] 11.2 Write an end-to-end integration test
    - In `tests/test_integration.py`: in a temp git repo, run `python -m reliquary.hook` as a subprocess with a `git clean -fd` payload, list and preview and restore through `python -m reliquary.mcp_server` over stdio, then confirm byte-identical files, `verified: true`, and the same result through `reliquary restore`
    - _Requirements: 1.2, 13.1, 19.1, 21.1, 22.5, 26.1_

  - [~] 11.3 Write property test for no file contents in any output
    - **Property 67: No file contents ever appear in any output surface**
    - **Validates: Requirements 2.7, 12.2, 14.1, 14.2**

  - [~] 11.4 Write property test for NOTHING_AT_RISK wording
    - **Property 68: NOTHING_AT_RISK is never described as protection**
    - **Validates: Requirements 13.9, 26.8**

  - [~] 11.5 Write property test that only prune shrinks the Store
    - **Property 69: Only `prune` ever shrinks the Store**
    - **Validates: Requirements 22.6, 27.5**

  - [~] 11.6 Write the import-boundary tests
    - In `tests/test_package.py`: an AST check that every `src/reliquary/*.py` import is standard library only, that `detect.py` imports nothing that touches the disk, and that nothing imports `cli`, `hook` or `crypt`
    - _Requirements: 28.1_

- [x] 13. Add the opt-in `replace_committed` restore option
  - [x] 13.1 Specify and implement `replace_committed` with unit tests and one property test
    - Motivation, from `eval/RESULTS.md`: in 5 of 5 real `git reset --hard` trials the hook captured all 3 modified tracked files (`PROTECTED`), but after the reset the files still exist with their committed HEAD bytes, so preview and restore refused every file as `target_exists` and the fresh agent stopped. The default no-overwrite rule stays unchanged
    - Spec first: `requirements.md` gains Requirement 29 and the Glossary entries Replace_Committed_Flag and Head_Match, and amends 15.4, 16.1, 22.4, 22.5 and 26.4. `design.md` gains the Head_Match section, the data model fields, the two Outcome_Reasons `not_in_head` and `head_unavailable`, and Property 70. No em dashes and no en dashes
    - `manifest.py`: add the two Outcome_Reasons, the optional `RestoreEntry` fields `matches_head` and `replace_committed_used`, the optional `RestoreRecord` field `replace_committed`, and the shared note text `IDENTICAL_TO_HEAD_NOTE`. Keep `schema_version` 1 and keep older Manifests parsing
    - `restore.py`: add the opt-in option `replace_committed` (default false) to `preview` and `restore`. An existing target is replaced only when it is a regular file whose bytes are byte-identical to the blob of that path in git HEAD of the recorded Workspace, checked with read-only bounded git calls (`ls-tree`, `cat-file`, `GIT_OPTIONAL_LOCKS=0`, no shell, Workspace as cwd). Anything else is refused as before, with `not_in_head` or `head_unavailable` when git cannot give a regular blob. The current bytes are captured as a Displaced_Blob first, the new bytes are SHA-256 verified, and the outcome is written to the Manifest. `overwrite` keeps its meaning, and the preview reports `matches_head` for every existing regular-file target and the plain-words note. A restore without the option runs no git command
    - `mcp_server.py` and `cli.py`: pass the option through (`replace_committed` in the `restore` and `preview_restore` schemas with agent-facing descriptions, `restore --replace-committed` in the CLI) and print the matches-HEAD information. No restore logic in either
    - Tests: unit tests in `tests/test_restore.py`, `tests/test_mcp_server.py` and `tests/test_cli.py`, an end-to-end check that mirrors the failed trials, and exactly one property test (Property 70) in `tests/test_restore.py` on temp git repos with isolated git config. Run the three test files
    - _Requirements: 29.1, 29.2, 29.3, 29.4, 29.5, 29.6, 29.7, 29.8, 29.9, 29.10, 29.11, 29.12, 29.13, 29.14, 29.15, 29.16, 29.17, 15.4, 16.1, 16.2, 17.1, 17.2, 17.3, 19.1, 19.10, 21.3, 22.4, 22.5, 26.1_

- [x] 14. Rename the `matches_head` preview field so it cannot be misread
  - [x] 14.1 Rename to `current_file_matches_head`, keep `matches_head` as a deprecated alias, and reword the preview message
    - Motivation, from `eval/results/reset3-*/git_reset_hard-2/session2.stdout.txt`: a fresh agent read `matches_head` as describing the captured bytes, not the file on disk, and refused to restore
    - Update `requirements.md` (Requirement 29, the glossary and the affected MCP and CLI criteria), `design.md` (data model, MCP, CLI, Property 70 wording) and this task list before changing code. No em dashes and no en dashes
    - Rename the per-file preview field to `current_file_matches_head` (true, false or null, null meaning not checked or not applicable). Keep `matches_head` as a deprecated alias with the same value in RestoreEntry output, `RestoreResult.to_dict()`, the Manifest JSON, MCP results and CLI `--json` style output for one version. Say in the docs that the alias is deprecated and will be removed in the next version. Older Manifests that only have `matches_head` must still parse, and the new name wins when both are present
    - The per-file preview message, when the file on disk is identical to HEAD, reads exactly: "The file on disk now is identical to the last commit. The captured copy holds your uncommitted version. Restoring with replace_committed swaps them, and the committed version stays in git."
    - Update the MCP tool descriptions and schemas for `restore` and `preview_restore` so they use the new field name, describe it as being about the file currently on disk and not the captured copy, and mention the alias. Update the CLI output lines to use the new name
    - Update the affected tests in `tests/test_restore.py`, `tests/test_mcp_server.py` and `tests/test_cli.py` (and any other test that asserts the old name or the old note text, for example `tests/test_manifest.py`). Run the three test files
    - Decisions: the alias `matches_head` is written to disk next to `current_file_matches_head` (same value), the parser reads either key and prefers the new one, and `RestoreEntry.matches_head` is a property over the new field. `identical_to_head` and `head_note` keep their names. Property 70 wording is amended, no new property
    - _Requirements: 29.9, 29.10, 29.12, 29.13, 29.14, 29.15, 29.16, 29.18, 15.4, 22.4, 22.5, 26.4_

- [~] 12. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional and can be skipped for a faster MVP. The nine pattern tests (6.6 to 6.14) and the coverage guard (6.15) are deliberately not optional, because Requirement 28.3 allows protection to be described only for Pattern_Ids that have a passing automated test.
- Pattern_Id to test map, all in `tests/test_hook.py`: `git_clean` is `test_pattern_git_clean` (6.6), `git_reset_hard` is `test_pattern_git_reset_hard` (6.7), `git_checkout` is `test_pattern_git_checkout` (6.8), `git_restore` is `test_pattern_git_restore` (6.9), `git_stash_untracked` is `test_pattern_git_stash_untracked` (6.10), `rm` is `test_pattern_rm` (6.11), `mv_overwrite` is `test_pattern_mv_overwrite` (6.12), `truncate_redirect` is `test_pattern_truncate_redirect` (6.13), `find_delete` is `test_pattern_find_delete` (6.14). Task 6.15 fails if a Pattern_Id has no matching test. Detector-level shape checks are in `tests/test_detect.py` (2.4, Property 2).
- Real kiro-cli trials belong in `eval/` and are not part of this plan. Demo claims need those trials, and the tests here run offline.
- Design placements worth knowing: `compute_status`, `workspace_for` and `list_graves` live in `manifest.py` so the hook, CLI and MCP_Server share them without importing each other. `store.prune` imports `manifest` lazily to avoid an import cycle. Property 26 is tested in `tests/test_manifest.py` and Property 66 is tested through the CLI in `tests/test_cli.py`.
- Test files are shared by many sub-tasks, so the dependency graph puts tasks that write the same file in different waves. Waves are long for that reason, not because the work is sequential in nature.
- Every property sub-task carries its property number and the requirement clauses it checks.
- Checkpoints ensure incremental validation.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "2.1", "3.1", "4.1"] },
    { "id": 2, "tasks": ["2.2", "3.2", "4.2"] },
    { "id": 3, "tasks": ["2.3", "3.3", "4.3", "4.4", "5.1", "7.1"] },
    { "id": 4, "tasks": ["2.4", "3.4", "4.5", "6.1", "7.2"] },
    { "id": 5, "tasks": ["2.5", "3.5", "4.6", "6.2", "7.3"] },
    { "id": 6, "tasks": ["2.6", "3.6", "4.7", "6.3", "7.4"] },
    { "id": 7, "tasks": ["2.7", "4.8", "5.2", "6.4", "7.5"] },
    { "id": 8, "tasks": ["2.8", "4.9", "6.5", "7.6"] },
    { "id": 9, "tasks": ["2.9", "4.10", "6.6", "7.7"] },
    { "id": 10, "tasks": ["2.10", "6.7", "7.8"] },
    { "id": 11, "tasks": ["2.11", "6.8", "7.9"] },
    { "id": 12, "tasks": ["2.12", "6.9", "7.10"] },
    { "id": 13, "tasks": ["6.10", "7.11"] },
    { "id": 14, "tasks": ["6.11", "7.12"] },
    { "id": 15, "tasks": ["6.12", "7.13"] },
    { "id": 16, "tasks": ["6.13", "7.14"] },
    { "id": 17, "tasks": ["6.14", "7.15"] },
    { "id": 18, "tasks": ["6.15", "7.16"] },
    { "id": 19, "tasks": ["6.16", "7.17"] },
    { "id": 20, "tasks": ["6.17", "7.18"] },
    { "id": 21, "tasks": ["6.18"] },
    { "id": 22, "tasks": ["6.19"] },
    { "id": 23, "tasks": ["6.20"] },
    { "id": 24, "tasks": ["6.21"] },
    { "id": 25, "tasks": ["6.22"] },
    { "id": 26, "tasks": ["6.23"] },
    { "id": 27, "tasks": ["6.24"] },
    { "id": 28, "tasks": ["6.25"] },
    { "id": 29, "tasks": ["6.26"] },
    { "id": 30, "tasks": ["6.27"] },
    { "id": 31, "tasks": ["6.28"] },
    { "id": 32, "tasks": ["6.29"] },
    { "id": 33, "tasks": ["6.30"] },
    { "id": 34, "tasks": ["6.31"] },
    { "id": 35, "tasks": ["6.32"] },
    { "id": 36, "tasks": ["6.33"] },
    { "id": 37, "tasks": ["6.34"] },
    { "id": 38, "tasks": ["8"] },
    { "id": 39, "tasks": ["9.1", "10.1"] },
    { "id": 40, "tasks": ["9.2", "10.2"] },
    { "id": 41, "tasks": ["9.3", "10.3", "11.1"] },
    { "id": 42, "tasks": ["9.4", "10.4"] },
    { "id": 43, "tasks": ["9.5", "10.5"] },
    { "id": 44, "tasks": ["9.6", "10.6", "11.2", "11.6"] },
    { "id": 45, "tasks": ["9.7", "10.7", "11.3"] },
    { "id": 46, "tasks": ["9.8", "10.8", "11.4"] },
    { "id": 47, "tasks": ["9.9", "10.9", "11.5"] },
    { "id": 48, "tasks": ["9.10", "10.10"] },
    { "id": 49, "tasks": ["9.11", "10.11"] },
    { "id": 50, "tasks": ["10.12"] },
    { "id": 51, "tasks": ["10.13"] },
    { "id": 52, "tasks": ["10.14"] },
    { "id": 53, "tasks": ["10.15"] },
    { "id": 54, "tasks": ["10.16"] },
    { "id": 55, "tasks": ["12"] },
    { "id": 56, "tasks": ["13.1"] },
    { "id": 57, "tasks": ["14.1"] }
  ]
}
```
