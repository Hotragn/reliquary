# Requirements Document

## Introduction

The crypt is a local web dashboard over the Manifests and the Restore_Engine defined in the reliquary-core spec (`.kiro/specs/reliquary-core/`). Each destructive shell command that the Hook recorded appears as a Grave. A reviewer opening the crypt can see, without reading any file contents, which command ran, which Pattern_Ids matched, how many files were found, captured and skipped (with reasons), the Status of the Grave, which files can be recovered, and what a Raise (a restore without overwrite) would do. After a Raise, the crypt shows per-file results with SHA-256 verified badges.

The crypt has two modes that share one user interface:

- **Live mode**: `reliquary crypt` serves the dashboard from a standard library HTTP server bound to 127.0.0.1. Browsing is read-only. Raise is available and calls the same `restore.py` functions that the MCP_Server and the CLI call.
- **Export mode**: `reliquary crypt --export DIR` writes a read-only static site to a folder so the same interface can be hosted without a backend. Raise is disabled in the export, with a note. Absolute workspace paths are redacted by default.

The hosted Export_Site is the first thing a contest judge sees, so Export_Mode also carries the Visitor_Guide (Requirement 27): a plain-language introduction, a guided Story that replays one real recorded trial from the exported data, plain-language help for every special term, and a footer. The plain-language help (Glossary, Term_Controls and the Words_List) is shown in both modes. The introduction, the Story and the footer are shown in Export_Mode only, because their wording describes recorded Kiro trials and would be false for a developer's own Store.

This spec covers the `crypt` package (`src/reliquary/crypt/server.py`, `src/reliquary/crypt/static/`), the export builder, and the `crypt` subcommand of `cli.py`. Restore logic is not part of this spec and remains only in `restore.py`. Overwrite stays a CLI and MCP_Server flag and is not offered in the crypt.

Constraints inherited from the workspace rules: Python 3.11+ standard library only, no CDN, no build step, no file contents displayed anywhere, no deletion of Store blobs or Manifests, truthful Status, and no em dashes or en dashes in any prose, including UI text. The crypt was tested on kiro-cli 3.8.0 (V3) on Linux only. Tests for this spec use synthetic data, set `RELIQUARY_HOME` to a temporary path, run offline, and live in `tests/test_crypt_server.py` and sibling modules that mirror the source modules.

## Glossary

- **Crypt**: The local web dashboard described by this spec, in Live mode or Export mode.
- **Crypt_Server**: The standard library `http.server` based process in `src/reliquary/crypt/server.py` that serves the Crypt_UI and the Crypt_API in Live mode.
- **Crypt_UI**: The static HTML, CSS and JavaScript in `src/reliquary/crypt/static/` that renders Graves. The same Crypt_UI is used in Live mode and Export mode.
- **Crypt_API**: The JSON endpoints that the Crypt_Server exposes to the Crypt_UI in Live mode.
- **Export_Builder**: The code that writes the Export_Site for `reliquary crypt --export DIR`.
- **Export_Site**: The folder of static files written by the Export_Builder, containing the Crypt_UI assets and the exported Grave data as JSON.
- **Export_Dir**: The directory given as the argument of `--export`.
- **Export_Marker**: A small file written by the Export_Builder into the Export_Dir that identifies the directory as an Export_Site.
- **Live_Mode**: The mode in which the Crypt_Server is running and the Crypt_API is available.
- **Export_Mode**: The mode in which the Crypt_UI reads exported JSON from the Export_Site and no Crypt_API exists.
- **Grave**: The Crypt_UI representation of one Manifest, that is, one destructive command Event.
- **Manifest**: The per-Event JSON record defined by `manifest.py` in reliquary-core.
- **Event_Id**: The unique identifier of an Event and its Manifest.
- **Status**: One of `PROTECTED`, `PARTIAL`, `NOT_PROTECTED`, `NOTHING_AT_RISK`, as defined in reliquary-core.
- **Status_Reason**: A coded explanation attached to a Manifest Status.
- **Reason_Code**: A member of the closed set that explains why a file was skipped, as defined in reliquary-core.
- **Outcome** and **Outcome_Reason**: The closed-set restore result values defined in reliquary-core.
- **Restore_Engine**: The functions `preview` and `restore` in `restore.py`.
- **Raise**: The Crypt_UI action that restores selected Captured_Files of a Grave to their original locations without overwriting, by calling `restore.restore` with the Overwrite_Flag false.
- **Raise_Preview**: The Crypt_UI view built from `restore.preview` with the Overwrite_Flag false, shown before a Raise is confirmed.
- **Recoverability**: The per-file state shown in the Crypt_UI, derived from a Restore_Engine preview Outcome and Outcome_Reason in Live mode, and from Manifest data and Blob presence at export time in Export mode.
- **Verified_Badge**: The Crypt_UI element that shows the `verified` value of a Restore_Entry as verified, not verified, or not yet restored.
- **Session_Token**: A random secret generated once per Crypt_Server run and embedded in the page that the Crypt_Server serves. The Session_Token authorizes Raise requests.
- **Allowed_Host**: A `Host` header value equal to `127.0.0.1:<port>` or `localhost:<port>`, where `<port>` is the port the Crypt_Server is listening on.
- **Allowed_Origin**: An `Origin` header value equal to `http://127.0.0.1:<port>` or `http://localhost:<port>`.
- **Workspace_Prefix**: The absolute Workspace path recorded in a Manifest.
- **Workspace_Placeholder**: The literal text `<workspace>/` that replaces a Workspace_Prefix during Redaction.
- **Redaction**: The replacement of every Workspace_Prefix with the Workspace_Placeholder in exported data and in the text the Crypt_UI renders from that data.
- **Store**: The directory at `RELIQUARY_HOME` or `~/.reliquary/` that holds Blobs and Manifests.
- **Blob**: A content-addressed file in the Store holding captured file bytes.
- **Theme**: The visual design of the Crypt_UI: gothic crypt, candlelight, engraved stone.
- **Visitor_Guide**: The parts of the Crypt_UI that explain the product to a first-time visitor: Intro_Plaque, How_It_Works_Strip, Try_Button, Story, Scope_Control, Glossary, Words_List and Guide_Footer.
- **Guide_Data**: The keys that `view.py` defines and the Export_Builder writes into `data/graves.json` for the Visitor_Guide: `intro`, `how_it_works`, `story`, `glossary`, `scope` and `footer`.
- **Intro_Plaque**: The solid stone plaque over the gate illustration that holds the brand line, the Intro_Heading, the Intro_Subline, the Recorded_On_Line, the Try_Button, the How_It_Works_Strip and the hero figures.
- **Intro_Heading**: The `h1` of the page in Export_Mode, whose text is the sentence fixed by Requirement 27.
- **Intro_Subline**: The one-line text under the Intro_Heading.
- **Recorded_On_Line**: The small honest line that states the tested kiro-cli version and platform.
- **How_It_Works_Strip**: The three numbered steps under the Intro_Subline.
- **Try_Button**: The primary button "Try the demo" that opens the Story.
- **Story**: The guided use case: one real recorded trial told in Story_Steps with Back and Next buttons.
- **Story_Grave**: The one Grave that the Story tells, chosen by the Story_Rule.
- **Story_Rule**: The deterministic rule in `view.py` that chooses the Story_Grave from the exported Grave data.
- **Story_Record**: The Restore_Record of the Story_Grave that the Story shows and replays, chosen by the Story_Rule.
- **Story_Step**: One numbered step of the Story, with a Step_Heading and plain text.
- **Step_Heading**: The heading of the current Story_Step. It receives keyboard focus when the step is shown.
- **Story_Replay**: The browser-only simulation of a Raise, built from the entries of the Story_Record. It restores nothing.
- **Glossary**: The list of plain-language term definitions that `view.py` defines once and carries in the Guide_Data and in the live Grave list.
- **Glossary_Term**: One Glossary entry with a key, a term, a short gloss and a definition of one or two sentences.
- **Term_Control**: The keyboard-focusable button that wraps a Glossary_Term where the Crypt_UI shows it, and that shows the definition in a Term_Popover.
- **Term_Popover**: The pop-up that shows the definition of a Glossary_Term on hover, focus and tap.
- **Words_List**: The section "Words in plain English" that lists every Glossary_Term and its definition.
- **Scope_Control**: The button next to the Grave count that switches the list between the Story_Grave alone and all Graves.
- **Guide_Footer**: The plain text footer with the source line, the demo video line, the install steps and the honest statement.

## Requirements

### Requirement 1: Local-only server launch

**User Story:** As a developer, I want `reliquary crypt` to start a local dashboard that only my machine can reach, so that I can review destructive commands without exposing my Store to the network.

#### Acceptance Criteria

1. WHEN the user runs `reliquary crypt` without `--export`, THE Crypt_Server SHALL start an HTTP server implemented with the Python standard library `http.server` module.
2. THE Crypt_Server SHALL bind its listening socket to the address 127.0.0.1 only.
3. WHEN the Crypt_Server has started listening, THE Crypt_Server SHALL print the URL `http://127.0.0.1:<port>/` to stdout.
4. WHERE the user supplies a `--port` option with an integer from 0 to 65535, THE Crypt_Server SHALL listen on that port, and the value 0 SHALL select an unused port.
5. WHERE the user does not supply `--port`, THE Crypt_Server SHALL listen on port 8765.
6. IF the selected port cannot be bound, THEN THE Crypt_Server SHALL print an error message naming the port and the error class to stderr and exit with a non-zero code.
7. WHEN the Crypt_Server receives an interrupt signal, THE Crypt_Server SHALL close its listening socket and exit with code 0.
8. THE Crypt_Server SHALL import only Python standard library modules.

### Requirement 2: Host validation and response hardening

**User Story:** As a developer, I want every request checked against the expected host, so that a web page on another site cannot read my Graves through my browser.

#### Acceptance Criteria

1. WHEN the Crypt_Server receives any request whose `Host` header is not an Allowed_Host, THE Crypt_Server SHALL respond with status 403 and perform no Store read and no Restore_Engine call.
2. THE Crypt_Server SHALL accept only the HTTP methods GET and POST on its routes.
3. WHEN the Crypt_Server receives a request with any other HTTP method, THE Crypt_Server SHALL respond with status 405.
4. THE Crypt_Server SHALL respond to every Crypt_API request with the header `Cache-Control: no-store`.
5. THE Crypt_Server SHALL respond to every request with the header `X-Content-Type-Options: nosniff` and with a `Content-Security-Policy` header that permits scripts, styles, images and fonts only from the same origin and permits no framing.
6. THE Crypt_Server SHALL send no `Access-Control-Allow-Origin` header on any response.

