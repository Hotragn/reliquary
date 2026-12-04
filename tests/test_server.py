"""Tests for `reliquary.crypt.server`.

Layout: shared fixtures and helpers first, then one section per task. Later
sections are appended below the last one.

Everything is synthetic. The shared server listens on an ephemeral 127.0.0.1
port in a background thread and is started once per module, never once per
Hypothesis example. RELIQUARY_HOME always points at a tmp path.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import http.server
import json
import inspect
import os
import random
import re
import shutil
import signal
import socket
import string
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator
from unittest import mock
from urllib.parse import quote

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


# ---------------------------------------------------------------------------
# Task 5.7: Property 3 (hardening headers on every response)
# ---------------------------------------------------------------------------

_VALID_EVENT_ID = manifest_mod.new_event_id()

_P3_PATHS = ALL_PATHS + [
    "/api",
    "/api/",
    "/api/unknown/route",
    f"/api/graves/{_VALID_EVENT_ID}",
    f"/api/graves/{_VALID_EVENT_ID}/preview",
    f"/api/graves/{_VALID_EVENT_ID}/raise",
    "/api/graves/bad%20id",
    "/static/css/missing.css",
    "/static/../server.py",
    "/static/%2e%2e/auth.py",
    "/static/",
    "/favicon.ico",
]
_P3_METHODS = ["GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS", "PATCH"]
_UNSAFE_SOURCE_PARTS = ("*", "http:", "https:", "data:", "unsafe-", "ws:")


def _is_api_path(path: str) -> bool:
    bare = path.split("?", 1)[0].split("#", 1)[0]
    return bare == "/api" or bare.startswith("/api/")


def _csp_directives(csp: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for part in csp.split(";"):
        tokens = part.split()
        if tokens:
            out[tokens[0]] = tokens[1:]
    return out


def assert_hardened(path: str, headers: dict[str, str]) -> None:
    """The header contract of Requirements 2.4, 2.5 and 2.6 for one response."""
    assert headers.get("x-content-type-options") == "nosniff"
    csp = headers.get("content-security-policy")
    assert csp is not None
    directives = _csp_directives(csp)
    for name in ("script-src", "style-src", "img-src", "font-src"):
        assert directives.get(name) == ["'self'"], (name, csp)
    assert directives.get("frame-ancestors") == ["'none'"], csp
    assert "default-src" in directives
    for sources in directives.values():
        for source in sources:
            assert not any(part in source for part in _UNSAFE_SOURCE_PARTS), csp
    assert "access-control-allow-origin" not in headers
    if _is_api_path(path):
        assert headers.get("cache-control") == "no-store"


@contextlib.contextmanager
def injected_failure(active: bool) -> Iterator[None]:
    """Make every Store read and the root page render raise RuntimeError."""
    if not active:
        yield
        return
    boom = mock.Mock(side_effect=RuntimeError("synthetic failure text"))
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(manifest_mod, "read_all", boom))
        stack.enter_context(mock.patch.object(manifest_mod, "read", boom))
        stack.enter_context(
            mock.patch.object(server, "CONFIG_PLACEHOLDER_TAG", "@@absent_placeholder@@")
        )
        yield


def raw_exchange(live: Live, data: bytes) -> tuple[int, dict[str, str]]:
    """Send raw bytes, read until the server closes, return (status, headers)."""
    with socket.create_connection(("127.0.0.1", live.port), timeout=10) as sock:
        sock.sendall(data)
        chunks: list[bytes] = []
        while True:
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            chunks.append(chunk)
    head = b"".join(chunks).split(b"\r\n\r\n", 1)[0].decode("latin-1")
    lines = head.split("\r\n")
    status = int(lines[0].split()[1])
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    return status, headers


def _post_headers(
    live: Live, origin: str, token: str, content_type: str
) -> dict[str, str]:
    headers: dict[str, str] = {}
    if origin == "good":
        headers["Origin"] = f"http://127.0.0.1:{live.port}"
    elif origin == "evil":
        headers["Origin"] = "http://evil.test"
    if token == "good":
        headers["X-Reliquary-Session-Token"] = live.token
    elif token == "bad":
        headers["X-Reliquary-Session-Token"] = "0" * 64
    if content_type != "none":
        headers["Content-Type"] = content_type
    return headers


class TestHardeningHeaderExamples:
    """One example per status family, so the property is not the only witness."""

    def test_each_status_family_is_hardened(self, live: Live) -> None:
        good_post = _post_headers(live, "good", "good", "application/json")
        cases: list[tuple[int, str, str, dict[str, Any]]] = [
            (200, "GET", "/api/graves", {}),
            (200, "GET", "/", {}),
            (200, "GET", "/static/js/app.js", {}),
            (403, "GET", "/api/graves", {"host": "evil.test"}),
            (403, "GET", "/", {"host": "evil.test"}),
            (404, "GET", "/api/unknown/route", {}),
            (404, "GET", "/static/css/missing.css", {}),
            (404, "GET", f"/api/graves/{_VALID_EVENT_ID}", {}),
            (405, "PUT", "/api/graves", {}),
            (405, "POST", "/api/graves", {}),
            (405, "DELETE", "/", {}),
            (
                403,
                "POST",
                f"/api/graves/{_VALID_EVENT_ID}/raise",
                {"headers": _post_headers(live, "good", "none", "application/json")},
            ),
            (
                415,
                "POST",
                f"/api/graves/{_VALID_EVENT_ID}/raise",
                {"headers": _post_headers(live, "good", "good", "text/plain"), "body": b"x"},
            ),
            (
                400,
                "POST",
                f"/api/graves/{_VALID_EVENT_ID}/preview",
                {"headers": good_post, "body": b"not json"},
            ),
        ]
        for expected, method, path, kwargs in cases:
            status, headers, _data = request(live, method, path, **kwargs)
            assert status == expected, (method, path)
            assert_hardened(path, headers)

    def test_server_error_500_is_hardened_and_names_only_the_class(
        self, live: Live
    ) -> None:
        with injected_failure(True):
            for path in ("/api/graves", f"/api/graves/{_VALID_EVENT_ID}", "/"):
                status, headers, data = request(live, "GET", path)
                assert status == 500, path
                assert_hardened(path, headers)
                assert json.loads(data) == {"error": "RuntimeError"}
                assert b"synthetic failure text" not in data
            status, headers, _data = request(
                live,
                "POST",
                f"/api/graves/{_VALID_EVENT_ID}/raise",
                headers=_post_headers(live, "good", "good", "application/json"),
                body=b'{"paths": null}',
            )
            assert status == 500
            assert_hardened("/api/graves/x/raise", headers)

    def test_library_generated_errors_are_hardened(self, live: Live) -> None:
        # Only errors raised after the request version is known carry headers;
        # the standard library answers earlier parse failures HTTP/0.9 style,
        # with a bare body and no header section, so those are not testable here.
        too_many_headers = b"GET / HTTP/1.1\r\nHost: x\r\n" + b"A: b\r\n" * 150 + b"\r\n"
        for raw, expected in ((too_many_headers, 431),):
            status, headers = raw_exchange(live, raw)
            assert status == expected
            assert headers.get("x-content-type-options") == "nosniff"
            assert "frame-ancestors 'none'" in headers["content-security-policy"]
            assert "access-control-allow-origin" not in headers


# Feature: crypt-dashboard, Property 3: Hardening headers are present on every response
@PBT
@given(
    path=st.sampled_from(_P3_PATHS),
    method=st.sampled_from(_P3_METHODS),
    bad_host=st.booleans(),
    origin=st.sampled_from(["none", "good", "evil"]),
    token=st.sampled_from(["none", "good", "bad"]),
    content_type=st.sampled_from(["none", "application/json", "text/plain"]),
    send_body=st.sampled_from([None, b"{}", b'{"paths": null}', b"not json"]),
    fail=st.booleans(),
)
def test_property_3_hardening_headers_on_every_response(
    live: Live,
    path: str,
    method: str,
    bad_host: bool,
    origin: str,
    token: str,
    content_type: str,
    send_body: bytes | None,
    fail: bool,
) -> None:
    """**Validates: Requirements 2.4, 2.5, 2.6**"""
    headers = _post_headers(live, origin, token, content_type)
    with injected_failure(fail):
        status, resp_headers, data = request(
            live,
            method,
            path,
            host="evil.test" if bad_host else _DEFAULT_HOST,
            headers=headers,
            body=send_body if method in ("POST", "PUT", "PATCH", "DELETE") else None,
        )
    assert status in (200, 400, 403, 404, 405, 413, 415, 500)
    assert_hardened(path, resp_headers)
    if bad_host:
        assert status == 403
    # The root page is the one place the token legitimately appears.
    if not (path == "/" and status == 200):
        assert live.token.encode() not in data


# ---------------------------------------------------------------------------
# Shared fixture for Properties 4 and 5: a server over a synthetic static root
# ---------------------------------------------------------------------------

SECRET_BYTES = b"OUTSIDE_SECRET_SYNTHETIC_4412"
EVIL_BYTES = b"SIBLING_PREFIX_SECRET_SYNTHETIC_9021"

_STEMS = ["a", "b-c", "dotted.name", "MiXed"]
_MAPPED_EXTENSIONS = [".html", ".css", ".js", ".json", ".svg", ".png"]
_EXTENSION_CASES = _MAPPED_EXTENSIONS + [".HTML", ".Css", ".JS", ".Json", ".SVG", ".PNG"]
_UNMAPPED_EXTENSIONS = ["", ".txt", ".map", ".woff2", ".gz", ".js.txt", ".htmlx"]
_TYPED_FILES = [
    f"types/{stem}{ext}"
    for stem in _STEMS
    for ext in _EXTENSION_CASES + _UNMAPPED_EXTENSIONS
]

# Expected media type (before any parameters) per mapped extension.
_EXPECTED_MEDIA_TYPES: dict[str, set[str]] = {
    ".html": {"text/html"},
    ".css": {"text/css"},
    ".js": {"text/javascript", "application/javascript"},
    ".json": {"application/json"},
    ".svg": {"image/svg+xml"},
    ".png": {"image/png"},
}
_UNMAPPED_MEDIA_TYPE = "application/octet-stream"

_REAL_STATIC_FILES = sorted(
    p.relative_to(server.STATIC_ROOT).as_posix()
    for p in server.STATIC_ROOT.rglob("*")
    if p.is_file()
)


@dataclass
class StaticSite:
    live: Live
    root: Path
    base: Path
    secret_path: Path
    evil_path: Path


@pytest.fixture(scope="module")
def static_site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[StaticSite]:
    base = tmp_path_factory.mktemp("static_site")
    root = base / "static_root"
    (root / "sub").mkdir(parents=True)
    (root / "types").mkdir()
    (root / "inside.txt").write_bytes(b"inside one")
    (root / "sub" / "deep.txt").write_bytes(b"inside two")
    for rel in _TYPED_FILES:
        (root / rel).write_bytes(f"synthetic body for {rel}".encode())

    secret = base / "secret.txt"
    secret.write_bytes(SECRET_BYTES)
    evil_dir = base / "static_root_evil"
    evil_dir.mkdir()
    evil = evil_dir / "evil.txt"
    evil.write_bytes(EVIL_BYTES)
    # Symlinks that point out of the static root.
    (root / "link.txt").symlink_to(secret)
    (root / "linkdir").symlink_to(evil_dir, target_is_directory=True)
    (root / "sub" / "up.txt").symlink_to(Path("..") / ".." / "secret.txt")

    httpd = server.CryptServer(
        (server.BIND_ADDRESS, 0),
        server.CryptRequestHandler,
        session_token="f" * 64,
        workspace=None,
        static_root=root,
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    running = Live(httpd, thread, httpd.server_address[1], "f" * 64)
    try:
        yield StaticSite(running, root, base, secret, evil)
    finally:
        stop_server(running)


# ---------------------------------------------------------------------------
# Task 5.8: Property 4 (static serving cannot escape static/)
# ---------------------------------------------------------------------------

_SECRET_TOKEN = "@@SECRET_ABS@@"
_EVIL_TOKEN = "@@EVIL_ABS@@"

_P4_SEGMENTS = st.one_of(
    st.sampled_from(
        [
            ".",
            "..",
            "%2e%2e",
            "%2E%2E",
            "%2e",
            ".%2e",
            "%2e.",
            "...",
            "inside.txt",
            "sub",
            "deep.txt",
            "up.txt",
            "link.txt",
            "linkdir",
            "evil.txt",
            "secret.txt",
            "static_root_evil",
            "types",
            "",
            "%5c..%5csecret.txt",
            "..%5csecret.txt",
            "%00",
            "inside.txt%00.png",
            "%252e%252e",
            "..%2fsecret.txt",
            "%2e%2e%2fsecret.txt",
            "%2e%2e%2fstatic_root_evil%2fevil.txt",
            "%c0%ae%c0%ae",
            _SECRET_TOKEN,
            _EVIL_TOKEN,
            "etc%2fpasswd",
        ]
    ),
    st.text(alphabet=string.ascii_letters + string.digits + "._-", min_size=1, max_size=8),
)
_P4_TAILS = st.lists(
    st.tuples(st.sampled_from(["/", "%2f", "%2F", "//"]), _P4_SEGMENTS),
    min_size=1,
    max_size=6,
).map(lambda parts: "".join(sep + seg for sep, seg in parts))

_P4_FIXED_TAILS = [
    "/etc/passwd",
    "//etc/passwd",
    "%2fetc%2fpasswd",
    "../secret.txt",
    "%2e%2e/secret.txt",
    "..%2fsecret.txt",
    "sub/../../secret.txt",
    "link.txt",
    "linkdir/evil.txt",
    "sub/up.txt",
    "../static_root_evil/evil.txt",
    "",
]


def _expected_static_body(root: Path, tail: str) -> bytes | None:
    """Independent oracle: the bytes the server may serve for this tail, or None."""
    from urllib.parse import unquote

    decoded = unquote(tail, errors="replace")
    if not decoded or "\x00" in decoded or ".." in decoded.split("/"):
        return None
    real_root = os.path.realpath(root)
    target = os.path.realpath(os.path.join(real_root, decoded))
    if os.path.commonpath([real_root, target]) != real_root:
        return None
    if not os.path.isfile(target):
        return None
    return Path(target).read_bytes()


def _check_static_tail(site: StaticSite, tail: str) -> None:
    tail = tail.replace(_SECRET_TOKEN, str(site.secret_path)).replace(
        _EVIL_TOKEN, str(site.evil_path)
    )
    status, headers, data = request(site.live, "GET", "/static/" + tail)
    assert SECRET_BYTES not in data
    assert EVIL_BYTES not in data
    expected = _expected_static_body(site.root, tail)
    if expected is None:
        assert status == 404, tail
    else:
        assert status == 200, tail
        assert data == expected
    assert_hardened("/static/" + tail, headers)


class TestStaticContainmentExamples:
    @pytest.mark.parametrize("tail", _P4_FIXED_TAILS)
    def test_known_escape_inputs_are_404(self, static_site: StaticSite, tail: str) -> None:
        status, _headers, data = request(static_site.live, "GET", "/static/" + tail)
        assert status == 404
        assert SECRET_BYTES not in data and EVIL_BYTES not in data

    def test_absolute_path_input_is_404(self, static_site: StaticSite) -> None:
        for absolute in (str(static_site.secret_path), str(static_site.evil_path)):
            for sep in ("/", "%2f"):
                status, _h, data = request(
                    static_site.live, "GET", "/static/" + sep + absolute.lstrip("/")
                )
                assert status == 404
                assert SECRET_BYTES not in data and EVIL_BYTES not in data

    def test_files_inside_the_root_are_served(self, static_site: StaticSite) -> None:
        assert request(static_site.live, "GET", "/static/inside.txt")[2] == b"inside one"
        assert request(static_site.live, "GET", "/static/sub/deep.txt")[2] == b"inside two"


# Feature: crypt-dashboard, Property 4: Static file serving cannot escape static/
@PBT
@given(tail=_P4_TAILS)
def test_property_4_static_paths_cannot_escape_the_static_root(
    static_site: StaticSite, tail: str
) -> None:
    """**Validates: Requirements 3.5**"""
    _check_static_tail(static_site, tail)


# Feature: crypt-dashboard, Property 4: Static file serving cannot escape static/
@PBT
@given(
    absolute=st.sampled_from(["secret", "evil", "etc"]),
    sep=st.sampled_from(["/", "%2f", "//", ""]),
    encode=st.booleans(),
)
def test_property_4_absolute_path_inputs_are_never_served(
    static_site: StaticSite, absolute: str, sep: str, encode: bool
) -> None:
    """**Validates: Requirements 3.5**"""
    from urllib.parse import quote

    target = {
        "secret": str(static_site.secret_path),
        "evil": str(static_site.evil_path),
        "etc": "/etc/passwd",
    }[absolute]
    text = quote(target, safe="") if encode else target
    # With the encoded form the leading slash is %2F, so `sep` may be empty.
    tail = sep + text if not encode else sep + text
    status, _headers, data = request(static_site.live, "GET", "/static/" + tail)
    assert status == 404
    assert SECRET_BYTES not in data and EVIL_BYTES not in data


# ---------------------------------------------------------------------------
# Task 5.9: Property 5 (Content-Type follows the file extension)
# ---------------------------------------------------------------------------

_P5_CASES = [("site", rel) for rel in _TYPED_FILES] + [
    ("real", rel) for rel in _REAL_STATIC_FILES
]


# Feature: crypt-dashboard, Property 5: Content-Type matches the file extension
@PBT
@given(case=st.sampled_from(_P5_CASES))
def test_property_5_content_type_matches_the_file_extension(
    live: Live, static_site: StaticSite, case: tuple[str, str]
) -> None:
    """**Validates: Requirements 3.6**"""
    which, rel = case
    target = static_site.live if which == "site" else live
    status, headers, data = request(target, "GET", "/static/" + rel)
    assert status == 200, rel
    content_type = headers["content-type"]
    media_type = content_type.split(";", 1)[0].strip().lower()
    suffix = os.path.splitext(rel)[1].lower()
    if suffix in _EXPECTED_MEDIA_TYPES:
        assert media_type in _EXPECTED_MEDIA_TYPES[suffix], (rel, content_type)
        if media_type.startswith("text/"):
            assert "charset=utf-8" in content_type.lower()
    else:
        assert media_type == _UNMAPPED_MEDIA_TYPE, (rel, content_type)
    assert_hardened("/static/" + rel, headers)


class TestContentTypeExamples:
    def test_every_mapped_extension_has_its_type(self, static_site: StaticSite) -> None:
        for ext, media_types in _EXPECTED_MEDIA_TYPES.items():
            _s, headers, _d = request(static_site.live, "GET", f"/static/types/a{ext}")
            assert headers["content-type"].split(";")[0] in media_types

    def test_real_assets_are_present_for_the_property(self) -> None:
        assert any(rel.endswith(".html") for rel in _REAL_STATIC_FILES)
        assert any(rel.endswith(".css") for rel in _REAL_STATIC_FILES)
        assert any(rel.endswith(".js") for rel in _REAL_STATIC_FILES)


# ---------------------------------------------------------------------------
# Task 5.10: Property 6 (port selection is honored)
# ---------------------------------------------------------------------------


def _close_all(servers: list[Any]) -> None:
    for httpd in servers:
        with contextlib.suppress(Exception):
            httpd.server_close()


# Feature: crypt-dashboard, Property 6: Port selection is honored
@PBT
@given(count=st.integers(min_value=1, max_value=4), pick=st.integers(min_value=0, max_value=3))
def test_property_6_port_selection_is_honored(count: int, pick: int) -> None:
    """**Validates: Requirements 1.4, 1.5**

    Port 0 yields distinct unused ports on 127.0.0.1 only. An explicit port is
    bound exactly, and an explicit port that is in use is refused.
    """
    servers: list[Any] = []
    try:
        for _ in range(count):
            httpd, _token = server.make_server(0, None)
            servers.append(httpd)
        ports = [s.server_address[1] for s in servers]
        assert all(p > 0 for p in ports)
        assert len(set(ports)) == count
        for s in servers:
            assert s.server_address[0] == "127.0.0.1"
            assert s.socket.getsockname()[0] == "127.0.0.1"
            assert s.crypt_port == s.server_address[1]

        # An explicit port that is free binds exactly that port.
        released = servers.pop(pick % count)
        port = released.server_address[1]
        released.server_close()
        explicit, _token = server.make_server(port, None)
        servers.append(explicit)
        assert explicit.server_address == ("127.0.0.1", port)
        assert explicit.socket.getsockname() == ("127.0.0.1", port)
        assert explicit.crypt_port == port

        # An explicit port that is taken is refused, not silently replaced.
        with pytest.raises(OSError):
            server.make_server(port, None)
    finally:
        _close_all(servers)


class TestPortSelectionExamples:
    def test_explicit_port_serves_on_that_port(self) -> None:
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        httpd, token = server.make_server(port, None)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        live_on_port = Live(httpd, thread, port, token)
        try:
            assert httpd.server_address[1] == port
            status, _headers, data = request(live_on_port, "GET", "/")
            assert status == 200
            assert token.encode() in data
        finally:
            stop_server(live_on_port)

    def test_default_port_constant_is_8765(self) -> None:
        assert server.DEFAULT_PORT == 8765


# ---------------------------------------------------------------------------
# Shared fixture for Properties 9 and 10: a Store with several known graves
# ---------------------------------------------------------------------------


@dataclass
class LookupStore:
    home: Path
    workspace: Path
    event_ids: list[str]
    commands: dict[str, str]
    # Event_Ids whose captured targets exist in the workspace (preview refuses).
    existing_target_ids: list[str]


@pytest.fixture(scope="module")
def lookup_store(tmp_path_factory: pytest.TempPathFactory) -> LookupStore:
    """Several graves in their own Store. RELIQUARY_HOME is not left set.

    Tests select this Store with `use_home`, so it never conflicts with the
    module-wide `module_store` that other tests rely on.
    """
    from crypt_helpers import scratch_store
    from reliquary.manifest import ReasonCode

    with scratch_store(tmp_path_factory.mktemp("lookup_store")) as syn:
        graves = [
            syn.add_grave(
                {"keep/a.txt": b"synthetic one"}, command="rm keep/a.txt", materialize=True
            ),
            syn.add_grave({"gone/b.txt": b"synthetic two"}, command="rm gone/b.txt"),
            syn.add_grave(
                {"m/c.txt": b"synthetic three", "m/d.bin": b"\x00\x01\x02"},
                skipped={"big.bin": ReasonCode.TOO_LARGE},
                command="git clean -fdx",
            ),
            syn.add_grave({"x/y.txt": b"synthetic four"}, missing_blobs={"x/y.txt"}),
            syn.add_grave({}, command="rm nothing"),
        ]
        return LookupStore(
            home=syn.home,
            workspace=syn.workspace,
            event_ids=[g.event_id for g in graves],
            commands={g.event_id: g.command for g in graves},
            existing_target_ids=[graves[0].event_id],
        )


@contextlib.contextmanager
def use_home(home: Path) -> Iterator[None]:
    """Point RELIQUARY_HOME at `home` for the block, then restore the old value."""
    with mock.patch.dict(os.environ, {store_mod.ENV_HOME: str(home)}):
        yield


# ---------------------------------------------------------------------------
# Task 5.11: Property 9 (lookup is faithful, unknown ids are named)
# ---------------------------------------------------------------------------

_MAX_ECHO = server.MAX_ECHOED_ID_CHARS
_ID_ALPHABET = string.ascii_letters + string.digits + "._-"

_odd_ids = st.sampled_from(
    [
        "..",
        ".",
        "../../etc/passwd",
        "a/b",
        "a\\b",
        "%",
        "%2e%2e",
        "<script>alert(1)</script>",
        'quote"and\'apostrophe',
        "line\nbreak",
        "nul\x00byte",
        "x" * 500,
        "\u00e9\u4e2d\u6587",
        "..%2f..%2fsecret",
    ]
)


def _unknown_id_strategy(known: list[str]) -> st.SearchStrategy[str]:
    skip = set(known)
    arbitrary = st.text(min_size=1, max_size=300)
    id_shaped = st.text(alphabet=_ID_ALPHABET, min_size=1, max_size=300)
    fresh = st.builds(lambda _n: manifest_mod.new_event_id(), st.integers(0, 1000))
    return st.one_of(arbitrary, id_shaped, _odd_ids, fresh).filter(lambda v: v not in skip)


def _engine_calls(spy: StoreSpy) -> list[str]:
    return [c for c in spy.calls if c.endswith((".preview", ".restore"))]


def _post_headers_for(live: Live) -> dict[str, str]:
    from crypt_helpers import valid_headers

    headers = valid_headers(live.port, live.token)
    headers.pop("Host")  # `request` sets Host itself
    return headers


# Feature: crypt-dashboard, Property 9: Grave lookup is faithful and unknown ids are reported by name
@PBT
@given(data=st.data())
def test_property_9_known_ids_return_that_graves_detail(
    live: Live, lookup_store: LookupStore, data: st.DataObject
) -> None:
    """**Validates: Requirements 6.7, 13.3**"""
    event_id = data.draw(st.sampled_from(lookup_store.event_ids))
    with use_home(lookup_store.home):
        status, body = get_json(live, f"/api/graves/{quote(event_id, safe='')}")
        expected = view.to_grave_detail(
            manifest_mod.read(event_id), restore_mod.preview(event_id, None, False)
        )
    assert status == 200
    assert body["event_id"] == event_id
    assert body["command"] == lookup_store.commands[event_id]
    assert body == json.loads(json.dumps(expected))


# Feature: crypt-dashboard, Property 9: Grave lookup is faithful and unknown ids are reported by name
@PBT
@given(data=st.data())
def test_property_9_unknown_or_malformed_get_ids_are_404_naming_the_id(
    live: Live, lookup_store: LookupStore, data: st.DataObject
) -> None:
    """**Validates: Requirements 6.8, 13.3**"""
    event_id = data.draw(_unknown_id_strategy(lookup_store.event_ids))
    with use_home(lookup_store.home), spy_store_access() as spy:
        status, body = get_json(live, f"/api/graves/{quote(event_id, safe='')}")
    assert status == 404
    assert body["error"] == "grave not found"
    assert body["event_id"] == event_id[:_MAX_ECHO]
    assert len(body["event_id"]) <= _MAX_ECHO
    assert _engine_calls(spy) == []


# Feature: crypt-dashboard, Property 9: Grave lookup is faithful and unknown ids are reported by name
@PBT
@given(data=st.data(), route=st.sampled_from(["preview", "raise"]))
def test_property_9_unknown_or_malformed_post_ids_are_404_without_engine_call(
    live: Live, lookup_store: LookupStore, data: st.DataObject, route: str
) -> None:
    """**Validates: Requirements 6.8, 13.3**"""
    event_id = data.draw(_unknown_id_strategy(lookup_store.event_ids))
    path = f"/api/graves/{quote(event_id, safe='')}/{route}"
    with use_home(lookup_store.home), spy_store_access() as spy:
        status, _headers, raw = request(
            live,
            "POST",
            path,
            headers=_post_headers_for(live),
            body=json.dumps({"paths": None, "overwrite": False}).encode(),
        )
    body = json.loads(raw)
    assert status == 404
    assert body["error"] == "grave not found"
    assert body["event_id"] == event_id[:_MAX_ECHO]
    assert _engine_calls(spy) == []


class TestGraveLookupExamples:
    def test_over_long_id_is_capped_in_the_response(
        self, live: Live, lookup_store: LookupStore
    ) -> None:
        long_id = "z" * 1000
        with use_home(lookup_store.home):
            status, body = get_json(live, f"/api/graves/{long_id}")
        assert status == 404
        assert body["event_id"] == "z" * _MAX_ECHO

    def test_valid_format_unknown_id_is_not_found_not_malformed(
        self, live: Live, lookup_store: LookupStore
    ) -> None:
        fresh = manifest_mod.new_event_id()
        with use_home(lookup_store.home):
            status, body = get_json(live, f"/api/graves/{fresh}")
        assert status == 404
        assert body == {"error": "grave not found", "event_id": fresh}


# ---------------------------------------------------------------------------
# Task 5.12: Property 10 (recoverability is always previewed without overwrite)
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def spy_preview_arguments() -> Iterator[list[dict[str, Any]]]:
    """Record the bound arguments of every restore.preview and restore.restore call."""
    import inspect

    calls: list[dict[str, Any]] = []

    def wrap(name: str) -> Any:
        real = getattr(restore_mod, name)
        signature = inspect.signature(real)

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            calls.append({"fn": name, **bound.arguments})
            return real(*args, **kwargs)

        return mock.patch.object(restore_mod, name, wrapper)

    with contextlib.ExitStack() as stack:
        stack.enter_context(wrap("preview"))
        stack.enter_context(wrap("restore"))
        yield calls


_P10_QUERIES = st.one_of(
    st.just(""),
    st.sampled_from(
        [
            "?overwrite=true",
            "?overwrite=1",
            "?overwrite=true&paths=keep%2Fa.txt",
            "?limit=3&status=PARTIAL",
            "?overwrite",
            "?overwrite=false",
        ]
    ),
    st.text(alphabet=string.ascii_letters + "=&", max_size=20).map(lambda q: "?" + q),
)


# Feature: crypt-dashboard, Property 10: Recoverability is always previewed without overwrite
@PBT
@given(data=st.data(), query=_P10_QUERIES)
def test_property_10_detail_requests_preview_with_overwrite_false(
    live: Live, lookup_store: LookupStore, data: st.DataObject, query: str
) -> None:
    """**Validates: Requirements 7.1**"""
    event_id = data.draw(st.sampled_from(lookup_store.event_ids))
    with use_home(lookup_store.home):
        before = _store_bytes(lookup_store.home)
        with spy_preview_arguments() as calls:
            status, body = get_json(live, f"/api/graves/{event_id}{query}")
        after = _store_bytes(lookup_store.home)
    assert status == 200
    assert body["recoverability_checked"] is True
    # Exactly one engine call, a preview for this grave, never overwriting.
    assert [c["fn"] for c in calls] == ["preview"]
    assert calls[0]["event_id"] == event_id
    assert calls[0]["overwrite"] is False
    assert calls[0]["paths"] is None
    # A detail request writes nothing to the Store.
    assert before == after


def _store_bytes(home: Path) -> dict[str, bytes]:
    from crypt_helpers import store_snapshot

    return store_snapshot(home)


# Feature: crypt-dashboard, Property 10: Recoverability is always previewed without overwrite
@PBT
@given(event_id=_unknown_id_strategy([]))
def test_property_10_unknown_detail_requests_make_no_overwrite_call(
    live: Live, lookup_store: LookupStore, event_id: str
) -> None:
    """**Validates: Requirements 7.1**"""
    with use_home(lookup_store.home), spy_preview_arguments() as calls:
        status, _body = get_json(live, f"/api/graves/{quote(event_id, safe='')}")
    assert status == 404
    assert all(c["overwrite"] is False for c in calls)
    assert [c for c in calls if c["fn"] == "restore"] == []


class TestRecoverabilityPreviewExamples:
    def test_existing_target_is_reported_as_not_raisable_and_stays_untouched(
        self, live: Live, lookup_store: LookupStore
    ) -> None:
        event_id = lookup_store.existing_target_ids[0]
        target = lookup_store.workspace / "keep" / "a.txt"
        original = target.read_bytes()
        with use_home(lookup_store.home):
            status, body = get_json(live, f"/api/graves/{event_id}")
        assert status == 200
        assert body["can_be_raised_count"] == 0
        assert target.read_bytes() == original

    def test_missing_target_can_be_raised(self, live: Live, lookup_store: LookupStore) -> None:
        event_id = lookup_store.event_ids[1]
        with use_home(lookup_store.home):
            status, body = get_json(live, f"/api/graves/{event_id}")
        assert status == 200
        assert body["can_be_raised_count"] == 1


# ---------------------------------------------------------------------------
# Shared fixture for Properties 17 and 27: a Store whose graves can be raised
# ---------------------------------------------------------------------------


@dataclass
class RaiseStore:
    home: Path
    workspace: Path
    event_ids: list[str]
    captured_paths: list[str]


@pytest.fixture(scope="module")
def raise_store(tmp_path_factory: pytest.TempPathFactory) -> RaiseStore:
    """Graves whose targets are absent from a tmp workspace, so a raise may write there.

    Only this fixture's tmp workspace can ever be written. RELIQUARY_HOME is
    selected per call with `use_home`.
    """
    from crypt_helpers import scratch_store

    with scratch_store(tmp_path_factory.mktemp("raise_store")) as syn:
        graves = [
            syn.add_grave({"r/a.txt": b"synthetic raise one"}, command="rm r/a.txt"),
            syn.add_grave(
                {"r/b.txt": b"synthetic raise two", "r/c.bin": b"\x00\x01"},
                command="rm -r r",
            ),
            syn.add_grave({"r/gone.txt": b"synthetic three"}, missing_blobs={"r/gone.txt"}),
        ]
        return RaiseStore(
            home=syn.home,
            workspace=syn.workspace,
            event_ids=[g.event_id for g in graves],
            captured_paths=["r/a.txt", "r/b.txt", "r/c.bin", "r/gone.txt"],
        )


def _json_post_headers(live: Live) -> dict[str, str]:
    from crypt_helpers import valid_headers

    headers = valid_headers(live.port, live.token)
    headers.pop("Host")  # `request` sets Host itself
    return headers


# ---------------------------------------------------------------------------
# Task 5.13: Property 17 (Raise always forces Overwrite_Flag false)
# ---------------------------------------------------------------------------


@st.composite
def _p17_bodies(draw: Any, captured_paths: list[str]) -> dict:
    from crypt_helpers import OVERWRITE_KEY, PATHS_KEY, overwrite_values, path_lists

    # `paths` is a required body field (null means every captured file), so it
    # is always present. Only `overwrite` may be absent.
    body: dict[str, Any] = {PATHS_KEY: None}
    choice = draw(st.sampled_from(["null", "captured", "mixed"]))
    if choice == "null":
        body[PATHS_KEY] = None
    elif choice == "captured":
        body[PATHS_KEY] = draw(st.lists(st.sampled_from(captured_paths), max_size=4))
    elif choice == "mixed":
        body[PATHS_KEY] = draw(path_lists(allow_non_string=False))
    if draw(st.booleans()):
        body[OVERWRITE_KEY] = draw(overwrite_values)
    return body


# Feature: crypt-dashboard, Property 17: Raise always forces Overwrite_Flag false
@PBT
@given(data=st.data(), route=st.sampled_from(["preview", "raise"]))
def test_property_17_raise_always_forces_overwrite_false(
    live: Live, raise_store: RaiseStore, data: st.DataObject, route: str
) -> None:
    """**Validates: Requirements 10.1, 10.2, 10.3**"""
    from crypt_helpers import OVERWRITE_KEY, PATHS_KEY, encode_body, overwrite_is_false_or_absent

    event_id = data.draw(st.sampled_from(raise_store.event_ids))
    body = data.draw(_p17_bodies(raise_store.captured_paths))
    with use_home(raise_store.home), spy_preview_arguments() as calls:
        status, _headers, raw = request(
            live,
            "POST",
            f"/api/graves/{event_id}/{route}",
            headers=_json_post_headers(live),
            body=encode_body(body),
        )
    if overwrite_is_false_or_absent(body):
        assert status == 200
        # The raise route makes exactly one restore call. The preview route makes
        # the authoritative preview call and one extra call that only reads the
        # comparison with the last commit. Nothing ever overwrites.
        if route == "raise":
            assert [c["fn"] for c in calls] == ["restore"]
        else:
            assert [c["fn"] for c in calls] == ["preview", "preview"]
            assert [c["replace_committed"] for c in calls] == [False, True]
        for call in calls:
            assert call["event_id"] == event_id
            assert call["paths"] == body.get(PATHS_KEY)
            assert call["overwrite"] is False
        assert calls[0]["replace_committed"] is False
    else:
        assert OVERWRITE_KEY in body and body[OVERWRITE_KEY] is not False
        assert status == 400
        assert calls == []
        assert "error" in json.loads(raw)


class TestForcedOverwriteExamples:
    def test_overwrite_true_is_a_400_with_no_engine_call(
        self, live: Live, raise_store: RaiseStore
    ) -> None:
        for route in ("preview", "raise"):
            with use_home(raise_store.home), spy_preview_arguments() as calls:
                status, _h, _raw = request(
                    live,
                    "POST",
                    f"/api/graves/{raise_store.event_ids[0]}/{route}",
                    headers=_json_post_headers(live),
                    body=b'{"paths": null, "overwrite": true}',
                )
            assert status == 400
            assert calls == []

    def test_overwrite_false_is_accepted_and_passed_as_false(
        self, live: Live, raise_store: RaiseStore
    ) -> None:
        with use_home(raise_store.home), spy_preview_arguments() as calls:
            status, _h, _raw = request(
                live,
                "POST",
                f"/api/graves/{raise_store.event_ids[0]}/preview",
                headers=_json_post_headers(live),
                body=b'{"paths": null, "overwrite": false}',
            )
        assert status == 200
        assert [(c["fn"], c["overwrite"], c["replace_committed"]) for c in calls] == [
            ("preview", False, False),
            ("preview", False, True),
        ]


# ---------------------------------------------------------------------------
# Task 5.14: Property 27 (non-string paths are rejected before any engine call)
# ---------------------------------------------------------------------------


@st.composite
def _p27_bodies(draw: Any) -> dict:
    from crypt_helpers import OVERWRITE_KEY, PATHS_KEY, non_string_values, overwrite_values
    from strategies import relative_paths

    before = draw(st.lists(relative_paths, max_size=2))
    bad = draw(non_string_values)
    after = draw(st.lists(st.one_of(relative_paths, non_string_values), max_size=2))
    body: dict[str, Any] = {PATHS_KEY: before + [bad] + after}
    if draw(st.booleans()):
        body[OVERWRITE_KEY] = draw(overwrite_values)
    return body


# Feature: crypt-dashboard, Property 27: Non-string paths are rejected before any engine call
@PBT
@given(
    data=st.data(),
    route=st.sampled_from(["preview", "raise"]),
    body=_p27_bodies(),
)
def test_property_27_non_string_paths_are_rejected_before_any_engine_call(
    live: Live, raise_store: RaiseStore, data: st.DataObject, route: str, body: dict
) -> None:
    """**Validates: Requirements 13.4**"""
    from crypt_helpers import encode_body, has_non_string_path

    assert has_non_string_path(body)
    event_id = data.draw(st.sampled_from(raise_store.event_ids))
    with use_home(raise_store.home), spy_store_access() as spy:
        before = _store_bytes(raise_store.home)
        status, _headers, raw = request(
            live,
            "POST",
            f"/api/graves/{event_id}/{route}",
            headers=_json_post_headers(live),
            body=encode_body(body),
        )
        after = _store_bytes(raise_store.home)
    assert status == 400
    assert "error" in json.loads(raw)
    assert _engine_calls(spy) == []
    assert before == after


class TestNonStringPathExamples:
    def test_null_entry_is_a_400(self, live: Live, raise_store: RaiseStore) -> None:
        with use_home(raise_store.home), spy_store_access() as spy:
            status, _h, _raw = request(
                live,
                "POST",
                f"/api/graves/{raise_store.event_ids[0]}/raise",
                headers=_json_post_headers(live),
                body=b'{"paths": ["r/a.txt", null]}',
            )
        assert status == 400
        assert _engine_calls(spy) == []


# ---------------------------------------------------------------------------
# Task 5.15: Property 19 (no crypt request sequence ever shrinks the Store)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def scratch_base(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("store_never_shrinks")


_P19_STATIC_PATHS = [
    "/static/js/app.js",
    "/static/css/theme.css",
    "/static/../index.html",
    "/static/%2e%2e/%2e%2e/etc/passwd",
    "/static/nope.js",
]
_P19_ROUTE_PATHS = ["/", "/nope", "/api", "/api/graves/", "/api/graves/%2e%2e"]
_P19_ODD_METHODS = ["PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE", "PROPFIND"]


def _p19_ops(live: Live) -> st.SearchStrategy[tuple]:
    from crypt_helpers import encode_body, header_cases, raw_post_bodies, request_bodies

    index = st.integers(min_value=0, max_value=3)  # 3 means an unknown Event_Id
    routes = st.sampled_from(["preview", "raise"])
    return st.one_of(
        st.tuples(
            st.just("list"),
            st.sampled_from(["", "?limit=1", "?limit=500", "?status=PARTIAL", "?limit=x"]),
        ),
        st.tuples(st.just("detail"), index),
        st.tuples(
            st.just("post_valid"),
            routes,
            index,
            st.one_of(
                request_bodies(allow_non_string_paths=False).map(encode_body),
                raw_post_bodies,
            ),
        ),
        st.tuples(
            st.just("post_bad_auth"),
            routes,
            index,
            header_cases(live.port, live.token),
            raw_post_bodies,
        ),
        st.tuples(
            st.just("other"),
            st.sampled_from(["GET", "POST"] + _P19_ODD_METHODS),
            st.sampled_from(_P19_STATIC_PATHS + _P19_ROUTE_PATHS),
        ),
    )


def _p19_run_op(live: Live, ids: list[str], op: tuple) -> None:
    def event_id(i: int) -> str:
        return ids[i] if i < len(ids) else manifest_mod.new_event_id()

    kind = op[0]
    if kind == "list":
        request(live, "GET", "/api/graves" + op[1])
    elif kind == "detail":
        request(live, "GET", f"/api/graves/{event_id(op[1])}")
    elif kind == "post_valid":
        _k, route, i, body = op
        request(
            live,
            "POST",
            f"/api/graves/{event_id(i)}/{route}",
            headers=_json_post_headers(live),
            body=body,
        )
    elif kind == "post_bad_auth":
        _k, route, i, case, body = op
        headers = dict(case.headers)
        host = headers.pop("Host", None)
        request(
            live,
            "POST",
            f"/api/graves/{event_id(i)}/{route}",
            host=host,
            headers=headers,
            body=body,
        )
    else:
        _k, method, path = op
        request(live, method, path, body=b"{}" if method in ("POST", "PUT", "PATCH") else None)


def _assert_store_never_shrank(before: dict[str, bytes], after: dict[str, bytes]) -> None:
    assert set(before) <= set(after), "a Store file was removed"
    # Nothing but existing Manifests may change, and no new file may appear.
    assert set(after) == set(before)
    for rel, old in before.items():
        new = after[rel]
        if new == old:
            continue
        # Only a Manifest may change, and only by appended restore_records.
        assert rel.startswith(store_mod.MANIFESTS_DIRNAME + os.sep), "a non-Manifest changed"
        old_doc, new_doc = json.loads(old), json.loads(new)
        old_records = old_doc.pop("restore_records")
        new_records = new_doc.pop("restore_records")
        assert old_doc == new_doc
        assert len(new_records) > len(old_records)
        assert new_records[: len(old_records)] == old_records


# Feature: crypt-dashboard, Property 19: No crypt request sequence ever shrinks the Store
@PBT
@given(data=st.data())
def test_property_19_no_request_sequence_shrinks_the_store(
    live: Live, scratch_base: Path, data: st.DataObject
) -> None:
    """**Validates: Requirements 10.6**"""
    from crypt_helpers import scratch_store, store_snapshot
    from reliquary.manifest import ReasonCode

    ops = data.draw(st.lists(_p19_ops(live), min_size=1, max_size=8))
    with scratch_store(scratch_base) as syn:
        graves = [
            syn.add_grave({"p/a.txt": b"synthetic a"}, command="rm p/a.txt"),
            syn.add_grave(
                {"p/b.txt": b"synthetic b", "p/c.txt": b""},
                skipped={"big.bin": ReasonCode.TOO_LARGE},
                command="git clean -fdx",
            ),
            syn.add_grave({"p/d.txt": b"synthetic d"}, missing_blobs={"p/d.txt"}),
        ]
        syn.write_corrupt_manifest(manifest_mod.new_event_id(), "{not json")
        ids = [g.event_id for g in graves]
        before = store_snapshot(syn.home)
        for op in ops:
            _p19_run_op(live, ids, op)
        after = store_snapshot(syn.home)
        # Any file a raise wrote went into the tmp workspace and nowhere else.
        for written in syn.workspace.rglob("*"):
            assert written.resolve().is_relative_to(syn.workspace.resolve())
    _assert_store_never_shrank(before, after)


class TestStoreNeverShrinksExamples:
    def test_successful_raise_only_appends_a_restore_record(
        self, live: Live, scratch_base: Path
    ) -> None:
        from crypt_helpers import scratch_store, store_snapshot

        with scratch_store(scratch_base) as syn:
            grave = syn.add_grave({"p/a.txt": b"synthetic a"}, command="rm p/a.txt")
            before = store_snapshot(syn.home)
            status, _h, _raw = request(
                live,
                "POST",
                f"/api/graves/{grave.event_id}/raise",
                headers=_json_post_headers(live),
                body=b'{"paths": null}',
            )
            after = store_snapshot(syn.home)
            assert status == 200
            assert (syn.workspace / "p" / "a.txt").read_bytes() == b"synthetic a"
        assert before != after
        _assert_store_never_shrank(before, after)


# ---------------------------------------------------------------------------
# Shared helpers for Properties 24, 28 and 13 (tasks 5.16 to 5.18)
# ---------------------------------------------------------------------------


class LogCapture:
    """A stand-in for sys.stderr that keeps every access log write."""

    def __init__(self) -> None:
        self.chunks: list[str] = []

    def write(self, text: str) -> int:
        self.chunks.append(text)
        return len(text)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False

    @property
    def text(self) -> str:
        return "".join(self.chunks)

    @property
    def lines(self) -> list[str]:
        return self.text.splitlines()


@contextlib.contextmanager
def capture_access_log() -> Iterator[LogCapture]:
    """Capture what the server writes to stderr.

    The server logs inside `send_response`, before the body is written, so every
    log line of a request is in the capture by the time `request` returns.
    """
    capture = LogCapture()
    with mock.patch.object(sys, "stderr", capture):
        yield capture


class Exchanges:
    """Every (status, headers, body) the client saw, in order."""

    def __init__(self) -> None:
        self.items: list[tuple[int, dict[str, str], bytes]] = []

    def add(self, item: tuple[int, dict[str, str], bytes]) -> tuple[int, dict[str, str], bytes]:
        self.items.append(item)
        return item

    def haystack(self, log: LogCapture) -> bytes:
        """Bodies, header lines and access log lines as one byte string."""
        parts: list[bytes] = []
        for _status, headers, body in self.items:
            parts.append(body)
            parts.append("\n".join(f"{k}: {v}" for k, v in headers.items()).encode("utf-8", "replace"))
        parts.append(log.text.encode("utf-8", "replace"))
        return b"\n".join(parts)


# (route kind, module, attribute) for every place a handler calls into the Store
# readers, the Restore_Engine or the view functions.
_FAULT_POINTS: dict[str, list[tuple[Any, str]]] = {
    "list": [(manifest_mod, "read_all"), (view, "to_grave_list")],
    "detail": [
        (manifest_mod, "read"),
        (restore_mod, "preview"),
        (view, "to_grave_detail"),
    ],
    "preview": [
        (manifest_mod, "read"),
        (restore_mod, "preview"),
        (view, "to_raise_preview"),
    ],
    "raise": [
        (manifest_mod, "read"),
        (restore_mod, "restore"),
        (view, "to_raise_response"),
    ],
}
_FAULT_CASES: list[tuple[str, Any, str]] = [
    (kind, module, attr) for kind, points in _FAULT_POINTS.items() for module, attr in points
]


def route_path(kind: str, event_id: str) -> str:
    if kind == "list":
        return "/api/graves"
    if kind == "detail":
        return f"/api/graves/{event_id}"
    return f"/api/graves/{event_id}/{kind}"


def route_request(live: Live, kind: str, event_id: str) -> tuple[int, dict[str, str], bytes]:
    """One request to the route of `kind` (list, detail, preview or raise)."""
    path = route_path(kind, event_id)
    if kind in ("list", "detail"):
        return request(live, "GET", path)
    return request(
        live,
        "POST",
        path,
        headers=_json_post_headers(live),
        body=b'{"paths": null}',
    )


def _hostile_text(self: object) -> str:
    raise ValueError("hostile __str__ was called")


_BUILTIN_EXCEPTIONS: list[type[Exception]] = [
    ValueError,
    KeyError,
    RuntimeError,
    OSError,
    FileNotFoundError,
    PermissionError,
    ZeroDivisionError,
    AssertionError,
    RecursionError,
    NotImplementedError,
    UnicodeError,
    LookupError,
    TypeError,
    AttributeError,
    ImportError,
    OverflowError,
    EOFError,
    ConnectionError,
    ConnectionRefusedError,
    ConnectionAbortedError,
]

_exception_names = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    min_size=1,
    max_size=40,
)


def build_exception(mode: str, name: str, builtin_index: int, message: str) -> Exception:
    """An exception of a builtin class, a custom class, or a custom class whose
    `__str__` and `__repr__` raise (so any code that formats it would fail)."""
    if mode == "builtin":
        return _BUILTIN_EXCEPTIONS[builtin_index % len(_BUILTIN_EXCEPTIONS)](message)
    namespace: dict[str, Any] = {}
    if mode == "hostile":
        namespace = {"__str__": _hostile_text, "__repr__": _hostile_text}
    return type(name, (Exception,), namespace)(message)


@st.composite
def _exceptions(draw: Any, message_text: Any = None) -> tuple[Exception, str]:
    """(exception, message). The message is wrapped so it is easy to look for."""
    inner = draw(message_text if message_text is not None else st.text(max_size=60))
    message = f"MSG<<{inner}>>"
    mode = draw(st.sampled_from(["builtin", "custom", "hostile"]))
    name = draw(_exception_names)
    index = draw(st.integers(min_value=0, max_value=len(_BUILTIN_EXCEPTIONS) - 1))
    return build_exception(mode, name, index, message), message


@contextlib.contextmanager
def inject_fault(module: Any, attr: str, exc: BaseException) -> Iterator[mock.Mock]:
    """Make `module.attr` raise `exc`. The yielded mock records whether it was reached."""
    boom = mock.Mock(side_effect=exc)
    with mock.patch.object(module, attr, boom):
        yield boom


def message_forms(message: str) -> list[bytes]:
    """Raw and JSON escaped forms of an exception message."""
    return [
        message.encode("utf-8", "replace"),
        json.dumps(message)[1:-1].encode("ascii"),
        json.dumps(message, ensure_ascii=False)[1:-1].encode("utf-8", "replace"),
    ]


def assert_no_forms(forms: Iterable[bytes], haystack: bytes, what: str) -> None:
    """Fail if any form is in the haystack, without printing the forms."""
    hits = [i for i, form in enumerate(forms) if form and form in haystack]
    assert not hits, f"{what}: {len(hits)} forbidden value(s) found (form indexes {hits[:5]})"


# ---------------------------------------------------------------------------
# Task 5.16: Property 24 (the session token leaks nowhere but the root page)
# ---------------------------------------------------------------------------

_TOKEN = "@@TOKEN@@"

_P24_GET_PATHS = [
    "/api/graves",
    f"/api/graves?limit={_TOKEN}",
    f"/api/graves?status={_TOKEN}",
    f"/api/graves?{_TOKEN}=1",
    "/api/graves/@@ID0@@",
    f"/api/graves/{_TOKEN}",
    f"/api/graves/@@ID1@@?t={_TOKEN}",
    f"/api/graves/{_TOKEN}/raise",
    "/api/graves/@@ID0@@/raise",
    "/static/js/app.js",
    f"/static/{_TOKEN}",
    f"/static/css/theme.css?v={_TOKEN}",
    f"/{_TOKEN}",
    f"/api/{_TOKEN}",
    "/api",
    "/nope",
]
_P24_METHODS = ["PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "POST", "TRACE"]
_P24_METHOD_PATHS = _P24_GET_PATHS + ["/", f"/?t={_TOKEN}"]
_P24_ID_TEMPLATES = [
    "@@ID0@@",
    "@@ID1@@",
    "@@ID2@@",
    _TOKEN,
    f"{_TOKEN}{_TOKEN}",
    f"..{_TOKEN}",
]
_P24_BODIES = [
    '{"paths": null}',
    f'{{"paths": ["{_TOKEN}"]}}',
    f'{{"paths": ["r/a.txt", "{_TOKEN}"], "overwrite": false}}',
    f'{{"paths": null, "note": "{_TOKEN}"}}',
    f'{{"paths": null, "overwrite": "{_TOKEN}"}}',
    f'{{"paths": [1, "{_TOKEN}"]}}',
    f'{{"{_TOKEN}": 1}}',
    _TOKEN,
    "",
]
_P24_POST_MODES = ["valid", "no_token", "bad_token", "bad_origin", "bad_content_type"]

_p24_ops = st.one_of(
    st.tuples(st.just("get"), st.sampled_from(_P24_GET_PATHS)),
    st.tuples(st.just("method"), st.sampled_from(_P24_METHODS), st.sampled_from(_P24_METHOD_PATHS)),
    st.tuples(st.just("badhost"), st.sampled_from(_P24_GET_PATHS)),
    st.tuples(
        st.just("post"),
        st.sampled_from(["preview", "raise"]),
        st.sampled_from(_P24_ID_TEMPLATES),
        st.sampled_from(_P24_POST_MODES),
        st.sampled_from(_P24_BODIES),
    ),
    st.tuples(
        st.just("fault"),
        st.integers(min_value=0, max_value=len(_FAULT_CASES) - 1),
        st.integers(min_value=0, max_value=2),
    ),
)


def _p24_fill(text: str, live: Live, ids: list[str]) -> str:
    out = text.replace(_TOKEN, live.token)
    for index, event_id in enumerate(ids):
        out = out.replace(f"@@ID{index}@@", event_id)
    return out


def _token_bearing_headers(live: Live) -> dict[str, str]:
    """Headers a client might send that carry the token, none of which may be echoed."""
    return {
        "Referer": f"http://127.0.0.1:{live.port}/?t={live.token}",
        "Cookie": f"session={live.token}",
    }


def _p24_run(live: Live, ids: list[str], op: tuple, exchanges: Exchanges) -> None:
    def fill(text: str) -> str:
        return _p24_fill(text, live, ids)

    extra = _token_bearing_headers(live)
    kind = op[0]
    if kind == "get":
        exchanges.add(request(live, "GET", fill(op[1]), headers=dict(extra)))
    elif kind == "method":
        _k, method, path = op
        body = b"{}" if method in ("POST", "PUT", "PATCH") else None
        exchanges.add(request(live, method, fill(path), headers=dict(extra), body=body))
    elif kind == "badhost":
        headers = dict(extra)
        headers["X-Reliquary-Session-Token"] = live.token
        exchanges.add(request(live, "GET", fill(op[1]), host="evil.test", headers=headers))
    elif kind == "post":
        _k, route, id_template, mode, body_template = op
        headers = _json_post_headers(live)
        if mode == "no_token":
            headers.pop("X-Reliquary-Session-Token")
        elif mode == "bad_token":
            headers["X-Reliquary-Session-Token"] = live.token[::-1]
        elif mode == "bad_origin":
            headers["Origin"] = "http://evil.test"
        elif mode == "bad_content_type":
            headers["Content-Type"] = "text/plain"
        headers.update(extra)
        exchanges.add(
            request(
                live,
                "POST",
                f"/api/graves/{fill(id_template)}/{route}",
                headers=headers,
                body=fill(body_template).encode("utf-8"),
            )
        )
    else:
        _k, case_index, id_index = op
        fault_kind, module, attr = _FAULT_CASES[case_index]
        exc = RuntimeError(f"failure that mentions {live.token}")
        with inject_fault(module, attr, exc):
            exchanges.add(route_request(live, fault_kind, ids[id_index]))


def assert_token_absent(live: Live, exchanges: Exchanges, log: LogCapture) -> None:
    token = live.token
    token_bytes = token.encode("ascii")
    for status, headers, body in exchanges.items:
        assert token_bytes not in body, f"token in a response body (status {status})"
        for name, value in headers.items():
            assert token not in name and token not in value, f"token in header {name}"
    assert token not in log.text, "token in an access log line"


# Feature: crypt-dashboard, Property 24: The session token leaks nowhere but the root page
@PBT
@given(ops=st.lists(_p24_ops, min_size=1, max_size=8))
def test_property_24_session_token_leaks_nowhere_but_the_root_page(
    live: Live, raise_store: RaiseStore, ops: list[tuple]
) -> None:
    """**Validates: Requirements 12.3, 13.5**"""
    exchanges = Exchanges()
    with use_home(raise_store.home), capture_access_log() as log:
        for op in ops:
            _p24_run(live, raise_store.event_ids, op, exchanges)
    assert len(exchanges.items) == len(ops)
    # The log is not vacuous: every request produced at least one line.
    assert len(log.lines) >= len(ops)
    assert_token_absent(live, exchanges, log)


class TestTokenLeakExamples:
    def test_root_page_is_the_one_place_the_token_appears(self, live: Live) -> None:
        with capture_access_log() as log:
            status, headers, body = request(live, "GET", "/")
        assert status == 200
        assert body.count(live.token.encode()) == 1
        assert all(live.token not in f"{k}{v}" for k, v in headers.items())
        assert live.token not in log.text

    def test_every_static_file_is_free_of_the_token(self, live: Live) -> None:
        files = [p for p in server.STATIC_ROOT.rglob("*") if p.is_file()]
        assert files
        for path in files:
            rel = path.relative_to(server.STATIC_ROOT).as_posix()
            with capture_access_log() as log:
                status, headers, body = request(live, "GET", f"/static/{rel}")
            assert status == 200, rel
            assert body == path.read_bytes()
            exchanges = Exchanges()
            exchanges.add((status, headers, body))
            assert_token_absent(live, exchanges, log)

    def test_token_in_the_url_is_scrubbed_from_the_log_and_not_echoed(
        self, live: Live, raise_store: RaiseStore
    ) -> None:
        exchanges = Exchanges()
        with use_home(raise_store.home), capture_access_log() as log:
            exchanges.add(request(live, "GET", f"/api/graves/{live.token}"))
            exchanges.add(
                request(
                    live,
                    "POST",
                    f"/api/graves/{raise_store.event_ids[0]}/preview",
                    headers=_json_post_headers(live),
                    body=json.dumps({"paths": [live.token]}).encode(),
                )
            )
        assert [s for s, _h, _b in exchanges.items][0] == 404
        assert "[redacted]" in log.text
        assert_token_absent(live, exchanges, log)

    def test_token_in_an_exception_message_does_not_reach_the_500(
        self, live: Live, raise_store: RaiseStore
    ) -> None:
        exchanges = Exchanges()
        with use_home(raise_store.home), capture_access_log() as log:
            with inject_fault(manifest_mod, "read_all", RuntimeError(live.token)):
                status, _h, body = exchanges.add(route_request(live, "list", ""))
        assert status == 500
        assert json.loads(body) == {"error": "RuntimeError"}
        assert_token_absent(live, exchanges, log)


# ---------------------------------------------------------------------------
# Task 5.17: Property 28 (an unhandled exception degrades one request, not the server)
# ---------------------------------------------------------------------------


def _assert_clean_500(
    kind: str, event_id: str, response: tuple[int, dict[str, str], bytes], exc: Exception
) -> None:
    status, headers, body = response
    assert status == 500
    assert headers.get("content-type") == "application/json"
    # Only the class name: no message, no traceback, nothing else.
    assert json.loads(body.decode("utf-8")) == {"error": type(exc).__name__}
    assert_hardened(route_path(kind, event_id), headers)


# Feature: crypt-dashboard, Property 28: An unhandled exception degrades one request, not the server
@PBT
@given(
    case_index=st.integers(min_value=0, max_value=len(_FAULT_CASES) - 1),
    exc_and_message=_exceptions(),
    id_index=st.integers(min_value=0, max_value=2),
)
def test_property_28_unhandled_exception_degrades_one_request_not_the_server(
    live: Live,
    raise_store: RaiseStore,
    case_index: int,
    exc_and_message: tuple[Exception, str],
    id_index: int,
) -> None:
    """**Validates: Requirements 13.1**"""
    exc, message = exc_and_message
    kind, module, attr = _FAULT_CASES[case_index]
    event_id = raise_store.event_ids[id_index]
    exchanges = Exchanges()
    with use_home(raise_store.home), capture_access_log() as log:
        with inject_fault(module, attr, exc) as boom:
            first = exchanges.add(route_request(live, kind, event_id))
            # The injection point was really reached.
            assert boom.called
            _assert_clean_500(kind, event_id, first, exc)
            # The same failure again: the server did not change state.
            _assert_clean_500(kind, event_id, exchanges.add(route_request(live, kind, event_id)), exc)
            # Unrelated requests are served normally while the fault is active.
            static_status, _h, static_body = exchanges.add(request(live, "GET", "/static/js/app.js"))
            assert static_status == 200 and static_body
            assert exchanges.add(request(live, "GET", "/"))[0] == 200
        # With the fault gone, the request that failed now succeeds.
        recovered = exchanges.add(route_request(live, kind, event_id))
        assert recovered[0] == 200
        json.loads(recovered[2].decode("utf-8"))
    # The message never reaches a response or a log line.
    haystack = exchanges.haystack(log)
    assert_no_forms(message_forms(message), haystack, "exception message")
    assert any("unhandled" in line for line in log.lines)


class TestExceptionIsolationExamples:
    def test_every_fault_point_gives_a_500_naming_only_the_class(
        self, live: Live, raise_store: RaiseStore
    ) -> None:
        for kind, module, attr in _FAULT_CASES:
            exc = ValueError("secret message that must not appear")
            with use_home(raise_store.home), inject_fault(module, attr, exc) as boom:
                response = route_request(live, kind, raise_store.event_ids[0])
            assert boom.called, (kind, attr)
            _assert_clean_500(kind, raise_store.event_ids[0], response, exc)
            assert b"secret" not in response[2]

    def test_exception_whose_str_raises_still_gives_a_clean_500(
        self, live: Live, raise_store: RaiseStore
    ) -> None:
        exc = build_exception("hostile", "HostileError", 0, "MSG<<hostile>>")
        with use_home(raise_store.home), inject_fault(manifest_mod, "read", exc):
            response = route_request(live, "detail", raise_store.event_ids[0])
        _assert_clean_500("detail", raise_store.event_ids[0], response, exc)
        assert request(live, "GET", "/api/graves")[0] == 200

    def test_client_disconnect_class_errors_do_not_stop_the_server(
        self, live: Live, raise_store: RaiseStore
    ) -> None:
        # BrokenPipeError, ConnectionResetError and TimeoutError are treated as
        # a client that went away: the connection is closed without a body. The
        # server keeps serving, which is the part of Property 28 that matters
        # for them. They are not part of the 500 property.
        for exc_class in (BrokenPipeError, ConnectionResetError, TimeoutError):
            with use_home(raise_store.home), inject_fault(manifest_mod, "read_all", exc_class("x")):
                with pytest.raises((http.client.HTTPException, OSError)):
                    request(live, "GET", "/api/graves")
            with use_home(raise_store.home):
                assert request(live, "GET", "/api/graves")[0] == 200


# ---------------------------------------------------------------------------
# Task 5.18: Property 13 at server level (no file content in any crypt output)
# ---------------------------------------------------------------------------

PBT_CONTENT = settings(
    PBT,
    suppress_health_check=[
        HealthCheck.function_scoped_fixture,
        HealthCheck.too_slow,
        HealthCheck.data_too_large,
        HealthCheck.large_base_example,
    ],
)

_text_chars = st.characters(blacklist_categories=("Cs",))


@st.composite
def _p13_contents(draw: Any) -> bytes:
    """File bytes: random binary, unicode text, large random, or a mix."""
    kind = draw(st.sampled_from(["binary", "text", "large", "mixed"]))
    if kind == "binary":
        return draw(st.binary(min_size=8, max_size=3000))
    if kind == "text":
        return draw(st.text(alphabet=_text_chars, min_size=8, max_size=300)).encode("utf-8")
    if kind == "large":
        seed = draw(st.integers(min_value=0, max_value=2**32 - 1))
        size = draw(st.integers(min_value=40_000, max_value=160_000))
        return random.Random(seed).randbytes(size)
    head = draw(st.text(alphabet=_text_chars, min_size=4, max_size=100)).encode("utf-8")
    return head + draw(st.binary(min_size=4, max_size=400)) + head


def content_needles(data: bytes, offsets: list[int]) -> set[bytes]:
    """Forms of file bytes that must never show up in an output.

    The whole content (when small), its first and last 32 bytes and a few
    substrings of 8 to 32 bytes, each as raw bytes, lower and upper case hex,
    base64, the JSON escaped latin-1 reading and, when it is valid UTF-8, the
    JSON escaped and the plain unicode text.
    """
    pieces: set[bytes] = {data[:32], data[-32:]}
    if len(data) <= 4096:
        pieces.add(data)
    for offset in offsets:
        start = offset % max(1, len(data) - 8 + 1)
        pieces.add(data[start : start + 8 + offset % 25])
    forms: set[bytes] = set()
    for piece in pieces:
        if len(piece) < 8:
            continue
        forms.add(piece)
        forms.add(piece.hex().encode("ascii"))
        forms.add(piece.hex().upper().encode("ascii"))
        forms.add(base64.b64encode(piece))
        forms.add(json.dumps(piece.decode("latin-1"))[1:-1].encode("ascii"))
        try:
            text = piece.decode("utf-8")
        except UnicodeDecodeError:
            continue
        forms.add(json.dumps(text)[1:-1].encode("ascii"))
        forms.add(json.dumps(text, ensure_ascii=False)[1:-1].encode("utf-8"))
    return forms


_benign_cache: list[bytes] = []


def _benign_bytes() -> bytes:
    """Text a server output may legitimately contain: source strings and static files.

    A content needle that happens to occur here (for example eight spaces) is not
    distinctive, so it is dropped instead of causing a false alarm.
    """
    if not _benign_cache:
        from reliquary.crypt import auth as auth_mod

        parts = [
            inspect.getsource(m).encode("utf-8")
            for m in (view, restore_mod, server, auth_mod, manifest_mod, store_mod)
        ]
        parts.extend(p.read_bytes() for p in server.STATIC_ROOT.rglob("*") if p.is_file())
        _benign_cache.append(b"\n".join(parts))
    return _benign_cache[0]


def distinctive(forms: Iterable[bytes], store_text: bytes) -> list[bytes]:
    benign = _benign_bytes()
    return sorted(f for f in forms if f not in benign and f not in store_text)


def _store_text(home: Path) -> bytes:
    """Every Manifest in the Store as text (paths, digests, ids, times)."""
    manifests = Path(home) / store_mod.MANIFESTS_DIRNAME
    return b"\n".join(p.read_bytes() for p in sorted(manifests.glob("*.json")))


def leak_message(content: bytes, label: str) -> str:
    """An exception message that holds the file bytes in several readings."""
    return (
        f"{label} "
        + content.decode("latin-1")
        + " "
        + content.hex()
        + " "
        + content.decode("utf-8", "replace")
        + " "
        + repr(content)
    )


def _p13_probe_requests(live: Live, grave: manifest_mod.Manifest, ex: Exchanges) -> None:
    """Routes that would serve bytes if one existed. All must be plain 404s."""
    digest = grave.captured_files[0].digest if grave.captured_files else "0" * 64
    rel = grave.captured_files[0].path if grave.captured_files else "x"
    for path in (
        f"/api/blobs/{digest}",
        f"/api/blob/{digest}",
        f"/api/graves/{grave.event_id}/files/{rel}",
        f"/api/graves/{grave.event_id}/blob/{digest}",
        f"/api/graves/{grave.event_id}/content",
        f"/static/%2e%2e/blobs/{digest[:2]}/{digest}",
    ):
        status, _h, body = ex.add(request(live, "GET", path))
        assert status == 404, path
        assert json.loads(body.decode("utf-8")).get("error")


def _json_body(response: tuple[int, dict[str, str], bytes]) -> Any:
    return json.loads(response[2].decode("utf-8"))


def run_content_session(
    live: Live,
    syn: SyntheticStore,
    file_sets: list[list[bytes]],
    offsets: list[int],
    fault_picks: list[int],
    with_corrupt_blob: bool,
    ex: Exchanges,
) -> set[bytes]:
    """Build graves from `file_sets`, drive every route, return the needles.

    Raises are real: files are restored into the tmp workspace, and the restored
    bytes are checked against the originals to show the raise actually happened.
    """
    graves: list[tuple[manifest_mod.Manifest, dict[str, bytes]]] = []
    all_content: list[bytes] = []
    for i, contents in enumerate(file_sets):
        files = {f"d{i}/file{j}.bin": data for j, data in enumerate(contents)}
        skipped = {f"d{i}/huge.dat": manifest_mod.ReasonCode.TOO_LARGE} if i == 0 else None
        graves.append((syn.add_grave(files, skipped=skipped, command=f"rm -r d{i}"), files))
        all_content.extend(contents)

    corrupt: manifest_mod.Manifest | None = None
    if with_corrupt_blob:
        # Distinct content, so the tampered Blob is not shared with another grave.
        victim = file_sets[0][0] + b"-victim"
        corrupt = syn.add_grave({"c/victim.bin": victim}, command="rm -r c")
        bad = bytes(reversed(victim)) + b"-tampered-bytes"
        blob = store_mod.blob_path(corrupt.captured_files[0].digest)
        os.chmod(blob, 0o600)
        blob.write_bytes(bad)
        all_content.extend([victim, bad])

    needles: set[bytes] = set()
    for data in all_content:
        needles |= content_needles(data, offsets)

    # Read-only routes, then preview, raise, a second raise (now refused), re-read.
    ex.add(request(live, "GET", "/"))
    ex.add(request(live, "GET", "/api/graves"))
    all_graves = [g for g, _f in graves] + ([corrupt] if corrupt else [])
    for grave in all_graves:
        eid = grave.event_id
        assert ex.add(request(live, "GET", f"/api/graves/{eid}"))[0] == 200
        first_path = grave.captured_files[0].path
        for route, body in (
            ("preview", b'{"paths": null}'),
            ("preview", json.dumps({"paths": [first_path]}).encode()),
            ("raise", b'{"paths": null}'),
            ("raise", b'{"paths": null}'),
        ):
            status, _h, raw = ex.add(
                request(
                    live,
                    "POST",
                    f"/api/graves/{eid}/{route}",
                    headers=_json_post_headers(live),
                    body=body,
                )
            )
            assert status == 200, (route, status)
            json.loads(raw.decode("utf-8"))
        assert ex.add(request(live, "GET", f"/api/graves/{eid}"))[0] == 200
        _p13_probe_requests(live, grave, ex)
    assert ex.add(request(live, "GET", "/api/graves?limit=500"))[0] == 200
    ex.add(request(live, "GET", f"/api/graves/{manifest_mod.new_event_id()}"))

    # The raises restored the workspace files, and none of that was echoed.
    for _grave, files in graves:
        for rel, data in files.items():
            assert (syn.workspace / rel).read_bytes() == data

    # Injected exceptions whose messages hold the file bytes.
    biggest = max(all_content, key=len)
    for n, pick in enumerate(fault_picks):
        kind, module, attr = _FAULT_CASES[pick % len(_FAULT_CASES)]
        exc = type(f"LeakyError{n}", (Exception,), {})(leak_message(biggest, "leak"))
        with inject_fault(module, attr, exc) as boom:
            response = route_request(live, kind, all_graves[0].event_id)
        assert boom.called
        ex.add(response)
        assert response[0] == 500
        assert _json_body(response) == {"error": f"LeakyError{n}"}
    return needles


# Feature: crypt-dashboard, Property 13: No file content ever appears in a crypt output
@PBT_CONTENT
@given(data=st.data())
def test_property_13_server_outputs_never_contain_file_content(
    live: Live, scratch_base: Path, data: st.DataObject
) -> None:
    """**Validates: Requirements 8.1, 8.2, 8.3**"""
    file_sets = data.draw(
        st.lists(st.lists(_p13_contents(), min_size=1, max_size=3), min_size=1, max_size=3)
    )
    offsets = data.draw(st.lists(st.integers(min_value=0, max_value=10**6), min_size=1, max_size=3))
    fault_picks = data.draw(
        st.lists(st.integers(min_value=0, max_value=len(_FAULT_CASES) - 1), min_size=1, max_size=4)
    )
    with_corrupt_blob = data.draw(st.booleans())

    from crypt_helpers import scratch_store

    exchanges = Exchanges()
    with scratch_store(scratch_base) as syn:
        try:
            with capture_access_log() as log:
                needles = run_content_session(
                    live, syn, file_sets, offsets, fault_picks, with_corrupt_blob, exchanges
                )
            forms = distinctive(needles, _store_text(syn.home))
            haystack = exchanges.haystack(log)
            assert log.lines, "the access log was not captured"
            assert_no_forms(forms, haystack, "file content")
        finally:
            shutil.rmtree(syn.root, ignore_errors=True)


class TestFileContentExamples:
    def test_the_detector_flags_planted_content(self) -> None:
        # Guards against a vacuous property: a leak in any reading is caught.
        content = "caf\u00e9 \u2603 distinctive-synthetic-content".encode("utf-8")
        forms = distinctive(content_needles(content, [3, 11]), b"")
        assert forms
        log = LogCapture()
        for planted in (
            content,
            content.hex().encode(),
            content.hex().upper().encode(),
            json.dumps(content.decode("utf-8")).encode("ascii"),
            json.dumps(content.decode("utf-8"), ensure_ascii=False).encode("utf-8"),
        ):
            ex = Exchanges()
            ex.add((200, {"x-test": "v"}, b'{"entries": [' + planted + b"]}"))
            with pytest.raises(AssertionError):
                assert_no_forms(forms, ex.haystack(log), "planted")
        clean = Exchanges()
        clean.add((200, {"x-test": "v"}, b'{"entries": []}'))
        assert_no_forms(forms, clean.haystack(log), "clean")
        # A leak through the access log is caught as well.
        log.write("GET /api/graves/" + content.decode("utf-8") + " 200\n")
        with pytest.raises(AssertionError):
            assert_no_forms(forms, clean.haystack(log), "planted in log")

    def test_known_content_never_appears_after_a_raise_and_in_a_500(
        self, live: Live, scratch_base: Path
    ) -> None:
        from crypt_helpers import scratch_store

        content = b"synthetic-secret-line-one\n\x00\xff\xfe binary tail \xe2\x98\x83 unicode"
        ex = Exchanges()
        with scratch_store(scratch_base) as syn:
            with capture_access_log() as log:
                needles = run_content_session(live, syn, [[content]], [0, 9], [0, 3], False, ex)
            haystack = ex.haystack(log)
            forms = distinctive(needles, _store_text(syn.home))
            assert len(forms) >= 5
            assert_no_forms(forms, haystack, "file content")
            # The raise restored the file and the server stayed quiet about it.
            assert (syn.workspace / "d0" / "file0.bin").read_bytes() == content
            statuses = [s for s, _h, _b in ex.items]
            assert statuses.count(500) == 2 and 200 in statuses
            # Paths, sizes and hashes are allowed and are present.
            assert b"d0/file0.bin" in haystack
            assert hashlib_sha256(content).encode() in haystack


def hashlib_sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Task 12.1: comparison with the last commit, replace_committed gating
# (Properties 62 to 65)
# ---------------------------------------------------------------------------

_HEAD_LABELS = {
    True: "Identical to the last commit",
    False: "Differs from the last commit",
    None: "Not compared with the last commit",
}
_NOT_GIT_RESET = "Not a git reset case"


def _expected_head_label(entry: dict) -> str:
    """Requirement 26.6: no file at the target (predicted restored_verified, no reason) is not a git reset case."""
    if (
        entry["current_file_matches_head"] is None
        and entry["outcome"] == "restored_verified"
        and entry["outcome_reason"] is None
    ):
        return _NOT_GIT_RESET
    return _HEAD_LABELS[entry["current_file_matches_head"]]


def _git(cwd: Path, *args: str) -> None:
    """Run one git command in a temp repo, with no user or system configuration."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(cwd),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    subprocess.run(
        ["git", "-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        cwd=cwd, env=env, check=True, capture_output=True, timeout=30,
    )


