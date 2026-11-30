---
inclusion: always
---

# Product: Reliquary

A verified undo layer for AI coding agents. You can give your coding agent permission to do destructive work without making every mistake permanent. Source of truth: `docs/BRIEF.md`.

## Users

Developers who run Kiro CLI (V3) with an agent that can run shell commands in a git work tree, and who have uncommitted or untracked work that git cannot restore.

## How it works

1. A PreToolUse command hook on shell tool calls copies files a destructive command could destroy into a local store. It never blocks the command and always exits 0.
2. Each destructive command gets one manifest. The manifest is the core artifact.
3. A stdio MCP server lists, shows, previews and restores. Hook stdout is not shown to the agent in V3, so recovery goes through MCP.
4. A local dashboard ("the crypt") shows each destructive command as a grave. Its Raise action calls the same restore code as MCP.
5. A CLI: `install`, `list`, `show`, `restore`, `crypt`, `prune`.
6. Packaged as a Kiro Power (Agent Plugins format) plus the `install` command for the hook.

## Honest-claims rules

- Status must be truthful. Partial or failed capture is `PARTIAL` or `NOT_PROTECTED` with a reason (disk full, permission error, timeout, parse failure, not a git repo with no explicit targets). A failed capture must never look like a safety net, in the manifest, CLI, MCP output or UI.
- Every skipped file is listed with a reason: too large, ignored by default, unreadable, outside workspace.
- SHA-256 verifies file bytes only. Never claim permissions, ownership or timestamps are verified. `copy2` keeps mtime and mode on a best-effort basis.
- Claim protection only for patterns that have passing tests. Claim it in the demo only for patterns with real Kiro trials.
- Say it was tested on kiro-cli 3.8.0 (V3) only.
- Cite only sourced problem claims: Kiro V3 docs on `/checkpoint` and `/rewind`, Kiro checkpoint docs on MCP and bash changes, issue #9206 (#11920 is a duplicate, not extra evidence), and our own kiro-cli 3.8.0 run.
- Do not claim to protect ignored files (`.env`, build output) by default. They are skipped and listed, with an opt-in allowlist.

## Out of scope

Wet Ink (UserPromptSubmit steering re-injection) appears only under README "future work". Also out: team policy, central audit, other agents. Do not add them to the product, docs or video.
