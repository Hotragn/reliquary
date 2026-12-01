# Requirements Document

## Introduction

Reliquary is a verified undo layer for AI coding agents. This spec covers the core: the PreToolUse snapshot Hook, the content-addressed Store, the per-command Manifest, the Restore_Engine, the stdio MCP_Server, and the CLI commands `install`, `list`, `show`, `restore` and `prune`. The crypt dashboard and the Kiro Power packaging are separate specs. Wet Ink, team policy, central audit and support for other agents are out of scope.

Before a destructive shell command runs, the Hook copies the files that the command could destroy into the Store and writes one Manifest for the event. The Hook never blocks the command. The Manifest Status states truthfully how much was protected. The Status vocabulary is `PROTECTED`, `PARTIAL`, `NOT_PROTECTED` and `NOTHING_AT_RISK`, and the last one means that no file was at risk and nothing was captured. Recovery goes through the MCP_Server, because Hook stdout is not shown to the agent in kiro-cli 3.8.0 (V3). The Restore_Engine is the only restore code and is shared by the MCP_Server and the CLI.

Reliquary was tested on kiro-cli 3.8.0 (V3) on Linux only. No other version or platform is claimed.

Source documents: `docs/BRIEF.md` and the steering files `product`, `tech`, `structure`, `safety` and `testing`.

## Glossary

- **Reliquary**: The whole system covered by this spec: Hook, Detector, Store, Manifest, Restore_Engine, MCP_Server and CLI.
- **Hook**: The PreToolUse command hook entry point (`hook.py`) that Kiro runs before a shell tool call.
- **Detector**: The pure module (`detect.py`) that parses shell command text, matches Destructive_Command patterns and resolves Explicit_Targets. The Detector performs no filesystem writes.
- **Hook_Input**: The JSON object that Kiro writes to the Hook stdin. On kiro-cli 3.8.0 (V3) it holds the top-level fields `hook_event_name`, `cwd`, `session_id`, `tool_name` and `tool_input`, and `tool_input` holds `command` and `cwd`. The value of `tool_input.cwd` may be null. This shape was observed on kiro-cli 3.8.0 (V3) only.
- **Shell_Tool_Call**: A Hook_Input whose `tool_name` is `execute_bash`. The command text is the value of `tool_input.command`.
- **Base_Cwd**: The working directory before any Leading_Cd is applied. The Base_Cwd is `tool_input.cwd` when that value is a string, otherwise the top-level `cwd`.
- **Leading_Cd**: One or more `cd <dir>` segments at the start of the command text, each joined to the following segment by `&&`.
- **Effective_Cwd**: The Base_Cwd after every Leading_Cd directory is applied in order. The Workspace resolution, the git commands and the resolution of relative Explicit_Targets use the Effective_Cwd.
- **Destructive_Command**: A shell command, or a segment of one, that matches a supported Pattern_Id.
- **Pattern_Id**: One identifier from the closed set `git_clean`, `git_reset_hard`, `git_checkout`, `git_restore`, `git_stash_untracked`, `rm`, `mv_overwrite`, `truncate_redirect`, `find_delete`.
- **Explicit_Target**: A file or directory path named in the command text, as an `rm` operand, a `mv` destination, a redirection target, a `find` start path, or a path argument of a git command.
- **Event**: One Hook invocation that matched at least one Destructive_Command, or that failed after the Hook began processing.
- **Event_Id**: The unique, time-sortable identifier of an Event.
- **Candidate**: A file that a Destructive_Command could destroy or overwrite, or an Explicit_Target that could not be resolved to files.
- **Captured_File**: A Candidate whose bytes were copied into the Store.
- **Skipped_File**: A Candidate that was not copied. Each Skipped_File has a Reason_Code.
- **Reason_Code**: One identifier from the closed set `too_large`, `event_size_cap`, `ignored`, `unreadable`, `outside_workspace`, `symlink`, `not_regular_file`, `git_internal`, `write_failed`, `time_budget`, `unresolvable_target`.
- **Workspace**: The git root when the Effective_Cwd is inside a git work tree, otherwise the Effective_Cwd.
- **Store_Root**: The directory named by the `RELIQUARY_HOME` environment variable, or `~/.reliquary` when the variable is unset.
- **Store**: The content-addressed blob storage and the Manifest files under the Store_Root.
- **Blob**: A file in the Store whose name is the SHA-256 digest of its bytes.
- **Manifest**: The JSON document, one per Event, that records the command, the matched patterns, the Candidates, the Captured_Files, the Skipped_Files, the Status and the Restore_Records.
- **Grave**: The user-facing name for one Event and its Manifest. The MCP_Server tool names use this term.
- **Status**: One of `PROTECTED`, `PARTIAL`, `NOT_PROTECTED`, `NOTHING_AT_RISK`.
- **NOTHING_AT_RISK**: The Status of an Event that matched a Destructive_Command, had no failure and had zero Candidates. The Status records that no file was exposed. It is not a protection claim: nothing was captured and nothing can be restored.
- **Status_Reason**: A short code and message in the Manifest that explains why a Status is not `PROTECTED`.
- **Config_File**: The optional file `config.json` in the Store_Root that holds the Time_Budget, the Size_Caps and the Allowlist.
- **Time_Budget**: The maximum elapsed time the Hook spends before it stops capture work. Default 300 ms.
- **Size_Caps**: The per-file byte cap (default 5 MiB) and the per-event byte cap (default 50 MiB).
- **Ignored_File**: A file that the git ignore rules of the Workspace exclude.
- **Allowlist**: A configured list of path patterns, relative to the Workspace, that opt Ignored_Files in to capture.
- **Restore_Engine**: The module (`restore.py`) that previews and performs restores. The MCP_Server and the CLI both call the Restore_Engine.
- **Restore_Entry**: The record of one file in a restore. The Restore_Entry holds the path, the Outcome, the Outcome_Reason, the verified flag, the error class when present, the skip Reason_Code when present, the Displaced_Blob digest when present, the `current_file_matches_head` Head_Match value when present (with the deprecated alias `matches_head`, which holds the same value), and `replace_committed_used`, which is true when the Replace_Committed_Flag authorized the replacement of an existing file.
- **Restore_Record**: The record of one restore request in a Manifest. The Restore_Record holds a restore identifier, the UTC time, the Overwrite_Flag value, the Replace_Committed_Flag value, the selection, the summary counts and one Restore_Entry for every file in the Restore_Result.
- **Restore_Result**: The value that the Restore_Engine returns for a preview or a restore. The Restore_Result holds one Restore_Entry for every Captured_File and every Skipped_File of the Event, one Restore_Entry for each requested path that is neither, the summary, a `recorded` flag, and the statement that verification covers file bytes only.
- **Outcome**: The per-file result of a restore, one identifier from the closed set `restored_verified`, `restored_hash_mismatch`, `refused_exists`, `not_requested`, `failed`. Every Restore_Entry holds exactly one Outcome.
- **Outcome_Reason**: The reason that accompanies every Outcome other than `restored_verified`, one identifier from the closed set `target_exists`, `target_is_symlink`, `target_is_directory`, `target_not_regular`, `outside_workspace`, `blob_missing`, `write_failed`, `overwrite_capture_failed`, `hash_mismatch`, `not_selected`, `not_captured`, `not_in_grave`, `not_in_head`, `head_unavailable`. The Outcome_Reason of a `restored_verified` Restore_Entry is null.
- **Overwrite_Flag**: The explicit option (`--overwrite` in the CLI, `overwrite: true` in the MCP_Server) that permits a restore to replace an existing file.
- **Replace_Committed_Flag**: The explicit option (`--replace-committed` in the CLI, `replace_committed: true` in the MCP_Server) that permits a restore to replace an existing regular file only when its current bytes are byte-identical to the blob that git HEAD of the Workspace holds for the same path. It is separate from the Overwrite_Flag and does not enable a general overwrite.
- **Head_Match**: The per-file finding of whether the current bytes of an existing regular file at a restore target are byte-identical to the blob that git HEAD of the Workspace holds for that path. The Restore_Entry field `current_file_matches_head` is true or false when git answered, and null when the finding was not made or does not apply. It describes the file that is on disk now, not the captured copy: the captured copy holds the uncommitted version, and the file on disk may already hold the committed version. The field `matches_head` is a deprecated alias of `current_file_matches_head`, holds the same value, and will be removed in the next version.
- **Displaced_Blob**: The Blob that holds the bytes of an existing file captured by the Restore_Engine immediately before the file is replaced.
- **MCP_Server**: The stdio JSON-RPC 2.0 server (`mcp_server.py`) that exposes Reliquary tools to the agent.
- **CLI**: The `reliquary` command line program (`cli.py`).
- **Prune**: The only operation that deletes Manifests or Blobs from the Store.

