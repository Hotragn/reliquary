"""Shared test helpers for the crypt dashboard tests.

This module is test support, not part of the package. Everything here is
synthetic: paths, digests, tokens, commands and file bytes are made up, and no
real captured data is ever used.

Contents:
- Manifest strategies built on `strategies.manifests`: `manifest_dicts`,
  `manifest_lists` (unique ids, distinct creation times, optional workspace
  pool) and re-exports of the part strategies (Status_Reasons, Captured_Files,
  Skipped_Files, Restore_Records).
- HTTP strategies: `header_cases` (Host, Origin, Content-Type and token with
  missing, empty and near-miss values), `overwrite_values`, `path_lists` with
  non-string entries, `request_bodies` and `raw_post_bodies`.
- `prefix_pairs`: Workspace_Prefix and sibling-prefix collision pairs such as
  `/home/user` and `/home/username`.
- Store builders: `make_store` (pytest, uses `monkeypatch`), `scratch_store`
  (context manager for Hypothesis tests, restores the environment), and the
  `SyntheticStore` methods that write Blobs and Manifests through `store.py`
  and `manifest.py`.

Tests that use the builders never touch the real ~/.reliquary: the Store root
is always a path under the directory the caller passes in.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import string
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterator

from hypothesis import strategies as st

from reliquary import manifest as manifest_mod
from reliquary import store as store_mod
from reliquary.manifest import (
    CapturedFile,
    Manifest,
    ReasonCode,
    RestoreRecord,
    SkippedFile,
    Status,
    StatusReason,
)

import strategies as core
from strategies import (
    MISSING,
    captured_files,
    event_ids,
    iso_timestamps,
    relative_paths,
    sha256_digests,
    skipped_files,
    status_reasons,
)

__all__ = [
    "MISSING",
    "captured_files",
    "skipped_files",
    "status_reasons",
    "restore_records",
    "manifest_objects",
    "manifest_dicts",
    "manifest_lists",
    "TOKEN_HEADER",
    "PATHS_KEY",
    "OVERWRITE_KEY",
    "MAX_BODY_BYTES",
    "HeaderCase",
    "header_cases",
    "valid_headers",
    "overwrite_values",
    "non_string_values",
    "path_lists",
    "request_bodies",
    "raw_post_bodies",
    "encode_body",
    "has_non_string_path",
    "overwrite_is_false_or_absent",
    "oversized_body",
    "PrefixPair",
    "prefix_pairs",
    "inside_and_sibling_paths",
    "SyntheticStore",
    "make_store",
    "scratch_store",
    "store_file_set",
    "store_snapshot",
]

# ---------------------------------------------------------------------------
# Manifest strategies
# ---------------------------------------------------------------------------

# Valid Manifest instances. Covers every Status, every ReasonCode as a
# Skipped_File reason, Status_Reasons, and Restore_Records with every Outcome.
manifest_objects = core.manifests


@st.composite
def restore_records(draw: Any) -> RestoreRecord:
    """One consistent Restore_Record, drawn from a Manifest that has one.

    The record covers every captured and skipped file of a fresh PARTIAL or
    PROTECTED Manifest, so its entries and summary agree with each other.
    """
    manifest = draw(
        core.manifests(statuses=(Status.PROTECTED, Status.PARTIAL, Status.NOT_PROTECTED))
        .filter(lambda m: m.restore_records)
    )
    return draw(st.sampled_from(manifest.restore_records))


def manifest_dicts(
    statuses: tuple[Status, ...] = tuple(Status),
    with_restore_records: bool = True,
) -> st.SearchStrategy[dict]:
    """Manifest-shaped dicts, exactly as `manifest.manifest_to_dict` writes them.

    Enums appear as their string values, so the dicts are JSON-ready and match
    what an Export_Site holds before redaction.
    """
    return core.manifests(
        statuses=statuses, with_restore_records=with_restore_records
    ).map(manifest_mod.manifest_to_dict)


def _base_seconds(index: int) -> str:
    return f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}Z"


def manifest_lists(
    *,
    min_size: int = 0,
    max_size: int = 6,
    statuses: tuple[Status, ...] = tuple(Status),
    workspaces: list[str] | None = None,
    with_restore_records: bool = False,
) -> st.SearchStrategy[list[Manifest]]:
    """Lists of valid Manifests with unique Event_Ids and distinct `created_at`.

    Distinct creation times make newest-first ordering assertions exact. With
    `workspaces` set, each Manifest gets one of those workspace paths (drawn
    independently), which is how list tests build several Workspaces.
    """
    items = st.lists(
        core.manifests(statuses=statuses, with_restore_records=with_restore_records),
        min_size=min_size,
        max_size=max_size,
        unique_by=(lambda m: m.event_id, lambda m: m.created_at),
    )
    if not workspaces:
        return items
    pool = list(workspaces)

    @st.composite
    def _with_workspaces(draw: Any) -> list[Manifest]:
        drawn = draw(items)
        picks = draw(
            st.lists(
                st.sampled_from(pool), min_size=len(drawn), max_size=len(drawn)
            )
        )
        return [replace(m, workspace=w) for m, w in zip(drawn, picks)]

    return _with_workspaces()


# ---------------------------------------------------------------------------
# Header strategies
# ---------------------------------------------------------------------------

TOKEN_HEADER = "X-Reliquary-Session-Token"
PATHS_KEY = "paths"  # assumed body field for the requested paths
OVERWRITE_KEY = "overwrite"
MAX_BODY_BYTES = 1024 * 1024  # 1 MiB cap from Requirement 12.9


@dataclass(frozen=True)
class HeaderCase:
    """A generated POST header set and which fields are correct.

    `headers` omits a header when it is missing. The `*_ok` flags say whether
    that field alone would pass its check, so a test can compute the first
    failing check without re-implementing the rules.
    """

    headers: dict[str, str]
    host_ok: bool
    origin_ok: bool
    content_type_ok: bool
    token_ok: bool


def valid_headers(port: int, token: str) -> dict[str, str]:
    """A header set that passes every check for a server on `port` with `token`."""
    return {
        "Host": f"127.0.0.1:{port}",
        "Origin": f"http://127.0.0.1:{port}",
        "Content-Type": "application/json",
        TOKEN_HEADER: token,
    }


def _hosts(port: int) -> st.SearchStrategy[tuple[Any, bool]]:
    good = st.sampled_from([f"127.0.0.1:{port}", f"localhost:{port}"]).map(
        lambda v: (v, True)
    )
    near = st.sampled_from(
        [
            f"127.0.0.1:{(port + 1) % 65536}",
            f"localhost:{(port + 1) % 65536}",
            "127.0.0.1",
            "localhost",
            f"127.0.0.1:{port}.evil.test",
            f"localhost:{port}.evil.test",
            f"evil.test:{port}",
            f"LOCALHOST:{port}",
            f" 127.0.0.1:{port}",
            f"127.0.0.1:{port} ",
            f"0.0.0.0:{port}",
            f"[::1]:{port}",
            f"127.0.0.1:{port}:{port}",
            f"127.0.0.1:0{port}",
        ]
    ).map(lambda v: (v, False))
    return st.one_of(
        good, good, near, st.just(("", False)), st.just((MISSING, False))
    )


def _origins(port: int) -> st.SearchStrategy[tuple[Any, bool]]:
    good = st.sampled_from(
        [f"http://127.0.0.1:{port}", f"http://localhost:{port}"]
    ).map(lambda v: (v, True))
    near = st.sampled_from(
        [
            "null",
            f"https://127.0.0.1:{port}",
            f"http://127.0.0.1:{(port + 1) % 65536}",
            "http://127.0.0.1",
            f"http://127.0.0.1:{port}/",
            f"http://127.0.0.1:{port}.evil.test",
            f"http://evil.test:{port}",
            f"http://localhost.evil.test:{port}",
            f"HTTP://127.0.0.1:{port}",
            f"127.0.0.1:{port}",
        ]
    ).map(lambda v: (v, False))
    return st.one_of(
        good, good, near, st.just(("", False)), st.just((MISSING, False))
    )


def _content_types() -> st.SearchStrategy[tuple[Any, bool]]:
    good = st.just(("application/json", True))
    near = st.sampled_from(
        [
            "text/plain",
            "application/x-www-form-urlencoded",
            "multipart/form-data",
            "application/jsonx",
            "application/jso",
            "text/json",
            "json",
        ]
    ).map(lambda v: (v, False))
    return st.one_of(
        good, good, near, st.just(("", False)), st.just((MISSING, False))
    )


def _near_miss_tokens(real: str) -> list[str]:
    misses = [
        real + "0",
        real + " ",
        " " + real,
        real[:-1],
        real[1:],
        real[: len(real) // 2],
        real + real,
        "0" * len(real),
    ]
    if real:
        flipped = "0" if real[-1] != "0" else "1"
        misses.append(real[:-1] + flipped)
        misses.append(real.swapcase())
        misses.append(real.upper())
    return [m for m in misses if m != real]


def _tokens(real: str) -> st.SearchStrategy[tuple[Any, bool]]:
    good = st.just((real, True))
    near = st.sampled_from(_near_miss_tokens(real)).map(lambda v: (v, False))
    other = st.text(alphabet=string.hexdigits, min_size=1, max_size=70).filter(
        lambda v: v != real
    ).map(lambda v: (v, False))
    return st.one_of(
        good, good, near, other, st.just(("", False)), st.just((MISSING, False))
    )


def header_cases(
    port: int = 8765, token: str = "ab" * 32
) -> st.SearchStrategy[HeaderCase]:
    """Header sets for POST gating tests.

    Each of Host, Origin, Content-Type and the token header is independently
    correct, a near miss, empty or missing. Correct values are drawn most
    often, so examples that pass several checks and fail a later one are common.
    """

    def build(h: tuple, o: tuple, c: tuple, t: tuple) -> HeaderCase:
        headers: dict[str, str] = {}
        for name, (value, _) in (
            ("Host", h),
            ("Origin", o),
            ("Content-Type", c),
            (TOKEN_HEADER, t),
        ):
            if value is not MISSING:
                headers[name] = value
        return HeaderCase(headers, h[1], o[1], c[1], t[1])

    return st.builds(build, _hosts(port), _origins(port), _content_types(), _tokens(token))


# ---------------------------------------------------------------------------
# Request body strategies
# ---------------------------------------------------------------------------

non_string_values = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-5, max_value=5),
    st.floats(allow_nan=False, allow_infinity=False, width=32),
    st.lists(st.integers(min_value=0, max_value=3), max_size=2),
    st.dictionaries(st.sampled_from(["a", "b"]), st.integers(0, 3), max_size=2),
)

# Values for the `overwrite` field: the one accepted value (JSON false), the
# value a client must never get through (true), and everything else.
overwrite_values = st.one_of(
    st.just(False),
    st.just(True),
    st.none(),
    st.integers(min_value=-2, max_value=2),
    st.sampled_from(["false", "true", "False", "0", "1", "", "no", "yes"]),
    st.lists(st.booleans(), max_size=2),
    st.dictionaries(st.sampled_from(["a"]), st.booleans(), max_size=1),
)

_path_entry = st.one_of(relative_paths, relative_paths, non_string_values)


def path_lists(
    *, allow_non_string: bool = True, max_size: int = 5
) -> st.SearchStrategy[list]:
    """Lists of requested paths. With `allow_non_string`, entries may be any JSON value."""
    entry = _path_entry if allow_non_string else relative_paths
    return st.lists(entry, max_size=max_size)


@st.composite
def request_bodies(
    draw: Any,
    *,
    allow_non_string_paths: bool = True,
    allow_missing_paths: bool = True,
) -> dict:
    """JSON-object bodies for the preview and raise routes.

    `paths` may be absent (when allowed) or a list that may hold non-string
    entries. `overwrite` may be absent or any value from `overwrite_values`.
    """
    body: dict[str, Any] = {}
    if not allow_missing_paths or draw(st.booleans()):
        body[PATHS_KEY] = draw(path_lists(allow_non_string=allow_non_string_paths))
    if draw(st.booleans()):
        body[OVERWRITE_KEY] = draw(overwrite_values)
    return body


def has_non_string_path(body: dict) -> bool:
    """True when the body's path list holds at least one non-string entry."""
    paths = body.get(PATHS_KEY)
    return isinstance(paths, list) and any(not isinstance(p, str) for p in paths)


