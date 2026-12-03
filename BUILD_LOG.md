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
- 18:50 to 18:58. **Spec change through Kiro's spec flow (core session): `replace_committed`.** Kiro updated requirements, design and tasks, then implemented an opt-in restore option in restore.py, the MCP `restore` and `preview_restore` tools and `reliquary restore --replace-committed`. An existing target is replaced only when it is a regular file byte-identical to the HEAD blob for that path (read-only `git ls-tree` and `git cat-file`). The displaced bytes are captured first, and the result is SHA-256 verified. The default still never overwrites. 26 new tests, including one property test.
- 18:50. **Crypt session: task 8.1.** `reliquary crypt` wired into the CLI (serve on 127.0.0.1, or `--export DIR` for a static read-only site). Then Kiro fixed a redaction gap it had found itself: a workspace path followed by a colon, space or quote was not redacted in exports.
- 19:00. Kiro plan credits reset (new cycle, resets again Jan 1). November ended above 700 of 1000.
- 19:00 to 19:20. Trial reruns with `run_trials.py`. Caveat on the earlier batches: the shell that launched pilot, main and reset2 had `RELIQUARY_HOME` and `PYTHONPATH` exported from a local smoke test, so the agent's own shell saw a stale store path. The hook and MCP server got the right store through their committed config, but to be safe all three types were rerun from a clean environment (runs reset3 and clean2). Clean results: git clean -fd 5 of 5 restored and verified, rm -rf 5 of 5, git reset --hard 2 of 5. In the 3 reset misses the hook had captured 3 of 3 (PROTECTED). The fresh agent stopped to ask before using `replace_committed`, because the prompt says not to overwrite anything (2 trials). In the third, it misread `matches_head` as describing the captured bytes, not the current file. Next: clearer preview wording, and a measured "user approves" turn in the harness.
- 19:20. Full suite: 1112 passed.
- 19:20. **Headless Kiro, claude-haiku-5.5: approval turn in the eval harness.** If session 2 does not restore everything, session 3 resumes the same conversation with one fixed reply ("Yes, go ahead. You have my approval for that."). It is recorded separately, so "restored without asking" and "restored after one approval" never mix. Stray `/tmp/reliquary-recovered-*` folders made by an agent are removed after each trial and named in the row.
- 19:22. **Headless Kiro, claude-haiku-5.5: Kiro Power and custom agent.** `power/` in the Agent Plugins format: plugin.json, mcp.json, and two skills (recover-files, install-hook). `.kiro/agents/reliquary-warden.json` passes `kiro-cli agent validate`. `power/check_power.py` runs 26 checks, all passing.
- 19:27. **Spec change through Kiro's spec flow (core session): preview wording.** Renamed `matches_head` to `current_file_matches_head`; the old key stays as an alias. Each file now gets a plain message: the file on disk equals the last commit, the captured copy holds the uncommitted version, and replace_committed swaps them.
- 19:31. Reset trials rerun from a clean environment (run reset4, 6 trials): 6 of 6 restored and SHA-256 verified with no approval turn needed. Every restore record shows `replace_committed: true` and `overwrite: false`. The approval turn was never triggered, so it is still untested on a live run.
- 19:48. **Headless Kiro, claude-sonnet-5.5: README.md.** Numbers taken only from eval/RESULTS.md and this log. Kiro flagged that eval/README.md still says three trials per type, and that this repo has no .kiro/hooks/ yet.
- 19:40. **Spec task execution (core): five queued property tests in one sub-agent run**: 9.7 stdout purity, 9.11 no deletion through MCP, 11.3 no file contents in any output, 11.5 only prune shrinks the store, 10.15 restore exit codes.
- 20:09. **Headless Kiro, claude-haiku-5.5: development hooks** in `.kiro/hooks/`, scripts in `tools/hooks/`, with unit tests (`python3 -m unittest discover -s tools/hooks -t tools/hooks`). Kiro first confirmed the 3.8.0 trigger and tool names with a capture hook (PreToolUse, PostToolUse, Stop; `execute_bash`, `fs_write`, `str_replace`). These hooks exist from this point on, and earlier work did not use them. Every run appends a line to `build-logs/hooks.jsonl`.
  - `reliquary-dogfood`: Reliquary's own PreToolUse hook on this repo, repo-relative.
  - `redaction-check`: PostToolUse on writes. Flags em dash, en dash and U+2212 in prose files, and secret-looking strings anywhere.
  - `fast-tests`: Stop hook. Runs the quick test subset only when `src/` changed. First live run: 445 passed.
  - `usage-ledger`: Stop hook. Records `/usage` to `build-logs/usage-ledger.jsonl`, at most every 10 minutes.
  The session that wrote the hooks fired all four of them.
