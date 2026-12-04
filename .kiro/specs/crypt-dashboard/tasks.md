# Implementation Plan: crypt-dashboard

## Overview

Implementation language is Python 3.11+, standard library only (as detected in the Clarify phase and fixed by the `tech` steering). The crypt is built bottom-up so nothing is orphaned: the pure modules first (`auth.py`, `redact.py`, `view.py`), then the HTTP server that consumes them, then the static front end, the export builder, and finally the `crypt` subcommand that wires server and export together.

Key decisions carried from the design:

- `view.py`, `auth.py` and `redact.py` do no filesystem or network I/O. Every rendering decision (status labels, badges, recoverability labels, default selection, confirm enablement, announcement text, export-mode labels, fixed notes) is computed in `view.py` and only displayed by the JavaScript. This keeps the testable surface in Python, because the test suite has no JavaScript runtime.
- The crypt package never reads Blobs, writes workspace files, or computes restore targets. All restores go through `restore.preview` and `restore.restore` (overwrite always false).
- `manifest.py`, `store.py`, `restore.py` and `cli.py` come from the reliquary-core spec. Tasks here assume their documented interfaces (`manifest.read`, `manifest.read_all`, `store.blob_exists`, `restore.preview`, `restore.restore`).
- Tests mirror modules (`tests/test_<module>.py`), use synthetic data only, set `RELIQUARY_HOME` to a tmp path, run offline, and never touch the real `~/.reliquary`. Each Hypothesis test runs at least 100 examples and carries a tag comment `# Feature: crypt-dashboard, Property N: <title>`.
- No em dashes or en dashes anywhere in code, comments, docstrings, UI text or messages. Use commas, periods, colons or a plain hyphen.
- Tests for `server.py` start one server on an ephemeral 127.0.0.1 port in a background thread per test module or per example batch (not per Hypothesis example) and drive it with `http.client`.

## Tasks

- [x] 1. Set up the crypt package skeleton and test helpers
  - [x] 1.1 Create the crypt package layout and packaging
    - Create `src/reliquary/crypt/__init__.py` (no imports at package import time) and the empty directories `src/reliquary/crypt/static/`, `static/css/`, `static/js/`
    - Update `pyproject.toml` so `crypt/static/**` ships as package data
    - Do not create stub modules; each module is created by its own task
    - _Requirements: 3.1, 3.2, 20.5_

  - [x] 1.2 Create shared test helpers for crypt tests
    - Create `tests/crypt_helpers.py` with Hypothesis strategies: Manifest-shaped dicts (random Status, Status_Reasons, Captured_Files, Skipped_Files, Restore_Records), header dicts (Host, Origin, Content-Type, token with missing, empty and near-miss values), request bodies (random `overwrite` values, path lists with non-string entries), and workspace prefix pairs including sibling-prefix collisions such as `/home/user` and `/home/username`
    - Add a helper that builds a synthetic Store and workspace inside `tmp_path` with `RELIQUARY_HOME` set to a tmp path, writing Manifests and Blobs through `manifest.py` and `store.py`
    - Use synthetic data only, never real captured data
    - _Requirements: 8.2, 13.2_

- [x] 2. Implement `auth.py` (pure request validation)
  - [x] 2.1 Implement `src/reliquary/crypt/auth.py`
    - `allowed_hosts(port)`, `allowed_origins(port)`, `host_is_allowed`, `origin_is_allowed`
    - `new_session_token()` using `secrets` with at least 32 bytes of entropy
    - `tokens_match(supplied, real)` using `hmac.compare_digest`, safe for missing or empty values
    - `redact_for_log(line, token)` defensive scrub
    - `PostValidationError` and `validate_post(headers, raw_body, run_token, port)` running, in order: Origin check (403), Content-Type check (415), size check over 1 MiB (413), Session_Token check (403), JSON parse (400), required-field check (400); never echo body content in `reason`
    - Standard library imports only, no I/O
    - _Requirements: 2.1, 12.1, 12.5, 12.6, 12.7, 12.8, 12.9, 12.10, 12.11, 12.12_

  - [x]* 2.2 Write property test for session token strength and host/origin checks
    - **Property 23: Session tokens are strong and distinct**
    - Also add example tests for `host_is_allowed` and `origin_is_allowed` with near-miss ports and hosts
    - Put in `tests/test_auth.py`
    - **Validates: Requirements 12.1**

  - [x]* 2.3 Write property test for token comparison
    - **Property 25: Token comparison is exact**
    - **Validates: Requirements 12.5**

  - [x]* 2.4 Write property test for POST gating order
    - **Property 26: Both authenticated POST routes enforce identical gating, in order**
    - Generate header and body combinations and assert the first failing check decides the status
    - **Validates: Requirements 12.6, 12.7, 12.8, 12.9, 12.10, 12.11, 12.12**

- [x] 3. Implement `redact.py` (pure workspace path redaction)
  - [x] 3.1 Implement `src/reliquary/crypt/redact.py`
    - `WORKSPACE_PLACEHOLDER = "<workspace>/"`
    - `replace_prefix(text, prefix)`: boundary-aware replace (match only when the next character is the path separator or end of string)
    - `apply(grave, workspace_prefix)`: return a new dict with in-scope fields redacted (`workspace`, `git_root`, `base_cwd`, `effective_cwd`, `raw_tool_input_cwd`, `raw_top_level_cwd`, Status_Reason `detail` and `message`, warnings, every path in Captured_Files, Skipped_Files and Restore_Entries) and `command` left untouched
    - `command_mentions_prefix(command, prefix)`
    - Never mutate the input
    - _Requirements: 19.1, 19.2, 19.3, 19.4, 19.5, 19.8, 19.9_

  - [x]* 3.2 Write property test for redaction scope and boundaries
    - **Property 48: Redaction substitutes every occurrence in scope, and nowhere else, at a boundary**
    - Put in `tests/test_redact.py`, include sibling-prefix collision cases
    - **Validates: Requirements 19.2, 19.5, 19.9**

  - [x]* 3.3 Write property test for the untouched command field
    - **Property 49: The `command` field is always left exactly as recorded**
    - **Validates: Requirements 19.3**

  - [x]* 3.4 Write property test for per-manifest prefix isolation
    - **Property 52: Distinct manifests' prefixes never cross-contaminate**
    - **Validates: Requirements 19.8**

- [x] 4. Implement `view.py` (pure view models shared by Live_Mode and Export_Mode)
  - [x] 4.1 Implement the label and badge primitives in `src/reliquary/crypt/view.py`
    - Constants: `HONEST_STATEMENT = "Tested on kiro-cli 3.8.0 (V3) on Linux only"`, "SHA-256 verifies file bytes only", "Existing files will not be overwritten", the NOT_PROTECTED notice, the ignored-files statement, the export Raise-disabled note, the export "target location was not checked" statement, and the metaphor pairings ("Grave" with "destructive command", "Raise" with "restore files", "Crypt" with "recorded commands")
    - `status_view(status)` per the design table (label "NOT PROTECTED" for `NOT_PROTECTED`, distinct icon, candle state and CSS class per Status, plus a text statement of the candle mapping)
    - `verified_badge(verified)` returning "SHA-256 verified", "NOT verified" or "not restored" with distinct CSS classes and accessible names
    - `recoverability_label(outcome, outcome_reason, reason_code)` per the design mapping table, total over the closed sets
    - Plain-language label per Reason_Code (distinct, non-empty)
    - Favorable wording ("protected", "safety net") appears only for `PROTECTED`
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8, 6.3, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7, 11.1, 11.2, 11.3, 11.4, 11.5, 11.6, 15.2, 15.3, 16.1, 16.2_

  - [x] 4.2 Implement summary, list and detail view models in `view.py`
    - `to_grave_summary`, `to_grave_list(manifests, status, limit)` with newest-first ordering, limit clamped to `[1, 500]` default 50, `total` equal to the true matching count, and one `{path, reason}` error entry per unreadable Manifest
    - `to_grave_detail(manifest, preview=None, blob_present=None)` including command, pattern ids, event id, times, workspace, git root, effective cwd, status view and reasons, warnings, captured files (path, size, digest), skipped files with plain labels, restore records newest first with badges, recoverability entries from `preview`, `can_be_raised_count`, and the honest statement
    - When `blob_present` is given (export), add per-file labels "Stored copy present at export time" or "Stored copy missing at export time", the "target location was not checked" statement, and the Raise-disabled note
    - Copy only paths, sizes, digests, counts and closed-set strings, never file bytes
    - _Requirements: 4.1, 4.2, 4.3, 4.6, 4.7, 4.8, 4.9, 5.5, 5.6, 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 7.1, 7.8, 8.1, 8.2, 16.2, 17.5, 18.2, 18.4, 18.5_

  - [x] 4.3 Implement raise preview and raise response view models in `view.py`
    - `to_raise_preview(result)`: entries (path, outcome, outcome_reason) unchanged, the "Existing files will not be overwritten" text, restorable and refused counts, `default_selected` (exactly the `restored_verified` entries), `confirm_enabled` and the "nothing would be restored" text when no selected entry is restorable, and a disabled Raise state with text when the Grave has zero Captured_Files
    - `to_raise_response(result)`: reproduce `outcome`, `outcome_reason`, `verified`, `summary`, `all_selected_verified`, `recorded` unchanged; add badges, the "may not be recorded" warning when `recorded` is false, the hash-mismatch warning when any entry is `restored_hash_mismatch`, the "no files were at risk, nothing to restore" text for the `nothing_to_restore` note, and the ARIA announcement text derived from the summary
    - Offer no overwrite field anywhere in these structures
    - _Requirements: 9.2, 9.3, 9.4, 9.5, 9.7, 9.8, 9.9, 10.5, 11.1, 11.7, 11.8, 11.9, 11.10_

  - [x]* 4.4 Write property test for status rendering
    - **Property 29: Status rendering is exact, distinct, and reserves favorable language**
    - Put in `tests/test_view.py`
    - **Validates: Requirements 5.1, 5.2, 5.3, 5.4, 5.5, 5.7, 5.8, 15.3**

  - [x]* 4.5 Write property test for verified badges
    - **Property 20: Verified-badge rendering is total and exact**
    - **Validates: Requirements 11.1, 11.2, 11.3, 11.4, 11.5**

  - [x]* 4.6 Write property test for recoverability labels
    - **Property 11: Recoverability labeling is total and exact**
    - **Validates: Requirements 7.2, 7.3, 7.4, 7.5, 7.6**

  - [x]* 4.7 Write property test for the can-be-raised tally
    - **Property 12: The "can be raised" count matches the tally**
    - **Validates: Requirements 7.8**

  - [x]* 4.8 Write property test for grave detail completeness
    - **Property 30: Grave detail rendering is complete and counts are consistent**
    - **Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5**

  - [x]* 4.9 Write property test for grave list ordering, filtering and limits
    - **Property 7: Grave list respects ordering, workspace scope, status filter, and limit bounds**
    - Cover ordering, status filter, limit clamping and `total` here; workspace scope is covered by the server list test in task 5.4
    - **Validates: Requirements 4.1, 4.3, 4.4, 4.5, 4.6, 4.7**

  - [x]* 4.10 Write property test for corrupted manifests in the list
    - **Property 8: A corrupted Manifest is reported, not fatal, in the list**
    - **Validates: Requirements 4.8**

  - [x]* 4.11 Write property test for raise preview fidelity
    - **Property 14: Raise preview faithfully reflects `restore.preview` and never mutates**
    - **Validates: Requirements 9.2, 9.4**

  - [x]* 4.12 Write property test for default raise selection
    - **Property 15: Default raise selection is exactly the restorable subset**
    - **Validates: Requirements 9.5**

  - [x]* 4.13 Write property test for confirm enablement
    - **Property 16: Confirm enablement tracks selection restorability**
    - **Validates: Requirements 9.8**

  - [x]* 4.14 Write property test for raise response fidelity
    - **Property 18: Raise response mirrors the engine result unchanged**
    - **Validates: Requirements 10.5**

  - [x]* 4.15 Write property test for conditional warnings
    - **Property 21: Warnings appear exactly when triggered**
    - **Validates: Requirements 11.7, 11.8**

  - [x]* 4.16 Write property test for the completion announcement
    - **Property 22: A completed raise always announces and reloads**
    - Test the Python side: every raise response carries a non-empty announcement derived from its summary and the reload flag. The JavaScript consumer is covered by the manual review items in the Notes
    - **Validates: Requirements 11.9**

  - [x]* 4.17 Write property test for metaphor pairing
    - **Property 31: Metaphor terms are paired with their plain meaning at first use**
    - **Validates: Requirements 15.2**

  - [x]* 4.18 Write property test for the honesty statement
    - **Property 32: The honesty statement is on every view**
    - **Validates: Requirements 16.1**

  - [x]* 4.19 Write property test that view models never contain file content
    - **Property 13: No file content ever appears in a crypt output** (view-model level)
    - Use Captured_Files whose Blob bytes are random, large, binary and unicode, and assert those bytes never appear in any list, detail, preview or raise structure
    - **Validates: Requirements 8.1, 8.2, 8.3**

