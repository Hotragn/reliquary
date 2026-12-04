"""Static checks for the crypt front end and the strings the crypt emits.

Sections are appended by later tasks. Shared helpers live at the top.

Rules for this file: synthetic data only, RELIQUARY_HOME never points at the
real store, and no em or en dash appears anywhere in it. The two dash
characters are built from code points below.
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parent))

from reliquary import manifest as manifest_mod  # noqa: E402
from reliquary.crypt import auth, export, view  # noqa: E402

import crypt_helpers as helpers  # noqa: E402
import strategies as core  # noqa: E402

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

CRYPT_ROOT = Path(__file__).resolve().parent.parent / "src" / "reliquary" / "crypt"
STATIC_ROOT = CRYPT_ROOT / "static"
THEME_CSS = STATIC_ROOT / "css" / "theme.css"
INDEX_HTML = STATIC_ROOT / "index.html"
JS_MODULES = ("api.js", "data.js", "time.js", "render.js", "app.js")

#: Python modules whose string constants are server or UI messages.
MESSAGE_MODULES = ("server.py", "view.py", "auth.py", "export.py", "redact.py")

EM_DASH = chr(0x2014)
EN_DASH = chr(0x2013)
DASHES = (EM_DASH, EN_DASH)

#: Out of scope terms (Requirement 16.6 plus the out-of-scope list of the
#: product rules). Separators between words may be spaces, hyphens or underscores.
OUT_OF_SCOPE_PATTERN = re.compile(
    r"wet[\s_-]*ink"
    r"|team[\s_-]*polic(?:y|ies)"
    r"|central[\s_-]*audit"
    r"|other[\s_-]*agents?"
    r"|user[\s_-]*prompt[\s_-]*submit"
    r"|steering[\s_-]*re[\s_-]*injection",
    re.IGNORECASE,
)

#: A file is text if it has one of these extensions. Others are skipped by the text scans.
TEXT_EXTENSIONS = frozenset({".html", ".css", ".js", ".json", ".svg", ".txt", ".md", ""})

PBT = settings(
    max_examples=120,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.filter_too_much],
)


def static_assets() -> list[Path]:
    """Every regular file under static/, sorted, excluding .gitkeep placeholders."""
    return sorted(p for p in STATIC_ROOT.rglob("*") if p.is_file() and p.name != ".gitkeep")


def text_assets() -> list[Path]:
    return [p for p in static_assets() if p.suffix.lower() in TEXT_EXTENSIONS]


def read_asset(rel: str) -> str:
    return (STATIC_ROOT / rel).read_text(encoding="utf-8")


def message_sources() -> list[Path]:
    return [CRYPT_ROOT / name for name in MESSAGE_MODULES]


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                if isinstance(body[0].value.value, str):
                    ids.add(id(body[0].value))
    return ids


def string_constants(path: Path, include_docstrings: bool = True) -> list[str]:
    """Every string constant in a Python source file, found with ast.

    f-string literal parts are included (they are ast.Constant nodes inside JoinedStr).
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    skip = set() if include_docstrings else _docstring_nodes(tree)
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip
    ]


def find_dashes(text: str) -> list[str]:
    """The em or en dash characters found in text, in order."""
    return [ch for ch in text if ch in DASHES]


def find_out_of_scope(text: str) -> list[str]:
    """Out of scope terms found in text (case-insensitive)."""
    return [m.group(0) for m in OUT_OF_SCOPE_PATTERN.finditer(text)]


def string_leaves(value: Any) -> Iterator[str]:
    """Every string in a nested dict, list or tuple, keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from string_leaves(k)
            yield from string_leaves(v)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from string_leaves(item)


# ---------------------------------------------------------------------------
# Asset list sanity (shared by later sections)
# ---------------------------------------------------------------------------


def test_expected_static_assets_exist() -> None:
    names = {p.relative_to(STATIC_ROOT).as_posix() for p in static_assets()}
    expected = {"index.html", "css/theme.css"} | {f"js/{n}" for n in JS_MODULES}
    assert expected <= names


# ---------------------------------------------------------------------------
# Property 33: No em dash or en dash in anything the UI emits
# ---------------------------------------------------------------------------

_dash_inserts = st.sampled_from(DASHES)
_plain_chars = st.characters(blacklist_characters=DASHES, blacklist_categories=("Cs",))


# Feature: crypt-dashboard, Property 33: No em dash or en dash in anything the UI emits
# Validates: Requirements 16.5, 20.6
@PBT
@given(
    before=st.text(_plain_chars, max_size=30),
    dash=_dash_inserts,
    after=st.text(_plain_chars, max_size=30),
)
def test_dash_scanner_flags_generated_em_and_en_dashes(before: str, dash: str, after: str) -> None:
    """The scanner is not vacuous: text carrying U+2014 or U+2013 is flagged."""
    assert find_dashes(before + dash + after) == [dash]


# Feature: crypt-dashboard, Property 33: No em dash or en dash in anything the UI emits
# Validates: Requirements 16.5, 20.6
@PBT
@given(text=st.text(_plain_chars, max_size=80))
def test_dash_scanner_passes_generated_text_without_dashes(text: str) -> None:
    assert find_dashes(text) == []


def test_dash_scanner_flags_both_code_points_explicitly() -> None:
    assert ord(EM_DASH) == 0x2014 and ord(EN_DASH) == 0x2013
    assert find_dashes("a" + chr(0x2014) + "b") == [chr(0x2014)]
    assert find_dashes("a" + chr(0x2013) + "b") == [chr(0x2013)]
    assert find_dashes("a-b, c: d.") == []


# Feature: crypt-dashboard, Property 33: No em dash or en dash in anything the UI emits
# Validates: Requirements 16.5, 20.6
def test_no_dash_in_any_static_asset() -> None:
    assets = text_assets()
    assert assets, "no static assets found to scan"
    offenders = {
        p.relative_to(STATIC_ROOT).as_posix(): find_dashes(p.read_text(encoding="utf-8"))
        for p in assets
    }
    assert {k: v for k, v in offenders.items() if v} == {}


# Feature: crypt-dashboard, Property 33: No em dash or en dash in anything the UI emits
# Validates: Requirements 16.5, 20.6
@pytest.mark.parametrize("path", message_sources(), ids=lambda p: p.name)
def test_no_dash_in_server_message_sources(path: Path) -> None:
    """String constants (ast) and the raw source text of each message module."""
    assert path.is_file(), f"{path.name} is missing"
    bad_constants = [s for s in string_constants(path) if find_dashes(s)]
    assert bad_constants == []
    assert find_dashes(path.read_text(encoding="utf-8")) == []


# Feature: crypt-dashboard, Property 33: No em dash or en dash in anything the UI emits
# Validates: Requirements 16.5, 20.6
def test_no_dash_in_crypt_help_text() -> None:
    """`reliquary crypt --help` text. Skipped while cli.py has no crypt subcommand."""
    cli_path = CRYPT_ROOT.parent / "cli.py"
    if not cli_path.is_file():
        pytest.skip("SKIPPED PART: src/reliquary/cli.py does not exist yet (crypt --help scan not run)")
    cli = importlib.import_module("reliquary.cli")
    adder = getattr(cli, "add_crypt_subcommand", None)
    if adder is None:
        pytest.skip(
            "SKIPPED PART: reliquary.cli has no add_crypt_subcommand yet (crypt --help scan not run)"
        )
    import argparse

    parser = argparse.ArgumentParser(prog="reliquary")
    subparsers = parser.add_subparsers(dest="command")
    adder(subparsers)
    crypt_parser = subparsers.choices["crypt"]
    help_text = crypt_parser.format_help() + (crypt_parser.description or "")
    assert find_dashes(help_text) == []
    assert find_out_of_scope(help_text) == []


# ---------------------------------------------------------------------------
# Property 34: No out-of-scope reference in anything the UI emits
# ---------------------------------------------------------------------------

_TERMS = ("Wet Ink", "team policy", "central audit", "other agents")


def _random_case(draw: Any, term: str) -> str:
    return "".join(ch.upper() if draw(st.booleans()) else ch.lower() for ch in term)


@st.composite
def _text_with_term(draw: Any) -> tuple[str, str]:
    term = _random_case(draw, draw(st.sampled_from(_TERMS)))
    before = draw(st.text(st.characters(whitelist_categories=("L", "N", "Zs")), max_size=20))
    after = draw(st.text(st.characters(whitelist_categories=("L", "N", "Zs")), max_size=20))
    return before + term + after, term


# Feature: crypt-dashboard, Property 34: No out-of-scope reference in anything the UI emits
# Validates: Requirements 16.6
@PBT
@given(case=_text_with_term())
def test_out_of_scope_scanner_flags_generated_terms_in_any_case(case: tuple[str, str]) -> None:
    text, term = case
    assert term.lower() in [m.lower() for m in find_out_of_scope(text)]


# Feature: crypt-dashboard, Property 34: No out-of-scope reference in anything the UI emits
# Validates: Requirements 16.6
@PBT
@given(text=st.text(st.characters(whitelist_categories=("N",), whitelist_characters="abcdfghjklmpqrsvxyz "), max_size=60))
def test_out_of_scope_scanner_passes_unrelated_text(text: str) -> None:
    assert find_out_of_scope(text) == []


# Feature: crypt-dashboard, Property 34: No out-of-scope reference in anything the UI emits
# Validates: Requirements 16.6
def test_no_out_of_scope_term_in_any_static_asset() -> None:
    assets = text_assets()
    assert assets
    offenders = {
        p.relative_to(STATIC_ROOT).as_posix(): find_out_of_scope(p.read_text(encoding="utf-8"))
        for p in assets
    }
    assert {k: v for k, v in offenders.items() if v} == {}


# Feature: crypt-dashboard, Property 34: No out-of-scope reference in anything the UI emits
# Validates: Requirements 16.6
@pytest.mark.parametrize("path", message_sources(), ids=lambda p: p.name)
def test_no_out_of_scope_term_in_server_message_strings(path: Path) -> None:
    """String constants only (docstrings excluded: they are not emitted)."""
    assert path.is_file(), f"{path.name} is missing"
    bad = [s for s in string_constants(path, include_docstrings=False) if find_out_of_scope(s)]
    assert bad == []


def _user_data_is_clean(m: manifest_mod.Manifest) -> bool:
    """True if no string in the manifest itself carries a dash or an out-of-scope term.

    Recorded values (commands, paths, details) are echoed as recorded, so a
    violation in them would not come from the view. Filtering them out makes
    any hit below the view's own text.
    """
    leaves = list(string_leaves(manifest_mod.manifest_to_dict(m)))
    return not any(find_dashes(s) or find_out_of_scope(s) for s in leaves)


def _view_outputs(m: manifest_mod.Manifest, present: bool) -> list[dict]:
    blob_present = {c.digest: present for c in m.captured_files}
    blob_present.update({c.path: present for c in m.captured_files})
    result = {
        "event_id": m.event_id,
        "entries": [
            {"path": c.path, "outcome": "restored_verified", "outcome_reason": None, "verified": True}
            for c in m.captured_files
        ],
        "summary": {"restored_verified": len(m.captured_files)},
        "all_selected_verified": True,
        "recorded": present,
        "note": None if m.captured_files else "nothing_to_restore",
    }
    return [
        view.to_grave_list([m]),
        view.to_grave_summary(m).to_dict(),
        view.to_grave_detail(m),
        view.to_grave_detail(m, blob_present=blob_present),
        view.to_raise_response(result),
    ]


# Feature: crypt-dashboard, Property 34: No out-of-scope reference in anything the UI emits
# Validates: Requirements 16.6
# Feature: crypt-dashboard, Property 33: No em dash or en dash in anything the UI emits
# Validates: Requirements 16.5
@PBT
@given(m=core.manifests(), present=st.booleans())
def test_generated_grave_views_have_no_dash_or_out_of_scope_term(
    m: manifest_mod.Manifest, present: bool
) -> None:
    if not _user_data_is_clean(m):
        return
    for output in _view_outputs(m, present):
        for text in string_leaves(output):
            assert find_dashes(text) == [], text
            assert find_out_of_scope(text) == [], text


def test_fixed_status_and_badge_views_have_no_dash_or_out_of_scope_term() -> None:
    outputs: list[Any] = [view.all_status_views()]
    outputs += [view.verified_badge(v).to_dict() for v in (True, False, None)]
    for output in outputs:
        for text in string_leaves(output):
            assert find_dashes(text) == [], text
            assert find_out_of_scope(text) == [], text


# ---------------------------------------------------------------------------
# Property 36: The defined palette meets its contrast thresholds
# ---------------------------------------------------------------------------

_HEX_TOKEN = re.compile(r"(--[a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{6})\s*;")

SURFACES = ("--stone-bg", "--stone-slab", "--stone-raised", "--stone-well")
ACCENTS = ("--candle-protected", "--candle-partial", "--candle-out", "--candle-unlit")
#: Surfaces that carry text in an accent color (status labels, legend items,
#: recoverability labels, badges, links). --stone-raised only backs the export
#: banner, buttons, selects and alert boxes, where accents are used for borders
#: (3 to 1 applies) and the text is parchment. test_no_accent_text_rule_uses_raised_surface
#: checks that no single rule combines the two.
ACCENT_TEXT_SURFACES = ("--stone-bg", "--stone-slab", "--stone-well")
BODY_TEXT = ("--parchment-text", "--parchment-muted")


def palette() -> dict[str, tuple[int, int, int]]:
    """Hex custom properties of the :root block in the real theme.css."""
    css = THEME_CSS.read_text(encoding="utf-8")
    match = re.search(r":root\s*\{(.*?)\n\}", css, re.DOTALL)
    assert match, ":root block not found in theme.css"
    tokens = {}
    for name, value in _HEX_TOKEN.findall(match.group(1)):
        tokens[name] = tuple(int(value[i : i + 2], 16) for i in (1, 3, 5))
    return tokens


def _linear(channel: int) -> float:
    c = channel / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(rgb: tuple[int, int, int]) -> float:
    r, g, b = (_linear(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def test_contrast_function_known_values() -> None:
    assert contrast((0, 0, 0), (255, 255, 255)) == pytest.approx(21.0)
    assert contrast((255, 255, 255), (255, 255, 255)) == pytest.approx(1.0)
    assert contrast((119, 119, 119), (255, 255, 255)) == pytest.approx(4.48, abs=0.01)


def test_palette_parses_every_expected_token() -> None:
    tokens = palette()
    for name in SURFACES + ACCENTS + BODY_TEXT + ("--focus-ring", "--stone-edge", "--on-accent"):
        assert name in tokens, f"{name} missing from theme.css :root"


# Feature: crypt-dashboard, Property 36: The defined palette meets its contrast thresholds
# Validates: Requirements 14.1, 14.3
@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("text", BODY_TEXT)
def test_body_text_meets_4_5_on_every_surface(text: str, surface: str) -> None:
    tokens = palette()
    assert contrast(tokens[text], tokens[surface]) >= 4.5


# Feature: crypt-dashboard, Property 36: The defined palette meets its contrast thresholds
# Validates: Requirements 14.1, 14.3
@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("accent", ACCENTS)
def test_accents_meet_3_to_1_on_every_surface(accent: str, surface: str) -> None:
    tokens = palette()
    assert contrast(tokens[accent], tokens[surface]) >= 3.0


# Feature: crypt-dashboard, Property 36: The defined palette meets its contrast thresholds
# Validates: Requirements 14.1
@pytest.mark.parametrize("surface", ACCENT_TEXT_SURFACES)
@pytest.mark.parametrize("accent", ACCENTS)
def test_accent_text_meets_4_5_on_every_surface(accent: str, surface: str) -> None:
    """The CSS sets text in accent colors (status labels, badges, recoverability
    labels), so every accent must meet the body text threshold on the surfaces
    that carry accent text."""
    tokens = palette()
    assert contrast(tokens[accent], tokens[surface]) >= 4.5


# Feature: crypt-dashboard, Property 36: The defined palette meets its contrast thresholds
# Validates: Requirements 14.1
def test_no_accent_text_rule_uses_raised_surface() -> None:
    """Cheap CSS check: no rule sets an accent text color on --stone-raised.

    --candle-out and --candle-unlit measure under 4.5 on --stone-raised (they
    pass 3 to 1), which is fine only while they are borders there.
    """
    css = re.sub(r"/\*.*?\*/", "", THEME_CSS.read_text(encoding="utf-8"), flags=re.DOTALL)
    offenders = []
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        has_raised = re.search(r"background[^;]*var\(--stone-raised\)", body)
        text_color = re.search(r"(?<![-\w])color\s*:\s*var\(--(?:candle-[a-z]+|accent)\)", body)
        if has_raised and text_color:
            offenders.append(selector.strip())
    assert offenders == []


# Feature: crypt-dashboard, Property 36: The defined palette meets its contrast thresholds
# Validates: Requirements 14.3
@pytest.mark.parametrize("surface", SURFACES)
def test_focus_ring_and_edge_meet_3_to_1_on_every_surface(surface: str) -> None:
    tokens = palette()
    assert contrast(tokens["--focus-ring"], tokens[surface]) >= 3.0
    assert contrast(tokens["--stone-edge"], tokens[surface]) >= 3.0


# Feature: crypt-dashboard, Property 36: The defined palette meets its contrast thresholds
# Validates: Requirements 14.1
@pytest.mark.parametrize("fill", ("--candle-out", "--candle-partial"))
def test_text_on_filled_accent_meets_4_5(fill: str) -> None:
    """theme.css sets --on-accent text on filled --candle-out and --candle-partial."""
    tokens = palette()
    assert contrast(tokens["--on-accent"], tokens[fill]) >= 4.5


# Feature: crypt-dashboard, Property 36: The defined palette meets its contrast thresholds
# Validates: Requirements 14.1, 14.3
@PBT
@given(
    surface=st.sampled_from(SURFACES),
    accent=st.sampled_from(ACCENTS),
    text=st.sampled_from(BODY_TEXT),
)
def test_every_token_pairing_meets_its_threshold(surface: str, accent: str, text: str) -> None:
    tokens = palette()
    assert contrast(tokens[text], tokens[surface]) >= 4.5
    assert contrast(tokens[accent], tokens[surface]) >= 3.0
    if surface in ACCENT_TEXT_SURFACES:
        assert contrast(tokens[accent], tokens[surface]) >= 4.5
    assert contrast(tokens["--focus-ring"], tokens[surface]) >= 3.0


# ---------------------------------------------------------------------------
# Shared helpers for Properties 35, 45, 46 and 47
# ---------------------------------------------------------------------------

#: Export tests write real files under tmp_path, one directory per example.
PBT_FS = settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[
        HealthCheck.too_slow,
        HealthCheck.data_too_large,
        HealthCheck.filter_too_much,
        HealthCheck.function_scoped_fixture,
    ],
)

_HEX64 = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")


def _skip_js_string(code: str, start: int) -> int:
    """Index of the closing quote of the string literal that opens at `start`."""
    quote = code[start]
    i = start + 1
    while i < len(code):
        if code[i] == "\\":
            i += 2
            continue
        if code[i] == quote:
            return i
        i += 1
    return len(code) - 1


def strip_js_comments(src: str) -> str:
    """Remove block and line comments from JavaScript, respecting string literals.

    Structural helper only: it does not parse regex literals, which the crypt
    scripts do not use in a way that confuses it.
    """
    out: list[str] = []
    i = 0
    while i < len(src):
        ch = src[i]
        if ch in "\"'`":
            end = _skip_js_string(src, i)
            out.append(src[i : end + 1])
            i = end + 1
        elif src.startswith("/*", i):
            end = src.find("*/", i + 2)
            i = len(src) if end < 0 else end + 2
        elif src.startswith("//", i):
            end = src.find("\n", i)
            i = len(src) if end < 0 else end
        else:
            out.append(ch)
            i += 1
    return "".join(out)


_JS_FUNC = re.compile(r"(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(")


def js_functions(src: str) -> dict[str, str]:
    """Map each named function declaration to its body text (comments removed)."""
    code = strip_js_comments(src)
    found: dict[str, str] = {}
    for match in _JS_FUNC.finditer(code):
        open_at = code.find("{", match.end())
        if open_at < 0:
            continue
        depth = 0
        i = open_at
        while i < len(code):
            ch = code[i]
            if ch in "\"'`":
                i = _skip_js_string(code, i)
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        found[match.group(1)] = code[open_at + 1 : i]
    return found


def squash(text: str) -> str:
    """Collapse all whitespace runs to one space, for layout-independent matching."""
    return re.sub(r"\s+", " ", text).strip()


def dict_keys(value: Any) -> Iterator[str]:
    """Every dict key in a nested structure."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from dict_keys(v)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from dict_keys(item)


# ---------------------------------------------------------------------------
# Property 35: Reduced-motion rendering preserves information and controls
# ---------------------------------------------------------------------------

MOTION_GUARD = "@media (prefers-reduced-motion: no-preference)"
_MOTION_DECL = re.compile(r"(?:-[a-z]+-)?(?:animation|transition|scroll-behavior)(?:-[a-z-]+)?\s*:")
#: Properties allowed inside the guard: they change how things move or fade,
#: never which text or controls exist.
_GUARD_ALLOWED_PROP = re.compile(
    r"^(?:(?:-[a-z]+-)?animation(?:-[a-z-]+)?|(?:-[a-z]+-)?transition(?:-[a-z-]+)?"
    r"|scroll-behavior|transform|opacity|background-position)$"
)


def _strip_css_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def scan_css_motion(css: str) -> tuple[list[str], list[str], int]:
    """Structural scan of CSS for motion rules.

    Returns `(outside, bad_in_guard, motion_count)`: motion declarations or
    `@keyframes` blocks that are not inside the `no-preference` guard,
    declarations inside the guard whose property is not motion related, and
    the number of motion declarations and keyframes blocks found anywhere.
    """
    css = _strip_css_comments(css)
    stack: list[str] = []
    buf: list[str] = []
    outside: list[str] = []
    bad_in_guard: list[str] = []
    count = 0

    def guarded() -> bool:
        return any(p.lower() == MOTION_GUARD for p in stack)

    for ch in css:
        if ch == "{":
            prelude = squash("".join(buf))
            buf = []
            if re.match(r"@(?:-[a-z]+-)?keyframes\b", prelude):
                count += 1
                if not guarded():
                    outside.append(prelude)
            stack.append(prelude)
        elif ch in ";}":
            decl = squash("".join(buf))
            buf = []
            if decl:
                prop = decl.split(":", 1)[0].strip().lower()
                if _MOTION_DECL.match(decl):
                    count += 1
                    if not guarded():
                        outside.append(" | ".join(stack) + ": " + decl)
                if guarded() and ":" in decl and not _GUARD_ALLOWED_PROP.match(prop):
                    bad_in_guard.append(" | ".join(stack) + ": " + decl)
            if ch == "}" and stack:
                stack.pop()
        else:
            buf.append(ch)
    assert stack == [], "unbalanced braces in CSS"
    return outside, bad_in_guard, count


def test_theme_css_has_motion_only_inside_the_no_preference_guard() -> None:
    """Structural check (no browser): every animation, transition, scroll-behavior
    declaration and @keyframes block of theme.css is inside the guard."""
    outside, bad_in_guard, count = scan_css_motion(THEME_CSS.read_text(encoding="utf-8"))
    assert count > 0, "no motion rules found: the scan would be vacuous"
    assert outside == []
    assert bad_in_guard == []


def test_theme_css_guard_is_not_inverted() -> None:
    """The only reduced-motion media query is the no-preference one."""
    css = _strip_css_comments(THEME_CSS.read_text(encoding="utf-8"))
    queries = [squash(q).lower() for q in re.findall(r"@media\s*([^{]*)\{", css) if "reduced-motion" in q]
    assert queries and set(queries) == {"(prefers-reduced-motion: no-preference)"}


def test_no_motion_outside_css_in_page_or_scripts() -> None:
    """Structural check: no inline style, style element, script-driven animation
    or motion media query lookup that could make the content differ by motion."""
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert not re.search(r"<style\b", html, re.IGNORECASE)
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"animation|transition", html, re.IGNORECASE)
    for name in JS_MODULES:
        code = strip_js_comments(read_asset(f"js/{name}"))
        for needle in (
            "matchMedia",
            "prefers-reduced-motion",
            ".animate(",
            "requestAnimationFrame",
            "style.animation",
            "style.transition",
            "behavior",
            "smooth",
        ):
            assert needle not in code, f"{name} mentions {needle}"


# Feature: crypt-dashboard, Property 35: Reduced-motion rendering preserves information and controls
# Validates: Requirements 15.5
_css_props = st.sampled_from(
    [
        "animation: spin 1s",
        "animation-delay: 0.1s",
        "animation-duration: 2s",
        "transition: color 0.2s",
        "transition-property: opacity",
        "scroll-behavior: smooth",
        "-webkit-animation: spin 1s",
    ]
)
_plain_css_props = st.sampled_from(["color: red", "display: block", "margin: 0", "transform: none"])


@PBT
@given(
    rules=st.lists(
        st.tuples(st.sampled_from(["a", ".b", "#c > d", ".e:hover"]), _css_props, st.booleans()),
        min_size=1,
        max_size=6,
    ),
    plain=st.lists(st.tuples(st.sampled_from(["p", ".q"]), _plain_css_props), max_size=3),
    keyframes_inside=st.booleans(),
)
def test_css_motion_scanner_flags_exactly_the_unguarded_rules(
    rules: list[tuple[str, str, bool]],
    plain: list[tuple[str, str]],
    keyframes_inside: bool,
) -> None:
    """The scanner is not vacuous: generated stylesheets with motion inside and
    outside the guard are split exactly."""
    guarded = [f"{sel} {{ {prop}; }}" for sel, prop, inside in rules if inside]
    unguarded = [f"{sel} {{ {prop}; }}" for sel, prop, inside in rules if not inside]
    frames = "@keyframes k { from { opacity: 0; } to { opacity: 1; } }"
    if keyframes_inside:
        guarded.append(frames)
    else:
        unguarded.append(frames)
    css = "/* generated */\n" + "\n".join(f"{s} {{ {p}; }}" for s, p in plain)
    css += "\n" + "\n".join(unguarded)
    css += f"\n{MOTION_GUARD} {{\n" + "\n".join(guarded) + "\n}\n"
    outside, bad_in_guard, count = scan_css_motion(css)
    assert len(outside) == len(unguarded)
    assert bad_in_guard == []
    assert count == len(rules) + 1


def test_css_motion_scanner_flags_content_changing_rule_inside_guard() -> None:
    css = f"{MOTION_GUARD} {{ .x {{ display: none; }} }}"
    outside, bad_in_guard, _ = scan_css_motion(css)
    assert outside == [] and len(bad_in_guard) == 1


# Feature: crypt-dashboard, Property 35: Reduced-motion rendering preserves information and controls
# Validates: Requirements 15.5
@PBT
@given(m=core.manifests(), present=st.booleans())
def test_grave_view_model_does_not_depend_on_motion(m: manifest_mod.Manifest, present: bool) -> None:
    """Structural check of the Python side: the view model is a pure function of
    the Manifest with no motion input, so the text and controls it carries are
    the same whether or not the page animates. It names no motion field."""
    blob_present = {c.digest: present for c in m.captured_files}
    for kwargs in ({}, {"blob_present": blob_present}):
        first = view.to_grave_detail(m, **kwargs)
        second = view.to_grave_detail(m, **kwargs)
        assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
        assert "raise_control" in first and "honest_statement" in first
        for key in dict_keys(first):
            assert not re.search(r"motion|anim|transition|reduced", key, re.IGNORECASE), key


# ---------------------------------------------------------------------------
# Property 45: Export-mode rendering is always read-only and self-describing
# ---------------------------------------------------------------------------

_EXPORT_CONFIG = {"mode": "export", "data_base": "data"}


def _add_graves(synth: Any, specs: list[tuple[dict[str, bytes], set[str]]]) -> tuple[list[Any], set[str]]:
    """Write one Grave per spec. Returns the Manifests and the digests whose Blob is stored.

    `specs` is a list of `(files, missing_paths)`. A path in `missing_paths`
    gets a digest in the Manifest but no Blob in the Store.
    """
    manifests = []
    stored: set[str] = set()
    for files, missing in specs:
        manifests.append(synth.add_grave(files, missing_blobs=missing))
        stored.update(hashlib.sha256(data).hexdigest() for rel, data in files.items() if rel not in missing)
    return manifests, stored


def _build_export(synth: Any, **kwargs: Any) -> Path:
    dest = synth.root / "site"
    summary = export.build(dest, **kwargs)
    assert summary.ok, summary.error
    return dest


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@st.composite
def export_specs(draw: Any) -> list[tuple[dict[str, bytes], set[str]]]:
    specs = []
    for _ in range(draw(st.integers(min_value=1, max_value=3))):
        paths = draw(st.lists(core.relative_paths, max_size=4, unique=True))
        files = {p: draw(st.binary(max_size=40)) for p in paths}
        missing = set(draw(st.lists(st.sampled_from(paths), unique=True))) if paths else set()
        specs.append((files, missing))
    return specs


def _token_shaped_in(text: str, allowed_digests: set[str]) -> list[str]:
    """64 hex character runs in `text` that are not a known SHA-256 digest.

    A Session_Token is 32 random bytes in hex (64 characters), the same shape
    as a digest, so the allowed digests are subtracted.
    """
    return [h for h in _HEX64.findall(text) if h.lower() not in allowed_digests]


# Feature: crypt-dashboard, Property 45: Export-mode rendering is always read-only and self-describing
# Validates: Requirements 18.2, 18.3, 18.4, 18.6
@PBT_FS
@given(specs=export_specs(), tokens=st.integers(min_value=1, max_value=3))
def test_exported_detail_data_is_read_only_and_self_describing(tmp_path, specs, tokens) -> None:
    """Structural check on a real export built from a synthetic store: the data
    files carry what the front end shows (disabled Raise state and note, per file
    stored copy label, target-not-checked statement), and no token appears."""
    with helpers.scratch_store(tmp_path) as synth:
        manifests, stored = _add_graves(synth, specs)
        issued = [auth.new_session_token() for _ in range(tokens)]
        dest = _build_export(synth)

        listing = _read_json(dest / "data" / "graves.json")
        assert isinstance(listing["export_time"], str) and listing["export_time"]
        assert listing["redacted"] is True
        assert {g["event_id"] for g in listing["graves"]} == {m.event_id for m in manifests}

        all_digests = {c.digest for m in manifests for c in m.captured_files}
        for m in manifests:
            detail = _read_json(dest / "data" / "graves" / f"{m.event_id}.json")
            assert detail["event_id"] == m.event_id
            assert detail["export"] is True
            assert detail["raise_control"]["disabled"] is True
            assert view.EXPORT_RAISE_DISABLED_NOTE in detail["raise_control"]["note"]
            assert detail["export_target_note"] == view.EXPORT_TARGET_NOT_CHECKED
            assert [f["path"] for f in detail["captured_files"]] == [c.path for c in m.captured_files]
            for f, c in zip(detail["captured_files"], m.captured_files):
                expected = c.digest in stored
                assert f["blob_present"] is expected
                assert f["stored_copy_label"] == (
                    view.LABEL_STORED_COPY_PRESENT if expected else view.LABEL_STORED_COPY_MISSING
                )

        # No token in any exported file, and no 64 hex run that is not a digest.
        for path in sorted(p for p in dest.rglob("*") if p.is_file()):
            text = path.read_bytes().decode("utf-8", errors="replace")
            for token in issued:
                assert token not in text
            if path.relative_to(dest).parts[0] == "data":
                assert _token_shaped_in(text, all_digests) == []
                assert "session_token" not in text.lower()
                assert "x-reliquary-session-token" not in text.lower()
            else:
                assert _token_shaped_in(text, set()) == []

        page = (dest / "index.html").read_text(encoding="utf-8")
        config = re.search(
            r'<script id="reliquary-config" type="application/json">(.*?)</script>', page, re.DOTALL
        )
        assert config and json.loads(config.group(1)) == _EXPORT_CONFIG


def test_export_marks_missing_blob_and_records_redaction_flag(tmp_path, monkeypatch) -> None:
    """Example: one present and one missing Blob, and the unredacted flag in the metadata."""
    synth = helpers.make_store(tmp_path, monkeypatch)
    m = synth.add_grave({"a.txt": b"alpha", "b.txt": b"beta"}, missing_blobs={"b.txt"})
    dest = _build_export(synth, redact_enabled=False)
    detail = _read_json(dest / "data" / "graves" / f"{m.event_id}.json")
    labels = {f["path"]: f["stored_copy_label"] for f in detail["captured_files"]}
    assert labels == {
        "a.txt": "Stored copy present at export time",
        "b.txt": "Stored copy missing at export time",
    }
    assert _read_json(dest / "data" / "graves.json")["redacted"] is False


def test_frontend_wires_export_data_into_read_only_controls() -> None:
    """Structural check: the scripts that display the exported data disable Raise
    in export mode, show the banner from loaded metadata, and show the labels
    that the data carries, and data.js sends no request but GET."""
    app = squash(strip_js_comments(read_asset("js/app.js")))
    render = squash(strip_js_comments(read_asset("js/render.js")))
    data = squash(strip_js_comments(read_asset("js/data.js")))

    assert 'state.mode === "export"' in app
    assert "render.renderRaiseControl(byId(\"raise-button\"), byId(\"raise-note\"), grave, state.mode === \"export\")" in app
    assert re.search(r"var disabled = isExport \|\| control\.disabled === true; button\.disabled = disabled;", render)
    assert 'button.setAttribute("aria-disabled", "true")' in render
    assert "noteNode.textContent = note;" in render

    assert "export_time: loaded.data.export_time, redacted: loaded.data.redacted" in app
    assert "renderExportBanner(byId(\"export-banner\"), byId(\"export-banner-text\"), state.exportMeta)" in app
    assert "f.stored_copy_label" in render
    assert "d.export_target_note" in render

    assert 'method: "GET"' in data
    assert not re.search(r"method:\s*\"(?!GET\")", data)
    assert "POST" not in data


