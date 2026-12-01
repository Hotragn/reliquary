"""Workspace path redaction for exported Grave data.

Pure module: no filesystem and no network I/O. It takes an already-built dict
(a Manifest as produced by ``manifest.manifest_to_dict``, or a Grave detail
built from one) and returns a new dict in which the Manifest's Workspace_Prefix
is replaced by the Workspace_Placeholder in the fields that can hold paths.

The ``command`` field is never touched: it is exported exactly as recorded.
Use ``command_mentions_prefix`` to find out whether the exported command still
carries the prefix, so the caller can tell the user.

A prefix only matches where the next character is a path separator, a colon,
a space, a quote (single, double or backtick), or the end of the string. Any
other next character (letter, digit, ``.``, ``-``, ``_`` and so on) is not a
boundary, so a sibling path that shares the leading characters (``/home/user``
against ``/home/username``, ``/home/user2``, ``/home/user-x``) is left alone.
"""

from __future__ import annotations

import copy
import os

WORKSPACE_PLACEHOLDER = "<workspace>/"

# The placeholder without its trailing slash. It replaces the bare prefix when
# the prefix is followed by a colon, a space or a quote, which are kept.
_BARE_PLACEHOLDER = WORKSPACE_PLACEHOLDER.rstrip("/")

_SEPARATORS = frozenset({"/", os.sep})

# Characters after the prefix that end it without being a path separator.
_TEXT_BOUNDARIES = frozenset({":", " ", "'", '"', "`"})

# Top-level fields whose string value is a path.
_PATH_FIELDS = ("workspace", "git_root", "base_cwd", "effective_cwd")

# Top-level fields that hold a raw, untrusted value of any JSON type. Every
# string inside is redacted.
_RAW_FIELDS = ("raw_tool_input_cwd", "raw_top_level_cwd")

# Top-level fields holding a list of path strings.
_PATH_LIST_FIELDS = ("warnings", "candidates")

# Top-level fields holding a list of file entries. Every string in an entry is
# redacted (path, and leftover_temp_path in a Restore_Entry).
_ENTRY_LIST_FIELDS = ("captured_files", "skipped_files", "recoverability")

_STATUS_REASON_FIELDS = ("detail", "message")


def _normalize_prefix(prefix: object) -> str:
    """Return the prefix without trailing separators, or "" when it is unusable."""
    if not isinstance(prefix, str):
        return ""
    end = len(prefix)
    while end > 0 and prefix[end - 1] in _SEPARATORS:
        end -= 1
    return prefix[:end]


def replace_prefix(text: str, prefix: str) -> str:
    """Replace each boundary-aware occurrence of ``prefix`` in ``text``.

    An occurrence counts only when the next character is a path separator, a
    colon, a space, a quote (single, double or backtick), or the end of the
    string. Any other next character is not a boundary, so siblings such as
    ``/home/username`` or ``/home/user2`` are left alone.

    Replacement shape:

    - ``prefix`` followed by a separator becomes the Workspace_Placeholder
      (which ends in a separator, so the separator is consumed):
      ``/home/user/x`` becomes ``<workspace>/x``.
    - ``prefix`` at the very end becomes the Workspace_Placeholder, trailing
      slash included.
    - ``prefix`` followed by a colon, a space or a quote becomes the
      placeholder without its trailing slash, and that character is kept:
      ``cannot read /home/user: denied`` becomes
      ``cannot read <workspace>: denied``.

    Trailing separators on ``prefix`` are ignored. An empty prefix, or a prefix
    made only of separators, changes nothing. Non-string ``text`` is returned
    as is.
    """
    base = _normalize_prefix(prefix)
    if not base or not isinstance(text, str):
        return text
    out: list[str] = []
    pos = 0
    size = len(text)
    width = len(base)
    while True:
        hit = text.find(base, pos)
        if hit < 0:
            break
        end = hit + width
        if end == size:
            out.append(text[pos:hit])
            out.append(WORKSPACE_PLACEHOLDER)
            pos = end
            break
        if text[end] in _SEPARATORS:
            out.append(text[pos:hit])
            out.append(WORKSPACE_PLACEHOLDER)
            pos = end + 1
            continue
        if text[end] in _TEXT_BOUNDARIES:
            out.append(text[pos:hit])
            out.append(_BARE_PLACEHOLDER)
            pos = end
            continue
        # Not at a boundary: keep the first character and look further on.
        out.append(text[pos : hit + 1])
        pos = hit + 1
    out.append(text[pos:])
    return "".join(out)