- [x] 5. Implement `server.py` (Live_Mode HTTP server)
  - [x] 5.1 Implement the server skeleton in `src/reliquary/crypt/server.py`
    - `serve(port, workspace)`: bind 127.0.0.1 only (default port 8765, `0` selects an unused port), generate the Session_Token, print `http://127.0.0.1:<port>/`, close the socket and exit 0 on interrupt, print an error naming the port and error class to stderr and exit non-zero when bind fails
    - `CryptRequestHandler`: Host check first (403, no Store read), method check (405 for anything but GET and POST), hardening headers on every response (`X-Content-Type-Options: nosniff`, same-origin no-framing `Content-Security-Policy`, no `Access-Control-Allow-Origin`, `Cache-Control: no-store` on `/api/`)
    - Static serving under `/static/` with `Path.resolve()` and `is_relative_to` containment (404 for escapes and `..`), Content-Type by extension for `.html .css .js .json .svg .png`
    - Root route renders `index.html` replacing the placeholder `__RELIQUARY_CONFIG__` inside `<script id="reliquary-config" type="application/json">` with `{"mode": "live", "session_token": "...", "api_base": "/api"}`; the token appears nowhere else
    - Single request-level exception boundary returning 500 with only the exception class name, then continuing to serve
    - Access log to stderr without request bodies or the token; no outbound network requests; standard library imports only
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 3.1, 3.5, 3.6, 3.7, 8.3, 12.2, 12.3, 13.1, 13.5, 13.6_

  - [x] 5.2 Implement the read routes in `server.py`
    - `GET /api/graves` (query `status`, `limit`): read through `manifest.read_all` honoring the optional `--workspace`, pass through `view.to_grave_list`; a missing Store returns an empty list and the server never creates the Store directory
    - `GET /api/graves/{event_id}`: read through `manifest.read`, call `restore.preview` with `overwrite=False` always, return `view.to_grave_detail`; malformed or unknown Event_Id yields 404 with a JSON error naming the Event_Id
    - No route returns Blob or workspace file bytes; no route deletes or modifies the Store
    - _Requirements: 4.1, 4.4, 4.5, 4.6, 6.7, 6.8, 7.1, 8.1, 10.6, 13.2, 13.3_

  - [x] 5.3 Implement the POST routes in `server.py`
    - `POST /api/graves/{event_id}/preview` and `POST /api/graves/{event_id}/raise`: run `auth.validate_post` before anything else; reject non-string path entries with 400; reject any `overwrite` value other than JSON `false` with 400; call `restore.preview` or `restore.restore` with `overwrite=False` regardless of the body; return `view.to_raise_preview` or `view.to_raise_response`
    - Unknown Event_Id yields 404 naming it, with no Restore_Engine call
    - POST is accepted only on these two routes
    - Contain no restore logic, no Blob reads, no SHA-256 for restore
    - _Requirements: 9.1, 9.2, 10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 12.4, 12.6, 12.7, 12.8, 12.9, 12.10, 12.11, 12.12, 13.3, 13.4_

  - [x]* 5.4 Write unit and example tests for server startup, routing and list scope
    - Put in `tests/test_server.py`
    - Cover: root page shape and embedded config, bind failure message, port `0`, interrupt exit code, empty Store not created, `--workspace` scope versus all workspaces (the workspace part of Property 7), empty-state data, access log omits token and bodies
    - _Requirements: 1.1, 1.2, 1.3, 1.6, 1.7, 4.4, 4.5, 4.9, 12.2, 13.2, 13.5_

  - [x]* 5.5 Write property test for the Host gate
    - **Property 1: Host header gates every request**
    - **Validates: Requirements 2.1**

  - [x]* 5.6 Write property test for allowed methods
    - **Property 2: Only GET and POST are ever accepted**
    - **Validates: Requirements 2.2, 2.3**

  - [x]* 5.7 Write property test for hardening headers
    - **Property 3: Hardening headers are present on every response**
    - **Validates: Requirements 2.4, 2.5, 2.6**

  - [x]* 5.8 Write property test for static path containment
    - **Property 4: Static file serving cannot escape `static/`**
    - Include `..`, URL-encoded traversal and absolute path inputs
    - **Validates: Requirements 3.5**

  - [x]* 5.9 Write property test for Content-Type mapping
    - **Property 5: Content-Type matches the file extension**
    - **Validates: Requirements 3.6**

  - [x]* 5.10 Write property test for port selection
    - **Property 6: Port selection is honored**
    - **Validates: Requirements 1.4, 1.5**

  - [x]* 5.11 Write property test for grave lookup and unknown ids
    - **Property 9: Grave lookup is faithful and unknown ids are reported by name**
    - **Validates: Requirements 6.7, 6.8, 13.3**

  - [x]* 5.12 Write property test that recoverability preview never overwrites
    - **Property 10: Recoverability is always previewed without overwrite**
    - Spy on `restore.preview` calls
    - **Validates: Requirements 7.1**

  - [x]* 5.13 Write property test for forced overwrite false
    - **Property 17: Raise always forces Overwrite_Flag false**
    - **Validates: Requirements 10.1, 10.2, 10.3**

  - [x]* 5.14 Write property test for non-string paths
    - **Property 27: Non-string paths are rejected before any engine call**
    - **Validates: Requirements 13.4**

  - [x]* 5.15 Write property test that the Store never shrinks
    - **Property 19: No crypt request sequence ever shrinks the Store**
    - Generate request sequences against a tmp Store and compare the Manifest and Blob file sets before and after
    - **Validates: Requirements 10.6**

  - [x]* 5.16 Write property test that the token never leaks
    - **Property 24: The session token leaks nowhere but the root page**
    - **Validates: Requirements 12.3, 13.5**

  - [x]* 5.17 Write property test for exception isolation
    - **Property 28: An unhandled exception degrades one request, not the server**
    - **Validates: Requirements 13.1**

  - [x]* 5.18 Write property test that server outputs never contain file content
    - **Property 13: No file content ever appears in a crypt output** (server level: responses, 500 bodies and access log lines)
    - **Validates: Requirements 8.1, 8.2, 8.3**

- [x] 6. Implement the static front end
  - [x] 6.1 Create `static/index.html` and `static/css/theme.css`
    - Semantic landmarks and headings, a `<script id="reliquary-config" type="application/json">__RELIQUARY_CONFIG__</script>` placeholder block, script tags for `js/api.js`, `js/data.js`, `js/render.js`, `js/app.js`, an ARIA live region, a dialog container for the Raise preview, and the honest statement on every view
    - Define the palette tokens from the design as CSS custom properties (`--stone-bg`, `--parchment-text`, the four candle accents, `--focus-ring`) and tune the values so contrast meets 4.5 to 1 for body text and 3 to 1 for accents and focus ring
    - Distinct shape, icon and border per Status, visible focus ring on every focusable element, system font stacks only, no `http://` or `https://` URLs, no text over decorative imagery
    - Every animation and transition (candle flicker, fog drift, reveals) lives inside `@media (prefers-reduced-motion: no-preference)`; usable at 320 px width and 200 percent text zoom with no horizontal scrolling of main content
    - Total static assets under 1 MiB, no em or en dashes
    - _Requirements: 3.2, 3.3, 3.4, 5.2, 14.1, 14.3, 14.5, 14.6, 14.7, 14.8, 14.9, 15.1, 15.4, 15.5, 15.6, 16.1, 16.5_

  - [x] 6.2 Create the JavaScript modules in `static/js/`
    - `data.js`: Export_Mode loaders for `data/graves.json` and `data/graves/<id>.json`; a missing or unparsable file produces one error naming that file while the remaining Graves still render; sends no POST
    - `api.js`: Live_Mode fetch wrappers for the Crypt_API; Raise and preview calls send the `X-Reliquary-Session-Token` header and JSON body without any overwrite field
    - `render.js`: DOM building shared by both modes, rendering `view.py` output verbatim (labels, badges, notes, counts); no restore logic and no overwrite option
    - `app.js`: reads the embedded config once and selects Live or Export mode; list, status filter and "shown N of total" text; detail view; Raise flow (preview first, separate confirm, default selection from `default_selected`, confirm disabled from `confirm_enabled`, disabled while in flight, ARIA live announcement, then exactly one reload of the Grave); focus moves into the preview dialog, is trapped there, and returns to the Raise control on close; in Export_Mode the Raise control is `disabled` with the fixed note, a persistent banner shows export time and redaction flag
    - No em or en dashes in string literals
    - _Requirements: 3.3, 4.2, 4.3, 4.7, 4.8, 4.9, 9.1, 9.3, 9.5, 9.6, 9.7, 9.8, 9.9, 10.7, 11.1, 11.9, 12.4, 14.2, 14.4, 16.5, 18.1, 18.2, 18.3, 18.4, 18.5, 18.7, 18.8_

  - [x]* 6.3 Write property test that no em or en dash appears in UI output
    - **Property 33: No em dash or en dash in anything the UI emits**
    - Scan every static asset, every server message string, and the `reliquary crypt --help` text; include a generated-text case proving the scanner flags U+2014 and U+2013
    - Put in `tests/test_crypt_static.py`
    - **Validates: Requirements 16.5, 20.6**

  - [x]* 6.4 Write property test that no out-of-scope term appears
    - **Property 34: No out-of-scope reference in anything the UI emits**
    - **Validates: Requirements 16.6**

  - [x]* 6.5 Write property test for palette contrast
    - **Property 36: The defined palette meets its contrast thresholds**
    - Parse the custom properties from the real `theme.css` and compute WCAG ratios
    - **Validates: Requirements 14.1, 14.3**

  - [x]* 6.6 Write test for reduced-motion parity
    - **Property 35: Reduced-motion rendering preserves information and controls**
    - Python-verifiable part: every animation or transition rule sits inside the `no-preference` guard, and the view model for any Grave contains the same text and controls regardless of motion
    - **Validates: Requirements 15.5**

  - [x]* 6.7 Write test for export-mode read-only presentation data
    - **Property 45: Export-mode rendering is always read-only and self-describing**
    - Python-verifiable part: exported detail data carries the disabled Raise state and fixed note, the per-file present or missing label matching `blob_present` with the target-not-checked statement, and no Session_Token-shaped value appears in any exported file
    - **Validates: Requirements 18.2, 18.3, 18.4, 18.6**

  - [x]* 6.8 Write test for mode selection
    - **Property 46: Mode selection renders the correct code path**
    - Static check: `app.js` reads `mode` from the embedded config and references the `api.js` functions only on the live branch and the `data.js` loaders only on the export branch
    - **Validates: Requirements 18.7**

  - [x]* 6.9 Write test for client-side isolation of bad export files
    - **Property 47: Missing or corrupt exported data is isolated client-side**
    - Static check on `data.js` and `render.js` that each load failure is caught per file and reported by file name; combine with a fixture export containing a corrupt JSON file
    - **Validates: Requirements 18.8**

