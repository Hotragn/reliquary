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
import stat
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


def _all_json_keys(node) -> set[str]:
    """Every dict key at any depth in a parsed JSON value."""
    keys: set[str] = set()
    if isinstance(node, dict):
        for k, v in node.items():
            keys.add(k)
            keys |= _all_json_keys(v)
    elif isinstance(node, list):
        for v in node:
            keys |= _all_json_keys(v)
    return keys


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
                # A recorded command may legitimately contain the text
                # "session_token", so check JSON keys, not raw substrings.
                assert "session_token" not in _all_json_keys(json.loads(data)), rel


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


# ---------------------------------------------------------------------------
# Property 41: A second export converges exactly to the current manifest set
# ---------------------------------------------------------------------------

# Files a user (not the builder) might leave in an export directory. None of
# these names is ever written by the builder, so none is in the marker.
_FOREIGN_NAMES = [
    "notes.txt",
    "data/graves/foreign.json",
    "static/js/foreign.js",
    "custom/dir/keep.bin",
]


@st.composite
def _reexport_cases(draw):
    ms = draw(helpers.manifest_lists(min_size=0, max_size=5))
    n = len(ms)
    mask = st.lists(st.booleans(), min_size=n, max_size=n)
    return {
        "manifests": ms,
        "first": draw(mask),
        "second": draw(mask),
        "mutated": draw(mask),
        "foreign": draw(
            st.dictionaries(st.sampled_from(_FOREIGN_NAMES), st.binary(max_size=12), max_size=4)
        ),
        "redact_enabled": draw(st.booleans()),
    }


def _normalise_export_file(rel: str, data: bytes) -> object:
    """Bytes of an export file, with the export time removed from the two files that carry it."""
    if rel in ("data/graves.json", export.EXPORT_MARKER_NAME):
        parsed = json.loads(data)
        parsed.pop("export_time", None)
        return parsed
    return data


# Feature: crypt-dashboard, Property 41: A second export converges exactly to the current manifest set
@EXPORT_SETTINGS
@given(case=_reexport_cases())
def test_second_export_converges_to_current_manifest_set(tmp_path, case):
    """**Validates: Requirements 17.10**"""
    ms = case["manifests"]
    redact_enabled = case["redact_enabled"]
    foreign = case["foreign"]
    with helpers.scratch_store(tmp_path) as synth:
        for m, was_in in zip(ms, case["first"]):
            if was_in:
                synth.write_manifest(m)
        dest = synth.root / "export"

        first_summary = export.build(dest, redact_enabled=redact_enabled)
        assert first_summary.ok
        first_files = files_under(dest)
        for m, was_in in zip(ms, case["first"]):
            assert (f"data/graves/{m.event_id}.json" in first_files) is was_in

        # Files the builder did not write.
        for rel, data in foreign.items():
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

        # Change the manifest set: remove some, add some, change some that stay.
        current_ids = set()
        for m, was_in, now_in, mutated in zip(ms, case["first"], case["second"], case["mutated"]):
            if was_in and not now_in:
                manifest_mod.manifest_path(m.event_id).unlink()
            elif now_in:
                synth.write_manifest(replace(m, command=m.command + " --changed") if mutated else m)
                current_ids.add(m.event_id)

        second_summary = export.build(dest, redact_enabled=redact_enabled)
        assert second_summary.ok
        assert second_summary.exported_count == len(current_ids)

        second_files = files_under(dest)

        # Files outside the marker are untouched.
        for rel, data in foreign.items():
            assert second_files[rel] == data, rel

        # Stale grave files are gone, current ones are there.
        for m, was_in, now_in in zip(ms, case["first"], case["second"]):
            rel = f"data/graves/{m.event_id}.json"
            assert (rel in second_files) is now_in, rel
            if was_in and not now_in:
                assert rel in first_files

        # Everything the builder owns equals a fresh export of the new set.
        fresh_dest = synth.root / "fresh"
        assert export.build(fresh_dest, redact_enabled=redact_enabled).ok
        fresh_files = files_under(fresh_dest)
        mine = {rel: data for rel, data in second_files.items() if rel not in foreign}
        assert set(mine) == set(fresh_files)
        for rel in fresh_files:
            assert _normalise_export_file(rel, mine[rel]) == _normalise_export_file(
                rel, fresh_files[rel]
            ), rel


# ---------------------------------------------------------------------------
# Property 42: A corrupted Manifest is reported, not fatal, during export
# ---------------------------------------------------------------------------

_CORRUPT_TEXTS = [
    "",
    "{",
    "[]",
    "null",
    "not json at all",
    "{}",
    '{"schema_version": 999}',
    '{"event_id": 5}',
    "MISMATCH",  # replaced by a valid Manifest saved under the wrong file name
]


@st.composite
def _corrupt_cases(draw):
    manifests = draw(
        helpers.manifest_lists(
            min_size=0, max_size=3, workspaces=[_WS_MAIN, _WS_SIBLING]
        )
    )
    corrupt = draw(
        st.lists(
            st.tuples(
                st.text(alphabet="0123456789abcdef", min_size=1, max_size=8).map(
                    lambda s: "corrupt" + s
                ),
                st.sampled_from(_CORRUPT_TEXTS),
            ),
            min_size=1,
            max_size=3,
            unique_by=lambda t: t[0],
        )
    )
    return manifests, corrupt