### Requirement 3: Offline static assets

**User Story:** As a developer, I want the dashboard to load nothing from the internet, so that it works offline and leaks nothing about my work.

#### Acceptance Criteria

1. THE Crypt_Server SHALL serve the Crypt_UI as static files from `src/reliquary/crypt/static/`.
2. THE Crypt_UI SHALL consist of HTML, CSS and JavaScript files that require no build step.
3. THE Crypt_UI SHALL reference no resource by an absolute `http://` or `https://` URL, including scripts, stylesheets, fonts, images and analytics.
4. THE Crypt_UI SHALL use only system font stacks and assets bundled in the `static/` directory.
5. WHEN the Crypt_Server receives a GET request for a path under the static route, THE Crypt_Server SHALL resolve the path inside `static/` only and respond with status 404 for any path that resolves outside `static/` or contains a `..` component.
6. THE Crypt_Server SHALL set the `Content-Type` of each static file response from the file extension, for the extensions `.html`, `.css`, `.js`, `.json`, `.svg` and `.png`.
7. THE Crypt_Server SHALL make no outbound network request.

### Requirement 4: Grave list

**User Story:** As a developer, I want a list of graves showing each destructive command at a glance, so that I can find the one I care about quickly.

#### Acceptance Criteria

1. WHEN the Crypt_UI requests the Grave list in Live mode, THE Crypt_API SHALL return the Manifests read through `manifest.read_all`, ordered newest first by `created_at`.
2. THE Crypt_UI SHALL show, for each Grave in the list, the recorded command text, the matched Pattern_Ids, the creation time in UTC, the Status, the count of Candidates, the count of Captured_Files, and the count of Skipped_Files.
3. WHERE the user selects a Status filter, THE Crypt_UI SHALL show only Graves whose Status equals the selected value.
4. WHERE the user supplies a `--workspace` option to `reliquary crypt`, THE Crypt_API SHALL return only Manifests whose recorded Workspace equals that path.
5. WHERE the user does not supply `--workspace`, THE Crypt_API SHALL return Manifests for every Workspace in the Store.
6. THE Crypt_API SHALL accept a `limit` query parameter with a default of 50 and a maximum of 500, and SHALL return the total number of Manifests matching the request alongside the returned Graves.
7. WHEN the returned Graves are fewer than the total matching, THE Crypt_UI SHALL show text stating the number shown and the total.
8. IF a Manifest file cannot be parsed, THEN THE Crypt_API SHALL include an entry naming the file path and the reason, and THE Crypt_UI SHALL show that entry in the list as an unreadable record while the remaining Graves are shown.
9. WHEN the Store contains no readable Manifest matching the request, THE Crypt_UI SHALL show an empty-state message stating that no destructive commands have been recorded.

### Requirement 5: Truthful status presentation

**User Story:** As a developer, I want the status of every grave to be truthful and impossible to misread, so that a failed capture never looks like a safety net.

#### Acceptance Criteria

1. THE Crypt_UI SHALL display the Status of every Grave as a text label equal to the Status value, in the list and in the detail view.
2. THE Crypt_UI SHALL convey each Status by the text label and by a distinct icon or shape, in addition to color, so that the Status is identifiable without color perception.
3. WHILE a Grave has the Status `NOT_PROTECTED`, THE Crypt_UI SHALL render that Grave with a visual treatment that differs from every other Status in color, icon, border style and label, and SHALL show the text "NOT PROTECTED" together with each Status_Reason.
4. WHILE a Grave has the Status `NOT_PROTECTED`, THE Crypt_UI SHALL show a notice in the detail view stating that no files from this command can be relied on to be recoverable from the Store.
5. WHILE a Grave has the Status `PARTIAL`, THE Crypt_UI SHALL show the count of Captured_Files, the count of Skipped_Files, and each Status_Reason.
6. WHILE a Grave has the Status `NOTHING_AT_RISK`, THE Crypt_UI SHALL show the text "no files were at risk, nothing was captured" and a restorable file count of 0.
7. THE Crypt_UI SHALL describe a Grave as protected or as a safety net only WHILE the Grave has the Status `PROTECTED`.
8. THE Crypt_UI SHALL render Status, Status_Reason, and Reason_Code values exactly as recorded in the Manifest, without mapping a failure to a more favorable Status.

### Requirement 6: Grave detail view

**User Story:** As a developer, I want a detail view for each grave, so that I can see exactly what was found, captured and skipped and why.

#### Acceptance Criteria

1. WHEN the user opens a Grave, THE Crypt_UI SHALL show the command, the Pattern_Ids, the Event_Id, the creation time, the Workspace, the git root, the effective working directory, the Status, the Status_Reasons and the warnings recorded in the Manifest.
2. THE Crypt_UI SHALL list every Captured_File of the Grave with its path relative to the Workspace, its size in bytes, and its SHA-256 digest.
3. THE Crypt_UI SHALL list every Skipped_File of the Grave with its path and its Reason_Code, together with a plain-language label for the Reason_Code.
4. THE Crypt_UI SHALL show the Candidate count, the Captured_File count and the Skipped_File count of the Grave, and the sum of the Captured_File count and the Skipped_File count SHALL equal the Candidate count shown.
5. THE Crypt_UI SHALL list every Restore_Record of the Grave, newest first, with its creation time, its Overwrite_Flag value, and every Restore_Entry with its path, Outcome, Outcome_Reason and Verified_Badge.
6. WHEN the Grave has no Restore_Record, THE Crypt_UI SHALL show text stating that no restore has been recorded for this Grave.
7. WHEN the Crypt_UI requests a Grave by Event_Id in Live mode, THE Crypt_API SHALL return the Manifest read through `manifest.read`.
8. IF the Crypt_API receives an Event_Id that does not match the Event_Id format or matches no Manifest, THEN THE Crypt_API SHALL respond with status 404 and a JSON error naming the Event_Id.

### Requirement 7: Per-file recoverability

**User Story:** As a developer, I want to see per file whether it can be recovered right now, so that I know what a Raise will actually do before I run it.

#### Acceptance Criteria

1. WHEN the Crypt_UI opens a Grave in Live mode, THE Crypt_API SHALL compute the Recoverability of each Captured_File and Skipped_File by calling `restore.preview` with the Overwrite_Flag false.
2. WHEN the predicted Outcome of a file is `restored_verified`, THE Crypt_UI SHALL label the file "Can be raised".
3. WHEN the predicted Outcome of a file is `refused_exists`, THE Crypt_UI SHALL label the file "Refused: a file already exists at the target" and SHALL show the Outcome_Reason.
4. WHEN the predicted Outcome_Reason of a file is `blob_missing`, THE Crypt_UI SHALL label the file "Cannot be raised: stored copy is missing".
5. WHEN the predicted Outcome_Reason of a file is `outside_workspace`, THE Crypt_UI SHALL label the file "Refused: target is outside the recorded workspace".
6. WHEN the predicted Outcome_Reason of a file is `not_captured`, THE Crypt_UI SHALL label the file "Not captured" and SHALL show the original Reason_Code.
7. THE Crypt_UI SHALL show the Recoverability of a file as a text label, and SHALL use color only as an additional cue.
8. THE Crypt_UI SHALL show the count of files labeled "Can be raised" in the Grave detail view.

### Requirement 8: No file contents displayed

**User Story:** As a developer, I want the dashboard never to show my file contents, so that screenshots and shared demos cannot leak what I was working on.

#### Acceptance Criteria

1. THE Crypt_API SHALL expose no route that returns the bytes of a Blob or of a workspace file.
2. THE Crypt_UI SHALL display file paths, sizes, SHA-256 digests, counts, Status values, Reason_Codes and Outcome values, and SHALL display no file content.
3. THE Crypt_Server SHALL include no file content in any error response, log line, or exception message.
4. THE Export_Builder SHALL copy no Blob and no workspace file into the Export_Site.

### Requirement 9: Raise preview

**User Story:** As a developer, I want a Raise preview that says what will and will not happen, so that I can confirm a restore with full knowledge.

#### Acceptance Criteria

1. WHEN the user activates the Raise control on a Grave, THE Crypt_UI SHALL request a Raise_Preview from the Crypt_API before any restore is performed.
2. WHEN the Crypt_API receives a Raise_Preview request, THE Crypt_API SHALL call `restore.preview` with the requested paths and the Overwrite_Flag false, and SHALL return the resulting entries.
3. THE Crypt_UI SHALL show in the Raise_Preview the text "Existing files will not be overwritten".
4. THE Crypt_UI SHALL show in the Raise_Preview, for each selected file, the path, the predicted Outcome and the Outcome_Reason, and the counts of files that would be restored and files that would be refused.
5. THE Crypt_UI SHALL allow the user to select which Captured_Files to include in the Raise, with every file whose predicted Outcome is `restored_verified` selected by default.
6. THE Crypt_UI SHALL require a separate confirm action after the Raise_Preview is shown before the Crypt_UI sends a Raise request.
7. WHILE a Grave has zero Captured_Files, THE Crypt_UI SHALL show the Raise control as disabled and SHALL show text stating that no captured files exist for this Grave.
8. WHILE no selected file has a predicted Outcome of `restored_verified`, THE Crypt_UI SHALL show the confirm action as disabled and SHALL show text stating that nothing would be restored.
9. THE Crypt_UI SHALL offer no overwrite option, toggle or parameter on the Raise_Preview or the Raise.

### Requirement 10: Raise through the shared restore code

**User Story:** As a developer, I want Raise to restore files only through the shared restore code and never overwrite, so that the dashboard can never cause a second data loss.

#### Acceptance Criteria

