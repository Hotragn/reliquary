---
inclusion: always
---

# Tech

## Runtime

- Python 3.11+, standard library only for the hook, store, manifest, restore, MCP server, CLI and dashboard. No third-party runtime dependencies. Nothing to install, fast cold start.
- Do not import heavy modules at hook import time. Lazy-import anything not needed on the hot path.
- Target platform tested: kiro-cli 3.8.0 (V3) on Linux. Do not claim others.

## Tests and tooling

- pytest and hypothesis, as dev-only dependencies (`pyproject.toml` optional group `dev`).
- Tests never touch the real `~/.reliquary`. Set `RELIQUARY_HOME` to a tmp path.

## Hook rules

- Finish in under 300 ms on a small repo. Enforce with a time budget inside the hook, and a timeout-bounded git subprocess.
- Never raise. Wrap the whole entry point. On any internal error, write a `NOT_PROTECTED` manifest with the reason and exit 0.
- Never block the command: always exit 0, never emit a deny decision.
- Never write file contents to stdout or stderr. Hook stdout is not shown to the agent in V3.
- Parse the hook JSON defensively. Malformed input yields a `NOT_PROTECTED` manifest, not a crash.
- If the manifest itself cannot be written, fall back to a minimal one-line record in the store root, and still exit 0.

## Store

- `~/.reliquary/`, override with `RELIQUARY_HOME`. Directory mode 0700.
- Content-addressed blobs (SHA-256), one JSON manifest per event.
- Write manifests atomically (temp file in the same directory, then `os.replace`).
- Size caps per file and per event are configurable. Skipped files are listed with a reason.

## MCP server

- Stdio, JSON-RPC 2.0, no SDK. Tools: list graves, show manifest, preview restore, restore.
- Restore code lives in `restore.py` and is shared by MCP, CLI and dashboard.
