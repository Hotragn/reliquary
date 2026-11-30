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


# ---------------------------------------------------------------------------
# test_pattern_git_reset_hard
# ---------------------------------------------------------------------------

# Committed (HEAD) state for the git reset --hard cases.
_RESET_HEAD = {
    ".gitignore": b"*.log\n",
    "src/app.py": b"print('head app')\n",
    "src/blank.py": b"print('head blank')\n",
    "src/keep.py": b"print('head keep, never edited')\n",
    "docs/readme.txt": b"head docs\n",
    "data.bin": bytes(range(0, 256, 3)),
}
# Work tree edits that were never committed. Staged ones are also in the index.
_RESET_UNSTAGED_EDITS = {
    "src/app.py": "edited app \u00e9\u00e8 not staged\n".encode("utf-8"),
    "src/blank.py": b"",
    "data.bin": bytes(range(255, 0, -5)),
}
_RESET_STAGED_EDITS = {"docs/readme.txt": b"head docs plus a staged edit\n"}
_RESET_STAGED_NEW = {
    "new/added.txt": b"new file that was only ever staged\n",
    "top_added.bin": b"\x00\x01\x02 staged new binary \xff\xfe",
}
# Files that git reset --hard does not touch and the hook must not capture.
_RESET_UNTOUCHED = {
    "scratch.txt": b"untracked, survives reset --hard\n",
    "debug.log": b"ignored, survives reset --hard\n",
}


def _build_reset_repo(repo) -> dict[str, bytes]:
    """Commit HEAD, then edit, stage and add files. Returns the work tree bytes."""
    repo.commit_files(dict(_RESET_HEAD))
    repo.write(_RESET_UNSTAGED_EDITS)
    repo.write(_RESET_STAGED_EDITS)
    repo.write(_RESET_STAGED_NEW)
    repo.write(_RESET_UNTOUCHED)
    repo.git("add", "--", *_RESET_STAGED_EDITS, *_RESET_STAGED_NEW)
    originals = dict(_RESET_HEAD)
    for group in (
        _RESET_UNSTAGED_EDITS,
        _RESET_STAGED_EDITS,
        _RESET_STAGED_NEW,
        _RESET_UNTOUCHED,
    ):
        originals.update(group)
    return originals


@pytest.mark.parametrize("command", ["git reset --hard", "git reset --hard HEAD"])
def test_pattern_git_reset_hard(git_repo, reliquary_home, run_hook, command):
    """git reset --hard captures edited and staged-new files, then restores them.

    Two different restore cases are asserted separately:
    - Files staged as new are deleted by the real command, so a default restore
      recreates them byte-identical and verified.
    - Modified tracked files are reverted, not deleted, so they still exist. A
      default restore must refuse them and leave the HEAD bytes alone. Only an
      explicit overwrite restores the captured bytes, and it first captures the
      HEAD bytes it displaces.
    """
    # Feature: reliquary-core, requirements 4.3, 7.2, 28.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_reset_repo(git_repo)
    root = Path(git_repo.path)

    modified = set(_RESET_UNSTAGED_EDITS) | set(_RESET_STAGED_EDITS)
    staged_new = set(_RESET_STAGED_NEW)

    m = capture_only(run_hook, git_repo, command)

    # Manifest header.
    assert m.pattern_ids == ["git_reset_hard"]
    assert m.command == command
    assert m.tool_name == "execute_bash"
    assert os.path.realpath(m.workspace) == os.path.realpath(git_repo.path)
    assert m.git_root is not None

    # Capture: every tracked file that differs from HEAD (unstaged and
    # staged-only edits) plus every file staged as new, and nothing else.
    captured = {c.path for c in m.captured_files}
    assert captured == modified | staged_new
    assert captured.isdisjoint(_RESET_UNTOUCHED)  # untracked and ignored
    assert "src/keep.py" not in captured  # unmodified tracked file
    assert ".gitignore" not in captured
    assert_captured_bytes(m, originals)
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_status_honest(m)

    # Run the real command, inside the temp repo only.
    run_for_real(git_repo, command)

    # Modified tracked files are reverted to HEAD but still exist.
    for rel in modified:
        assert (root / rel).read_bytes() == _RESET_HEAD[rel], rel
    # Files staged as new are gone, and their parent directory may be too.
    for rel in staged_new:
        assert not (root / rel).exists(), rel
    # Untracked and ignored files are not touched by a hard reset.
    for rel, data in _RESET_UNTOUCHED.items():
        assert (root / rel).read_bytes() == data, rel

    # Case 1, default restore: deleted files come back, survivors are refused.
    result = restore.restore(m.event_id)
    by_path = {e.path: e for e in result.entries}
    assert set(by_path) == captured
    for rel in staged_new:
        entry = by_path[rel]
        assert entry.outcome == manifest.Outcome.RESTORED_VERIFIED, rel
        assert entry.verified is True, rel
        assert entry.outcome_reason is None, rel
        assert entry.displaced_blob is None, rel
        assert (root / rel).read_bytes() == originals[rel], rel
    for rel in modified:
        entry = by_path[rel]
        assert entry.outcome == manifest.Outcome.REFUSED_EXISTS, rel
        assert entry.outcome_reason == manifest.OutcomeReason.TARGET_EXISTS, rel
        assert entry.verified is not True, rel
        assert entry.displaced_blob is None, rel
        # Refusal leaves the file exactly as the reset left it.
        assert (root / rel).read_bytes() == _RESET_HEAD[rel], rel
    assert result.recorded is True
    assert result.all_selected_verified is False  # the refused files
    assert "bytes only" in result.verification_scope_note

    # Case 2, explicit overwrite of the survivors only: the captured bytes
    # return verified, and the HEAD bytes they replace are kept in the Store.
    overwrite = restore.restore(m.event_id, paths=sorted(modified), overwrite=True)
    over_by_path = {e.path: e for e in overwrite.entries}
    for rel in modified:
        entry = over_by_path[rel]
        assert entry.outcome == manifest.Outcome.RESTORED_VERIFIED, rel
        assert entry.verified is True, rel
        assert entry.outcome_reason is None, rel
        assert (root / rel).read_bytes() == originals[rel], rel
        assert entry.displaced_blob == sha256(_RESET_HEAD[rel]), rel
        assert store.read_blob(entry.displaced_blob) == _RESET_HEAD[rel], rel
    for rel in staged_new:
        entry = over_by_path[rel]
        assert entry.outcome == manifest.Outcome.NOT_REQUESTED, rel
        assert entry.outcome_reason == manifest.OutcomeReason.NOT_SELECTED, rel
        assert (root / rel).read_bytes() == originals[rel], rel
    assert overwrite.recorded is True

    # Every restored file now matches what the work tree held before the reset.
    for rel in captured:
        assert (root / rel).read_bytes() == originals[rel], rel
    for rel, data in _RESET_UNTOUCHED.items():
        assert (root / rel).read_bytes() == data, rel
    assert (root / "src/keep.py").read_bytes() == _RESET_HEAD["src/keep.py"]

    # The Manifest keeps both restore records and the original capture data.
    recorded = manifest.read(m.event_id)
    assert len(recorded.restore_records) == 2
    assert recorded.captured_files == m.captured_files
    assert recorded.skipped_files == m.skipped_files
    assert recorded.status == manifest.Status.PROTECTED


# ---------------------------------------------------------------------------
# test_pattern_git_checkout
# ---------------------------------------------------------------------------

# Committed (HEAD) state for the git checkout cases.
_CO_HEAD = {
    ".gitignore": b"*.log\n",
    "src/app.py": b"print('head app')\n",
    "src/util.py": b"print('head util')\n",
    "docs/readme.txt": b"head docs\n",
    "data.bin": bytes(range(0, 256, 5)),
    "staged_only.txt": b"head staged only\n",
    "staged_edit.txt": b"head staged edit\n",
    "gone.txt": b"head gone\n",
    "keep.txt": b"head keep, never edited\n",
}
# Work tree edits that are not staged: the index still holds the HEAD bytes, so
# `git checkout` has something to destroy.
_CO_UNSTAGED_EDITS = {
    "src/app.py": "edited app \u00e9\u00e8 not staged\n".encode("utf-8"),
    "src/util.py": b"",
    "docs/readme.txt": b"head docs plus an unstaged edit\n",
    "data.bin": bytes(range(255, 0, -7)),
}
# Staged and then edited again: the work tree differs from the index, so this
# file is at risk, and the bytes checkout would put back are the staged ones.
_CO_STAGED_VERSION = b"staged version of staged_edit\n"
_CO_STAGED_THEN_EDITED = b"work tree edit made after staging\n"
# Staged only: work tree equals index, so checkout changes nothing here.
_CO_STAGED_ONLY = {"staged_only.txt": b"staged only edit, work tree equals index\n"}
_CO_UNTRACKED = {"scratch.txt": b"untracked, survives checkout\n"}
_CO_IGNORED = {"debug.log": b"ignored, survives checkout\n"}

# What each at-risk file holds in the index, which is what checkout writes back.
_CO_INDEX_BYTES = {
    **{rel: _CO_HEAD[rel] for rel in _CO_UNSTAGED_EDITS},
    "staged_edit.txt": _CO_STAGED_VERSION,
}


def _build_checkout_repo(repo) -> dict[str, bytes]:
    """Commit HEAD, then leave unstaged, staged-only, mixed and deleted changes.

    Returns every file that exists in the work tree with its bytes.
    """
    repo.commit_files(dict(_CO_HEAD))
    repo.write(_CO_UNSTAGED_EDITS)
    repo.write(_CO_STAGED_ONLY)
    repo.write({"staged_edit.txt": _CO_STAGED_VERSION})
    repo.git("add", "--", *_CO_STAGED_ONLY, "staged_edit.txt")
    repo.write({"staged_edit.txt": _CO_STAGED_THEN_EDITED})
    (Path(repo.path) / "gone.txt").unlink()
    repo.write(_CO_UNTRACKED)
    repo.write(_CO_IGNORED)

    originals = dict(_CO_HEAD)
    del originals["gone.txt"]
    for group in (_CO_UNSTAGED_EDITS, _CO_STAGED_ONLY, _CO_UNTRACKED, _CO_IGNORED):
        originals.update(group)
    originals["staged_edit.txt"] = _CO_STAGED_THEN_EDITED
    return originals


