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