def command_mentions_prefix(command: object, prefix: str) -> bool:
    """True when ``command`` contains the Workspace_Prefix text.

    Plain substring test on the prefix without trailing separators. It is not
    boundary-aware on purpose: the caller uses it to warn that a command, which
    is exported as recorded, may carry an absolute path, so a false alarm is
    safe and a miss is not. An empty prefix never matches.
    """
    base = _normalize_prefix(prefix)
    if not base or not isinstance(command, str):
        return False
    return base in command


def _redact_any(value: object, prefix: str) -> object:
    """Redact every string inside a JSON-like value, returning a new value."""
    if isinstance(value, str):
        return replace_prefix(value, prefix)
    if isinstance(value, list):
        return [_redact_any(item, prefix) for item in value]
    if isinstance(value, dict):
        return {key: _redact_any(item, prefix) for key, item in value.items()}
    return value


def _redact_entry(entry: object, prefix: str) -> object:
    """Redact every string value of one file entry (a dict), or a bare string."""
    return _redact_any(entry, prefix)


def _redact_status_reason(reason: object, prefix: str) -> object:
    if not isinstance(reason, dict):
        return reason
    result = dict(reason)
    for key in _STATUS_REASON_FIELDS:
        if key in result:
            result[key] = _redact_any(result[key], prefix)
    return result


def _redact_restore_record(record: object, prefix: str) -> object:
    if not isinstance(record, dict):
        return record
    result = dict(record)
    if "requested_paths" in result:
        result["requested_paths"] = _redact_any(result["requested_paths"], prefix)
    if isinstance(result.get("entries"), list):
        result["entries"] = [_redact_entry(e, prefix) for e in result["entries"]]
    return result


def apply(grave: dict, workspace_prefix: str) -> dict:
    """Return a new dict with the Workspace_Prefix redacted in path fields.

    Redacted:

    - ``workspace``, ``git_root``, ``base_cwd``, ``effective_cwd``
    - ``raw_tool_input_cwd`` and ``raw_top_level_cwd`` (every string inside)
    - ``detail`` and ``message`` of each entry of ``status_reasons``
    - every item of ``warnings`` and ``candidates``
    - every string value of each entry of ``captured_files``, ``skipped_files``
      and ``recoverability``
    - in each entry of ``restore_records``: ``requested_paths`` and every
      string value of each Restore_Entry in ``entries``

    Left exactly as given: ``command`` and every other field. The input is
    never mutated and the result shares no mutable object with it. A missing
    or empty prefix returns an unchanged deep copy.
    """
    result = copy.deepcopy(grave)
    prefix = _normalize_prefix(workspace_prefix)
    if not prefix or not isinstance(result, dict):
        return result

    for key in _PATH_FIELDS + _RAW_FIELDS:
        if key in result:
            result[key] = _redact_any(result[key], prefix)

    for key in _PATH_LIST_FIELDS:
        if key in result:
            result[key] = _redact_any(result[key], prefix)

    for key in _ENTRY_LIST_FIELDS:
        if isinstance(result.get(key), list):
            result[key] = [_redact_entry(e, prefix) for e in result[key]]

    if isinstance(result.get("status_reasons"), list):
        result["status_reasons"] = [_redact_status_reason(r, prefix) for r in result["status_reasons"]]

    if isinstance(result.get("restore_records"), list):
        result["restore_records"] = [_redact_restore_record(r, prefix) for r in result["restore_records"]]

    return result
