# Design Document

## Overview

The crypt is a local web dashboard over the Manifests and the Restore_Engine defined in `reliquary-core`. It never contains restore logic of its own: every byte it writes to a workspace goes through `restore.py`, and every byte it reads from the Store goes through `manifest.py` and `store.py`. The crypt has one shared rendering surface (a small set of static HTML/CSS/JS files and a handful of pure Python view-model functions) that is fed from two different sources: a live `http.server` process in Live_Mode, or pre-written JSON files in Export_Mode.

The Export_Mode page is the first thing a contest judge sees, so it also carries a Visitor_Guide: an introduction, a guided Story replayed from the exported data, a Glossary with plain-language term controls, and a footer. The design is in the section "First-time Visitor Guide (Requirement 27)". The Glossary is shown in both modes. The rest is Export_Mode only.

Three properties drive every design decision below:

1. **One restore implementation, thinly wrapped.** The crypt package calls `restore.preview` and `restore.restore` and nothing else touches a workspace file, a Blob, or a SHA-256 digest for restore purposes. This is a hard constraint from `structure.md` and from Requirement 10.4 and 20.4/20.5 of this spec.
2. **Truthful, identical rendering everywhere.** The same small set of pure Python functions turns a Manifest (or an exported JSON record built from one) into the text, labels, and badges the UI shows. Live mode and Export_Mode never diverge in what a given piece of data is allowed to say, because they call the same functions.
3. **Nothing dangerous reachable from a browser.** A random web page cannot read a Grave or trigger a Raise through a user's browser: Host and Origin checks, a per-run Session_Token, strict response headers, and a hard ceiling on what any API route can do (no delete, no file bytes, no overwrite) all apply before a single Store read or Restore_Engine call happens.

## Architecture

### Module layout

`structure.md` proposes `crypt/server.py` and `crypt/static/`. This design adds four small, one-purpose modules inside `crypt/` to keep the dependency direction clean and to make the pure logic (view rendering, redaction) directly testable with Hypothesis, the same way `detect.py` is pure in `reliquary-core`:

```
src/reliquary/crypt/
  __init__.py
  server.py     http.server handlers, routing, auth checks. Calls view.py, restore.py, manifest.py.
  export.py     Export_Builder: writes the Export_Site. Calls view.py, redact.py, manifest.py, store.py.
  view.py       Pure functions: Manifest/RestoreResult -> JSON-serializable view model (Grave, labels, badges).
  auth.py       Pure functions: Session_Token generation and comparison, Origin/Host matching, request validation.
  redact.py     Pure functions: Workspace_Prefix redaction over a view model.
  static/
    index.html
    css/theme.css
    js/api.js      fetch wrappers for Live_Mode, no-ops in Export_Mode
    js/data.js      reads embedded/exported JSON in Export_Mode
    js/terms.js     Term_Controls and the Term_Popover (Requirement 27)
    js/render.js    DOM rendering shared by both modes
    js/story.js     the guided Story and its browser-only replay, Export_Mode only (Requirement 27)
    js/app.js       mode selection, wiring, Raise flow
```

`view.py` and `redact.py` do no filesystem I/O and no network I/O; they take already-loaded Manifest data and return plain dicts ready for `json.dumps`. `auth.py` does no I/O either; it takes header values and the run's token and returns a decision. This mirrors `detect.py`'s purity and is what makes Properties 1-54 below practical to test without a server or a browser.

Dependency direction: `server.py` and `export.py` depend on `view.py`, `auth.py`, `redact.py`, `restore.py`, `manifest.py`, `store.py`. `view.py`, `auth.py`, `redact.py` depend on nothing in `reliquary` except `manifest.py`'s dataclasses (for type shapes) and the standard library. Nothing outside `cli.py` imports `crypt`.

```mermaid
graph TD
    cli[cli.py] --> server[crypt/server.py]
    cli --> export[crypt/export.py]
    server --> view[crypt/view.py]
    server --> auth[crypt/auth.py]
    server --> restore[restore.py]
    server --> manifest[manifest.py]
    export --> view
    export --> redact[crypt/redact.py]
    export --> manifest
    export --> store[store.py]
    view -.pure.-> view
    auth -.pure.-> auth
    redact -.pure.-> redact
```

### Request flow (Live_Mode)

```mermaid
sequenceDiagram
    participant Browser
    participant server as server.py
    participant auth as auth.py
    participant view as view.py
    participant manifest as manifest.py
    participant restore as restore.py

    Browser->>server: GET /api/graves?status=PARTIAL&limit=50
    server->>server: check Host header (Allowed_Host)
    alt Host not allowed
        server->>Browser: 403
    else
        server->>manifest: read_all(workspace)
        server->>view: to_grave_summaries(manifests, filters)
        server->>Browser: 200 JSON, Cache-Control: no-store
    end

    Browser->>server: POST /api/graves/<id>/raise  (X-Reliquary-Session-Token, Origin)
    server->>auth: validate(headers, body, run_token)
    alt invalid
        server->>Browser: 403 / 405 / 413 / 415 / 400
    else
        server->>restore: restore(event_id, paths, overwrite=False)
        restore->>manifest: append_restore_record
        server->>view: to_raise_response(result)
        server->>Browser: 200 JSON
    end
```

### Export flow

```mermaid
sequenceDiagram
    participant User
    participant cli as cli.py
    participant export as export.py
    participant manifest as manifest.py
    participant store as store.py
    participant view as view.py
    participant redact as redact.py

    User->>cli: reliquary crypt --export DIR
    cli->>export: build(dir, workspace, manifests_dir, redact_enabled)
    export->>export: check DIR: empty/new, has Export_Marker, or refuse
    export->>manifest: read_all(workspace) or read manifests_dir
    loop each Manifest
        export->>view: to_grave_detail(manifest)
        export->>store: blob_exists(digest) for each Captured_File
        export->>redact: apply(grave_detail) when enabled
        export->>export: write grave JSON file
    end
    export->>export: write list JSON, static assets, Export_Marker
    export->>User: print DIR, exported count, skipped count, redacted flag
```

## Components and Interfaces

### `server.py`

```python
ALLOWED_METHODS = {"GET", "POST"}
STATIC_ROUTE_PREFIX = "/static/"
API_ROUTES = {
    ("GET", "/api/graves"): handle_list_graves,
    ("GET", "/api/graves/{event_id}"): handle_grave_detail,
    ("POST", "/api/graves/{event_id}/preview"): handle_raise_preview,
    ("POST", "/api/graves/{event_id}/raise"): handle_raise,
}

def serve(port: int, workspace: str | None) -> NoReturn:
    """Bind 127.0.0.1:port, generate the run's Session_Token, print the URL, serve forever."""

class CryptRequestHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None: ...
    def do_POST(self) -> None: ...
    # Every method first checks the Host header (auth.host_is_allowed), rejects
    # methods outside ALLOWED_METHODS with 405, and sets the hardening headers
    # (Requirement 2) on every response before any route-specific logic runs.
```

Route handlers are thin: parse query/body, call `manifest.py`/`restore.py`, pass the result through `view.py`, write JSON. `handle_raise_preview` and `handle_raise` additionally run `auth.validate_post(headers, raw_body, run_token)` before touching `restore.py` (Requirement 12). No handler ever reads a Blob's bytes or a workspace file's bytes; the only byte-level thing a handler touches is `len(raw_body)` for the size cap.

Static file serving resolves `STATIC_ROUTE_PREFIX`-prefixed paths with `Path(static_root, requested).resolve()` and checks the result is still inside `static_root` (`is_relative_to`), rejecting with 404 otherwise (Requirement 3.5). The root route (`GET /`) renders `index.html` with a small embedded JSON blob substituted into a `<script>` tag: `{"mode": "live", "session_token": "...", "api_base": "/api"}`.

### `auth.py` (pure)

```python
def host_is_allowed(host_header: str | None, port: int) -> bool: ...
def origin_is_allowed(origin_header: str | None, port: int) -> bool: ...
def new_session_token() -> str:            # secrets.token_hex(32) or longer
def tokens_match(supplied: str | None, real: str) -> bool:   # hmac.compare_digest
def redact_for_log(line: str, token: str) -> str:  # defensive second check before logging

@dataclass
class PostValidationError:
    status: int           # 400, 403, 413, 415
    reason: str            # safe to show the user, never echoes body content

def validate_post(
    headers: Mapping[str, str], raw_body: bytes, run_token: str, port: int
) -> PostValidationError | dict:
    """Runs, in order: Origin check, Content-Type check, size check, Session_Token
    check, JSON parse, required-field check. Returns the parsed body dict on
    success. Every failure is a distinct, named PostValidationError and the
    function never returns a partially-validated body."""
```

`validate_post` is pure given its inputs (no filesystem, no socket), which is what makes Property 27 practical to test with generated header/body combinations without starting a real server.

### `view.py` (pure)

```python
@dataclass
class GraveSummary:
    event_id: str
    created_at: str
    command: str
    pattern_ids: list[str]
    status: str
    candidate_count: int
    captured_count: int
    skipped_count: int

@dataclass
class RecoverabilityEntry:
    path: str
    outcome: str
    outcome_reason: str | None
    label: str                 # exact text from Requirement 7.2-7.6
    reason_code: str | None    # set only when label is "Not captured"

@dataclass
class VerifiedBadge:
    text: str                  # "SHA-256 verified" | "NOT verified" | "not restored"
    css_class: str              # distinct per text

def to_grave_summary(m: Manifest) -> GraveSummary: ...
def to_grave_list(manifests: Iterable[Manifest | ManifestReadError], *, status: str | None, limit: int) -> dict: ...
    # {"graves": [...], "total": int, "errors": [{"path": ..., "reason": ...}]}
def to_grave_detail(m: Manifest, preview: RestoreResult | None) -> dict: ...
    # includes captured_files, skipped_files (with plain_label), restore_records,
    # recoverability (built from preview when given), status text/icon/class
def recoverability_label(outcome: str, outcome_reason: str | None, reason_code: str | None) -> str: ...
def verified_badge(verified: bool | None) -> VerifiedBadge: ...
def status_view(status: str) -> dict: ...   # {"label": ..., "icon": ..., "css_class": ..., "candle": ...}
def to_raise_preview(result: RestoreResult) -> dict: ...
def to_raise_response(result: RestoreResult) -> dict: ...
HONEST_STATEMENT = "Tested on kiro-cli 3.8.0 (V3) on Linux only"
```

`recoverability_label` is the single implementation of Requirement 7.2 to 7.6's mapping table:

| Outcome | Outcome_Reason | Label |
|---|---|---|
| `restored_verified` (predicted) | n/a | "Can be raised" |
| `refused_exists` | any | "Refused: a file already exists at the target" |
| any | `blob_missing` | "Cannot be raised: stored copy is missing" |
| any | `outside_workspace` | "Refused: target is outside the recorded workspace" |
| `failed` | `not_captured` | "Not captured" (plus the original Reason_Code) |

`status_view` is the single implementation of the Status-to-candle mapping in Requirement 15.3 and the exact-label/distinct-treatment rules in Requirement 5:

| Status | Label | Candle | CSS class |
|---|---|---|---|
| `PROTECTED` | "PROTECTED" | lit, steady | `status-protected` |
| `PARTIAL` | "PARTIAL" | guttering | `status-partial` |
| `NOT_PROTECTED` | "NOT PROTECTED" | extinguished | `status-not-protected` |
| `NOTHING_AT_RISK` | "NOTHING AT RISK" | unlit, no marker | `status-nothing-at-risk` |

`to_grave_detail` and `to_raise_response` never copy a Captured_File's bytes or a Blob's bytes into the returned structure; they only ever touch `path`, `size`, `digest`, counts, and the closed-set string fields already on the Manifest and RestoreResult dataclasses, which is what makes Property 14 ("no file content ever appears") hold by construction rather than by a late filter.

### `redact.py` (pure)

```python
WORKSPACE_PLACEHOLDER = "<workspace>/"

def apply(grave: dict, workspace_prefix: str) -> dict:
    """Returns a new dict with every string value in the fields listed in
    Requirement 19.2 run through replace_prefix; `command` is left untouched.
    Replacement only matches at a boundary (path separator, colon, space,
    quote or end of string), so a sibling path
    sharing a prefix's leading characters (e.g. workspace '/home/user' and
    sibling '/home/username') is not altered."""

def replace_prefix(text: str, prefix: str) -> str: ...
def command_mentions_prefix(command: str, prefix: str) -> bool: ...
```

`replace_prefix` is implemented as a boundary-aware substring replace: it finds every occurrence of `prefix`, keeps it only when the character immediately after it is `os.sep`, a colon, a space, a single, double or backtick quote, or the string ends there, and substitutes `WORKSPACE_PLACEHOLDER` only at those positions (without its trailing slash when the boundary is a colon, space or quote, which is kept). This single function backs Properties 49, 50 and 53.

### `export.py`

```python
EXPORT_MARKER_NAME = ".reliquary-export"

def build(
    dest: Path,
    *,
    workspace: str | None,
    manifests_dir: Path | None,
    redact_enabled: bool,
) -> ExportSummary: ...

@dataclass
class ExportSummary:
    dest: Path
    exported_count: int
    skipped_count: int
    redacted: bool
```

`build` first resolves and checks `dest` (refuses a non-empty directory without the Export_Marker, and refuses a `dest` that resolves inside the Store root), then reads Manifests (from the Store via `manifest.read_all` or from `manifests_dir`), converts each to a `view.to_grave_detail` dict (with `blob_present` computed per Captured_File via `store.blob_exists`, no preview call since there is no live Restore_Engine to ask), applies `redact.apply` unless disabled, and writes:

- `index.html` at the top of `dest`, with the config script content replaced by `{"mode":"export","data_base":"data"}` (no token). The other assets keep their `static/` folder: `static/css/theme.css` and `static/js/*.js`, because `index.html` links them under `static/`.
- `data/graves.json`: the list view shape of `view.to_grave_list` (all Graves, `errors` empty) plus the top-level keys `export_time`, `redacted` and `skipped_count`.
- `data/graves/<event_id>.json`: one file per exported Grave.
- `.reliquary-export`: the Export_Marker, holding the export time and a manifest of files `export.py` itself wrote (so a second run can remove only its own stale files, never anything else in `dest`).

### `cli.py` crypt subcommand