- [x] 7. Implement `export.py` (static export builder)
  - [x] 7.1 Implement `src/reliquary/crypt/export.py`
    - `EXPORT_MARKER_NAME = ".reliquary-export"`, `ExportSummary`, and `build(dest, workspace, manifests_dir, redact_enabled)`
    - Refuse before any write: a non-empty `dest` without the marker, or a `dest` that resolves inside the Store root (error naming the directory to stderr, non-zero result)
    - Read Manifests via `manifest.py` from the Store or from `--manifests-dir`; filter by `--workspace`; skip unparsable files, reporting path and reason to stderr and continuing
    - Convert each with `view.to_grave_detail(manifest, blob_present=...)` using `store.blob_exists` at export time; apply `redact.apply` per Manifest with its own prefix unless disabled
    - Write copied static assets, `data/graves.json` (export time in UTC, redaction flag, list, total), `data/graves/<event_id>.json`, and the marker listing the files the builder wrote; on re-export remove only previously written files that no longer correspond to a Grave
    - Print the redaction note to stderr for each Manifest whose `command` contains its prefix; print the "contains absolute workspace paths" warning once when redaction is disabled
    - Copy no Blob and no workspace file; modify nothing in the Store; the exported data holds no Session_Token
    - _Requirements: 8.4, 17.1, 17.2, 17.3, 17.4, 17.5, 17.6, 17.7, 17.8, 17.9, 17.10, 17.11, 17.12, 17.13, 17.14, 18.6, 19.1, 19.2, 19.3, 19.4, 19.5, 19.6, 19.7, 19.8_

  - [x]* 7.2 Write property test for export site structure
    - **Property 37: Export site structure is complete for any manifest set**
    - Put in `tests/test_export.py`
    - **Validates: Requirements 17.2, 17.6**

  - [x]* 7.3 Write property test for export field fidelity
    - **Property 38: Exported Grave data is field-faithful, modulo redaction and source**
    - **Validates: Requirements 17.4, 17.7, 17.8, 19.7**

  - [x]* 7.4 Write property test for blob presence flags
    - **Property 39: Exported blob-presence flags reflect the Store at export time**
    - **Validates: Requirements 17.5**

  - [x]* 7.5 Write property test for unsafe destinations
    - **Property 40: An unsafe export destination is always refused before any write**
    - **Validates: Requirements 17.9, 17.13**

  - [x]* 7.6 Write property test for re-export convergence
    - **Property 41: A second export converges exactly to the current manifest set**
    - **Validates: Requirements 17.10**

  - [x]* 7.7 Write property test for corrupted manifests during export
    - **Property 42: A corrupted Manifest is reported, not fatal, during export**
    - **Validates: Requirements 17.11**

  - [x]* 7.8 Write property test that export never mutates the Store
    - **Property 43: Export never mutates the Store**
    - Compare byte-level snapshots of every file under the tmp Store before and after
    - **Validates: Requirements 17.12**

  - [x]* 7.9 Write property test for the export summary
    - **Property 44: Export completion summary is accurate**
    - **Validates: Requirements 17.14**

  - [x]* 7.10 Write property test for the command redaction note
    - **Property 50: The redaction note is printed if and only if the command contains the prefix**
    - Cover both `command_mentions_prefix` and the stderr output of `export.build`
    - **Validates: Requirements 19.4**

  - [x]* 7.11 Write property test for disabled redaction
    - **Property 51: Disabling redaction leaves every field unchanged and always warns**
    - **Validates: Requirements 19.6**

- [x] 8. Wire the `crypt` subcommand into the CLI
  - [x] 8.1 Add the `crypt` subcommand to `src/reliquary/cli.py`
    - `add_crypt_subcommand(subparsers)` with `--port`, `--workspace`, `--export DIR`, `--no-redact`, `--manifests-dir PATH`; help text for each option free of em and en dashes
    - `run_crypt(args)`: validate option combinations first (`--no-redact` or `--manifests-dir` without `--export` is an error naming the option, exit non-zero, start no server; `--port` with `--export` is an error stating that `--port` does not apply to an export, write no files); then call `server.serve` or `export.build` and print the one-line export summary
    - Import `crypt.server` and `crypt.export` lazily inside `run_crypt`; contain no restore logic
    - _Requirements: 1.1, 17.1, 17.14, 20.1, 20.2, 20.3, 20.4, 20.5, 20.6_

  - [ ]* 8.2 Write property test for invalid option combinations
    - **Property 53: Invalid option combinations are rejected before any side effect**
    - Put in `tests/test_cli_crypt.py`; patch `server.serve` and `export.build` to assert they are never called on rejected input
    - **Validates: Requirements 20.2, 20.3**

- [x] 9. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 10. Boundary and integration checks
  - [ ]* 10.1 Write structural boundary tests
    - Put in `tests/test_crypt_boundaries.py`
    - Assert: `crypt` modules import only the standard library plus `restore`, `manifest` and `store`; no module outside `cli.py` imports `crypt`; no `crypt` source reads a Blob, writes into a workspace, computes restore targets or computes SHA-256 for restore; no static asset references an absolute `http://` or `https://` URL; total static asset size is under 1 MiB; `server.py` registers no route that deletes, prunes or modifies a Blob or Manifest
    - _Requirements: 1.8, 3.3, 3.7, 8.1, 10.4, 10.6, 15.6, 20.4, 20.5_

  - [ ]* 10.2 Write an end-to-end integration test
    - Put in `tests/test_crypt_integration.py`
    - In a tmp git repo and tmp `RELIQUARY_HOME` with synthetic files: build a Store, start the server, list graves, open a detail view, preview a Raise, perform a Raise with the token, confirm the file is restored with SHA-256 verified and the Restore_Record appears; confirm an existing target is refused and not overwritten; then export the same Store and confirm the exported detail JSON matches the live detail shape, redaction applied, Raise disabled
    - Never run destructive commands against the real working tree
    - _Requirements: 6.7, 7.1, 9.2, 10.1, 10.2, 10.5, 11.9, 17.2, 17.4, 18.7, 19.1_

- [ ] 11. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 12. Local time, restore-field display, snapshot banner and haunted polish
  - [x] 12.1 Add the data layer in `view.py`, `server.py` and `export.py`, with tests
    - In `view.py`: read `current_file_matches_head` with fallback to `matches_head` for preview entries (objects or dicts) and `replace_committed_used` for Restore_Entries; add plain labels for every Outcome_Reason including `not_in_head` and `head_unavailable`; add the label "Replaced a file that was identical to the last commit"; add comparison labels ("Identical to the last commit", "Differs from the last commit", "Not compared with the last commit"); add the plain-words explanation in the Raise_Preview when any entry is identical, stating that Raise in the crypt never overwrites and that replacing needs the CLI or MCP server with replace_committed; add the epitaph text per Grave (list summary and detail) following Requirement 24.6; add a `ghost` flag in the Raise response that is true only when `all_selected_verified` is true and at least one entry is `restored_verified`; add the fixed export banner text constant "Static snapshot of real Reliquary trial manifests. Raise is disabled here. Run reliquary crypt locally to restore files."
    - In `server.py`: the preview route makes one extra `restore.preview` call with `replace_committed` true, used only for the comparison values, and merges them into the entries of the call with `replace_committed` false (outcomes always come from the latter); a failure of the extra call yields null comparison values; `restore.restore` is always called with `replace_committed` false; a `replace_committed` body field other than JSON false gives 400 with no engine call
    - In `export.py`: write the banner text into `data/graves.json`
    - Keep every raw timestamp unchanged in all JSON
    - Add tests in `tests/test_view.py`, `tests/test_server.py` and `tests/test_export.py` (each new Hypothesis test at least 100 examples, tag comment `# Feature: crypt-dashboard, Property N: <title>` with N from 54 upward): comparison fallback and labels, explanation shown if and only if some entry is identical, preview outcomes unaffected by the extra call, `replace_committed` always false for restore, 400 on a non-false body field, epitaph truth and wording, ghost flag condition, banner constant and export data, no file content, no dashes
    - Do not edit `restore.py`, `manifest.py`, `store.py` or `cli.py`
    - _Requirements: 22.1, 22.2, 22.3, 22.4, 22.5, 22.6, 22.7, 22.8, 22.9, 22.10, 23.1, 23.3, 24.6, 24.7_

  - [x] 12.2 Add local time, banner, haunted polish and front-end tests, then run the crypt test files
    - In `static/js`: format every timestamp in the viewer's local zone with the zone abbreviation using `Date` and `Intl`, as a `time` element with `datetime` and `title` holding the raw UTC value and an accessible description; unparsable values shown raw; render the new restore fields, comparison labels and the explanation text from the view data; render the export banner at the top in Export_Mode only; show the epitaph; show the ghost on the `ghost` flag only, hidden from assistive technology
    - In `static/index.html` and `static/css/theme.css`: fog layer with slow drift, candle flame states that follow Status with text, headstone-shaped Grave cards with engraved command, moonlit header, subtle grain from CSS or a static file (no `data:` URI), ghost rise; every animation inside `prefers-reduced-motion: no-preference`; NOT_PROTECTED stays unmistakable; contrast of at least 4.5 to 1 for text and 3 to 1 for large text, icons and boundaries, with no text over fog, grain or ghost; system fonts only; assets under 1 MiB
    - Extend `tests/test_crypt_static.py` (Properties 55 and up): palette contrast for any new tokens, all new animation inside the reduced-motion guard, no dashes or out-of-scope terms, no external URL or `data:` URI, the banner and ghost wiring (structural), and a node-based local-time test that is skipped when node is missing and checks the zone abbreviation and the raw UTC `title`
    - Run all crypt test files together: `tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`; fix failures caused by this work; report counts
    - Do not edit `restore.py`, `manifest.py`, `store.py` or `cli.py`
    - _Requirements: 14.1, 14.6, 15.4, 21.1, 21.2, 21.3, 21.4, 21.5, 21.6, 21.7, 22.1, 22.4, 22.5, 22.10, 23.1, 23.2, 23.4, 23.5, 24.1, 24.2, 24.3, 24.4, 24.5, 24.8, 24.9, 24.10, 24.11_

- [x] 13. Graveyard hero, headstone grid and opened-crypt detail
  - In `view.py`: add `hero` figures to the Grave list response (commands recorded, files captured, raised and SHA-256 verified, NOT PROTECTED) computed over all Manifests matching the filter and scope, add `short_command` to the Grave summary and detail following Requirement 25.10, and add a per-file outcome glyph key and text to the detail file list data; in `export.py`: write the figures into `data/graves.json`; keep every raw timestamp and the full command unchanged
  - In `static/`: moonlit hero with an inline SVG wrought-iron gate and the figures as real text on a solid plaque; drifting fog across the top and between rows; a responsive headstone grid on a ground line with deterministic height variation from the Event_Id; short command as the engraving and the Event_Id as a small muted line; the detail view as an opened crypt with a file list and shape-distinct outcome glyphs; the legend collapsed by default; a cracked, unlit, red headstone for NOT_PROTECTED that keeps its icon, border, label and notice; every animation inside `prefers-reduced-motion: no-preference`; AA contrast; no external asset, no `data:` URI, system fonts only
  - Add tests (Properties 80 and up, each new Hypothesis test at least 100 examples, tag comment `# Feature: crypt-dashboard, Property N: <title>`): figures equal an independent tally over all matching Manifests and are not limited by the page limit, `short_command` rules, full command still present, glyph totality and distinctness, export data carries the figures, structural checks for the hero, the grid, the collapsed legend and the reduced-motion guard, palette contrast for new colors, no dashes, no external URL or `data:` URI, assets under 1 MiB
  - Look at `docs/assets/crypt.png` and `/tmp/crypt-full.png` first; if a headless browser is available render the new export and look at it before finishing
  - Run all crypt test files together and fix failures caused by this work
  - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
  - _Requirements: 25.1, 25.2, 25.3, 25.4, 25.5, 25.6, 25.7, 25.8, 25.9, 25.10, 25.11, 25.12, 25.13, 25.14, 25.15, 25.16_

