"""Tests for reliquary.crypt.redact.

Sections:
1. Shared strategies and the independent oracle.
2. Property 48: redaction substitutes every occurrence in scope, and nowhere
   else, at a boundary (task 3.2).
3. Property 49: the `command` field is left as recorded (task 3.3, at the end).
4. Property 52: per-manifest prefix isolation (task 3.4, to add).

All data is synthetic. Nothing here touches the Store or the file system.
"""

from __future__ import annotations

import copy
import re
import string

from hypothesis import given, settings
from hypothesis import strategies as st

import crypt_helpers as ch
from reliquary.crypt import redact

PLACEHOLDER = "<workspace>/"

# At least 100 examples per property, as the spec requires.
PBT = settings(max_examples=150, deadline=None)

# ---------------------------------------------------------------------------
# 1. Shared strategies and oracle
# ---------------------------------------------------------------------------

_GENERAL_COMPONENT = st.text(
    alphabet=string.ascii_lowercase + string.digits + "_-.", min_size=1, max_size=6
)
# Uppercase only, so a relative part can never spell out a (lowercase) prefix.
_UPPER_COMPONENT = st.text(alphabet=string.ascii_uppercase, min_size=1, max_size=4)

general_rel = st.lists(_GENERAL_COMPONENT, min_size=1, max_size=3).map("/".join)
upper_rel = st.lists(_UPPER_COMPONENT, min_size=1, max_size=3).map("/".join)


def oracle(text: str, prefix: str) -> str:
    """Independent statement of the rule: prefix followed by '/' or the end."""
    base = prefix.rstrip("/")
    return re.sub(re.escape(base) + r"(?:/|\Z)", PLACEHOLDER, text)


def boundary_occurrences(text: str, prefix: str) -> int:
    base = prefix.rstrip("/")
    return len(re.findall(re.escape(base) + r"(?:/|\Z)", text))


def path_texts(pair: ch.PrefixPair, rel, separators: list[str]):
    """Strings mixing prefix paths, sibling paths, bare prefixes and plain text."""
    token = st.one_of(
        rel.map(lambda r: pair.prefix + "/" + r),
        st.just(pair.prefix),
        rel.map(lambda r: pair.sibling + "/" + r),
        st.just(pair.sibling),
        rel,
        st.sampled_from(["", "note", "error:"]),
    )
    return st.lists(
        st.tuples(token, st.sampled_from(separators)), max_size=4
    ).map(lambda parts: "".join(t + s for t, s in parts))


def _json_like(text):
    """Raw cwd values: any JSON type, with texts nested inside lists and dicts."""
    leaf = st.one_of(st.none(), st.booleans(), st.integers(0, 9), text)
    return st.recursive(
        leaf,
        lambda inner: st.one_of(
            st.lists(inner, max_size=2),
            st.dictionaries(st.sampled_from(["cwd", "a"]), inner, max_size=2),
        ),
        max_leaves=4,
    )


def _map_strings(value, f):
    if isinstance(value, str):
        return f(value)
    if isinstance(value, (list, tuple)):
        return type(value)(_map_strings(v, f) for v in value)
    if isinstance(value, dict):
        return {k: _map_strings(v, f) for k, v in value.items()}
    return value


@st.composite
def grave_specs(draw, pair: ch.PrefixPair, rel, separators: list[str]) -> dict:
    """Draw the texts of one Grave. `build_grave` turns a spec into a dict."""
    text = path_texts(pair, rel, separators)
    opt = st.one_of(st.none(), text)
    return {
        "command": draw(text),
        "paths": [draw(text) for _ in range(4)],  # workspace, git_root, base_cwd, effective_cwd
        "raw": [draw(_json_like(text)) for _ in range(2)],
        "reasons": draw(st.lists(st.tuples(text, opt), max_size=3)),
        "warnings": draw(st.lists(text, max_size=3)),
        "candidates": draw(st.lists(text, max_size=3)),
        "captured": draw(st.lists(text, max_size=3)),
        "skipped": draw(st.lists(text, max_size=3)),
        "recoverability": draw(st.lists(text, max_size=3)),
        "records": draw(
            st.lists(
                st.tuples(
                    st.one_of(st.none(), st.lists(text, max_size=3)),
                    st.lists(st.tuples(text, opt), max_size=3),
                ),
                max_size=2,
            )
        ),
    }


