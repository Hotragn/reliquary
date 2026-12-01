"""Unit tests for the CLI.

All data is synthetic. RELIQUARY_HOME and HOME point at tmp paths, so neither
the real store nor the real ~/.kiro is touched. Graves are built directly with
store.write_blob and manifest.write, without the hook.
"""

from __future__ import annotations

import itertools
import json
import os
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import reliquary
from reliquary import cli, manifest, restore, store
from reliquary.manifest import Outcome, OutcomeReason, ReasonCode, Status

SECRET = b"synthetic-secret-bytes-12345"


@pytest.fixture
def env(tmp_path: Path, reliquary_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Tmp HOME and a tmp workspace used as the current directory. Returns the workspace."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    return ws


def make_grave(
    ws: Path,
    event_id: str,
    files: dict[str, bytes] | None = None,
    status: Status = Status.PROTECTED,
    created_at: str = "2026-01-01T00:00:00+00:00",
    skipped: dict[str, ReasonCode] | None = None,
) -> manifest.Manifest:
    files = files or {}
    captured = [
        manifest.CapturedFile(path=rel, digest=store.write_blob(data), size=len(data), mode=0o644, mtime=created_at)
        for rel, data in files.items()
    ]
    reasons = []
    if status is Status.NOTHING_AT_RISK:
        reasons = [manifest.no_candidates_reason()]
    elif status is not Status.PROTECTED:
        reasons = [manifest.StatusReason(code="synthetic", message="synthetic reason")]
    m = manifest.Manifest(
        event_id=event_id,
        created_at=created_at,
        command="rm -rf build",
        workspace=str(ws),
        status=status,
        pattern_ids=["rm"],
        status_reasons=reasons,
        captured_files=captured,
        skipped_files=[manifest.SkippedFile(path=p, reason_code=r) for p, r in (skipped or {}).items()],
    )
    manifest.write(m)
    return m


def run(capsys, *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


# --- version and usage ---------------------------------------------------


def test_version_prints_version_and_tested_on(capsys):
    code, out, _ = run(capsys, "--version")
    assert code == 0
    assert out.splitlines() == [f"reliquary {reliquary.__version__}", "Tested on kiro-cli 3.8.0 (V3) on Linux only"]


def test_no_subcommand_and_unknown_subcommand_fail(capsys):
    assert run(capsys)[0] != 0
    code, _, err = run(capsys, "bogus")
    assert code != 0 and err


# --- install -------------------------------------------------------------


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_install_default_scope_is_workspace(env, capsys):
    code, out, _ = run(capsys, "install")
    assert code == 0
    hook = _read(env / ".kiro" / "hooks" / "reliquary.json")
    entry = hook["hooks"][0]
    assert hook["version"] == "v1"
    assert (entry["name"], entry["trigger"], entry["matcher"]) == ("reliquary-capture", "PreToolUse", "execute_bash")
    assert entry["action"]["type"] == "command"
    assert entry["action"]["command"].endswith("-m reliquary.hook")
    mcp = _read(env / ".kiro" / "settings" / "mcp.json")
    assert mcp["mcpServers"]["reliquary"]["args"] == ["-m", "reliquary.mcp_server"]
    assert str(env / ".kiro" / "hooks" / "reliquary.json") in out
    assert "Tested on kiro-cli 3.8.0 (V3) on Linux only" in out
    assert not (Path(os.environ["HOME"]) / ".kiro").exists()


def test_install_global_scope_writes_under_home(env, capsys):
    code, out, _ = run(capsys, "install", "--scope", "global")
    assert code == 0
    home_kiro = Path(os.environ["HOME"]) / ".kiro"
    assert (home_kiro / "hooks" / "reliquary.json").is_file()
    assert (home_kiro / "settings" / "mcp.json").is_file()
    assert not (env / ".kiro").exists()
    assert str(home_kiro / "hooks" / "reliquary.json") in out


def test_install_is_idempotent(env, capsys):
    run(capsys, "install")
    paths = [env / ".kiro" / "hooks" / "reliquary.json", env / ".kiro" / "settings" / "mcp.json"]
    first = [p.read_bytes() for p in paths]
    code, out, _ = run(capsys, "install")
    assert code == 0
    assert [p.read_bytes() for p in paths] == first
    assert "wrote:" not in out


def test_install_merges_and_preserves_unrelated_keys(env, capsys):
    hook_path = env / ".kiro" / "hooks" / "reliquary.json"
    mcp_path = env / ".kiro" / "settings" / "mcp.json"
    hook_path.parent.mkdir(parents=True)
    mcp_path.parent.mkdir(parents=True)
    other_hook = {"name": "other", "trigger": "PostToolUse", "action": {"type": "agent", "prompt": "x"}}
    hook_path.write_text(json.dumps({"version": "v1", "extra": 1, "hooks": [other_hook]}))
    mcp_path.write_text(json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}}))
    assert run(capsys, "install")[0] == 0
    hook = _read(hook_path)
    assert hook["extra"] == 1 and hook["hooks"][0] == other_hook and len(hook["hooks"]) == 2
    mcp = _read(mcp_path)
    assert mcp["theme"] == "dark" and mcp["mcpServers"]["other"] == {"command": "x"}
    assert "reliquary" in mcp["mcpServers"]


