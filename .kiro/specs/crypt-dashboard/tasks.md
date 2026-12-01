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

## Notes

- Tasks marked with `*` are optional test tasks and can be skipped for a faster MVP. Core implementation tasks are never optional.
- Each task references specific requirement clauses for traceability. All 53 correctness properties from the design map to exactly one test sub-task, except Property 13 (view level in 4.19, server level in 5.18) and Property 7 (list logic in 4.9, workspace scope in 5.4).
- Test files that hold several property sub-tasks (`tests/test_view.py`, `tests/test_server.py`, `tests/test_export.py`, `tests/test_crypt_static.py`) are written by consecutive waves of the dependency graph, because tasks that write the same file cannot share a wave.
- The test suite has no JavaScript runtime. Behavior implemented only in JavaScript (focus trap, keyboard operability, ARIA live announcement firing, double-submit disabling, 320 px and 200 percent zoom layout, legibility over imagery) is not claimed as automatically verified. Python tests cover the data those behaviors consume, and the remaining items need manual review before any accessibility claim is made.
- Palette hex values in the design are starting points. Task 6.1 tunes them and test 6.5 enforces the contrast thresholds.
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
    { "id": 27, "tasks": ["14"] }
  ]
}
```