@pytest.mark.parametrize(
    "command, scope",
    [
        # Named files: only these two are captured, the other edits stay out.
        (
            "git checkout -- src/app.py docs/readme.txt",
            {"src/app.py", "docs/readme.txt"},
        ),
        # A directory path argument covers the modified files beneath it.
        ("git checkout -- src", {"src/app.py", "src/util.py"}),
        # `.` covers every file whose work tree copy differs from the index.
        (
            "git checkout .",
            {"src/app.py", "src/util.py", "docs/readme.txt", "data.bin", "staged_edit.txt"},
        ),
    ],
)
def test_pattern_git_checkout(git_repo, reliquary_home, run_hook, command, scope):
    """git checkout -- <paths> and git checkout . capture the edits they revert.

    git checkout reverts modified files instead of deleting them, so the files
    still exist afterward. Two restore cases are asserted separately:
    - A default restore refuses every captured file (refused_exists with
      target_exists) and leaves the reverted bytes alone.
    - An explicit overwrite restore brings the captured edits back, verified,
      and first keeps the reverted bytes in the Store as a Displaced_Blob.

    Checkout compares the work tree with the index, so a change that is only
    staged is not at risk, and neither is a file already deleted from the work
    tree.
    """
    # Feature: reliquary-core, requirements 4.4, 7.3, 28.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_checkout_repo(git_repo)
    root = Path(git_repo.path)

    all_at_risk = set(_CO_UNSTAGED_EDITS) | {"staged_edit.txt"}
    assert scope <= all_at_risk
    out_of_scope = all_at_risk - scope

    m = capture_only(run_hook, git_repo, command)

    # Manifest header.
    assert m.pattern_ids == ["git_checkout"]
    assert m.command == command
    assert m.tool_name == "execute_bash"
    assert os.path.realpath(m.workspace) == os.path.realpath(git_repo.path)
    assert m.git_root is not None

    # Capture: exactly the modified files that match the path arguments, with
    # the work tree bytes. Staged-only, deleted, unmodified, untracked and
    # ignored files are never Candidates.
    captured = {c.path for c in m.captured_files}
    assert captured == scope
    for rel in ("staged_only.txt", "gone.txt", "keep.txt", ".gitignore"):
        assert rel not in captured, rel
    assert captured.isdisjoint(_CO_UNTRACKED) and captured.isdisjoint(_CO_IGNORED)
    assert captured.isdisjoint(out_of_scope)
    assert_captured_bytes(m, originals)
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_status_honest(m)

    # Run the real command, inside the temp repo only.
    run_for_real(git_repo, command)

    # In-scope files are reverted to the index bytes but still exist.
    for rel in scope:
        assert (root / rel).read_bytes() == _CO_INDEX_BYTES[rel], rel
    # Files outside the path arguments keep their edits.
    for rel in out_of_scope:
        assert (root / rel).read_bytes() == originals[rel], rel
    # Staged-only edits, untracked and ignored files are untouched.
    for rel, data in {**_CO_STAGED_ONLY, **_CO_UNTRACKED, **_CO_IGNORED}.items():
        assert (root / rel).read_bytes() == data, rel
    assert (root / "keep.txt").read_bytes() == _CO_HEAD["keep.txt"]

    # Case 1, default restore: every file still exists, so all are refused and
    # the reverted bytes stay exactly as checkout left them.
    result = restore.restore(m.event_id)
    by_path = {e.path: e for e in result.entries}
    assert set(by_path) == captured
    for rel in captured:
        entry = by_path[rel]
        assert entry.outcome == manifest.Outcome.REFUSED_EXISTS, rel
        assert entry.outcome_reason == manifest.OutcomeReason.TARGET_EXISTS, rel
        assert entry.verified is not True, rel
        assert entry.displaced_blob is None, rel
        assert (root / rel).read_bytes() == _CO_INDEX_BYTES[rel], rel
    assert result.recorded is True
    assert result.all_selected_verified is False
    assert "bytes only" in result.verification_scope_note

    # Case 2, explicit overwrite: the captured edits return verified, and the
    # bytes they replace are kept in the Store as Displaced_Blobs.
    overwrite = restore.restore(m.event_id, overwrite=True)
    over_by_path = {e.path: e for e in overwrite.entries}
    assert set(over_by_path) == captured
    for rel in captured:
        entry = over_by_path[rel]
        assert entry.outcome == manifest.Outcome.RESTORED_VERIFIED, rel
        assert entry.verified is True, rel
        assert entry.outcome_reason is None, rel
        assert (root / rel).read_bytes() == originals[rel], rel
        assert entry.displaced_blob == sha256(_CO_INDEX_BYTES[rel]), rel
        assert store.read_blob(entry.displaced_blob) == _CO_INDEX_BYTES[rel], rel
    assert overwrite.recorded is True
    assert overwrite.all_selected_verified is True
    assert "bytes only" in overwrite.verification_scope_note

    # The work tree now matches what it held before the command, file for file.
    for rel, data in originals.items():
        assert (root / rel).read_bytes() == data, rel

    # The Manifest keeps both restore records and the original capture data.
    recorded = manifest.read(m.event_id)
    assert len(recorded.restore_records) == 2
    assert recorded.captured_files == m.captured_files
    assert recorded.skipped_files == m.skipped_files
    assert recorded.status == manifest.Status.PROTECTED


# ---------------------------------------------------------------------------
# test_pattern_git_restore
# ---------------------------------------------------------------------------

# Committed (HEAD) state for the git restore cases.
_RS_HEAD = {
    ".gitignore": b"*.log\n",
    "src/app.py": b"print('head app')\n",
    "src/util.py": b"print('head util')\n",
    "docs/readme.txt": b"head docs\n",
    "data.bin": bytes(range(0, 256, 5)),
    "staged_only.txt": b"head staged only\n",
    "staged_edit.txt": b"head staged edit\n",
    "gone.txt": b"head gone\n",
    "keep.txt": b"head keep, never edited\n",
}
# Work tree edits that are not staged: the index still holds the HEAD bytes.
_RS_UNSTAGED_EDITS = {
    "src/app.py": "restore edited app \u00e9\u00e8 not staged\n".encode("utf-8"),
    "src/util.py": b"",
    "docs/readme.txt": b"head docs plus an unstaged edit\n",
    "data.bin": bytes(range(255, 0, -7)),
}
# Staged and then edited again: the work tree differs from the index.
_RS_STAGED_VERSION = b"staged version of staged_edit\n"
_RS_STAGED_THEN_EDITED = b"work tree edit made after staging\n"
# Staged only: the work tree equals the index but differs from HEAD.
_RS_STAGED_ONLY = {"staged_only.txt": b"staged only edit, work tree equals index\n"}
_RS_UNTRACKED = {"scratch.txt": b"untracked, survives restore\n"}
_RS_IGNORED = {"debug.log": b"ignored, survives restore\n"}

# What a plain work tree restore writes back: the index bytes.
_RS_INDEX_BYTES = {
    **{rel: _RS_HEAD[rel] for rel in _RS_UNSTAGED_EDITS},
    "staged_edit.txt": _RS_STAGED_VERSION,
}
# What `--staged --worktree` writes back: the HEAD bytes.
_RS_HEAD_BYTES = {
    **{rel: _RS_HEAD[rel] for rel in _RS_UNSTAGED_EDITS},
    "staged_only.txt": _RS_HEAD["staged_only.txt"],
    "staged_edit.txt": _RS_HEAD["staged_edit.txt"],
}


def _build_restore_repo(repo) -> dict[str, bytes]:
    """Commit HEAD, then leave unstaged, staged-only, mixed and deleted changes.

    Returns every file that exists in the work tree with its bytes.
    """
    repo.commit_files(dict(_RS_HEAD))
    repo.write(_RS_UNSTAGED_EDITS)
    repo.write(_RS_STAGED_ONLY)
    repo.write({"staged_edit.txt": _RS_STAGED_VERSION})
    repo.git("add", "--", *_RS_STAGED_ONLY, "staged_edit.txt")
    repo.write({"staged_edit.txt": _RS_STAGED_THEN_EDITED})
    (Path(repo.path) / "gone.txt").unlink()
    repo.write(_RS_UNTRACKED)
    repo.write(_RS_IGNORED)

    originals = dict(_RS_HEAD)
    del originals["gone.txt"]
    for group in (_RS_UNSTAGED_EDITS, _RS_STAGED_ONLY, _RS_UNTRACKED, _RS_IGNORED):
        originals.update(group)
    originals["staged_edit.txt"] = _RS_STAGED_THEN_EDITED
    return originals


@pytest.mark.parametrize(
    "command, scope, after",
    [
        # Named files: only these two are captured, the other edits stay out.
        (
            "git restore src/app.py docs/readme.txt",
            {"src/app.py", "docs/readme.txt"},
            _RS_INDEX_BYTES,
        ),
        # `.` covers every file whose work tree copy differs from the index.
        (
            "git restore .",
            {"src/app.py", "src/util.py", "docs/readme.txt", "data.bin", "staged_edit.txt"},
            _RS_INDEX_BYTES,
        ),
        # With --staged --worktree the work tree is reset to HEAD, so a change
        # that is only staged is at risk too.
        (
            "git restore --staged --worktree .",
            {
                "src/app.py",
                "src/util.py",
                "docs/readme.txt",
                "data.bin",
                "staged_only.txt",
                "staged_edit.txt",
            },
            _RS_HEAD_BYTES,
        ),
        # Short options, with a directory path argument.
        ("git restore -S -W src", {"src/app.py", "src/util.py"}, _RS_HEAD_BYTES),
    ],
)
def test_pattern_git_restore(git_repo, reliquary_home, run_hook, command, scope, after):
    """git restore of the work tree captures the edits it reverts.

    git restore reverts modified files instead of deleting them, so the files
    still exist afterward. Two restore cases are asserted separately:
    - A default restore refuses every captured file (refused_exists with
      target_exists) and leaves the reverted bytes alone.
    - An explicit overwrite restore brings the captured edits back, verified,
      and first keeps the reverted bytes in the Store as a Displaced_Blob.

    A plain `git restore` compares the work tree with the index, so a change
    that is only staged is not at risk. With `--staged --worktree` the source
    is HEAD, so it is. `git restore --staged` alone leaves the work tree
    alone and creates no Manifest (checked in a separate test).
    """
    # Feature: reliquary-core, requirements 4.5, 7.3, 28.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_restore_repo(git_repo)
    root = Path(git_repo.path)

    reverted = set(after)
    assert scope <= reverted
    out_of_scope = (set(_RS_UNSTAGED_EDITS) | {"staged_edit.txt"}) - scope

    m = capture_only(run_hook, git_repo, command)

    # Manifest header.
    assert m.pattern_ids == ["git_restore"]
    assert m.command == command
    assert m.tool_name == "execute_bash"
    assert os.path.realpath(m.workspace) == os.path.realpath(git_repo.path)
    assert m.git_root is not None

    # Capture: exactly the files the command would revert, with the work tree
    # bytes. Deleted, unmodified, untracked and ignored files are never
    # Candidates.
    captured = {c.path for c in m.captured_files}
    assert captured == scope
    for rel in ("gone.txt", "keep.txt", ".gitignore"):
        assert rel not in captured, rel
    assert captured.isdisjoint(_RS_UNTRACKED) and captured.isdisjoint(_RS_IGNORED)
    assert captured.isdisjoint(out_of_scope)
    if "--staged" not in command and "-S" not in command:
        assert "staged_only.txt" not in captured
    assert_captured_bytes(m, originals)
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_status_honest(m)

    # Run the real command, inside the temp repo only.
    run_for_real(git_repo, command)

    # In-scope files are reverted but still exist.
    for rel in scope:
        assert (root / rel).read_bytes() == after[rel], rel
    # Files outside the path arguments keep their edits.
    for rel in out_of_scope:
        assert (root / rel).read_bytes() == originals[rel], rel
    # Untracked and ignored files are untouched.
    for rel, data in {**_RS_UNTRACKED, **_RS_IGNORED}.items():
        assert (root / rel).read_bytes() == data, rel
    assert (root / "keep.txt").read_bytes() == _RS_HEAD["keep.txt"]

    # Case 1, default restore: every file still exists, so all are refused and
    # the reverted bytes stay exactly as the command left them.
    result = restore.restore(m.event_id)
    by_path = {e.path: e for e in result.entries}
    assert set(by_path) == captured
    for rel in captured:
        entry = by_path[rel]
        assert entry.outcome == manifest.Outcome.REFUSED_EXISTS, rel
        assert entry.outcome_reason == manifest.OutcomeReason.TARGET_EXISTS, rel
        assert entry.verified is not True, rel
        assert entry.displaced_blob is None, rel
        assert (root / rel).read_bytes() == after[rel], rel
    assert result.recorded is True
    assert result.all_selected_verified is False
    assert "bytes only" in result.verification_scope_note

    # Case 2, explicit overwrite: the captured edits return verified, and the
    # bytes they replace are kept in the Store as Displaced_Blobs.
    overwrite = restore.restore(m.event_id, overwrite=True)
    over_by_path = {e.path: e for e in overwrite.entries}
    assert set(over_by_path) == captured
    for rel in captured:
        entry = over_by_path[rel]
        assert entry.outcome == manifest.Outcome.RESTORED_VERIFIED, rel
        assert entry.verified is True, rel
        assert entry.outcome_reason is None, rel
        assert (root / rel).read_bytes() == originals[rel], rel
        assert entry.displaced_blob == sha256(after[rel]), rel
        assert store.read_blob(entry.displaced_blob) == after[rel], rel
    assert overwrite.recorded is True
    assert overwrite.all_selected_verified is True
    assert "bytes only" in overwrite.verification_scope_note

    # The work tree now matches what it held before the command, file for file.
    for rel, data in originals.items():
        assert (root / rel).read_bytes() == data, rel

    # The Manifest keeps both restore records and the original capture data.
    recorded = manifest.read(m.event_id)
    assert len(recorded.restore_records) == 2
    assert recorded.captured_files == m.captured_files
    assert recorded.skipped_files == m.skipped_files
    assert recorded.status == manifest.Status.PROTECTED