- [x] 14. Raise dialog and detail fixes from a live Raise
  - In `static/js` and `static/css`: result entries as path line plus outcome and badge line with visible separation; after a completed Raise hide Confirm and Cancel, show one Close button and focus it; make the ghost render above the dialog and its backdrop (the dialog is in the top layer, so the ghost must live in the dialog or in the top layer) and stay static under reduced motion; give the Raise dialog and the detail view the crypt styling of the list (stone texture, candle in the header, engraved title) at AA contrast
  - In `view.py`: the comparison label is "Not a git reset case" when the target does not exist and otherwise keeps the HEAD comparison text; keep `current_file_matches_head` data unchanged
  - Update existing tests that encode the old label or the old button flow, and add tests (Properties 93 and up, at least 100 examples where input is generated, tag comment `# Feature: crypt-dashboard, Property N: <title>`): label rule, structural checks for the result layout, the single Close action and focus, the ghost placement and reduced-motion state, new colors at AA contrast, no dashes
  - Look at `docs/img/05-live-raise-preview.png`, `06-live-raised-ghost.png` and `07-live-raised-result.png` first; if a headless browser is available, render a live Raise against a synthetic store in tmp dirs (never the real working tree) and check the ghost and the result layout before finishing
  - Run all crypt test files together and fix failures caused by this work
  - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
  - _Requirements: 26.1, 26.2, 26.3, 26.4, 26.5, 26.6_