## Requirements

### Requirement 1: Hook scope

**User Story:** As a developer, I want the Hook to act only on destructive shell commands, so that normal agent work stays fast and the Store holds only relevant events.

#### Acceptance Criteria

1. WHEN the Hook receives a Shell_Tool_Call whose command matches no Pattern_Id, THE Hook SHALL exit with code 0 and create no Manifest and no file in the Store_Root.
2. WHEN the Hook receives a Shell_Tool_Call whose command matches at least one Pattern_Id, THE Hook SHALL create exactly one Manifest for that Event.
3. WHEN the Hook receives a Hook_Input whose `tool_name` is a string other than `execute_bash`, THE Hook SHALL exit with code 0 and create no Manifest.
4. WHEN the Hook receives a Shell_Tool_Call, THE Hook SHALL read the command text from `tool_input.command`.
5. THE Hook SHALL match the command text against the Pattern_Ids before it evaluates `tool_input.cwd`, the top-level `cwd` or any Leading_Cd, so that a Shell_Tool_Call that matches no Pattern_Id creates no Manifest whatever its working directory fields hold.
6. WHEN `tool_input.cwd` is a string, THE Hook SHALL use `tool_input.cwd` as the Base_Cwd.
7. WHEN `tool_input.cwd` is null or absent, THE Hook SHALL use the top-level `cwd` as the Base_Cwd.
8. WHEN the command text starts with a Leading_Cd, THE Hook SHALL compute the Effective_Cwd by applying each cd directory in order, starting from the Base_Cwd and resolving a relative directory against the directory produced by the previous step.
9. WHEN the command text has no Leading_Cd, THE Hook SHALL set the Effective_Cwd equal to the Base_Cwd.
10. IF a Leading_Cd directory does not exist or is not a directory, THEN THE Hook SHALL write a Manifest with Status `NOT_PROTECTED` and the Status_Reason `cd_target_missing` that names the directory token, attempt no capture, and exit with code 0.
11. IF a Leading_Cd directory contains a variable reference, a command substitution or a glob pattern, or the `cd` segment has no operand or the operand `-`, THEN THE Hook SHALL write a Manifest with Status `NOT_PROTECTED` and the Status_Reason `cd_target_unresolvable` that names the directory token, attempt no capture, and exit with code 0.
12. IF a matched Event has neither a string `tool_input.cwd` nor a string top-level `cwd`, THEN THE Hook SHALL write a Manifest with Status `NOT_PROTECTED` and the Status_Reason `missing_field` that names `cwd`, using the process working directory as the Effective_Cwd.
13. IF the field that supplies the Base_Cwd is present but is not a string that holds an absolute path, THEN THE Hook SHALL write a Manifest with Status `NOT_PROTECTED` and the Status_Reason `malformed_field` that names the field, using the process working directory as the Effective_Cwd.
14. IF the Base_Cwd is not an existing directory, THEN THE Hook SHALL write a Manifest with Status `NOT_PROTECTED` and the Status_Reason `cwd_invalid`, using the process working directory as the Effective_Cwd.
15. IF `tool_name` is absent, or `tool_name` is `execute_bash` and `tool_input` is absent or `tool_input.command` is absent, THEN THE Hook SHALL write a Manifest with Status `NOT_PROTECTED` and the Status_Reason `missing_field` that names the absent field path.
16. IF `tool_name` is present and is not a string, or `tool_name` is `execute_bash` and `tool_input` is not a JSON object or `tool_input.command` is not a string, THEN THE Hook SHALL write a Manifest with Status `NOT_PROTECTED` and the Status_Reason `malformed_field` that names the field path.
17. IF `hook_event_name` or `session_id` is absent or is not a string, THEN THE Hook SHALL record a null value and a warning for that field in the Manifest and continue.
18. WHEN a Manifest is written for an Event, THE Hook SHALL record `tool_name`, `hook_event_name` and `session_id` in the Manifest for each of those fields that was readable as a string.

### Requirement 2: Hook never blocks and never raises

**User Story:** As a developer, I want the Hook to stay out of the way, so that a Reliquary fault never stops my agent from working.

#### Acceptance Criteria

1. THE Hook SHALL exit with code 0 for every invocation, including invocations with arbitrary stdin content.
2. THE Hook SHALL write nothing to stdout.
3. IF an internal error occurs after the Hook began processing, THEN THE Hook SHALL write a Manifest with Status `NOT_PROTECTED` and a Status_Reason that names the error class, and exit with code 0.
4. IF the Manifest cannot be written, THEN THE Hook SHALL write a single-line fallback record, holding the Event_Id, the UTC time, the Status `NOT_PROTECTED` and the reason, to a file in the Store_Root and exit with code 0.
5. IF neither the Manifest nor the fallback record can be written, THEN THE Hook SHALL write one line containing the reason to stderr and exit with code 0.
6. IF the Hook stdin content is not valid JSON or is not a JSON object, THEN THE Hook SHALL write a Manifest with Status `NOT_PROTECTED` and the Status_Reason `parse_failure`, using the process working directory as the Effective_Cwd.
7. THE Hook SHALL include no file contents in any stderr output.

### Requirement 3: Hook time budget

**User Story:** As a developer, I want the Hook to finish quickly, so that agent commands are not noticeably delayed.

#### Acceptance Criteria