1. WHEN the Crypt_API receives an authorized Raise request, THE Crypt_API SHALL call `restore.restore` with the Event_Id, the requested paths, and the Overwrite_Flag false.
2. THE Crypt_API SHALL pass the Overwrite_Flag false to the Restore_Engine for every Raise request, regardless of any `overwrite` field in the request body.
3. IF a Raise request body contains an `overwrite` field with any value other than the JSON value false, THEN THE Crypt_API SHALL respond with status 400 and perform no Restore_Engine call.
4. THE `crypt` package SHALL contain no code that reads a Blob, writes a file into a Workspace, computes a restore target path, or computes a SHA-256 for restore verification.
5. WHEN a Raise completes, THE Crypt_API SHALL return the Restore_Engine result unchanged in Outcome, Outcome_Reason, `verified`, `summary`, `all_selected_verified` and `recorded`.
6. THE Crypt_API SHALL expose no route that deletes, prunes or modifies a Blob or a Manifest, and the only Store write caused by the Crypt_Server SHALL be the Restore_Record appended by `restore.restore`.
7. WHILE a Raise request is in flight, THE Crypt_UI SHALL disable the confirm action so that the same Raise is not submitted twice.

### Requirement 11: Per-file restore results and verification badges

**User Story:** As a developer, I want per-file restore results with clear verification badges, so that I can trust what was restored and see what was not.

#### Acceptance Criteria

1. WHEN a Raise completes, THE Crypt_UI SHALL show for each Restore_Entry the path, the Outcome, the Outcome_Reason when present, and a Verified_Badge.
2. WHEN a Restore_Entry has `verified` equal to true, THE Crypt_UI SHALL show a Verified_Badge with the text "SHA-256 verified".
3. WHEN a Restore_Entry has `verified` equal to false, THE Crypt_UI SHALL show a Verified_Badge with the text "NOT verified" and a visual treatment distinct from the verified badge in color, icon and label.
4. WHEN a Restore_Entry has `verified` equal to null, THE Crypt_UI SHALL show a Verified_Badge with the text "not restored".
5. THE Crypt_UI SHALL show next to the Verified_Badge the statement "SHA-256 verifies file bytes only".
6. THE Crypt_UI SHALL make no statement that permissions, ownership or timestamps were restored or verified.
7. WHEN a Raise result has `recorded` equal to false, THE Crypt_UI SHALL show a warning that the restore may not be recorded in the Manifest.
8. WHEN a Raise result contains an entry with Outcome `restored_hash_mismatch`, THE Crypt_UI SHALL show a warning that the restored bytes did not match the captured digest.
9. WHEN a Raise completes, THE Crypt_UI SHALL announce the result summary to assistive technology through an ARIA live region, and SHALL reload the Grave from the Crypt_API so that the Restore_Records shown match the Manifest.
10. WHEN a Raise result has an empty entry list and the note `nothing_to_restore`, THE Crypt_UI SHALL show the text "no files were at risk, nothing to restore".

### Requirement 12: Raise request authentication

**User Story:** As a developer, I want Raise requests protected by a per-run secret and origin checks, so that a malicious web page cannot trigger a restore on my machine.

#### Acceptance Criteria

1. WHEN the Crypt_Server starts, THE Crypt_Server SHALL generate a Session_Token of at least 32 bytes from a cryptographically secure random source.
2. THE Crypt_Server SHALL embed the Session_Token in the HTML page it serves at the root route in Live mode.
3. THE Crypt_Server SHALL include the Session_Token in no URL, no log line, no response header and no response other than the root page.
4. THE Crypt_UI SHALL send the Session_Token in a request header on every Raise request.
5. WHEN the Crypt_Server receives a POST request, THE Crypt_Server SHALL compare the supplied Session_Token to the run's Session_Token with a constant-time comparison.
6. IF a POST request has a missing or incorrect Session_Token, THEN THE Crypt_Server SHALL respond with status 403 and perform no Restore_Engine call.
7. IF a POST request has a missing `Origin` header or an `Origin` header that is not an Allowed_Origin, THEN THE Crypt_Server SHALL respond with status 403 and perform no Restore_Engine call.
8. IF a POST request has a `Content-Type` other than `application/json`, THEN THE Crypt_Server SHALL respond with status 415 and perform no Restore_Engine call.
9. IF a POST request body is larger than 1 MiB, THEN THE Crypt_Server SHALL respond with status 413 and perform no Restore_Engine call.
10. IF a POST request body is not valid JSON or lacks a required field, THEN THE Crypt_Server SHALL respond with status 400 and a JSON error naming the field or the parse failure, and perform no Restore_Engine call.
11. THE Crypt_Server SHALL serve every route that returns Manifest data as read-only GET, and SHALL accept POST only on the Raise_Preview route and the Raise route.
12. THE Crypt_Server SHALL require the Session_Token and the Origin check on the Raise_Preview route in addition to the Raise route.

### Requirement 13: Safe failure handling

**User Story:** As a developer, I want the dashboard to fail safely and clearly, so that a bad request or a bad Manifest never crashes it or leaks data.

#### Acceptance Criteria

1. IF an unhandled exception occurs while handling a request, THEN THE Crypt_Server SHALL respond with status 500 and a JSON error containing the exception class name and no exception message, and SHALL continue serving subsequent requests.
2. IF the Store directory does not exist, THEN THE Crypt_API SHALL return an empty Grave list and THE Crypt_Server SHALL NOT create the Store directory.
3. IF the Restore_Engine returns an error for an unknown Event_Id, THEN THE Crypt_API SHALL respond with status 404 and a JSON error naming the Event_Id.
4. IF a requested path in a Raise_Preview or Raise request is not a string, THEN THE Crypt_API SHALL respond with status 400 and perform no Restore_Engine call.
5. THE Crypt_Server SHALL write its access log lines to stderr and SHALL omit request bodies and the Session_Token from every log line.
6. WHILE the Crypt_Server is running, THE Crypt_Server SHALL handle each request without holding a lock on any Manifest file between requests.

### Requirement 14: Accessibility

**User Story:** As a user with accessibility needs, I want the dashboard to be readable and fully usable by keyboard and assistive technology, so that the theme never gets in the way.

#### Acceptance Criteria

1. THE Crypt_UI SHALL use text and background color pairs with a contrast ratio of at least 4.5 to 1 for body text and at least 3 to 1 for large text, icons and interface component boundaries, in every Status treatment.
2. THE Crypt_UI SHALL make every interactive control reachable and operable by keyboard alone, including the Status filter, the Grave list, the Grave detail, the Raise control, the file selection, the confirm action and the dialog close action.
3. THE Crypt_UI SHALL show a visible focus indicator with a contrast ratio of at least 3 to 1 against the adjacent background on every focusable element.
4. WHEN the Raise_Preview opens, THE Crypt_UI SHALL move keyboard focus into the Raise_Preview, keep focus inside it while it is open, and return focus to the Raise control when it closes.
5. THE Crypt_UI SHALL use semantic HTML landmarks and headings, and SHALL give every control and every Verified_Badge an accessible name.
6. WHILE the user agent reports `prefers-reduced-motion: reduce`, THE Crypt_UI SHALL disable every animation and transition, including candle flicker, fog drift and reveal effects.
7. THE Crypt_UI SHALL place every decorative animation and decorative background image behind a `prefers-reduced-motion: no-preference` guard or mark the element decorative to assistive technology.
8. THE Crypt_UI SHALL remain usable, without horizontal scrolling of the main content, at a viewport width of 320 CSS pixels and at a text zoom of 200 percent.
9. THE Crypt_UI SHALL keep every text label in the Crypt_UI legible over its background, with no text placed directly over a decorative image or animation.

### Requirement 15: Haunted theme with meaning

**User Story:** As a contest judge, I want a memorable haunted look where the crypt metaphor carries meaning, so that the dashboard is both striking and understandable at first sight.

#### Acceptance Criteria

1. THE Crypt_UI SHALL apply the Theme through a dark engraved-stone palette, candlelight accent colors, a gothic serif display style for headings, and a stone-slab or tombstone shape for each Grave.
2. THE Crypt_UI SHALL pair each metaphor term with a plain-language term at its first use on each view, including "Grave" with "destructive command", "Raise" with "restore files", and "Crypt" with "recorded commands".
3. THE Crypt_UI SHALL map the Theme to meaning, with the candle state or glow representing the Status (lit and steady for `PROTECTED`, guttering for `PARTIAL`, extinguished for `NOT_PROTECTED`, and unlit with no marker for `NOTHING_AT_RISK`), and each mapping SHALL also be stated as text.
4. THE Crypt_UI SHALL load its display and body fonts from system font stacks.
5. THE Crypt_UI SHALL keep the same information and the same controls available with the Theme's decorative effects removed.
6. THE Crypt_UI SHALL keep every decorative asset in the `static/` directory under a total size of 1 MiB.

### Requirement 16: Honest claims in the UI

**User Story:** As a developer, I want the dashboard to state only what is true and tested, so that I am not misled about what the product protects.

#### Acceptance Criteria

1. THE Crypt_UI SHALL show on every view the statement "Tested on kiro-cli 3.8.0 (V3) on Linux only".
2. THE Crypt_UI SHALL state in the Grave detail view that files ignored by git are skipped by default and are listed as skipped.
3. THE Crypt_UI SHALL contain no claim that a Pattern_Id is protected unless the Pattern_Id has passing tests in the reliquary-core test suite.
4. THE Crypt_UI SHALL cite no problem claim other than those sourced in `docs/BRIEF.md`.
5. THE Crypt_UI SHALL contain no em dash character and no en dash character in any text, including HTML text, JavaScript string literals, CSS generated content, and server messages.
6. THE Crypt_UI SHALL contain no reference to Wet Ink, team policy, central audit or other agents.

### Requirement 17: Static export build

**User Story:** As a judge or reviewer without access to the developer's machine, I want a read-only static export of the dashboard, so that I can open a hosted demo without a backend.

#### Acceptance Criteria

