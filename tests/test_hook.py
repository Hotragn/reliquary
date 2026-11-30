"""Tests for the PreToolUse hook (`reliquary.hook`).

Layout: shared helpers first, then one `test_pattern_<pattern_id>` function per
Pattern_Id (task 6.15 checks that each exists), then the example, failure
injection and property tests added by later tasks.

Rules for every test here: RELIQUARY_HOME and the work tree live in tmp_path,
git runs with an isolated config (see the `git_repo` fixture), file names and
contents are synthetic, and destructive commands run only inside the temp repo.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from reliquary import manifest, restore, store

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

# Time budget used by pattern tests so a slow machine cannot turn a capture
# test into a time_budget skip. The 300 ms default is tested separately.
_TEST_BUDGET_MS = 10_000


def write_config(home: Path, **values: object) -> None:
    """Write `config.json` into the temp RELIQUARY_HOME (mode 0700 directory)."""
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    (home / "config.json").write_text(json.dumps(values), encoding="utf-8")


def hook_payload(cwd: Path | str, command: str, *, tool_input_cwd: object = None) -> dict:
    """A Hook_Input shaped like the one observed on kiro-cli 3.8.0 (V3)."""
    return {
        "hook_event_name": "PreToolUse",
        "cwd": str(cwd),
        "session_id": "synthetic-session",
        "tool_name": "execute_bash",
        "tool_input": {"command": command, "cwd": tool_input_cwd},
    }


def load_manifests() -> list[manifest.Manifest]:
    """Every Manifest in the current Store. A parse error fails the test."""
    found = list(manifest.read_all())
    errors = [m for m in found if isinstance(m, manifest.ManifestParseError)]
    assert not errors, f"unreadable manifests: {errors}"
    return found


def store_is_empty(home: Path) -> bool:
    """True when the Store_Root holds no manifest, blob or fallback record."""
    if not home.exists():
        return True
    for _root, _dirs, files in os.walk(home):
        if any(name != "config.json" for name in files):
            return False
    return True


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run_for_real(repo, command: str) -> None:
    """Run the destructive command for real, but only inside the temp repo."""
    project_root = Path(__file__).resolve().parents[1]
    work = Path(repo.path).resolve()
    assert not work.is_relative_to(project_root), "refusing to run in the real tree"
    assert (work / ".git").is_dir()
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=str(repo.path),
        env=repo.env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, f"command failed: {command!r} ({result.returncode})"


def assert_status_honest(m: manifest.Manifest) -> None:
    """Status follows the final lists, and a non-PROTECTED status has a reason."""
    candidates = len(m.captured_files) + len(m.skipped_files)
    assert len(m.candidates) == candidates
    if m.skipped_files and m.captured_files:
        assert m.status == manifest.Status.PARTIAL
    elif m.skipped_files:
        assert m.status == manifest.Status.NOT_PROTECTED
    elif m.captured_files:
        assert m.status == manifest.Status.PROTECTED
    if m.status != manifest.Status.PROTECTED:
        assert m.status_reasons, "a status other than PROTECTED needs a reason"


@dataclass
class GraveCheck:
    """What `capture_and_restore` observed, for further assertions."""

    manifest: manifest.Manifest
    destroyed: set[str] = field(default_factory=set)
    result: restore.RestoreResult | None = None


def capture_only(run_hook, repo, command: str) -> manifest.Manifest:
    """Run the hook for `command` in `repo` and return the single Manifest."""
    before = {m.event_id for m in load_manifests()}
    run = run_hook(hook_payload(repo.path, command))
    assert run.exit_code == 0
    assert run.stdout == ""
    assert run.stderr == ""
    created = [m for m in load_manifests() if m.event_id not in before]
    assert len(created) == 1, f"expected exactly one new manifest for {command!r}"
    return created[0]


def capture_destroy_restore(
    run_hook, repo, command: str, originals: dict[str, bytes]
) -> GraveCheck:
    """Capture with the hook, run the command for real, then restore the grave.

    `originals` maps every Workspace-relative path of interest to the bytes it
    had before the command. After the real command, each captured file that is
    gone must come back byte-identical and verified, and each captured file
    that survived must be refused and left unchanged.
    """
    m = capture_only(run_hook, repo, command)
    root = Path(repo.path)

    run_for_real(repo, command)
    destroyed = {c.path for c in m.captured_files if not (root / c.path).exists()}
    survivors = {c.path for c in m.captured_files} - destroyed

    result = restore.restore(m.event_id)
    by_path = {e.path: e for e in result.entries}

    for rel in destroyed:
        entry = by_path[rel]
        assert entry.outcome == manifest.Outcome.RESTORED_VERIFIED, rel
        assert entry.verified is True, rel
        assert entry.outcome_reason is None, rel
        assert (root / rel).read_bytes() == originals[rel], rel
    for rel in survivors:
        entry = by_path[rel]
        assert entry.outcome == manifest.Outcome.REFUSED_EXISTS, rel
        assert entry.outcome_reason == manifest.OutcomeReason.TARGET_EXISTS, rel
        assert (root / rel).read_bytes() == originals[rel], rel
    for skipped in m.skipped_files:
        entry = by_path[skipped.path]
        assert entry.outcome == manifest.Outcome.FAILED, skipped.path
        assert entry.outcome_reason == manifest.OutcomeReason.NOT_CAPTURED, skipped.path
        assert entry.skip_reason_code == skipped.reason_code, skipped.path

    assert result.recorded is True
    assert result.is_preview is False
    assert "bytes only" in result.verification_scope_note
    if not survivors and not m.skipped_files:
        assert result.all_selected_verified is True

    recorded = manifest.read(m.event_id)
    assert len(recorded.restore_records) == 1
    assert recorded.captured_files == m.captured_files
    assert recorded.skipped_files == m.skipped_files
    return GraveCheck(manifest=m, destroyed=destroyed, result=result)


def assert_captured_bytes(m: manifest.Manifest, originals: dict[str, bytes]) -> None:
    """Every Captured_File digest and size match the original bytes and the Blob."""
    for c in m.captured_files:
        data = originals[c.path]
        assert c.digest == sha256(data), c.path
        assert c.size == len(data), c.path
        assert store.read_blob(c.digest) == data, c.path


# ---------------------------------------------------------------------------
# test_pattern_git_clean
# ---------------------------------------------------------------------------

# Synthetic work tree for the git clean cases.
_TRACKED = {
    ".gitignore": b"*.log\nbuild/\n",
    "src/app.py": b"print('tracked original')\n",
    "docs/readme.txt": b"tracked docs\n",
}
_UNTRACKED_TOP = {
    "scratch.bin": bytes(range(256)),
    "empty.dat": b"",
    "todo.txt": "unicode note \u00e9\u00e8 untracked\n".encode("utf-8"),
}
_UNTRACKED_NESTED = {
    "notes/draft.md": b"nested untracked draft\n",
    "deep/a/b/c.txt": b"deeply nested untracked\n",
}
_IGNORED_TOP = {"debug.log": b"ignored top level log\n"}
_IGNORED_NESTED = {"build/out.o": b"\x7fELF synthetic object\n"}
_TRACKED_EDIT = b"print('uncommitted edit that clean must not touch')\n"


def _build_clean_repo(repo) -> dict[str, bytes]:
    """Commit tracked files, then add an edit, untracked and ignored files.

    Returns every file in the tree with its bytes.
    """
    repo.commit_files(dict(_TRACKED))
    repo.write(
        {
            "src/app.py": _TRACKED_EDIT,
            **_UNTRACKED_TOP,
            **_UNTRACKED_NESTED,
            **_IGNORED_TOP,
            **_IGNORED_NESTED,
        }
    )
    originals = dict(_TRACKED)
    originals["src/app.py"] = _TRACKED_EDIT
    originals.update(_UNTRACKED_TOP)
    originals.update(_UNTRACKED_NESTED)
    originals.update(_IGNORED_TOP)
    originals.update(_IGNORED_NESTED)
    return originals


@pytest.mark.parametrize(
    "command, must_capture, may_capture, skipped_ignored",
    [
        # Without -d git leaves untracked directories alone, so only the top
        # level untracked files are required. Anything extra the hook captures
        # must still be an untracked file.
        (
            "git clean -f",
            set(_UNTRACKED_TOP),
            set(_UNTRACKED_TOP) | set(_UNTRACKED_NESTED),
            set(),
        ),
        (
            "git clean -fd",
            set(_UNTRACKED_TOP) | set(_UNTRACKED_NESTED),
            set(_UNTRACKED_TOP) | set(_UNTRACKED_NESTED),
            set(),
        ),
        # -x adds ignored files. They are skipped as `ignored` by default, so
        # the honest status is PARTIAL, never PROTECTED.
        (
            "git clean -fx",
            set(_UNTRACKED_TOP),
            set(_UNTRACKED_TOP) | set(_UNTRACKED_NESTED),
            set(_IGNORED_TOP),
        ),
    ],
)
def test_pattern_git_clean(
    git_repo, reliquary_home, run_hook, command, must_capture, may_capture, skipped_ignored
):
    """git clean -f, -fd and -fx are captured, destroyed for real, then restored."""
    # Feature: reliquary-core, requirements 4.1, 7.1, 28.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_clean_repo(git_repo)
    tracked_before = {p: originals[p] for p in _TRACKED}

    grave = capture_destroy_restore(run_hook, git_repo, command, originals)
    m = grave.manifest

    # Manifest header.
    assert m.pattern_ids == ["git_clean"]
    assert m.command == command
    assert m.tool_name == "execute_bash"
    assert os.path.realpath(m.workspace) == os.path.realpath(git_repo.path)
    assert m.git_root is not None

    # Capture: required untracked files are in, nothing outside the untracked
    # set is, and tracked files (including the uncommitted edit) are never taken.
    captured = {c.path for c in m.captured_files}
    assert must_capture <= captured
    assert captured <= may_capture
    assert captured.isdisjoint(_TRACKED)
    assert captured.isdisjoint(_IGNORED_TOP) and captured.isdisjoint(_IGNORED_NESTED)
    assert_captured_bytes(m, originals)

    # Skipped files: ignored files are listed with the reason, never silently
    # dropped, and the status says so.
    skipped = {s.path: s.reason_code for s in m.skipped_files}
    assert skipped_ignored <= set(skipped)
    assert all(code == manifest.ReasonCode.IGNORED for code in skipped.values())
    assert_status_honest(m)
    if skipped:
        assert m.status == manifest.Status.PARTIAL
        assert any(r.code == "ignored" for r in m.status_reasons)
    else:
        assert m.status == manifest.Status.PROTECTED

    # The real command destroyed every required file, so the restore above did
    # real work, and it never touched tracked files.
    assert must_capture <= grave.destroyed
    for rel, data in tracked_before.items():
        assert (Path(git_repo.path) / rel).read_bytes() == data

    # Ignored files that -x destroyed were not captured, so they stay gone.
    if command == "git clean -fx":
        for rel in _IGNORED_TOP:
            assert not (Path(git_repo.path) / rel).exists()


def test_pattern_git_clean_allowlisted_ignored_file(git_repo, reliquary_home, run_hook):
    """git clean -fx captures an ignored file that the allowlist opts in."""
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS, allowlist=["*.log"])
    originals = _build_clean_repo(git_repo)

    grave = capture_destroy_restore(run_hook, git_repo, "git clean -fx", originals)
    m = grave.manifest

    captured = {c.path for c in m.captured_files}
    assert set(_IGNORED_TOP) <= captured
    assert set(_IGNORED_TOP) <= grave.destroyed
    assert_captured_bytes(m, originals)
    assert_status_honest(m)
    assert all(s.reason_code == manifest.ReasonCode.IGNORED for s in m.skipped_files)
    for rel, data in _IGNORED_TOP.items():
        assert (Path(git_repo.path) / rel).read_bytes() == data


@pytest.mark.parametrize(
    "command",
    ["git clean -n", "git clean -nd", "git clean --dry-run -d", "git clean -fdn"],
)
def test_pattern_git_clean_dry_run_creates_no_manifest(
    git_repo, reliquary_home, run_hook, command
):
    """git clean with -n or --dry-run matches nothing: no Manifest, nothing stored."""
    # Feature: reliquary-core, requirement 4.2
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_clean_repo(git_repo)

    run = run_hook(hook_payload(git_repo.path, command))

    assert run.exit_code == 0
    assert run.stdout == ""
    assert run.stderr == ""
    assert load_manifests() == []
    assert store_is_empty(reliquary_home)
    for rel, data in originals.items():
        assert (Path(git_repo.path) / rel).read_bytes() == data
