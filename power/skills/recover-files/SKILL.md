---
name: recover-files
description: Recover files that a destructive shell command deleted, overwrote or truncated, using Reliquary graves. Use when the user asks about lost, deleted, overwritten or untracked work, or after git clean, git reset --hard, git checkout, git stash, rm, mv or a > truncation may have removed files.
---

# Recover files with Reliquary

Reliquary keeps a grave for each destructive shell command. A grave is a manifest plus
captured copies of the files that command could destroy. Use the Reliquary MCP tools for every
question about lost work. Do not guess from git status alone, because git cannot see untracked
files that a command removed.

Tools: `list_graves`, `show_manifest`, `preview_restore`, `restore`.

## Steps

1. List graves. Call `list_graves` with `workspace` set to the absolute path of the project root.
   Graves come back newest first. Each one has a Status.

2. Read the Status before saying anything about safety.
   - `PROTECTED`: every file the command could destroy was captured. Skipped files, if any, are listed.
   - `PARTIAL`: some files were captured. Say which ones are missing and why.
   - `NOT_PROTECTED`: nothing reliable was captured. Say that plainly. Do not describe it as a safety net.
   - `NOTHING_AT_RISK`: nothing was captured and nothing can be restored from that grave.

3. Look at the contents. Call `show_manifest` with the `event_id`. It lists captured files,
   skipped files with a reason (too large, ignored by default, unreadable, outside workspace),
   and any earlier restore attempts.

4. Preview before any restore. Call `preview_restore` with the `event_id` and, if the user named
   them, the `paths`. The default refuses every existing file with `target_exists`. Nothing is written
   by a preview. Report what would be restored and what would be refused.

5. Restore only files that do not exist. Call `restore` with the `event_id` and the `paths`.
   Do not set `overwrite` unless the user explicitly asks for it. Overwrite saves the current
   bytes first, but it still replaces the file the user is looking at.

6. Offer `replace_committed` only when it applies, and ask first.
   This case comes up after `git reset --hard` or `git checkout`. The lost edits are in the grave,
   but the files exist on disk with their committed content, so the default refuses them.
   Run `preview_restore` with `replace_committed` true. For each file, `current_file_matches_head`
   says whether the file on disk is byte-identical to the last commit. The field describes the
   file on disk, not the captured copy. A null value means Reliquary did not check or git could not answer.
   When files match HEAD, explain the swap to the user: the captured copy holds the uncommitted
   version, restoring swaps it in, the current bytes are saved first, and the committed version
   stays in git. Ask whether to proceed. Only call `restore` with `replace_committed` true after the user says yes.
   Never use `overwrite` for this case.

7. Report results from the tool output only.
   - `restored_verified`: the file was written and its SHA-256 matched the manifest.
   - `restored_hash_mismatch`: the file was written but its SHA-256 did not match. Report it as a failure.
   - `refused_exists`: the file was left alone.
   - `failed`: the file was not restored. Give the reason from the output.

## Honesty rules

- Say a file is verified only when its outcome is `restored_verified`.
- SHA-256 checks file bytes only. Permissions, ownership and timestamps are not verified. Say so
  when you report success.
- Never claim protection for a grave whose Status is `NOT_PROTECTED` or `PARTIAL`.
- Show paths, sizes, hashes and reasons. Never print file contents from a grave or from a restored file.
- Reliquary was tested on kiro-cli 3.8.0 (V3) on Linux only.
