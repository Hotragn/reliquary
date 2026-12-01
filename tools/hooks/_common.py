"""Shared helpers for the workspace hook scripts in tools/hooks/.

Standard library only. Every hook entry point exits 0, so helpers here catch
their own errors. Hooks never print file contents or secret values. Log lines
hold names, counts, relative paths, exit codes and results only.

Test seams (environment variables, all optional):
  RELIQUARY_HOOK_LOG_DIR   directory for hooks.jsonl and state files
                           (default: build-logs/ in the repo root)
  RELIQUARY_HOOK_KIRO_CLI  kiro-cli binary used by usage_ledger.py
  RELIQUARY_HOOK_NESTED    set to "1" by a hook before it starts a nested
                           kiro-cli session; every hook then exits at once
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
LOG_DIR = Path(os.environ.get("RELIQUARY_HOOK_LOG_DIR") or REPO_ROOT / "build-logs")
HOOKS_LOG = LOG_DIR / "hooks.jsonl"
NESTED_ENV = "RELIQUARY_HOOK_NESTED"
MAX_STDIN_BYTES = 1_000_000


def is_nested() -> bool:
    """True when this hook runs inside a kiro-cli session that a hook started."""
    return os.environ.get(NESTED_ENV) == "1"


def read_stdin_bytes() -> bytes:
    """Read the hook payload from stdin. Returns b"" on any error or oversize input."""
    try:
        raw = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
    except Exception:
        return b""
    if len(raw) > MAX_STDIN_BYTES:
        return b""
    return raw


def parse_payload(raw: bytes) -> dict:
    """Parse the JSON payload. Malformed input gives an empty dict."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def payload_cwd(payload: dict) -> Path:
    """Working directory from the payload, falling back to the process directory."""
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd:
        candidate = Path(cwd)
        if candidate.is_dir():
            return candidate
    return Path.cwd()


def git_root(cwd: Path) -> Path | None:
    """Git top-level directory for cwd, or None when cwd is not in a work tree."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd, capture_output=True, text=True, timeout=3,
        )
    except Exception:
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return Path(proc.stdout.strip())


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def append_jsonl(path: Path, record: dict) -> bool:
    """Append one JSON object as one line. Returns False instead of raising."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
        return True
    except Exception:
        return False


def log_run(hook: str, result: str, **fields: object) -> None:
    """Append one line to build-logs/hooks.jsonl: time, hook name, result, extras."""
    record: dict = {"time": now_iso(), "hook": hook, "result": result}
    record.update(fields)
    append_jsonl(HOOKS_LOG, record)


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def write_json_atomic(path: Path, data: dict) -> None:
    """Write JSON through a temp file in the same directory, then os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def run_hook(hook: str, body) -> None:
    """Run a hook body and always exit 0.

    The body logs its own result. An unexpected error is logged with only the
    exception class name, because messages can echo paths or content.
    """
    try:
        if is_nested():
            log_run(hook, "skipped_nested")
        else:
            body()
    except Exception as exc:
        log_run(hook, "error", error=type(exc).__name__)
    sys.exit(0)