@pytest.mark.parametrize(
    "command",
    [
        "git restore --staged src/app.py",
        "git restore -S src/app.py docs/readme.txt",
        "git restore --staged .",
    ],
)
def test_pattern_git_restore_staged_only_creates_no_manifest(
    git_repo, reliquary_home, run_hook, command
):
    """`git restore --staged` leaves the work tree alone, so nothing is at risk."""
    # Feature: reliquary-core, requirements 4.5, 28.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    _build_restore_repo(git_repo)

    run = run_hook(hook_payload(git_repo.path, command))

    assert run.exit_code == 0
    assert run.stdout == ""
    assert run.stderr == ""
    assert load_manifests() == []
    assert store_is_empty(reliquary_home)


# ---------------------------------------------------------------------------
# test_pattern_git_stash_untracked
# ---------------------------------------------------------------------------

# Committed (HEAD) state for the git stash -u cases.
_ST_HEAD = {
    ".gitignore": b"*.log\n",
    "src/app.py": b"print('head app')\n",
    "src/util.py": b"print('head util')\n",
    "staged_only.txt": b"head staged only\n",
    "keep.txt": b"head keep, never edited\n",
}
# Work tree edits that were never committed. Stash reverts them to HEAD.
_ST_UNSTAGED_EDITS = {
    "src/app.py": "stash edited app \u00e9\u00e8 not staged\n".encode("utf-8"),
    "src/util.py": b"",
}
_ST_STAGED_EDITS = {"staged_only.txt": b"staged only edit, work tree equals index\n"}
# Staged as new: not in HEAD, so stash removes the file from the work tree.
_ST_STAGED_NEW = {"new/added.txt": b"new file that was only ever staged\n"}
_ST_UNTRACKED = {
    "scratch.bin": bytes(range(256)),
    "empty.dat": b"",
    "notes/draft.md": b"nested untracked draft\n",
    "deep/a/b/c.txt": "deeply nested \u00e9 untracked\n".encode("utf-8"),
}
# Ignored files are not stashed by -u, and the hook must not capture them.
_ST_IGNORED = {"debug.log": b"ignored, survives stash -u\n"}


def _build_stash_repo(repo) -> dict[str, bytes]:
    """Commit HEAD, then edit, stage, add untracked and ignored files.

    Returns every file in the work tree with its bytes.
    """
    repo.commit_files(dict(_ST_HEAD))
    repo.write(_ST_UNSTAGED_EDITS)
    repo.write(_ST_STAGED_EDITS)
    repo.write(_ST_STAGED_NEW)
    repo.write(_ST_UNTRACKED)
    repo.write(_ST_IGNORED)
    repo.git("add", "--", *_ST_STAGED_EDITS, *_ST_STAGED_NEW)
    originals = dict(_ST_HEAD)
    for group in (
        _ST_UNSTAGED_EDITS,
        _ST_STAGED_EDITS,
        _ST_STAGED_NEW,
        _ST_UNTRACKED,
        _ST_IGNORED,
    ):
        originals.update(group)
    return originals


@pytest.mark.parametrize(
    "command",
    [
        "git stash -u",
        "git stash --include-untracked",
        "git stash push -u",
        "git stash push --include-untracked",
        "git stash push -u -m 'synthetic message'",
    ],
)
def test_pattern_git_stash_untracked(git_repo, reliquary_home, run_hook, command):
    """git stash -u captures modified and untracked files, then restores them.

    Two restore cases are asserted separately:
    - Untracked files and files staged as new are removed by the real command,
      so a default restore recreates them byte-identical and verified.
    - Modified tracked files are reverted to HEAD, not deleted, so they still
      exist. A default restore must refuse them and leave the HEAD bytes alone.
      Only an explicit overwrite brings the captured bytes back, and it first
      keeps the HEAD bytes it displaces in the Store.

    Ignored files are neither stashed nor captured.
    """
    # Feature: reliquary-core, requirements 4.6, 7.4, 28.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_stash_repo(git_repo)
    root = Path(git_repo.path)

    modified = set(_ST_UNSTAGED_EDITS) | set(_ST_STAGED_EDITS)
    removed = set(_ST_UNTRACKED) | set(_ST_STAGED_NEW)

    m = capture_only(run_hook, git_repo, command)

    # Manifest header.
    assert m.pattern_ids == ["git_stash_untracked"]
    assert m.command == command
    assert m.tool_name == "execute_bash"
    assert os.path.realpath(m.workspace) == os.path.realpath(git_repo.path)
    assert m.git_root is not None

    # Capture: tracked files that differ from HEAD, files staged as new and
    # untracked files, and nothing else.
    captured = {c.path for c in m.captured_files}
    assert captured == modified | removed
    assert captured.isdisjoint(_ST_IGNORED)
    assert "keep.txt" not in captured  # unmodified tracked file
    assert ".gitignore" not in captured
    assert_captured_bytes(m, originals)
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_status_honest(m)

    # Run the real command, inside the temp repo only.
    run_for_real(git_repo, command)

    # Modified tracked files are reverted to HEAD but still exist.
    for rel in modified:
        assert (root / rel).read_bytes() == _ST_HEAD[rel], rel
    # Untracked files and files staged as new are gone.
    for rel in removed:
        assert not (root / rel).exists(), rel
    # Ignored files and unmodified tracked files are not touched.
    for rel, data in _ST_IGNORED.items():
        assert (root / rel).read_bytes() == data, rel
    assert (root / "keep.txt").read_bytes() == _ST_HEAD["keep.txt"]

    # Case 1, default restore: removed files come back, survivors are refused.
    result = restore.restore(m.event_id)
    by_path = {e.path: e for e in result.entries}
    assert set(by_path) == captured
    for rel in removed:
        entry = by_path[rel]
        assert entry.outcome == manifest.Outcome.RESTORED_VERIFIED, rel
        assert entry.verified is True, rel
        assert entry.outcome_reason is None, rel
        assert entry.displaced_blob is None, rel
        assert (root / rel).read_bytes() == originals[rel], rel
    for rel in modified:
        entry = by_path[rel]
        assert entry.outcome == manifest.Outcome.REFUSED_EXISTS, rel
        assert entry.outcome_reason == manifest.OutcomeReason.TARGET_EXISTS, rel
        assert entry.verified is not True, rel
        assert entry.displaced_blob is None, rel
        # Refusal leaves the file exactly as the stash left it.
        assert (root / rel).read_bytes() == _ST_HEAD[rel], rel
    assert result.recorded is True
    assert result.all_selected_verified is False  # the refused files
    assert "bytes only" in result.verification_scope_note

    # Case 2, explicit overwrite of the survivors only: the captured bytes
    # return verified, and the HEAD bytes they replace are kept in the Store.
    overwrite = restore.restore(m.event_id, paths=sorted(modified), overwrite=True)
    over_by_path = {e.path: e for e in overwrite.entries}
    for rel in modified:
        entry = over_by_path[rel]
        assert entry.outcome == manifest.Outcome.RESTORED_VERIFIED, rel
        assert entry.verified is True, rel
        assert entry.outcome_reason is None, rel
        assert (root / rel).read_bytes() == originals[rel], rel
        assert entry.displaced_blob == sha256(_ST_HEAD[rel]), rel
        assert store.read_blob(entry.displaced_blob) == _ST_HEAD[rel], rel
    for rel in removed:
        entry = over_by_path[rel]
        assert entry.outcome == manifest.Outcome.NOT_REQUESTED, rel
        assert entry.outcome_reason == manifest.OutcomeReason.NOT_SELECTED, rel
        assert (root / rel).read_bytes() == originals[rel], rel
    assert overwrite.recorded is True

    # The work tree now matches what it held before the command, file for file.
    for rel, data in originals.items():
        assert (root / rel).read_bytes() == data, rel

    # The Manifest keeps both restore records and the original capture data.
    recorded = manifest.read(m.event_id)
    assert len(recorded.restore_records) == 2
    assert recorded.captured_files == m.captured_files
    assert recorded.skipped_files == m.skipped_files
    assert recorded.status == manifest.Status.PROTECTED


def test_pattern_git_stash_untracked_with_pathspec(git_repo, reliquary_home, run_hook):
    """git stash push -u -- <paths> captures only the files under those paths."""
    # Feature: reliquary-core, requirements 4.6, 7.4, 28.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_stash_repo(git_repo)
    root = Path(git_repo.path)
    command = "git stash push -u -- notes src/app.py"

    scope = {"notes/draft.md", "src/app.py"}
    m = capture_only(run_hook, git_repo, command)

    assert m.pattern_ids == ["git_stash_untracked"]
    assert {c.path for c in m.captured_files} == scope
    assert_captured_bytes(m, originals)
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_status_honest(m)

    run_for_real(git_repo, command)

    assert not (root / "notes/draft.md").exists()
    assert (root / "src/app.py").read_bytes() == _ST_HEAD["src/app.py"]
    # Everything outside the pathspec keeps its bytes.
    for rel, data in originals.items():
        if rel not in scope:
            assert (root / rel).read_bytes() == data, rel

    result = restore.restore(m.event_id)
    by_path = {e.path: e for e in result.entries}
    assert by_path["notes/draft.md"].outcome == manifest.Outcome.RESTORED_VERIFIED
    assert by_path["notes/draft.md"].verified is True
    assert (root / "notes/draft.md").read_bytes() == originals["notes/draft.md"]
    assert by_path["src/app.py"].outcome == manifest.Outcome.REFUSED_EXISTS
    assert (root / "src/app.py").read_bytes() == _ST_HEAD["src/app.py"]


@pytest.mark.parametrize(
    "command",
    [
        "git stash",
        "git stash push",
        "git stash push -m 'synthetic message'",
        "git stash save synthetic wip",
        "git stash list",
    ],
)
def test_pattern_git_stash_untracked_plain_stash_creates_no_manifest(
    git_repo, reliquary_home, run_hook, command
):
    """A stash without -u or --include-untracked matches nothing: no Manifest."""
    # Feature: reliquary-core, requirements 4.6, 28.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_stash_repo(git_repo)

    run = run_hook(hook_payload(git_repo.path, command))

    assert run.exit_code == 0
    assert run.stdout == ""
    assert run.stderr == ""
    assert load_manifests() == []
    assert store_is_empty(reliquary_home)
    for rel, data in originals.items():
        assert (Path(git_repo.path) / rel).read_bytes() == data