def _post(live: Live, event_id: str, route: str, body: dict) -> tuple[int, Any]:
    status, _h, raw = request(
        live,
        "POST",
        f"/api/graves/{event_id}/{route}",
        headers=_json_post_headers(live),
        body=json.dumps(body).encode("utf-8"),
    )
    return status, json.loads(raw)


@contextlib.contextmanager
def failing_extra_preview(error: type[BaseException] = RuntimeError) -> Iterator[list[bool]]:
    """Make every restore.preview call with replace_committed true raise. Others run for real."""
    seen: list[bool] = []
    real = restore_mod.preview
    signature = inspect.signature(real)

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        seen.append(bound.arguments["replace_committed"])
        if bound.arguments["replace_committed"] is True:
            raise error("synthetic failure of the comparison call")
        return real(*args, **kwargs)

    with mock.patch.object(restore_mod, "preview", wrapper):
        yield seen


def _outcome_view(preview: dict) -> dict:
    """Everything of a preview that must not depend on the comparison call."""
    return {
        "entries": [
            {k: e[k] for k in ("path", "outcome", "outcome_reason", "outcome_reason_label", "label",
                               "css_class", "selectable", "selected_by_default")}
            for e in preview["entries"]
        ],
        "restorable_count": preview["restorable_count"],
        "refused_count": preview["refused_count"],
        "counts_text": preview["counts_text"],
        "default_selected": preview["default_selected"],
        "confirm_enabled": preview["confirm_enabled"],
        "nothing_text": preview["nothing_text"],
        "existing_files_note": preview["existing_files_note"],
    }