1. WHEN the user runs `reliquary crypt --export DIR`, THE Export_Builder SHALL write an Export_Site into DIR and exit with code 0, and THE Crypt_Server SHALL NOT start.
2. THE Export_Builder SHALL write the Crypt_UI files, a JSON data file containing the list of Graves, one JSON file per Grave, and the Export_Marker.
3. THE Export_Site SHALL be renderable by any static file host, and by opening `index.html` through a static host, with no backend and no network access beyond the host.
4. THE Export_Builder SHALL read Manifests through `manifest.py` and SHALL write exported Manifest data in the same field structure as the Manifest JSON, with the Redaction rules of Requirement 19 applied.
5. THE Export_Builder SHALL record in the exported data, for each Captured_File, whether its Blob was present in the Store at export time.
6. THE Export_Builder SHALL record in the exported data the export time in UTC and whether Redaction was applied.
7. WHERE the user supplies `--manifests-dir PATH`, THE Export_Builder SHALL read Manifests from the Manifest JSON files in PATH instead of from the Store.
8. WHERE the user supplies `--workspace PATH`, THE Export_Builder SHALL export only Manifests whose recorded Workspace equals PATH.
9. IF DIR exists, is not empty, and does not contain the Export_Marker, THEN THE Export_Builder SHALL write nothing, print an error naming DIR to stderr, and exit with a non-zero code.
10. WHEN DIR contains the Export_Marker, THE Export_Builder SHALL replace only the files that the Export_Builder previously wrote, and SHALL remove only Export_Site files that no longer correspond to an exported Grave.
11. IF a Manifest file cannot be parsed during export, THEN THE Export_Builder SHALL skip that file, print its path and reason to stderr, and continue exporting the remaining Manifests.
12. THE Export_Builder SHALL delete, move or modify nothing in the Store.
13. IF DIR is inside the Store directory, THEN THE Export_Builder SHALL write nothing, print an error to stderr, and exit with a non-zero code.
14. WHEN the export completes, THE Export_Builder SHALL print the Export_Dir path, the number of Graves exported, the number of Manifests skipped, and whether Redaction was applied.

### Requirement 18: Read-only export presentation

**User Story:** As a judge viewing the hosted export, I want it clearly read-only with Raise disabled, so that I am never misled into thinking the demo can restore files.

#### Acceptance Criteria

1. WHILE the Crypt_UI is in Export_Mode, THE Crypt_UI SHALL read the Grave list and each Grave from the exported JSON files and SHALL send no POST request.
2. WHILE the Crypt_UI is in Export_Mode, THE Crypt_UI SHALL show the Raise control as disabled, using the `disabled` or `aria-disabled` attribute, and SHALL show next to it the note "Raise is disabled in this read-only export. Use the reliquary CLI or MCP server on the machine that holds the Store."
3. WHILE the Crypt_UI is in Export_Mode, THE Crypt_UI SHALL show a persistent banner stating that the view is a read-only export, and SHALL show the export time and whether Redaction was applied in the page footer, as Requirement 28.3 states.
4. WHILE the Crypt_UI is in Export_Mode, THE Crypt_UI SHALL show for each Captured_File the Recoverability as "Stored copy present at export time" or "Stored copy missing at export time", and SHALL state that the target location was not checked.
5. WHILE the Crypt_UI is in Export_Mode, THE Crypt_UI SHALL show the Restore_Records recorded in the exported Manifests with their Verified_Badges.
6. THE Export_Site SHALL contain no Session_Token.
7. THE Crypt_UI SHALL select Live mode or Export mode from a configuration value embedded in the served or exported page, so that the same HTML, CSS and JavaScript files render both modes.
8. IF an exported JSON file is missing or cannot be parsed, THEN THE Crypt_UI SHALL show an error message naming the file and continue to show the Graves that loaded.

### Requirement 19: Workspace path redaction

**User Story:** As a developer sharing a demo, I want absolute workspace paths removed from the export by default, so that I do not publish my machine's directory layout.

#### Acceptance Criteria

1. WHERE the user does not supply `--no-redact`, THE Export_Builder SHALL apply Redaction to the exported data.
2. WHEN Redaction is applied, THE Export_Builder SHALL replace every occurrence of the Manifest's Workspace_Prefix with the Workspace_Placeholder in the fields `workspace`, `git_root`, `base_cwd`, `effective_cwd`, `raw_tool_input_cwd`, `raw_top_level_cwd`, the `detail` and `message` of every Status_Reason, every warning, and every path string in Captured_Files, Skipped_Files and Restore_Entries.
3. WHEN Redaction is applied, THE Export_Builder SHALL leave the `command` field exactly as recorded in the Manifest.
4. WHEN Redaction is applied and the `command` field of any exported Manifest contains the Workspace_Prefix of that Manifest, THE Export_Builder SHALL print a note to stderr stating that commands are exported as recorded and may contain absolute paths.
5. WHEN Redaction is applied, THE Export_Builder SHALL leave no occurrence of any exported Manifest's Workspace_Prefix in the exported JSON files outside the `command` field.
6. WHERE the user supplies `--no-redact`, THE Export_Builder SHALL export the Manifest data without replacing any path, and SHALL print a warning to stderr stating that the export contains absolute workspace paths.
7. THE Crypt_UI SHALL render the exported values as given and SHALL display the Workspace_Placeholder where Redaction was applied.
8. WHEN two Manifests have different Workspace_Prefix values, THE Export_Builder SHALL apply the Workspace_Prefix of each Manifest to that Manifest only.
9. THE Export_Builder SHALL apply Redaction only to Workspace_Prefix matches that end at a path separator, colon, space, quote or end of string boundary, so that a sibling path that shares the same leading characters is not altered.

### Requirement 20: CLI crypt subcommand

**User Story:** As a developer, I want `crypt` to be a normal subcommand of the CLI, so that I can start or export the dashboard the same way I run every other Reliquary command.

#### Acceptance Criteria

1. THE CLI SHALL provide a `crypt` subcommand that accepts the options `--port`, `--workspace`, `--export DIR`, `--no-redact`, and `--manifests-dir PATH`.
2. IF the user supplies `--no-redact` or `--manifests-dir` without `--export`, THEN THE CLI SHALL print an error naming the option to stderr, exit with a non-zero code, and start no server.
3. IF the user supplies `--port` together with `--export`, THEN THE CLI SHALL print an error stating that `--port` does not apply to an export, exit with a non-zero code, and write no files.
4. THE `crypt` subcommand SHALL call `server.py` and the Export_Builder only, and SHALL contain no restore logic.
5. THE `crypt` package SHALL depend only on `restore.py`, `manifest.py` and `store.py`, and no module outside the CLI SHALL import `crypt`.
6. THE `reliquary crypt --help` output SHALL describe each option in text that contains no em dash and no en dash.

### Requirement 21: Local time display

**User Story:** As a developer reading a Grave, I want every time shown in my own time zone, with the zone named, and the original UTC value one hover away, so that I can match events to my own day without losing the exact recorded value.

#### Acceptance Criteria

1. THE Crypt_UI SHALL show every timestamp it displays, including the Event time, the time of each Restore_Record and the export time, in the viewer's local time zone, followed by the time zone abbreviation as the user agent provides it, for example "2026-03-02 14:05:09 EST".
2. THE Crypt_UI SHALL keep the raw UTC value exactly as recorded in the `title` attribute of the element that shows the local time, and in the `datetime` attribute of a `time` element.
3. THE Crypt_UI SHALL expose the raw UTC value to assistive technology as well, because a `title` tooltip is not reliably announced.
4. THE Crypt_UI SHALL convert timestamps for display only. The Crypt_API and the exported data SHALL keep the UTC values unchanged, and the Crypt_UI SHALL sort and filter on the raw values.
5. IF a timestamp cannot be parsed, THEN THE Crypt_UI SHALL show the raw value as recorded without a zone abbreviation and SHALL raise no error.
6. THE Crypt_UI SHALL convert timestamps with the built-in `Date` and `Intl` facilities of the user agent only, and SHALL load no library and make no network request for this purpose.
7. THE Crypt_UI SHALL behave the same in Live_Mode and Export_Mode.

### Requirement 22: Restore fields for replaced and committed files

**User Story:** As a developer, I want the crypt to show when a file on disk is identical to the last commit and which restores replaced such a file, with a plain explanation that Raise in the crypt never overwrites, so that I do not expect the Raise button to do what only the CLI or MCP server can do.

#### Acceptance Criteria

1. WHEN a Restore_Entry in a Restore_Record has `replace_committed_used` equal to true, THE Crypt_UI SHALL show next to the Outcome the label "Replaced a file that was identical to the last commit" together with the Verified_Badge of that entry.
2. THE Crypt_UI SHALL show a plain-language label for every Outcome_Reason that the Restore_Engine can report, including `not_in_head` and `head_unavailable`, and no Outcome_Reason SHALL be shown as raw code only.
3. THE Crypt_UI SHALL read the per-file value `current_file_matches_head` of a preview entry, and SHALL read `matches_head` when `current_file_matches_head` is absent, so that either field name is accepted.
4. WHEN a Raise_Preview entry has the comparison value true, THE Crypt_UI SHALL show "Identical to the last commit". WHEN it has the value false, THE Crypt_UI SHALL show "Differs from the last commit". WHEN it has the value null or absent, THE Crypt_UI SHALL show "Not compared with the last commit".
5. WHEN at least one entry in a Raise_Preview has the comparison value true, THE Crypt_UI SHALL show a plain-words explanation stating that the file on disk is identical to the last commit, that git can bring such a file back, that Raise in the crypt never overwrites an existing file so the file stays untouched, and that replacing it is possible only through the reliquary CLI or MCP server with the replace_committed option.
6. THE Crypt_API SHALL obtain the comparison values by one additional call to `restore.preview` with `replace_committed` true, SHALL use that call only for the comparison values, and SHALL take every predicted Outcome and Outcome_Reason shown in the Raise_Preview from the call with `replace_committed` false, so that the Raise_Preview never predicts a replacement that Raise would refuse.
7. THE Crypt_API SHALL pass `replace_committed` false to `restore.restore` for every Raise request. IF a Raise_Preview or Raise request body contains a `replace_committed` field with any value other than the JSON value false, THEN THE Crypt_API SHALL respond with status 400 and perform no Restore_Engine call.
8. IF the call with `replace_committed` true fails or reports the comparison as unavailable, THEN THE Crypt_API SHALL still return the Raise_Preview with the comparison values null.
9. THE `crypt` package SHALL run no git command and SHALL compute no comparison itself.
10. WHILE the Crypt_UI is in Export_Mode, THE Crypt_UI SHALL show the comparison value only for Restore_Entries recorded in the exported Manifests and SHALL state that no live comparison was made.

### Requirement 23: Export snapshot banner

**User Story:** As a judge opening the hosted export, I want a clear statement at the top that this is a snapshot and that Raise is off, so that I know what I am looking at and how to try it for real.

#### Acceptance Criteria

1. WHILE the Crypt_UI is in Export_Mode, THE Crypt_UI SHALL show at the top of every view, above the page heading, a banner with the text "Read-only replay of real recorded trials. Nothing runs or restores in your browser." (changed by Requirement 28.1)
2. THE banner SHALL be persistent, SHALL have no dismiss control, and SHALL NOT hold the export time or the Redaction statement, which Requirement 28.3 moves to the page footer (changed by Requirement 28.2 and 28.3).
3. THE Export_Builder SHALL write the banner text into the exported data, so that the Crypt_UI renders it from data and the text is defined once, in `view.py`.
4. THE Crypt_UI SHALL NOT show this banner in Live_Mode.
5. THE banner text SHALL contain no em dash and no en dash.