# Feature: crypt-dashboard, Property 42: A corrupted Manifest is reported, not fatal, during export
@EXPORT_SETTINGS
@given(
    case=_corrupt_cases(),
    source=st.sampled_from(["store", "store_ws", "dir", "dir_ws"]),
    redact_enabled=st.booleans(),
)
def test_corrupt_manifest_is_reported_and_export_continues(
    tmp_path, capsys, case, source, redact_enabled
):
    """**Validates: Requirements 17.11**"""
    manifests, corrupt = case
    with helpers.scratch_store(tmp_path) as synth:
        from_dir = source.startswith("dir")
        scoped = source.endswith("_ws")
        texts = []
        for name, text in corrupt:
            if text == "MISMATCH":
                text = manifest_mod.to_json(manifests[0]) if manifests else "{"
            texts.append((name, text))

        if from_dir:
            manifests_dir = synth.root / "manifests_src"
            manifests_dir.mkdir()
            for m in manifests:
                (manifests_dir / f"{m.event_id}.json").write_text(
                    manifest_mod.to_json(m), encoding="utf-8"
                )
            for name, text in texts:
                (manifests_dir / f"{name}.json").write_text(text, encoding="utf-8")
            where = manifests_dir
        else:
            manifests_dir = None
            for m in manifests:
                synth.write_manifest(m)
            for name, text in texts:
                synth.write_corrupt_manifest(name, text)
            where = store.manifests_dir()

        valid = [m for m in manifests if not scoped or m.workspace == _WS_MAIN]
        dest = synth.root / "export"
        capsys.readouterr()

        summary = export.build(
            dest,
            workspace=_WS_MAIN if scoped else None,
            manifests_dir=manifests_dir,
            redact_enabled=redact_enabled,
        )
        err_lines = capsys.readouterr().err.splitlines()

        # Not fatal: the export succeeds and the counts add up.
        assert summary.ok and summary.exit_code == 0
        assert summary.exported_count == len(valid)
        assert summary.skipped_count == len(texts)

        # Each unparsable file is named with its path and a non-empty reason on stderr.
        for name, _ in texts:
            path = str(where / f"{name}.json")
            prefix = f"skipped manifest {path}: "
            assert any(
                line.startswith(prefix) and line[len(prefix):].strip() for line in err_lines
            ), path

        # Every remaining grave is exported, and nothing else.
        written = files_under(dest)
        grave_files = {r for r in written if r.startswith("data/graves/")}
        assert grave_files == {f"data/graves/{m.event_id}.json" for m in valid}
        listing = json.loads(written["data/graves.json"])
        assert listing["skipped_count"] == len(texts)
        assert listing["total"] == len(valid)
        assert {g["event_id"] for g in listing["graves"]} == {m.event_id for m in valid}
        for name, _ in texts:
            assert f"data/graves/{name}.json" not in written
            assert str(where / f"{name}.json").encode("utf-8") not in b"".join(written.values())


# ---------------------------------------------------------------------------
# Property 43: Export never mutates the Store
# ---------------------------------------------------------------------------


def full_snapshot(root: Path) -> dict[str, object]:
    """Every entry under root with bytes, permission bits and mtime, for a no-change check.

    Files: bytes, mode and mtime. Directories: mode and mtime. Symlinks: target.
    A root that does not exist is recorded as None, so creating the Store shows up.
    """
    root = Path(root)

    def entry(path: Path) -> object:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            return ("link", os.readlink(path))
        mode = stat.S_IMODE(info.st_mode)
        if stat.S_ISDIR(info.st_mode):
            return ("dir", mode, info.st_mtime_ns)
        return ("file", mode, info.st_mtime_ns, path.read_bytes())

    if not os.path.lexists(root):
        return {".": None}
    snap: dict[str, object] = {".": entry(root)}
    if root.is_dir() and not root.is_symlink():
        for p in sorted(root.rglob("*")):
            snap[p.relative_to(root).as_posix()] = entry(p)
    return snap


_real_graves = st.lists(
    st.dictionaries(
        st.sampled_from(["a.txt", "b/c.bin", "d/e/f.dat"]),
        st.binary(max_size=24),
        min_size=0,
        max_size=3,
    ),
    min_size=0,
    max_size=2,
)


# Feature: crypt-dashboard, Property 43: Export never mutates the Store
@EXPORT_SETTINGS
@given(
    manifests=helpers.manifest_lists(
        min_size=0, max_size=3, workspaces=[_WS_MAIN, _WS_SIBLING], with_restore_records=True
    ),
    real_graves=_real_graves,
    with_missing_blob=st.booleans(),
    with_corrupt=st.booleans(),
    source=st.sampled_from(["store", "workspace", "manifests_dir_store", "manifests_dir_copy"]),
    redact_enabled=st.booleans(),
)
def test_export_never_mutates_the_store(
    tmp_path, manifests, real_graves, with_missing_blob, with_corrupt, source, redact_enabled
):
    """**Validates: Requirements 17.12**"""
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        for i, files in enumerate(real_graves):
            missing = set(files) if (with_missing_blob and i == 0) else set()
            synth.add_grave(files, missing_blobs=missing, workspace=_WS_MAIN if i % 2 else None)
        if with_corrupt:
            synth.write_corrupt_manifest("corrupt0", "{")

        manifests_dir = None
        workspace = None
        if source == "workspace":
            workspace = _WS_MAIN
        elif source == "manifests_dir_store":
            manifests_dir = store.manifests_dir()
        elif source == "manifests_dir_copy":
            manifests_dir = synth.root / "manifests_copy"
            manifests_dir.mkdir()
            for m in manifests:
                (manifests_dir / f"{m.event_id}.json").write_text(
                    manifest_mod.to_json(m), encoding="utf-8"
                )

        dest = synth.root / "export"
        before = full_snapshot(synth.home)

        summary = export.build(
            dest,
            workspace=workspace,
            manifests_dir=manifests_dir,
            redact_enabled=redact_enabled,
        )

        assert summary.ok
        assert full_snapshot(synth.home) == before


# ---------------------------------------------------------------------------
# Property 44: Export completion summary is accurate
# ---------------------------------------------------------------------------
#
# export.py has no summary formatter: the one-line text is printed by the CLI
# (task 8.1). These tests cover the ExportSummary fields only, checked against
# what the run actually wrote and reported.

_SKIPPED_LINE = re.compile(r"^skipped manifest ")


