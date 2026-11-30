"""Tests for crypt/export.py (the Export_Builder).

Layout of this file: shared helpers first, then one section per property, in
property order of the crypt-dashboard design. Later tasks append sections at
the end. All data is synthetic, `RELIQUARY_HOME` always points under tmp_path
(through `scratch_store`), and nothing touches the real ~/.reliquary.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import replace
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import crypt_helpers as helpers
from reliquary import manifest as manifest_mod
from reliquary import store
from reliquary.crypt import auth, export, redact, view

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


# ---------------------------------------------------------------------------
# Property 38: Exported Grave data is field-faithful, modulo redaction and source
# ---------------------------------------------------------------------------

# Two workspaces where one is a sibling-prefix of the other, so a wrong
# workspace filter or a non-boundary redaction would show up.
_WS_MAIN = "/reliquary-synthetic/ws"
_WS_SIBLING = "/reliquary-synthetic/ws-old"


def _expected_detail(m, redact_enabled: bool) -> dict:
    """What the export must hold for one Manifest, computed from the view and redact modules."""
    present = {c.digest: store.blob_exists(c.digest) for c in m.captured_files}
    detail = view.to_grave_detail(m, blob_present=present)
    if redact_enabled:
        detail = redact.apply(detail, m.workspace)
    return json.loads(json.dumps(detail))


def _mention_workspace(m):
    """Put the Manifest's own workspace into fields that redaction must rewrite."""
    ws = m.workspace
    return replace(
        m,
        git_root=ws,
        base_cwd=ws + "/sub",
        effective_cwd=ws + "/sub/deeper",
        warnings=list(m.warnings) + [f"synthetic note about {ws}/file.txt and {ws}-other/x"],
    )


@st.composite
def _fidelity_cases(draw):
    manifests = draw(
        helpers.manifest_lists(
            min_size=0,
            max_size=4,
            workspaces=[_WS_MAIN, _WS_SIBLING],
            with_restore_records=True,
        )
    )
    manifests = [_mention_workspace(m) if draw(st.booleans()) else m for m in manifests]
    return manifests


# Feature: crypt-dashboard, Property 38: Exported Grave data is field-faithful, modulo redaction and source
@EXPORT_SETTINGS
@given(
    manifests=_fidelity_cases(),
    source=st.sampled_from(["store", "store_ws", "dir", "dir_ws"]),
    redact_enabled=st.booleans(),
)
def test_export_grave_data_is_field_faithful(tmp_path, capsys, manifests, source, redact_enabled):
    """**Validates: Requirements 17.4, 17.7, 17.8, 19.7**"""
    with helpers.scratch_store(tmp_path) as synth:
        from_dir = source.startswith("dir")
        scoped = source.endswith("_ws")
        manifests_dir = None
        if from_dir:
            manifests_dir = synth.root / "manifests_src"
            manifests_dir.mkdir()
            for m in manifests:
                (manifests_dir / f"{m.event_id}.json").write_text(
                    manifest_mod.to_json(m), encoding="utf-8"
                )
            # A decoy in the Store that a --manifests-dir export must ignore.
            decoy = synth.add_grave({"decoy.txt": b"synthetic decoy"})
        else:
            for m in manifests:
                synth.write_manifest(m)
            decoy = None

        selected = [m for m in manifests if not scoped or m.workspace == _WS_MAIN]
        dest = synth.root / "export"
        capsys.readouterr()

        summary = export.build(
            dest,
            workspace=_WS_MAIN if scoped else None,
            manifests_dir=manifests_dir,
            redact_enabled=redact_enabled,
        )

        assert summary.ok and summary.exit_code == 0
        assert summary.exported_count == len(selected)
        assert summary.redacted is redact_enabled

        written = files_under(dest)
        grave_files = {r for r in written if r.startswith("data/graves/")}
        assert grave_files == {f"data/graves/{m.event_id}.json" for m in selected}
        if decoy is not None:
            assert f"data/graves/{decoy.event_id}.json" not in written

        for m in selected:
            exported = json.loads(written[f"data/graves/{m.event_id}.json"])
            assert exported == _expected_detail(m, redact_enabled), m.event_id

        listing = json.loads(written["data/graves.json"])
        assert listing["redacted"] is redact_enabled
        assert {g["event_id"] for g in listing["graves"]} == {m.event_id for m in selected}
        assert listing["total"] == len(selected)


# ---------------------------------------------------------------------------
# Property 39: Exported blob-presence flags reflect the Store at export time
# ---------------------------------------------------------------------------

# Per file: (blob never written, blob deleted after the Manifest was written).
_file_states = st.tuples(st.booleans(), st.booleans())
_blob_plans = st.lists(st.lists(_file_states, min_size=0, max_size=3), min_size=1, max_size=3)