@st.composite
def _p63_graves(draw: Any) -> dict:
    n = draw(st.integers(min_value=1, max_value=4))
    kinds = draw(st.lists(st.sampled_from(["free", "exists", "missing_blob"]), min_size=n, max_size=n))
    contents = draw(st.lists(st.binary(max_size=16), min_size=n, max_size=n))
    files = {f"d{i}/f{i}.bin": (kinds[i], contents[i]) for i in range(n)}
    requested = draw(st.none() | st.lists(st.sampled_from([*files, "unknown/x.txt"]), max_size=n + 1, unique=True))
    return {"files": files, "requested": requested}


# Feature: crypt-dashboard, Property 62: Preview outcomes never depend on the comparison call
@PBT
@given(spec=_p63_graves())
def test_property_62_preview_outcomes_are_identical_with_and_without_a_failing_extra_call(
    live: Live, scratch_base: Path, spec: dict
) -> None:
    """**Validates: Requirements 22.6, 22.8**"""
    from crypt_helpers import scratch_store

    with scratch_store(scratch_base) as syn:
        g = syn.add_grave(
            {p: data for p, (_, data) in spec["files"].items()},
            missing_blobs={p for p, (kind, _) in spec["files"].items() if kind == "missing_blob"},
        )
        for path, (kind, data) in spec["files"].items():
            if kind == "exists":
                target = syn.workspace / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"synthetic existing " + data)
        body = {"paths": spec["requested"]}

        with spy_preview_arguments() as calls:
            status_ok, normal = _post(live, g.event_id, "preview", body)
        with failing_extra_preview() as seen:
            status_fail, failed = _post(live, g.event_id, "preview", body)

    assert status_ok == status_fail == 200
    assert [c["replace_committed"] for c in calls] == [False, True]
    assert seen == [False, True]
    # Outcomes come from the call with replace_committed false only.
    assert _outcome_view(normal) == _outcome_view(failed)
    # A failed comparison call gives null values, and the preview still returns.
    for entry in failed["entries"]:
        assert entry["current_file_matches_head"] is None
        assert entry["head_label"] == _expected_head_label(entry)
    assert failed["identical_to_head_count"] == 0 and failed["head_explanation"] is None
    # With the real call, a value is only ever true, false or null.
    for entry in normal["entries"]:
        assert entry["current_file_matches_head"] in (True, False, None)
        assert entry["head_label"] == _expected_head_label(entry)
    # The workspace has no git repository, so git cannot answer: no value is true.
    assert normal["identical_to_head_count"] == 0


