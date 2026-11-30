"""Reliquary store: location, private directories, content-addressed blobs.

Layout under the Store_Root:

    blobs/<digest[:2]>/<digest>     content-addressed blobs (SHA-256 hex)
    manifests/<event_id>.json       one manifest per event
    config.json                     optional configuration
    fallback.log                    one-line records when a manifest cannot be written

The hook imports this module, so imports stay light. Anything not needed on
every call (hashlib) is imported inside the function that uses it.

Safety notes:
- Every directory this module creates has mode 0700 and every file 0600.
  Existing directories and files are never chmod-ed wider.
- Blob digests can come from manifests, which are untrusted input, so every
  digest is validated as 64 lowercase hex characters before it is turned
  into a path.
- Only prune() deletes a blob or a manifest. It previews by default and needs
  confirm=True to delete anything.
- Errors never carry file contents, only paths, digests and error classes.
"""

from __future__ import annotations

import itertools
import os
from dataclasses import dataclass, field
from pathlib import Path

ENV_HOME = "RELIQUARY_HOME"
DEFAULT_DIRNAME = ".reliquary"

BLOBS_DIRNAME = "blobs"
MANIFESTS_DIRNAME = "manifests"
CONFIG_FILENAME = "config.json"
FALLBACK_FILENAME = "fallback.log"

DIR_MODE = 0o700
FILE_MODE = 0o600

_DIGEST_LEN = 64
_HEX = frozenset("0123456789abcdef")
_tmp_counter = itertools.count()


# ---------------------------------------------------------------------------
# Location and layout
# ---------------------------------------------------------------------------


def store_root() -> Path:
    """Return the Store_Root, resolved at call time.

    Uses RELIQUARY_HOME when it is set and non-empty, else ~/.reliquary.
    Resolving on every call lets tests redirect the store with monkeypatch.
    """
    env = os.environ.get(ENV_HOME)
    if env:
        return Path(os.path.abspath(os.path.expanduser(env)))
    return Path(os.path.expanduser("~")) / DEFAULT_DIRNAME


def blobs_dir() -> Path:
    return store_root() / BLOBS_DIRNAME


def manifests_dir() -> Path:
    return store_root() / MANIFESTS_DIRNAME


def config_path() -> Path:
    return store_root() / CONFIG_FILENAME


def fallback_path() -> Path:
    return store_root() / FALLBACK_FILENAME


def is_valid_digest(digest: object) -> bool:
    """True when digest is a 64 character lowercase hex string."""
    return (
        isinstance(digest, str)
        and len(digest) == _DIGEST_LEN
        and all(c in _HEX for c in digest)
    )


def blob_path(digest: str) -> Path:
    """Return the path of the blob for a digest. Raises ValueError if invalid."""
    if not is_valid_digest(digest):
        raise ValueError("invalid blob digest: expected 64 lowercase hex characters")
    return blobs_dir() / digest[:2] / digest


# ---------------------------------------------------------------------------
# Directories
# ---------------------------------------------------------------------------


def _mkdir_private(path: Path) -> None:
    """Create path and any missing ancestors, each with mode 0700.

    os.makedirs applies the mode to the leaf only, so ancestors are created
    one level at a time. Directories that already exist are left untouched,
    so permissions are never widened.
    """
    missing: list[Path] = []
    current = path
    while not current.exists() and current != current.parent:
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        try:
            os.mkdir(directory, DIR_MODE)
        except FileExistsError:
            pass


def ensure_store_root() -> Path:
    """Create the Store_Root if needed (mode 0700) and return it."""
    root = store_root()
    _mkdir_private(root)
    return root


def ensure_manifests_dir() -> Path:
    """Create the manifests directory if needed (mode 0700) and return it."""
    directory = manifests_dir()
    _mkdir_private(directory)
    return directory


# ---------------------------------------------------------------------------
# Blobs
# ---------------------------------------------------------------------------


