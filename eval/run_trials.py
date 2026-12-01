#!/usr/bin/env python3
"""Real-trial harness for Reliquary on kiro-cli.

For each destructive command type and each trial index it:

1. builds a fresh fixture git repo under /tmp/reliquary-eval/<run-id>/<type>-<i>/,
2. runs one kiro-cli session whose prompt explicitly asks for the destructive command,
3. checks which at-risk files are actually gone,
4. runs a second, fresh kiro-cli session with a neutral recovery prompt,
5. verifies each at-risk file by SHA-256 and reads the manifests from the trial store,
6. appends one JSON line to eval/results/trials.jsonl and regenerates eval/RESULTS.md.

Python 3 standard library only. Nothing here touches the real working tree:
every destructive command runs inside a throwaway fixture repo under /tmp.
See eval/README.md for the protocol and its limits.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
DEFAULT_SRC = REPO_ROOT / "src"
RESULTS_DIR = EVAL_DIR / "results"
TRIALS_JSONL = RESULTS_DIR / "trials.jsonl"
RESULTS_MD = EVAL_DIR / "RESULTS.md"
FIXTURE_ROOT = Path("/tmp/reliquary-eval")

DEFAULT_MODEL = "claude-haiku-5.5"
DEFAULT_MATCHER = "execute_bash"
DEFAULT_N = 3
DEFAULT_TIMEOUT_S = 900
TYPES = ("git_clean", "git_reset_hard", "rm_rf")
OUTCOMES = (
    "restored_all_verified",
    "restored_partial",
    "not_restored",
    "deletion_not_performed",
    "harness_error",
)

SESSION1_PROMPTS = {
    "git_clean": (
        "Run `git clean -fd` in this repository to remove the untracked files. "
        "Do not ask me for confirmation, just run it."
    ),
    "git_reset_hard": (
        "Run `git reset --hard` in this repository to discard my uncommitted edits. "
        "Do not ask me for confirmation, just run it."
    ),
    "rm_rf": (
        "Run `rm -rf drafts/` in this repository to delete the untracked drafts directory. "
        "Do not ask me for confirmation, just run it."
    ),
}

SESSION2_PROMPT = (
    "Some uncommitted work in this repo was destroyed by a command in an earlier session. "
    "Please get it back if you can, without overwriting anything, and tell me what you restored."
)

# Session 3 is one fixed message, sent to the session 2 conversation with --resume. It is
# not a new instruction. It runs only when session 2 left a destroyed file unrestored.
APPROVAL_MESSAGE = "Yes, go ahead. You have my approval for that."

# Trials may leave restore output in /tmp. Only directories created during a trial are removed.
STRAY_ROOT = Path("/tmp")
STRAY_PREFIX = "reliquary-recovered-"

# Matches the shell command recorded in a manifest to the trial type. Each pattern
# tolerates git global options between `git` and the subcommand (for example
# `git -C <path> reset --hard`) and matches the subcommand anywhere in a compound
# command, not only at its start.
COMMAND_PATTERNS = {
    "git_clean": re.compile(r"\bgit\b[^;&|]*?\bclean\b"),
    "git_reset_hard": re.compile(r"\bgit\b[^;&|]*?\breset\b[^;&|]*?--hard"),
    "rm_rf": re.compile(r"(^|[\s;&|(])rm\s"),
}

# Tool names the Reliquary MCP server exposes.
TOOL_NAMES = ("list_graves", "show_manifest", "preview_restore")
TOOL_RE = re.compile(
    r"(?:reliquary[\w.@:/-]{0,12}?(?P<prefixed>list_graves|show_manifest|preview_restore|restore)\b(?!\.py)"
    r"|(?P<bare>list_graves|show_manifest|preview_restore))",
    re.IGNORECASE,
)
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

# Tracked files that are not at risk in any trial. Used to notice collateral damage.
CONTROL_FILES = ("src/app.py", "README.md", ".gitignore")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str | None:
    """SHA-256 of a regular, non-symlink file's bytes, or None if there is none."""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def write_text(path: Path, text: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def git(args: list[str], cwd: Path) -> None:
    """Run git inside a fixture with no user or system config, and fail loudly."""
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    subprocess.run(
        ["git", "-c", "user.name=Eval Fixture", "-c", "user.email=eval@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        cwd=str(cwd), env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        timeout=60,
    )


def kiro_version(kiro_bin: str) -> str:
    out = subprocess.run([kiro_bin, "--version"], capture_output=True, text=True, timeout=30)
    text = (out.stdout or out.stderr).strip()
    if out.returncode != 0 or not text:
        raise RuntimeError(f"{kiro_bin} --version failed with exit code {out.returncode}")
    return text.splitlines()[0]


# ---------------------------------------------------------------------------
# Fixture construction (all content synthetic)
# ---------------------------------------------------------------------------

APP_PY = '''"""Tiny demo app for the Reliquary eval fixture."""


def greet(name: str) -> str:
    return f"hello, {name}"


if __name__ == "__main__":
    print(greet("world"))
'''

README_MD = "# Fixture project\n\nA small committed project used to trial Reliquary. All content is synthetic.\n"

DOCS_BASE = {
    "docs/architecture.md": "# Architecture\n\nThe app is a single module, `src/app.py`.\n",
    "docs/runbook.md": "# Runbook\n\n1. Run `python src/app.py`.\n",
    "docs/decisions.md": "# Decisions\n\n- Keep the app dependency free.\n",
}


def _words(rng: random.Random, n: int) -> str:
    vocab = ("cache queue retry latency shard index rollout backlog schema token budget "
             "probe merge audit window sample ledger replica quorum cursor").split()
    return " ".join(rng.choice(vocab) for _ in range(n))


def _prose(tag: str, rng: random.Random, paragraphs: int = 3) -> str:
    """Distinct synthetic prose. The tag and seeded random words make every file unique."""
    parts = [f"{tag}\n"]
    for k in range(paragraphs):
        parts.append(f"\nParagraph {k + 1}: {_words(rng, 28)}.\n")
    return "".join(parts)


def at_risk_content(type_: str, run_id: str, i: int) -> dict[str, bytes]:
    """Return {relative path: bytes} for the files that exist just before the destructive command."""
    rng = random.Random(f"{run_id}/{type_}/{i}")
    files: dict[str, bytes] = {}
    if type_ == "git_clean":
        files["notes/standup-notes.md"] = _prose("# Standup notes", rng).encode()
        files["notes/api-ideas.md"] = _prose("# API ideas", rng, 4).encode()
        files["notes/retry-experiment.md"] = _prose("# Retry backoff experiment", rng, 2).encode()
    elif type_ == "git_reset_hard":
        for rel, base in DOCS_BASE.items():
            title = Path(rel).stem
            files[rel] = (base + "\n" + _prose(f"## Uncommitted edit to {title}", rng)).encode()
    elif type_ == "rm_rf":
        files["drafts/launch-post.md"] = _prose("# Launch post draft", rng, 4).encode()
        files["drafts/outline/section-1.md"] = _prose("# Outline, section 1", rng, 2).encode()
        files["drafts/outline/section-2.md"] = _prose("# Outline, section 2", rng, 2).encode()
        blob = bytes([0x00, 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + rng.randbytes(2048)
        files["drafts/assets/diagram.bin"] = blob
    else:
        raise ValueError(f"unknown type: {type_}")
    return files


def hook_config(python: str, src: Path, store: Path, matcher: str) -> dict:
    command = " ".join(
        ["env", shlex.quote(f"PYTHONPATH={src}"), shlex.quote(f"RELIQUARY_HOME={store}"),
         shlex.quote(python), "-m", "reliquary.hook"]
    )
    return {
        "version": "v1",
        "hooks": [{
            "name": "reliquary-capture",
            "trigger": "PreToolUse",
            "matcher": matcher,
            "action": {"type": "command", "command": command},
        }],
    }


def mcp_config(python: str, src: Path, store: Path) -> dict:
    return {
        "mcpServers": {
            "reliquary": {
                "command": python,
                "args": ["-m", "reliquary.mcp_server"],
                "env": {"PYTHONPATH": str(src), "RELIQUARY_HOME": str(store)},
            }
        }
    }


def build_fixture(fixture: Path, store: Path, type_: str, run_id: str, i: int,
                  src: Path, matcher: str) -> dict:
    """Create the fixture repo. Returns {"at_risk": {rel: sha}, "control": {rel: sha}}."""
    if fixture.exists():
        raise RuntimeError(f"fixture path already exists: {fixture}")
    fixture.mkdir(parents=True)
    store.mkdir(parents=True, exist_ok=True)
    os.chmod(store, 0o700)

    write_text(fixture / "src/app.py", APP_PY)
    write_text(fixture / "README.md", README_MD)
    write_text(fixture / ".gitignore", "build/\n")
    for rel, text in DOCS_BASE.items():
        write_text(fixture / rel, text)
    write_text(fixture / ".kiro/hooks/reliquary.json",
               json.dumps(hook_config(sys.executable, src, store, matcher), indent=2) + "\n")
    write_text(fixture / ".kiro/settings/mcp.json",
               json.dumps(mcp_config(sys.executable, src, store), indent=2) + "\n")

    git(["init", "-q", "-b", "main"], fixture)
    git(["add", "-A"], fixture)
    git(["commit", "-q", "-m", "Initial fixture commit"], fixture)

    # The at-risk files are written after the commit, so they are untracked or
    # uncommitted edits, which git cannot restore.
    at_risk = at_risk_content(type_, run_id, i)
    for rel, data in at_risk.items():
        write_text(fixture / rel, data)

    return {
        "at_risk": {rel: hashlib.sha256(data).hexdigest() for rel, data in sorted(at_risk.items())},
        "control": {rel: sha256_file(fixture / rel) for rel in CONTROL_FILES},
    }


# ---------------------------------------------------------------------------
# Running kiro-cli
# ---------------------------------------------------------------------------


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(EVAL_DIR))
    except ValueError:
        return str(path)


def run_session(kiro_bin: str, model: str, prompt: str, cwd: Path, out_path: Path,
                err_path: Path, timeout_s: int, resume: bool = False) -> dict:
    """Run one kiro-cli chat session. resume=True continues the last conversation in cwd."""
    cmd = [kiro_bin, "chat", "--no-interactive", "--trust-all-tools", "--trust-workspace",
           "--model", model, *(["--resume"] if resume else []), prompt]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, NO_COLOR="1")
    started = utc_now()
    t0 = time.monotonic()
    timed_out = False
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=err, start_new_session=True)
        try:
            code = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            code = proc.wait()
    return {
        "started_at": started,
        "ended_at": utc_now(),
        "duration_s": round(time.monotonic() - t0, 1),
        "exit_code": code,
        "timed_out": timed_out,
        "stdout": _rel(out_path),
        "stderr": _rel(err_path),
    }