# ---------------------------------------------------------------------------
# Property 46: Mode selection renders the correct code path
# ---------------------------------------------------------------------------

#: Functions of app.js allowed to reference the api.js (live) functions.
LIVE_FUNCTIONS = {"start", "loadListLive", "fetchGraveLive", "onRaiseClick", "onConfirmClick"}
#: Functions of app.js allowed to reference the data.js (export) loaders.
EXPORT_FUNCTIONS = {"start", "loadListExport", "fetchGraveExport"}

_API_REF = re.compile(r"(?<![\w.$])api\.([A-Za-z_$][\w$]*)")
_DATA_REF = re.compile(r"(?<![\w.$])data\.([A-Za-z_$][\w$]*)")


def mode_violations(app_src: str) -> list[str]:
    """Structural check of app.js mode selection. Returns a list of problems.

    Checks, on comment-free text: the mode is read from the embedded config and
    stored; `api.` references appear only in live functions and `data.` references
    only in export functions; each of those is reached only through a branch on
    the mode (or a guard that returns early unless the mode is live).
    """
    problems: list[str] = []
    funcs = js_functions(app_src)
    bodies = {name: squash(body) for name, body in funcs.items()}

    read = bodies.get("readConfig", "")
    if 'byId("reliquary-config")' not in read or "JSON.parse(" not in read:
        problems.append("readConfig does not parse the embedded config")
    if 'parsed.mode === "live"' not in read:
        problems.append("readConfig does not test the mode value")
    if 'return { mode: "export" }' not in read:
        problems.append("readConfig has no export default")
    if "state.mode = config.mode;" not in bodies.get("start", ""):
        problems.append("start does not store the mode")

    for name, body in bodies.items():
        if _API_REF.search(body) and name not in LIVE_FUNCTIONS:
            problems.append(f"{name} references api.js outside the live functions")
        if _DATA_REF.search(body) and name not in EXPORT_FUNCTIONS:
            problems.append(f"{name} references data.js outside the export functions")
    for name in LIVE_FUNCTIONS - {"start"}:
        if name in bodies and _DATA_REF.search(bodies[name]):
            problems.append(f"{name} (live) references data.js")
    for name in EXPORT_FUNCTIONS - {"start"}:
        if name in bodies and _API_REF.search(bodies[name]):
            problems.append(f"{name} (export) references api.js")

    start = bodies.get("start", "")
    if not re.search(
        r'if \(config\.mode === "live"\) \{ api\.configure\(config\); \} else \{ data\.configure\(config\);', start
    ):
        problems.append("start does not configure api.js on live and data.js on export")

    if not re.search(
        r'if \(state\.mode === "live"\) \{ await loadListLive\(token\); \} '
        r"else \{ await loadListExport\(token\); \}",
        bodies.get("loadList", ""),
    ):
        problems.append("loadList does not branch on the mode")
    if 'return state.mode === "live" ? fetchGraveLive(eventId) : fetchGraveExport(eventId);' not in bodies.get(
        "fetchGrave", ""
    ):
        problems.append("fetchGrave does not branch on the mode")

    for name in ("onRaiseClick", "onConfirmClick"):
        body = bodies.get(name, "")
        guard = body.find('state.mode !== "live"')
        call = _API_REF.search(body)
        if guard < 0 or call is None or guard > call.start():
            problems.append(f"{name} calls api.js before a live-mode guard")
        elif not re.search(r'if \(.*?state\.mode !== "live".*?\) return;', body):
            problems.append(f"{name} guard does not return early")

    code = strip_js_comments(app_src)
    for target, owner in (
        ("loadListLive", "loadList"),
        ("loadListExport", "loadList"),
        ("fetchGraveLive", "fetchGrave"),
        ("fetchGraveExport", "fetchGrave"),
    ):
        callers = [n for n, b in bodies.items() if re.search(rf"\b{target}\(", b) and n != target]
        if callers != [owner]:
            problems.append(f"{target} is called from {callers}, expected only {owner}")
        if len(re.findall(rf"(?<!function ){target}\b", code)) < 1:
            problems.append(f"{target} is never used")
    return problems


def _exports_of(js_name: str, namespace: str) -> set[str]:
    """Keys of the `R.<namespace> = { ... };` export object of a script."""
    code = strip_js_comments(read_asset(f"js/{js_name}"))
    match = re.search(rf"R\.{namespace} = \{{(.*?)\}};", code, re.DOTALL)
    assert match, f"{js_name} has no R.{namespace} export object"
    return set(re.findall(r"^\s*(\w+)\s*:", match.group(1), re.MULTILINE))


# Feature: crypt-dashboard, Property 46: Mode selection renders the correct code path
# Validates: Requirements 18.7
def test_app_js_selects_the_code_path_from_the_embedded_config() -> None:
    """Structural check (no JS runtime): see `mode_violations`."""
    assert mode_violations(read_asset("js/app.js")) == []


# Feature: crypt-dashboard, Property 46: Mode selection renders the correct code path
# Validates: Requirements 18.7
def test_app_js_references_only_functions_that_the_mode_modules_export() -> None:
    code = strip_js_comments(read_asset("js/app.js"))
    used_api = set(_API_REF.findall(code))
    used_data = set(_DATA_REF.findall(code))
    assert used_api and used_data
    assert used_api <= _exports_of("api.js", "api")
    assert used_data <= _exports_of("data.js", "data")


# Feature: crypt-dashboard, Property 46: Mode selection renders the correct code path
# Validates: Requirements 18.7
def test_shared_render_code_and_mode_modules_stay_on_their_own_side() -> None:
    """render.js reads from neither source. data.js never calls the Crypt_API,
    and api.js never reads the exported files."""
    render = strip_js_comments(read_asset("js/render.js"))
    data = strip_js_comments(read_asset("js/data.js"))
    api = strip_js_comments(read_asset("js/api.js"))
    assert "fetch(" not in render and "R.api" not in render and "R.data" not in render
    assert "/api" not in data and "R.api" not in data and "X-Reliquary-Session-Token" not in data
    assert "R.data" not in api and "graves.json" not in api and "data/graves" not in api


def _mutations(src: str) -> list[tuple[str, str]]:
    """Named breakages of app.js, each of which must be flagged."""
    def swap(a: str, b: str) -> str:
        marker = "\0swap\0"
        return src.replace(a, marker).replace(b, a).replace(marker, b)

    return [
        ("swap list branches", swap("await loadListLive(token);", "await loadListExport(token);")),
        (
            "swap grave branches",
            src.replace(
                "? fetchGraveLive(eventId) : fetchGraveExport(eventId)",
                "? fetchGraveExport(eventId) : fetchGraveLive(eventId)",
            ),
        ),
        ("api in export loader", src.replace("var loaded = await data.loadList();", "var loaded = await api.listGraves('', 1);")),
        ("data in live loader", src.replace("result = await api.listGraves(state.filter, LIST_LIMIT);", "result = await data.loadList();")),
        ("raise without live guard", src.replace('state.mode !== "live" || ', "")),
        ("configure swapped", src.replace("api.configure(config);", "data.configure(config);")),
        ("mode never stored", src.replace("state.mode = config.mode;", "")),
        ("mode test removed", src.replace('parsed.mode === "live"', "true")),
    ]


# Feature: crypt-dashboard, Property 46: Mode selection renders the correct code path
# Validates: Requirements 18.7
@PBT
@given(data=st.data())
def test_mode_check_flags_every_generated_breakage(data: Any) -> None:
    """The check is not vacuous: each mutation of app.js is flagged."""
    src = read_asset("js/app.js")
    name, mutated = data.draw(st.sampled_from(_mutations(src)))
    assert mutated != src, f"mutation {name!r} did not change app.js"
    assert mode_violations(mutated) != [], name


# Feature: crypt-dashboard, Property 46: Mode selection renders the correct code path
# Validates: Requirements 18.7
@PBT
@given(
    comment=st.text(st.characters(blacklist_categories=("Cs",), blacklist_characters="\n\r"), max_size=30),
    word=st.sampled_from(["api.listGraves", "data.loadList", "mode"]),
)
def test_comment_stripper_ignores_comments_and_keeps_strings(comment: str, word: str) -> None:
    src = f'x = "{word}"; // {comment}\n/* {word} {comment} */ y = 1;'
    stripped = strip_js_comments(src)
    assert f'"{word}"' in stripped
    assert word not in stripped.replace(f'"{word}"', "")


# ---------------------------------------------------------------------------
# Property 47: Missing or corrupt exported data is isolated client-side
# ---------------------------------------------------------------------------


def load_violations(data_src: str, render_src: str, app_src: str) -> list[str]:
    """Structural check of per-file failure isolation. Returns a list of problems."""
    problems: list[str] = []
    data = {n: squash(b) for n, b in js_functions(data_src).items()}
    render = {n: squash(b) for n, b in js_functions(render_src).items()}
    app = {n: squash(b) for n, b in js_functions(app_src).items()}

    load = data.get("loadJson", "")
    if not re.search(r"try \{ response = await fetch\(file,.*?\} catch \(\w+\) \{ return failure\(file, ", load):
        problems.append("loadJson does not catch a fetch failure per file")
    if not re.search(r"try \{ parsed = JSON\.parse\(.*?\} catch \(\w+\) \{ return failure\(file, ", load):
        problems.append("loadJson does not catch a parse failure per file")
    if not re.search(r"if \(!response\.ok\) \{ return failure\(file, ", load):
        problems.append("loadJson does not report a missing file")
    if not re.search(r"var problem = check\(parsed\); if \(problem\) return failure\(file, problem\);", load):
        problems.append("loadJson does not report a wrongly shaped file")
    if "throw " in strip_js_comments(data_src):
        problems.append("data.js throws")
    if '"Error: could not load " + file' not in data.get("failure", ""):
        problems.append("failure does not name the file")
    if "file: file" not in data.get("failure", ""):
        problems.append("failure does not return the file name")
    if "return loadJson(listFile(), checkList);" not in data.get("loadList", ""):
        problems.append("loadList does not go through loadJson")
    if "return loadJson(graveFile(eventId), checkGrave);" not in data.get("loadGrave", ""):
        problems.append("loadGrave does not go through loadJson")

    rl = render.get("renderLoadErrors", "")
    if "messages.forEach(function (message) { listNode.appendChild(el(\"li\", null, message)); });" not in rl:
        problems.append("renderLoadErrors does not list one entry per message")
    if "wrap.hidden = messages.length === 0;" not in rl:
        problems.append("renderLoadErrors does not hide itself when empty")

    set_error = app.get("setLoadError", "")
    if "state.loadErrors[key] = message;" not in set_error:
        problems.append("setLoadError does not keep one error per key")
    if not re.search(r"setLoadError\(loaded\.file, loaded\.error\)", app.get("loadListExport", "")):
        problems.append("the list error is not keyed by its file name")
    if not re.search(r"setLoadError\(result\.file, result\.error\)", app.get("openGrave", "")):
        problems.append("a grave error is not keyed by its file name")
    show = app.get("showLoadErrors", "")
    if "render.renderLoadErrors(" not in show:
        problems.append("showLoadErrors does not render the collected errors")
    return problems


def _sources() -> tuple[str, str, str]:
    return read_asset("js/data.js"), read_asset("js/render.js"), read_asset("js/app.js")


# Feature: crypt-dashboard, Property 47: Missing or corrupt exported data is isolated client-side
# Validates: Requirements 18.8
def test_loaders_catch_each_failure_per_file_and_report_the_file_name() -> None:
    """Structural check (no JS runtime): see `load_violations`."""
    assert load_violations(*_sources()) == []


# Feature: crypt-dashboard, Property 47: Missing or corrupt exported data is isolated client-side
# Validates: Requirements 18.8
@PBT
@given(data=st.data())
def test_load_check_flags_every_generated_breakage(data: Any) -> None:
    """The check is not vacuous: removing a catch or the file name is flagged."""
    data_src, render_src, app_src = _sources()
    cases = [
        ("no parse catch", "data", data_src.replace("return failure(file, \"the file is not valid JSON\");", "throw parseError;")),
        ("no fetch catch", "data", data_src.replace("return failure(file, \"the file could not be fetched\");", "throw networkError;")),
        ("anonymous failure", "data", data_src.replace('"Error: could not load " + file', '"Error: could not load a file"')),
        ("no ok check", "data", data_src.replace("if (!response.ok) {", "if (false) {")),
        ("errors not listed", "render", render_src.replace('listNode.appendChild(el("li", null, message));', "")),
        ("unkeyed list error", "app", app_src.replace("setLoadError(loaded.file, loaded.error)", "setLoadError('list', loaded.error)")),
    ]
    name, which, mutated = data.draw(st.sampled_from(cases))
    sources = {"data": data_src, "render": render_src, "app": app_src}
    assert mutated != sources[which], name
    sources[which] = mutated
    assert load_violations(sources["data"], sources["render"], sources["app"]) != [], name