```python
def add_crypt_subcommand(subparsers) -> None:
    p = subparsers.add_parser("crypt")
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--workspace", default=None)
    p.add_argument("--export", dest="export_dir", default=None)
    p.add_argument("--no-redact", action="store_true")
    p.add_argument("--manifests-dir", default=None)

def run_crypt(args) -> int:
    if args.export_dir is None:
        if args.no_redact or args.manifests_dir:
            print("--no-redact and --manifests-dir require --export", file=sys.stderr)
            return 2
        server.serve(port=args.port or 8765, workspace=args.workspace)
        return 0
    if args.port is not None:
        print("--port does not apply to an export", file=sys.stderr)
        return 2
    summary = export.build(Path(args.export_dir), workspace=args.workspace,
                            manifests_dir=Path(args.manifests_dir) if args.manifests_dir else None,
                            redact_enabled=not args.no_redact)
    print(f"{summary.dest} graves={summary.exported_count} skipped={summary.skipped_count} redacted={summary.redacted}")
    return 0
```

All validation happens before any call into `server.py` or `export.py`, so a rejected combination never starts a server or writes a file (Requirement 20.2, 20.3).

### Static front end (`crypt/static/js/`)

`app.js` reads the embedded or exported config object (`{"mode": "live" | "export", ...}`) once at page load and passes it to `api.js`. In Live_Mode, `api.js`'s functions call `fetch` against `/api/...` and the Raise flow attaches the `X-Reliquary-Session-Token` header. In Export_Mode, the equivalent functions in `data.js` `fetch` the pre-written `data/graves.json` / `data/graves/<id>.json` files and the Raise control renders disabled; no function in Export_Mode ever issues a POST. `render.js` contains every DOM-building function (grave rows, detail view, badges, preview dialog) and is shared unchanged between both modes, since both modes feed it the same JSON shape produced by `view.py` and `export.py` respectively (Requirement 18.7).

#### DOM contract (moved from `index.html`)

Until Requirement 30 this text was an HTML comment of about 230 lines at the top of `static/index.html`. The hosted page is now clean, with no comment longer than 3 lines, so the contract is kept here, word for word. `tests/test_crypt_static.py` reads this fenced block (and the Requirement 30 amendments after it) to check that every id of the guide is named. The block describes the page as it was at task 15; where it says the plaque "overlaps the gate art" or places the brand line inside the plaque, the Requirement 30 amendments below govern.

```
DOM CONTRACT for js/api.js, js/data.js, js/render.js and js/app.js.
Keep this block aligned with the static front end section of design.md.
No inline script, no inline style, no external URLs. Asset paths are
relative: the Crypt_Server serves this page at "/" and the assets under
"/static/", so the links below start with "static/". An Export_Site must
therefore keep the assets under a "static/" folder next to index.html.

CONFIG
  script#reliquary-config (type application/json): the Crypt_Server replaces
  the text __RELIQUARY_CONFIG__ with {"mode":"live","session_token":"...",
  "api_base":"/api"}. In an Export_Site the placeholder stays or the exporter
  writes {"mode":"export","data_base":"data"}. If the text is not valid JSON
  or is still the placeholder, app.js treats the page as export mode and
  reads data/graves.json and data/graves/ID.json.
  body[data-mode]: app.js sets "live" or "export" once at startup.

STATIC LANDMARKS AND TEXT (do not rebuild, only show or hide)
  a.skip-link                 skip to main content
  header#site-header          banner and Intro_Plaque, inside div.hero; contains h1#app-title,
                              p#app-intro, the figures and the legend
  div.hero                    graveyard hero, inside div.shell below the export
                              banner. Holds div.crypt-banner and header#site-header:
  div.crypt-banner [aria-hidden]  decorative night sky: span.hero-stars, span.banner-moon,
                              span.hero-fog (top, mid, low) and an inline svg.hero-art
                              (wrought-iron gate, pillars, trees, tombstones). No text.
  section#hero-plaque [hidden] role region, aria-label "Summary of recorded commands",
                              the stone plaque hung on the gate. ul#hero-figures holds
                              four li.hero-figure (data-figure commands, files, raised,
                              not-protected), each real text from hero.hero_text
                              (span.fig-num, span.fig-label). Shown only when the data
                              has the four strings. li.fig-alarm for NOT PROTECTED
                              above zero, li.fig-calm at zero.
  details#legend              static candle legend, text for every Status, collapsed by
                              default (no open attribute)
  div#export-banner [hidden]  export mode only, the first element inside
                              div.shell, above the moon header and the h1. It
                              has no dismiss control and is never hidden once
                              shown. p#export-banner-text holds banner_text from
                              data/graves.json verbatim (a fixed fallback for an
                              older export), one short line. The export time and the redaction
                              statement are not in the banner: p#footer-export-meta in the page
                              footer holds them (Requirement 28.3). Live mode never shows it.
  div.fog [aria-hidden]       decorative fog layers behind the page, fixed,
                              no text, no pointer events. First child of body
                              after the sprite.
  main#main (tabindex -1)     holds the two views below, only one visible
  footer#site-footer          holds p#honest-statement (always visible)

LIST VIEW  section#list-view
  div.list-bar > h2#list-heading and form#filter-form (slim bar)
  form#filter-form > select#status-filter (listen for change; also call
      preventDefault on the form submit event, no inline handlers exist)
      option values: "" (all), PROTECTED, PARTIAL, NOT_PROTECTED, NOTHING_AT_RISK
  p#list-count (role status)  "shown N of total" text, empty when N equals total
  p#loading [hidden]          loading text
  p#list-empty [hidden]       static empty state, toggle hidden only
  ul#grave-list               one li.grave per Grave
  div#list-errors-wrap [hidden] > ul#list-errors: one li.unreadable per bad
      Manifest, with span.unreadable-path and span.unreadable-reason
  div#load-errors [hidden] role alert > ul#load-error-list: export mode, one
      li per file that failed to load, naming the file

DETAIL VIEW  section#detail-view [hidden]
  nav#detail-nav > button#back-button
  div#detail-vault.vault      the opened crypt, takes the Status class from render.js.
                              div#vault-candles [aria-hidden] holds two span.vault-candle
                              slots that render.js fills with candles. div.vault-frame
                              (arched stone opening) holds span.vault-keystone [aria-hidden] and
                              span#vault-arch-candle [aria-hidden] (header candle, render.js fills it),
                              h2#detail-heading.vault-title (span.engraving with the short
                              command and span.plain-term), p#detail-epitaph,
                              div#detail-status and the file list. div.vault-steps [aria-hidden]
                              is the threshold.
  h2#detail-heading (tabindex -1, receives focus when the view opens)
  p#detail-epitaph [hidden]   the epitaph line from view.py, engraved italic
  div#detail-status           status panel: div.status-panel.STATUS_CLASS
  dl#detail-meta              command, pattern ids, event id, time, workspace,
                              git root, effective cwd
  div#detail-warnings [hidden] manifest warnings, ul of li.warning
  dl#detail-counts            candidates, captured, skipped counts
  ul#captured-list            inside the vault: li.file-item.file-row per captured file with
                              svg.glyph (role img, aria-label equal to the outcome text, use
                              href glyph-KEY), div.file-main (code.file-path, span.file-meta,
                              code.digest short form with the full digest in title) and
                              span.glyph-text (the outcome text) with class glyph-KEY. KEY is
                              glyph with dashes: can-raise, refused-exists, not-captured,
                              restored-verified, restored-not-verified, failed, unknown.
  ul#skipped-list             li.file-item per skipped file
  p#skipped-empty [hidden]    optional empty text
  ul#recoverability-list      li.file-item per previewed file
  p#can-raise-count           "N files can be raised" text
  button#raise-button         the Raise control (type button); set disabled and
                              aria-disabled when there are zero captured files
                              or in export mode
  p#raise-note                text explaining a disabled Raise control
  p#head-note-export [hidden] export mode only: head_note_export from the data
  div#restore-records         one div.restore-record per Restore_Record
  p#restore-empty [hidden]    "no restore has been recorded" text
  p#ignored-files-note        static text, always visible

RAISE DIALOG  dialog#raise-dialog (opened with showModal). render.js gives it the Status class of
                              the Grave. div.dialog-head holds span#raise-candle [aria-hidden]
                              (decorative candle), h2#raise-dialog-title.dialog-title (engraved,
                              span.engraving and span.plain-term) and div#raise-grave-status (chip).
  p#raise-dialog-desc
  p#raise-overwrite-note      replace textContent with the view text
  p#raise-counts              restorable and refused counts
  div#raise-head-block [hidden]  p#raise-head-explanation holds head_explanation
                              verbatim, shown only when the data has it. Text
                              only: the crypt has no overwrite or replace control.
  ul#raise-entries            li.raise-entry per file, data-path on the li,
                              an input type checkbox (checked when the entry
                              is in default_selected) with a label, plus
                              span.recover-label and span.outcome-reason
  p#raise-nothing [hidden]    "nothing would be restored" text, toggle hidden
  p#raise-status              in flight text, role status
  div#raise-warnings [hidden] ul of li.warning (recorded false, hash mismatch)
  div#raise-ghost-slot [hidden] aria-hidden  decorative and text free, inside the dialog so it is
                              in the top layer above the backdrop. render.js puts span.ghost here
                              as soon as a Raise result with response.ghost true is shown, and
                              removes it again (when the rise ends, on a timer, or on Close).
  ul#raise-results [hidden]   per file results after a Raise, li.raise-result:
                              div.result-path (span.file-path), then div.result-detail
                              (span.outcome, span.outcome-reason, span.badge), then p.badge-note
  button#raise-confirm        starts disabled; disabled while in flight; hidden when done
  button#raise-close          Cancel; hidden when done
  button#raise-done           Close, hidden until the Raise has finished, then the only action
                              and the focus target; focus returns to #raise-button

LIVE REGION
  div#live-region (role status, aria-live polite, visually hidden): set
  textContent to the Raise summary announcement.

CLASSES USED WHEN BUILDING DOM (all styled in css/theme.css)
  Status:  status-protected status-partial status-not-protected
           status-nothing-at-risk (from the view model css_class). Put the class
           on li.grave, div.status-panel and span.status-chip. Chip markup:
           span.status-chip.STATUS_CLASS > svg.icon.status-icon > use, then
           span.status-label with the exact label text. Icon id is
           "icon-" plus the css_class without its "status-" prefix:
           icon-protected, icon-partial, icon-not-protected,
           icon-nothing-at-risk. Also put data-status on li.grave.
  Time:    every timestamp is a time element built by js/time.js (class
           local-time): local time plus zone abbreviation as text, the raw value
           in datetime and title, and a visually hidden sentence with the raw
           value. An unparsable value is shown as recorded (local-time-raw).
  Candle:  span.grave-candle [aria-hidden] > span.candle-smoke, .candle-flame,
           .candle-wick, .candle-wax. First child of li.grave and of
           div.status-panel. Its look follows the Status class of the parent.
  Epitaph: p.epitaph (engraved italic) from the epitaph field, per Grave card.
  Card:    li.grave.stone-h1 to stone-h5 (data-event-id, data-status; the height
           class is a hash of the Event_Id), div.grave-head holding the status chip,
           h3.grave-title > a.grave-open.grave-command (href "#/grave/EVENT_ID", the
           short command as text, title is the full command, aria-label has the
           short command, the Status label and the full command), p.grave-event.digest
           ("Event ID", small and muted), dl.grave-meta, div.meta-item, ul.pattern-ids >
           li.pattern-id, ul.grave-counts > li.count > span.count-label and
           span.count-value, p.candle-text, p.epitaph, and decorative aria-hidden
           spans: span.grave-weeds, span.grave-fog and, for NOT_PROTECTED only,
           span.grave-crack
  Detail:  ul.reason-list > li.reason-item > span.reason-code and
           span.reason-message, div.not-protected-notice, ul.file-list,
           li.file-item, code.file-path, span.file-meta, code.digest,
           span.skip-label, span.file-note (export stored copy label),
           span.replaced-label (restore entry that replaced a file identical to
           the last commit), span.head-label (comparison with the last commit),
           p.statement (fixed statements), span.plain-term, .muted, .mono
  Recover: span.recover-label with one of recover-can (can be raised),
           recover-refused (refused_exists, outside_workspace),
           recover-blocked (blob_missing, not_captured and anything else)
  Badges:  span.badge.badge-verified, .badge-not-verified, .badge-not-restored
           (chosen from verified true, false, null). Markup: svg.icon > use
           with href icon-verified, icon-not-verified or icon-not-restored,
           then span.badge-text with the exact badge text. Follow each badge
           group with p.badge-note "SHA-256 verifies file bytes only".
  Alerts:  div.alert (errors), li.warning or p.warning (warnings). Start
           their text with a word such as "Error" or "Warning" so meaning
           never depends on color.
  Buttons: button.btn, plus .btn-primary for Raise and confirm.

FIRST-TIME VISITOR GUIDE (task 15, Requirement 27). The copy comes from the Guide_Data of
data/graves.json (written by view.py) and this file holds none of it. Every id below is hidden by
default and shown by render.js only when the data has the part it feeds.
  STRUCTURE CHANGE: header#site-header (class site-header plaque) now sits inside div.hero,
  directly after div.crypt-banner, and is the Intro_Plaque: solid, drawn over the gate art.
  section#hero-plaque (the four figures) sits inside it after the strip. details#legend and the
  noscript stay in it.
  INTRO PLAQUE (export mode only)
    p#brand-line            brand line above the h1 (the kicker, "Reliquary")
    h1#app-title            live mode keeps its static text, export mode sets intro.heading
    p#app-intro             live text, hidden in export mode when the data has an intro
    p#intro-subline         intro.subline
    p#intro-recorded        intro.recorded_on
    div#intro-actions > button#try-demo   a real button, shown only when story is not null
                            and p#try-walk under it, the "N step walk" line from story.walk_text
    ol#how-strip            one li.how-step per step: span.how-title and p.how-body
  STORY  section#story (role region, aria-labelledby story-step-heading), first child of
    section#list-view:
    p#story-counter ("Step i of n"), button#story-close, h3#story-step-heading (tabindex -1),
    div#story-body holding div#story-result (p#story-result-text, p#story-result-note),
    div#story-text (paragraphs and the command), div#story-manifest (dl#story-parts,
    ul#story-files), div#story-restore (dl#story-restore-facts, p#story-restore-note) and
    div#story-replay (button#story-replay-button, p#story-replay-notice, div#story-ghost-slot
    [aria-hidden], ol#story-replay-list, p#story-replay-done); then nav.story-nav with
    button#story-back (hidden on step 1), button#story-next and button#story-finish (hidden until
    the last step, where it replaces Next and moves focus to h2#glossary-heading, tabindex -1).
    The blocks are shown one at a time by story.js.
    li.grave.story-highlight with aria-current and span.story-tag marks the headstone.
  SCOPE  div.list-count-row holds p#list-count (role status) and button#scope-toggle.
  WORDS AND TERMS
    section#glossary (aria-labelledby glossary-heading) > h2#glossary-heading and
    dl#glossary-list: div.gloss-item > dt#gloss-term-KEY and dd#gloss-def-KEY, shown in both modes.
    span[data-term="KEY"] marks a static Glossary_Term. terms.js turns it into
    button.term-btn[type=button] with aria-describedby gloss-def-KEY and aria-expanded, only
    outside a, button, summary, option, label and headings. span[data-gloss="KEY"] (headings) and
    status chips and the NOT PROTECTED figure carry only title and aria-describedby, no control.
    span#term-hint ("Definition available", visually hidden, in section#glossary) is named by every
    control's aria-describedby. div#term-popover (hidden, aria-hidden) is the
    last child of body, and terms.js moves it into an open dialog so it shows above the backdrop.
  FOOTER  p#footer-source, p#footer-video, p#footer-export-meta (export time and redaction
    statement, export mode only, plain text, no hyperlink), section#footer-install >
    h2#footer-install-heading and ol#footer-install-list (li > code.cmd and span.cmd-note),
    then p#honest-statement as before.

Script order (all deferred): api.js, data.js, time.js, terms.js, render.js, story.js, app.js.

HIDING: use the hidden attribute only. Never use inline style.
```