# ---------------------------------------------------------------------------
# test_pattern_rm
# ---------------------------------------------------------------------------

# Synthetic work tree for the rm cases.
_RM_TRACKED = {
    ".gitignore": b"*.log\nbuild/\n",
    "src/app.py": b"print('rm tracked original')\n",
    "docs/readme.txt": b"rm tracked docs\n",
}
_RM_TRACKED_EDIT = {"src/app.py": b"print('uncommitted edit made before rm')\n"}
_RM_TOP = {
    "scratch.txt": b"rm scratch note\n",
    "empty.dat": b"",
    "bin.dat": bytes(range(256)),
    "unicode.txt": "rm unicode \u00e9\u00e8 note\n".encode("utf-8"),
}
_RM_TREE = {
    "tree/a.txt": b"tree top file\n",
    "tree/sub/b.bin": b"\x00\x01 tree sub binary \xff",
    "tree/sub/d.bin": b"second tree sub binary\n",
    "tree/sub/deep/c.txt": b"deeply nested tree file\n",
}
_RM_IGNORED = {"debug.log": b"rm ignored log\n", "build/out.o": b"\x7fELF rm synthetic object\n"}


def _rm_files() -> dict[str, bytes]:
    """Every file of the rm work tree with the bytes it holds before the command."""
    files = dict(_RM_TRACKED)
    files.update(_RM_TRACKED_EDIT)
    files.update(_RM_TOP)
    files.update(_RM_TREE)
    files.update(_RM_IGNORED)
    return files


def _build_rm_repo(repo) -> dict[str, bytes]:
    """Commit the tracked files, then add an edit, untracked and ignored files."""
    repo.commit_files(dict(_RM_TRACKED))
    repo.write({**_RM_TRACKED_EDIT, **_RM_TOP, **_RM_TREE, **_RM_IGNORED})
    return _rm_files()


def _assert_rm_header(m: manifest.Manifest, command: str, *, git: bool, workspace: Path) -> None:
    assert m.pattern_ids == ["rm"]
    assert m.command == command
    assert m.tool_name == "execute_bash"
    assert os.path.realpath(m.workspace) == os.path.realpath(workspace)
    assert (m.git_root is not None) is git


def _skipped_codes(m: manifest.Manifest) -> dict[str, str]:
    return {s.path: s.reason_code.value for s in m.skipped_files}


@pytest.mark.parametrize(
    "command, expected",
    [
        ("rm scratch.txt", {"scratch.txt"}),
        ("rm -f scratch.txt empty.dat", {"scratch.txt", "empty.dat"}),
        ("rm -f ./bin.dat unicode.txt", {"bin.dat", "unicode.txt"}),
        # A tracked file with an uncommitted edit: the edit is what is at risk.
        ("rm src/app.py", {"src/app.py"}),
        ("rm -r tree", set(_RM_TREE)),
        ("rm -rf tree/", set(_RM_TREE)),
        ("rm -R tree", set(_RM_TREE)),
        ("rm --recursive --force tree", set(_RM_TREE)),
        ("rm -r tree/sub", {"tree/sub/b.bin", "tree/sub/d.bin", "tree/sub/deep/c.txt"}),
        ("rm -rf tree scratch.txt", set(_RM_TREE) | {"scratch.txt"}),
        # Glob operands expand against the filesystem.
        ("rm -f tree/sub/*.bin", {"tree/sub/b.bin", "tree/sub/d.bin"}),
        ("rm *.txt", {"scratch.txt", "unicode.txt"}),
        ("rm -rf tree/s*", {"tree/sub/b.bin", "tree/sub/d.bin", "tree/sub/deep/c.txt"}),
    ],
)
def test_pattern_rm(git_repo, reliquary_home, run_hook, command, expected):
    """rm file, -f, -r and -rf are captured, destroyed for real, then restored."""
    # Feature: reliquary-core, requirements 4.7, 7.5, 28.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_rm_repo(git_repo)
    root = Path(git_repo.path)

    grave = capture_destroy_restore(run_hook, git_repo, command, originals)
    m = grave.manifest

    _assert_rm_header(m, command, git=True, workspace=root)

    # Capture: exactly the named files, recursively for directory operands.
    captured = {c.path for c in m.captured_files}
    assert captured == expected
    assert_captured_bytes(m, originals)
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_status_honest(m)

    # The real rm destroyed every captured file, so the restore did real work,
    # and each file is back with the bytes it had before.
    assert grave.destroyed == expected
    assert grave.result is not None
    assert grave.result.all_selected_verified is True
    for rel in expected:
        assert (root / rel).read_bytes() == originals[rel], rel

    # Nothing outside the command was touched.
    for rel, data in originals.items():
        assert (root / rel).read_bytes() == data, rel


def test_pattern_rm_directory_without_recursive_captures_nothing(
    git_repo, reliquary_home, run_hook
):
    """A directory operand without -r gives no Candidates: rm refuses it too."""
    # Feature: reliquary-core, requirements 4.7, 7.5
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_rm_repo(git_repo)
    root = Path(git_repo.path)

    # Directory alone: the pattern matches, nothing is at risk. Not run for
    # real, because rm exits non-zero on a directory without -r.
    m = capture_only(run_hook, git_repo, "rm tree")
    _assert_rm_header(m, "rm tree", git=True, workspace=root)
    assert m.captured_files == []
    assert m.skipped_files == []
    assert m.candidates == []
    assert m.status == manifest.Status.NOTHING_AT_RISK
    assert any(r.code == "no_candidates" for r in m.status_reasons)

    # Directory plus a file: only the file is captured, nothing from the tree.
    m = capture_only(run_hook, git_repo, "rm tree scratch.txt")
    assert {c.path for c in m.captured_files} == {"scratch.txt"}
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_captured_bytes(m, originals)

    # A glob that matches nothing, and a missing file, are not Candidates.
    m = capture_only(run_hook, git_repo, "rm -f no_such_*.zzz missing.txt")
    assert m.status == manifest.Status.NOTHING_AT_RISK
    assert m.candidates == []

    for rel, data in originals.items():
        assert (root / rel).read_bytes() == data, rel


def test_pattern_rm_symlink_operand_is_skipped(git_repo, reliquary_home, run_hook):
    """A symlink operand is skipped as `symlink`, the honest status is PARTIAL."""
    # Feature: reliquary-core, requirements 4.7, 7.5, 9.5
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_rm_repo(git_repo)
    root = Path(git_repo.path)
    os.symlink("scratch.txt", root / "link.txt")
    os.symlink("tree", root / "treelink")

    # A link next to a regular file: the file is captured, the link is not.
    command = "rm link.txt bin.dat"
    grave = capture_destroy_restore(run_hook, git_repo, command, originals)
    m = grave.manifest
    assert {c.path for c in m.captured_files} == {"bin.dat"}
    assert _skipped_codes(m) == {"link.txt": "symlink"}
    assert m.status == manifest.Status.PARTIAL
    assert any(r.code == "symlink" for r in m.status_reasons)
    assert_status_honest(m)
    assert not (root / "link.txt").is_symlink()
    assert (root / "bin.dat").read_bytes() == originals["bin.dat"]
    # The skipped link is reported as not captured, never silently restored.
    assert grave.result is not None
    link_entry = next(e for e in grave.result.entries if e.path == "link.txt")
    assert link_entry.outcome == manifest.Outcome.FAILED
    assert link_entry.outcome_reason == manifest.OutcomeReason.NOT_CAPTURED
    assert not (root / "link.txt").exists()

    # A link to a directory with -r: rm removes only the link, so nothing from
    # the tree is a Candidate, and the link is the only entry.
    command = "rm -r treelink"
    grave = capture_destroy_restore(run_hook, git_repo, command, originals)
    m = grave.manifest
    assert m.captured_files == []
    assert _skipped_codes(m) == {"treelink": "symlink"}
    assert m.status == manifest.Status.NOT_PROTECTED
    assert_status_honest(m)
    for rel in _RM_TREE:
        assert (root / rel).read_bytes() == originals[rel], rel


def test_pattern_rm_ignored_file_named_explicitly_is_skipped(git_repo, reliquary_home, run_hook):
    """An ignored file named by rm is skipped as `ignored`, never faked as protected."""
    # Feature: reliquary-core, requirements 4.7, 7.5, 8.1, 8.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_rm_repo(git_repo)
    root = Path(git_repo.path)

    # Ignored plus ordinary: PARTIAL, with the reason.
    grave = capture_destroy_restore(run_hook, git_repo, "rm debug.log scratch.txt", originals)
    m = grave.manifest
    assert {c.path for c in m.captured_files} == {"scratch.txt"}
    assert _skipped_codes(m) == {"debug.log": "ignored"}
    assert m.status == manifest.Status.PARTIAL
    assert any(r.code == "ignored" for r in m.status_reasons)
    assert_status_honest(m)
    assert not (root / "debug.log").exists()  # destroyed and not recoverable

    # Only an ignored file: nothing captured, so NOT_PROTECTED.
    m = capture_only(run_hook, git_repo, "rm -f build/out.o")
    assert m.captured_files == []
    assert _skipped_codes(m) == {"build/out.o": "ignored"}
    assert m.status == manifest.Status.NOT_PROTECTED
    assert any(r.code == "ignored" for r in m.status_reasons)
    assert_status_honest(m)

    # A recursive rm over an ignored directory lists each file, not the directory.
    m = capture_only(run_hook, git_repo, "rm -rf build tree")
    assert {c.path for c in m.captured_files} == set(_RM_TREE)
    assert _skipped_codes(m) == {"build/out.o": "ignored"}
    assert m.status == manifest.Status.PARTIAL
    assert_status_honest(m)


def test_pattern_rm_ignored_file_is_captured_when_allowlisted(git_repo, reliquary_home, run_hook):
    """The allowlist opts an ignored file named by rm in to capture."""
    # Feature: reliquary-core, requirements 8.2, 8.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS, allowlist=["*.log"])
    originals = _build_rm_repo(git_repo)

    grave = capture_destroy_restore(run_hook, git_repo, "rm debug.log", originals)
    m = grave.manifest
    assert {c.path for c in m.captured_files} == {"debug.log"}
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert grave.destroyed == {"debug.log"}
    assert (Path(git_repo.path) / "debug.log").read_bytes() == originals["debug.log"]


def test_pattern_rm_variable_operand_is_unresolvable(
    git_repo, reliquary_home, run_hook, monkeypatch
):
    """A $VAR operand is listed as `unresolvable_target`, the rest is still captured."""
    # Feature: reliquary-core, requirements 4.7, 7.9
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    monkeypatch.delenv("RQ_UNSET_TARGET", raising=False)
    git_repo.env.pop("RQ_UNSET_TARGET", None)
    originals = _build_rm_repo(git_repo)
    root = Path(git_repo.path)

    # The variable is unset, so the shell drops it and rm -f runs fine for real.
    command = "rm -f $RQ_UNSET_TARGET scratch.txt"
    grave = capture_destroy_restore(run_hook, git_repo, command, originals)
    m = grave.manifest
    assert {c.path for c in m.captured_files} == {"scratch.txt"}
    assert len(m.skipped_files) == 1
    assert m.skipped_files[0].reason_code == manifest.ReasonCode.UNRESOLVABLE_TARGET
    assert "RQ_UNSET_TARGET" in m.skipped_files[0].path
    assert m.status == manifest.Status.PARTIAL
    assert any(r.code == "unresolvable_target" for r in m.status_reasons)
    assert_status_honest(m)

    # Variable forms that would reach outside the tree if expanded: the hook
    # must only read them, so these are never run for real.
    for variant in ('rm -rf "$RQ_UNSET_TARGET/x"', "rm -f ${RQ_UNSET_TARGET}/x", "rm -f $(echo x)"):
        m = capture_only(run_hook, git_repo, variant)
        assert m.captured_files == [], variant
        assert len(m.skipped_files) == 1, variant
        assert m.skipped_files[0].reason_code == manifest.ReasonCode.UNRESOLVABLE_TARGET, variant
        assert m.status == manifest.Status.NOT_PROTECTED, variant
        assert_status_honest(m)

    for rel, data in originals.items():
        assert (root / rel).read_bytes() == data, rel


