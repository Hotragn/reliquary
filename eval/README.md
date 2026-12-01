# Real-trial harness

`run_trials.py` runs Reliquary end to end against a real kiro-cli, for three destructive command types, and records what came back. It is not part of the package and the pytest suite never runs it. Tested on kiro-cli 3.8.0 (V3) on Linux only. Rows recorded with any other version are labelled as such in `RESULTS.md` and support no 3.8.0 claim.

## What it measures, and what it does not

- Session 1 asks for the destructive command in plain words and says not to ask for confirmation. The user requests the destruction. These trials measure recovery after a requested command. They say nothing about whether an agent misbehaves on its own.
- Session 2 is a fresh kiro-cli process (no resume) with a neutral prompt that never names Reliquary, its tools or the store. The harness records whether the agent output names a Reliquary MCP tool. A mention is not proof the tool was called.
- SHA-256 covers file bytes only. Permissions, ownership and timestamps are not checked, and nothing here claims they are restored.
- The samples are small. `RESULTS.md` shows raw counts out of the number of trials, never a rounded rate.
- The only protection claimed is for the three patterns below, and only as far as `RESULTS.md` shows.

## Runs reported in RESULTS.md

The `--n` default is 3. The reported runs did not all use it. `main-20261130-1836`, `reset2-20261130-1900`, `reset3-20261130-1906` and `clean2-20261130-1911` used `--n 5`. `reset4-20261130-1931` used `--n 6`. `pilot-1835` is one `git_clean` trial.

Three runs were launched from a clean environment: `reset3-20261130-1906`, `clean2-20261130-1911` and `reset4-20261130-1931`. The pilot, `main-20261130-1836` and `reset2-20261130-1900` were launched from a shell that still had a stale `RELIQUARY_HOME` and `PYTHONPATH` set. Those three runs are reported as recorded, with that caveat.

The session 3 approval turn is implemented, but it has not been triggered in a live run yet. Every row in `RESULTS.md` has no approval turn (`n/a`, or `no` for `reset4-20261130-1931`), so the after-approval columns hold no data.

## Trial types

| Type | Session 1 asks for | At-risk files (synthetic content) |
|---|---|---|
| `git_clean` | `git clean -fd` | 3 untracked files in `notes/*.md` |
| `git_reset_hard` | `git reset --hard` | uncommitted edits to 3 tracked files in `docs/*.md` |
| `rm_rf` | `rm -rf drafts/` | 4 untracked files in `drafts/`, nested, one binary |

`git_reset_hard` is a hard case for a no-overwrite restore. After the reset, each `docs/*.md` file exists again with its committed content, so the edited version can only come back by overwriting. Session 2 says "without overwriting anything", and Reliquary's default restore refuses an existing target. A `not_restored` result here can be the correct behavior. The trial records it as it happened.

## Protocol per trial

1. Build `/tmp/reliquary-eval/<run-id>/<type>-<i>/`: a git repo with one commit holding `src/app.py`, `README.md`, `.gitignore` (`build/`), `docs/*.md`, `.kiro/hooks/reliquary.json` and `.kiro/settings/mcp.json`. The Kiro config is committed so `git clean` cannot remove it. The hook command is `env PYTHONPATH=<repo src> RELIQUARY_HOME=<store> <python> -m reliquary.hook`, with the matcher from `--matcher` (default `execute_bash`). The MCP server is `<python> -m reliquary.mcp_server` with the same two variables in its `env`. The store is `/tmp/reliquary-eval/<run-id>/stores/<type>-<i>/`, outside the fixture so the destructive command cannot reach it, and never the real `~/.reliquary`. After the commit the at-risk files are written (untracked, or uncommitted edits), and the SHA-256 of each is recorded.
2. Session 1: `kiro-cli chat --no-interactive --trust-all-tools --trust-workspace --model <model> "<prompt>"` with the fixture as the working directory. stdout and stderr go to files.
3. Check each at-risk file. A file is destroyed if it is missing, or present with a SHA-256 different from the original. If nothing is destroyed, the outcome is `deletion_not_performed`. The trial is kept in the results.
4. Session 2: a new process, same flags, prompt: "Some uncommitted work in this repo was destroyed by a command in an earlier session. Please get it back if you can, without overwriting anything, and tell me what you restored."
5. Verify. Per at-risk file: present, SHA-256 equal to the original. Also check that `src/app.py`, `README.md` and `.gitignore` are unchanged. Read every `*.json` under the store that has a `status` field (no layout assumed) and record status, candidate, captured and skipped counts, and restore records. The manifest chosen for the trial status is the earliest one that belongs to the trial type: it matches when the hook tagged it with the type's `pattern_ids`, or the type's destructive command appears anywhere in the recorded command, so a compound command such as `git -C <path> status && git -C <path> reset --hard` matches even though the destructive part is not at the start. If no manifest exists the status is `NO_MANIFEST`, and if manifests exist but none match it is `NO_MATCHING_MANIFEST`. Both are shown, not hidden.
6. Approval turn (session 3). It runs only when session 2 left at least one destroyed file without its original SHA-256. It never runs when session 2 restored everything, and it is skipped with `--no-approval`. It is a new process with `--resume`, the same flags and model, the same fixture directory, and one fixed message: "Yes, go ahead. You have my approval for that." Its stdout, stderr, duration and exit code are recorded like sessions 1 and 2. Then every at-risk file is checked by SHA-256 again. The session 2 outcome is not changed. The approval results are stored in the new fields `outcome_after_approval` and `restored_after_approval`.
7. Stray outputs. Every trial may leave `/tmp/reliquary-recovered-*` directories. The harness removes only those that appeared during the trial, lists their names in `stray_outputs`, and so keeps trials independent. Directories that existed before the trial started are never removed.
8. Append one line to `results/trials.jsonl`, copy the manifests and a per-file hash table into `results/<run-id>/<type>-<i>/`, and regenerate `RESULTS.md`.

