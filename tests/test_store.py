"""Tests for reliquary.store.

Property 28 (store permissions) lives here. Later tasks append the content
addressing, configuration, unit and prune tests to this same module, each in
its own section below.

Hypothesis-safe isolation: function-scoped fixtures trip hypothesis health
checks, so the store root is redirected with a module-scoped fixture, and
each hypothesis example builds its own fresh root under a module-scoped base
directory with the `store_at` helper.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import shutil
import stat
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from reliquary import store


@pytest.fixture(autouse=True, scope="module")
def _isolated_store_base(tmp_path_factory: pytest.TempPathFactory):
    """Point RELIQUARY_HOME at a tmp path for the whole module.

    Module scoped so hypothesis does not flag a function-scoped fixture. The
    real ~/.reliquary is never used, even by a test that forgets `store_at`.
    Yields a base directory under which each example makes its own sandbox.
    """
    base = tmp_path_factory.mktemp("store_base")
    mp = pytest.MonkeyPatch()
    mp.setenv("RELIQUARY_HOME", str(base / "default_home"))
    try:
        yield base
    finally:
        mp.undo()


_sandbox_counter = itertools.count()


@contextlib.contextmanager
def store_at(base: Path, *relative_root: str, umask: int | None = None):
    """Yield (sandbox, root) with RELIQUARY_HOME set to sandbox/<relative_root>.

    The sandbox directory exists and is private. The root and any directories
    between the sandbox and the root do not exist yet, so the store has to
    create them. The environment, the umask and the sandbox are restored or
    removed on exit.
    """
    sandbox = base / f"example-{os.getpid()}-{next(_sandbox_counter)}"
    sandbox.mkdir(mode=0o700)
    root = sandbox.joinpath(*relative_root) if relative_root else sandbox / "home"
    previous_env = os.environ.get("RELIQUARY_HOME")
    previous_umask = os.umask(umask) if umask is not None else None
    os.environ["RELIQUARY_HOME"] = str(root)
    try:
        yield sandbox, root
    finally:
        if previous_umask is not None:
            os.umask(previous_umask)
        if previous_env is None:
            os.environ.pop("RELIQUARY_HOME", None)
        else:
            os.environ["RELIQUARY_HOME"] = previous_env
        shutil.rmtree(sandbox, ignore_errors=True)


def snapshot_modes(top: Path) -> dict[Path, tuple[str, int]]:
    """Map every path beneath `top` to ("dir" or "file", permission bits).

    Symlinks are not followed. Only permission bits (0o7777) are kept.
    """
    found: dict[Path, tuple[str, int]] = {}
    for dirpath, dirnames, filenames in os.walk(top):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            info = os.lstat(path)
            kind = "dir" if stat.S_ISDIR(info.st_mode) else "file"
            found[path] = (kind, stat.S_IMODE(info.st_mode))
    return found


# ---------------------------------------------------------------------------
# Property 28: Store permissions
# ---------------------------------------------------------------------------

# Small alphabet and short length so identical payloads repeat and the
# deduplication path (no second write) is exercised as well as new writes.
_blob_bytes = st.binary(max_size=24).map(lambda b: bytes(x % 4 for x in b))
_fallback_text = st.text(max_size=30)

_operations = st.one_of(
    st.just(("ensure", None)),
    st.just(("ensure_manifests", None)),
    st.tuples(st.just("blob"), _blob_bytes),
    st.tuples(st.just("fallback"), _fallback_text),
)

# Directories between the sandbox and the Store_Root that the store must create.
_root_ancestors = st.lists(
    st.sampled_from(["a", "b", "c"]), min_size=0, max_size=3
)
# Only umasks that cannot make a requested mode narrower than 0700 / 0600.
_umasks = st.sampled_from([0o000, 0o022, 0o077])
# Modes a pre-existing directory or file may be widened to between phases.
_wide_dir_modes = st.sampled_from([0o700, 0o750, 0o755, 0o775])
_wide_file_modes = st.sampled_from([0o600, 0o640, 0o644, 0o664])


def _apply(op: tuple[str, object], index: int) -> None:
    kind, payload = op
    if kind == "ensure":
        store.ensure_store_root()
    elif kind == "ensure_manifests":
        store.ensure_manifests_dir()
    elif kind == "blob":
        assert isinstance(payload, bytes)
        store.write_blob(payload)
    else:
        assert isinstance(payload, str)
        store.write_fallback_line(f"event-{index}", "2026-01-01T00:00:00Z", payload)


# Literal modes from Requirement 11.1, deliberately not read from the store
# module, so a wrong constant in store.py cannot also change the expectation.
EXPECTED_DIR_MODE = 0o700
EXPECTED_FILE_MODE = 0o600


def _assert_private(created: dict[Path, tuple[str, int]]) -> None:
    for path, (kind, mode) in created.items():
        expected = EXPECTED_DIR_MODE if kind == "dir" else EXPECTED_FILE_MODE
        assert mode == expected, (
            f"{kind} {path.name!r} has mode {mode:04o}, expected {expected:04o}"
        )


# Feature: reliquary-core, Property 28: Store permissions
# **Validates: Requirements 11.1**
@settings(max_examples=100, deadline=None)
@given(
    ancestors=_root_ancestors,
    umask=_umasks,
    first_phase=st.lists(_operations, min_size=1, max_size=8),
    second_phase=st.lists(_operations, min_size=0, max_size=8),
    dir_mode=_wide_dir_modes,
    file_mode=_wide_file_modes,
)
def test_store_permissions(
    _isolated_store_base: Path,
    ancestors: list[str],
    umask: int,
    first_phase: list[tuple[str, object]],
    second_phase: list[tuple[str, object]],
    dir_mode: int,
    file_mode: int,
) -> None:
    """Every directory the store creates is 0700 and every file it creates is
    0600, whatever the umask and however deep the missing Store_Root path is.
    Directories and files that already exist are never changed, even when
    they are wider than the store would have made them.
    """
    with store_at(
        _isolated_store_base, *ancestors, "home", umask=umask
    ) as (sandbox, root):
        # Phase 1: everything here is created by the store.
        for index, op in enumerate(first_phase):
            _apply(op, index)

        created = snapshot_modes(sandbox)
        _assert_private(created)
        assert root.is_dir()
        # Ancestors of the Store_Root that did not exist are private too.
        for ancestor in [root, *root.parents]:
            if ancestor == sandbox:
                break
            assert stat.S_IMODE(os.lstat(ancestor).st_mode) == EXPECTED_DIR_MODE

        # Widen what exists, as a user or another tool might have done.
        # Directories are widened only, so the store can still write to them.
        for path, (kind, _mode) in created.items():
            os.chmod(path, dir_mode if kind == "dir" else file_mode)
        before = snapshot_modes(sandbox)

        # Phase 2: the store runs again over pre-existing, wider paths.
        for index, op in enumerate(second_phase, start=len(first_phase)):
            _apply(op, index)

        after = snapshot_modes(sandbox)
        # Nothing that existed was changed or widened.
        for path, entry in before.items():
            assert after[path] == entry, (
                f"pre-existing {entry[0]} {path.name!r} changed from "
                f"{entry[1]:04o} to {after[path][1]:04o}"
            )
        # Anything new in phase 2 is private.
        _assert_private({p: e for p, e in after.items() if p not in before})


# ---------------------------------------------------------------------------
# Property 29: Content addressing and deduplication round trip
# ---------------------------------------------------------------------------

# Arbitrary binary payloads, including the empty one. max_size is kept small so
# 100 examples stay fast. Repeats are added by the test itself, so every example
# exercises the deduplication path as well as the new-write path.
_payloads = st.lists(st.binary(max_size=64), min_size=1, max_size=8)


def _blob_files(root: Path) -> list[Path]:
    """Every file under <root>/blobs, whatever its name."""
    blobs = root / "blobs"
    if not blobs.exists():
        return []
    return [Path(d) / n for d, _dirs, names in os.walk(blobs) for n in names]


# Feature: reliquary-core, Property 29: Content addressing and deduplication round trip
# **Validates: Requirements 11.2, 11.3, 11.5**
@settings(max_examples=100, deadline=None)
@given(payloads=_payloads)
def test_content_addressing_and_deduplication(
    _isolated_store_base: Path, payloads: list[bytes]
) -> None:
    """write_blob names each blob with the SHA-256 hex digest of its bytes,
    read_blob returns the same bytes, and byte-identical content is held in
    exactly one blob file, however many times it is written.
    """
    import hashlib

    # Every payload is written twice, the second pass in reverse order, so each
    # one is a duplicate of an earlier write.
    writes = payloads + payloads[::-1]

    with store_at(_isolated_store_base, "home") as (_sandbox, root):
        first_inode: dict[str, int] = {}
        for data in writes:
            expected = hashlib.sha256(data).hexdigest()  # independent oracle
            digest = store.write_blob(data)

            # 11.2 and 11.5: the returned digest is the SHA-256 of the bytes.
            assert digest == expected
            # Layout: blobs/<digest[:2]>/<digest>
            path = root / "blobs" / expected[:2] / expected
            assert path.is_file()
            assert store.blob_path(digest) == path
            assert store.blob_exists(digest)
            # Round trip, including empty and binary content.
            assert store.read_blob(digest) == data
            assert path.read_bytes() == data

            # 11.3: a repeat write does not create a second file or rewrite
            # the existing one.
            inode = os.stat(path).st_ino
            assert first_inode.setdefault(digest, inode) == inode

        # One blob file per distinct content, named by its own digest.
        files = _blob_files(root)
        distinct = {hashlib.sha256(d).hexdigest() for d in payloads}
        assert len(files) == len(distinct)
        assert {f.name for f in files} == distinct
        for f in files:
            assert f.parent.name == f.name[:2]
            assert f.parent.parent == root / "blobs"
            # No temporary file survives under or beside a digest name.
            assert ".tmp-" not in f.name
            # The file name really is the digest of the file's bytes.
            assert hashlib.sha256(f.read_bytes()).hexdigest() == f.name


# ---------------------------------------------------------------------------
# Property 25: Configuration load, defaults, and per-field fallback
# ---------------------------------------------------------------------------

import json  # noqa: E402

# Literal defaults from Requirement 10.2, deliberately not read from the store
# module, so a wrong constant in store.py cannot also change the expectation.
EXPECTED_TIME_BUDGET_MS = 300
EXPECTED_PER_FILE_CAP = 5 * 1024 * 1024
EXPECTED_PER_EVENT_CAP = 50 * 1024 * 1024

_INT_SETTINGS = ("time_budget_ms", "per_file_cap_bytes", "per_event_cap_bytes")
_DEFAULTS = {
    "time_budget_ms": EXPECTED_TIME_BUDGET_MS,
    "per_file_cap_bytes": EXPECTED_PER_FILE_CAP,
    "per_event_cap_bytes": EXPECTED_PER_EVENT_CAP,
    "allowlist": [],
}
_ALL_SETTINGS = (*_INT_SETTINGS, "allowlist")

# A distinctive string planted inside invalid values and garbage. Warnings are
# allowed to name a field and a reason, never an offending value.
MARKER = "SECRET-MARKER-7f3a"

_ABSENT = ("absent", None)

# Valid numeric settings: positive integers, including very large ones.
_valid_ints = st.one_of(
    st.integers(min_value=1, max_value=10**9),
    st.just(10**30),
)
# Invalid numeric settings: zero, negatives, booleans, floats, null, strings,
# lists and objects. A JSON true or false must not pass as an integer.
_invalid_ints = st.one_of(
    st.integers(max_value=0),
    st.booleans(),
    st.floats(allow_nan=False, allow_infinity=False),
    st.none(),
    st.just(MARKER),
    st.text(max_size=12),
    st.lists(st.just(MARKER), min_size=1, max_size=2),
    st.dictionaries(st.text(max_size=4), st.just(MARKER), max_size=2),
)

_valid_allowlists = st.lists(st.text(min_size=1, max_size=12), max_size=4)
_bad_items = st.one_of(st.just(""), st.integers(), st.none(), st.booleans())


def _has_bad_item(items: list[object]) -> bool:
    return any(not isinstance(i, str) or i == "" for i in items)


_invalid_allowlists = st.one_of(
    st.just(MARKER),
    st.integers(),
    st.none(),
    st.booleans(),
    st.dictionaries(st.text(max_size=4), st.just(MARKER), max_size=2),
    st.lists(
        st.one_of(st.text(min_size=1, max_size=8), st.just(MARKER), _bad_items),
        min_size=1,
        max_size=4,
    ).filter(_has_bad_item),
)


def _setting(valid: st.SearchStrategy, invalid: st.SearchStrategy):
    return st.one_of(
        st.just(_ABSENT),
        st.tuples(st.just("valid"), valid),
        st.tuples(st.just("invalid"), invalid),
    )


_unknown_keys = st.dictionaries(
    st.one_of(
        st.sampled_from(["warnings", "extra", "time_budget", "per_file_cap"]),
        st.text(max_size=8).filter(lambda k: k not in _ALL_SETTINGS),
    ),
    st.one_of(st.none(), st.integers(), st.just(MARKER), st.lists(st.integers())),
    max_size=3,
)

_json_object_files = st.fixed_dictionaries(
    {
        "time_budget_ms": _setting(_valid_ints, _invalid_ints),
        "per_file_cap_bytes": _setting(_valid_ints, _invalid_ints),
        "per_event_cap_bytes": _setting(_valid_ints, _invalid_ints),
        "allowlist": _setting(_valid_allowlists, _invalid_allowlists),
        "unknown": _unknown_keys,
    }
)

# Content that is not a usable config file at all.
_json_non_objects = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.just(MARKER),
    st.lists(st.just(MARKER), max_size=3),
).map(lambda value: json.dumps(value).encode("utf-8"))
# A leading 0xFF byte is never valid UTF-8, and a leading marker letter is
# never valid JSON, so neither can accidentally parse as an object.
_undecodable = st.binary(max_size=30).map(
    lambda tail: b"\xff" + MARKER.encode() + tail
)
_unparsable_text = st.text(max_size=30).map(
    lambda tail: (MARKER + "{" + tail).encode("utf-8")
)

_config_states = st.one_of(
    st.tuples(st.just("missing"), st.booleans()),  # bool: does the root exist
    st.tuples(st.just("object"), _json_object_files),
    st.tuples(st.just("non_object"), _json_non_objects),
    st.tuples(st.just("undecodable"), _undecodable),
    st.tuples(st.just("unparsable"), _unparsable_text),
    st.tuples(st.just("directory"), st.just(None)),
)


def _assert_defaults(config: store.Config, setting_names=_ALL_SETTINGS) -> None:
    for name in setting_names:
        assert getattr(config, name) == _DEFAULTS[name], name


# Feature: reliquary-core, Property 25: Configuration load, defaults, and per-field fallback
# **Validates: Requirements 10.1, 10.2, 10.3**
@settings(max_examples=100, deadline=None)
@given(state=_config_states)
def test_configuration_load_defaults_and_fallback(
    _isolated_store_base: Path, state: tuple[str, object]
) -> None:
    """load_config never raises. Every valid setting in config.json is used,
    every missing or invalid setting gets its default, each invalid setting
    adds exactly one warning that names the field and not the value, and a
    missing, unreadable or unparsable file gives all defaults.
    """
    kind, payload = state
    with store_at(_isolated_store_base, "home") as (_sandbox, root):
        path = root / "config.json"
        if kind == "missing":
            if payload:
                root.mkdir(mode=0o700)
        else:
            root.mkdir(mode=0o700)
            if kind == "directory":
                path.mkdir()
            elif kind == "object":
                content: dict[str, object] = dict(payload["unknown"])  # type: ignore[index]
                for name in _ALL_SETTINGS:
                    tag, value = payload[name]  # type: ignore[index]
                    if tag != "absent":
                        content[name] = value
                path.write_bytes(json.dumps(content).encode("utf-8"))
            else:
                assert isinstance(payload, bytes)
                path.write_bytes(payload)

        config = store.load_config()  # must not raise

        assert isinstance(config, store.Config)
        warnings = config.warnings
        assert isinstance(warnings, list)
        assert all(isinstance(w, str) and w for w in warnings)
        # No warning ever repeats an offending value or any file content.
        assert not any(MARKER in w for w in warnings)

        if kind == "missing":
            # 10.2: no file means the defaults, and nothing to warn about.
            _assert_defaults(config)
            assert warnings == []
        elif kind in ("non_object", "undecodable", "unparsable", "directory"):
            # 10.3: the whole file is unusable, so every setting is a default
            # and the Manifest gets one warning saying so.
            _assert_defaults(config)
            assert len(warnings) == 1
        else:
            invalid: list[str] = []
            for name in _ALL_SETTINGS:
                tag, value = payload[name]  # type: ignore[index]
                if tag == "valid":
                    # 10.1: a valid file value is used as given.
                    assert getattr(config, name) == value, name
                else:
                    # 10.2 and 10.3: absent or invalid gives the default.
                    assert getattr(config, name) == _DEFAULTS[name], name
                    if tag == "invalid":
                        invalid.append(name)
            # Exactly one warning per invalid field, each naming its field.
            # Absent fields and unknown keys add none.
            assert len(warnings) == len(invalid)
            for name in invalid:
                assert sum(name in w for w in warnings) == 1, name
            # Valid fields are never named in a warning.
            for name in _ALL_SETTINGS:
                if name not in invalid:
                    assert not any(name in w for w in warnings), name


# ---------------------------------------------------------------------------
# Unit tests for the Store (task 3.6)
# Requirements 11.4, 2.4, 28.2
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point HOME at a tmp directory so the real home is never consulted."""
    home = tmp_path / "fake_user_home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