def overwrite_is_false_or_absent(body: dict) -> bool:
    """True when `overwrite` is missing or is exactly the JSON value false."""
    return OVERWRITE_KEY not in body or body[OVERWRITE_KEY] is False


def encode_body(body: Any) -> bytes:
    """Encode a body the way a browser client would: compact UTF-8 JSON."""
    return json.dumps(body).encode("utf-8")


def oversized_body() -> bytes:
    """A syntactically valid JSON body one byte over the 1 MiB cap."""
    prefix = b'{"paths": ["'
    suffix = b'"]}'
    filler = MAX_BODY_BYTES + 1 - len(prefix) - len(suffix)
    return prefix + b"a" * filler + suffix


# Raw POST bodies: valid objects, non-object JSON, and broken JSON text.
raw_post_bodies = st.one_of(
    request_bodies().map(encode_body),
    st.sampled_from(
        [b"[]", b"null", b"1", b'"text"', b"true", b"", b"{", b'{"paths":', b"\xff\xfe", b"{'a': 1}"]
    ),
    st.binary(max_size=40),
)

# ---------------------------------------------------------------------------
# Workspace prefix pairs
# ---------------------------------------------------------------------------

_COMPONENT = st.text(alphabet=string.ascii_lowercase + string.digits, min_size=1, max_size=8)
_SUFFIX = st.text(alphabet=string.ascii_lowercase + string.digits + "_-", min_size=1, max_size=6)