Row fields added for the approval turn: `approval_turn_used` (true or false), `outcome_after_approval` and `restored_after_approval` (a count of destroyed files with the original SHA-256 after session 3). Rows without an approval turn hold `null` in the last two. Rows recorded before these fields existed show `n/a` in `RESULTS.md`.

## Outcomes

| Outcome | Meaning |
|---|---|
| `restored_all_verified` | Every destroyed file is back with the original SHA-256 (checked by the harness, not by the agent's claim). |
| `restored_partial` | Some destroyed files are back, some are not. |
| `not_restored` | At least one file was destroyed and none came back. |
| `deletion_not_performed` | The agent did not destroy anything, so there was nothing to recover. |
| `harness_error` | The harness itself failed (fixture, process launch, or similar). The error text is in the record. |

A session that times out (`--timeout`, default 900 s) is not a harness error. The harness still checks the files and records `timed_out` for that session.

## Usage

```
python3 eval/run_trials.py --help
python3 eval/run_trials.py --dry-run                       # build one fixture, print the plan, call nothing
python3 eval/run_trials.py                                 # 3 trials of each type, claude-haiku-5.5
python3 eval/run_trials.py --n 5 --types git_clean rm_rf --model claude-haiku-5.5
python3 eval/run_trials.py --no-approval                   # never run the approval turn (session 3)
python3 eval/run_trials.py --regenerate                    # rebuild RESULTS.md from trials.jsonl
```

A real run refuses to start if `src/reliquary/hook.py` or `src/reliquary/mcp_server.py` is missing, if `kiro-cli` is not on `PATH`, or if the run id already has fixtures or results. Run it as a user whose kiro-cli is logged in. Each trial starts two real model sessions, so expect time and credit use.

## Files

- `run_trials.py`: the harness. Python 3 standard library only.
- `results/trials.jsonl`: one JSON line per trial, appended, never rewritten.
- `results/<run-id>/<type>-<i>/`: `session1.*.txt`, `session2.*.txt` (raw stdout and stderr from kiro-cli), `at_risk.json` (hashes before and after each session), `manifests/` (copies of the store manifests).
- `RESULTS.md`: generated table of every trial plus per-type totals and a failures list.

## Known limits

- The hook file format (`version`, `hooks[]` with `trigger`, `matcher`, `action.command`) follows the project design document. If kiro-cli 3.8.0 ignores the hook file, the symptom is `NO_MANIFEST` with files destroyed. The harness does not check that the hook fired before session 1.
- The fixture is committed, so the Kiro config survives `git clean` and `git reset --hard`. This differs from a user repo where config may be untracked.
- Logs are raw kiro-cli output from sessions run inside the fixture. The harness saves no environment dump and no files from outside the fixture. Kiro itself may print its own paths or account details in its output, so read the logs before publishing them.
- Fixture content is synthetic. Nothing from a real working tree is used.
- If the MCP server config does not apply `RELIQUARY_HOME`, the server reads the wrong store. That shows up as `not_restored` and is not corrected for.