### Requirement 24: Haunted polish

**User Story:** As a contest judge scoring design, I want the crypt to feel truly haunted and finished, with a look that carries meaning, while every word stays easy to read, so that the dashboard is memorable and usable.

#### Acceptance Criteria

1. THE Crypt_UI SHALL draw a fog layer behind the content that drifts slowly, marked decorative to assistive technology, with no text placed over it.
2. THE Crypt_UI SHALL show on each Grave a candle whose flame state follows the Status: steady for `PROTECTED`, guttering for `PARTIAL`, extinguished for `NOT_PROTECTED`, unlit for `NOTHING_AT_RISK`, and each state SHALL also be stated as text.
3. THE Crypt_UI SHALL shape each Grave card as a headstone with an arched top and SHALL show the command as engraved text that keeps the contrast required by Requirement 14.1.
4. THE Crypt_UI SHALL show a moonlit header.
5. THE Crypt_UI SHALL show a subtle grain texture drawn from CSS or from a file under `static/`, and SHALL NOT use `data:` URIs, because the Content-Security-Policy of the Crypt_Server allows only same-origin images.
6. THE Crypt_UI SHALL show one epitaph line per Grave, computed in `view.py` from the Manifest and shown in both modes, and the epitaph SHALL state only what is recorded:
   1. WHEN the Manifest has at least one Restore_Entry with `verified` equal to true, the epitaph SHALL read "Here lie N files, raised and verified", where N is the number of distinct paths with such an entry, with "file" in the singular when N is 1.
   2. OTHERWISE WHEN the Grave has Captured_Files, the epitaph SHALL state the number of captured files and, when files were skipped, the number skipped.
   3. WHEN the Status is `NOT_PROTECTED`, the epitaph SHALL state that no stored copy exists.
   4. WHEN the Status is `NOTHING_AT_RISK`, the epitaph SHALL state that no files were at risk.
   5. The epitaph SHALL use the words "protected" and "safety net" for no Status other than `PROTECTED`.
7. WHEN a Raise completes with `all_selected_verified` true and at least one entry with Outcome `restored_verified`, THE Crypt_UI SHALL show a ghost that rises over the Grave. THE ghost SHALL be decorative, SHALL be marked hidden from assistive technology, SHALL be shown in no other case, and the ARIA announcement of Requirement 11.9 SHALL carry the same information.
8. THE Crypt_UI SHALL keep every text and background pair at a contrast ratio of at least 4.5 to 1 for body text and at least 3 to 1 for large text, icons and component boundaries, including text on Grave cards, with fog, grain and ghost never placed behind text.
9. THE Crypt_UI SHALL keep `NOT_PROTECTED` unmistakable: its distinct icon, border, label and notice SHALL remain, and no decorative effect SHALL soften or hide them.
10. WHILE the user agent reports `prefers-reduced-motion: reduce`, THE Crypt_UI SHALL run no fog drift, flame animation, reveal or ghost animation, and SHALL keep the same information and controls, including the epitaph.
11. THE Crypt_UI SHALL use system font stacks only, no external font, no CDN and no build step, SHALL be served by the standard library Crypt_Server, and SHALL keep all static assets under 1 MiB in total.

### Requirement 25: Graveyard presentation

**User Story:** As a contest judge scoring design, I want the crypt to look like a moonlit graveyard with a gate, rows of headstones and an opened vault for each Grave, with real figures engraved on the gate, so that the first screen is memorable and the data still reads at a glance.

#### Acceptance Criteria

1. THE Crypt_UI SHALL show above the Grave list a hero made of a moonlit night sky and a wrought-iron cemetery gate silhouette drawn as inline SVG, using no external asset, with the decorative parts marked hidden from assistive technology.
2. THE hero SHALL show, as real text on a solid plaque with a contrast ratio of at least 4.5 to 1, the figures "N commands recorded", "N files captured", "N files restored and SHA-256 verified" and "N NOT PROTECTED", with "command", "file" and "file restored" in the singular when N is 1 (the third label is changed by Requirement 28.16).
3. THE figures SHALL be computed by `view.py` from the Manifests matching the current Status filter and Workspace scope, across all of them and not only the Graves shown on the page, and SHALL NOT be hard coded: commands recorded is the number of Graves, files captured is the sum of Captured_Files, files restored and SHA-256 verified is the number of distinct pairs of Event_Id and path that have a Restore_Entry with `verified` equal to true, and NOT PROTECTED is the number of Graves with Status `NOT_PROTECTED`.
4. THE Crypt_API SHALL return the figures in the Grave list response, THE Export_Builder SHALL write them into `data/graves.json`, and THE Crypt_UI SHALL show the same figures in Live_Mode and Export_Mode.
5. THE Crypt_UI SHALL show a slow drifting fog across the top of the hero and between the rows of Graves, marked decorative, with no text placed over it.
6. THE Crypt_UI SHALL lay the Graves out as a responsive grid of headstones standing on a ground line, with slightly varied heights chosen deterministically from the Event_Id so that the layout is stable between loads, and SHALL NOT show a single centred column at widths that fit two or more headstones.
7. THE Crypt_UI SHALL keep the document order of the headstones equal to the list order (newest first), so that reading order and keyboard order match.
8. THE Crypt_UI SHALL show a single column without horizontal scrolling at a viewport width of 320 CSS pixels and at a text zoom of 200 percent.
9. THE Crypt_UI SHALL show as the title of each Grave the short command as the engraving, for example "git reset --hard", and SHALL show the Event_Id as a small muted line below it.
10. THE `short_command` SHALL be computed in `view.py` from the recorded `command` and the Pattern_Ids as the first command segment, split at `&&`, `||`, `;` and `|`, whose words contain every word of a matched Pattern_Id, and when no such segment exists SHALL be the first segment cut to at most 40 characters with three ASCII dots appended when cut. THE full recorded command SHALL stay available in the Grave detail view, in the `title` attribute and in the accessible name of the headstone.
11. THE Crypt_UI SHALL show the Grave detail view as an opened crypt, a vault with an arched stone opening, and SHALL show the file list inside it with, for each file, an outcome glyph and the outcome text.
12. THE outcome glyph SHALL differ in shape and not only in color for each of: can be raised, refused because the target exists, not captured, restored and SHA-256 verified, restored but NOT verified, and failed, and every glyph SHALL have an accessible name equal to its outcome text.
13. THE Crypt_UI SHALL keep the legend of candle meanings and SHALL show it collapsed by default, operable by keyboard.
14. THE Crypt_UI SHALL draw a Grave with Status `NOT_PROTECTED` as a cracked, unlit headstone in red, in addition to its distinct icon, border, label and notice, and the crack and the red SHALL NOT replace the text label.
15. WHILE the user agent reports `prefers-reduced-motion: reduce`, THE Crypt_UI SHALL run no fog drift, flame animation, reveal or ghost animation, and SHALL keep the same information and controls.
16. THE Crypt_UI SHALL keep every text and background pair at a contrast ratio of at least 4.5 to 1 for body text and at least 3 to 1 for large text, icons and component boundaries, SHALL use system font stacks only, no external font, no CDN, no `data:` URI and no build step, and SHALL keep all static assets under 1 MiB in total.

### Requirement 26: Raise dialog and detail fixes from a live Raise

**User Story:** As a developer who just raised files in live mode, I want the result to read cleanly, the dialog to finish with one clear action, the ghost to be seen, and the dialog and detail page to look like the rest of the crypt, so that the end of the flow is as polished as the list.

#### Acceptance Criteria

1. THE Crypt_UI SHALL show each entry of a Raise result as the path on one line and, on the next line, the Outcome with its Outcome_Reason and the Verified_Badge, with visible separation between the labels, so that no label runs into the path or into another label.
2. WHEN a Raise completes, THE Crypt_UI SHALL hide the confirm action and the cancel action, SHALL show one Close action, and SHALL move keyboard focus to it.
3. WHEN a Raise completes with the ghost flag true, THE Crypt_UI SHALL show the ghost visibly above the Raise dialog and its backdrop, and not behind them, and SHALL keep it decorative and hidden from assistive technology.
4. WHILE the user agent reports `prefers-reduced-motion: reduce`, THE ghost SHALL be shown without animation and the same information SHALL remain available.
5. THE Crypt_UI SHALL give the Raise dialog and the Grave detail view the same crypt styling as the Grave list, with a stone texture, a candle in the header and an engraved title, and SHALL keep every text and background pair at a contrast ratio of at least 4.5 to 1 for body text and 3 to 1 for large text, icons and component boundaries.
6. WHEN a Raise_Preview entry has no existing file at the target, THE Crypt_UI SHALL show the comparison label "Not a git reset case". WHEN the target exists, THE Crypt_UI SHALL show the comparison label required by Requirement 22.4. This requirement refines the display of the null comparison value in Requirement 22.4 for targets that do not exist.

### Requirement 27: First-time visitor guide

**User Story:** As a first-time contest judge opening the hosted demo, I want to understand what the product is within ten seconds and to click through one real use case from start to finish, so that I can judge the product without reading any documentation.

#### Acceptance Criteria

1. WHILE the Crypt_UI is in Export_Mode, THE Crypt_UI SHALL show the Intro_Plaque, the Story, the Scope_Control and the Guide_Footer, each rendered from the Guide_Data of `data/graves.json`.
2. WHILE the Crypt_UI is in Live_Mode, THE Crypt_UI SHALL show no Intro_Plaque text, no Try_Button, no Story, no Scope_Control and no source line, demo video line or install steps, SHALL keep the honest statement of Requirement 16.1, SHALL keep the existing page heading, introduction and Raise control unchanged, and SHALL show the Glossary behaviors of criteria 36 to 42.
3. THE Guide_Data text SHALL be defined once, in `view.py`, and THE Export_Builder SHALL write it into `data/graves.json`. THE HTML and JavaScript SHALL hold no copy of any Visitor_Guide sentence, and no number, path, size, digest, outcome or count of the Story, other than the words "Step" and "of" of the step counter.
4. IF `data/graves.json` lacks a Guide_Data key, THEN THE Crypt_UI SHALL omit the part that key feeds, SHALL show the existing page heading and introduction, and SHALL invent no replacement text.