- [x] 15. First-time visitor guide (Requirement 27)
  - [x] 15.1 Add the fixed copy, Glossary and restore-record field to `view.py`
    - In `view.py`: add `replace_committed` (a bool read from `RestoreRecord.replace_committed`) to `_restore_record_view`. This is the only change to an existing structure, and it is additive: nothing is removed or renamed
    - Add `GlossaryTerm`, `GLOSSARY` (grave, manifest, protected, partial, not_protected, nothing_at_risk, raise, sha256, replace_committed, hook, candle, each once, with the term, gloss and one or two sentence definition of the design table), `WORDS_HEADING`, `STORY_STEP_KEYS`, a key table that maps the Status values `NOT_PROTECTED` and `NOTHING_AT_RISK` (and the others) to their Glossary keys, `plain(runs)` and `glossary_view()` returning the one shared object. The Grave and Raise glosses come from `METAPHOR_PAIRINGS`; the Manifest gloss is "the record of one command"
    - Add `intro_view()` (brand line, Intro_Heading, subline, Recorded_On_Line, Try_Button label, exactly as in Requirement 27.5 to 27.8), `how_it_works_view()` (the three titles of Requirement 27.9 and one sentence of at most 30 words each) and `footer_view()` (source line, video line, honest statement, install heading and the three install steps with one plain sentence each)
    - Build every sentence as runs (`{"t"}`, `{"t", "term": key}`, `{"t", "code": true}`) so each Glossary_Term in the copy sits in a term run; the HTML and JavaScript hold no copy
    - Read `cli.py` and `README.md` (read only) and confirm that `install`, `crypt` and `install --scope` exist and that the three install commands appear in the README Install section before writing the notes
    - No file content, no URL, no `data:`, none of "Wet Ink", "team policy", "central audit", "other agents", and no U+2014, U+2013 or U+2212 in any string
    - Files that may be edited: `src/reliquary/crypt/view.py`, and `tests/test_view.py` only to update existing assertions that list the exact keys of the restore-record view. Any other file is out of scope for this task
    - Run all crypt test files together (`tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`) and fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 27.3, 27.6, 27.7, 27.8, 27.9, 27.26, 27.31, 27.36, 27.37, 27.42, 27.49, 27.50, 27.53, 27.54, 27.55_

  - [x] 15.2 Add story selection and the story builder to `view.py`
    - In `view.py`: `story_record(detail)` (newest restore record with at least one entry where every entry is `restored_verified` and `verified` is true, newest by `created_at` through the existing `_time_key`, ties by later list position), `select_story(details)` (considered means Status `PROTECTED` and a `story_record`; prefer the newest detail whose `pattern_ids` contain `git_reset_hard`, else the newest considered; ties by greater Event_Id; input order never matters), and `build_story(details)`
    - A detail with a missing or malformed `restore_records` is skipped and never raises; when nothing qualifies `build_story` returns `None` and invents nothing
    - `build_story` returns `event_id`, `tag`, `file_count`, the six `steps` in the order `STORY_STEP_KEYS` (heading runs, paragraphs as runs, the `highlight` flag on step 2 only, `code` on step 1, `block` names `manifest`, `restore`, `replay` and `result`), `manifest` (Status, found, captured and skipped parts with labels, one file row per captured file with `path`, `size`, `size_text`, `digest`, `digest_short`), `restore` (restore id, time, `overwrite`, `replace_committed`, `variant` of `swapped`, `written_back` or `overwrite` chosen only from those two values, `facts`, `explanation`), `replay` (button text, the exact notice, `entries` in recorded order with path, outcome, `outcome_text`, `verified`, badge, `replace_committed_used`, `head_label`, and `done_text`) and `result` (`restored`, `total`, text, `sha_scope`, `tested_on`, `pointer`, `covers_all_captured`)
    - Step copy follows the design table: step 1 says the agent "was asked" and holds the sentence "The trial prompt asked for this command." and never says the agent deleted, decided or chose; step 4 states the neutral-prompt protocol sentence that `eval/README.md` records (read it, do not edit it); "file" is singular when the count is 1
    - Every number, path, size, digest, outcome and count comes from the chosen detail only; the function reads the already redacted detail dicts, so redaction is inherited. No file content
    - Files that may be edited: `src/reliquary/crypt/view.py`. Any other file is out of scope for this task
    - Run all crypt test files together (`tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`) and fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 27.16, 27.17, 27.18, 27.19, 27.20, 27.26, 27.27, 27.28, 27.29, 27.30, 27.32, 27.35, 27.51, 27.52, 27.53, 27.55_

  - [x] 15.3 Add scope data, `guide_data` and the live Glossary key to `view.py`
    - In `view.py`: `scope_view(details, story)` returning `default` "story", `texts` for `story` ("Showing 1 of N graves"), `all` ("Showing all N graves") and each of the four Status values ("Showing M of N graves", M the true count of that Status), `show_all_label` ("Show all N graves") and `show_story_label` ("Show only the story grave"); `None` when there is no story
    - Add `guide_data(details)` returning exactly the keys `intro`, `how_it_works`, `story`, `scope`, `glossary`, `footer`; `story` and `scope` are `None` when no Grave qualifies, and the other four are always present, including for zero Graves
    - `to_grave_list` adds one key, `glossary` (the same object as `glossary_view()`), and nothing else, so the live list response is otherwise unchanged
    - `view.py` stays pure: no filesystem or network I/O
    - Files that may be edited: `src/reliquary/crypt/view.py`. Any other file is out of scope for this task
    - Run all crypt test files together (`tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`) and fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 27.1, 27.2, 27.3, 27.11, 27.19, 27.36, 27.43, 27.44, 27.45, 27.55_

  - [x] 15.4 Write the guide data into the export in `export.py`
    - In `export.py`: keep the redacted detail dict of every exported Manifest (`_grave_data` already builds it), call `view.guide_data(details)` once and merge the result into `_list_data` next to `hero`, `hero_by_status` and `banner_text`; add no other guide logic
    - When no Grave qualifies, print the single stderr line "no Grave qualifies for the story", keep `story` and `scope` null, and still exit 0
    - Confirm that `_static_assets` copies every file under `static/`, including the new `terms.js` and `story.js`, and that the marker lists them; edit the copy code only if it filters by name
    - Copy no Blob and no file content; the Guide_Data holds no Session_Token, no workspace path outside the recorded `command`, and no file content; re-export convergence and Store immutability stay as they are
    - Files that may be edited: `src/reliquary/crypt/export.py`. Any other file is out of scope for this task
    - Run all crypt test files together (`tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`) and fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 27.1, 27.3, 27.4, 27.11, 27.19, 27.20, 27.36, 27.52, 27.54, 27.55_

  - [x] 15.5 Confirm and finish the Live_Mode glossary pass-through in `server.py`
    - In `server.py`: `GET /api/graves` returns the `glossary` key that `view.to_grave_list` now adds, and none of `story`, `scope`, `intro`, `how_it_works`, `footer`; the root page carries no Visitor_Guide sentence and keeps `#app-intro` and `#raise-button`
    - The expected result is no code change, because the route already passes the list through `view.to_grave_list`. If that holds, leave `server.py` untouched and say so in the task result; edit it only when a defect is found
    - The Raise routes, the token handling and every hardening header stay as they are
    - Files that may be edited: `src/reliquary/crypt/server.py` (only if a defect is found). Any other file is out of scope for this task
    - Run all crypt test files together (`tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`) and fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 27.2, 27.36, 27.45, 27.55_

  - [x] 15.6 Restructure `index.html` for the guide
    - In `static/index.html`: apply the DOM contract additions of the design: `header#site-header` moves inside `div.hero` as the Intro_Plaque (brand line, `h1#app-title`, `p#app-intro`, subline, recorded line, `div#intro-actions` with `button#try-demo` hidden, `ol#how-strip` hidden, then `section#hero-plaque`, `details#legend` and the noscript), `section#story` (hidden, `aria-labelledby`, `h3#story-step-heading` with `tabindex="-1"`, counter, `button#story-close`, body, `nav.story-nav` with `button#story-back` and `button#story-next`), `div.list-count-row` holding `p#list-count` and `button#scope-toggle` (hidden), `section#glossary` with `dl#glossary-list` before the footer, `div#term-popover` (hidden, `aria-hidden="true"`) as the last child of `body`, and the footer ids
    - The skip link stays the first focusable element. Static Glossary_Terms are written as `span[data-term="KEY"]` outside links, buttons, summaries, options and labels, and every heading that uses a Glossary_Term carries the gloss in parentheses, for example "Manifest (the record of one command)" in `h3#meta-heading`
    - Extend the comment block at the top with every new id and the structure change; script order is `api.js`, `data.js`, `time.js`, `terms.js`, `render.js`, `story.js`, `app.js`, all deferred
    - No inline script, no inline style, no `http`, `//` or `data:` in any `href` or `src`; hold no Visitor_Guide sentence (the text comes from the data); Live_Mode keeps the existing heading, introduction and Raise control
    - Look at `docs/img/01-export-hero.png` and `docs/img/02-export-full.png` first
    - Files that may be edited: `src/reliquary/crypt/static/index.html`. Any other file is out of scope for this task
    - Run all crypt test files together (`tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`) and fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 27.2, 27.5, 27.10, 27.11, 27.12, 27.15, 27.21, 27.22, 27.24, 27.37, 27.40, 27.41, 27.42, 27.43, 27.49, 27.53, 27.54_

  - [x] 15.7 Create `static/js/terms.js` (Term_Control and Term_Popover)
    - Create `static/js/terms.js` exposing `Reliquary.terms = {configure, control, upgrade, wrapWord, closeAll}` and implement the Term state machine of the design: `pointerenter`, `pointerleave` (close after `TERM_LEAVE_MS` unless the pointer entered the other element, or the control is focused or pinned), `focus`, `blur`, `click` toggle (pinned), Escape `keydown` in the capture phase with `preventDefault` and `stopPropagation` while open so an enclosing dialog stays open, `pointerdown` outside, `scroll` and `resize` reposition
    - Controls are `button.term-btn[type=button]` with the term as accessible name, `aria-describedby="gloss-def-KEY"` and `aria-expanded` following the state; the popover text is copied from `dd#gloss-def-KEY` with `textContent`, and the popover is `aria-hidden="true"`, `position: fixed`, clamped to the viewport at 320 px, and moved into the open `dialog` ancestor so it shows above the backdrop
    - `upgrade(root)` turns `span[data-term]` into controls only when the key is in the Glossary, and never creates a control inside `a`, `button`, `summary`, `option` or `label`; `wrapWord` wraps the first whole-word match only at its fixed call sites; a key that is not in the Glossary never gets a control
    - No `fetch`, `XMLHttpRequest`, `sendBeacon`, `WebSocket`, `localStorage`, `sessionStorage`, `indexedDB`, `document.cookie` or `Reliquary.api`; no sentence and no digit in any string literal (timings are `*_MS` constants); no U+2014, U+2013 or U+2212
    - Look at `docs/img/05-live-raise-preview.png` first, because the popover must also work above that dialog
    - Files that may be edited: `src/reliquary/crypt/static/js/terms.js` (new). Any other file is out of scope for this task
    - Run all crypt test files together (`tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`) and fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 27.33, 27.37, 27.38, 27.39, 27.40, 27.47, 27.48, 27.53, 27.54_

  - [x] 15.8 Add the guide layout, term and story styles to `theme.css`
    - In `static/css/theme.css`: Intro_Plaque (solid `--stone-slab`, carved border, overlaps the gate art by a negative top margin), brand line, `h1` at `2rem` (clamp from 1.25rem at 390 px), subline, recorded line, `#try-demo` (min 44 px high, full width on narrow screens), `.how-strip` (3 columns with `minmax(0, 1fr)`, one column at or below 40rem), story panel (`max-width: 48rem`), `.story-code`, `.story-card`, `.story-files`, replay rows (path line, then outcome and badge line), `.story-ghost-slot` (fixed height, `overflow: hidden`), `.story-highlight` (3 px outline in `--candle-partial`) and `.story-tag`, `#scope-toggle`, `.term-btn` (dotted underline and a small "?" shape so the marker is not color only, 44 by 44 hit area from a positioned `::after`), `.term-popover`, `.words`, footer install list
    - Reuse the existing color tokens so no new pair needs tuning (plaque text on `--stone-slab`, muted text, `--stone-edge` boundaries, `--candle-partial` underline and focus ring, popover on `--stone-raised`); every new rule that sets `color` sits on a background that is in the table of task 15.29
    - Every new `animation`, `transition`, `@keyframes` and `scroll-behavior` (row reveal, ghost rise, popover fade, smooth scroll) lives inside the existing `@media (prefers-reduced-motion: no-preference)` block; outside it a row is simply shown and the ghost is a static shape
    - Layout budget: at 1280 by 720 the strip bottom is at most 640 px; at 390 by 844 the Try_Button bottom is at most 780 px; below 40rem the strip, figures, story nav and scope row stack in one column; every new text container, file path and digest has `min-width: 0` and `overflow-wrap: anywhere`; body text at least `1rem`; no `data:` URL and no `url(http`; assets stay under 1 MiB in total
    - Look at `docs/img/01-export-hero.png` and `docs/img/02-export-full.png` first
    - If a headless browser is available (Playwright, or Chrome at `/usr/bin/google-chrome`), build an export from `/tmp/demo-manifests` into a temp dir (never into `demo-site/`), serve it on 127.0.0.1 and look at the result before finishing; remove the temp dir and screenshots afterwards
    - Files that may be edited: `src/reliquary/crypt/static/css/theme.css`. Any other file is out of scope for this task
    - Run all crypt test files together (`tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`) and fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 27.5, 27.13, 27.14, 27.28, 27.34, 27.38, 27.39, 27.46, 27.47, 27.48, 27.54_

  - [x] 15.9 Add guide, term and glossary rendering to `render.js`
    - In `static/js/render.js`: `renderGuide(list, mode)` renders only what the data carries; a missing or malformed key removes only its part (Requirement 27.4) and no replacement text is invented. In Export_Mode: set `h1#app-title` from `intro.heading`, hide `#app-intro`, fill brand line, subline, recorded line, show `#try-demo` only when `story` is not null, render `ol#how-strip` from the runs, and render the footer (source, video, honest statement, install list as `code.cmd` and `span.cmd-note`, no hyperlink)
    - Add the helper that builds DOM from runs (text nodes, `code`, and `terms.control` for a `term` run) for use by `story.js`; render `section#glossary` from `list.glossary` in both modes (`dt#gloss-term-KEY` with the gloss in a `span.plain-term`, `dd#gloss-def-KEY`) and call `terms.upgrade` on the page
    - Run-time terms: Status chips and legend items and the hero figure "NOT PROTECTED" via `terms.control` keyed by the Status through the view key table, except inside a link; `terms.wrapWord` for "Candle" in `p.candle-text`, "SHA-256" in `p.badge-note` and "replace_committed" in `p#raise-head-explanation`; the badge element keeps its exact text and markup (Property 20)
    - Live_Mode shows no Intro_Plaque text, no Try_Button, no Story, no scope toggle and no footer lines, and keeps the heading, the introduction and the Raise control as they are
    - Look at `docs/img/01-export-hero.png`, `02-export-full.png` and `03-live-graveyard.png` first
    - No Visitor_Guide sentence, no number of the Story and no U+2014, U+2013 or U+2212 in any string literal
    - Files that may be edited: `src/reliquary/crypt/static/js/render.js`. Any other file is out of scope for this task
    - Run all crypt test files together (`tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`) and fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 27.1, 27.2, 27.3, 27.4, 27.5, 27.6, 27.7, 27.8, 27.9, 27.11, 27.12, 27.37, 27.40, 27.41, 27.42, 27.49, 27.50, 27.53_

  - [x] 15.10 Create `static/js/story.js` (Story, replay and highlight)
    - Create `static/js/story.js` exposing `Reliquary.story = {init, open, close, go}` and the named transitions `start`, `next`, `back`, `close`, `replay` of the design: Next and Back cancel timers and set the replay to idle; at the ends the matching button has the `disabled` attribute; Close cancels timers, removes the ghost and highlight, hides the panel and returns focus to `#try-demo`
    - Render of a step builds `h3#story-step-heading` from the heading runs, the counter "Step " + number + " of " + count, the paragraphs, `pre.story-code > code`, and the one `block` (manifest card with a `title` of the full digest on each digest, restore facts with a Term_Control for `replace_committed`, replay block, result block); the highlight (`story-highlight`, `aria-current`, `span.story-tag` with the `story.tag` text) is set only for a step with `highlight` and cleared otherwise; the step text comes from the data and `story.js` holds no sentence apart from "Step" and "of"
    - After each render call `focus()` on the Step_Heading, then write the live text "Step i of n: " + plain heading into `#live-region` (cleared first, set on the next task so equal texts are announced again); when the headstone is outside the viewport use `scrollIntoView({block: "nearest", behavior})` with `behavior` chosen from `matchMedia("(prefers-reduced-motion: reduce)")`, and never move focus to the headstone
    - Replay: read `prefers-reduced-motion` with `matchMedia` before any timer; with motion show the ghost in `#story-ghost-slot`, wait `REPLAY_GHOST_MS`, append one `li.replay-row` per entry in recorded order every `REPLAY_ROW_MS`, remove the ghost, then show `replay.done_text` in `#story-replay-done` and announce it once; under reduce show a static ghost and every row at once; the badge text "SHA-256 verified" appears only for `verified` true. The replay sends no request and writes no file, cookie or storage
    - Forbidden in this file: `fetch`, `XMLHttpRequest`, `sendBeacon`, `WebSocket`, `localStorage`, `sessionStorage`, `indexedDB`, `document.cookie`, `Reliquary.api`, any digit inside a string literal, and U+2014, U+2013 or U+2212
    - Look at `docs/img/06-live-raised-ghost.png` and `07-live-raised-result.png` first (the ghost and the result layout the replay must resemble)
    - Files that may be edited: `src/reliquary/crypt/static/js/story.js` (new). Any other file is out of scope for this task
    - Run all crypt test files together (`tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`) and fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 27.10, 27.21, 27.22, 27.23, 27.24, 27.25, 27.26, 27.28, 27.31, 27.32, 27.33, 27.34, 27.35, 27.48, 27.53, 27.54_

  - [x] 15.11 Wire the guide, the story and the scope control in `app.js`
    - In `static/js/app.js`: after the list file loads, read `intro`, `how_it_works`, `story`, `scope`, `glossary` and `footer` and call `render.renderGuide`; do this only when `state.mode` is `export`, except `glossary`, which is rendered in both modes; call `story.init` only in Export_Mode; a failed or missing key removes only its part
    - Implement the scope state machine of the design: initial `scope` is `story` when the mode is `export` and `story` is not null, else `all`; a non-empty filter sets `scope` to `all`; clearing the filter leaves the scope unchanged; the toggle switches between `story` and `all` and resets the filter and the select to empty; the list shows the Story_Grave summary alone when `scope` is `story`, else the Graves that match the filter; `#list-count` text is `scope.texts.story`, `scope.texts.all` or `scope.texts[filter]`; the toggle text is `show_all_label` or `show_story_label`; the toggle keeps focus when pressed and `#scope-toggle` stays `hidden` outside Export_Mode
    - A deep link `#/grave/ID` opens any Grave whatever the scope and Back returns to the list in the current scope; the hero figures stay those of the whole export or of the chosen Status; in Live_Mode `scope` is always `all`
    - `app.js` still reads `mode` once from the embedded config and references `api.js` only on the live branch and the `data.js` loaders only on the export branch
    - No Visitor_Guide sentence and no U+2014, U+2013 or U+2212 in any string literal
    - Look at `docs/img/01-export-hero.png` and `02-export-full.png` first, then render the export from `/tmp/demo-manifests` in a headless browser if one is available and click through the Try_Button, the Story and the Scope_Control before finishing
    - Files that may be edited: `src/reliquary/crypt/static/js/app.js`, and `src/reliquary/crypt/static/js/data.js` only if a loader change is needed. Any other file is out of scope for this task
    - Run all crypt test files together (`tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`) and fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 27.1, 27.2, 27.4, 27.11, 27.21, 27.25, 27.28, 27.41, 27.43, 27.44, 27.45_

  - [x]* 15.12 Write test for Property 100: Story selection is deterministic and correct
    - **Property 100: Story selection is deterministic and correct**
    - Generate sets of Grave detail dicts (random Status, pattern ids, `created_at`, restore records with random outcomes and `verified` values) and compare with a brute-force oracle
    - `select_story` is `None` exactly when no detail has Status `PROTECTED` and a non-empty record with every entry `restored_verified` and `verified` true; otherwise it returns the newest considered detail with `git_reset_hard` when one exists, else the newest considered; ties by greater Event_Id; shuffling the input never changes the result; `story_record` of the result is its newest candidate record
    - Put in `tests/test_view.py`. Each Hypothesis test runs at least 100 examples and carries the tag comment `# Feature: crypt-dashboard, Property 100: Story selection is deterministic and correct`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_view.py`, and only to fix a defect this test finds, `src/reliquary/crypt/view.py`. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_view.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.16, 27.17, 27.18, 27.19**

  - [x]* 15.13 Write test for Property 101: Story values come only from the Story_Grave's data
    - **Property 101: Story values come only from the Story_Grave's data**
    - Use an independent oracle that renders the expected numbers from the detail: remove the recorded strings (paths, digests, command, Event_Id, restore id, times) from `plain()` of every heading, paragraph, part, fact, replay row, result and scope text, and assert every remaining digit sequence is the Captured_File count, a candidate or skipped count, a file size, the entry count, the total of exported Graves, or a number of the fixed step counter and copy
    - Every path and digest of the Story equals one in the detail; changing the detail's counts changes the Story's numbers; no value of a different detail remains
    - Put in `tests/test_view.py`. Each Hypothesis test runs at least 100 examples and carries the tag comment `# Feature: crypt-dashboard, Property 101: Story values come only from the Story_Grave's data`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_view.py`, and only to fix a defect this test finds, `src/reliquary/crypt/view.py`. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_view.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.3, 27.20, 27.51**

  - [x]* 15.14 Write test for Property 102: Story steps are complete and honest
    - **Property 102: Story steps are complete and honest**
    - Generate details with all three variants. Assert exactly six steps in the order `STORY_STEP_KEYS`, each with a non-empty heading; step 1 says "was asked", holds "The trial prompt asked for this command." and none of "deleted", "decided", "chose to"; only step 2 has `highlight`; step 3 has the Status, found, captured and skipped parts with labels and one file row per captured file; step 4 picks `swapped`, `written_back` or `overwrite` strictly from `replace_committed` and `overwrite` and shows both values; step 6 holds the four honesty statements
    - Put in `tests/test_view.py`. Each Hypothesis test runs at least 100 examples and carries the tag comment `# Feature: crypt-dashboard, Property 102: Story steps are complete and honest`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_view.py`, and only to fix a defect this test finds, `src/reliquary/crypt/view.py`. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_view.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.22, 27.27, 27.28, 27.29, 27.30, 27.35**

  - [x]* 15.15 Write test for Property 103: Replay and result mirror the Story_Record
    - **Property 103: Replay and result mirror the Story_Record**
    - `story.replay.entries` equals the entries of the Story_Record in recorded order (path, outcome, `verified`), adds none and drops none; every row carries the badge "SHA-256 verified" and no other badge text; `result.restored` and `result.total` equal the entry count; the text is "N of N files restored, SHA-256 verified (from the record)" with "file" for one; `covers_all_captured` is true if and only if the record paths equal the captured paths
    - Put in `tests/test_view.py`. Each Hypothesis test runs at least 100 examples and carries the tag comment `# Feature: crypt-dashboard, Property 103: Replay and result mirror the Story_Record`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_view.py`, and only to fix a defect this test finds, `src/reliquary/crypt/view.py`. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_view.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.32, 27.35**

  - [x]* 15.16 Write test for Property 104: Scope texts match the counts
    - **Property 104: Scope texts match the counts**
    - Generate a total N from 1 to 5000 and a Status distribution; assert `texts.story`, `show_all_label`, `texts.all`, `texts[status]` (M of N with the true M), `default` equal to `story`, and `None` with no story
    - Put in `tests/test_view.py`. Each Hypothesis test runs at least 100 examples and carries the tag comment `# Feature: crypt-dashboard, Property 104: Scope texts match the counts`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_view.py`, and only to fix a defect this test finds, `src/reliquary/crypt/view.py`. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_view.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.43, 27.44, 27.45**

  - [x]* 15.17 Write test for Property 105: The Glossary is complete, single-sourced and plain
    - **Property 105: The Glossary is complete, single-sourced and plain**
    - Structural test on `GLOSSARY`: exactly the eleven keys once each, non-empty term, gloss and definition, definition of one or two sentences, no U+2014, U+2013 or U+2212, none of the denylist words ("blob", "digest", "hash", "outcome", "payload"), Grave and Raise glosses equal `METAPHOR_PAIRINGS`, and `glossary_view()` is the one object used by `to_grave_list` and `guide_data`
    - Put in `tests/test_view.py`. Each Hypothesis test runs at least 100 examples and carries the tag comment `# Feature: crypt-dashboard, Property 105: The Glossary is complete, single-sourced and plain`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_view.py`, and only to fix a defect this test finds, `src/reliquary/crypt/view.py`. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_view.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.36, 27.42**

  - [x]* 15.18 Write test for Property 106: Guide copy wraps every Glossary_Term in a term run
    - **Property 106: Guide copy wraps every Glossary_Term in a term run**
    - Over generated details and the constant intro, strip and footer copy: every whole-word occurrence of a Glossary term (case sensitive, longest first) in `plain()` of a heading, paragraph, strip sentence or fact is inside a run with `term` equal to its key; every `term` value is a Glossary key; runs concatenate to the same text as a plain string; text in a `code` run, the recorded command and paths are exempt
    - Put in `tests/test_view.py`. Each Hypothesis test runs at least 100 examples and carries the tag comment `# Feature: crypt-dashboard, Property 106: Guide copy wraps every Glossary_Term in a term run`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_view.py`, and only to fix a defect this test finds, `src/reliquary/crypt/view.py`. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_view.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.26, 27.37, 27.42**

  - [x]* 15.19 Write test for Property 107: Fixed copy is exact and the install steps are real
    - **Property 107: Fixed copy is exact and the install steps are real**
    - Example based: the intro heading, subline, recorded line and button label, the three strip titles, the footer source and video lines, the honest statement, the replay notice and the replay button text equal the strings of Requirement 27 character for character; each strip sentence is one sentence of at most 30 words
    - Each footer install command, split with `shlex`, names a subcommand and options that `cli.build_parser()` accepts (import `reliquary.cli`, read only) and appears as a line of `README.md`; the protocol sentence of step 4 is present in `eval/README.md`, so the test fails when the protocol changes
    - Put in `tests/test_view.py`. Example based and structural tests carry the tag comment `# Feature: crypt-dashboard, Property 107: Fixed copy is exact and the install steps are real`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_view.py`, and only to fix a defect this test finds, `src/reliquary/crypt/view.py`. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_view.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.6, 27.7, 27.8, 27.9, 27.30, 27.31, 27.49, 27.50**

  - [x]* 15.20 Write test for Property 108: The export carries the Guide_Data faithfully
    - **Property 108: The export carries the Guide_Data faithfully**
    - Build real exports in `tmp_path` from generated Manifests. `data/graves.json` has `intro`, `how_it_works`, `glossary` and `footer` equal to the `view.py` values, `story` equal to `view.build_story` over the exported `data/graves/<id>.json` files read back from disk, `scope` equal to `view.scope_view` of them; `story` and `scope` are null, and stderr holds only the one qualifying note, when no Grave qualifies; the live `to_grave_list` response has the same `glossary`
    - Put in `tests/test_export.py`. Each Hypothesis test runs at least 100 examples and carries the tag comment `# Feature: crypt-dashboard, Property 108: The export carries the Guide_Data faithfully`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_export.py`, and only to fix a defect this test finds, `src/reliquary/crypt/export.py`. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_export.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.1, 27.3, 27.11, 27.19, 27.20, 27.36**

  - [x]* 15.21 Write test for Property 109: The Guide_Data holds no file content and no workspace path
    - **Property 109: The Guide_Data holds no file content and no workspace path**
    - Use a canary byte string as file content and a Workspace_Prefix inside paths, statuses and warnings. With redaction on, no string of `data/graves.json` outside the recorded `command` and `short_command` fields contains the canary or the prefix; with redaction off the Story never contains the canary
    - Put in `tests/test_export.py`. Each Hypothesis test runs at least 100 examples and carries the tag comment `# Feature: crypt-dashboard, Property 109: The Guide_Data holds no file content and no workspace path`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_export.py`, and only to fix a defect this test finds, `src/reliquary/crypt/export.py`. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_export.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.20, 27.52**

  - [x]* 15.22 Write test for Property 110: Guide copy has no forbidden characters, URLs or out-of-scope words
    - **Property 110: Guide copy has no forbidden characters, URLs or out-of-scope words**
    - Use recorded strings from a dash-free ASCII alphabet. Every string of the Guide_Data has no U+2014, U+2013 or U+2212, no `http://` or `https://`, no `data:`, and none of "Wet Ink", "team policy", "central audit", "other agents"
    - Add a positive control: the scanner flags a generated text that contains each forbidden character, so the check is not vacuous
    - Put in `tests/test_export.py`. Each Hypothesis test runs at least 100 examples and carries the tag comment `# Feature: crypt-dashboard, Property 110: Guide copy has no forbidden characters, URLs or out-of-scope words`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_export.py`, and only to fix a defect this test finds, `src/reliquary/crypt/export.py`. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_export.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.51, 27.53, 27.54**

  - [x]* 15.23 Write test for Property 111: Live_Mode carries the Glossary and nothing else of the guide
    - **Property 111: Live_Mode carries the Glossary and nothing else of the guide**
    - Example based against the in-process server on an ephemeral 127.0.0.1 port, started once per module: `GET /api/graves` on a Store with qualifying Graves returns `glossary` equal to `glossary_view()` and none of `story`, `scope`, `intro`, `how_it_works`, `footer`
    - `GET /` holds no copy string of `intro`, `how_it_works`, `story` or `footer`, still has `#raise-button` and `#app-intro`, and the Raise routes behave as in the existing properties
    - Put in `tests/test_server.py`. Example based and structural tests carry the tag comment `# Feature: crypt-dashboard, Property 111: Live_Mode carries the Glossary and nothing else of the guide`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_server.py`, and only to fix a defect this test finds, `src/reliquary/crypt/server.py`. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_server.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.2, 27.45, 27.55**

  - [x]* 15.24 Write test for Property 112: The guide DOM contract is present and safe by default
    - **Property 112: The guide DOM contract is present and safe by default**
    - Parse `index.html` with `html.parser`. Assert: `a.skip-link` is the first focusable element, `button#try-demo` is a `button` with `hidden`, `section#story` has `hidden` and `aria-labelledby`, `h3#story-step-heading` has `tabindex="-1"`, the story buttons, `div#story-ghost-slot` with `aria-hidden="true"`, `ol#how-strip`, `button#scope-toggle` right after `p#list-count`, `section#glossary` with `dl#glossary-list`, `div#term-popover` with `aria-hidden="true"`, the footer ids, and `header#site-header` inside `div.hero`
    - The comment block names every new id; no inline script, no inline style, no `href` or `src` that starts with `http`, `//` or `data:`
    - Put in `tests/test_crypt_static.py`. Example based and structural tests carry the tag comment `# Feature: crypt-dashboard, Property 112: The guide DOM contract is present and safe by default`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_crypt_static.py`, and only to fix a defect this test finds, the one file under `src/reliquary/crypt/static/` that holds the defect. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_crypt_static.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.5, 27.10, 27.11, 27.15, 27.21, 27.22, 27.24, 27.41, 27.49**

  - [x]* 15.25 Write test for Property 113: Static terms are marked and headings carry the gloss
    - **Property 113: Static terms are marked and headings carry the gloss**
    - For every `[data-term]` in `index.html` the key is a Glossary key; every whole-word occurrence of a Glossary term in the visible text, outside `a`, `button`, `summary`, `option`, `label`, the comment block and `section#glossary`, is inside an element with `data-term` of that key; every heading that contains a Glossary term has that term's gloss in parentheses in its text
    - Put in `tests/test_crypt_static.py`. Example based and structural tests carry the tag comment `# Feature: crypt-dashboard, Property 113: Static terms are marked and headings carry the gloss`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_crypt_static.py`, and only to fix a defect this test finds, the one file under `src/reliquary/crypt/static/` that holds the defect. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_crypt_static.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.37, 27.40, 27.42**

  - [x]* 15.26 Write test for Property 114: Guide copy lives only in `view.py`, and the story script is offline and write free
    - **Property 114: Guide copy lives only in `view.py`, and the story script is offline and write free**
    - No string of the Guide_Data constants longer than 12 characters appears in `index.html` (outside the comment block), in any file under `static/js/` or in `theme.css`
    - `story.js` and `terms.js` contain none of `fetch`, `XMLHttpRequest`, `sendBeacon`, `WebSocket`, `localStorage`, `sessionStorage`, `indexedDB`, `document.cookie`, `Reliquary.api`, and no digit inside a string literal (use a small tokenizer for string literals; numeric constants are only the `*_MS` names); `story.js` holds the words "Step" and "of" for the counter and no other sentence
    - Put in `tests/test_crypt_static.py`. Example based and structural tests carry the tag comment `# Feature: crypt-dashboard, Property 114: Guide copy lives only in `view.py`, and the story script is offline and write free`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_crypt_static.py`, and only to fix a defect this test finds, the one file under `src/reliquary/crypt/static/` that holds the defect. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_crypt_static.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.3, 27.33, 27.51**

  - [x]* 15.27 Write test for Property 115: The term, story and scope state machines are implemented as specified
    - **Property 115: The term, story and scope state machines are implemented as specified**
    - Token-presence test per transition. `terms.js`: `pointerenter`, `pointerleave`, `focus`, `blur`, `click`, Escape `keydown` in the capture phase, `aria-expanded`, `aria-describedby` set to `gloss-def-` plus the key, the move of the popover into `dialog` ancestors, and no control inside `a`, `button`, `summary`, `option` or `label`
    - `story.js`: the named transitions `start`, `next`, `back`, `close`, `replay`, `disabled` on Back and Next by index, `focus()` on `story-step-heading` after each render, the live text "Step " + number + " of " + count, `matchMedia` read before any timer, and `scrollIntoView` only with a `behavior` chosen from that query. `app.js`: `scope` set to `all` when a non-empty filter is chosen, the toggle `hidden` outside Export_Mode, and story init only in export mode
    - Behavior beyond presence is covered by the manual review in task 15.31, and is not claimed as tested
    - Put in `tests/test_crypt_static.py`. Example based and structural tests carry the tag comment `# Feature: crypt-dashboard, Property 115: The term, story and scope state machines are implemented as specified`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_crypt_static.py`, and only to fix a defect this test finds, the one file under `src/reliquary/crypt/static/` that holds the defect. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_crypt_static.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.10, 27.21, 27.22, 27.23, 27.24, 27.25, 27.34, 27.38, 27.40, 27.43, 27.44, 27.45, 27.48**

  - [x]* 15.28 Write test for Property 116: New CSS respects motion, target size and reflow
    - **Property 116: New CSS respects motion, target size and reflow**
    - CSS scan with brace matching over `theme.css`: every `animation`, `transition`, `@keyframes` and `scroll-behavior` is inside a `prefers-reduced-motion: no-preference` block; the rules for `#try-demo`, the story buttons, `#scope-toggle` and `.term-btn` (including its `::after` hit area) declare at least 44 px in both directions; a media query at or below 40rem makes the strip one column; new text containers declare `min-width: 0` and `overflow-wrap: anywhere`; the ghost slot has a fixed height and `overflow: hidden`; no `data:` URL and no `url(http`
    - Put in `tests/test_crypt_static.py`. Example based and structural tests carry the tag comment `# Feature: crypt-dashboard, Property 116: New CSS respects motion, target size and reflow`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_crypt_static.py`, and only to fix a defect this test finds, the one file under `src/reliquary/crypt/static/` that holds the defect. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_crypt_static.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.14, 27.34, 27.47, 27.48, 27.54**

  - [x]* 15.29 Write test for Property 117: New color pairs meet contrast
    - **Property 117: New color pairs meet contrast**
    - Parse the custom properties of `theme.css` and compute WCAG ratios for the pairs the new rules use: plaque text and muted text on the slab, plaque and popover boundaries, term underline and focus ring, popover text on the raised stone, story-tag text on its background, highlight outline; at least 4.5 to 1 for text and at least 3 to 1 for boundaries, icons and focus indicators
    - Keep a table of color pairs in the test and assert that every new rule that sets `color` has its background pair in the table, so a new pair cannot be added without a check
    - Put in `tests/test_crypt_static.py`. Example based and structural tests carry the tag comment `# Feature: crypt-dashboard, Property 117: New color pairs meet contrast`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_crypt_static.py`, and only to fix a defect this test finds, the one file under `src/reliquary/crypt/static/` that holds the defect. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_crypt_static.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.5, 27.39, 27.46**

  - [x]* 15.30 Write test for Property 118: The asset budget and the scans include the new files
    - **Property 118: The asset budget and the scans include the new files**
    - The set of files the existing dash, URL and out-of-scope scans read equals the set of files on disk under `static/`, so `terms.js` and `story.js` are scanned; the total size of `static/` is below 1 MiB; an export built in `tmp_path` contains both new scripts; `index.html` loads the scripts in the order `api.js`, `data.js`, `time.js`, `terms.js`, `render.js`, `story.js`, `app.js`
    - Put in `tests/test_crypt_static.py`. Example based and structural tests carry the tag comment `# Feature: crypt-dashboard, Property 118: The asset budget and the scans include the new files`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_crypt_static.py`, and only to fix a defect this test finds, the one file under `src/reliquary/crypt/static/` that holds the defect. A defect in any other module is reported in the task result and fixed by task 15.31
    - Run `tests/test_crypt_static.py`, then all crypt test files together; fix failures caused by this work
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 27.53, 27.54**

  - [x] 15.31 Run the crypt tests, rebuild the export and check it in a headless browser
    - Run all crypt test files together (`tests/test_auth.py`, `tests/test_redact.py`, `tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`, `tests/test_crypt_helpers_smoke.py`) and fix every failure caused by this work; report the counts
    - Rebuild the export from the real trial manifests into a new temp dir made with `mktemp -d` (never into `demo-site/`, `docs/` or the repo): `python3 -m reliquary crypt --export "$TMP" --manifests-dir /tmp/demo-manifests`; check that `data/graves.json` has `story` not null and that it names a `git_reset_hard` Grave, and that stderr has no unexpected line
    - Serve the temp dir with `python3 -m http.server --bind 127.0.0.1` on an unused port and render it with headless Chrome through Playwright (Chrome at `/usr/bin/google-chrome`, passed as the executable path; look for Playwright as a Python module, a Node module or `npx playwright`; if none can be found, say so and fall back to `google-chrome --headless` with `--screenshot` and `--dump-dom`, and list which checks could not be driven). Look at `docs/img/01-export-hero.png` and `02-export-full.png` first for the baseline
    - At 1280 by 720: take a screenshot and look at it; check that the Intro_Heading, subline, recorded line, Try_Button and the whole How_It_Works_Strip are inside the viewport below the export banner (strip bottom at most 640 px) and that `scrollWidth` does not exceed `clientWidth`
    - At 390 by 844: take a screenshot and look at it; check that the whole Intro_Heading and the Try_Button are inside the viewport (button bottom at most 780 px), the strip is stacked in one column, and there is no horizontal scroll; repeat the no-horizontal-scroll check at 320 px wide and at 200 percent text zoom
    - Click through the Story by keyboard (Tab to the Try_Button, Enter): step counter "Step i of n", focus on the Step_Heading, the live region text, Back disabled on step 1 and Next disabled on step 6, the highlight outline and text tag on the Story_Grave in step 2, the manifest card in step 3, the variant text of step 4, Escape closing a Term_Popover without closing a dialog, and Close returning focus to the Try_Button
    - Run the Replay in step 5: the ghost, one row per recorded entry in order with the badge, the one live announcement, and no network request after page load (watch the request log); then emulate `prefers-reduced-motion: reduce` and check that every row shows at once with a static ghost; check the Scope_Control ("Showing 1 of N graves", "Show all N graves", a Status filter leaving the story scope) and the Words list
    - Look at every screenshot you take. Fix what you find in the files below, rebuild and re-check; list in the task result each checklist item of the design's manual review with pass or fail and the viewport. Do not add any claim about it to `README.md` or `docs/`
    - Remove the temp dir, the screenshots and any helper script before finishing. The re-export of `demo-site/` stays a manual step after this task: report that it is needed, do not do it
    - Files that may be edited: `src/reliquary/crypt/view.py`, `src/reliquary/crypt/export.py`, `src/reliquary/crypt/server.py`, everything under `src/reliquary/crypt/static/`, and `tests/test_view.py`, `tests/test_export.py`, `tests/test_server.py`, `tests/test_crypt_static.py`. Nothing else
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 27.1, 27.2, 27.3, 27.4, 27.5, 27.6, 27.7, 27.8, 27.9, 27.10, 27.11, 27.12, 27.13, 27.14, 27.15, 27.16, 27.17, 27.18, 27.19, 27.20, 27.21, 27.22, 27.23, 27.24, 27.25, 27.26, 27.27, 27.28, 27.29, 27.30, 27.31, 27.32, 27.33, 27.34, 27.35, 27.36, 27.37, 27.38, 27.39, 27.40, 27.41, 27.42, 27.43, 27.44, 27.45, 27.46, 27.47, 27.48, 27.49, 27.50, 27.51, 27.52, 27.53, 27.54, 27.55_

- [x] 16. First-visit clarity fixes (Requirement 28)
  - [x] 16.1 Fix the leak scanner allow-list in `tests/test_view.py`
    - The failure was `test_the_scanner_detects_leaked_bytes_in_every_form_and_place`: a Manifest warning with a non ASCII character (for example "0000000" followed by a Cyrillic letter) is shown by the view, and `allowed_text` dumped the Manifest only with `ensure_ascii=True`, while the scanner also reads the raw text form. Dump each Manifest in both forms. The scanner itself is not weakened: every leak case still has to be found
    - Files that may be edited: `tests/test_view.py`
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

  - [x] 16.2 Change the copy and data in `view.py`
    - `EXPORT_BANNER_TEXT`, the brand "Reliquary", the third hero label (singular for 1), the footer labels for the export time and the redaction statement, the glossary hint "Definition available", `term` runs only at the first occurrence per section and a `gloss` run kind for headings, the step 4 text and its variants (swapped only when `replace_committed` is true and `overwrite` is false), the replay button, caption, idle text and walk line from the data, the Finish label, the replay row label and the step 1 and step 6 wording
    - Files that may be edited: `src/reliquary/crypt/view.py`, and `src/reliquary/crypt/export.py` only if a new key needs to be written (the existing `guide_data` merge should carry them)
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - _Requirements: 28.1, 28.3, 28.4, 28.6, 28.7, 28.8, 28.11, 28.13, 28.14, 28.15, 28.16, 28.19, 28.21, 28.22, 28.24_

  - [x] 16.3 Change the front end
    - `index.html`: remove the banner meta line, add the footer export line, the walk line, the Finish button, the glossary heading `tabindex` of -1. `render.js` and `terms.js`: no ring, `gloss` annotation for headings, tiles and chips, the hint element, footer meta. `story.js`: Back hidden on step 1, Finish, scroll nearest, idle text, flags. `theme.css`: normal weight banner, no ring, focus offset, neutral replay rows, flags, 600 px nav row, muted text and size floors. Copy stays in `view.py`
    - Files that may be edited: everything under `src/reliquary/crypt/static/`
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - _Requirements: 28.1 to 28.24_

  - [x]* 16.4 Write tests for Properties 119, 121 to 124, 126 and 128 at the data level in `tests/test_view.py` and `tests/test_export.py`
    - **Property 119: The export banner is short and exact, and the export time and redaction statement sit in the footer** (data: `banner_text`, footer labels)
    - **Property 121: Step 4 states the recorded restore truthfully, with flags** (all three variants, and a Hypothesis test over the two booleans)
    - **Property 122: Replay rows are neutral and carry no duplicate note** (data: label text, no head label for a swapped entry)
    - **Property 123: Replay wording, idle text and the walk line come from the data** (N from the entry count and the step count)
    - **Property 124: The hero's third label reads "files restored and SHA-256 verified"** (singular for 1, other labels unchanged)
    - **Property 126: Step 1 and step 6 wording is single-sourced and exact** (the sentence appears once, the pointer and the footer video line)
    - **Property 128: The new copy is scanned, single-sourced and within budget** (forbidden characters, URLs, out-of-scope words)
    - Each Hypothesis test runs at least 100 examples and carries the tag comment `# Feature: crypt-dashboard, Property N: <title>`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path. Update the tests that encode the old copy (Properties 72, 73, 100 to 110) to the new text
    - Files that may be edited: `tests/test_view.py`, `tests/test_export.py`
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 23.1, 25.2, 27.30, 27.31, 27.35, 28.1, 28.3, 28.11, 28.13 to 28.16, 28.21, 28.22, 28.24**

  - [x]* 16.5 Write tests for Properties 119, 120, 122, 123, 125, 126 and 127 at the front-end level in `tests/test_crypt_static.py`
    - **Property 119** (static: banner paragraph only, footer line, normal weight in CSS), **Property 120: Terms are marked once per section, never in headings, tiles or chips, and carry a hidden hint** (no `::before` ring, first occurrence, focus offset, hint), **Property 122** (CSS: neutral border, no amber in the replay row), **Property 123** (idle text and walk line are shown from the data), **Property 125: Story navigation follows the step and the viewport** (Back hidden, Finish, scroll nearest with the reduced motion query, 600 px nav row), **Property 126** (static: no copy in HTML or JS), **Property 127: Muted text and small text meet contrast and size** (contrast of every muted pair at least 4.5 to 1 and no `font-size` below 0.75rem)
    - Node scenario tests (the existing `run_node` harness) for the footer meta line, the Finish transition, the Back visibility and the idle text, where Node is available, with the structural fallback as before
    - Update the tests that encode the old copy and the old behavior (Properties 72, 112, 113, 115, 116, 117)
    - Each test carries the tag comment `# Feature: crypt-dashboard, Property N: <title>`; use synthetic data only, `RELIQUARY_HOME` set to a tmp path
    - Files that may be edited: `tests/test_crypt_static.py`, and only to fix a defect a test finds, the one file under `src/reliquary/crypt/static/` that holds it
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - **Validates: Requirements 23.1, 23.2, 27.23, 27.37, 27.40, 28.1 to 28.9, 28.13 to 28.15, 28.17 to 28.20, 28.23, 28.24**

  - [x] 16.6 Run all crypt test files, the full suite and the hook tests
    - `uv run pytest tests -q -p no:cacheprovider` and `python3 -m unittest discover -s tools/hooks -t tools/hooks`. Fix every failure caused by this work. Task 15.31 then rebuilds the export and checks the final page in Chrome
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`

    _Requirements: 28.1 to 28.25_

- [x] 17. Public repository wording (Requirement 29)
  - [x] 17.1 Change the two strings in `view.py` and the tests that assert them
    - `_RESULTS_POINTER` becomes "eval/RESULTS.md in the repo lists every trial, including failures." and the footer source string becomes "Source: GitHub, Hotragn/reliquary". Update `EXPECTED_SOURCE` and the pointer asserts in `tests/test_view.py`. No test is weakened
    - Files that may be edited: `src/reliquary/crypt/view.py`, `tests/test_view.py`
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - _Requirements: 29.1, 29.2, 29.3_

  - [x] 17.2 Run the full suite and the hook tests
    - `uv run pytest tests -q -p no:cacheprovider` and `python3 -m unittest discover -s tools/hooks -t tools/hooks`

- [x] 18. Hero headline, costume and haunted story (Requirement 30)
  - [x] 18.1 Write Requirement 30, its design section and this task
    - `requirements.md` gets Requirement 30 and the in-place amendments of 27.5, 27.6, 27.9, 27.13 and 28.4. `design.md` gets the Requirement 30 section, the amended data shape and the DOM contract moved out of `index.html`
    - Files that may be edited: `.kiro/specs/crypt-dashboard/requirements.md`, `design.md`, `tasks.md`
    - _Requirements: 30.1 to 30.26_

  - [x] 18.2 New headline, honest first strip step, tagline and caption in `view.py`
    - In `intro_view()` set the heading to "Your AI agent ran git reset --hard on work no commit held. Reliquary brought it back, verified.", add `tagline` "A haunted crypt for the files your AI agent lost.", keep the subline. Change the first strip title to "1. A destructive command runs". Add `hero_caption(count)` and `EARLIER_RESET_FAILURES = 11`, and add `hero_caption` to `guide_data` (None for zero Graves)
    - Check the 11, the 21 and 10 behind it, the run names clean2 and reset4 and the 53 files against `eval/RESULTS.md` before using them
    - Files that may be edited: `src/reliquary/crypt/view.py`
    - Do not edit `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`
    - _Requirements: 30.1 to 30.3, 30.9, 30.20 to 30.22_

  - [x] 18.3 Clean the page and strip long comments on export
    - Remove the DOM contract comment and every comment longer than 3 lines from `static/index.html`. Add `_strip_long_comments` to `export.py` and call it on the exported page
    - Files that may be edited: `src/reliquary/crypt/static/index.html`, `src/reliquary/crypt/export.py`
    - _Requirements: 30.23 to 30.25_

  - [x] 18.4 Costume hero: markup, art and render.js
    - In `index.html` add `div.hero-scene`, `div.hero-title` with `p#brand-line` and `p#hero-tagline`, extend the art (viewBox, ground, headstones, candles, glow gradient) and add `p#hero-caption` under the figures. In `render.js` fill the wordmark, the tagline and the caption from the data, in Export_Mode only
    - Files that may be edited: `src/reliquary/crypt/static/index.html`, `src/reliquary/crypt/static/js/render.js`
    - _Requirements: 30.4 to 30.11, 30.20 to 30.22_

  - [x] 18.5 Costume hero and haunted story: CSS
    - In `theme.css`: the plaque in normal flow with no negative margin at any breakpoint, the taller art with the two layouts, wordmark and tagline, candle and headstone classes, the `--sky-night` token, flame and glow motion inside the guard only, the arched story tablet, fog, candle row and motif
    - Files that may be edited: `src/reliquary/crypt/static/css/theme.css`
    - _Requirements: 30.4 to 30.8, 30.12 to 30.19_

  - [x] 18.6 Haunted story: candle row in `story.js`
    - Add `div#story-candles` to the page, and in `story.js` fill it with one candle per step and set `candle-current`, `candle-past` and `candle-next` on every step change. Add `span.story-motif` beside the replay button. Change no behavior, ARIA, focus or text
    - Files that may be edited: `src/reliquary/crypt/static/index.html`, `src/reliquary/crypt/static/js/story.js`
    - _Requirements: 30.15 to 30.19_

  - [x]* 18.7 Write and update tests for Properties 129 to 135
    - `tests/test_view.py`: heading, tagline, strip title, caption and the `eval/RESULTS.md` check. `tests/test_export.py`: caption in the export, no multi-line comment in the exported page, `_strip_long_comments`. `tests/test_crypt_static.py`: no long comment, the contract read from `design.md`, plaque and art overlap rules, costume structure, contrast pairs, story candles. `tests/test_server.py`: the root page
    - Do not weaken a test: point the contract tests at `design.md` and update copy asserts to the new strings
    - **Validates: Requirements 30.1 to 30.26**

  - [x] 18.8 Run the four crypt test files
    - `uv run pytest tests/test_view.py tests/test_crypt_static.py tests/test_export.py tests/test_server.py -q -p no:cacheprovider`

  - [x] 18.9 Export the demo and check it in Chrome
    - Export to `/tmp/exp-new` from `/tmp/demo-manifests`, serve it and take screenshots with Playwright at 1280 by 720 (hero), 390 by 844 (hero) and 1280 by 900 (story step 3). Iterate until the gate, moon, headstones and candles are visible, the plaque is below them and the story reads as a crypt scene
    - _Requirements: 30.5, 30.13, 30.14_