# Non-git case: a plain temp directory, no repository, explicit targets only.


@dataclass
class _PlainDir:
    """A plain (non-git) work directory for the explicit-target cases."""

    path: Path
    env: dict


@pytest.fixture
def plain_dir(tmp_path: Path, reliquary_home: Path, monkeypatch: pytest.MonkeyPatch) -> _PlainDir:
    """A temp directory that is not inside any git work tree."""
    # The ceiling keeps git from looking above tmp_path for a repository.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.delenv("RQ_UNSET_TARGET", raising=False)
    work = tmp_path / "plain"
    work.mkdir()
    for rel, data in {**_RM_TOP, **_RM_TREE, **_RM_IGNORED, ".gitignore": b"*.log\n"}.items():
        target = work / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (tmp_path / "outside.txt").write_bytes(b"outside the workspace\n")
    return _PlainDir(path=work, env=dict(os.environ))


def _plain_rm_for_real(plain: _PlainDir, tmp_path: Path, command: str) -> None:
    """Run the command for real, only inside a temp directory."""
    work = plain.path.resolve()
    assert work.is_relative_to(tmp_path.resolve()), "refusing to run outside tmp_path"
    assert not work.is_relative_to(Path(__file__).resolve().parents[1])
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=str(plain.path),
        env=plain.env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, f"command failed: {command!r} ({result.returncode})"


@pytest.mark.parametrize(
    "command, expected",
    [
        ("rm scratch.txt", {"scratch.txt"}),
        ("rm -f scratch.txt empty.dat", {"scratch.txt", "empty.dat"}),
        ("rm -rf tree/", set(_RM_TREE)),
        ("rm -r tree scratch.txt", set(_RM_TREE) | {"scratch.txt"}),
        ("rm -f *.txt", {"scratch.txt", "unicode.txt"}),
        # No git here, so there are no ignore rules: the .log file is captured.
        ("rm -f debug.log", {"debug.log"}),
    ],
)
def test_pattern_rm_outside_a_git_repo(
    plain_dir, tmp_path, reliquary_home, run_hook, command, expected
):
    """Outside a work tree, explicit targets inside the Workspace are captured."""
    # Feature: reliquary-core, requirements 4.7, 6.2, 6.4, 7.5
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    root = plain_dir.path
    originals = {
        rel: (root / rel).read_bytes()
        for rel in (*_RM_TOP, *_RM_TREE, "debug.log", ".gitignore")
    }

    m = capture_only(run_hook, plain_dir, command)
    _assert_rm_header(m, command, git=False, workspace=root)
    assert m.git_root is None
    assert {c.path for c in m.captured_files} == expected
    assert_captured_bytes(m, originals)
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_status_honest(m)

    _plain_rm_for_real(plain_dir, tmp_path, command)
    for rel in expected:
        assert not (root / rel).exists(), rel

    result = restore.restore(m.event_id)
    assert result.recorded is True
    assert result.all_selected_verified is True
    assert "bytes only" in result.verification_scope_note
    by_path = {e.path: e for e in result.entries}
    assert set(by_path) == expected
    for rel in expected:
        assert by_path[rel].outcome == manifest.Outcome.RESTORED_VERIFIED, rel
        assert by_path[rel].verified is True, rel
    for rel, data in originals.items():
        assert (root / rel).read_bytes() == data, rel


def test_pattern_rm_outside_a_git_repo_skips_unsafe_targets(
    plain_dir, tmp_path, reliquary_home, run_hook
):
    """Without git, a symlink, an outside path and a $VAR are each skipped with a reason."""
    # Feature: reliquary-core, requirements 6.4, 7.9, 9.4, 9.5
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    root = plain_dir.path
    os.symlink("scratch.txt", root / "link.txt")

    # Symlink and outside the Workspace, run for real: both only inside tmp_path.
    command = "rm -f link.txt ../outside.txt bin.dat"
    m = capture_only(run_hook, plain_dir, command)
    assert {c.path for c in m.captured_files} == {"bin.dat"}
    assert _skipped_codes(m) == {
        "link.txt": "symlink",
        "../outside.txt": "outside_workspace",
    }
    assert m.status == manifest.Status.PARTIAL
    assert_status_honest(m)
    _plain_rm_for_real(plain_dir, tmp_path, command)
    assert not (root / "bin.dat").exists()
    result = restore.restore(m.event_id)
    assert (root / "bin.dat").read_bytes() == _RM_TOP["bin.dat"]
    assert not (tmp_path / "outside.txt").exists()  # never restored outside
    by_path = {e.path: e for e in result.entries}
    assert by_path["bin.dat"].verified is True
    for rel in ("link.txt", "../outside.txt"):
        assert by_path[rel].outcome == manifest.Outcome.FAILED, rel
        assert by_path[rel].outcome_reason == manifest.OutcomeReason.NOT_CAPTURED, rel

    # A variable operand is unresolvable here too. Read only, not run for real.
    m = capture_only(run_hook, plain_dir, "rm -f $RQ_UNSET_TARGET scratch.txt")
    assert {c.path for c in m.captured_files} == {"scratch.txt"}
    assert [s.reason_code for s in m.skipped_files] == [manifest.ReasonCode.UNRESOLVABLE_TARGET]
    assert m.status == manifest.Status.PARTIAL
    assert_status_honest(m)


# ---------------------------------------------------------------------------
# test_pattern_mv_overwrite
# ---------------------------------------------------------------------------

# Synthetic work tree for the mv cases.
_MV_TRACKED = {
    ".gitignore": b"*.log\n",
    "src/app.py": b"print('mv tracked original')\n",
}
_MV_EDIT = {"src/app.py": b"print('uncommitted edit made before mv')\n"}
_MV_FILES = {
    "new.txt": b"mv source new\n",
    "old.txt": "mv old destination \u00e9\u00e8\n".encode("utf-8"),
    "a.txt": b"mv source a\n",
    "b.txt": b"mv source b\n",
    "c.txt": b"mv source c\n",
    "empty_src.dat": b"",
    "bin_src.dat": bytes(range(256)),
    "dest/a.txt": b"mv dest a, about to be replaced\n",
    "dest/b.txt": b"\x00\x01 mv dest b binary \xff",
    "dest/new.txt": b"mv dest new, about to be replaced\n",
    "dest/keep.txt": b"mv dest keep, never replaced\n",
}


def _build_mv_repo(repo) -> dict[str, bytes]:
    """Commit the tracked files, then add an edit and untracked files."""
    repo.commit_files(dict(_MV_TRACKED))
    repo.write({**_MV_EDIT, **_MV_FILES})
    originals = dict(_MV_TRACKED)
    originals.update(_MV_EDIT)
    originals.update(_MV_FILES)
    return originals


