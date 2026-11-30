# Build log

How Reliquary was built, and which Kiro feature did what. Times are America/Detroit (ET). Kiro CLI 3.8.0 (V3) unless noted. Raw Kiro session logs are in `build-logs/`.

## Mon Nov 30 2026

- 16:30. Human input: wrote `docs/BRIEF.md` (problem, scope, honest-claims rules, out of scope). This is the only product text written by hand before Kiro started.
- 16:32. **Steering, Kiro CLI headless, claude-sonnet-5.5.** Kiro read the brief and wrote `.kiro/steering/` `product.md`, `tech.md`, `structure.md`, `safety.md` (all `inclusion: always`) and `testing.md` (`fileMatch` on `tests/**`). It added rules of its own that we kept: restore stays inside the workspace, prune previews first, atomic manifest writes. Log: `build-logs/20261130-1632-steering.log`.
- 16:36. **Spec mode, `/spec new reliquary-core`, Requirements-first feature spec, claude-sonnet-5.5.** Kiro's spec subagent wrote `requirements.md` (EARS acceptance criteria, about 400 lines). Review feedback sent back through the spec flow:
  - zero-candidate events get their own `NOTHING_AT_RISK` status, not `PROTECTED`
  - the real hook stdin shape on 3.8.0 (`execute_bash`, `tool_input.command`, leading `cd <dir> &&`)
  - per-file restore outcomes (`restored_verified`, `restored_hash_mismatch`, `refused_exists`, `not_requested`, `failed`)
- 16:45. **Spec design phase.** Kiro wrote `design.md`.
- 17:03. **Spec task execution, reliquary-core, required and optional tasks, claude-sonnet-5.5.** Spec creation for reliquary-core used 38.33 credits over 29 min (TUI counter). Kiro's spec orchestrator dispatches one `spec-task-execution` subagent per task and marks progress in `tasks.md` and `tasks.meta.json`.
- 17:05. **Second Kiro session, `/spec new crypt-dashboard`, Quick Spec.** Kiro asked three design questions, and we picked:
  - Raise never overwrites in the UI.
  - Raise needs a per-run token plus a Host/Origin check on a 127.0.0.1 bind.
  - Static export redacts the workspace path prefix by default.
  The spec cost 23.03 credits (16m 49s).
- 17:25. Crypt tasks 1 to 7 started in the second session, in parallel with core. They are told not to touch core modules or `cli.py`. Task 8 (CLI wiring) waits for core.
- 17:22. **Third Kiro session, headless, claude-sonnet-5.5: eval harness.** One prompt (log `build-logs/*-eval-harness.log`) produced:
  - `eval/run_trials.py`, which builds a throwaway fixture repo per trial with the Reliquary hook and MCP config committed.
  - Session 1 asks for the destructive command, then the harness checks the deletion. Session 2 is a fresh process with a neutral "get it back" prompt.
  - The harness checks sha256 and reads the manifests, writes `eval/results/trials.jsonl` and regenerates `eval/RESULTS.md`.
  - Kiro also wrote `eval/README.md` with the honest protocol. `--dry-run` checked by hand.
