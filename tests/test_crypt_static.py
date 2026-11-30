"""Static checks for the crypt front end and the strings the crypt emits.

Sections are appended by later tasks. Shared helpers live at the top.

Rules for this file: synthetic data only, RELIQUARY_HOME never points at the
real store, and no em or en dash appears anywhere in it. The two dash
characters are built from code points below.
"""

from __future__ import annotations

import ast
import importlib
import re
import sys
from pathlib import Path
from typing import Any, Iterator

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parent))

from reliquary import manifest as manifest_mod  # noqa: E402
from reliquary.crypt import view  # noqa: E402

import strategies as core  # noqa: E402

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

CRYPT_ROOT = Path(__file__).resolve().parent.parent / "src" / "reliquary" / "crypt"
STATIC_ROOT = CRYPT_ROOT / "static"
THEME_CSS = STATIC_ROOT / "css" / "theme.css"
INDEX_HTML = STATIC_ROOT / "index.html"
JS_MODULES = ("api.js", "data.js", "render.js", "app.js")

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
