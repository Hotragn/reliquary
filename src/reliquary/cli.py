"""The ``reliquary`` command line program.

Subcommands: ``install``, ``list``, ``show``, ``restore`` and ``prune``.

This module is a thin wrapper. It holds no restore logic (``restore.preview``
and ``restore.restore`` do all of it) and no deletion logic (``store.prune``
does all of it). ``install`` is the only command with logic of its own, because
only the CLI needs to know the shape of Kiro's hook and MCP configuration files.

Output rules: only paths, sizes, digests, counts, command text, timestamps,
Status values and reason codes are printed, never file contents. Text that came
from a Manifest is escaped so a control character in a path or a command cannot
break a line. Failures print one message to stderr and return a non-zero code.

Tested on kiro-cli 3.8.0 (V3) on Linux only.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path

from . import TESTED_ON, __version__, manifest, restore, store
from .manifest import Outcome, OutcomeReason, Status

PROG = "reliquary"
HOOK_ENTRY_NAME = "reliquary-capture"
MCP_SERVER_NAME = "reliquary"

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2

_STATUS_VALUES = [s.value for s in Status]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _err(message: str) -> None:
    print(f"{PROG}: error: {message}", file=sys.stderr)


def _safe(text: object) -> str:
    """Render a value on one line, escaping control and non printable characters."""
    s = text if isinstance(text, str) else str(text)
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in s)


def _short(text: str, limit: int = 80) -> str:
    s = _safe(text)
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _verified_text(value: bool | None) -> str:
    return "null" if value is None else ("true" if value else "false")


def _val(value: object) -> object:
    return getattr(value, "value", value)


class _VersionAction(argparse.Action):
    """Print the version and the tested-on line, then exit 0."""

    def __init__(self, option_strings, dest, **kwargs):
        super().__init__(option_strings, dest, nargs=0, default=argparse.SUPPRESS, help="show the version and exit")

    def __call__(self, parser, namespace, values, option_string=None):
        print(f"{PROG} {__version__}")
        print(TESTED_ON)
        parser.exit(0)


# ---------------------------------------------------------------------------
# Event_Id prefix resolution
# ---------------------------------------------------------------------------


class EventIdError(Exception):
    """An Event_Id argument matched no Event, or more than one."""


def _stored_event_ids() -> list[str]:
    try:
        names = os.listdir(store.manifests_dir())
    except OSError:
        return []
    return sorted(n[: -len(".json")] for n in names if n.endswith(".json") and not n.startswith("."))


def resolve_event_id(arg: str) -> str:
    """Resolve an Event_Id argument: an exact id, else a unique prefix.

    Raises ``EventIdError`` naming the argument when nothing matches or when
    several Events match.
    """
    if not arg:
        raise EventIdError("the event id argument is empty")
    ids = _stored_event_ids()
    if arg in ids:
        return arg
    matches = [i for i in ids if i.startswith(arg)]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise EventIdError(f"no event matches {_short(arg)!r}")
    raise EventIdError(f"{_short(arg)!r} matches {len(matches)} events, give a longer prefix")


# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------


def _desired_hook_entry() -> dict:
    return {
        "name": HOOK_ENTRY_NAME,
        "trigger": "PreToolUse",
        "matcher": "execute_bash",
        "action": {"type": "command", "command": f"{shlex.quote(sys.executable)} -m reliquary.hook"},
    }


def _desired_mcp_entry() -> dict:
    return {"command": sys.executable, "args": ["-m", "reliquary.mcp_server"]}


def _load_config(path: Path) -> tuple[dict | None, str | None]:
    """Return (data, error). A missing or empty file is an empty config."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}, None
    except OSError as exc:
        return None, f"cannot read {path} ({type(exc).__name__})"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, f"cannot parse {path}: not valid UTF-8"
    if not text.strip():
        return {}, None
    try:
        data = json.loads(text)
    except ValueError:
        return None, f"cannot parse {path}: not valid JSON"
    if not isinstance(data, dict):
        return None, f"cannot merge into {path}: top level is not a JSON object"
    return data, None