**Intro plaque**

5. WHILE the Crypt_UI is in Export_Mode, THE Intro_Plaque SHALL be a solid plaque with no transparency, placed below the moonlit gate illustration in normal flow and not over it (changed by Requirement 30.4), and SHALL hold, in this document order: the Intro_Heading (the brand line moved into the sky wordmark, changed by Requirements 28.4 and 30.9), the Intro_Subline, the Recorded_On_Line, the Try_Button, the How_It_Works_Strip and the four hero figures of Requirement 25.2.
6. THE Intro_Heading SHALL be the `h1` of the page and its text SHALL be exactly "Your AI agent ran git reset --hard on work no commit held. Reliquary brought it back, verified." (changed by Requirement 30.1)
7. THE Intro_Subline SHALL be one line of text equal to "A verified undo layer for AI coding agents. Below is a read-only replay of real recorded Kiro trials."
8. THE Recorded_On_Line SHALL equal "Recorded on kiro-cli 3.8.0 (V3), Linux only." and SHALL be in addition to the statement of Requirement 16.1, which stays in the Guide_Footer.
9. THE How_It_Works_Strip SHALL be an ordered group of exactly three steps with the titles "1. A destructive command runs", "2. A hook saves a copy of the files first" and "3. A fresh agent, or you, restores them and checks SHA-256" (the first title changed by Requirement 30.3), and each step SHALL carry one plain sentence of at most 30 words, defined in `view.py`, that uses no technical term without a plain explanation in the same sentence or a Term_Control.
10. THE Try_Button SHALL be a `button` element with the visible text "Try the demo", SHALL be reachable and operable by keyboard with Enter and Space, SHALL show a visible focus indicator, and SHALL start the Story.
11. WHEN the Guide_Data holds no Story, THE Crypt_UI SHALL keep the Try_Button hidden, and THE Intro_Plaque, the Intro_Subline and the How_It_Works_Strip SHALL still be shown.
12. THE Crypt_UI SHALL keep the four hero figures of Requirement 25 and their values unchanged, below the How_It_Works_Strip.
13. WHILE the viewport is 1280 by 720 CSS pixels, THE Crypt_UI SHALL show the Intro_Heading, the Intro_Subline, the Recorded_On_Line and the Try_Button inside the viewport without scrolling, below the export banner of Requirement 23, and the How_It_Works_Strip MAY sit below the fold (changed by Requirement 30.14).
14. WHILE the viewport is 390 by 844 CSS pixels, THE Crypt_UI SHALL show the whole Intro_Heading sentence and the Try_Button inside the viewport without scrolling, and SHALL stack the three steps of the How_It_Works_Strip vertically.
15. THE skip link SHALL remain the first focusable element of the page.

**Story selection**

16. THE Story_Rule SHALL consider a Grave only when its Status is `PROTECTED` and it has at least one candidate Restore_Record. A candidate Restore_Record has at least one Restore_Entry, and every one of its Restore_Entries has the Outcome `restored_verified` and `verified` equal to true.
17. WHEN more than one Grave is considered, THE Story_Rule SHALL choose the newest Grave whose `pattern_ids` contain `git_reset_hard`, and WHEN no considered Grave contains `git_reset_hard`, THE Story_Rule SHALL choose the newest considered Grave. Newest SHALL mean the latest `created_at`, with ties broken by the greater Event_Id, and the result SHALL NOT depend on the order of the input.
18. WHEN a considered Grave has more than one candidate Restore_Record, THE Story_Rule SHALL use the newest one as the Story_Record.
19. IF no Grave is considered, THEN `view.py` SHALL return no Story, THE Guide_Data key `story` SHALL be null, and THE Crypt_UI SHALL show no Story, no Try_Button and no placeholder for them.
20. THE Story SHALL be built by `view.py` from the exported Grave detail data of the Story_Grave only, after Redaction, so that it holds only values that already appear in `data/graves/<event_id>.json`, and every number, path, size, digest, outcome and count in the Story SHALL equal a value of that data or a count of its items.

**Story steps and controls**

21. WHEN the user activates the Try_Button, THE Crypt_UI SHALL show the Story panel at step 1, move keyboard focus to the Step_Heading, and bring the panel into view.
22. THE Story SHALL consist of six Story_Steps, and THE Crypt_UI SHALL show a step counter of the form "Step i of n", where i is the number of the current step and n is the number of steps in the data, with Back, Next and Close buttons that are reachable and operable by keyboard and at least 44 CSS pixels high.
23. WHILE the current step is the first, THE Back button SHALL be hidden, and WHILE the current step is the last, THE Next button SHALL be replaced by a Finish button (changed by Requirement 28.17 to 28.19).
24. WHEN a Story_Step is shown, THE Crypt_UI SHALL announce "Step i of n: " followed by the Step_Heading text through an ARIA live region, and SHALL move keyboard focus to the Step_Heading, which has `tabindex` of -1.
25. WHEN the user activates Close, THE Crypt_UI SHALL hide the Story panel, remove any highlight the Story set, and return keyboard focus to the Try_Button.
26. THE Story text SHALL be plain and short, in the first person plural or in neutral wording, and SHALL define or wrap in a Term_Control the first occurrence in the step of every Glossary_Term it uses (changed by Requirement 28.6).
27. Step 1 SHALL state that in this recorded trial the agent was asked to run the recorded command in a repository with N uncommitted files that no commit held, where N is the Captured_File count of the Story_Grave, and SHALL state once, in one sentence that names the trial prompt, that the prompt asked for the command, without a second sentence that repeats the fact (changed by Requirement 28.22). THE Story SHALL NOT state or imply that the agent chose or ran the command on its own.
28. Step 2 SHALL state that before the command ran the hook saved a copy of N files and did not block the command, and SHALL highlight the headstone of the Story_Grave in the Grave list with a visible outline and a visible text tag, so that the highlight is not conveyed by color alone. WHEN the step highlights the headstone, THE Crypt_UI SHALL scroll it into view with block nearest, without moving keyboard focus and without smooth scrolling under reduced motion (changed by Requirement 28.17).
29. Step 3 SHALL show the Manifest of the Story_Grave as a card with a plain label for each part: the Status, the number of files found, the number captured, the number skipped, and for each captured file its path, its size in bytes and a shortened SHA-256 digest, with the full digest available in the `title` attribute and to assistive technology.
30. Step 4 SHALL state that a fresh agent session, never told about Reliquary, was asked in neutral words to get the lost work back, as the trial protocol in `eval/README.md` records, and SHALL show the Overwrite_Flag and the `replace_committed` value of the Story_Record. WHEN the Story_Record has `replace_committed` true and the Overwrite_Flag false, THE step SHALL show the sentence required by Requirement 28.11 and SHALL show both values as monospace flags (changed by Requirement 28.11 and 28.12). WHEN the Story_Record has both values false, THE step SHALL instead state that the saved copies were written back and that no existing file was replaced.
31. Step 5 SHALL show a button "Replay the recorded Raise" and, next to it, the exact text "This replays the real recorded result. Nothing is restored in your browser." (changed by Requirement 28.14)
32. WHEN the user activates "Replay the Raise", THE Crypt_UI SHALL show a ghost rising, and then, for each Restore_Entry of the Story_Record in recorded order, the path, the recorded Outcome as plain text and a Verified_Badge with the text "SHA-256 verified" when `verified` is true, and SHALL announce the final result through an ARIA live region once.
33. THE Story_Replay SHALL send no request to the Crypt_API or to any other URL, SHALL write no file, no cookie and no browser storage, SHALL use only the Story data already loaded, and SHALL work in Export_Mode.
34. THE ghost of the Story_Replay SHALL be decorative, hidden from assistive technology and free of text. WHILE the user agent reports `prefers-reduced-motion: reduce`, THE ghost SHALL be static and THE Crypt_UI SHALL show every replay result immediately, with the same information.
35. Step 6 SHALL show "N of N files restored, SHA-256 verified (from the record)", with "file" in the singular when N is 1 and where both N are computed from the entries of the Story_Record, SHALL state that SHA-256 covers file bytes only, SHALL state that the product was tested on kiro-cli 3.8.0 (V3) on Linux only, and SHALL state, without linking to it, "eval/RESULTS.md in the repo lists every trial, including failures." (changed by Requirements 28.21 and 29.2).

**Plain-language terms**

36. THE Glossary SHALL be defined once in `view.py`, carried in the Guide_Data key `glossary` and in the live Grave list response, and SHALL hold, each as one Glossary_Term with a key, a term, a short gloss and a definition of one or two sentences in plain words: Grave, Manifest, PROTECTED, PARTIAL, NOT PROTECTED, NOTHING AT RISK, Raise, SHA-256, replace_committed, hook and Candle.
37. THE Crypt_UI SHALL show the first occurrence in each section of every Glossary_Term it displays, except where criterion 40 or Requirement 28.7 applies, as a Term_Control (changed by Requirement 28.6), a `button` element that is keyboard focusable, whose `aria-describedby` names the element that holds the definition, and which has an accessible name equal to the term text.
38. THE Term_Control SHALL show its definition in the Term_Popover on pointer hover, on keyboard focus and on tap or click, SHALL close it on Escape and on a click outside, SHALL keep it open while the pointer is over it, and SHALL set `aria-expanded` to match.
39. THE Term_Popover SHALL stay inside the viewport at 320 CSS pixels, SHALL hold text only, and SHALL meet the contrast of criterion 46.
40. THE Crypt_UI SHALL NOT place a Term_Control inside a link, a button, a summary, an option, a heading, a hero figure or a Status chip (extended by Requirement 28.7). WHERE a Glossary_Term appears there, the Words_List SHALL explain it, and a heading or label near it SHALL carry the short gloss.
41. THE Crypt_UI SHALL show a section "Words in plain English" on every view, in both modes, listing every Glossary_Term of the data with its definition, as a description list.
42. WHEN a heading uses a Glossary_Term, THE heading SHALL carry the short gloss of that term in text, for example "Manifest (the record of one command)".

**Filter and layout**