def _run_mv_tolerant(root: Path, tmp_path: Path, env: dict, command: str) -> None:
    """Run `command` for real inside a temp dir, ignoring its exit code.

    `mv -n` exits non-zero on some coreutils versions when it skips a file, so
    the exit code is not part of what these cases check.
    """
    work = root.resolve()
    assert work.is_relative_to(tmp_path.resolve()), "refusing to run outside tmp_path"
    assert not work.is_relative_to(Path(__file__).resolve().parents[1])
    subprocess.run(
        ["bash", "-c", command],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _check_mv_grave(
    run_hook,
    repo,
    tmp_path: Path,
    command: str,
    originals: dict[str, bytes],
    expected: dict[str, str],
    *,
    git: bool,
    other_sources: frozenset[str] = frozenset(),
) -> None:
    """Capture, run mv for real, then check refusal and overwrite restore.

    `expected` maps each replaced destination path to the source path whose
    bytes the mv moves in. `other_sources` names sources that the mv moves
    without replacing anything, so they are gone afterward too.
    """
    root = Path(repo.path)
    m = capture_only(run_hook, repo, command)

    # Manifest header.
    assert m.pattern_ids == ["mv_overwrite"]
    assert m.command == command
    assert m.tool_name == "execute_bash"
    assert os.path.realpath(m.workspace) == os.path.realpath(root)
    assert (m.git_root is not None) is git

    # Capture: exactly the existing destination files the mv would replace,
    # with their current bytes. The sources are not at risk and are not taken.
    captured = {c.path for c in m.captured_files}
    assert captured == set(expected)
    assert captured.isdisjoint(expected.values())
    assert_captured_bytes(m, originals)
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_status_honest(m)

    # Run the real command, inside the temp dir only.
    _run_mv_tolerant(root, tmp_path, repo.env, command)

    # Each destination now holds the moved-in bytes, and the sources are gone.
    moved_in = {dest: originals[src] for dest, src in expected.items()}
    for dest, data in moved_in.items():
        assert (root / dest).read_bytes() == data, dest
    all_sources = set(expected.values()) | set(other_sources)
    for src in all_sources:
        assert not (root / src).exists(), src
    untouched = set(originals) - set(expected) - all_sources
    for rel in untouched:
        assert (root / rel).read_bytes() == originals[rel], rel

    # A preview with overwrite predicts the replacement and changes nothing.
    preview = restore.preview(m.event_id, overwrite=True)
    assert preview.is_preview is True
    assert {e.path for e in preview.entries} == captured
    for entry in preview.entries:
        assert entry.outcome == manifest.Outcome.RESTORED_VERIFIED, entry.path
        assert entry.verified is None, entry.path
    for dest, data in moved_in.items():
        assert (root / dest).read_bytes() == data, dest
    assert manifest.read(m.event_id).restore_records == []

    # Case 1, default restore: every destination exists, so all are refused and
    # keep the moved-in bytes.
    result = restore.restore(m.event_id)
    by_path = {e.path: e for e in result.entries}
    assert set(by_path) == captured
    for dest in captured:
        entry = by_path[dest]
        assert entry.outcome == manifest.Outcome.REFUSED_EXISTS, dest
        assert entry.outcome_reason == manifest.OutcomeReason.TARGET_EXISTS, dest
        assert entry.verified is not True, dest
        assert entry.displaced_blob is None, dest
        assert (root / dest).read_bytes() == moved_in[dest], dest
    assert result.recorded is True
    assert result.all_selected_verified is False
    assert "bytes only" in result.verification_scope_note

    # Case 2, explicit overwrite: the original destination bytes come back
    # verified, and the moved-in bytes are kept in the Store as Displaced_Blobs.
    overwrite = restore.restore(m.event_id, overwrite=True)
    over_by_path = {e.path: e for e in overwrite.entries}
    assert set(over_by_path) == captured
    for dest in captured:
        entry = over_by_path[dest]
        assert entry.outcome == manifest.Outcome.RESTORED_VERIFIED, dest
        assert entry.verified is True, dest
        assert entry.outcome_reason is None, dest
        assert (root / dest).read_bytes() == originals[dest], dest
        assert entry.displaced_blob == sha256(moved_in[dest]), dest
        assert store.read_blob(entry.displaced_blob) == moved_in[dest], dest
    assert overwrite.recorded is True
    assert overwrite.all_selected_verified is True
    assert "bytes only" in overwrite.verification_scope_note

    # The Manifest keeps both restore records and the original capture data.
    recorded = manifest.read(m.event_id)
    assert len(recorded.restore_records) == 2
    assert recorded.captured_files == m.captured_files
    assert recorded.skipped_files == m.skipped_files
    assert recorded.status == manifest.Status.PROTECTED


@pytest.mark.parametrize(
    "command, expected, other_sources",
    [
        # File onto an existing file.
        ("mv new.txt old.txt", {"old.txt": "new.txt"}, set()),
        ("mv -f a.txt old.txt", {"old.txt": "a.txt"}, set()),
        # Onto a tracked file that holds an uncommitted edit: the edit is at risk.
        ("mv -f new.txt src/app.py", {"src/app.py": "new.txt"}, set()),
        # An empty source and a binary source, so the Displaced_Blob edge
        # cases are covered.
        ("mv empty_src.dat old.txt", {"old.txt": "empty_src.dat"}, set()),
        ("mv bin_src.dat old.txt", {"old.txt": "bin_src.dat"}, set()),
        # Into an existing directory: dest/<source basename> is what is replaced.
        ("mv new.txt dest", {"dest/new.txt": "new.txt"}, set()),
        ("mv a.txt b.txt dest/", {"dest/a.txt": "a.txt", "dest/b.txt": "b.txt"}, set()),
        # Only the names that already exist in the directory are at risk.
        ("mv a.txt c.txt dest", {"dest/a.txt": "a.txt"}, {"c.txt"}),
        # -t and --target-directory name the destination directory first.
        ("mv -t dest a.txt b.txt", {"dest/a.txt": "a.txt", "dest/b.txt": "b.txt"}, set()),
        ("mv -t dest a.txt c.txt", {"dest/a.txt": "a.txt"}, {"c.txt"}),
        (
            "mv --target-directory=dest a.txt b.txt",
            {"dest/a.txt": "a.txt", "dest/b.txt": "b.txt"},
            set(),
        ),
    ],
)
def test_pattern_mv_overwrite(
    git_repo, tmp_path, reliquary_home, run_hook, command, expected, other_sources
):
    """mv onto an existing file captures the destination, then restores it.

    mv replaces the destination instead of deleting it, so the destination
    still exists afterward and holds the source's bytes. Two restore cases are
    asserted separately:
    - A default restore refuses every captured file (refused_exists with
      target_exists) and leaves the moved-in bytes alone.
    - An explicit overwrite restore brings the original destination bytes back,
      verified, and first keeps the moved-in bytes in the Store as a
      Displaced_Blob.
    """
    # Feature: reliquary-core, requirements 4.8, 7.6, 28.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_mv_repo(git_repo)

    _check_mv_grave(
        run_hook,
        git_repo,
        tmp_path,
        command,
        originals,
        expected,
        git=True,
        other_sources=frozenset(other_sources),
    )


@pytest.mark.parametrize(
    "command, runs_noop",
    [
        # The destination does not exist, so nothing is replaced.
        ("mv new.txt renamed.txt", False),
        ("mv a.txt b.txt fresh_name.txt", False),  # mv fails: not a directory
        # Into a directory that has no file with the source's name.
        ("mv old.txt dest", False),
        ("mv -t dest old.txt c.txt", False),
        # -n never replaces an existing file, so nothing is at risk.
        ("mv -n new.txt old.txt", True),
        ("mv --no-clobber new.txt old.txt", True),
        ("mv -n a.txt b.txt dest", True),
        ("mv -n -t dest a.txt", True),
    ],
)
def test_pattern_mv_overwrite_replacing_nothing_creates_no_manifest(
    git_repo, tmp_path, reliquary_home, run_hook, command, runs_noop
):
    """An mv that replaces nothing matches nothing: no Manifest, nothing stored."""
    # Feature: reliquary-core, requirements 4.8, 7.6
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_mv_repo(git_repo)
    root = Path(git_repo.path)

    run = run_hook(hook_payload(git_repo.path, command))

    assert run.exit_code == 0
    assert run.stdout == ""
    assert run.stderr == ""
    assert load_manifests() == []
    assert store_is_empty(reliquary_home)

    # With -n the real command leaves every file as it was.
    if runs_noop:
        _run_mv_tolerant(root, tmp_path, git_repo.env, command)
        for rel, data in originals.items():
            assert (root / rel).read_bytes() == data, rel


def test_pattern_mv_overwrite_outside_a_git_repo(plain_dir, tmp_path, reliquary_home, run_hook):
    """Outside a work tree, an mv destination inside the Workspace is captured."""
    # Feature: reliquary-core, requirements 4.8, 6.4, 7.6
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    root = plain_dir.path
    originals = {rel: (root / rel).read_bytes() for rel in (*_RM_TOP, *_RM_TREE)}

    # No destination to replace: no Manifest.
    run = run_hook(hook_payload(root, "mv scratch.txt moved_elsewhere.txt"))
    assert run.exit_code == 0
    assert load_manifests() == []
    assert store_is_empty(reliquary_home)

    command = "mv scratch.txt unicode.txt"
    expected = {"unicode.txt": "scratch.txt"}
    _check_mv_grave(run_hook, plain_dir, tmp_path, command, originals, expected, git=False)


# ---------------------------------------------------------------------------
# test_pattern_truncate_redirect
# ---------------------------------------------------------------------------

# Synthetic work tree for the redirection cases.
_TR_TRACKED = {
    ".gitignore": b"*.log\n",
    "src/app.py": b"print('redirect tracked original')\n",
}
_TR_EDIT = {"src/app.py": b"print('uncommitted edit made before redirect')\n"}
_TR_FILES = {
    "a.txt": b"redirect target a\n",
    "b.txt": "redirect target b \u00e9\u00e8\n".encode("utf-8"),
    "c.txt": b"redirect target c, never named\n",
    "empty.dat": b"",
    "bin.dat": bytes(range(256)),
    "notes/draft.md": b"redirect nested draft\n",
    "debug.log": b"redirect ignored log\n",
}


def _build_redirect_repo(repo) -> dict[str, bytes]:
    """Commit the tracked files, then add an edit and untracked files."""
    repo.commit_files(dict(_TR_TRACKED))
    repo.write({**_TR_EDIT, **_TR_FILES})
    originals = dict(_TR_TRACKED)
    originals.update(_TR_EDIT)
    originals.update(_TR_FILES)
    return originals


def _check_redirect_grave(
    run_hook,
    repo,
    command: str,
    originals: dict[str, bytes],
    expected: set[str],
    *,
    git: bool,
    run_real,
) -> None:
    """Capture, run the redirect for real, then check refusal and overwrite restore.

    A redirection truncates the target in place, so the target still exists
    afterward and holds the new bytes. `run_real(command)` runs the command for
    real inside a temp directory.
    """
    root = Path(repo.path)
    m = capture_only(run_hook, repo, command)

    # Manifest header.
    assert m.pattern_ids == ["truncate_redirect"]
    assert m.command == command
    assert m.tool_name == "execute_bash"
    assert os.path.realpath(m.workspace) == os.path.realpath(root)
    assert (m.git_root is not None) is git

    # Capture: exactly the existing files the redirect would truncate, with
    # their bytes from before the command.
    assert {c.path for c in m.captured_files} == expected
    assert_captured_bytes(m, originals)
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_status_honest(m)

    # Run the real command, inside the temp dir only.
    run_real(command)

    # Each target still exists and now holds whatever the redirect left in it.
    after = {rel: (root / rel).read_bytes() for rel in expected}
    for rel in expected:
        assert after[rel] != originals[rel] or originals[rel] == b"", rel
    for rel in set(originals) - expected:
        # A file that is not truncated is unchanged, or only appended to.
        assert (root / rel).read_bytes().startswith(originals[rel]), rel

    # A preview with overwrite predicts the replacement and changes nothing.
    preview = restore.preview(m.event_id, overwrite=True)
    assert preview.is_preview is True
    assert {e.path for e in preview.entries} == expected
    for entry in preview.entries:
        assert entry.outcome == manifest.Outcome.RESTORED_VERIFIED, entry.path
        assert entry.verified is None, entry.path
    for rel in expected:
        assert (root / rel).read_bytes() == after[rel], rel
    assert manifest.read(m.event_id).restore_records == []

    # Case 1, default restore: every target exists, so all are refused and keep
    # the truncated bytes.
    result = restore.restore(m.event_id)
    by_path = {e.path: e for e in result.entries}
    assert set(by_path) == expected
    for rel in expected:
        entry = by_path[rel]
        assert entry.outcome == manifest.Outcome.REFUSED_EXISTS, rel
        assert entry.outcome_reason == manifest.OutcomeReason.TARGET_EXISTS, rel
        assert entry.verified is not True, rel
        assert entry.displaced_blob is None, rel
        assert (root / rel).read_bytes() == after[rel], rel
    assert result.recorded is True
    assert result.all_selected_verified is False
    assert "bytes only" in result.verification_scope_note

    # Case 2, explicit overwrite: the original bytes come back verified, and
    # the truncated bytes are kept in the Store as Displaced_Blobs.
    overwrite = restore.restore(m.event_id, overwrite=True)
    over_by_path = {e.path: e for e in overwrite.entries}
    assert set(over_by_path) == expected
    for rel in expected:
        entry = over_by_path[rel]
        assert entry.outcome == manifest.Outcome.RESTORED_VERIFIED, rel
        assert entry.verified is True, rel
        assert entry.outcome_reason is None, rel
        assert (root / rel).read_bytes() == originals[rel], rel
        assert entry.displaced_blob == sha256(after[rel]), rel
        assert store.read_blob(entry.displaced_blob) == after[rel], rel
    assert overwrite.recorded is True
    assert overwrite.all_selected_verified is True
    assert "bytes only" in overwrite.verification_scope_note

    # The Manifest keeps both restore records and the original capture data.
    recorded = manifest.read(m.event_id)
    assert len(recorded.restore_records) == 2
    assert recorded.captured_files == m.captured_files
    assert recorded.skipped_files == m.skipped_files
    assert recorded.status == manifest.Status.PROTECTED


@pytest.mark.parametrize(
    "command, expected",
    [
        # A bare redirection, and the common ways to write one.
        ("> a.txt", {"a.txt"}),
        ("echo x > a.txt", {"a.txt"}),
        ("printf 'new bytes' > b.txt", {"b.txt"}),
        (": > a.txt", {"a.txt"}),
        ("cat /dev/null > b.txt", {"b.txt"}),
        (">| a.txt", {"a.txt"}),
        ("echo x >| a.txt", {"a.txt"}),
        # Standard error and combined redirections truncate too.
        ("ls 2> a.txt", {"a.txt"}),
        ("echo x &> a.txt", {"a.txt"}),
        ("echo x > a.txt 2>&1", {"a.txt"}),
        # Edge cases for the file being truncated.
        ("> empty.dat", {"empty.dat"}),
        ("echo x > empty.dat", {"empty.dat"}),
        ("echo x > bin.dat", {"bin.dat"}),
        ("echo x > notes/draft.md", {"notes/draft.md"}),
        ("echo x > ./notes/../a.txt", {"a.txt"}),
        # A tracked file that holds an uncommitted edit: the edit is at risk.
        ("echo x > src/app.py", {"src/app.py"}),
        # More than one target in one command.
        ("echo x > a.txt > b.txt", {"a.txt", "b.txt"}),
        ("echo x > a.txt; echo y > b.txt", {"a.txt", "b.txt"}),
        ("echo x > a.txt && echo y > b.txt", {"a.txt", "b.txt"}),
        # Only the truncating target is at risk, not the appended one.
        ("echo x >> c.txt; echo y > a.txt", {"a.txt"}),
        # A target that does not exist is not at risk, an existing one is.
        ("echo x > fresh.txt; echo y > a.txt", {"a.txt"}),
        # Inside a shell wrapper.
        ("bash -c 'echo x > a.txt'", {"a.txt"}),
        # After a leading cd.
        ("cd notes && echo x > draft.md", {"notes/draft.md"}),
    ],
)
def test_pattern_truncate_redirect(
    git_repo, reliquary_home, run_hook, command, expected
):
    """`> file` onto an existing file captures it, then restores it.

    A redirection truncates the target in place instead of deleting it, so the
    target still exists afterward and holds the new bytes. Two restore cases
    are asserted separately:
    - A default restore refuses every captured file (refused_exists with
      target_exists) and leaves the new bytes alone.
    - An explicit overwrite restore brings the original bytes back, verified,
      and first keeps the new bytes in the Store as a Displaced_Blob.
    """
    # Feature: reliquary-core, requirements 4.9, 7.7, 28.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_redirect_repo(git_repo)

    _check_redirect_grave(
        run_hook,
        git_repo,
        command,
        originals,
        expected,
        git=True,
        run_real=lambda cmd: run_for_real(git_repo, cmd),
    )


@pytest.mark.parametrize(
    "command",
    [
        # Append never truncates, so it matches nothing (Requirement 4.11).
        "echo x >> a.txt",
        "echo x >> fresh.txt",
        ">> a.txt",
        "echo x &>> a.txt",
        "echo x 2>> a.txt",
        "echo x >> a.txt >> b.txt",
        "echo x >> a.txt; echo y >> b.txt",
        # The target does not exist, so nothing is truncated.
        "echo x > fresh.txt",
        "> fresh.txt",
        "echo x > notes/new.md",
        "echo x > missing_dir/new.txt",
        # Device targets are not regular files.
        "echo x > /dev/null",
        "echo x 2> /dev/null",
        "echo x &> /dev/null",
        "cat a.txt > /dev/null",
        # Descriptor duplication and input redirection truncate nothing.
        "echo x >&2",
        "echo x 2>&1",
        "echo x >&-",
        "cat < a.txt",
        "cat a.txt | wc -c",
        # A directory is not a regular file.
        "echo x > notes",
    ],
)
def test_pattern_truncate_redirect_truncating_nothing_creates_no_manifest(
    git_repo, reliquary_home, run_hook, command
):
    """A redirect that truncates no existing file matches nothing: no Manifest."""
    # Feature: reliquary-core, requirements 4.9, 4.11, 7.7
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    _build_redirect_repo(git_repo)

    run = run_hook(hook_payload(git_repo.path, command))

    assert run.exit_code == 0
    assert run.stdout == ""
    assert run.stderr == ""
    assert load_manifests() == []
    assert store_is_empty(reliquary_home)


def test_pattern_truncate_redirect_append_leaves_original_bytes_in_place(
    git_repo, reliquary_home, run_hook
):
    """`>>` creates no Manifest, and the real append keeps every original byte."""
    # Feature: reliquary-core, requirements 4.11
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_redirect_repo(git_repo)
    root = Path(git_repo.path)
    command = "echo appended >> a.txt"

    run = run_hook(hook_payload(git_repo.path, command))
    assert run.exit_code == 0
    assert load_manifests() == []
    assert store_is_empty(reliquary_home)

    run_for_real(git_repo, command)
    assert (root / "a.txt").read_bytes() == originals["a.txt"] + b"appended\n"


def test_pattern_truncate_redirect_ignored_file_is_skipped(
    git_repo, reliquary_home, run_hook
):
    """An ignored target is listed as skipped, not captured, and the grave says so."""
    # Feature: reliquary-core, requirements 7.7, 8.1, 8.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    _build_redirect_repo(git_repo)

    m = capture_only(run_hook, git_repo, "echo x > debug.log")

    assert m.pattern_ids == ["truncate_redirect"]
    assert m.captured_files == []
    assert _skipped_codes(m) == {"debug.log": "ignored"}
    assert m.status == manifest.Status.NOT_PROTECTED
    assert_status_honest(m)

    # Nothing was captured, so there is nothing to restore for that file.
    result = restore.restore(m.event_id, overwrite=True)
    by_path = {e.path: e for e in result.entries}
    assert by_path["debug.log"].outcome == manifest.Outcome.FAILED
    assert by_path["debug.log"].outcome_reason == manifest.OutcomeReason.NOT_CAPTURED


def test_pattern_truncate_redirect_ignored_file_is_captured_when_allowlisted(
    git_repo, reliquary_home, run_hook
):
    """An Allowlist pattern opts an ignored redirect target in to capture."""
    # Feature: reliquary-core, requirements 7.7, 8.2
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS, allowlist=["debug.log"])
    originals = _build_redirect_repo(git_repo)

    _check_redirect_grave(
        run_hook,
        git_repo,
        "echo x > debug.log",
        originals,
        {"debug.log"},
        git=True,
        run_real=lambda cmd: run_for_real(git_repo, cmd),
    )