class TestComparisonCallExamples:
    def test_extra_call_is_made_once_with_replace_committed_true_and_restore_with_false(
        self, live: Live, scratch_base: Path
    ) -> None:
        from crypt_helpers import scratch_store

        with scratch_store(scratch_base) as syn:
            g = syn.add_grave({"p/a.txt": b"synthetic a"}, command="rm p/a.txt")
            with spy_preview_arguments() as calls:
                assert _post(live, g.event_id, "preview", {"paths": None})[0] == 200
                assert _post(live, g.event_id, "raise", {"paths": None, "replace_committed": False})[0] == 200
        assert [(c["fn"], c["replace_committed"], c["overwrite"]) for c in calls] == [
            ("preview", False, False),
            ("preview", True, False),
            ("restore", False, False),
        ]

    def test_comparison_values_are_null_when_git_cannot_answer(self, live: Live, scratch_base: Path) -> None:
        from crypt_helpers import scratch_store

        with scratch_store(scratch_base) as syn:
            g = syn.add_grave({"p/a.txt": b"synthetic a", "p/b.txt": b"synthetic b"})
            (syn.workspace / "p").mkdir()
            (syn.workspace / "p" / "a.txt").write_bytes(b"synthetic existing")
            status, preview = _post(live, g.event_id, "preview", {"paths": None})
        assert status == 200
        by_path = {e["path"]: e for e in preview["entries"]}
        assert by_path["p/a.txt"]["outcome"] == "refused_exists"
        assert by_path["p/a.txt"]["current_file_matches_head"] is None
        assert by_path["p/a.txt"]["head_label"] == _HEAD_LABELS[None]
        assert by_path["p/b.txt"]["outcome"] == "restored_verified"
        # Nothing exists at the target of b.txt, so it is not a git reset case (Requirement 26.6).
        assert by_path["p/b.txt"]["current_file_matches_head"] is None
        assert by_path["p/b.txt"]["head_label"] == _NOT_GIT_RESET
        assert preview["head_explanation"] is None

    def test_a_failure_of_the_extra_call_does_not_hide_a_failure_of_the_first(
        self, live: Live, scratch_base: Path
    ) -> None:
        from crypt_helpers import scratch_store

        with scratch_store(scratch_base) as syn:
            syn.add_grave({"p/a.txt": b"synthetic a"})
            status, body = _post(live, manifest_mod.new_event_id(), "preview", {"paths": None})
        assert status == 404 and "error" in body

    def test_real_git_identical_file_is_flagged_but_the_preview_and_raise_never_replace_it(
        self, live: Live, scratch_base: Path
    ) -> None:
        from crypt_helpers import scratch_store

        committed = b"synthetic committed version\n"
        edited = b"synthetic uncommitted edit\n"
        with scratch_store(scratch_base) as syn:
            ws = syn.workspace
            _git(ws, "init", "-q")
            (ws / "same.txt").write_bytes(committed)
            (ws / "other.txt").write_bytes(committed)
            _git(ws, "add", "same.txt", "other.txt")
            _git(ws, "commit", "-q", "-m", "synthetic")
            # On disk: same.txt equals HEAD, other.txt was edited, new.txt is untracked.
            (ws / "other.txt").write_bytes(b"synthetic local edit\n")
            (ws / "new.txt").write_bytes(b"synthetic untracked\n")
            g = syn.add_grave({"same.txt": edited, "other.txt": edited, "new.txt": edited, "free.txt": edited})

            status, preview = _post(live, g.event_id, "preview", {"paths": None})
            assert status == 200
            by_path = {e["path"]: e for e in preview["entries"]}
            flags = {p: e["current_file_matches_head"] for p, e in by_path.items()}
            assert flags["same.txt"] is True
            assert flags["other.txt"] is False
            assert flags["new.txt"] is False
            assert flags["free.txt"] is None
            assert by_path["same.txt"]["head_label"] == _HEAD_LABELS[True]
            assert by_path["other.txt"]["head_label"] == _HEAD_LABELS[False]
            assert by_path["free.txt"]["head_label"] == _NOT_GIT_RESET  # nothing exists at its target
            # Outcomes are those of replace_committed false: the identical file is refused.
            for name in ("same.txt", "other.txt", "new.txt"):
                assert by_path[name]["outcome"] == "refused_exists"
                assert by_path[name]["outcome_reason"] == "target_exists"
            assert by_path["free.txt"]["outcome"] == "restored_verified"
            assert preview["identical_to_head_count"] == 1
            assert preview["head_explanation"] == view.HEAD_EXPLANATION
            assert preview["restorable_count"] == 1

            # Raise never replaces the identical file, whatever the body offered.
            status, bad = _post(live, g.event_id, "raise", {"paths": None, "replace_committed": True})
            assert status == 400 and "error" in bad
            assert (ws / "same.txt").read_bytes() == committed
            status, response = _post(live, g.event_id, "raise", {"paths": None})
            assert status == 200
            assert (ws / "same.txt").read_bytes() == committed
            assert (ws / "other.txt").read_bytes() == b"synthetic local edit\n"
            got = {e["path"]: e for e in response["entries"]}
            assert got["same.txt"]["outcome"] == "refused_exists"
            assert got["same.txt"]["replace_committed_used"] is None
            assert got["same.txt"]["replace_committed_label"] is None
            assert got["free.txt"]["outcome"] == "restored_verified"
            assert response["ghost"] is False  # a refused file keeps all_selected_verified false
            record = manifest_mod.read(g.event_id).restore_records[-1]
            assert record.replace_committed is False and record.overwrite is False