## Data Models

### Allowed_Host / Allowed_Origin

```python
def allowed_hosts(port: int) -> set[str]:
    return {f"127.0.0.1:{port}", f"localhost:{port}"}

def allowed_origins(port: int) -> set[str]:
    return {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
```

### Theme palette (engraved stone, candlelight)

Defined once in `theme.css` as CSS custom properties and mirrored in a small Python table used only by the contrast-ratio test (Property 37); the hex values below are starting points to be tuned, by that automated test, to meet the stated WCAG thresholds before this feature ships:

| Token | Hex | Used for |
|---|---|---|
| `--stone-bg` | `#17171b` | page and card background |
| `--parchment-text` | `#f1e9d8` | body text |
| `--candle-protected` | `#7fd48a` | PROTECTED accent, icon, border |
| `--candle-partial` | `#e8b44d` | PARTIAL accent, icon, border |
| `--candle-out` | `#e2655b` | NOT_PROTECTED accent, icon, border |
| `--candle-unlit` | `#8a8a93` | NOTHING_AT_RISK accent, icon, border |
| `--focus-ring` | `#f1e9d8` | focus indicator |

### Grave list response

```json
{
  "graves": [
    {"event_id": "01J8...", "created_at": "2026-11-30T16:40:12Z", "command": "git clean -fdx",
     "pattern_ids": ["git_clean"], "status": "PARTIAL",
     "candidate_count": 2, "captured_count": 1, "skipped_count": 1}
  ],
  "total": 1,
  "errors": []
}
```

### Grave detail response (Live_Mode; Export_Mode writes the same shape to disk)

```json
{
  "event_id": "01J8...", "created_at": "...", "command": "...", "pattern_ids": ["git_clean"],
  "workspace": "<workspace>/", "git_root": "<workspace>/", "effective_cwd": "<workspace>/",
  "status": {"value": "PARTIAL", "label": "PARTIAL", "icon": "guttering-candle", "css_class": "status-partial"},
  "status_reasons": [{"code": "too_large", "message": "...", "detail": "vendor/dump.sql"}],
  "warnings": [],
  "captured_files": [{"path": "notes/todo.md", "size": 42, "digest": "9f86..."}],
  "skipped_files": [{"path": "vendor/dump.sql", "reason_code": "too_large", "plain_label": "too large to capture"}],
  "restore_records": [],
  "recoverability": [
    {"path": "notes/todo.md", "outcome": "restored_verified", "outcome_reason": null, "label": "Can be raised"}
  ],
  "can_be_raised_count": 1,
  "honest_statement": "Tested on kiro-cli 3.8.0 (V3) on Linux only"
}
```

### Export metadata (per export run, included in `data/graves.json`)

```json
{"export_time": "2026-11-30T17:00:00Z", "redacted": true, "graves": [ ... ], "total": 1}
```

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system, essentially a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

The prework identified many acceptance criteria that are different facets of one underlying rule (for example, the five Status-presentation rules in Requirement 5 and the candle mapping in Requirement 15.3 are all facets of the single `status_view` table, and the four recoverability-label rules in Requirement 7 are branches of one pure function). The properties below consolidate those facets so each property exercises a distinct function or code path.

**`server.py` (routing and security, tested with a lightweight in-process HTTP client, no real socket needed for most)**

### Property 1: Host header gates every request

*For any* request whose `Host` header is not in `allowed_hosts(port)`, the server responds 403 and performs no Manifest read and no Restore_Engine call.

**Validates: Requirements 2.1**

### Property 2: Only GET and POST are ever accepted

*For any* HTTP method string outside `{GET, POST}`, every route responds 405; *for any* route and the method(s) it does not implement among `{GET, POST}`, it also responds 405 rather than a route-specific error.

**Validates: Requirements 2.2, 2.3**

### Property 3: Hardening headers are present on every response

*For any* request, allowed or rejected, the response includes `X-Content-Type-Options: nosniff` and a `Content-Security-Policy` restricting script/style/image/font sources to same-origin with no framing, includes no `Access-Control-Allow-Origin` header, and every response from an `/api/` route additionally includes `Cache-Control: no-store`.

**Validates: Requirements 2.4, 2.5, 2.6**

### Property 4: Static file serving cannot escape `static/`

*For any* requested path under `/static/`, including ones containing `..`, URL-encoded traversal sequences, or an absolute path, the server resolves the final path and responds 404 unless that path is inside `static_root`; no file outside `static_root` is ever opened.

**Validates: Requirements 3.5**

### Property 5: Content-Type matches the file extension

*For any* file with one of the extensions `.html`, `.css`, `.js`, `.json`, `.svg`, `.png`, the response `Content-Type` matches that extension's fixed mapping.

**Validates: Requirements 3.6**

### Property 6: Port selection is honored

*For any* requested port in `0..65535`, the server listens on that port when nonzero, and selects and reports an unused port when the request is `0`; the printed URL always names the port the socket actually bound.

**Validates: Requirements 1.4, 1.5**

### Property 7: Grave list respects ordering, workspace scope, status filter, and limit bounds

*For any* set of Manifests with randomized `created_at`, `status`, and `workspace`, `to_grave_list` (fed by `read_all`) returns them newest-first; restricting to a given workspace returns exactly the Manifests recorded under that workspace, and omitting the workspace returns the union of every workspace; restricting to a given Status returns exactly the matching subset; any requested `limit` is clamped to `[1, 500]` with a default of 50, the number of returned Graves never exceeds that clamped limit, and the returned `total` always equals the true count of Manifests matching the workspace/status filters regardless of the limit.

**Validates: Requirements 4.1, 4.3, 4.4, 4.5, 4.6, 4.7**

### Property 8: A corrupted Manifest is reported, not fatal, in the list

*For any* set of Manifest files where some are well-formed and some are unreadable or unparsable, `to_grave_list` returns one error entry (path and reason) for each bad file and one Grave for every good file, in the same request.

**Validates: Requirements 4.8**

### Property 9: Grave lookup is faithful and unknown ids are reported by name

*For any* Event_Id that matches a Manifest, every endpoint that takes an Event_Id (`show`, preview, raise) operates on data equal to `manifest.read(event_id)`; *for any* Event_Id that is malformed or matches no Manifest, every such endpoint responds 404 with a JSON error naming that exact Event_Id and performs no Restore_Engine call.

**Validates: Requirements 6.7, 6.8, 13.3**

### Property 10: Recoverability is always previewed without overwrite

*For any* Grave detail request, the server's call into `restore.preview` always passes `overwrite=False`, regardless of any client-supplied value.

**Validates: Requirements 7.1**

### Property 11: Recoverability labeling is total and exact

*For any* `(outcome, outcome_reason, reason_code)` combination drawn from the closed sets defined in `reliquary-core`, `recoverability_label` returns one of these labels, and the five design labels map as in the table (combinations the real restore engine can emit but the table does not name get their own plain labels), every combination produces a non-empty label, and the "Not captured" label is returned if and only if `outcome_reason == "not_captured"`, in which case the original Reason_Code is included.

**Validates: Requirements 7.2, 7.3, 7.4, 7.5, 7.6**

### Property 12: The "can be raised" count matches the tally

*For any* list of recoverability entries, `can_be_raised_count` equals the number of entries whose label is exactly "Can be raised".

**Validates: Requirements 7.8**

### Property 13: No file content ever appears in a crypt output

*For any* Captured_File with arbitrary (including large, binary, or unicode) byte content, that content never appears as a substring of a grave-list response, a grave-detail response, a preview or raise response, a 500 error body, or an access log line.

**Validates: Requirements 8.1, 8.2, 8.3**

### Property 14: Raise preview faithfully reflects `restore.preview` and never mutates

*For any* selection and any RestoreResult `restore.preview` would return for it, `to_raise_preview` returns exactly that result's entries (path, outcome, outcome_reason) unchanged, plus the fixed "Existing files will not be overwritten" statement and counts of restorable versus refused entries that equal the actual tally of those entries; the preview call itself writes no file, no Blob, and no Restore_Record.

**Validates: Requirements 9.2, 9.4**

### Property 15: Default raise selection is exactly the restorable subset

*For any* set of preview entries, the client's initial selection state equals the subset whose predicted outcome is `restored_verified`, no more and no less.

**Validates: Requirements 9.5**

### Property 16: Confirm enablement tracks selection restorability

*For any* selection of preview entries, the confirm action is enabled if and only if at least one selected entry has predicted outcome `restored_verified`; otherwise it is disabled and the "nothing would be restored" text is shown.

**Validates: Requirements 9.8**

### Property 17: Raise always forces Overwrite_Flag false

*For any* JSON value supplied in a raise request body's `overwrite` field, including `true`, a string, a number, or omission, the server's call into `restore.restore` always passes `overwrite=False`; *for any* value other than the JSON literal `false`, the server instead responds 400 and makes no Restore_Engine call before that value is even considered for the call.

**Validates: Requirements 10.1, 10.2, 10.3**

### Property 18: Raise response mirrors the engine result unchanged

*For any* RestoreResult returned by `restore.restore`, `to_raise_response` reproduces its `outcome`, `outcome_reason`, `verified`, `summary`, `all_selected_verified`, and `recorded` values unchanged for every entry.

**Validates: Requirements 10.5**

### Property 19: No crypt request sequence ever shrinks the Store

*For any* sequence of GET requests, raise previews, and raises against a fixed Store, the set of Manifest and Blob files present on disk never loses a member; the only new file any such sequence can cause is an appended Restore_Record.

**Validates: Requirements 10.6**

### Property 20: Verified-badge rendering is total and exact

*For any* of the three `verified` states (`true`, `false`, `null`), `verified_badge` returns exactly one of `"SHA-256 verified"`, `"NOT verified"`, `"not restored"` respectively, each with a distinct `css_class`, and every rendered badge is shown together with the fixed "SHA-256 verifies file bytes only" statement.

**Validates: Requirements 11.1, 11.2, 11.3, 11.4, 11.5**

### Property 21: Warnings appear exactly when triggered

*For any* RestoreResult, the "may not be recorded" warning is rendered if and only if `recorded` is `false`, and the hash-mismatch warning is rendered if and only if at least one entry has outcome `restored_hash_mismatch`.

**Validates: Requirements 11.7, 11.8**

### Property 22: A completed raise always announces and reloads

*For any* RaiseResponse, the client issues exactly one ARIA live announcement whose text is derived from the response's summary, and exactly one follow-up grave reload request, regardless of the response's content.

**Validates: Requirements 11.9**

**`auth.py` (pure, tested with generated header/body combinations, no real socket)**

### Property 23: Session tokens are strong and distinct

*For any* number of calls to `new_session_token`, every returned token decodes to at least 32 bytes of entropy and no two returned tokens are equal.

**Validates: Requirements 12.1**

### Property 24: The session token leaks nowhere but the root page

*For any* sequence of requests to any route other than `GET /`, and for any access log line the server writes for any request, the run's Session_Token value never appears as a substring of a response body, a response header, a URL, or a log line.

**Validates: Requirements 12.3, 13.5**

### Property 25: Token comparison is exact

*For any* two token strings, `tokens_match` returns `true` if and only if they are equal, including when lengths differ or either is empty.

**Validates: Requirements 12.5**

### Property 26: Both authenticated POST routes enforce identical gating, in order

*For any* POST request to the preview route or the raise route, `validate_post` rejects it with 403 when the `Origin` header is missing or is not an Allowed_Origin, with 415 when `Content-Type` is not `application/json`, with 413 when the body exceeds 1 MiB, with 403 when the Session_Token is missing or does not match (via `tokens_match`), and with 400 when the body is not valid JSON or is missing a required field; the gating behavior and ordering are identical for both routes, and a request that fails any check never reaches `restore.py`.

**Validates: Requirements 12.6, 12.7, 12.8, 12.9, 12.10, 12.11, 12.12**

### Property 27: Non-string paths are rejected before any engine call

*For any* preview or raise request body where an entry of the requested-paths list is not a JSON string (a number, object, list, or null), the server responds 400 and performs no Restore_Engine call.

**Validates: Requirements 13.4**

### Property 28: An unhandled exception degrades one request, not the server

*For any* route handler forced to raise an arbitrary exception while handling a request, the response is 500 with a JSON error naming only the exception's class name, and a subsequent, unrelated request still receives a normal response.

**Validates: Requirements 13.1**

**`view.py` (pure rendering, shared by Live_Mode and Export_Mode)**

### Property 29: Status rendering is exact, distinct, and reserves favorable language

*For any* of the four Status values, `status_view` returns the exact label text equal to the Status value (with `NOT_PROTECTED` rendered as "NOT PROTECTED"), a candle state and CSS class that are mutually distinct across all four values, and the rendered output never contains the words "protected" or "safety net" for any Status other than `PROTECTED`; *for any* Status_Reason list attached to a non-`PROTECTED` Grave, every reason is present in the rendered detail view, and for `NOT_PROTECTED` specifically the fixed "no files from this command can be relied on" notice is also present.

**Validates: Requirements 5.1, 5.2, 5.3, 5.4, 5.5, 5.7, 5.8, 15.3**

### Property 30: Grave detail rendering is complete and counts are consistent

*For any* Manifest, `to_grave_detail` includes the command, pattern_ids, event_id, created_at, workspace, git_root, effective_cwd, status, status_reasons, warnings, one entry per Captured_File (path, size, digest), one entry per Skipped_File (path, reason_code, a non-empty plain-language label distinct per code), and the Restore_Records newest-first with their fields; the displayed captured-count plus skipped-count always equals the displayed candidate-count.

**Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5**

### Property 31: Metaphor terms are paired with their plain meaning at first use

*For any* rendered view, the first occurrence of "Grave", "Raise", or "Crypt" in that view's text is immediately followed by its plain-language pairing ("destructive command", "restore files", "recorded commands" respectively).

**Validates: Requirements 15.2**

### Property 32: The honesty statement is on every view

*For any* rendered grave list, grave detail, or export banner, the output text includes the exact statement "Tested on kiro-cli 3.8.0 (V3) on Linux only".

**Validates: Requirements 16.1**

### Property 33: No em dash or en dash in anything the UI emits

*For any* static asset file, any server-generated message string, and the CLI's `--help` text, scanning the text for the characters U+2014 (em dash) and U+2013 (en dash) finds none; a scanner forced against text containing either character correctly flags it, confirming the check is not vacuous.

**Validates: Requirements 16.5, 20.6**

### Property 34: No out-of-scope reference in anything the UI emits

*For any* static asset file and any server-generated message string, scanning the text for "Wet Ink", "team policy", "central audit", and "other agents" (case-insensitively) finds none.

**Validates: Requirements 16.6**

### Property 35: Reduced-motion rendering preserves information and controls

*For any* Grave data, the set of text content and the set of interactive controls present in the themed render and in the reduced-motion render are identical; only decorative classes and animation-only elements differ.

**Validates: Requirements 15.5**

### Property 36: The defined palette meets its contrast thresholds

*For all* four Status accent colors against `--stone-bg`, the computed WCAG contrast ratio is at least 3 to 1, `--parchment-text` against `--stone-bg` is at least 4.5 to 1, and `--focus-ring` against `--stone-bg` is at least 3 to 1.

**Validates: Requirements 14.1, 14.3**

**`export.py`**

### Property 37: Export site structure is complete for any manifest set

*For any* set of source Manifests, the Export_Site contains the copied static assets, exactly one `data/graves/<event_id>.json` per exported Grave, one `data/graves.json` listing all of them with the export time and the redaction flag, and the Export_Marker.

**Validates: Requirements 17.2, 17.6**

### Property 38: Exported Grave data is field-faithful, modulo redaction and source

*For any* Manifest, the exported Grave JSON's fields equal `view.to_grave_detail`'s output for that Manifest with `redact.apply` applied exactly as Requirement 19 specifies; restricting the source to `--manifests-dir` or to `--workspace` changes which Manifests are read, never how each one is converted.

**Validates: Requirements 17.4, 17.7, 17.8, 19.7**

### Property 39: Exported blob-presence flags reflect the Store at export time

*For any* Store state where some Blobs referenced by Captured_Files are present and some are absent, each exported Captured_File's `blob_present` flag equals `store.blob_exists` for that digest at the moment of export.

**Validates: Requirements 17.5**

### Property 40: An unsafe export destination is always refused before any write

*For any* destination directory that exists, is non-empty, and lacks the Export_Marker, or that resolves inside the Store root, `export.build` writes zero files, reports the problem to stderr naming the directory, and returns a non-zero-indicating result.

**Validates: Requirements 17.9, 17.13**

### Property 41: A second export converges exactly to the current manifest set

*For any* two successive exports into the same marked directory with different manifest sets, the directory's contents after the second export contain exactly the files corresponding to the second run's manifest set plus the shared static assets and marker; no file written only by the first run remains, and no file outside the Export_Builder's own output is touched.

**Validates: Requirements 17.10**

### Property 42: A corrupted Manifest is reported, not fatal, during export

*For any* set of Manifest files where some are unreadable or unparsable, `export.build` exports every well-formed Manifest, skips each bad one, reports its path and reason to stderr, and continues.

**Validates: Requirements 17.11**

### Property 43: Export never mutates the Store

*For any* export run, with any combination of filters and redaction setting, every file under the Store root is byte-identical before and after the run.

**Validates: Requirements 17.12**

### Property 44: Export completion summary is accurate

*For any* completed export, the printed destination, exported count, skipped count, and redaction flag each equal the actual values produced by that run.

**Validates: Requirements 17.14**

**Crypt_UI, Export_Mode (static JS, tested against generated JSON fixtures with a lightweight DOM)**

### Property 45: Export-mode rendering is always read-only and self-describing

*For any* Grave rendered in Export_Mode, the Raise control carries the `disabled`/`aria-disabled` attribute together with the fixed note directing the viewer to the CLI or MCP server, the persistent banner states the export time and the redaction flag from the loaded metadata, each Captured_File shows "Stored copy present at export time" or "Stored copy missing at export time" matching its `blob_present` flag together with the fixed "target location was not checked" statement, and no loaded JSON file anywhere contains a Session_Token-shaped value.

**Validates: Requirements 18.2, 18.3, 18.4, 18.6**

### Property 46: Mode selection renders the correct code path

*For any* embedded config value of `"live"` or `"export"`, the shared rendering code reads from the Crypt_API in the former case and from the exported JSON files in the latter, and never the other way around.

**Validates: Requirements 18.7**

### Property 47: Missing or corrupt exported data is isolated client-side

*For any* set of exported JSON files where some are missing or fail to parse, the Export_Mode UI shows one error naming each bad file and still renders every Grave whose file loaded successfully.

**Validates: Requirements 18.8**

**`redact.py` (pure, tested with generated paths and prefixes)**

### Property 48: Redaction substitutes every occurrence in scope, and nowhere else, at a boundary

