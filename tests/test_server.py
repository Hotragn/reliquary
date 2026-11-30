"""Tests for `reliquary.crypt.server`.

Layout: shared fixtures and helpers first, then one section per task. Later
sections are appended below the last one.

Everything is synthetic. The shared server listens on an ephemeral 127.0.0.1
port in a background thread and is started once per module, never once per
Hypothesis example. RELIQUARY_HOME always points at a tmp path.
"""

from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import os
import re
import signal
import socket
import string
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import reliquary
from reliquary import manifest as manifest_mod
from reliquary import restore as restore_mod
from reliquary import store as store_mod
from reliquary.crypt import server, view

from crypt_helpers import SyntheticStore, make_store

_DEFAULT_HOST = object()

PBT = settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)

CONFIG_RE = re.compile(
    r'<script id="reliquary-config" type="application/json">(.*?)</script>', re.S
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


@dataclass
class Live:
    """A running Crypt_Server on an ephemeral port."""

    httpd: Any
    thread: threading.Thread
    port: int
    token: str

    @property
    def host(self) -> str:
        return f"127.0.0.1:{self.port}"


def start_server(workspace: str | None = None) -> Live:
    httpd, token = server.make_server(0, workspace)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return Live(httpd, thread, httpd.server_address[1], token)


def stop_server(live: Live) -> None:
    live.httpd.shutdown()
    live.httpd.server_close()
    live.thread.join(timeout=5)


@contextlib.contextmanager
def running_server(workspace: str | None = None) -> Iterator[Live]:
    live = start_server(workspace)
    try:
        yield live
    finally:
        stop_server(live)


def request(
    live: Live,
    method: str,
    path: str,
    *,
    host: Any = _DEFAULT_HOST,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Send one request with full control of the Host header.

    `host=None` sends no Host header at all. Returns (status, headers, body)
    with lower-cased header names.
    """
    conn = http.client.HTTPConnection("127.0.0.1", live.port, timeout=10)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        if host is _DEFAULT_HOST:
            host = live.host
        if host is not None:
            conn.putheader("Host", host)
        for name, value in (headers or {}).items():
            conn.putheader(name, value)
        if body is not None:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        resp = conn.getresponse()
        data = resp.read() if method != "HEAD" else b""
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    finally:
        conn.close()


def get_json(live: Live, path: str, **kwargs: Any) -> tuple[int, Any]:
    status, _headers, data = request(live, "GET", path, **kwargs)
    return status, json.loads(data.decode("utf-8"))


class StoreSpy:
    """Records calls into the Store readers and the Restore_Engine."""

    def __init__(self) -> None:
        self.calls: list[str] = []


@contextlib.contextmanager
def spy_store_access() -> Iterator[StoreSpy]:
    """Wrap manifest.read_all/read and restore.preview/restore, calling through.

    The server resolves these as module attributes at call time, so patching the
    module attributes sees every call the handlers make.
    """
    spy = StoreSpy()

    def wrap(module: Any, name: str) -> Any:
        real = getattr(module, name)

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            spy.calls.append(f"{module.__name__}.{name}")
            return real(*args, **kwargs)

        return mock.patch.object(module, name, wrapper)

    with contextlib.ExitStack() as stack:
        for module, name in (
            (manifest_mod, "read_all"),
            (manifest_mod, "read"),
            (restore_mod, "preview"),
            (restore_mod, "restore"),
        ):
            stack.enter_context(wrap(module, name))
        yield spy


@pytest.fixture(scope="module")
def module_store(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SyntheticStore]:
    """A synthetic Store with one grave, RELIQUARY_HOME set for the whole module."""
    mp = pytest.MonkeyPatch()
    try:
        store = make_store(tmp_path_factory.mktemp("server_module_store"), mp)
        store.add_grave({"notes/a.txt": b"synthetic bytes"}, command="rm notes/a.txt")
        yield store
    finally:
        mp.undo()


@pytest.fixture(scope="module")
def live(module_store: SyntheticStore) -> Iterator[Live]:
    """The shared Crypt_Server for the module (no `--workspace` scope)."""
    running = start_server(None)
    try:
        yield running
    finally:
        stop_server(running)


KNOWN_EVENT_ID = "01SYNTHETICEVENTID0000000000"

# Routes and the one method each implements, for routing tests.
ROUTES_BY_METHOD: list[tuple[str, str]] = [
    ("/", "GET"),
    ("/static/js/app.js", "GET"),
    ("/api/graves", "GET"),
    (f"/api/graves/{KNOWN_EVENT_ID}", "GET"),
    (f"/api/graves/{KNOWN_EVENT_ID}/preview", "POST"),
    (f"/api/graves/{KNOWN_EVENT_ID}/raise", "POST"),
]
ALL_PATHS = [p for p, _ in ROUTES_BY_METHOD] + ["/nope", "/api/graves?limit=3&status=PARTIAL"]


# ---------------------------------------------------------------------------
# Task 5.4: startup, routing and list scope
# ---------------------------------------------------------------------------


class TestRootPage:
    def test_root_page_shape_and_embedded_config(self, live: Live) -> None:
        status, headers, data = request(live, "GET", "/")
        assert status == 200
        assert headers["content-type"].startswith("text/html")
        page = data.decode("utf-8")
        assert server.CONFIG_PLACEHOLDER_TAG not in page
        match = CONFIG_RE.search(page)
        assert match is not None
        config = json.loads(match.group(1))
        assert config == {
            "mode": "live",
            "session_token": live.token,
            "api_base": "/api",
        }

    def test_token_appears_once_in_page_and_in_no_header(self, live: Live) -> None:
        status, headers, data = request(live, "GET", "/")
        assert status == 200
        assert data.decode("utf-8").count(live.token) == 1
        assert all(live.token not in v for v in headers.values())

    def test_token_is_long_hex_and_stable_across_requests(self, live: Live) -> None:
        assert len(live.token) >= 64
        assert re.fullmatch(r"[0-9a-f]+", live.token)
        tokens = set()
        for _ in range(2):
            _s, _h, data = request(live, "GET", "/")
            tokens.add(json.loads(CONFIG_RE.search(data.decode()).group(1))["session_token"])
        assert tokens == {live.token}

    def test_token_is_absent_from_other_routes(self, live: Live) -> None:
        for path in ("/api/graves", f"/api/graves/{KNOWN_EVENT_ID}", "/nope"):
            status, headers, data = request(live, "GET", path)
            assert live.token.encode() not in data
            assert all(live.token not in v for v in headers.values())

    def test_localhost_host_is_accepted_and_wrong_port_is_not(self, live: Live) -> None:
        assert request(live, "GET", "/api/graves", host=f"localhost:{live.port}")[0] == 200
        wrong = request(live, "GET", "/api/graves", host=f"127.0.0.1:{live.port + 1}")[0]
        assert wrong == 403

    def test_unknown_route_is_json_404(self, live: Live) -> None:
        status, body = get_json(live, "/nope")
        assert status == 404
        assert "error" in body


class TestServerBinding:
    def test_standard_library_http_server_bound_to_loopback_only(self, live: Live) -> None:
        assert isinstance(live.httpd, http.server.HTTPServer)
        assert live.httpd.server_address[0] == "127.0.0.1"

    def test_port_zero_selects_an_unused_port(self) -> None:
        with running_server(None) as first, running_server(None) as second:
            assert first.port > 0
            assert second.port > 0
            assert first.port != second.port
            assert request(first, "GET", "/")[0] == 200

    def test_bind_failure_names_port_and_error_class(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen(1)
            port = blocker.getsockname()[1]
            with pytest.raises(SystemExit) as exit_info:
                server.serve(port, None)
        assert exit_info.value.code not in (0, None)
        captured = capsys.readouterr()
        assert str(port) in captured.err
        assert "OSError" in captured.err
        assert captured.out == ""

    def test_out_of_range_port_fails_with_port_and_class(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as exit_info:
            server.serve(70000, None)
        assert exit_info.value.code not in (0, None)
        err = capsys.readouterr().err
        assert "70000" in err
        assert "OverflowError" in err


SERVE_SNIPPET = (
    "import signal; "
    "signal.signal(signal.SIGINT, signal.default_int_handler); "
    "from reliquary.crypt import server; "
    "server.serve(0, None)"
)


class TestServeProcess:
    def test_prints_url_serves_and_exits_zero_on_interrupt(self, tmp_path: Path) -> None:
        env = dict(os.environ)
        env["RELIQUARY_HOME"] = str(tmp_path / "home")
        env["PYTHONPATH"] = str(Path(reliquary.__file__).resolve().parents[1])
        env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-c", SERVE_SNIPPET],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        watchdog = threading.Timer(30, proc.kill)
        watchdog.start()
        try:
            line = proc.stdout.readline().strip()
            match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/", line)
            assert match is not None, line
            port = int(match.group(1))
            assert port > 0

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("GET", "/api/graves")
            resp = conn.getresponse()
            body = json.loads(resp.read())
            conn.close()
            assert resp.status == 200
            assert body["total"] == 0

            proc.send_signal(signal.SIGINT)
            assert proc.wait(timeout=15) == 0
            # The listening socket is closed on exit.
            with pytest.raises(OSError):
                socket.create_connection(("127.0.0.1", port), timeout=2).close()
            assert "Traceback" not in proc.stderr.read()
        finally:
            watchdog.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
            proc.stderr.close()
        # The Store was never created by serving an empty Store.
        assert not (tmp_path / "home").exists()


class TestEmptyStoreAndEmptyState:
    def test_missing_store_gives_empty_list_and_is_not_created(
        self, live: Live, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "never_created"
        monkeypatch.setenv(store_mod.ENV_HOME, str(home))
        status, body = get_json(live, "/api/graves")
        assert status == 200
        assert body["graves"] == []
        assert body["total"] == 0
        assert body["errors"] == []
        assert request(live, "GET", "/")[0] == 200
        status, _ = get_json(live, f"/api/graves/{KNOWN_EVENT_ID}")
        assert status == 404
        assert not home.exists()

    def test_empty_state_data(
        self, live: Live, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "empty_store"
        (home / "manifests").mkdir(parents=True)
        monkeypatch.setenv(store_mod.ENV_HOME, str(home))
        status, body = get_json(live, "/api/graves")
        assert status == 200
        assert body["empty"] is True
        assert body["empty_text"] == view.EMPTY_LIST_TEXT
        assert "no destructive commands" in body["empty_text"].lower()
        assert body["graves"] == [] and body["total"] == 0 and body["shown"] == 0
        assert body["count_text"] == ""

    def test_non_empty_store_is_not_flagged_empty(
        self, live: Live, module_store: SyntheticStore
    ) -> None:
        status, body = get_json(live, "/api/graves")
        assert status == 200
        assert body["empty"] is False
        assert body["empty_text"] is None
        assert body["total"] >= 1
        assert body["graves"][0]["command"] == "rm notes/a.txt"


class TestWorkspaceScope:
    @pytest.fixture
    def two_workspaces(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> tuple[SyntheticStore, Path, list[str], list[str]]:
        store = make_store(tmp_path, monkeypatch)
        other = tmp_path / "other_workspace"
        other.mkdir()
        in_a = [
            store.add_grave({"a.txt": b"one"}, command="rm a.txt").event_id,
            store.add_grave({"b.txt": b"two"}, command="rm b.txt").event_id,
        ]
        in_b = [
            store.add_grave({"c.txt": b"three"}, command="rm c.txt", workspace=other).event_id
        ]
        return store, other, in_a, in_b

    def test_workspace_option_returns_only_that_workspace(self, two_workspaces: Any) -> None:
        store, _other, in_a, in_b = two_workspaces
        with running_server(str(store.workspace)) as scoped:
            status, body = get_json(scoped, "/api/graves")
        assert status == 200
        assert {g["event_id"] for g in body["graves"]} == set(in_a)
        assert body["total"] == len(in_a)

    def test_workspace_option_with_trailing_slash_is_the_same_scope(
        self, two_workspaces: Any
    ) -> None:
        store, _other, in_a, _in_b = two_workspaces
        with running_server(str(store.workspace) + "/") as scoped:
            _status, body = get_json(scoped, "/api/graves")
        assert {g["event_id"] for g in body["graves"]} == set(in_a)

    def test_other_workspace_is_scoped_separately(self, two_workspaces: Any) -> None:
        _store, other, _in_a, in_b = two_workspaces
        with running_server(str(other)) as scoped:
            _status, body = get_json(scoped, "/api/graves")
        assert {g["event_id"] for g in body["graves"]} == set(in_b)

    def test_no_workspace_option_returns_every_workspace(self, two_workspaces: Any) -> None:
        _store, _other, in_a, in_b = two_workspaces
        with running_server(None) as unscoped:
            _status, body = get_json(unscoped, "/api/graves")
        assert {g["event_id"] for g in body["graves"]} == set(in_a) | set(in_b)
        assert body["total"] == len(in_a) + len(in_b)

    def test_workspace_without_manifests_is_empty(
        self, two_workspaces: Any, tmp_path: Path
    ) -> None:
        nowhere = tmp_path / "no_manifests_here"
        nowhere.mkdir()
        with running_server(str(nowhere)) as scoped:
            _status, body = get_json(scoped, "/api/graves")
        assert body["total"] == 0
        assert body["empty"] is True
        assert body["empty_text"] == view.EMPTY_LIST_TEXT


def _read_log(capsys: pytest.CaptureFixture[str], lines: int, store: list[str]) -> str:
    """Accumulate stderr until `lines` lines arrive (handler threads log late)."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        store.append(capsys.readouterr().err)
        text = "".join(store)
        if len(text.splitlines()) >= lines:
            return text
        time.sleep(0.02)
    return "".join(store)


class TestAccessLog:
    def test_access_log_omits_token_and_bodies(
        self, live: Live, capsys: pytest.CaptureFixture[str]
    ) -> None:
        capsys.readouterr()
        marker = "BODY_MARKER_SYNTHETIC_7731"
        event_id = manifest_mod.new_event_id()
        request(live, "GET", f"/api/graves?probe={live.token}")
        request(
            live,
            "POST",
            f"/api/graves/{event_id}/raise",
            headers={
                "Origin": f"http://127.0.0.1:{live.port}",
                "Content-Type": "application/json",
                "X-Reliquary-Session-Token": live.token,
            },
            body=json.dumps({"paths": [marker], "note": marker}).encode(),
        )
        request(live, "POST", "/api/graves", body=marker.encode())
        chunks: list[str] = []
        log = _read_log(capsys, 3, chunks)

        # The log is not vacuous: request lines and statuses are present.
        assert "GET /api/graves?probe=" in log
        assert f"POST /api/graves/{event_id}/raise" in log
        assert '" 200 ' in log
        assert live.token not in log
        assert marker not in log
        assert "[redacted]" in log


# ---------------------------------------------------------------------------
# Task 5.5: Property 1
# ---------------------------------------------------------------------------

_HOST_CHARS = string.ascii_letters + string.digits + string.punctuation + " "
_PORT_TOKEN = "@@PORT@@"

# Host header candidates. Templates containing @@PORT@@ become near misses of
# the real port at test time. `None` means no Host header at all.
_host_candidates = st.one_of(
    st.none(),
    st.just(""),
    st.text(alphabet=_HOST_CHARS, max_size=40).filter(lambda v: v == v.strip()),
    st.sampled_from(
        [
            "127.0.0.1",
            "localhost",
            "127.0.0.1:@@PORT@@.evil.test",
            "localhost:@@PORT@@.evil.test",
            "evil.test:@@PORT@@",
            "LOCALHOST:@@PORT@@",
            "0.0.0.0:@@PORT@@",
            "[::1]:@@PORT@@",
            "127.0.0.1:@@PORT@@:@@PORT@@",
            "127.0.0.1:0@@PORT@@",
            "127.0.0.2:@@PORT@@",
            "127.0.0.1:1",
            "127.0.0.1:65535",
        ]
    ),
)

_gate_methods = st.sampled_from(["GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS", "PATCH"])


# Feature: crypt-dashboard, Property 1: Host header gates every request
@PBT
@given(
    host=_host_candidates,
    method=_gate_methods,
    path=st.sampled_from(ALL_PATHS),
)
def test_property_1_host_header_gates_every_request(
    live: Live, host: str | None, method: str, path: str
) -> None:
    """**Validates: Requirements 2.1**"""
    if host is not None:
        host = host.replace(_PORT_TOKEN, str(live.port))
        if host in (live.host, f"localhost:{live.port}"):
            return  # an Allowed_Host is not a counterexample input
    with spy_store_access() as spy:
        status, headers, data = request(live, method, path, host=host)
    assert status == 403
    assert spy.calls == []
    if method != "HEAD":
        assert json.loads(data) == {"error": "host not allowed"}
    assert live.token.encode() not in data
    assert "access-control-allow-origin" not in headers


# ---------------------------------------------------------------------------
# Task 5.6: Property 2
# ---------------------------------------------------------------------------

_other_methods = st.one_of(
    st.sampled_from(
        ["PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE", "CONNECT", "get", "Post", "PROPFIND"]
    ),
    st.text(alphabet=string.ascii_letters, min_size=1, max_size=10).filter(
        lambda m: m not in ("GET", "POST")
    ),
)

# (path, method that the route does not implement among GET and POST)
_wrong_method_cases = [
    (path, "POST" if implemented == "GET" else "GET")
    for path, implemented in ROUTES_BY_METHOD
]


# Feature: crypt-dashboard, Property 2: Only GET and POST are ever accepted
@PBT
@given(method=_other_methods, path=st.sampled_from(ALL_PATHS))
def test_property_2_methods_outside_get_and_post_get_405(
    live: Live, method: str, path: str
) -> None:
    """**Validates: Requirements 2.2, 2.3**"""
    with spy_store_access() as spy:
        status, headers, data = request(live, method, path)
    assert status == 405
    assert headers.get("allow") == "GET, POST"
    assert spy.calls == []
    if method != "HEAD":
        assert json.loads(data) == {"error": "method not allowed"}


# Feature: crypt-dashboard, Property 2: Only GET and POST are ever accepted
@PBT
@given(case=st.sampled_from(_wrong_method_cases), suffix=st.sampled_from(["", "?limit=2"]))
def test_property_2_unimplemented_method_on_a_route_is_405_not_a_route_error(
    live: Live, case: tuple[str, str], suffix: str
) -> None:
    """**Validates: Requirements 2.2, 2.3**"""
    path, method = case
    with spy_store_access() as spy:
        status, _headers, data = request(live, method, path + suffix)
    assert status == 405
    assert spy.calls == []
    assert json.loads(data) == {"error": "method not allowed"}
