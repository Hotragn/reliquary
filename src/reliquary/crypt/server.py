"""Live_Mode HTTP server for the crypt dashboard.

This module is the skeleton: binding, Host and method checks, hardening
headers, static serving, the root page, the request-level exception boundary
and the access log. The Crypt_API routes are plugged in through the
`handle_*` hook methods of `CryptRequestHandler`, which answer 404 JSON until
they are implemented.

Standard library only. No outbound network requests. This module never reads
a Blob or a workspace file, and it never reads the Store before the Host
header has been accepted.
"""

from __future__ import annotations

import json
import re
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, NoReturn
from urllib.parse import parse_qs, unquote

from . import auth

BIND_ADDRESS = "127.0.0.1"
DEFAULT_PORT = 8765
ALLOWED_METHODS = frozenset({"GET", "POST"})
STATIC_ROUTE_PREFIX = "/static/"
STATIC_ROOT = Path(__file__).resolve().parent / "static"
CONFIG_PLACEHOLDER_TAG = (
    '<script id="reliquary-config" type="application/json">'
    "__RELIQUARY_CONFIG__</script>"
)
REQUEST_TIMEOUT_SECONDS = 30
MAX_ECHOED_ID_CHARS = 200

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}
DEFAULT_CONTENT_TYPE = "application/octet-stream"

CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self'; font-src 'self'; connect-src 'self'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)