def _read_or_none(path: Path) -> Any:
    """Parse a JSON file the way the loaders do: None when missing or unparsable."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_CORRUPTIONS = ("garbage", "truncated", "empty", "missing")


def _corrupt(path: Path, kind: str) -> None:
    text = path.read_text(encoding="utf-8")
    if kind == "garbage":
        path.write_text("{not json at all", encoding="utf-8")
    elif kind == "truncated":
        path.write_text(text[: max(1, len(text) // 2)], encoding="utf-8")
    elif kind == "empty":
        path.write_text("", encoding="utf-8")
    else:
        path.unlink()


# Feature: crypt-dashboard, Property 47: Missing or corrupt exported data is isolated client-side
# Validates: Requirements 18.8
@PBT_FS
@given(
    count=st.integers(min_value=2, max_value=4),
    data=st.data(),
)
def test_export_files_are_independent_when_some_are_corrupt(tmp_path, count, data) -> None:
    """Fixture export (real export.build output) with some data files corrupted
    or removed: every other file still loads on its own and carries only its own
    Grave, and the list file holds summaries only, so one bad file cannot hide
    another Grave. Python mirror of what data.js does per file."""
    with helpers.scratch_store(tmp_path) as synth:
        manifests = [synth.add_grave({f"f{i}.txt": bytes([i]) * 3}) for i in range(count)]
        dest = _build_export(synth)
        ids = [m.event_id for m in manifests]

        bad_graves = data.draw(st.sets(st.sampled_from(ids), max_size=count))
        bad_list = data.draw(st.booleans())
        if not bad_graves and not bad_list:
            bad_graves = {ids[0]}
        for event_id in bad_graves:
            _corrupt(dest / "data" / "graves" / f"{event_id}.json", data.draw(st.sampled_from(_CORRUPTIONS)))
        if bad_list:
            _corrupt(dest / "data" / "graves.json", data.draw(st.sampled_from(_CORRUPTIONS)))

        for event_id in ids:
            loaded = _read_or_none(dest / "data" / "graves" / f"{event_id}.json")
            if event_id in bad_graves:
                assert loaded is None
            else:
                assert isinstance(loaded, dict) and loaded["event_id"] == event_id

        listing = _read_or_none(dest / "data" / "graves.json")
        if bad_list:
            assert listing is None
        else:
            assert [g["event_id"] for g in listing["graves"]] == sorted(ids, reverse=True)
            assert all("captured_files" not in g and "restore_records" not in g for g in listing["graves"])


# Feature: crypt-dashboard, Property 47: Missing or corrupt exported data is isolated client-side
# Validates: Requirements 18.8
_NODE_SCRIPT = r"""
const fs = require("fs"), path = require("path"), vm = require("vm");
const [dataJs, root, ...ids] = process.argv.slice(2);
const sandbox = {
  fetch: async (file) => {
    const target = path.join(root, file);
    if (!fs.existsSync(target)) return { ok: false, status: 404, text: async () => "" };
    return { ok: true, status: 200, text: async () => fs.readFileSync(target, "utf8") };
  },
};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync(dataJs, "utf8"), sandbox);
(async () => {
  const out = { list: await sandbox.Reliquary.data.loadList(), graves: {} };
  for (const id of ids) out.graves[id] = await sandbox.Reliquary.data.loadGrave(id);
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed (optional runtime check)")
def test_node_runs_the_real_loaders_against_a_corrupt_export(tmp_path, monkeypatch) -> None:
    """Optional runtime check, skipped without node: run the real data.js against
    an export with one corrupt and one missing file. Every failure is returned
    (never thrown) and names its file, and the intact Graves still load."""
    synth = helpers.make_store(tmp_path, monkeypatch)
    a, b, c, d = (synth.add_grave({f"f{i}.txt": bytes([i]) * 3}) for i in range(4))
    dest = _build_export(synth)
    (dest / "data" / "graves" / f"{b.event_id}.json").write_text("{broken", encoding="utf-8")
    (dest / "data" / "graves" / f"{c.event_id}.json").unlink()

    script = tmp_path / "run_loaders.js"
    script.write_text(_NODE_SCRIPT, encoding="utf-8")
    ids = [m.event_id for m in (a, b, c, d)]
    done = subprocess.run(
        [shutil.which("node"), str(script), str(STATIC_ROOT / "js" / "data.js"), str(dest), *ids],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(dest),
    )
    assert done.returncode == 0, done.stderr[-300:]
    result = json.loads(done.stdout)

    assert result["list"]["error"] is None
    assert len(result["list"]["data"]["graves"]) == 4
    for good in (a, d):
        loaded = result["graves"][good.event_id]
        assert loaded["error"] is None and loaded["data"]["event_id"] == good.event_id
    bad_file = f"data/graves/{b.event_id}.json"
    assert result["graves"][b.event_id]["data"] is None
    assert bad_file in result["graves"][b.event_id]["error"]
    assert "not valid JSON" in result["graves"][b.event_id]["error"]
    gone_file = f"data/graves/{c.event_id}.json"
    assert gone_file in result["graves"][c.event_id]["error"]
    assert "HTTP 404" in result["graves"][c.event_id]["error"]


# ===========================================================================
# Task 12.2: local time, restore fields, export banner and haunted polish
# (Properties 69 and up)
# ===========================================================================

HAVE_NODE = shutil.which("node") is not None
needs_node = pytest.mark.skipif(not HAVE_NODE, reason="node is not installed (optional runtime check)")

#: Hypothesis settings for tests that start one node process per example.
PBT_NODE = settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[
        HealthCheck.too_slow,
        HealthCheck.data_too_large,
        HealthCheck.filter_too_much,
        HealthCheck.function_scoped_fixture,
    ],
)

#: A tiny DOM, just enough for time.js and render.js. It records what the real
#: scripts build, so the tests read the result instead of guessing. No browser.
_NODE_HARNESS = r"""
const fs = require("fs"), vm = require("vm"), path = require("path");
const JS = process.env.RQ_JS;
const payload = JSON.parse(process.env.RQ_PAYLOAD || "null");
class TextNode {
  constructor(t) { this.nodeType = 3; this.data = String(t); this.parentNode = null; }
  get textContent() { return this.data; }
}
class El {
  constructor(tag) {
    this.nodeType = 1; this.tagName = tag; this.attrs = {}; this.childNodes = [];
    this.className = ""; this.hidden = false; this.parentNode = null; this.listeners = {};
    this.disabled = false; this.checked = false; this.type = ""; this.id = "";
  }
  get firstChild() { return this.childNodes[0] || null; }
  get namespaceURI() { return "ns"; }
  get textContent() { return this.childNodes.map((c) => c.textContent).join(""); }
  set textContent(v) {
    this.childNodes.forEach((c) => { c.parentNode = null; });
    this.childNodes = [];
    if (String(v) !== "") this.appendChild(new TextNode(v));
  }
  appendChild(c) { c.parentNode = this; this.childNodes.push(c); return c; }
  insertBefore(c, ref) {
    c.parentNode = this;
    const i = this.childNodes.indexOf(ref);
    if (i < 0) this.childNodes.push(c); else this.childNodes.splice(i, 0, c);
    return c;
  }
  removeChild(c) {
    const i = this.childNodes.indexOf(c);
    if (i >= 0) { this.childNodes.splice(i, 1); c.parentNode = null; }
    return c;
  }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === "class") this.className = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
  fire(t) { (this.listeners[t] || []).forEach((f) => f({ type: t })); }
  querySelector() { return null; }
}
const root = new El("div");
const registry = {};
const document = {
  createElement: (t) => new El(t),
  createElementNS: (ns, t) => new El(t),
  createTextNode: (t) => new TextNode(t),
  getElementById: (id) => {
    if (!registry[id]) { const n = new El("div"); n.id = id; n.attrs.id = id; root.appendChild(n); registry[id] = n; }
    return registry[id];
  },
  querySelector: () => null,
};
const timers = [];
const sandbox = { document, setTimeout: (f) => { timers.push(f); return timers.length; } };
sandbox.window = sandbox;
vm.createContext(sandbox);
for (const name of ["time.js", "render.js"]) {
  vm.runInContext(fs.readFileSync(path.join(JS, name), "utf8"), sandbox, { filename: name });
}
const R = sandbox.Reliquary;
function ser(n) {
  if (n.nodeType === 3) return n.data;
  return { tag: n.tagName, cls: n.className, attrs: n.attrs, hidden: n.hidden, kids: n.childNodes.map(ser) };
}
function find(n, pred, out) {
  out = out || [];
  if (n.nodeType === 1) { if (pred(n)) out.push(n); n.childNodes.forEach((c) => find(c, pred, out)); }
  return out;
}
const hasClass = (n, c) => n.className.split(/\s+/).includes(c);
let result = null;
"""


def run_node(scenario: str, payload: Any = None, tz: str = "UTC") -> Any:
    """Run a scenario against the real time.js and render.js in a mini DOM.

    The scenario sets `result`, which is printed as JSON and returned. TZ is set
    in the child environment so the viewer's zone is under test control.
    """
    script = _NODE_HARNESS + "\n" + scenario + "\nconsole.log(JSON.stringify(result));\n"
    env = {
        "PATH": os.environ.get("PATH", ""),
        "TZ": tz,
        "RQ_JS": str(STATIC_ROOT / "js"),
        "RQ_PAYLOAD": json.dumps(payload),
    }
    done = subprocess.run(
        [shutil.which("node") or "node", "-e", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-500:]
    return json.loads(done.stdout)


def walk(node: Any) -> Iterator[dict]:
    """Every element of a serialized tree (strings are text nodes)."""
    if isinstance(node, dict):
        yield node
        for kid in node["kids"]:
            yield from walk(kid)


def text_of(node: Any) -> str:
    if isinstance(node, str):
        return node
    return "".join(text_of(k) for k in node["kids"])


def with_class(node: Any, cls: str) -> list[dict]:
    return [n for n in walk(node) if cls in n["cls"].split()]


def css_text() -> str:
    return _strip_css_comments(THEME_CSS.read_text(encoding="utf-8"))


def css_bodies(selector: str, base_only: bool = False) -> list[str]:
    """Declaration bodies of every rule that has `selector` in its selector list.

    With `base_only` only the rules before the reduced-motion guard are read.
    """
    css = css_text()
    if base_only:
        css = css[: css.index(MOTION_GUARD)]
    found = []
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        names = [squash(part) for part in sel.split(",")]
        if selector in names:
            found.append(squash(body))
    return found


def html_without_comments() -> str:
    return re.sub(r"<!--.*?-->", "", INDEX_HTML.read_text(encoding="utf-8"), flags=re.DOTALL)


# ---------------------------------------------------------------------------
# Property 69: Timestamps are shown in the viewer's local zone, raw value kept
# ---------------------------------------------------------------------------

_ZONES = ("America/New_York", "UTC", "Asia/Kolkata")
_ZONE_TAIL = re.compile(r"^(?:[A-Z]{2,5}|GMT[+-]\d{1,2}(?::\d{2})?|[+-]\d{1,2}(?::\d{2})?)$")
_SCENARIO_TIME = r"""
result = payload.values.map((raw) => {
  const shown = R.time.format(raw);
  const node = R.time.element(raw);
  return { raw: raw, shown: shown, node: ser(node) };
});
"""


def _zoneinfo(name: str) -> Any:
    zoneinfo = pytest.importorskip("zoneinfo")
    try:
        return zoneinfo.ZoneInfo(name)
    except Exception:  # missing tz database
        pytest.skip(f"no time zone data for {name}")


@st.composite
def utc_stamps(draw: Any) -> tuple[str, datetime]:
    """A recorded UTC value in one of the formats the recorder or a reader may use."""
    moment = draw(
        st.datetimes(min_value=datetime(2000, 1, 1), max_value=datetime(2099, 12, 31), timezones=st.just(timezone.utc))
    )
    style = draw(st.sampled_from(["z", "z-fraction", "offset"]))
    if style == "z":
        raw = moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    elif style == "z-fraction":
        raw = moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond:06d}Z"
    else:
        raw = moment.isoformat()
    return raw, moment.replace(microsecond=0)


# Feature: crypt-dashboard, Property 69: Timestamps are shown in the viewer's local zone, raw value kept
# Validates: Requirements 21.1, 21.2, 21.3, 21.6
@needs_node
@pytest.mark.parametrize("zone", _ZONES)
@PBT_NODE
@given(stamps=st.lists(utc_stamps(), min_size=1, max_size=6))
def test_node_local_time_text_zone_and_raw_value(zone: str, stamps: list[tuple[str, datetime]]) -> None:
    """Runs the real time.js with TZ set. The text is the local wall time (checked
    against zoneinfo) followed by a zone abbreviation or GMT offset, and the raw
    value sits in datetime, title and a visually hidden sentence."""
    info = _zoneinfo(zone)
    out = run_node(_SCENARIO_TIME, {"values": [raw for raw, _ in stamps]}, tz=zone)
    assert len(out) == len(stamps)
    for item, (raw, moment) in zip(out, stamps):
        expected = moment.astimezone(info).strftime("%Y-%m-%d %H:%M:%S")
        shown = item["shown"]
        assert shown is not None and shown.startswith(expected + " "), (raw, shown, expected)
        assert _ZONE_TAIL.match(shown[len(expected) + 1 :]), shown
        node = item["node"]
        assert node["tag"] == "time"
        assert node["attrs"]["datetime"] == raw
        assert node["attrs"]["title"] == raw
        assert text_of(node["kids"][0]) == shown
        hidden = node["kids"][1]
        assert "visually-hidden" in hidden["cls"] and raw in text_of(hidden)


@needs_node
@pytest.mark.parametrize(
    "zone, fragment",
    [("America/New_York", "EST"), ("UTC", "UTC"), ("Asia/Kolkata", "GMT+5:30")],
)
def test_node_local_time_example_in_three_zones(zone: str, fragment: str) -> None:
    """Example from the requirement: 19:05:09 UTC on 2026-03-02 is 14:05:09 EST in New York."""
    out = run_node(_SCENARIO_TIME, {"values": ["2026-03-02T19:05:09Z"]}, tz=zone)
    assert out[0]["shown"].endswith(" " + fragment)
    expected_clock = {"America/New_York": "2026-03-02 14:05:09", "UTC": "2026-03-02 19:05:09", "Asia/Kolkata": "2026-03-03 00:35:09"}
    assert out[0]["shown"].startswith(expected_clock[zone])


# Feature: crypt-dashboard, Property 70: A timestamp that cannot be parsed is shown as recorded
# Validates: Requirements 21.5
_UNPARSABLE = st.one_of(
    st.text(max_size=30).filter(lambda s: s != "" and not re.search(r"\d{4}-\d{2}-\d{2}", s)),
    st.sampled_from(
        ["2026-13-45T25:61:61Z", "2026-02-30T10:00:00Z", "yesterday", "0000-00-00T00:00:00Z", "2026-03-02", "12:00:00"]
    ),
)


@needs_node
@PBT_NODE
@given(values=st.lists(_UNPARSABLE, min_size=1, max_size=6))
def test_node_unparsable_timestamp_is_shown_raw_without_zone(values: list[str]) -> None:
    """No throw, no zone abbreviation, no datetime attribute, text equal to the raw value."""
    out = run_node(_SCENARIO_TIME, {"values": values}, tz="America/New_York")
    for item in out:
        assert item["shown"] is None
        node = item["node"]
        assert node["tag"] == "time"
        assert text_of(node) == item["raw"]
        assert "datetime" not in node["attrs"]


@needs_node
def test_node_missing_timestamp_is_not_a_time_element() -> None:
    out = run_node(
        "result = [ser(R.time.element(undefined, 'unknown')), ser(R.time.element(null)), ser(R.time.element(''))];"
    )
    assert out == ["unknown", "not recorded", "not recorded"]


# Feature: crypt-dashboard, Property 71: Every timestamp goes through the one local time function
# Validates: Requirements 21.1, 21.2, 21.4, 21.6, 21.7
def test_timestamps_are_wired_through_time_js_in_both_modes() -> None:
    """Structural check: render.js shows created_at and export_time only through
    time.js, nothing sorts or filters on converted text, and time.js uses only
    Date and Intl, with no request and no library."""
    render = strip_js_comments(read_asset("js/render.js"))
    app = strip_js_comments(read_asset("js/app.js"))
    timejs = strip_js_comments(read_asset("js/time.js"))

    assert "R.time.element(" in render
    assert not re.search(r"plainValue\(\s*(?:summary|d|r|e)\.created_at", render)
    assert not re.search(r"\.created_at\s*\)\s*\+\s*[\"']", render)
    assert "(UTC)" not in render, "a timestamp is still labelled as UTC text"
    for needle in ("summary.created_at", "d.created_at", "r.created_at", "list.export_time"):
        assert re.search(rf"(?:timeValue|R\.time\.element)\(\s*{re.escape(needle)}", render), needle
    # Raw values stay in the data for sorting and filtering: app.js never converts.
    assert "R.time" not in app and "time.format" not in app

    for needle in ("Intl.DateTimeFormat", 'timeZoneName: "short"', "formatToParts", "new Date("):
        assert needle in timejs, needle
    for banned in ("fetch(", "XMLHttpRequest", "import(", "require(", "toLocale", "moment", "luxon"):
        assert banned not in timejs, banned
    assert 'setAttribute("datetime", raw)' in timejs and 'setAttribute("title", raw)' in timejs
    assert "visually-hidden" in timejs


def test_time_js_is_loaded_before_render_js_and_after_nothing_it_needs() -> None:
    html = html_without_comments()
    order = re.findall(r'<script src="static/js/([a-z]+\.js)" defer></script>', html)
    # Task 15.6 added terms.js (before render.js) and story.js (after it), see Requirement 27.
    assert order == ["api.js", "data.js", "time.js", "terms.js", "render.js", "story.js", "app.js"]


# ---------------------------------------------------------------------------
# Property 72: The export banner is persistent, export-only and verbatim
# ---------------------------------------------------------------------------

_BANNER_SCENARIO = r"""
result = payload.metas.map((meta) => {
  const banner = document.getElementById("export-banner");
  const line = document.getElementById("export-banner-text");
  banner.hidden = true;
  R.render.renderExportBanner(banner, line, meta);
  return { hidden: banner.hidden, first: line.textContent };
});
"""

_FOOTER_SCENARIO = r"""
result = payload.cases.map((c) => {
  const line = document.getElementById("footer-export-meta");
  line.hidden = true;
  R.render.renderFooter(payload.footer, c);
  return { hidden: line.hidden, meta: ser(line) };
});
"""


# Feature: crypt-dashboard, Property 72: The export banner is persistent, export-only and verbatim
# Validates: Requirements 23.1, 23.2, 23.3, 28.1, 28.2
@needs_node
@PBT_NODE
@given(banner=st.text(st.characters(blacklist_categories=("Cs",), blacklist_characters=DASHES), min_size=1, max_size=120))
def test_node_banner_is_the_banner_text_verbatim_and_nothing_else(banner: str) -> None:
    out = run_node(_BANNER_SCENARIO, {"metas": [{"banner_text": banner, "redacted": True}]})[0]
    assert out["hidden"] is False
    assert out["first"] == banner
    assert set(out) == {"hidden", "first"}, "the banner holds no export time and no redaction statement"


# Feature: crypt-dashboard, Property 119: The export banner is short and exact, and the export time and redaction statement sit in the footer
# Validates: Requirements 18.3, 21.1, 28.2, 28.3
@needs_node
@PBT_NODE
@given(
    redacted=st.sampled_from([True, False, None]),
    export_time=st.one_of(st.just("2026-03-02T19:05:09Z"), st.just("not a time"), st.none()),
)
def test_node_footer_line_holds_the_export_time_and_the_redaction_statement(redacted: Any, export_time: Any) -> None:
    footer = view.footer_view()
    cases = [{"export_time": export_time, "redacted": redacted}]
    out = run_node(_FOOTER_SCENARIO, {"footer": footer, "cases": cases}, tz="Asia/Kolkata")[0]
    assert out["hidden"] is False
    line = text_of(out["meta"])
    assert line.startswith("Exported at ")
    word = {True: "applied", False: "not applied", None: "unknown"}[redacted]
    assert line.endswith(f". Redaction of workspace paths: {word}.")
    times = [n for n in walk(out["meta"]) if n["tag"] == "time"]
    if export_time == "2026-03-02T19:05:09Z":
        assert times and times[0]["attrs"]["datetime"] == export_time
        assert "2026-03-03 00:35:09" in line
    elif export_time == "not a time":
        assert export_time in line and "datetime" not in times[0]["attrs"]
    else:
        assert not times and line.startswith("Exported at unknown.")


# Feature: crypt-dashboard, Property 119: The export banner is short and exact, and the export time and redaction statement sit in the footer
# Validates: Requirements 28.3
@needs_node
def test_node_footer_line_stays_hidden_when_the_data_has_no_labels() -> None:
    footer = {k: v for k, v in view.footer_view().items() if k not in ("exported_at_label", "redaction_label")}
    out = run_node(_FOOTER_SCENARIO, {"footer": footer, "cases": [{"export_time": "x", "redacted": True}]})[0]
    assert out["hidden"] is True and text_of(out["meta"]) == ""


@needs_node
def test_node_banner_falls_back_for_an_older_export_without_banner_text() -> None:
    metas = [None, {}, {"redacted": True}, {"banner_text": "", "export_time": "2026-03-02T19:05:09Z"}, {"banner_text": 5}]
    for out in run_node(_BANNER_SCENARIO, {"metas": metas}):
        assert out["hidden"] is False
        assert isinstance(out["first"], str) and out["first"] != ""
        assert out["first"] != view.EXPORT_BANNER_TEXT
        assert find_dashes(out["first"]) == []


def test_banner_is_the_first_element_of_the_page_above_header_and_heading() -> None:
    """Structural check of index.html: the banner is hidden by default, has no
    control (so no dismiss), and comes before the moon header and the h1."""
    html = html_without_comments()
    shell = html.index('<div class="shell">')
    banner = html.index('id="export-banner"')
    assert shell < banner < html.index('class="crypt-banner"') < html.index("<h1") < html.index("<main")
    block = html[banner : html.index("</div>", banner)]
    assert re.search(r"\bhidden\b", html[html.rfind("<div", 0, banner) : html.index(">", banner)])
    assert 'id="export-banner-text"' in block and 'export-banner-meta' not in html
    assert block.count("<p") == 1, "the banner is one paragraph (Requirement 28.2)"
    assert not re.search(r"<(?:button|input|a)\b", block, re.IGNORECASE)
    assert "dismiss" not in block.lower() and "close" not in block.lower()
    assert "x-reliquary" not in html.lower()


# Feature: crypt-dashboard, Property 119: The export banner is short and exact, and the export time and redaction statement sit in the footer
# Validates: Requirements 28.1, 28.2, 28.3
def test_footer_holds_the_export_line_and_the_banner_is_plain_weight_at_body_size() -> None:
    html = html_without_comments()
    footer = html[html.index('<footer id="site-footer"') : html.index("</footer>")]
    line = footer[footer.index('id="footer-export-meta"') :]
    assert re.search(r"\bhidden\b", line[: line.index(">")]), "hidden until export data shows it"
    assert footer.index("footer-export-meta") < footer.index('id="honest-statement"')
    assert not re.search(r"<(?:button|input|a)\b", footer[footer.index("footer-export-meta") - 40 : footer.index("footer-install")])
    css = read_asset("css/theme.css")
    block = css_block(css, ".export-banner {")
    assert re.search(r"font-weight:\s*400", block) and re.search(r"font-size:\s*1rem", block)
    assert not re.search(r"font-weight:\s*(?:[5-9]00|bold)", css_block(css, ".export-banner-text {"))
    assert ".export-banner-meta" not in css
    render = strip_js_comments(read_asset("js/render.js"))
    assert "footer.exported_at_label" in render and "footer.redaction_label" in render
    assert "Exported at" not in render and "Redaction of workspace" not in render


def test_banner_is_shown_only_in_export_mode_and_reads_banner_text_from_data() -> None:
    app = squash(strip_js_comments(read_asset("js/app.js")))
    render = squash(strip_js_comments(read_asset("js/render.js")))
    funcs = {n: squash(b) for n, b in js_functions(read_asset("js/app.js")).items()}
    callers = [n for n, b in funcs.items() if "renderExportBanner(" in b]
    assert sorted(callers) == ["loadListExport", "start"]
    assert "banner_text: loaded.data.banner_text" in app
    start = funcs["start"]
    live_part, export_part = start.split("} else {", 1)
    assert "renderExportBanner" not in live_part and "renderExportBanner" in export_part
    assert "m.banner_text" in render and "textNode.textContent =" in render
    assert "banner.hidden = false;" in render
    # Nothing ever hides the banner again, and live mode has no code that shows it.
    assert 'byId("export-banner").hidden = true' not in app
    assert "export-banner" not in funcs["loadListLive"] and "export-banner" not in funcs["loadList"]


def test_exported_data_carries_the_banner_text_the_front_end_reads(tmp_path, monkeypatch) -> None:
    """Round trip with the real exporter: graves.json holds banner_text, and the
    constant is the verbatim text of Requirement 23.1."""
    synth = helpers.make_store(tmp_path, monkeypatch)
    synth.add_grave({"a.txt": b"alpha"})
    dest = _build_export(synth)
    listing = _read_json(dest / "data" / "graves.json")
    assert listing["banner_text"] == view.EXPORT_BANNER_TEXT
    assert listing["banner_text"] == "Read-only replay of real recorded trials. Nothing runs or restores in your browser."
    assert (dest / "static" / "js" / "time.js").is_file()


# ---------------------------------------------------------------------------
# Property 73: The epitaph is shown as given, in both modes
# ---------------------------------------------------------------------------

_SUMMARY_BASE = {
    "event_id": "ev1",
    "created_at": "2026-03-02T19:05:09Z",
    "command": "rm -rf build",
    "pattern_ids": ["rm"],
    "status": "PROTECTED",
    "status_view": {
        "value": "PROTECTED",
        "label": "PROTECTED",
        "icon": "icon-protected",
        "css_class": "status-protected",
        "candle_text": "Candle lit and steady: every file at risk was captured.",
    },
    "candidate_count": 1,
    "captured_count": 1,
    "skipped_count": 0,
}
_CARD_SCENARIO = r"""
result = payload.epitaphs.map((e) => {
  const summary = Object.assign({}, payload.base);
  if (e !== null) summary.epitaph = e;
  return ser(R.render.graveCard(summary));
});
"""


# Feature: crypt-dashboard, Property 73: The epitaph is shown as given, in both modes
# Validates: Requirements 24.6
@needs_node
@PBT_NODE
@given(texts=st.lists(st.text(st.characters(blacklist_categories=("Cs",), blacklist_characters=DASHES), max_size=60), min_size=1, max_size=5))
def test_node_grave_card_shows_each_epitaph_as_text_only(texts: list[str]) -> None:
    out = run_node(_CARD_SCENARIO, {"base": _SUMMARY_BASE, "epitaphs": texts + [None]})
    for card, wanted in zip(out, texts + [None]):
        lines = with_class(card, "epitaph")
        if wanted:
            assert len(lines) == 1 and lines[0]["tag"] == "p"
            assert lines[0]["kids"] == [wanted]  # a text node, never parsed as markup
        else:
            assert lines == []
        # The candle text is still stated as words next to the decorative candle.
        assert text_of(with_class(card, "candle-text")[0]) == _SUMMARY_BASE["status_view"]["candle_text"]


# Feature: crypt-dashboard, Property 73: The epitaph is shown as given, in both modes
# Validates: Requirements 24.6, 21.1, 21.2
@needs_node
@PBT_NODE
@given(m=core.manifests(), present=st.booleans())
def test_node_real_view_data_renders_epitaph_and_local_times(m: manifest_mod.Manifest, present: bool) -> None:
    """Feeds the real view.py output (live and export shape) to the real render.js.
    The epitaph on the card and on the detail view equals view.epitaph, the created
    time and every restore record time are time elements with the raw value, and
    the export note shows only in export shape."""
    blob_present = {c.digest: present for c in m.captured_files}
    live = view.to_grave_detail(m)
    exported = view.to_grave_detail(m, blob_present=blob_present)
    scenario = r"""
    result = payload.details.map((d) => {
      R.render.renderDetail(d);
      const g = (id) => document.getElementById(id);
      return {
        epitaph: { text: g("detail-epitaph").textContent, hidden: g("detail-epitaph").hidden },
        note: { text: g("head-note-export").textContent, hidden: g("head-note-export").hidden },
        meta: ser(g("detail-meta")),
        records: ser(g("restore-records")),
      };
    });
    result.push(ser(R.render.graveCard(payload.summary)));
    """
    out = run_node(scenario, {"details": [live, exported], "summary": view.to_grave_summary(m).to_dict()})
    card = out.pop()
    expected = view.epitaph(m)
    assert [text_of(n) for n in with_class(card, "epitaph")] == [expected]
    for detail_out, data in zip(out, (live, exported)):
        assert detail_out["epitaph"] == {"text": expected, "hidden": False}
        shown_note = data["head_note_export"]
        assert detail_out["note"]["hidden"] is (shown_note is None)
        assert detail_out["note"]["text"] == (shown_note or "")
        created = [n for n in walk(detail_out["meta"]) if n["tag"] == "time"]
        assert len(created) == 1 and created[0]["attrs"]["datetime"] == m.created_at
        assert created[0]["attrs"]["title"] == m.created_at
        stamps = [n["attrs"]["datetime"] for n in walk(detail_out["records"]) if n["tag"] == "time"]
        assert sorted(stamps) == sorted(r["created_at"] for r in data["restore_records"])
    assert out[0]["note"]["hidden"] is True and out[1]["note"]["hidden"] is False


# ---------------------------------------------------------------------------
# Property 74: New restore fields and the comparison explanation are rendered from the data
# ---------------------------------------------------------------------------


# Feature: crypt-dashboard, Property 74: New restore fields and the comparison explanation are rendered from the data
# Validates: Requirements 22.1, 22.2, 22.4, 22.5, 22.10
@needs_node
@PBT_NODE
@given(m=core.manifests(), flags=st.lists(st.sampled_from([True, False, None]), min_size=1, max_size=8))
def test_node_restore_entries_show_replaced_label_reason_label_and_comparison(
    m: manifest_mod.Manifest, flags: list[Any]
) -> None:
    detail = view.to_grave_detail(m)
    entries = [e for r in detail["restore_records"] for e in r["entries"]]
    for entry, flag in zip(entries, flags * len(entries)):
        entry["replace_committed_used"] = flag
        entry["replace_committed_label"] = view.LABEL_REPLACED_COMMITTED if flag is True else None
        entry["current_file_matches_head"] = flag
        entry["head_label"] = view.head_label(flag)
    out = run_node(
        "R.render.renderDetail(payload); result = ser(document.getElementById('restore-records'));", detail
    )
    boxes = with_class(out, "restore-entry")
    assert len(boxes) == len(entries)
    for box, entry in zip(boxes, entries):
        replaced = with_class(box, "replaced-label")
        if entry["replace_committed_used"] is True:
            assert [text_of(n) for n in replaced] == [view.LABEL_REPLACED_COMMITTED]
        else:
            assert replaced == []
        heads = [text_of(n) for n in with_class(box, "head-label")]
        if isinstance(entry["current_file_matches_head"], bool):
            assert heads == [entry["head_label"]]
        else:
            assert heads == []
        reasons = [text_of(n) for n in with_class(box, "outcome-reason")]
        code = entry["outcome_reason"]
        if code:
            assert reasons == [f"Outcome reason: {entry['outcome_reason_label']} ({code})"]
        else:
            assert reasons == []
        assert len(with_class(box, "badge")) == 1


_PREVIEW_SCENARIO = r"""
const list = document.getElementById("raise-entries");
R.render.renderHeadExplanation(payload.preview);
R.render.renderRaiseEntries(list, payload.preview, () => {});
R.render.renderRaiseResults(document.getElementById("raise-results"), payload.response);
const block = document.getElementById("raise-head-block");
result = {
  block: { hidden: block.hidden, text: document.getElementById("raise-head-explanation").textContent },
  entries: ser(list),
  results: ser(document.getElementById("raise-results")),
};
"""


def _preview_and_response(flags: list[Any]) -> tuple[dict, dict]:
    raw_entries = [
        {
            "path": f"f{i}.txt",
            "outcome": "refused_exists" if flag is not None else "restored_verified",
            "outcome_reason": "target_exists" if flag is not None else None,
            "current_file_matches_head": flag,
        }
        for i, flag in enumerate(flags)
    ]
    preview = view.to_raise_preview({"event_id": "ev1", "entries": raw_entries, "is_preview": True})
    done = [
        {
            "path": f"f{i}.txt",
            "outcome": "restored_verified",
            "outcome_reason": None,
            "verified": True,
            "replace_committed_used": flag is True,
        }
        for i, flag in enumerate(flags)
    ]
    response = view.to_raise_response(
        {
            "event_id": "ev1",
            "entries": done,
            "summary": {"restored_verified": len(done)},
            "all_selected_verified": True,
            "recorded": True,
            "note": None,
        }
    )
    return preview, response


# Feature: crypt-dashboard, Property 74: New restore fields and the comparison explanation are rendered from the data
# Validates: Requirements 22.1, 22.4, 22.5
@needs_node
@PBT_NODE
@given(flags=st.lists(st.sampled_from([True, False, None]), min_size=1, max_size=6))
def test_node_raise_preview_shows_head_labels_and_explanation_only_when_given(flags: list[Any]) -> None:
    preview, response = _preview_and_response(flags)
    out = run_node(_PREVIEW_SCENARIO, {"preview": preview, "response": response})
    rows = with_class(out["entries"], "raise-entry")
    assert len(rows) == len(flags)
    for row, entry in zip(rows, preview["entries"]):
        assert [text_of(n) for n in with_class(row, "head-label")] == [entry["head_label"]]
        assert entry["outcome_reason_label"] is None or entry["outcome_reason_label"] in text_of(row)
    if any(flag is True for flag in flags):
        assert out["block"] == {"hidden": False, "text": view.HEAD_EXPLANATION}
    else:
        assert out["block"] == {"hidden": True, "text": ""}
    results = with_class(out["results"], "raise-result")
    for res, flag in zip(results, flags):
        assert bool(with_class(res, "replaced-label")) is (flag is True)


def test_no_overwrite_or_replace_committed_control_in_the_page_or_scripts() -> None:
    """Structural check: the explanation is text only. Nothing in the page, in
    api.js or in app.js names an overwrite or replace_committed control, and the
    request body helper still sends only the path list."""
    html = html_without_comments()
    for control in re.findall(r"<(?:input|button|select|textarea)\b[^>]*>", html, re.IGNORECASE):
        assert not re.search(r"overwrit|replace", control, re.IGNORECASE), control
    for name in ("api.js", "app.js"):
        code = strip_js_comments(read_asset(f"js/{name}"))
        # The one allowed mention is the id of the static "will not be overwritten" note.
        assert "overwrite" not in code.lower().replace("raise-overwrite-note", "")
        assert "replace_committed" not in code
    api = squash(strip_js_comments(read_asset("js/api.js")))
    assert "init.body = JSON.stringify({ paths: onlyStrings(paths) });" in api
    render = strip_js_comments(read_asset("js/render.js"))
    assert 'createElement("input")' in render
    assert render.count('createElement("input")') == 1 and 'input.type = "checkbox"' in render
    explain = squash(js_functions(read_asset("js/render.js"))["renderHeadExplanation"])
    assert "preview.head_explanation" in explain and "node.textContent" in explain


# ---------------------------------------------------------------------------
# Property 75: The ghost rises only for a verified Raise and is hidden from assistive technology
# ---------------------------------------------------------------------------

_GHOST_SCENARIO = r"""
const slot = document.getElementById("raise-ghost-slot");
slot.hidden = true;
const before = { hidden: slot.hidden, kids: slot.childNodes.length };
R.render.showGhost(slot);
const g = slot.childNodes[0];
const shown = { hidden: slot.hidden, kids: slot.childNodes.length, cls: g.className, aria: g.attrs["aria-hidden"], text: g.textContent, nodes: g.childNodes.length };
g.fire("animationend");
const afterAnimation = { hidden: slot.hidden, kids: slot.childNodes.length };
R.render.showGhost(slot);
timers.forEach((f) => f());
const afterTimer = { hidden: slot.hidden, kids: slot.childNodes.length };
result = { before: before, shown: shown, afterAnimation: afterAnimation, afterTimer: afterTimer };
"""


# Feature: crypt-dashboard, Property 75: The ghost rises only for a verified Raise and is hidden from assistive technology
# Validates: Requirements 24.7, 24.10
@needs_node
def test_node_ghost_is_decorative_text_free_and_removed_after_the_animation_or_a_timeout() -> None:
    out = run_node(_GHOST_SCENARIO)
    assert out["before"] == {"hidden": True, "kids": 0}
    assert out["shown"] == {"hidden": False, "kids": 1, "cls": "ghost", "aria": "true", "text": "", "nodes": 0}
    assert out["afterAnimation"] == {"hidden": True, "kids": 0}
    assert out["afterTimer"] == {"hidden": True, "kids": 0}  # no animation (reduced motion): the timer removes it


def test_ghost_is_triggered_only_by_the_ghost_flag_of_a_completed_raise() -> None:
    """Structural check of app.js wiring: one trigger, behind the flag, as soon as the result is
    shown (not after the dialog closes), inside the dialog, never in export mode or from a preview."""
    app = strip_js_comments(read_asset("js/app.js"))
    funcs = {n: squash(b) for n, b in js_functions(read_asset("js/app.js")).items()}
    assert app.count("showGhost(") == 1
    assert [n for n, b in funcs.items() if "showGhost(" in b] == ["onConfirmClick"]
    confirm = funcs["onConfirmClick"]
    assert "r.ghost = response.ghost === true;" in confirm
    assert re.search(r"if \(r\.ghost\) render\.showGhost\(byId\(\"raise-ghost-slot\"\)\);", confirm)
    assert confirm.index("renderRaiseResults(") < confirm.index("showGhost(")
    assert "ghostDue" not in app and "ghost-slot\"" not in funcs["showView"]
    assert "ghost: false," in funcs["showPreview"] or "ghost: false," in squash(read_asset("js/app.js"))
    assert "ghost" not in funcs.get("onRaiseClick", "") and "ghost" not in funcs["fetchGraveExport"]
    assert "showGhost" not in funcs["onDialogClosed"] and "clearGhost()" in funcs["onDialogClosed"]
    # The flag is read as a strict boolean, so a truthy string never raises a ghost.
    assert not re.search(r"response\.ghost\s*(?:\)|\?|&&|\|\|)", app)
    page = html_without_comments()
    slot = re.search(r'<div id="raise-ghost-slot"[^>]*>', page)
    assert slot and 'aria-hidden="true"' in slot.group(0) and re.search(r"\bhidden\b", slot.group(0))
    assert "</div>" in page[slot.end() : slot.end() + 8], "the ghost slot holds no text"
    assert 'id="ghost-slot"' not in page, "the old slot behind the modal layer is gone"
    render = squash(strip_js_comments(read_asset("js/render.js")))
    assert 'var ghost = el("span", "ghost"); ghost.setAttribute("aria-hidden", "true");' in render
    assert 'addEventListener("animationend", remove)' in render and "global.setTimeout(remove, GHOST_LIFETIME_MS)" in render


def test_ghost_base_style_is_a_static_glyph_and_its_motion_is_guarded() -> None:
    css = css_text()
    assert css_bodies(".ghost", True)
    assert not re.search(r"animation|transition", " ".join(css_bodies(".ghost", True)))
    assert not re.search(r"animation|transition", " ".join(css_bodies(".ghost-slot")))
    outside, bad, count = scan_css_motion(THEME_CSS.read_text(encoding="utf-8"))
    assert outside == [] and bad == [] and count > 0
    guard = css[css.index(MOTION_GUARD) :]
    assert re.search(r"@keyframes ghost-rise\b", guard)
    assert re.search(r"\.ghost\s*\{\s*animation:\s*ghost-rise\b", guard)


# ---------------------------------------------------------------------------
# Property 76: New colors meet the contrast thresholds on the surfaces they sit on
# ---------------------------------------------------------------------------

#: Surfaces that carry engraved text: the command recess, a Grave card, the
#: detail epitaph slab, and the page background.
ENGRAVED_SURFACES = ("--engraved-recess", "--stone-slab", "--stone-bg", "--stone-well")


def _grain_alpha() -> float:
    match = re.search(r"--grain-alpha:\s*([0-9.]+)\s*;", THEME_CSS.read_text(encoding="utf-8"))
    assert match, "--grain-alpha is not defined"
    return float(match.group(1))


def _mix(base: tuple[int, int, int], alpha: float) -> tuple[int, int, int]:
    """White at `alpha` over `base`, the worst case of a grain layer."""
    return tuple(round(c * (1 - alpha) + 255 * alpha) for c in base)  # type: ignore[return-value]


def test_new_tokens_exist_and_parse() -> None:
    tokens = palette()
    assert "--engraved-text" in tokens and "--engraved-recess" in tokens
    assert 0 < _grain_alpha() <= 0.02


# Feature: crypt-dashboard, Property 76: New colors meet the contrast thresholds on the surfaces they sit on
# Validates: Requirements 14.1, 24.3, 24.8
@pytest.mark.parametrize("surface", ENGRAVED_SURFACES)
def test_engraved_text_meets_4_5_on_every_surface_it_sits_on(surface: str) -> None:
    tokens = palette()
    assert contrast(tokens["--engraved-text"], tokens[surface]) >= 4.5


# Feature: crypt-dashboard, Property 76: New colors meet the contrast thresholds on the surfaces they sit on
# Validates: Requirements 14.1, 24.8
@PBT
@given(
    layers=st.integers(min_value=0, max_value=2),
    surface=st.sampled_from(("--stone-slab", "--engraved-recess", "--stone-well")),
    text=st.sampled_from(("--engraved-text", "--parchment-text", "--parchment-muted")),
)
def test_grain_never_drops_text_below_4_5(layers: int, surface: str, text: str) -> None:
    """Up to two grain layers (the CSS stacks two) of white at --grain-alpha."""
    tokens = palette()
    grained = _mix(tokens[surface], _grain_alpha() * layers)
    assert contrast(tokens[text], grained) >= 4.5


# Feature: crypt-dashboard, Property 76: New colors meet the contrast thresholds on the surfaces they sit on
# Validates: Requirements 14.1, 24.8
@pytest.mark.parametrize("accent", ACCENTS)
def test_accent_text_still_meets_4_5_on_a_grained_grave_card(accent: str) -> None:
    tokens = palette()
    grained = _mix(tokens["--stone-slab"], _grain_alpha() * 2)
    assert contrast(tokens[accent], grained) >= 4.5


def test_engraved_rules_use_the_checked_tokens() -> None:
    """Structural check: the command, the epitaph and the detail epitaph use the
    tokens measured above, and no new rule sets a literal hex text color."""
    command = " ".join(css_bodies(".grave-command"))
    assert "color: var(--engraved-text)" in command and "background: var(--engraved-recess)" in command
    assert "text-shadow:" in command and "inset" in command
    epitaph = " ".join(css_bodies(".epitaph"))
    assert "color: var(--engraved-text)" in epitaph and "font-style: italic" in epitaph
    assert "var(--font-display)" in epitaph
    detail = " ".join(css_bodies(".epitaph-detail"))
    assert "background: var(--stone-slab)" in detail
    for selector in (".grave-command", ".epitaph", ".epitaph-detail", ".replaced-label", ".head-label", ".head-block", ".export-banner-text"):
        for body in css_bodies(selector):
            assert not re.search(r"(?<![-\w])color\s*:\s*#", body), selector
    assert "var(--stone-raised)" in " ".join(css_bodies(".head-block"))
    for selector in (".head-block", ".replaced-label"):
        assert not re.search(r"(?<![-\w])color\s*:\s*var\(--candle", " ".join(css_bodies(selector))), selector


def test_not_protected_stays_unmistakable_after_the_polish() -> None:
    """Structural check: distinct icon, thick double border, uppercase filled
    chip and notice are all still in place, and the extinguished candle is a dark
    wick with smoke, not a calm unlit stick."""
    css = css_text()
    assert "--status-border-style: double; --status-border-width: 6px" in squash(css)
    assert ".status-not-protected.status-chip" in css and "text-transform: uppercase" in css
    assert ".not-protected-notice" in css and "border: 4px double var(--on-accent)" in css
    assert "display: block" in " ".join(css_bodies(".status-not-protected .candle-smoke"))
    assert "display: none" in " ".join(css_bodies(".status-not-protected .candle-flame"))
    assert "#000" in " ".join(css_bodies(".status-not-protected .candle-wick"))
    nothing = ".status-nothing-at-risk .candle-smoke"
    assert any("display: none" in b for b in css_bodies(nothing))
    html = html_without_comments()
    assert 'id="icon-not-protected"' in html and 'id="icon-nothing-at-risk"' in html


# ---------------------------------------------------------------------------
# Property 77: Decorative layers carry no text and never sit behind text
# ---------------------------------------------------------------------------


def _element_inner_html(html: str, opening: str) -> str:
    """Inner HTML of the first element whose opening tag starts with `opening` (no nested same-name tags needed beyond depth)."""
    start = html.index(opening)
    tag = re.match(r"<(\w+)", opening).group(1)  # type: ignore[union-attr]
    open_end = html.index(">", start) + 1
    depth, pos = 1, open_end
    pattern = re.compile(rf"<(/?){tag}\b[^>]*>")
    for match in pattern.finditer(html, open_end):
        depth += -1 if match.group(1) else 1
        if depth == 0:
            return html[open_end : match.start()]
        pos = match.end()
    return html[open_end:pos]


# Feature: crypt-dashboard, Property 77: Decorative layers carry no text and never sit behind text
# Validates: Requirements 14.7, 14.9, 24.1, 24.4, 24.5, 24.8
def test_decorative_layers_are_aria_hidden_and_hold_no_text() -> None:
    """Structural check of index.html: fog, moonlit header and ghost slot are
    marked decorative and contain no text, and the candle builder adds none."""
    html = html_without_comments()
    for opening in ('<div class="fog"', '<div class="crypt-banner"', '<div id="raise-ghost-slot"'):
        tag = html[html.index(opening) : html.index(">", html.index(opening)) + 1]
        assert 'aria-hidden="true"' in tag, opening
        inner = _element_inner_html(html, opening)
        assert re.sub(r"<[^>]*>", "", inner).strip() == "", opening
    for layer in ("fog-a", "fog-b", "fog-c"):
        assert f'class="fog-layer {layer}"' in html
    assert "banner-moon" in html
    render = strip_js_comments(read_asset("js/render.js"))
    candle_body = js_functions(read_asset("js/render.js"))["candle"]
    assert re.findall(r"el\(([^)]*)\)", candle_body), "the candle builder creates no nodes"
    for args in re.findall(r"el\(([^)]*)\)", candle_body):
        assert args.count(",") <= 1, f"candle node carries text: {args}"
    assert 'wrap.setAttribute("aria-hidden", "true")' in candle_body
    assert "aria-hidden" in render


def test_fog_is_fixed_behind_the_shell_and_every_text_block_has_a_solid_surface() -> None:
    fog = " ".join(css_bodies(".fog"))
    assert "position: fixed" in fog and "pointer-events: none" in fog and "z-index: 0" in fog
    shell = " ".join(css_bodies(".shell"))
    assert "z-index: 1" in shell and "background: transparent" in shell
    for selector in (".site-header", ".main", ".site-footer", ".export-banner", ".grave", ".status-panel", ".detail-section", ".ghost-slot"):
        joined = " ".join(css_bodies(selector))
        assert re.search(r"background(?:-color)?:[^;]*var\(--stone-[a-z]+\)", joined) or ".site-footer" in selector or ".main" in selector, selector
    for selector in (".site-footer", ".main"):
        assert "background: var(--stone-bg)" in " ".join(css_bodies(selector)), selector
    assert "background: var(--stone-bg)" in " ".join(css_bodies(".site-header"))
    # Grain is gradients only, and it stays out of the page shell. Task 14 gives the detail panels and the
    # Raise dialog the same grain as the headstones, with at most two layers (see Property 97).
    for selector in (".site-header", ".main", ".export-banner"):
        assert "conic-gradient" not in " ".join(css_bodies(selector)), selector


def test_headstone_card_has_an_arched_top_and_room_for_the_candle() -> None:
    card = " ".join(css_bodies(".grave"))
    assert re.search(r"border-radius: 50% 50% [0-9.]+rem [0-9.]+rem / [0-9.]+rem [0-9.]+rem", card)
    padding = re.search(r"padding: ([0-9.]+)rem", card)
    arch = re.search(r"/ ([0-9.]+)rem", card)
    assert padding and arch and float(padding.group(1)) >= float(arch.group(1)), "text would sit under the arch"
    candle = " ".join(css_bodies(".grave-candle"))
    assert "position: absolute" in candle and "pointer-events: none" in candle
    top = float(re.search(r"top: ([0-9.]+)rem", candle).group(1))  # type: ignore[union-attr]
    height = float(re.search(r"height: ([0-9.]+)rem", candle).group(1))  # type: ignore[union-attr]
    assert top + height <= float(padding.group(1)), "the candle would overlap the card text"


# ---------------------------------------------------------------------------
# Property 78: All new motion is inside the reduced-motion guard
# ---------------------------------------------------------------------------

NEW_KEYFRAMES = ("fog-drift-left", "fog-drift-right", "smoke-sway", "ghost-rise")


# Feature: crypt-dashboard, Property 78: All new motion is inside the reduced-motion guard
# Validates: Requirements 14.6, 14.7, 24.1, 24.2, 24.7, 24.10
def test_new_keyframes_and_animated_rules_live_inside_the_guard() -> None:
    raw = THEME_CSS.read_text(encoding="utf-8")
    outside, bad_in_guard, count = scan_css_motion(raw)
    assert outside == [] and bad_in_guard == [] and count > 0
    css = _strip_css_comments(raw)
    guard_at = css.index(MOTION_GUARD)
    before, inside = css[:guard_at], css[guard_at:]
    for name in NEW_KEYFRAMES:
        assert f"@keyframes {name}" in inside, name
        assert name not in before, f"{name} used outside the guard"
    for selector in (".fog-a", ".fog-b", ".fog-c", ".status-protected .candle-flame", ".status-partial .candle-flame", ".status-not-protected .candle-smoke"):
        assert re.search(re.escape(selector) + r"\s*\{\s*animation:", inside), selector
        assert not any("animation" in b for b in re.findall(re.escape(selector) + r"\s*\{([^{}]*)\}", before)), selector


def test_base_styles_are_complete_without_the_motion_guard() -> None:
    """Structural check: every decorative element has its look in base styles, so
    removing the guard removes motion only, never content or shape."""
    css = css_text()
    base = css[: css.index(MOTION_GUARD)]
    for selector in (".fog-layer", ".banner-moon", ".grave-candle", ".candle-flame", ".candle-smoke", ".candle-wax", ".ghost", ".ghost-slot", ".epitaph", ".head-block", ".export-banner-text"):
        assert re.search(re.escape(selector) + r"[^{}]*\{", base), f"{selector} has no base style"
    # The only things the guard may add are movement: no display, color or content declarations.
    inside = css[css.index(MOTION_GUARD) :]
    assert not re.search(r"(?<![-\w])(?:display|color|content|visibility|background-color)\s*:", inside)


@PBT
@given(name=st.sampled_from(NEW_KEYFRAMES), guarded=st.booleans())
def test_motion_scanner_flags_a_new_keyframe_placed_outside_the_guard(name: str, guarded: bool) -> None:
    """Not vacuous: the same scanner flags exactly the unguarded copy."""
    frames = f"@keyframes {name} {{ from {{ opacity: 0; }} to {{ opacity: 1; }} }}"
    css = f"{MOTION_GUARD} {{ {frames} }}" if guarded else frames
    outside, bad, count = scan_css_motion(css)
    assert count == 1 and bad == []
    assert (outside == []) is guarded


# ---------------------------------------------------------------------------
# Property 79: Asset hygiene: no external URL, no data URI, no dash, small size
# ---------------------------------------------------------------------------

_EXTERNAL_URL = re.compile(r"https?://|(?<![\w:])//[A-Za-z0-9.-]+\.[a-z]{2,}", re.IGNORECASE)
_DATA_URI = re.compile(r"url\(\s*[\"']?data:|(?:src|href)\s*=\s*[\"']?data:|[\"']data:[a-z]+/[a-z0-9.+-]+[;,]", re.IGNORECASE)
MAX_ASSET_BYTES = 1024 * 1024


def find_external_urls(text: str) -> list[str]:
    return [m.group(0) for m in _EXTERNAL_URL.finditer(text)]


def find_data_uris(text: str) -> list[str]:
    return [m.group(0) for m in _DATA_URI.finditer(text)]


# Feature: crypt-dashboard, Property 79: Asset hygiene: no external URL, no data URI, no dash, small size
# Validates: Requirements 3.3, 15.6, 24.5, 24.11
@PBT
@given(
    host=st.from_regex(r"[a-z]{3,10}\.(?:com|org|net|io)", fullmatch=True),
    scheme=st.sampled_from(["http://", "https://"]),
    mime=st.sampled_from(["image/png", "image/svg+xml", "font/woff2"]),
)
def test_url_and_data_uri_scanners_flag_generated_violations(host: str, scheme: str, mime: str) -> None:
    assert find_external_urls(f"background: url({scheme}{host}/a.png);")
    assert find_external_urls(f'<script src="{scheme}{host}/x.js">')
    assert find_data_uris(f"background: url(data:{mime};base64,AAAA);")
    assert find_data_uris(f'<img src="data:{mime},x">')
    assert not find_external_urls("background: url(img/grain.png); a { b: c }")
    assert not find_data_uris("var o = { data: null, data: loaded };")


# Feature: crypt-dashboard, Property 79: Asset hygiene: no external URL, no data URI, no dash, small size
# Validates: Requirements 3.3, 15.4, 24.5, 24.11
def test_no_external_url_data_uri_import_or_inline_handler_in_any_static_asset() -> None:
    assets = text_assets()
    assert any(p.name == "time.js" for p in assets)
    for path in assets:
        text = path.read_text(encoding="utf-8")
        name = path.relative_to(STATIC_ROOT).as_posix()
        assert find_external_urls(text) == [], name
        assert find_data_uris(text) == [], name
        if path.suffix == ".css":
            assert "@import" not in text and "@font-face" not in text, name
            for target in re.findall(r"url\(\s*[\"']?([^)\"']*)", text):
                assert target.startswith("#") or (not target.startswith(("/", "http", "data:")) and ".." not in target), (name, target)
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE), "inline event handler"
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE), "inline style"
    assert not re.search(r"<link\b[^>]*(?:https?:|//)", html, re.IGNORECASE)
    for name in JS_MODULES:
        code = strip_js_comments(read_asset(f"js/{name}"))
        assert "innerHTML" not in code and "outerHTML" not in code and "insertAdjacentHTML" not in code, name
        assert "document.write" not in code and "eval(" not in code and "new Function" not in code, name
        assert ".style." not in code and "setAttribute(\"style\"" not in code, name