1. WHEN the elapsed time of an Event exceeds the Time_Budget, THE Hook SHALL stop capture work, list each unprocessed Candidate as a Skipped_File with the Reason_Code `time_budget`, and record the Status according to Requirement 13.
2. THE Hook SHALL run every git subprocess with a timeout that does not exceed the remaining Time_Budget.
3. IF a git subprocess times out or fails, THEN THE Hook SHALL record a Status_Reason `git_failed` and apply Requirement 13 to the Candidates resolved so far.
4. THE Hook SHALL defer importing every module that is not needed to classify the command text until the Detector matches a Pattern_Id.
5. WHEN the Hook processes a Destructive_Command in a temporary git repository with at most 200 tracked files and at most 20 Candidates of at most 10 KiB each, THE Hook SHALL complete from process start to process exit within 300 ms.

### Requirement 4: Pattern detection

**User Story:** As a developer, I want the Detector to recognise the destructive commands that agents actually run, so that the files they could destroy are captured first.

#### Acceptance Criteria

1. WHEN a command segment is `git clean` with a force option (`-f`, `--force`, or a combined short option such as `-fd`, `-fx` or `-fdx`) and no dry-run option, THE Detector SHALL match the Pattern_Id `git_clean`.
2. WHEN a command segment is `git clean` with `-n` or `--dry-run`, THE Detector SHALL match no Pattern_Id for that segment.
3. WHEN a command segment is `git reset --hard`, THE Detector SHALL match the Pattern_Id `git_reset_hard`.
4. WHEN a command segment is `git checkout -- <paths>` or `git checkout .`, THE Detector SHALL match the Pattern_Id `git_checkout`.
5. WHEN a command segment is `git restore` that targets the work tree, THE Detector SHALL match the Pattern_Id `git_restore`.
6. WHEN a command segment is `git stash` with `-u` or `--include-untracked`, THE Detector SHALL match the Pattern_Id `git_stash_untracked`.
7. WHEN a command segment is `rm`, with or without the options `-r`, `-R`, `--recursive`, `-f` or `--force`, THE Detector SHALL match the Pattern_Id `rm`.
8. WHEN a command segment is `mv` whose destination is an existing path, THE Detector SHALL match the Pattern_Id `mv_overwrite`.
9. WHEN a command segment contains a `>` redirection to an existing regular file, THE Detector SHALL match the Pattern_Id `truncate_redirect`.
10. WHEN a command segment is `find` with the `-delete` action, THE Detector SHALL match the Pattern_Id `find_delete`.
11. WHEN a command segment contains a `>>` append redirection and no other pattern, THE Detector SHALL match no Pattern_Id for that segment.

### Requirement 5: Compound and wrapped commands

**User Story:** As a developer, I want destructive commands to be found inside compound commands and shell wrappers, so that a chained command does not bypass capture.

#### Acceptance Criteria

1. WHEN a command contains segments separated by `;`, `&&`, `||`, `|`, `&` or a newline, THE Detector SHALL evaluate each segment separately.
2. WHEN a segment invokes `sh`, `bash` or `zsh` with `-c` and a string argument, THE Detector SHALL evaluate the string argument as a command.
3. WHEN a git segment uses `-C <dir>`, THE Detector SHALL resolve the git operation and its paths against `<dir>`.
4. WHEN a segment that is not part of the Leading_Cd is `cd <dir>`, THE Detector SHALL resolve relative paths of later segments against `<dir>`.
5. WHEN a command matches more than one Pattern_Id, THE Hook SHALL list every matched Pattern_Id in the single Manifest of the Event.
6. THE Detector SHALL return a result for every input string of any content and any length without raising an exception.
7. IF the command text cannot be tokenized and contains a word that begins a supported pattern, THEN THE Hook SHALL write a Manifest with Status `NOT_PROTECTED` and the Status_Reason `parse_failure`.
8. IF a `cd` segment that is not part of the Leading_Cd names a directory that cannot be resolved, THEN THE Hook SHALL list each later relative Explicit_Target as a Skipped_File with the Reason_Code `unresolvable_target`.

### Requirement 6: Workspace and git resolution

**User Story:** As a developer, I want the Hook to find the right Workspace for the command, so that captured paths and restore targets are correct.

#### Acceptance Criteria

1. WHEN the Effective_Cwd is inside a git work tree, THE Hook SHALL set the Workspace to the git root and record the Base_Cwd, the Effective_Cwd, the git root and the Workspace in the Manifest.
2. WHEN the Effective_Cwd is not inside a git work tree, THE Hook SHALL set the Workspace to the Effective_Cwd and record a null git root.
3. IF the Effective_Cwd is not inside a git work tree and the matched Pattern_Id is `git_clean`, `git_reset_hard`, `git_checkout`, `git_restore` or `git_stash_untracked` with no Explicit_Target, THEN THE Hook SHALL write a Manifest with Status `NOT_PROTECTED` and the Reason `not_a_git_repo`.
4. WHEN the Effective_Cwd is not inside a git work tree and the matched Pattern_Id is `rm`, `mv_overwrite`, `truncate_redirect` or `find_delete`, THE Hook SHALL capture the Candidates that are Explicit_Targets inside the Workspace.

### Requirement 7: Candidate resolution

**User Story:** As a developer, I want the Hook to work out which files each command could destroy, so that the capture covers the real loss.

#### Acceptance Criteria

1. WHEN the Pattern_Id is `git_clean`, THE Hook SHALL select as Candidates the untracked files within the command scope, plus the Ignored_Files within the command scope when the command has `-x` or `-X`.
2. WHEN the Pattern_Id is `git_reset_hard`, THE Hook SHALL select as Candidates the tracked files with work tree modifications and the files that are staged as newly added.
3. WHEN the Pattern_Id is `git_checkout` or `git_restore`, THE Hook SHALL select as Candidates the tracked files with work tree modifications that match the path arguments, or all such files when the path argument is `.`.
4. WHEN the Pattern_Id is `git_stash_untracked`, THE Hook SHALL select as Candidates the tracked files with work tree modifications and the untracked files.
5. WHEN the Pattern_Id is `rm`, THE Hook SHALL select as Candidates the existing regular files named by the operands, and for a directory operand with a recursive option, every file beneath the directory.
6. WHEN the Pattern_Id is `mv_overwrite`, THE Hook SHALL select as Candidates the existing regular files at the destination path that the move would replace.
7. WHEN the Pattern_Id is `truncate_redirect`, THE Hook SHALL select as a Candidate the existing regular file named as the redirection target.
8. WHEN the Pattern_Id is `find_delete`, THE Hook SHALL select as Candidates the files that the `find` expression matches, determined by a read-only evaluation that stays within the Time_Budget.
9. IF an Explicit_Target contains a variable reference or a command substitution, THEN THE Hook SHALL list the raw token as a Skipped_File with the Reason_Code `unresolvable_target`.
10. WHEN a path operand contains a glob pattern, THE Hook SHALL expand the pattern against the filesystem and select each match as a Candidate.
11. THE Hook SHALL record Candidates as unique paths relative to the Workspace.

### Requirement 8: Ignored files and allowlist

**User Story:** As a developer, I want ignored files such as `.env` and build output skipped by default, so that Reliquary does not silently store secrets or bulk output.

#### Acceptance Criteria