def build_grave(spec: dict, f=lambda s: s) -> dict:
    """Build a Grave dict. `f` is applied to every in-scope string, never to `command`.

    Out-of-scope fields hold fixed values with no path in them.
    """
    ws, root, base, eff = (f(p) for p in spec["paths"])
    return {
        "schema_version": 1,
        "event_id": "0" * 26,
        "created_at": "2026-01-01T00:00:00Z",
        "command": spec["command"],
        "pattern_ids": ["rm"],
        "status": "PARTIAL",
        "raw_tool_input_cwd": _map_strings(spec["raw"][0], f),
        "raw_top_level_cwd": _map_strings(spec["raw"][1], f),
        "base_cwd": base,
        "effective_cwd": eff,
        "git_root": root,
        "workspace": ws,
        "status_reasons": [
            {"code": "files_skipped", "message": f(m), "detail": None if d is None else f(d)}
            for m, d in spec["reasons"]
        ],
        "warnings": [f(w) for w in spec["warnings"]],
        "candidates": [f(c) for c in spec["candidates"]],
        "captured_files": [
            {"path": f(p), "digest": "ab" * 32, "size": 3, "mode": 420, "mtime": "2026-01-01T00:00:00Z"}
            for p in spec["captured"]
        ],
        "skipped_files": [
            {"path": f(p), "reason_code": "too_large"} for p in spec["skipped"]
        ],
        "recoverability": [
            {"path": f(p), "outcome": "restored_verified", "label": "Can be raised"}
            for p in spec["recoverability"]
        ],
        "restore_records": [
            {
                "created_at": "2026-01-01T00:00:00Z",
                "overwrite": False,
                "requested_paths": None if req is None else [f(p) for p in req],
                "entries": [
                    {
                        "path": f(p),
                        "outcome": "restored_verified",
                        "verified": True,
                        "leftover_temp_path": None if t is None else f(t),
                    }
                    for p, t in entries
                ],
            }
            for req, entries in spec["records"]
        ],
    }


def strings_outside_command(grave: dict):
    """Every string in the Grave, ignoring the top-level `command` field."""

    def walk(v):
        if isinstance(v, str):
            yield v
        elif isinstance(v, list):
            for item in v:
                yield from walk(item)
        elif isinstance(v, dict):
            for item in v.values():
                yield from walk(item)

    for key, value in grave.items():
        if key != "command":
            yield from walk(value)


_ANY_SEPARATORS = ["", " ", ": ", "/", ","]
# No separator that can join two path tokens into a longer one.
_SAFE_SEPARATORS = [" ", ": ", ","]


# ---------------------------------------------------------------------------
# 2. Property 48: redaction scope and boundaries
# ---------------------------------------------------------------------------


@st.composite
def _pair_and_spec(draw, rel, separators):
    pair = draw(ch.prefix_pairs())
    return pair, draw(grave_specs(pair, rel, separators))


# Feature: crypt-dashboard, Property 48: Redaction substitutes every occurrence in scope, and nowhere else, at a boundary
# **Validates: Requirements 19.2, 19.5, 19.9**
@PBT
@given(_pair_and_spec(general_rel, _ANY_SEPARATORS))
def test_apply_redacts_exactly_the_in_scope_boundary_occurrences(drawn):
    """Every in-scope field is redacted at boundaries, `command` and the rest are untouched."""
    pair, spec = drawn
    grave = build_grave(spec)
    before = copy.deepcopy(grave)

    result = redact.apply(grave, pair.prefix)

    expected = build_grave(spec, lambda s: oracle(s, pair.prefix))
    assert result == expected
    assert result["command"] == spec["command"]
    assert grave == before  # input not mutated


# Feature: crypt-dashboard, Property 48: Redaction substitutes every occurrence in scope, and nowhere else, at a boundary
# **Validates: Requirements 19.2, 19.5, 19.9**
@PBT
@given(_pair_and_spec(upper_rel, _SAFE_SEPARATORS))
def test_apply_leaves_no_boundary_occurrence_outside_command(drawn):
    """After redaction no boundary occurrence of the prefix remains outside `command`."""
    pair, spec = drawn
    result = redact.apply(build_grave(spec), pair.prefix)

    for text in strings_outside_command(result):
        assert boundary_occurrences(text, pair.prefix) == 0


# Feature: crypt-dashboard, Property 48: Redaction substitutes every occurrence in scope, and nowhere else, at a boundary
# **Validates: Requirements 19.9**
@PBT
@given(st.data(), ch.prefix_pairs())
def test_apply_leaves_sibling_paths_unchanged(data, pair):
    """Fields holding only sibling-prefix paths come back identical."""
    sibling_only = st.one_of(
        upper_rel.map(lambda r: pair.sibling + "/" + r),
        st.just(pair.sibling),
    )
    spec = data.draw(grave_specs(pair, upper_rel, _ANY_SEPARATORS))
    spec = _replace_all_texts(spec, data.draw(sibling_only))
    grave = build_grave(spec)

    assert redact.apply(grave, pair.prefix) == grave