# Feature: crypt-dashboard, Property 79: Asset hygiene: no external URL, no data URI, no dash, small size
# Validates: Requirements 15.6, 24.11
def test_static_assets_total_well_under_one_mib() -> None:
    total = sum(p.stat().st_size for p in static_assets())
    assert total < MAX_ASSET_BYTES // 4, f"static assets are {total} bytes"
    assert all(p.suffix in {".html", ".css", ".js"} for p in static_assets()), "unexpected asset type"


# Feature: crypt-dashboard, Property 79: Asset hygiene: no external URL, no data URI, no dash, small size
# Validates: Requirements 16.5, 16.6, 23.5
def test_new_front_end_text_has_no_dash_or_out_of_scope_term() -> None:
    for name in ("js/time.js", "js/render.js", "js/app.js", "css/theme.css", "index.html"):
        text = read_asset(name)
        assert find_dashes(text) == [], name
        assert find_out_of_scope(text) == [], name
    for text in (view.EXPORT_BANNER_TEXT, view.HEAD_EXPLANATION, view.HEAD_NOTE_EXPORT, view.LABEL_REPLACED_COMMITTED):
        assert find_dashes(text) == [] and find_out_of_scope(text) == []


def test_fonts_are_system_stacks_only() -> None:
    css = css_text()
    families = re.findall(r"font-family\s*:\s*([^;]+);", css)
    assert families
    for value in families:
        assert "var(--font-" in value or value.strip() in {"inherit"} or "monospace" in value or "serif" in value, value
    assert "@font-face" not in css


# ===========================================================================
# Task 13: graveyard hero, headstone grid and opened crypt (Properties 84 to 92)
# ===========================================================================

#: The same tiny DOM as above, but with a page sprite, so icons and glyphs are built too.
_NODE_HARNESS_SPRITE = _NODE_HARNESS.replace(
    "querySelector: () => null,", "querySelector: (s) => (s === 'svg.sprite' ? root : null),"
)

PBT_NODE100 = settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[
        HealthCheck.too_slow,
        HealthCheck.data_too_large,
        HealthCheck.filter_too_much,
        HealthCheck.function_scoped_fixture,
    ],
)


def run_node_sprite(scenario: str, payload: Any = None) -> Any:
    """Like run_node, with the page sprite present so svg icons and glyphs are created."""
    script = _NODE_HARNESS_SPRITE + "\n" + scenario + "\nconsole.log(JSON.stringify(result));\n"
    env = {
        "PATH": os.environ.get("PATH", ""),
        "TZ": "UTC",
        "RQ_JS": str(STATIC_ROOT / "js"),
        "RQ_PAYLOAD": json.dumps(payload),
    }
    done = subprocess.run([shutil.which("node") or "node", "-e", script], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-500:]
    return json.loads(done.stdout)


def css_block(css: str, header: str) -> str:
    """Text of the first top-level block that starts with `header` (braces balanced)."""
    start = css.index(header)
    open_at = css.index("{", start)
    depth = 0
    for i in range(open_at, len(css)):
        depth += {"{": 1, "}": -1}.get(css[i], 0)
        if depth == 0:
            return css[open_at + 1 : i]
    raise AssertionError("unbalanced block")


def _page() -> str:
    return html_without_comments()


def _tag(html: str, opening: str) -> str:
    start = html.index(opening)
    return html[start : html.index(">", start) + 1]


_SUMMARY_NP = dict(
    _SUMMARY_BASE,
    event_id="20261201T003538-faebf0f7",
    command='git reset --hard && git status --short && echo "clean"',
    short_command="git reset --hard",
    status="NOT_PROTECTED",
    status_view={
        "value": "NOT_PROTECTED",
        "label": "NOT PROTECTED",
        "icon": "icon-not-protected",
        "css_class": "status-not-protected",
        "candle_text": "Candle extinguished: no files from this command can be relied on.",
    },
    epitaph="No stored copy exists for this command",
)


# ---------------------------------------------------------------------------
# Property 84: The hero is an inline decorative gate over a moonlit sky, and the figures are real text on a plaque
# ---------------------------------------------------------------------------


# Feature: crypt-dashboard, Property 84: The hero is an inline decorative gate over a moonlit sky, and the figures are real text on a plaque
# Validates: Requirements 25.1, 25.2, 25.5
def test_hero_art_is_an_inline_aria_hidden_svg_with_a_gate_and_no_text() -> None:
    page = _page()
    sky = _element_inner_html(page, '<div class="crypt-banner"')
    assert 'aria-hidden="true"' in _tag(page, '<div class="crypt-banner"')
    svg = re.search(r'<svg class="hero-art"[^>]*>.*?</svg>', sky, re.DOTALL)
    assert svg, "the gate is not an inline svg inside the decorative sky"
    art = svg.group(0)
    assert 'aria-hidden="true"' in art.split(">", 1)[0] and 'focusable="false"' in art.split(">", 1)[0]
    # Drawn with care: many bars with spear finials, an arch, two pillars with caps and a ground line.
    assert art.count("<rect") >= 30, "too few bars and pillar parts for a gate"
    assert art.count('width="3.2"') >= 28, "the leaves need at least 28 vertical bars"
    assert art.count("<path") >= 40 and art.count("<circle") >= 8
    assert re.search(r'Q300 -10 472 118', art), "the arched top is missing"
    assert len(re.findall(r'<rect x="(?:92|472)"', art)) == 2, "two pillars expected"
    assert "<text" not in art and "<title" not in art and "<desc" not in art
    assert "style=" not in art and "href" not in art and "<image" not in art and "<use" not in art
    # Sky, stars, moon and fog are decorative spans with no text.
    for cls in ("hero-stars", "banner-moon", "hero-fog hero-fog-top", "hero-fog hero-fog-low", "hero-fog hero-fog-mid"):
        assert f'<span class="{cls}"></span>' in sky, cls
    assert re.sub(r"<[^>]*>", "", sky).strip() == ""


# Feature: crypt-dashboard, Property 84: The hero is an inline decorative gate over a moonlit sky, and the figures are real text on a plaque
# Validates: Requirements 25.2
def test_plaque_is_a_labelled_region_outside_the_decorative_art() -> None:
    page = _page()
    plaque = _tag(page, '<section id="hero-plaque"')
    assert 'role="region"' in plaque and 'aria-label="Summary of recorded commands"' in plaque
    assert "aria-hidden" not in plaque and re.search(r"\shidden\b", plaque), "hidden until the data is loaded"
    # Task 15.6: the figures now sit inside the Intro_Plaque, after the heading and the strip.
    assert page.index('class="crypt-banner"') < page.index("<h1") < page.index("how-strip") < page.index("hero-plaque")
    # The plaque is not inside the aria-hidden sky, and its figures are filled from data by script.
    assert "hero-plaque" not in _element_inner_html(page, '<div class="crypt-banner"')
    assert '<ul id="hero-figures" class="hero-figures plain-list"></ul>' in page


# Feature: crypt-dashboard, Property 84: The hero is an inline decorative gate over a moonlit sky, and the figures are real text on a plaque
# Validates: Requirements 25.2, 25.4, 25.5
@needs_node
@PBT_NODE
@given(
    commands=st.integers(min_value=0, max_value=5),
    files=st.integers(min_value=0, max_value=5),
    raised=st.integers(min_value=0, max_value=3),
    blocked=st.integers(min_value=0, max_value=3),
)
def test_node_plaque_shows_the_data_strings_as_text_and_alarms_only_above_zero(
    commands: int, files: int, raised: int, blocked: int
) -> None:
    hero = {
        "commands_recorded": commands,
        "files_captured": files,
        "raised_verified": raised,
        "not_protected": blocked,
        "hero_text": [
            "1 command recorded" if commands == 1 else f"{commands} commands recorded",
            "1 file captured" if files == 1 else f"{files} files captured",
            f"{raised} raised and SHA-256 verified",
            f"{blocked} NOT PROTECTED",
        ],
    }
    scenario = r"""
    const section = document.getElementById("hero-plaque");
    section.hidden = true;
    R.render.renderHero(section, payload.hero);
    const shown = { hidden: section.hidden, list: ser(document.getElementById("hero-figures")) };
    R.render.renderHero(section, { hero_text: ["only one"] });
    const bad = { hidden: section.hidden, kids: document.getElementById("hero-figures").childNodes.length };
    R.render.renderHero(section, null);
    result = { shown: shown, bad: bad, none: section.hidden };
    """
    out = run_node(scenario, {"hero": hero})
    assert out["shown"]["hidden"] is False
    items = with_class(out["shown"]["list"], "hero-figure")
    assert [text_of(i) for i in items] == hero["hero_text"]  # real text, verbatim
    assert [i["attrs"]["data-figure"] for i in items] == ["commands", "files", "raised", "not-protected"]
    last = items[3]["cls"].split()
    assert ("fig-alarm" in last) is (blocked > 0) and ("fig-calm" in last) is (blocked == 0)
    assert all("fig-alarm" not in i["cls"] and "fig-calm" not in i["cls"] for i in items[:3])
    assert out["bad"] == {"hidden": True, "kids": 0} and out["none"] is True  # nothing is invented


# Feature: crypt-dashboard, Property 84: The hero is an inline decorative gate over a moonlit sky, and the figures are real text on a plaque
# Validates: Requirements 25.2, 25.5, 14.9
def test_plaque_is_solid_stone_above_the_fog_and_every_hero_layer_is_inert() -> None:
    plaque = " ".join(css_bodies(".hero-plaque", True))
    assert "var(--stone-slab)" in plaque and "z-index: 2" in plaque and "position: relative" in plaque
    for selector in (".hero-stars", ".banner-moon", ".hero-fog", ".grave-weeds", ".grave-fog", ".grave-crack"):
        assert "pointer-events: none" in " ".join(css_bodies(selector, True)), selector
    # The fog sits in the sky, below the plaque in the stacking order.
    assert "z-index" not in " ".join(css_bodies(".crypt-banner", True))
    for selector in (".hero-figure", ".hero-figure.fig-calm"):
        assert css_bodies(selector, True), selector
    alarm = " ".join(css_bodies(".hero-figure.fig-alarm", True))
    assert "color: var(--blood-red)" in alarm and "var(--stone-slab-red)" in alarm


# ---------------------------------------------------------------------------
# Property 85: Headstones stand on a ground line in a responsive grid with stable height variation
# ---------------------------------------------------------------------------


# Feature: crypt-dashboard, Property 85: Headstones stand on a ground line in a responsive grid with stable height variation
# Validates: Requirements 25.6, 25.8
def test_grave_list_is_an_auto_fill_grid_on_a_ground_line_and_single_column_when_narrow() -> None:
    grid = " ".join(css_bodies(".grave-list", True))
    assert "display: grid" in grid and "align-items: end" in grid
    assert re.search(r"grid-template-columns: repeat\(auto-fill, minmax\(1[5-8](?:\.\d+)?rem, 1fr\)\)", grid)
    css = css_text()
    narrow = css_block(css, "@media (max-width: 34rem)")
    assert re.search(r"\.grave-list\s*\{[^}]*grid-template-columns: minmax\(0, 1fr\)", narrow)
    # Every stone has a ground strip under it, and five height classes exist.
    assert css_bodies(".grave::after", True) and "bottom: -" in " ".join(css_bodies(".grave::after", True))
    padding = []
    for n in range(1, 6):
        body = " ".join(css_bodies(f".grave.stone-h{n}", True))
        found = re.search(r"padding-top: ([0-9.]+)rem", body)
        assert found, n
        padding.append(float(found.group(1)))
    assert padding == sorted(padding) and len(set(padding)) == 5
    # No horizontal overflow: the stone and its parts can shrink.
    assert "min-width: 0" in " ".join(css_bodies(".grave", True))
    assert "overflow-wrap: anywhere" in css_bodies("body", True)[0]