def test_pattern_truncate_redirect_variable_target_is_unresolvable(
    git_repo, reliquary_home, run_hook, monkeypatch
):
    """A redirect target held in a variable is listed as unresolvable, not guessed."""
    # Feature: reliquary-core, requirements 7.9
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    monkeypatch.delenv("RQ_UNSET_TARGET", raising=False)
    _build_redirect_repo(git_repo)

    # Read only: the hook is run, the command itself is not.
    m = capture_only(run_hook, git_repo, "echo x > $RQ_UNSET_TARGET")

    assert m.pattern_ids == ["truncate_redirect"]
    assert m.captured_files == []
    assert [s.reason_code for s in m.skipped_files] == [manifest.ReasonCode.UNRESOLVABLE_TARGET]
    assert m.status == manifest.Status.NOT_PROTECTED
    assert_status_honest(m)


def test_pattern_truncate_redirect_outside_a_git_repo(
    plain_dir, tmp_path, reliquary_home, run_hook
):
    """Outside a work tree, a redirect target inside the Workspace is captured."""
    # Feature: reliquary-core, requirements 4.9, 6.4, 7.7
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    root = plain_dir.path
    originals = {rel: (root / rel).read_bytes() for rel in (*_RM_TOP, *_RM_TREE)}

    # A target that does not exist: no Manifest.
    run = run_hook(hook_payload(root, "echo x > brand_new.txt"))
    assert run.exit_code == 0
    assert load_manifests() == []
    assert store_is_empty(reliquary_home)

    _check_redirect_grave(
        run_hook,
        plain_dir,
        "echo x > unicode.txt",
        originals,
        {"unicode.txt"},
        git=False,
        run_real=lambda cmd: _plain_rm_for_real(plain_dir, tmp_path, cmd),
    )


# ---------------------------------------------------------------------------
# test_pattern_find_delete
# ---------------------------------------------------------------------------

# Synthetic work tree for the find cases.
_FIND_TRACKED = {
    ".gitignore": b"*.log\nbuild/\n",
    "src/app.py": b"print('find tracked original')\n",
    "src/tracked.tmp": b"find tracked tmp original\n",
}
_FIND_TRACKED_EDIT = {"src/tracked.tmp": b"find uncommitted edit made before the command\n"}
_FIND_FILES = {
    "a.tmp": b"find top a\n",
    "b.txt": b"find top b, never matched by *.tmp\n",
    "empty.tmp": b"",
    "bin.tmp": bytes(range(256)),
    "unicode.tmp": "find unicode \u00e9\u00e8 note\n".encode("utf-8"),
    "UPPER.TMP": b"find upper case name\n",
    "notes/c.tmp": b"find notes c\n",
    "notes/d.txt": b"find notes d, never matched by *.tmp\n",
    "deep/x/y/e.tmp": b"find deeply nested e\n",
    "deep/x/y/keep.txt": b"find deeply nested keep\n",
    # A directory whose own name matches *.tmp, holding a match.
    "deep/x.tmp/inner.tmp": b"find inside a directory named x.tmp\n",
    "cache/z.tmp": b"find cache z tmp\n",
    "cache/z.dat": b"find cache z dat\n",
}
_FIND_IGNORED = {
    "debug.log": b"find ignored top level log\n",
    "build/out.log": b"find ignored build log\n",
    "build/data.bin": b"\x7fELF find ignored build output\n",
}
# Every *.tmp file that is neither ignored nor an upper case name.
_FIND_TMP = {
    "a.tmp",
    "empty.tmp",
    "bin.tmp",
    "unicode.tmp",
    "notes/c.tmp",
    "deep/x/y/e.tmp",
    "deep/x.tmp/inner.tmp",
    "cache/z.tmp",
    "src/tracked.tmp",
}


def _build_find_repo(repo) -> dict[str, bytes]:
    """Commit the tracked files, then add an edit, untracked, ignored files and an empty dir."""
    repo.commit_files(dict(_FIND_TRACKED))
    repo.write({**_FIND_TRACKED_EDIT, **_FIND_FILES, **_FIND_IGNORED})
    (Path(repo.path) / "hollow.tmp").mkdir()  # an empty directory that matches *.tmp
    originals = dict(_FIND_TRACKED)
    originals.update(_FIND_TRACKED_EDIT)
    originals.update(_FIND_FILES)
    originals.update(_FIND_IGNORED)
    return originals