# Feature: crypt-dashboard, Property 44: Export completion summary is accurate
@EXPORT_SETTINGS
@given(
    manifests=helpers.manifest_lists(min_size=0, max_size=4, workspaces=[_WS_MAIN, _WS_SIBLING]),
    n_corrupt=st.integers(min_value=0, max_value=3),
    source=st.sampled_from(["store", "store_ws", "dir", "dir_ws"]),
    redact_enabled=st.booleans(),
    dotted_dest=st.booleans(),
)
def test_export_summary_matches_what_was_written(
    tmp_path, capsys, manifests, n_corrupt, source, redact_enabled, dotted_dest
):
    """**Validates: Requirements 17.14**"""
    with helpers.scratch_store(tmp_path) as synth:
        from_dir = source.startswith("dir")
        scoped = source.endswith("_ws")
        corrupt_names = [f"corrupt{i}" for i in range(n_corrupt)]
        manifests_dir = None
        if from_dir:
            manifests_dir = synth.root / "manifests_src"
            manifests_dir.mkdir()
            for m in manifests:
                (manifests_dir / f"{m.event_id}.json").write_text(
                    manifest_mod.to_json(m), encoding="utf-8"
                )
            for name in corrupt_names:
                (manifests_dir / f"{name}.json").write_text("{", encoding="utf-8")
        else:
            for m in manifests:
                synth.write_manifest(m)
            for name in corrupt_names:
                synth.write_corrupt_manifest(name, "{")

        selected = [m for m in manifests if not scoped or m.workspace == _WS_MAIN]
        if dotted_dest:
            (synth.root / "side").mkdir()
            dest = synth.root / "side" / ".." / "export"
        else:
            dest = synth.root / "export"
        capsys.readouterr()

        summary = export.build(
            dest,
            workspace=_WS_MAIN if scoped else None,
            manifests_dir=manifests_dir,
            redact_enabled=redact_enabled,
        )
        err_lines = capsys.readouterr().err.splitlines()

        assert summary.ok is True and summary.error is None and summary.exit_code == 0

        # dest is the resolved directory that was actually written.
        assert summary.dest == Path(os.path.realpath(dest))
        written = files_under(summary.dest)
        assert export.EXPORT_MARKER_NAME in written

        # exported_count equals the Grave files on disk and the list file total.
        grave_files = {r for r in written if r.startswith("data/graves/")}
        assert summary.exported_count == len(grave_files) == len(selected)
        listing = json.loads(written["data/graves.json"])
        assert summary.exported_count == listing["total"] == len(listing["graves"])

        # skipped_count equals the files reported as skipped on stderr and in the list file.
        reported = [line for line in err_lines if _SKIPPED_LINE.match(line)]
        assert summary.skipped_count == len(reported) == n_corrupt
        assert summary.skipped_count == listing["skipped_count"]

        # redacted equals the flag that was applied and recorded.
        assert summary.redacted is redact_enabled
        assert listing["redacted"] is redact_enabled
        assert json.loads(written[export.EXPORT_MARKER_NAME])["redacted"] is redact_enabled


# Feature: crypt-dashboard, Property 44: Export completion summary is accurate
@EXPORT_SETTINGS
@given(
    names=_flat_names,
    n_graves=st.integers(min_value=0, max_value=2),
    redact_enabled=st.booleans(),
)
def test_refused_export_summary_reports_nothing_exported(
    tmp_path, capsys, names, n_graves, redact_enabled
):
    """**Validates: Requirements 17.14**"""
    with helpers.scratch_store(tmp_path) as synth:
        for i in range(n_graves):
            synth.add_grave({f"keep{i}.txt": b"synthetic-%d" % i})
        dest = synth.root / "elsewhere"
        dest.mkdir()
        for name in sorted(names):
            (dest / name).write_bytes(b"synthetic")
        before = tree_snapshot(dest)
        capsys.readouterr()

        summary = export.build(dest, redact_enabled=redact_enabled)
        capsys.readouterr()

        assert summary.ok is False and summary.exit_code != 0
        assert summary.dest == Path(os.path.realpath(dest))
        assert summary.exported_count == 0
        assert summary.skipped_count == 0
        assert summary.redacted is redact_enabled
        assert tree_snapshot(dest) == before


# ---------------------------------------------------------------------------
# Property 50: The redaction note is printed if and only if the command contains the prefix
# ---------------------------------------------------------------------------

_NOTE_LINE = re.compile(
    r"^Note: commands are exported as recorded and may contain absolute paths "
    r"\(event id (?P<event_id>.+)\)\.$"
)


@st.composite
def _prefix_and_command(draw):
    """A prefix and a command built from pieces that include the prefix, a sibling and noise."""
    pair = draw(helpers.prefix_pairs())
    pieces = st.one_of(
        st.text(alphabet="abc xyz-_", max_size=6),
        st.sampled_from(
            [
                pair.prefix,
                pair.prefix + "/sub/file.txt",
                pair.sibling,
                pair.sibling + "/file.txt",
                "/unrelated/place",
                "rm -rf ",
                " && ",
            ]
        ),
    )
    command = "".join(draw(st.lists(pieces, min_size=0, max_size=5)))
    return pair, command


# Feature: crypt-dashboard, Property 50: The redaction note is printed if and only if the command contains the prefix
@EXPORT_SETTINGS
@given(case=_prefix_and_command(), swap=st.booleans())
def test_command_mentions_prefix_is_a_plain_substring_test(case, swap):
    """**Validates: Requirements 19.4**"""
    pair, command = case
    prefix = pair.sibling if swap else pair.prefix
    # Documented behavior: a plain substring test, not boundary-aware. A command
    # that only names a longer sibling path still contains the shorter prefix.
    assert redact.command_mentions_prefix(command, prefix) is (prefix in command)
    # Trailing separators on the prefix are ignored.
    assert redact.command_mentions_prefix(command, prefix + "/") is (prefix in command)
    # An empty or separator-only prefix never matches, and a non-string command never matches.
    assert redact.command_mentions_prefix(command, "") is False
    assert redact.command_mentions_prefix(command, "/") is False
    assert redact.command_mentions_prefix(None, prefix) is False
    assert redact.command_mentions_prefix(123, prefix) is False


def test_command_mentions_prefix_sibling_examples():
    """**Validates: Requirements 19.4**"""
    assert redact.command_mentions_prefix("rm -rf /home/user/x", "/home/user") is True
    # The sibling path contains the shorter prefix as a substring, so this is True by design.
    assert redact.command_mentions_prefix("rm -rf /home/username/x", "/home/user") is True
    # The longer prefix is not inside a command that names only the shorter path.
    assert redact.command_mentions_prefix("rm -rf /home/user/x", "/home/username") is False
    assert redact.command_mentions_prefix("rm -rf relative/path", "/home/user") is False


@st.composite
def _note_cases(draw):
    pair = draw(helpers.prefix_pairs())
    base = draw(helpers.manifest_lists(min_size=0, max_size=4))
    pool = [pair.prefix, pair.sibling, "/reliquary-synthetic/other"]
    pieces = st.one_of(
        st.text(alphabet="abc xyz-_", max_size=5),
        st.sampled_from(
            [
                pair.prefix,
                pair.prefix + "/a.txt",
                pair.sibling,
                pair.sibling + "/b.txt",
                "/reliquary-synthetic/other",
                "git clean -fd ",
            ]
        ),
    )
    out = []
    for m in base:
        workspace = draw(st.sampled_from(pool))
        command = "".join(draw(st.lists(pieces, min_size=0, max_size=4)))
        out.append(replace(m, workspace=workspace, command=command))
    return out


