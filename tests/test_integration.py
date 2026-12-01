"""End to end: hook subprocess, real git clean, MCP restore, then CLI restore.

Everything runs in subprocesses against a temp git repo with a tmp HOME and a
tmp RELIQUARY_HOME. Only synthetic file names and contents are used.
"""

from __future__ import annotations

import base64
import io
import itertools
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from reliquary import cli, mcp_server, store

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


# --- property tests across the output surfaces and the Store ------------

_HEX = st.text(alphabet="0123456789abcdef", min_size=16, max_size=24)
_EXAMPLE_COUNTER = itertools.count()
_EXAMPLE_SETTINGS = dict(deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])


def _hook_payload(cwd: Path, command: str) -> dict:
    return {
        "hook_event_name": "PreToolUse",
        "cwd": str(cwd),
        "session_id": "synthetic-session",
        "tool_name": "execute_bash",
        "tool_input": {"command": command, "cwd": None},
    }


def _prepare_example(git_repo, tmp_path: Path, monkeypatch) -> int:
    """Fresh Store, tmp HOME, and a repo reset to its single commit. Returns the example number."""
    n = next(_EXAMPLE_COUNTER)
    (tmp_path / "home").mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("RELIQUARY_HOME", str(tmp_path / f"rh{n}"))
    monkeypatch.chdir(git_repo.path)
    if not git_repo.git("ls-files").strip():
        git_repo.commit_files({"tracked.txt": "base\n"})
    git_repo.git("reset", "--hard", "-q")
    git_repo.git("clean", "-fdq")
    return n


def _cli_text(capsys, *argv: str) -> tuple[int, str]:
    capsys.readouterr()
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def _mcp_text(calls: list[tuple[str, dict]]) -> str:
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}})
        for i, (name, args) in enumerate(calls, start=1)
    ]
    out = io.StringIO()
    mcp_server.serve(io.StringIO("\n".join(lines) + "\n"), out)
    return out.getvalue()


def _event_ids() -> list[str]:
    return sorted(p.stem for p in store.manifests_dir().glob("*.json"))


def _store_files() -> set[str]:
    """Every manifest and blob file currently in the Store."""
    root = store.store_root()
    found = set()
    for sub in (store.manifests_dir(), store.blobs_dir()):
        if sub.is_dir():
            found.update(str(p.relative_to(root)) for p in sub.rglob("*") if p.is_file())
    return found


# Feature: reliquary-core, Property 67: No file contents ever appear in any output surface
@settings(max_examples=10, **_EXAMPLE_SETTINGS)
@given(token_a=_HEX, token_b=_HEX)
def test_property_67_no_file_contents_in_any_output_surface(
    git_repo, tmp_path, monkeypatch, capsys, run_hook, token_a, token_b
):
    """**Validates: Requirements 2.7, 12.2, 14.1, 14.2**"""
    _prepare_example(git_repo, tmp_path, monkeypatch)
    repo = git_repo.path
    marker_a = b"QZX-SECRET-A-" + token_a.encode()  # tracked file, modified
    marker_b = b"QZX-SECRET-B-" + token_b.encode()  # untracked file
    (repo / "tracked.txt").write_bytes(marker_a)
    (repo / "notes").mkdir()
    (repo / "notes" / "m.txt").write_bytes(marker_b)

    surfaces: list[str] = []  # everything a person or an agent could see

    # Hook: both patterns, then the real destructive commands in the temp repo only.
    for command in ("git clean -fd", "git reset --hard"):
        result = run_hook(_hook_payload(repo, command))
        assert result.exit_code == 0
        assert result.stdout == ""
        surfaces += [result.stdout, result.stderr]
    git_repo.git("clean", "-fdq")
    git_repo.git("reset", "--hard", "-q")
    first, second = _event_ids()  # first: git clean (marker_b), second: git reset (marker_a)

    # CLI: list, show, restore (preview, real, refused, replace-committed), error paths.
    for argv in (
        ["list"],
        ["list", "--json"],
        ["show", first],
        ["show", second, "--json"],
        ["restore", first, "--preview"],
        ["restore", first],
        ["restore", first],
        ["restore", second, "--preview", "--replace-committed"],
        ["restore", second, "--replace-committed"],
        ["restore", "no-such-event"],
        ["prune", "--older-than", "0"],
    ):
        _, text = _cli_text(capsys, *argv)
        surfaces.append(text)
    assert (repo / "notes" / "m.txt").read_bytes() == marker_b  # the content really was captured
    assert (repo / "tracked.txt").read_bytes() == marker_a

    # MCP: every tool, including failures.
    surfaces.append(
        _mcp_text(
            [
                ("list_graves", {}),
                ("show_manifest", {"event_id": first}),
                ("show_manifest", {"event_id": "no-such-event"}),
                ("preview_restore", {"event_id": second, "overwrite": True}),
                ("restore", {"event_id": second, "overwrite": True}),
                ("restore", {"event_id": first, "replace_committed": True}),
                ("restore", {"event_id": "no-such-event"}),
            ]
        )
    )

    # Stored text: manifests, the fallback record and any other non-blob file in the Store.
    root = store.store_root()
    for p in root.rglob("*"):
        if p.is_file() and store.BLOBS_DIRNAME not in p.relative_to(root).parts:
            surfaces.append(p.read_text("utf-8", errors="replace"))

    text = "\n".join(surfaces)
    lowered = text.lower()
    for marker in (marker_a, marker_b):
        assert marker.decode() not in text
        assert marker.hex() not in lowered
        assert base64.b64encode(marker).decode() not in text
        assert base64.urlsafe_b64encode(marker).decode() not in text
    assert "QZX-SECRET" not in text