def write_blob(data: bytes) -> str:
    """Store bytes as a content-addressed blob and return the SHA-256 hex digest.

    The bytes go to a temporary file in the destination directory and are
    moved onto the digest name with os.replace, so a partial blob never
    exists under a digest name. When the digest path already exists the
    bytes are not written again (deduplication). On failure the temporary
    file is removed and the original error propagates.
    """
    import hashlib

    digest = hashlib.sha256(data).hexdigest()
    final = blob_path(digest)
    if final.exists():
        return digest

    _mkdir_private(final.parent)
    tmp = final.with_name(f"{digest}.tmp-{os.getpid()}-{next(_tmp_counter)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, final)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return digest


def read_blob(digest: str) -> bytes:
    """Return the bytes of a blob.

    Raises ValueError for a malformed digest and FileNotFoundError when the
    blob is not in the store.
    """
    with open(blob_path(digest), "rb") as handle:
        return handle.read()


def blob_exists(digest: str) -> bool:
    """True when a blob with this digest is in the store. False for a malformed digest."""
    if not is_valid_digest(digest):
        return False
    return blob_path(digest).is_file()


# ---------------------------------------------------------------------------
# Fallback record
# ---------------------------------------------------------------------------


def _one_line(text: str) -> str:
    """Collapse line breaks and tabs so a field cannot split the record."""
    return " ".join(str(text).split())


def write_fallback_line(event_id: str, ts: str, reason: str) -> None:
    """Append one record to fallback.log in the Store_Root.

    Used when a manifest cannot be written. The line holds the event id, the
    UTC time, the status NOT_PROTECTED and the reason, separated by tabs.
    Raises on failure so the caller can fall back to stderr.
    """
    ensure_store_root()
    line = "\t".join(
        (_one_line(event_id), _one_line(ts), "NOT_PROTECTED", _one_line(reason))
    )
    fd = os.open(
        fallback_path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, FILE_MODE
    )
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_TIME_BUDGET_MS = 300
DEFAULT_PER_FILE_CAP_BYTES = 5 * 1024 * 1024
DEFAULT_PER_EVENT_CAP_BYTES = 50 * 1024 * 1024


@dataclass
class Config:
    """Effective configuration for the hook.

    `warnings` is filled by load_config with one short message per setting
    that fell back to its default, or for a file that could not be used. The
    hook copies it into the Manifest. Messages name the field and the reason
    only, never the offending value, so no file content can leak through them.
    """

    time_budget_ms: int = DEFAULT_TIME_BUDGET_MS
    per_file_cap_bytes: int = DEFAULT_PER_FILE_CAP_BYTES
    per_event_cap_bytes: int = DEFAULT_PER_EVENT_CAP_BYTES
    allowlist: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


_INT_FIELDS = ("time_budget_ms", "per_file_cap_bytes", "per_event_cap_bytes")


def _is_positive_int(value: object) -> bool:
    # bool is a subclass of int, and JSON true must not count as 1.
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_valid_allowlist(value: object) -> bool:
    return isinstance(value, list) and all(
        isinstance(item, str) and item != "" for item in value
    )


def load_config() -> Config:
    """Load config.json from the Store_Root, never raising.

    A missing file gives the defaults with no warning. A file that cannot be
    read or parsed, or whose top level is not a JSON object, gives the
    defaults and one warning. Otherwise each field is taken from the file
    when valid and from the default when absent (no warning) or invalid (one
    warning naming the field). Unknown keys are ignored.
    """
    config = Config()
    try:
        path = config_path()
        try:
            with open(path, "rb") as handle:
                raw = handle.read()
        except FileNotFoundError:
            return config
        except OSError as exc:
            config.warnings.append(
                f"config_unreadable: {type(exc).__name__}, using defaults"
            )
            return config

        import json

        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            # JSONDecodeError and UnicodeDecodeError both derive from ValueError.
            config.warnings.append(
                f"config_unparsable: {type(exc).__name__}, using defaults"
            )
            return config
        except RecursionError:
            config.warnings.append("config_unparsable: RecursionError, using defaults")
            return config

        if not isinstance(data, dict):
            config.warnings.append(
                "config_invalid: top level is not a JSON object, using defaults"
            )
            return config

        for name in _INT_FIELDS:
            if name not in data:
                continue
            if _is_positive_int(data[name]):
                setattr(config, name, data[name])
            else:
                config.warnings.append(
                    f"config_invalid_value: {name} must be a positive integer, "
                    "using default"
                )
        if "allowlist" in data:
            if _is_valid_allowlist(data["allowlist"]):
                config.allowlist = list(data["allowlist"])
            else:
                config.warnings.append(
                    "config_invalid_value: allowlist must be a list of non-empty "
                    "strings, using default"
                )
        return config
    except Exception as exc:  # last resort: the hook must never fail on config
        fallback = Config()
        fallback.warnings.append(
            f"config_unreadable: {type(exc).__name__}, using defaults"
        )
        return fallback


# ---------------------------------------------------------------------------
# Prune
# ---------------------------------------------------------------------------

_TMP_MARK = ".tmp-"
_SECONDS_PER_DAY = 86400


@dataclass
class PruneResult:
    """Outcome of prune().

    With confirm False nothing was deleted and the fields describe what would
    be. With confirm True they describe what was deleted. Only paths, counts,
    sizes and short reasons appear here, never file contents.

    manifests         paths of the manifests selected (preview) or deleted
    blob_count        blobs selected (preview) or deleted
    bytes_total       size of those blobs in bytes
    unparsable        (path, reason) for every manifest that could not be
                      parsed or dated. Each is kept, and while any exists no
                      blob is deleted, because its references are unknown
    failures          paths that could not be deleted (confirm only)
    """

    confirm: bool
    older_than_days: int
    manifests: list[str] = field(default_factory=list)
    blob_count: int = 0
    bytes_total: int = 0
    unparsable: list[tuple[str, str]] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    @property
    def dry_run(self) -> bool:
        return not self.confirm


def _created_epoch(created_at: str) -> float | None:
    """Parse a UTC ISO 8601 timestamp to epoch seconds, or None if it is unusable."""
    from datetime import datetime, timezone

    try:
        parsed = datetime.fromisoformat(created_at)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        return parsed.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def _scan_manifests(manifest_mod, cutoff: float):
    """Read every manifest once.

    Returns (old, survivors_refs, unparsable). `old` is a list of
    (path, manifest) older than the cutoff. `survivors_refs` is the set of blob
    digests referenced by every manifest that is not old. `unparsable` is a
    list of (path, reason) for files that cannot be parsed or dated.
    """
    old: list[tuple[str, object]] = []
    refs: set[str] = set()
    unparsable: list[tuple[str, str]] = []
    for item in manifest_mod.read_all(None):
        if isinstance(item, manifest_mod.ManifestParseError):
            unparsable.append((item.path, item.reason))
            continue
        created = _created_epoch(item.created_at)
        path = str(manifest_mod.manifest_path(item.event_id))
        if created is None:
            unparsable.append((path, "created_at is not a usable timestamp"))
            continue
        if created < cutoff:
            old.append((path, item))
        else:
            refs.update(_manifest_refs(item))
    return old, refs, unparsable


def _manifest_refs(manifest) -> set[str]:
    """Digests a manifest keeps alive: captured files and displaced blobs."""
    refs = {c.digest for c in manifest.captured_files}
    for record in manifest.restore_records:
        for entry in record.entries:
            if entry.displaced_blob:
                refs.add(entry.displaced_blob)
    return refs


def _unreferenced_blobs(referenced: set[str]) -> list[tuple[str, int]]:
    """Return (path, size) of every blob whose digest is not in `referenced`.

    Temp files from write_blob (names containing ".tmp-"), names that are not
    a valid digest, symlinks and non-files are ignored.
    """
    found: list[tuple[str, int]] = []
    try:
        shards = list(os.scandir(blobs_dir()))
    except OSError:
        return found
    for shard in shards:
        try:
            if not shard.is_dir(follow_symlinks=False):
                continue
            entries = list(os.scandir(shard.path))
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if _TMP_MARK in name or not is_valid_digest(name) or name in referenced:
                continue
            if name[:2] != shard.name:
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                size = entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            found.append((entry.path, size))
    return found


def prune(older_than_days: int, confirm: bool = False) -> PruneResult:
    """Delete old manifests and the blobs nothing references any more.

    This is the only function in the package that unlinks a blob or a
    manifest. By default it is a dry run that deletes nothing. With
    confirm=True it first deletes the manifests whose created_at is older than
    `older_than_days`, then re-reads the remaining manifests and deletes
    exactly the blobs that none of them references as a captured file or a
    displaced blob.

    A manifest that cannot be parsed, or whose created_at cannot be read, is
    kept and reported. While any such manifest exists no blob is deleted,
    since its references are unknown. A blob that an event is writing at the
    same moment as a confirmed prune is not protected, so avoid pruning while
    an agent session is running.

    Raises ValueError when older_than_days is not a non-negative integer.
    """
    if (
        isinstance(older_than_days, bool)
        or not isinstance(older_than_days, int)
        or older_than_days < 0
    ):
        raise ValueError("older_than_days must be a non-negative integer")

    from . import manifest as manifest_mod  # lazy: manifest imports store

    import time

    cutoff = time.time() - older_than_days * _SECONDS_PER_DAY
    old, refs, unparsable = _scan_manifests(manifest_mod, cutoff)
    result = PruneResult(
        confirm=bool(confirm),
        older_than_days=older_than_days,
        unparsable=unparsable,
    )

    if not confirm:
        result.manifests = [path for path, _ in old]
        if not unparsable:
            blobs = _unreferenced_blobs(refs)
            result.blob_count = len(blobs)
            result.bytes_total = sum(size for _, size in blobs)
        return result

    for path, _ in old:
        try:
            os.unlink(path)
            result.manifests.append(path)
        except FileNotFoundError:
            continue
        except OSError:
            result.failures.append(path)

    # Re-read so manifests that survived (including failed deletions) and any
    # written meanwhile all count as references.
    _, refs, unparsable = _scan_manifests(manifest_mod, float("-inf"))
    result.unparsable = unparsable
    if unparsable:
        return result
    for path, size in _unreferenced_blobs(refs):
        try:
            os.unlink(path)
            result.blob_count += 1
            result.bytes_total += size
        except FileNotFoundError:
            continue
        except OSError:
            result.failures.append(path)
    return result