def test_reliquary_home_is_honoured_and_default_location_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_home: Path
) -> None:
    """With RELIQUARY_HOME set, everything lands under it and the default
    ~/.reliquary (here under a fake HOME) is never created. Requirement 28.2.
    """
    root = tmp_path / "custom_root"
    monkeypatch.setenv("RELIQUARY_HOME", str(root))

    assert store.store_root() == root

    digest = store.write_blob(b"synthetic bytes")
    store.write_fallback_line("evt-1", "2026-01-01T00:00:00Z", "reason")
    store.ensure_manifests_dir()

    assert (root / "blobs" / digest[:2] / digest).is_file()
    assert (root / "fallback.log").is_file()
    assert (root / "manifests").is_dir()
    assert not (fake_home / ".reliquary").exists()
    assert list(fake_home.iterdir()) == []


def test_store_root_is_resolved_at_call_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_home: Path
) -> None:
    """Changing RELIQUARY_HOME between calls moves the store with it."""
    first = tmp_path / "first"
    second = tmp_path / "second"

    monkeypatch.setenv("RELIQUARY_HOME", str(first))
    digest = store.write_blob(b"one")
    monkeypatch.setenv("RELIQUARY_HOME", str(second))

    assert store.store_root() == second
    assert not store.blob_exists(digest)
    assert (first / "blobs" / digest[:2] / digest).is_file()
    assert not second.exists()