def test_install_unparsable_file_is_left_untouched_and_nothing_is_written(env, capsys):
    mcp_path = env / ".kiro" / "settings" / "mcp.json"
    mcp_path.parent.mkdir(parents=True)
    mcp_path.write_bytes(b"{not json")
    code, _, err = run(capsys, "install")
    assert code != 0
    assert str(mcp_path) in err
    assert mcp_path.read_bytes() == b"{not json"
    assert not (env / ".kiro" / "hooks" / "reliquary.json").exists()


# --- list and show -------------------------------------------------------


def test_list_prints_nothing_at_risk_wording_and_never_protected(env, capsys):
    make_grave(env, "20260101T000000000000001Z-aaaaaaaa", status=Status.NOTHING_AT_RISK)
    code, out, _ = run(capsys, "list")
    assert code == 0
    assert manifest.NOTHING_AT_RISK_TEXT in out
    assert "NOTHING_AT_RISK" in out and "captured=0" in out
    assert "protected" not in out.lower() and "safety net" not in out.lower()


def test_show_nothing_at_risk_has_restorable_count_zero(env, capsys):
    make_grave(env, "20260101T000000000000001Z-aaaaaaaa", status=Status.NOTHING_AT_RISK)
    code, out, _ = run(capsys, "show", "20260101")
    assert code == 0
    assert manifest.NOTHING_AT_RISK_TEXT in out and "restorable files: 0" in out
    assert "protected" not in out.lower()


def test_list_status_filter_and_invalid_status(env, capsys):
    make_grave(env, "20260101T000000000000001Z-aaaaaaaa", {"a.txt": b"a"})
    make_grave(env, "20260101T000000000000002Z-bbbbbbbb", {"b.txt": b"b"}, status=Status.PARTIAL)
    code, out, _ = run(capsys, "list", "--status", "PARTIAL")
    assert code == 0
    assert "bbbbbbbb" in out and "aaaaaaaa" not in out
    assert "synthetic reason" in out  # reasons are shown for non-PROTECTED statuses
    code, _, err = run(capsys, "list", "--status", "nope")
    assert code != 0
    assert all(v in err for v in ("PROTECTED", "PARTIAL", "NOT_PROTECTED", "NOTHING_AT_RISK"))


def test_list_scopes_to_workspace_unless_all_and_reports_unreadable(env, tmp_path, capsys):
    other = tmp_path / "other"
    other.mkdir()
    make_grave(env, "20260101T000000000000001Z-aaaaaaaa")
    make_grave(other, "20260101T000000000000002Z-bbbbbbbb")
    bad = store.manifests_dir() / "broken.json"
    bad.write_text("{nope")
    _, out, _ = run(capsys, "list")
    assert "aaaaaaaa" in out and "bbbbbbbb" not in out
    assert f"unreadable manifest: {bad}" in out
    _, out, _ = run(capsys, "list", "--all")
    assert "aaaaaaaa" in out and "bbbbbbbb" in out
    code, out, _ = run(capsys, "list", "--all", "--json")
    payload = json.loads(out)
    assert code == 0 and len(payload["graves"]) == 2 and payload["unreadable"][0]["path"] == str(bad)


def test_show_prefix_resolution_and_errors(env, capsys):
    make_grave(env, "20260101T000000000000001Z-aaaaaaaa", {"a.txt": b"a"}, skipped={"big.bin": ReasonCode.TOO_LARGE})
    make_grave(env, "20260202T000000000000002Z-bbbbbbbb")
    code, out, _ = run(capsys, "show", "20260101")
    assert code == 0 and "big.bin  reason=too_large" in out and "a.txt" in out
    code, out, _ = run(capsys, "show", "20260202T", "--json")
    assert code == 0 and json.loads(out)["event_id"].endswith("bbbbbbbb")
    code, _, err = run(capsys, "show", "2026")
    assert code != 0 and "'2026'" in err and "2 events" in err
    code, _, err = run(capsys, "show", "zzz")
    assert code != 0 and "'zzz'" in err