1. WHILE a Candidate is an Ignored_File and matches no Allowlist pattern, THE Hook SHALL list the Candidate as a Skipped_File with the Reason_Code `ignored`.
2. WHERE an Allowlist pattern matches an Ignored_File Candidate, THE Hook SHALL capture the Candidate.
3. THE Hook SHALL apply the ignored-file rule to Candidates selected by an Explicit_Target in the same way as to Candidates selected by git state.

### Requirement 9: Size caps and skipped files

**User Story:** As a developer, I want capture limits that are visible and configurable, so that a huge file cannot stall the Hook and I can see what was left out.

#### Acceptance Criteria

1. WHEN a Candidate is larger than the per-file Size_Cap, THE Hook SHALL list the Candidate as a Skipped_File with the Reason_Code `too_large`.
2. WHEN the total bytes of the Captured_Files of an Event plus the next Candidate would exceed the per-event Size_Cap, THE Hook SHALL list that Candidate and every later Candidate as Skipped_Files with the Reason_Code `event_size_cap`.
3. IF a Candidate cannot be read, THEN THE Hook SHALL list the Candidate as a Skipped_File with the Reason_Code `unreadable`.
4. IF a Candidate resolves to a path outside the Workspace, THEN THE Hook SHALL list the Candidate as a Skipped_File with the Reason_Code `outside_workspace`.
5. IF a Candidate is a symbolic link, THEN THE Hook SHALL list the Candidate as a Skipped_File with the Reason_Code `symlink`.
6. IF a Candidate exists and is neither a regular file nor a symbolic link, THEN THE Hook SHALL list the Candidate as a Skipped_File with the Reason_Code `not_regular_file`.
7. IF a Candidate lies beneath the `.git` directory of the Workspace, THEN THE Hook SHALL list the Candidate as a Skipped_File with the Reason_Code `git_internal`.
8. THE Hook SHALL give every Skipped_File exactly one Reason_Code from the closed Reason_Code set.

### Requirement 10: Configuration

**User Story:** As a developer, I want to configure limits and the allowlist, so that I can tune capture for my repositories.

#### Acceptance Criteria

1. WHERE the Config_File exists and is valid, THE Hook SHALL use its values for the Time_Budget, the Size_Caps and the Allowlist.
2. WHEN the Config_File does not exist, THE Hook SHALL use a Time_Budget of 300 ms, a per-file Size_Cap of 5 MiB, a per-event Size_Cap of 50 MiB and an empty Allowlist.
3. IF the Config_File cannot be parsed or holds an invalid value, THEN THE Hook SHALL use the default for each affected setting and record a warning in the Manifest.

### Requirement 11: Content-addressed store

**User Story:** As a developer, I want captured bytes stored safely and without duplication, so that a capture is trustworthy and small.

#### Acceptance Criteria

1. THE Store SHALL create every directory it makes with mode 0700 and every file it makes with mode 0600.
2. THE Store SHALL name each Blob with the SHA-256 digest of the bytes that the Blob holds.
3. WHEN two Captured_Files have identical bytes, THE Store SHALL hold one Blob for both.
4. THE Store SHALL write each Blob to a temporary file in the same directory and move the temporary file to the final name with an atomic rename, so that a partial Blob never exists under a digest name.
5. THE Hook SHALL compute the digest recorded for a Captured_File from the bytes that were copied into the Store.
6. IF writing a Blob fails because of a full disk or a permission error, THEN THE Hook SHALL list the Candidate as a Skipped_File with the Reason_Code `write_failed` and continue with the remaining Candidates.

### Requirement 12: Manifest content and serialization

**User Story:** As a developer, I want one precise record per destructive command, so that I can see what was protected and what was not.

#### Acceptance Criteria

1. THE Manifest SHALL record the schema version, the Event_Id, the UTC creation time, the command text, the matched Pattern_Ids, `tool_name`, `hook_event_name`, `session_id`, the raw `tool_input.cwd` value, the raw top-level `cwd` value, the field that supplied the Base_Cwd, the Base_Cwd, the Effective_Cwd, the git root, the Workspace, the Status, the Status_Reasons, the warnings, the Candidates, the Captured_Files with relative path, SHA-256 digest, size, mode and modification time, the Skipped_Files with relative path and Reason_Code, and the Restore_Records.
2. THE Manifest SHALL contain no file contents.
3. THE Hook SHALL generate an Event_Id that is unique across Events and sorts in creation order.
4. THE Manifest writer SHALL write each Manifest to a temporary file in the Manifest directory and move the temporary file to the final name with an atomic rename.
5. THE Manifest serializer SHALL print a Manifest as JSON that the Manifest parser reads back.
6. FOR ALL valid Manifests, parsing then printing then parsing SHALL produce an equivalent Manifest (round-trip property).
7. IF a Manifest file cannot be parsed or has an unsupported schema version, THEN THE Manifest parser SHALL return an error that names the file path and the reason, and callers that list Manifests SHALL continue with the remaining files.
8. IF a Manifest holds a Status outside the set `PROTECTED`, `PARTIAL`, `NOT_PROTECTED`, `NOTHING_AT_RISK`, or a Restore_Entry holds an Outcome or an Outcome_Reason outside its closed set, THEN THE Manifest parser SHALL return an error that names the file path and the offending value.

### Requirement 13: Honest status

**User Story:** As a developer, I want the Status to tell the truth, so that a failed capture never looks like a safety net and an empty event never looks like a protected one.

#### Acceptance Criteria

1. WHEN an Event has at least one Candidate, every Candidate is a Captured_File and the Event has no Skipped_Files, THE Hook SHALL set the Status to `PROTECTED`.
2. WHEN an Event has at least one Captured_File and at least one Skipped_File, THE Hook SHALL set the Status to `PARTIAL`.
3. IF an Event has at least one Candidate and no Captured_File, THEN THE Hook SHALL set the Status to `NOT_PROTECTED`.
4. IF the Hook failed with an internal error, a parse failure, a missing or malformed Hook_Input field, an invalid Base_Cwd, an unresolved Leading_Cd, or a missing git repository for a git pattern, THEN THE Hook SHALL set the Status to `NOT_PROTECTED`.
5. WHEN the Status is `PARTIAL`, `NOT_PROTECTED` or `NOTHING_AT_RISK`, THE Hook SHALL record at least one Status_Reason with a code, and for `NOTHING_AT_RISK` the code SHALL be `no_candidates`.
6. THE Hook SHALL compute the Status from the final lists of Captured_Files and Skipped_Files, so that the count of Candidates equals the count of Captured_Files plus the count of Skipped_Files.
7. WHEN an Event has zero Candidates and no failure, THE Hook SHALL set the Status to `NOTHING_AT_RISK` and record zero Candidates, zero Captured_Files and zero Skipped_Files in the Manifest.
8. FOR ALL Manifests that the Hook writes, the Status SHALL be `PROTECTED` if and only if the Event had no failure, at least one Candidate, and a count of Captured_Files equal to the count of Candidates.
9. THE CLI and THE MCP_Server SHALL present a Grave with the Status `NOTHING_AT_RISK` with the text "no files were at risk, nothing was captured" and a restorable file count of 0, and SHALL NOT describe the Grave as protected or as a safety net.