def _merge_hook(data: dict, path: Path) -> str | None:
    """Merge the hook entry into ``data`` in place. Returns an error message or None."""
    hooks = data.setdefault("hooks", [])
    if not isinstance(hooks, list):
        return f"cannot merge into {path}: 'hooks' is not a list"
    data.setdefault("version", "v1")
    desired = _desired_hook_entry()
    for i, item in enumerate(hooks):
        if isinstance(item, dict) and item.get("name") == HOOK_ENTRY_NAME:
            merged = dict(item)
            merged.update(desired)
            hooks[i] = merged
            return None
    hooks.append(desired)
    return None


def _merge_mcp(data: dict, path: Path) -> str | None:
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        return f"cannot merge into {path}: 'mcpServers' is not an object"
    existing = servers.get(MCP_SERVER_NAME)
    merged = dict(existing) if isinstance(existing, dict) else {}
    merged.update(_desired_mcp_entry())
    servers[MCP_SERVER_NAME] = merged
    return None


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _plan_config(path: Path, merge) -> tuple[str | None, str | None]:
    """Return (new_text, error). new_text is None when the file needs no change."""
    data, error = _load_config(path)
    if error:
        return None, error
    existed = path.exists()
    before = json.dumps(data, sort_keys=True)
    error = merge(data, path)
    if error:
        return None, error
    if existed and json.dumps(data, sort_keys=True) == before:
        return None, None
    return json.dumps(data, indent=2) + "\n", None


def cmd_install(args: argparse.Namespace) -> int:
    if args.scope == "global":
        base = Path(os.path.expanduser("~")) / ".kiro"
    else:
        base = Path(manifest.workspace_for(os.getcwd())) / ".kiro"
    targets = [
        (base / "hooks" / "reliquary.json", _merge_hook),
        (base / "settings" / "mcp.json", _merge_mcp),
    ]
    plans: list[tuple[Path, str | None]] = []
    errors: list[str] = []
    for path, merge in targets:
        text, error = _plan_config(path, merge)
        if error:
            errors.append(error)
        plans.append((path, text))
    if errors:
        for message in errors:
            _err(message)
        _err("nothing was written")
        return EXIT_FAIL
    for path, text in plans:
        if text is None:
            print(f"unchanged: {_safe(path)}")
            continue
        try:
            _atomic_write_text(path, text)
        except OSError as exc:
            _err(f"cannot write {_safe(path)} ({type(exc).__name__})")
            return EXIT_FAIL
        print(f"wrote: {_safe(path)}")
    print(TESTED_ON)
    return EXIT_OK


# ---------------------------------------------------------------------------
# list and show
# ---------------------------------------------------------------------------


def _reason_lines(m: manifest.Manifest, indent: str) -> list[str]:
    lines = []
    for r in m.status_reasons:
        detail = f" ({_safe(r.detail)})" if r.detail else ""
        lines.append(f"{indent}reason {_safe(r.code)}: {_safe(r.message)}{detail}")
    if m.status is Status.NOTHING_AT_RISK and not any(r.message == manifest.NOTHING_AT_RISK_TEXT for r in m.status_reasons):
        lines.append(f"{indent}{manifest.NOTHING_AT_RISK_TEXT}")
    return lines


def _grave_line(m: manifest.Manifest) -> str:
    patterns = ",".join(m.pattern_ids) or "-"
    return (
        f"{m.event_id}  {_safe(m.created_at)}  {m.status.value}  patterns={_safe(patterns)}  "
        f"captured={len(m.captured_files)} skipped={len(m.skipped_files)}  command: {_safe(m.command)}"
    )


def _parse_status_arg(value: str | None) -> tuple[str | None, int]:
    if value is None:
        return None, EXIT_OK
    if value not in _STATUS_VALUES:
        _err(f"unknown status {_short(value)!r}; accepted values: {', '.join(_STATUS_VALUES)}")
        return None, EXIT_USAGE
    return value, EXIT_OK