def _replace_all_texts(spec: dict, text: str) -> dict:
    """Same spec shape with every in-scope string set to `text` (command kept)."""
    out = _map_strings(spec, lambda s: text)
    out["command"] = spec["command"]
    return out


# Feature: crypt-dashboard, Property 48: Redaction substitutes every occurrence in scope, and nowhere else, at a boundary
# **Validates: Requirements 19.2, 19.9**
@PBT
@given(st.data(), ch.prefix_pairs(), upper_rel)
def test_replace_prefix_matches_oracle_and_skips_siblings(data, pair, rel):
    """replace_prefix agrees with the oracle on arbitrary mixed text.

    `rel` is uppercase so a sibling's relative part cannot itself contain the
    (lowercase) prefix at a boundary, which would be a legitimate match.
    """
    text = data.draw(path_texts(pair, st.just(rel), _ANY_SEPARATORS))

    assert redact.replace_prefix(text, pair.prefix) == oracle(text, pair.prefix)
    assert redact.replace_prefix(pair.sibling + "/" + rel, pair.prefix) == pair.sibling + "/" + rel
    assert redact.replace_prefix(pair.prefix + "/" + rel, pair.prefix) == PLACEHOLDER + rel
    assert redact.replace_prefix(pair.prefix, pair.prefix) == PLACEHOLDER


# Feature: crypt-dashboard, Property 48: Redaction substitutes every occurrence in scope, and nowhere else, at a boundary
# **Validates: Requirements 19.2, 19.5**
@PBT
@given(ch.manifest_dicts())
def test_apply_on_generated_manifests_keeps_shape_and_command(d):
    """On Manifest-shaped dicts, apply redacts the workspace and keeps everything else in place."""
    before = copy.deepcopy(d)
    result = redact.apply(d, d["workspace"])

    assert d == before
    assert result["command"] == d["command"]
    assert result["workspace"] == PLACEHOLDER
    assert set(result) == set(d)
    for key in ("event_id", "created_at", "status", "pattern_ids", "schema_version"):
        assert result[key] == d[key]
    assert [c["digest"] for c in result["captured_files"]] == [c["digest"] for c in d["captured_files"]]
    assert [c["size"] for c in result["captured_files"]] == [c["size"] for c in d["captured_files"]]
    assert len(result["restore_records"]) == len(d["restore_records"])


# Examples: the sibling-prefix collision cases named in the requirement.


def test_home_user_does_not_touch_home_username():
    grave = {
        "command": "rm -rf /home/user/old",
        "workspace": "/home/user",
        "git_root": "/home/username",
        "base_cwd": "/home/user/sub",
        "effective_cwd": "/home/username/sub",
        "warnings": ["see /home/user/a and /home/username/b"],
        "captured_files": [{"path": "/home/user/f.txt"}, {"path": "/home/username/f.txt"}],
        "skipped_files": [{"path": "/home/user2/f.txt", "reason_code": "too_large"}],
    }

    result = redact.apply(grave, "/home/user")

    assert result["command"] == "rm -rf /home/user/old"
    assert result["workspace"] == PLACEHOLDER
    assert result["git_root"] == "/home/username"
    assert result["base_cwd"] == PLACEHOLDER + "sub"
    assert result["effective_cwd"] == "/home/username/sub"
    assert result["warnings"] == [f"see {PLACEHOLDER}a and /home/username/b"]
    assert result["captured_files"] == [{"path": PLACEHOLDER + "f.txt"}, {"path": "/home/username/f.txt"}]
    assert result["skipped_files"] == [{"path": "/home/user2/f.txt", "reason_code": "too_large"}]


