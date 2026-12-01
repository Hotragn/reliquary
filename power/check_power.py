"""Check the Reliquary power files without any third-party package.

Checks:
- plugin.json and mcp.json parse as JSON and match the Agent Plugins 1.0.0
  rules this power uses (required keys, const $schema, allowed keys, types).
- Every skills/<name>/SKILL.md has a frontmatter block with a non-empty name
  and description. The name must equal the folder name.

Run from anywhere: python3 power/check_power.py
Exit code 0 means every check passed, 1 means at least one failed.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

POWER_DIR = Path(__file__).resolve().parent

PLUGIN_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
MCP_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"
PLUGIN_NAME_RE = re.compile(r"^(?!.*(?:--|\.\.))[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
PLUGIN_KEYS = {
    "$schema", "name", "version", "description", "author", "homepage",
    "repository", "license", "keywords", "extensions",
}
AUTHOR_KEYS = {"name", "email", "url"}
SERVER_TYPES = {"stdio", "streamable-http", "sse"}
STDIO_KEYS = {"type", "command", "args", "env", "cwd"}
REMOTE_KEYS = {"type", "url", "headers"}


class Report:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.passes: list[str] = []

    def check(self, ok: bool, label: str, detail: str = "") -> None:
        text = label if not detail else f"{label}: {detail}"
        (self.passes if ok else self.failures).append(text)

    def print(self) -> None:
        for line in self.passes:
            print(f"PASS  {line}")
        for line in self.failures:
            print(f"FAIL  {line}")
        total = len(self.passes) + len(self.failures)
        print(f"\n{len(self.passes)} of {total} checks passed")


def load_json(path: Path, report: Report) -> dict | None:
    rel = path.relative_to(POWER_DIR)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        report.check(False, f"{rel} exists", "file not found")
        return None
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        report.check(False, f"{rel} parses as JSON", type(exc).__name__)
        return None
    report.check(True, f"{rel} parses as JSON")
    if not isinstance(data, dict):
        report.check(False, f"{rel} top level is an object")
        return None
    return data


def check_plugin(path: Path, report: Report) -> None:
    data = load_json(path, report)
    if data is None:
        return
    rel = path.relative_to(POWER_DIR)
    report.check(data.get("$schema") == PLUGIN_SCHEMA, f"{rel} $schema is the 1.0.0 plugin schema")
    extra = set(data) - PLUGIN_KEYS
    report.check(not extra, f"{rel} has no unknown keys", ", ".join(sorted(extra)))
    name = data.get("name")
    report.check(
        isinstance(name, str) and 1 <= len(name) <= 64 and bool(PLUGIN_NAME_RE.match(name)),
        f"{rel} name is a valid plugin name",
        repr(name),
    )
    for key in ("version", "description", "license", "repository"):
        value = data.get(key)
        report.check(isinstance(value, str) and value.strip() != "", f"{rel} has a non-empty {key}")
    author = data.get("author")
    author_ok = (
        isinstance(author, dict)
        and set(author) <= AUTHOR_KEYS
        and isinstance(author.get("name"), str)
        and author["name"].strip() != ""
    )
    report.check(author_ok, f"{rel} author has a name and only allowed keys")
    keywords = data.get("keywords")
    report.check(
        isinstance(keywords, list) and len(keywords) > 0 and all(isinstance(k, str) for k in keywords),
        f"{rel} keywords is a non-empty list of strings",
    )


def check_server(name: str, server: object, rel: str, report: Report) -> None:
    label = f"{rel} server '{name}'"
    if not isinstance(server, dict):
        report.check(False, label, "server entry is not an object")
        return
    kind = server.get("type")
    if kind not in SERVER_TYPES:
        report.check(False, label, f"unknown type {kind!r}")
        return
    if kind == "stdio":
        report.check(set(server) <= STDIO_KEYS, f"{label} has only stdio keys")
        command = server.get("command")
        report.check(isinstance(command, str) and command != "", f"{label} has a command")
        args = server.get("args", [])
        report.check(
            isinstance(args, list) and all(isinstance(a, str) for a in args),
            f"{label} args is a list of strings",
        )
        if "env" in server:
            env = server["env"]
            report.check(
                isinstance(env, dict) and all(isinstance(v, str) for v in env.values()),
                f"{label} env maps strings to strings",
            )
    else:
        report.check(set(server) <= REMOTE_KEYS, f"{label} has only remote keys")
        url = server.get("url")
        report.check(isinstance(url, str) and url != "", f"{label} has a url")


def check_mcp(path: Path, report: Report) -> None:
    data = load_json(path, report)
    if data is None:
        return
    rel = path.relative_to(POWER_DIR)
    report.check(data.get("$schema") == MCP_SCHEMA, f"{rel} $schema is the 1.0.0 MCP schema")
    report.check(set(data) == {"$schema", "mcpServers"}, f"{rel} has only $schema and mcpServers")
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or not servers:
        report.check(False, f"{rel} mcpServers is a non-empty object")
        return
    report.check(True, f"{rel} mcpServers is a non-empty object")
    for name, server in servers.items():
        check_server(name, server, rel.as_posix(), report)


def check_skills(report: Report) -> None:
    skills_dir = POWER_DIR / "skills"
    skill_files = sorted(skills_dir.glob("*/SKILL.md"))
    report.check(len(skill_files) > 0, "skills/ contains at least one SKILL.md")
    for skill in skill_files:
        rel = skill.relative_to(POWER_DIR).as_posix()
        fields = frontmatter(skill)
        if fields is None:
            report.check(False, f"{rel} has a frontmatter block")
            continue
        report.check(True, f"{rel} has a frontmatter block")
        name = fields.get("name", "")
        report.check(name != "", f"{rel} frontmatter has a name")
        report.check(name == skill.parent.name, f"{rel} name matches its folder", repr(name))
        report.check(fields.get("description", "") != "", f"{rel} frontmatter has a description")


def frontmatter(path: Path) -> dict[str, str] | None:
    """Return the simple key: value pairs of the leading frontmatter block, or None."""
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    try:
        end = lines.index("---", 1)
    except ValueError:
        return None
    fields: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip() or line.startswith((" ", "\t", "#")):
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        fields[key.strip()] = value
    return fields


def main() -> int:
    report = Report()
    check_plugin(POWER_DIR / "plugin.json", report)
    check_mcp(POWER_DIR / "mcp.json", report)
    check_skills(report)
    report.print()
    return 0 if not report.failures else 1


if __name__ == "__main__":
    sys.exit(main())
