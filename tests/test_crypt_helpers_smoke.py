"""Smoke tests: the crypt test helpers import and produce usable data."""

from __future__ import annotations

import json
import os
from pathlib import Path

from hypothesis import HealthCheck, given, settings

import crypt_helpers as ch
from reliquary import manifest, store
from reliquary.manifest import ManifestParseError, ReasonCode, Status

SMOKE = settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)


@SMOKE
@given(ch.manifest_dicts())
def test_manifest_dicts_are_json_ready_and_parse(d):
    text = json.dumps(d)
    parsed = manifest.from_json(text)
    assert manifest.manifest_to_dict(parsed) == d


@SMOKE
@given(ch.manifest_lists(min_size=1, max_size=4, workspaces=["/ws/a", "/ws/b"]))
def test_manifest_lists_unique_and_in_pool(items):
    assert len({m.event_id for m in items}) == len(items)
    assert len({m.created_at for m in items}) == len(items)
    assert {m.workspace for m in items} <= {"/ws/a", "/ws/b"}


@SMOKE
@given(ch.restore_records())
def test_restore_records_have_entries(record):
    assert record.restore_id


@SMOKE
@given(ch.header_cases(port=4321, token="ab" * 32))
def test_header_cases_flags_match_values(case):
    h = case.headers
    assert case.host_ok == (h.get("Host") in {"127.0.0.1:4321", "localhost:4321"})
    assert case.origin_ok == (
        h.get("Origin") in {"http://127.0.0.1:4321", "http://localhost:4321"}
    )
    assert case.content_type_ok == (h.get("Content-Type") == "application/json")
    assert case.token_ok == (h.get(ch.TOKEN_HEADER) == "ab" * 32)


def test_header_cases_cover_missing_empty_and_near_miss():
    seen_missing = seen_empty = seen_near = False

    @settings(max_examples=200, deadline=None)
    @given(ch.header_cases(port=4321, token="ab" * 32))
    def collect(case):
        nonlocal seen_missing, seen_empty, seen_near
        value = case.headers.get(ch.TOKEN_HEADER)
        seen_missing |= value is None
        seen_empty |= value == ""
        seen_near |= value is not None and value != "" and not case.token_ok

    collect()
    assert seen_missing and seen_empty and seen_near


def test_valid_headers_pass_all_flags():
    h = ch.valid_headers(9000, "t" * 64)
    assert h["Host"] == "127.0.0.1:9000"
    assert h["Origin"] == "http://127.0.0.1:9000"


@SMOKE
@given(ch.request_bodies())
def test_request_bodies_encode_and_predicates(body):
    assert json.loads(ch.encode_body(body)) == body
    ch.has_non_string_path(body)
    ch.overwrite_is_false_or_absent(body)


def test_oversized_body_is_one_byte_over_and_valid_json():
    body = ch.oversized_body()
    assert len(body) == ch.MAX_BODY_BYTES + 1
    assert isinstance(json.loads(body), dict)


@SMOKE
@given(ch.raw_post_bodies)
def test_raw_post_bodies_are_bytes(raw):
    assert isinstance(raw, bytes)


@SMOKE
@given(ch.prefix_pairs())
def test_prefix_pairs_are_sibling_collisions(pair):
    assert pair.sibling.startswith(pair.prefix)
    assert pair.sibling != pair.prefix
    assert not pair.sibling.startswith(pair.prefix + "/")


def test_prefix_pairs_include_the_home_user_example():
    pairs = []

    @settings(max_examples=100, deadline=None)
    @given(ch.prefix_pairs())
    def collect(pair):
        pairs.append((pair.prefix, pair.sibling))

    collect()
    assert ("/home/user", "/home/username") in pairs


def test_make_store_writes_blobs_and_manifests(tmp_path, monkeypatch):
    s = ch.make_store(tmp_path, monkeypatch)
    assert os.environ["RELIQUARY_HOME"] == str(s.home)
    assert tmp_path in s.home.parents and tmp_path in s.workspace.parents

    full = s.add_grave({"a.txt": b"alpha", "d/b.bin": b""})
    part = s.add_grave(
        {"c.txt": b"gamma"}, skipped={"big.bin": ReasonCode.TOO_LARGE}
    )
    gone = s.add_grave({"m.txt": b"missing"}, missing_blobs={"m.txt"})
    none = s.add_grave()

    assert full.status is Status.PROTECTED
    assert part.status is Status.PARTIAL
    assert gone.status is Status.PROTECTED
    assert none.status is Status.NOTHING_AT_RISK

    assert manifest.read(full.event_id) == full
    for c in full.captured_files + part.captured_files:
        assert store.blob_exists(c.digest)
    assert not store.blob_exists(gone.captured_files[0].digest)
    assert store.read_blob(full.captured_files[0].digest) == b"alpha"

    s.write_corrupt_manifest("broken-one", "{ not json")
    items = list(manifest.read_all(None))
    good = [i for i in items if not isinstance(i, ManifestParseError)]
    bad = [i for i in items if isinstance(i, ManifestParseError)]
    assert len(good) == 4 and len(bad) == 1
    assert [m.created_at for m in good] == sorted(m.created_at for m in good)

    assert ch.store_file_set(s.home) == frozenset(ch.store_snapshot(s.home))


def test_scratch_store_restores_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("RELIQUARY_HOME", str(tmp_path / "outer"))
    with ch.scratch_store(tmp_path / "scratch") as one:
        assert os.environ["RELIQUARY_HOME"] == str(one.home)
        one.add_grave({"x.txt": b"x"})
    with ch.scratch_store(tmp_path / "scratch") as two:
        assert two.root != one.root
        assert list(manifest.read_all(None)) == []
    assert os.environ["RELIQUARY_HOME"] == str(tmp_path / "outer")


@SMOKE
@given(m=ch.manifest_objects())
def test_scratch_store_under_hypothesis(tmp_path, m):
    with ch.scratch_store(tmp_path) as s:
        s.write_manifest(m)
        assert manifest.read(m.event_id) == m
        assert Path(os.environ["RELIQUARY_HOME"]) == s.home