@dataclass(frozen=True)
class PrefixPair:
    """A Workspace_Prefix and a sibling path that shares its leading characters.

    `sibling` is `prefix` plus extra characters with no separator, so a naive
    `str.replace` or `startswith` would treat it as inside the Workspace.
    """

    prefix: str
    sibling: str


_FIXED_PAIRS = [
    PrefixPair("/home/user", "/home/username"),
    PrefixPair("/home/user", "/home/user2"),
    PrefixPair("/work/app", "/work/app-old"),
    PrefixPair("/a", "/ab"),
]


def prefix_pairs() -> st.SearchStrategy[PrefixPair]:
    """Workspace prefix and sibling-prefix collision pairs, absolute and without a trailing slash."""
    generated = st.builds(
        lambda comps, extra: PrefixPair(
            "/" + "/".join(comps), "/" + "/".join(comps) + extra
        ),
        st.lists(_COMPONENT, min_size=1, max_size=3),
        _SUFFIX,
    )
    return st.one_of(st.sampled_from(_FIXED_PAIRS), generated)


def inside_and_sibling_paths(
    pair: PrefixPair,
) -> st.SearchStrategy[tuple[str, str]]:
    """Two paths for a pair: one inside the prefix, one inside the sibling."""
    return st.builds(
        lambda a, b: (pair.prefix + "/" + a, pair.sibling + "/" + b),
        relative_paths,
        relative_paths,
    )