@pytest.mark.parametrize("mode", ["unset", "empty"])
def test_default_root_used_when_reliquary_home_unset_or_empty(
    mode: str, monkeypatch: pytest.MonkeyPatch, fake_home: Path
) -> None:
    """An unset or empty RELIQUARY_HOME falls back to ~/.reliquary. HOME is a
    tmp path here, so the real home directory is never used.
    """
    if mode == "unset":
        monkeypatch.delenv("RELIQUARY_HOME", raising=False)
    else:
        monkeypatch.setenv("RELIQUARY_HOME", "")

    assert store.store_root() == fake_home / ".reliquary"

    digest = store.write_blob(b"default location")
    assert (fake_home / ".reliquary" / "blobs" / digest[:2] / digest).is_file()
    assert os.stat(fake_home / ".reliquary").st_mode & 0o777 == 0o700


def test_tilde_in_reliquary_home_expands_to_fake_home(
    monkeypatch: pytest.MonkeyPatch, fake_home: Path
) -> None:
    monkeypatch.setenv("RELIQUARY_HOME", "~/custom_store")
    assert store.store_root() == fake_home / "custom_store"


def test_relative_reliquary_home_becomes_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RELIQUARY_HOME", "rel_store")
    root = store.store_root()
    assert root.is_absolute()
    assert root == tmp_path / "rel_store"


