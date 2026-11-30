# Reliquary product brief (human-written input for Kiro)

Pitch: a verified undo layer for AI coding agents.
You can give your coding agent permission to do destructive work without making every mistake permanent.

## Problem (only claims we can source)
- Kiro CLI V3 docs: "The experimental /checkpoint feature is not available on V3; V3 provides /rewind for conversation branches. Use version control to restore files." (https://kiro.dev/docs/cli/v3/)
- Kiro checkpoint docs: Kiro does not track file changes made by MCP tools or bash commands that it runs.
- Kiro issue #9206 (open): an agent ran rm -rf before mv on uncommitted files; "Files were permanently lost". (#11920 is a duplicate of #9206, not separate evidence.)
- Our own run on kiro-cli 3.8.0: user asked for a pristine checkout, agent ran `git reset --hard && git clean -fd`, two uncommitted notes were gone, `/rewind` did not bring them back.
- Untracked files are invisible to git, so git cannot restore them.

## What Reliquary does
1. A Kiro PreToolUse command hook on shell tool calls. Before a destructive command runs, it copies the files that command could destroy into a local store. It never blocks the command and always exits 0.
2. A per-command manifest that is the product's core artifact. For each destructive command it records: the command, the matched pattern(s), the resolved working directory and git root, files found (candidates), files captured, files skipped (with reason: too large, ignored by default, unreadable, outside workspace), and a status. Restores append: files restored, files refused because the target exists, and SHA-256 verified true/false per file.
3. Status must be honest. If capture fails in whole or in part (disk full, permission error, timeout, parse failure, not a git repo and no explicit targets), the manifest status is NOT_PROTECTED or PARTIAL with the reason. A failed capture must never look like a safety net.
4. A stdio MCP server (no third-party deps) with tools: list graves for a workspace, show a manifest, preview a restore (what would be restored, what would be refused), restore (selected paths or all, into the original location by default). Restore never overwrites an existing file by default; overwriting needs an explicit flag and the old file is itself captured first. After copying, every restored file is SHA-256 checked against the manifest and the result is written back into the manifest.
5. A local web dashboard ("the crypt"): each destructive command is a grave. It must answer at a glance: which command, which files were captured, which are recoverable, what Raise will do, whether restore was verified, and that existing files will not be overwritten. Spooky Costume Contest styling that never hurts readability. NOT PROTECTED graves are unmistakable. Raise in the UI uses the same restore code as MCP.
6. CLI: `reliquary install` (writes the Kiro global or workspace hook file and MCP config), `reliquary list`, `reliquary show`, `reliquary restore`, `reliquary crypt` (serves the dashboard on localhost), `reliquary prune`.
7. Packaged as a Kiro Power (Agent Plugins format: plugin.json, mcp.json, skills/) plus the install command for the hook.

## Scope rules
- Python 3.11+, standard library only for hook, store, MCP server and CLI (fast cold start, nothing to install). Tests may use pytest and hypothesis.
- Destructive patterns covered and tested: `git clean` (-f, -d, -x), `git reset --hard`, `git checkout -- <paths>` / `git checkout .`, `git restore`, `git stash -u/--include-untracked`, `rm` (incl. -r/-f), `mv` onto an existing path, shell truncation `> file`, `find ... -delete`. Claims in docs only for patterns with passing tests and, for the demo, real Kiro trials.
- What gets captured: untracked and modified files in the git work tree (respecting .gitignore by default), plus explicit rm/mv/truncate targets. Ignored files (for example .env, build output) are skipped by default and listed as skipped, with an opt-in allowlist. Size caps (per file and per event) are configurable; anything skipped is listed with its reason.
- SHA-256 verifies file bytes only. Do not claim permissions, ownership or timestamps are verified (copy2 keeps mtime and mode best effort, not verified).
- Store: `~/.reliquary/` (override with RELIQUARY_HOME), directory mode 0700, content-addressed blobs, one JSON manifest per event.
- Hook must finish fast (target under 300 ms on a small repo) and must never raise; on any internal error it writes a NOT_PROTECTED manifest and exits 0.
- Tested on kiro-cli 3.8.0 (V3) only. Say so.
- Hook stdout is not shown to the agent in V3 PreToolUse, so recovery goes through the MCP server.

## Out of scope (README "future work" only)
- Wet Ink: a UserPromptSubmit hook that re-injects steering files edited on disk mid-session. In our runs a mid-session rule change was ignored in 2 of 3 runs without it and 0 of 3 with it (kiro-cli 3.8.0, Haiku). Not part of the product or video.
- Team policy, central audit, other agents.