def test_show_prints_restore_entries(env, capsys):
    (env / "a.txt").write_text("x")
    make_grave(env, "20260101T000000000000001Z-aaaaaaaa", {"a.txt": b"a"})
    run(capsys, "restore", "20260101")  # refused: target exists, recorded in the manifest
    _, out, _ = run(capsys, "show", "20260101")
    assert "restore records (1):" in out
    assert "a.txt: refused_exists reason=target_exists verified=" in out


# --- restore -------------------------------------------------------------

EID = "20260101T000000000000001Z-aaaaaaaa"


def test_restore_success_writes_file_and_prints_summary_without_contents(env, capsys):
    make_grave(env, EID, {"d/a.txt": SECRET})
    code, out, err = run(capsys, "restore", EID[:10])
    assert code == 0, err
    assert (env / "d" / "a.txt").read_bytes() == SECRET
    assert "d/a.txt: restored_verified verified=true" in out
    assert "restored_verified=1" in out and "refused_exists=0" in out
    assert "SHA-256 verifies file bytes only" in out
    assert SECRET.decode() not in out + err
    assert len(manifest.read(EID).restore_records) == 1


def test_restore_refused_exists_is_not_a_failure_exit(env, capsys):
    (env / "a.txt").write_bytes(b"mine")
    make_grave(env, EID, {"a.txt": b"old"})
    code, out, _ = run(capsys, "restore", EID)
    assert code == 0
    assert "refused_exists reason=target_exists" in out
    assert (env / "a.txt").read_bytes() == b"mine"


def test_restore_hash_mismatch_exits_nonzero(env, capsys):
    m = make_grave(env, EID, {"a.txt": b"original"})
    store.blob_path(m.captured_files[0].digest).write_bytes(b"corrupted")
    code, out, _ = run(capsys, "restore", EID)
    assert code != 0
    assert "restored_hash_mismatch reason=hash_mismatch verified=false" in out
    assert not (env / "a.txt").exists()


def test_restore_failed_blob_missing_exits_nonzero(env, capsys):
    m = make_grave(env, EID, {"a.txt": b"original"})
    store.blob_path(m.captured_files[0].digest).unlink()
    code, out, _ = run(capsys, "restore", EID)
    assert code != 0 and "failed reason=blob_missing" in out


def test_restore_failed_not_captured_alone_exits_zero(env, capsys):
    make_grave(env, EID, skipped={"big.bin": ReasonCode.TOO_LARGE})
    code, out, _ = run(capsys, "restore", EID)
    assert code == 0
    assert f"big.bin: failed reason={OutcomeReason.NOT_CAPTURED.value}" in out
    assert "skip_reason=too_large" in out


def test_restore_not_recorded_exits_nonzero_with_error(env, capsys, monkeypatch):
    make_grave(env, EID, {"a.txt": b"a"})
    monkeypatch.setattr(manifest, "append_restore_record", lambda *a, **k: False)
    code, out, err = run(capsys, "restore", EID)
    assert code != 0
    assert "not recorded" in err
    assert (env / "a.txt").read_bytes() == b"a"  # the restore itself stands


def test_restore_nothing_to_restore(env, capsys):
    make_grave(env, EID, status=Status.NOTHING_AT_RISK)
    code, out, _ = run(capsys, "restore", EID)
    assert code == 0
    assert out.strip() == "no files were at risk, nothing to restore"
    assert manifest.read(EID).restore_records == []


def test_restore_preview_changes_nothing(env, capsys):
    make_grave(env, EID, {"a.txt": b"a"})
    code, out, _ = run(capsys, "restore", EID, "--preview")
    assert code == 0
    assert "nothing was written" in out and "a.txt: restored_verified verified=null" in out
    assert not (env / "a.txt").exists()
    assert manifest.read(EID).restore_records == []


def test_restore_passes_overwrite_and_paths_through_unchanged(env, capsys, monkeypatch):
    make_grave(env, EID, {"a.txt": b"a", "b.txt": b"b"})
    calls = []
    real = restore.restore

    def spy(event_id, paths=None, overwrite=False, replace_committed=False):
        calls.append((event_id, paths, overwrite))
        assert replace_committed is False  # not given on the command line
        return real(event_id, paths, overwrite, replace_committed)

    monkeypatch.setattr(restore, "restore", spy)
    code, _, _ = run(capsys, "restore", EID, "--overwrite", "a.txt")  # path after an option
    assert code == 0
    assert calls == [(EID, ["a.txt"], True)]
    assert (env / "a.txt").exists() and not (env / "b.txt").exists()