def cmd_list(args: argparse.Namespace) -> int:
    status, code = _parse_status_arg(args.status)
    if code:
        return code
    workspace = None if args.all else manifest.workspace_for(os.getcwd())
    graves, errors = manifest.list_graves_and_errors(workspace, status, limit=None)
    if args.json:
        payload = {
            "graves": [manifest.manifest_to_dict(m) for m in graves],
            "unreadable": [{"path": e.path, "reason": e.reason} for e in errors],
        }
        print(json.dumps(payload, indent=2))
        return EXIT_OK
    if not graves and not errors:
        print("no graves found")
    for m in graves:
        print(_grave_line(m))
        if m.status is not Status.PROTECTED:
            for line in _reason_lines(m, "    "):
                print(line)
    for e in errors:
        print(f"unreadable manifest: {_safe(e.path)}: {_safe(e.reason)}")
    return EXIT_OK


def _print_show(m: manifest.Manifest) -> None:
    out = print
    out(f"event_id: {m.event_id}")
    out(f"created_at: {_safe(m.created_at)}")
    out(f"schema_version: {m.schema_version}")
    out(f"status: {m.status.value}")
    for line in _reason_lines(m, "  "):
        out(line)
    if m.status is Status.NOTHING_AT_RISK:
        out("restorable files: 0")
    out(f"command: {_safe(m.command)}")
    out(f"pattern_ids: {_safe(', '.join(m.pattern_ids) or '-')}")
    out(f"tool_name: {_safe(m.tool_name)}")
    out(f"hook_event_name: {_safe(m.hook_event_name)}")
    out(f"session_id: {_safe(m.session_id)}")
    out(f"raw tool_input.cwd: {_safe(json.dumps(m.raw_tool_input_cwd))}")
    out(f"raw top-level cwd: {_safe(json.dumps(m.raw_top_level_cwd))}")
    out(f"base_cwd_source: {_safe(m.base_cwd_source)}")
    out(f"base_cwd: {_safe(m.base_cwd)}")
    out(f"effective_cwd: {_safe(m.effective_cwd)}")
    out(f"git_root: {_safe(m.git_root)}")
    out(f"workspace: {_safe(m.workspace)}")
    for w in m.warnings:
        out(f"warning: {_safe(w)}")
    out(f"candidates ({len(m.candidates)}):")
    for c in m.candidates:
        out(f"  {_safe(c)}")
    out(f"captured files ({len(m.captured_files)}):")
    for c in m.captured_files:
        out(f"  {_safe(c.path)}  sha256={c.digest}  size={c.size}  mode={c.mode:o}  mtime={_safe(c.mtime)}")
    out(f"skipped files ({len(m.skipped_files)}):")
    for s in m.skipped_files:
        out(f"  {_safe(s.path)}  reason={_val(s.reason_code)}")
    out(f"restore records ({len(m.restore_records)}):")
    for rec in m.restore_records:
        out(f"  restore {_safe(rec.restore_id)}  at {_safe(rec.created_at)}  overwrite={_verified_text(rec.overwrite)}")
        if rec.requested_paths is not None:
            out(f"    requested paths: {_safe(', '.join(rec.requested_paths))}")
        out("    summary: " + " ".join(f"{k}={v}" for k, v in rec.summary.items()))
        for e in rec.entries:
            out("    " + _entry_text(e))


def _entry_text(e: manifest.RestoreEntry) -> str:
    text = f"{_safe(e.path)}: {_val(e.outcome)}"
    if e.outcome_reason is not None:
        text += f" reason={_val(e.outcome_reason)}"
    text += f" verified={_verified_text(e.verified)}"
    if e.skip_reason_code is not None:
        text += f" skip_reason={_val(e.skip_reason_code)}"
    if e.error_class:
        text += f" error_class={_safe(e.error_class)}"
    if e.displaced_blob:
        text += f" displaced_blob={e.displaced_blob}"
    if e.leftover_temp_path:
        text += f" leftover_temp={_safe(e.leftover_temp_path)}"
    if e.current_file_matches_head is not None:
        text += f" current_file_matches_head={_verified_text(e.current_file_matches_head)}"
    if e.replace_committed_used:
        text += " replace_committed_used=true"
    return text


def _load_event(arg: str) -> manifest.Manifest | None:
    """Resolve and read an Event, printing an error and returning None on failure."""
    try:
        event_id = resolve_event_id(arg)
        return manifest.read(event_id)
    except EventIdError as exc:
        _err(str(exc))
    except manifest.ManifestNotFoundError as exc:
        _err(str(exc))
    except manifest.ManifestParseError as exc:
        _err(f"unreadable manifest: {_safe(exc.path)}: {_safe(exc.reason)}")
    return None


