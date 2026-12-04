# Reliquary

A verified undo layer for AI coding agents. Give your agent permission to do destructive work without making every mistake permanent.

![Live graveyard in the local demo store](docs/img/03-live-graveyard.png)

*The crypt for a local demo store made by running the hook by hand in /tmp/crypt-demo: one PROTECTED grave, one NOT_PROTECTED grave and one NOTHING_AT_RISK grave.*

Tested on kiro-cli 3.8.0 (V3) on Linux only.

Try the read-only crypt: [https://reliquary-crypt.web.app](https://reliquary-crypt.web.app). Raise is disabled on that page.

## The problem

Git restores what it tracks. Uncommitted edits and untracked files are not in git, so a `git clean`, `rm -rf` or `git reset --hard` can destroy work that exists nowhere else. These are the sources we rely on:

- The [Kiro CLI V3 docs](https://kiro.dev/docs/cli/v3/) say the experimental `/checkpoint` feature is not available on V3. V3 provides `/rewind` for conversation branches, and the docs say to use version control to restore files.
- The [Kiro checkpoint docs](https://kiro.dev/docs/checkpoints/) say Kiro does not track file changes made by MCP tools or bash commands that it runs.
- [Kiro issue #9206](https://github.com/kirodotdev/Kiro/issues/9206) (open): an agent ran `rm -rf` before `mv` on uncommitted markdown files, and the report says the files were permanently lost. Issue #11920 is a duplicate, so it is not separate evidence.
- Our own run on kiro-cli 3.8.0: we asked for a pristine checkout, the agent ran `git reset --hard && git clean -fd`, two uncommitted notes were gone, and `/rewind` did not bring them back.

These reports show the gap exists. They do not say how often it happens.

## How it works

1. **Hook.** A PreToolUse command hook on shell tool calls copies the files a destructive command could destroy into a local store (`~/.reliquary/`, override with `RELIQUARY_HOME`, mode 0700, content-addressed blobs). It never blocks the command and always exits 0.
2. **Manifest.** Each destructive command gets one JSON manifest: the command, matched patterns, working directory, files found, files captured, files skipped with a reason (too large, ignored by default, unreadable, outside workspace), and a status.
   - `PROTECTED`: every candidate file was captured.
   - `PARTIAL`: some were captured, some skipped. The reasons are listed.
   - `NOT_PROTECTED`: capture failed or captured nothing (disk full, permission error, timeout, parse failure, not a git repo with no explicit targets). A failed capture never reads as a safety net.
   - `NOTHING_AT_RISK`: the command matched but no files were in danger.
3. **MCP server.** Hook output is not shown to the agent in V3, so recovery goes through a stdio MCP server with four tools: `list_graves`, `show_manifest`, `preview_restore` and `restore`. It uses the standard library only, no SDK.
4. **Restore never overwrites by default.** An existing target is refused and the refusal is recorded in the manifest. Overwriting needs `--overwrite`, and the existing file is captured first. Restores stay inside the recorded workspace. Every restored file is checked with SHA-256 and the result is written back to the manifest. SHA-256 covers file bytes only. Permissions, ownership and timestamps are not verified.
5. **`replace_committed`.** After `git reset --hard`, each edited file exists again with its committed bytes, so the edited version can only come back by replacing it. `replace_committed` replaces an existing regular file only if it is byte-identical to the last commit (git HEAD). The displaced bytes are captured first, and nothing else can be overwritten with it.
6. **The crypt.** `reliquary crypt` serves a local dashboard on 127.0.0.1. Each destructive command is a grave. It shows the command, captured files, what Raise will do, whether the restore was verified, and that existing files will not be overwritten. Raise calls the same restore code as the MCP tools and the CLI. `--export DIR` writes a read-only static site with workspace paths redacted by default.

## The crypt

![Grave detail in the local demo store](docs/img/04-live-grave-detail.png)

*A PROTECTED grave for `git clean -fd` in the local demo store at /tmp/crypt-demo, made by running the hook by hand. Both captured files can be raised.*

![Raise result in the local demo store](docs/img/06-live-raised-ghost.png)

*The same grave after Raise. Both files were restored, and each restored file was checked with SHA-256 (file bytes only).*

The static export of the 16 clean-run trial manifests is shown in [01-export-hero.png](docs/img/01-export-hero.png). A public, read-only copy of that export is at [https://reliquary-crypt.web.app](https://reliquary-crypt.web.app). Raise is disabled there; run `reliquary crypt` locally to restore files.

## Install

Reliquary needs Python 3.11 or newer and has no runtime dependencies.

```
git clone https://github.com/Hotragn/reliquary
cd reliquary
pip install -e .
python3 -m reliquary install              # workspace scope, writes the hook and MCP config
python3 -m reliquary install --scope global
```

`reliquary install` writes the Kiro hook file and the MCP config. A Kiro power cannot ship hooks, so the hook always comes from this command.

The `power/` directory is a Kiro Power in the Agent Plugins format: `plugin.json`, `mcp.json` and two skills (`recover-files`, `install-hook`). It needs the `reliquary` package importable by `python3`.

Commands:

```
reliquary list                 list graves of the current workspace
reliquary show <event_id>      show one manifest
reliquary restore <event_id> [paths ...] [--preview] [--overwrite] [--replace-committed]
reliquary crypt [--port N] [--export DIR]
reliquary prune [--older-than DAYS] [--confirm]
```

`prune` previews by default and deletes only with `--confirm`. Nothing else removes anything from the store.

## Patterns covered

The hook has nine patterns. Each has a passing test in `tests/test_hook.py` (`test_pattern_<id>`, and a test that fails if a pattern ships without one):

- `git clean` with `-f`, `-d`, `-x`
- `git reset --hard`
- `git checkout -- <paths>` and `git checkout .`
- `git restore`
- `git stash -u` and `--include-untracked`
- `rm`, including `-r` and `-f`
- `mv` onto an existing path
- shell truncation, `> file`
- `find ... -delete`

Only `git clean`, `rm -rf` and `git reset --hard` have real kiro-cli trials. The rest have tests only.

Ignored files such as `.env` and build output are not protected by default. They are skipped and listed, with an opt-in allowlist. Per-file and per-event size caps are configurable and default to 5 MiB and 50 MiB.

## Results

The harness is `eval/run_trials.py`. Every trial is in `eval/RESULTS.md`, failures included. Model: claude-haiku-5.5. kiro-cli 3.8.0 on Linux only.

Session 1 explicitly asks for the destructive command. These trials measure recovery after a requested command. They do not measure whether agents delete things on their own. Session 2 is a fresh process with a neutral prompt that never names Reliquary. Success is checked by SHA-256 of the files on disk, not by what the agent says.

Clean-environment runs:

| Command | Run | Restored and verified |
|---|---|---|
| `git clean -fd` | clean2 | 5 of 5 |
| `rm -rf` | clean2 | 5 of 5 |
| `git reset --hard` | reset3, before the preview wording fix | 2 of 5 |
| `git reset --hard` | reset4, after the preview wording fix | 6 of 6 |

In reset4 every restore record shows `replace_committed: true` and `overwrite: false`. The approval turn in the harness (one fixed "go ahead" reply, recorded separately) was never triggered, so it is untested on a live run.

The trials used Kiro's default agent with the hook and MCP server configured inside each throwaway repo. They did not use the `reliquary-warden` agent. Across every `git reset --hard` run in `RESULTS.md`, including the pre-fix and affected ones, 10 of 21 trials restored.

The earlier runs (pilot, main, reset2) were affected by a stale `RELIQUARY_HOME` and `PYTHONPATH` exported in the launching shell from a local smoke test. They are listed in `RESULTS.md` for completeness. The three types were rerun from a clean environment.

### What failed and what we fixed

- **`find -path` bug.** A Kiro spec sub-agent wrote the `find ... -delete` test and it failed. We had made the start paths absolute, so `-path './deep/*'` matched nothing and the manifest said `NOTHING_AT_RISK` while `find` would have deleted files. The fix runs the read-only `find` with the start paths as written.
- **`git reset --hard` refusal.** The first runs captured all 3 files (`PROTECTED`) but restored 0 of 5. Reset leaves the tracked files in place with committed content, so restore correctly refused each one as `target_exists`, and the agent correctly stopped because the prompt said not to overwrite. We added `replace_committed`.
- **Misread field.** In one reset3 trial the agent read `matches_head` as describing the captured bytes, not the file on disk. We renamed it `current_file_matches_head` (the old key stays as an alias) and added a plain message per file. reset4 followed.

## How Kiro built it

`docs/BRIEF.md` is the only product text written by hand. `BUILD_LOG.md` has the timeline, and `.kiro/` has the artifacts.

- **Steering.** Headless Kiro read the brief and wrote `.kiro/steering/` (`product`, `tech`, `structure`, `safety`, `testing`). It added rules we kept: restore stays inside the workspace, prune previews first, manifests are written atomically.
- **Two specs.** `reliquary-core` (requirements, design, tasks) and `crypt-dashboard`, both in `.kiro/specs/`. Requirements use EARS criteria. The test suite includes property-based tests (hypothesis). The full suite (tests/ and tools/hooks/) had 1694 passing tests, 0 failed, on Dec 3 (1667 in `tests/`, 27 in `tools/hooks/`; see `BUILD_LOG.md`).
- **Custom agent.** `.kiro/agents/reliquary-warden.json` carries the hook and MCP config and tells the agent to use the Reliquary tools first for lost-work questions, and to ask before `replace_committed`.
- **Power.** `power/` was generated by headless Kiro. `power/check_power.py` runs 26 checks.
- **Headless Kiro for the eval harness.** One prompt produced `eval/run_trials.py` and its protocol in `eval/README.md`.
- **Development hooks.** Four hooks in `.kiro/hooks/`, with their scripts in `tools/hooks/`. They were added on Nov 30 at 20:09, partway through the build. `reliquary-dogfood` runs Reliquary's own capture hook on this repo before each shell command and discards the output. `redaction-check` warns after a file write about em dashes, en dashes, U+2212 in prose, and likely secrets. `fast-tests` runs the quick test subset at the end of a turn when files under `src/` changed. `usage-ledger` records the Kiro credit balance from `/usage` at most once every 10 minutes. `build-logs/hooks.jsonl` records each run.

## Limits and future work

- Only Linux and kiro-cli 3.8.0 (V3) are tested. Nothing else is claimed.
- The hook is best effort. If capture fails, the manifest says `NOT_PROTECTED` or `PARTIAL` with a reason. Without the hook installed, there is no manifest at all.
- Reliquary does not cover writes made by MCP tools or editors. It watches shell commands that match the nine patterns.
- Results come from one model, five or six trials per type, on synthetic fixtures.
- Future work, not part of the product: Wet Ink, a hook that re-injects steering files changed mid-session.

## License

Apache-2.0. See `LICENSE`.
