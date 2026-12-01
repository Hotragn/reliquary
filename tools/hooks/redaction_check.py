"""PostToolUse hook (file write tools): warn about dashes and likely secrets.

Reads the written path from tool_input (path, file_path or filePath), resolves
it inside the git work tree, and scans the file on disk.

- Prose files (docs/, README.md, BUILD_LOG.md, power/, eval/*.md): flags em
  dash, en dash and U+2212 minus sign. The repo rules ban them in prose.
- Every written file: flags likely secrets (AWS access key ids, private key
  headers, ghp_ tokens, long random KEY=value lines).

Warnings go to stderr, one line per finding. Secret values are never printed,
only the file, the line number and the kind of match. The script always exits 0.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import git_root, log_run, parse_payload, payload_cwd, read_stdin_bytes, run_hook  # noqa: E402

HOOK = "redaction-check"
MAX_SCAN_BYTES = 2_000_000
MAX_WARNINGS = 20

DASHES = (
    ("em dash", "\u2014"),
    ("en dash", "\u2013"),
    ("minus sign U+2212", "\u2212"),
)

SECRET_PATTERNS = (
    ("AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("private key header", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("GitHub token (ghp_)", re.compile(r"\bghp_[A-Za-z0-9]{30,}\b")),
    (
        "KEY=value with a long random-looking value",
        re.compile(
            r"^[ \t]*(?:export[ \t]+)?[A-Z][A-Z0-9_]{2,}=['\"]?"
            r"(?=[A-Za-z0-9/+_\-=]*[0-9])(?=[A-Za-z0-9/+_\-=]*[A-Za-z])"
            r"[A-Za-z0-9/+_\-=]{24,}",
            re.MULTILINE,
        ),
    ),
)


def in_prose_scope(rel: Path) -> bool:
    parts = rel.parts
    if parts and parts[0] == "docs" and len(parts) > 1:
        return True
    if rel.as_posix() in ("README.md", "BUILD_LOG.md"):
        return True
    if parts and parts[0] == "power" and len(parts) > 1:
        return True
    return len(parts) == 2 and parts[0] == "eval" and rel.suffix == ".md"


def target_path(tool_input: dict) -> str | None:
    for key in ("path", "file_path", "filePath"):
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def scan(text: str, prose: bool) -> list[tuple[str, str, int]]:
    """Return (kind, label, line number) for each finding. Never includes values."""
    findings: list[tuple[str, str, int]] = []
    if prose:
        for lineno, line in enumerate(text.splitlines(), 1):
            for label, char in DASHES:
                if char in line:
                    findings.append(("dash", label, lineno))
    for label, pattern in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            lineno = text.count("\n", 0, match.start()) + 1
            findings.append(("secret", label, lineno))
    return findings


def body() -> None:
    payload = parse_payload(read_stdin_bytes())
    raw_path = target_path(payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {})
    if raw_path is None:
        log_run(HOOK, "skipped", reason="no_path")
        return
    cwd = payload_cwd(payload)
    root = (git_root(cwd) or cwd).resolve()
    target = Path(raw_path)
    if not target.is_absolute():
        target = cwd / target
    try:
        resolved = target.resolve()
        rel = resolved.relative_to(root)
    except (OSError, ValueError):
        log_run(HOOK, "skipped", reason="outside_workspace")
        return
    if not resolved.is_file():
        log_run(HOOK, "skipped", reason="not_a_file", path=rel.as_posix())
        return
    if resolved.stat().st_size > MAX_SCAN_BYTES:
        log_run(HOOK, "skipped", reason="too_large", path=rel.as_posix())
        return
    data = resolved.read_bytes()
    if b"\x00" in data[:8000]:
        log_run(HOOK, "skipped", reason="binary", path=rel.as_posix())
        return

    text = data.decode("utf-8", errors="replace")
    findings = scan(text, in_prose_scope(rel))
    for kind, label, lineno in findings[:MAX_WARNINGS]:
        if kind == "dash":
            message = f"{label} in prose, use commas, periods, colons or a plain hyphen"
        else:
            message = f"possible secret: {label} (value not shown)"
        print(f"redaction-check: {rel.as_posix()}:{lineno}: {message}", file=sys.stderr)
    if len(findings) > MAX_WARNINGS:
        print(f"redaction-check: {rel.as_posix()}: {len(findings) - MAX_WARNINGS} more findings", file=sys.stderr)

    counts: dict[str, int] = {}
    for kind, label, _ in findings:
        counts[label] = counts.get(label, 0) + 1
    result = "flagged" if findings else "clean"
    log_run(HOOK, result, path=rel.as_posix(), findings=counts)


if __name__ == "__main__":
    run_hook(HOOK, body)