# Feature: crypt-dashboard, Property 50: The redaction note is printed if and only if the command contains the prefix
@EXPORT_SETTINGS
@given(manifests=_note_cases())
def test_build_prints_note_exactly_for_commands_containing_their_own_prefix(tmp_path, capsys, manifests):
    """**Validates: Requirements 19.4**"""
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        expected = {m.event_id for m in manifests if m.workspace in m.command}
        # The helper agrees with the substring rule on every manifest.
        for m in manifests:
            assert redact.command_mentions_prefix(m.command, m.workspace) is (m.workspace in m.command)
        capsys.readouterr()

        # Redaction on: one note per such manifest, none for the others.
        summary = export.build(synth.root / "export", redact_enabled=True)
        err = capsys.readouterr().err
        assert summary.ok
        note_ids = [
            mt.group("event_id")
            for mt in (_NOTE_LINE.match(line) for line in err.splitlines())
            if mt is not None
        ]
        assert len(note_ids) == len(set(note_ids))
        assert set(note_ids) == expected
        assert err.count("Note: commands are exported") == len(expected)

        # The command itself is exported as recorded.
        for m in manifests:
            data = json.loads((summary.dest / "data" / "graves" / f"{m.event_id}.json").read_text("utf-8"))
            assert data["command"] == m.command


# ---------------------------------------------------------------------------
# Property 51: Disabling redaction leaves every field unchanged and always warns
# ---------------------------------------------------------------------------

_NO_REDACT_WARNING = "contains absolute workspace paths"


# Feature: crypt-dashboard, Property 51: Disabling redaction leaves every field unchanged and always warns
@EXPORT_SETTINGS
@given(
    manifests=_fidelity_cases(),
    n_corrupt=st.integers(min_value=0, max_value=2),
    repeat=st.booleans(),
)
def test_disabled_redaction_changes_nothing_and_warns_once(tmp_path, capsys, manifests, n_corrupt, repeat):
    """**Validates: Requirements 19.6**"""
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        for i in range(n_corrupt):
            synth.write_corrupt_manifest(f"corrupt{i}", "{")

        dest = synth.root / "export"
        runs = 2 if repeat else 1
        for _ in range(runs):
            capsys.readouterr()
            summary = export.build(dest, redact_enabled=False)
            err_lines = capsys.readouterr().err.splitlines()

            assert summary.ok and summary.redacted is False
            assert summary.exported_count == len(manifests)

            # The warning is printed exactly once per run, whatever the manifest count.
            warnings = [line for line in err_lines if _NO_REDACT_WARNING in line]
            assert len(warnings) == 1
            # With redaction off there is no command note.
            assert not any(line.startswith("Note: commands are exported") for line in err_lines)

            # Every exported field equals the unredacted view model output.
            written = files_under(summary.dest)
            for m in manifests:
                exported = json.loads(written[f"data/graves/{m.event_id}.json"])
                assert exported == _expected_detail(m, False), m.event_id
                assert exported["workspace"] == m.workspace
            listing = json.loads(written["data/graves.json"])
            assert listing["redacted"] is False
            assert json.loads(written[export.EXPORT_MARKER_NAME])["redacted"] is False


# Feature: crypt-dashboard, Property 51: Disabling redaction leaves every field unchanged and always warns
@EXPORT_SETTINGS
@given(manifests=_fidelity_cases())
def test_enabled_redaction_never_prints_the_no_redact_warning(tmp_path, capsys, manifests):
    """**Validates: Requirements 19.6**"""
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        capsys.readouterr()
        summary = export.build(synth.root / "export", redact_enabled=True)
        err = capsys.readouterr().err
        assert summary.ok and summary.redacted is True
        assert _NO_REDACT_WARNING not in err


# ---------------------------------------------------------------------------
# Task 12.1: banner text, epitaph, recorded comparison, raw timestamps
# (Properties 66 to 68)
# ---------------------------------------------------------------------------

_BANNER = "Read-only replay of real recorded trials. Nothing runs or restores in your browser."


def _export_manifests(tmp_path, manifests, redact_enabled):
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        dest = synth.root / "export"
        summary = export.build(dest, redact_enabled=redact_enabled)
        assert summary.ok
        return files_under(dest)


# Feature: crypt-dashboard, Property 66: The export banner text is written once, from view.py, into graves.json
@EXPORT_SETTINGS
@given(
    manifests=helpers.manifest_lists(max_size=3),
    redact_enabled=st.booleans(),
)
def test_graves_json_carries_the_exact_banner_text(tmp_path, capsys, manifests, redact_enabled):
    """**Validates: Requirements 23.1, 23.3, 23.5**"""
    written = _export_manifests(tmp_path, manifests, redact_enabled)
    listing = json.loads(written["data/graves.json"])
    assert view.EXPORT_BANNER_TEXT == _BANNER
    assert listing["banner_text"] == _BANNER
    assert "\u2014" not in listing["banner_text"] and "\u2013" not in listing["banner_text"]
    # The export time and the redaction statement stay in the same data, for the same banner.
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|\+00:00)", listing["export_time"])
    assert listing["redacted"] is redact_enabled
    # The text is defined once: no grave file repeats it, and no static asset hard-codes it
    # (the front end renders it from data).
    for rel, data in written.items():
        if rel != "data/graves.json":
            assert _BANNER.encode() not in data, rel