_STORE_OPS = [
    "hook_clean",
    "hook_reset",
    "destroy",
    "restore_default",
    "restore_overwrite",
    "restore_replace",
    "cli_list",
    "cli_show",
    "cli_restore_preview",
    "cli_prune_preview",
    "mcp_list",
    "mcp_show",
    "mcp_preview",
    "mcp_restore_replace",
    "mcp_restore_overwrite",
]


# Feature: reliquary-core, Property 69: Only prune ever shrinks the Store
@settings(max_examples=12, **_EXAMPLE_SETTINGS)
@given(ops=st.lists(st.sampled_from(_STORE_OPS), min_size=1, max_size=8))
def test_property_69_only_prune_confirm_shrinks_the_store(git_repo, tmp_path, monkeypatch, capsys, run_hook, ops):
    """**Validates: Requirements 22.6, 27.5**"""
    n = _prepare_example(git_repo, tmp_path, monkeypatch)
    repo = git_repo.path
    (repo / "tracked.txt").write_bytes(f"edited tracked {n}\n".encode())
    (repo / "untracked.txt").write_bytes(f"untracked {n}\n".encode())

    def latest() -> str:
        ids = _event_ids()
        return ids[-1] if ids else "no-such-event"

    def run_op(op: str) -> None:
        if op == "hook_clean":
            run_hook(_hook_payload(repo, "git clean -fd"))
        elif op == "hook_reset":
            run_hook(_hook_payload(repo, "git reset --hard"))
        elif op == "destroy":  # the real destructive commands, temp repo only
            git_repo.git("clean", "-fdq")
            git_repo.git("reset", "--hard", "-q")
        elif op.startswith("restore_"):
            flag = {"default": [], "overwrite": ["--overwrite"], "replace": ["--replace-committed"]}[op[8:]]
            _cli_text(capsys, "restore", latest(), *flag)
        elif op == "cli_list":
            _cli_text(capsys, "list", "--all")
        elif op == "cli_show":
            _cli_text(capsys, "show", latest())
        elif op == "cli_restore_preview":
            _cli_text(capsys, "restore", latest(), "--preview", "--replace-committed")
        elif op == "cli_prune_preview":
            _cli_text(capsys, "prune", "--older-than", "0")
            _cli_text(capsys, "prune", "--confirm")  # missing --older-than, must delete nothing
        elif op == "mcp_list":
            _mcp_text([("list_graves", {})])
        elif op == "mcp_show":
            _mcp_text([("show_manifest", {"event_id": latest()})])
        elif op == "mcp_preview":
            _mcp_text([("preview_restore", {"event_id": latest(), "replace_committed": True})])
        elif op == "mcp_restore_replace":
            _mcp_text([("restore", {"event_id": latest(), "replace_committed": True})])
        elif op == "mcp_restore_overwrite":
            _mcp_text([("restore", {"event_id": latest(), "overwrite": True})])
        else:
            raise AssertionError(op)

    for op in ops:
        before = _store_files()
        run_op(op)
        lost = before - _store_files()
        assert not lost, f"{op} removed store files: {sorted(lost)}"

    # Make sure there is something to prune, then show that only prune --confirm removes it.
    run_hook(_hook_payload(repo, "git clean -fd"))
    before = _store_files()
    assert before
    code, _ = _cli_text(capsys, "prune", "--older-than", "0")
    assert code == 0 and _store_files() == before  # a preview deletes nothing
    code, _ = _cli_text(capsys, "prune", "--older-than", "0", "--confirm")
    assert code == 0
    assert _store_files() < before  # strictly fewer files: prune --confirm is what shrinks the Store
    assert not _event_ids()
