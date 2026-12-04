"""Export_Builder: write the read-only Export_Site for ``reliquary crypt --export DIR``.

The Export_Site layout (every file below is written by this module):

    DIR/index.html              the page, with the config script set to export mode
    DIR/static/css/...          the bundled style sheet
    DIR/static/js/...           the bundled scripts
    DIR/data/graves.json        export time (UTC), redaction flag, the Grave list, total
    DIR/data/graves/<id>.json   one Grave detail per exported Manifest
    DIR/.reliquary-export       the Export_Marker, listing the files this builder wrote

The assets sit under ``static/`` because ``index.html`` links them as
``static/css/theme.css`` and ``static/js/*.js``.

This module copies no Blob and no workspace file, and it never changes the
Store. It reads Manifests through ``manifest.py``, turns each into a Grave
detail with ``view.to_grave_detail`` (no preview call: Export_Mode has no
Restore_Engine to ask, so recoverability is the Blob presence label), and
redacts the Workspace_Prefix with ``redact.apply`` unless disabled. Only paths,
sizes, digests, counts and closed-set strings reach the output.

``build`` never raises for a bad destination or a failed write. It prints the
problem to stderr and returns an ``ExportSummary`` with ``ok`` False.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .. import manifest as manifest_mod
from .. import store
from . import redact, view

__all__ = ["EXPORT_MARKER_NAME", "ExportSummary", "build"]

EXPORT_MARKER_NAME = ".reliquary-export"

_MARKER_FORMAT = "reliquary-crypt-export"
_MARKER_VERSION = 1

_LIST_FILE = "data/graves.json"
_GRAVES_DIR = "data/graves"
_INDEX_FILE = "index.html"
_STATIC_DIR = "static"

# Config that tells the front end to read the exported JSON. It holds no token.
_EXPORT_CONFIG = '{"mode":"export","data_base":"data"}'

_CONFIG_SCRIPT = re.compile(
    r'(<script id="reliquary-config" type="application/json">)(.*?)(</script>)',
    re.DOTALL,
)

# An HTML comment, with the indentation before it and the line end after it, so that removing it
# leaves no blank line behind.
_HTML_COMMENT = re.compile(r"(^[ \t]*)?(<!--.*?-->)([ \t]*\n)?", re.DOTALL | re.MULTILINE)

_NOTE_NO_STORY = "no Grave qualifies for the story"

_NOTE_COMMAND = (
    "Note: commands are exported as recorded and may contain absolute paths "
    "(event id {event_id})."
)
_WARN_NO_REDACT = "Warning: this export contains absolute workspace paths (redaction is off)."


@dataclass
class ExportSummary:
    """The outcome of one ``build`` call.

    ``ok`` is False when the destination was refused or a write failed. ``error``
    then holds the one-line reason (also printed to stderr).
    """

    dest: Path
    exported_count: int
    skipped_count: int
    redacted: bool
    ok: bool = True
    error: str | None = None

    @property
    def exit_code(self) -> int:
        return 0 if self.ok else 1


class _ExportError(Exception):
    """A refusal or write failure with a message that is safe to print."""


def _err(message: str) -> None:
    print(message, file=sys.stderr)


# ---------------------------------------------------------------------------
# Destination checks
# ---------------------------------------------------------------------------


def _is_inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _marker_present(dest: Path) -> bool:
    marker = dest / EXPORT_MARKER_NAME
    return marker.is_file() and not marker.is_symlink()


def _check_dest(dest: Path) -> Path:
    """Return the resolved destination, or raise ``_ExportError`` before any write."""
    try:
        resolved = dest.resolve()
        store_root = store.store_root().resolve()
    except (OSError, RuntimeError, ValueError):
        raise _ExportError(f"cannot resolve export directory {dest}") from None
    if _is_inside(str(resolved), str(store_root)):
        raise _ExportError(f"refusing to export into the Store directory: {resolved}")
    if resolved.exists():
        if not resolved.is_dir():
            raise _ExportError(f"export path is not a directory: {resolved}")
        try:
            non_empty = any(True for _ in os.scandir(resolved))
        except OSError as exc:
            raise _ExportError(f"cannot read export directory {resolved} ({type(exc).__name__})") from None
        if non_empty and not _marker_present(resolved):
            raise _ExportError(
                f"export directory {resolved} is not empty and has no {EXPORT_MARKER_NAME} marker; "
                "nothing was written"
            )
    return resolved


def _previous_files(dest: Path) -> set[str]:
    """Files a previous export listed in the marker. Unreadable markers list nothing."""
    try:
        data = json.loads((dest / EXPORT_MARKER_NAME).read_text(encoding="utf-8"))
        files = data.get("files")
    except (OSError, ValueError, AttributeError):
        return set()
    if not isinstance(files, list):
        return set()
    return {f for f in files if isinstance(f, str)}


def _removable(rel: str) -> bool:
    """True for a marker entry this builder could have written and may remove."""
    if not rel or rel.startswith("/") or "\\" in rel or "\0" in rel:
        return False
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    return rel.startswith(_STATIC_DIR + "/") or rel.startswith(_GRAVES_DIR + "/")


# ---------------------------------------------------------------------------
# Reading Manifests
# ---------------------------------------------------------------------------


def _norm(path: str) -> str:
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


def _iter_manifests_dir(directory: Path):
    """Yield Manifests or ManifestParseErrors from the JSON files of a directory."""
    try:
        names = sorted(
            n for n in os.listdir(directory) if n.endswith(".json") and not n.startswith(".")
        )
    except OSError as exc:
        _err(f"cannot read manifests directory {directory} ({type(exc).__name__})")
        return
    for name in names:
        path = directory / name
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            yield manifest_mod.ManifestParseError(str(path), "not valid UTF-8")
            continue
        except OSError as exc:
            yield manifest_mod.ManifestParseError(str(path), f"unreadable ({type(exc).__name__})")
            continue
        try:
            m = manifest_mod.from_json(text, str(path))
        except manifest_mod.ManifestParseError as err:
            yield err
            continue
        if m.event_id != name[: -len(".json")]:
            yield manifest_mod.ManifestParseError(str(path), "event_id does not match the file name")
            continue
        yield m


def _read_manifests(workspace: str | None, manifests_dir: Path | None):
    """Return ``(manifests, skipped)``. Each skipped item is reported to stderr."""
    if manifests_dir is None:
        source = manifest_mod.read_all(workspace)
        wanted = None
    else:
        source = _iter_manifests_dir(manifests_dir)
        wanted = None if workspace is None else _norm(workspace)
    manifests: list = []
    skipped = 0
    for item in source:
        if isinstance(item, manifest_mod.Manifest):
            if wanted is not None and _norm(item.workspace) != wanted:
                continue
            manifests.append(item)
        else:
            skipped += 1
            path = getattr(item, "path", "unknown")
            reason = getattr(item, "reason", None) or type(item).__name__
            _err(f"skipped manifest {path}: {reason}")
    return manifests, skipped


# ---------------------------------------------------------------------------
# Converting Manifests
# ---------------------------------------------------------------------------


def _blob_presence(m) -> dict[str, bool]:
    """Digest to whether the Blob is in the Store now. Only existence is checked."""
    return {c.digest: store.blob_exists(c.digest) for c in m.captured_files}


def _grave_data(m, redact_enabled: bool) -> dict:
    detail = view.to_grave_detail(m, blob_present=_blob_presence(m))
    if redact_enabled:
        detail = redact.apply(detail, m.workspace)
    return detail


def _sort_key(m) -> tuple:
    text = m.created_at if isinstance(m.created_at, str) else ""
    try:
        when = datetime.fromisoformat(text)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        stamp = when.timestamp()
    except (ValueError, OverflowError, OSError):
        stamp = float("-inf")
    return (stamp, text, m.event_id)


def _list_data(
    manifests: list,
    export_time: str,
    redacted: bool,
    skipped: int,
    guide: dict | None = None,
) -> dict:
    """The list file: the live list shape plus the export metadata.

    ``banner_text`` is the fixed snapshot banner defined in ``view.py``, so the
    front end renders it from data (Requirement 23.3). Raw UTC times are kept.
    ``hero`` comes from ``view.to_grave_list`` and covers every Manifest, so the
    exported figures equal the live ones (Requirement 25.4). It holds counts only.

    ``guide`` is ``view.guide_data`` over the redacted details of every exported
    Grave (Requirement 27.1): ``intro``, ``how_it_works``, ``story``, ``scope``,
    ``hero_caption``, ``glossary`` and ``footer``. It sits next to ``hero`` and ``banner_text``.
    """
    listing = view.to_grave_list(manifests, None, view.MAX_LIMIT)
    if listing["total"] > len(listing["graves"]):
        # The live list clamps to 500. An export lists every Grave it wrote.
        ordered = sorted(manifests, key=_sort_key, reverse=True)
        listing["graves"] = [view.to_grave_summary(m).to_dict() for m in ordered]
        listing["shown"] = len(ordered)
        listing["limit"] = len(ordered)
        listing["count_text"] = ""
    # Store paths of unreadable files stay out of the export. The count is kept.
    listing["errors"] = []
    # The page filters an export on the client, so it also needs the figures of each Status.
    # They come from the same view.py function, over every Manifest of that Status.
    listing["hero_by_status"] = view.hero_by_status(manifests)
    return {
        "export_time": export_time,
        "redacted": redacted,
        "banner_text": view.EXPORT_BANNER_TEXT,
        "skipped_count": skipped,
        **listing,
        **(guide or {}),
    }


# ---------------------------------------------------------------------------
# Static assets
# ---------------------------------------------------------------------------


def _strip_long_comments(page: str) -> str:
    """Remove every HTML comment that spans more than one line (Requirement 30.25).

    One-line section comments and the rest of the page are left byte for byte as they were.
    """

    def keep_or_drop(match: re.Match) -> str:
        return "" if "\n" in match.group(2) else match.group(0)

    return _HTML_COMMENT.sub(keep_or_drop, page)


def _static_assets() -> dict[str, bytes]:
    """Map export-relative path to bytes for the bundled front end."""
    root = Path(__file__).resolve().parent / "static"
    try:
        page = (root / _INDEX_FILE).read_text(encoding="utf-8")
    except OSError as exc:
        raise _ExportError(f"cannot read bundled {_INDEX_FILE} ({type(exc).__name__})") from None
    if not _CONFIG_SCRIPT.search(page):
        raise _ExportError(f"bundled {_INDEX_FILE} has no reliquary-config script")
    page = _CONFIG_SCRIPT.sub(lambda mt: mt.group(1) + _EXPORT_CONFIG + mt.group(3), page, count=1)
    page = _strip_long_comments(page)
    assets: dict[str, bytes] = {_INDEX_FILE: page.encode("utf-8")}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(p.startswith(".") or p == "__pycache__" for p in rel.parts):
            continue
        if rel.as_posix() == _INDEX_FILE or path.is_symlink() or not path.is_file():
            continue
        try:
            assets[f"{_STATIC_DIR}/{rel.as_posix()}"] = path.read_bytes()
        except OSError as exc:
            raise _ExportError(f"cannot read bundled asset {rel.as_posix()} ({type(exc).__name__})") from None
    return assets


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

_tmp_counter = 0


def _write_atomic(dest: Path, rel: str, data: bytes) -> None:
    """Write ``dest/rel`` through a temp file in the same directory and ``os.replace``."""
    global _tmp_counter
    target = dest / rel
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    if not _is_inside(os.path.realpath(parent), os.path.realpath(dest)):
        raise _ExportError(f"refusing to write outside the export directory: {rel}")
    _tmp_counter += 1
    tmp = parent / f".tmp-{os.getpid()}-{_tmp_counter}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, indent=2) + "\n").encode("utf-8")


def _marker_bytes(export_time: str, redacted: bool, files: set[str]) -> bytes:
    return _json_bytes(
        {
            "format": _MARKER_FORMAT,
            "version": _MARKER_VERSION,
            "export_time": export_time,
            "redacted": redacted,
            "files": sorted(files),
        }
    )


def _remove_stale(dest: Path, stale: set[str]) -> None:
    real_dest = os.path.realpath(dest)
    for rel in sorted(stale):
        if not _removable(rel):
            continue
        target = dest / rel
        if not _is_inside(os.path.realpath(target.parent), real_dest):
            continue
        try:
            if target.is_symlink() or target.is_file():
                os.unlink(target)
        except OSError:
            continue
        parent = target.parent
        while parent != dest and _is_inside(str(parent), str(dest)):
            try:
                os.rmdir(parent)
            except OSError:
                break
            parent = parent.parent


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def build(
    dest: Path,
    workspace: str | None = None,
    manifests_dir: Path | None = None,
    redact_enabled: bool = True,
) -> ExportSummary:
    """Write an Export_Site into ``dest`` and return what was done.

    Refuses, before any write, a ``dest`` that is non-empty without the
    Export_Marker or that resolves inside the Store. ``workspace`` keeps only
    Manifests recorded under that Workspace. ``manifests_dir`` reads Manifest
    files from that directory instead of the Store. With ``redact_enabled``
    False nothing is redacted and a warning goes to stderr once.

    Never raises for a bad destination or a failed write: the error goes to
    stderr and the result has ``ok`` False.
    """
    dest = Path(dest)
    try:
        resolved = _check_dest(dest)
    except _ExportError as exc:
        _err(f"Error: {exc}")
        return ExportSummary(dest, 0, 0, redact_enabled, ok=False, error=str(exc))
    dest = resolved

    exported = 0
    skipped = 0
    try:
        assets = _static_assets()
        manifests, skipped = _read_manifests(workspace, manifests_dir)

        export_time = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        graves: dict[str, bytes] = {}
        converted: list = []
        details: list[dict] = []
        for m in manifests:
            try:
                data = _grave_data(m, redact_enabled)
            except Exception as exc:  # one bad Manifest never stops the export
                skipped += 1
                _err(f"skipped manifest {m.event_id}: cannot convert ({type(exc).__name__})")
                continue
            if redact_enabled and redact.command_mentions_prefix(m.command, m.workspace):
                _err(_NOTE_COMMAND.format(event_id=m.event_id))
            graves[f"{_GRAVES_DIR}/{m.event_id}.json"] = _json_bytes(data)
            converted.append(m)
            details.append(data)
        exported = len(converted)
        if not redact_enabled:
            _err(_WARN_NO_REDACT)

        files: dict[str, bytes] = dict(assets)
        files.update(graves)
        guide = view.guide_data(details)
        if guide["story"] is None:
            _err(_NOTE_NO_STORY)
        files[_LIST_FILE] = _json_bytes(_list_data(converted, export_time, redact_enabled, skipped, guide))

        old = _previous_files(dest) if _marker_present(dest) else set()
        dest.mkdir(parents=True, exist_ok=True)
        # Marker first, with old and new names, so an interrupted run never
        # leaves files that no marker accounts for.
        _write_atomic(dest, EXPORT_MARKER_NAME, _marker_bytes(export_time, redact_enabled, old | set(files)))
        for rel in sorted(files):
            _write_atomic(dest, rel, files[rel])
        _remove_stale(dest, old - set(files))
        _write_atomic(dest, EXPORT_MARKER_NAME, _marker_bytes(export_time, redact_enabled, set(files)))
    except _ExportError as exc:
        _err(f"Error: {exc}")
        return ExportSummary(dest, exported, skipped, redact_enabled, ok=False, error=str(exc))
    except OSError as exc:
        message = f"export failed while writing to {dest} ({type(exc).__name__})"
        _err(f"Error: {message}")
        return ExportSummary(dest, exported, skipped, redact_enabled, ok=False, error=message)
    return ExportSummary(dest, exported, skipped, redact_enabled)