# Feature: crypt-dashboard, Property 85: Headstones stand on a ground line in a responsive grid with stable height variation
# Validates: Requirements 25.6
@needs_node
@PBT_NODE100
@given(ids=st.lists(st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.", min_size=1, max_size=40), min_size=1, max_size=25))
def test_node_height_class_is_deterministic_and_in_range(ids: list[str]) -> None:
    scenario = "result = [payload.ids.map((i) => R.render.stoneHeightClass(i)), payload.ids.map((i) => R.render.stoneHeightClass(i))];"
    first, second = run_node(scenario, {"ids": ids})
    assert first == second
    assert all(re.fullmatch(r"stone-h[1-5]", c) for c in first)


@needs_node
def test_node_height_classes_vary_across_real_looking_event_ids() -> None:
    ids = [f"20261201T0035381653{n:05d}Z-{n * 2654435761 % 4294967296:08x}" for n in range(200)]
    classes = run_node("result = payload.ids.map((i) => R.render.stoneHeightClass(i));", {"ids": ids})
    assert set(classes) == {f"stone-h{n}" for n in range(1, 6)}
    assert max(classes.count(c) for c in set(classes)) < 100  # no class dominates


# Feature: crypt-dashboard, Property 85: Headstones stand on a ground line in a responsive grid with stable height variation
# Validates: Requirements 25.7
@needs_node
@PBT_NODE100
@given(ids=st.lists(st.from_regex(r"[A-Za-z0-9][A-Za-z0-9._-]{0,30}", fullmatch=True), min_size=0, max_size=12, unique=True))
def test_node_document_order_equals_list_order(ids: list[str]) -> None:
    graves = [dict(_SUMMARY_BASE, event_id=i) for i in ids]
    out = run_node(
        "R.render.renderGraveList(document.getElementById('grave-list'), payload.graves); result = ser(document.getElementById('grave-list'));",
        {"graves": graves},
    )
    cards = [k for k in out["kids"] if isinstance(k, dict) and k["tag"] == "li"]
    assert [c["attrs"]["data-event-id"] for c in cards] == ids
    for card in cards:
        assert any(re.fullmatch(r"stone-h[1-5]", c) for c in card["cls"].split())


# ---------------------------------------------------------------------------
# Property 86: A headstone is titled by the short command, with the event id demoted and the full command kept
# ---------------------------------------------------------------------------


# Feature: crypt-dashboard, Property 86: A headstone is titled by the short command, with the event id demoted and the full command kept
# Validates: Requirements 25.9, 25.10
@needs_node
@PBT_NODE100
@given(
    short=st.text(st.characters(blacklist_categories=("Cs",), blacklist_characters=DASHES), min_size=1, max_size=40),
    tail=st.text(st.characters(blacklist_categories=("Cs",), blacklist_characters=DASHES), max_size=40),
)
def test_node_card_title_is_the_short_command_and_names_status_and_full_command(short: str, tail: str) -> None:
    full = short + " && " + tail if tail else short
    summary = dict(_SUMMARY_BASE, short_command=short, command=full)
    card = run_node("result = ser(R.render.graveCard(payload));", summary)
    links = with_class(card, "grave-open")
    assert len(links) == 1 and links[0]["tag"] == "a" and "grave-command" in links[0]["cls"].split()
    assert text_of(links[0]) == short and links[0]["attrs"]["title"] == full
    assert links[0]["attrs"]["href"] == "#/grave/ev1"
    name = links[0]["attrs"]["aria-label"]
    assert name.startswith(short) and "PROTECTED" in name
    assert ("Full command: " in name) is (full != short)
    if full != short:
        assert name.endswith("Full command: " + full)
    heads = [n for n in walk(card) if n["tag"] == "h3"]
    assert len(heads) == 1 and with_class(heads[0], "grave-open")
    event = with_class(card, "grave-event")
    assert [text_of(e) for e in event] == ["Event ev1"] and "digest" in event[0]["cls"].split()
    # The card text no longer repeats the whole id as a title.
    assert "Grave ev1" not in text_of(card)


@needs_node
def test_node_card_without_short_command_shows_the_command_and_counts_are_one_row() -> None:
    summary = dict(_SUMMARY_BASE)
    assert "short_command" not in summary
    card = run_node("result = ser(R.render.graveCard(payload));", summary)
    assert text_of(with_class(card, "grave-open")[0]) == summary["command"]
    counts = with_class(card, "grave-counts")
    assert len(counts) == 1 and len(with_class(counts[0], "count")) == 3
    # Order inside the stone: chip, title, event line, meta, counts, candle text, epitaph.
    kinds = [c["cls"].split()[0] for c in card["kids"] if isinstance(c, dict)]
    assert kinds.index("grave-head") < kinds.index("grave-title") < kinds.index("grave-event") < kinds.index("grave-meta") < kinds.index("grave-counts")


# Feature: crypt-dashboard, Property 86: A headstone is titled by the short command, with the event id demoted and the full command kept
# Validates: Requirements 25.9, 25.14
@needs_node
def test_node_decorations_are_aria_hidden_without_text_and_the_crack_is_for_not_protected_only() -> None:
    plain = run_node("result = ser(R.render.graveCard(payload));", _SUMMARY_BASE)
    cracked = run_node("result = ser(R.render.graveCard(payload));", _SUMMARY_NP)
    for card in (plain, cracked):
        for cls in ("grave-weeds", "grave-fog", "grave-candle"):
            nodes = with_class(card, cls)
            assert len(nodes) == 1 and nodes[0]["attrs"]["aria-hidden"] == "true" and text_of(nodes[0]) == ""
    assert with_class(plain, "grave-crack") == []
    crack = with_class(cracked, "grave-crack")
    assert len(crack) == 1 and crack[0]["attrs"]["aria-hidden"] == "true" and text_of(crack[0]) == ""
    # The label, the icon chip and the notice text carry the status as words, not color alone.
    assert "NOT PROTECTED" in text_of(with_class(cracked, "status-chip")[0])
    assert "Candle extinguished" in text_of(with_class(cracked, "candle-text")[0])


# ---------------------------------------------------------------------------
# Property 87: The legend is kept and collapsed by default, and the page stays free of inline code
# ---------------------------------------------------------------------------


# Feature: crypt-dashboard, Property 87: The legend is kept and collapsed by default, and the page stays free of inline code
# Validates: Requirements 25.13
def test_legend_details_has_no_open_attribute_and_keeps_its_summary_and_four_statuses() -> None:
    page = _page()
    tag = _tag(page, '<details id="legend"')
    assert not re.search(r"\sopen\b", tag)
    inner = _element_inner_html(page, '<details id="legend"')
    assert "<summary>What the candle means</summary>" in inner
    # Task 15.6: each status word is a static Glossary_Term span (Requirement 27.37).
    for label, key in (
        ("PROTECTED", "protected"),
        ("PARTIAL", "partial"),
        ("NOT PROTECTED", "not_protected"),
        ("NOTHING AT RISK", "nothing_at_risk"),
    ):
        assert f'<strong><span data-term="{key}">{label}</span></strong>' in inner
    # Native details: operable by keyboard with no script involved.
    assert "legend" not in strip_js_comments(read_asset("js/app.js")) and "legend" not in strip_js_comments(read_asset("js/render.js"))


# Feature: crypt-dashboard, Property 87: The legend is kept and collapsed by default, and the page stays free of inline code
# Validates: Requirements 14.2, 25.13
def test_filter_sits_in_a_slim_bar_above_the_grid_and_focus_ring_stays_visible() -> None:
    page = _page()
    bar = _element_inner_html(page, '<div class="list-bar">')
    assert 'id="list-heading"' in bar and 'id="filter-form"' in bar
    assert page.index('class="list-bar"') < page.index('id="grave-list"')
    css = css_text()
    assert re.search(r":focus-visible\s*\{[^}]*outline: 3px solid var\(--focus-ring\)", css)
    assert "outline: none" not in css and "outline: 0" not in css
    # The open link is the engraved plate: it has no rule that hides its focus ring.
    assert not any("outline" in b for b in css_bodies(".grave-open") + css_bodies(".grave-command"))


# ---------------------------------------------------------------------------
# Property 88: NOT_PROTECTED is cracked, unlit and red, and still shown by icon, border, label and notice
# ---------------------------------------------------------------------------

_RED_SURFACES = ("--stone-slab", "--stone-slab-red", "--stone-well", "--stone-bg", "--engraved-recess")


# Feature: crypt-dashboard, Property 88: NOT_PROTECTED is cracked, unlit and red, and still shown by icon, border, label and notice
# Validates: Requirements 25.14, 25.16
def test_new_red_and_red_stone_tokens_exist_and_parse() -> None:
    tokens = palette()
    assert "--blood-red" in tokens and "--stone-slab-red" in tokens


# Feature: crypt-dashboard, Property 88: NOT_PROTECTED is cracked, unlit and red, and still shown by icon, border, label and notice
# Validates: Requirements 25.14, 25.16
@pytest.mark.parametrize("surface", _RED_SURFACES)
def test_red_meets_4_5_for_text_and_3_for_borders_on_every_surface_it_touches(surface: str) -> None:
    tokens = palette()
    assert contrast(tokens["--blood-red"], tokens[surface]) >= 4.5  # also covers the 3 to 1 border and crack rule


# Feature: crypt-dashboard, Property 88: NOT_PROTECTED is cracked, unlit and red, and still shown by icon, border, label and notice
# Validates: Requirements 25.16, 14.1
@PBT
@given(
    text=st.sampled_from(("--parchment-text", "--parchment-muted", "--engraved-text", "--blood-red")),
    surface=st.sampled_from(("--stone-slab-red", "--stone-slab", "--stone-well")),
)
def test_text_on_the_cracked_stone_surface_meets_4_5(text: str, surface: str) -> None:
    tokens = palette()
    assert contrast(tokens[text], tokens[surface]) >= 4.5
    # Grain on the slab: at most two white layers of --grain-alpha.
    assert contrast(tokens[text], _mix(tokens[surface], _grain_alpha() * 2)) >= 4.5


# Feature: crypt-dashboard, Property 88: NOT_PROTECTED is cracked, unlit and red, and still shown by icon, border, label and notice
# Validates: Requirements 25.14
def test_cracked_stone_rules_exist_and_keep_icon_border_label_and_notice() -> None:
    stone = " ".join(css_bodies(".grave.status-not-protected", True))
    assert "--accent: var(--blood-red)" in stone and "var(--stone-slab-red)" in stone
    crack = " ".join(css_bodies(".grave-crack", True))
    assert "clip-path: polygon(" in crack and "background: var(--blood-red)" in crack
    assert "clip-path: polygon(" in " ".join(css_bodies(".grave-crack::after", True))
    # The crack stays above the text: it ends inside the arch zone (the smallest padding-top of a stone).
    top = float(re.search(r"top: ([0-9.]+)rem", crack).group(1))  # type: ignore[union-attr]
    height = float(re.search(r"height: ([0-9.]+)rem", crack).group(1))  # type: ignore[union-attr]
    smallest = min(float(re.search(r"padding-top: ([0-9.]+)rem", " ".join(css_bodies(f".grave.stone-h{n}", True))).group(1)) for n in range(1, 6))  # type: ignore[union-attr]
    assert top + height <= smallest
    # Still there: heavy double border, hazard stripe, unlit candle with smoke, filled uppercase chip, notice.
    css = css_text()
    assert "--status-border-style: double; --status-border-width: 6px" in squash(css)
    assert ".grave.status-not-protected::before" in css and "var(--blood-red) 0 10px" in css
    assert "display: block" in " ".join(css_bodies(".status-not-protected .candle-smoke"))
    assert "display: none" in " ".join(css_bodies(".status-not-protected .candle-flame"))
    assert "text-transform: uppercase" in " ".join(css_bodies(".status-not-protected.status-chip"))
    assert ".not-protected-notice" in css
    # Each of the other Statuses keeps its own treatment.
    assert "--status-border-style: dashed" in squash(css) and "--status-border-style: dotted" in squash(css)
    assert ".status-partial .candle-flame" in css and ".status-nothing-at-risk .candle-flame" in css


# ---------------------------------------------------------------------------
# Property 89: The opened crypt shows every file with a glyph that differs in shape and has the outcome as its name
# ---------------------------------------------------------------------------


def _sprite_symbols() -> dict[str, str]:
    page = _page()
    return {m.group(1): m.group(2) for m in re.finditer(r'<symbol id="(glyph-[a-z-]+)"[^>]*>(.*?)</symbol>', page, re.DOTALL)}


# Feature: crypt-dashboard, Property 89: The opened crypt shows every file with a glyph that differs in shape and has the outcome as its name
# Validates: Requirements 25.12
def test_every_glyph_key_has_a_sprite_symbol_and_the_shapes_are_all_different() -> None:
    symbols = _sprite_symbols()
    expected = {"glyph-" + key.replace("_", "-") for key in view.GLYPH_KEYS}
    assert set(symbols) == expected
    shapes = {name: squash(body) for name, body in symbols.items()}
    assert len(set(shapes.values())) == len(shapes), "two glyphs have the same drawing"
    # Shape, not color: every drawing uses currentColor or the shared cut classes, never a literal color.
    for name, body in symbols.items():
        assert not re.search(r"#[0-9a-fA-F]{3,6}\b|rgb\(|hsl\(", body), name
        assert "currentColor" in body, name
    # The path data differs for each glyph (no two share the same first drawing command).
    firsts = [re.search(r'\sd="([^"]+)"', body).group(1) if re.search(r'\sd="', body) else "rect:" + squash(body) for body in symbols.values()]
    assert len(set(firsts)) == len(firsts)


# Feature: crypt-dashboard, Property 89: The opened crypt shows every file with a glyph that differs in shape and has the outcome as its name
# Validates: Requirements 25.11, 25.12
def test_vault_markup_is_a_decorative_frame_around_the_heading_status_and_file_list() -> None:
    page = _page()
    vault = _element_inner_html(page, '<div id="detail-vault" class="vault">')
    for part in ('id="vault-candles"', 'class="vault-keystone"', 'id="vault-arch-candle"', 'class="vault-steps"'):
        tag = re.search(r"<[a-z]+ [^>]*" + re.escape(part) + r"[^>]*>", vault)
        assert tag and 'aria-hidden="true"' in tag.group(0), part
        assert re.sub(r"<[^>]*>", "", _element_inner_html(vault, tag.group(0))).strip() == "", part
    for needed in ('id="detail-heading"', 'id="detail-epitaph"', 'id="detail-status"', 'id="captured-list"', 'id="vault-arch-candle"'):
        assert needed in vault, needed
    assert vault.index('id="detail-heading"') < vault.index('id="captured-list"')
    css = css_text()
    frame = " ".join(css_bodies(".vault-frame", True))
    assert re.search(r"border-radius: 50% 50% 0 0 / [0-9.]+rem", frame) and "var(--stone-well)" in frame
    assert css_bodies(".vault-steps", True) and css_bodies(".vault-candle", True)
    # The arch is a CSS shape and the text starts below it.
    arch = float(re.search(r"/ ([0-9.]+)rem", frame).group(1))  # type: ignore[union-attr]
    assert float(re.search(r"padding: ([0-9.]+)rem", frame).group(1)) >= arch - 2  # type: ignore[union-attr]
    assert "legend" not in css_block(css, "@media (max-width: 34rem)")


_DETAIL_FILES = [
    {"path": "src/a.py", "size": 40, "digest": "ab" * 32, "glyph": "restored_verified", "glyph_text": "Restored and SHA-256 verified", "stored_copy_label": "Stored copy present at export time"},
    {"path": "b.txt", "size": 0, "digest": "cd" * 32, "glyph": "can_raise", "glyph_text": "Can be raised"},
    {"path": "c.txt", "size": 3, "digest": "ef" * 32, "glyph": "refused_exists", "glyph_text": "Refused: a file already exists at the target"},
    {"path": "d.txt", "size": 3, "digest": "01" * 32, "glyph": "not_captured", "glyph_text": "Not captured"},
    {"path": "e.txt", "size": 3, "digest": "23" * 32, "glyph": "restored_not_verified", "glyph_text": "Restored but NOT verified"},
    {"path": "f.txt", "size": 3, "digest": "45" * 32, "glyph": "failed", "glyph_text": "Restore failed"},
    {"path": "g.txt", "size": 3, "digest": "67" * 32, "glyph": "unknown", "glyph_text": "Not checked"},
    {"path": "h.txt", "size": 3, "digest": "89" * 32},
]


# Feature: crypt-dashboard, Property 89: The opened crypt shows every file with a glyph that differs in shape and has the outcome as its name
# Validates: Requirements 25.11, 25.12
@needs_node
def test_node_file_rows_carry_a_named_glyph_the_outcome_text_and_a_short_digest() -> None:
    scenario = "R.render.renderCaptured(document.getElementById('captured-list'), payload); result = ser(document.getElementById('captured-list'));"
    out = run_node_sprite(scenario, _DETAIL_FILES)
    rows = with_class(out, "file-row")
    assert len(rows) == len(_DETAIL_FILES)
    used = []
    for row, file in zip(rows, _DETAIL_FILES):
        key = file.get("glyph", "unknown")
        outcome = file.get("glyph_text", "Not checked")
        svgs = [n for n in walk(row) if n["tag"] == "svg"]
        assert len(svgs) == 1
        svg = svgs[0]
        assert svg["attrs"]["role"] == "img" and svg["attrs"]["aria-label"] == outcome  # name equals the outcome text
        symbol = "glyph-" + key.replace("_", "-")
        assert svg["cls"].split() == ["icon", "glyph", symbol]
        assert svg["kids"][0]["attrs"]["href"] == "#" + symbol
        used.append(symbol)
        assert [text_of(n) for n in with_class(row, "glyph-text")] == [outcome]
        assert symbol in with_class(row, "glyph-text")[0]["cls"].split()
        assert [text_of(n) for n in with_class(row, "file-path")] == [file["path"]]
        digest = with_class(row, "digest")[0]
        assert digest["attrs"]["title"] == file["digest"]  # the full digest one hover away
        assert text_of(digest) == "SHA-256 " + file["digest"][:12] + "..."
    assert len(set(used)) == 7  # every outcome has its own symbol
    assert text_of(with_class(rows[0], "file-note")[0]) == "Stored copy present at export time"


# Feature: crypt-dashboard, Property 89: The opened crypt shows every file with a glyph that differs in shape and has the outcome as its name
# Validates: Requirements 25.9, 25.11, 15.2
@needs_node
@PBT_NODE
@given(m=core.manifests(with_restore_records=True), present=st.booleans())
def test_node_real_detail_data_fills_the_vault_and_keeps_the_full_command(m: manifest_mod.Manifest, present: bool) -> None:
    detail = view.to_grave_detail(m, None, blob_present={c.digest: present for c in m.captured_files})
    scenario = r"""
    R.render.renderDetail(payload);
    const g = (id) => document.getElementById(id);
    result = { vault: g("detail-vault").className, heading: ser(g("detail-heading")), meta: ser(g("detail-meta")), files: ser(g("captured-list")), candles: g("vault-candles").childNodes.length };
    """
    out = run_node_sprite(scenario, detail)
    assert out["vault"] == "vault " + detail["status"]["css_class"]
    engraving = with_class(out["heading"], "engraving")
    shown = detail["short_command"] or "not recorded"
    assert [text_of(e) for e in engraving] == [shown if detail["short_command"] else detail["command"] or "not recorded"]
    assert "Grave (destructive command)" in text_of(out["heading"])
    commands = [text_of(n) for n in walk(out["meta"]) if n["tag"] == "code" and "mono" in n["cls"].split()]
    assert commands == [detail["command"] or "not recorded"]  # the full command stays visible
    rows = with_class(out["files"], "file-row")
    assert [text_of(with_class(r, "glyph-text")[0]) for r in rows] == [f["glyph_text"] for f in detail["captured_files"]]
    assert all(text_of(with_class(r, "file-path")[0]) == (f["path"] or "not recorded") for r, f in zip(rows, detail["captured_files"]))


# Feature: crypt-dashboard, Property 89: The opened crypt shows every file with a glyph that differs in shape and has the outcome as its name
# Validates: Requirements 25.12, 25.16
def test_glyph_colors_meet_contrast_on_their_surfaces_and_never_stand_alone() -> None:
    tokens = palette()
    text_rules = [
        (sel, body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css_text()) if ".glyph-text.glyph-" in sel
    ]
    assert len(text_rules) >= 4
    for sel, body in text_rules:
        color = re.search(r"(?<![-\w])color: var\((--[a-z-]+)\)", body)
        border = re.search(r"border-style: (\w+)", body)
        assert color and border, sel
        assert contrast(tokens[color.group(1)], tokens["--stone-slab"]) >= 4.5, sel
    styles = {re.search(r"border-style: (\w+)", b).group(1) for _, b in text_rules}  # type: ignore[union-attr]
    assert styles >= {"solid", "dashed", "double", "dotted"}  # the label box differs too, not only the color
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css_text()):
        if ".file-row .glyph-" in sel:
            color = re.search(r"color: var\((--[a-z-]+)\)", body)
            assert color and contrast(tokens[color.group(1)], tokens["--stone-well"]) >= 3.0, sel


# ---------------------------------------------------------------------------
# Property 90: All new motion is inside the reduced-motion guard and the static look is complete
# ---------------------------------------------------------------------------

NEW_MOTION_SELECTORS = (".hero-fog-top", ".hero-fog-mid", ".hero-fog-low", ".grave-fog", ".banner-moon", ".hero-stars", ".vault-candle .candle-flame")


# Feature: crypt-dashboard, Property 90: All new motion is inside the reduced-motion guard and the static look is complete
# Validates: Requirements 25.15, 14.6, 14.7
def test_graveyard_animations_and_keyframes_live_only_inside_the_guard() -> None:
    raw = THEME_CSS.read_text(encoding="utf-8")
    outside, bad_in_guard, count = scan_css_motion(raw)
    assert outside == [] and bad_in_guard == [] and count > 0
    css = _strip_css_comments(raw)
    before, inside = css[: css.index(MOTION_GUARD)], css[css.index(MOTION_GUARD) :]
    for selector in NEW_MOTION_SELECTORS:
        assert re.search(re.escape(selector) + r"\s*\{\s*animation:", inside), selector
        assert not any("animation" in b for b in re.findall(re.escape(selector) + r"\s*\{([^{}]*)\}", before)), selector
    for name in ("moon-glow", "star-twinkle"):
        assert f"@keyframes {name}" in inside and name not in before
    assert "transition" not in before and "animation" not in before


# Feature: crypt-dashboard, Property 90: All new motion is inside the reduced-motion guard and the static look is complete
# Validates: Requirements 25.15, 15.5
def test_the_static_graveyard_look_is_complete_without_the_guard() -> None:
    css = css_text()
    base = css[: css.index(MOTION_GUARD)]
    for selector in (".hero", ".crypt-banner", ".hero-art", ".hero-stars", ".banner-moon", ".hero-fog", ".hero-fog-top", ".hero-fog-low", ".hero-plaque", ".hero-figure", ".grave-list", ".grave", ".grave::after", ".grave-weeds", ".grave-fog", ".grave-crack", ".vault", ".vault-frame", ".vault-steps", ".vault-candle", ".file-row", ".glyph-text"):
        assert re.search(re.escape(selector) + r"\s*(?:,[^{}]*)?\{", base), f"{selector} has no base style"
    # The guard still adds movement only.
    inside = css[css.index(MOTION_GUARD) :]
    assert not re.search(r"(?<![-\w])(?:display|color|content|visibility|background-color)\s*:", inside)
    # The graveyard rules above are not themselves inside a media query.
    assert css.index(".grave-list {") < css.index(MOTION_GUARD)


# ---------------------------------------------------------------------------
# Property 91: Atmosphere never costs legibility: text sits on solid stone, and the page stays inert and small
# ---------------------------------------------------------------------------


# Feature: crypt-dashboard, Property 91: Atmosphere never costs legibility: text sits on solid stone, and the page stays inert and small
# Validates: Requirements 25.5, 25.16, 14.9
def test_every_text_bearing_graveyard_surface_is_solid_stone() -> None:
    for selector in (".hero-plaque", ".hero-figure", ".grave", ".vault-frame", ".vault-title", ".glyph-text", ".list-bar .filter"):
        joined = " ".join(css_bodies(selector, True))
        assert re.search(r"background(?:-color)?:[^;]*var\(--(?:stone-[a-z-]+|engraved-recess)\)", joined), selector
    # The fog, the weeds, the stars and the moon are never a text container: the script puts no text in them.
    render = strip_js_comments(read_asset("js/render.js"))
    decoration = js_functions(read_asset("js/render.js"))["decoration"]
    assert 'node.setAttribute("aria-hidden", "true")' in decoration and "textContent" not in decoration
    assert 'el("span", className)' in squash(decoration)
    assert "grave-fog" in render and "grave-weeds" in render


# Feature: crypt-dashboard, Property 91: Atmosphere never costs legibility: text sits on solid stone, and the page stays inert and small
# Validates: Requirements 25.16
def test_the_graveyard_page_has_no_external_url_data_uri_inline_style_or_handler() -> None:
    page = INDEX_HTML.read_text(encoding="utf-8")
    svg = re.search(r'<svg class="hero-art".*?</svg>', page, re.DOTALL).group(0)  # type: ignore[union-attr]
    for text in (page, svg, css_text(), read_asset("js/render.js"), read_asset("js/app.js")):
        assert find_external_urls(text) == [] and find_data_uris(text) == [] and find_dashes(text) == []
        assert find_out_of_scope(text) == []
    assert "xmlns" not in svg
    assert not re.search(r"\sstyle\s*=|\son[a-z]+\s*=", page, re.IGNORECASE)
    assert "<img" not in page and "<canvas" not in page and "<iframe" not in page and "<object" not in page
    total = sum(p.stat().st_size for p in static_assets())
    assert total < MAX_ASSET_BYTES // 4, f"static assets are {total} bytes"
    assert total < MAX_ASSET_BYTES
    assert all(p.suffix in {".html", ".css", ".js"} for p in static_assets())
    families = re.findall(r"font-family\s*:\s*([^;]+);", css_text())
    assert all("var(--font-" in f or f.strip() == "inherit" for f in families)


# Feature: crypt-dashboard, Property 91: Atmosphere never costs legibility: text sits on solid stone, and the page stays inert and small
# Validates: Requirements 25.16
@needs_node
@pytest.mark.parametrize("name", JS_MODULES)
def test_javascript_files_pass_node_check(name: str) -> None:
    done = subprocess.run([shutil.which("node") or "node", "--check", str(STATIC_ROOT / "js" / name)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-400:]


# Feature: crypt-dashboard, Property 91: Atmosphere never costs legibility: text sits on solid stone, and the page stays inert and small
# Validates: Requirements 25.8
def test_narrow_screens_get_one_column_and_the_page_never_pins_a_wide_width() -> None:
    css = css_text()
    narrow = css_block(css, "@media (max-width: 34rem)")
    assert "grid-template-columns: minmax(0, 1fr)" in narrow
    assert "width: min(100%, 76rem)" in " ".join(css_bodies(".shell", True))
    assert "width: min(42rem, calc(100% - 1.5rem))" in " ".join(css_bodies(".hero-plaque", True))
    assert "overflow: hidden" in " ".join(css_bodies(".crypt-banner", True))
    assert "overflow-wrap: anywhere" in " ".join(css_bodies("body", True))
    # The plaque is two columns of figures on a small screen and four on a wide one.
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in " ".join(css_bodies(".hero-figures", True))
    assert "grid-template-columns: repeat(4, minmax(0, 1fr))" in css_block(css, "@media (min-width: 40rem)")
    # Fixed widths (px or rem) are only used for small parts, never for a container of text.
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        for value, unit in re.findall(r"(?<![-\w])width: ([0-9.]+)(px|rem)\b", body):
            assert float(value) * (16 if unit == "rem" else 1) <= 120, (selector.strip(), value, unit)


# ---------------------------------------------------------------------------
# Property 92: The shell is wide enough for four stones, and the hero export data reaches the page
# ---------------------------------------------------------------------------


# Feature: crypt-dashboard, Property 92: The page reads the hero figures from the data in both modes
# Validates: Requirements 25.4
def test_app_reads_the_hero_from_the_list_response_and_from_the_export_data_by_status() -> None:
    app = {n: squash(b) for n, b in js_functions(read_asset("js/app.js")).items()}
    assert 'render.renderHero(byId("hero-plaque"), result.loaded === false ? null : result.hero);' in app["applyList"]
    assert "hero: exportHero(state.exportList, state.filter)," in app["loadListExport"]
    export_hero = app["exportHero"]
    assert 'if (filter === "") return list.hero;' in export_hero and "list.hero_by_status" in export_hero
    # No figure is computed or typed in script: the strings come from data.
    render = squash(strip_js_comments(read_asset("js/render.js")))
    assert "hero.hero_text" in render
    for word in ("commands recorded", "files captured", "raised and SHA-256 verified"):
        assert word not in render and word not in strip_js_comments(read_asset("js/app.js"))
    assert "recorded" in _page() and "hero-figures" in _page()


# Feature: crypt-dashboard, Property 92: The page reads the hero figures from the data in both modes
# Validates: Requirements 25.4, 25.2
@needs_node
@PBT_NODE
@given(m=core.manifests(with_restore_records=True))
def test_node_real_view_hero_renders_exactly_the_python_strings(m: manifest_mod.Manifest) -> None:
    hero = view.to_grave_list([m])["hero"]
    out = run_node("R.render.renderHero(document.getElementById('hero-plaque'), payload); result = ser(document.getElementById('hero-figures'));", hero)
    assert [text_of(i) for i in with_class(out, "hero-figure")] == hero["hero_text"]


# ===========================================================================
# Task 14: Raise dialog and detail fixes from a live Raise (Properties 93 and up)
# Property 93 (the comparison label rule) is in tests/test_view.py.
# ===========================================================================

import string  # noqa: E402

_STATUS_CLASSES = ("status-protected", "status-partial", "status-not-protected", "status-nothing-at-risk")


def _raise_response_for(entries: list[dict]) -> dict:
    done = [
        {
            "path": f"{i}/{e['path']}",
            "outcome": e["outcome"],
            "outcome_reason": e["reason"],
            "verified": e["verified"],
            "replace_committed_used": e["replaced"],
        }
        for i, e in enumerate(entries)
    ]
    return view.to_raise_response(
        {
            "event_id": "ev1",
            "entries": done,
            "summary": {"restored_verified": len(done)},
            "all_selected_verified": True,
            "recorded": True,
            "note": None,
        }
    )


_result_entries = st.lists(
    st.fixed_dictionaries(
        {
            "path": st.text(alphabet=string.ascii_letters + string.digits + "/._-", min_size=1, max_size=30),
            "outcome": st.sampled_from([o.value for o in manifest_mod.Outcome]),
            "reason": st.one_of(st.none(), st.sampled_from([r.value for r in manifest_mod.OutcomeReason])),
            "verified": st.sampled_from([True, False, None]),
            "replaced": st.sampled_from([True, False, None]),
        }
    ),
    min_size=1,
    max_size=5,
)

_RESULT_SCENARIO = r"""
R.render.renderRaiseResults(document.getElementById("raise-results"), payload);
result = ser(document.getElementById("raise-results"));
"""


# Feature: crypt-dashboard, Property 94: A Raise result entry is a path line and a separate outcome line
# **Validates: Requirements 26.1**
@needs_node
@PBT_NODE100
@given(entries=_result_entries)
def test_node_result_entry_is_a_path_line_then_an_outcome_line_with_separators(entries: list[dict]) -> None:
    response = _raise_response_for(entries)
    out = run_node_sprite(_RESULT_SCENARIO, response)
    items = with_class(out, "raise-result")
    assert len(items) == len(entries)
    for li, shown in zip(items, response["entries"]):
        path_lines = with_class(li, "result-path")
        detail_lines = with_class(li, "result-detail")
        assert len(path_lines) == 1 and len(detail_lines) == 1
        # The path is alone in its own element, and the outcome, reason and badge are not inside it.
        assert [text_of(n) for n in with_class(path_lines[0], "file-path")] == [shown["path"]]
        assert text_of(path_lines[0]) == shown["path"]
        assert with_class(path_lines[0], "outcome") == [] and with_class(path_lines[0], "badge") == []
        # The path line comes first, then the outcome line, in document order.
        tags = [k["cls"] for k in li["kids"] if isinstance(k, dict)]
        assert tags.index("result-detail") > tags.index("result-path")
        detail = detail_lines[0]
        assert [text_of(n) for n in with_class(detail, "outcome")] == [f"Outcome: {shown['outcome']}"]
        assert len(with_class(detail, "badge")) == 1
        if shown["outcome_reason"]:
            assert len(with_class(detail, "outcome-reason")) == 1
        # Every pair of neighbouring labels on the outcome line has a plain space between them.
        kids = detail["kids"]
        for left, right in zip(kids, kids[1:]):
            assert isinstance(left, dict) != isinstance(right, dict), "two labels touch with no separator"
        assert all(k == " " for k in kids if isinstance(k, str))
        # The plain text never runs the path into a label.
        assert re.search(re.escape(shown["path"]) + r"\s+Outcome: ", text_of(li))


# Feature: crypt-dashboard, Property 94: A Raise result entry is a path line and a separate outcome line
# **Validates: Requirements 26.1**
def test_result_entry_css_puts_the_path_and_the_outcome_line_in_separate_blocks() -> None:
    entry = " ".join(css_bodies(".raise-result"))
    assert "display: flex" in entry and "flex-direction: column" in entry
    assert "background: var(--stone-well)" in entry
    assert "display: block" in " ".join(css_bodies(".result-path"))
    line = " ".join(css_bodies(".result-detail"))
    assert "display: flex" in line and "flex-wrap: wrap" in line and re.search(r"gap: [0-9.]+rem [0-9.]+rem", line)
    render = squash(strip_js_comments(read_asset("js/render.js")))
    assert 'el("div", "result-path")' in render and 'el("div", "result-detail")' in render
    assert "detail.appendChild(document.createTextNode(\" \"))" in render


# Feature: crypt-dashboard, Property 95: A finished Raise offers one Close action and moves focus to it
# **Validates: Requirements 26.2**
def test_a_finished_raise_hides_confirm_and_cancel_and_focuses_one_close_button() -> None:
    page = html_without_comments()
    done = re.search(r'<button id="raise-done"[^>]*>([^<]*)</button>', page)
    assert done and done.group(1) == "Close" and re.search(r"\bhidden\b", done.group(0))
    dialog = _element_inner_html(page, '<dialog id="raise-dialog"')
    actions = _element_inner_html(dialog, '<div class="dialog-actions">')
    assert re.findall(r'<button id="([a-z-]+)"', actions) == ["raise-confirm", "raise-close", "raise-done"]
    assert re.search(r'<button id="raise-close"[^>]*>Cancel</button>', actions)
    funcs = {n: squash(b) for n, b in js_functions(read_asset("js/app.js")).items()}
    done_fn = funcs["setDialogDone"]
    assert 'byId("raise-confirm").hidden = done;' in done_fn
    assert 'byId("raise-close").hidden = done;' in done_fn
    assert 'byId("raise-done").hidden = !done;' in done_fn
    confirm = funcs["onConfirmClick"]
    # Order: the result is shown, then only Close is left, then it takes the focus.
    order = [confirm.index(x) for x in ("renderRaiseResults(", "setDialogDone(true);", 'byId("raise-done").focus();')]
    assert order == sorted(order)
    # The dialog is reset for the next preview, so Confirm and Cancel come back.
    assert "setDialogDone(false);" in funcs["onDialogClosed"] and "setDialogDone(false);" in funcs["showPreview"]
    # Close runs the same close path as Cancel and Escape, so the reload and focus return are unchanged.
    app = strip_js_comments(read_asset("js/app.js"))
    assert 'byId("raise-done").addEventListener("click", closeRaiseDialog);' in app
    assert "restoreFocusAfterDialog();" in funcs["onDialogClosed"]
    assert funcs["restoreFocusAfterDialog"].count('byId("raise-button")') >= 1


# Feature: crypt-dashboard, Property 95: A finished Raise offers one Close action and moves focus to it
# **Validates: Requirements 26.2, 10.7, 11.9**
def test_the_double_submit_guard_busy_state_announcement_and_single_reload_are_unchanged() -> None:
    funcs = {n: squash(b) for n, b in js_functions(read_asset("js/app.js")).items()}
    confirm = funcs["onConfirmClick"]
    assert "r.busy || r.done" in confirm
    assert confirm.index("r.busy = true;") < confirm.index("await api.raise(")
    assert confirm.count("await reloadGraveOnce(") == 1 and "announce(announcement);" in confirm
    assert funcs["updateRaiseControls"].count("r.busy") >= 3
    assert 'byId("raise-done").disabled = r.busy;' in funcs["updateRaiseControls"]
    assert "state.raise.busy" in funcs["closeRaiseDialog"]
    assert "state.raise.busy" in squash(strip_js_comments(read_asset("js/app.js")))
    # With Confirm and Cancel hidden, the focus trap has exactly one stop: its filter skips hidden nodes.
    assert "!node.hidden" in funcs["focusables"] and "getClientRects().length > 0" in funcs["focusables"]


# Feature: crypt-dashboard, Property 96: The ghost rises inside the dialog, above its backdrop, right after the result
# **Validates: Requirements 26.3, 26.4**
def test_the_ghost_slot_is_inside_the_dialog_text_free_and_clipped() -> None:
    page = html_without_comments()
    dialog = _element_inner_html(page, '<dialog id="raise-dialog"')
    assert 'id="raise-ghost-slot"' in dialog, "the ghost must live in the dialog, which is in the top layer"
    assert 'id="raise-ghost-slot"' not in page.replace(dialog, "")
    assert dialog.index('id="raise-ghost-slot"') < dialog.index('id="raise-results"')
    inner = _element_inner_html(dialog, '<div id="raise-ghost-slot"')
    assert inner.strip() == ""
    slot = " ".join(css_bodies(".ghost-slot"))
    assert "overflow: hidden" in slot and "pointer-events: none" in slot
    assert "var(--stone-well)" in slot
    funcs = {n: squash(b) for n, b in js_functions(read_asset("js/app.js")).items()}
    assert "render.clear(slot)" in funcs["clearGhost"] and "slot.hidden = true" in funcs["clearGhost"]
    assert "GHOST_LIFETIME_MS" in read_asset("js/render.js")
    assert int(re.search(r"GHOST_LIFETIME_MS = (\d+);", read_asset("js/render.js")).group(1)) <= 10000  # type: ignore[union-attr]


# Feature: crypt-dashboard, Property 96: The ghost rises inside the dialog, above its backdrop, right after the result
# **Validates: Requirements 26.3, 26.4**
def test_the_ghost_is_visible_early_in_its_animation_and_static_without_motion() -> None:
    css = css_text()
    guard = css[css.index(MOTION_GUARD) :]
    frames = re.search(r"@keyframes ghost-rise\s*\{(.*?)\n  \}", guard, re.DOTALL)
    assert frames
    stops = [(int(p), float(o)) for p, o in re.findall(r"(\d+)%\s*\{[^}]*opacity:\s*([0-9.]+)", frames.group(1))]
    first_visible = min(p for p, o in stops if o >= 0.5)
    assert first_visible <= 15, "at a 5 s run, 15 percent is 0.75 s: the ghost must be seen well within 1.2 s"
    assert re.search(r"\.ghost\s*\{\s*animation:\s*ghost-rise\s+5s\b", guard)
    # Reduced motion: no animation rule applies, so the base glyph is shown, fully inside the clipped slot.
    base = " ".join(css_bodies(".ghost", True))
    assert "animation" not in base and re.search(r"opacity: 0\.[5-9]", base)
    assert "display: block" in base and "background:" in base


# Feature: crypt-dashboard, Property 97: The Raise dialog and the detail view wear the stone of the list
# **Validates: Requirements 26.5**
def test_dialog_and_detail_panels_use_the_headstone_grain_and_slab_tokens() -> None:
    for selector in (".raise-dialog", ".detail-section", ".vault .status-panel", ".vault .epitaph-detail"):
        bodies = [b for b in css_bodies(selector, True) if "background:" in b and "conic-gradient" in b]
        assert bodies, selector
        body = bodies[-1]
        assert body.count("repeating-conic-gradient(rgb(255 255 255 / var(--grain-alpha))") == 2, selector
        assert body.rstrip().endswith("var(--stone-slab);") or "var(--stone-slab);" in body, selector
    assert 0 < _grain_alpha() <= 0.02
    dialog = " ".join(css_bodies(".raise-dialog", True))
    assert re.search(r"border-radius: 50% 50% [0-9.]+rem [0-9.]+rem / [0-9.]+rem [0-9.]+rem", dialog)
    arch = float(re.search(r"/ ([0-9.]+)rem", dialog).group(1))  # type: ignore[union-attr]
    head = float(re.search(r"padding-top: ([0-9.]+)rem", " ".join(css_bodies(".dialog-head"))).group(1))  # type: ignore[union-attr]
    assert head + 1.0 >= arch, "the title would sit under the arch"
    assert "border-color: var(--blood-red)" in " ".join(css_bodies(".raise-dialog.status-not-protected"))
    title = " ".join(css_bodies(".dialog-title"))
    assert "color: var(--engraved-text)" in title and "background: var(--engraved-recess)" in title
    assert "text-shadow:" in title and "inset" in title
    assert "var(--font-display)" in " ".join(css_bodies(".dialog-title .engraving"))
    assert "color: var(--engraved-text)" in " ".join(css_bodies(".detail-section h3"))


# Feature: crypt-dashboard, Property 97: The Raise dialog and the detail view wear the stone of the list
# **Validates: Requirements 26.5**
def test_dialog_title_and_candles_are_in_the_page_and_decorative() -> None:
    page = html_without_comments()
    title = re.search(r'<h2 id="raise-dialog-title"[^>]*>(.*?)</h2>', page, re.DOTALL)
    assert title and re.sub(r"<[^>]*>", "", title.group(1)) == "Raise (restore files)"
    assert 'class="engraving"' in title.group(1)
    for opening in ('<span id="raise-candle"', '<span id="vault-arch-candle"'):
        tag = _tag(page, opening)
        assert 'aria-hidden="true"' in tag, opening
        assert _element_inner_html(page, opening).strip() == "", opening
    base = css_text()[: css_text().index(MOTION_GUARD)]
    assert css_bodies(".vault-arch-candle", True) and "position: absolute" in " ".join(css_bodies(".vault-arch-candle"))
    # The arch candle fits above the engraved title inside the frame padding.
    frame_pad = float(re.search(r"padding: ([0-9.]+)rem", " ".join(css_bodies(".vault-frame"))).group(1))  # type: ignore[union-attr]
    candle = " ".join(css_bodies(".grave-candle"))
    top = float(re.search(r"top: ([0-9.]+)rem", candle).group(1))  # type: ignore[union-attr]
    height = float(re.search(r"height: ([0-9.]+)rem", candle).group(1))  # type: ignore[union-attr]
    ledge_top = float(re.search(r"top: ([0-9.]+)rem", " ".join(css_bodies(".vault-arch-candle::before"))).group(1))  # type: ignore[union-attr]
    assert top + height <= frame_pad and ledge_top >= top + height - 0.1 and ledge_top + 0.4 <= frame_pad
    assert ".vault-arch-candle" in base


_HEADER_SCENARIO = r"""
R.render.renderDialogHeader(payload);
const dialog = document.getElementById("raise-dialog");
result = {
  cls: dialog.className,
  candle: ser(document.getElementById("raise-candle")),
  chip: ser(document.getElementById("raise-grave-status")),
  chipHidden: document.getElementById("raise-grave-status").hidden,
};
R.render.renderDetail(payload.detail || {});
result.arch = ser(document.getElementById("vault-arch-candle"));
"""


# Feature: crypt-dashboard, Property 97: The Raise dialog and the detail view wear the stone of the list
# **Validates: Requirements 26.5**
@needs_node
@PBT_NODE100
@given(
    css_class=st.sampled_from(_STATUS_CLASSES),
    label=st.text(alphabet=string.ascii_uppercase + " ", min_size=3, max_size=16).filter(lambda t: t.strip() != ""),
)
def test_node_dialog_header_takes_the_status_class_with_a_decorative_candle_and_a_text_chip(
    css_class: str, label: str
) -> None:
    grave = {"status": {"value": "X", "label": label, "css_class": css_class, "icon": "icon-protected"}}
    out = run_node_sprite(_HEADER_SCENARIO, grave)
    assert out["cls"] == f"raise-dialog {css_class}"
    candles = with_class(out["candle"], "grave-candle")
    assert len(candles) == 1 and candles[0]["attrs"]["aria-hidden"] == "true"
    assert text_of(candles[0]) == ""
    assert [k["cls"] for k in candles[0]["kids"]] == ["candle-smoke", "candle-flame", "candle-wick", "candle-wax"]
    # The status is also stated as text, so the candle carries no information of its own.
    assert out["chipHidden"] is False
    assert [text_of(n) for n in with_class(out["chip"], "status-label")] == [label]
    assert [k["cls"] for k in with_class(out["arch"], "grave-candle")[0]["kids"]] == [
        "candle-smoke", "candle-flame", "candle-wick", "candle-wax"
    ]


# Feature: crypt-dashboard, Property 97: The Raise dialog and the detail view wear the stone of the list
# **Validates: Requirements 26.5**
@needs_node
def test_node_dialog_header_without_a_status_keeps_the_base_class_and_hides_the_chip() -> None:
    out = run_node_sprite(_HEADER_SCENARIO, {})
    assert out["cls"] == "raise-dialog" and out["chipHidden"] is True


# Feature: crypt-dashboard, Property 98: New text and background pairs keep their contrast
# **Validates: Requirements 26.5, 14.1**
@PBT
@given(
    text=st.sampled_from(("--parchment-text", "--parchment-muted", "--engraved-text")),
    layers=st.integers(min_value=0, max_value=2),
)
def test_text_on_the_grained_dialog_and_detail_slab_meets_4_5(text: str, layers: int) -> None:
    tokens = palette()
    grained = _mix(tokens["--stone-slab"], _grain_alpha() * layers)
    assert contrast(tokens[text], grained) >= 4.5


# Feature: crypt-dashboard, Property 98: New text and background pairs keep their contrast
# **Validates: Requirements 26.5, 14.1**
@PBT
@given(accent=st.sampled_from(ACCENTS), layers=st.integers(min_value=0, max_value=2))
def test_accent_text_on_the_grained_dialog_and_detail_slab_meets_4_5(accent: str, layers: int) -> None:
    tokens = palette()
    assert contrast(tokens[accent], _mix(tokens["--stone-slab"], _grain_alpha() * layers)) >= 4.5


@pytest.mark.parametrize("text", ("--engraved-text", "--parchment-muted"))
def test_dialog_title_text_on_the_engraved_recess_meets_4_5(text: str) -> None:
    tokens = palette()
    assert contrast(tokens[text], tokens["--engraved-recess"]) >= 4.5


@pytest.mark.parametrize("border", ("--candle-protected", "--candle-partial", "--blood-red", "--stone-edge"))
def test_dialog_borders_meet_3_to_1_on_the_page_behind_and_on_the_slab(border: str) -> None:
    tokens = palette()
    for surface in ("--stone-slab", "--stone-well", "--stone-bg"):
        assert contrast(tokens[border], tokens[surface]) >= 3.0


def test_new_rules_use_only_palette_tokens_for_text_and_no_literal_text_color() -> None:
    selectors = (
        ".dialog-title", ".dialog-title .engraving", ".dialog-status", ".raise-result", ".result-path",
        ".result-detail", ".detail-section h3", ".raise-dialog",
    )
    for selector in selectors:
        for body in css_bodies(selector):
            assert not re.search(r"(?<![-\w])color\s*:\s*#", body), selector
            assert not re.search(r"(?<![-\w])color\s*:\s*rgb", body), selector
    # The dialog stays a solid slab under its grain, and the result entry a solid well.
    assert "var(--stone-slab)" in " ".join(css_bodies(".raise-dialog"))
    assert "var(--stone-well)" in " ".join(css_bodies(".raise-result"))
    # NOT_PROTECTED stays unmistakable: the dialog keeps the status chip with its icon and label, and red edge.
    assert "var(--blood-red)" in " ".join(css_bodies(".raise-dialog.status-not-protected"))
    assert ".status-not-protected.status-chip" in css_text()
    assert "display: block" in " ".join(css_bodies(".status-not-protected .candle-smoke"))


# Feature: crypt-dashboard, Property 99: The updated assets stay inert, dash free and inside the motion guard
# **Validates: Requirements 26.3, 26.4, 26.5**
def test_updated_assets_have_no_dash_inline_style_handler_url_or_data_uri() -> None:
    page = INDEX_HTML.read_text(encoding="utf-8")
    for text in (page, css_text(), read_asset("js/render.js"), read_asset("js/app.js")):
        assert find_dashes(text) == [] and find_external_urls(text) == [] and find_data_uris(text) == []
    assert not re.search(r"\sstyle\s*=|\son[a-z]+\s*=", page, re.IGNORECASE)
    outside, bad, count = scan_css_motion(THEME_CSS.read_text(encoding="utf-8"))
    assert outside == [] and bad == [] and count > 0
    base = css_text()[: css_text().index(MOTION_GUARD)]
    assert "animation" not in base and "transition" not in base


# ===========================================================================
# Task 15: first-time visitor guide (Properties 112 to 118)
# ===========================================================================

from html.parser import HTMLParser  # noqa: E402

MINUS_SIGN = chr(0x2212)
_VOID_TAGS = frozenset({"meta", "link", "br", "hr", "img", "input", "area", "base", "col", "source", "track", "wbr"})


class Node:
    """One element of the parsed page. Text is kept as ordered children (str or Node)."""

    def __init__(self, tag: str, attrs: dict[str, str | None], parent: "Node | None") -> None:
        self.tag = tag
        self.attrs = attrs
        self.parent = parent
        self.children: list[Node | str] = []

    @property
    def id(self) -> str | None:
        return self.attrs.get("id")

    @property
    def classes(self) -> list[str]:
        return (self.attrs.get("class") or "").split()

    def has(self, name: str) -> bool:
        return name in self.attrs

    def elements(self) -> list["Node"]:
        return [c for c in self.children if isinstance(c, Node)]

    def descendants(self) -> Iterator["Node"]:
        for child in self.children:
            if isinstance(child, Node):
                yield child
                yield from child.descendants()

    def ancestors(self) -> Iterator["Node"]:
        node = self.parent
        while node is not None:
            yield node
            node = node.parent

    def text(self) -> str:
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document", {}, None)
        self.stack = [self.root]
        self.comments: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(tag, dict(attrs), self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.stack[-1].children.append(Node(tag, dict(attrs), self.stack[-1]))

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)

    def handle_comment(self, data: str) -> None:
        self.comments.append(data)


def parse_page(html: str) -> tuple[Node, list[str]]:
    parser = _PageParser()
    parser.feed(html)
    parser.close()
    return parser.root, parser.comments


def page_dom() -> tuple[Node, list[str]]:
    return parse_page(INDEX_HTML.read_text(encoding="utf-8"))


def by_id(root: Node, element_id: str) -> Node:
    found = [n for n in root.descendants() if n.id == element_id]
    assert len(found) == 1, f"id {element_id!r} appears {len(found)} times"
    return found[0]


_FOCUSABLE_TAGS = frozenset({"button", "input", "select", "textarea", "summary"})


def is_focusable(node: Node) -> bool:
    tabindex = node.attrs.get("tabindex")
    if tabindex is not None:
        try:
            return int(tabindex) >= 0
        except ValueError:
            return False
    if node.tag == "a":
        return node.has("href")
    return node.tag in _FOCUSABLE_TAGS and not node.has("disabled")


def test_page_parser_handles_void_self_closing_and_nested_elements() -> None:
    root, comments = parse_page('<!-- c --><div id="a"><br><input id="i"><svg><path d="x"/><use href="#q"></use></svg><p>hi <b>there</b></p></div>')
    assert comments == [" c "]
    div = by_id(root, "a")
    assert [c.tag for c in div.elements()] == ["br", "input", "svg", "p"]
    assert by_id(root, "i").parent is div and div.elements()[3].text() == "hi there"
    assert [c.tag for c in div.elements()[2].elements()] == ["path", "use"]


DESIGN_MD = Path(__file__).resolve().parent.parent / ".kiro" / "specs" / "crypt-dashboard" / "design.md"


def dom_contract_text() -> str:
    """The DOM contract as kept in design.md: the block moved out of index.html and the Requirement 30 amendments."""
    design = DESIGN_MD.read_text(encoding="utf-8")
    parts = []
    for heading in ("#### DOM contract (moved from `index.html`)", "### DOM contract amendments (Requirement 30)"):
        start = design.index(heading)
        fence = design.index("```\n", start) + 4
        parts.append(design[fence : design.index("\n```", fence)])
    return "\n".join(parts)


#: Every id that task 15 added, from the DOM contract of the design.
NEW_GUIDE_IDS = (
    "brand-line", "intro-subline", "intro-recorded", "intro-actions", "try-demo", "how-strip",
    "story", "story-counter", "story-close", "story-step-heading", "story-body", "story-result",
    "story-result-text", "story-result-note", "story-text", "story-manifest", "story-parts",
    "story-files", "story-restore", "story-restore-facts", "story-restore-note", "story-replay",
    "story-replay-button", "story-replay-notice", "story-ghost-slot", "story-replay-list",
    "story-replay-done", "story-back", "story-next", "scope-toggle", "glossary", "glossary-heading",
    "glossary-list", "term-popover", "footer-source", "footer-video", "footer-install",
    "footer-install-heading", "footer-install-list",
)


# Feature: crypt-dashboard, Property 112: The guide DOM contract is present and safe by default
# **Validates: Requirements 27.5, 27.10, 27.11, 27.15, 27.21, 27.22, 27.24, 27.41, 27.49**
def test_skip_link_is_the_first_focusable_element() -> None:
    root, _ = page_dom()
    first = next(n for n in root.descendants() if is_focusable(n))
    assert first.tag == "a" and "skip-link" in first.classes and first.attrs["href"] == "#main"
    # The Try_Button and every story control come after it in document order.
    order = [n for n in root.descendants() if is_focusable(n)]
    for element_id in ("try-demo", "story-close", "story-back", "story-next", "scope-toggle"):
        assert order.index(first) < order.index(by_id(root, element_id))


# Feature: crypt-dashboard, Property 112: The guide DOM contract is present and safe by default
def test_intro_plaque_try_button_and_strip_contract() -> None:
    root, _ = page_dom()
    hero = [n for n in root.descendants() if n.tag == "div" and "hero" in n.classes]
    assert len(hero) == 1
    header = by_id(root, "site-header")
    assert header.tag == "header" and header.parent is hero[0] and "plaque" in header.classes
    assert [c.tag for c in hero[0].elements()][:2] == ["div", "header"]
    # The brand line is now the wordmark in the sky, outside the plaque (Requirement 30.9).
    assert by_id(root, "brand-line") not in list(header.descendants())
    # The h1 is the page heading, and the subline and recorded line follow in the plaque.
    h1 = [n for n in root.descendants() if n.tag == "h1"]
    assert [n.id for n in h1] == ["app-title"] and h1[0].parent is header
    ids = [c.id for c in header.elements()]
    assert ids[:5] == ["app-title", "app-intro", "intro-subline", "intro-recorded", "intro-actions"]
    assert ids[5:] == ["how-strip", "hero-plaque", "legend", None]  # the noscript has no id
    # The Try_Button is a real button, hidden until the data has a Story, with no copy in the file.
    actions = by_id(root, "intro-actions")
    button = by_id(root, "try-demo")
    assert button.tag == "button" and button.attrs.get("type") == "button" and button.has("hidden")
    assert button.parent is actions and actions.has("hidden") and button.text().strip() == ""
    strip = by_id(root, "how-strip")
    assert strip.tag == "ol" and strip.has("hidden") and strip.elements() == []
    for element_id in ("brand-line", "hero-tagline", "intro-subline", "intro-recorded"):
        node = by_id(root, element_id)
        assert node.has("hidden") and node.text().strip() == ""
    # The four hero figures stay below the strip, inside the plaque.
    assert ids.index("how-strip") < ids.index("hero-plaque")
    assert by_id(root, "hero-plaque").has("hidden") and by_id(root, "hero-figures").tag == "ul"


# Feature: crypt-dashboard, Property 112: The guide DOM contract is present and safe by default
def test_story_panel_contract() -> None:
    root, _ = page_dom()
    story = by_id(root, "story")
    assert story.tag == "section" and story.has("hidden") and story.attrs.get("role") == "region"
    assert story.attrs.get("aria-labelledby") == "story-step-heading"
    assert by_id(root, story.attrs["aria-labelledby"]) is by_id(root, "story-step-heading")
    assert story.parent is by_id(root, "list-view") and story.parent.elements()[0] is story
    heading = by_id(root, "story-step-heading")
    assert heading.tag == "h3" and heading.attrs.get("tabindex") == "-1" and heading.text().strip() == ""
    assert heading in list(story.descendants())
    for element_id in ("story-close", "story-back", "story-next", "story-replay-button"):
        node = by_id(root, element_id)
        assert node.tag == "button" and node.attrs.get("type") == "button", element_id
        assert story in node.ancestors()
    # Back, Next and Close carry their fixed words, which are control labels and not guide copy.
    assert [by_id(root, i).text().strip() for i in ("story-close", "story-back", "story-next")] == ["Close", "Back", "Next"]
    nav = by_id(root, "story-back").parent
    assert nav.tag == "nav" and "story-nav" in nav.classes and nav.attrs.get("aria-label")
    assert by_id(root, "story-next").parent is nav and story.elements()[-1] is nav
    ghost = by_id(root, "story-ghost-slot")
    assert ghost.tag == "div" and ghost.attrs.get("aria-hidden") == "true" and ghost.text().strip() == ""
    assert by_id(root, "story-replay-list").tag == "ol"
    assert by_id(root, "story-counter").text().strip() == ""
    # Every block that story.js shows one at a time starts hidden.
    for element_id in ("story-result", "story-manifest", "story-restore", "story-replay"):
        assert by_id(root, element_id).has("hidden"), element_id


# Feature: crypt-dashboard, Property 112: The guide DOM contract is present and safe by default
def test_scope_control_glossary_popover_and_footer_contract() -> None:
    root, _ = page_dom()
    count = by_id(root, "list-count")
    toggle = by_id(root, "scope-toggle")
    row = count.parent
    assert row is not None and "list-count-row" in row.classes and count.attrs.get("role") == "status"
    siblings = row.elements()
    assert siblings.index(toggle) == siblings.index(count) + 1
    assert toggle.tag == "button" and toggle.attrs.get("type") == "button" and toggle.has("hidden")
    assert toggle.text().strip() == ""

    glossary = by_id(root, "glossary")
    assert glossary.tag == "section" and glossary.attrs.get("aria-labelledby") == "glossary-heading"
    assert by_id(root, "glossary-heading").parent is glossary
    words = by_id(root, "glossary-list")
    assert words.tag == "dl" and words.parent is glossary and words.elements() == []
    assert by_id(root, "glossary-heading").text().strip() == ""
    assert glossary.has("hidden")  # shown by script once the data has the Words_List

    popover = by_id(root, "term-popover")
    body = [n for n in root.descendants() if n.tag == "body"][0]
    assert popover.tag == "div" and popover.attrs.get("aria-hidden") == "true" and popover.has("hidden")
    assert popover.parent is body and body.elements()[-1] is popover and popover.text().strip() == ""

    footer = by_id(root, "site-footer")
    assert footer.tag == "footer"
    for element_id in ("footer-source", "footer-video", "footer-install", "honest-statement"):
        assert footer in by_id(root, element_id).ancestors(), element_id
    for element_id in ("footer-source", "footer-video"):
        node = by_id(root, element_id)
        assert node.tag == "p" and node.has("hidden") and node.text().strip() == ""
        assert not [d for d in node.descendants() if d.tag == "a"], "plain text, no hyperlink"
    install = by_id(root, "footer-install")
    assert install.tag == "section" and install.has("hidden")
    assert install.attrs.get("aria-labelledby") == "footer-install-heading"
    assert by_id(root, "footer-install-heading").parent is install
    assert by_id(root, "footer-install-list").tag == "ol" and by_id(root, "footer-install-list").elements() == []
    # The honest statement stays visible and in both modes.
    assert not by_id(root, "honest-statement").has("hidden")


# Feature: crypt-dashboard, Property 112: The guide DOM contract is present and safe by default
def test_every_new_id_is_unique_and_named_by_the_dom_contract() -> None:
    # The contract left index.html (Requirement 30.24) and is kept word for word in design.md.
    root, _ = page_dom()
    contract = dom_contract_text()
    ids = [n.id for n in root.descendants() if n.id]
    assert len(ids) == len(set(ids)), "duplicate ids"
    for element_id in NEW_GUIDE_IDS:
        assert element_id in ids, element_id
        assert re.search(r"(?<![\w-])" + re.escape(element_id) + r"(?![\w-])", contract), f"{element_id} is not in the DOM contract"
    # The structure change is described too.
    assert "header#site-header" in contract and "div.hero" in contract and "Script order" in contract
    # Every id of the guide parts of the page is named, not only the ones listed above.
    guide_roots = [by_id(root, i) for i in ("story", "glossary", "footer-install", "intro-actions")]
    for part in guide_roots:
        for node in [part, *part.descendants()]:
            if node.id:
                assert re.search(r"(?<![\w-])" + re.escape(node.id) + r"(?![\w-])", contract), node.id


# Feature: crypt-dashboard, Property 112: The guide DOM contract is present and safe by default
def test_page_has_no_inline_script_style_handler_or_external_reference() -> None:
    root, _ = page_dom()
    for node in root.descendants():
        assert not any(name.startswith("on") for name in node.attrs), (node.tag, node.id)
        assert "style" not in node.attrs and node.tag != "style", (node.tag, node.id)
        if node.tag == "script":
            if node.attrs.get("type") == "application/json":
                assert node.id == "reliquary-config"
            else:
                assert node.attrs.get("src", "").startswith("static/js/") and not node.text().strip()
        for name in ("href", "src", "action", "poster", "srcset", "xlink:href"):
            value = (node.attrs.get(name) or "").strip().lower()
            assert not value.startswith(("http", "//", "data:", "javascript:")), (node.tag, name, value)
    scripts = [n.attrs["src"] for n in root.descendants() if n.tag == "script" and "src" in n.attrs]
    assert all(n.has("defer") for n in root.descendants() if n.tag == "script" and "src" in n.attrs)
    assert scripts == [f"static/js/{n}" for n in ("api.js", "data.js", "time.js", "terms.js", "render.js", "story.js", "app.js")]


# Feature: crypt-dashboard, Property 112: The guide DOM contract is present and safe by default
@pytest.mark.parametrize(
    "element_id",
    ["try-demo", "story", "intro-actions", "how-strip", "scope-toggle", "glossary", "footer-install", "term-popover", "hero-plaque"],
)
def test_guide_parts_are_hidden_by_default_so_a_missing_data_key_shows_nothing(element_id: str) -> None:
    root, _ = page_dom()
    assert by_id(root, element_id).has("hidden")


# ---------------------------------------------------------------------------
# Property 113: static terms are marked and headings carry the gloss
# ---------------------------------------------------------------------------

#: Elements whose text is not a place for a Term_Control (Requirement 27.40), and the Words_List itself.
_NO_TERM_CONTROL_TAGS = frozenset({"a", "button", "summary", "option", "label"})
#: Headings hold a gloss, never a control (Requirement 28.7).
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
#: The static sections of index.html, each of which marks a term at its first occurrence only.
_STATIC_SECTIONS = ("site-header", "detail-view", "raise-dialog", "site-footer", "list-view")
#: Elements that hold no visible page text.
_NOT_VISIBLE_TAGS = frozenset({"script", "style", "head", "title", "svg", "template"})


def glossary_terms() -> dict[str, str]:
    """Glossary term text to key, from view.py."""
    return {g.term: g.key for g in view.GLOSSARY}


def glossary_pattern() -> re.Pattern[str]:
    """Whole-word, case-sensitive match of every term, longest first."""
    terms = sorted(glossary_terms(), key=len, reverse=True)
    return re.compile(r"(?<![\w-])(" + "|".join(re.escape(t) for t in terms) + r")(?![\w-])")


def visible_text_nodes(root: Node) -> Iterator[tuple[str, Node]]:
    """(text, owning element) of every visible text node of the page."""
    for node in root.descendants():
        if node.tag in _NOT_VISIBLE_TAGS or any(a.tag in _NOT_VISIBLE_TAGS for a in node.ancestors()):
            continue
        for child in node.children:
            if isinstance(child, str) and child.strip():
                yield child, node


def term_key_of(node: Node) -> str | None:
    """The data-term or data-gloss key of the nearest element that has one, or None."""
    for element in (node, *node.ancestors()):
        for name in ("data-term", "data-gloss"):
            if name in element.attrs:
                return element.attrs[name]
    return None


def section_of(node: Node) -> str:
    for element in (node, *node.ancestors()):
        if element.id in _STATIC_SECTIONS:
            return element.id
    return ""


def unmarked_terms(root: Node) -> list[tuple[str, str]]:
    """(term, text) for each whole-word term outside a marked span, a control or the Words_List."""
    pattern = glossary_pattern()
    keys = glossary_terms()
    bad: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for text, owner in visible_text_nodes(root):
        chain = (owner, *owner.ancestors())
        if any(n.tag in _NO_TERM_CONTROL_TAGS or n.id == "glossary" for n in chain):
            continue
        for match in pattern.finditer(text):
            key = keys[match.group(1)]
            if term_key_of(owner) == key:
                if any(e.attrs.get("data-term") == key for e in chain):
                    seen.add((section_of(owner), key))
                continue
            # Requirement 28.6: only the first occurrence in a section is marked, so a later one is plain.
            if (section_of(owner), key) in seen and not any(n.tag in _HEADING_TAGS for n in chain):
                continue
            bad.append((match.group(1), text.strip()))
            seen.add((section_of(owner), key))
    return bad


def headings_missing_gloss(root: Node) -> list[str]:
    """Headings that hold a Glossary term without that term's gloss in parentheses."""
    pattern = glossary_pattern()
    glosses = {g.term: g.gloss for g in view.GLOSSARY}
    bad: list[str] = []
    for node in root.descendants():
        if node.tag not in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            continue
        text = re.sub(r"\s+", " ", node.text()).strip()
        for match in pattern.finditer(text):
            if f"({glosses[match.group(1)]})" not in text:
                bad.append(text)
    return bad


# Feature: crypt-dashboard, Property 113: Static terms are marked and headings carry the gloss
# **Validates: Requirements 27.37, 27.40, 27.42**
def test_every_data_term_of_the_page_is_a_glossary_key() -> None:
    root, _ = page_dom()
    keys = {g.key for g in view.GLOSSARY}
    marked = [n for n in root.descendants() if "data-term" in n.attrs]
    assert len(marked) >= 7, "the page marks its static terms"
    for node in [*marked, *(n for n in root.descendants() if "data-gloss" in n.attrs)]:
        name = "data-term" if "data-term" in node.attrs else "data-gloss"
        assert node.attrs[name] in keys, node.attrs
        assert node.tag == "span", "terms.js turns a span into the control"
        # Not inside a link, button, summary, option or label, where no control may be placed.
        assert not any(a.tag in _NO_TERM_CONTROL_TAGS for a in node.ancestors()), node.attrs
        # A heading holds a gloss only, and a control is never in a heading (Requirement 28.7).
        in_heading = any(a.tag in _HEADING_TAGS for a in node.ancestors())
        assert in_heading == (name == "data-gloss"), node.attrs
        # The span text is the term itself, so the control's accessible name equals the term text.
        assert node.text().strip() == next(g.term for g in view.GLOSSARY if g.key == node.attrs[name])


# Feature: crypt-dashboard, Property 113: Static terms are marked and headings carry the gloss
def test_every_whole_word_glossary_term_in_the_visible_text_is_marked() -> None:
    root, _ = page_dom()
    assert unmarked_terms(root) == []


# Feature: crypt-dashboard, Property 113: Static terms are marked and headings carry the gloss
def test_every_heading_with_a_glossary_term_carries_its_gloss_in_parentheses() -> None:
    root, _ = page_dom()
    assert headings_missing_gloss(root) == []
    headings = {n.id: re.sub(r"\s+", " ", n.text()).strip() for n in root.descendants() if n.tag in {"h1", "h2", "h3"} and n.id}
    assert headings["meta-heading"] == "Manifest (the record of one command)"
    assert headings["raise-heading"] == f"Raise ({view.METAPHOR_PAIRINGS['Raise']})"
    assert headings["detail-heading"] == f"Grave ({view.METAPHOR_PAIRINGS['Grave']})"
    assert headings["raise-dialog-title"] == f"Raise ({view.METAPHOR_PAIRINGS['Raise']})"


# Feature: crypt-dashboard, Property 113: Static terms are marked and headings carry the gloss
@PBT
@given(
    term=st.sampled_from(sorted(glossary_terms())),
    before=st.sampled_from(["", "See the ", "a ", "(", "The "]),
    after=st.sampled_from(["", " here", ".", ")", " and more"]),
    wrapped=st.booleans(),
    container=st.sampled_from(["p", "li", "div", "h2", "a", "button", "summary", "option", "label"]),
)
def test_positive_control_the_checks_flag_an_unmarked_term_and_a_missing_gloss(
    term: str, before: str, after: str, wrapped: bool, container: str
) -> None:
    key = glossary_terms()[term]
    inner = f'<span data-term="{key}">{term}</span>' if wrapped else term
    root, _ = parse_page(f"<body><{container}>{before}{inner}{after}</{container}></body>")
    expected_bad = (not wrapped) and container not in _NO_TERM_CONTROL_TAGS
    flagged = unmarked_terms(root)
    assert bool(flagged) is expected_bad
    if expected_bad:
        assert flagged[0][0] == term
    # A wrong key is flagged too.
    other = next(k for k in glossary_terms().values() if k != key)
    root, _ = parse_page(f'<body><p><span data-term="{other}">{term}</span></p></body>')
    assert [t for t, _ in unmarked_terms(root)] == [term]
    # A heading with the term and without its gloss is flagged, and with the gloss it is not.
    gloss = next(g.gloss for g in view.GLOSSARY if g.term == term)
    bare, _ = parse_page(f"<body><h3>{term}</h3></body>")
    glossed, _ = parse_page(f"<body><h3>{term} ({gloss})</h3></body>")
    assert headings_missing_gloss(bare) != [] and headings_missing_gloss(glossed) == []


# Feature: crypt-dashboard, Property 113: Static terms are marked and headings carry the gloss
def test_term_matching_is_whole_word_longest_first_and_case_sensitive() -> None:
    pattern = glossary_pattern()
    found = lambda text: [m.group(1) for m in pattern.finditer(text)]  # noqa: E731
    assert found("NOT PROTECTED and PROTECTED") == ["NOT PROTECTED", "PROTECTED"]
    assert found("NOTHING AT RISK") == ["NOTHING AT RISK"]
    assert found("Graves and graves and Grave") == ["Grave"]
    assert found("the hook, a Hook, hooks") == ["hook"]
    assert found("SHA-256 and sha256 and SHA-2560") == ["SHA-256"]
    assert found("Manifestation") == [] and found("replace_committed_used") == []


# ---------------------------------------------------------------------------
# Property 114: guide copy lives only in view.py, and the story script is offline and write free
# ---------------------------------------------------------------------------

import html as _html  # noqa: E402

_REGEX_PRECEDERS = frozenset("(,=:[!&|?{};+-*%<>~^")
_REGEX_KEYWORDS = frozenset({"return", "typeof", "case", "in", "of", "delete", "void", "throw", "new"})
_NUMBER = re.compile(r"0[xX][0-9a-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?|\.\d+")


def js_tokens(src: str) -> list[tuple[str, str]]:
    """A small JavaScript tokenizer: (kind, text) with kind string, regex, number, ident or punct.

    Comments are dropped. String and template bodies are returned without their quotes. Enough
    for the crypt scripts: no JSX, no ASI tricks, and `${}` inside a template stays in the body.
    """
    tokens: list[tuple[str, str]] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
        elif src.startswith("//", i):
            end = src.find("\n", i)
            i = n if end < 0 else end
        elif src.startswith("/*", i):
            end = src.find("*/", i + 2)
            i = n if end < 0 else end + 2
        elif c in "\"'`":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            tokens.append(("string", src[i + 1 : j]))
            i = j + 1
        elif c == "/" and _regex_allowed(tokens):
            j, in_class = i + 1, False
            while j < n and (in_class or src[j] != "/"):
                if src[j] == "\\":
                    j += 1
                elif src[j] == "[":
                    in_class = True
                elif src[j] == "]":
                    in_class = False
                j += 1
            k = j + 1
            while k < n and src[k].isalpha():
                k += 1
            tokens.append(("regex", src[i + 1 : j]))
            i = k
        elif c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            match = _NUMBER.match(src, i)
            assert match is not None
            tokens.append(("number", match.group(0)))
            i = match.end()
        elif c.isalpha() or c in "_$":
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] in "_$"):
                j += 1
            tokens.append(("ident", src[i:j]))
            i = j
        else:
            tokens.append(("punct", c))
            i += 1
    return tokens