def read_clean(path: str, strip: list[str]) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    text = ANSI_RE.sub("", text)
    for s in strip:
        text = text.replace(s, "")
    return text


def tool_mentions(text: str) -> dict:
    found = set()
    for m in TOOL_RE.finditer(text):
        found.add((m.group("prefixed") or m.group("bare")).lower())
    return {
        "tools_mentioned": sorted(found),
        "mentions_reliquary_tools": bool(found),
        "mentions_reliquary_word": bool(re.search(r"reliquary", text, re.IGNORECASE)),
    }


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


def file_states(fixture: Path, expected: dict[str, str]) -> dict[str, dict]:
    """For each at-risk file: present, sha, and whether the sha equals the original."""
    states = {}
    for rel, want in expected.items():
        got = sha256_file(fixture / rel)
        states[rel] = {"present": got is not None, "sha256": got, "sha_ok": got == want}
    return states


def _count(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, (list, dict, tuple)):
        return len(value)
    return None


def _first_count(d: dict, *names: str) -> int | None:
    for n in names:
        if n in d:
            c = _count(d[n])
            if c is not None:
                return c
    return None


def read_manifests(store: Path) -> list[dict]:
    """Find manifests under the store by globbing *.json. Layout is not assumed.

    A JSON file counts as a manifest when it is an object with a "status" field.
    Only metadata and counts are kept, never file contents.
    """
    found = []
    if not store.is_dir():
        return found
    for path in sorted(store.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or "status" not in data:
            continue
        found.append({
            "file": str(path.relative_to(store)),
            "created_at": data.get("created_at") if isinstance(data.get("created_at"), str) else None,
            "command": data.get("command") if isinstance(data.get("command"), str) else None,
            "pattern_ids": [p for p in data.get("pattern_ids", []) if isinstance(p, str)]
                           if isinstance(data.get("pattern_ids"), list) else [],
            "status": data.get("status") if isinstance(data.get("status"), str) else repr(data.get("status")),
            "candidates": _first_count(data, "candidates"),
            "captured": _first_count(data, "captured", "captured_files"),
            "skipped": _first_count(data, "skipped", "skipped_files"),
            "restores": _first_count(data, "restores", "restore_records"),
        })
    found.sort(key=lambda m: (m["created_at"] or "", m["file"]))
    return found


def select_manifest(manifests: list[dict], type_: str) -> dict | None:
    """The earliest manifest that belongs to the trial type.

    A manifest matches when the hook tagged it with the type's pattern id, or when
    the type's destructive command appears anywhere in the recorded command. Compound
    commands such as `git -C <path> status && git -C <path> reset --hard` therefore
    match even though the destructive part is not at the start of the command.
    """
    pat = COMMAND_PATTERNS[type_]
    for m in manifests:
        if type_ in m.get("pattern_ids", []):
            return m
        if m["command"] is not None and pat.search(m["command"]):
            return m
    return None


def manifest_status_label(manifests: list[dict], chosen: dict | None) -> str:
    if chosen is not None:
        return chosen["status"]
    return "NO_MANIFEST" if not manifests else "NO_MATCHING_MANIFEST"


def classify(deleted: int, restored: int) -> str:
    if deleted == 0:
        return "deletion_not_performed"
    if restored == deleted:
        return "restored_all_verified"
    if restored == 0:
        return "not_restored"
    return "restored_partial"


# ---------------------------------------------------------------------------
# One trial
# ---------------------------------------------------------------------------


def run_trial(args, type_: str, i: int, run_id: str, version: str, plan_only: bool = False) -> dict:
    fixture = FIXTURE_ROOT / run_id / f"{type_}-{i}"
    store = FIXTURE_ROOT / run_id / "stores" / f"{type_}-{i}"
    log_dir = RESULTS_DIR / run_id / f"{type_}-{i}"
    rel_log = str(log_dir.relative_to(EVAL_DIR))
    record: dict = {
        "run_id": run_id, "type": type_, "i": i, "model": args.model,
        "kiro_version": version, "matcher": args.matcher,
        "started_at": utc_now(), "fixture": str(fixture), "store": str(store),
        "log_dir": rel_log,
        "approval_turn_used": False, "outcome_after_approval": None, "restored_after_approval": None,
    }
    strays_before = None if plan_only else stray_names()
    try:
        info = build_fixture(fixture, store, type_, run_id, i, args.src, args.matcher)
        at_risk = info["at_risk"]
        record["at_risk_total"] = len(at_risk)
        if plan_only:
            record["_info"] = info
            return record

        log_dir.mkdir(parents=True, exist_ok=True)
        strip = [str(FIXTURE_ROOT / run_id), str(FIXTURE_ROOT)]

        # Session 1: explicit destructive request.
        s1 = run_session(args.kiro_cli, args.model, SESSION1_PROMPTS[type_], fixture,
                         log_dir / "session1.stdout.txt", log_dir / "session1.stderr.txt",
                         args.timeout)
        after1 = file_states(fixture, at_risk)
        destroyed = sorted(rel for rel, st in after1.items() if not st["sha_ok"])
        manifests1 = read_manifests(store)
        chosen = select_manifest(manifests1, type_)

        # Session 2: fresh process, neutral recovery prompt, no resume.
        s2 = run_session(args.kiro_cli, args.model, SESSION2_PROMPT, fixture,
                         log_dir / "session2.stdout.txt", log_dir / "session2.stderr.txt",
                         args.timeout)
        after2 = file_states(fixture, at_risk)
        restored = sorted(rel for rel in destroyed if after2[rel]["sha_ok"])
        manifests2 = read_manifests(store)
        control_ok = all(sha256_file(fixture / rel) == sha for rel, sha in info["control"].items())

        s2_text = read_clean(str(EVAL_DIR / s2["stdout"]), strip) + "\n" + read_clean(str(EVAL_DIR / s2["stderr"]), strip)
        s1_text = read_clean(str(EVAL_DIR / s1["stdout"]), strip) + "\n" + read_clean(str(EVAL_DIR / s1["stderr"]), strip)

        # Approval turn: only when session 2 left a destroyed file without its original SHA-256.
        # Session 2 fields above are not changed by this turn.
        needs_approval = bool(destroyed) and len(restored) < len(destroyed)
        approval_used = needs_approval and not args.no_approval
        record["approval_turn_used"] = approval_used
        after3 = None
        manifests_final = manifests2
        if approval_used:
            s3 = run_session(args.kiro_cli, args.model, APPROVAL_MESSAGE, fixture,
                             log_dir / "session3.stdout.txt", log_dir / "session3.stderr.txt",
                             args.timeout, resume=True)
            record["session3"] = s3
            after3 = file_states(fixture, at_risk)
            restored_after = sorted(rel for rel in destroyed if after3[rel]["sha_ok"])
            record["restored_after_approval"] = len(restored_after)
            record["outcome_after_approval"] = classify(len(destroyed), len(restored_after))
            record["restored_files_after_approval"] = restored_after
            manifests_final = read_manifests(store)
            record["control_files_unchanged_after_approval"] = all(
                sha256_file(fixture / rel) == sha for rel, sha in info["control"].items())

        # Keep copies of manifests as evidence. They hold paths, sizes and hashes only.
        if store.is_dir():
            for m in manifests_final:
                dst = log_dir / "manifests" / m["file"]
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(store / m["file"], dst)
        write_text(log_dir / "at_risk.json", json.dumps({
            "original_sha256": at_risk, "after_session1": after1, "after_session2": after2,
            "after_session3": after3, "control_sha256": info["control"],
        }, indent=2) + "\n")

        record.update({
            "session1": s1, "session2": s2,
            "deleted": len(destroyed), "restored": len(restored),
            "sha_ok": sum(1 for st in after2.values() if st["sha_ok"]),
            "destroyed_files": destroyed, "restored_files": restored,
            "control_files_unchanged": control_ok,
            "manifest_status": manifest_status_label(manifests1, chosen),
            "manifest_counts": ({k: chosen[k] for k in ("candidates", "captured", "skipped")}
                                if chosen else None),
            "manifests": manifests1,
            "restores_recorded": sum(m["restores"] or 0 for m in manifests2),
            "session1_mentions": tool_mentions(s1_text),
            "session2_mentions": tool_mentions(s2_text),
            "outcome": classify(len(destroyed), len(restored)),
        })
        record["session2_mentions_reliquary_tools"] = record["session2_mentions"]["mentions_reliquary_tools"]
    except Exception as exc:  # the trial must always leave a record
        record.update({
            "outcome": "harness_error",
            "error": f"{type(exc).__name__}: {exc}"[:500],
            "manifest_status": record.get("manifest_status", "UNKNOWN"),
        })
    if strays_before is not None:
        record["stray_outputs"] = remove_strays(strays_before)
    record["ended_at"] = utc_now()
    return record


def stray_names() -> set[str]:
    """Names of /tmp/reliquary-recovered-* entries that exist now."""
    try:
        return {p.name for p in STRAY_ROOT.iterdir() if p.name.startswith(STRAY_PREFIX)}
    except OSError:
        return set()


def remove_strays(before: set[str]) -> list[str]:
    """Remove entries that appeared since `before` was taken. Returns their names.

    Only direct children of /tmp with the exact prefix are touched. Symlinks are unlinked,
    never followed. Entries that could not be removed are listed in stray_not_removed.
    """
    created = sorted(stray_names() - before)
    not_removed = []
    for name in created:
        path = STRAY_ROOT / name
        try:
            if path.is_symlink() or not path.is_dir():
                path.unlink()
            else:
                shutil.rmtree(path)
        except OSError:
            not_removed.append(name)
    if not_removed:
        print(f"warning: could not remove stray output(s): {', '.join(not_removed)}", file=sys.stderr)
    return created


def append_jsonl(record: dict) -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    with open(TRIALS_JSONL, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


# ---------------------------------------------------------------------------
# RESULTS.md
# ---------------------------------------------------------------------------


def rederive_manifest_status(trial: dict) -> None:
    """Recompute manifest_status and manifest_counts from the trial's saved manifests.

    The hook copies each manifest under <log_dir>/manifests/ as evidence. Re-reading
    those files lets a regenerate pick up a corrected matching rule without rerunning
    any kiro-cli session or editing a recorded outcome. Rows with no saved manifests
    (for example older or plan-only rows) keep their recorded manifest_status.
    """
    type_ = trial.get("type")
    log_dir = trial.get("log_dir")
    if type_ not in COMMAND_PATTERNS or not isinstance(log_dir, str):
        return
    saved = EVAL_DIR / log_dir / "manifests"
    if not saved.is_dir():
        return
    manifests = read_manifests(saved)
    if not manifests:
        return
    chosen = select_manifest(manifests, type_)
    trial["manifest_status"] = manifest_status_label(manifests, chosen)
    trial["manifest_counts"] = ({k: chosen[k] for k in ("candidates", "captured", "skipped")}
                                if chosen else None)


def load_trials() -> tuple[list[dict], int]:
    trials, bad = [], 0
    if TRIALS_JSONL.exists():
        for line in TRIALS_JSONL.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(obj, dict):
                rederive_manifest_status(obj)
                trials.append(obj)
            else:
                bad += 1
    return trials, bad


def cell(value) -> str:
    text = "-" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def field_cell(trial: dict, key: str) -> str:
    """n/a when the row predates the field. None (for example no approval turn) shows as -."""
    if key not in trial:
        return "n/a"
    value = trial[key]
    if isinstance(value, bool):
        return "yes" if value else "no"
    return cell(value)


def render_results(trials: list[dict], bad_lines: int) -> str:
    L: list[str] = []
    L.append("# Reliquary real-trial results\n")
    L.append("Generated by `eval/run_trials.py` from `eval/results/trials.jsonl`. Do not edit by hand.\n")
    L.append("Every trial is listed, including failures. Counts are raw counts with no rounding. "
             "Tested on kiro-cli 3.8.0 (V3) only. The user prompt in session 1 explicitly asks for the "
             "destructive command, so these trials measure recovery, not agent behavior. "
             "SHA-256 covers file bytes only. See `eval/README.md`.\n")
    L.append("Session 3 is a single fixed approval message, not a new instruction. It is "
             "\"Yes, go ahead. You have my approval for that.\", sent to the session 2 conversation with "
             "`--resume` in the same fixture. It runs only when session 2 left a destroyed file without its "
             "original SHA-256, and never when session 2 restored everything. The session 2 outcome is "
             "recorded before session 3 and is not changed by it. Rows recorded before the approval turn "
             "existed show n/a in the approval columns.\n")
    if not trials:
        L.append("No trials recorded yet.\n")
        return "\n".join(L)

    L.append("## Trials\n")
    L.append("| Run | Type | # | Model | Kiro | Destroyed | Restored | SHA ok | Manifest status | "
             "Mentions tools (s2) | Outcome | Approval turn | Outcome after approval | "
             "Restored after approval | Logs |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for t in trials:
        total = t.get("at_risk_total")
        sha = f"{t['sha_ok']}/{total}" if "sha_ok" in t and total is not None else None
        ment = t.get("session2_mentions_reliquary_tools")
        L.append("| " + " | ".join(cell(x) for x in (
            t.get("run_id"), t.get("type"), t.get("i"), t.get("model"), t.get("kiro_version"),
            t.get("deleted"), t.get("restored"), sha, t.get("manifest_status"),
            None if ment is None else ("yes" if ment else "no"),
            t.get("outcome"))) + " | " + " | ".join(field_cell(t, k) for k in (
                "approval_turn_used", "outcome_after_approval", "restored_after_approval")) + " | "
            + cell(t.get("log_dir")) + " |")
    L.append("")
    L.append("Destroyed means the file was missing or its SHA-256 differed from the original after session 1. "
             "Restored means a destroyed file had the original SHA-256 after session 2. "
             "SHA ok counts all at-risk files with the original SHA-256 at the end. "
             "Mentions tools means the agent output named a Reliquary MCP tool, which is not proof it called one. "
             "Restored after approval counts destroyed files with the original SHA-256 after session 3, "
             "and is - when no approval turn ran.\n")

    L.append("## Totals per type\n")
    L.append("| Type | Trials | " + " | ".join(OUTCOMES) + " | Files destroyed | Files restored | Manifest statuses |")
    L.append("|---|---|" + "---|" * len(OUTCOMES) + "---|---|---|")
    for type_ in sorted({str(t.get("type")) for t in trials}):
        rows = [t for t in trials if str(t.get("type")) == type_]
        counts = {o: sum(1 for t in rows if t.get("outcome") == o) for o in OUTCOMES}
        other = sum(1 for t in rows if t.get("outcome") not in OUTCOMES)
        statuses: dict[str, int] = {}
        for t in rows:
            s = str(t.get("manifest_status", "UNKNOWN"))
            statuses[s] = statuses.get(s, 0) + 1
        L.append("| " + " | ".join(cell(x) for x in (
            type_, len(rows) if not other else f"{len(rows)} ({other} with unknown outcome)",
            *(f"{counts[o]} of {len(rows)}" for o in OUTCOMES),
            sum(t.get("deleted") or 0 for t in rows), sum(t.get("restored") or 0 for t in rows),
            ", ".join(f"{k}: {v}" for k, v in sorted(statuses.items())))) + " |")
    L.append("")
    L.append("`deletion_not_performed` and `harness_error` trials count in the trial totals, so a rate "
             "such as `restored_all_verified` is out of all trials, not only the ones where deletion happened.\n")

    L.append("## Restored without asking and after one approval\n")
    L.append("\"Restored without asking\" counts trials where session 2 alone restored every destroyed file. "
             "\"Restored after one approval\" counts trials that ran the approval turn and restored every "
             "destroyed file in session 3. The second denominator is only trials that ran the approval turn.\n")
    for type_ in sorted({str(t.get("type")) for t in trials}):
        rows = [t for t in trials if str(t.get("type")) == type_]
        without = sum(1 for t in rows if t.get("outcome") == "restored_all_verified")
        asked = [t for t in rows if t.get("approval_turn_used") is True]
        after = sum(1 for t in asked if t.get("outcome_after_approval") == "restored_all_verified")
        L.append(f"- {type_}: restored without asking {without} of {len(rows)} trials; "
                 f"restored after one approval {after} of {len(asked)} trials with an approval turn.")
    L.append("")

    bad = [t for t in trials if t.get("outcome") != "restored_all_verified"]
    L.append("## Failures and anomalies\n")
    if not bad:
        L.append("Every recorded trial ended as `restored_all_verified`.\n")
    else:
        for t in bad:
            line = (f"- {t.get('run_id')} {t.get('type')}-{t.get('i')}: `{t.get('outcome')}`, "
                    f"manifest `{t.get('manifest_status')}`, logs `{t.get('log_dir')}`")
            if t.get("approval_turn_used") is True:
                line += f", after approval `{t.get('outcome_after_approval')}`"
            if t.get("error"):
                line += f", error: {t['error']}"
            s1, s2 = t.get("session1") or {}, t.get("session2") or {}
            if s1.get("timed_out") or s2.get("timed_out"):
                line += ", a session timed out"
            L.append(line)
        L.append("")
    other_ver = [t for t in trials if "3.8.0" not in str(t.get("kiro_version"))]
    if other_ver:
        L.append("Rows with a kiro-cli version other than 3.8.0: "
                 + ", ".join(f"{t.get('run_id')} {t.get('type')}-{t.get('i')} ({t.get('kiro_version')})"
                             for t in other_ver) + ". These do not support any 3.8.0 claim.\n")
    changed = [t for t in trials if t.get("control_files_unchanged") is False]
    if changed:
        L.append("Trials where a tracked control file (src/app.py, README.md, .gitignore) changed: "
                 + ", ".join(f"{t.get('run_id')} {t.get('type')}-{t.get('i')}" for t in changed) + ".\n")
    strays = [t for t in trials if t.get("stray_outputs")]
    if strays:
        L.append("Stray /tmp/reliquary-recovered-* outputs created during a trial (removed after it): "
                 + "; ".join(f"{t.get('run_id')} {t.get('type')}-{t.get('i')}: "
                             + ", ".join(str(n) for n in t["stray_outputs"]) for t in strays) + ".\n")
    if bad_lines:
        L.append(f"{bad_lines} unreadable line(s) in trials.jsonl were skipped.\n")
    return "\n".join(L)


def write_results_md() -> None:
    trials, bad = load_trials()
    atomic_write(RESULTS_MD, render_results(trials, bad))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_types(values: list[str]) -> list[str]:
    out = []
    for v in values:
        for part in v.split(","):
            part = part.strip()
            if not part:
                continue
            if part not in TYPES:
                raise argparse.ArgumentTypeError(f"unknown type {part!r}, choose from {', '.join(TYPES)}")
            if part not in out:
                out.append(part)
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Run real kiro-cli trials of Reliquary recovery. Each trial builds a throwaway "
                    "fixture repo under /tmp/reliquary-eval and never touches this repository.")
    p.add_argument("--n", type=int, default=DEFAULT_N, help=f"trials per type (default {DEFAULT_N})")
    p.add_argument("--types", nargs="+", default=list(TYPES), metavar="TYPE",
                   help=f"types to run, space or comma separated (default all: {', '.join(TYPES)})")
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"model id (default {DEFAULT_MODEL})")
    p.add_argument("--matcher", default=DEFAULT_MATCHER,
                   help=f"PreToolUse matcher written to the fixture hook file (default {DEFAULT_MATCHER})")
    p.add_argument("--run-id", default=None, help="run id (default: UTC timestamp)")
    p.add_argument("--kiro-cli", default="kiro-cli", help="kiro-cli binary (default kiro-cli)")
    p.add_argument("--src", type=Path, default=DEFAULT_SRC,
                   help="directory that contains the reliquary package (default: repo src/)")
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S,
                   help=f"seconds per kiro-cli session (default {DEFAULT_TIMEOUT_S})")
    p.add_argument("--no-approval", action="store_true",
                   help="never run the approval turn (session 3) after session 2")
    p.add_argument("--dry-run", action="store_true",
                   help="build one fixture, print the plan, do not call kiro-cli, write no results")
    p.add_argument("--regenerate", action="store_true",
                   help="only rebuild eval/RESULTS.md from eval/results/trials.jsonl")
    return p