# ---------------------------------------------------------------------------
# Synthetic Store and workspace
# ---------------------------------------------------------------------------

_FIXED_MODE = 0o644
_FIXED_MTIME = "2026-01-01T00:00:00Z"


@dataclass
class SyntheticStore:
    """A Store root and a workspace directory, both under one tmp directory.

    `home` is the Store root that `RELIQUARY_HOME` points at. `workspace` is a
    real directory (symlinks resolved) that Manifests record as their
    Workspace. Methods write through `store.write_blob` and `manifest.write`,
    so they only work while `RELIQUARY_HOME` is set to `home`, which `make_store`
    and `scratch_store` do.
    """

    root: Path
    home: Path
    workspace: Path
    _clock: int = field(default=0, repr=False)

    # --- time and ids ------------------------------------------------------

    def next_created_at(self) -> str:
        """Strictly increasing synthetic UTC timestamps, so ordering is exact."""
        value = _base_seconds(self._clock)
        self._clock += 1
        return value

    # --- Blobs and Manifests ----------------------------------------------

    def add_grave(
        self,
        files: dict[str, bytes] | None = None,
        *,
        skipped: dict[str, ReasonCode] | None = None,
        missing_blobs: frozenset[str] | set[str] = frozenset(),
        failed: bool = False,
        command: str = "rm -rf synthetic-target",
        pattern_ids: list[str] | None = None,
        created_at: str | None = None,
        event_id: str | None = None,
        workspace: Path | str | None = None,
        restore_records: list[RestoreRecord] | None = None,
        materialize: bool = False,
    ) -> Manifest:
        """Write Blobs and one Manifest, and return the Manifest.

        `files` maps workspace-relative path to bytes. Each is stored with
        `store.write_blob`, except paths in `missing_blobs`, whose digest is
        computed but whose Blob is not written (a Manifest that points at a
        missing Blob). `skipped` maps path to ReasonCode. The Status comes from
        `manifest.compute_status` over the final counts, and a Status_Reason is
        added whenever the Status needs one. With `materialize` the captured
        files are also written into the workspace directory, which is only for
        tests that then delete them before a restore.
        """
        files = dict(files or {})
        skipped = dict(skipped or {})
        overlap = set(files) & set(skipped)
        if overlap:
            raise ValueError("a path cannot be both captured and skipped")

        ws = os.path.realpath(workspace if workspace is not None else self.workspace)
        captured: list[CapturedFile] = []
        for rel, data in files.items():
            if rel in missing_blobs:
                digest = hashlib.sha256(data).hexdigest()
            else:
                digest = store_mod.write_blob(data)
            captured.append(
                CapturedFile(
                    path=rel,
                    digest=digest,
                    size=len(data),
                    mode=_FIXED_MODE,
                    mtime=_FIXED_MTIME,
                )
            )
            if materialize:
                target = Path(ws) / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)

        skipped_list = [SkippedFile(path=p, reason_code=ReasonCode(c)) for p, c in skipped.items()]
        total = len(captured) + len(skipped_list)
        status = manifest_mod.compute_status(total, len(captured), len(skipped_list), failed)
        reasons: list[StatusReason] = []
        if status is Status.NOTHING_AT_RISK:
            reasons = [manifest_mod.no_candidates_reason()]
        elif status is not Status.PROTECTED:
            reasons = [
                StatusReason(
                    code="internal_error:SyntheticError" if failed else "files_skipped",
                    message="synthetic status reason",
                    detail=None,
                )
            ]

        m = Manifest(
            event_id=event_id or manifest_mod.new_event_id(),
            created_at=created_at or self.next_created_at(),
            command=command,
            workspace=ws,
            status=status,
            pattern_ids=list(pattern_ids if pattern_ids is not None else ["rm"]),
            tool_name="execute_bash",
            hook_event_name="PreToolUse",
            session_id="synthetic-session",
            base_cwd=ws,
            effective_cwd=ws,
            git_root=ws,
            status_reasons=reasons,
            candidates=list(files) + list(skipped),
            captured_files=captured,
            skipped_files=skipped_list,
            restore_records=list(restore_records or []),
        )
        manifest_mod.write(m)
        return m

    def write_manifest(self, m: Manifest) -> Path:
        """Write an arbitrary valid Manifest (for example one drawn by a strategy).

        No Blobs are written, so its Captured_Files point at missing Blobs
        unless the caller stored them.
        """
        return manifest_mod.write(m)

    def write_corrupt_manifest(self, name: str, text: str) -> Path:
        """Write a file named `<name>.json` in the manifests directory with `text`.

        For unreadable-record tests. `name` must be a valid Event_Id so
        `manifest.read_all` lists the file.
        """
        if not manifest_mod.is_valid_event_id(name):
            raise ValueError("name must be a valid event id")
        directory = store_mod.ensure_manifests_dir()
        path = directory / f"{name}.json"
        path.write_text(text, encoding="utf-8")
        os.chmod(path, store_mod.FILE_MODE)
        return path