### Requirement 14: No file contents in any output

**User Story:** As a developer, I want Reliquary never to print my file contents, so that secrets and private data stay out of logs and agent context.

#### Acceptance Criteria

1. THE Reliquary SHALL limit every error message, log line, CLI output line and MCP_Server response to paths, sizes, digests, counts, command text, timestamps, Status values and Reason_Codes.
2. THE Reliquary SHALL exclude the bytes of any Captured_File, Blob or restored file from every error message, log line, CLI output line and MCP_Server response.

### Requirement 15: Restore preview

**User Story:** As a developer, I want to see what a restore would do before it does anything, so that I can decide safely.

#### Acceptance Criteria

1. WHEN a preview is requested for an Event_Id, THE Restore_Engine SHALL return a Restore_Result marked as a preview, with exactly one Restore_Entry for every Captured_File and every Skipped_File of the Event, and one Restore_Entry for each requested path that is neither.
2. WHEN a preview is requested, THE Restore_Engine SHALL give each Restore_Entry one predicted Outcome from the closed Outcome set, and an Outcome_Reason for every predicted Outcome other than `restored_verified`.
3. WHEN a selected Captured_File has no refusal or failure condition, THE Restore_Engine SHALL predict the Outcome `restored_verified` for that file, and the verified value of the Restore_Entry SHALL be null, because a preview writes no bytes and verifies nothing.
4. WHEN the target path of a selected Captured_File exists, THE Restore_Engine SHALL predict the Outcome `refused_exists` with the Outcome_Reason of Requirement 16, unless the Overwrite_Flag is set and the target is a regular file, or the Replace_Committed_Flag is set and Requirement 29 allows the replacement, and THE Restore_Engine SHALL report the `current_file_matches_head` finding of Requirement 29.9 on the Restore_Entry whether or not the replacement is allowed.
5. WHEN a preview is requested with the Overwrite_Flag and the target path is an existing regular file, THE Restore_Engine SHALL predict the Outcome `restored_verified` and report that the existing file would be captured as a Displaced_Blob and then replaced.
6. IF the Blob of a selected Captured_File is missing or the target resolves outside the Workspace, THEN THE Restore_Engine SHALL predict the Outcome `failed` with the Outcome_Reason `blob_missing` or `outside_workspace`.
7. WHEN a preview is requested, THE Restore_Engine SHALL leave every file in the Workspace, every Blob and every Manifest unchanged and append no Restore_Record.
8. WHEN a preview is requested for a Manifest with the Status `NOTHING_AT_RISK`, THE Restore_Engine SHALL return a Restore_Result with zero Restore_Entries and the note `nothing_to_restore`.

### Requirement 16: Restore without overwrite

**User Story:** As a developer, I want a restore to never clobber a file I have now, so that recovering one mistake does not cause another.

#### Acceptance Criteria

1. WHEN a restore is requested without the Overwrite_Flag and the target path is an existing regular file, THE Restore_Engine SHALL leave the existing file byte-identical and record the Outcome `refused_exists` with the Outcome_Reason `target_exists`, except where Requirement 29 applies.
2. WHEN a restore is requested and the target path is a symbolic link, including a dangling link, THE Restore_Engine SHALL leave the link unchanged and record the Outcome `refused_exists` with the Outcome_Reason `target_is_symlink`.
3. WHEN a restore is requested and the target path is a directory, THE Restore_Engine SHALL leave the directory unchanged and record the Outcome `refused_exists` with the Outcome_Reason `target_is_directory`.
4. WHEN a restore is requested and the target path exists and is neither a regular file, a symbolic link nor a directory, THE Restore_Engine SHALL leave the target unchanged and record the Outcome `refused_exists` with the Outcome_Reason `target_not_regular`.
5. WHEN a restore is requested and the target path does not exist, THE Restore_Engine SHALL create any missing parent directories inside the Workspace and write the file at the original path as described in Requirement 19.
6. WHEN a restore is requested twice for the same Event and selection, THE Restore_Engine SHALL leave the bytes written by the first restore unchanged and record the Outcome `refused_exists` for each file the first restore recorded as `restored_verified`.

### Requirement 17: Restore with overwrite

**User Story:** As a developer, I want an explicit way to replace a file, so that I can roll back a bad edit without losing the current bytes.

#### Acceptance Criteria

1. WHERE the Overwrite_Flag is set and the target path is an existing regular file, THE Restore_Engine SHALL copy the existing file into the Store as a Displaced_Blob before the replacement.
2. WHERE the Overwrite_Flag is set, THE Restore_Engine SHALL record the SHA-256 digest of the Displaced_Blob in the Restore_Entry of the file.
3. IF the existing file cannot be copied into the Store, THEN THE Restore_Engine SHALL leave the existing file unchanged and record the Outcome `failed` with the Outcome_Reason `overwrite_capture_failed`.
4. WHERE the Overwrite_Flag is set and the target path is a symbolic link, a directory or another non-regular path, THE Restore_Engine SHALL leave the target unchanged and record the Outcome `refused_exists` with the Outcome_Reason of Requirement 16 for that target type.
5. WHERE the Overwrite_Flag is set, THE Restore_Engine SHALL replace the existing regular file only after the restored bytes have passed the verification of Requirement 19.

### Requirement 18: Workspace containment

**User Story:** As a developer, I want restores confined to the original Workspace, so that a crafted or damaged Manifest cannot write elsewhere.

#### Acceptance Criteria

1. IF a Manifest path is absolute or contains a `..` component, THEN THE Restore_Engine SHALL record the Outcome `failed` with the Outcome_Reason `outside_workspace` and write nothing.
2. IF the resolved parent directory of a target path lies outside the resolved Workspace, including through a symbolic link in any ancestor, THEN THE Restore_Engine SHALL record the Outcome `failed` with the Outcome_Reason `outside_workspace` and write nothing.
3. THE Restore_Engine SHALL take the Workspace for containment checks from the Manifest of the Event and never from the request arguments.

### Requirement 19: Verified restore and write-back

**User Story:** As a developer, I want every restored file checked against its recorded hash and every result recorded, so that I know the bytes came back intact and what happened to each file.

#### Acceptance Criteria

