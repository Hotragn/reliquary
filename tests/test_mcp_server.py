"""Tests for the stdio MCP server.

All data is synthetic and RELIQUARY_HOME points at a tmp path.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import reliquary
from reliquary import manifest, mcp_server, store

TOOL_NAMES = ["list_graves", "show_manifest", "preview_restore", "restore"]


def rpc(*messages) -> list[dict]:
    """Feed messages (dicts or raw strings) through the loop and return the responses."""
    lines = [m if isinstance(m, str) else json.dumps(m) for m in messages]
    out = io.StringIO()
    mcp_server.serve(io.StringIO("\n".join(lines) + "\n"), out)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def call(name: str, arguments: dict | None = None, req_id: int = 1) -> dict:
    params: dict = {"name": name}
    if arguments is not None:
        params["arguments"] = arguments
    (resp,) = rpc({"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": params})
    return resp


def tool_payload(resp: dict) -> dict:
    assert "error" not in resp, resp
    assert resp["result"]["isError"] is False
    return json.loads(resp["result"]["content"][0]["text"])


def make_grave(
    workspace: Path,
    files: dict[str, bytes],
    event_id: str,
    created_at: str = "2026-01-01T00:00:00+00:00",
    status: manifest.Status = manifest.Status.PROTECTED,
) -> manifest.Manifest:
    """Write blobs and a Manifest for synthetic files, without using the hook."""
    captured = [
        manifest.CapturedFile(
            path=rel, digest=store.write_blob(data), size=len(data), mode=0o644, mtime=created_at
        )
        for rel, data in files.items()
    ]
    reasons = [manifest.no_candidates_reason()] if status is manifest.Status.NOTHING_AT_RISK else []
    m = manifest.Manifest(
        event_id=event_id,
        created_at=created_at,
        command="rm -rf build",
        workspace=str(workspace),
        status=status,
        pattern_ids=["rm"],
        status_reasons=reasons,
        captured_files=captured,
    )
    manifest.write(m)
    return m


@pytest.fixture
def workspace(tmp_path: Path, reliquary_home: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


# --- protocol shapes -----------------------------------------------------


def test_initialize_shape(reliquary_home):
    (resp,) = rpc(
        {"jsonrpc": "2.0", "id": 7, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
    )
    assert resp == {
        "jsonrpc": "2.0",
        "id": 7,
        "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "reliquary", "version": reliquary.__version__},
        },
    }


def test_tools_list_has_exactly_four_tools_with_schemas(reliquary_home):
    (resp,) = rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tools = resp["result"]["tools"]
    assert [t["name"] for t in tools] == TOOL_NAMES
    for tool in tools:
        assert isinstance(tool["description"], str) and tool["description"]
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert isinstance(schema["properties"], dict)
    by_name = {t["name"]: t["inputSchema"] for t in tools}
    assert by_name["list_graves"].get("required") is None
    for name in ("show_manifest", "preview_restore", "restore"):
        assert by_name[name]["required"] == ["event_id"]
    assert by_name["list_graves"]["properties"]["status"]["enum"] == [s.value for s in manifest.Status]
    assert by_name["restore"]["properties"]["overwrite"]["default"] is False
    for name in ("preview_restore", "restore"):
        flag = by_name[name]["properties"]["replace_committed"]
        assert flag["type"] == "boolean" and flag["default"] is False
        assert "HEAD" in flag["description"]


def test_restore_tool_descriptions_guide_an_agent_to_replace_committed(reliquary_home):
    (resp,) = rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    text = {t["name"]: t["description"] for t in resp["result"]["tools"]}
    for name in ("preview_restore", "restore"):
        d = text[name]
        for needle in ("replace_committed", "git reset --hard", "git checkout", "last commit", "target_exists"):
            assert needle in d, (name, needle)
        assert "file bytes only" in d
    assert "preview_restore" in text["restore"] and "byte-identical" in text["restore"]
    assert "saved first" in text["restore"] and "still refused" in text["restore"]
    assert "Nothing is written" in text["preview_restore"]
    for name in ("preview_restore", "restore"):
        d = text[name]
        assert "current_file_matches_head" in d and "NOT the captured copy" in d
        assert "deprecated alias" in d and "matches_head is a deprecated alias" in d
        assert "uncommitted version" in d and "committed version" in d


def test_unknown_method_is_32601(reliquary_home):
    (resp,) = rpc({"jsonrpc": "2.0", "id": 3, "method": "no/such"})
    assert resp["id"] == 3
    assert resp["error"]["code"] == -32601


def test_invalid_json_is_32700_and_loop_continues(reliquary_home):
    responses = rpc("{not json", {"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert responses[0]["error"]["code"] == -32700
    assert responses[0]["id"] is None
    assert responses[1] == {"jsonrpc": "2.0", "id": 2, "result": {}}


def test_notifications_get_no_response(reliquary_home):
    responses = rpc(
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "method": "no/such"},
        {"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert [r["id"] for r in responses] == [1]


# --- tools ---------------------------------------------------------------


def test_list_graves_newest_first_with_filter_and_limit(workspace):
    make_grave(workspace, {"a.txt": b"one"}, "20260101T000000000000000Z-aaaaaaaa")
    make_grave(
        workspace, {}, "20260102T000000000000000Z-bbbbbbbb",
        created_at="2026-01-02T00:00:00+00:00", status=manifest.Status.NOTHING_AT_RISK,
    )
    data = tool_payload(call("list_graves", {"workspace": str(workspace)}))
    assert [g["event_id"] for g in data["graves"]] == [
        "20260102T000000000000000Z-bbbbbbbb",
        "20260101T000000000000000Z-aaaaaaaa",
    ]
    nothing, protected = data["graves"]
    assert nothing["status"] == "NOTHING_AT_RISK"
    assert nothing["text"] == manifest.NOTHING_AT_RISK_TEXT
    assert nothing["restorable_count"] == 0
    assert protected["restorable_count"] == 1 and protected["captured_count"] == 1
    assert "text" not in protected

    only = tool_payload(call("list_graves", {"workspace": str(workspace), "status": "PROTECTED"}))
    assert [g["status"] for g in only["graves"]] == ["PROTECTED"]
    limited = tool_payload(call("list_graves", {"workspace": str(workspace), "limit": 1}))
    assert len(limited["graves"]) == 1


def test_list_graves_defaults_to_server_cwd(workspace, monkeypatch):
    make_grave(workspace, {"a.txt": b"x"}, "20260101T000000000000000Z-aaaaaaaa")
    monkeypatch.chdir(workspace)
    data = tool_payload(call("list_graves"))
    assert [g["event_id"] for g in data["graves"]] == ["20260101T000000000000000Z-aaaaaaaa"]


@pytest.mark.parametrize(
    "tool,args",
    [
        ("list_graves", {"status": "BOGUS"}),
        ("list_graves", {"limit": "5"}),
        ("list_graves", {"limit": -1}),
        ("list_graves", {"workspace": 3}),
        ("show_manifest", {}),
        ("show_manifest", {"event_id": 5}),
        ("preview_restore", {"event_id": "x", "paths": "a.txt"}),
        ("restore", {"event_id": "x", "overwrite": "yes"}),
        ("restore", {"event_id": "x", "replace_committed": "yes"}),
        ("preview_restore", {"event_id": "x", "replace_committed": 1}),
        ("restore", {"event_id": "x", "paths": [1]}),
        ("no_such_tool", {}),
    ],
)
def test_invalid_arguments_are_32602(reliquary_home, tool, args):
    resp = call(tool, args)
    assert resp["error"]["code"] == -32602


def test_tools_call_without_name_is_32602(reliquary_home):
    (resp,) = rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {}})
    assert resp["error"]["code"] == -32602


def test_show_manifest_and_unknown_event(workspace):
    make_grave(workspace, {"a.txt": b"one"}, "20260101T000000000000000Z-aaaaaaaa")
    data = tool_payload(call("show_manifest", {"event_id": "20260101T000000000000000Z-aaaaaaaa"}))
    assert data["manifest"]["status"] == "PROTECTED"
    assert data["manifest"]["captured_files"][0]["path"] == "a.txt"
    assert data["restorable_count"] == 1

    resp = call("show_manifest", {"event_id": "nope"})
    assert resp["result"]["isError"] is True
    assert "nope" in resp["result"]["content"][0]["text"]


def test_show_manifest_nothing_at_risk_uses_shared_text(workspace):
    make_grave(workspace, {}, "20260101T000000000000000Z-cccccccc", status=manifest.Status.NOTHING_AT_RISK)
    data = tool_payload(call("show_manifest", {"event_id": "20260101T000000000000000Z-cccccccc"}))
    assert data["text"] == manifest.NOTHING_AT_RISK_TEXT
    assert data["restorable_count"] == 0


def test_preview_then_restore_round_trip_and_refusal(workspace):
    event_id = "20260101T000000000000000Z-aaaaaaaa"
    payload = b"synthetic bytes \x00\x01"
    make_grave(workspace, {"sub/a.bin": payload}, event_id)

    preview = tool_payload(call("preview_restore", {"event_id": event_id}))
    assert preview["is_preview"] is True
    assert preview["entries"][0]["outcome"] == "restored_verified"
    assert preview["entries"][0]["verified"] is None
    assert not (workspace / "sub" / "a.bin").exists()
    assert manifest.read(event_id).restore_records == []

    done = tool_payload(call("restore", {"event_id": event_id}))
    assert done["entries"][0]["outcome"] == "restored_verified"
    assert done["entries"][0]["verified"] is True
    assert done["recorded"] is True
    assert done["verification_scope_note"] == manifest.VERIFICATION_SCOPE_NOTE
    assert (workspace / "sub" / "a.bin").read_bytes() == payload
    assert len(manifest.read(event_id).restore_records) == 1

    again = tool_payload(call("restore", {"event_id": event_id}))
    assert again["entries"][0]["outcome"] == "refused_exists"
    assert (workspace / "sub" / "a.bin").read_bytes() == payload


def test_replace_committed_is_passed_through_and_works_end_to_end(git_repo, monkeypatch):
    event_id = "20260101T000000000000000Z-eeeeeeee"
    head, edit = b"committed bytes\n", b"captured edit bytes\n"
    git_repo.commit_files({"a.txt": head})
    make_grave(git_repo.path, {"a.txt": edit}, event_id)

    # The default refuses the existing file.
    default = tool_payload(call("restore", {"event_id": event_id}))
    assert default["entries"][0]["outcome_reason"] == "target_exists"
    assert default["replace_committed"] is False and default["head_note"] is None

    seen = []
    real = mcp_server.restore.restore
    monkeypatch.setattr(
        mcp_server.restore, "restore",
        lambda event_id, paths=None, overwrite=False, replace_committed=False: (
            seen.append((paths, overwrite, replace_committed)) or real(event_id, paths, overwrite, replace_committed)
        ),
    )

    preview = tool_payload(call("preview_restore", {"event_id": event_id, "replace_committed": True}))
    assert preview["is_preview"] is True and preview["replace_committed"] is True
    entry = preview["entries"][0]
    assert entry["current_file_matches_head"] is True and entry["outcome"] == "restored_verified" and entry["verified"] is None
    assert entry["matches_head"] is True  # deprecated alias, same value
    assert preview["head_note"].startswith("The file on disk now is identical to the last commit.")
    assert preview["identical_to_head"] == ["a.txt"]
    assert preview["head_note"] == manifest.IDENTICAL_TO_HEAD_NOTE
    assert (git_repo.path / "a.txt").read_bytes() == head

    done = tool_payload(call("restore", {"event_id": event_id, "replace_committed": True}))
    assert seen == [(None, False, True)]
    assert done["entries"][0]["outcome"] == "restored_verified" and done["entries"][0]["verified"] is True
    assert done["entries"][0]["replace_committed_used"] is True and done["recorded"] is True
    assert (git_repo.path / "a.txt").read_bytes() == edit
    assert store.read_blob(done["entries"][0]["displaced_blob"]) == head


def test_restore_nothing_at_risk(workspace):
    event_id = "20260101T000000000000000Z-dddddddd"
    make_grave(workspace, {}, event_id, status=manifest.Status.NOTHING_AT_RISK)
    data = tool_payload(call("restore", {"event_id": event_id}))
    assert data["entries"] == []
    assert data["note"] == manifest.NOTE_NOTHING_TO_RESTORE
    assert data["text"] == manifest.NOTHING_TO_RESTORE_TEXT


def test_tool_exception_becomes_error_result_without_details(workspace, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("secret file content here")

    monkeypatch.setattr(mcp_server.restore, "restore", boom)
    resp = call("restore", {"event_id": "whatever"})
    assert resp["result"]["isError"] is True
    text = resp["result"]["content"][0]["text"]
    assert "RuntimeError" in text
    assert "secret" not in text


# --- subprocess smoke test -----------------------------------------------


def test_stdio_subprocess_smoke(tmp_path: Path):
    env = dict(os.environ)
    env["RELIQUARY_HOME"] = str(tmp_path / "home")
    src = Path(reliquary.__file__).resolve().parent.parent
    env["PYTHONPATH"] = str(src) + os.pathsep + env.get("PYTHONPATH", "")
    requests = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            "garbage",
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-m", "reliquary.mcp_server"],
        input=requests + "\n",
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=30,
    )
    assert proc.returncode == 0
    responses = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [r["id"] for r in responses] == [1, None, 2]
    assert responses[1]["error"]["code"] == -32700
    assert [t["name"] for t in responses[2]["result"]["tools"]] == TOOL_NAMES