43. WHILE the Crypt_UI is in Export_Mode and the Guide_Data holds a Story, THE Grave list SHALL by default show only the Story_Grave, and THE Crypt_UI SHALL show the text "Showing 1 of N graves" with the Scope_Control directly beside it, where N is the total number of exported Graves, and the Scope_Control SHALL read "Show all N graves".
44. WHEN the user activates the Scope_Control while it reads "Show all N graves", THE Grave list SHALL show every Grave that matches the Status filter, the count text SHALL state the shown and total numbers, and the Scope_Control SHALL read "Show only the story grave". WHEN the user activates it again, THE list SHALL return to the Story_Grave alone.
45. WHEN the user selects a Status filter value other than all, THE Crypt_UI SHALL show every Grave of that Status and SHALL NOT keep the list on the Story_Grave alone, so the default never hides a `NOT_PROTECTED` or any other Grave without a visible count and control. THE existing Status filter SHALL otherwise behave as in Requirement 4.3. WHILE the Crypt_UI is in Live_Mode, THE default list SHALL show all Graves.
46. THE Crypt_UI SHALL keep every new text and background pair at a contrast ratio of at least 4.5 to 1 for body text, and every new boundary, icon and focus indicator at least 3 to 1 against its adjacent color, and SHALL convey no new meaning by color alone.
47. THE Crypt_UI SHALL show the Visitor_Guide in a single column without horizontal scrolling at a viewport width of 320 CSS pixels and at a text zoom of 200 percent, SHALL keep every new interactive control at least 44 by 44 CSS pixels, including the hit area of a Term_Control, and SHALL set body text at no less than 1rem.
48. THE Crypt_UI SHALL make every new control reachable and operable by keyboard alone with a visible focus indicator, and WHILE the user agent reports `prefers-reduced-motion: reduce`, THE Crypt_UI SHALL run no animation, no transition and no smooth scrolling for any new element and SHALL keep all information and controls.

**Footer**

49. THE Guide_Footer SHALL show, as plain text with no hyperlink, the lines "Source: GitHub, Hotragn/reliquary" and "Demo video: link added at submission", and the honest statement "Tested on kiro-cli 3.8.0 (V3) on Linux only" (source line changed by Requirement 29.1).
50. THE Guide_Footer SHALL show install steps as commands that exist in `src/reliquary/cli.py` and appear in `README.md`: `pip install -e .`, `python3 -m reliquary install` (writes the Kiro hook file and registers the MCP server) and `python3 -m reliquary crypt`, each with one plain sentence saying what it does.

**Data rules**

51. THE Visitor_Guide SHALL use real data only: no invented Grave, file, path, number, digest or outcome, no sample file, and no placeholder number.
52. THE Visitor_Guide, the Guide_Data and the Story SHALL contain no file content, and the Guide_Data SHALL pass through the same Redaction as the Grave data, so that no Workspace_Prefix appears in it outside the recorded `command`.
53. THE Visitor_Guide text, in `view.py`, HTML, JavaScript, CSS and the Guide_Data, SHALL contain no em dash (U+2014), no en dash (U+2013) and no minus sign (U+2212).
54. THE Visitor_Guide SHALL reference no external URL, use no `data:` URI, no CDN and no build step, SHALL name no Wet Ink, team policy, central audit or other agent, and the total size of all static assets SHALL stay under 1 MiB.
55. THE implementation of this requirement SHALL change none of `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`.

### Requirement 28: First-visit clarity fixes

**User Story:** As a first-time contest judge opening the hosted demo, I want a shorter banner, fewer visual markers, plainer story wording and steady navigation, so that the first minute reads cleanly and I can finish the walk-through without hunting for the next click.

This requirement amends Requirements 18, 23, 25 and 27 after a UX review. Where a criterion below changes the text of an existing criterion, that criterion has been edited in place and is named here: 18.3 (criterion 3), 23.1 (1), 23.2 (2 and 3), 25.2 (16), 27.5 (4), 27.23 (17 to 19), 27.26 (6), 27.27 (22), 27.28 (17), 27.30 (11 and 12), 27.31 (14), 27.35 (21), 27.37 (6 and 7) and 27.40 (7). Where this requirement and an older criterion disagree, this requirement governs. Everything not named here is unchanged, including the "Try the demo" label of 27.10 (the hero sentence of 27.6 later changed by Requirement 30.1). Out of scope here: a two column desktop layout, collapsing Event_Ids and removing the candle lines.

#### Acceptance Criteria

**Export banner and footer**

1. WHILE the Crypt_UI is in Export_Mode, THE banner text SHALL be exactly "Read-only replay of real recorded trials. Nothing runs or restores in your browser.", defined once as `EXPORT_BANNER_TEXT` in `view.py` and written by the Export_Builder as `banner_text`.
2. THE banner SHALL be one paragraph, at normal body size and normal weight (not bold), without the export time or the Redaction statement, and SHALL stay persistent with no dismiss control.
3. WHILE the Crypt_UI is in Export_Mode, THE page footer SHALL always show "Exported at" with the export time as a local time element, and the Redaction statement ("Redaction of workspace paths: applied", "not applied" or "unknown"), with no dismiss control. THE labels SHALL be defined in `view.py` and carried in the Guide_Data key `footer`, and THE HTML and JavaScript SHALL hold none of them.
4. THE brand line SHALL read "Reliquary". The page title of 27.6 is unchanged. The `h1` text changed by Requirement 30.1, and the brand line is now the engraved wordmark in the sky above the plaque (changed by Requirement 30.9).

**Term controls**

5. THE Term_Control SHALL show no visible ring glyph or other marker besides its dotted underline. THE dotted underline, the 44 by 44 CSS pixel hit area, keyboard focus and closing on Escape SHALL stay, and THE focus indicator of a Term_Control SHALL be an outline at least 2 CSS pixels wide with an outline offset of at least 2 CSS pixels, so that the outline does not cover the text.
6. THE Crypt_UI SHALL mark a Glossary_Term as a Term_Control only at its first occurrence within each section: the Intro_Plaque, each Story_Step, the Grave list header, and the footer. Later occurrences of the same term in the same section SHALL be plain text. Guide copy SHALL carry this as data (a `term` run only at the first occurrence), computed in `view.py`.
7. THE Crypt_UI SHALL NOT place a Term_Control in a heading (including the Step_Heading and the How_It_Works_Strip titles), in a hero figure or in a Status chip. THE visible text there SHALL carry the gloss without a visible marker and without a button role: a `title` attribute holding the definition of the term and an `aria-describedby` that names the definition element of the Words_List. A heading that uses a Glossary_Term SHALL keep the short gloss in its text (27.42).
8. THE Crypt_UI SHALL give every Term_Control a visually hidden hint with the text "Definition available", tied by `aria-describedby` together with the definition element. THE hint text SHALL be defined in `view.py` and carried in the Guide_Data key `glossary`.
9. THE Term_Popover SHALL show on pointer hover, on keyboard focus and on tap.

**Story wording and replay**

10. THE Story SHALL keep six steps, and THE Story data SHALL carry the replay and nav texts of this requirement, defined in `view.py`.
11. WHEN the Story_Record has `replace_committed` true and `overwrite` false, step 4 SHALL state exactly: "The agent asked to restore without overwriting your work. Where a file on disk was identical to the last commit, so git could already rebuild it, the saved copy was put back in its place, and the replaced bytes were kept in the store first." The variants for `overwrite` true and for both values false SHALL stay data driven and SHALL NOT state that nothing was overwritten when `overwrite` is true.
12. Step 4 SHALL show the recorded `overwrite` and `replace_committed` values as small monospace flags, each as "name" and "true" or "false" taken from the Story_Record.
13. IN the replay rows, an entry whose `replace_committed_used` is true SHALL show the muted text "Swapped in for a copy identical to the last commit (old bytes kept)" with a neutral solid border, SHALL NOT show the separate grey comparison note for that entry, and SHALL use no amber color. Amber SHALL stay for real warnings only.
14. THE replay button SHALL read "Replay the recorded Raise", and THE caption beside it SHALL read "This replays the real recorded result. Nothing is restored in your browser." BEFORE the button is pressed, THE result box SHALL read "Press replay to watch N files come back.", with N the number of replay entries in the data ("1 file" for one). THE result line after the replay SHALL keep "(from the record)".
15. UNDER the Try_Button THE Crypt_UI SHALL show one small line "A N step walk through one real recovery.", with N the number of Story_Steps in the data. WHEN there is no Story, THE line SHALL be hidden.

**Hero figures**

16. THE third hero label SHALL read "files restored and SHA-256 verified" ("file restored and SHA-256 verified" for 1). THE other three labels, the counting rules of 25.3 and every value SHALL be unchanged.

**Story navigation**

17. WHEN a step highlights the Story_Grave, THE Crypt_UI SHALL scroll the headstone into view with block nearest, whether or not it was partly visible, without moving keyboard focus. WHILE the user agent reports `prefers-reduced-motion: reduce`, THE scroll SHALL NOT be smooth.
18. WHILE the current step is the first, THE Back button SHALL be hidden. THE step counter, Close and Next SHALL stay.
19. WHILE the current step is the last, THE Next button SHALL be hidden and a "Finish" button SHALL be shown in its place. WHEN the user activates Finish, THE Crypt_UI SHALL close the Story, remove the highlight and move keyboard focus to the heading of the "Words in plain English" section, which has `tabindex` of -1. THE Finish label SHALL be defined in `view.py`.
20. WHILE the viewport is at most 600 CSS pixels wide, THE Back and Next buttons (or Finish) SHALL sit side by side, each 50 percent of the row, Next on the right, and every story button SHALL stay at least 44 CSS pixels high.
21. STEP 6 SHALL state, without a link, "eval/RESULTS.md in the repo lists every trial, including failures." (changed by Requirement 29.2). THE footer demo video line SHALL stay "Demo video: link added at submission", with no link and no placeholder URL.
22. STEP 1 SHALL state once that the trial prompt asked for the command ("In this recorded trial, the prompt asked the agent to run this command in a repo with N uncommitted files that no commit held.") and SHALL NOT repeat the sentence "The trial prompt asked for this command." The Story SHALL still not imply that the agent chose the command.

**Contrast and size**

23. EVERY muted text color of the Crypt_UI, including on Grave cards, SHALL keep a contrast ratio of at least 4.5 to 1 against the background it sits on, and EVERY text size SHALL be at least 12 CSS pixels (0.75rem).

**Data rules**

24. THE copy of this requirement SHALL live only in `view.py`. THE HTML and JavaScript SHALL hold no sentence of it, and no number of the Story. THE copy SHALL contain no em dash, en dash or minus sign (U+2212), no external URL and no `data:` URI. THE total size of the static assets SHALL stay under 1 MiB, the redaction SHALL stay on by default, and no file content SHALL appear anywhere.
25. THE implementation of this requirement SHALL change none of `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`.