def cmd_show(args: argparse.Namespace) -> int:
    m = _load_event(args.event_id)
    if m is None:
        return EXIT_FAIL
    if args.json:
        print(json.dumps(manifest.manifest_to_dict(m), indent=2))
    else:
        _print_show(m)
    return EXIT_OK


# ---------------------------------------------------------------------------
# restore
# ---------------------------------------------------------------------------


def cmd_restore(args: argparse.Namespace) -> int:
    try:
        event_id = resolve_event_id(args.event_id)
        paths = list(args.paths) if args.paths else None
        call = restore.preview if args.preview else restore.restore
        result = call(event_id, paths, args.overwrite, args.replace_committed)
    except EventIdError as exc:
        _err(str(exc))
        return EXIT_FAIL
    except manifest.ManifestNotFoundError as exc:
        _err(str(exc))
        return EXIT_FAIL
    except manifest.ManifestParseError as exc:
        _err(f"unreadable manifest: {_safe(exc.path)}: {_safe(exc.reason)}")
        return EXIT_FAIL

    if result.note == manifest.NOTE_NOTHING_TO_RESTORE and not result.entries:
        print(manifest.NOTHING_TO_RESTORE_TEXT)
        return EXIT_OK

    if result.is_preview:
        print(f"preview of event {event_id}: nothing was written")
    else:
        print(f"restore of event {event_id}")
    for e in result.entries:
        print("  " + _entry_text(e))
    for p in result.would_displace:
        print(f"  would capture the existing file first, then replace: {_safe(p)}")
    if result.head_note:
        for p in result.identical_to_head:
            print(f"  note: {_safe(p)}: {result.head_note}")

    counts = " ".join(f"{o.value}={result.summary.get(o.value, 0)}" for o in Outcome)
    print(f"summary: {counts}. {result.verification_scope_note}.")

    code = EXIT_OK
    for e in result.entries:
        outcome = Outcome(e.outcome)
        if outcome is Outcome.RESTORED_HASH_MISMATCH:
            code = EXIT_FAIL
        elif outcome is Outcome.FAILED and e.outcome_reason != OutcomeReason.NOT_CAPTURED:
            code = EXIT_FAIL
    if not result.recorded:
        _err("the restore results were not recorded in the manifest")
        code = EXIT_FAIL
    return code


# ---------------------------------------------------------------------------
# prune
# ---------------------------------------------------------------------------


def cmd_prune(args: argparse.Namespace) -> int:
    if args.older_than is None:
        _err("prune needs --older-than <days>; nothing was deleted")
        return EXIT_USAGE
    try:
        result = store.prune(args.older_than, bool(args.confirm))
    except ValueError as exc:
        _err(f"{exc}; nothing was deleted")
        return EXIT_USAGE

    if result.dry_run:
        print("preview only, nothing was deleted (add --confirm to delete)")
        for path in result.manifests:
            print(f"  would delete manifest: {_safe(path)}")
        print(
            f"would delete {len(result.manifests)} manifests and {result.blob_count} blobs, "
            f"freeing {result.bytes_total} bytes"
        )
    else:
        print(
            f"deleted {len(result.manifests)} manifests and {result.blob_count} blobs, "
            f"freed {result.bytes_total} bytes"
        )
    for path, reason in result.unparsable:
        print(f"kept, could not be parsed: {_safe(path)}: {_safe(reason)}")
    if result.unparsable:
        print("no blobs are deleted while an unparsable manifest exists")
    if result.failures:
        for path in result.failures:
            _err(f"could not delete {_safe(path)}")
        return EXIT_FAIL
    return EXIT_OK


# ---------------------------------------------------------------------------
# crypt
# ---------------------------------------------------------------------------


def _port_arg(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid port {_short(value)!r}, expected an integer from 0 to 65535") from None
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"invalid port {port}, expected an integer from 0 to 65535")
    return port