def _p63_bodies() -> st.SearchStrategy[dict]:
    from crypt_helpers import overwrite_values

    return st.fixed_dictionaries(
        {"paths": st.none()},
        optional={"overwrite": st.sampled_from([False]), "replace_committed": overwrite_values},
    )


# Feature: crypt-dashboard, Property 63: A replace_committed body field other than false is a 400 with no engine call
@PBT
@given(data=st.data(), route=st.sampled_from(["preview", "raise"]), body=_p63_bodies())
def test_property_63_replace_committed_other_than_false_is_a_400_with_no_engine_call(
    live: Live, raise_store: RaiseStore, data: st.DataObject, route: str, body: dict
) -> None:
    """**Validates: Requirements 22.7**"""
    event_id = data.draw(st.sampled_from(raise_store.event_ids))
    with use_home(raise_store.home), spy_preview_arguments() as calls:
        status, _h, raw = request(
            live,
            "POST",
            f"/api/graves/{event_id}/{route}",
            headers=_json_post_headers(live),
            body=json.dumps(body).encode("utf-8"),
        )
    if "replace_committed" in body and body["replace_committed"] is not False:
        assert status == 400
        assert calls == []
        assert "error" in json.loads(raw)
        assert "replace_committed" in json.loads(raw)["error"]
    else:
        assert status == 200
        # restore is only ever asked with replace_committed false.
        assert all(c["replace_committed"] is False for c in calls if c["fn"] == "restore")
        assert calls[0]["replace_committed"] is False
        assert [c["fn"] for c in calls] == (["restore"] if route == "raise" else ["preview", "preview"])