# Route patterns for the Crypt_API. Each maps an HTTP method to the name of a
# hook method on CryptRequestHandler. Captured groups (the Event_Id) are
# percent-decoded and passed to the hook positionally.
API_ROUTES: tuple[tuple[re.Pattern[str], dict[str, str]], ...] = (
    (re.compile(r"/api/graves"), {"GET": "handle_list_graves"}),
    (re.compile(r"/api/graves/([^/]+)"), {"GET": "handle_grave_detail"}),
    (re.compile(r"/api/graves/([^/]+)/preview"), {"POST": "handle_raise_preview"}),
    (re.compile(r"/api/graves/([^/]+)/raise"), {"POST": "handle_raise"}),
)

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class CryptServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that carries the per-run state the handler needs."""

    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        *,
        session_token: str,
        workspace: str | None,
        static_root: Path = STATIC_ROOT,
    ) -> None:
        self.session_token = session_token
        self.workspace = workspace
        self.static_root = static_root
        self.crypt_port = address[1]
        super().__init__(address, handler_class)
        # With port 0 the real port is only known after bind.
        self.crypt_port = self.server_address[1]


def _escape_control(text: str) -> str:
    return _CONTROL_CHARS.sub(lambda m: "\\x%02x" % ord(m.group()), text)


class CryptRequestHandler(BaseHTTPRequestHandler):
    """One request: Host check, method check, hardening headers, routing."""

    server: CryptServer
    timeout = REQUEST_TIMEOUT_SECONDS
    server_version = "ReliquaryCrypt"
    sys_version = ""

    _headers_sent = False
    _no_store = False
    url_path = ""
    query: dict[str, list[str]] = {}

    # ------------------------------------------------------------------
    # Method entry points. Every method funnels into _dispatch.

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def __getattr__(self, name: str) -> Callable[[], None]:
        # Any other method (PUT, HEAD, arbitrary tokens) gets the same Host
        # check and then a 405, instead of the library default of 501.
        if name.startswith("do_"):
            return lambda: self._dispatch(self.command)
        raise AttributeError(name)

    # ------------------------------------------------------------------
    # Hook methods for tasks 5.2 and 5.3. Replace the bodies, keep the names.

    def handle_list_graves(self) -> None:
        """GET /api/graves. Query parameters are in `self.query`.

        Reads through `manifest.read_all` (scoped by `--workspace` when given)
        and renders through `view.to_grave_list`. A missing Store gives an empty
        list: `read_all` only lists the directory and never creates it.
        `status` is passed to the view unchanged (a value outside the closed set
        matches nothing, and an empty value matches everything). `limit` falls
        back to the default when it is not an integer, and the view clamps it.
        """
        from .. import manifest
        from . import view

        status = self._query_value("status")
        limit = self._query_limit(view.DEFAULT_LIMIT)
        items = list(manifest.read_all(self.workspace))
        self.send_json(200, view.to_grave_list(items, status, limit))

    def handle_grave_detail(self, event_id: str) -> None:
        """GET /api/graves/{event_id}.

        The Event_Id is validated against the format `manifest.py` uses before
        any file access. Recoverability always comes from `restore.preview`
        with overwrite false. No file bytes are read or returned.
        """
        from .. import manifest, restore
        from . import view

        if not manifest.is_valid_event_id(event_id):
            self._send_grave_not_found(event_id)
            return
        try:
            grave = manifest.read(event_id)
            preview = restore.preview(event_id, None, False)
        except manifest.ManifestNotFoundError:
            self._send_grave_not_found(event_id)
            return
        except manifest.ManifestParseError as exc:
            self.send_json_error(
                422,
                "manifest unreadable",
                event_id=event_id,
                path=exc.path,
                reason=exc.reason,
            )
            return
        self.send_json(200, view.to_grave_detail(grave, preview))

    def handle_raise_preview(self, event_id: str) -> None:
        """POST /api/graves/{event_id}/preview.

        Same gating as the raise route. Calls `restore.preview` with overwrite
        and replace_committed false and returns `view.to_raise_preview`, with
        comparison values from one extra preview call (see
        `_with_head_comparison`). Writes nothing. A `replace_committed` body
        field other than JSON false is a 400.
        """
        self._handle_post_restore(event_id, execute=False)

    def handle_raise(self, event_id: str) -> None:
        """POST /api/graves/{event_id}/raise.

        Calls `restore.restore` with overwrite and replace_committed false and returns
        `view.to_raise_response`. The only Store write is the Restore_Record
        that the restore engine appends.
        """
        self._handle_post_restore(event_id, execute=True)

    def _handle_post_restore(self, event_id: str, *, execute: bool) -> None:
        """Shared gate for the two POST routes. No restore logic lives here."""
        from .. import manifest, restore
        from . import view

        # 1. Authentication and body shape, before anything else.
        validated = auth.validate_post(
            self.headers, self.read_request_body(), self.session_token, self.port
        )
        if isinstance(validated, auth.PostValidationError):
            self.send_json_error(validated.status, validated.reason)
            return
        body = validated

        # 2. Body content checks. No Store access and no engine call yet.
        paths = body.get("paths")
        if paths is not None and (
            not isinstance(paths, list) or not all(isinstance(p, str) for p in paths)
        ):
            self.send_json_error(400, "paths must be null or a list of strings")
            return
        if "overwrite" in body and body["overwrite"] is not False:
            self.send_json_error(400, "overwrite must be false or omitted")
            return
        if "replace_committed" in body and body["replace_committed"] is not False:
            self.send_json_error(400, "replace_committed must be false or omitted")
            return

        # 3. Event_Id format, then lookup. The engine is never called for an
        # unknown Event_Id.
        if not manifest.is_valid_event_id(event_id):
            self._send_grave_not_found(event_id)
            return
        try:
            captured_count = len(manifest.read(event_id).captured_files)
            # overwrite and replace_committed are the literal False here,
            # whatever the body said (a body value other than false was a 400).
            if execute:
                result = restore.restore(event_id, paths, False, replace_committed=False)
            else:
                result = restore.preview(event_id, paths, False, replace_committed=False)
        except manifest.ManifestNotFoundError:
            self._send_grave_not_found(event_id)
            return
        except manifest.ManifestParseError as exc:
            self.send_json_error(
                422,
                "manifest unreadable",
                event_id=event_id,
                path=exc.path,
                reason=exc.reason,
            )
            return

        if execute:
            self.send_json(200, view.to_raise_response(result))
        else:
            merged = self._with_head_comparison(result, event_id, paths)
            self.send_json(200, view.to_raise_preview(merged, captured_count))

    def _with_head_comparison(self, result: Any, event_id: str, paths: list[str] | None) -> dict:
        """Return the preview as a dict, with comparison values from one extra call.

        Every Outcome and Outcome_Reason stays as the call with
        ``replace_committed`` false reported it, so the preview never predicts a
        replacement that Raise would refuse. One extra ``restore.preview`` call
        with ``replace_committed`` true is made only to read, per path, whether
        the file on disk is identical to the last commit. If that call fails, or
        does not answer for a path, the value for that path is null. This module
        runs no git command and compares nothing itself.
        """
        from .. import restore
        from . import view

        merged = result.to_dict()
        flags: dict[str, bool | None] = {}
        try:
            extra = restore.preview(event_id, paths, False, replace_committed=True)
            for entry in extra.entries:
                flags[entry.path] = view.head_comparison(entry)
        except Exception:
            flags = {}
        for entry in merged["entries"]:
            value = flags.get(entry.get("path"))
            entry["current_file_matches_head"] = value
            entry["matches_head"] = value
        return merged

    # ------------------------------------------------------------------
    # Helpers available to hook implementations.

    @property
    def session_token(self) -> str:
        return self.server.session_token

    @property
    def workspace(self) -> str | None:
        return self.server.workspace

    @property
    def port(self) -> int:
        return self.server.crypt_port

    def read_request_body(self) -> bytes:
        """Read at most MAX_BODY_BYTES + 1 bytes, so validate_post can answer 413."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            length = 0
        length = max(0, min(length, auth.MAX_BODY_BYTES + 1))
        return self.rfile.read(length) if length else b""

    def _query_value(self, name: str) -> str | None:
        """First value of a query parameter, or None when absent."""
        values = self.query.get(name)
        return values[0] if values else None

    def _query_limit(self, default: int) -> int:
        """The `limit` query value as an int, or `default` when absent or not an integer."""
        raw = self._query_value("limit")
        if raw is None:
            return default
        try:
            return int(raw.strip(), 10)
        except ValueError:
            return default

    def _send_grave_not_found(self, event_id: str) -> None:
        """404 naming the Event_Id (JSON-escaped, length capped)."""
        self.send_json_error(404, "grave not found", event_id=event_id[:MAX_ECHOED_ID_CHARS])

    def send_json(
        self,
        status: int,
        payload: Any,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        text = json.dumps(payload, ensure_ascii=True)
        # A client can make the server echo a value it sent (an Event_Id or a
        # requested path). The Session_Token must reach no response but the root
        # page (which is not built here), so scrub it from every JSON body.
        text = auth.redact_for_log(text, self.session_token)
        self._send_bytes(status, "application/json", text.encode("utf-8"), extra_headers)

    def send_json_error(self, status: int, message: str, **fields: Any) -> None:
        """Send {"error": message, ...fields}. Messages must be fixed strings."""
        payload: dict[str, Any] = {"error": message}
        payload.update(fields)
        self.send_json(status, payload)

    # ------------------------------------------------------------------
    # Core flow.

    def _dispatch(self, method: str) -> None:
        self._headers_sent = False
        try:
            raw_path, _, rest = self.path.partition("?")
            raw_path = raw_path.split("#", 1)[0]
            self.url_path = raw_path
            self.query = parse_qs(rest.split("#", 1)[0], keep_blank_values=True)
            self._no_store = (
                raw_path == "/" or raw_path == "/api" or raw_path.startswith("/api/")
            )

            # Host check first. Nothing below this line runs for a bad Host.
            if not auth.host_is_allowed(self.headers.get("Host"), self.port):
                self.send_json_error(403, "host not allowed")
                return
            if method not in ALLOWED_METHODS:
                self._method_not_allowed()
                return
            self._route(method, raw_path)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception as exc:  # the request-level exception boundary
            self._internal_error(exc)

    def _route(self, method: str, path: str) -> None:
        handlers: dict[str, Callable[..., None]]
        args: tuple[str, ...] = ()
        if path == "/":
            handlers = {"GET": self._serve_root}
        elif path.startswith(STATIC_ROUTE_PREFIX):
            handlers = {"GET": self._serve_static}
            args = (path[len(STATIC_ROUTE_PREFIX):],)
        else:
            handlers = {}
            for pattern, table in API_ROUTES:
                match = pattern.fullmatch(path)
                if match:
                    handlers = {m: getattr(self, name) for m, name in table.items()}
                    args = tuple(unquote(g, errors="replace") for g in match.groups())
                    break
            if not handlers:
                self.send_json_error(404, "not found")
                return
        handler = handlers.get(method)
        if handler is None:
            self._method_not_allowed()
            return
        handler(*args)

    def _method_not_allowed(self) -> None:
        self.send_json(405, {"error": "method not allowed"}, {"Allow": "GET, POST"})

    def _internal_error(self, exc: BaseException) -> None:
        name = type(exc).__name__
        try:
            self.log_error("unhandled %s", name)
            if self._headers_sent:
                self.close_connection = True
            else:
                self.send_json(500, {"error": name})
        except Exception:
            self.close_connection = True

    # ------------------------------------------------------------------
    # Root page and static files.

    def _serve_root(self) -> None:
        page = (self.server.static_root / "index.html").read_text(encoding="utf-8")
        if CONFIG_PLACEHOLDER_TAG not in page:
            raise RuntimeError("config placeholder missing")
        config = json.dumps(
            {"mode": "live", "session_token": self.session_token, "api_base": "/api"},
            ensure_ascii=True,
        )
        # Keep the JSON inert inside the script element.
        config = config.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        page = page.replace(
            CONFIG_PLACEHOLDER_TAG,
            '<script id="reliquary-config" type="application/json">'
            + config
            + "</script>",
            1,
        )
        self._send_bytes(200, CONTENT_TYPES[".html"], page.encode("utf-8"))

    def _serve_static(self, requested: str) -> None:
        target = self._resolve_static(requested)
        if target is None:
            self.send_json_error(404, "not found")
            return
        content_type = CONTENT_TYPES.get(target.suffix.lower(), DEFAULT_CONTENT_TYPE)
        try:
            data = target.read_bytes()
        except OSError:
            self.send_json_error(404, "not found")
            return
        self._send_bytes(200, content_type, data)

    def _resolve_static(self, requested: str) -> Path | None:
        """Return a file inside the static root, or None for anything else."""
        decoded = unquote(requested, errors="replace")
        if not decoded or "\x00" in decoded or ".." in decoded.split("/"):
            return None
        try:
            root = self.server.static_root.resolve()
            candidate = (root / decoded).resolve()
            if not candidate.is_relative_to(root) or not candidate.is_file():
                return None
        except (OSError, ValueError):
            return None
        return candidate

    # ------------------------------------------------------------------
    # Response plumbing.

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def end_headers(self) -> None:
        """Add the hardening headers to every response, including send_error."""
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        self.send_header("Referrer-Policy", "no-referrer")
        if self._no_store:
            self.send_header("Cache-Control", "no-store")
        self._headers_sent = True
        super().end_headers()

    def send_error(
        self, code: int, message: str | None = None, explain: str | None = None
    ) -> None:
        """Library-generated errors (bad request line and so on): JSON, no echo."""
        try:
            phrase = HTTPStatus(code).phrase
        except ValueError:
            phrase = "Error"
        self.close_connection = True
        self.send_json(code, {"error": phrase})

    def log_message(self, format: str, *args: Any) -> None:
        """Access log on stderr: request line and status only, token scrubbed."""
        try:
            line = "%s - [%s] %s" % (
                self.client_address[0],
                self.log_date_time_string(),
                format % args,
            )
            line = auth.redact_for_log(_escape_control(line), self.session_token)
            sys.stderr.write(line + "\n")
        except Exception:
            pass


def make_server(port: int, workspace: str | None) -> tuple[ThreadingHTTPServer, str]:
    """Bind 127.0.0.1:port and return (server, session_token) without serving.

    Port 0 selects an unused port; read it from `server.server_address[1]`.
    Raises OSError (or OverflowError for an out-of-range port) if bind fails.
    The caller runs `serve_forever()` and later `shutdown()` and `server_close()`.
    """
    token = auth.new_session_token()
    httpd = CryptServer(
        (BIND_ADDRESS, port),
        CryptRequestHandler,
        session_token=token,
        workspace=workspace,
    )
    return httpd, token


def serve(port: int = DEFAULT_PORT, workspace: str | None = None) -> NoReturn:
    """Serve the crypt on 127.0.0.1 until interrupted. Always exits the process."""
    try:
        httpd, _token = make_server(port, workspace)
    except (OSError, OverflowError) as exc:
        print(
            f"reliquary crypt: cannot bind port {port}: {type(exc).__name__}",
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(1)
    bound_port = httpd.server_address[1]
    print(f"http://{BIND_ADDRESS}:{bound_port}/", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    raise SystemExit(0)