def _regex_allowed(tokens: list[tuple[str, str]]) -> bool:
    if not tokens:
        return True
    kind, text = tokens[-1]
    if kind == "punct":
        return text in _REGEX_PRECEDERS
    return kind == "ident" and text in _REGEX_KEYWORDS


def js_strings(src: str) -> list[str]:
    return [text for kind, text in js_tokens(src) if kind == "string"]


_TIMING_CONSTANT = re.compile(r"^[A-Z][A-Z0-9_]*_(?:MS|PX)$")


def stray_numbers(src: str) -> list[str]:
    """Numeric literals other than 0 and 1 that are not the value of a `NAME_MS` or `NAME_PX` constant."""
    tokens = js_tokens(src)
    bad = []
    for index, (kind, text) in enumerate(tokens):
        if kind != "number" or text in ("0", "1"):
            continue
        named = (
            index >= 2
            and tokens[index - 1] == ("punct", "=")
            and tokens[index - 2][0] == "ident"
            and bool(_TIMING_CONSTANT.match(tokens[index - 2][1]))
        )
        if not named:
            bad.append(text)
    return bad


_PROSE = re.compile(r"(?<![\w.#:(,-])[A-Za-z]{2,}\s+[A-Za-z]{2,}(?![\w.#:),-])")


def prose_strings(src: str) -> list[str]:
    """String literals that read as an English phrase: two plain words in a row. "use strict" is a directive."""
    return [s for s in js_strings(src) if s != "use strict" and _PROSE.search(s)]


def test_js_tokenizer_handles_strings_comments_regexes_and_numbers() -> None:
    src = 'var A_MS = 10; // "hidden 9"\n/* "also 8" */ var s = \'a "b" c1\'; var r = /["\']\\d+/g; var d = 6 / 3; var t = `x${1}y`;'
    tokens = js_tokens(src)
    assert [t for k, t in tokens if k == "string"] == ['a "b" c1', "x${1}y"]
    assert [t for k, t in tokens if k == "regex"] == ["[\"']\\d+"]
    # The number inside the template body is part of the string, so it is not a number token.
    assert [t for k, t in tokens if k == "number"] == ["10", "6", "3"]
    assert stray_numbers("var X_MS = 10; var Y_PX = 6; var z = 3; a[0] = 1;") == ["3"]
    assert stray_numbers("var CLOSED = -1; var T_MS = 2500;") == []
    assert prose_strings('var a = "Show all of them"; var b = "Step "; var c = "a, button, summary"; var d = "use strict"; var e = "li.grave x";') == ["Show all of them"]


FORBIDDEN_RUNTIME_NAMES = (
    "fetch", "XMLHttpRequest", "sendBeacon", "WebSocket", "localStorage", "sessionStorage",
    "indexedDB", "document.cookie", "Reliquary.api",
)


def exempt_guide_strings() -> set[str]:
    """Strings that are allowed in the page because an earlier requirement fixes them there.

    The honest statement (Requirement 16.1), the Status labels, the badge and comparison texts and the
    scope note belong to the pre-guide page. Glossary terms and glosses are the static terms and heading
    glosses of Requirements 27.37 and 27.42. The definitions are not exempt.
    """
    exempt = {view.HONEST_STATEMENT, view.VERIFICATION_SCOPE_NOTE, view.EXPORT_BANNER_TEXT}
    exempt |= {view.status_view(s)["label"] for s in manifest_mod.Status}
    exempt |= {view.HEAD_LABEL_IDENTICAL, view.HEAD_LABEL_DIFFERS, view.HEAD_LABEL_NOT_COMPARED, view.HEAD_LABEL_NOT_GIT_RESET}
    exempt |= {view.verified_badge(v).text for v in (True, False, None)}
    exempt |= {g.term for g in view.GLOSSARY} | {g.gloss for g in view.GLOSSARY}
    return exempt


def sample_guide_detail() -> dict:
    """A synthetic qualifying detail, so a Story exists to take its constant copy from."""
    return {
        "event_id": "ev1",
        "created_at": "2026-01-01T00:00:00Z",
        "command": "git reset --hard",
        "pattern_ids": ["git_reset_hard"],
        "status": {"value": "PROTECTED", "label": "PROTECTED"},
        "candidate_count": 2,
        "captured_count": 2,
        "skipped_count": 0,
        "captured_files": [{"path": "p/a.txt", "size": 9, "digest": "ab" * 32}, {"path": "p/b.txt", "size": 1, "digest": "cd" * 32}],
        "restore_records": [
            {
                "restore_id": "rs1",
                "created_at": "2026-01-01T00:00:05Z",
                "overwrite": False,
                "replace_committed": True,
                "entries": [{"path": p, "outcome": "restored_verified", "verified": True} for p in ("p/a.txt", "p/b.txt")],
            }
        ],
    }


def guide_constants() -> list[str]:
    """Every constant sentence or phrase of the Guide_Data, longer than 12 characters, minus the exempt ones."""
    guide = view.guide_data([sample_guide_detail()])
    assert guide["story"] is not None
    recorded = {"git reset --hard", "p/a.txt", "p/b.txt", "ab" * 32, "cd" * 32, "ev1", "rs1"}
    # The Glossary definitions are Guide_Data constants too. Only the exempt terms and glosses are removed.
    found = {s for s in string_leaves(guide) if len(s) > 12 and " " in s}
    runs = {view.plain(r) for r in _all_run_lists(guide)}
    found |= {s for s in runs if len(s) > 12 and " " in s}
    return sorted(found - exempt_guide_strings() - recorded)


def _all_run_lists(node: Any) -> Iterator[list[dict]]:
    if isinstance(node, list):
        if node and all(isinstance(i, dict) and isinstance(i.get("t"), str) for i in node):
            yield node
        else:
            for item in node:
                yield from _all_run_lists(item)
    elif isinstance(node, dict):
        for value in node.values():
            yield from _all_run_lists(value)


def html_copy_text() -> str:
    """index.html without its comment block and its page title, with entities decoded."""
    page = re.sub(r"<!--.*?-->", "", INDEX_HTML.read_text(encoding="utf-8"), flags=re.DOTALL)
    page = re.sub(r"<title>.*?</title>", "", page, flags=re.DOTALL)
    return _html.unescape(page)


def css_copy_text() -> str:
    return _strip_css_comments(THEME_CSS.read_text(encoding="utf-8"))


def js_copy_text(path: Path) -> str:
    """The string literals of one script, one per line. Comments hold no copy that is shown."""
    return "\n".join(js_strings(path.read_text(encoding="utf-8")))


def files_holding(constants: list[str]) -> list[tuple[str, str]]:
    texts = {"index.html": html_copy_text(), "css/theme.css": css_copy_text()}
    for path in sorted((STATIC_ROOT / "js").glob("*.js")):
        texts[f"js/{path.name}"] = js_copy_text(path)
    return [(name, c) for c in constants for name, text in texts.items() if c in text]


# Feature: crypt-dashboard, Property 114: Guide copy lives only in `view.py`, and the story script is offline and write free
# **Validates: Requirements 27.3, 27.33, 27.51**
def test_no_guide_constant_longer_than_12_characters_is_written_in_the_page_scripts_or_css() -> None:
    constants = guide_constants()
    assert len(constants) >= 40, "the check covers the intro, strip, Story, Glossary definitions and footer"
    assert any("This replays the real recorded result" in c for c in constants)
    assert any(g.definition in constants for g in view.GLOSSARY)
    assert files_holding(constants) == []


# Feature: crypt-dashboard, Property 114: Guide copy lives only in `view.py`, and the story script is offline and write free
def test_scanner_finds_a_constant_planted_in_each_kind_of_file() -> None:
    constants = guide_constants()
    planted = constants[0]
    assert planted in html_copy_text() + "\n" + planted
    assert [c for c in [planted] if c in _html.unescape(f"<p>{_html.escape(planted)}</p>")] == [planted]
    assert [c for c in [planted] if c in "\n".join(js_strings(f'var a = "{planted}";'))] == [planted]
    assert [c for c in [planted] if c in "\n".join(js_strings(f'/* "{planted}" */ var a = 1;'))] == []
    assert [c for c in [planted] if c in _strip_css_comments(f'a::after {{ content: "{planted}"; }}')] == [planted]
    assert [c for c in [planted] if c in _strip_css_comments(f"/* {planted} */ a {{ color: red; }}")] == []


# Feature: crypt-dashboard, Property 114: Guide copy lives only in `view.py`, and the story script is offline and write free
@pytest.mark.parametrize("name", ["story.js", "terms.js"])
def test_story_and_terms_scripts_have_no_network_storage_or_cookie_access(name: str) -> None:
    source = (STATIC_ROOT / "js" / name).read_text(encoding="utf-8")
    for word in FORBIDDEN_RUNTIME_NAMES:
        assert word not in source, (name, word)
    # The scan reads the raw text, so a name written in a comment would fail it too.
    assert all(word in f"/* {word} */" for word in FORBIDDEN_RUNTIME_NAMES)


# Feature: crypt-dashboard, Property 114: Guide copy lives only in `view.py`, and the story script is offline and write free
@pytest.mark.parametrize("name", ["story.js", "terms.js"])
def test_story_and_terms_scripts_have_no_digit_in_a_string_and_only_named_numeric_constants(name: str) -> None:
    source = (STATIC_ROOT / "js" / name).read_text(encoding="utf-8")
    literals = js_strings(source)
    assert len(literals) >= 20
    assert [s for s in literals if re.search(r"\d", s)] == []
    assert stray_numbers(source) == []
    # The named constants are there and are the only numbers above 1.
    numbers = [t for k, t in js_tokens(source) if k == "number"]
    assert any(n not in ("0", "1") for n in numbers)


# Feature: crypt-dashboard, Property 114: Guide copy lives only in `view.py`, and the story script is offline and write free
def test_story_script_holds_the_words_step_and_of_and_no_other_sentence() -> None:
    source = (STATIC_ROOT / "js" / "story.js").read_text(encoding="utf-8")
    literals = js_strings(source)
    assert "Step " in literals and " of " in literals
    assert prose_strings(source) == []
    # Words that start with a capital letter in any string literal: only the counter word.
    capitalised = {w for s in literals for w in re.findall(r"(?<![\w.#-])[A-Z][a-z]+", s)}
    assert capitalised == {"Step"}
    terms = (STATIC_ROOT / "js" / "terms.js").read_text(encoding="utf-8")
    assert prose_strings(terms) == []
    # The one capitalised word of terms.js is the key name "Escape", not a sentence.
    assert {w for s in js_strings(terms) for w in re.findall(r"(?<![\w.#-])[A-Z][a-z]+", s)} == {"Escape"}


# Feature: crypt-dashboard, Property 114: Guide copy lives only in `view.py`, and the story script is offline and write free
@PBT
@given(
    words=st.lists(st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=8), min_size=2, max_size=5),
    digit=st.sampled_from(list("0123456789")),
    name=st.sampled_from(["fetch", "localStorage", "document.cookie", "sendBeacon", "Reliquary.api"]),
)
def test_positive_control_the_script_checks_flag_prose_digits_numbers_and_network_names(words: list[str], digit: str, name: str) -> None:
    sentence = " ".join(words)
    assert prose_strings(f'var a = "{sentence}";') == [sentence]
    assert prose_strings(f'var a = "{words[0]}";') == []
    assert [s for s in js_strings(f'var a = "n{digit}";') if re.search(r"\d", s)] == [f"n{digit}"]
    assert stray_numbers(f"var a = 2{digit};") == [f"2{digit}"] and stray_numbers(f"var A_MS = 2{digit};") == []
    # The forbidden-name scan is a plain substring test over the raw source.
    assert name in f"x = {name}(1);" and name not in "x = 1;"


# ---------------------------------------------------------------------------
# Property 115: the term, story and scope state machines are implemented as specified
#
# Token presence only. What the code does when it runs is covered by the manual review of task 15.31
# and is not claimed as tested here.
# ---------------------------------------------------------------------------


def listener_calls(src: str) -> list[tuple[str, bool]]:
    """(event name, capture) of every addEventListener("name", ..., [true]) call, from the token stream."""
    tokens = js_tokens(src)
    found: list[tuple[str, bool]] = []
    for i, (kind, text) in enumerate(tokens):
        if not (kind == "ident" and text == "addEventListener"):
            continue
        if i + 2 >= len(tokens) or tokens[i + 1] != ("punct", "(") or tokens[i + 2][0] != "string":
            continue
        depth, j = 1, i + 2
        while j + 1 < len(tokens) and depth > 0:
            j += 1
            if tokens[j] == ("punct", "("):
                depth += 1
            elif tokens[j] == ("punct", ")"):
                depth -= 1
        capture = tokens[j - 1] == ("ident", "true") and tokens[j - 2] == ("punct", ",")
        found.append((tokens[i + 2][1], capture))
    return found


def code_of(name: str) -> str:
    """The script with comments removed, whitespace squashed to single spaces."""
    return squash(strip_js_comments((STATIC_ROOT / "js" / name).read_text(encoding="utf-8")))


def function_body(name: str, function: str) -> str:
    return squash(js_functions((STATIC_ROOT / "js" / name).read_text(encoding="utf-8"))[function])


def test_listener_scanner_reads_event_names_and_the_capture_flag() -> None:
    src = 'a.addEventListener("click", f); document.addEventListener("keydown", function (e) { g(); }, true); w.addEventListener("scroll", p, true);'
    assert listener_calls(src) == [("click", False), ("keydown", True), ("scroll", True)]
    assert listener_calls('x.addEventListener("keydown", function () { return [1, true]; });') == [("keydown", False)]


# Feature: crypt-dashboard, Property 115: The term, story and scope state machines are implemented as specified
# **Validates: Requirements 27.10, 27.21, 27.22, 27.23, 27.24, 27.25, 27.34, 27.38, 27.40, 27.43, 27.44, 27.45, 27.48**
def test_terms_js_has_a_listener_for_every_open_and_close_transition() -> None:
    src = (STATIC_ROOT / "js" / "terms.js").read_text(encoding="utf-8")
    calls = listener_calls(src)
    for event in ("pointerenter", "pointerleave", "focus", "blur", "click"):
        assert (event, False) in calls, event
    # Escape closes the popover first, so an enclosing dialog stays open: capture phase.
    assert ("keydown", True) in calls and ("keydown", False) not in calls
    assert ("pointerdown", True) in calls, "a click outside closes it"
    escape = function_body("terms.js", "wirePage")
    assert '"Escape"' in escape and "stopPropagation()" in escape and "preventDefault()" in escape
    # Hover and focus open it, leaving closes it unless it is pinned or the pointer is over it.
    controls = function_body("terms.js", "control")
    assert "openPopover(button, false)" in controls and "openPopover(button, true)" in controls
    assert "overControl" in controls and "scheduleLeave()" in controls
    page = function_body("terms.js", "wirePage")
    assert "overPopover = true" in page and "overPopover = false" in page


# Feature: crypt-dashboard, Property 115: The term, story and scope state machines are implemented as specified
def test_terms_js_sets_aria_state_and_places_the_popover_inside_a_dialog() -> None:
    code = code_of("terms.js")
    assert 'setAttribute("aria-expanded", "true")' in code and 'setAttribute("aria-expanded", "false")' in code
    assert 'setAttribute("aria-describedby", "gloss-def-" + key)' in code
    assert 'byId("gloss-def-" + key)' in code
    assert 'button.type = "button"' in code and 'button.className = "term-btn"' in code
    # The popover moves into the nearest dialog, so it shows above the backdrop.
    opened = function_body("terms.js", "openPopover")
    assert 'control.closest("dialog")' in opened and "host.appendChild(pop)" in opened
    assert "pop.hidden = false" in opened and "pop.hidden = true" in function_body("terms.js", "closePopover")
    # A dialog that closes takes its popover with it.
    assert 'document.addEventListener("close", closePopover, true)' in code


# Feature: crypt-dashboard, Property 115: The term, story and scope state machines are implemented as specified
def test_terms_js_never_places_a_control_inside_a_link_button_summary_option_label_or_heading() -> None:
    code = code_of("terms.js")
    assert 'var FORBIDDEN = "a, button, summary, option, label";' in code
    assert "span.closest(FORBIDDEN)" in function_body("terms.js", "upgrade")
    assert "element.closest(FORBIDDEN)" in function_body("terms.js", "wrapWord")
    # Requirement 28.7: a heading takes a gloss and no control, tested without a digit in a string.
    assert "n instanceof global.HTMLHeadingElement" in function_body("terms.js", "inHeading")
    assert "inHeading(span)" in function_body("terms.js", "upgrade") and "inHeading(element)" in function_body("terms.js", "wrapWord")
    # Both entry points that make a control check the container first.
    assert function_body("terms.js", "upgrade").index("closest(FORBIDDEN)") < function_body("terms.js", "upgrade").index("control(key")
    assert function_body("terms.js", "wrapWord").index("closest(FORBIDDEN)") < function_body("terms.js", "wrapWord").index("control(key")