def _git_grave(git_repo, monkeypatch, worktree: bytes):
    """A grave of EDIT bytes for a.txt in a temp git repo whose HEAD holds HEAD bytes."""
    git_repo.commit_files({"a.txt": b"committed bytes\n"})
    (git_repo.path / "a.txt").write_bytes(worktree)
    monkeypatch.chdir(git_repo.path)
    make_grave(git_repo.path, EID, {"a.txt": b"captured edit bytes\n"})


def test_restore_replace_committed_preview_and_restore(git_repo, capsys, monkeypatch):
    _git_grave(git_repo, monkeypatch, b"committed bytes\n")
    target = git_repo.path / "a.txt"

    code, out, _ = run(capsys, "restore", EID, "--preview", "--replace-committed")
    assert code == 0
    assert "a.txt: restored_verified verified=null current_file_matches_head=true replace_committed_used=true" in out
    assert f"note: a.txt: {manifest.IDENTICAL_TO_HEAD_NOTE}" in out
    assert "nothing was written" in out
    assert target.read_bytes() == b"committed bytes\n"
    assert manifest.read(EID).restore_records == []

    code, out, err = run(capsys, "restore", EID, "--replace-committed")
    assert code == 0, err
    assert "a.txt: restored_verified verified=true" in out and "current_file_matches_head=true" in out
    assert "displaced_blob=" in out and f"note: a.txt: {manifest.IDENTICAL_TO_HEAD_NOTE}" in out
    assert target.read_bytes() == b"captured edit bytes\n"
    assert "committed bytes" not in out + err
    assert manifest.read(EID).restore_records[0].replace_committed is True


def test_restore_replace_committed_refuses_modified_file_with_unchanged_exit_code(git_repo, capsys, monkeypatch):
    _git_grave(git_repo, monkeypatch, b"newer uncommitted work\n")
    code, out, _ = run(capsys, "restore", EID, "--replace-committed")
    assert code == 0  # a refusal is not a failure, as before
    assert "a.txt: refused_exists reason=target_exists verified=false current_file_matches_head=false" in out
    assert "note:" not in out
    assert (git_repo.path / "a.txt").read_bytes() == b"newer uncommitted work\n"


def test_restore_without_the_flag_prints_no_note_and_passes_the_flag_through(git_repo, capsys, monkeypatch):
    _git_grave(git_repo, monkeypatch, b"committed bytes\n")
    calls = []
    real = restore.restore
    monkeypatch.setattr(
        restore, "restore",
        lambda event_id, paths=None, overwrite=False, replace_committed=False: (
            calls.append(replace_committed) or real(event_id, paths, overwrite, replace_committed)
        ),
    )
    code, out, _ = run(capsys, "restore", EID)
    assert code == 0 and "note:" not in out and "refused_exists reason=target_exists" in out
    run(capsys, "restore", EID, "--replace-committed")
    assert calls == [False, True]


def test_restore_unknown_event_exits_nonzero(env, capsys):
    code, _, err = run(capsys, "restore", "nothing")
    assert code != 0 and "'nothing'" in err


# --- prune ---------------------------------------------------------------


def test_prune_without_older_than_is_an_error_and_deletes_nothing(env, capsys):
    make_grave(env, EID, {"a.txt": b"a"}, created_at="2020-01-01T00:00:00+00:00")
    code, _, err = run(capsys, "prune")
    assert code != 0 and "--older-than" in err
    assert (store.manifests_dir() / f"{EID}.json").exists()
    code, _, err = run(capsys, "prune", "--confirm")
    assert code != 0
    assert (store.manifests_dir() / f"{EID}.json").exists()


def test_prune_previews_by_default_and_confirm_deletes(env, capsys):
    old = make_grave(env, EID, {"a.txt": b"abc"}, created_at="2020-01-01T00:00:00+00:00")
    new_id = "20260101T000000000000002Z-bbbbbbbb"
    make_grave(env, new_id, {"n.txt": b"new"}, created_at="2999-01-01T00:00:00+00:00")
    manifest_file = store.manifests_dir() / f"{EID}.json"
    blob = store.blob_path(old.captured_files[0].digest)

    code, out, _ = run(capsys, "prune", "--older-than", "30")
    assert code == 0
    assert "preview only" in out and "would delete 1 manifests and 1 blobs, freeing 3 bytes" in out
    assert manifest_file.exists() and blob.exists()

    code, out, _ = run(capsys, "prune", "--older-than", "30", "--confirm")
    assert code == 0
    assert "deleted 1 manifests and 1 blobs, freed 3 bytes" in out
    assert not manifest_file.exists() and not blob.exists()
    assert (store.manifests_dir() / f"{new_id}.json").exists()