1. WHEN the Restore_Engine restores a Captured_File, THE Restore_Engine SHALL write the Blob bytes to a temporary file in the directory of the target path, compute the SHA-256 digest of the bytes in the temporary file, and compare the digest with the digest recorded for the file in the Manifest.
2. WHEN the digests match, THE Restore_Engine SHALL place the temporary file at the target path, record the Outcome `restored_verified` with `verified: true` and a null Outcome_Reason in the Restore_Entry, and place the file only at a target path that is absent unless the Overwrite_Flag is set.
3. IF the digests differ, THEN THE Restore_Engine SHALL remove the temporary file, leave no bytes from this restore at the target path, leave any file that existed at the target path before the restore unchanged, and record the Outcome `restored_hash_mismatch` with `verified: false` and the Outcome_Reason `hash_mismatch`.
4. THE Restore_Engine SHALL remove only the temporary file that the same restore created, and the removal of that temporary file SHALL NOT count as a deletion from the Store, because the temporary file is not a Blob or a Manifest.
5. IF the temporary file cannot be removed after a hash mismatch, THEN THE Restore_Engine SHALL keep the Outcome `restored_hash_mismatch` and record the path of the leftover temporary file in the Restore_Entry.
6. IF the Blob for a Captured_File is missing, THEN THE Restore_Engine SHALL record the Outcome `failed` with `verified: false` and the Outcome_Reason `blob_missing`.
7. IF writing the temporary file or placing it at the target path fails, THEN THE Restore_Engine SHALL remove the temporary file, leave the target path unchanged, and record the Outcome `failed` with `verified: false`, the Outcome_Reason `write_failed` and the error class.
8. IF the target path comes to exist between the existence check and the placement and the Overwrite_Flag is not set, THEN THE Restore_Engine SHALL remove the temporary file, leave the target unchanged and record the Outcome `refused_exists` with the Outcome_Reason `target_exists`.
9. THE Restore_Engine SHALL set `verified` to true only in a Restore_Entry whose Outcome is `restored_verified`.
10. WHEN a restore finishes, THE Restore_Engine SHALL append one Restore_Record to the Manifest of the Event with an atomic write, holding one Restore_Entry for every file in the Restore_Result including each `not_requested` file, and SHALL leave the existing Captured_File, Skipped_File and Restore_Record data unchanged.
11. IF the Manifest cannot be updated after a restore, THEN THE Restore_Engine SHALL return the Restore_Result with `recorded` set to false and a message that the restore results were not recorded.
12. THE Restore_Engine SHALL describe the verification result in every report as covering file bytes only.
13. WHEN the Restore_Engine restores a file, THE Restore_Engine SHALL apply the recorded mode and modification time on a best-effort basis and exclude both from the verification result.

### Requirement 20: Restore selection and result shape

**User Story:** As a developer, I want to restore selected files or everything from an Event and see an outcome for every file, so that a partial restore is always explained.

#### Acceptance Criteria

1. WHEN a restore is requested with a list of paths, THE Restore_Engine SHALL process only the Captured_Files whose relative paths are in the list.
2. WHEN a restore is requested without a list of paths, THE Restore_Engine SHALL process every Captured_File of the Event.
3. WHEN a restore is requested with a list of paths, THE Restore_Engine SHALL record the Outcome `not_requested` with the Outcome_Reason `not_selected` for every Captured_File and every Skipped_File of the Event that is not in the list, and perform no file operation on those files.
4. WHEN a Skipped_File is in the list of paths, or no list of paths is given, THE Restore_Engine SHALL record the Outcome `failed` with the Outcome_Reason `not_captured` and the Reason_Code of the Skipped_File for that file.
5. IF a requested path is neither a Captured_File nor a Skipped_File of the Event, THEN THE Restore_Engine SHALL record the Outcome `failed` with the Outcome_Reason `not_in_grave` for that path and continue with the remaining paths.
6. IF the Event_Id does not match a Manifest, THEN THE Restore_Engine SHALL return an error that names the Event_Id and perform no file operation.
7. WHEN a restore is requested for a Manifest with the Status `NOTHING_AT_RISK` and no list of paths, THE Restore_Engine SHALL return a Restore_Result with zero Restore_Entries and the note `nothing_to_restore`, perform no file operation and append no Restore_Record.
8. THE Restore_Engine SHALL include in every Restore_Result a summary that holds the count of Restore_Entries for each Outcome and an `all_selected_verified` value that is true if and only if every selected Captured_File has the Outcome `restored_verified`.
9. FOR ALL restore requests, every Restore_Entry SHALL hold exactly one Outcome from the closed Outcome set, and every Restore_Entry whose Outcome is not `restored_verified` SHALL hold an Outcome_Reason from the closed Outcome_Reason set.

### Requirement 21: MCP server protocol

**User Story:** As an agent, I want a standard stdio MCP server, so that Kiro can call Reliquary tools.

#### Acceptance Criteria

1. THE MCP_Server SHALL read newline-delimited JSON-RPC 2.0 messages from stdin and write newline-delimited JSON-RPC 2.0 messages to stdout.
2. WHEN the MCP_Server receives an `initialize` request, THE MCP_Server SHALL respond with the protocol version, the server name and a capabilities object that declares tools.
3. WHEN the MCP_Server receives a `tools/list` request, THE MCP_Server SHALL respond with exactly four tools: `list_graves`, `show_manifest`, `preview_restore` and `restore`, each with a JSON input schema.
4. IF the MCP_Server receives a line that is not valid JSON, THEN THE MCP_Server SHALL respond with JSON-RPC error code -32700 and continue reading.
5. IF the MCP_Server receives a request with an unknown method, THEN THE MCP_Server SHALL respond with JSON-RPC error code -32601.
6. IF the MCP_Server receives a `tools/call` request with missing or invalid arguments, THEN THE MCP_Server SHALL respond with JSON-RPC error code -32602.
7. WHEN the MCP_Server receives a notification, THE MCP_Server SHALL send no response.
8. THE MCP_Server SHALL write only JSON-RPC messages to stdout.
9. IF a tool raises an error while running, THEN THE MCP_Server SHALL return a tool result with `isError` set to true and a message that holds no file contents.

### Requirement 22: MCP tools

**User Story:** As an agent, I want tools to find and restore lost files, so that I can recover them for the user without leaving the session.

#### Acceptance Criteria

1. WHEN `list_graves` is called, THE MCP_Server SHALL return the Graves of the requested Workspace, newest first, limited to a requested count with a default of 50, each with Event_Id, creation time, command text, Status, the Status_Reasons, matched Pattern_Ids, the count of Captured_Files and the count of Skipped_Files.
2. WHEN `list_graves` is called without a Workspace argument, THE MCP_Server SHALL use the working directory of the server process to find the Workspace.
3. WHEN `show_manifest` is called with an Event_Id, THE MCP_Server SHALL return the full Manifest of the Event.
4. WHEN `preview_restore` is called, THE MCP_Server SHALL return the Restore_Result of the Restore_Engine preview for the Event_Id, the optional path list, the optional Overwrite_Flag and the optional Replace_Committed_Flag, with each Restore_Entry showing its Outcome, Outcome_Reason, verified value and `current_file_matches_head` value (with the deprecated alias `matches_head`) as the Restore_Engine produced them.
5. WHEN `restore` is called, THE MCP_Server SHALL call the Restore_Engine with the Event_Id, the optional path list, the Overwrite_Flag, which defaults to false, and the Replace_Committed_Flag, which defaults to false, and return the Restore_Result with the Outcome, the Outcome_Reason, the verified value and the `current_file_matches_head` value (with the deprecated alias `matches_head`) of every Restore_Entry, the summary and the `recorded` flag.
6. THE MCP_Server SHALL expose no tool that deletes a Manifest or a Blob.
7. THE MCP_Server SHALL contain no restore logic of its own.
8. WHERE the optional `status` argument of `list_graves` is given with one of `PROTECTED`, `PARTIAL`, `NOT_PROTECTED` or `NOTHING_AT_RISK`, THE MCP_Server SHALL return only the Graves with that Status.
9. IF the `status` argument of `list_graves` is not one of the four Status values, THEN THE MCP_Server SHALL respond with JSON-RPC error code -32602.

