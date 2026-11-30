"""Tests for crypt/export.py (the Export_Builder).

Layout of this file: shared helpers first, then one section per property, in
property order of the crypt-dashboard design. Later tasks append sections at
the end. All data is synthetic, `RELIQUARY_HOME` always points under tmp_path
(through `scratch_store`), and nothing touches the real ~/.reliquary.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import crypt_helpers as helpers
from reliquary.crypt import auth, export

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

# Small examples keep the file fast. Each example builds its own tmp Store.
EXPORT_SETTINGS = settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)

STATIC_ROOT = Path(export.__file__).resolve().parent / "static"

_CONFIG_RE = re.compile(
    r'<script id="reliquary-config" type="application/json">(.*?)</script>',
    re.DOTALL,
)
EXPECTED_CONFIG = '{"mode":"export","data_base":"data"}'


def package_static_files() -> set[str]:
    """Export-relative paths the builder should copy from the package static dir."""
    found: set[str] = set()
    for path in STATIC_ROOT.rglob("*"):
        rel = path.relative_to(STATIC_ROOT)
        if not path.is_file() or any(p.startswith(".") or p == "__pycache__" for p in rel.parts):
            continue
        if rel.as_posix() == "index.html":
            found.add("index.html")
        else:
            found.add("static/" + rel.as_posix())
    return found


def files_under(root: Path) -> dict[str, bytes]:
    """Relative posix path to bytes for every regular file under root."""
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# ---------------------------------------------------------------------------
# Property 37: Export site structure is complete for any manifest set
# ---------------------------------------------------------------------------

_SECRET_BYTES = st.binary(min_size=8, max_size=16).map(lambda b: b"RQ-SYNTH-SECRET-" + b)


# Feature: crypt-dashboard, Property 37: Export site structure is complete for any manifest set
@EXPORT_SETTINGS
@given(
    manifests=helpers.manifest_lists(min_size=0, max_size=4),
    secret=_SECRET_BYTES,
    with_real_blob=st.booleans(),
)
def test_export_site_structure_is_complete(tmp_path, manifests, secret, with_real_blob):
    """**Validates: Requirements 17.2, 17.6**"""
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        expected_ids = {m.event_id for m in manifests}
        if with_real_blob:
            real = synth.add_grave({"notes/keep.txt": secret})
            expected_ids.add(real.event_id)
        token = auth.new_session_token()
        dest = synth.root / "export"

        summary = export.build(dest)

        assert summary.ok and summary.exit_code == 0
        assert summary.exported_count == len(expected_ids)
        assert summary.skipped_count == 0

        written = files_under(dest)
        marker_rel = export.EXPORT_MARKER_NAME

        # index.html and every bundled static asset are present.
        for rel in package_static_files():
            assert rel in written, rel
        assert "index.html" in written
        # Every JS file the package ships (the set grows as the front end lands)
        # is covered by the loop above; here check the css and js trees directly.
        assert "static/css/theme.css" in written
        packaged_js = {r for r in package_static_files() if r.startswith("static/js/")}
        assert packaged_js <= set(written)

        # The config script is exactly the export config.
        page = written["index.html"].decode("utf-8")
        match = _CONFIG_RE.search(page)
        assert match is not None and match.group(1) == EXPECTED_CONFIG

        # One grave file per manifest, named by event id, and nothing else in data/graves.
        grave_files = {
            r for r in written if r.startswith("data/graves/") and r.endswith(".json")
        }
        assert grave_files == {f"data/graves/{eid}.json" for eid in expected_ids}
        for eid in expected_ids:
            detail = json.loads(written[f"data/graves/{eid}.json"])
            assert detail["event_id"] == eid

        # The list file carries export metadata and a total equal to the manifest count.
        listing = json.loads(written["data/graves.json"])
        assert listing["total"] == len(expected_ids)
        assert len(listing["graves"]) == len(expected_ids)
        assert {g["event_id"] for g in listing["graves"]} == expected_ids
        assert listing["redacted"] is True
        assert listing["skipped_count"] == 0
        assert isinstance(listing["export_time"], str) and listing["export_time"].endswith("Z")

        # Allowed file set: assets, list file, grave files, marker. Nothing else
        # (no Blob copy, no temp files).
        expected_files = (
            package_static_files()
            | {"data/graves.json"}
            | {f"data/graves/{eid}.json" for eid in expected_ids}
            | {marker_rel}
        )
        assert set(written) == expected_files

        # The marker lists exactly the files the builder wrote (itself excluded).
        marker = json.loads(written[marker_rel])
        assert set(marker["files"]) == set(written) - {marker_rel}
        assert marker["redacted"] is True

        # No Blob bytes and no session token anywhere in the export.
        for rel, data in written.items():
            assert secret not in data, rel
            assert token.encode("utf-8") not in data, rel
            if rel.startswith("data/") or rel == marker_rel:
                assert b"session_token" not in data, rel