def test_prune_keeps_unparsable_manifest_and_reports_path(env, capsys):
    m = make_grave(env, EID, {"a.txt": b"abc"}, created_at="2020-01-01T00:00:00+00:00")
    bad = store.manifests_dir() / "broken.json"
    bad.write_text("{nope")
    code, out, _ = run(capsys, "prune", "--older-than", "1", "--confirm")
    assert code == 0
    assert f"kept, could not be parsed: {bad}" in out
    assert bad.exists() and store.blob_path(m.captured_files[0].digest).exists()


# --- property test: exit codes reflect restore outcomes ------------------

_P65_COUNTER = itertools.count()
_P65_KINDS = ["ok", "exists", "corrupt", "missing_blob", "skipped", "outside"]
# Kinds that make the exit code non-zero when selected: a real restore reports a hash
# mismatch for a corrupted blob, a preview does not read the blob so it cannot predict one.
_P65_BAD_REAL = {"corrupt", "missing_blob", "outside"}
_P65_BAD_PREVIEW = {"missing_blob", "outside"}


# Feature: reliquary-core, Property 65: CLI exit codes reflect restore outcomes honestly
@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    kinds=st.lists(st.sampled_from(_P65_KINDS), min_size=1, max_size=5),
    picks=st.lists(st.booleans(), min_size=5, max_size=5),
    ask_unknown=st.booleans(),
    preview=st.booleans(),
    recorded_false=st.booleans(),
    nothing_at_risk=st.booleans(),
)
def test_property_65_cli_exit_codes_reflect_restore_outcomes(
    env, capsys, monkeypatch, kinds, picks, ask_unknown, preview, recorded_false, nothing_at_risk
):
    """**Validates: Requirements 26.6, 26.7, 26.8**"""
    n = next(_P65_COUNTER)
    ws = env / f"ex{n}"
    ws.mkdir()
    event_id = f"20260101T{n:015d}Z-aaaaaaaa"
    argv = ["restore", event_id]
    if preview:
        argv.append("--preview")

    def patched_run():
        with pytest.MonkeyPatch.context() as mp:
            if recorded_false:
                mp.setattr(manifest, "append_restore_record", lambda *a, **k: False)
            return run(capsys, *argv)

    if nothing_at_risk:
        make_grave(ws, event_id, status=Status.NOTHING_AT_RISK)
        code, out, _ = patched_run()
        assert code == 0
        assert out.strip() == manifest.NOTHING_TO_RESTORE_TEXT
        assert manifest.read(event_id).restore_records == []
        return

    names = [f"f{i}.txt" for i in range(len(kinds))]
    files: dict[str, bytes] = {}
    skipped: dict[str, ReasonCode] = {}
    for name, kind in zip(names, kinds):
        content = f"synthetic-{n}-{name}".encode()
        if kind == "skipped":
            skipped[name] = ReasonCode.TOO_LARGE
        elif kind == "outside":
            files[f"../escape-{n}-{name}"] = content
        else:
            files[name] = content
    m = make_grave(ws, event_id, files, status=Status.PARTIAL if skipped else Status.PROTECTED, skipped=skipped)
    by_path = {c.path: c for c in m.captured_files}
    for name, kind in zip(names, kinds):
        if kind == "exists":
            (ws / name).write_bytes(b"mine")
        elif kind == "corrupt":
            store.blob_path(by_path[name].digest).write_bytes(b"corrupted")
        elif kind == "missing_blob":
            store.blob_path(by_path[name].digest).unlink()

    chosen = [name for name, pick in zip(names, picks) if pick]
    requested = chosen + (["ghost.txt"] if ask_unknown else [])
    selected = set(chosen) if requested else set(names)
    argv += requested

    bad = _P65_BAD_PREVIEW if preview else _P65_BAD_REAL
    expect_nonzero = (
        any(kind in bad for name, kind in zip(names, kinds) if name in selected)
        or ask_unknown
        or (recorded_false and not preview)
    )
    before = sorted(p.name for p in ws.iterdir())
    code, out, err = patched_run()

    assert (code != 0) == expect_nonzero, (kinds, requested, preview, recorded_false, code, out, err)
    if recorded_false and not preview:
        assert "not recorded" in err
    if preview:
        assert sorted(p.name for p in ws.iterdir()) == before
        assert manifest.read(event_id).restore_records == []
    if not preview and "corrupt" in {k for nm, k in zip(names, kinds) if nm in selected}:
        assert "restored_hash_mismatch" in out
        assert not any((ws / nm).exists() for nm, k in zip(names, kinds) if k == "corrupt")
