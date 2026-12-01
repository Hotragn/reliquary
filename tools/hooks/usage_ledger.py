"""Stop hook: record the Kiro credit balance, at most once every 10 minutes.

Runs `kiro-cli chat --no-interactive /usage` with a 15 s timeout, finds the
"Credits (X of Y" text, and appends {time, credits, of} to
build-logs/usage-ledger.jsonl. The raw /usage output is never logged.

Recursion guard: the child process gets RELIQUARY_HOOK_NESTED=1. Every hook
checks that variable first and exits at once, so the nested session cannot
start this hook again.

Rate limit: the time of each attempt (successful or not) is stored in
build-logs/.usage-ledger-state. An attempt within 10 minutes of the last one
is skipped.
"""

import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import LOG_DIR, NESTED_ENV, REPO_ROOT, append_jsonl, log_run, now_iso, read_json, run_hook, write_json_atomic  # noqa: E402

HOOK = "usage-ledger"
STATE_PATH = LOG_DIR / ".usage-ledger-state"
LEDGER_PATH = LOG_DIR / "usage-ledger.jsonl"
MIN_INTERVAL_S = 600
TIMEOUT_S = 15
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
CREDITS_RE = re.compile(r"Credits \(\s*([0-9][0-9.,]*)\s+of\s+([0-9][0-9.,]*)")


def body() -> None:
    now = time.time()
    last = read_json(STATE_PATH).get("last_attempt")
    if isinstance(last, (int, float)) and 0 <= now - last < MIN_INTERVAL_S:
        log_run(HOOK, "skipped_rate_limit", seconds_since_last=int(now - last))
        return
    write_json_atomic(STATE_PATH, {"last_attempt": now})

    binary = os.environ.get("RELIQUARY_HOOK_KIRO_CLI") or "kiro-cli"
    env = dict(os.environ, **{NESTED_ENV: "1"})
    try:
        proc = subprocess.run(
            [binary, "chat", "--no-interactive", "/usage"],
            cwd=REPO_ROOT, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=TIMEOUT_S,
        )
    except FileNotFoundError:
        log_run(HOOK, "kiro_cli_missing")
        return
    except subprocess.TimeoutExpired:
        log_run(HOOK, "timeout", timeout_s=TIMEOUT_S)
        return
    except OSError as exc:
        log_run(HOOK, "kiro_cli_not_started", error=type(exc).__name__)
        return

    text = ANSI_RE.sub("", proc.stdout + "\n" + proc.stderr)
    match = CREDITS_RE.search(text)
    if match is None:
        log_run(HOOK, "parse_failed", exit_code=proc.returncode)
        return
    credits, total = match.group(1), match.group(2)
    append_jsonl(LEDGER_PATH, {"time": now_iso(), "credits": credits, "of": total})
    log_run(HOOK, "recorded", exit_code=proc.returncode, credits=credits, of=total)


if __name__ == "__main__":
    run_hook(HOOK, body)