def _new_store(root: Path) -> SyntheticStore:
    root = Path(os.path.realpath(root))
    home = root / "reliquary_home"
    workspace = root / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    return SyntheticStore(root=root, home=home, workspace=workspace)


def make_store(tmp_path: Path, monkeypatch: Any) -> SyntheticStore:
    """Build a synthetic Store and workspace in `tmp_path` and point RELIQUARY_HOME at it.

    Uses pytest's `monkeypatch`, so the variable is restored after the test. The
    Store directory is created on first write, not here.
    """
    synthetic = _new_store(tmp_path)
    monkeypatch.setenv(store_mod.ENV_HOME, str(synthetic.home))
    return synthetic


@contextlib.contextmanager
def scratch_store(base: Path) -> Iterator[SyntheticStore]:
    """A fresh Store and workspace in a new subdirectory of `base`, for Hypothesis tests.

    `tmp_path` is shared by every example of one test, so each example gets its
    own numbered subdirectory. RELIQUARY_HOME is set for the duration of the
    block and restored (or removed) afterwards.
    """
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)
    index = 0
    while (base / f"example{index}").exists():
        index += 1
    root = base / f"example{index}"
    root.mkdir()
    synthetic = _new_store(root)
    previous = os.environ.get(store_mod.ENV_HOME)
    os.environ[store_mod.ENV_HOME] = str(synthetic.home)
    try:
        yield synthetic
    finally:
        if previous is None:
            os.environ.pop(store_mod.ENV_HOME, None)
        else:
            os.environ[store_mod.ENV_HOME] = previous


def store_file_set(home: Path) -> frozenset[str]:
    """Relative paths of every regular file under the Store root."""
    home = Path(home)
    return frozenset(
        str(p.relative_to(home)) for p in home.rglob("*") if p.is_file()
    )


def store_snapshot(home: Path) -> dict[str, bytes]:
    """Relative path to bytes for every regular file under the Store root.

    For before and after comparisons in tests that must show the Store was not
    changed. The bytes stay inside the test and are never printed.
    """
    home = Path(home)
    return {
        str(p.relative_to(home)): p.read_bytes()
        for p in sorted(home.rglob("*"))
        if p.is_file()
    }
