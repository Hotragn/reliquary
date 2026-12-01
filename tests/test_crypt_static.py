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
from pathlib import Path
from datetime import datetime, timezone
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