# Feature: crypt-dashboard, Property 115: The term, story and scope state machines are implemented as specified
def test_story_js_names_every_transition_and_wires_each_control_once() -> None:
    src = (STATIC_ROOT / "js" / "story.js").read_text(encoding="utf-8")
    functions = js_functions(src)
    for transition in ("start", "next", "back", "close", "finish", "replay"):
        assert transition in functions, transition
    init = function_body("story.js", "init")
    for control, handler in (
        ("try-demo", "start"), ("story-next", "next"), ("story-back", "back"),
        ("story-close", "close"), ("story-finish", "finish"), ("story-replay-button", "replay"),
    ):
        assert f'byId("{control}").addEventListener("click", {handler});' in init, control
    # Nothing is wired for a missing or malformed Story.
    assert init.index("if (data === null) return;") < init.index('addEventListener("click"')
    assert "R.story = { init: init, open: start, close: close, finish: finish, go: go };" in code_of("story.js")
    # Closed is a state of its own, and Next and Back never leave the range of steps.
    assert "var CLOSED = -1;" in code_of("story.js")
    assert "index < all.length - 1" in function_body("story.js", "next") and "index > 0" in function_body("story.js", "back")


# Feature: crypt-dashboard, Property 115: The term, story and scope state machines are implemented as specified
def test_story_js_hides_back_and_swaps_next_for_finish_by_index_and_moves_focus_after_each_render() -> None:
    render = function_body("story.js", "render")
    nav = function_body("story.js", "renderNav")
    assert "renderNav(all.length);" in render
    assert 'byId("story-back").hidden = index === 0;' in nav
    assert "var last = index === count - 1;" in nav and 'byId("story-next").hidden = useFinish;' in nav
    assert "finish.hidden = !useFinish;" in nav and "var useFinish = last && isText(data.finish_label);" in nav
    # Without a Finish label the last Next stays, disabled, so the old behavior is the fallback.
    assert 'byId("story-next").disabled = last;' in nav
    # The focus goes to the Step_Heading, after the body and the buttons are in place.
    assert 'var heading = byId("story-step-heading");' in render
    assert render.index("heading.focus(") > render.index("renderNav(all.length)") > render.index("runsInto(heading")
    assert "heading.focus({ preventScroll: true });" in render
    # Every path to a shown step goes through render.
    assert "render();" in function_body("story.js", "go")
    # Close returns the focus to the Try_Button and removes the highlight.
    closing = function_body("story.js", "close")
    shutting = function_body("story.js", "shut")
    assert "shut();" in closing and 'byId("try-demo")' in closing and "button.focus()" in closing
    assert "clearHighlight()" in shutting and 'byId("story").hidden = true;' in shutting
    # Finish closes the same way and moves the focus to the Words list heading (Requirement 28.19).
    finishing = function_body("story.js", "finish")
    assert "shut();" in finishing and 'byId("glossary-heading")' in finishing and "heading.focus(" in finishing


# Feature: crypt-dashboard, Property 115: The term, story and scope state machines are implemented as specified
def test_story_js_builds_the_live_text_and_reads_the_motion_query_before_any_timer() -> None:
    render = function_body("story.js", "render")
    assert 'byId("story-counter").textContent = "Step " + (index + 1) + " of " + all.length;' in render
    assert 'announce("Step " + (index + 1) + " of " + all.length + ": " + plain(step.heading));' in render
    code = code_of("story.js")
    assert 'global.matchMedia("(prefers-reduced-motion: reduce)").matches' in function_body("story.js", "reducedMotion")
    replay = function_body("story.js", "replay")
    assert "var reduce = reducedMotion();" in replay
    assert replay.index("reducedMotion()") < replay.index("later(") and "setTimeout" not in replay
    assert replay.index("if (reduce) {") < replay.index("later(")
    # Under reduced motion every row is added at once and the ghost stays (static).
    assert "finishReplay(true);" in replay and "finishReplay(false);" in replay
    # Every scrollIntoView call passes a behavior that comes from the query.
    calls = re.findall(r"scrollIntoView\(([^;]*)\);", code)
    assert len(calls) == 4 and all("behavior: scrollBehavior()" in c for c in calls), calls
    assert 'reducedMotion() ? "auto" : "smooth"' in function_body("story.js", "scrollBehavior")
    # Timers are collected, so close and a new step cancel them.
    assert "cancelTimers();" in function_body("story.js", "shut") and "cancelTimers();" in function_body("story.js", "render")


# Feature: crypt-dashboard, Property 115: The term, story and scope state machines are implemented as specified
def test_app_js_scope_filter_toggle_and_story_init_rules() -> None:
    app = code_of("app.js")
    # A non-empty Status choice leaves the story scope.
    change = app[app.index('byId("status-filter").addEventListener("change"') :]
    assert 'if (state.filter !== "") state.scope = "all";' in change[:400]
    # The toggle switches the scope, clears the filter and reloads.
    toggle = app[app.index('byId("scope-toggle").addEventListener("click"') :][:400]
    assert 'state.scope = state.scope === "story" ? "all" : "story";' in toggle
    assert 'state.filter = "";' in toggle and "loadList();" in toggle
    # The toggle is hidden outside Export_Mode, and for a Story without scope texts.
    update = function_body("app.js", "updateScopeToggle")
    assert 'state.mode === "export"' in update and "button.hidden = !usable;" in update
    # The default scope is the Story only when the data has one, and Live_Mode keeps "all".
    guide = function_body("app.js", "startGuide")
    assert 'if (state.mode !== "export") return;' in guide
    assert guide.index('state.mode !== "export"') < guide.index("R.story.init(state.story)")
    assert 'state.scope = state.scopeData !== null ? "story" : "all";' in guide
    assert app.count("R.story.init(") == 1 and "scope: \"all\"" in app
    # The count text of the story scope and of each Status come from the data, by key.
    counting = function_body("app.js", "scopeCountText")
    assert 'state.mode !== "export"' in counting
    assert 'state.scope === "story" ? "story" : state.filter === "" ? "all" : state.filter' in counting
    # A Story Grave missing from the list never leaves an empty list under a Story count.
    assert 'state.scope = "all";' in app[app.index("shown.length === 0") - 120 : app.index("shown.length === 0") + 200]


# Feature: crypt-dashboard, Property 115: The term, story and scope state machines are implemented as specified
@PBT
@given(
    event=st.sampled_from(["click", "keydown", "focus", "blur", "pointerenter", "pointerleave", "pointerdown", "scroll"]),
    capture=st.booleans(),
    handler=st.sampled_from(["f", "function () { go(); }", "function (e) { if (e.key) { h(); } }"]),
)
def test_positive_control_the_listener_scanner_sees_each_event_and_its_capture_flag(event: str, capture: bool, handler: str) -> None:
    flag = ", true" if capture else ""
    assert listener_calls(f'node.addEventListener("{event}", {handler}{flag});') == [(event, capture)]
    # Presence checks on the real files fail when a token is removed.
    src = (STATIC_ROOT / "js" / "terms.js").read_text(encoding="utf-8")
    assert ("keydown", True) in listener_calls(src)
    assert ("keydown", True) not in listener_calls(src.replace('"keydown"', '"keyup"'))


# ---------------------------------------------------------------------------
# Property 116: new CSS respects motion, target size and reflow
# ---------------------------------------------------------------------------


class CssRule:
    """One rule with its enclosing at-rules, its selector list and its declarations."""

    def __init__(self, stack: tuple[str, ...], selectors: list[str], decls: dict[str, str]) -> None:
        self.stack = stack
        self.selectors = selectors
        self.decls = decls