def test_extra_fields_redacted_and_trailing_slash_prefix_equivalent():
    grave = {
        "command": "ls /w",
        "candidates": ["/w/a", "/wx/a"],
        "recoverability": [{"path": "/w/a", "label": "Can be raised"}],
        "restore_records": [
            {
                "requested_paths": ["/w/a", "/wx/a"],
                "entries": [{"path": "/w/a", "leftover_temp_path": "/w/.tmp"}],
            }
        ],
        "raw_tool_input_cwd": {"cwd": "/w/sub"},
        "raw_top_level_cwd": 7,
    }

    result = redact.apply(grave, "/w/")

    assert result == redact.apply(grave, "/w")
    assert result["candidates"] == [PLACEHOLDER + "a", "/wx/a"]
    assert result["recoverability"][0]["path"] == PLACEHOLDER + "a"
    assert result["restore_records"][0]["requested_paths"] == [PLACEHOLDER + "a", "/wx/a"]
    assert result["restore_records"][0]["entries"][0] == {
        "path": PLACEHOLDER + "a",
        "leftover_temp_path": PLACEHOLDER + ".tmp",
    }
    assert result["raw_tool_input_cwd"] == {"cwd": PLACEHOLDER + "sub"}
    assert result["raw_top_level_cwd"] == 7
    assert result["command"] == "ls /w"


# ---------------------------------------------------------------------------
# 3. Property 49: the command field is left as recorded
# ---------------------------------------------------------------------------


def command_texts(prefix: str, sibling: str):
    """Commands that mention the prefix, a sibling, unicode text, or nothing at all."""
    unicode_text = st.text(max_size=12)  # any non-surrogate unicode, including controls
    word = st.one_of(
        st.just(prefix),
        st.just(prefix + "/"),
        general_rel.map(lambda r: prefix + "/" + r),
        general_rel.map(lambda r: "'" + prefix + "/" + r + "'"),
        st.just(sibling),
        general_rel.map(lambda r: sibling + "/" + r),
        st.sampled_from(["rm", "-rf", "git clean -fdx", "mv", ">", "&&", "\n", "\t", "\u00e9\u4e2d\U0001f480"]),
        unicode_text,
    )
    joined = st.lists(word, max_size=6).map(" ".join)
    return st.one_of(st.just(""), joined)


@st.composite
def _command_case(draw):
    """A prefix pair, a command, and the prefix to redact with.

    The redaction prefix is sometimes the pair's prefix (so the command often
    contains it) and sometimes the sibling or an unrelated path (so it often
    does not).
    """
    pair = draw(ch.prefix_pairs())
    command = draw(command_texts(pair.prefix, pair.sibling))
    redact_prefix = draw(
        st.sampled_from(
            [pair.prefix, pair.prefix + "/", pair.sibling, "/unrelated/elsewhere"]
        )
    )
    return pair, command, redact_prefix


# Feature: crypt-dashboard, Property 49: The `command` field is always left exactly as recorded
# **Validates: Requirements 19.3**
@PBT
@given(st.data(), _command_case())
def test_apply_never_changes_command_on_built_graves(data, case):
    """`command` comes back byte-for-byte, whether or not the prefix matches the workspace."""
    pair, command, redact_prefix = case
    spec = data.draw(grave_specs(pair, general_rel, _ANY_SEPARATORS))
    spec["command"] = command
    grave = build_grave(spec)

    result = redact.apply(grave, redact_prefix)

    assert result["command"] == grave["command"]
    assert result["command"].encode("utf-8") == command.encode("utf-8")
    assert grave["command"] == command  # input command untouched too


# Feature: crypt-dashboard, Property 49: The `command` field is always left exactly as recorded
# **Validates: Requirements 19.3**
@PBT
@given(st.data(), ch.manifest_dicts())
def test_apply_never_changes_command_on_generated_manifests(data, d):
    """On Manifest-shaped dicts, `command` survives with the workspace itself as the prefix.

    The command is rewritten to mention the manifest's own workspace (matching
    case) or a sibling of it (non-matching case), plus unicode and empty forms.
    """
    ws = d["workspace"]
    sibling = ws.rstrip("/") + "x"
    d = dict(d)
    d["command"] = data.draw(command_texts(ws.rstrip("/") or ws, sibling))
    recorded = d["command"]

    for prefix in (ws, sibling, "/unrelated/elsewhere"):
        result = redact.apply(d, prefix)
        assert result["command"] == recorded
        assert result["command"].encode("utf-8") == recorded.encode("utf-8")
    assert d["command"] == recorded


def test_command_with_prefix_is_kept_while_other_fields_are_redacted():
    command = "rm -rf /w/a /wx/b '/w/\u00e9' "
    grave = {"command": command, "workspace": "/w", "warnings": ["see /w/a"]}

    result = redact.apply(grave, "/w")

    assert result["command"] == command
    assert result["warnings"] == [f"see {PLACEHOLDER}a"]
    assert redact.apply({"command": "", "workspace": "/w"}, "/w")["command"] == ""