class TestReplaceCommittedGateExamples:
    @pytest.mark.parametrize("value", ["true", True, 1, 0, None, "false", [], {}])
    @pytest.mark.parametrize("route", ["preview", "raise"])
    def test_non_false_values_are_refused_before_any_engine_call(
        self, live: Live, raise_store: RaiseStore, route: str, value: Any
    ) -> None:
        with use_home(raise_store.home), spy_preview_arguments() as calls:
            status, _h, _raw = request(
                live,
                "POST",
                f"/api/graves/{raise_store.event_ids[0]}/{route}",
                headers=_json_post_headers(live),
                body=json.dumps({"paths": None, "replace_committed": value}).encode(),
            )
        assert status == 400
        assert calls == []

    def test_an_unauthorized_request_with_replace_committed_true_is_still_gated_first(
        self, live: Live, raise_store: RaiseStore
    ) -> None:
        with use_home(raise_store.home), spy_preview_arguments() as calls:
            status, _h, _raw = request(
                live,
                "POST",
                f"/api/graves/{raise_store.event_ids[0]}/raise",
                headers={"Origin": "http://evil.example", "Content-Type": "application/json"},
                body=b'{"paths": null, "replace_committed": true}',
            )
        assert status == 403
        assert calls == []


# Feature: crypt-dashboard, Property 64: Live responses carry no export banner and no file content
@PBT
@given(
    contents=st.lists(st.binary(min_size=12, max_size=40), min_size=1, max_size=3, unique=True),
    route=st.sampled_from(["preview", "raise"]),
    preexisting=st.booleans(),
)
def test_property_64_responses_hold_no_file_content_and_no_banner(
    live: Live, scratch_base: Path, contents: list[bytes], route: str, preexisting: bool
) -> None:
    """**Validates: Requirements 8.2, 22.2, 23.4, 24.6**"""
    from crypt_helpers import scratch_store

    marker = b"SYNTHETIC-MARKER-"
    files = {f"m/f{i}.bin": marker + data for i, data in enumerate(contents)}
    with scratch_store(scratch_base) as syn:
        g = syn.add_grave(files)
        if preexisting:
            for path, data in files.items():
                target = syn.workspace / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(marker + b"existing " + data)
        outputs = [
            request(live, "GET", "/api/graves")[2],
            request(live, "GET", f"/api/graves/{g.event_id}")[2],
            request(
                live, "POST", f"/api/graves/{g.event_id}/{route}",
                headers=_json_post_headers(live), body=b'{"paths": null}',
            )[2],
            request(live, "GET", f"/api/graves/{g.event_id}")[2],  # after a possible raise
        ]
    for raw in outputs:
        text = raw.decode("utf-8")
        assert marker.decode() not in text
        assert view.EXPORT_BANNER_TEXT not in text
        assert "banner_text" not in text
        assert not any(d in text for d in ("\u2014", "\u2013"))
    listing = json.loads(outputs[0])
    assert listing["graves"][0]["epitaph"]
    detail = json.loads(outputs[3])
    assert detail["epitaph"] == listing["graves"][0]["epitaph"] or route == "raise"