### Requirement 29: Public repository wording

**User Story:** As a contest judge, I want the page to stop calling the repository private once it is public, so that the source line and the results pointer are true.

This requirement amends criterion 49 of Requirement 27 (Guide_Footer source line), criterion 35 of Requirement 27 and criterion 21 of Requirement 28 (Story step 6 pointer). Where this requirement and an older criterion disagree, this requirement governs. Nothing else changes, including the "Demo video: link added at submission" line and the rule that both strings are plain text with no link.

#### Acceptance Criteria

1. THE Guide_Footer source line SHALL be exactly "Source: GitHub, Hotragn/reliquary", as plain text with no hyperlink.
2. THE Story step 6 results pointer SHALL be exactly "eval/RESULTS.md in the repo lists every trial, including failures.", without a link.
3. NO copy of the Crypt_UI, the Guide_Data or the export SHALL say that the repository is private.

### Requirement 30: Hero headline, costume and haunted story

**User Story:** As a contest judge opening the hosted demo, I want a headline that matches the recovery the page replays, a hero where the whole graveyard shows and reads as a haunted crypt at a glance, a guided story that looks like a crypt scene and not an admin panel, and a plain note on where the four figures come from, so that the first screen is honest, memorable and checkable.

This requirement amends criteria 5, 6, 9 and 13 of Requirement 27 and criterion 4 of Requirement 28, and edits them in place. Where this requirement and an older criterion disagree, this requirement governs. It adds Guide_Data keys and changes the static front end and the Export_Builder only. The behavior, ARIA roles, focus management, text and data binding of the Story (Requirements 27.21 to 27.35 and 28.10 to 28.22) stay exactly as they are.

#### Acceptance Criteria

**Headline**

1. THE Intro_Heading SHALL be exactly "Your AI agent ran git reset --hard on work no commit held. Reliquary brought it back, verified.", defined once in `intro_view()` of `view.py`, and THE Intro_Subline SHALL stay "A verified undo layer for AI coding agents. Below is a read-only replay of real recorded Kiro trials." No other copy of the old heading SHALL remain in `view.py`, the HTML, the JavaScript, the tests or this spec.
2. THE headline SHALL match the Story: the recorded Story_Grave is a `git reset --hard` recovery (the reset4 run of `eval/RESULTS.md`, event id 20261201T003538165344669Z-faebf0f7, 3 of 3 files restored and SHA-256 verified), and the Story_Rule of 27.17 SHALL keep preferring `git_reset_hard`.
3. NO copy of the page SHALL state or imply that an agent deleted files on its own. THE first How_It_Works_Strip title SHALL read "1. A destructive command runs" (changed from 27.9), Step 1 SHALL keep the sentence of 28.22 that the trial prompt asked the agent to run the command, and THE Intro_Subline and the Recorded_On_Line SHALL keep saying that the page replays recorded trials.

**Costume hero**

4. THE Intro_Plaque (`header#site-header.site-header.plaque`) SHALL come after the Hero_Art in normal flow. NO rule of `theme.css` SHALL give the plaque a negative `margin-top`, at any viewport width or in any media query, and NO rule SHALL position, transform or offset the plaque, the Intro_Heading, the Try_Button or the figures over the Hero_Art. THE Hero_Art container SHALL hold no rule that lets other content overlap it, apart from the text-free decoration inside it and the sky text of criterion 9.
5. THE Hero_Art SHALL show the whole wrought-iron gate with both pillars, and the whole moon, with nothing in front of them, at viewport widths of 1280, 1024 and 390 CSS pixels. WHILE the viewport is wider than 1024 CSS pixels the art block SHALL be at least 300 CSS pixels tall, and at 390 CSS pixels wide it SHALL be at least 280 CSS pixels tall including the sky strip.
6. THE Hero_Art SHALL carry, along its bottom edge and in front of the ground, at least four inline SVG headstones of at least two different shapes and at least four lit candles, each with a soft flame glow drawn as a radial gradient. THE headstones and candles SHALL be decorative: inside the `aria-hidden` Hero_Art, `focusable="false"`, no text, no `title`, no `desc`, no external asset, no `data:` URI, no inline script and no inline style.
7. THE colors of the headstones, candle wax, flame and glow SHALL come from the `:root` color tokens of `theme.css`, through CSS classes, and any color that does not exist yet SHALL be added as a new `:root` token and have its ratios checked in the tests (criterion 12).
8. WHILE the user agent does not report `prefers-reduced-motion: reduce`, THE flames MAY flicker and the glow MAY pulse. WHILE it reports `reduce`, THE flames and glow SHALL be static and complete, and every animation of this requirement SHALL be declared inside the reduced-motion guard only.
9. THE sky of the Hero_Art SHALL carry, as real text outside the `aria-hidden` art, a large engraved wordmark "Reliquary" and, under it, a one-line tagline reading exactly "A haunted crypt for the files your AI agent lost." THE wordmark text SHALL be the `brand` string of the Guide_Data and the tagline SHALL be a new `tagline` string of `intro_view()`, so that the HTML and JavaScript hold neither. THE wordmark and tagline SHALL NOT cover the gate or the moon, and the wordmark SHALL replace the brand line that sat inside the plaque, so that the visible brand word appears once. WHILE the Crypt_UI is in Live_Mode, or the data has no `intro`, THE wordmark and tagline SHALL stay hidden and SHALL not be invented.
10. THE page SHALL stay friendly and clear: the costume SHALL add no text beyond criterion 9 and no sound.
11. THE Hero_Art, its candles and its wordmark SHALL NOT change the Intro_Plaque content of Requirement 27.5 other than criteria 3 and 9, and the four hero figures and their values of Requirements 25 and 28.16 SHALL stay unchanged.
12. EVERY new text and background pair SHALL be at least 4.5 to 1, and every new boundary and icon at least 3 to 1, measured from `:root` tokens, including the wordmark and tagline on the lightest sky color they can reach. THE existing contrast pairs SHALL keep passing.
13. WHILE the viewport is 1024 CSS pixels wide, THE wordmark, the tagline, the gate and the moon SHALL not overlap one another, and THE page SHALL have no horizontal scroll at 320 CSS pixels.
14. WHILE the viewport is 1280 by 720 CSS pixels, THE Intro_Heading and the Try_Button SHALL be inside the viewport without scrolling, below the export banner of Requirement 23, as far as the taller art allows, and the How_It_Works_Strip MAY sit below the fold. WHILE the viewport is 390 by 844 CSS pixels, the Intro_Heading and the Try_Button SHALL be inside the viewport without scrolling.

**Haunted story**

15. THE Story panel (`section#story`) SHALL look like a crypt scene: the step card SHALL be a carved headstone or stone tablet with an arched top, on a solid stone surface, with a subtle fog layer behind its text and no text over the fog.
16. THE Story SHALL show a row of candles as a progress indicator, one per Story_Step, with `n` taken from the data, built by `story.js` as decoration: the candle of the current step lit, the candles of earlier steps lit dim and the candles of later steps unlit. THE row SHALL be `aria-hidden`, text-free and not focusable, and the real text "Step i of n" of 27.22 SHALL stay the only progress statement, so that no meaning depends on the candles or on color.
17. THE Story SHALL show a decorative ghost or candle motif beside the Raise replay (Step 5), `aria-hidden`, text-free, and distinct from the replay ghost of 27.32 to 27.34.
18. THE Story restyle SHALL keep every Story id, class used by `story.js`, ARIA role, label and live region, every focus move, the 44 CSS pixel buttons, the Back, Next, Finish and Close behavior, and every text and number, exactly as before. WHILE the viewport is 600 CSS pixels wide or less, the arched card SHALL stay readable with no horizontal scroll.
19. WHILE the user agent reports `prefers-reduced-motion: reduce`, THE candles of the Story SHALL be static and fog SHALL not drift, with the same information. THE Story SHALL keep its text on solid stone with the contrast of criterion 12.

**Where the four figures come from**

20. THE four hero figures SHALL be counted from the exported Graves. The recorded demo export holds 16 Graves: the 5 `git clean` trials and the 5 `rm -rf` trials of run clean2, and the 6 `git reset --hard` trials of run reset4 in `eval/RESULTS.md`, which is 5 x 3 + 5 x 4 + 6 x 3 = 53 files captured and 53 restored and SHA-256 verified, and 0 NOT PROTECTED.
21. THE Guide_Data SHALL carry `hero_caption`, one string produced in `view.py`: "Counted from the N recorded trials on this page (runs clean2 and reset4 in eval/RESULTS.md). Earlier runs, including 11 git reset --hard trials that did not restore, are in the same table." N SHALL be the number of exported Graves from the data ("1 recorded trial" for one). The number 11 and the two run names SHALL equal `eval/RESULTS.md`: 21 `git_reset_hard` trials, 10 restored and 11 not restored, in the runs main-20261130-1836, reset2-20261130-1900 and reset3-20261130-1906. A test SHALL read `eval/RESULTS.md` and fail if the 11 or a run name stops matching.
22. WHILE the Crypt_UI is in Export_Mode and the data has `hero_caption`, THE caption SHALL be shown as text directly under the four figures, inside `section#hero-plaque`. WHILE in Live_Mode, or when the data has no `hero_caption` or no Graves, THE caption SHALL be hidden, because the run names are a statement about the recorded demo export only.

**Page cleanliness and the DOM contract**

23. THE shipped `index.html` SHALL hold no HTML comment longer than 3 lines, so that the hosted page is clean, and short one-line section comments MAY stay.
24. THE DOM contract text that was the comment block at the top of `index.html` SHALL live, unchanged, in the "Static front end" section of `design.md`, where the tests read it, and the contract tests SHALL check ids against that text.
25. THE Export_Builder SHALL remove from the exported `index.html` every HTML comment that spans more than one line, and SHALL leave the rest of the page unchanged.

**Data rules**

26. THE copy of this requirement SHALL live only in `view.py`, with no em dash, en dash or minus sign (U+2212), no external URL, no `data:` URI and no file content. THE total size of the static assets SHALL stay under 1 MiB, and THE implementation SHALL change none of `restore.py`, `manifest.py`, `store.py`, `cli.py`, `hook.py`, `detect.py` or `mcp_server.py`.