# Feature: crypt-dashboard, Property 67: Exported epitaph, recorded comparison and raw timestamps are faithful
@EXPORT_SETTINGS
@given(
    manifests=helpers.manifest_lists(max_size=3),
    redact_enabled=st.booleans(),
    data=st.data(),
)
def test_exported_graves_carry_epitaph_recorded_comparison_and_raw_times(
    tmp_path, capsys, manifests, redact_enabled, data
):
    """**Validates: Requirements 22.1, 22.10, 24.6**"""
    for m in manifests:
        for record in m.restore_records:
            for entry in record.entries:
                entry.replace_committed_used = data.draw(st.sampled_from([True, False, None]))
                entry.current_file_matches_head = data.draw(st.sampled_from([True, False, None]))
    written = _export_manifests(tmp_path, manifests, redact_enabled)
    listing = json.loads(written["data/graves.json"])
    rows = {g["event_id"]: g for g in listing["graves"]}
    for m in manifests:
        detail = json.loads(written[f"data/graves/{m.event_id}.json"])
        assert detail["epitaph"] == view.epitaph(m) == rows[m.event_id]["epitaph"]
        assert detail["head_note_export"] == view.HEAD_NOTE_EXPORT
        assert "No live comparison was made" in detail["head_note_export"]
        # Times are the raw UTC values as recorded, never reformatted.
        assert detail["created_at"] == m.created_at == rows[m.event_id]["created_at"]
        recorded = [e for r in view._restore_records_newest_first(m.restore_records) for e in r.entries]
        shown = [e for r in detail["restore_records"] for e in r["entries"]]
        assert [r["created_at"] for r in detail["restore_records"]] == [
            r.created_at for r in view._restore_records_newest_first(m.restore_records)
        ]
        assert len(shown) == len(recorded)
        for got, want in zip(shown, recorded):
            # Only the recorded values are shown, as written in the Manifest.
            assert got["replace_committed_used"] is want.replace_committed_used
            assert got["replace_committed_label"] == (
                "Replaced a file that was identical to the last commit"
                if want.replace_committed_used is True
                else None
            )
            assert got["current_file_matches_head"] is want.current_file_matches_head
            assert got["head_label"] == view.head_label(want.current_file_matches_head)
    # No preview exists in an export, so no comparison is made live.
    for rel, raw in written.items():
        if rel.startswith("data/graves/"):
            assert json.loads(raw)["recoverability"] == []


# Feature: crypt-dashboard, Property 68: Exported text holds no dash and no file content
@EXPORT_SETTINGS
@given(contents=st.lists(_SECRET_BYTES, min_size=1, max_size=3, unique=True))
def test_export_with_new_fields_holds_no_file_content_and_no_dash(tmp_path, capsys, contents):
    """**Validates: Requirements 8.4, 23.5, 24.6**"""
    with helpers.scratch_store(tmp_path) as synth:
        synth.add_grave({f"c/f{i}.bin": data for i, data in enumerate(contents)})
        dest = synth.root / "export"
        assert export.build(dest).ok
        written = files_under(dest)
    for rel, raw in written.items():
        if not rel.startswith("data/"):
            continue
        for data in contents:
            assert data not in raw, rel
        text = raw.decode("utf-8")
        assert "\u2014" not in text and "\u2013" not in text, rel


# ===========================================================================
# Task 13: the hero figures in data/graves.json (Property 83)
# ===========================================================================


# Feature: crypt-dashboard, Property 83: Redaction and export keep the new fields
@EXPORT_SETTINGS
@given(manifests=helpers.manifest_lists(min_size=0, max_size=5, with_restore_records=True), redact_enabled=st.booleans())
def test_graves_json_carries_the_hero_figures_for_every_manifest_and_status(tmp_path, manifests, redact_enabled):
    """**Validates: Requirements 25.3, 25.4**"""
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        dest = synth.root / "export"
        summary = export.build(dest, redact_enabled=redact_enabled)
        assert summary.ok
        listing = json.loads((dest / "data" / "graves.json").read_text(encoding="utf-8"))
        assert listing["hero"] == view.hero_figures(manifests)
        assert listing["hero"]["commands_recorded"] == len(manifests) == len(listing["graves"])
        by_status = listing["hero_by_status"]
        assert set(by_status) == {s.value for s in manifest_mod.Status}
        for status in manifest_mod.Status:
            assert by_status[status.value] == view.hero_figures(m for m in manifests if m.status is status)
        assert sum(h["commands_recorded"] for h in by_status.values()) == len(manifests)
        # Every exported row carries the short command computed from the unredacted command.
        by_id = {m.event_id: m for m in manifests}
        for grave in listing["graves"]:
            m = by_id[grave["event_id"]]
            assert grave["short_command"] == view.short_command(m.command, m.pattern_ids)
            assert grave["command"] == m.command
        # Counts only: no path or command text inside the figures.
        assert set(listing["hero"]) == {"commands_recorded", "files_captured", "raised_verified", "not_protected", "hero_text"}


# ===========================================================================
# Task 15: first-time visitor guide (Properties 108 to 110)
# ===========================================================================

from reliquary.manifest import Outcome, RestoreEntry, RestoreRecord, Status  # noqa: E402

NO_STORY_NOTE = "no Grave qualifies for the story"
_NEUTRAL_COMMAND = "git reset --hard HEAD"


def _verified_record(m, restore_id: str, replace_committed: bool, overwrite: bool) -> RestoreRecord:
    """A candidate Restore_Record: one restored_verified entry per captured file."""
    entries = [RestoreEntry(path=c.path, outcome=Outcome.RESTORED_VERIFIED, outcome_reason=None, verified=True) for c in m.captured_files]
    return RestoreRecord(
        restore_id=restore_id,
        created_at=m.created_at,
        overwrite=overwrite,
        requested_paths=None,
        summary={o.value: sum(1 for e in entries if e.outcome is o) for o in Outcome},
        entries=entries,
        replace_committed=replace_committed,
    )


@st.composite
def guide_manifests(draw, min_size: int = 0, max_size: int = 4, workspaces=None, qualify: bool | None = None):
    """Manifest lists where some PROTECTED Graves hold a candidate Restore_Record.

    The command is neutral so that stderr holds only the notes the tests expect.
    `qualify` True forces at least one qualifying Grave, False forces none.
    """
    drawn = draw(
        helpers.manifest_lists(
            min_size=min_size if qualify is not True else max(1, min_size),
            max_size=max_size,
            workspaces=workspaces,
            with_restore_records=True,
            statuses=(Status.PROTECTED,) if qualify is True else tuple(Status),
        )
    )
    out = []
    for index, m in enumerate(drawn):
        m = replace(m, command=_NEUTRAL_COMMAND)
        wants = qualify is True and index == 0 or (qualify is None and draw(st.booleans()))
        if qualify is False:
            m = replace(m, restore_records=[r for r in m.restore_records if not _all_verified(r)])
        elif wants and m.status is Status.PROTECTED and m.captured_files:
            rec = _verified_record(m, f"r{index}", draw(st.booleans()), draw(st.booleans()))
            m = replace(m, restore_records=[*m.restore_records, rec])
        out.append(m)
    return out