# Feature: crypt-dashboard, Property 39: Exported blob-presence flags reflect the Store at export time
@EXPORT_SETTINGS
@given(plan=_blob_plans, noise=st.binary(max_size=8))
def test_export_blob_presence_flags_match_store(tmp_path, plan, noise):
    """**Validates: Requirements 17.5**"""
    with helpers.scratch_store(tmp_path) as synth:
        graves = []  # (manifest, [expected present flag per captured file])
        for g, file_states in enumerate(plan):
            files = {f"d{g}/f{j}.bin": b"synthetic-%d-%d-" % (g, j) + noise for j, _ in enumerate(file_states)}
            never = {f"d{g}/f{j}.bin" for j, (missing, _) in enumerate(file_states) if missing}
            m = synth.add_grave(files, missing_blobs=never)
            expected = []
            for j, (missing, deleted) in enumerate(file_states):
                captured = m.captured_files[j]
                if deleted and not missing:
                    # The Blob existed when the Manifest was written, then went away.
                    store.blob_path(captured.digest).unlink()
                expected.append(not missing and not deleted)
            graves.append((m, expected))

        dest = synth.root / "export"
        before = store_snapshot_files(synth.home)
        summary = export.build(dest)
        assert summary.ok

        written = files_under(dest)
        for m, expected in graves:
            exported = json.loads(written[f"data/graves/{m.event_id}.json"])
            entries = exported["captured_files"]
            assert len(entries) == len(m.captured_files) == len(expected)
            for entry, captured, want in zip(entries, m.captured_files, expected):
                assert entry["path"] == captured.path
                assert entry["blob_present"] is want
                assert entry["blob_present"] is store.blob_exists(captured.digest)
                label = view.LABEL_STORED_COPY_PRESENT if want else view.LABEL_STORED_COPY_MISSING
                assert entry["stored_copy_label"] == label
            assert exported["export"] is True
            assert exported["export_target_note"] == view.EXPORT_TARGET_NOT_CHECKED
            assert exported["raise_control"]["disabled"] is True

        # Reading presence changed nothing in the Store.
        assert store_snapshot_files(synth.home) == before


def store_snapshot_files(home: Path) -> dict[str, bytes]:
    """Bytes of every file under the Store, for before and after comparisons."""
    return helpers.store_snapshot(home) if Path(home).exists() else {}


# ---------------------------------------------------------------------------
# Property 40: An unsafe export destination is always refused before any write
# ---------------------------------------------------------------------------


def tree_snapshot(root: Path) -> dict[str, object]:
    """Every entry under root: file bytes, "dir" for directories, link target for symlinks.

    Includes empty directories, so a directory created by mistake shows up. The
    root itself is recorded too (None when it does not exist).
    """
    root = Path(root)
    snap: dict[str, object] = {".": None}
    if root.is_symlink():
        snap["."] = ("link", os.readlink(root))
    elif root.is_file():
        snap["."] = root.read_bytes()
    elif root.is_dir():
        snap["."] = "dir"
    else:
        return snap
    if root.is_dir() and not root.is_symlink():
        for p in sorted(root.rglob("*")):
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                snap[rel] = ("link", os.readlink(p))
            elif p.is_dir():
                snap[rel] = "dir"
            else:
                snap[rel] = p.read_bytes()
    return snap


_flat_names = st.sets(
    st.text(alphabet="abcdefghij0123456789_", min_size=1, max_size=6).map(lambda s: s + ".txt"),
    min_size=1,
    max_size=4,
)
_UNSAFE_KINDS = [
    "non_empty_no_marker",
    "only_empty_subdir",
    "store_root",
    "store_new_subdir",
    "store_manifests_dir",
    "store_via_symlink",
    "file_as_dest",
]


# Feature: crypt-dashboard, Property 40: An unsafe export destination is always refused before any write
@EXPORT_SETTINGS
@given(
    kind=st.sampled_from(_UNSAFE_KINDS),
    names=_flat_names,
    content=st.binary(max_size=16),
    n_graves=st.integers(min_value=1, max_value=2),
    with_workspace=st.booleans(),
)
def test_unsafe_export_destination_is_refused_before_any_write(
    tmp_path, capsys, kind, names, content, n_graves, with_workspace
):
    """**Validates: Requirements 17.9, 17.13**"""
    with helpers.scratch_store(tmp_path) as synth:
        for i in range(n_graves):
            synth.add_grave({f"keep{i}.txt": b"synthetic-%d-" % i + content})

        if kind == "non_empty_no_marker":
            dest = synth.root / "elsewhere"
            dest.mkdir()
            for name in sorted(names):
                (dest / name).write_bytes(content)
        elif kind == "only_empty_subdir":
            dest = synth.root / "elsewhere"
            (dest / "inner").mkdir(parents=True)
        elif kind == "store_root":
            dest = synth.home
        elif kind == "store_new_subdir":
            dest = synth.home / "export-here"
        elif kind == "store_manifests_dir":
            dest = synth.home / "manifests"
        elif kind == "store_via_symlink":
            link = synth.root / "link_to_store"
            link.symlink_to(synth.home / "fresh-subdir")
            dest = link
        else:  # file_as_dest
            dest = synth.root / "dest_is_a_file"
            dest.write_bytes(content)

        resolved = Path(os.path.realpath(dest))
        root_before = tree_snapshot(synth.root)
        dest_before = tree_snapshot(dest)
        store_before = tree_snapshot(synth.home)
        capsys.readouterr()

        summary = export.build(dest, workspace=str(synth.workspace) if with_workspace else None)
        captured = capsys.readouterr()

        # Nothing was written anywhere: not in the destination, not in the Store.
        assert tree_snapshot(dest) == dest_before
        assert tree_snapshot(synth.home) == store_before
        assert tree_snapshot(synth.root) == root_before

        # The result says so, and the error names the directory on stderr only.
        assert summary.ok is False
        assert summary.exit_code != 0
        assert summary.exported_count == 0
        assert str(resolved) in captured.err
        assert "error" in captured.err.lower()
        assert str(resolved) in (summary.error or "")
        assert captured.out == ""