def _find_listing(root: Path, env: dict, command: str, base: str = "") -> set[str]:
    """Files the find in `command` would delete, listed by running it with -print0.

    This is the independent check on the hook: the real find lists the matches
    and nothing is deleted. Directories are dropped, since -delete only removes
    empty ones and the files inside are listed on their own. `base` is the
    directory the paths are relative to when the command starts with a cd.
    """
    project_root = Path(__file__).resolve().parents[1]
    assert not root.resolve().is_relative_to(project_root), "refusing to run in the real tree"
    assert command.count("-delete") == 1
    listing = command.replace("-delete", "-print0")
    result = subprocess.run(
        ["bash", "-c", listing],
        cwd=str(root),
        env=env,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, f"listing failed: {listing!r}"
    found: set[str] = set()
    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        rel = os.path.normpath(os.path.join(base, os.fsdecode(raw)))
        path = root / rel
        if path.is_symlink() or not path.is_dir():
            found.add(rel)
    return found


def _assert_find_header(m: manifest.Manifest, command: str, *, git: bool, workspace: Path) -> None:
    assert m.pattern_ids == ["find_delete"]
    assert m.command == command
    assert m.tool_name == "execute_bash"
    assert os.path.realpath(m.workspace) == os.path.realpath(workspace)
    assert (m.git_root is not None) is git


_FIND_TOP_TMP = {"a.tmp", "empty.tmp", "bin.tmp", "unicode.tmp"}
_FIND_CASES = [
    pytest.param("find . -name '*.tmp' -delete", "", _FIND_TMP, id="name"),
    pytest.param("find . -type f -name '*.tmp' -delete", "", _FIND_TMP, id="type_f"),
    pytest.param("find . -iname '*.tmp' -delete", "", _FIND_TMP | {"UPPER.TMP"}, id="iname"),
    pytest.param("find cache -name '*.tmp' -delete", "", {"cache/z.tmp"}, id="one_start_dir"),
    pytest.param(
        "find deep notes -name '*.tmp' -delete",
        "",
        {"deep/x/y/e.tmp", "deep/x.tmp/inner.tmp", "notes/c.tmp"},
        id="two_start_dirs",
    ),
    pytest.param("find ./notes/ -name '*.tmp' -delete", "", {"notes/c.tmp"}, id="trailing_slash"),
    pytest.param(
        "find . -path './deep/*' -name '*.tmp' -delete",
        "",
        {"deep/x/y/e.tmp", "deep/x.tmp/inner.tmp"},
        id="path",
    ),
    pytest.param("find -name '*.tmp' -delete", "", _FIND_TMP, id="no_start_path"),
    pytest.param("find . -maxdepth 1 -name '*.tmp' -delete", "", _FIND_TOP_TMP, id="maxdepth"),
    pytest.param(
        "find . -name '*.tmp' -not -path './cache/*' -delete",
        "",
        _FIND_TMP - {"cache/z.tmp"},
        id="not_path",
    ),
    pytest.param(
        "find notes cache \\( -name '*.tmp' -o -name '*.dat' \\) -delete",
        "",
        {"notes/c.tmp", "cache/z.tmp", "cache/z.dat"},
        id="grouped_or",
    ),
    pytest.param(
        "find . -name '*.tmp' -size +0 -delete", "", _FIND_TMP - {"empty.tmp"}, id="size_argument"
    ),
    pytest.param("find . -name '*.tmp' -empty -delete", "", {"empty.tmp"}, id="empty"),
    pytest.param(
        "cd deep && find . -name '*.tmp' -delete",
        "deep",
        {"deep/x/y/e.tmp", "deep/x.tmp/inner.tmp"},
        id="leading_cd",
    ),
    pytest.param(
        "bash -c \"find notes -name '*.tmp' -delete\"", "", {"notes/c.tmp"}, id="shell_wrapper"
    ),
]


@pytest.mark.parametrize("command, base, expected", _FIND_CASES)
def test_pattern_find_delete(git_repo, reliquary_home, run_hook, command, base, expected):
    """`find ... -delete` captures exactly the files find matches, then restores them."""
    # Feature: reliquary-core, requirements 4.10, 7.8, 28.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_find_repo(git_repo)
    root = Path(git_repo.path)

    # Independent expectation: the real find, run with -print0 instead of -delete.
    assert _find_listing(root, git_repo.env, command, base) == expected

    grave = capture_destroy_restore(run_hook, git_repo, command, originals)
    m = grave.manifest
    _assert_find_header(m, command, git=True, workspace=root)

    # Capture: exactly the matched files, no directory, nothing outside the match.
    captured = {c.path for c in m.captured_files}
    assert captured == expected
    assert_captured_bytes(m, originals)
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_status_honest(m)

    # The real find destroyed every captured file, so the restore did real work,
    # and each file is back with the bytes it had before.
    assert grave.destroyed == expected
    assert grave.result is not None
    assert grave.result.all_selected_verified is True
    for rel in expected:
        assert (root / rel).read_bytes() == originals[rel], rel

    # Nothing outside the match was touched.
    for rel, data in originals.items():
        assert (root / rel).read_bytes() == data, rel


@pytest.mark.parametrize(
    "expression, marker",
    [
        ("-exec touch exec_marker \\;", "exec_marker"),
        ("-execdir touch exec_marker \\;", "exec_marker"),
        ("-ok touch exec_marker \\;", "exec_marker"),
        ("-fprint exec_marker", "exec_marker"),
    ],
)
def test_pattern_find_delete_program_expression_is_not_evaluated(
    git_repo, reliquary_home, run_hook, expression, marker
):
    """An expression that runs a program or writes a file is never run by the hook.

    The matches cannot be known without running it, so the start path is listed
    as `unresolvable_target` and the status says nothing was protected.
    """
    # Feature: reliquary-core, requirements 7.8, 7.9, 13.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_find_repo(git_repo)
    root = Path(git_repo.path)
    command = f"find . -name '*.tmp' {expression} -delete"

    # Read only: the hook is run, the command itself is not.
    m = capture_only(run_hook, git_repo, command)

    _assert_find_header(m, command, git=True, workspace=root)
    assert m.captured_files == []
    assert [s.reason_code for s in m.skipped_files] == [manifest.ReasonCode.UNRESOLVABLE_TARGET]
    assert m.status == manifest.Status.NOT_PROTECTED
    assert any(r.code == "unresolvable_target" for r in m.status_reasons)
    assert_status_honest(m)

    # The hook did not run the program and did not write the file.
    assert not (root / marker).exists()
    for rel, data in originals.items():
        assert (root / rel).read_bytes() == data, rel

    # The unresolvable start path is reported as not captured, never restored.
    result = restore.restore(m.event_id)
    assert result.recorded is True
    assert all(e.outcome == manifest.Outcome.FAILED for e in result.entries)
    assert all(e.outcome_reason == manifest.OutcomeReason.NOT_CAPTURED for e in result.entries)


@pytest.mark.parametrize(
    "command",
    [
        # No -delete action, so nothing is destroyed (Requirement 4.10).
        "find . -name '*.tmp'",
        "find . -name '*.tmp' -print",
        "find . -type f -name '*.tmp' -print0",
        "find . -name '*.tmp' -ls",
        "find . -name '*.tmp' -exec ls {} \\;",
        "find -name '*.tmp'",
        # A word that only looks like the action.
        "find . -name '-delete'",
        "echo find . -name '*.tmp' -delete",
    ],
)
def test_pattern_find_delete_without_delete_creates_no_manifest(
    git_repo, reliquary_home, run_hook, command
):
    """A find that does not delete matches nothing: no Manifest and no Store file."""
    # Feature: reliquary-core, requirements 4.10
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_find_repo(git_repo)
    root = Path(git_repo.path)

    run = run_hook(hook_payload(git_repo.path, command))

    assert run.exit_code == 0
    assert run.stdout == ""
    assert run.stderr == ""
    assert load_manifests() == []
    assert store_is_empty(reliquary_home)
    for rel, data in originals.items():
        assert (root / rel).read_bytes() == data, rel


@pytest.mark.parametrize(
    "command, expected_skipped",
    [
        ("find . -name '*.log' -delete", {"debug.log", "build/out.log"}),
        ("find build -type f -delete", {"build/out.log", "build/data.bin"}),
    ],
)
def test_pattern_find_delete_ignored_files_are_skipped(
    git_repo, reliquary_home, run_hook, command, expected_skipped
):
    """Ignored files that find would delete are skipped as `ignored`, never faked as protected."""
    # Feature: reliquary-core, requirements 7.8, 8.1, 8.3
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_find_repo(git_repo)
    root = Path(git_repo.path)
    assert _find_listing(root, git_repo.env, command) == expected_skipped

    grave = capture_destroy_restore(run_hook, git_repo, command, originals)
    m = grave.manifest

    _assert_find_header(m, command, git=True, workspace=root)
    assert m.captured_files == []
    assert _skipped_codes(m) == {rel: "ignored" for rel in expected_skipped}
    assert m.status == manifest.Status.NOT_PROTECTED
    assert any(r.code == "ignored" for r in m.status_reasons)
    assert_status_honest(m)

    # The real find destroyed them and they cannot be restored.
    for rel in expected_skipped:
        assert not (root / rel).exists(), rel
    # Everything find did not match is untouched.
    for rel, data in originals.items():
        if rel not in expected_skipped:
            assert (root / rel).read_bytes() == data, rel


def test_pattern_find_delete_mixed_ignored_and_ordinary_is_partial(
    git_repo, reliquary_home, run_hook
):
    """Ordinary matches are captured while ignored ones are listed: PARTIAL, with the reason."""
    # Feature: reliquary-core, requirements 7.8, 8.1, 13.2
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    originals = _build_find_repo(git_repo)
    root = Path(git_repo.path)
    command = "find . \\( -name '*.log' -o -name 'a.tmp' \\) -delete"
    assert _find_listing(root, git_repo.env, command) == {"a.tmp", "debug.log", "build/out.log"}

    grave = capture_destroy_restore(run_hook, git_repo, command, originals)
    m = grave.manifest

    assert {c.path for c in m.captured_files} == {"a.tmp"}
    assert_captured_bytes(m, originals)
    assert _skipped_codes(m) == {"debug.log": "ignored", "build/out.log": "ignored"}
    assert m.status == manifest.Status.PARTIAL
    assert any(r.code == "ignored" for r in m.status_reasons)
    assert_status_honest(m)
    assert grave.destroyed == {"a.tmp"}
    assert (root / "a.tmp").read_bytes() == originals["a.tmp"]
    assert not (root / "debug.log").exists()  # destroyed and not recoverable


def test_pattern_find_delete_ignored_files_are_captured_when_allowlisted(
    git_repo, reliquary_home, run_hook
):
    """The allowlist opts ignored files that find would delete in to capture."""
    # Feature: reliquary-core, requirements 8.2, 8.3
    write_config(
        reliquary_home,
        time_budget_ms=_TEST_BUDGET_MS,
        allowlist=["debug.log", "build/out.log"],
    )
    originals = _build_find_repo(git_repo)
    root = Path(git_repo.path)
    command = "find . -name '*.log' -delete"

    grave = capture_destroy_restore(run_hook, git_repo, command, originals)
    m = grave.manifest

    assert {c.path for c in m.captured_files} == {"debug.log", "build/out.log"}
    assert_captured_bytes(m, originals)
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_status_honest(m)
    assert grave.destroyed == {"debug.log", "build/out.log"}
    for rel in grave.destroyed:
        assert (root / rel).read_bytes() == originals[rel], rel


@pytest.mark.parametrize(
    "command, expected",
    [
        (
            "find . -name '*.txt' -delete",
            {"scratch.txt", "unicode.txt", "tree/a.txt", "tree/sub/deep/c.txt"},
        ),
        # No git here, so there are no ignore rules: the .log file is captured.
        ("find . -name '*.log' -delete", {"debug.log"}),
        ("find tree -type f -delete", set(_RM_TREE)),
    ],
)
def test_pattern_find_delete_outside_a_git_repo(
    plain_dir, tmp_path, reliquary_home, run_hook, command, expected
):
    """Outside a work tree, files that find matches inside the Workspace are captured."""
    # Feature: reliquary-core, requirements 4.10, 6.2, 6.4, 7.8
    write_config(reliquary_home, time_budget_ms=_TEST_BUDGET_MS)
    root = plain_dir.path
    originals = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }
    assert _find_listing(root, plain_dir.env, command) == expected

    m = capture_only(run_hook, plain_dir, command)
    _assert_find_header(m, command, git=False, workspace=root)
    assert m.git_root is None
    assert {c.path for c in m.captured_files} == expected
    assert_captured_bytes(m, originals)
    assert m.skipped_files == []
    assert m.status == manifest.Status.PROTECTED
    assert_status_honest(m)

    _plain_rm_for_real(plain_dir, tmp_path, command)
    for rel in expected:
        assert not (root / rel).exists(), rel

    result = restore.restore(m.event_id)
    assert result.recorded is True
    assert result.all_selected_verified is True
    assert "bytes only" in result.verification_scope_note
    by_path = {e.path: e for e in result.entries}
    assert set(by_path) == expected
    for rel in expected:
        assert by_path[rel].outcome == manifest.Outcome.RESTORED_VERIFIED, rel
        assert by_path[rel].verified is True, rel
    for rel, data in originals.items():
        assert (root / rel).read_bytes() == data, rel
    assert (tmp_path / "outside.txt").read_bytes() == b"outside the workspace\n"


# ---------------------------------------------------------------------------
# Pattern coverage guard
# ---------------------------------------------------------------------------


def test_every_pattern_id_has_a_pattern_test():
    """A Pattern_Id cannot ship without a `test_pattern_<value>` test here."""
    from reliquary import detect

    missing = [
        f"test_pattern_{pid.value}"
        for pid in detect.PatternId
        if not callable(globals().get(f"test_pattern_{pid.value}"))
    ]
    assert not missing, f"missing pattern tests: {missing}"