def _all_verified(record: RestoreRecord) -> bool:
    return bool(record.entries) and all(e.outcome is Outcome.RESTORED_VERIFIED and e.verified is True for e in record.entries)


def _read_export(dest: Path) -> tuple[dict, list[dict]]:
    listing = json.loads((dest / "data" / "graves.json").read_text(encoding="utf-8"))
    details = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((dest / "data" / "graves").glob("*.json"))]
    return listing, details


# Feature: crypt-dashboard, Property 108: The export carries the Guide_Data faithfully
@EXPORT_SETTINGS
@given(
    manifests=guide_manifests(workspaces=["/synthetic/ws-main", "/synthetic/ws-other"]),
    redact_enabled=st.booleans(),
)
def test_graves_json_carries_the_guide_data_built_from_the_exported_graves(tmp_path, capsys, manifests, redact_enabled):
    """**Validates: Requirements 27.1, 27.3, 27.11, 27.19, 27.20, 27.36**"""
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        dest = synth.root / "export"
        capsys.readouterr()
        summary = export.build(dest, redact_enabled=redact_enabled)
        err_lines = [ln for ln in capsys.readouterr().err.splitlines() if ln.strip()]
        assert summary.ok and summary.exit_code == 0

        listing, details = _read_export(dest)
        assert len(details) == len(manifests)
        # The fixed parts equal the view.py values, whatever the data.
        assert listing["intro"] == view.intro_view()
        assert listing["how_it_works"] == view.how_it_works_view()
        assert listing["glossary"] == view.glossary_view()
        assert listing["footer"] == view.footer_view()
        # The Story and the scope are rebuilt from the exported detail files read back from disk.
        story = view.build_story(details)
        assert listing["story"] == story
        assert listing["scope"] == view.scope_view(details, story)
        assert listing["hero_caption"] == (view.hero_caption(len(details)) if details else None)
        assert set(listing) >= {"intro", "how_it_works", "story", "scope", "hero_caption", "glossary", "footer", "hero", "banner_text"}

        if story is None:
            assert listing["story"] is None and listing["scope"] is None
            # Exactly one qualifying note, and nothing else besides the redaction warning.
            others = [ln for ln in err_lines if not ln.startswith("Warning: this export contains absolute")]
            assert others == [NO_STORY_NOTE]
        else:
            assert NO_STORY_NOTE not in err_lines
            assert story["event_id"] in {d["event_id"] for d in details}
            assert listing["scope"]["texts"]["all"] == f"Showing all {len(details)} graves"
            assert listing["scope"]["texts"]["story"] == f"Showing 1 of {len(details)} graves"

        # The live list response carries the same Glossary.
        live = view.to_grave_list(manifests, None, view.MAX_LIMIT)
        assert live["glossary"] == listing["glossary"]
        assert live["glossary"] is view.glossary_view()
        for key in ("story", "scope", "intro", "how_it_works", "footer", "hero_caption"):
            assert key not in live


# Feature: crypt-dashboard, Property 108: The export carries the Guide_Data faithfully
@EXPORT_SETTINGS
@given(manifests=guide_manifests(min_size=1, qualify=True), redact_enabled=st.booleans())
def test_a_qualifying_grave_gives_a_story_and_a_scope_in_the_export(tmp_path, capsys, manifests, redact_enabled):
    """**Validates: Requirements 27.1, 27.19, 27.20**"""
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        dest = synth.root / "export"
        capsys.readouterr()
        assert export.build(dest, redact_enabled=redact_enabled).ok
        assert NO_STORY_NOTE not in capsys.readouterr().err
        listing, details = _read_export(dest)
        assert listing["story"] is not None and listing["story"] == view.build_story(details)
        assert listing["scope"] == view.scope_view(details, listing["story"])
        assert listing["story"]["result"]["total"] == listing["story"]["result"]["restored"] >= 1


# Feature: crypt-dashboard, Property 108: The export carries the Guide_Data faithfully
@EXPORT_SETTINGS
@given(manifests=guide_manifests(min_size=0, qualify=False))
def test_no_qualifying_grave_gives_null_story_and_scope_and_one_note(tmp_path, capsys, manifests):
    """**Validates: Requirements 27.11, 27.19**"""
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        dest = synth.root / "export"
        capsys.readouterr()
        summary = export.build(dest)
        err_lines = [ln for ln in capsys.readouterr().err.splitlines() if ln.strip()]
        assert summary.ok and summary.exit_code == 0
        listing, _ = _read_export(dest)
        assert listing["story"] is None and listing["scope"] is None
        assert err_lines == [NO_STORY_NOTE]
        # The four other parts are present even for zero Graves.
        for key in ("intro", "how_it_works", "glossary", "footer"):
            assert listing[key]


def _string_leaves(node, path=()):
    """Every (key path, string) of a parsed JSON value. Dict keys are part of the path."""
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _string_leaves(value, path + (key,))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _string_leaves(value, path + (index,))


# The recorded command and the cut of it that the list shows. The Story repeats the command in step 1.
_RECORDED_COMMAND_KEYS = frozenset({"command", "short_command"})


def _is_recorded_command(path: tuple) -> bool:
    if path and path[-1] in _RECORDED_COMMAND_KEYS:
        return True
    # story.steps[0].code is the recorded command of the Story_Grave.
    return len(path) == 4 and path[:2] == ("story", "steps") and path[2] == 0 and path[3] == "code"


def _guide_store(synth, canary: bytes, n_files: int, command_has_prefix: bool):
    """One PROTECTED Grave with absolute paths and canary bytes, one with the prefix in its reasons."""
    prefix = os.path.realpath(synth.workspace)
    files = {f"{prefix}/src/f{i}.txt": canary + str(i).encode() for i in range(n_files)}
    command = f"git reset --hard && echo {prefix}/build" if command_has_prefix else _NEUTRAL_COMMAND
    entries = [RestoreEntry(path=p, outcome=Outcome.RESTORED_VERIFIED, outcome_reason=None, verified=True) for p in files]
    record = RestoreRecord(
        restore_id="r-canary",
        created_at="2026-01-01T00:10:00Z",
        overwrite=False,
        requested_paths=None,
        summary={o.value: sum(1 for e in entries if e.outcome is o) for o in Outcome},
        entries=entries,
    )
    story_grave = synth.add_grave(files, command=command, pattern_ids=["git_reset_hard"], restore_records=[record])
    # A second Grave with the prefix in its Status_Reason, warnings, skipped path and candidates.
    other = synth.add_grave(skipped={f"{prefix}/dist/out.bin": manifest_mod.ReasonCode.TOO_LARGE}, command=_NEUTRAL_COMMAND)
    other = replace(
        other,
        warnings=[f"synthetic note about {prefix}/dist/out.bin"],
        status_reasons=[replace(r, message=f"cannot read {prefix}: denied", detail=f"{prefix}/dist") for r in other.status_reasons],
    )
    synth.write_manifest(other)
    return prefix, story_grave, other