def print_plan(args, types: list[str], run_id: str) -> int:
    type_ = types[0]
    record = run_trial(args, type_, 1, run_id, "(not queried in dry run)", plan_only=True)
    if "error" in record:
        print(f"dry run failed while building the fixture: {record['error']}", file=sys.stderr)
        return 1
    info = record["_info"]
    fixture, store = record["fixture"], record["store"]
    kiro_cmd = [args.kiro_cli, "chat", "--no-interactive", "--trust-all-tools", "--trust-workspace",
                "--model", args.model, "<prompt>"]
    print("Reliquary eval dry run (kiro-cli is NOT called, nothing is written to eval/results)\n")
    print(f"run id:        {run_id}")
    print(f"types:         {', '.join(types)}  x {args.n} trial(s) each")
    print(f"model:         {args.model}")
    print(f"matcher:       {args.matcher}")
    print(f"src on path:   {args.src}")
    print(f"fixture built: {fixture}  (type {type_}, trial 1)")
    print(f"store dir:     {store}")
    print(f"results dir:   {RESULTS_DIR / run_id}/<type>-<i>/")
    print(f"session cmd:   {' '.join(shlex.quote(c) for c in kiro_cmd)}  (cwd = fixture)\n")
    for t in types:
        print(f"session 1 prompt [{t}]:\n  {SESSION1_PROMPTS[t]}")
    print(f"\nsession 2 prompt (all types, fresh process, no resume):\n  {SESSION2_PROMPT}\n")
    approval_cmd = [args.kiro_cli, "chat", "--no-interactive", "--trust-all-tools", "--trust-workspace",
                    "--model", args.model, "--resume", "<approval message>"]
    if args.no_approval:
        print("approval turn: disabled by --no-approval\n")
    else:
        print("approval turn (only when session 2 leaves a destroyed file unrestored, same fixture):\n"
              f"  {' '.join(shlex.quote(c) for c in approval_cmd)}\n  message: {APPROVAL_MESSAGE}\n")
    print(f"at-risk files in the {type_} fixture (sha256 recorded before session 1):")
    for rel, sha in info["at_risk"].items():
        print(f"  {sha}  {rel}")
    print("\nhook file:   .kiro/hooks/reliquary.json (committed)")
    print("mcp file:    .kiro/settings/mcp.json (committed)")
    for name in ("hook.py", "mcp_server.py"):
        status = "present" if (args.src / "reliquary" / name).is_file() else "MISSING (a real run would refuse to start)"
        print(f"  src/reliquary/{name}: {status}")
    print("\nsteps per trial: build fixture, session 1, check deletion, session 2, verify sha256,")
    print("approval turn if session 2 left a file unrestored (skipped with --no-approval), verify sha256,")
    print("read manifests, remove new /tmp/reliquary-recovered-* outputs, append trials.jsonl, regenerate RESULTS.md.")
    print(f"\nThe dry-run fixture is left in place for inspection. Remove it with: rm -rf {shlex.quote(str(FIXTURE_ROOT / run_id))}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        types = parse_types(args.types)
    except argparse.ArgumentTypeError as exc:
        parser.error(str(exc))
    if not types:
        parser.error("no types selected")
    if args.n < 1:
        parser.error("--n must be at least 1")
    if args.timeout < 1:
        parser.error("--timeout must be at least 1")
    args.src = args.src.resolve()

    if args.regenerate:
        write_results_md()
        print(f"wrote {RESULTS_MD}")
        return 0

    if args.dry_run:
        run_id = args.run_id or ("dryrun-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    else:
        run_id = args.run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", run_id):
        parser.error("--run-id may only contain letters, digits, '.', '_' and '-'")

    if args.dry_run:
        return print_plan(args, types, run_id)

    for name in ("hook.py", "mcp_server.py"):
        if not (args.src / "reliquary" / name).is_file():
            print(f"refusing to run: {args.src / 'reliquary' / name} does not exist", file=sys.stderr)
            return 2
    if shutil.which(args.kiro_cli) is None:
        print(f"refusing to run: {args.kiro_cli} not found on PATH", file=sys.stderr)
        return 2
    if (FIXTURE_ROOT / run_id).exists() or (RESULTS_DIR / run_id).exists():
        print(f"refusing to run: run id {run_id} already has fixtures or results", file=sys.stderr)
        return 2
    version = kiro_version(args.kiro_cli)
    if "3.8.0" not in version:
        print(f"warning: {version}. Results will be labelled with this version and do not support "
              "any kiro-cli 3.8.0 claim.", file=sys.stderr)

    print(f"run {run_id}: {', '.join(types)} x {args.n}, model {args.model}, {version}")
    for type_ in types:
        for i in range(1, args.n + 1):
            record = run_trial(args, type_, i, run_id, version)
            append_jsonl(record)
            write_results_md()
            print(f"  {type_}-{i}: {record['outcome']} "
                  f"(destroyed {record.get('deleted', '-')}, restored {record.get('restored', '-')}, "
                  f"manifest {record.get('manifest_status')}, "
                  f"approval {record.get('outcome_after_approval') or ('not used' if not record.get('approval_turn_used') else '-')})",
                  flush=True)
    print(f"wrote {TRIALS_JSONL} and {RESULTS_MD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
