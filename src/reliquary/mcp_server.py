"""Stdio MCP server: a thin JSON-RPC 2.0 wrapper over manifest.py and restore.py.

Hook stdout is not shown to the agent in kiro-cli 3.8.0 (V3), so recovery goes
through this server. It reads newline-delimited JSON-RPC 2.0 requests from
stdin and writes newline-delimited JSON-RPC 2.0 messages to stdout, and
nothing else. Run it with ``python -m reliquary.mcp_server``.

Tools: ``list_graves``, ``show_manifest``, ``preview_restore``, ``restore``.
No tool deletes a Manifest or a Blob. There is no restore logic in this
module: ``preview_restore`` and ``restore`` call ``restore.preview`` and
``restore.restore`` and return their result.

Output rules:
- Responses carry paths, sizes, digests, counts, command text, timestamps,
  Status values and reason codes. Never file contents.
- A tool that raises becomes a tool result with ``isError`` true and a message
  built from the error class, an Event_Id or a path, and a fixed reason.
- SHA-256 verifies file bytes only. Permissions, ownership and timestamps are
  not verified. Tested on kiro-cli 3.8.0 (V3) on Linux only.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from typing import Any, Callable, TextIO

from . import __version__, manifest, restore

SERVER_NAME = "reliquary"
PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")

# JSON-RPC 2.0 error codes.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

_MAX_ID_TEXT = 80


class _InvalidParams(Exception):
    """Tool arguments are missing or have the wrong type. Becomes error -32602."""


# ---------------------------------------------------------------------------
# Tool definitions
# ---------------------------------------------------------------------------

_STATUS_VALUES = [s.value for s in manifest.Status]

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_graves",
        "description": (
            "List the graves (one per destructive shell command that Reliquary saw) of a "
            "workspace, newest first, with Status, reasons and file counts. A grave with "
            "Status NOTHING_AT_RISK captured nothing and has nothing to restore."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {
                    "type": "string",
                    "description": "Workspace path. Defaults to the working directory of the server.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 0,
                    "default": manifest.DEFAULT_LIST_LIMIT,
                    "description": "Maximum number of graves to return.",
                },
                "status": {
                    "type": "string",
                    "enum": _STATUS_VALUES,
                    "description": "Return only graves with this Status.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "show_manifest",
        "description": "Show the full manifest of one grave: captured files, skipped files with reasons, and restore history.",
        "inputSchema": {
            "type": "object",
            "properties": {"event_id": {"type": "string", "description": "Event_Id of the grave."}},
            "required": ["event_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "preview_restore",
        "description": (
            "Predict what a restore would do for each file, without writing anything. "
            "The default refuses every existing file (target_exists). After git reset --hard or "
            "git checkout the lost edits are captured but the files still exist with their "
            "committed content, so call this with replace_committed true to see which existing "
            "files are byte-identical to the last commit. Each entry reports "
            "current_file_matches_head. It describes the file that is on disk now, NOT the "
            "captured copy, which holds your uncommitted version. When it is true the file on "
            "disk is identical to the last commit, the captured copy holds the uncommitted "
            "version, restoring with replace_committed swaps them, and the committed version "
            "stays in git. Those files "
            "can then be restored with restore and replace_committed true. Files that differ "
            "from the last commit, are not in it, or cannot be checked are still refused, and "
            "links and directories are always refused. Nothing is written by this tool. "
            "current_file_matches_head is reported for every existing regular file, and null "
            "means not checked or git could not answer. matches_head is a deprecated alias of "
            "current_file_matches_head with the same value and will be removed in the next "
            "version. Verification covers file bytes only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string", "description": "Event_Id of the grave."},
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Workspace-relative paths to restore. Defaults to every captured file.",
                },
                "overwrite": {
                    "type": "boolean",
                    "default": False,
                    "description": "Predict the overwrite case.",
                },
                "replace_committed": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Predict replacing existing regular files that are byte-identical to "
                        "the last commit (git HEAD). Does not allow any other overwrite."
                    ),
                },
            },
            "required": ["event_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "restore",
        "description": (
            "Restore captured files of a grave into the original workspace. The default refuses "
            "every existing file (target_exists). After git reset --hard or git checkout the "
            "files exist with their committed content, so first call preview_restore with "
            "replace_committed true to see which files match the last commit, then call restore "
            "with replace_committed true. That replaces only files that are byte-identical to the "
            "last commit (git HEAD), the current bytes are saved first, and everything else is "
            "still refused. Each entry reports current_file_matches_head, which describes the "
            "file that is on disk now and NOT the captured copy (the captured copy holds your "
            "uncommitted version); true means the file on disk is identical to the last commit, "
            "so restoring swaps it for the captured version and the committed version stays in "
            "git. matches_head is a deprecated alias of current_file_matches_head and will be "
            "removed in the next version. overwrite true replaces any existing regular file (bytes saved "
            "first) and should be used only on purpose. Each restored file is checked against its "
            "SHA-256 digest (file bytes only; permissions, ownership and timestamps are not "
            "verified)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string", "description": "Event_Id of the grave."},
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Workspace-relative paths to restore. Defaults to every captured file.",
                },
                "overwrite": {
                    "type": "boolean",
                    "default": False,
                    "description": "Allow replacing any existing regular file.",
                },
                "replace_committed": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Allow replacing an existing regular file only if it is byte-identical to "
                        "the last commit (git HEAD). The current bytes are saved first. Files that "
                        "differ from the last commit are still refused."
                    ),
                },
            },
            "required": ["event_id"],
            "additionalProperties": False,
        },
    },
]


# ---------------------------------------------------------------------------
# Argument validation
# ---------------------------------------------------------------------------


def _opt_str(args: dict, key: str) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _InvalidParams(f"argument '{key}' must be a string")
    return value


def _req_event_id(args: dict) -> str:
    value = args.get("event_id")
    if not isinstance(value, str) or not value:
        raise _InvalidParams("argument 'event_id' is required and must be a non-empty string")
    return value


def _opt_paths(args: dict) -> list[str] | None:
    value = args.get("paths")
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
        raise _InvalidParams("argument 'paths' must be an array of strings")
    return list(value)


def _opt_flag(args: dict, key: str) -> bool:
    value = args.get(key)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise _InvalidParams(f"argument '{key}' must be a boolean")
    return value


# ---------------------------------------------------------------------------
# Tool handlers. Each validates, then returns a zero-argument callable that runs.
# ---------------------------------------------------------------------------


def _grave_summary(m: manifest.Manifest) -> dict:
    status = manifest.Status(m.status)
    out: dict[str, Any] = {
        "event_id": m.event_id,
        "created_at": m.created_at,
        "command": m.command,
        "status": status.value,
        "status_reasons": [manifest._status_reason_to_dict(r) for r in m.status_reasons],
        "pattern_ids": list(m.pattern_ids),
        "workspace": m.workspace,
        "captured_count": len(m.captured_files),
        "skipped_count": len(m.skipped_files),
        "restorable_count": 0 if status is manifest.Status.NOTHING_AT_RISK else len(m.captured_files),
    }
    if status is manifest.Status.NOTHING_AT_RISK:
        out["text"] = manifest.NOTHING_AT_RISK_TEXT
    return out


def _prepare_list_graves(args: dict) -> Callable[[], dict]:
    workspace = _opt_str(args, "workspace")
    status = _opt_str(args, "status")
    if status is not None and status not in _STATUS_VALUES:
        raise _InvalidParams("argument 'status' must be one of " + ", ".join(_STATUS_VALUES))
    limit = args.get("limit", manifest.DEFAULT_LIST_LIMIT)
    if limit is None:
        limit = manifest.DEFAULT_LIST_LIMIT
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise _InvalidParams("argument 'limit' must be a non-negative integer")

    def run() -> dict:
        ws = workspace if workspace is not None else manifest.workspace_for(os.getcwd())
        graves, errors = manifest.list_graves_and_errors(ws, status, limit)
        return {
            "workspace": ws,
            "graves": [_grave_summary(g) for g in graves],
            "unreadable": [{"path": e.path, "reason": e.reason} for e in errors],
        }

    return run


def _prepare_show_manifest(args: dict) -> Callable[[], dict]:
    event_id = _req_event_id(args)

    def run() -> dict:
        m = manifest.read(event_id)
        summary = _grave_summary(m)
        out: dict[str, Any] = {
            "manifest": manifest.manifest_to_dict(m),
            "restorable_count": summary["restorable_count"],
        }
        if "text" in summary:
            out["text"] = summary["text"]
        return out

    return run


def _prepare_restore_call(args: dict, execute: bool) -> Callable[[], dict]:
    event_id = _req_event_id(args)
    paths = _opt_paths(args)
    overwrite = _opt_flag(args, "overwrite")
    replace_committed = _opt_flag(args, "replace_committed")

    def run() -> dict:
        fn = restore.restore if execute else restore.preview
        result = fn(event_id, paths, overwrite, replace_committed)
        out = result.to_dict()
        if result.note == manifest.NOTE_NOTHING_TO_RESTORE:
            out["text"] = manifest.NOTHING_TO_RESTORE_TEXT
        return out

    return run


_PREPARERS: dict[str, Callable[[dict], Callable[[], dict]]] = {
    "list_graves": _prepare_list_graves,
    "show_manifest": _prepare_show_manifest,
    "preview_restore": lambda a: _prepare_restore_call(a, execute=False),
    "restore": lambda a: _prepare_restore_call(a, execute=True),
}


def _short(text: str) -> str:
    return text if len(text) <= _MAX_ID_TEXT else text[: _MAX_ID_TEXT - 3] + "..."


def _error_message(exc: BaseException) -> str:
    """A failure message limited to an error class, an Event_Id or a path, and a fixed reason."""
    if isinstance(exc, manifest.ManifestNotFoundError):
        return f"no manifest for event id {_short(repr(exc.event_id))}"
    if isinstance(exc, manifest.ManifestParseError):
        return f"manifest could not be read: {exc.path}: {exc.reason}"
    return f"tool failed: {type(exc).__name__}"


def _text_result(text: str, is_error: bool) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def call_tool(name: str, arguments: Any) -> dict:
    """Run one tool and return an MCP tool result.

    Raises ``_InvalidParams`` for an unknown tool or bad arguments. Any other
    failure while the tool runs becomes a result with ``isError`` true.
    """
    prepare = _PREPARERS.get(name) if isinstance(name, str) else None
    if prepare is None:
        raise _InvalidParams("unknown tool")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise _InvalidParams("'arguments' must be an object")
    run = prepare(arguments)
    try:
        payload = run()
        return _text_result(json.dumps(payload), False)
    except Exception as exc:
        return _text_result(_error_message(exc), True)


# ---------------------------------------------------------------------------
# JSON-RPC plumbing
# ---------------------------------------------------------------------------


def _error(req_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _ok(req_id: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _initialize_result(params: Any) -> dict:
    requested = params.get("protocolVersion") if isinstance(params, dict) else None
    version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
    return {
        "protocolVersion": version,
        "capabilities": {"tools": {}},
        "serverInfo": {"name": SERVER_NAME, "version": __version__},
    }


def handle_message(message: Any) -> dict | None:
    """Handle one decoded JSON-RPC message and return the response, or None for none."""
    if not isinstance(message, dict):
        return _error(None, INVALID_REQUEST, "request must be a JSON object")
    is_notification = "id" not in message
    req_id = message.get("id")
    if not is_notification and (isinstance(req_id, bool) or not isinstance(req_id, (str, int, float, type(None)))):
        return _error(None, INVALID_REQUEST, "id must be a string, a number or null")
    method = message.get("method")
    if is_notification:
        return None  # notifications never get a response, known method or not
    if not isinstance(method, str):
        return _error(req_id, INVALID_REQUEST, "method must be a string")
    params = message.get("params")

    if method == "initialize":
        return _ok(req_id, _initialize_result(params))
    if method == "ping":
        return _ok(req_id, {})
    if method == "tools/list":
        return _ok(req_id, {"tools": TOOLS})
    if method == "tools/call":
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return _error(req_id, INVALID_PARAMS, "params must be an object with a string 'name'")
        try:
            return _ok(req_id, call_tool(params["name"], params.get("arguments")))
        except _InvalidParams as exc:
            return _error(req_id, INVALID_PARAMS, f"invalid params: {exc}")
    return _error(req_id, METHOD_NOT_FOUND, "method not found")


def handle_line(line: str) -> dict | None:
    """Decode one input line and return the response to write, or None."""
    try:
        message = json.loads(line)
    except (ValueError, RecursionError):
        return _error(None, PARSE_ERROR, "parse error")
    try:
        # Anything a handler prints must not reach the JSON-RPC stream.
        with contextlib.redirect_stdout(sys.stderr):
            return handle_message(message)
    except Exception as exc:
        req_id = message.get("id") if isinstance(message, dict) else None
        if isinstance(message, dict) and "id" not in message:
            return None
        if isinstance(req_id, bool) or not isinstance(req_id, (str, int, float, type(None))):
            req_id = None
        return _error(req_id, INTERNAL_ERROR, f"internal error: {type(exc).__name__}")


def serve(stdin: TextIO, stdout: TextIO) -> None:
    """Read requests from ``stdin`` until it closes, writing responses to ``stdout``."""
    for line in stdin:
        if not line.strip():
            continue
        response = handle_line(line)
        if response is None:
            continue
        stdout.write(json.dumps(response) + "\n")
        stdout.flush()


def main() -> int:
    for stream in (sys.stdin, sys.stdout):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    try:
        serve(sys.stdin, sys.stdout)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