# Feature: crypt-dashboard, Property 109: The Guide_Data holds no file content and no workspace path
@EXPORT_SETTINGS
@given(
    suffix=st.binary(min_size=4, max_size=12).map(bytes.hex),
    n_files=st.integers(1, 3),
    command_has_prefix=st.booleans(),
)
def test_guide_data_has_no_canary_and_no_workspace_prefix_when_redacted(tmp_path, capsys, suffix, n_files, command_has_prefix):
    """**Validates: Requirements 27.20, 27.52**"""
    canary = b"RQ-CANARY-" + suffix.encode()
    with helpers.scratch_store(tmp_path) as synth:
        prefix, story_grave, _ = _guide_store(synth, canary, n_files, command_has_prefix)
        dest = synth.root / "export"
        capsys.readouterr()
        assert export.build(dest, redact_enabled=True).ok
        capsys.readouterr()

        listing, details = _read_export(dest)
        assert listing["story"] is not None and listing["story"]["event_id"] == story_grave.event_id
        leaves = list(_string_leaves(listing))
        assert any(p[:1] == ("story",) for p, _ in leaves)
        for path, text in leaves:
            assert canary.decode() not in text, path
            if not _is_recorded_command(path):
                assert prefix not in text, (path, text)
        # The Story names the files by their redacted paths.
        story_paths = [f["path"] for f in listing["story"]["manifest"]["files"]]
        assert story_paths == [f"<workspace>/src/f{i}.txt" for i in range(n_files)]
        # No exported file at all holds the canary.
        for rel, data in files_under(dest).items():
            assert canary not in data, rel


# Feature: crypt-dashboard, Property 109: The Guide_Data holds no file content and no workspace path
@EXPORT_SETTINGS
@given(suffix=st.binary(min_size=4, max_size=12).map(bytes.hex), n_files=st.integers(1, 3))
def test_the_story_never_holds_the_canary_even_when_redaction_is_off(tmp_path, capsys, suffix, n_files):
    """**Validates: Requirements 27.20, 27.52**"""
    canary = b"RQ-CANARY-" + suffix.encode()
    with helpers.scratch_store(tmp_path) as synth:
        prefix, story_grave, _ = _guide_store(synth, canary, n_files, command_has_prefix=False)
        dest = synth.root / "export"
        capsys.readouterr()
        assert export.build(dest, redact_enabled=False).ok
        capsys.readouterr()
        listing, _ = _read_export(dest)
        story = listing["story"]
        assert story is not None and story["event_id"] == story_grave.event_id
        assert canary.decode() not in json.dumps(listing)
        # Redaction off keeps the recorded absolute paths, so the prefix is expected here.
        assert story["manifest"]["files"][0]["path"].startswith(prefix)
        assert canary.decode() not in json.dumps(story)


# ---------------------------------------------------------------------------
# Task 15.22: Property 110 (no forbidden characters, URLs or out-of-scope words)
# ---------------------------------------------------------------------------

GUIDE_KEYS = ("intro", "how_it_works", "story", "scope", "glossary", "footer")
FORBIDDEN_CHARS = {"em dash": "\u2014", "en dash": "\u2013", "minus sign": "\u2212"}
FORBIDDEN_URL_PARTS = ("http://", "https://", "data:")
FORBIDDEN_WORDS = ("Wet Ink", "team policy", "central audit", "other agents")


def forbidden_hits(text: str) -> list[str]:
    """Names of every forbidden thing in one string. The scanner of Property 110."""
    hits = [name for name, char in FORBIDDEN_CHARS.items() if char in text]
    hits += [part for part in FORBIDDEN_URL_PARTS if part in text]
    lowered = text.lower()
    hits += [word for word in FORBIDDEN_WORDS if word.lower() in lowered]
    return hits


def scan_guide(node, path=()):
    """Every (location, hit) over the keys and the strings of a parsed JSON value."""
    found = []
    if isinstance(node, str):
        found += [(path, hit) for hit in forbidden_hits(node)]
    elif isinstance(node, dict):
        for key, value in node.items():
            found += [(path + (key,), hit) for hit in forbidden_hits(str(key))]
            found += scan_guide(value, path + (key,))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found += scan_guide(value, path + (index,))
    return found


def _ascii(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_./ -]", "x", text)


def _ascii_manifest(m):
    """The same Manifest with a dash-free ASCII command and ASCII paths in the parts the Story reads."""
    records = [
        replace(r, entries=[replace(e, path=_ascii(e.path)) for e in r.entries])
        for r in m.restore_records
    ]
    return replace(
        m,
        command=_ascii(m.command),
        captured_files=[replace(c, path=_ascii(c.path)) for c in m.captured_files],
        restore_records=records,
    )


@st.composite
def ascii_guide_manifests(draw, qualify: bool | None = None):
    return [_ascii_manifest(m) for m in draw(guide_manifests(min_size=0 if qualify is None else 1, qualify=qualify))]


# Feature: crypt-dashboard, Property 110: Guide copy has no forbidden characters, URLs or out-of-scope words
@EXPORT_SETTINGS
@given(manifests=ascii_guide_manifests(), redact_enabled=st.booleans())
def test_guide_data_has_no_forbidden_character_url_or_out_of_scope_word(tmp_path, capsys, manifests, redact_enabled):
    """**Validates: Requirements 27.51, 27.53, 27.54**"""
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        dest = synth.root / "export"
        capsys.readouterr()
        assert export.build(dest, redact_enabled=redact_enabled).ok
        capsys.readouterr()
        listing, _ = _read_export(dest)
        guide = {key: listing[key] for key in GUIDE_KEYS}
        assert scan_guide(guide) == []
        # The same scan holds for the code that builds it, without a Store.
        assert scan_guide(view.guide_data([])) == []


