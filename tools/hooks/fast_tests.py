"""Stop hook: run the quick test subset when files under src/ changed.

Hashes every file under src/ (relative path and bytes, skipping caches and
egg-info). When the hash matches build-logs/.fast-tests-state, the run is
skipped. Otherwise it runs:

  python3 -m pytest -q -x tests/test_detect.py tests/test_manifest.py

If pytest or hypothesis cannot be imported, it runs the same command through
`uv run --no-project --with pytest --with hypothesis`. The run has a 120 s
timeout. Only pass, fail and error counts are logged, never test output.
The state file is written only after pytest actually ran, so a missing runner
or a timeout is retried on the next Stop.
"""

import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import LOG_DIR, REPO_ROOT, NESTED_ENV, log_run, read_json, run_hook, write_json_atomic  # noqa: E402

HOOK = "fast-tests"
STATE_PATH = LOG_DIR / ".fast-tests-state"
TEST_ARGS = ["-q", "-x", "tests/test_detect.py", "tests/test_manifest.py"]
TIMEOUT_S = 120
SKIP_DIR_NAMES = {"__pycache__", ".pytest_cache", ".hypothesis"}
SUMMARY_RE = {
    "passed": re.compile(r"(\d+) passed"),
    "failed": re.compile(r"(\d+) failed"),
    "errors": re.compile(r"(\d+) errors?\b"),
}


def src_digest(src: Path) -> tuple[str, int]:
    """SHA-256 over sorted relative paths and file bytes. Returns (hex digest, file count)."""
    digest = hashlib.sha256()
    count = 0
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if any(part in SKIP_DIR_NAMES or part.endswith(".egg-info") for part in rel.parts):
            continue
        if not path.is_file() or path.suffix == ".pyc":
            continue
        digest.update(rel.as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
        count += 1
    return digest.hexdigest(), count


def pytest_command() -> list[str] | None:
    """Return the pytest command prefix, or None when no runner is available."""
    if importlib.util.find_spec("pytest") and importlib.util.find_spec("hypothesis"):
        return [sys.executable, "-m", "pytest"]
    if shutil.which("uv"):
        return ["uv", "run", "--no-project", "--with", "pytest", "--with", "hypothesis", "python3", "-m", "pytest"]
    return None


def parse_counts(output: str) -> dict[str, int]:
    counts = {}
    for key, pattern in SUMMARY_RE.items():
        matches = pattern.findall(output)
        counts[key] = int(matches[-1]) if matches else 0
    return counts


def body() -> None:
    src = REPO_ROOT / "src"
    if not src.is_dir():
        log_run(HOOK, "skipped", reason="no_src_dir")
        return
    digest, file_count = src_digest(src)
    if read_json(STATE_PATH).get("src_hash") == digest:
        log_run(HOOK, "skipped_unchanged", src_files=file_count)
        return

    runner = pytest_command()
    if runner is None:
        log_run(HOOK, "no_runner", src_files=file_count)
        return

    home = tempfile.mkdtemp(prefix="reliquary-fasttests-")
    env = dict(os.environ, RELIQUARY_HOME=home, **{NESTED_ENV: "1"})
    started = time.monotonic()
    try:
        proc = subprocess.run(
            runner + TEST_ARGS, cwd=REPO_ROOT, env=env,
            capture_output=True, text=True, timeout=TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        log_run(HOOK, "timeout", timeout_s=TIMEOUT_S, src_files=file_count)
        return
    except OSError as exc:
        log_run(HOOK, "runner_not_started", error=type(exc).__name__)
        return
    finally:
        shutil.rmtree(home, ignore_errors=True)

    rc = proc.returncode
    counts = parse_counts(proc.stdout + proc.stderr)
    result = {0: "pass", 1: "fail"}.get(rc, "error")
    elapsed_s = round(time.monotonic() - started, 1)
    write_json_atomic(STATE_PATH, {
        "src_hash": digest,
        "ran_at": int(time.time()),
        "result": result,
    })
    log_run(
        HOOK, result, exit_code=rc, passed=counts["passed"], failed=counts["failed"],
        errors=counts["errors"], duration_s=elapsed_s, src_files=file_count,
    )


if __name__ == "__main__":
    run_hook(HOOK, body)