def add_crypt_subcommand(subparsers) -> argparse.ArgumentParser:
    """Register ``crypt``: serve the local dashboard, or write a static export."""
    p = subparsers.add_parser("crypt", help="serve the local dashboard, or export it as a static site")
    p.add_argument("--port", type=_port_arg, default=None, metavar="PORT", help="port to listen on, 0 picks an unused port (default 8765)")
    p.add_argument("--workspace", metavar="PATH", help="show only graves recorded under this workspace")
    p.add_argument("--export", metavar="DIR", help="write a read-only static site into DIR instead of starting a server")
    p.add_argument("--no-redact", action="store_true", help="with --export, keep absolute workspace paths in the exported files")
    p.add_argument("--manifests-dir", metavar="PATH", help="with --export, read manifest files from this directory instead of the store")
    p.set_defaults(func=run_crypt)
    return p


def run_crypt(args: argparse.Namespace) -> int:
    """Validate the option combination, then serve or export. No restore logic lives here."""
    exporting = args.export is not None
    if not exporting:
        for flag, given in (("--no-redact", args.no_redact), ("--manifests-dir", args.manifests_dir is not None)):
            if given:
                _err(f"{flag} needs --export; no server was started")
                return EXIT_USAGE
    elif args.port is not None:
        _err("--port does not apply to an export; no files were written")
        return EXIT_USAGE

    if not exporting:
        from .crypt import server

        try:
            server.serve(args.port if args.port is not None else 8765, args.workspace)
        except SystemExit as exc:
            code = exc.code
            return code if isinstance(code, int) else (EXIT_OK if code is None else EXIT_FAIL)
        return EXIT_OK

    from .crypt import export

    summary = export.build(
        Path(args.export),
        workspace=args.workspace,
        manifests_dir=Path(args.manifests_dir) if args.manifests_dir is not None else None,
        redact_enabled=not args.no_redact,
    )
    if summary.ok:
        print(
            f"exported to {_safe(summary.dest)}: {summary.exported_count} exported, "
            f"{summary.skipped_count} skipped, redaction {'on' if summary.redacted else 'off'}"
        )
    return summary.exit_code


# ---------------------------------------------------------------------------
# Parser and entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG, description="A verified undo layer for AI coding agents.")
    parser.add_argument("--version", action=_VersionAction)
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")

    p = sub.add_parser("install", help="write the Kiro hook and MCP server configuration")
    p.add_argument("--scope", choices=["workspace", "global"], default="workspace")
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("list", help="list graves of the current workspace")
    p.add_argument("--all", action="store_true", help="every workspace in the store")
    p.add_argument("--status", metavar="STATUS", help="one of: " + ", ".join(_STATUS_VALUES))
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", help="show the manifest of one grave")
    p.add_argument("event_id", help="an event id or a unique prefix")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("restore", help="restore files from a grave")
    p.add_argument("event_id", help="an event id or a unique prefix")
    p.add_argument("paths", nargs="*", help="restrict the restore to these workspace-relative paths")
    p.add_argument("--preview", action="store_true", help="predict the outcome, change nothing")
    p.add_argument("--overwrite", action="store_true", help="replace an existing regular file after capturing it")
    p.add_argument(
        "--replace-committed",
        action="store_true",
        help="replace an existing regular file only if it is byte-identical to the last commit (git HEAD), after capturing it",
    )
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("prune", help="delete old manifests and unreferenced blobs")
    p.add_argument("--older-than", type=int, metavar="DAYS", help="delete manifests older than this many days")
    p.add_argument("--confirm", action="store_true", help="actually delete; without it prune only previews")
    p.set_defaults(func=cmd_prune)
    add_crypt_subcommand(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        # parse_known_args so that paths given after options (restore ID --overwrite a b)
        # are still collected: argparse stops filling a nargs="*" positional once an
        # option has been seen.
        args, extras = parser.parse_known_args(argv)
        if extras:
            if args.command == "restore" and not any(x.startswith("-") for x in extras):
                args.paths = list(args.paths) + extras
            else:
                parser.error("unrecognized arguments: " + " ".join(_short(x) for x in extras))
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else (EXIT_OK if code is None else EXIT_USAGE)
    try:
        return args.func(args)
    except Exception as exc:  # never show a traceback, which could echo data
        _err(f"unexpected failure ({type(exc).__name__})")
        return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
