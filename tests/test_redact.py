"""Tests for reliquary.crypt.redact.

Sections:
1. Shared strategies and the independent oracle.
2. Property 48: redaction substitutes every occurrence in scope, and nowhere
   else, at a boundary (task 3.2).
3. Property 49: the `command` field is left as recorded (task 3.3, at the end).
4. Property 52: per-manifest prefix isolation (task 3.4, at the end).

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
BARE_PLACEHOLDER = "<workspace>"

# What may follow a prefix for it to count: a separator, or (lookahead only) a
# colon, a space or a quote, or the end of the string.
_BOUNDARY_TAIL = "(?:/|(?=[: '\"`])|\\Z)"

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
    """Independent statement of the rule.

    The prefix counts when followed by '/', a colon, a space, a quote (single,
    double, backtick) or the end of the string. '/' is consumed and the
    placeholder keeps its slash. At the end of the string the placeholder also
    keeps its slash. Before a colon, space or quote the bare placeholder
    replaces only the prefix and that character stays.
    """
    base = prefix.rstrip("/")

    def sub(m: re.Match) -> str:
        if m.group(0).endswith("/") or m.end() == len(text):
            return PLACEHOLDER
        return BARE_PLACEHOLDER

    return re.sub(re.escape(base) + _BOUNDARY_TAIL, sub, text)


def boundary_occurrences(text: str, prefix: str) -> int:
    base = prefix.rstrip("/")
    return len(re.findall(re.escape(base) + _BOUNDARY_TAIL, text))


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


# Messages that carry the workspace prefix, built from the real prefix. Each
# entry is (template, expected). `{p}` is the prefix and `{r}` a relative part.
# A separator keeps today's shape ("<workspace>/" consumes the slash). A colon,
# space or quote keeps that character and gets the bare "<workspace>". The end
# of the string keeps "<workspace>/", as it always has.
_MESSAGE_CASES = [
    ("cannot read {p}/{r}: denied", "cannot read <workspace>/{r}: denied"),
    ("cannot read {p}: denied", "cannot read <workspace>: denied"),
    ("cannot read '{p}'", "cannot read '<workspace>'"),
    ('cannot read "{p}"', 'cannot read "<workspace>"'),
    ("cannot read `{p}`", "cannot read `<workspace>`"),
    ("cannot read {p} ", "cannot read <workspace> "),
    ("cannot read {p} now", "cannot read <workspace> now"),
    ("{p}", "<workspace>/"),
    ("cannot read {p}", "cannot read <workspace>/"),
]

# Characters that must never count as a boundary after the prefix.
_SIBLING_TAILS = ["name", "2", "-x", ".bak", "_y", "x/y"]


def _scoped_grave(message: str) -> dict:
    """A Grave whose warning, status reason and captured file path all hold `message`."""
    return {
        "command": message,
        "warnings": [message],
        "status_reasons": [{"code": "files_skipped", "message": message, "detail": message}],
        "captured_files": [{"path": message, "digest": "ab" * 32}],
    }


def _assert_scoped(result: dict, message: str, command: str) -> None:
    assert result["command"] == command
    assert result["warnings"] == [message]
    assert result["status_reasons"] == [
        {"code": "files_skipped", "message": message, "detail": message}
    ]
    assert result["captured_files"] == [{"path": message, "digest": "ab" * 32}]


# Feature: crypt-dashboard, Property 48: Redaction substitutes every occurrence in scope, and nowhere else, at a boundary
# **Validates: Requirements 19.2, 19.5, 19.9**
@PBT
@given(ch.prefix_pairs(), upper_rel, st.sampled_from(_MESSAGE_CASES), st.sampled_from(_SIBLING_TAILS))
def test_message_boundaries_redact_prefix_and_leave_siblings(pair, rel, case, tail):
    """A prefix before a separator, colon, space, quote or the end is redacted, a sibling never."""
    template, expected_template = case
    message = template.format(p=pair.prefix, r=rel)
    expected = expected_template.format(r=rel)

    assert redact.replace_prefix(message, pair.prefix) == expected
    _assert_scoped(redact.apply(_scoped_grave(message), pair.prefix), expected, message)

    sibling = pair.prefix + tail
    sibling_message = template.format(p=sibling, r=rel)
    assert redact.replace_prefix(sibling_message, pair.prefix) == sibling_message
    _assert_scoped(
        redact.apply(_scoped_grave(sibling_message), pair.prefix), sibling_message, sibling_message
    )


def test_denied_messages_and_bare_prefix_boundaries():
    p = "/home/user"

    assert redact.replace_prefix(f"cannot read {p}/x: denied", p) == "cannot read <workspace>/x: denied"
    assert redact.replace_prefix(f"cannot read {p}: denied", p) == "cannot read <workspace>: denied"
    assert redact.replace_prefix(f"'{p}'", p) == "'<workspace>'"
    assert redact.replace_prefix(f'"{p}"', p) == '"<workspace>"'
    assert redact.replace_prefix(f"`{p}`", p) == "`<workspace>`"
    assert redact.replace_prefix(f"{p} ", p) == "<workspace> "
    assert redact.replace_prefix(p, p) == PLACEHOLDER
    assert redact.replace_prefix(f"see {p}", p) == "see " + PLACEHOLDER
    assert redact.replace_prefix(f"{p}: {p}/a '{p}'", p) == "<workspace>: <workspace>/a '<workspace>'"

    for sibling in ("/home/username", "/home/user2", "/home/user-x", "/home/user.bak", "/home/user_y"):
        for text in (f"cannot read {sibling}: denied", f"'{sibling}'", f"{sibling} ", sibling, f"{sibling}/f"):
            assert redact.replace_prefix(text, p) == text

    # In scope fields: warnings, a status reason message and detail, a captured path.
    message = f"cannot read {p}: denied"
    grave = _scoped_grave(message)
    grave["status_reasons"][0]["detail"] = f"'{p}'"
    grave["captured_files"][0]["path"] = f"{p}/x: denied"
    before = copy.deepcopy(grave)

    result = redact.apply(grave, p)

    assert grave == before
    assert result["command"] == message
    assert result["warnings"] == ["cannot read <workspace>: denied"]
    assert result["status_reasons"][0]["message"] == "cannot read <workspace>: denied"
    assert result["status_reasons"][0]["detail"] == "'<workspace>'"
    assert result["captured_files"][0]["path"] == "<workspace>/x: denied"

    siblings = [f"cannot read /home/{n}: denied" for n in ("username", "user2", "user-x", "user.bak")]
    sibling_grave = {
        "command": "ls",
        "warnings": siblings,
        "status_reasons": [{"code": "c", "message": siblings[0], "detail": siblings[1]}],
        "captured_files": [{"path": s} for s in siblings],
    }
    assert redact.apply(sibling_grave, p) == sibling_grave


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


# ---------------------------------------------------------------------------
# 4. Property 52: per-manifest prefix isolation
# ---------------------------------------------------------------------------

# Distinct first components, so no extra prefix is nested in another and none
# can sit inside a sibling-pair prefix (which is lowercase).
_EXTRA_ROOTS = ["/Srv", "/Opt", "/Data"]


@st.composite
def _prefix_sets(draw):
    """Distinct, non-nested Workspace_Prefix values, always with a sibling-prefix pair."""
    pair = draw(ch.prefix_pairs())
    roots = draw(st.lists(st.sampled_from(_EXTRA_ROOTS), unique=True, max_size=2))
    extras = [root + "/" + draw(upper_rel) for root in roots]
    return [pair.prefix, pair.sibling] + extras


def _mixed_texts(prefixes: list[str]):
    """Strings that mention every prefix, as a path, bare, or next to plain text."""
    token = st.one_of(
        st.sampled_from(prefixes).flatmap(lambda p: upper_rel.map(lambda r: p + "/" + r)),
        st.sampled_from(prefixes),
        upper_rel,
        st.sampled_from(["", "note", "error:"]),
    )
    return st.lists(
        st.tuples(token, st.sampled_from(_SAFE_SEPARATORS)), max_size=4
    ).map(lambda parts: "".join(t + s for t, s in parts))


@st.composite
def _mixed_specs(draw, prefixes: list[str]) -> dict:
    """Like `grave_specs`, but every string may mention any of the prefixes."""
    text = _mixed_texts(prefixes)
    opt = st.one_of(st.none(), text)
    return {
        "command": draw(text),
        "paths": [draw(text) for _ in range(4)],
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


@st.composite
def _export_runs(draw):
    """Several graves, one per prefix, each mentioning all the prefixes, and an order to process them in."""
    prefixes = draw(_prefix_sets())
    specs = [draw(_mixed_specs(prefixes)) for _ in prefixes]
    order = draw(st.permutations(range(len(prefixes))))
    return prefixes, specs, list(order)


# Feature: crypt-dashboard, Property 52: Distinct manifests' prefixes never cross-contaminate
# **Validates: Requirements 19.8**
@PBT
@given(_export_runs())
def test_each_grave_is_redacted_only_with_its_own_prefix(run):
    """Grave i is redacted by its own prefix alone, in any processing order."""
    prefixes, specs, order = run
    graves = [build_grave(s) for s in specs]
    before = copy.deepcopy(graves)

    # Process in a drawn order, as an export loop over many Manifests would.
    results: dict[int, dict] = {}
    for i in order:
        results[i] = redact.apply(graves[i], prefixes[i])

    assert graves == before
    for i, spec in enumerate(specs):
        own = prefixes[i]
        # Equal to redacting with the own prefix only, by the independent oracle.
        assert results[i] == build_grave(spec, lambda s: oracle(s, own))
        assert results[i]["command"] == spec["command"]
        assert not any(boundary_occurrences(t, own) for t in strings_outside_command(results[i]))
        # Every other grave's prefix text is exactly as it was.
        for j, other in enumerate(prefixes):
            if j == i:
                continue
            old = [boundary_occurrences(t, other) for t in strings_outside_command(graves[i])]
            new = [boundary_occurrences(t, other) for t in strings_outside_command(results[i])]
            assert new == old


# Feature: crypt-dashboard, Property 52: Distinct manifests' prefixes never cross-contaminate
# **Validates: Requirements 19.8**
@PBT
@given(_export_runs())
def test_redaction_of_one_grave_does_not_depend_on_the_others(run):
    """The result for grave i is the same alone, in a batch, reversed, or with another grave removed."""
    prefixes, specs, order = run
    graves = [build_grave(s) for s in specs]
    n = len(graves)

    alone = [redact.apply(graves[i], prefixes[i]) for i in range(n)]
    reversed_run = {i: redact.apply(graves[i], prefixes[i]) for i in reversed(range(n))}
    shuffled = {i: redact.apply(graves[i], prefixes[i]) for i in order}

    for i in range(n):
        assert reversed_run[i] == alone[i]
        assert shuffled[i] == alone[i]

    # Dropping any one other grave from the run changes nothing for the rest.
    for dropped in range(n):
        for i in range(n):
            if i == dropped:
                continue
            assert redact.apply(graves[i], prefixes[i]) == alone[i]


# Feature: crypt-dashboard, Property 52: Distinct manifests' prefixes never cross-contaminate
# **Validates: Requirements 19.8**
@PBT
@given(_export_runs())
def test_another_graves_prefix_substitutes_only_its_own_text(run):
    """Using prefix j on grave i substitutes j's text only, never grave i's own prefix."""
    prefixes, specs, _order = run
    graves = [build_grave(s) for s in specs]

    for i, spec in enumerate(specs):
        for j, other in enumerate(prefixes):
            if j == i:
                continue
            crossed = redact.apply(graves[i], other)
            assert crossed == build_grave(spec, lambda s: oracle(s, other))
            old = [boundary_occurrences(t, prefixes[i]) for t in strings_outside_command(graves[i])]
            new = [boundary_occurrences(t, prefixes[i]) for t in strings_outside_command(crossed)]
            assert new == old


def test_sibling_prefixes_and_cross_mentions_in_three_graves():
    """/home/user, /home/username and a grave that names another grave's workspace."""
    a = {
        "command": "rm -rf /home/user/x",
        "workspace": "/home/user",
        "git_root": "/home/user",
        "warnings": ["see /home/user/a and /home/username/b and /srv/app/c"],
        "captured_files": [{"path": "/home/user/f"}, {"path": "/home/username/f"}],
    }
    b = {
        "command": "ls /home/username",
        "workspace": "/home/username",
        "git_root": "/home/username",
        "warnings": ["see /home/username/b and /home/user/a"],
        "captured_files": [{"path": "/home/username/f"}, {"path": "/home/user/f"}],
    }
    c = {
        "command": "mv /home/user/a /srv/app/a",
        "workspace": "/srv/app",
        "git_root": "/srv/app",
        "warnings": ["copied from /home/user/a and /home/username/b to /srv/app/a"],
        "captured_files": [{"path": "/srv/app/a"}, {"path": "/home/user/a"}],
    }
    graves = {"/home/user": a, "/home/username": b, "/srv/app": c}

    forward = {p: redact.apply(g, p) for p, g in graves.items()}
    backward = {p: redact.apply(g, p) for p, g in reversed(list(graves.items()))}
    assert forward == backward

    ra, rb, rc = forward["/home/user"], forward["/home/username"], forward["/srv/app"]
    assert ra["workspace"] == PLACEHOLDER
    assert ra["warnings"] == [f"see {PLACEHOLDER}a and /home/username/b and /srv/app/c"]
    assert ra["captured_files"] == [{"path": PLACEHOLDER + "f"}, {"path": "/home/username/f"}]
    assert rb["workspace"] == PLACEHOLDER
    assert rb["warnings"] == [f"see {PLACEHOLDER}b and /home/user/a"]
    assert rb["captured_files"] == [{"path": PLACEHOLDER + "f"}, {"path": "/home/user/f"}]
    assert rc["workspace"] == PLACEHOLDER
    assert rc["warnings"] == [f"copied from /home/user/a and /home/username/b to {PLACEHOLDER}a"]
    assert rc["captured_files"] == [{"path": PLACEHOLDER + "a"}, {"path": "/home/user/a"}]
    for g, r in ((a, ra), (b, rb), (c, rc)):
        assert r["command"] == g["command"]