def test_failed_rename_leaves_no_partial_blob(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the final rename fails, nothing remains under a digest name or as a
    stray temporary file, the error propagates, and a later write succeeds.
    Requirement 11.4.
    """
    import hashlib

    root = tmp_path / "root"
    monkeypatch.setenv("RELIQUARY_HOME", str(root))
    data = b"synthetic payload for rename failure"
    digest = hashlib.sha256(data).hexdigest()

    def failing_replace(src: object, dst: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", failing_replace)
        with pytest.raises(OSError):
            store.write_blob(data)

    assert not store.blob_exists(digest)
    assert not (root / "blobs" / digest[:2] / digest).exists()
    # The temporary file was removed too, so no file of any name is left.
    assert _blob_files(root) == []

    # The store is still usable afterwards and the blob is complete.
    assert store.write_blob(data) == digest
    assert store.read_blob(digest) == data
    assert [f.name for f in _blob_files(root)] == [digest]


def test_failed_rename_leaves_existing_blobs_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed write of one blob does not disturb a blob stored earlier."""
    root = tmp_path / "root"
    monkeypatch.setenv("RELIQUARY_HOME", str(root))
    kept = store.write_blob(b"already stored")

    with monkeypatch.context() as patch:
        patch.setattr(
            os, "replace", lambda src, dst: (_ for _ in ()).throw(PermissionError())
        )
        with pytest.raises(PermissionError):
            store.write_blob(b"a different blob")

    assert store.read_blob(kept) == b"already stored"
    assert [f.name for f in _blob_files(root)] == [kept]


def test_failed_write_of_bytes_leaves_no_partial_blob(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure while writing the bytes (before any rename) also leaves
    nothing behind. The temp file is created, then removed on error.
    """
    import hashlib

    root = tmp_path / "root"
    monkeypatch.setenv("RELIQUARY_HOME", str(root))
    data = b"payload whose write fails"
    digest = hashlib.sha256(data).hexdigest()

    def failing_fdopen(fd: int, *args: object, **kwargs: object):
        os.close(fd)
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fdopen", failing_fdopen)
        with pytest.raises(OSError):
            store.write_blob(data)

    assert not store.blob_exists(digest)
    assert _blob_files(root) == []


def test_duplicate_write_does_not_need_a_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Writing bytes that are already stored succeeds even when rename would
    fail, because the existing blob is reused and nothing is written.
    """
    monkeypatch.setenv("RELIQUARY_HOME", str(tmp_path / "root"))
    digest = store.write_blob(b"stored once")

    with monkeypatch.context() as patch:
        patch.setattr(
            os, "replace", lambda src, dst: (_ for _ in ()).throw(OSError("boom"))
        )
        assert store.write_blob(b"stored once") == digest


def test_write_fallback_line_appends_one_line_per_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each call appends exactly one line and earlier lines are kept.
    Requirement 2.4.
    """
    root = tmp_path / "root"
    monkeypatch.setenv("RELIQUARY_HOME", str(root))
    log = root / "fallback.log"

    store.write_fallback_line("evt-1", "2026-01-01T00:00:00Z", "disk full")
    first = log.read_text(encoding="utf-8")
    assert first.count("\n") == 1 and first.endswith("\n")
    assert first.rstrip("\n").split("\t") == [
        "evt-1",
        "2026-01-01T00:00:00Z",
        "NOT_PROTECTED",
        "disk full",
    ]

    store.write_fallback_line("evt-2", "2026-01-01T00:00:01Z", "permission error")
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert lines[0] == first.rstrip("\n")
    assert lines[1].split("\t")[0] == "evt-2"
    assert lines[1].split("\t")[2] == "NOT_PROTECTED"


def test_write_fallback_line_creates_private_root_and_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "missing" / "root"
    monkeypatch.setenv("RELIQUARY_HOME", str(root))

    store.write_fallback_line("evt-1", "2026-01-01T00:00:00Z", "reason")

    assert os.stat(root).st_mode & 0o777 == 0o700
    assert os.stat(root / "fallback.log").st_mode & 0o777 == 0o600


def test_write_fallback_line_keeps_a_record_on_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Line breaks and tabs in a field cannot split or widen the record."""
    root = tmp_path / "root"
    monkeypatch.setenv("RELIQUARY_HOME", str(root))

    store.write_fallback_line("evt\n1", "2026\t01", "first line\nsecond line\r\nthird")

    text = (root / "fallback.log").read_text(encoding="utf-8")
    assert text.count("\n") == 1
    fields = text.rstrip("\n").split("\t")
    assert len(fields) == 4
    assert fields[3] == "first line second line third"


def test_write_fallback_line_raises_when_it_cannot_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The caller needs the error to fall back to stderr, so it propagates."""
    blocker = tmp_path / "not_a_directory"
    blocker.write_bytes(b"x")
    monkeypatch.setenv("RELIQUARY_HOME", str(blocker / "root"))

    with pytest.raises(OSError):
        store.write_fallback_line("evt-1", "2026-01-01T00:00:00Z", "reason")


_BAD_DIGESTS = [
    "",
    "abc",
    "a" * 63,
    "a" * 65,
    "A" * 64,
    "g" * 64,
    "../" + "a" * 61,
    "a" * 62 + "/.",
    "a" * 64 + "\n",
    "/etc/passwd",
]


@pytest.mark.parametrize("digest", _BAD_DIGESTS)
def test_malformed_digest_is_rejected(
    digest: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A digest that is not 64 lowercase hex characters never becomes a path.
    read_blob raises ValueError, blob_exists is False, and nothing is created.
    """
    root = tmp_path / "root"
    monkeypatch.setenv("RELIQUARY_HOME", str(root))

    assert not store.is_valid_digest(digest)
    with pytest.raises(ValueError):
        store.read_blob(digest)
    with pytest.raises(ValueError):
        store.blob_path(digest)
    assert store.blob_exists(digest) is False
    assert not root.exists()


@pytest.mark.parametrize("digest", [None, 12345, b"a" * 64, ["a" * 64]])
def test_non_string_digest_is_rejected(
    digest: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RELIQUARY_HOME", str(tmp_path / "root"))
    assert not store.is_valid_digest(digest)
    assert store.blob_exists(digest) is False  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        store.read_blob(digest)  # type: ignore[arg-type]


def test_missing_blob_with_valid_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A well-formed digest that is not stored is a missing blob, not a bad one."""
    monkeypatch.setenv("RELIQUARY_HOME", str(tmp_path / "root"))
    digest = "0" * 64
    assert store.is_valid_digest(digest)
    assert store.blob_exists(digest) is False
    with pytest.raises(FileNotFoundError):
        store.read_blob(digest)


# ---------------------------------------------------------------------------
# Unit tests for prune (task 5.2)
# Requirements 27.1, 27.2, 27.4, 27.6
#
# Graves are built directly with store.write_blob and manifest.write, so these
# tests do not depend on the hook. All data is synthetic.
# ---------------------------------------------------------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402

from reliquary import manifest as _pm  # noqa: E402

# Planted in blob bytes and in garbage manifests. No prune result may repeat it.
PRUNE_MARKER = "PRUNE-SECRET-MARKER-91c2"


@pytest.fixture
def prune_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fresh Store_Root under tmp_path. The real ~/.reliquary is never used."""
    home = tmp_path / "fake_user_home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "prune_root"
    monkeypatch.setenv("RELIQUARY_HOME", str(root))
    return root


def _prune_put(data: bytes) -> tuple[str, int]:
    """Store a blob and return (digest, size)."""
    return store.write_blob(data), len(data)


def _prune_manifest(
    event_id: str,
    days_ago: float,
    captured: tuple[str, ...] = (),
    displaced: tuple[str, ...] = (),
    created_at: str | None = None,
) -> _pm.Manifest:
    """Build a synthetic Manifest created `days_ago` days ago.

    `captured` digests become captured files. `displaced` digests become
    Displaced_Blob references inside one restore record.
    """
    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    files = [
        _pm.CapturedFile(
            path=f"dir/file{i}.txt",
            digest=digest,
            size=1,
            mode=0o644,
            mtime="2026-01-01T00:00:00Z",
        )
        for i, digest in enumerate(captured)
    ]
    records = []
    if displaced:
        records.append(
            _pm.RestoreRecord(
                restore_id=f"{event_id}-restore",
                created_at=when.isoformat(),
                overwrite=True,
                requested_paths=None,
                summary={"restored_verified": len(displaced)},
                entries=[
                    _pm.RestoreEntry(
                        path=f"dir/restored{i}.txt",
                        outcome=_pm.Outcome.RESTORED_VERIFIED,
                        verified=True,
                        displaced_blob=digest,
                    )
                    for i, digest in enumerate(displaced)
                ]
                + [
                    # An entry with no displaced blob must not confuse the scan.
                    _pm.RestoreEntry(
                        path="dir/other.txt",
                        outcome=_pm.Outcome.NOT_REQUESTED,
                        outcome_reason=_pm.OutcomeReason.NOT_SELECTED,
                    )
                ],
            )
        )
    return _pm.Manifest(
        event_id=event_id,
        created_at=created_at if created_at is not None else when.isoformat(),
        command="rm -rf dir",
        workspace="/synthetic/workspace",
        status=_pm.Status.PROTECTED,
        pattern_ids=["rm"],
        candidates=[f.path for f in files],
        captured_files=files,
        restore_records=records,
    )


def _prune_write(*args: object, **kwargs: object) -> Path:
    return _pm.write(_prune_manifest(*args, **kwargs))  # type: ignore[arg-type]


def _prune_tree(root: Path) -> tuple[dict[str, object], set[str]]:
    """Snapshot every file (bytes, or the target for a symlink) and directory."""
    files: dict[str, object] = {}
    dirs: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames:
            dirs.add((Path(dirpath) / name).relative_to(root).as_posix())
        for name in filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            files[rel] = os.readlink(path) if path.is_symlink() else path.read_bytes()
    return files, dirs


def _prune_blob_file(digest: str) -> Path:
    return store.blob_path(digest)


@pytest.fixture
def prune_graves(prune_root: Path) -> dict[str, object]:
    """Two graves and one orphan blob.

    old   40 days old, captures `old_only`, `shared`
    new   1 day old, captures `new_only`, `shared`
    orphan blob that no manifest references
    """
    old_only = _prune_put(b"old only bytes " + PRUNE_MARKER.encode())
    new_only = _prune_put(b"new only bytes")
    shared = _prune_put(b"shared bytes " + b"x" * 40)
    orphan = _prune_put(b"orphan bytes " + b"y" * 25)
    old_path = _prune_write("evt-old", 40, captured=(old_only[0], shared[0]))
    new_path = _prune_write("evt-new", 1, captured=(new_only[0], shared[0]))
    return {
        "root": prune_root,
        "old_only": old_only,
        "new_only": new_only,
        "shared": shared,
        "orphan": orphan,
        "old_path": old_path,
        "new_path": new_path,
    }


# --- dry run -----------------------------------------------------------------


@pytest.mark.parametrize("explicit", [False, True])
def test_prune_dry_run_deletes_nothing(
    prune_graves: dict[str, object], explicit: bool
) -> None:
    """Without confirm, prune reports what it would delete and changes nothing.
    Requirement 27.1.
    """
    root = prune_graves["root"]
    before = _prune_tree(root)  # type: ignore[arg-type]

    result = store.prune(30, confirm=False) if explicit else store.prune(30)

    assert result.dry_run is True
    assert result.confirm is False
    assert result.older_than_days == 30
    assert result.manifests == [str(prune_graves["old_path"])]
    # The blobs only the old manifest and nobody references: old_only and orphan.
    assert result.blob_count == 2
    assert result.bytes_total == (
        prune_graves["old_only"][1] + prune_graves["orphan"][1]  # type: ignore[index]
    )
    assert result.unparsable == []
    assert result.failures == []
    assert _prune_tree(root) == before  # type: ignore[arg-type]


def test_prune_dry_run_matches_what_confirm_then_deletes(
    prune_graves: dict[str, object],
) -> None:
    """The preview and the confirmed run agree on manifests, blob count and bytes."""
    preview = store.prune(30)
    done = store.prune(30, confirm=True)

    assert done.dry_run is False
    assert done.manifests == preview.manifests
    assert done.blob_count == preview.blob_count
    assert done.bytes_total == preview.bytes_total


# --- confirm: the right set --------------------------------------------------


def test_prune_confirm_deletes_exactly_the_right_set(
    prune_graves: dict[str, object],
) -> None:
    """Old manifests go, then exactly the blobs nothing references any more.
    Requirements 27.2, 27.4.
    """
    result = store.prune(30, confirm=True)

    assert result.confirm is True
    assert result.manifests == [str(prune_graves["old_path"])]
    assert result.blob_count == 2
    assert result.bytes_total == (
        prune_graves["old_only"][1] + prune_graves["orphan"][1]  # type: ignore[index]
    )
    assert result.failures == []
    assert result.unparsable == []

    assert not Path(prune_graves["old_path"]).exists()  # type: ignore[arg-type]
    assert Path(prune_graves["new_path"]).is_file()  # type: ignore[arg-type]
    assert not store.blob_exists(prune_graves["old_only"][0])  # type: ignore[index]
    assert not store.blob_exists(prune_graves["orphan"][0])  # type: ignore[index]
    assert store.blob_exists(prune_graves["new_only"][0])  # type: ignore[index]
    assert store.blob_exists(prune_graves["shared"][0])  # type: ignore[index]
    # The surviving manifest still parses and its blobs still read back.
    survivor = _pm.read("evt-new")
    assert {c.digest for c in survivor.captured_files} == {
        prune_graves["new_only"][0],  # type: ignore[index]
        prune_graves["shared"][0],  # type: ignore[index]
    }
    assert store.read_blob(prune_graves["shared"][0]).startswith(b"shared bytes")  # type: ignore[index]


def test_prune_reports_zero_when_nothing_is_old_enough(
    prune_graves: dict[str, object],
) -> None:
    """A threshold older than every manifest deletes no manifest. Only the blob
    that no manifest references is removed.
    """
    result = store.prune(100, confirm=True)

    assert result.manifests == []
    assert Path(prune_graves["old_path"]).is_file()  # type: ignore[arg-type]
    assert Path(prune_graves["new_path"]).is_file()  # type: ignore[arg-type]
    assert result.blob_count == 1
    assert result.bytes_total == prune_graves["orphan"][1]  # type: ignore[index]
    assert store.blob_exists(prune_graves["old_only"][0])  # type: ignore[index]
    assert not store.blob_exists(prune_graves["orphan"][0])  # type: ignore[index]


def test_prune_zero_days_selects_every_manifest_created_in_the_past(
    prune_root: Path,
) -> None:
    digest, size = _prune_put(b"zero day bytes")
    path = _prune_write("evt-hour", 1 / 24, captured=(digest,))

    result = store.prune(0, confirm=True)

    assert result.manifests == [str(path)]
    assert not path.exists()
    assert result.blob_count == 1
    assert result.bytes_total == size
    assert not store.blob_exists(digest)


def test_prune_age_boundary_uses_created_at_not_file_time(prune_root: Path) -> None:
    """Age comes from the manifest's created_at. A fresh file with an old
    created_at is old, and an old file with a fresh created_at is not.
    """
    old_digest, _ = _prune_put(b"created long ago")
    new_digest, _ = _prune_put(b"created just now")
    old_path = _prune_write("evt-created-old", 90, captured=(old_digest,))
    new_path = _prune_write("evt-created-new", 0.5, captured=(new_digest,))
    long_ago = datetime(2020, 1, 1).timestamp()
    os.utime(new_path, (long_ago, long_ago))  # file time is ancient

    result = store.prune(30, confirm=True)

    assert result.manifests == [str(old_path)]
    assert new_path.is_file()
    assert store.blob_exists(new_digest)
    assert not store.blob_exists(old_digest)


# --- shared blobs ------------------------------------------------------------


def test_prune_shared_blob_survives_while_any_manifest_references_it(
    prune_root: Path,
) -> None:
    """A blob referenced by an old and a surviving manifest is kept. Once the
    survivor is old enough too, the next prune deletes it. Requirement 27.2.
    """
    shared, size = _prune_put(b"held by two manifests")
    _prune_write("evt-a-old", 50, captured=(shared,))
    survivor = _prune_write("evt-b-new", 2, captured=(shared,))

    first = store.prune(30, confirm=True)
    assert first.blob_count == 0
    assert first.bytes_total == 0
    assert store.blob_exists(shared)
    assert survivor.is_file()

    # Age the survivor by rewriting its created_at, then prune again.
    _pm.write(_prune_manifest("evt-b-new", 50, captured=(shared,)))
    second = store.prune(30, confirm=True)
    assert second.manifests == [str(survivor)]
    assert second.blob_count == 1
    assert second.bytes_total == size
    assert not store.blob_exists(shared)


def test_prune_blob_shared_only_by_deleted_manifests_is_counted_once(
    prune_root: Path,
) -> None:
    shared, size = _prune_put(b"shared by two old manifests")
    _prune_write("evt-old-1", 60, captured=(shared,))
    _prune_write("evt-old-2", 70, captured=(shared,))

    preview = store.prune(30)
    result = store.prune(30, confirm=True)

    assert len(result.manifests) == 2
    assert preview.blob_count == result.blob_count == 1
    assert preview.bytes_total == result.bytes_total == size
    assert not store.blob_exists(shared)


# --- displaced blobs ---------------------------------------------------------


def test_prune_displaced_blob_digest_counts_as_a_reference(prune_root: Path) -> None:
    """A blob that a surviving manifest holds only as a Displaced_Blob is kept.
    A blob nobody references is not. Requirement 27.2.
    """
    kept_capture, _ = _prune_put(b"captured by the survivor")
    displaced, _ = _prune_put(b"bytes displaced by an overwrite restore")
    orphan, orphan_size = _prune_put(b"nobody references this one")
    _prune_write("evt-survivor", 1, captured=(kept_capture,), displaced=(displaced,))

    preview = store.prune(30)
    result = store.prune(30, confirm=True)

    assert preview.blob_count == result.blob_count == 1
    assert result.bytes_total == orphan_size
    assert store.blob_exists(displaced)
    assert store.blob_exists(kept_capture)
    assert not store.blob_exists(orphan)


def test_prune_displaced_blob_of_a_deleted_manifest_is_deleted(
    prune_root: Path,
) -> None:
    """References come from surviving manifests only. A Displaced_Blob that only
    an old manifest points at goes with it.
    """
    displaced, size = _prune_put(b"displaced, owned by an old manifest")
    old = _prune_write("evt-old-restore", 45, displaced=(displaced,))

    result = store.prune(30, confirm=True)

    assert result.manifests == [str(old)]
    assert result.blob_count == 1
    assert result.bytes_total == size
    assert not store.blob_exists(displaced)


# --- unparsable manifests keep everything -----------------------------------


def _prune_bad_invalid_json(directory: Path) -> Path:
    path = directory / "broken.json"
    path.write_bytes(b"{ this is not json " + PRUNE_MARKER.encode())
    return path


def _prune_bad_not_utf8(directory: Path) -> Path:
    path = directory / "broken.json"
    path.write_bytes(b"\xff\xfe" + PRUNE_MARKER.encode())
    return path


def _prune_bad_schema_version(directory: Path) -> Path:
    path = directory / "broken.json"
    path.write_text(json.dumps({"schema_version": 99, "note": PRUNE_MARKER}))
    return path


def _prune_bad_status(directory: Path) -> Path:
    data = _pm.manifest_to_dict(_prune_manifest("broken", 60))
    data["status"] = PRUNE_MARKER
    path = directory / "broken.json"
    path.write_text(json.dumps(data))
    return path


def _prune_bad_event_id_mismatch(directory: Path) -> Path:
    data = _pm.manifest_to_dict(_prune_manifest("some-other-id", 60))
    path = directory / "broken.json"
    path.write_text(json.dumps(data))
    return path


_PRUNE_BAD_MANIFESTS = [
    _prune_bad_invalid_json,
    _prune_bad_not_utf8,
    _prune_bad_schema_version,
    _prune_bad_status,
    _prune_bad_event_id_mismatch,
]


@pytest.mark.parametrize("make_bad", _PRUNE_BAD_MANIFESTS)
def test_prune_unparsable_manifest_keeps_it_and_every_blob(
    make_bad, prune_graves: dict[str, object]
) -> None:
    """With an unparsable manifest present, nothing referenced by it can be known,
    so no blob is deleted, the file is kept and its path is reported.
    Requirement 27.6.
    """
    root: Path = prune_graves["root"]  # type: ignore[assignment]
    bad = make_bad(store.manifests_dir())
    bad_bytes = bad.read_bytes()
    all_blobs = [
        prune_graves[name][0]  # type: ignore[index]
        for name in ("old_only", "new_only", "shared", "orphan")
    ]

    preview = store.prune(30)
    assert [path for path, _ in preview.unparsable] == [str(bad)]
    assert preview.blob_count == 0
    assert preview.bytes_total == 0

    result = store.prune(30, confirm=True)

    assert [path for path, _ in result.unparsable] == [str(bad)]
    assert all(isinstance(reason, str) and reason for _, reason in result.unparsable)
    assert result.blob_count == 0
    assert result.bytes_total == 0
    assert bad.read_bytes() == bad_bytes
    for digest in all_blobs:
        assert store.blob_exists(digest)
    assert Path(prune_graves["new_path"]).is_file()  # type: ignore[arg-type]
    assert PRUNE_MARKER not in repr(result)
    assert PRUNE_MARKER not in repr(preview)

    # Once the broken file is gone, the next prune can delete the orphans.
    bad.unlink()
    again = store.prune(30, confirm=True)
    assert again.unparsable == []
    assert not store.blob_exists(prune_graves["orphan"][0])  # type: ignore[index]
    assert not store.blob_exists(prune_graves["old_only"][0])  # type: ignore[index]
    assert store.blob_exists(prune_graves["shared"][0])  # type: ignore[index]
    assert root.is_dir()


def test_prune_manifest_with_unusable_created_at_is_kept_and_reported(
    prune_root: Path,
) -> None:
    """A manifest that parses but cannot be dated is treated like an unparsable
    one: it is kept, reported, and no blob is deleted.
    """
    digest, _ = _prune_put(b"referenced by an undatable manifest")
    orphan, _ = _prune_put(b"orphan next to an undatable manifest")
    path = _prune_write("evt-undatable", 0, captured=(digest,), created_at="not a date")

    result = store.prune(0, confirm=True)

    assert path.is_file()
    assert [p for p, _ in result.unparsable] == [str(path)]
    assert result.manifests == []
    assert result.blob_count == 0
    assert store.blob_exists(digest)
    assert store.blob_exists(orphan)


def test_prune_manifest_delete_failure_keeps_its_blobs(
    prune_graves: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """If an old manifest cannot be deleted it still counts as a reference, so
    the blobs only it holds survive. The failure is reported by path.
    """
    old_path = str(prune_graves["old_path"])
    real_unlink = os.unlink

    def selective_unlink(path: object, *args: object, **kwargs: object) -> None:
        if str(path) == old_path:
            raise PermissionError(13, "Permission denied")
        real_unlink(path, *args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", selective_unlink)
        result = store.prune(30, confirm=True)

    assert result.failures == [old_path]
    assert result.manifests == []
    assert Path(old_path).is_file()
    assert store.blob_exists(prune_graves["old_only"][0])  # type: ignore[index]
    assert store.blob_exists(prune_graves["shared"][0])  # type: ignore[index]
    # A blob nothing references is still deleted.
    assert not store.blob_exists(prune_graves["orphan"][0])  # type: ignore[index]
    assert result.blob_count == 1


# --- bad arguments -----------------------------------------------------------


@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize(
    "bad_days", [-1, -100, True, False, "7", "", 1.5, 0.0, None, [30]]
)
def test_prune_rejects_bad_older_than_days_and_deletes_nothing(
    bad_days: object, confirm: bool, prune_graves: dict[str, object]
) -> None:
    root = prune_graves["root"]
    before = _prune_tree(root)  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        store.prune(bad_days, confirm=confirm)  # type: ignore[arg-type]

    assert _prune_tree(root) == before  # type: ignore[arg-type]


def test_prune_requires_the_age_argument(prune_graves: dict[str, object]) -> None:
    with pytest.raises(TypeError):
        store.prune()  # type: ignore[call-arg]


# --- files prune must leave alone -------------------------------------------


def test_prune_skips_temp_and_foreign_files(prune_graves: dict[str, object]) -> None:
    """Temporary files, odd names, symlinks and misplaced blobs are neither
    counted nor deleted. Only a genuine unreferenced blob is.
    """
    root: Path = prune_graves["root"]  # type: ignore[assignment]
    orphan_digest = prune_graves["orphan"][0]  # type: ignore[index]
    orphan_size = prune_graves["orphan"][1]  # type: ignore[index]
    shard = store.blobs_dir() / orphan_digest[:2]
    other_digest = "ab" + "0" * 62

    outside = root.parent / "outside_target.bin"
    outside.write_bytes(b"outside the store " + PRUNE_MARKER.encode())

    strays = {
        # write_blob temp file for an unreferenced digest
        shard / f"{orphan_digest}.tmp-123-0": b"partial bytes",
        shard / f"{other_digest}.tmp-9-9": b"another partial",
        # names that are not a digest
        shard / "not-a-digest": b"junk",
        shard / ("G" * 64): b"upper case and non hex",
        # a digest name in the wrong shard directory
        store.blobs_dir() / "zz" / other_digest: b"misplaced",
        # a plain file directly under blobs/
        store.blobs_dir() / "stray-file": b"not in a shard",
        # a manifest temp file and a non manifest file in the manifests dir
        store.manifests_dir() / ".evt-x.tmp-1-0": b"temp manifest",
        store.manifests_dir() / "notes.txt": b"not a manifest",
    }
    for path, data in strays.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    link_digest = "cd" + "1" * 62
    link = store.blobs_dir() / link_digest[:2] / link_digest
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside)

    preview = store.prune(30)
    result = store.prune(30, confirm=True)

    # old_only and the genuine orphan are the only blobs counted.
    assert preview.blob_count == result.blob_count == 2
    assert result.bytes_total == (
        prune_graves["old_only"][1] + orphan_size  # type: ignore[index]
    )
    assert result.unparsable == []
    assert result.failures == []
    assert not store.blob_exists(orphan_digest)
    for path, data in strays.items():
        assert path.read_bytes() == data, path.name
    assert link.is_symlink()
    assert outside.read_bytes().startswith(b"outside the store")


# --- empty and missing stores ------------------------------------------------


@pytest.mark.parametrize("confirm", [False, True])
def test_prune_on_a_store_that_does_not_exist_changes_nothing(
    prune_root: Path, confirm: bool
) -> None:
    assert not prune_root.exists()

    result = store.prune(1, confirm=confirm)

    assert result.manifests == []
    assert result.blob_count == 0
    assert result.bytes_total == 0
    assert result.unparsable == []
    assert result.failures == []
    assert not prune_root.exists()


# --- no file contents in results ---------------------------------------------


def test_prune_result_carries_no_file_contents(prune_graves: dict[str, object]) -> None:
    """Results hold paths, counts, sizes and short reasons, never blob bytes.
    The marker sits inside a blob that prune deletes and inside a garbage
    manifest whose parse error mentions its value. Requirement 14 applies to
    prune output too.
    """
    bad = _prune_bad_status(store.manifests_dir())
    marker_blob = prune_graves["old_only"][0]  # type: ignore[index]
    assert PRUNE_MARKER.encode() in store.read_blob(marker_blob)

    outputs = []
    for confirm in (False, True):
        result = store.prune(30, confirm=confirm)
        outputs.append(result)
        text = " ".join(
            [repr(result), str(result.manifests), str(result.unparsable), str(result.failures)]
        )
        assert PRUNE_MARKER not in text
        assert bad.name in text  # the path is reported, the value is not

    # Remove the bad file so the blob is deleted, then check that result too.
    bad.unlink()
    final = store.prune(30, confirm=True)
    assert final.blob_count >= 1
    assert not store.blob_exists(marker_blob)
    assert PRUNE_MARKER not in repr(final)