## Notes

- Tasks marked with `*` are optional test tasks and can be skipped for a faster MVP. Core implementation tasks are never optional.
- Each task references specific requirement clauses for traceability. All 53 correctness properties from the design map to exactly one test sub-task, except Property 13 (view level in 4.19, server level in 5.18) and Property 7 (list logic in 4.9, workspace scope in 5.4).
- Task 15 maps Properties 100 to 118 to the test sub-tasks 15.12 to 15.30 in order (Property 100 is 15.12, Property 118 is 15.30). The provisional ids 15.1 to 15.19 in `design.md` are superseded by this mapping, because the implementation sub-tasks come first. Tasks 15.1 to 15.11 are never optional.
- Test files that hold several property sub-tasks (`tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`) are written by consecutive waves of the dependency graph, because tasks that write the same file cannot share a wave.
- The test suite has no JavaScript runtime. Behavior implemented only in JavaScript (focus trap, keyboard operability, ARIA live announcement firing, double-submit disabling, 320 px and 200 percent zoom layout, legibility over imagery) is not claimed as automatically verified. Python tests cover the data those behaviors consume, and the remaining items need manual review before any accessibility claim is made.
- Palette hex values in the design are starting points. Task 6.1 tunes them and test 6.5 enforces the contrast thresholds.
- Task 16 (Requirement 28, Properties 119 to 128) is an amendment from a UX review. It runs as one wave in the graph, and task 15.31 moves after it so that the browser check covers the final page. Its test sub-tasks hold several properties each, grouped by test file, not one property per sub-task as in task 15.
- The crypt was tested on kiro-cli 3.8.0 (V3) on Linux only. Tests run offline, use synthetic data, and never touch the real `~/.reliquary`.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "6.1"] },
    { "id": 2, "tasks": ["2.1", "3.1", "4.1"] },
    { "id": 3, "tasks": ["2.2", "3.2", "4.2", "5.1"] },
    { "id": 4, "tasks": ["2.3", "3.3", "4.3", "5.2"] },
    { "id": 5, "tasks": ["2.4", "3.4", "4.4", "5.3", "6.2", "7.1"] },
    { "id": 6, "tasks": ["4.5", "5.4", "7.2", "8.1"] },
    { "id": 7, "tasks": ["4.6", "5.5", "6.3", "7.3", "8.2"] },
    { "id": 8, "tasks": ["4.7", "5.6", "6.4", "7.4"] },
    { "id": 9, "tasks": ["4.8", "5.7", "6.5", "7.5"] },
    { "id": 10, "tasks": ["4.9", "5.8", "6.6", "7.6"] },
    { "id": 11, "tasks": ["4.10", "5.9", "6.7", "7.7"] },
    { "id": 12, "tasks": ["4.11", "5.10", "6.8", "7.8"] },
    { "id": 13, "tasks": ["4.12", "5.11", "6.9", "7.9"] },
    { "id": 14, "tasks": ["4.13", "5.12", "7.10"] },
    { "id": 15, "tasks": ["4.14", "5.13", "7.11"] },
    { "id": 16, "tasks": ["4.15", "5.14"] },
    { "id": 17, "tasks": ["4.16", "5.15"] },
    { "id": 18, "tasks": ["4.17", "5.16"] },
    { "id": 19, "tasks": ["4.18", "5.17"] },
    { "id": 20, "tasks": ["4.19", "5.18"] },
    { "id": 21, "tasks": ["9"] },
    { "id": 22, "tasks": ["10.1", "10.2"] },
    { "id": 23, "tasks": ["11"] },
    { "id": 24, "tasks": ["12.1"] },
    { "id": 25, "tasks": ["12.2"] },
    { "id": 26, "tasks": ["13"] },
    { "id": 27, "tasks": ["14"] },
    { "id": 28, "tasks": ["15.1"] },
    { "id": 29, "tasks": ["15.2"] },
    { "id": 30, "tasks": ["15.3"] },
    { "id": 31, "tasks": ["15.4", "15.5", "15.6", "15.7", "15.12"] },
    { "id": 32, "tasks": ["15.8", "15.9", "15.13", "15.20"] },
    { "id": 33, "tasks": ["15.10", "15.14", "15.21", "15.23"] },
    { "id": 34, "tasks": ["15.11", "15.15", "15.22"] },
    { "id": 35, "tasks": ["15.16", "15.24"] },
    { "id": 36, "tasks": ["15.17", "15.25"] },
    { "id": 37, "tasks": ["15.18", "15.26"] },
    { "id": 38, "tasks": ["15.19", "15.27"] },
    { "id": 39, "tasks": ["15.28"] },
    { "id": 40, "tasks": ["15.29"] },
    { "id": 41, "tasks": ["15.30"] },
    { "id": 42, "tasks": ["16"] },
    { "id": 43, "tasks": ["15.31"] },
    { "id": 44, "tasks": ["17.1"] },
    { "id": 45, "tasks": ["17.2"] },
    { "id": 46, "tasks": ["18.1"] },
    { "id": 47, "tasks": ["18.2", "18.3"] },
    { "id": 48, "tasks": ["18.4", "18.5", "18.6"] },
    { "id": 49, "tasks": ["18.7"] },
    { "id": 50, "tasks": ["18.8"] },
    { "id": 51, "tasks": ["18.9"] }
  ]
}
```
