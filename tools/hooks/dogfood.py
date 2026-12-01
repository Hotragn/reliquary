"""PreToolUse hook (execute_bash): run Reliquary's own capture hook on this repo.

Finds the git top-level directory of the payload cwd, then runs
`PYTHONPATH=src python3 -m reliquary.hook` there with the same stdin payload.
The child output is discarded, so nothing from it reaches the agent. This
script always exits 0 and logs one line to build-logs/hooks.jsonl.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import git_root, log_run, parse_payload, payload_cwd, read_stdin_bytes, run_hook  # noqa: E402

HOOK = "reliquary-dogfood"
CHILD_TIMEOUT_S = 4


def body() -> None:
    raw = read_stdin_bytes()
    payload = parse_payload(raw)
    root = git_root(payload_cwd(payload))
    if root is None:
        log_run(HOOK, "not_git_repo")
        return
    env = dict(os.environ, PYTHONPATH="src")
    started = time.monotonic()
    try:
        proc = subprocess.run(
            ["python3", "-m", "reliquary.hook"],
            cwd=root, env=env, input=raw,
            capture_output=True, timeout=CHILD_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        log_run(HOOK, "timeout", timeout_s=CHILD_TIMEOUT_S)
        return
    except OSError as exc:
        log_run(HOOK, "child_not_started", error=type(exc).__name__)
        return
    elapsed_ms = int((time.monotonic() - started) * 1000)
    result = "ran" if proc.returncode == 0 else "child_nonzero_exit"
    log_run(HOOK, result, exit_code=proc.returncode, duration_ms=elapsed_ms)


if __name__ == "__main__":
    run_hook(HOOK, body)
