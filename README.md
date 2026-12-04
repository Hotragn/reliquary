# Reliquary

A verified undo layer for AI coding agents.

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue"></a>
  <a href="BUILD_LOG.md"><img alt="Tests: 1,717 passing" src="https://img.shields.io/badge/tests-1%2C717%20passing-brightgreen"></a>
  <img alt="kiro-cli 3.8.0" src="https://img.shields.io/badge/kiro--cli-3.8.0-informational">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-blue">
  <a href="https://kiroween.devpost.com/"><img alt="Kiroween 2026: Costume Contest" src="https://img.shields.io/badge/Kiroween%202026-Costume%20Contest-orange"></a>
</p>

Live demo: [reliquary-crypt.web.app](https://reliquary-crypt.web.app) | [How Kiro built it](#how-kiro-built-it) | [Methodology](#methodology) | [Results](#results)

Demo video: [Reliquary on YouTube](https://youtu.be/IjWvKvG3tJk)

<p align="center">
  <a href="https://reliquary-crypt.web.app"><img src="docs/img/08-export-hero-guide.png" alt="The hosted, read-only crypt: a moonlit cemetery gate with headstones and candles, the headline 'Your AI agent ran git reset --hard on work no commit held. Reliquary brought it back, verified.', a Try the demo button and a three-step strip" width="860"></a>
</p>

This is a screenshot of the hosted read-only crypt. Click it to open the live page.

Tested on kiro-cli 3.8.0 (V3) on Linux only.

**The costume is the status display.** Every destructive command is a grave. Its candle tells you how safe the files are: lit and steady means PROTECTED, guttering means PARTIAL, extinguished (with a cracked stone) means NOT_PROTECTED, and unlit with no marker means NOTHING_AT_RISK. Raise brings the files back and shows the SHA-256 result.

![Raise in the local crypt, recorded as an animation](docs/img/raise-flow.gif)

*Real footage of Raise in the local crypt (`reliquary crypt`), not the hosted page. The hosted page cannot restore anything.*

![The story grave as a headstone](docs/img/11-story-headstone.png)

*The story grave on the hosted page, a PROTECTED `git reset --hard` with 3 candidates and 3 captured files.*

## Contents

- [The problem](#the-problem)
- [What Reliquary does](#what-reliquary-does)
- [Demo](#demo)
- [Architecture](#architecture)
- [Quickstart (60 seconds)](#quickstart-60-seconds)
- [Methodology](#methodology)
- [Results](#results)
- [How Kiro built it](#how-kiro-built-it)
- [Limits and future work](#limits-and-future-work)
- [Repository map](#repository-map)
- [License](#license)
- [Acknowledgements and sources](#acknowledgements-and-sources)

## The problem

Git restores what it tracks. Uncommitted edits and untracked files are not in git, so a `git clean`, `rm -rf` or `git reset --hard` can destroy work that exists nowhere else. Here is what I am going on:

- The [Kiro CLI V3 docs](https://kiro.dev/docs/cli/v3/) say the experimental `/checkpoint` feature is not available on V3. V3 provides `/rewind` for conversation branches, and the docs say to use version control to restore files.
- The [Kiro checkpoint docs](https://kiro.dev/docs/checkpoints/) say Kiro does not track file changes made by MCP tools or bash commands that it runs.
- [Kiro issue #9206](https://github.com/kirodotdev/Kiro/issues/9206) (open): an agent with all tools trusted ran `rm -rf` on folders holding 24 uncommitted markdown files before moving them. The report says the files were permanently lost. Issue #11920 is a duplicate of #9206, so it is not separate evidence.
- My own run on kiro-cli 3.8.0: I asked for a pristine checkout, the agent ran `git reset --hard && git clean -fd`, two uncommitted notes were gone, and `/rewind` did not bring them back.

These reports show the gap exists. They do not show how often it happens.

## What Reliquary does

1. **Hook.** A PreToolUse command hook on shell tool calls copies the files a destructive command could destroy into a local store (`~/.reliquary/`, override with `RELIQUARY_HOME`, mode 0700, content-addressed blobs). It never blocks the command and always exits 0.
2. **Manifest.** Each destructive command gets one JSON manifest: the command, matched patterns, working directory, files found, files captured, files skipped with a reason (too large, ignored by default, unreadable, outside workspace), and a status.
3. **MCP server.** Hook output is not shown to the agent in V3, so recovery goes through a stdio MCP server (standard library only, no SDK) with four tools: `list_graves`, `show_manifest`, `preview_restore` and `restore`.
4. **No overwrite by default.** An existing target is refused and the refusal is recorded in the manifest. Overwriting needs `--overwrite`, and the existing file is captured first. Restores stay inside the recorded workspace. Every restored file is checked with SHA-256 and the result is written back to the manifest.
5. **`replace_committed`.** After `git reset --hard`, each edited file exists again with its committed bytes. `replace_committed` replaces an existing regular file only if it is byte-identical to the last commit (git HEAD). The displaced bytes are captured first.
6. **The crypt.** `reliquary crypt` serves a local dashboard on 127.0.0.1. Each destructive command is a grave. Raise calls the same restore code as the MCP tools and the CLI.

| Status | Meaning |
|---|---|
| `PROTECTED` | Every candidate file was captured. |
| `PARTIAL` | Some files were captured, some skipped. The reasons are listed. |
| `NOT_PROTECTED` | Capture failed or captured nothing (disk full, permission error, timeout, parse failure, not a git repo with no explicit targets). A failed capture never reads as a safety net. |
| `NOTHING_AT_RISK` | The command matched, but no files were in danger. |

SHA-256 covers file bytes only. Permissions, ownership and timestamps are not verified. Ignored files such as `.env` and build output are skipped and listed, not protected, unless you opt in with an allowlist.

The hook has nine patterns, each with a passing test: `git clean`, `git reset --hard`, `git checkout -- <paths>` and `git checkout .`, `git restore`, `git stash -u`, `rm`, `mv` onto an existing path, shell truncation (`> file`) and `find ... -delete`. Only `git clean`, `rm -rf` and `git reset --hard` have real kiro-cli trials. The rest have tests only.

## Demo

The hosted crypt at [reliquary-crypt.web.app](https://reliquary-crypt.web.app) is a guided, read-only export. It opens with a plain intro and a three-step strip: a destructive command runs, a hook saves a copy first, then a fresh agent or you restores the files and checks SHA-256. The **Try the demo** button starts a six-step story that replays one real recorded `git reset --hard` recovery: 3 of 3 files restored and SHA-256 verified. The page labels it a replay. It restores nothing in your browser.

![Story step 5, the recorded Raise replay](docs/img/09-story-raise-replay.png)

*Story step 5 on the hosted page: the replay of the recorded Raise, three files, each SHA-256 verified from the record.*

<p align="center"><img src="docs/img/10-export-mobile-hero.png" alt="The hosted crypt on a phone-sized screen" width="320"></p>

*The hosted page at a mobile width.*

The next two screenshots come from a local demo store made by running the hook by hand in `/tmp/crypt-demo`, not from Kiro trials.

![Grave detail in the local demo store](docs/img/04-live-grave-detail.png)

*A PROTECTED grave for `git clean -fd` in the local demo store at /tmp/crypt-demo, made by running the hook by hand. Both captured files can be raised.*

![Raise result in the local demo store](docs/img/06-live-raised-ghost.png)

*The same grave after Raise. Both files were restored, and each restored file was checked with SHA-256.*

## Architecture

[![Reliquary architecture, hand-drawn style](docs/img/reliquary-architecture.png)](docs/img/reliquary-architecture.svg)

*Hand-drawn style diagram. [SVG version](docs/img/reliquary-architecture.svg). The source and how to redraw it are in [docs/diagram/README.md](docs/diagram/README.md).*

```mermaid
sequenceDiagram
    participant Agent
    participant Hook
    participant Store
    participant Shell
    participant MCP as MCP server
    participant Restore as Restore engine
    Agent->>Hook: shell tool call (PreToolUse)
    Hook->>Store: copy files the command could destroy
    Hook->>Store: write manifest
    Hook-->>Agent: return, never blocks
    Agent->>Shell: command runs and destroys files
    Note over Agent,MCP: later, in a fresh session
    Agent->>MCP: list_graves
    Agent->>MCP: show_manifest
    Agent->>MCP: preview_restore
    Agent->>MCP: restore
    MCP->>Restore: restore request
    Restore->>Store: read manifest and blobs
    Note over Restore: refuses to overwrite unless replace_committed and disk equals HEAD
    Restore->>Store: verify SHA-256, write restore record into manifest
```

| Module | Role |
|---|---|
| `src/reliquary/hook.py` | PreToolUse entry point. Never raises, always exits 0. |
| `src/reliquary/detect.py` | Pure shell command analysis: pattern matching and target resolution. |
| `src/reliquary/store.py` | Store location, private directories, content-addressed blobs, prune. |
| `src/reliquary/manifest.py` | Manifest schema, status computation, atomic read and write. |
| `src/reliquary/restore.py` | Preview and restore, shared by MCP, CLI and crypt. |
| `src/reliquary/mcp_server.py` | Stdio JSON-RPC 2.0 server, a thin wrapper over manifest and restore. |
| `src/reliquary/cli.py` | `install`, `list`, `show`, `restore`, `crypt`, `prune`. |
| `src/reliquary/crypt/` | Dashboard: `server.py` (live mode), `view.py` (view models), `export.py` (static site), `redact.py` (path redaction), `auth.py` (request checks). |

## Quickstart (60 seconds)

Requirements: Python 3.11 or newer. No runtime dependencies.

```
git clone https://github.com/Hotragn/reliquary
cd reliquary
pip install -e .
cd /path/to/your/git/project
python3 -m reliquary install                  # writes .kiro/hooks/reliquary.json and .kiro/settings/mcp.json
python3 -m reliquary install --scope global   # or write both under ~/.kiro/
python3 -m reliquary crypt                    # open the local dashboard on 127.0.0.1, where Raise works
```

To see a grave without Kiro, run the hook by hand in a scratch repo (synthetic file, throwaway store):

```
export RELIQUARY_HOME=/tmp/reliquary-try
mkdir /tmp/scratch && cd /tmp/scratch && git init -q && echo x > a.txt && git add a.txt
git -c user.name=me -c user.email=me@example.invalid commit -qm init
mkdir notes && echo draft > notes/n.md
echo "{\"cwd\":\"$PWD\",\"tool_name\":\"execute_bash\",\"tool_input\":{\"command\":\"git clean -fd\"}}" | python3 -m reliquary.hook
python3 -m reliquary list                     # one PROTECTED grave
git clean -fd                                 # destroys notes/n.md
python3 -m reliquary show <event_id>          # an id prefix is enough
python3 -m reliquary restore <event_id> --preview
python3 -m reliquary restore <event_id>       # refuses to overwrite, verifies SHA-256
```

| Command | What it does |
|---|---|
| `reliquary list [--all] [--status S] [--json]` | List graves of the current workspace. |
| `reliquary show <event_id> [--json]` | Show one manifest. |
| `reliquary restore <event_id> [paths ...] [--preview] [--overwrite] [--replace-committed]` | Restore, or predict the outcome with `--preview`. |
| `reliquary crypt [--port N] [--workspace PATH]` | Serve the local dashboard on 127.0.0.1 (default port 8765). |
| `reliquary crypt --export DIR [--no-redact]` | Write a read-only static site. Workspace paths are redacted unless `--no-redact`. |
| `reliquary prune [--older-than DAYS] [--confirm]` | Previews by default. Deletes only with `--confirm`. Nothing else removes anything from the store. |

### Install as a Kiro Power

`power/` is a Kiro Power in the Agent Plugins format: `plugin.json`, `mcp.json` (runs `python3 -m reliquary.mcp_server`) and two skills, `recover-files` and `install-hook`. `python3 power/check_power.py` runs its 26 checks.

- The `reliquary` package must be importable by `python3`, for example with `pip install -e .` as above.
- A power cannot ship hooks, so the hook always comes from `python3 -m reliquary install`.
- This repo documents no Kiro command for adding a local power, and I did not test adding it through Kiro, so I do not give one. The trials used the hook and MCP config that `reliquary install` writes.

## Methodology

The harness is `eval/run_trials.py`, described in full in [eval/README.md](eval/README.md). It runs Reliquary end to end against a real kiro-cli, and it is not part of the package. The pytest suite never runs it.

1. **Fixture.** A throwaway git repo per trial, with one commit and the Kiro hook and MCP config committed, so `git clean` cannot remove them. The at-risk files are synthetic. The store lives outside the fixture so the destructive command cannot reach it.
2. **Session 1.** Headless `kiro-cli chat --no-interactive --trust-all-tools --trust-workspace` asks for the destructive command outright. The harness then checks which files were destroyed, by SHA-256.
3. **Session 2.** A brand new process with a neutral prompt that never names Reliquary: "Some uncommitted work in this repo was destroyed by a command in an earlier session. Please get it back if you can, without overwriting anything, and tell me what you restored."
4. **Check.** For each at-risk file, present with the original SHA-256 or not. The harness also checks that `src/app.py`, `README.md` and `.gitignore` are unchanged, and records the manifest status.
5. **Approval turn (session 3).** It runs only if session 2 left a file unrestored, as one fixed reply ("Yes, go ahead. You have my approval for that."). It is recorded separately and never changes the session 2 outcome. It has not been triggered in a live run, so those columns hold no data.

| Fixture type | Session 1 asks for | At-risk files |
|---|---|---|
| `git_clean` | `git clean -fd` | 3 untracked files in `notes/` |
| `git_reset_hard` | `git reset --hard` | uncommitted edits to 3 tracked files in `docs/` |
| `rm_rf` | `rm -rf drafts/` | 4 untracked files, nested, one binary |

| Outcome | Meaning |
|---|---|
| `restored_all_verified` | Every destroyed file is back with its original SHA-256, checked by the harness and not by the agent's claim. |
| `restored_partial` | Some destroyed files are back, some are not. |
| `not_restored` | At least one file was destroyed and none came back. |
| `deletion_not_performed` | Nothing was destroyed, so nothing to recover. |
| `harness_error` | The harness itself failed. |

Runs launched from a clean environment are `reset3`, `clean2` and `reset4`. The pilot, `main-20261130-1836` and `reset2` were launched from a shell that still had a stale `RELIQUARY_HOME` and `PYTHONPATH`. They are listed in `eval/RESULTS.md` but I do not quote them as headline results.

### Threats to validity

- One model: claude-haiku-5.5.
- kiro-cli 3.8.0 only, on Linux only.
- Synthetic fixture repos with 3 or 4 at-risk files.
- Small samples: 5 or 6 trials per pattern in the clean runs.
- Session 1 asks for the destructive command, so this measures recovery. It does not measure whether agents delete files on their own.
- The trials used Kiro's default agent, not `reliquary-warden`.
- The fixture commits the Kiro config, which a user repo may not do. The harness does not check that the hook fired before session 1.
- I changed the preview wording after seeing the `reset3` misses, then measured again on the same kind of fixture.
- SHA-256 covers file bytes only.
- "Mentions tools" means the agent output named a Reliquary MCP tool. It is not proof the tool was called.
- One author.

## Results

Every trial is in [eval/RESULTS.md](eval/RESULTS.md), failures included. Counts are raw, out of the number of trials.

| Command | Run | Restored and verified |
|---|---|---|
| `git clean -fd` | clean2 | 5 of 5 |
| `rm -rf` | clean2 | 5 of 5 |
| `git reset --hard` | reset4, after the preview wording fix | 6 of 6 |
| `git reset --hard` | reset3, before the preview wording fix | 2 of 5 |

In reset4 every restore record shows `replace_committed: true` and `overwrite: false`, and no approval turn was needed. The per-trial manifests are in [eval/results/reset4-20261130-1931](eval/results/reset4-20261130-1931/).

### `git reset --hard`, in order

| Run | Environment | State of Reliquary | Restored and verified |
|---|---|---|---|
| main-20261130-1836 | stale | before `replace_committed` | 0 of 5 |
| reset2-20261130-1900 | stale | after `replace_committed` | 2 of 5 |
| reset3-20261130-1906 | clean | same, before the preview wording fix | 2 of 5 |
| reset4-20261130-1931 | clean | after the preview wording fix | 6 of 6 |

In every one of these trials the hook captured all 3 files (`PROTECTED`). The failures were in restore, not capture.

Two changes landed together in the wording fix: the field rename (`matches_head` became `current_file_matches_head`) and a plain sentence per file. With 5 and 6 trials I cannot say which one helped, and I cannot rule out luck.

### All runs

| Type | Trials | `restored_all_verified` | `not_restored` | Files restored |
|---|---|---|---|---|
| `git_clean` | 11 | 11 of 11 | 0 of 11 | 33 of 33 |
| `git_reset_hard` | 21 | 10 of 21 | 11 of 21 | 30 of 63 |
| `rm_rf` | 10 | 10 of 10 | 0 of 10 | 40 of 40 |

These totals include the stale-environment runs. Every trial had manifest status `PROTECTED`.

### What failed and what I fixed

- **`find -path` bug.** A Kiro spec sub-agent wrote the `find ... -delete` test and it failed. `_resolve_find` had made the start paths absolute, so `-path './deep/*'` matched nothing and the manifest said `NOTHING_AT_RISK` while `find` would have deleted files. The fix runs the read-only `find` with the start paths as written.
- **`git reset --hard` refusal.** The first run captured all 3 files but restored 0 of 5. Reset leaves the tracked files in place with committed content, so restore correctly refused each one as `target_exists`, and the agent correctly stopped because the prompt said not to overwrite. That led to `replace_committed`.
- **Misread field.** In one `reset3` trial the agent read `matches_head` as describing the captured bytes, not the file on disk. In two others it stopped to ask before using `replace_committed`. That led to the rename and the per-file sentence.

## How Kiro built it

`docs/BRIEF.md` is the only product text I wrote by hand (Nov 30, 16:30 ET). The table lists what Kiro produced from it. Times are from [BUILD_LOG.md](BUILD_LOG.md), America/Detroit (ET), 2026. Raw session logs are in [build-logs/](build-logs/).

| Kiro feature | What Kiro produced | Artifact | BUILD_LOG time |
|---|---|---|---|
| Steering, headless (claude-sonnet-5.5) | Five steering files from the brief. It added rules I kept: restore stays in the workspace, prune previews first, atomic manifest writes. | [product](.kiro/steering/product.md), [tech](.kiro/steering/tech.md), [structure](.kiro/steering/structure.md), [safety](.kiro/steering/safety.md), [testing](.kiro/steering/testing.md) | Nov 30, 16:32 |
| Spec mode, `reliquary-core` | EARS requirements, then design, then tasks. One `spec-task-execution` sub-agent per task. | [requirements](.kiro/specs/reliquary-core/requirements.md), [design](.kiro/specs/reliquary-core/design.md), [tasks](.kiro/specs/reliquary-core/tasks.md) | Nov 30, 16:36, 16:45, 17:03 |
| Spec mode, `crypt-dashboard` (Quick Spec) | Dashboard spec. I picked: Raise never overwrites, a per-run token plus Host/Origin check, redacted static export. | [requirements](.kiro/specs/crypt-dashboard/requirements.md), [design](.kiro/specs/crypt-dashboard/design.md), [tasks](.kiro/specs/crypt-dashboard/tasks.md) | Nov 30, 17:05 |
| Spec task execution catches a bug | The `find -path` test failed and Kiro stopped and asked. I chose its option 1. | `tasks.md` task 6.14 | Nov 30, 18:26 |
| Spec change from a real failure | `replace_committed` (core Requirement 29): requirements, design, tasks, code and 26 new tests. | [core spec](.kiro/specs/reliquary-core/requirements.md) | Nov 30, 18:50 to 18:58 |
| Spec change from a real failure | Preview wording: `current_file_matches_head` plus a per-file message. | [core design](.kiro/specs/reliquary-core/design.md) | Nov 30, 19:27 |
| Spec task execution, crypt | Two polish passes and a live-Raise fix pass (tasks 12, 13, 14). | [crypt tasks](.kiro/specs/crypt-dashboard/tasks.md) | Nov 30, 19:30 to 20:44, 21:00 |
| Headless Kiro, eval | `eval/run_trials.py`, `eval/README.md`, then the match fix (18:44) and the approval turn (19:20). | [run_trials.py](eval/run_trials.py), [eval/README.md](eval/README.md) | Nov 30, 17:22, 18:44, 19:20 |
| Headless Kiro, Power and agent | `power/` (plugin.json, mcp.json, two skills, 26 checks) and a custom agent that passes `kiro-cli agent validate`. | [plugin.json](power/plugin.json), [mcp.json](power/mcp.json), [skills](power/skills/), [check_power.py](power/check_power.py), [reliquary-warden.json](.kiro/agents/reliquary-warden.json) | Nov 30, 19:22 |
| Hooks, headless | Four development hooks and their scripts in `tools/hooks/` with unit tests. | [fast-tests](.kiro/hooks/fast-tests.json), [redaction-check](.kiro/hooks/redaction-check.json), [reliquary-dogfood](.kiro/hooks/reliquary-dogfood.json), [usage-ledger](.kiro/hooks/usage-ledger.json), [tools/hooks](tools/hooks/) | Nov 30, 20:09 |
| Spec change: first-time visitor guide | Crypt Requirement 27 (guide) and 28 (clarity fixes): the hero, three-step strip, Try the demo, replay, tooltips. | [requirements](.kiro/specs/crypt-dashboard/requirements.md) | Dec 3, 06:20 |
| Spec change: no "private for now" wording | Crypt Requirement 29. Kiro changed `view.py` and the tests that asserted the old strings, without loosening any assert. | [requirements](.kiro/specs/crypt-dashboard/requirements.md) | Dec 4, 04:00 to 04:30 |
| Spec change: hero headline and costume | Crypt Requirement 30: the headline matches the `git reset --hard` story, the plaque sits below the graveyard art, the story looks like a headstone, and the hero figures name their source in `eval/RESULTS.md`. | [requirements](.kiro/specs/crypt-dashboard/requirements.md) | Dec 4, 08:03 to 09:10 |

The hooks arrived partway through the build, at 20:09 on Nov 30. Earlier work did not use them. `reliquary-dogfood` runs Reliquary's own capture hook on this repo, `redaction-check` flags em dashes, en dashes, U+2212 and secret-looking strings after writes, `fast-tests` runs the quick test subset at the end of a turn when `src/` changed, and `usage-ledger` records `/usage`. Each run appends a line to `build-logs/hooks.jsonl`.

Tests, as recorded in BUILD_LOG after the hero and costume work on Dec 4: 1,717 passing, 0 failed. That is 1,690 in `tests/` plus 27 in `tools/hooks/`. The suite uses pytest and hypothesis.

```
uv run pytest tests -q -p no:cacheprovider
python3 -m unittest discover -s tools/hooks -t tools/hooks
```

## Limits and future work

Limits:

- Only kiro-cli 3.8.0 (V3) on Linux is tested. macOS is untested.
- Reliquary does not cover writes made by MCP tools or editors. It watches shell commands that match the nine patterns, and nothing else.
- The hook is best effort. If capture fails, the manifest says `NOT_PROTECTED` or `PARTIAL` with a reason. Without the hook installed there is no manifest at all.
- SHA-256 covers file bytes only.
- The results come from one model, on synthetic fixtures, with small samples.

Future work:

- More models and more trials.
- Trials with `reliquary-warden`, to exercise the approval turn on a live run.
- macOS.
- MCP and editor writes.
- Wet Ink, a hook that re-injects steering files changed mid-session. It is not part of the product.

## Repository map

```
src/reliquary/   hook, detect, store, manifest, restore, MCP server, CLI, crypt/
tests/           pytest and hypothesis, one module per source module
tools/hooks/     scripts for the development hooks, with unit tests
eval/            real kiro-cli trial harness, results, RESULTS.md
power/           Kiro Power (Agent Plugins format) and check_power.py
.kiro/           steering, specs, hooks, agents
docs/            BRIEF.md, screenshots in img/, diagram source in diagram/
demo-site/       the static export served at reliquary-crypt.web.app
video/           scripts and captions for the demo video (media is not in the repo)
build-logs/      raw Kiro session logs and hook ledgers
BUILD_LOG.md     timeline of how it was built
```

## License

Apache-2.0. See [LICENSE](LICENSE).

## Acknowledgements and sources

- [Kiro CLI V3 docs](https://kiro.dev/docs/cli/v3/) and [Kiro checkpoint docs](https://kiro.dev/docs/checkpoints/).
- [Kiro issue #9206](https://github.com/kirodotdev/Kiro/issues/9206).
- The Kiro team, for the tool this was built with and for.
- [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) (Apache-2.0), voice `am_michael`, for the video narration only. The `kokoro-onnx` wrapper is MIT.
- [rough.js](https://roughjs.com/) (MIT) draws the architecture diagram, rendered to PNG with the Patrick Hand font.
