"""Shared pytest fixtures for Reliquary.

Rules for every test that uses these fixtures:
- RELIQUARY_HOME points at a tmp path, never the real ~/.reliquary.
- Git runs with an isolated config so the user's global settings never leak in.
- Only synthetic file names and contents are used.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture
def reliquary_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point RELIQUARY_HOME at a fresh tmp path and return it.

    The directory is not created here, so tests can also check that the
    store creates it on demand.
    """
    home = tmp_path / "reliquary_home"
    monkeypatch.setenv("RELIQUARY_HOME", str(home))
    return home


class GitRepo:
    """A temporary git work tree with helpers for synthetic commits."""

    def __init__(self, path: Path, env: dict[str, str]) -> None:
        self.path = path
        self.env = env

    def git(self, *args: str, cwd: Path | None = None) -> str:
        """Run git inside the repo (or `cwd`) and return stdout as text."""
        result = subprocess.run(
            ["git", *args],
            cwd=str(cwd or self.path),
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return result.stdout

    def write(self, files: dict[str, bytes | str]) -> None:
        """Write synthetic files (relative path to content) without committing."""
        for rel, content in files.items():
            target = self.path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, str):
                target.write_text(content, encoding="utf-8")
            else:
                target.write_bytes(content)

    def commit_files(
        self, files: dict[str, bytes | str], message: str = "synthetic commit"
    ) -> str:
        """Write the files, stage them, commit, and return the commit id."""
        self.write(files)
        self.git("add", "--", *files.keys())
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD").strip()


@pytest.fixture
def git_repo(
    tmp_path: Path, reliquary_home: Path, monkeypatch: pytest.MonkeyPatch
) -> GitRepo:
    """A temp git work tree with isolated git config.

    GIT_CONFIG_GLOBAL and GIT_CONFIG_SYSTEM point at an empty file, and the
    repo has a local user.name and user.email. The same environment is set on
    the test process so git calls made by the code under test are isolated too.
    The work tree lives in tmp_path/work, apart from RELIQUARY_HOME.
    """
    empty_config = tmp_path / "empty_gitconfig"
    empty_config.write_text("", encoding="utf-8")

    isolated = {
        "GIT_CONFIG_GLOBAL": str(empty_config),
        "GIT_CONFIG_SYSTEM": str(empty_config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    for key, value in isolated.items():
        monkeypatch.setenv(key, value)

    env = dict(os.environ)
    env.update(isolated)
    env["RELIQUARY_HOME"] = str(reliquary_home)

    work = tmp_path / "work"
    work.mkdir()
    repo = GitRepo(work, env)
    repo.git("init", "-q")
    repo.git("config", "user.name", "Reliquary Test")
    repo.git("config", "user.email", "test@example.invalid")
    repo.git("config", "commit.gpgsign", "false")
    return repo


@dataclass
class HookRun:
    """Result of one in-process hook invocation."""

    exit_code: int
    stdout: str
    stderr: str


@pytest.fixture
def run_hook(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """Return a callable that feeds stdin to `hook.main` and captures output.

    The callable accepts a dict (serialized to JSON) or raw text, and returns
    a HookRun with the exit code and the captured stdout and stderr.
    `reliquary.hook` is imported lazily so this file loads before hook.py exists.
    """

    def _run(payload_or_raw_text: dict[str, Any] | str) -> HookRun:
        if isinstance(payload_or_raw_text, str):
            raw = payload_or_raw_text
        else:
            raw = json.dumps(payload_or_raw_text)

        from reliquary import hook

        monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
        capsys.readouterr()  # drop output from earlier calls in the same test
        code = hook.main()
        captured = capsys.readouterr()
        return HookRun(
            exit_code=0 if code is None else code,
            stdout=captured.out,
            stderr=captured.err,
        )

    return _run