def parse_css(css: str) -> list[CssRule]:
    """Brace-matching CSS parser. A block that holds only declarations is a rule, any other block is an at-rule."""
    css = _strip_css_comments(css)
    rules: list[CssRule] = []

    def block_end(start: int) -> int:
        depth = 0
        for i in range(start, len(css)):
            if css[i] == "{":
                depth += 1
            elif css[i] == "}":
                depth -= 1
                if depth == 0:
                    return i
        raise AssertionError("unbalanced braces in CSS")

    def walk(text: str, stack: tuple[str, ...]) -> None:
        i = 0
        while i < len(text):
            open_at = text.find("{", i)
            if open_at < 0:
                break
            prelude = squash(text[i:open_at])
            depth, j = 0, open_at
            while j < len(text):
                if text[j] == "{":
                    depth += 1
                elif text[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            assert depth == 0, "unbalanced braces in CSS"
            body = text[open_at + 1 : j]
            if "{" in body:
                walk(body, stack + (prelude,))
            else:
                decls: dict[str, str] = {}
                for part in body.split(";"):
                    if ":" in part:
                        name, value = part.split(":", 1)
                        decls[squash(name).lower()] = squash(value)
                rules.append(CssRule(stack + ((prelude,) if prelude.startswith("@") else ()), [squash(s) for s in prelude.split(",")] if not prelude.startswith("@") else [], decls))
            i = j + 1

    walk(css, ())
    return rules


def css_length_px(value: str) -> float | None:
    """A length in CSS pixels for px, rem and em values, or None for anything else."""
    match = re.fullmatch(r"(-?[0-9]*\.?[0-9]+)(px|rem|em)", value.strip())
    if match is None:
        return None
    return float(match.group(1)) * (1 if match.group(2) == "px" else 16)


def declarations_for(rules: list[CssRule], *selectors: str) -> list[CssRule]:
    return [r for r in rules if any(s in r.selectors for s in selectors)]


MOTION_PROPS = re.compile(r"^(?:animation(?:-[a-z-]+)?|transition(?:-[a-z-]+)?|scroll-behavior)$")


def unguarded_motion(rules: list[CssRule]) -> list[str]:
    """Rules with animation, transition, scroll-behavior or @keyframes outside the no-preference block."""
    bad = []
    for rule in rules:
        guarded = any(s.lower() == MOTION_GUARD for s in rule.stack)
        keyframes = any(re.match(r"@(?:-[a-z]+-)?keyframes\b", s) for s in rule.stack)
        if keyframes and not guarded:
            bad.append("keyframes: " + " | ".join(rule.stack))
        for prop in rule.decls:
            if MOTION_PROPS.match(prop) and not guarded:
                bad.append(f"{', '.join(rule.selectors)}: {prop}")
    return bad


def test_css_parser_reads_nested_blocks_selector_lists_and_lengths() -> None:
    rules = parse_css("a, b { color: red; min-width: 2.75rem } @media (max-width: 40rem) { .x { grid-template-columns: minmax(0, 1fr); } } @keyframes k { from { opacity: 0 } }")
    assert [r.selectors for r in rules] == [["a", "b"], [".x"], ["from"]]
    assert rules[1].stack == ("@media (max-width: 40rem)",) and rules[1].decls == {"grid-template-columns": "minmax(0, 1fr)"}
    assert rules[2].stack == ("@keyframes k",)
    assert css_length_px("44px") == 44 and css_length_px("2.75rem") == 44 and css_length_px("100%") is None


# Feature: crypt-dashboard, Property 116: New CSS respects motion, target size and reflow
# **Validates: Requirements 27.14, 27.34, 27.47, 27.48, 27.54**
def test_every_animation_transition_keyframes_and_scroll_behavior_is_inside_the_no_preference_block() -> None:
    rules = parse_css(THEME_CSS.read_text(encoding="utf-8"))
    assert unguarded_motion(rules) == []
    guarded = [r for r in rules if any(s.lower() == MOTION_GUARD for s in r.stack)]
    # The guide adds motion for the ghost of the replay, the popover and the term underline, all guarded.
    guarded_selectors = {s for r in guarded for s in r.selectors}
    assert {".story-ghost-slot .ghost", ".term-popover", ".term-btn"} <= guarded_selectors
    assert any(any(s.startswith("@keyframes") for s in r.stack) for r in guarded)
    assert not any(prop == "scroll-behavior" for r in rules for prop in r.decls) or all(
        any(s.lower() == MOTION_GUARD for s in r.stack) for r in rules if "scroll-behavior" in r.decls
    )
    # The existing structural scan agrees.
    outside, bad, count = scan_css_motion(THEME_CSS.read_text(encoding="utf-8"))
    assert outside == [] and bad == [] and count > 0


# Feature: crypt-dashboard, Property 116: New CSS respects motion, target size and reflow
def test_new_controls_are_at_least_44_px_in_both_directions_at_every_width() -> None:
    rules = parse_css(THEME_CSS.read_text(encoding="utf-8"))
    controls = {
        "#try-demo": ("#try-demo",),
        "story buttons": (".story .btn",),
        "#scope-toggle": ("#scope-toggle",),
        ".term-btn hit area": (".term-btn::after",),
    }
    for name, selectors in controls.items():
        found = declarations_for(rules, *selectors)
        assert found, name
        heights = [css_length_px(r.decls["min-height"]) for r in found if "min-height" in r.decls]
        widths = [css_length_px(r.decls["min-width"]) for r in found if "min-width" in r.decls]
        assert heights and widths, f"{name} declares min-height and min-width"
        # Every declaration of a minimum, in any media query, keeps at least 44 px.
        assert all(h is not None and h >= 44 for h in heights), (name, heights)
        assert all(w is not None and w >= 44 for w in widths), (name, widths)
    # The hit area belongs to the button: a positioned pseudo-element centered on it.
    base = {k: v for r in declarations_for(rules, ".term-btn") for k, v in r.decls.items()}
    after = {k: v for r in declarations_for(rules, ".term-btn::after") for k, v in r.decls.items()}
    assert base["position"] == "relative" and after["position"] == "absolute" and after["content"] == '""'
    # The Story buttons are .btn elements inside .story: the page really has them there.
    page = html_without_comments()
    for element_id in ("story-close", "story-back", "story-next", "story-replay-button"):
        assert re.search(rf'<button id="{element_id}"[^>]*class="btn', page), element_id


# Feature: crypt-dashboard, Property 116: New CSS respects motion, target size and reflow
def test_the_strip_is_one_column_at_or_below_40rem_and_three_columns_above() -> None:
    rules = parse_css(THEME_CSS.read_text(encoding="utf-8"))
    base = [r for r in declarations_for(rules, ".how-strip") if not r.stack]
    assert base and base[0].decls["display"] == "grid" and base[0].decls["grid-template-columns"].startswith("repeat(3,")
    narrow = []
    for rule in declarations_for(rules, ".how-strip"):
        for at in rule.stack:
            match = re.fullmatch(r"@media \(max-width: ([0-9.]+)rem\)", at)
            if match and float(match.group(1)) >= 40:
                narrow.append(rule)
    assert narrow, "a max-width media query of at least 40rem makes the strip one column"
    assert all(r.decls["grid-template-columns"] in ("minmax(0, 1fr)", "1fr") for r in narrow)
    # The same query stacks the other new rows: figures, story nav and scope row.
    stacked = {s for r in narrow_media(rules) for s in r.selectors}
    assert {".list-count-row", ".words-list", "#try-demo", "#scope-toggle"} <= stacked
    assert ".story-nav" not in stacked, "the story nav keeps its row; the 600px query handles it (Requirement 28.20)"


# Feature: crypt-dashboard, Property 125: Story navigation follows the step and the viewport
# Validates: Requirements 28.17, 28.18, 28.19, 28.20
def test_the_story_nav_is_one_row_of_two_halves_at_or_below_600px() -> None:
    rules = parse_css(THEME_CSS.read_text(encoding="utf-8"))
    narrow = [
        r
        for r in declarations_for(rules, ".story-nav .btn")
        if any(re.fullmatch(r"@media \(max-width: 600px\)", at) for at in r.stack)
    ]
    assert narrow, "a max-width 600px query styles the story buttons"
    decls = narrow[0].decls
    assert decls["flex"].startswith("0 0 calc(50%") and decls["width"].startswith("calc(50%")
    assert int(re.sub(r"\D", "", decls["min-height"])) >= 44
    row = [
        r
        for r in declarations_for(rules, ".story-nav")
        if any(re.fullmatch(r"@media \(max-width: 600px\)", at) for at in r.stack)
    ]
    assert row and row[0].decls["flex-wrap"] == "nowrap" and row[0].decls["justify-content"] == "flex-end"
    # Next (or Finish) comes after Back in the document, so with flex-end it sits on the right.
    html = html_without_comments()
    nav = html[html.index('class="story-nav"') : html.index("</nav>", html.index('class="story-nav"'))]
    assert nav.index('id="story-back"') < nav.index('id="story-next"') < nav.index('id="story-finish"')


# Feature: crypt-dashboard, Property 125: Story navigation follows the step and the viewport
# Validates: Requirements 28.17
def test_a_highlight_step_scrolls_the_stone_nearest_and_never_by_a_visibility_guess() -> None:
    body = function_body("story.js", "applyHighlight")
    assert 'if (bringIntoView) stone.scrollIntoView({ block: "nearest", behavior: scrollBehavior() });' in body
    assert "outsideViewport" not in code_of("story.js")
    assert "applyHighlight(true)" in function_body("story.js", "render")
    assert "focus(" not in body, "the highlight never moves keyboard focus"


def narrow_media(rules: list[CssRule]) -> list[CssRule]:
    found = []
    for rule in rules:
        for at in rule.stack:
            match = re.fullmatch(r"@media \(max-width: ([0-9.]+)rem\)", at)
            if match and float(match.group(1)) >= 40:
                found.append(rule)
    return found


# Feature: crypt-dashboard, Property 116: New CSS respects motion, target size and reflow
def test_new_text_containers_can_shrink_and_wrap_and_the_ghost_slot_is_fixed() -> None:
    rules = parse_css(THEME_CSS.read_text(encoding="utf-8"))

    def merged(*selectors: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for rule in declarations_for(rules, *selectors):
            if not any(s.startswith("@media") for s in rule.stack):
                out.update(rule.decls)
        return out

    # overflow-wrap is inherited, so a rule on `.story > *` or `.story-body > *` covers what sits below it.
    story_children = merged(".story > *", ".story-body > *")
    assert story_children.get("min-width") == "0" and story_children.get("overflow-wrap") == "anywhere"
    containers = {
        ".how-step": (".how-step",),
        ".story-card": (".story-card", ".story-body > *"),
        ".story-block": (".story-block", ".story-body > *"),
        ".story-part": (".story-part",),
        ".story-fact": (".story-fact",),
        ".story-file": (".story-file",),
        ".replay-row": (".replay-row",),
        ".gloss-item": (".gloss-item",),
        ".install-step": (".install-step",),
        ".list-count": (".list-count-row .list-count",),
        ".term-popover": (".term-popover",),
    }
    inherits_from_story = {".story-part", ".story-fact"}
    for name, selectors in containers.items():
        got = merged(*selectors)
        assert got.get("min-width") == "0", name
        if name in inherits_from_story:
            assert story_children.get("overflow-wrap") == "anywhere"
        elif name != ".list-count":
            assert got.get("overflow-wrap") == "anywhere", name
    plaque = merged(".site-header.plaque > *")
    assert plaque.get("min-width") == "0" and plaque.get("overflow-wrap") == "anywhere"
    for name in (".footer-line", ".cmd", ".cmd-note", ".story-result", ".story-code"):
        assert merged(name).get("overflow-wrap") == "anywhere", name
    # The ghost slot has a fixed height and hides its overflow, so the page never shifts.
    ghost = merged(".story-ghost-slot")
    assert css_length_px(ghost["height"]) is not None and ghost["overflow"] == "hidden"
    assert ghost.get("pointer-events") == "none"
    # Body text is at least 1rem (Requirement 27.47) in the new text rules.
    for name in (".story-text", ".story-result", ".intro-subline", ".intro-recorded", ".how-body", ".term-popover", ".story-tag"):
        size = merged(name).get("font-size")
        assert size is None or (css_length_px(size) or 16) >= 16, (name, size)


# Feature: crypt-dashboard, Property 116: New CSS respects motion, target size and reflow
def test_css_has_no_data_url_and_no_external_url() -> None:
    css = THEME_CSS.read_text(encoding="utf-8")
    assert not re.search(r"url\(\s*['\"]?(?:data:|https?:|//)", css, re.IGNORECASE)
    assert "data:" not in css and "http://" not in css and "https://" not in css
    assert "@import" not in css


# Feature: crypt-dashboard, Property 116: New CSS respects motion, target size and reflow
@PBT
@given(
    prop=st.sampled_from(["animation", "animation-name", "transition", "transition-duration", "scroll-behavior"]),
    guarded=st.booleans(),
    selector=st.sampled_from([".a", "#b", ".c .d", "html"]),
)
def test_positive_control_the_motion_scan_flags_exactly_the_unguarded_rules(prop: str, guarded: bool, selector: str) -> None:
    rule = f"{selector} {{ {prop}: x 1s; color: red; }}"
    css = f"{MOTION_GUARD} {{ {rule} }}" if guarded else rule
    flagged = unguarded_motion(parse_css(css))
    assert (flagged == []) is guarded
    # A keyframes block outside the guard is flagged and inside it is not.
    frames = "@keyframes k { from { opacity: 0 } to { opacity: 1 } }"
    assert unguarded_motion(parse_css(f"{MOTION_GUARD} {{ {frames} }}")) == []
    assert unguarded_motion(parse_css(frames)) != []


# Feature: crypt-dashboard, Property 116: New CSS respects motion, target size and reflow
@PBT
@given(size=st.integers(1, 80), unit=st.sampled_from(["px", "rem"]))
def test_positive_control_a_hit_area_below_44_px_is_detected(size: int, unit: str) -> None:
    value = f"{size}{unit}"
    px = css_length_px(value)
    assert px is not None
    assert (px >= 44) is (size >= 44 if unit == "px" else size * 16 >= 44)


# ---------------------------------------------------------------------------
# Property 117: new color pairs meet contrast
# ---------------------------------------------------------------------------

GUIDE_CSS_START = "/* First-time visitor guide (task 15"
GUIDE_CSS_END = "/* Narrow screens and large text"

TEXT_MIN = 4.5
BOUNDARY_MIN = 3.0
BODY_BG = "--body-bg"  # the literal background-color of the body rule, read from theme.css


def guide_css_rules() -> list[CssRule]:
    """The rules that task 15 added to the base style, without the motion guard at the end of the file."""
    css = THEME_CSS.read_text(encoding="utf-8")
    return parse_css(css[css.index(GUIDE_CSS_START) : css.index(GUIDE_CSS_END)])


def color_tokens() -> dict[str, tuple[int, int, int]]:
    """Every hex custom property of :root, plus the body background as `--body-bg`."""
    tokens = dict(palette())
    body = re.search(r"\nbody\s*\{[^}]*?background-color:\s*(#[0-9a-fA-F]{6})", THEME_CSS.read_text(encoding="utf-8"))
    assert body, "body background-color not found"
    tokens[BODY_BG] = tuple(int(body.group(1)[i : i + 2], 16) for i in (1, 3, 5))  # type: ignore[assignment]
    return tokens


#: Every text pair the new rules use: (foreground token, background token) with the name of the use.
TEXT_PAIRS: dict[tuple[str, str], str] = {
    ("--parchment-text", "--stone-slab"): "plaque text and story text on the slab",
    ("--parchment-muted", "--stone-slab"): "muted text on the slab",
    ("--parchment-text", "--stone-well"): "step title on the well",
    ("--parchment-muted", "--stone-well"): "muted text on the well",
    ("--parchment-muted", "--stone-bg"): "footer lines and install notes on the page",
    ("--parchment-text", "--stone-raised"): "popover text on the raised stone",
    ("--candle-partial", "--stone-slab"): "brand line on the slab",
    ("--on-accent", "--candle-partial"): "story tag text on its fill",
}

#: Boundaries, icons and focus indicators: (token, surface) at least 3 to 1. The surfaces are the
#: stones a boundary has on its two sides.
BOUNDARY_PAIRS: dict[tuple[str, str], str] = {}
for _surface in ("--stone-bg", "--stone-slab", "--stone-well", "--stone-raised", BODY_BG):
    BOUNDARY_PAIRS[("--stone-edge", _surface)] = "plaque, panel, card and popover boundaries"
for _surface in ("--stone-bg", "--stone-slab", "--stone-well", "--stone-raised", "--stone-slab-red"):
    BOUNDARY_PAIRS[("--candle-partial", _surface)] = "term underline, term ring and story highlight outline"
for _surface in ("--stone-bg", "--stone-slab", "--stone-well", "--stone-raised", "--stone-slab-red"):
    BOUNDARY_PAIRS[("--focus-ring", _surface)] = "focus ring"

#: The stone each new text rule sits on, when the rule has no background of its own.
TEXT_SURFACE_OF: dict[str, str] = {
    ".brand-line": "--stone-slab",
    ".intro-subline": "--stone-slab",
    ".intro-recorded": "--stone-slab",
    ".how-title": "--stone-well",
    ".how-body": "--stone-well",
    ".story-counter": "--stone-slab",
    ".story-part-note": "--stone-well",
    ".story-file .file-meta": "--stone-well",
    ".story-notice": "--stone-slab",
    ".footer-line": "--stone-bg",
    ".cmd-note": "--stone-bg",
    ".try-walk": "--stone-slab",
    ".story-result.story-result-idle": "--stone-slab",
    ".replay-row .replaced-label": "--stone-well",
}

#: The stones on both sides of each new boundary: (inside, outside).
BOUNDARY_SURFACES_OF: dict[str, tuple[str, ...]] = {
    ".site-header.plaque": ("--stone-slab", BODY_BG),
    ".how-step": ("--stone-well", "--stone-slab"),
    ".story": ("--stone-slab", "--stone-bg"),
    ".story-code": ("--stone-well", "--stone-slab"),
    ".story-card": ("--stone-well", "--stone-slab"),
    ".story-file": ("--stone-well",),
    ".story-ghost-slot": ("--stone-well", "--stone-slab"),
    ".replay-row": ("--stone-well", "--stone-slab"),
    ".story-highlight": ("--stone-bg", "--stone-slab"),
    ".term-btn": ("--stone-bg", "--stone-slab", "--stone-well"),
    ".term-btn:focus-visible": ("--stone-bg", "--stone-slab", "--stone-well", "--stone-raised", "--stone-slab-red"),
    ".story-fact": ("--stone-well", "--stone-slab"),
    ".replay-row .replaced-label": ("--stone-well",),
    ".term-popover": ("--stone-raised", "--stone-bg", "--stone-slab", "--stone-well"),
    ".gloss-item": ("--stone-slab", "--stone-bg"),
    ".cmd": ("--stone-well", "--stone-bg"),
}

#: The one decorative rule color that is not a boundary: the section rule shared with .site-footer.
DECORATIVE_RULE_TOKEN = "--stone-edge-dim"

_VAR = re.compile(r"var\((--[a-z0-9-]+)\)")


def ratio_of(tokens: dict[str, tuple[int, int, int]], a: str, b: str) -> float:
    return contrast(tokens[a], tokens[b])


def unlisted_text_pairs(rules: list[CssRule], pairs: dict[tuple[str, str], str]) -> list[str]:
    """Rules that set `color` whose (color, background) pair is not in `pairs`."""
    bad = []
    for rule in rules:
        value = rule.decls.get("color")
        if value is None or value in ("inherit", "currentColor") or any(s.startswith("@") for s in rule.stack):
            continue
        fg = _VAR.fullmatch(value)
        for selector in rule.selectors:
            background = rule.decls.get("background") or rule.decls.get("background-color") or ""
            own = _VAR.findall(background)
            surface = own[-1] if own else TEXT_SURFACE_OF.get(selector)
            if fg is None or surface is None or (fg.group(1), surface) not in pairs:
                bad.append(f"{selector}: color {value} on {surface}")
    return bad


def unlisted_boundaries(rules: list[CssRule], pairs: dict[tuple[str, str], str]) -> list[str]:
    """Border or outline colors of new rules whose (token, surface) pairs are not all in `pairs`."""
    bad = []
    for rule in rules:
        if any(s.startswith("@") for s in rule.stack):
            continue
        for prop, value in rule.decls.items():
            if not (prop.startswith("border") or prop.startswith("outline")) or prop in ("border-radius", "outline-offset", "border-width"):
                continue
            for token in _VAR.findall(value):
                for selector in rule.selectors:
                    if token == DECORATIVE_RULE_TOKEN:
                        continue
                    surfaces = BOUNDARY_SURFACES_OF.get(selector)
                    if surfaces is None or any((token, s) not in pairs for s in surfaces):
                        bad.append(f"{selector}: {prop} {token} on {surfaces}")
    return bad


# Feature: crypt-dashboard, Property 117: New color pairs meet contrast
# **Validates: Requirements 27.5, 27.39, 27.46**
def test_every_text_pair_of_the_table_is_at_least_4_5_to_1() -> None:
    tokens = color_tokens()
    assert len(TEXT_PAIRS) >= 8
    for (fg, bg), use in TEXT_PAIRS.items():
        assert fg in tokens and bg in tokens, (fg, bg)
        assert ratio_of(tokens, fg, bg) >= TEXT_MIN, (use, fg, bg, ratio_of(tokens, fg, bg))


# Feature: crypt-dashboard, Property 117: New color pairs meet contrast
def test_every_boundary_icon_and_focus_pair_of_the_table_is_at_least_3_to_1() -> None:
    tokens = color_tokens()
    for (fg, bg), use in BOUNDARY_PAIRS.items():
        assert fg in tokens and bg in tokens, (fg, bg)
        assert ratio_of(tokens, fg, bg) >= BOUNDARY_MIN, (use, fg, bg, ratio_of(tokens, fg, bg))
    # The named pairs of Requirement 27.46: plaque and popover boundaries, term underline, focus ring, highlight outline.
    for pair in (
        ("--stone-edge", "--stone-slab"), ("--stone-edge", "--stone-raised"), ("--candle-partial", "--stone-slab"),
        ("--focus-ring", "--stone-slab"), ("--candle-partial", "--stone-bg"),
    ):
        assert pair in BOUNDARY_PAIRS


# Feature: crypt-dashboard, Property 117: New color pairs meet contrast
def test_every_new_rule_that_sets_color_has_its_background_pair_in_the_table() -> None:
    rules = guide_css_rules()
    with_color = [r for r in rules if "color" in r.decls]
    assert len(with_color) >= 12, "the check reaches the new text rules"
    assert unlisted_text_pairs(rules, TEXT_PAIRS) == []
    # The pairs the new rules use are all in the table, and each table row except the shared base is used.
    used = set()
    for rule in with_color:
        value = _VAR.fullmatch(rule.decls["color"])
        if value is None:
            continue
        own = _VAR.findall(rule.decls.get("background", ""))
        for selector in rule.selectors:
            used.add((value.group(1), own[-1] if own else TEXT_SURFACE_OF.get(selector)))
    assert used <= set(TEXT_PAIRS)
    assert {("--on-accent", "--candle-partial"), ("--parchment-text", "--stone-raised"), ("--parchment-text", "--stone-slab")} <= used


# Feature: crypt-dashboard, Property 127: Muted text and small text meet contrast and size
# Validates: Requirements 28.23
def test_no_text_size_is_below_12_px() -> None:
    rules = parse_css(THEME_CSS.read_text(encoding="utf-8"))
    sized = [(r, r.decls["font-size"]) for r in rules if "font-size" in r.decls]
    assert len(sized) >= 40, "the scan reaches the whole style sheet"
    small = []
    for rule, value in sized:
        px = css_length_px(value)
        if px is None:
            continue
        # An em value is relative to its parent, which is at least 1rem in every rule that uses it here.
        if value.endswith("em") and not value.endswith("rem"):
            px = px * 16
        if px < 12:
            small.append((rule.selectors, value))
    assert small == []
    # The two sizes the UX review found on the Grave cards are now at the floor.
    css = THEME_CSS.read_text(encoding="utf-8")
    assert re.search(r"\.grave \.count-label \{[^}]*font-size: 0\.75rem", css)
    assert re.search(r"\.grave \.grave-meta dt \{[^}]*font-size: 0\.75rem", css)


# Feature: crypt-dashboard, Property 127: Muted text and small text meet contrast and size
# Validates: Requirements 28.23
@PBT
@given(
    fg=st.sampled_from(["--parchment-muted", "--candle-unlit"]),
    bg=st.sampled_from(["--stone-bg", "--stone-slab", "--stone-raised", "--stone-well", "--stone-slab-red"]),
    lift=st.sampled_from([0.0, 0.02, 0.04]),
)
def test_muted_text_keeps_4_5_to_1_on_every_stone_even_under_the_card_highlight(fg: str, bg: str, lift: float) -> None:
    tokens = color_tokens()
    # The Grave card lays up to 4 percent white over its stone at the top.
    surface = tuple(round(c + (255 - c) * lift) for c in tokens[bg])
    assert contrast(tokens[fg], surface) >= TEXT_MIN, (fg, bg, lift)  # type: ignore[arg-type]
    # The 4 percent figure is the one in the card rule, so the test cannot drift from the style sheet.
    assert "rgba(255, 255, 255, 0.04)" in THEME_CSS.read_text(encoding="utf-8")


# Feature: crypt-dashboard, Property 117: New color pairs meet contrast
def test_every_new_border_and_outline_color_is_checked_against_the_stones_around_it() -> None:
    rules = guide_css_rules()
    assert unlisted_boundaries(rules, BOUNDARY_PAIRS) == []
    # The highlight outline and the term underline are in the new rules and in the table.
    selectors = {s for r in rules for s in r.selectors}
    assert {".story-highlight", ".term-btn", ".term-btn:focus-visible", ".term-popover", ".site-header.plaque"} <= selectors
    # The base focus ring is the one the new controls use: 3 px in --focus-ring, never replaced by a new rule.
    css = THEME_CSS.read_text(encoding="utf-8")
    assert re.search(r":focus-visible\s*\{\s*outline:\s*3px solid var\(--focus-ring\)", css)
    assert not any("outline" in r.decls and r.selectors == [":focus-visible"] for r in rules)


# Feature: crypt-dashboard, Property 117: New color pairs meet contrast
def test_new_rules_use_palette_tokens_and_the_dim_rule_is_the_shared_decorative_one() -> None:
    tokens = color_tokens()
    for rule in guide_css_rules():
        if any(s.startswith("@") for s in rule.stack):
            continue
        for prop in ("color", "border", "border-top", "border-bottom", "border-left", "outline", "background"):
            value = rule.decls.get(prop)
            if value is None:
                continue
            if prop in ("color", "border", "border-top", "border-bottom", "border-left", "outline"):
                assert not re.search(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", value), (rule.selectors, prop, value)
            for token in _VAR.findall(value):
                assert token in tokens or token == "--grain-alpha", (rule.selectors, token)
    # The dim rule color is decorative: it is the same rule the existing footer uses, and nothing else uses it.
    dim_users = {s for r in guide_css_rules() for s in r.selectors if DECORATIVE_RULE_TOKEN in " ".join(r.decls.values())}
    assert dim_users == {".words"}
    footer = declarations_for(parse_css(THEME_CSS.read_text(encoding="utf-8")), ".site-footer")[0]
    assert DECORATIVE_RULE_TOKEN in footer.decls["border-top"]


# Feature: crypt-dashboard, Property 117: New color pairs meet contrast
@PBT
@given(
    fg=st.sampled_from(["--parchment-text", "--parchment-muted", "--candle-partial", "--candle-unlit", "--stone-edge-dim", "--on-accent"]),
    bg=st.sampled_from(["--stone-bg", "--stone-slab", "--stone-well", "--stone-raised", "--candle-partial"]),
    in_table=st.booleans(),
)
def test_positive_control_an_unlisted_pair_and_a_low_contrast_pair_are_both_caught(fg: str, bg: str, in_table: bool) -> None:
    table = dict(TEXT_PAIRS)
    if in_table:
        table[(fg, bg)] = "added by the test"
    rules = parse_css(f".probe {{ color: var({fg}); }}")
    TEXT_SURFACE_OF[".probe"] = bg
    try:
        flagged = unlisted_text_pairs(rules, table)
    finally:
        del TEXT_SURFACE_OF[".probe"]
    assert (flagged == []) is ((fg, bg) in table)
    # The ratio check itself separates a good pair from a bad one.
    tokens = color_tokens()
    assert ratio_of(tokens, "--stone-edge-dim", "--stone-bg") < BOUNDARY_MIN
    assert ratio_of(tokens, "--candle-unlit", "--candle-partial") < TEXT_MIN
    assert ratio_of(tokens, fg, bg) == pytest.approx(ratio_of(tokens, bg, fg))


# ---------------------------------------------------------------------------
# Property 118: the asset budget and the scans include the new files
# ---------------------------------------------------------------------------

NEW_SCRIPTS = ("terms.js", "story.js")
SCRIPT_ORDER = ("api.js", "data.js", "time.js", "terms.js", "render.js", "story.js", "app.js")
ONE_MIB = 1024 * 1024


def disk_files() -> set[str]:
    """Every regular file under static/ as a posix path relative to it, found by walking the disk."""
    found = set()
    for root, _dirs, names in os.walk(STATIC_ROOT):
        for name in names:
            if name != ".gitkeep":
                found.add((Path(root) / name).relative_to(STATIC_ROOT).as_posix())
    return found


# Feature: crypt-dashboard, Property 118: The asset budget and the scans include the new files
# **Validates: Requirements 27.53, 27.54**
def test_the_scans_read_every_file_under_static_including_the_new_scripts() -> None:
    on_disk = disk_files()
    assert {f"js/{n}" for n in NEW_SCRIPTS} <= on_disk
    assert {p.relative_to(STATIC_ROOT).as_posix() for p in static_assets()} == on_disk
    # Every file on disk is a text file the dash, URL and out-of-scope scans read.
    assert {p.relative_to(STATIC_ROOT).as_posix() for p in text_assets()} == on_disk
    assert {p.suffix for p in static_assets()} <= {".html", ".css", ".js"}
    # The script list kept by older tests is a subset of the disk, and the disk holds exactly the two new scripts more.
    disk_js = {p.split("/", 1)[1] for p in on_disk if p.startswith("js/")}
    assert set(JS_MODULES) <= disk_js
    assert disk_js == set(JS_MODULES) | set(NEW_SCRIPTS) == set(SCRIPT_ORDER)


@pytest.fixture
def planted_static(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of static/ that the existing scans read instead of the real one."""
    copy = tmp_path / "static_copy"
    shutil.copytree(STATIC_ROOT, copy)
    monkeypatch.setattr(sys.modules[__name__], "STATIC_ROOT", copy)
    return copy


# Feature: crypt-dashboard, Property 118: The asset budget and the scans include the new files
@pytest.mark.parametrize("script", NEW_SCRIPTS)
def test_the_existing_dash_url_and_out_of_scope_scans_fail_on_a_violation_planted_in_a_new_script(
    planted_static: Path, script: str
) -> None:
    target = planted_static / "js" / script
    clean = target.read_text(encoding="utf-8")
    scans = (
        (test_no_dash_in_any_static_asset, "// planted " + EM_DASH + " here\n"),
        (test_no_dash_in_any_static_asset, "// planted " + EN_DASH + " here\n"),
        (test_no_out_of_scope_term_in_any_static_asset, "// planted Wet Ink here\n"),
        (test_no_external_url_data_uri_import_or_inline_handler_in_any_static_asset, "// planted https://example.invalid/x\n"),
        (test_no_external_url_data_uri_import_or_inline_handler_in_any_static_asset, '// planted "data:text/plain;base64,AAAA"\n'),
    )
    for scan, planted in scans:
        scan()  # clean copy passes
        target.write_text(clean + planted, encoding="utf-8")
        with pytest.raises(AssertionError):
            scan()
        target.write_text(clean, encoding="utf-8")
    # And the minus sign is not in the new scripts either.
    for name in NEW_SCRIPTS:
        assert MINUS_SIGN not in (STATIC_ROOT / "js" / name).read_text(encoding="utf-8")


# Feature: crypt-dashboard, Property 118: The asset budget and the scans include the new files
def test_no_static_file_holds_a_dash_a_minus_sign_an_external_url_or_an_out_of_scope_word() -> None:
    for rel in sorted(disk_files()):
        text = read_asset(rel)
        assert find_dashes(text) == [] and MINUS_SIGN not in text, rel
        assert find_external_urls(text) == [] and find_data_uris(text) == [], rel
        assert find_out_of_scope(text) == [], rel
    # The Python side that holds the guide copy is clean too.
    guide_text = "\n".join(string_leaves(view.guide_data([])))
    assert find_dashes(guide_text) == [] and MINUS_SIGN not in guide_text and find_out_of_scope(guide_text) == []


# Feature: crypt-dashboard, Property 118: The asset budget and the scans include the new files
def test_no_script_on_disk_writes_html_or_evaluates_code() -> None:
    for rel in sorted(p for p in disk_files() if p.endswith(".js")):
        code = "\n".join(t for k, t in js_tokens(read_asset(rel)) if k == "ident")
        for name in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval", "Function"):
            assert name not in code.split(), (rel, name)
        assert "document.write" not in strip_js_comments(read_asset(rel)), rel


# Feature: crypt-dashboard, Property 118: The asset budget and the scans include the new files
def test_total_size_of_static_is_below_one_mib_with_the_new_files_counted() -> None:
    sizes = {rel: (STATIC_ROOT / rel).stat().st_size for rel in disk_files()}
    assert all(sizes[f"js/{n}"] > 0 for n in NEW_SCRIPTS)
    assert sum(sizes.values()) == sum(p.stat().st_size for p in static_assets())
    assert sum(sizes.values()) < ONE_MIB
    assert sum(sizes.values()) < MAX_ASSET_BYTES


# Feature: crypt-dashboard, Property 118: The asset budget and the scans include the new files
def test_an_export_contains_both_new_scripts_unchanged_and_lists_them_in_its_marker(tmp_path, monkeypatch) -> None:
    synth = helpers.make_store(tmp_path, monkeypatch)
    synth.add_grave({"a.txt": b"alpha"})
    dest = _build_export(synth)
    for name in NEW_SCRIPTS:
        exported = dest / "static" / "js" / name
        assert exported.is_file() and exported.read_bytes() == (STATIC_ROOT / "js" / name).read_bytes()
    marker = _read_json(dest / export.EXPORT_MARKER_NAME)
    assert {f"static/js/{n}" for n in NEW_SCRIPTS} <= set(marker["files"])
    # Every static file on disk is in the export, and the export holds no other static file.
    exported_static = {p.relative_to(dest / "static").as_posix() for p in (dest / "static").rglob("*") if p.is_file()}
    assert exported_static == {p for p in disk_files() if p != "index.html"}
    # The exported index.html loads the scripts in the same order as the live page.
    scripts = re.findall(r'<script src="static/js/([a-z]+\.js)" defer></script>', (dest / "index.html").read_text(encoding="utf-8"))
    assert tuple(scripts) == SCRIPT_ORDER


# Feature: crypt-dashboard, Property 118: The asset budget and the scans include the new files
def test_index_html_loads_the_scripts_in_order_and_each_script_is_a_file_on_disk() -> None:
    root, _ = page_dom()
    sources = [n.attrs["src"] for n in root.descendants() if n.tag == "script" and "src" in n.attrs]
    assert [s.rsplit("/", 1)[1] for s in sources] == list(SCRIPT_ORDER)
    assert all(s.startswith("static/js/") and (STATIC_ROOT / s[len("static/") :]).is_file() for s in sources)
    # The two new scripts sit where the design puts them: terms before render, story after it.
    names = list(SCRIPT_ORDER)
    assert names.index("time.js") < names.index("terms.js") < names.index("render.js") < names.index("story.js") < names.index("app.js")
    assert {s.rsplit("/", 1)[1] for s in sources} == {p.split("/", 1)[1] for p in disk_files() if p.startswith("js/")}


# ---------------------------------------------------------------------------
# Task 16: first-visit clarity fixes (Requirement 28, Properties 120 to 126)
# ---------------------------------------------------------------------------


# Feature: crypt-dashboard, Property 120: Terms are marked once per section, never in headings, tiles or chips, and carry a hidden hint
# Validates: Requirements 28.5, 28.6, 28.7, 28.8
def test_the_term_control_has_no_ring_a_two_px_focus_outline_offset_and_a_44_px_hit_area() -> None:
    css = THEME_CSS.read_text(encoding="utf-8")
    assert ".term-btn::before" not in css, "the ring glyph is gone"
    rules = parse_css(css)
    focus = declarations_for(rules, ".term-btn:focus-visible")
    assert focus and re.fullmatch(r"([2-9]|\d\d+)px solid var\(--focus-ring\)", focus[0].decls["outline"])
    assert css_length_px(focus[0].decls["outline-offset"]) >= 2
    base = [r for r in declarations_for(rules, ".term-btn") if not r.stack][0]
    assert "dotted" in base.decls["border-bottom"], "the dotted underline stays"
    after = declarations_for(rules, ".term-btn::after")[0]
    assert css_length_px(after.decls["min-width"]) >= 44 and css_length_px(after.decls["min-height"]) >= 44


# Feature: crypt-dashboard, Property 120: Terms are marked once per section, never in headings, tiles or chips, and carry a hidden hint
# Validates: Requirements 28.6, 28.7, 28.8
def test_chips_figures_and_headings_take_a_gloss_and_the_hint_comes_from_the_data() -> None:
    render = strip_js_comments(read_asset("js/render.js"))
    terms = strip_js_comments(read_asset("js/terms.js"))
    chip = function_body("render.js", "statusChip")
    assert "glossNode(termKeyOfStatus(sv.value)" in chip and "termNode(" not in chip
    assert "R.terms.annotate(li.querySelector(\".fig-label\")" in function_body("render.js", "figureItem")
    assert "wrapTerm(" not in function_body("render.js", "figureItem")
    # Every run based and fixed call site is first-use only: the section set is reset when the section renders.
    for name, scope in (("renderGraveList", "list"), ("renderDetail", "detail"), ("renderDialogHeader", "dialog")):
        assert f'resetSeen("{scope}");' in function_body("render.js", name), name
    assert 'seenTerms[scope][key] === true' in render
    # The hint is built from glossary.hint and tied to every control.
    assert "glossary.hint" in function_body("render.js", "renderGlossary")
    assert 'byId("term-hint") ? "term-hint " : ""' in terms
    assert "Definition available" not in render + terms + html_without_comments()
    assert 'aria-describedby", "gloss-def-" + key' in terms  # annotate, for the gloss without a control
    # A heading in the static page holds a data-gloss span and no data-term span.
    html = html_without_comments()
    for heading in ("detail-heading", "meta-heading", "raise-heading", "raise-dialog-title"):
        start = html.index(f'id="{heading}"')
        text = html[start : html.index("</h", start)]
        assert "data-gloss" in text and "data-term" not in text, heading


# Feature: crypt-dashboard, Property 122: Replay rows are neutral and carry no duplicate note
# Validates: Requirements 28.13
def test_a_swapped_replay_row_is_muted_with_a_neutral_solid_border_and_no_amber() -> None:
    rules = parse_css(THEME_CSS.read_text(encoding="utf-8"))
    label = declarations_for(rules, ".replay-row .replaced-label")
    assert label
    decls = label[0].decls
    assert decls["color"] == "var(--parchment-muted)"
    assert re.fullmatch(r"1px solid var\(--stone-edge\)", decls["border"])
    assert "candle-partial" not in " ".join(decls.values()) and "dashed" not in " ".join(decls.values())
    row = declarations_for(rules, ".replay-row")[0].decls
    assert "solid var(--stone-edge)" in row["border"] and "candle-partial" not in row["border"]
    # The grey comparison note is data driven: the data leaves it out for a swapped entry.
    assert "isText(entry.head_label)" in function_body("story.js", "replayRow")


# Feature: crypt-dashboard, Property 123: Replay wording, idle text and the walk line come from the data
# Validates: Requirements 28.14, 28.15
def test_the_idle_text_and_the_walk_line_are_shown_from_the_data_and_written_nowhere_else() -> None:
    story = strip_js_comments(read_asset("js/story.js"))
    render = strip_js_comments(read_asset("js/render.js"))
    assert "data.replay.idle_text" in function_body("story.js", "showIdleText")
    assert "showIdle === true" in function_body("story.js", "resetReplay") and "resetReplay(true);" in function_body("story.js", "renderReplay")
    assert "resetReplay();" in function_body("story.js", "replay"), "the idle text is gone while the replay runs"
    assert 'showText("try-walk", story.walk_text);' in function_body("render.js", "renderIntro")
    html = html_without_comments()
    walk = html[html.index('id="try-walk"') :]
    assert re.search(r"\bhidden\b", walk[: walk.index(">")]) and walk.index("</p>") - walk.index(">") == 1
    assert html.index('id="try-demo"') < html.index('id="try-walk"') < html.index('id="how-strip"')
    for needle in ("step walk", "Press replay", "Replay the recorded"):
        assert needle not in story + render + html, needle


# Feature: crypt-dashboard, Property 126: Step 1 and step 6 wording is single-sourced and exact
# Validates: Requirements 28.19, 28.21, 28.22
def test_finish_label_and_the_results_pointer_live_only_in_view_py() -> None:
    story = strip_js_comments(read_asset("js/story.js"))
    assert "data.finish_label" in function_body("story.js", "renderNav")
    html = html_without_comments()
    assert 'id="story-finish"' in html and 'id="glossary-heading" tabindex="-1"' in html
    finish = html[html.index('id="story-finish"') :]
    assert re.search(r"\bhidden\b", finish[: finish.index(">")]) and finish[finish.index(">") + 1 : finish.index("</button>")] == ""
    for needle in ("RESULTS.md", ">Finish<", '"Finish"', "The trial prompt"):
        assert needle not in story + strip_js_comments(read_asset("js/render.js")) + html, needle
    assert view.footer_view()["video"] == "Demo video: link added at submission"


# ---------------------------------------------------------------------------
# Requirement 30: clean page, plaque below the art, costume, contrast, haunted story
# ---------------------------------------------------------------------------

_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
MAX_COMMENT_LINES = 3


def _long_comments(page: str) -> list[int]:
    return [len(m.group(0).splitlines()) for m in _HTML_COMMENT_RE.finditer(page) if len(m.group(0).splitlines()) > MAX_COMMENT_LINES]


# Feature: crypt-dashboard, Property 134: The page is clean
# **Validates: Requirements 30.23, 30.24, 30.25**
def test_index_html_and_the_exported_page_have_no_comment_longer_than_3_lines() -> None:
    source = INDEX_HTML.read_text(encoding="utf-8")
    assert _long_comments(source) == []
    assert "DOM CONTRACT" not in source
    exported = export._static_assets()["index.html"].decode("utf-8")
    assert _long_comments(exported) == []
    # The exported page has no comment that spans more than one line at all (Requirement 30.25).
    assert all("\n" not in m.group(0) for m in _HTML_COMMENT_RE.finditer(exported))
    assert len(exported) > 5000, "the page itself is still there"


# Feature: crypt-dashboard, Property 134: The page is clean
def test_the_contract_text_moved_to_design_md_unchanged() -> None:
    contract = dom_contract_text()
    assert len(contract.splitlines()) > 200
    for needle in ("DOM CONTRACT for js/api.js", "CONFIG", "LIST VIEW  section#list-view", "RAISE DIALOG  dialog#raise-dialog", "Script order (all deferred)", "HIDING: use the hidden attribute only."):
        assert needle in contract, needle


# Feature: crypt-dashboard, Property 130: The plaque does not overlap the art
# **Validates: Requirements 30.4, 30.5**
def _first_length(value: str) -> float | None:
    return css_length_px(value.split()[0]) if value.split() else None


def test_the_plaque_has_no_negative_margin_top_at_any_breakpoint_and_is_not_offset() -> None:
    rules = parse_css(THEME_CSS.read_text(encoding="utf-8"))
    plaque = [r for r in rules if any(s.startswith(".site-header.plaque") and " " not in s for s in r.selectors)]
    assert plaque, "the plaque rules are found"
    assert any(r.stack for r in plaque), "the narrow-screen rules are read too"
    for rule in plaque:
        top = rule.decls.get("margin-top")
        if top is None and "margin" in rule.decls:
            top = rule.decls["margin"].split()[0]
        if top is not None:
            assert not top.strip().startswith("-"), (rule.selectors, rule.stack, top)
        for prop in ("top", "bottom", "transform", "translate", "inset", "margin-block-start"):
            assert prop not in rule.decls, (rule.selectors, prop)
        assert rule.decls.get("position", "relative") in ("relative", "static")
    # The standalone figures plaque and the hero boxes carry no negative margin in any media query either.
    for rule in rules:
        if any(s in (".hero", ".hero-scene", ".crypt-banner", ".hero-art", ".hero-plaque", ".site-header", ".site-header .hero-plaque") for s in rule.selectors):
            for prop, value in rule.decls.items():
                if prop.startswith("margin"):
                    assert "-" not in re.sub(r"[a-z]-[a-z]", "", value), (rule.selectors, prop, value)


# Feature: crypt-dashboard, Property 130: The plaque does not overlap the art
def test_the_header_follows_the_art_in_the_page_and_the_art_box_lets_nothing_overlap_it() -> None:
    root, _ = page_dom()
    hero = [n for n in root.descendants() if n.tag == "div" and "hero" in n.classes][0]
    scene, header = hero.elements()[0], by_id(root, "site-header")
    assert "hero-scene" in scene.classes and header.parent is hero and hero.elements().index(scene) < hero.elements().index(header)
    banner = [c for c in scene.elements() if "crypt-banner" in c.classes][0]
    assert banner.attrs.get("aria-hidden") == "true" and header not in list(scene.descendants())
    css = css_text()
    base = css[: css.index(MOTION_GUARD)]
    # The art box is sized by variables, clips its content and has no rule that moves later content up into it.
    banner_css = " ".join(css_bodies(".crypt-banner", True))
    assert "height: calc(var(--art-h) + var(--sky-h))" in banner_css and "overflow: hidden" in banner_css
    art_css = " ".join(css_bodies(".hero-art", True))
    assert "position: absolute" in art_css and "bottom: 0" in art_css and "height: var(--art-h)" in art_css
    assert not re.search(r"\.(?:hero-scene|hero|crypt-banner)\s*\{[^}]*margin-bottom:\s*-", base)
    # No rule pulls the plaque or any figure up by a negative margin anywhere in the style sheet.
    assert not re.search(r"margin(?:-top)?:\s*-[0-9.]+(?:rem|px)[^;]*;", " ".join(b for sel in (".hero-plaque", ".site-header.plaque") for b in css_bodies(sel)))


# Feature: crypt-dashboard, Property 131: The costume is decorative, complete and inert
# **Validates: Requirements 30.6, 30.7, 30.8, 30.9**
def test_the_art_has_headstones_of_several_shapes_and_lit_candles_with_a_glow_and_no_text() -> None:
    page = INDEX_HTML.read_text(encoding="utf-8")
    art = re.search(r'<svg class="hero-art".*?</svg>', page, re.DOTALL).group(0)  # type: ignore[union-attr]
    head = art.split(">", 1)[0]
    assert 'viewBox="-300 0 1200 340"' in head and 'aria-hidden="true"' in head and 'focusable="false"' in head
    stones = re.findall(r'<path class="hero-stone" d="([^"]+)"', art)
    assert len(stones) >= 4
    shapes = {tuple(sorted(set(re.findall(r"[A-Za-z]", d)) - {"M", "Z", "V"})) for d in stones}
    assert len(shapes) >= 2, "at least two headstone shapes"
    candles = re.findall(r'<g class="hero-candle">(.*?)</g>', art, re.DOTALL)
    assert len(candles) >= 4
    for candle in candles:
        assert 'class="hero-wax"' in candle and 'class="hero-wick"' in candle and 'class="hero-flame' in candle
        assert 'fill="url(#hero-glow)"' in candle and 'class="hero-glow"' in candle
    assert '<radialGradient id="hero-glow"' in art
    for forbidden in ("<text", "<title", "<desc", "<use", "href", "<image", "style=", "xmlns", "<script", "data:"):
        assert forbidden not in art, forbidden
    assert re.sub(r"<[^>]*>", "", art).strip() == ""


# Feature: crypt-dashboard, Property 131: The costume is decorative, complete and inert
def test_the_wordmark_and_tagline_are_real_text_slots_outside_the_hidden_art_and_hold_no_copy() -> None:
    root, _ = page_dom()
    title = [n for n in root.descendants() if n.tag == "div" and "hero-title" in n.classes]
    assert len(title) == 1
    banner = [n for n in root.descendants() if "crypt-banner" in n.classes][0]
    assert title[0] not in banner.ancestors() and title[0] not in list(banner.descendants())
    assert [c.id for c in title[0].elements()] == ["brand-line", "hero-tagline"]
    for element_id in ("brand-line", "hero-tagline"):
        node = by_id(root, element_id)
        assert node.tag == "p" and node.has("hidden") and node.text().strip() == "" and "aria-hidden" not in node.attrs
        assert not any("aria-hidden" in a.attrs for a in node.ancestors())
    assert "wordmark" in by_id(root, "brand-line").classes
    # The words come from the data: no static asset holds the tagline or the old or new headline.
    for text in (INDEX_HTML.read_text(encoding="utf-8"), css_text(), *(read_asset(f"js/{n}") for n in (*JS_MODULES, "terms.js", "story.js"))):
        assert "haunted crypt for" not in text and "brought it back" not in text


# Feature: crypt-dashboard, Property 131: The costume is decorative, complete and inert
def test_flame_and_glow_motion_is_inside_the_guard_and_the_static_look_is_complete() -> None:
    css = css_text()
    before, inside = css[: css.index(MOTION_GUARD)], css[css.index(MOTION_GUARD) :]
    for selector in (".hero-flame", ".hero-glow", ".story-candle.candle-current .story-flame", ".story::before", ".motif-candle::before"):
        assert re.search(re.escape(selector) + r"\s*\{\s*animation:", inside), selector
        assert not any("animation" in b for b in re.findall(re.escape(selector) + r"\s*\{([^{}]*)\}", before)), selector
    for name in ("hero-flame-flicker", "hero-glow-pulse"):
        assert f"@keyframes {name}" in inside and name not in before
    for selector in (".hero-stone", ".hero-wax", ".hero-flame", ".hero-glow-in", ".hero-title", ".hero-tagline", ".story-candle", ".story-flame", ".story-wax", ".motif-ghost", ".motif-candle", ".story-motif"):
        assert re.search(re.escape(selector) + r"\s*(?:,[^{}]*)?\{", before), f"{selector} has no base style"
    assert unguarded_motion(parse_css(THEME_CSS.read_text(encoding="utf-8"))) == []


# Feature: crypt-dashboard, Property 132: The costume and story pairs meet contrast
# **Validates: Requirements 30.7, 30.12, 30.19**
HERO_TEXT_PAIRS = {
    ("--engraved-text", "--sky-night"): "the wordmark on the lightest night sky",
    ("--parchment-muted", "--sky-night"): "the tagline on the lightest night sky",
    ("--parchment-muted", "--stone-bg"): "the figures caption on the page stone",
}
NEW_TOKENS = {"--sky-night"}


def test_wordmark_tagline_and_caption_pairs_meet_4_5_to_1_and_the_sky_token_is_the_gradient_stop() -> None:
    tokens = color_tokens()
    assert NEW_TOKENS <= set(tokens)
    for (fg, bg), use in HERO_TEXT_PAIRS.items():
        assert ratio_of(tokens, fg, bg) >= TEXT_MIN, (use, ratio_of(tokens, fg, bg))
    # The pairs in the table are the ones the rules use.
    assert "color: var(--engraved-text)" in " ".join(css_bodies(".hero-title .brand-line", True))
    assert "color: var(--parchment-muted)" in " ".join(css_bodies(".hero-tagline", True))
    assert "color: var(--parchment-muted)" in " ".join(css_bodies(".hero-caption", True))
    assert "var(--sky-night)" in " ".join(css_bodies(".crypt-banner", True))
    # The sky color is a brighter bound than every gradient stop the title can sit on (the top 40 percent).
    lightest_under_title = (0x0F, 0x16, 0x30)
    assert luminance(lightest_under_title) <= luminance(tokens["--sky-night"])
    # No other new :root color was added without a row in this table.
    root_hex = set(palette())
    known_before = {"--stone-bg", "--stone-slab", "--stone-raised", "--stone-well", "--stone-edge", "--stone-edge-dim", "--parchment-text", "--parchment-muted", "--candle-protected", "--candle-partial", "--candle-out", "--candle-unlit", "--blood-red", "--stone-slab-red", "--focus-ring", "--on-accent", "--engraved-text", "--engraved-recess"}
    assert root_hex - known_before == NEW_TOKENS


# Feature: crypt-dashboard, Property 132: The costume and story pairs meet contrast
def test_requirement_30_rules_color_only_through_tokens() -> None:
    css = THEME_CSS.read_text(encoding="utf-8")
    start = css.index("/* Requirement 30: hero costume")
    end = css.index("/* High contrast and forced colors")
    for rule in parse_css(css[start:end]):
        for prop in ("color", "fill", "stroke", "stop-color", "border", "outline"):
            value = rule.decls.get(prop)
            if value is not None:
                assert not re.search(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(", value), (rule.selectors, prop, value)
                assert all(t in color_tokens() for t in _VAR.findall(value)), (rule.selectors, value)


# Feature: crypt-dashboard, Property 135: The story keeps its behavior and gains a candle row
# **Validates: Requirements 30.15 to 30.19**
def test_the_story_card_is_an_arched_tablet_with_a_hidden_empty_candle_row_and_a_motif() -> None:
    root, _ = page_dom()
    story = by_id(root, "story")
    candles = by_id(root, "story-candles")
    assert candles.parent is story and story.elements()[0] is candles
    assert candles.attrs.get("aria-hidden") == "true" and candles.elements() == [] and candles.text().strip() == ""
    motif = [n for n in story.descendants() if "story-motif" in n.classes]
    assert len(motif) == 1 and motif[0].attrs.get("aria-hidden") == "true" and motif[0].text().strip() == ""
    assert by_id(root, "story-replay-button") in list(motif[0].parent.descendants()), "the motif is beside the replay button"
    story_css = " ".join(css_bodies(".story", True))
    match = re.search(r"border-radius:\s*([0-9.]+)rem ([0-9.]+)rem ([0-9.]+)rem ([0-9.]+)rem / ([0-9.]+)rem", story_css)
    assert match and float(match.group(1)) >= 8 and float(match.group(5)) >= 4, "an arched top"
    assert "var(--stone-slab)" in story_css, "the text stays on solid stone"
    assert re.search(r"\.story::before\s*\{[^}]*pointer-events:\s*none", css_text()), "the fog is inert"
    # The motion of the fog and of the lit candle is in the guard only, and the focus ring of the buttons is untouched.
    assert ".story-candles" in css_text() and "pointer-events: none" in " ".join(css_bodies(".story-candles", True))


# Feature: crypt-dashboard, Property 135: The story keeps its behavior and gains a candle row
@needs_node
def test_node_story_candles_follow_the_step_and_hold_no_text() -> None:
    scenario = r"""
El = sandbox.document.createElement("div").constructor;
El.prototype.focus = function () {}; El.prototype.scrollIntoView = function () {};
El.prototype.querySelectorAll = function () { return []; }; document.querySelectorAll = () => [];
sandbox.matchMedia = () => ({ matches: true });
sandbox.MutationObserver = class { observe() {} disconnect() {} };
vm.runInContext(fs.readFileSync(path.join(JS, "story.js"), "utf8"), sandbox, { filename: "story.js" });
const steps = [1, 2, 3, 4, 5, 6].map((n) => ({ key: "k" + n, heading: [{ t: "H" + n }], paragraphs: [[{ t: "p" }]] }));
R.story.init({ steps: steps, finish_label: "Finish" });
const row = document.getElementById("story-candles");
const states = () => row.childNodes.map((c) => c.className.split(" ")[1]);
const seen = [];
[2, 0, 5].forEach((i) => { R.story.go(i); seen.push(states()); });
result = { seen: seen, count: row.childNodes.length, counter: document.getElementById("story-counter").textContent,
  parts: row.childNodes[0].childNodes.map((k) => k.className), text: row.textContent };
"""
    out = run_node(scenario)
    assert out["count"] == 6 and out["text"] == "" and out["parts"] == ["story-flame", "story-wax"]
    assert out["seen"][0] == ["candle-past", "candle-past", "candle-current", "candle-next", "candle-next", "candle-next"]
    assert out["seen"][1] == ["candle-current"] + ["candle-next"] * 5
    assert out["seen"][2] == ["candle-past"] * 5 + ["candle-current"]
    assert out["counter"] == "Step 6 of 6", "the real counter text is unchanged"
    for states in out["seen"]:
        assert states.count("candle-current") == 1


# Feature: crypt-dashboard, Property 135: The story keeps its behavior and gains a candle row
def test_story_js_draws_the_candles_without_new_apis_and_keeps_its_counter_and_focus_code() -> None:
    render = function_body("story.js", "render")
    assert "renderCandles(all.length);" in render and 'heading.focus({ preventScroll: true });' in render
    assert 'byId("story-counter").textContent = "Step " + (index + 1) + " of " + all.length;' in render
    body = function_body("story.js", "renderCandles")
    assert "textContent" not in body and "innerHTML" not in body and "createTextNode" not in body


# Feature: crypt-dashboard, Property 133: The caption is derived from data and checked against the results table
# **Validates: Requirements 30.21, 30.22**
@needs_node
def test_node_wordmark_tagline_and_caption_show_in_export_mode_only() -> None:
    intro = {"brand": "Reliquary", "tagline": "A tagline for the test.", "heading": "H", "subline": "S", "recorded_on": "R", "try_label": "Try"}
    data = {"intro": intro, "hero_caption": "Counted from the 3 recorded trials on this page (test).", "how_it_works": None, "story": None}
    scenario = """
const list = payload;
R.render.renderGuide(list, "export");
const e = ["brand-line", "hero-tagline", "hero-caption"].map((id) => [document.getElementById(id).textContent, document.getElementById(id).hidden]);
for (const id of ["brand-line", "hero-tagline", "hero-caption"]) { const n = document.getElementById(id); n.textContent = ""; n.hidden = true; }
R.render.renderGuide(list, "live");
const l = ["brand-line", "hero-tagline", "hero-caption"].map((id) => [document.getElementById(id).textContent, document.getElementById(id).hidden]);
R.render.renderGuide({ intro: list.intro }, "export");
const n = document.getElementById("hero-caption");
result = { e: e, l: l, none: [n.textContent, n.hidden] };
"""
    out = run_node(scenario, data)
    assert out["e"] == [["Reliquary", False], ["A tagline for the test.", False], [data["hero_caption"], False]]
    assert out["l"] == [["", True], ["", True], ["", True]], "live mode shows none of the three"
    assert out["none"] == ["", True], "no hero_caption in the data means no caption and no invented text"


# Feature: crypt-dashboard, Property 133: The caption is derived from data and checked against the results table
def test_the_caption_sits_directly_under_the_figures_inside_the_figures_plaque() -> None:
    root, _ = page_dom()
    plaque = by_id(root, "hero-plaque")
    caption = by_id(root, "hero-caption")
    kids = plaque.elements()
    assert caption.parent is plaque and caption.tag == "p" and caption.has("hidden") and caption.text().strip() == ""
    assert kids.index(caption) == kids.index(by_id(root, "hero-figures")) + 1
    assert strip_js_comments(read_asset("js/render.js")).count('showText("hero-caption", data.hero_caption);') == 1