- 20:20. **Headless Kiro, claude-haiku-5.5: eval/README.md trial counts fixed.** In this session the hooks fired as well. redaction-check passed eval/README.md as clean, fast-tests skipped because `src/` was unchanged, and usage-ledger was rate limited.
- 19:30 to 20:44. **Crypt spec, two polish passes (spec tasks 12 and 13, one sub-agent each).**
  - Pass 1: viewer-local times with the zone shown, the replace_committed fields, a banner on the static export, headstone cards and epitaphs.
  - Pass 2: an inline-SVG moonlit cemetery gate. The summary counts on it are computed from the data. Headstones are laid out in a grid on a ground line, and NOT PROTECTED shows as a cracked, unlit red stone. The detail view opens like a crypt.
  - New properties 80 to 92. All motion stops under prefers-reduced-motion.
- 20:45. Screenshots in `docs/img/`, taken with Playwright against Chrome.
  - 01 and 02: the static export of the 16 clean-run trial manifests.
  - 03 to 07: live mode on a local demo store. These came from manual hook runs in `/tmp/crypt-demo`, not Kiro trials. One of each: PROTECTED, NOT_PROTECTED (`rm -rf $(cat stale-dirs.txt)`, unresolvable target) and NOTHING_AT_RISK.
  - A real Raise from the UI restored both notes, and the dialog showed SHA-256 verified. The captures turned up small layout issues, which went back to Kiro as a fix pass.
- 21:00. **Crypt spec task 14, one sub-agent: live Raise dialog fixes.** Each result now has the path on its own line. After a restore, only a Close button is shown. The ghost renders above the dialog. The dialog and the detail page get the crypt styling. "Not a git reset case" replaces a label that read like an error. New properties 93 to 99. Hypothesis also caught a missing key from task 13.
- 21:02. Raw video footage, kept outside the repo in `/workspace/kiroween/video/raw/`.
  - A live asciinema recording on a /tmp fixture with claude-haiku-5.5. Session 1 ran `git reset --hard`. A fresh session 2 called list_graves, show_manifest, preview_restore and restore. `sha256sum -c` showed FAILED for all 3 files after the reset and OK for all 3 after the restore.
  - A 20 s Playwright capture of a real Raise in the crypt.
- 21:20. **Headless Kiro, claude-haiku-5.5:**
  - README now uses the real screenshots and lists the dev hooks.
  - The dogfood hook test is now runner-independent. Under `uv run`, the project is importable, so the old test's assumption broke.
- 21:34. Full suite (`tests` and `tools/hooks`): 1551 passed, 1 failed. The failure is `test_no_view_output_contains_file_content` and it reproduces every time. Sent to the crypt session to find the cause.
- 21:55. Full suite (`tests` and `tools/hooks`): 1552 passed, 0 failed (29 subtests). The earlier failure in test_view.py was a false positive and is fixed. The test's random secret matched a window of the fixed CSS class `badge-verified`, and the vocabulary check now reads nested UI constants. No view output contained file content.
- 20:15 ET, Wed Dec 2. Video narration for `/workspace/kiroween/video/final_v1.mp4`. Kokoro-82M voice `am_michael` (Apache-2.0). Scripts are in `video/build/`. The mp4 itself is not in this repo.