# Feature: crypt-dashboard, Property 65: The epitaph and ghost flag reach the client truthfully
@PBT
@given(count=st.integers(min_value=1, max_value=4), skipped=st.integers(min_value=0, max_value=2))
def test_property_65_epitaph_and_ghost_follow_the_real_restore(
    live: Live, scratch_base: Path, count: int, skipped: int
) -> None:
    """**Validates: Requirements 24.6, 24.7**"""
    from crypt_helpers import scratch_store
    from reliquary.manifest import ReasonCode

    files = {f"e/f{i}.txt": f"synthetic {i}".encode() for i in range(count)}
    with scratch_store(scratch_base) as syn:
        g = syn.add_grave(files, skipped={f"s/x{i}.bin": ReasonCode.IGNORED for i in range(skipped)})
        _s, before = get_json(live, f"/api/graves/{g.event_id}")
        status, response = _post(live, g.event_id, "raise", {"paths": None})
        _s, after = get_json(live, f"/api/graves/{g.event_id}")
        _s, listing = get_json(live, "/api/graves")

    noun = "file" if count == 1 else "files"
    tail = f", {skipped} skipped" if skipped else ""
    assert before["epitaph"] == f"Here lie {count} {noun}, captured and waiting to be raised{tail}"
    assert status == 200
    # Every selected captured file was restored and verified, so the ghost rises.
    assert response["all_selected_verified"] is True
    assert response["ghost"] is True
    assert after["epitaph"] == f"Here lie {count} {noun}, raised and verified"
    assert [g2["epitaph"] for g2 in listing["graves"] if g2["event_id"] == g.event_id] == [after["epitaph"]]
    # A second raise refuses every existing file: nothing new is verified, no ghost.
    with scratch_store(scratch_base) as syn2:
        g2 = syn2.add_grave(files)
        (syn2.workspace / "e").mkdir()
        (syn2.workspace / "e" / "f0.txt").write_bytes(b"synthetic existing")
        status, again = _post(live, g2.event_id, "raise", {"paths": None})
    assert status == 200
    assert again["ghost"] is False


