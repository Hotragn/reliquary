"""End to end: hook subprocess, real git clean, MCP restore, then CLI restore.

Everything runs in subprocesses against a temp git repo with a tmp HOME and a
tmp RELIQUARY_HOME. Only synthetic file names and contents are used.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SRC = str(Path(__file__).resolve().parent.parent / "src")

FILES = {
    "notes/todo.md": b"synthetic todo\n",
    "scratch.bin": bytes(range(256)),
    "deep/er/empty.txt": b"",
}


def _env(git_repo, tmp_path: Path) -> dict[str, str]:
    env = dict(git_repo.env)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env["HOME"] = str(home)
    env["PYTHONPATH"] = SRC
    return env


def _run(args: list[str], env: dict[str, str], cwd: Path, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd),
        timeout=60,
    )


def _mcp(env: dict[str, str], cwd: Path, calls: list[tuple[str, dict]]) -> list[dict]:
    """Send initialize, tools/list and the given tools/call requests, return decoded replies."""
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    for i, (name, arguments) in enumerate(calls, start=3):
        msgs.append(
            {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        )
    proc = _run(["-m", "reliquary.mcp_server"], env, cwd, "\n".join(json.dumps(m) for m in msgs) + "\n")
    assert proc.returncode == 0, proc.stderr
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    replies = [json.loads(ln) for ln in lines]  # every stdout line must be JSON-RPC
    assert all(r["jsonrpc"] == "2.0" for r in replies)
    return replies


def _payload(cwd: Path) -> dict:
    return {
        "hook_event_name": "PreToolUse",
        "cwd": str(cwd),
        "session_id": "synthetic-session",
        "tool_name": "execute_bash",
        "tool_input": {"command": "git clean -fd", "cwd": None},
    }


def _tool_json(reply: dict) -> dict:
    result = reply["result"]
    assert result["isError"] is False
    return json.loads(result["content"][0]["text"])


def _assert_restored(repo_path: Path) -> None:
    for rel, content in FILES.items():
        assert (repo_path / rel).read_bytes() == content, rel


def _assert_all_verified(entries: list[dict], summary: dict) -> None:
    assert len(entries) == len(FILES)
    assert {e["path"] for e in entries} == set(FILES)
    for e in entries:
        assert e["outcome"] == "restored_verified"
        assert e["verified"] is True
    assert summary["restored_verified"] == len(FILES)


def test_hook_mcp_and_cli_round_trip(git_repo, tmp_path):
    git_repo.commit_files({"tracked.txt": "kept\n"})
    git_repo.write(FILES)
    env = _env(git_repo, tmp_path)
    repo = git_repo.path

    # 1. Capture through the real hook entry point as a subprocess.
    hook = _run(["-m", "reliquary.hook"], env, repo, json.dumps(_payload(repo)))
    assert hook.returncode == 0
    assert hook.stdout == ""

    # 2. Run the real destructive command inside the temp repo only.
    git_repo.git("clean", "-fd")
    for rel in FILES:
        assert not (repo / rel).exists()
    assert (repo / "tracked.txt").exists()

    # 3. Find the grave over MCP.
    replies = _mcp(env, repo, [("list_graves", {})])
    assert replies[0]["result"]["serverInfo"]["name"] == "reliquary"
    tool_names = {t["name"] for t in replies[1]["result"]["tools"]}
    assert tool_names == {"list_graves", "show_manifest", "preview_restore", "restore"}
    graves = _tool_json(replies[2])["graves"]
    assert len(graves) == 1
    grave = graves[0]
    assert grave["status"] == "PROTECTED"
    assert grave["pattern_ids"] == ["git_clean"]
    assert grave["captured_count"] == len(FILES)
    event_id = grave["event_id"]

    # 4. Show, preview, then restore over MCP.
    replies = _mcp(
        env,
        repo,
        [("show_manifest", {"event_id": event_id}), ("preview_restore", {"event_id": event_id})],
    )
    shown = _tool_json(replies[2])
    assert shown["restorable_count"] == len(FILES)
    assert shown["manifest"]["event_id"] == event_id

    preview = _tool_json(replies[3])
    assert preview["is_preview"] is True
    assert all(e["outcome"] == "restored_verified" and e["verified"] is None for e in preview["entries"])
    for rel in FILES:  # a preview writes nothing
        assert not (repo / rel).exists()

    replies = _mcp(env, repo, [("restore", {"event_id": event_id})])
    restored = _tool_json(replies[2])
    assert restored["recorded"] is True
    assert restored["all_selected_verified"] is True
    _assert_all_verified(restored["entries"], restored["summary"])
    _assert_restored(repo)

    # 5. Remove the restored files again and restore the same event through the CLI.
    for rel in FILES:
        (repo / rel).unlink()
    cli = _run(["-m", "reliquary", "restore", event_id], env, repo)
    assert cli.returncode == 0, cli.stderr
    assert "restored_verified=3" in cli.stdout
    assert "verified" in cli.stdout
    for rel in FILES:
        assert rel in cli.stdout
    _assert_restored(repo)

    # 6. The manifest holds both restore records, each fully verified.
    shown = _tool_json(_mcp(env, repo, [("show_manifest", {"event_id": event_id})])[2])
    records = shown["manifest"]["restore_records"]
    assert len(records) == 2
    for record in records:
        _assert_all_verified(record["entries"], record["summary"])