### Requirement 23: CLI structure

**User Story:** As a developer, I want one command line program, so that I can manage Reliquary from my terminal.

#### Acceptance Criteria

1. THE CLI SHALL provide the subcommands `install`, `list`, `show`, `restore` and `prune`.
2. WHEN a CLI subcommand succeeds, THE CLI SHALL exit with code 0, and WHEN a CLI subcommand fails, THE CLI SHALL exit with a non-zero code and write an error message to stderr.
3. WHEN the CLI runs with `--version`, THE CLI SHALL print the Reliquary version and the line "Tested on kiro-cli 3.8.0 (V3) on Linux only".
4. WHERE the `--json` option is given to `list` or `show`, THE CLI SHALL print the result as JSON.

### Requirement 24: CLI install

**User Story:** As a developer, I want one command that wires up the Hook and the MCP server, so that I can start using Reliquary without editing config by hand.

#### Acceptance Criteria

1. WHEN `reliquary install` runs with the scope `workspace`, THE CLI SHALL write the Kiro hook configuration for shell tool calls and the MCP server configuration into the workspace Kiro configuration location.
2. WHEN `reliquary install` runs with the scope `global`, THE CLI SHALL write the same configuration into the global Kiro configuration location.
3. WHEN `reliquary install` runs without a scope, THE CLI SHALL use the scope `workspace`.
4. WHEN a configuration file already exists and is valid, THE CLI SHALL add the Reliquary entries and keep every other entry unchanged.
5. IF an existing configuration file cannot be parsed, THEN THE CLI SHALL leave the file unchanged, report the file path and exit with a non-zero code.
6. WHEN `reliquary install` runs twice with the same scope, THE CLI SHALL leave the configuration files identical to the result of the first run.
7. WHEN `reliquary install` finishes, THE CLI SHALL print the path of each file it wrote and the tested-on line from Requirement 23.

### Requirement 25: CLI list and show

**User Story:** As a developer, I want to see the Graves of my Workspace and open any Manifest, so that I know what was protected.

#### Acceptance Criteria

1. WHEN `reliquary list` runs, THE CLI SHALL print the Graves of the Workspace of the current directory, newest first, each with Event_Id, creation time, Status, matched Pattern_Ids, command text and counts of Captured_Files and Skipped_Files.
2. WHERE the `--all` option is given, THE CLI SHALL print the Graves of every Workspace in the Store.
3. IF a Manifest file is unreadable, THEN THE CLI SHALL print a line for that file with its path and the reason, and continue listing.
4. WHEN `reliquary show <event_id>` runs, THE CLI SHALL print the Manifest fields of the Event, including each Skipped_File with its Reason_Code and each Restore_Entry.
5. WHEN the Event_Id argument is a unique prefix of one Event_Id, THE CLI SHALL treat the argument as that Event_Id.
6. IF the Event_Id argument matches no Event or more than one Event, THEN THE CLI SHALL print an error that names the argument and exit with a non-zero code.
7. WHEN the Status of a printed Grave is `PARTIAL`, `NOT_PROTECTED` or `NOTHING_AT_RISK`, THE CLI SHALL print the Status together with its Status_Reasons.
8. WHERE the `--status <value>` option is given to `list`, THE CLI SHALL print only the Graves with that Status, and the accepted values SHALL be `PROTECTED`, `PARTIAL`, `NOT_PROTECTED` and `NOTHING_AT_RISK`.
9. IF the value of the `--status` option is not one of the four Status values, THEN THE CLI SHALL print an error that lists the accepted values and exit with a non-zero code.
10. WHEN `reliquary show <event_id>` prints a Manifest that holds Restore_Records, THE CLI SHALL print each Restore_Entry with its Outcome, Outcome_Reason and verified value.

### Requirement 26: CLI restore

**User Story:** As a developer, I want to restore files from the terminal and see what happened to every file, so that I can recover without an agent and understand a partial restore.

#### Acceptance Criteria

1. WHEN `reliquary restore <event_id>` runs, THE CLI SHALL call the Restore_Engine and print, for every Restore_Entry, the path, the Outcome, the Outcome_Reason when the Outcome is not `restored_verified`, and the verified value.
2. WHEN `reliquary restore <event_id>` finishes, THE CLI SHALL print a summary line with the count of Restore_Entries for each of `restored_verified`, `restored_hash_mismatch`, `refused_exists`, `not_requested` and `failed`, and the statement that verification covers file bytes only.
3. WHERE the `--preview` option is given, THE CLI SHALL call the Restore_Engine preview, print the predicted Outcome and Outcome_Reason of every Restore_Entry, and perform no restore.
4. WHERE the `--overwrite` option is given, THE CLI SHALL pass the Overwrite_Flag to the Restore_Engine, and WHERE the `--replace-committed` option is given, THE CLI SHALL pass the Replace_Committed_Flag to the Restore_Engine, with or without `--preview`. Requirement 29.16 states what the CLI prints for the Head_Match.
5. WHEN paths follow the Event_Id, THE CLI SHALL restrict the restore to those paths.
6. IF any Restore_Entry has the Outcome `restored_hash_mismatch`, or the Outcome `failed` with an Outcome_Reason other than `not_captured`, THEN THE CLI SHALL exit with a non-zero code.
7. IF the Restore_Result has `recorded` set to false, THEN THE CLI SHALL print an error that the restore results were not recorded and exit with a non-zero code.
8. WHEN the Restore_Result has zero Restore_Entries and the note `nothing_to_restore`, THE CLI SHALL print "no files were at risk, nothing to restore" and exit with code 0.
9. THE CLI SHALL contain no restore logic of its own.

### Requirement 27: Prune

**User Story:** As a developer, I want to reclaim store space deliberately, so that old Graves do not grow without bound and nothing is deleted by accident.

#### Acceptance Criteria

1. WHEN `reliquary prune --older-than <days>` runs without `--confirm`, THE CLI SHALL print the Manifests and the count of Blobs that would be deleted, the bytes that would be freed, and delete nothing.
2. WHEN `reliquary prune --older-than <days> --confirm` runs, THE CLI SHALL delete the Manifests whose creation time is older than the given days and then delete each Blob that no remaining Manifest references as a Captured_File or a Displaced_Blob.
3. IF `reliquary prune` runs without `--older-than`, THEN THE CLI SHALL print an error, delete nothing and exit with a non-zero code.
4. WHEN `reliquary prune --confirm` finishes, THE CLI SHALL print the count of Manifests deleted, the count of Blobs deleted and the bytes freed.
5. THE Reliquary SHALL delete Manifests and Blobs only in the Prune operation.
6. IF a Manifest cannot be parsed during Prune, THEN THE CLI SHALL keep that Manifest and every Blob in the Store, and report the file path.

### Requirement 28: Runtime constraints

**User Story:** As a developer, I want Reliquary to install nothing and start fast, so that the Hook adds no friction.