# ---------------------------------------------------------------------------
# Task 15.23: Property 111 (Live_Mode carries the Glossary and nothing else of the guide)
# ---------------------------------------------------------------------------

_GUIDE_KEYS_NOT_IN_LIVE = ("story", "scope", "intro", "how_it_works", "footer", "hero_caption")
_LIVE_LIST_KEYS = {
    "graves", "total", "shown", "limit", "status_filter", "errors",
    "count_text", "empty", "empty_text", "hero", "honest_statement", "glossary",
}


@dataclass
class GuideStore:
    home: Path
    workspace: Path
    story_id: str
    other_id: str
    raise_id: str


@pytest.fixture(scope="module")
def guide_store(tmp_path_factory: pytest.TempPathFactory) -> GuideStore:
    """A Store with a Grave that qualifies for the Story, an unprotected one and one to raise.

    The Story_Grave has a verified Restore_Record, so an export of this Store would hold a
    Story. RELIQUARY_HOME is selected per call with `use_home`.
    """
    from crypt_helpers import scratch_store
    from reliquary.manifest import Outcome, RestoreEntry, RestoreRecord

    with scratch_store(tmp_path_factory.mktemp("guide_store")) as syn:
        paths = ["g/a.txt", "g/b.txt"]
        entries = [RestoreEntry(path=p, outcome=Outcome.RESTORED_VERIFIED, outcome_reason=None, verified=True) for p in paths]
        record = RestoreRecord(
            restore_id="r-guide",
            created_at="2026-01-01T00:30:00Z",
            overwrite=False,
            requested_paths=None,
            summary={o.value: sum(1 for e in entries if e.outcome is o) for o in Outcome},
            entries=entries,
            replace_committed=True,
        )
        story = syn.add_grave(
            {p: f"synthetic guide {p}".encode() for p in paths},
            command="git reset --hard",
            pattern_ids=["git_reset_hard"],
            restore_records=[record],
        )
        other = syn.add_grave({}, failed=True, command="rm -rf synthetic-other")
        to_raise = syn.add_grave({"q/z.txt": b"synthetic raise"}, command="rm q/z.txt")
        return GuideStore(syn.home, syn.workspace, story.event_id, other.event_id, to_raise.event_id)


def _copy_strings(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _copy_strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _copy_strings(value)


def _guide_copy(guide_store: GuideStore) -> list[str]:
    """Every guide sentence of the intro, strip, Story and footer that is longer than 12 characters."""
    with use_home(guide_store.home):
        details = [
            view.to_grave_detail(m, blob_present={})
            for m in manifest_mod.read_all()
            if isinstance(m, manifest_mod.Manifest)
        ]
    story = view.build_story(details)
    assert story is not None, "the fixture Store must hold a qualifying Grave"
    footer = {k: v for k, v in view.footer_view().items() if k != "honest"}  # the honest statement stays in Live_Mode
    strings = [*_copy_strings(view.intro_view()), *_copy_strings(view.how_it_works_view()), *_copy_strings(footer), view.hero_caption(len(details))]
    for step in story["steps"]:
        strings.append(view.plain(step["heading"]))
        strings.extend(view.plain(p) for p in step["paragraphs"])
    strings.extend([story["replay"]["button"], story["replay"]["notice"], story["result"]["text"], story["result"]["pointer"]])
    strings.extend(view.plain(f) for f in [story["restore"]["explanation"]])
    return sorted({s for s in strings if len(s) > 12})


class TestLiveModeCarriesOnlyTheGlossary:
    # Feature: crypt-dashboard, Property 111: Live_Mode carries the Glossary and nothing else of the guide
    def test_list_response_has_the_glossary_and_no_other_guide_key(self, live: Live, guide_store: GuideStore) -> None:
        for path in ("/api/graves", "/api/graves?status=PROTECTED", "/api/graves?limit=1", "/api/graves?status=NOT_PROTECTED"):
            with use_home(guide_store.home):
                status, body = get_json(live, path)
            assert status == 200
            assert body["glossary"] == view.glossary_view()
            assert set(body) == _LIVE_LIST_KEYS
            assert not any(key in body for key in _GUIDE_KEYS_NOT_IN_LIVE)
            assert len(body["glossary"]["terms"]) == 11

    # Feature: crypt-dashboard, Property 111: Live_Mode carries the Glossary and nothing else of the guide
    def test_glossary_is_present_on_an_empty_store_and_with_a_workspace_scope(self, live: Live) -> None:
        status, body = get_json(live, "/api/graves")
        assert status == 200 and body["glossary"] == view.glossary_view()
        assert not any(key in body for key in _GUIDE_KEYS_NOT_IN_LIVE)
        with running_server("/synthetic/not-a-workspace") as scoped:
            status, scoped_body = get_json(scoped, "/api/graves")
        assert status == 200 and scoped_body["empty"] is True
        assert scoped_body["glossary"] == view.glossary_view()
        assert not any(key in scoped_body for key in _GUIDE_KEYS_NOT_IN_LIVE)

    # Feature: crypt-dashboard, Property 111: Live_Mode carries the Glossary and nothing else of the guide
    def test_detail_response_has_no_guide_key(self, live: Live, guide_store: GuideStore) -> None:
        with use_home(guide_store.home):
            status, body = get_json(live, f"/api/graves/{guide_store.story_id}")
        assert status == 200 and body["event_id"] == guide_store.story_id
        assert not any(key in body for key in (*_GUIDE_KEYS_NOT_IN_LIVE, "glossary"))

    # Feature: crypt-dashboard, Property 111: Live_Mode carries the Glossary and nothing else of the guide
    def test_root_page_holds_no_guide_copy_and_keeps_the_live_controls(self, live: Live, guide_store: GuideStore) -> None:
        copy = _guide_copy(guide_store)
        assert len(copy) > 20  # the check is not vacuous
        status, headers, data = request(live, "GET", "/")
        assert status == 200 and headers["content-type"].startswith("text/html")
        page = data.decode("utf-8")
        # The page <title> is the existing page name, shared by both modes, not Intro_Plaque copy.
        body_only = re.sub(r"<title>.*?</title>", "", page, flags=re.S)
        assert [s for s in copy if s in body_only] == []
        for marker in ('id="raise-button"', 'id="app-intro"'):
            assert marker in page
        assert '"mode": "live"' in page or '"mode":"live"' in page
        # The honest statement of Requirement 16.1 is kept for Live_Mode.
        assert f">{view.HONEST_STATEMENT}<" in page
        # The Try_Button stays hidden by default and no Story or Scope_Control text is served.
        assert re.search(r'<button[^>]*id="try-demo"[^>]*\shidden', page)
        assert "Showing 1 of" not in page and "Show all" not in page

    # Feature: crypt-dashboard, Property 134: The page is clean
    def test_root_page_is_clean_and_has_no_wordmark_text_or_caption_in_live_mode(self, live: Live, guide_store: GuideStore) -> None:
        status, _headers, data = request(live, "GET", "/")
        page = data.decode("utf-8")
        assert status == 200
        assert [m for m in re.findall(r"<!--.*?-->", page, flags=re.S) if len(m.splitlines()) > 3] == []
        assert "DOM CONTRACT" not in page
        for element_id in ("brand-line", "hero-tagline", "hero-caption"):
            assert re.search(rf'<p id="{element_id}"[^>]*\shidden[^>]*></p>', page), element_id
        assert view.intro_view()["tagline"] not in page

    # Feature: crypt-dashboard, Property 111: Live_Mode carries the Glossary and nothing else of the guide
    def test_raise_routes_behave_as_before_and_carry_no_guide_key(self, live: Live, guide_store: GuideStore) -> None:
        headers = _json_post_headers(live)
        route = f"/api/graves/{guide_store.raise_id}"
        with use_home(guide_store.home):
            # Overwrite true is refused, as for Property 17.
            status, _h, raw = request(live, "POST", f"{route}/raise", headers=headers, body=b'{"paths": null, "overwrite": true}')
            assert status == 400 and "error" in json.loads(raw)
            # A request without the session token is refused before any work.
            bare = {k: v for k, v in headers.items() if k.lower() != "x-reliquary-session-token"}
            assert request(live, "POST", f"{route}/raise", headers=bare, body=b'{"paths": null}')[0] in (401, 403)
            assert not (guide_store.workspace / "q" / "z.txt").exists()
            status, preview = _post(live, guide_store.raise_id, "preview", {"paths": None})
            assert status == 200 and not any(k in preview for k in (*_GUIDE_KEYS_NOT_IN_LIVE, "glossary"))
            status, raised = _post(live, guide_store.raise_id, "raise", {"paths": None})
        assert status == 200 and not any(k in raised for k in (*_GUIDE_KEYS_NOT_IN_LIVE, "glossary"))
        assert raised["all_selected_verified"] is True
        assert (guide_store.workspace / "q" / "z.txt").read_bytes() == b"synthetic raise"