*For any* Grave view model whose in-scope fields (`workspace`, `git_root`, `base_cwd`, `effective_cwd`, the raw cwd fields, every Status_Reason's `detail`/`message`, every warning, and every path in Captured_Files, Skipped_Files, and Restore_Entries) contain the Workspace_Prefix, `redact.apply` replaces every such occurrence with the Workspace_Placeholder, leaves every occurrence of the prefix outside the `command` field with none remaining, and leaves unchanged any sibling path that shares the prefix's leading characters but diverges before the next path separator (so a prefix `/home/user` never alters `/home/username/file`).

**Validates: Requirements 19.2, 19.5, 19.9**

### Property 49: The `command` field is always left exactly as recorded

*For any* Grave view model and any Workspace_Prefix, `redact.apply`'s output `command` field is byte-identical to the input's `command` field, whether or not it contains the prefix.

**Validates: Requirements 19.3**

### Property 50: The redaction note is printed if and only if the command contains the prefix

*For any* Manifest, `command_mentions_prefix` returns `true` if and only if the `command` field contains that Manifest's Workspace_Prefix as a substring, and `export.build` prints the stderr note for exactly the Manifests where this holds.

**Validates: Requirements 19.4**

### Property 51: Disabling redaction leaves every field unchanged and always warns

*For any* Grave view model, exporting with `redact_enabled=False` produces output equal to the unredacted input in every field, and the export always prints the "contains absolute workspace paths" warning to stderr exactly once per run.

**Validates: Requirements 19.6**

### Property 52: Distinct manifests' prefixes never cross-contaminate

*For any* two Manifests with different Workspace_Prefix values exported in the same run, redacting the first never substitutes using the second's prefix and vice versa.

**Validates: Requirements 19.8**

**`cli.py` crypt subcommand**

### Property 53: Invalid option combinations are rejected before any side effect

*For any* invocation supplying `--no-redact` or `--manifests-dir` without `--export`, the CLI prints an error naming the offending option, exits non-zero, and starts no server; *for any* invocation supplying `--port` together with `--export`, the CLI prints an error, exits non-zero, and `export.build` is never called.

**Validates: Requirements 20.2, 20.3**

## First-time Visitor Guide (Requirement 27)

Owner feedback: a judge who opens the demo page must understand the product and be able to click through a use case just as easily. This section adds the Visitor_Guide on top of the existing crypt. It changes `view.py`, `export.py`, the static front end and the tests. It does not change `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py` (Requirement 27.55).

### Decisions

1. **The Story and the introduction are Export_Mode only. The Glossary is in both modes.** The introduction says "Below is a read-only replay of real recorded Kiro trials", and Step 1 says "in this recorded trial the agent was asked". Both are false for a developer's own Store. Showing them in Live_Mode would break the honest-claims rule. The owner's note that the replay stays labeled as a replay in Live_Mode is met by construction: Live_Mode has no replay, and the live Raise control is untouched. If a later version wants a replay in Live_Mode it needs wording that does not claim a Kiro trial. The Glossary is plain help that is true for any Store, so it ships in both modes.
2. **The Story is a pure function of the exported Grave detail.** `view.build_story(details)` takes the Grave detail dicts that the Export_Builder has already redacted, so redaction is inherited, and a test can recompute the Story from `data/graves/<id>.json` alone (Requirement 27.20). `view.py` stays pure and does no I/O.
3. **One additive field.** `_restore_record_view` gains `replace_committed` (a bool read from `RestoreRecord.replace_committed`, which exists in `manifest.py` already). Nothing is removed or renamed. The hosted `demo-site/` must be re-exported to carry it (see Rollout).
4. **The Try_Button comes before the How_It_Works_Strip in document order.** The owner listed the strip first. At 390 by 844 the stacked strip is about 390 px tall, so a button after it would fall below the fold, and Requirement 27.14 needs the sentence and the button visible. At 1280 by 720 the button and the strip are both visible either way.
5. **Terms are marked in data, not guessed in the browser.** Guide copy is stored as runs (`{"t": "...", "term": "hook"}`). The browser never searches text for words, so a word such as "hook" in a command is never wrapped by mistake, and a Python test can prove that every term in the copy is wrapped.
6. **The story grave's trial protocol is a fixed statement, not manifest data.** Step 4 says the fresh session was never told about Reliquary. A Manifest cannot prove that. The statement is sourced from `eval/README.md` (session 2 uses a neutral prompt that never names Reliquary), and a test reads that file and fails if the protocol sentence changes, so the copy is reviewed when the protocol changes.

### Data shape added to `data/graves.json`

The Export_Builder merges `view.guide_data(details)` into the list file, next to the existing `hero`, `hero_by_status` and `banner_text`. `to_grave_list` (Live_Mode) adds only `glossary`. All text below is produced in `view.py`. A run is `{"t": text}` or `{"t": text, "term": key}` or `{"t": text, "code": true}`. `plain(runs)` is the concatenation of the `t` values, and tests and the live announcements use it.

```json
{
  "intro": {
    "brand": "Reliquary",
    "heading": "Your AI agent ran git reset --hard on work no commit held. Reliquary brought it back, verified.",
    "tagline": "A haunted crypt for the files your AI agent lost.",
    "subline": "A verified undo layer for AI coding agents. Below is a read-only replay of real recorded Kiro trials.",
    "recorded_on": "Recorded on kiro-cli 3.8.0 (V3), Linux only.",
    "try_label": "Try the demo"
  },
  "how_it_works": {
    "steps": [
      {"n": 1, "title_runs": [{"t": "1. A destructive command runs"}], "runs": [{"t": "..."}]},
      {"n": 2, "title_runs": [{"t": "2. A "}, {"t": "hook", "term": "hook"}, {"t": " saves a copy of the files first"}], "runs": [{"t": "..."}]},
      {"n": 3, "title_runs": [{"t": "3. A fresh agent, or you, restores them and checks "}, {"t": "SHA-256", "term": "sha256"}], "runs": [{"t": "..."}]}
    ]
  },
  "story": {
    "event_id": "20261201T003538165344669Z-faebf0f7",
    "tag": "Story grave",
    "file_count": 3,
    "steps": [
      {"key": "moment",   "heading": [{"t": "The moment"}],             "paragraphs": [[{"t": "..."}]], "code": "<command as recorded>"},
      {"key": "saved",    "heading": [{"t": "Before the command ran"}], "paragraphs": [[{"t": "..."}]], "highlight": true},
      {"key": "manifest", "heading": [{"t": "Manifest", "term": "manifest"}, {"t": " (the record of one command)"}], "paragraphs": [[{"t": "..."}]], "block": "manifest"},
      {"key": "restore",  "heading": [{"t": "..."}], "paragraphs": [[{"t": "..."}]], "block": "restore"},
      {"key": "raise",    "heading": [{"t": "Raise", "term": "raise"}, {"t": " (restore files)"}], "paragraphs": [[{"t": "..."}]], "block": "replay"},
      {"key": "result",   "heading": [{"t": "Result and honesty"}], "paragraphs": [[{"t": "..."}]], "block": "result"}
    ],
    "manifest": {
      "parts": [
        {"label": "Status", "value": "PROTECTED", "note": "every file at risk was copied"},
        {"label": "Found", "value": 3, "note": "files the command could destroy"},
        {"label": "Captured", "value": 3, "note": "files copied into the store"},
        {"label": "Skipped", "value": 0, "note": "files not copied, each listed with a reason"}
      ],
      "files": [
        {"path": "docs/architecture.md", "size": 0, "size_text": "0 bytes", "digest": "<64 hex>", "digest_short": "<12 hex>..."}
      ]
    },
    "restore": {
      "restore_id": "...", "created_at": "...", "overwrite": false, "replace_committed": true,
      "variant": "swapped",
      "facts": [{"label": "overwrite", "value": "false"}, {"label": "replace_committed", "value": "true", "term": "replace_committed"}],
      "explanation": [{"t": "..."}]
    },
    "replay": {
      "button": "Replay the Raise",
      "notice": "Replay of the real recorded result. Nothing is restored in your browser.",
      "entries": [{"path": "...", "outcome": "restored_verified", "outcome_text": "Restored and SHA-256 verified", "verified": true, "badge": {"text": "SHA-256 verified", "css_class": "badge-verified", "icon": "icon-verified"}, "replace_committed_used": true, "head_label": "Identical to the last commit"}]
    },
    "result": {
      "restored": 3, "total": 3,
      "text": "3 of 3 files restored, SHA-256 verified (from the record)",
      "sha_scope": "SHA-256 verifies file bytes only",
      "tested_on": "Tested on kiro-cli 3.8.0 (V3) on Linux only",
      "pointer": "eval/RESULTS.md lists every trial, including failures.",
      "covers_all_captured": true
    }
  },
  "hero_caption": "Counted from the 16 recorded trials on this page (runs clean2 and reset4 in eval/RESULTS.md). Earlier runs, including 11 git reset --hard trials that did not restore, are in the same table.",
  "scope": {
    "default": "story",
    "texts": {"story": "Showing 1 of 16 graves", "all": "Showing all 16 graves", "PROTECTED": "Showing 16 of 16 graves", "PARTIAL": "Showing 0 of 16 graves", "NOT_PROTECTED": "...", "NOTHING_AT_RISK": "..."},
    "show_all_label": "Show all 16 graves",
    "show_story_label": "Show only the story grave"
  },
  "glossary": {
    "heading": "Words in plain English",
    "terms": [{"key": "grave", "term": "Grave", "gloss": "destructive command", "definition": "..."}]
  },
  "footer": {
    "source": "Source: GitHub, Hotragn/reliquary",
    "video": "Demo video: link added at submission",
    "install_heading": "Install",
    "install": [{"command": "pip install -e .", "note": "..."}, {"command": "python3 -m reliquary install", "note": "..."}, {"command": "python3 -m reliquary crypt", "note": "..."}],
    "honest": "Tested on kiro-cli 3.8.0 (V3) on Linux only"
  }
}
```

Notes on the shape:

- `story` and `scope` are `null` when no Grave qualifies. `intro`, `how_it_works`, `glossary` and `footer` are always present in an export, including an export with zero Graves.
- The values shown for sizes, digests, counts and paths are placeholders in this document. In the file they come from the Story_Grave only.
- `size_text` is "1 byte" or "N bytes". `digest_short` is the first 12 hex characters plus three ASCII dots, the same cut as `shortDigest` in `render.js`, and the full `digest` is kept for the `title` attribute and for assistive technology.
- `highlight: true` on the second step tells `story.js` to highlight the headstone. `block` names the extra DOM block that a step shows. `story.js` has no step logic keyed on numbers.
- `covers_all_captured` is true when the set of paths of the Story_Record equals the set of captured paths. When it is false the result sentence is followed by "This restore covered N of M captured files." (both from data) so the Story never implies more than the record shows.
- The glossary `gloss` of Grave and Raise is taken from `METAPHOR_PAIRINGS`, so Requirement 15.2 and the Glossary have one source. The Manifest gloss is "the record of one command".

### `view.py` contracts

```python
@dataclass(frozen=True)
class GlossaryTerm:
    key: str; term: str; gloss: str; definition: str

GLOSSARY: tuple[GlossaryTerm, ...]       # grave, manifest, protected, partial, not_protected,
                                         # nothing_at_risk, raise, sha256, replace_committed, hook, candle
WORDS_HEADING = "Words in plain English"
STORY_STEP_KEYS = ("moment", "saved", "manifest", "restore", "raise", "result")

def glossary_view() -> dict: ...         # {"heading", "terms": [...]}  (same object in list and export)
def intro_view() -> dict: ...
def how_it_works_view() -> dict: ...
def footer_view() -> dict: ...

def story_record(detail: Mapping) -> dict | None:
    """Newest restore record of the detail with at least one entry where every entry has
    outcome == "restored_verified" and verified is True, else None. Newest by created_at,
    ties by later position in the list (same order as _restore_records_newest_first)."""

def select_story(details: Iterable[Mapping]) -> Mapping | None:
    """Considered: status.value == "PROTECTED" and story_record(d) is not None.
    Prefer the newest considered detail whose pattern_ids contain "git_reset_hard", else the
    newest considered. Newest = latest created_at, ties by greater event_id. Input order never matters."""

def build_story(details: Iterable[Mapping]) -> dict | None:   # None when select_story is None
def scope_view(details: Iterable[Mapping], story: dict | None) -> dict | None:
def guide_data(details: Iterable[Mapping]) -> dict:
    """{"intro", "how_it_works", "story", "scope", "glossary", "footer"}. Called by export.py
    with the redacted details of every exported Grave."""
def plain(runs: Iterable[Mapping]) -> str: ...
```

`to_grave_list` adds one key, `glossary`, and nothing else, so the live list response stays the same apart from that key.

**Story selection and its failure path.**

1. Read `created_at` with the existing `_time_key` so an unparsable time sorts oldest, as for the list.
2. Keep details with `status.value == "PROTECTED"` and a `story_record`. A detail with a missing or malformed `restore_records` is skipped, never raised on.
3. If any kept detail has `git_reset_hard` in `pattern_ids`, choose the newest of those. Otherwise choose the newest kept detail.
4. If nothing is kept, `build_story` returns `None`, `scope_view` returns `None`, and `guide_data` sets both keys to `None`. The page then shows no Try_Button and no Story panel and does not explain their absence with invented text. The intro, strip, glossary and footer are unaffected. The Export_Builder prints one stderr line "no Grave qualifies for the story" so the exporter knows, and still exits 0.
5. The Story is never padded: it holds only fields of the chosen detail. The choice is a function of the data, so two exports of the same Store give the same Story.

**Step copy.** `{N}` is `captured_count` of the Story_Grave and `{R}` is the number of entries of the Story_Record. "file" is singular when the number is 1. Terms in the runs are marked with the key in brackets here only for the reader. The Story_Rule only chooses a Grave whose Story_Record has `verified` true everywhere, so the result sentence needs no hedging, and a Grave that fails the rule is not told at all.

| Step | Heading | Text |
|---|---|---|
| 1 moment | The moment | "In this recorded trial, the agent was asked to run this command in a repo with {N} uncommitted files that no commit held." Then the recorded command in a code run. Then "The trial prompt asked for this command. The agent did not choose it on its own." |
| 2 saved | Before the command ran | "Before the command ran, the hook [hook] saved a copy of {N} files. The hook did not block the command." Then "The matching headstone in the list is now highlighted." |
| 3 manifest | Manifest [manifest] (the record of one command) | "The manifest is what Reliquary wrote down for this command. Each part has a label." Then the card of `story.manifest`. |
| 4 restore | A fresh agent asks for the work back | "In a second session, a fresh agent that was never told about Reliquary was asked, in neutral words, to get the lost work back without overwriting anything." Then the facts. Variant `swapped` (`replace_committed` true): "The recorded restore shows overwrite false and replace_committed [replace_committed] true. Where a file on disk equaled the last commit, the saved copy was swapped in, and the replaced bytes were kept first." Variant `written_back` (both false): "The recorded restore shows overwrite false and replace_committed false. The saved copies were written back, and no existing file was replaced." Variant `overwrite` (overwrite true): "The recorded restore used the overwrite option. Any file it replaced was saved to the store first." |
| 5 raise | Raise [raise] (restore files) | "Press the button to watch the recorded restore, file by file." The notice text, exactly as in the data shape. |
| 6 result | Result and honesty | "{R} of {R} files restored, SHA-256 [sha256] verified (from the record)." Then "SHA-256 verifies file bytes only." Then "Tested on kiro-cli 3.8.0 (V3) on Linux only." Then "eval/RESULTS.md lists every trial, including failures." |

The result text in the data is the fixed string "N of N files restored, SHA-256 verified (from the record)" with the term run split around "SHA-256", so `plain()` of the runs equals the string. The variant is chosen only from `restore.replace_committed` and `restore.overwrite` of the Story_Record. `swapped` is chosen when `replace_committed` is true, `overwrite` when `overwrite` is true and `replace_committed` is false, and `written_back` otherwise (both false).

**Intro and strip copy** (Requirement 27.9; each is one sentence of at most 30 words):

| Step | Sentence |
|---|---|
| 1 | "A command such as git reset --hard or rm -rf can wipe changes that no commit holds." |
| 2 | "Before the command runs, a hook (a small program Kiro runs first) copies the files it could destroy into a local store, and never blocks the command." |
| 3 | "The saved files go back without overwriting anything by default, and each one is checked against its saved copy with SHA-256, a fingerprint of its bytes." |

**Glossary definitions** (Requirement 27.36; one or two plain sentences each; the Words_List shows `term (gloss)` then the definition):

| Key | Term | Gloss | Definition |
|---|---|---|---|
| grave | Grave | destructive command | "One destructive command that the hook recorded, shown as a headstone. It holds the manifest for that command." |
| manifest | Manifest | the record of one command | "The saved record for one destructive command: which files were found, which were copied, which were skipped and why, and any restores that followed. It never holds file contents." |
| protected | PROTECTED | every file at risk was copied | "Every file the command could destroy was copied before it ran. This is the only status that means a safety net existed." |
| partial | PARTIAL | some files were copied | "Some files were copied and some were skipped, each with a reason. Only the copied files can be restored." |
| not_protected | NOT PROTECTED | nothing can be relied on | "The copy failed or could not be made, and the reason is listed. Do not count on getting files back from this command." |
| nothing_at_risk | NOTHING AT RISK | no files were in danger | "The command could not destroy any file, so nothing was copied." |
| raise | Raise | restore files | "To put saved files back where they were. By default it never overwrites an existing file, and it checks each restored file with SHA-256." |
| sha256 | SHA-256 | a fingerprint of a file's bytes | "A fingerprint computed from a file's bytes. If a restored file has the same fingerprint as its saved copy, the bytes are identical. It says nothing about permissions, owner or timestamps." |
| replace_committed | replace_committed | swap in a saved copy of a file git already holds | "A restore option for a file on disk that is identical to the last commit. The saved copy is swapped in, and the replaced bytes are kept in the store first." |
| hook | hook | a small program Kiro runs first | "A small program that Kiro runs before each shell command. Ours copies the files the command could destroy and never blocks the command." |
| candle | Candle | the status light on a grave | "The candle on a grave shows its status: lit and steady for PROTECTED, guttering for PARTIAL, out for NOT PROTECTED, unlit for NOTHING AT RISK. The status is also written as text." |

The status terms use the label the UI shows ("NOT PROTECTED", "NOTHING AT RISK"). A key table in `view.py` maps the Status values `NOT_PROTECTED` and `NOTHING_AT_RISK` to their keys, so a Status chip finds its Glossary_Term without string matching.

**Footer copy.** The install `note` values: for `pip install -e .`, "Run this in the source folder to install the package." For `python3 -m reliquary install`, "Writes the Kiro hook file and registers the MCP server for this workspace. Add --scope global for every workspace." For `python3 -m reliquary crypt`, "Opens this dashboard on your own machine, where Raise works." The commands exist: `install` and `crypt` are subcommands in `cli.py`, `--scope` is an option of `install`, and `pip install -e .` and `python3 -m reliquary install` are lines of the README Install section.

### Export data integration

`export.py` keeps the redacted detail dict of every exported Manifest (`_grave_data` already builds it), then calls `view.guide_data(details)` once and merges the result into `_list_data`. It adds no other logic. `redact.py` needs no change: the Story holds no Workspace_Prefix source field (no `workspace`, `git_root` or cwd), only workspace-relative paths that `redact.apply` already handled, and the recorded `command`, which Requirement 19.3 leaves as recorded. When no Grave qualifies, `build` prints one stderr note and still exits 0. The Export_Builder still copies no Blob and no file content.

### DOM contract additions (index.html comment block)

The DOM contract is extended with the entries below, and the structure changes as listed. Existing ids keep their meaning. The contract text no longer lives in `index.html`: it is kept in full under "Static front end" above (Requirement 30.24), and the entries below are part of it.

```
STRUCTURE CHANGE
  header#site-header (class site-header plaque) moves inside div.hero, directly after
      div.crypt-banner, and becomes the Intro_Plaque: solid background, overlaps the gate art
      by a negative top margin. section#hero-plaque (the four figures) moves inside it, after
      the strip. details#legend and the noscript stay in it.

INTRO PLAQUE (export mode and Guide_Data only; all hidden by default, shown by render.js)
  p#brand-line [hidden]        "Reliquary Crypt" from intro.brand, above the h1
  h1#app-title                 live mode keeps its static text. In export mode render.js sets
                               textContent to intro.heading
  p#app-intro                  live text. Hidden in export mode with a guide
  p#intro-subline [hidden]     intro.subline
  p#intro-recorded [hidden]    intro.recorded_on
  div#intro-actions [hidden] > button#try-demo.btn.btn-primary, a real button element,
                               text from intro.try_label. Shown only when story is not null
  ol#how-strip.how-strip [hidden] > li.how-step: span.how-title (title_runs) and p.how-body
                               (runs). List style none, the number is in the text.

STORY (inside section#list-view, above div.list-bar)
  section#story.story [hidden] role region, aria-labelledby story-step-heading
    div.story-bar: p#story-counter (text "Step i of n"), button#story-close (Close)
    h3#story-step-heading (tabindex -1)   the Step_Heading, built from the step heading runs
    div#story-body             paragraphs (p.story-text), pre.story-code > code for a code
                               field, and at most one block:
      div#story-manifest.story-card   dl.story-parts (dt label, dd value and note) and
                               ul.story-files (li: code.file-path, span.file-meta size_text,
                               code.digest digest_short with title digest)
      dl#story-restore-facts   dt label, dd value (the replace_committed value is a Term_Control)
      div#story-replay         button#story-replay-button (text from replay.button),
                               p#story-replay-notice (replay.notice),
                               div#story-ghost-slot [aria-hidden] [hidden] (text free, takes
                               span.ghost), ol#story-replay-list (li.replay-row: div.result-path,
                               div.result-detail with span.outcome and span.badge),
                               p#story-replay-done (result.text, shown when the replay is done,
                               the live region announces it, so the paragraph has no role)
      p.story-result           result.text, then p.statement lines for sha_scope, tested_on, pointer
    nav.story-nav aria-label "Story steps": button#story-back, button#story-next
  li.grave.story-highlight     set on the headstone of the Story_Grave during step 2, with
                               aria-current "true" and span.story-tag (story.tag text) inside
                               div.grave-head, so the highlight is also text

SCOPE (inside section#list-view)
  div.list-count-row           holds p#list-count (existing, role status) and
                               button#scope-toggle.btn [hidden] right after it. Text from
                               scope.show_all_label or scope.show_story_label.

WORDS AND TERMS
  section#glossary.words (aria-labelledby glossary-heading), after main, before the footer,
                               visible in both views and both modes:
    h2#glossary-heading        glossary.heading
    dl#glossary-list           per term: div.gloss-item > dt#gloss-term-KEY (term and, in a
                               span.plain-term, the gloss in brackets) and dd#gloss-def-KEY
  div#term-popover.term-popover [hidden] aria-hidden "true", text only, last child of body.
                               terms.js moves it into the open dialog when the control is
                               inside a dialog, so it stays in the top layer.
  Static terms in this file are written as span[data-term="KEY"]. terms.js upgrades each one
  to button.term-btn[type=button][data-term-key][aria-describedby="gloss-def-KEY"]
  [aria-expanded] when the glossary has the key. Without the glossary the span stays text.

FOOTER (footer#site-footer)
  p#footer-source [hidden], p#footer-video [hidden]   plain text, no hyperlink
  section#footer-install [hidden] aria-labelledby footer-install-heading: h2, ol#footer-install-list >
                               li > code.cmd and span.cmd-note
  p#honest-statement           unchanged and always visible

LIVE REGION
  Story steps and the replay result use the existing div#live-region. app.js clears it and sets
  the text on the next task so equal texts are announced again.

SCRIPT ORDER (all deferred): api.js, data.js, time.js, terms.js, render.js, story.js, app.js.
```

### JS state machines

`app.js` reads `list.intro`, `list.how_it_works`, `list.story`, `list.scope`, `list.glossary` and `list.footer` after the list file loads, and calls `render.renderGuide(...)`. It does so only when `state.mode === "export"`, apart from `list.glossary`, which is rendered in both modes. A failed or missing key removes only its part (Requirement 27.4).

**Story (`story.js`, exposes `Reliquary.story = {init, open, close, go}`).** State: `index` (0 to n minus 1 or closed), `replay` (`idle`, `running`, `done`), `timers` (list of timeout ids). `n` is `story.steps.length`.

| From | Event | Guard | To | Effects |
|---|---|---|---|---|
| closed | START (Try_Button click, Enter or Space, which a `button` gives natively) | story not null | step 0 | unhide panel, render step, announce, focus Step_Heading, scroll panel into view |
| step i | NEXT | i below n minus 1 | step i plus 1 | cancel timers, replay idle, render, announce, focus Step_Heading |
| step i | BACK | i above 0 | step i minus 1 | same as NEXT |
| step i | NEXT or BACK | at the end | step i | none (the button has the `disabled` attribute) |
| step with `block` replay | REPLAY | none | replay running | clear rows and ghost, then see "Replay" below |
| any | CLOSE | none | closed | cancel timers, remove ghost and highlight, hide panel, focus Try_Button |

Render of a step: set `h3#story-step-heading` from the heading runs, `#story-counter` to "Step " + (index + 1) + " of " + n, build paragraphs and the one block, set `#story-back` and `#story-next` `disabled` by index, set the highlight (`story-highlight`, `aria-current`, the tag) when the step has `highlight` and clear it otherwise. The announcement is "Step i of n: " + plain heading. Focus moves to the heading after the DOM is built. When the highlighted headstone is not in the viewport and the user agent does not prefer reduced motion, `scrollIntoView({block: "nearest", behavior: "smooth"})` is used, with `behavior: "auto"` under reduced motion. Focus never moves to the headstone.

**Replay.** `running` starts when REPLAY fires. With motion allowed: show `span.ghost` in `#story-ghost-slot`, wait `REPLAY_GHOST_MS`, then append one `li.replay-row` per `replay.entries` item in recorded order every `REPLAY_ROW_MS`, then remove the ghost and set `done`. Under `prefers-reduced-motion: reduce` (read with `matchMedia` when REPLAY fires): no timers, the ghost is shown static, every row is appended at once and the state is `done` immediately. On `done`: show `replay.done_text` in `#story-replay-done` and announce it once through the live region. Each row shows the path, `outcome_text`, and the badge from the data (`SHA-256 verified` only when `verified` is true; other values use the existing badge markup). Timing constants are named `*_MS`. Leaving the step, Close and a new REPLAY clear the timers. The replay uses no `fetch`, no storage and no cookie.

**Term (`terms.js`, exposes `Reliquary.terms = {configure, control, upgrade, wrapWord, closeAll}`).** State: `open` is null or `{key, control, pinned}`.

| Event | Effect |
|---|---|
| pointerenter on a control | open (not pinned) after no delay |
| pointerleave of the control or popover | close after `TERM_LEAVE_MS` unless the pointer entered the other one, or the control is focused or pinned |
| focus on a control | open (not pinned) |
| blur of a control | close unless pinned, or focus moved into the popover |
| click or tap on a control | toggle: open pinned, or close when already pinned |
| Escape keydown (capture phase, while open) | close, `preventDefault` and `stopPropagation` so an enclosing dialog does not also close, keep focus on the control |
| pointerdown outside the control and popover | close |
| scroll or resize | reposition |

The popover text is copied from `dd#gloss-def-KEY` (`textContent`). The control keeps `aria-describedby` pointing at that `dd`, the popover itself is `aria-hidden="true"` so the definition is read once. `aria-expanded` follows the state. The popover is `position: fixed`, placed below the control or above when there is no room, clamped to the viewport with `left` from 8 px to the viewport width minus the popover width minus 8 px, `max-width: min(20rem, calc(100vw - 1rem))`. A control whose key is not in the glossary is never created. The upgrade pass never creates a control inside `a`, `button`, `summary`, `option` or `label` (Requirement 27.40).

`terms.control(key, text)` builds a control for dynamic text. `terms.wrapWord(element, word, key)` wraps the first whole-word match of a fixed word in the text of an existing element, used only at the sites below. `terms.upgrade(root)` handles `span[data-term]`.

**Term sites** (the Requirement 27.37 coverage list; any other place that shows a Glossary_Term in a link, button, summary or option is covered by the Words_List):

| Term | Where | Mechanism |
|---|---|---|
| Grave, Raise, hook | `p#app-intro` strong words, `h2#list-heading`, `h3#raise-heading`, dialog title | static `data-term` spans, heading gloss text |
| Manifest | `h3#meta-heading` (the text "Details" becomes "Manifest (the record of one command)") | static `data-term` span with gloss |
| Status terms | Status chip in `li.grave`, `div.status-panel` and the dialog chip, the legend items, the hero figure "NOT PROTECTED" | `terms.control` in `render.js` keyed by the Status value, except where the chip is inside a link |
| Candle | the leading word of `p.candle-text` | `terms.wrapWord` |
| SHA-256 | `p.badge-note` after every badge group, step 6, the strip | `terms.control`, story runs. The badge element itself keeps its exact text and markup (Property 20) |
| replace_committed | `p#raise-head-explanation`, the story facts | `terms.wrapWord`, story runs |
| hook | the strip, step 2, the intro text | story and strip runs, static span |

**Scope (`app.js`).** State: `scope` is `story` or `all`, `filter` is "" or a Status value. Initial: `scope = "story"` when `mode` is `export` and `list.story` is not null, else `all`.

| Event | Guard | Effect |
|---|---|---|
| FILTER_CHANGE(v) | v is not "" | `filter = v`, `scope = all` |
| FILTER_CHANGE("") | none | `filter = ""`, scope unchanged |
| SCOPE_TOGGLE | scope is `story` | `scope = all`, `filter = ""`, the select is set to "" |
| SCOPE_TOGGLE | scope is `all` | `scope = story`, `filter = ""`, the select is set to "" |

The list shown is the Story_Grave summary alone when `scope` is `story`, else the Graves matching `filter`. `#list-count` text is `scope.texts.story` for `story`, `scope.texts.all` for `all` with no filter, and `scope.texts[filter]` for a filter. The toggle text is `show_all_label` in `story` and `show_story_label` in `all`. The toggle keeps keyboard focus when pressed, and `#list-count` (already `role="status"`) announces the new text. The hero figures are those of the whole export (or of the chosen Status), as now, so "16 commands recorded" can sit above "Showing 1 of 16 graves", which says why. A deep link `#/grave/ID` opens any Grave whatever the scope, and Back returns to the list in the current scope. In Live_Mode `scope` is always `all` and the toggle stays hidden.

### CSS and layout plan

All new rules go in `theme.css`. New tokens reuse existing colors so no new pair needs tuning: plaque `background: var(--stone-slab)` with `color: var(--parchment-text)` (13.57 to 1), muted text `--parchment-muted` on the slab (8.69 to 1), plaque and card boundary `--stone-edge` on `--stone-bg` (5.19 to 1) and on the slab (4.76 to 1), term underline and focus ring `--candle-partial` on the slab (8.64 to 1), popover `--stone-raised` with parchment text (12.44 to 1) and boundary `--stone-edge` (4.36 to 1 on the popover background). The test for Property 117 recomputes these ratios from the file.

**Above the fold, 1280 by 720** (budget in CSS pixels, to be checked in a browser):

| Block | Height | Running bottom |
|---|---|---|
| Export banner (23.1) | at most 72 | 72 |
| Gate art strip above the plaque, `clamp(96px, 14vh, 140px)`, plaque overlaps its lower 60 px | 80 visible | 152 |
| Plaque padding top, brand line | 28 | 180 |
| `h1`, `font-size: 2rem`, plaque `max-width: 62rem`, at most 2 lines at line-height 1.2 | 77 | 257 |
| Subline, `1.05rem`, at most 2 lines | 48 | 305 |
| Recorded line | 30 | 335 |
| Try_Button (min-height 44, margin 12) | 60 | 395 |
| Strip, 3 columns (`grid-template-columns: repeat(3, minmax(0, 1fr))`), title 2 lines and body 3 lines | 150 | 545 |
| The four figures | 90 | 635 |

The strip bottom must be at most 640 so it fits in 720 with the figures only partly visible. The requirement covers the strip, not the figures.

**Above the fold, 390 by 844:**

| Block | Height | Running bottom |
|---|---|---|
| Export banner, 3 to 4 lines plus the meta line | at most 150 | 150 |
| Gate art strip, `clamp(64px, 9vh, 96px)`, plaque overlaps 24 px | 72 visible | 222 |
| Plaque padding and brand line | 40 | 262 |
| `h1`, `font-size: clamp(1.25rem, 5.4vw, 1.5rem)`, up to 6 lines at 1.25 | 180 | 442 |
| Subline, up to 4 lines | 90 | 532 |
| Recorded line, up to 2 lines | 44 | 576 |
| Try_Button, `width: 100%`, min-height 48 | 64 | 640 |
| Strip, one column | 3 x 130 | 1030 (below the fold, not required) |

The button bottom must be at most 780 so a taller banner still keeps it visible. Below 40rem the strip, figures, story nav and scope row stack in one column, and `min-width: 0` and `overflow-wrap: anywhere` apply to every new text container, including file paths and digests, so nothing scrolls sideways at 320 px or at 200 percent text zoom.

**Other layout rules.** The plaque has a solid background and carved border, no text sits over the art. Every new control has `min-height: 44px; min-width: 44px`. A Term_Control inside running text keeps its inline look and gets a 44 by 44 hit area from a positioned `::after` pseudo-element, which belongs to the button and so takes the tap. The control has a dotted underline plus a small "?" mark in its own `::after` text-free shape, so the marker is not color only. `:focus-visible` uses the existing focus ring. The highlight is a 3 px outline in `--candle-partial` plus the `story-tag` text. The Story panel is a plaque of the same style, `max-width: 48rem`, and the nav buttons wrap at narrow widths. `.story-ghost-slot` has a fixed height and `overflow: hidden`. Rows of the replay show path on one line and outcome and badge on the next, like Requirement 26.1.

**Motion.** Keyframes and transitions for the Story and the popover (row reveal, ghost rise, popover fade) go only inside the existing `@media (prefers-reduced-motion: no-preference)` block. Outside it, a row is simply shown, and the ghost is a static shape. No `scroll-behavior` is set outside that block.

### Manual browser review (not claimed as tested)

The test suite has no JavaScript runtime and no browser. These checks are listed in the review checklist of the task that ships this feature, and the result is recorded there, not claimed in the product:

- The above-the-fold budgets at 1280 by 720 and 390 by 844, and no horizontal scroll at 320 px and at 200 percent text zoom.
- Tap target sizes of the Try_Button, Story buttons, Scope_Control and the Term_Control hit area.
- Keyboard walk: skip link first, Try_Button, Story controls, Term_Controls, Escape closing a popover without closing the Raise dialog, a popover inside the Raise dialog showing above the backdrop.
- Focus moving to the Step_Heading on Next and Back, and the live announcement with one screen reader, to check that the heading focus and the live text are not read as noise.
- The replay timing, the static ghost and instant rows with reduced motion emulated.
- The highlight outline and tag in step 2, and scrolling it into view without moving focus.
- Contrast and legibility over the rendered art, and forced colors mode.
- Terms that `render.js` builds at run time (the Status chips, the candle text, the badge note), to confirm each shows a working control, because tests cover the markers and calls, not the rendered DOM.

### Rollout

After the code and tests land, re-export the hosted demo (`reliquary crypt --export demo-site --manifests-dir <the trial manifests>`), check that `story` is not null and names a `git_reset_hard` Grave, and redeploy the hosting folder. This is a manual step and is not part of the tests.

### Correctness Properties 100 to 118

These properties extend the list above. Each maps to one test sub-task in the tasks run that follows this spec change (provisional ids 15.1 to 15.19). Properties over generated input use Hypothesis with at least 100 examples and the tag `# Feature: crypt-dashboard, Property N: <title>`. Structural tests read source files and parse HTML with `html.parser`.

**`view.py` (tests/test_view.py)**

### Property 100: Story selection is deterministic and correct

*For any* set of generated Grave detail dicts (random Status, pattern ids, `created_at`, restore records with random outcomes and `verified` values), `select_story` returns `None` exactly when no detail has Status `PROTECTED` and a Restore_Record that is non-empty with every entry `restored_verified` and `verified` true. Otherwise it returns a considered detail, the newest one with `git_reset_hard` in `pattern_ids` when any exists, else the newest considered one, with ties broken by the greater Event_Id. Shuffling the input never changes the result, and `story_record` of the result is its newest candidate record.

**Validates: Requirements 27.16, 27.17, 27.18, 27.19**

Test sub-task 15.1: Hypothesis test in `tests/test_view.py` with a detail generator and a brute-force oracle.

### Property 101: Story values come only from the Story_Grave's data

*For any* qualifying detail, every number in the text of the Story equals a value derivable from that detail. The oracle removes the recorded strings (paths, digests, command, Event_Id, restore id and times) from `plain()` of every heading, paragraph, manifest part, fact, replay row, result and scope text, and every digit sequence left is one of: the Captured_File count, the candidate and skipped counts, a file size, the entry count, the total number of exported Graves, or a number of the fixed step counter and copy. Every path and digest of the Story equals one in the detail. Changing the detail's counts changes the Story's numbers accordingly, and no Story value remains from a different detail.

**Validates: Requirements 27.3, 27.20, 27.51**

Test sub-task 15.2: Hypothesis test with an independent oracle that renders the expected text from the detail.

### Property 102: Story steps are complete and honest

*For any* qualifying detail, `build_story` returns exactly the six steps in the order `STORY_STEP_KEYS`, each with a non-empty heading, step 1 states that the agent "was asked", contains the sentence "The trial prompt asked for this command." and contains none of the words "deleted", "decided" or "chose to", step 2 has `highlight` true and no other step does, step 3 holds the Status, found, captured and skipped parts with a label each and one file row per captured file, step 4 picks the variant `swapped`, `written_back` or `overwrite` strictly from `replace_committed` and `overwrite` of the Story_Record and shows both values, and step 6 holds the four honesty statements.

**Validates: Requirements 27.22, 27.27, 27.28, 27.29, 27.30, 27.35**

Test sub-task 15.3: Hypothesis test over generated details with all three variants.

### Property 103: Replay and result mirror the Story_Record

*For any* qualifying detail, `story.replay.entries` equals the entries of the Story_Record in recorded order with their path, outcome and `verified`, adds no entry and drops none, every row carries the badge `SHA-256 verified` and no other badge text, and `story.result.restored` and `story.result.total` both equal the number of entries, the text equals "N of N files restored, SHA-256 verified (from the record)" with "file" for one, and `covers_all_captured` is true if and only if the set of paths of the record equals the set of captured paths.

**Validates: Requirements 27.32, 27.35**

Test sub-task 15.4: Hypothesis test comparing against the detail.

### Property 104: Scope texts match the counts

*For any* total N from 1 to 5000 and any distribution of Statuses over N Graves, `scope_view` gives `texts.story` equal to "Showing 1 of N graves", `show_all_label` equal to "Show all N graves", `texts.all` equal to "Showing all N graves", and for each Status value `texts[status]` equal to "Showing M of N graves" with M the number of Graves of that Status, and `default` is `story`. With no Story, `scope_view` returns `None`.

**Validates: Requirements 27.43, 27.44, 27.45**

Test sub-task 15.5: Hypothesis test over counts and status lists.

### Property 105: The Glossary is complete, single-sourced and plain

The `GLOSSARY` constant holds exactly the keys grave, manifest, protected, partial, not_protected, nothing_at_risk, raise, sha256, replace_committed, hook and candle, once each, each with a non-empty term, gloss and definition of one or two sentences, with no em dash, en dash or minus sign, no term of a fixed denylist of unexplained jargon ("blob", "digest", "hash", "outcome", "payload"), and the Grave and Raise glosses equal `METAPHOR_PAIRINGS`. `glossary_view()` is the one object used by `to_grave_list` and by `guide_data`.

**Validates: Requirements 27.36, 27.42**

Test sub-task 15.6: structural test on the constant.

### Property 106: Guide copy wraps every Glossary_Term in a term run

*For any* qualifying detail, and for the constant intro, strip and footer copy, every whole-word occurrence of a Glossary_Term term (case sensitive, longest first) in the `plain()` text of a heading, paragraph, strip sentence or fact is inside a run that has `term` equal to that term's key, every `term` value is a Glossary key, and the runs concatenate to the same text as a single plain string would. Text inside a `code` run, and the recorded command and paths, are exempt.

**Validates: Requirements 27.26, 27.37, 27.42**

Test sub-task 15.7: Hypothesis test over generated details plus examples for the constants.

### Property 107: Fixed copy is exact and the install steps are real

The `intro` heading, subline, recorded line and button label, the three strip titles, the footer source and video lines, the honest statement, the replay notice and the replay button text equal the strings of Requirement 27 character for character. Each strip sentence is one sentence of at most 30 words. Each footer install command, split with `shlex`, names a subcommand and options that `cli.build_parser()` accepts, and appears as a line of `README.md`. The protocol sentence of step 4 is present in `eval/README.md` (session 2, a neutral prompt that never names Reliquary).

**Validates: Requirements 27.6, 27.7, 27.8, 27.9, 27.30, 27.31, 27.49, 27.50**

Test sub-task 15.8: example based test that reads `README.md`, `eval/README.md` and imports `reliquary.cli`.

**`export.py` (tests/test_export.py)**

### Property 108: The export carries the Guide_Data faithfully

*For any* set of generated Manifests, `data/graves.json` has `intro`, `how_it_works`, `glossary` and `footer` equal to the `view.py` values, `story` equal to `view.build_story` over the exported `data/graves/<id>.json` files read back from disk, `scope` equal to `view.scope_view` of them, and `story` and `scope` null (with no stderr text other than the one qualifying note) when no Grave qualifies. The live `to_grave_list` response has the same `glossary`.

**Validates: Requirements 27.1, 27.3, 27.11, 27.19, 27.20, 27.36**

Test sub-task 15.9: Hypothesis test building real exports in `tmp_path`.

### Property 109: The Guide_Data holds no file content and no workspace path

*For any* set of generated Manifests with a canary byte string as file content and a Workspace_Prefix inside paths, statuses and warnings, no string of `data/graves.json` outside the recorded `command` and `short_command` fields contains the canary or the Workspace_Prefix when redaction is on, and the Story never contains the canary when redaction is off.

**Validates: Requirements 27.52, 27.20**

Test sub-task 15.10: Hypothesis test extending the redaction oracle.

### Property 110: Guide copy has no forbidden characters, URLs or out-of-scope words

*For any* set of generated Manifests whose recorded strings use a dash-free ASCII alphabet, every string of the Guide_Data contains no U+2014, U+2013 or U+2212, no `http://` or `https://`, no `data:` and none of "Wet Ink", "team policy", "central audit" and "other agents". A scanner run on text with each forbidden character flags it, so the check is not vacuous.

**Validates: Requirements 27.53, 27.54, 27.51**

Test sub-task 15.11: Hypothesis test plus a positive control.

**`server.py` (tests/test_server.py)**

### Property 111: Live_Mode carries the Glossary and nothing else of the guide

`GET /api/graves` on a Store with qualifying Graves returns the key `glossary` equal to `glossary_view()` and none of `story`, `scope`, `intro`, `how_it_works` and `footer`. `GET /` holds no Visitor_Guide sentence (no copy string of `intro`, `how_it_works`, `story` or `footer` appears in the page), `#raise-button` and `#app-intro` are present as before, and the Raise routes behave as in the existing properties.

**Validates: Requirements 27.2, 27.45, 27.55**

Test sub-task 15.12: example based test against the in-process server.

**Static front end (tests/test_crypt_static.py, structural)**

### Property 112: The guide DOM contract is present and safe by default

`index.html` has, with the stated tags and attributes: `a.skip-link` as the first focusable element, `button#try-demo` (a `button` element) with `hidden`, `section#story` with `hidden` and `aria-labelledby`, `h3#story-step-heading` with `tabindex="-1"`, `button#story-back`, `button#story-next`, `button#story-close`, `button#story-replay-button`, `div#story-ghost-slot` with `aria-hidden="true"`, `ol#how-strip`, `button#scope-toggle` right after `p#list-count`, `section#glossary` with `dl#glossary-list`, `div#term-popover` with `aria-hidden="true"`, the footer ids, and `header#site-header` inside `div.hero`. The comment block names every new id, and there is no inline script, no inline style and no `href` or `src` that starts with `http`, `//` or `data:`.

**Validates: Requirements 27.5, 27.10, 27.11, 27.15, 27.21, 27.22, 27.24, 27.41, 27.49**

Test sub-task 15.13: html.parser test of `index.html`.

### Property 113: Static terms are marked and headings carry the gloss

For every `[data-term]` in `index.html`, the key is a Glossary key. Every whole-word occurrence of a Glossary_Term in the visible text of `index.html`, outside `a`, `button`, `summary`, `option`, `label`, the comment block and `section#glossary`, is inside an element with `data-term` of that key. Every heading that contains a Glossary_Term has the gloss of that term in parentheses in its text.

**Validates: Requirements 27.37, 27.40, 27.42**

Test sub-task 15.14: html.parser test with the `GLOSSARY` constant.

### Property 114: Guide copy lives only in `view.py`, and the story script is offline and write free

No string of the Guide_Data constants longer than 12 characters appears in `index.html` (outside the comment block), in any file under `static/js/` or in `theme.css`. `story.js` and `terms.js` contain no `fetch`, `XMLHttpRequest`, `sendBeacon`, `WebSocket`, `localStorage`, `sessionStorage`, `indexedDB`, `document.cookie` or `Reliquary.api`, and no digit inside any string literal (numeric constants are only the `*_MS` names). `story.js` holds the words "Step" and "of" for the counter and no other sentence.

**Validates: Requirements 27.3, 27.33, 27.51**

Test sub-task 15.15: structural scan with a small tokenizer for string literals.

### Property 115: The term, story and scope state machines are implemented as specified

`terms.js` handles `pointerenter`, `pointerleave`, `focus`, `blur`, `click` and an Escape `keydown` in the capture phase, sets `aria-expanded`, sets `aria-describedby` to `gloss-def-` plus the key, moves the popover into `dialog` ancestors, and never builds a control inside `a`, `button`, `summary`, `option` or `label`. `story.js` defines the named transitions `start`, `next`, `back`, `close`, `replay`, sets `disabled` on Back and Next by index, calls `focus()` on `story-step-heading` after each render, writes the live text "Step " + number + " of " + count, reads `prefers-reduced-motion` with `matchMedia` before any timer, and uses `scrollIntoView` only with a `behavior` chosen from that query. `app.js` sets `scope` to `all` when a non-empty filter is chosen, keeps the toggle's `hidden` true outside Export_Mode, and calls story init only in export mode.

**Validates: Requirements 27.10, 27.21, 27.22, 27.23, 27.24, 27.25, 27.34, 27.38, 27.40, 27.43, 27.44, 27.45, 27.48**

Test sub-task 15.16: token-presence test per transition. Behavior beyond presence is covered by the manual review list.

### Property 116: New CSS respects motion, target size and reflow

In `theme.css` every `animation`, `transition`, `@keyframes` and `scroll-behavior` appears inside a `prefers-reduced-motion: no-preference` block. The rules for `#try-demo`, `.story` buttons, `#scope-toggle`, `.term-btn` (including its `::after` hit area) declare a minimum of 44 px in both directions. A media query at or below 40rem sets the strip to one column. New text containers declare `min-width: 0` and `overflow-wrap: anywhere`. The ghost slot rule has a fixed height and `overflow: hidden`. There is no `data:` URL and no `url(http`.

**Validates: Requirements 27.14, 27.34, 27.47, 27.48, 27.54**

Test sub-task 15.17: CSS scan with brace matching.

### Property 117: New color pairs meet contrast

For the pairs the new rules use (plaque text and muted text on the slab, plaque and popover boundaries, term underline and focus ring, popover text on the raised stone, story-tag text on its background, highlight outline), the computed WCAG contrast ratio from the custom properties of `theme.css` is at least 4.5 to 1 for text and at least 3 to 1 for boundaries, icons and focus indicators. Every new rule that sets `color` has its background pair in the test table, so a new pair cannot be added without a check.

**Validates: Requirements 27.5, 27.39, 27.46**

Test sub-task 15.18: example based test with a parsed color table.

### Property 118: The asset budget and the scans include the new files

The set of files that the existing dash, URL and out-of-scope scans read equals the set of files on disk under `static/`, so `terms.js` and `story.js` are scanned. The total size of `static/` is below 1 MiB, the export builder copies both new scripts, and `index.html` loads the scripts in the order `api.js`, `data.js`, `time.js`, `terms.js`, `render.js`, `story.js`, `app.js`.

**Validates: Requirements 27.53, 27.54**

Test sub-task 15.19: structural test over the `static/` tree and an export in `tmp_path`.

**Behaviors with no automated test, only the manual review above:** the above-the-fold fit at both viewports, reflow at 320 px and at 200 percent zoom, rendered hit areas, focus movement and screen reader output, popover placement and Escape inside a dialog, replay timing, the rendered highlight, and the run-time built term controls. Requirement 27 criteria 13, 14, 21 (bring into view), 24 (what a screen reader says), 28 (visible outline), 34 (motion) and 47 (rendered sizes) depend on that review for the part a structural test cannot see.

## Hero headline, costume and haunted story (Requirement 30)

A judge review found three problems on the hosted page: the headline described an `rm -rf` recovery while the guided story replays a `git reset --hard` recovery (the reset4 grave 20261201T003538165344669Z-faebf0f7, 3 of 3 files restored and SHA-256 verified), the stone plaque sat on top of the gate and the moon, and the guided story looked like a dark admin panel. This section changes `view.py`, `export.py`, the static front end and the tests. It does not change `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py` (Requirement 30.26).

### Decisions

1. **The plaque leaves the art.** The old plaque had `margin-top: -60px` (and `-24px` on narrow screens) and covered the lower gate. The plaque is now a normal block after the art. Nothing is positioned over the art except text-free decoration and the sky text. A CSS test asserts that no rule gives `.site-header.plaque` a negative `margin-top`, at any breakpoint, and that no rule of the art container lets content overlap it.
2. **One scene box, two layouts.** `div.hero-scene` holds `div.crypt-banner` (the `aria-hidden` art) and `div.hero-title` (real text). The art is one inline SVG with the viewBox `-300 0 1200 340`: the gate and pillars stay at x 85 to 515 as before, ground and distant stones extend to both sides so the art fills the 76rem shell, and a foreground band of headstones and candles sits at y 285 to 338. The SVG is as tall as `--art-h` (`clamp(230px, 33vw, 345px)`), centered, with `overflow: hidden` on the banner, so at 390 wide the middle 577 viewBox units (the whole gate) show and the sides are cropped.
   - Width of at least 56rem: the title sits in the empty sky to the left of the gate (`max-width: min(22rem, 25vw)`), and the moon sits to the right of the gate. `--sky-h` is 0.
   - Width under 56rem: `--sky-h` is 7.5rem, a sky strip above the art that holds the title on the left and a smaller moon on the right, so the title never touches the gate.
3. **Wordmark and tagline are data, not markup.** They are real text so that a screen reader can read them, which means they cannot live inside the `aria-hidden` banner. `intro.brand` ("Reliquary") feeds `p#brand-line`, which moves out of the plaque into `div.hero-title` and becomes the engraved wordmark. A new `intro.tagline` feeds `p#hero-tagline`. Both stay `hidden` until `render.js` has the data, so Live_Mode shows neither (Requirement 30.9). The brand word is therefore visible once, not in the sky and again in the plaque.
4. **Sky contrast.** Text on the sky is the one case of text not on a stone surface. The lightest sky color the title can reach is the 72 percent stop of the banner gradient, `#1f2a4f`. It becomes the token `--sky-night` and the gradient uses the token, so the test measures the real color. Wordmark text is `--engraved-text` and tagline text is `--parchment-muted`, both checked at 4.5 to 1 or better against `--sky-night`.
5. **Candles and headstones are SVG classes.** The art carries `g.hero-candle` groups (wax rect, wick, flame path and a glow circle filled with the radial gradient `#hero-glow`) and `path.hero-stone` headstones. Fill and stroke come from CSS classes that use `:root` tokens (`--stone-slab`, `--stone-edge`, `--parchment-text`, `--candle-partial`), so there is no new color and no inline style. The art has no `use`, `href`, `text`, `title` or `desc`. Flicker and glow pulse are inside the reduced-motion guard only, so reduced motion shows a complete, static flame.
6. **The story card is a tablet.** `section#story` keeps its id, role and children. Only CSS changes its shape: an arched top (`border-radius` with a large horizontal and vertical radius on the top corners), extra top padding so the candle row and counter clear the curve, a fog layer as a `::before` gradient behind the text, and the existing stone texture. The step text stays on the solid slab. The candle row is the one new element: `div#story-candles` (decorative, `aria-hidden`, empty in the HTML), filled by `story.js` with one `span.story-candle` per step, with `n` read from the data. A candle has the state class `candle-current` (lit), `candle-past` (lit, dim) or `candle-next` (unlit), set on every `go`. It is decoration next to the real "Step i of n" counter, so no meaning depends on it. A ghost and candle motif, `span.story-motif` (aria-hidden, text-free), sits beside the replay button.
7. **The caption is one string with one number from the data.** `view.hero_caption(count)` returns the fixed sentence with `count` (the number of exported Graves) and the constant `EARLIER_RESET_FAILURES = 11`. The 11 is not in the exported data (the earlier trials are not exported), so it is a reviewed constant: a test reads `eval/RESULTS.md` and fails if the 11, the 21 and 10 behind it, or the run names stop matching. Checked on 2026-12-04: 21 `git_reset_hard` trials, 10 restored, 11 not restored (5 in main-20261130-1836, 3 in reset2-20261130-1900, 3 in reset3-20261130-1906); the 16 exported Graves are the 5 `git clean` and 5 `rm -rf` trials of clean2-20261130-1911 and the 6 `git reset --hard` trials of reset4-20261130-1931, so 5 x 3 + 5 x 4 + 6 x 3 = 53 files. The caption is shown only in Export_Mode, because the run names are a claim about the recorded export. `guide_data` puts it under `hero_caption`, and it is `None` for zero Graves. `render.js` writes it with `textContent` into `p#hero-caption` inside `section#hero-plaque`, directly after `ul#hero-figures`.
8. **Honest first step.** The strip title "1. An agent runs a destructive command" read as if the agent acted alone, so it becomes "1. A destructive command runs". The recorded trials asked the agent for the command, and Step 1 and the subline say so.
9. **A clean page.** The contract comment is gone from `index.html` (it is under "Static front end" above). `export._strip_long_comments` removes any HTML comment that spans more than one line from the exported page with a regex over `<!--` to `-->` that contains a newline, leaving one-line comments and everything else byte for byte the same. The source page has none, so the export is unchanged today, and the function guards the next edit.

### DOM contract amendments (Requirement 30)

These entries are part of the DOM contract. They amend the block above.

```
STRUCTURE CHANGE (Requirement 30)
  div.hero > div.hero-scene, then header#site-header (the plaque), in normal flow below the art.
  div.hero-scene > div.crypt-banner [aria-hidden] then div.hero-title.
  header#site-header no longer overlaps the art: no negative margin-top at any breakpoint.
  div.crypt-banner holds span.hero-stars, span.banner-moon, span.hero-fog (top, mid, low) and svg.hero-art
      (viewBox -300 0 1200 340): the gate, pillars, trees and distant stones as before, plus defs with
      radialGradient#hero-glow, path.hero-stone headstones (arched, cross, pointed, slab) and g.hero-candle
      groups (rect.hero-wax, path.hero-wick, path.hero-flame, circle.hero-glow). No text, no use, no href.
  div.hero-title (real text, outside the aria-hidden art) holds, in order:
      p#brand-line.brand-line [hidden]   the engraved wordmark, intro.brand ("Reliquary"). Moved out of the plaque.
      p#hero-tagline.hero-tagline [hidden]   intro.tagline. Both stay hidden in live mode and without data.
  header#site-header now holds, in order: h1#app-title, p#app-intro, p#intro-subline, p#intro-recorded,
      div#intro-actions, ol#how-strip, section#hero-plaque, details#legend, noscript.
  section#hero-plaque > ul#hero-figures, then p#hero-caption.hero-caption [hidden]   hero_caption, export only.

STORY (Requirement 30)
  section#story > div#story-candles.story-candles [aria-hidden] (first child, empty in the HTML, story.js fills it
      with one span.story-candle per step with the class candle-current, candle-past or candle-next, and
      span.story-flame and span.story-wax inside). The counter text "Step i of n" stays the only progress statement.
  span.story-motif [aria-hidden] (span.motif-ghost, span.motif-candle) inside p.story-replay-actions after
      button#story-replay-button. Decorative and text-free.
  The fog behind the card and the arched top are CSS only.
```

### Data shape added

```json
{
  "intro": {"brand": "Reliquary", "tagline": "A haunted crypt for the files your AI agent lost.", "...": "..."},
  "hero_caption": "Counted from the 16 recorded trials on this page (runs clean2 and reset4 in eval/RESULTS.md). Earlier runs, including 11 git reset --hard trials that did not restore, are in the same table."
}
```

### CSS and layout plan

- `.hero { --art-h: clamp(230px, 33vw, 345px); --sky-h: 0px; }` and `@media (max-width: 56rem) { .hero { --sky-h: 7.5rem; } }`. `.crypt-banner { height: calc(var(--art-h) + var(--sky-h)); overflow: hidden; }`. `.hero-art { position: absolute; bottom: 0; left: 50%; height: var(--art-h); width: auto; aspect-ratio: 1200 / 340; transform: translateX(-50%); }`.
- `.site-header.plaque { margin: 1rem auto; }` with no `top`, `transform` or negative margin in any media query. The standalone `.hero-plaque` negative margins (`-7rem`, `-6rem`, `-4rem`) are removed too, since the figures live inside the plaque.
- At 1280 by 720 the art block is about 345 px, so the Intro_Heading and Try_Button end near 630 px and the strip sits below the fold, as Requirement 30.14 allows. At 390 by 844 the strip above the art is 120 px, the art is 230 px, and the heading and button end near 790 px.
- The story arch: `border-radius: 12rem 12rem 0.5rem 0.5rem / 6rem 6rem 0.5rem 0.5rem`, `padding-top: 4.5rem`; under 600 px the horizontal radius is smaller so the arch stays readable.
- New rules sit in one block headed "Requirement 30" before the high contrast and motion blocks. Candle flicker, glow pulse, story candle flicker and story fog drift are declared in the reduced-motion guard only.

### Correctness Properties 129 to 135

**Property 129: The headline matches the story.** `intro_view()["heading"]` equals the exact sentence of Requirement 30.1, the old sentence appears nowhere in `src/`, `tests/` or the spec, the strip title reads "1. A destructive command runs", and the story selected from the recorded manifests is a `git_reset_hard` grave. **Validates: Requirements 30.1, 30.2, 30.3.**

**Property 130: The plaque does not overlap the art.** In `theme.css` no rule for `.site-header.plaque` has a negative `margin-top`, in any media query, none sets `top`, `transform` or `translate` on it, and no rule of `.hero`, `.hero-scene`, `.crypt-banner` or `.hero-art` has a negative margin or lets later content overlap it. In `index.html` the header comes after `div.hero-scene` in document order. **Validates: Requirements 30.4, 30.5.**

**Property 131: The costume is decorative, complete and inert.** The art holds at least four headstones of two shapes and four candles with glow, inside the `aria-hidden` art, with no `text`, `title`, `desc`, `use`, `href`, `style=` or `xmlns`. The wordmark and tagline are outside the `aria-hidden` banner and hold no text in the HTML. Flame and glow animations are inside the reduced-motion guard only and the static look is complete without it. **Validates: Requirements 30.6 to 30.9.**

**Property 132: The costume and story pairs meet contrast.** Wordmark and tagline on `--sky-night`, and every new text pair, is at least 4.5 to 1, computed from `:root` tokens, and every new `:root` color is in the test table. **Validates: Requirements 30.7, 30.12, 30.19.**

**Property 133: The caption is derived from data and checked against the results table.** `hero_caption(n)` embeds `n`, `guide_data` carries it for `n` Graves and `None` for zero, the export writes it, `render.js` shows it only in Export_Mode under the figures, and `eval/RESULTS.md` has 21 `git_reset_hard` trials, 10 restored, 11 not restored, and the runs clean2 and reset4. **Validates: Requirements 30.20 to 30.22.**

**Property 134: The page is clean.** No HTML comment in `index.html` or in an exported `index.html` is longer than 3 lines, the DOM contract text in this file names every guide id, and `export._strip_long_comments` removes multi-line comments and keeps the rest. **Validates: Requirements 30.23 to 30.25.**

**Property 135: The story keeps its behavior and gains a candle row.** `story.js` fills `#story-candles` with one candle per step with exactly one `candle-current`, the earlier ones `candle-past` and the later ones `candle-next`, the row is `aria-hidden`, the counter text and live region are unchanged, and every Story rule of Requirements 27 and 28 still holds. **Validates: Requirements 30.15 to 30.19.**

**Behaviors with no automated test, only the manual screenshots:** that the whole gate and moon are visible, that the title does not cover the gate or the moon, that the plaque sits below the art at 1280 by 720, 1024 wide and 390 by 844, and that the story reads as a crypt scene.

## Error Handling

**Request boundary (untrusted browser input, must never crash the server or leak data).** `server.py` wraps every request in one handler-level `try`/`except Exception` that can only ever produce a 500 response naming the exception's class (never its message or traceback, which could echo a path containing file content indirectly); the server keeps accepting further requests regardless (Requirement 13.1). Before that boundary is even reached, the Host check, the method check, and (for the two POST routes) the full `auth.validate_post` chain each produce a specific, safe status code and reason rather than falling through to the generic handler, so a malicious or malformed request is refused for a nameable reason (Requirement 2, 12, 13.4).

**Store-read boundary (treats `reliquary-core` the same way the CLI and MCP_Server do).** A missing Store directory yields an empty Grave list rather than an error, and the crypt never creates the Store directory itself (Requirement 13.2). A Manifest that fails to parse is reported by path and reason alongside the Graves that did parse, in both the list endpoint and the export builder, using the same isolation pattern as `manifest.read_all` itself (Requirement 4.8, 17.11). An Event_Id that matches no Manifest, or fails the Event_Id format, produces a 404 naming that id from every endpoint that accepts one (Requirement 6.8, 13.3).

**Restore boundary (delegated entirely to `restore.py`).** The crypt makes no restore-safety decision of its own: it forces `overwrite=False` on every call (Requirement 10.2) and reports whatever Outcome, Outcome_Reason, and `recorded` value `restore.py` returns, unchanged (Requirement 10.5). The one place the crypt adds behavior on top of a restore result is presentation: translating `recorded: false` and a `restored_hash_mismatch` entry into visible warnings (Requirement 11.7, 11.8), never into a different Outcome.

**Export boundary (write safety for a destination outside the Store).** `export.build` checks the destination before writing anything: a non-empty directory without the Export_Marker, or a destination inside the Store root, is refused with zero writes (Requirement 17.9, 17.13). A destination that already carries the marker is treated as "ours to update," and the builder tracks which files it wrote on this run so it can remove exactly the stale ones from a prior run without touching anything a user placed there by hand outside the marker's bookkeeping (Requirement 17.10).

## Testing Strategy

**Dual approach.** Unit and integration tests cover the scenarios the prework marked as not profitably randomized: fixed startup behavior (binding, printed URL, signal handling), fixed UI text for single-valued states (`NOTHING_AT_RISK`'s restorable count, the empty-state message, the "no restore recorded" text), and the structural/static checks that are properties of the source code or bundled assets rather than of runtime input (no non-stdlib imports in `server.py`/`export.py`, no restore logic in the `crypt` package, the `crypt` package's own import boundary). Hypothesis property tests, implementing the 53 properties above and Properties 100 to 118 of the Visitor_Guide section, cover every rule that holds across a wide input space. Properties 112 to 118 are structural tests over `index.html`, the scripts and `theme.css`, because the suite has no JavaScript runtime and no browser.

**Library and configuration.** Property tests use `hypothesis`, matching `reliquary-core`. Every property test runs a minimum of 100 examples and is tagged with the feature and property it implements, for example:

```python
# Feature: crypt-dashboard, Property 48: Redaction substitutes every occurrence in scope, and nowhere else, at a boundary
@settings(max_examples=100)
@given(grave_view_models(), workspace_prefixes())
def test_redaction_boundary(grave, prefix):
    ...
```

**Module boundaries drive test boundaries**, per `structure.md`: `tests/test_view.py`, `tests/test_auth.py`, `tests/test_redact.py` exercise the pure modules with no server and no filesystem beyond what Hypothesis strategies need. `tests/test_server.py` drives `CryptRequestHandler` through `http.client` against a server bound to an ephemeral port on `127.0.0.1` in a background thread, torn down after each test. `tests/test_export.py` and `tests/test_cli_crypt.py` use `tmp_path` and `RELIQUARY_HOME` pointed at a temporary Store, per `testing.md` (inherited from `reliquary-core`; this spec's tests never touch the real Store).

**Generators.** Hypothesis strategies cover: Manifest-shaped dicts with randomized Status, Status_Reasons, Captured_Files, Skipped_Files, and Restore_Records (reusing the shape from `reliquary-core`'s `tests/strategies.py` where possible); HTTP header dicts with randomized Host/Origin/Content-Type/Session_Token values, including boundary cases (missing, empty, near-miss port numbers); request bodies with randomized `overwrite` field values and randomized path lists including non-string entries; and pairs of workspace path strings for the redaction boundary property, including deliberately crafted sibling-prefix collisions.

**Example-based and smoke tests** cover: the fixed root-page HTML shape with the embedded config blob, the fixed `index.html`/CSS/JS asset list and their total size under 1 MiB, a grep-based scan of every static asset file and every message-string literal for em/en dashes and out-of-scope terms (the scanner itself is exercised by Property 33/34 against generated text, and this smoke test runs it once against the real bundled files), the fixed four-color contrast table check (Property 36) run once against the real `theme.css` values, and a one-time `reliquary crypt --help` text check for forbidden characters.

**Accessibility checks not amenable to automated testing in this stack** (keyboard operability of every control, visible focus behavior, the Raise_Preview focus trap, usability at 320px width and 200% zoom, text legibility over imagery) are documented as a manual review checklist rather than claimed as automatically verified, consistent with the honest-claims rule: nothing here is asserted as tested unless a test in this suite actually covers it.

**Out of scope for this spec's test suite**: `reliquary-core`'s own Hook, Store, Manifest, and Restore_Engine tests, which live in that spec.