#### Acceptance Criteria

1. THE Reliquary SHALL run on Python 3.11 or later using only the Python standard library for the Hook, the Detector, the Store, the Manifest code, the Restore_Engine, the MCP_Server and the CLI.
2. WHERE the environment variable `RELIQUARY_HOME` is set, THE Reliquary SHALL use its value as the Store_Root and leave the home directory `~/.reliquary` untouched.
3. THE Reliquary SHALL describe protection only for the Pattern_Ids that have a passing automated test.
4. THE Reliquary SHALL state that the Hook_Input shape was observed on kiro-cli 3.8.0 (V3) on Linux only, and SHALL make no claim for any other version or platform.


### Requirement 29: Opt-in replacement of files that are identical to HEAD

**User Story:** As a developer whose agent ran `git reset --hard` or `git checkout`, I want the captured edits restored over files that now hold only committed content, so that recovery works without a general overwrite.

Background: in 5 of 5 real `git reset --hard` trials in `eval/RESULTS.md` the Hook captured all 3 modified tracked files with Status `PROTECTED`, but the command left each file in place with its committed bytes, so the default restore refused every file as `target_exists`. The default no-overwrite behavior of Requirement 16 stays unchanged. Tested on kiro-cli 3.8.0 (V3) on Linux only.

#### Acceptance Criteria

1. THE Restore_Engine SHALL accept the Replace_Committed_Flag on preview and on restore, with the default false, and WHILE the flag is false THE Restore_Engine SHALL behave exactly as Requirements 15 to 20 describe.
2. WHERE the Replace_Committed_Flag is set and the target path is an existing regular file whose current bytes are byte-identical to the blob that git HEAD of the Workspace holds for the same Workspace-relative path, THE Restore_Engine SHALL replace the file by the same steps as Requirement 17: copy the existing file into the Store as a Displaced_Blob, record its digest, and replace the file only after the restored bytes have passed the verification of Requirement 19.
3. WHERE the Replace_Committed_Flag is set and the target path is an existing regular file whose current bytes differ from the HEAD blob, THE Restore_Engine SHALL leave the file unchanged and record the Outcome `refused_exists` with the Outcome_Reason `target_exists`.
4. WHERE the Replace_Committed_Flag is set and git HEAD holds no regular file blob at the path, because the path is absent from HEAD or names a directory, a symbolic link or a submodule there, THE Restore_Engine SHALL leave the target unchanged and record the Outcome `refused_exists` with the Outcome_Reason `not_in_head`.
5. IF the Replace_Committed_Flag is set and git cannot answer, because the Workspace is not a git work tree, HEAD does not exist, git is not installed, a git call times out or a git call exits with an error, THEN THE Restore_Engine SHALL leave the target unchanged and record the Outcome `refused_exists` with the Outcome_Reason `head_unavailable`.
6. WHERE the Replace_Committed_Flag is set and the target path is a symbolic link, a directory or another non-regular path, THE Restore_Engine SHALL refuse it with the Outcome_Reason of Requirement 16 for that target type, and SHALL NOT query git for it.
7. THE Restore_Engine SHALL determine the Head_Match only with read-only git queries that run with the recorded Workspace as the working directory, name the path relative to the Workspace, run without a shell, are bounded by a timeout, take no repository lock, and write no index, work tree, reference or object. THE Restore_Engine SHALL NOT read any path outside the Workspace for this purpose.
8. THE Replace_Committed_Flag SHALL NOT enable a general overwrite. WHERE both the Overwrite_Flag and the Replace_Committed_Flag are set, THE Restore_Engine SHALL replace an existing regular file that is identical to HEAD under either flag, and SHALL replace an existing regular file that differs from HEAD only because the Overwrite_Flag is set.
9. WHEN a preview is requested, THE Restore_Engine SHALL report `current_file_matches_head` for every selected file whose target is an existing regular file, true or false when git answered and null otherwise, whether or not the Replace_Committed_Flag is set, and SHALL report null for every other file. The value describes the file currently on disk and not the captured copy.
10. WHEN a preview is requested with the Replace_Committed_Flag and a file has `current_file_matches_head` true, THE Restore_Engine SHALL include in the Restore_Result the plain-words note "The file on disk now is identical to the last commit. The captured copy holds your uncommitted version. Restoring with replace_committed swaps them, and the committed version stays in git." and the list of the paths it applies to. The note holds no file contents. The preview SHALL write nothing, as Requirement 15.7 states.
11. WHEN a restore is requested without the Replace_Committed_Flag, THE Restore_Engine SHALL run no git command.
12. WHEN a restore replaces an existing file under the Replace_Committed_Flag, THE Restore_Engine SHALL record `current_file_matches_head` true and `replace_committed_used` true in the Restore_Entry, and SHALL set `replace_committed_used` to null for every entry that was not replaced under the flag. THE Restore_Engine SHALL record the Replace_Committed_Flag value in the Restore_Record.
13. IF the bytes captured as the Displaced_Blob differ from the HEAD blob that was matched, because the file changed after the check, and the Overwrite_Flag is not set, THEN THE Restore_Engine SHALL leave the file unchanged and record the Outcome `refused_exists` with the Outcome_Reason `target_exists` and `current_file_matches_head` false.
14. THE Manifest parser SHALL accept Restore_Entries and Restore_Records that lack the fields of this requirement, with the `schema_version` staying 1, SHALL accept a Restore_Entry that holds only the deprecated `matches_head` and read it as `current_file_matches_head`, SHALL prefer `current_file_matches_head` when both are present, and SHALL reject an Outcome_Reason outside the closed set of the Glossary as Requirement 12.8 states.
15. THE MCP_Server SHALL accept a boolean `replace_committed`, with the default false, in the input schemas of `restore` and `preview_restore` and pass it to the Restore_Engine, and THE tool descriptions SHALL tell an agent that the default refuses existing files, that after `git reset --hard` or `git checkout` the files exist with committed content, that `preview_restore` with `replace_committed` true shows which files match HEAD through `current_file_matches_head`, that `current_file_matches_head` describes the file currently on disk and not the captured copy, which holds the uncommitted version, that `matches_head` is a deprecated alias of it, that only files byte-identical to the last commit are replaced, that the current bytes are saved first, that everything else is still refused, and that verification covers file bytes only.
16. WHERE the `--replace-committed` option is given, THE CLI SHALL print for each Restore_Entry the `current_file_matches_head` value when it is not null and the plain-words note of criterion 10 for each file it applies to, with the exit code rules of Requirement 26 unchanged.
17. THE Reliquary SHALL put the Head_Match and the replacement logic only in the Restore_Engine, and the MCP_Server and the CLI SHALL contain none.
18. THE Restore_Engine SHALL write the deprecated alias `matches_head` next to `current_file_matches_head`, with the same value, in every Restore_Entry it returns, in `RestoreResult.to_dict()` and in the Manifest JSON, so that the MCP_Server results and the CLI `show --json` output carry both keys for one version. THE Manifest parser SHALL read either key, so a Manifest written with both keys parses back to an equivalent Manifest (Requirement 12.6). The alias is deprecated and will be removed in the next version.
