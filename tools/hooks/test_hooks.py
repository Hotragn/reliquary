"""Tests for the workspace hook scripts in tools/hooks/.

Run from the repo root:
  python3 -m unittest discover -s tools/hooks -t tools/hooks -v

Each test feeds a sample payload to a script on stdin, checks the exit code,
and reads the lines the script appended to hooks.jsonl. Temp directories hold
RELIQUARY_HOME and the log directory, so the tests never touch ~/.reliquary or
the repo's build-logs/. The ledger tests use a fake kiro-cli. Nothing here
needs the real kiro-cli. Secret-looking strings are built from pieces so this
file does not contain a complete secret-shaped token.
"""

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))

DOGFOOD = "dogfood.py"
REDACTION = "redaction_check.py"
FAST_TESTS = "fast_tests.py"
LEDGER = "usage_ledger.py"


class HookCase(unittest.TestCase):
    """Gives each test a temp log dir and temp RELIQUARY_HOME, and runs scripts."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="hooks-test-")
        self.base = Path(self._tmp.name)
        self.log_dir = self.base / "logs"
        self.home = self.base / "reliquary-home"
        self.log_dir.mkdir()
        self.home.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def invoke(self, script, payload=None, raw=None, extra_env=None, timeout=60):
        """Run a hook script with a JSON payload on stdin. Returns (process, seconds)."""
        data = raw if raw is not None else json.dumps(payload if payload is not None else {}).encode("utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("RELIQUARY_HOOK_")}
        env["RELIQUARY_HOOK_LOG_DIR"] = str(self.log_dir)
        env["RELIQUARY_HOME"] = str(self.home)
        if extra_env:
            env.update(extra_env)
        started = time.monotonic()
        proc = subprocess.run(
            [sys.executable, str(HERE / script)],
            input=data, capture_output=True, env=env, timeout=timeout, cwd=str(REPO),
        )
        return proc, time.monotonic() - started

    def log_lines(self):
        path = self.log_dir / "hooks.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def assert_logged(self, hook, result):
        """The newest log line must name this hook and result, and carry a time."""
        lines = self.log_lines()
        self.assertTrue(lines, "no line was appended to hooks.jsonl")
        last = lines[-1]
        self.assertEqual(last["hook"], hook)
        self.assertEqual(last["result"], result)
        self.assertIn("time", last)
        return last

    def make_git_repo(self, name):
        path = self.base / name
        path.mkdir()
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        return path


class DogfoodTests(HookCase):
    def test_runs_reliquary_hook_from_payload_repo(self):
        payload = {"cwd": str(REPO), "tool_name": "execute_bash", "tool_input": {"command": "echo hello"}}
        proc, elapsed = self.invoke(DOGFOOD, payload)
        self.assertEqual(proc.returncode, 0)
        self.assertLess(elapsed, 5)
        self.assertEqual(proc.stdout, b"", "child hook output must not reach stdout")
        last = self.assert_logged("reliquary-dogfood", "ran")
        self.assertEqual(last["exit_code"], 0)

    def test_non_git_cwd_is_logged_and_exits_zero(self):
        payload = {"cwd": str(self.base), "tool_input": {"command": "echo hello"}}
        proc, _ = self.invoke(DOGFOOD, payload)
        self.assertEqual(proc.returncode, 0)
        self.assert_logged("reliquary-dogfood", "not_git_repo")

    def test_child_failure_still_exits_zero(self):
        # The child runs `python3 -m reliquary.hook` from the repo root. Python
        # puts the cwd first on sys.path, so this shadow package wins over any
        # installed reliquary (for example one that uv installs). Its hook.py
        # exits 3 on import, so the child fails the same way in every runner.
        repo = self.make_git_repo("plain")
        shadow = repo / "reliquary"
        shadow.mkdir()
        (shadow / "__init__.py").write_text("", encoding="utf-8")
        (shadow / "hook.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
        payload = {"cwd": str(repo), "tool_input": {"command": "echo hello"}}
        proc, _ = self.invoke(DOGFOOD, payload)
        self.assertEqual(proc.returncode, 0)
        last = self.assert_logged("reliquary-dogfood", "child_nonzero_exit")
        self.assertEqual(last["exit_code"], 3)

    def test_malformed_stdin_exits_zero(self):
        proc, _ = self.invoke(DOGFOOD, raw=b"{not json \xff")
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(self.log_lines())
        self.assertEqual(self.log_lines()[-1]["hook"], "reliquary-dogfood")

    def test_nested_session_is_skipped(self):
        payload = {"cwd": str(REPO), "tool_input": {"command": "echo hello"}}
        proc, _ = self.invoke(DOGFOOD, payload, extra_env={"RELIQUARY_HOOK_NESTED": "1"})
        self.assertEqual(proc.returncode, 0)
        self.assert_logged("reliquary-dogfood", "skipped_nested")


class RedactionTests(HookCase):
    def setUp(self):
        super().setUp()
        self.ws = self.make_git_repo("ws")
        for sub in ("docs", "power", "eval", "eval/results", "src"):
            (self.ws / sub).mkdir(parents=True, exist_ok=True)

    def write(self, rel, content):
        path = self.ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")

    def check(self, rel, **extra):
        tool_input = {"command": "create", "path": rel}
        tool_input.update(extra)
        payload = {"cwd": str(self.ws), "tool_name": "fs_write", "tool_input": tool_input}
        return self.invoke(REDACTION, payload)

    def test_em_dash_in_docs_is_flagged(self):
        self.write("docs/note.md", "Alpha \u2014 beta\n")
        proc, elapsed = self.check("docs/note.md")
        self.assertEqual(proc.returncode, 0)
        self.assertLess(elapsed, 5)
        self.assertIn("redaction-check: docs/note.md:1: em dash", proc.stderr.decode("utf-8"))
        last = self.assert_logged("redaction-check", "flagged")
        self.assertEqual(last["path"], "docs/note.md")
        self.assertEqual(last["findings"], {"em dash": 1})

    def test_en_dash_and_minus_sign_in_eval_md_are_flagged(self):
        self.write("eval/notes.md", "Range 1\u20132 and 5 \u2212 3\n")
        proc, _ = self.check("eval/notes.md")
        err = proc.stderr.decode("utf-8")
        self.assertIn("en dash", err)
        self.assertIn("minus sign U+2212", err)
        self.assertEqual(self.assert_logged("redaction-check", "flagged")["findings"],
                         {"en dash": 1, "minus sign U+2212": 1})

    def test_prose_scope_covers_readme_build_log_and_power(self):
        for rel in ("README.md", "BUILD_LOG.md", "power/guide.md"):
            with self.subTest(path=rel):
                self.write(rel, "x \u2014 y\n")
                proc, _ = self.check(rel)
                self.assertIn(f"redaction-check: {rel}:1:", proc.stderr.decode("utf-8"))
                self.assertEqual(self.assert_logged("redaction-check", "flagged")["path"], rel)

    def test_dashes_outside_prose_scope_are_not_flagged(self):
        self.write("src/app.py", "x = '\u2014'\n")
        self.write("eval/results/deep.md", "x \u2014 y\n")
        for rel in ("src/app.py", "eval/results/deep.md"):
            with self.subTest(path=rel):
                proc, _ = self.check(rel)
                self.assertEqual(proc.stderr, b"")
                self.assertEqual(self.assert_logged("redaction-check", "clean")["path"], rel)

    def test_likely_secrets_are_flagged_without_values(self):
        aws = "AKIA" + "ABCDEFGHIJKLMNOP"
        pem = "-----BEGIN " + "RSA PRIVATE KEY-----"
        gh = "ghp_" + "a1" * 18
        env_value = "a1b2c3d4e5f6g7h8i9j0k1l2m3n4"
        self.write("src/secrets.txt", f"{aws}\n{pem}\n{gh}\nAPI_TOKEN={env_value}\n")
        proc, _ = self.check("src/secrets.txt")
        self.assertEqual(proc.returncode, 0)
        err = proc.stderr.decode("utf-8")
        self.assertIn("AWS access key id", err)
        self.assertIn("private key header", err)
        self.assertIn("GitHub token (ghp_)", err)
        self.assertIn("KEY=value with a long random-looking value", err)
        log_text = (self.log_dir / "hooks.jsonl").read_text(encoding="utf-8")
        for value in (aws, gh, env_value):
            self.assertNotIn(value, err)
            self.assertNotIn(value, log_text)

    def test_clean_file_logs_clean(self):
        self.write("src/ok.py", "x = 1\n")
        proc, _ = self.check("src/ok.py")
        self.assertEqual(proc.stderr, b"")
        self.assert_logged("redaction-check", "clean")

    def test_file_path_key_variant_is_accepted(self):
        self.write("docs/a.md", "x \u2014 y\n")
        payload = {"cwd": str(self.ws), "tool_input": {"file_path": "docs/a.md"}}
        self.invoke(REDACTION, payload)
        self.assert_logged("redaction-check", "flagged")

    def test_paths_outside_workspace_are_skipped(self):
        for raw_path in ("/etc/hostname", "../outside.md"):
            with self.subTest(path=raw_path):
                self.check(raw_path)
                self.assert_logged("redaction-check", "skipped")
                self.assertEqual(self.log_lines()[-1]["reason"], "outside_workspace")

    def test_binary_file_is_skipped(self):
        self.write("src/blob.bin", b"\x00\x01\x02 \xe2\x80\x94")
        self.check("src/blob.bin")
        self.assertEqual(self.log_lines()[-1]["reason"], "binary")

    def test_missing_path_and_malformed_stdin_exit_zero(self):
        proc, _ = self.invoke(REDACTION, {"cwd": str(self.ws), "tool_input": {"command": "x"}})
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(self.log_lines()[-1]["reason"], "no_path")
        proc, _ = self.invoke(REDACTION, raw=b"\xff{")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(self.log_lines()[-1]["hook"], "redaction-check")


class FastTestsTests(HookCase):
    def test_unchanged_src_skips_pytest(self):
        import fast_tests

        digest, _ = fast_tests.src_digest(REPO / "src")
        (self.log_dir / ".fast-tests-state").write_text(json.dumps({"src_hash": digest}), encoding="utf-8")
        proc, elapsed = self.invoke(FAST_TESTS)
        self.assertEqual(proc.returncode, 0)
        self.assertLess(elapsed, 5)
        self.assert_logged("fast-tests", "skipped_unchanged")

    def test_stale_hash_runs_quick_subset_and_rewrites_state(self):
        # The skip test above covers a matching hash. Here the stored hash is
        # stale, so the hook must run pytest and record the new hash. Another
        # session may edit src/ during the run, so the test does not assert a
        # second skip.
        state_path = self.log_dir / ".fast-tests-state"
        state_path.write_text(json.dumps({"src_hash": "stale"}), encoding="utf-8")
        proc, _ = self.invoke(FAST_TESTS, timeout=150)
        self.assertEqual(proc.returncode, 0)
        last = self.log_lines()[-1]
        self.assertEqual(last["hook"], "fast-tests")
        self.assertIn(last["result"], ("pass", "fail", "error", "no_runner"))
        if last["result"] != "no_runner":
            for key in ("exit_code", "passed", "failed", "errors"):
                self.assertIn(key, last)
                self.assertIsInstance(last[key], int)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertNotEqual(state.get("src_hash"), "stale")

    def test_nested_session_is_skipped(self):
        proc, _ = self.invoke(FAST_TESTS, extra_env={"RELIQUARY_HOOK_NESTED": "1"})
        self.assertEqual(proc.returncode, 0)
        self.assert_logged("fast-tests", "skipped_nested")


FAKE_KIRO = """#!{python}
import os, pathlib, sys, time
log = os.environ.get("FAKE_KIRO_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(os.environ.get("RELIQUARY_HOOK_NESTED", "-") + " " + " ".join(sys.argv[1:]) + "\\n")
sleep = os.environ.get("FAKE_KIRO_SLEEP")
if sleep:
    time.sleep(float(sleep))
print(os.environ.get("FAKE_KIRO_OUTPUT", "\\x1b[1mCredits (12.5 of 1000)\\x1b[0m"))
"""


class LedgerTests(HookCase):
    def setUp(self):
        super().setUp()
        self.fake = self.base / "fake-kiro-cli"
        self.fake.write_text(FAKE_KIRO.format(python=sys.executable), encoding="utf-8")
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.invocations = self.base / "invocations.txt"

    def ledger_env(self, **extra):
        env = {"RELIQUARY_HOOK_KIRO_CLI": str(self.fake), "FAKE_KIRO_LOG": str(self.invocations)}
        env.update(extra)
        return env

    def ledger_lines(self):
        path = self.log_dir / "usage-ledger.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_records_credits_and_rate_limits_second_run(self):
        payload = {"cwd": str(REPO), "hook_event_name": "Stop"}
        proc, _ = self.invoke(LEDGER, payload, extra_env=self.ledger_env())
        self.assertEqual(proc.returncode, 0)
        self.assert_logged("usage-ledger", "recorded")
        self.assertEqual(self.ledger_lines()[-1]["credits"], "12.5")
        self.assertEqual(self.ledger_lines()[-1]["of"], "1000")

        proc, elapsed = self.invoke(LEDGER, payload, extra_env=self.ledger_env())
        self.assertEqual(proc.returncode, 0)
        self.assertLess(elapsed, 5)
        self.assert_logged("usage-ledger", "skipped_rate_limit")
        self.assertEqual(len(self.ledger_lines()), 1)
        self.assertEqual(len(self.invocations.read_text(encoding="utf-8").splitlines()), 1)

    def test_child_call_uses_usage_command_and_nested_guard(self):
        self.invoke(LEDGER, {"cwd": str(REPO)}, extra_env=self.ledger_env())
        line = self.invocations.read_text(encoding="utf-8").strip()
        self.assertEqual(line, "1 chat --no-interactive /usage")

    def test_nested_session_does_not_start_kiro_cli(self):
        proc, _ = self.invoke(LEDGER, {"cwd": str(REPO)}, extra_env=self.ledger_env(RELIQUARY_HOOK_NESTED="1"))
        self.assertEqual(proc.returncode, 0)
        self.assert_logged("usage-ledger", "skipped_nested")
        self.assertFalse(self.invocations.exists())

    def test_unparseable_output_is_logged_without_content(self):
        marker = "private-looking text"
        env = self.ledger_env(FAKE_KIRO_OUTPUT=marker)
        proc, _ = self.invoke(LEDGER, {"cwd": str(REPO)}, extra_env=env)
        self.assertEqual(proc.returncode, 0)
        self.assert_logged("usage-ledger", "parse_failed")
        self.assertEqual(self.ledger_lines(), [])
        self.assertNotIn(marker, (self.log_dir / "hooks.jsonl").read_text(encoding="utf-8"))

    def test_missing_binary_is_logged(self):
        env = {"RELIQUARY_HOOK_KIRO_CLI": str(self.base / "no-such-kiro-cli")}
        proc, _ = self.invoke(LEDGER, {"cwd": str(REPO)}, extra_env=env)
        self.assertEqual(proc.returncode, 0)
        self.assert_logged("usage-ledger", "kiro_cli_missing")

    def test_slow_kiro_cli_times_out_at_fifteen_seconds(self):
        env = self.ledger_env(FAKE_KIRO_SLEEP="30")
        proc, elapsed = self.invoke(LEDGER, {"cwd": str(REPO)}, extra_env=env, timeout=60)
        self.assertEqual(proc.returncode, 0)
        self.assertGreaterEqual(elapsed, 14)
        self.assertLess(elapsed, 25)
        self.assert_logged("usage-ledger", "timeout")

    def test_malformed_stdin_exits_zero(self):
        proc, _ = self.invoke(LEDGER, raw=b"\xff\xfe", extra_env=self.ledger_env())
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(self.log_lines()[-1]["hook"], "usage-ledger")


class ConfigTests(unittest.TestCase):
    """The hook files in .kiro/hooks must match the scripts and the repo rules."""

    EXPECTED = {
        "reliquary-dogfood.json": ("PreToolUse", "execute_bash", DOGFOOD),
        "redaction-check.json": ("PostToolUse", "write", REDACTION),
        "fast-tests.json": ("Stop", None, FAST_TESTS),
        "usage-ledger.json": ("Stop", None, LEDGER),
    }

    def test_hook_files_match_scripts(self):
        for filename, (trigger, matcher, script) in self.EXPECTED.items():
            with self.subTest(file=filename):
                data = json.loads((REPO / ".kiro" / "hooks" / filename).read_text(encoding="utf-8"))
                self.assertEqual(data["version"], "v1")
                self.assertEqual(len(data["hooks"]), 1)
                hook = data["hooks"][0]
                self.assertEqual(hook["trigger"], trigger)
                self.assertEqual(hook.get("matcher"), matcher)
                self.assertEqual(hook["action"]["type"], "command")
                command = hook["action"]["command"]
                self.assertIn(f"tools/hooks/{script}", command)
                self.assertFalse(command.startswith("/"))
                self.assertNotIn("/home/", command)
                self.assertTrue((REPO / "tools" / "hooks" / script).is_file())

    def test_scripts_contain_no_em_or_en_dash_or_minus_sign(self):
        banned = ("\u2014", "\u2013", "\u2212")
        for script in sorted(HERE.glob("*.py")):
            text = script.read_text(encoding="utf-8")
            for char in banned:
                with self.subTest(file=script.name, char=hex(ord(char))):
                    self.assertNotIn(char, text)


if __name__ == "__main__":
    unittest.main()
