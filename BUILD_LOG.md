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
- 18:25. Credit check. `/usage` showed 671.93 of 1000 plan credits used (resets Dec 1). Spec task execution with one sub-agent per optional property test was the big spender (core session 375.55, crypt session 278.35 at that point). Both sessions were told to run only required tasks and to group related tasks per sub-agent. The paused optional property tests stay queued in `tasks.md`.
- 18:26. **Spec task execution caught a real bug.** Kiro's task 6.14 sub-agent wrote the `find ... -delete` pattern test and it failed: `_resolve_find` made the start paths absolute, so `-path './deep/*'` matched nothing and the manifest said NOTHING_AT_RISK while find would delete files. Kiro stopped and asked. We picked its option 1 (run the read-only find with the start paths as written, in the same directory). 
- 18:35. MCP server (`mcp_server.py`, spec tasks 9.x) landed. Pilot trial, then the first real batch with `eval/run_trials.py --n 5` (claude-haiku-5.5, kiro-cli 3.8.0). Results in `eval/RESULTS.md`, all trials listed: git clean -fd 5 of 5 restored and SHA-256 verified (plus the pilot, 6 of 6), rm -rf 5 of 5, git reset --hard 0 of 5. In every reset trial the hook captured all 3 files (PROTECTED), but `git reset --hard` leaves the tracked files in place with their committed bytes, so restore refused all of them as `target_exists`, and the fresh agent correctly stopped because the prompt says not to overwrite. Trial 2 also shows NO_MATCHING_MANIFEST, a harness matching miss (the command started with `git -C <path> status && ...`); its manifest was PROTECTED with 3 of 3 captured.
- 18:45. The "3 snapshotted, 2 restored" gap from the pre-build spike (val/REPRO_R3 run X4) is explained: the hook captured `notes/customer-interviews.md`, `notes/design-decisions.md` and `scratch/run.log`. The user asked only for `notes/`, so the agent restored the two notes and left `scratch/run.log` in the store. The new manifest records that case per file as `not_requested`.
- 18:44. **Headless Kiro session (log build-logs/*-harness-matchfix.log): eval harness fix.** Manifest matching now uses the manifest's pattern_ids, so a compound command such as `git -C <path> status && git reset --hard` matches. `--regenerate` re-derives the status from saved manifests; trials.jsonl unchanged. git reset --hard is now PROTECTED 5 of 5, restored still 0 of 5.