# Feature: crypt-dashboard, Property 110: Guide copy has no forbidden characters, URLs or out-of-scope words
@EXPORT_SETTINGS
@given(manifests=ascii_guide_manifests(qualify=True))
def test_the_story_with_real_data_is_scanned_too(tmp_path, capsys, manifests):
    """**Validates: Requirements 27.51, 27.53, 27.54**"""
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        dest = synth.root / "export"
        capsys.readouterr()
        assert export.build(dest).ok
        capsys.readouterr()
        listing, _ = _read_export(dest)
        assert listing["story"] is not None and listing["scope"] is not None
        # The scan really visits the Story: it reaches its steps and its replay rows.
        visited = {path[:2] for path, _ in _string_leaves({"story": listing["story"]})}
        assert ("story", "steps") in visited and ("story", "replay") in visited
        assert scan_guide({key: listing[key] for key in GUIDE_KEYS}) == []


_FORBIDDEN_SAMPLES = [*FORBIDDEN_CHARS.values(), *FORBIDDEN_URL_PARTS, *FORBIDDEN_WORDS]
_clean_text = st.text(alphabet="abcdefghijklmnop qrstuvwxyz0123456789_./", max_size=20)


# Feature: crypt-dashboard, Property 110: Guide copy has no forbidden characters, URLs or out-of-scope words
@EXPORT_SETTINGS
@given(
    before=_clean_text,
    after=_clean_text,
    bad=st.sampled_from(_FORBIDDEN_SAMPLES),
    depth=st.sampled_from(["string", "dict_key", "nested_list", "run"]),
)
def test_positive_control_the_scanner_flags_each_forbidden_thing_anywhere(before, after, bad, depth):
    """**Validates: Requirements 27.53, 27.54**"""
    text = before + bad + after
    assert forbidden_hits(text)
    node = {
        "string": {"a": text},
        "dict_key": {text: "ok"},
        "nested_list": {"a": [["fine", {"b": [text]}]]},
        "run": {"story": {"steps": [{"heading": [{"t": text}]}]}},
    }[depth]
    assert scan_guide(node)
    # And clean text, with the same wrapper, is not flagged.
    clean = {"a": before + after}
    assert forbidden_hits(before + after) == [] and scan_guide(clean) == []


# Feature: crypt-dashboard, Property 110: Guide copy has no forbidden characters, URLs or out-of-scope words
def test_positive_control_a_planted_dash_in_the_built_guide_is_found():
    guide = json.loads(json.dumps(view.guide_data([])))
    assert scan_guide(guide) == []
    for name, char in FORBIDDEN_CHARS.items():
        planted = json.loads(json.dumps(guide))
        planted["footer"]["install"][0]["note"] += f" a{char}b"
        assert [hit for _, hit in scan_guide(planted)] == [name]
    planted = json.loads(json.dumps(guide))
    planted["intro"]["subline"] += " see https://example.invalid"
    assert [hit for _, hit in scan_guide(planted)] == ["https://"]


# Feature: crypt-dashboard, Property 119: The export banner is short and exact, and the export time and redaction statement sit in the footer
def test_export_carries_the_short_banner_and_the_footer_labels(tmp_path, capsys):
    """**Validates: Requirements 28.1, 28.3**"""
    with helpers.scratch_store(tmp_path) as synth:
        synth.add_grave({"a.txt": b"alpha"})
        dest = synth.root / "export"
        capsys.readouterr()
        assert export.build(dest).ok
        capsys.readouterr()
        listing, _ = _read_export(dest)
    assert listing["banner_text"] == "Read-only replay of real recorded trials. Nothing runs or restores in your browser."
    footer = listing["footer"]
    assert footer["exported_at_label"] == "Exported at" and footer["redaction_label"] == "Redaction of workspace paths"
    assert footer["redaction_words"]["not_applied"] == "not applied"
    assert listing["glossary"]["hint"] == "Definition available"
    assert listing["export_time"] and listing["redacted"] is True


# ---------------------------------------------------------------------------
# Requirement 30: the exported page is clean, and the caption is in the data
# ---------------------------------------------------------------------------


# Feature: crypt-dashboard, Property 134: The page is clean
# **Validates: Requirements 30.23, 30.25**
def test_strip_long_comments_removes_multi_line_comments_and_keeps_everything_else():
    page = (
        "<!DOCTYPE html>\n<!--\nlong\ncontract\n-->\n<html>\n  <!-- one line stays -->\n"
        "  <!--\n  indented\n  long one\n  -->\n<body><p>a <!-- two\nlines --> b</p></body>\n</html>\n"
    )
    out = export._strip_long_comments(page)
    assert out == "<!DOCTYPE html>\n<html>\n  <!-- one line stays -->\n<body><p>a  b</p></body>\n</html>\n"
    assert export._strip_long_comments(out) == out
    plain = "<p>no comments</p>\n"
    assert export._strip_long_comments(plain) == plain


# Feature: crypt-dashboard, Property 134: The page is clean
def test_the_built_site_page_has_no_comment_longer_than_one_line(tmp_path, capsys):
    with helpers.scratch_store(tmp_path) as synth:
        dest = synth.root / "export"
        summary = export.build(dest)
        assert summary.ok
        page = (dest / "index.html").read_text(encoding="utf-8")
        assert all("\n" not in m.group(0) for m in re.finditer(r"<!--.*?-->", page, re.DOTALL))
        assert 'id="reliquary-config"' in page and '"mode":"export"' in page


# Feature: crypt-dashboard, Property 133: The caption is derived from data and checked against the results table
# **Validates: Requirements 30.21, 30.22**
@EXPORT_SETTINGS
@given(manifests=guide_manifests(workspaces=["/synthetic/ws-main"]))
def test_the_export_writes_a_caption_whose_count_is_the_number_of_exported_graves(tmp_path, capsys, manifests):
    with helpers.scratch_store(tmp_path) as synth:
        for m in manifests:
            synth.write_manifest(m)
        dest = synth.root / "export"
        assert export.build(dest).ok
        listing, details = _read_export(dest)
        if not details:
            assert listing["hero_caption"] is None
            return
        caption = listing["hero_caption"]
        assert caption == view.hero_caption(len(details))
        noun = "1 recorded trial " if len(details) == 1 else f"{len(details)} recorded trials "
        assert caption.startswith("Counted from the " + noun + "on this page (runs clean2 and reset4 in eval/RESULTS.md).")
        assert "\u2014" not in caption and "\u2013" not in caption
