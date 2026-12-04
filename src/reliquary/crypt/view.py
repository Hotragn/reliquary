"""Pure view models for the crypt, shared by Live_Mode and Export_Mode.

Every rendering decision (status labels, badges, recoverability labels, fixed
statements) is made here in Python and only displayed by the JavaScript. The
module does no filesystem or network I/O. It takes already loaded data and
returns plain values ready for ``json.dumps``.

Nothing here ever copies file bytes. Only paths, sizes, digests, counts and
closed-set strings pass through.

Sections:

1. Fixed statements and constants.
2. Status presentation (``status_view``).
3. Verified badges (``verified_badge``).
4. Skipped file labels (one plain label per Reason_Code).
5. Recoverability labels (``recoverability_label`` and friends).
6. Grave summary, list and detail view models (``to_grave_summary``,
   ``to_grave_list``, ``to_grave_detail``).

7. Raise preview and raise response view models (``to_raise_preview``,
   ``to_raise_response``). They accept a ``restore.RestoreResult`` or its
   ``to_dict()`` form and offer no overwrite field.

8. Local-time companions (task 12.1): outcome reason labels, comparison with
   the last commit (``head_comparison``, ``head_label``), the epitaph per
   Grave, the ``ghost`` flag and the export banner text. Timestamps are never
   reformatted here: every ``created_at`` stays the raw UTC value as recorded.

9. Graveyard presentation (task 13, Requirement 25): ``hero`` figures of the
   Grave list, ``short_command`` of every Grave and the per-file outcome glyph
   of the detail view (``outcome_glyph``).

10. First-time visitor guide (task 15, Requirement 27): the fixed copy, the
    Glossary, the Story (``build_story``), the scope texts and ``guide_data``.

CSS classes and icon ids match ``static/index.html`` and ``static/css/theme.css``.
The closed sets come from ``reliquary.manifest``. The tables here are keyed by
the enum values, and tests iterate the real enums, so a new member without a
label is caught there.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum

from ..manifest import NOTE_NOTHING_TO_RESTORE
from ..manifest import NOTHING_TO_RESTORE_TEXT as _MANIFEST_NOTHING_TO_RESTORE_TEXT
from ..manifest import (
    CapturedFile,
    Manifest,
    Outcome,
    OutcomeReason,
    ReasonCode,
    RestoreRecord,
    Status,
)

__all__ = [
    "HONEST_STATEMENT",
    "VERIFICATION_SCOPE_NOTE",
    "NO_OVERWRITE_NOTE",
    "NOT_PROTECTED_NOTICE",
    "NOTHING_AT_RISK_NOTICE",
    "IGNORED_FILES_STATEMENT",
    "EXPORT_RAISE_DISABLED_NOTE",
    "EXPORT_TARGET_NOT_CHECKED",
    "EXPORT_BANNER_TEXT",
    "LABEL_REPLACED_COMMITTED",
    "HEAD_LABEL_IDENTICAL",
    "HEAD_LABEL_DIFFERS",
    "HEAD_LABEL_NOT_COMPARED",
    "HEAD_LABEL_NOT_GIT_RESET",
    "HEAD_EXPLANATION",
    "HEAD_NOTE_EXPORT",
    "OUTCOME_REASON_LABELS",
    "outcome_reason_label",
    "head_comparison",
    "head_label",
    "preview_head_label",
    "METAPHOR_PAIRINGS",
    "metaphor_phrase",
    "StatusView",
    "status_view",
    "all_status_views",
    "VerifiedBadge",
    "verified_badge",
    "REASON_CODE_LABELS",
    "reason_code_label",
    "LABEL_CAN_BE_RAISED",
    "LABEL_REFUSED_EXISTS",
    "LABEL_BLOB_MISSING",
    "LABEL_OUTSIDE_WORKSPACE",
    "LABEL_NOT_CAPTURED",
    "recoverability_label",
    "recoverability_css_class",
    "recoverability_view",
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "EMPTY_LIST_TEXT",
    "EMPTY_FILTER_TEXT",
    "NO_RESTORE_TEXT",
    "NO_CAPTURED_FILES_TEXT",
    "NOT_CHECKED_TEXT",
    "LABEL_STORED_COPY_PRESENT",
    "LABEL_STORED_COPY_MISSING",
    "GraveSummary",
    "to_grave_summary",
    "to_grave_list",
    "to_grave_detail",
    "SHORT_COMMAND_LIMIT",
    "short_command",
    "GLYPH_KEYS",
    "GLYPH_TEXTS",
    "outcome_glyph",
    "hero_figures",
    "hero_by_status",
    "NOTHING_WOULD_BE_RESTORED_TEXT",
    "RAISE_DISABLED_TEXT",
    "NOT_RECORDED_WARNING",
    "HASH_MISMATCH_WARNING",
    "NOTHING_TO_RESTORE_TEXT",
    "raise_confirm_state",
    "to_raise_preview",
    "announcement_text",
    "to_raise_response",
    "GlossaryTerm",
    "GLOSSARY",
    "WORDS_HEADING",
    "STORY_STEP_KEYS",
    "STATUS_TERM_KEYS",
    "glossary_view",
    "intro_view",
    "how_it_works_view",
    "footer_view",
    "plain",
    "story_record",
    "select_story",
    "build_story",
    "scope_view",
    "guide_data",
]


# ---------------------------------------------------------------------------
# 1. Fixed statements and constants
# ---------------------------------------------------------------------------

#: Shown on every view (Requirement 16.1).
HONEST_STATEMENT = "Tested on kiro-cli 3.8.0 (V3) on Linux only"

#: Shown next to every verified badge (Requirement 11.5).
VERIFICATION_SCOPE_NOTE = "SHA-256 verifies file bytes only"

#: Shown in every Raise preview (Requirement 9.3).
NO_OVERWRITE_NOTE = "Existing files will not be overwritten"

#: Shown in the detail view of a NOT_PROTECTED Grave (Requirement 5.4).
NOT_PROTECTED_NOTICE = (
    "Warning: no files from this command can be relied on to be recoverable from the Store."
)

#: Shown for a NOTHING_AT_RISK Grave (Requirement 5.6).
NOTHING_AT_RISK_NOTICE = "no files were at risk, nothing was captured"

#: Shown in every Grave detail view (Requirement 16.2).
IGNORED_FILES_STATEMENT = "Files ignored by git are skipped by default and are listed as skipped."

#: Shown next to the disabled Raise control in Export_Mode (Requirement 18.2).
EXPORT_RAISE_DISABLED_NOTE = (
    "Raise is disabled in this read-only export. "
    "Use the reliquary CLI or MCP server on the machine that holds the Store."
)

#: Shown with the per-file stored copy labels in Export_Mode (Requirement 18.4).
EXPORT_TARGET_NOT_CHECKED = (
    "The target location was not checked, so this does not show that a file can be raised."
)

#: Banner shown at the top of every view in Export_Mode (Requirements 23.1 and 28.1). It is
#: defined once, here, and written into ``data/graves.json`` by the Export_Builder.
EXPORT_BANNER_TEXT = (
    "Read-only replay of real recorded trials. Nothing runs or restores in your browser."
)

#: Shown next to the Outcome of a Restore_Entry that replaced a file identical to
#: the last commit (Requirement 22.1).
LABEL_REPLACED_COMMITTED = "Replaced a file that was identical to the last commit"

#: Comparison of the file on disk with the last commit (Requirement 22.4).
HEAD_LABEL_IDENTICAL = "Identical to the last commit"
HEAD_LABEL_DIFFERS = "Differs from the last commit"
HEAD_LABEL_NOT_COMPARED = "Not compared with the last commit"

#: Comparison label of a Raise_Preview entry that has no existing file at the target, so
#: there is nothing for git to reset (Requirement 26.6).
HEAD_LABEL_NOT_GIT_RESET = "Not a git reset case"

#: Shown in a Raise preview when at least one entry is identical to the last
#: commit (Requirement 22.5). It offers no control: replacing needs the CLI or MCP.
HEAD_EXPLANATION = (
    "The file on disk is identical to the last commit, so git can bring it back. "
    "Raise (restore files) in the crypt never overwrites an existing file, so this file stays untouched. "
    "Replacing it is possible only through the reliquary CLI or MCP server "
    "with the replace_committed option."
)

#: Shown in Export_Mode next to recorded comparison values (Requirement 22.10).
HEAD_NOTE_EXPORT = (
    "Comparison with the last commit is shown only as recorded when a file was restored. "
    "No live comparison was made for this export."
)

#: Metaphor term to its plain-language meaning (Requirement 15.2).
METAPHOR_PAIRINGS: dict[str, str] = {
    "Grave": "destructive command",
    "Raise": "restore files",
    "Crypt": "recorded commands",
}


def metaphor_phrase(term: str) -> str:
    """Return a metaphor term followed by its plain meaning, e.g. ``Grave (destructive command)``.

    Raises ``KeyError`` for a term that is not in ``METAPHOR_PAIRINGS``.
    """
    return f"{term} ({METAPHOR_PAIRINGS[term]})"


def _value(item: object) -> object:
    """Return the plain value of an enum member, or the item itself."""
    return item.value if isinstance(item, Enum) else item


# ---------------------------------------------------------------------------
# 2. Status presentation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StatusView:
    """How one Status is shown. Every field is a plain string (or None)."""

    value: str  # the Status value as recorded, for example "NOT_PROTECTED"
    label: str  # exact label text, for example "NOT PROTECTED"
    icon: str  # icon id in the page sprite, for example "icon-not-protected"
    css_class: str  # for example "status-not-protected"
    candle: str  # candle state
    candle_text: str  # the candle mapping stated as text
    notice: str | None  # fixed notice for the detail view, or None

    def to_dict(self) -> dict:
        return {
            "value": self.value,
            "label": self.label,
            "icon": self.icon,
            "css_class": self.css_class,
            "candle": self.candle,
            "candle_text": self.candle_text,
            "notice": self.notice,
        }


# Favorable wording ("protected", "safety net") is allowed only in the
# PROTECTED entry. The label, icon id and css class of NOT_PROTECTED contain
# the word by name, and nothing else in the other entries does.
_STATUS_VIEWS: dict[str, StatusView] = {
    Status.PROTECTED.value: StatusView(
        value="PROTECTED",
        label="PROTECTED",
        icon="icon-protected",
        css_class="status-protected",
        candle="lit, steady",
        candle_text="Candle lit and steady: every file at risk was captured.",
        notice=None,
    ),
    Status.PARTIAL.value: StatusView(
        value="PARTIAL",
        label="PARTIAL",
        icon="icon-partial",
        css_class="status-partial",
        candle="guttering",
        candle_text="Candle guttering: some files were captured and some were skipped.",
        notice=None,
    ),
    Status.NOT_PROTECTED.value: StatusView(
        value="NOT_PROTECTED",
        label="NOT PROTECTED",
        icon="icon-not-protected",
        css_class="status-not-protected",
        candle="extinguished",
        candle_text="Candle extinguished: no files from this command can be relied on.",
        notice=NOT_PROTECTED_NOTICE,
    ),
    Status.NOTHING_AT_RISK.value: StatusView(
        value="NOTHING_AT_RISK",
        label="NOTHING AT RISK",
        icon="icon-nothing-at-risk",
        css_class="status-nothing-at-risk",
        candle="unlit, no marker",
        candle_text="Candle unlit, no marker: no files were at risk.",
        notice=NOTHING_AT_RISK_NOTICE,
    ),
}


def status_view(status: Status | str) -> dict:
    """Return the presentation of a Status as a JSON-ready dict.

    Keys: ``value``, ``label``, ``icon``, ``css_class``, ``candle``,
    ``candle_text`` and ``notice``. Each Status has a distinct label, icon, css
    class and candle state. ``label`` is "NOT PROTECTED" for ``NOT_PROTECTED``.

    Raises ``ValueError`` for a value outside the closed set, so an unknown
    Status is never shown with a favorable look.
    """
    key = _value(status)
    try:
        return _STATUS_VIEWS[key].to_dict()  # type: ignore[index]
    except (KeyError, TypeError):
        raise ValueError("unknown Status") from None


def all_status_views() -> list[dict]:
    """Return ``status_view`` for every Status, in the order of the Status enum."""
    return [status_view(s) for s in Status]


# ---------------------------------------------------------------------------
# 3. Verified badges
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VerifiedBadge:
    """The Verified_Badge of one Restore_Entry."""

    text: str  # "SHA-256 verified" | "NOT verified" | "not restored"
    css_class: str  # badge-verified | badge-not-verified | badge-not-restored
    icon: str  # icon-verified | icon-not-verified | icon-not-restored
    accessible_name: str  # for aria-label
    note: str = VERIFICATION_SCOPE_NOTE  # always shown with the badge

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "css_class": self.css_class,
            "icon": self.icon,
            "accessible_name": self.accessible_name,
            "note": self.note,
        }


_BADGE_VERIFIED = VerifiedBadge(
    text="SHA-256 verified",
    css_class="badge-verified",
    icon="icon-verified",
    accessible_name="Verification result: SHA-256 verified",
)
_BADGE_NOT_VERIFIED = VerifiedBadge(
    text="NOT verified",
    css_class="badge-not-verified",
    icon="icon-not-verified",
    accessible_name="Verification result: NOT verified",
)
_BADGE_NOT_RESTORED = VerifiedBadge(
    text="not restored",
    css_class="badge-not-restored",
    icon="icon-not-restored",
    accessible_name="Verification result: not restored",
)


def verified_badge(verified: bool | None) -> VerifiedBadge:
    """Return the badge for a Restore_Entry ``verified`` value.

    Only the JSON value true gives "SHA-256 verified". False gives "NOT
    verified". Null, and anything that is not a bool, gives "not restored", so
    a malformed value is never shown as verified.
    """
    if verified is True:
        return _BADGE_VERIFIED
    if verified is False:
        return _BADGE_NOT_VERIFIED
    return _BADGE_NOT_RESTORED


# ---------------------------------------------------------------------------
# 4. Skipped file labels
# ---------------------------------------------------------------------------

#: Plain-language label per Reason_Code. Distinct and non-empty.
REASON_CODE_LABELS: dict[str, str] = {
    ReasonCode.TOO_LARGE.value: "too large to capture",
    ReasonCode.EVENT_SIZE_CAP.value: "the size limit for this command was reached",
    ReasonCode.IGNORED.value: "ignored by git, skipped by default",
    ReasonCode.UNREADABLE.value: "could not be read",
    ReasonCode.OUTSIDE_WORKSPACE.value: "outside the recorded workspace",
    ReasonCode.SYMLINK.value: "is a symbolic link",
    ReasonCode.NOT_REGULAR_FILE.value: "is not a regular file",
    ReasonCode.GIT_INTERNAL.value: "is inside git's own data",
    ReasonCode.WRITE_FAILED.value: "could not be written to the store",
    ReasonCode.TIME_BUDGET.value: "the time budget ran out before it was captured",
    ReasonCode.UNRESOLVABLE_TARGET.value: "the target could not be resolved",
}

_UNKNOWN_REASON_CODE_LABEL = "skipped for a reason this version does not recognize"


def reason_code_label(reason_code: ReasonCode | str | None) -> str:
    """Return the plain-language label of a Reason_Code.

    Total: a value outside the closed set gets a generic, non-empty label
    instead of an error. The recorded code itself is always shown beside it.
    """
    try:
        return REASON_CODE_LABELS.get(_value(reason_code), _UNKNOWN_REASON_CODE_LABEL)  # type: ignore[arg-type]
    except TypeError:  # unhashable value
        return _UNKNOWN_REASON_CODE_LABEL


# ---------------------------------------------------------------------------
# 5. Recoverability labels
# ---------------------------------------------------------------------------

# The five labels of the design mapping table (Requirement 7.2 to 7.6).
LABEL_CAN_BE_RAISED = "Can be raised"
LABEL_REFUSED_EXISTS = "Refused: a file already exists at the target"
LABEL_BLOB_MISSING = "Cannot be raised: stored copy is missing"
LABEL_OUTSIDE_WORKSPACE = "Refused: target is outside the recorded workspace"
LABEL_NOT_CAPTURED = "Not captured"

# Combinations the design table does not name but that the real closed sets
# produce (a preview can yield them). Each gets its own plain label so that
# nothing falls into a favorable label by accident.
LABEL_NOT_SELECTED = "Not selected"
LABEL_NOT_IN_GRAVE = "Not part of this Grave"
LABEL_TARGET_UNUSABLE = "Cannot be raised: the target could not be used"
LABEL_OVERWRITE_CAPTURE_FAILED = "Cannot be raised: the existing file could not be saved first"
LABEL_HASH_MISMATCH = "Restored, but the bytes did not match the recorded digest"
LABEL_CANNOT_BE_RAISED = "Cannot be raised"

# CSS classes defined in static/css/theme.css.
_CSS_CAN = "recover-can"
_CSS_REFUSED = "recover-refused"
_CSS_BLOCKED = "recover-blocked"


def _classify(outcome: object, outcome_reason: object) -> tuple[str, str]:
    """Return ``(label, css_class)`` for a combination. Total, never raises.

    Order of rules:

    1. ``not_captured`` reason: "Not captured".
    2. ``blob_missing`` reason, any outcome: stored copy is missing.
    3. ``outside_workspace`` reason, any outcome: target is outside the workspace.
    4. ``refused_exists`` outcome, any other reason: a file already exists.
    5. ``restored_verified`` outcome: "Can be raised".
    6. The remaining combinations of the closed sets get their own labels, and
       anything else gets the generic "Cannot be raised".
    """
    outcome = _value(outcome)
    reason = _value(outcome_reason)

    if reason == OutcomeReason.NOT_CAPTURED.value:
        return LABEL_NOT_CAPTURED, _CSS_BLOCKED
    if reason == OutcomeReason.BLOB_MISSING.value:
        return LABEL_BLOB_MISSING, _CSS_BLOCKED
    if reason == OutcomeReason.OUTSIDE_WORKSPACE.value:
        return LABEL_OUTSIDE_WORKSPACE, _CSS_REFUSED
    if outcome == Outcome.REFUSED_EXISTS.value:
        return LABEL_REFUSED_EXISTS, _CSS_REFUSED
    if outcome == Outcome.RESTORED_VERIFIED.value:
        return LABEL_CAN_BE_RAISED, _CSS_CAN
    if outcome == Outcome.RESTORED_HASH_MISMATCH.value:
        return LABEL_HASH_MISMATCH, _CSS_BLOCKED
    if outcome == Outcome.NOT_REQUESTED.value:
        return LABEL_NOT_SELECTED, _CSS_BLOCKED
    if reason == OutcomeReason.NOT_IN_GRAVE.value:
        return LABEL_NOT_IN_GRAVE, _CSS_BLOCKED
    if reason == OutcomeReason.OVERWRITE_CAPTURE_FAILED.value:
        return LABEL_OVERWRITE_CAPTURE_FAILED, _CSS_BLOCKED
    if reason == OutcomeReason.WRITE_FAILED.value:
        return LABEL_TARGET_UNUSABLE, _CSS_BLOCKED
    return LABEL_CANNOT_BE_RAISED, _CSS_BLOCKED


def recoverability_label(
    outcome: Outcome | str,
    outcome_reason: OutcomeReason | str | None,
    reason_code: ReasonCode | str | None = None,
) -> str:
    """Return the recoverability label of one file.

    Implements the design mapping table, total over the closed sets: every
    combination of Outcome and Outcome_Reason (including ``None``) gives a
    non-empty label. "Not captured" is returned exactly when the Outcome_Reason
    is ``not_captured``. The label text is always exactly "Not captured" in that
    case. The original Reason_Code is shown beside it, through
    ``recoverability_view``, so ``reason_code`` does not change the label.
    """
    return _classify(outcome, outcome_reason)[0]


def recoverability_css_class(outcome: Outcome | str, outcome_reason: OutcomeReason | str | None) -> str:
    """Return ``recover-can``, ``recover-refused`` or ``recover-blocked`` for a combination."""
    return _classify(outcome, outcome_reason)[1]


def recoverability_view(
    outcome: Outcome | str,
    outcome_reason: OutcomeReason | str | None,
    reason_code: ReasonCode | str | None = None,
) -> dict:
    """Return the label, css class and supporting codes of one file as a dict.

    Keys: ``label``, ``css_class``, ``outcome``, ``outcome_reason``,
    ``outcome_reason_label`` (plain words for the Outcome_Reason, None without
    one), ``reason_code`` and ``reason_label``. ``reason_code`` and ``reason_label``
    are set only when the label is "Not captured". Values are closed-set strings
    and never file content.
    """
    label, css_class = _classify(outcome, outcome_reason)
    not_captured = label == LABEL_NOT_CAPTURED
    code = _value(reason_code) if not_captured and reason_code is not None else None
    return {
        "label": label,
        "css_class": css_class,
        "outcome": _value(outcome),
        "outcome_reason": _value(outcome_reason),
        "outcome_reason_label": outcome_reason_label(outcome_reason),
        "reason_code": code,
        "reason_label": reason_code_label(code) if code is not None else None,
    }


# ---------------------------------------------------------------------------
# 5b. Outcome_Reason labels and the comparison with the last commit
# ---------------------------------------------------------------------------

#: Plain-language text per Outcome_Reason, so no reason is shown as raw code
#: only (Requirement 22.2). Keyed by the enum values. Tests iterate the enum, so
#: a new member without a label is caught there.
OUTCOME_REASON_LABELS: dict[str, str] = {
    OutcomeReason.TARGET_EXISTS.value: "A file already exists at the target",
    OutcomeReason.TARGET_IS_SYMLINK.value: "The target is a symbolic link",
    OutcomeReason.TARGET_IS_DIRECTORY.value: "The target is a directory",
    OutcomeReason.TARGET_NOT_REGULAR.value: "The target is not a regular file",
    OutcomeReason.OUTSIDE_WORKSPACE.value: "The target is outside the recorded workspace",
    OutcomeReason.BLOB_MISSING.value: "The stored copy is missing",
    OutcomeReason.WRITE_FAILED.value: "The file could not be written",
    OutcomeReason.OVERWRITE_CAPTURE_FAILED.value: "The existing file could not be saved before it was replaced",
    OutcomeReason.HASH_MISMATCH.value: "The restored bytes did not match the recorded digest",
    OutcomeReason.NOT_SELECTED.value: "Not selected for this restore",
    OutcomeReason.NOT_CAPTURED.value: "Not captured",
    OutcomeReason.NOT_IN_GRAVE.value: "Not part of this destructive command",
    OutcomeReason.NOT_IN_HEAD.value: "A file exists and the last commit has no regular file at this path",
    OutcomeReason.HEAD_UNAVAILABLE.value: "A file exists and git could not compare it with the last commit",
}

_UNKNOWN_OUTCOME_REASON_LABEL = "Not restored for a reason this version does not recognize"


def outcome_reason_label(outcome_reason: OutcomeReason | str | None) -> str | None:
    """Return the plain-language text of an Outcome_Reason, or None when there is none.

    Total: a value outside the closed set gets a generic, non-empty text, so a
    reason is never shown as raw code only. The recorded code is still sent
    beside it as ``outcome_reason``.
    """
    if outcome_reason is None:
        return None
    try:
        return OUTCOME_REASON_LABELS.get(_value(outcome_reason), _UNKNOWN_OUTCOME_REASON_LABEL)  # type: ignore[arg-type]
    except TypeError:  # unhashable value
        return _UNKNOWN_OUTCOME_REASON_LABEL


def head_comparison(entry: object) -> bool | None:
    """Return the comparison of a file with the last commit for a Restore_Entry or preview entry.

    Reads ``current_file_matches_head`` first and the older name
    ``matches_head`` when the first is absent or None, from an object or a
    mapping. Only the JSON values true and false count, anything else is None.
    The crypt runs no git command: this only reads what the Restore_Engine
    reported.
    """
    for name in ("current_file_matches_head", "matches_head"):
        value = _field(entry, name)
        if isinstance(value, bool):
            return value
    return None


def head_label(value: object) -> str:
    """Return the label of a comparison value: true, false, or null and anything else."""
    if value is True:
        return HEAD_LABEL_IDENTICAL
    if value is False:
        return HEAD_LABEL_DIFFERS
    return HEAD_LABEL_NOT_COMPARED


def preview_head_label(compared: object, outcome: object, outcome_reason: object) -> str:
    """Return the comparison label of one Raise_Preview entry (Requirement 26.6).

    ``restore.preview`` leaves the comparison null and predicts ``restored_verified``
    with no Outcome_Reason only when nothing exists at the target. Then there is no
    file for git to reset, and the label says so. Every other entry keeps the label
    of ``head_label``, so an existing file with a null comparison still reads
    "Not compared with the last commit". The comparison value itself is not changed.
    """
    if (
        compared is None
        and _value(outcome) == Outcome.RESTORED_VERIFIED.value  # type: ignore[arg-type]
        and _value(outcome_reason) is None  # type: ignore[arg-type]
    ):
        return HEAD_LABEL_NOT_GIT_RESET
    return head_label(compared)


# ---------------------------------------------------------------------------
# 6. Grave summary, list and detail
# ---------------------------------------------------------------------------

DEFAULT_LIMIT = 50
MAX_LIMIT = 500

# Fixed texts of the list and detail views. The words Grave, Raise and Crypt are
# not used here, so no text of this section needs a metaphor pairing.
EMPTY_LIST_TEXT = "No destructive commands have been recorded."
EMPTY_FILTER_TEXT = "No recorded destructive commands match this status."
NO_RESTORE_TEXT = "No restore has been recorded for this destructive command."
NO_CAPTURED_FILES_TEXT = "No captured files exist for this destructive command."
NOT_CHECKED_TEXT = "Whether files can be raised was not checked."

#: Export_Mode labels of a Captured_File (Requirement 18.4).
LABEL_STORED_COPY_PRESENT = "Stored copy present at export time"
LABEL_STORED_COPY_MISSING = "Stored copy missing at export time"


def _time_key(created_at: object) -> tuple[float, str]:
    """Sort key for an ISO 8601 time. Unparsable values sort as the oldest.

    Parsing, rather than comparing the text, keeps a time with a fraction of a
    second in the right place next to one without.
    """
    text = created_at if isinstance(created_at, str) else ""
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return (parsed.timestamp(), text)
    except (ValueError, OverflowError, OSError):
        return (float("-inf"), text)


def _clamp_limit(limit: object) -> int:
    """Return ``limit`` clamped to ``[1, MAX_LIMIT]``. Anything but an int gives the default."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        return DEFAULT_LIMIT
    return max(1, min(MAX_LIMIT, limit))


def _status_filter(status: object) -> str | None:
    """Return the Status value to filter on, or None for no filter.

    None and the empty string mean no filter. A value outside the closed set is
    kept as is and matches nothing, so a bad filter is never read as "all".
    """
    if status is None or status == "":
        return None
    value = _value(status)
    return value if isinstance(value, str) else "<invalid>"


def _counts(m: Manifest) -> tuple[int, int, int]:
    """Return ``(candidates, captured, skipped)`` for a Manifest.

    The Candidate count shown is the sum of the other two, so the three numbers
    on screen always add up (Requirement 6.4). The hook only writes a Manifest
    whose Candidates equal the captured plus skipped files.
    """
    captured = len(m.captured_files)
    skipped = len(m.skipped_files)
    return captured + skipped, captured, skipped


def _files_phrase(count: int) -> str:
    return "1 file" if count == 1 else f"{count} files"


def epitaph(m: Manifest) -> str:
    """Return the one-line epitaph of a Manifest (Requirement 24.6).

    It states only what is recorded, in this order:

    1. At least one Restore_Entry with ``verified`` true: "Here lie N files,
       raised and verified", N being the number of distinct paths with such an
       entry ("file" when N is 1).
    2. Otherwise Captured_Files exist: the captured count, and the skipped count
       when files were skipped. For a ``NOT_PROTECTED`` Grave that has captured
       files (a failed capture after some files were stored), the text also says
       that no stored copy can be relied on, instead of "waiting to be raised".
    3. ``NOT_PROTECTED``: no stored copy exists.
    4. ``NOTHING_AT_RISK``: no files were at risk.
    5. Anything else (a Manifest with no captured file and a favorable Status,
       which the hook never writes): that no captured files are recorded.

    The words "protected" and "safety net" are never used.
    """
    verified_paths = {
        getattr(e, "path", None)
        for record in m.restore_records
        for e in record.entries
        if getattr(e, "verified", None) is True
    }
    if verified_paths:
        return f"Here lie {_files_phrase(len(verified_paths))}, raised and verified"

    captured = len(m.captured_files)
    skipped = len(m.skipped_files)
    status = _value(m.status)
    if captured > 0:
        tail = f", {skipped} skipped" if skipped > 0 else ""
        if status == Status.NOT_PROTECTED.value:
            return f"Here lie {_files_phrase(captured)}, captured, but no stored copy can be relied on{tail}"
        return f"Here lie {_files_phrase(captured)}, captured and waiting to be raised{tail}"
    if status == Status.NOT_PROTECTED.value:
        return "No stored copy exists for this command"
    if status == Status.NOTHING_AT_RISK.value:
        return "No files were at risk"
    return "No captured files are recorded for this command"


# ---------------------------------------------------------------------------
# 6a. Graveyard presentation: short command, outcome glyphs, hero figures
# ---------------------------------------------------------------------------

#: Longest cut of the fallback ``short_command``, before the three dots (Requirement 25.10).
SHORT_COMMAND_LIMIT = 40

_SEGMENT_QUOTES = "'\""


def _split_segments(command: str) -> list[str]:
    """Split a shell command at ``&&``, ``||``, ``;`` and ``|``, outside simple quotes.

    A single or double quoted stretch, and a backslash escape, never split. An
    unterminated quote keeps the rest of the text in one segment. This is a
    display helper, not a shell parser.
    """
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if ch == "\\" and quote != "'" and i + 1 < n:
            buf.append(ch)
            buf.append(command[i + 1])
            i += 2
            continue
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in _SEGMENT_QUOTES:
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if command.startswith("&&", i) or command.startswith("||", i):
            segments.append("".join(buf))
            buf = []
            i += 2
            continue
        if ch in ";|":
            segments.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    segments.append("".join(buf))
    return segments


def _segment_words(segment: str) -> set[str]:
    """Words of a segment with edge quotes and leading dashes removed (``--hard`` is ``hard``)."""
    words = set()
    for raw in segment.split():
        word = raw.strip(_SEGMENT_QUOTES).lstrip("-")
        if word:
            words.add(word)
    return words


def _pattern_words(pattern_id: object) -> set[str]:
    """Words of a Pattern_Id: ``git_reset_hard`` gives git, reset and hard."""
    text = _value(pattern_id)
    if not isinstance(text, str):
        return set()
    return {w for w in re.split(r"[_\s-]+", text) if w}


def short_command(command: object, pattern_ids: Iterable[object] | None = None) -> str:
    """Return the short command of a Grave, the engraving shown as its title.

    Requirement 25.10. The command is split into segments at ``&&``, ``||``,
    ``;`` and ``|`` (not inside simple quotes). The result is the first
    segment, stripped, whose words contain every word of one of the matched
    Pattern_Ids. Words are compared with leading dashes removed, so
    ``git reset --hard`` matches ``git_reset_hard``. When no segment matches,
    the result is the first non-empty segment cut to ``SHORT_COMMAND_LIMIT``
    characters, with three ASCII dots appended when it was cut. A command
    with no non-empty segment (only separators) uses the stripped command
    itself the same way. Total: never raises, and only a blank or non-text
    command gives the empty string. The recorded ``command`` is never changed.
    """
    if not isinstance(command, str):
        return ""
    segments = [seg.strip() for seg in _split_segments(command)]
    wanted = []
    try:
        for pid in pattern_ids or ():
            words = _pattern_words(pid)
            if words:
                wanted.append(words)
    except TypeError:
        wanted = []
    if wanted:
        for seg in segments:
            if not seg:
                continue
            have = _segment_words(seg)
            if any(words <= have for words in wanted):
                return seg
    first = next((seg for seg in segments if seg), command.strip())
    if len(first) > SHORT_COMMAND_LIMIT:
        return first[:SHORT_COMMAND_LIMIT] + "..."
    return first


#: Outcome glyph keys, a closed set. Each key has its own shape in the page
#: sprite (``glyph-`` plus the key with dashes), so the glyphs differ in shape
#: and not only in color (Requirement 25.12).
GLYPH_KEYS: tuple[str, ...] = (
    "can_raise",
    "refused_exists",
    "not_captured",
    "restored_verified",
    "restored_not_verified",
    "failed",
    "unknown",
)

#: Default outcome text per glyph key. A preview based glyph carries the more
#: exact recoverability label instead (for example the missing stored copy).
GLYPH_TEXTS: dict[str, str] = {
    "can_raise": LABEL_CAN_BE_RAISED,
    "refused_exists": LABEL_REFUSED_EXISTS,
    "not_captured": LABEL_NOT_CAPTURED,
    "restored_verified": "Restored and SHA-256 verified",
    "restored_not_verified": "Restored but NOT verified",
    "failed": "Restore failed",
    "unknown": "Not checked",
}

_PREVIEW_GLYPHS: dict[str, str] = {
    LABEL_CAN_BE_RAISED: "can_raise",
    LABEL_REFUSED_EXISTS: "refused_exists",
    LABEL_OUTSIDE_WORKSPACE: "refused_exists",
    LABEL_NOT_CAPTURED: "not_captured",
    LABEL_BLOB_MISSING: "not_captured",
    LABEL_NOT_SELECTED: "unknown",
    LABEL_NOT_IN_GRAVE: "unknown",
}


def _glyph(key: str, text: str | None = None) -> dict:
    return {"glyph": key, "glyph_text": text if text else GLYPH_TEXTS[key]}


def outcome_glyph(recoverability: object = None, restore_entries: Iterable[object] = ()) -> dict:
    """Return ``{"glyph", "glyph_text"}`` for one captured file. Total, never raises.

    ``recoverability`` is the preview entry of the file as ``to_grave_detail``
    builds it (it has ``label``), or None when no live preview was made.
    ``restore_entries`` are the Restore_Entry views for the same path, newest
    first. Precedence, first match wins:

    1. any entry with ``verified`` true: ``restored_verified``. A verified
       restore wins over later refusals (the file now exists on disk, so a
       fresh preview refuses it) and over older failures.
    2. the newest entry has Outcome ``restored_hash_mismatch``, or a restored
       Outcome with ``verified`` false: ``restored_not_verified``.
    3. the newest entry has Outcome ``failed``: ``failed``.
    4. the preview label: can be raised, refused (target exists or outside the
       workspace), not captured or stored copy missing, any other cannot be
       raised: ``failed``, not selected or not part of the Grave: ``unknown``.
       The glyph text is the preview label.
    5. the newest entry has Outcome ``refused_exists`` and there is no
       preview: ``refused_exists``.
    6. otherwise ``unknown`` ("Not checked").
    """
    entries = [e for e in restore_entries if isinstance(e, Mapping)]
    if any(e.get("verified") is True for e in entries):
        return _glyph("restored_verified")
    newest = entries[0] if entries else None
    if newest is not None:
        outcome = _value(newest.get("outcome"))
        if outcome == Outcome.RESTORED_HASH_MISMATCH.value or (
            isinstance(outcome, str) and outcome.startswith("restored") and newest.get("verified") is False
        ):
            return _glyph("restored_not_verified")
        if outcome == Outcome.FAILED.value:
            return _glyph("failed")
    if isinstance(recoverability, Mapping):
        label = recoverability.get("label")
        if isinstance(label, str) and label:
            return _glyph(_PREVIEW_GLYPHS.get(label, "failed"), label)
    if newest is not None and _value(newest.get("outcome")) == Outcome.REFUSED_EXISTS.value:
        return _glyph("refused_exists")
    return _glyph("unknown")


def _distinct_verified_pairs(manifests: Iterable[Manifest]) -> int:
    pairs = set()
    for m in manifests:
        for record in m.restore_records:
            for entry in record.entries:
                if getattr(entry, "verified", None) is True:
                    pairs.add((m.event_id, getattr(entry, "path", None)))
    return len(pairs)


def hero_figures(matching: Iterable[Manifest]) -> dict:
    """Return the hero figures of the Grave list (Requirement 25.3).

    ``matching`` is every readable Manifest that matches the Status filter and
    the Workspace scope, not only the page that is shown. Keys:
    ``commands_recorded`` (number of Graves), ``files_captured`` (sum of
    Captured_Files), ``raised_verified`` (distinct pairs of Event_Id and path
    with a Restore_Entry whose ``verified`` is true), ``not_protected`` (Graves
    with Status NOT_PROTECTED), and ``hero_text``: the four engraved strings in
    that order, with the singular for one. The third label reads "files restored
    and SHA-256 verified" (Requirement 28.16). Counts only, no paths and no file
    content, so redaction has nothing to change here.
    """
    items = list(matching)
    commands = len(items)
    files = sum(len(m.captured_files) for m in items)
    raised = _distinct_verified_pairs(items)
    not_protected = sum(1 for m in items if _value(m.status) == Status.NOT_PROTECTED.value)
    return {
        "commands_recorded": commands,
        "files_captured": files,
        "raised_verified": raised,
        "not_protected": not_protected,
        "hero_text": [
            f"{commands} command recorded" if commands == 1 else f"{commands} commands recorded",
            f"{files} file captured" if files == 1 else f"{files} files captured",
            f"{raised} file restored and SHA-256 verified"
            if raised == 1
            else f"{raised} files restored and SHA-256 verified",
            f"{not_protected} NOT PROTECTED",
        ],
    }


def hero_by_status(manifests: Iterable[object]) -> dict:
    """Return ``hero_figures`` for each Status value, over the readable Manifests given.

    Used by the Export_Builder: an export page filters on the client, so each
    Status needs its own figures, computed here and not in JavaScript.
    """
    readable = [m for m in manifests if isinstance(m, Manifest)]
    return {
        status.value: hero_figures(m for m in readable if _value(m.status) == status.value) for status in Status
    }


@dataclass(frozen=True)
class GraveSummary:
    """One row of the Grave list."""

    event_id: str
    created_at: str
    command: str
    pattern_ids: list[str]
    status: str  # the Status value as recorded
    status_view: dict  # label, icon, css_class and candle text of that Status
    candidate_count: int
    captured_count: int
    skipped_count: int
    epitaph: str = ""
    short_command: str = ""

    def to_dict(self) -> dict:
        return {
            "event_id": self.event_id,
            "created_at": self.created_at,
            "command": self.command,
            "short_command": self.short_command,
            "pattern_ids": list(self.pattern_ids),
            "status": self.status,
            "status_view": dict(self.status_view),
            "candidate_count": self.candidate_count,
            "captured_count": self.captured_count,
            "skipped_count": self.skipped_count,
            "epitaph": self.epitaph,
        }


def to_grave_summary(m: Manifest) -> GraveSummary:
    """Return the list row of a Manifest.

    Raises ``ValueError`` for a Status outside the closed set, so an unknown
    Status is never shown with a favorable look.
    """
    candidates, captured, skipped = _counts(m)
    view = status_view(m.status)
    return GraveSummary(
        event_id=m.event_id,
        created_at=m.created_at,
        command=m.command,
        pattern_ids=list(m.pattern_ids),
        status=view["value"],
        status_view=view,
        candidate_count=candidates,
        captured_count=captured,
        skipped_count=skipped,
        epitaph=epitaph(m),
        short_command=short_command(m.command, m.pattern_ids),
    )


def _error_entry(item: object) -> dict:
    """Return ``{path, reason}`` for an unreadable Manifest.

    ``item`` is normally a ``manifest.ManifestParseError``. Both fields are read
    from its ``path`` and ``reason`` attributes, which never hold more than a
    path and a short reason. Any other object is reported by its class name.
    """
    path = getattr(item, "path", None)
    reason = getattr(item, "reason", None)
    return {
        "path": str(path) if path is not None else "unknown",
        "reason": str(reason) if reason else type(item).__name__,
    }


def to_grave_list(
    manifests: Iterable[Manifest | Exception],
    status: Status | str | None = None,
    limit: int = DEFAULT_LIMIT,
) -> dict:
    """Return the Grave list view for Manifests, newest first.

    ``manifests`` is what ``manifest.read_all`` yields, in any order: Manifest
    objects mixed with the ``ManifestParseError`` objects of unreadable files.
    Sorting happens here by ``created_at``, newest first, ties broken by Event_Id.

    ``status`` keeps only Graves with that Status (None or "" keeps all, a
    value outside the closed set keeps none). ``limit`` is clamped to
    ``[1, 500]`` and is 50 when it is not an int. ``total`` is the true number
    of Graves matching ``status``, whatever the limit. Each unreadable Manifest
    gives one ``{path, reason}`` entry in ``errors``, whatever the filter and the
    limit.

    Keys: ``graves``, ``total``, ``shown``, ``limit``, ``status_filter``,
    ``errors``, ``count_text`` (non-empty only when fewer are shown than
    match), ``empty``, ``empty_text``, ``hero`` (``hero_figures`` over every
    matching Manifest, whatever the limit), ``honest_statement`` and
    ``glossary`` (the one shared ``glossary_view()`` object, task 15.3).
    """
    wanted = _status_filter(status)
    cap = _clamp_limit(limit)

    readable: list[Manifest] = []
    errors: list[dict] = []
    for item in manifests:
        if isinstance(item, Manifest):
            readable.append(item)
        else:
            errors.append(_error_entry(item))

    matching = [m for m in readable if wanted is None or _value(m.status) == wanted]
    matching.sort(key=lambda m: (_time_key(m.created_at), m.event_id), reverse=True)
    shown = matching[:cap]
    total = len(matching)

    empty = total == 0
    if not empty:
        empty_text = None
    elif wanted is not None and readable:
        empty_text = EMPTY_FILTER_TEXT
    else:
        empty_text = EMPTY_LIST_TEXT

    return {
        "graves": [to_grave_summary(m).to_dict() for m in shown],
        "total": total,
        "shown": len(shown),
        "limit": cap,
        "status_filter": wanted,
        "errors": errors,
        "count_text": f"Showing {len(shown)} of {total} recorded destructive commands." if len(shown) < total else "",
        "empty": empty,
        "empty_text": empty_text,
        "hero": hero_figures(matching),
        "honest_statement": HONEST_STATEMENT,
        "glossary": glossary_view(),
    }


def _status_reason_view(reason: object) -> dict:
    """A Status_Reason exactly as recorded."""
    return {
        "code": getattr(reason, "code", None),
        "message": getattr(reason, "message", None),
        "detail": getattr(reason, "detail", None),
    }


def _stored_copy(present: Mapping[str, bool], captured: CapturedFile) -> bool:
    """Whether the Blob of a Captured_File was present, by digest, then by path.

    A file that the mapping does not mention counts as missing, so a gap is
    never shown as a stored copy.
    """
    if captured.digest in present:
        return present[captured.digest] is True
    return present.get(captured.path) is True


def _captured_view(
    captured: CapturedFile,
    present: Mapping[str, bool] | None,
    recoverability: object = None,
    restore_entries: Iterable[object] = (),
) -> dict:
    view = {"path": captured.path, "size": captured.size, "digest": captured.digest}
    view.update(outcome_glyph(recoverability, restore_entries))
    if present is not None:
        stored = _stored_copy(present, captured)
        view["blob_present"] = stored
        view["stored_copy_label"] = LABEL_STORED_COPY_PRESENT if stored else LABEL_STORED_COPY_MISSING
    return view


def _skipped_view(skipped: object) -> dict:
    code = _value(getattr(skipped, "reason_code", None))
    return {
        "path": getattr(skipped, "path", None),
        "reason_code": code,
        "plain_label": reason_code_label(code),  # type: ignore[arg-type]
    }


def _restore_entry_view(entry: object) -> dict:
    """One Restore_Entry as recorded, with its badge. No file bytes exist on it."""
    verified = getattr(entry, "verified", None)
    used = getattr(entry, "replace_committed_used", None)
    used = used if isinstance(used, bool) else None
    compared = head_comparison(entry)
    reason = _value(getattr(entry, "outcome_reason", None))
    return {
        "path": entry.path,  # type: ignore[attr-defined]
        "outcome": _value(entry.outcome),  # type: ignore[attr-defined]
        "outcome_reason": reason,
        "outcome_reason_label": outcome_reason_label(reason),  # type: ignore[arg-type]
        "replace_committed_used": used,
        "replace_committed_label": LABEL_REPLACED_COMMITTED if used is True else None,
        "current_file_matches_head": compared,
        "head_label": head_label(compared),
        "verified": verified if isinstance(verified, bool) else None,
        "badge": verified_badge(verified).to_dict(),
        "error_class": getattr(entry, "error_class", None),
        "skip_reason_code": _value(getattr(entry, "skip_reason_code", None)),
        "displaced_blob": getattr(entry, "displaced_blob", None),
        "leftover_temp_path": getattr(entry, "leftover_temp_path", None),
    }


def _restore_record_view(record: RestoreRecord) -> dict:
    return {
        "restore_id": record.restore_id,
        "created_at": record.created_at,
        "overwrite": record.overwrite,
        "replace_committed": getattr(record, "replace_committed", False) is True,
        "requested_paths": None if record.requested_paths is None else list(record.requested_paths),
        "summary": dict(record.summary),
        "entries": [_restore_entry_view(e) for e in record.entries],
        "badge_note": VERIFICATION_SCOPE_NOTE,
    }


def _restore_records_newest_first(records: list[RestoreRecord]) -> list[RestoreRecord]:
    """Newest record first. Records with the same time keep the later one first."""
    indexed = list(enumerate(records))
    indexed.sort(key=lambda pair: (_time_key(pair[1].created_at), pair[0]), reverse=True)
    return [record for _, record in indexed]


def _preview_entries(preview: object) -> list:
    """Return the entries of a ``restore.RestoreResult`` (or its ``to_dict()``)."""
    if preview is None:
        return []
    if isinstance(preview, Mapping):
        return list(preview.get("entries") or [])
    return list(getattr(preview, "entries", None) or [])


def _field(entry: object, name: str) -> object:
    if isinstance(entry, Mapping):
        return entry.get(name)
    return getattr(entry, name, None)


def _recoverability_entry(entry: object) -> dict:
    """The recoverability view of one preview entry, with its path."""
    view = recoverability_view(
        _field(entry, "outcome"),  # type: ignore[arg-type]
        _field(entry, "outcome_reason"),  # type: ignore[arg-type]
        _field(entry, "skip_reason_code"),  # type: ignore[arg-type]
    )
    return {"path": _field(entry, "path"), **view}


def _plural_files(count: int) -> str:
    return "1 file can be raised" if count == 1 else f"{count} files can be raised"


def to_grave_detail(
    m: Manifest,
    preview: object | None = None,
    blob_present: Mapping[str, bool] | None = None,
) -> dict:
    """Return the detail view of one Manifest as a JSON-ready dict.

    ``preview`` is the ``restore.RestoreResult`` of ``restore.preview(event_id,
    None, False)`` in Live_Mode. It gives the ``recoverability`` entries and the
    ``can_be_raised_count``. Without it, ``recoverability`` is empty,
    ``recoverability_checked`` is False and the text says so, instead of
    showing a count of 0 as if it had been checked.

    ``blob_present`` is given in Export_Mode only. It maps a Blob digest (or a
    path) to whether the Blob was in the Store at export time. It adds
    ``blob_present`` and ``stored_copy_label`` to each captured file, the
    statement that the target location was not checked, and the note that Raise
    is disabled. Nothing is checked here: the caller supplies the answers.

    The dict holds paths, sizes, digests, counts and closed-set strings only,
    never file bytes. Field names follow the Manifest JSON, so ``redact.apply``
    works on it.

    Added in task 12.1: ``epitaph`` (one line, see ``epitaph``), and
    ``head_note_export`` (set in Export_Mode only: the comparison values of
    restore entries are the recorded ones and no live comparison was made).
    Every Restore_Entry carries ``replace_committed_used`` (true, false or
    None), ``replace_committed_label`` (set only when it is true),
    ``outcome_reason_label``, ``current_file_matches_head`` (true, false or
    None) and ``head_label``. Timestamps stay as recorded.

    Added in task 13: ``short_command`` (see ``short_command``, the full
    ``command`` is unchanged) and, on every captured file, ``glyph`` (a key of
    ``GLYPH_KEYS``) and ``glyph_text`` (the outcome text), derived by
    ``outcome_glyph`` from the preview entry and the Restore_Entries of the path.

    Raises ``ValueError`` for a Status outside the closed set.
    """
    candidates, captured, skipped = _counts(m)
    exporting = blob_present is not None
    entries = [_recoverability_entry(e) for e in _preview_entries(preview)]
    checked = preview is not None
    can_raise = sum(1 for e in entries if e["label"] == LABEL_CAN_BE_RAISED)

    notes = []
    if exporting:
        notes.append(EXPORT_RAISE_DISABLED_NOTE)
    if captured == 0:
        notes.append(NO_CAPTURED_FILES_TEXT)
    raise_disabled = exporting or captured == 0

    raw_tool = m.raw_tool_input_cwd
    raw_top = m.raw_top_level_cwd

    records = [_restore_record_view(r) for r in _restore_records_newest_first(m.restore_records)]
    recover_by_path: dict[object, dict] = {}
    for e in entries:
        recover_by_path.setdefault(e["path"], e)
    restored_by_path: dict[object, list[dict]] = {}
    for record in records:
        for e in reversed(record["entries"]):  # newest first, the last entry of a record wins
            restored_by_path.setdefault(e["path"], []).append(e)

    return {
        "event_id": m.event_id,
        "created_at": m.created_at,
        "command": m.command,
        "short_command": short_command(m.command, m.pattern_ids),
        "pattern_ids": list(m.pattern_ids),
        "workspace": m.workspace,
        "git_root": m.git_root,
        "base_cwd": m.base_cwd,
        "effective_cwd": m.effective_cwd,
        "raw_tool_input_cwd": raw_tool if isinstance(raw_tool, str) else None,
        "raw_top_level_cwd": raw_top if isinstance(raw_top, str) else None,
        "status": status_view(m.status),
        "status_reasons": [_status_reason_view(r) for r in m.status_reasons],
        "warnings": list(m.warnings),
        "candidate_count": candidates,
        "captured_count": captured,
        "skipped_count": skipped,
        "captured_files": [
            _captured_view(c, blob_present, recover_by_path.get(c.path), restored_by_path.get(c.path, ()))
            for c in m.captured_files
        ],
        "skipped_files": [_skipped_view(s) for s in m.skipped_files],
        "restore_records": records,
        "restore_empty_text": None if m.restore_records else NO_RESTORE_TEXT,
        "epitaph": epitaph(m),
        "head_note_export": HEAD_NOTE_EXPORT if exporting else None,
        "recoverability": entries,
        "recoverability_checked": checked,
        "can_be_raised_count": can_raise,
        "can_be_raised_text": _plural_files(can_raise) if checked else NOT_CHECKED_TEXT,
        "raise_control": {"disabled": raise_disabled, "note": " ".join(notes) if notes else None},
        "export": exporting,
        "export_target_note": EXPORT_TARGET_NOT_CHECKED if exporting else None,
        "ignored_files_statement": IGNORED_FILES_STATEMENT,
        "verification_scope_note": VERIFICATION_SCOPE_NOTE,
        "honest_statement": HONEST_STATEMENT,
    }


# ---------------------------------------------------------------------------
# 7. Raise preview and raise response
# ---------------------------------------------------------------------------

#: Shown in the Raise preview when no selected file would be restored (Requirement 9.8).
NOTHING_WOULD_BE_RESTORED_TEXT = "Nothing would be restored for this selection."

#: Shown when the Grave has zero Captured_Files (Requirement 9.7).
RAISE_DISABLED_TEXT = NO_CAPTURED_FILES_TEXT

#: Shown when a restore could not be appended to the Manifest (Requirement 11.7).
NOT_RECORDED_WARNING = (
    "Warning: the restore may not be recorded in the manifest. "
    "Files that were restored stay restored."
)

#: Shown when any restored file failed the digest check (Requirement 11.8).
HASH_MISMATCH_WARNING = "Warning: the restored bytes did not match the captured digest."

#: Shown for the ``nothing_to_restore`` note (Requirement 11.10).
NOTHING_TO_RESTORE_TEXT = _MANIFEST_NOTHING_TO_RESTORE_TEXT

# Outcome_Reasons of entries that are not Captured_Files of the Grave. They are
# listed in a preview but cannot be selected for a Raise.
_NOT_SELECTABLE_REASONS = frozenset(
    {OutcomeReason.NOT_CAPTURED.value, OutcomeReason.NOT_IN_GRAVE.value}
)

# Announcement phrases, in the order they are spoken. Keyed by Outcome value.
_ANNOUNCE_PHRASES: tuple[tuple[str, str], ...] = (
    (Outcome.RESTORED_VERIFIED.value, "restored and SHA-256 verified"),
    (Outcome.RESTORED_HASH_MISMATCH.value, "restored but NOT verified"),
    (Outcome.REFUSED_EXISTS.value, "refused because a file already exists"),
    (Outcome.FAILED.value, "failed"),
    (Outcome.NOT_REQUESTED.value, "not selected"),
)


def _is_restorable(entry: object) -> bool:
    """True when the entry's predicted Outcome is ``restored_verified``."""
    return _value(_field(entry, "outcome")) == Outcome.RESTORED_VERIFIED.value


def _is_selectable(entry: object) -> bool:
    """True for a Captured_File of the Grave, false for a skipped file or unknown path."""
    return _value(_field(entry, "outcome_reason")) not in _NOT_SELECTABLE_REASONS


def _count(summary: object, key: str) -> int:
    """Return ``summary[key]`` when it is a non-negative int, else 0."""
    if not isinstance(summary, Mapping):
        return 0
    value = summary.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def raise_confirm_state(result: object, selected: Iterable[str] | None = None) -> dict:
    """Return whether confirm is enabled for a selection of preview entries.

    ``result`` is a ``restore.RestoreResult`` or its ``to_dict()``. ``selected``
    is the set of paths the user ticked. None means the default selection, the
    entries whose predicted Outcome is ``restored_verified``. Confirm is enabled
    if and only if at least one selected entry has that predicted Outcome.

    Keys: ``confirm_enabled`` and ``nothing_text`` (the "nothing would be
    restored" text when confirm is disabled, else None).
    """
    chosen = None if selected is None else {p for p in selected if isinstance(p, str)}
    enabled = any(
        _is_restorable(e) and (chosen is None or _field(e, "path") in chosen)
        for e in _preview_entries(result)
    )
    return {
        "confirm_enabled": enabled,
        "nothing_text": None if enabled else NOTHING_WOULD_BE_RESTORED_TEXT,
    }


def _raise_preview_entry(entry: object) -> dict:
    """One preview entry: path, outcome and reason unchanged, plus its label.

    There is no overwrite field. ``selectable`` is false for a skipped file or
    a requested path that is not part of the Grave.
    """
    view = recoverability_view(
        _field(entry, "outcome"),  # type: ignore[arg-type]
        _field(entry, "outcome_reason"),  # type: ignore[arg-type]
        _field(entry, "skip_reason_code"),  # type: ignore[arg-type]
    )
    compared = head_comparison(entry)
    return {
        "path": _field(entry, "path"),
        "outcome": view["outcome"],
        "outcome_reason": view["outcome_reason"],
        "outcome_reason_label": view["outcome_reason_label"],
        "current_file_matches_head": compared,
        "head_label": preview_head_label(compared, view["outcome"], view["outcome_reason"]),
        "label": view["label"],
        "css_class": view["css_class"],
        "reason_code": view["reason_code"],
        "reason_label": view["reason_label"],
        "selectable": _is_selectable(entry),
        "selected_by_default": _is_restorable(entry),
    }


def to_raise_preview(result: object, captured_count: int | None = None) -> dict:
    """Return the Raise preview view model of a ``restore.preview`` result.

    ``result`` is a ``restore.RestoreResult`` or its ``to_dict()``. It was made
    with the Overwrite_Flag false. The overwrite value, if present, is never
    read or copied, and no field of the returned dict offers an overwrite.

    ``captured_count`` is the number of Captured_Files of the Grave. When None
    it is derived from the entries that are not skipped files or unknown paths.
    Zero disables the Raise control and confirm, with text.

    Keys: ``event_id``, ``entries`` (path, outcome, outcome_reason, label,
    css_class, reason_code, reason_label, selectable, selected_by_default, in
    the order of the result), ``existing_files_note``, ``restorable_count``
    (entries whose predicted Outcome is ``restored_verified``),
    ``refused_count`` (every other entry except ``not_requested``, which would
    not be restored), ``counts_text``, ``default_selected`` (the paths of
    exactly the ``restored_verified`` entries), ``confirm_enabled``,
    ``nothing_text``, ``raise_disabled``, ``raise_disabled_text``,
    ``verification_scope_note`` and ``honest_statement``.

    Added in task 12.1: every entry also has ``outcome_reason_label``,
    ``current_file_matches_head`` (true, false or None, read from
    ``current_file_matches_head`` and else ``matches_head``) and ``head_label``.
    The preview has ``identical_to_head_count`` (entries whose comparison is
    true) and ``head_explanation`` (``HEAD_EXPLANATION``, or None unless that
    count is above zero). Outcomes and reasons are never derived from the
    comparison.
    """
    entries = [_raise_preview_entry(e) for e in _preview_entries(result)]
    identical = sum(1 for e in entries if e["current_file_matches_head"] is True)
    restorable = sum(1 for e in entries if e["selected_by_default"])
    refused = sum(
        1
        for e in entries
        if not e["selected_by_default"] and e["outcome"] != Outcome.NOT_REQUESTED.value
    )
    default_selected = [e["path"] for e in entries if e["selected_by_default"]]

    if captured_count is None:
        captured_count = sum(1 for e in entries if e["selectable"])
    disabled = captured_count <= 0
    enabled = raise_confirm_state(result)["confirm_enabled"] and not disabled

    event_id = _field(result, "event_id")
    return {
        "event_id": event_id if isinstance(event_id, str) else None,
        "entries": entries,
        "existing_files_note": NO_OVERWRITE_NOTE,
        "restorable_count": restorable,
        "refused_count": refused,
        "counts_text": f"{restorable} would be restored, {refused} would not be restored.",
        "identical_to_head_count": identical,
        "head_explanation": HEAD_EXPLANATION if identical > 0 else None,
        "default_selected": default_selected,
        "confirm_enabled": enabled,
        "nothing_text": None if enabled else NOTHING_WOULD_BE_RESTORED_TEXT,
        "raise_disabled": disabled,
        "raise_disabled_text": RAISE_DISABLED_TEXT if disabled else None,
        "verification_scope_note": VERIFICATION_SCOPE_NOTE,
        "honest_statement": HONEST_STATEMENT,
    }


def _raise_response_entry(entry: object) -> dict:
    """One restored entry, values unchanged, with its badge. No file bytes exist on it."""
    verified = _field(entry, "verified")
    used = _field(entry, "replace_committed_used")
    used = used if isinstance(used, bool) else None
    reason = _value(_field(entry, "outcome_reason"))
    return {
        "path": _field(entry, "path"),
        "outcome": _value(_field(entry, "outcome")),
        "outcome_reason": reason,
        "outcome_reason_label": outcome_reason_label(reason),  # type: ignore[arg-type]
        "replace_committed_used": used,
        "replace_committed_label": LABEL_REPLACED_COMMITTED if used is True else None,
        "verified": verified,
        "badge": verified_badge(verified).to_dict(),  # type: ignore[arg-type]
        "error_class": _field(entry, "error_class"),
    }


def announcement_text(summary: object, note: object = None) -> str:
    """Return the ARIA live region text derived from a result ``summary``.

    Lists the non-zero counts of the summary in a fixed order. With no counts
    it says that no files were restored, or, for the ``nothing_to_restore``
    note, that no files were at risk. Never empty.
    """
    parts = [
        f"{count} {phrase}"
        for key, phrase in _ANNOUNCE_PHRASES
        if (count := _count(summary, key)) > 0
    ]
    if parts:
        body = ", ".join(parts)
    elif note == NOTE_NOTHING_TO_RESTORE:
        body = NOTHING_TO_RESTORE_TEXT
    else:
        body = "no files were restored"
    return f"Restore finished: {body}."


def to_raise_response(result: object) -> dict:
    """Return the Raise response view model of a ``restore.restore`` result.

    ``result`` is a ``restore.RestoreResult`` or its ``to_dict()``. These are
    reproduced unchanged: ``outcome``, ``outcome_reason`` and ``verified`` of
    every entry, ``summary``, ``all_selected_verified`` and ``recorded``. The
    overwrite value of the result is never read or copied.

    Added: a badge per entry, ``warnings`` (a list of ``{code, text}``),
    ``not_recorded_warning`` and ``hash_mismatch_warning`` (the text, or None),
    ``nothing_to_restore_text`` (set when the note is ``nothing_to_restore``),
    ``announcement`` (the ARIA live region text, derived from ``summary``),
    ``reload`` (always True: the client reloads the Grave once after a Raise),
    ``ghost``, ``verification_scope_note`` and ``honest_statement``.

    ``ghost`` is True only when ``all_selected_verified`` is True and at least
    one entry has the Outcome ``restored_verified`` (Requirement 24.7). A
    preview result never sets it. Each entry also carries
    ``outcome_reason_label``, ``replace_committed_used`` and
    ``replace_committed_label``.
    """
    entries = [_raise_response_entry(e) for e in _preview_entries(result)]
    ghost = (
        _field(result, "is_preview") is not True
        and _field(result, "all_selected_verified") is True
        and any(e["outcome"] == Outcome.RESTORED_VERIFIED.value for e in entries)
    )
    summary = _field(result, "summary")
    note = _field(result, "note")
    recorded = _field(result, "recorded")

    not_recorded = NOT_RECORDED_WARNING if recorded is not True else None
    mismatch = (
        HASH_MISMATCH_WARNING
        if any(e["outcome"] == Outcome.RESTORED_HASH_MISMATCH.value for e in entries)
        else None
    )
    nothing = NOTHING_TO_RESTORE_TEXT if note == NOTE_NOTHING_TO_RESTORE else None
    warnings = []
    if not_recorded is not None:
        warnings.append({"code": "not_recorded", "text": not_recorded})
    if mismatch is not None:
        warnings.append({"code": "hash_mismatch", "text": mismatch})

    announcement = announcement_text(summary, note)
    if not_recorded is not None:
        announcement += " The restore may not be recorded."
    if mismatch is not None:
        announcement += " Some restored bytes did not match the captured digest."

    event_id = _field(result, "event_id")
    return {
        "event_id": event_id if isinstance(event_id, str) else None,
        "entries": entries,
        "summary": dict(summary) if isinstance(summary, Mapping) else {},
        "all_selected_verified": _field(result, "all_selected_verified"),
        "recorded": recorded,
        "note": note,
        "warnings": warnings,
        "not_recorded_warning": not_recorded,
        "hash_mismatch_warning": mismatch,
        "nothing_to_restore_text": nothing,
        "announcement": announcement,
        "reload": True,
        "ghost": ghost,
        "verification_scope_note": VERIFICATION_SCOPE_NOTE,
        "honest_statement": HONEST_STATEMENT,
    }


# ---------------------------------------------------------------------------
# 10. First-time visitor guide (task 15, Requirement 27)
# ---------------------------------------------------------------------------
#
# All Visitor_Guide copy is defined here and written into ``data/graves.json``
# by the Export_Builder. The HTML and JavaScript hold no copy. A sentence is a
# list of runs: ``{"t": text}``, ``{"t": text, "term": key}`` for a Glossary_Term
# and ``{"t": text, "code": True}`` for a command. ``plain(runs)`` is the
# concatenation of the ``t`` values.
#
# The Story is a pure function of the already redacted Grave detail dicts, so
# redaction is inherited and it holds no file content.


@dataclass(frozen=True)
class GlossaryTerm:
    """One plain-language term: a key, the term, a short gloss and a definition."""

    key: str
    term: str
    gloss: str
    definition: str

    def to_dict(self) -> dict:
        return {"key": self.key, "term": self.term, "gloss": self.gloss, "definition": self.definition}


GLOSSARY: tuple[GlossaryTerm, ...] = (
    GlossaryTerm(
        "grave",
        "Grave",
        METAPHOR_PAIRINGS["Grave"],
        "One destructive command that the hook recorded, shown as a headstone. It holds the manifest for that command.",
    ),
    GlossaryTerm(
        "manifest",
        "Manifest",
        "the record of one command",
        "The saved record for one destructive command: which files were found, which were copied, "
        "which were skipped and why, and any restores that followed. It never holds file contents.",
    ),
    GlossaryTerm(
        "protected",
        "PROTECTED",
        "every file at risk was copied",
        "Every file the command could destroy was copied before it ran. "
        "This is the only status that means a safety net existed.",
    ),
    GlossaryTerm(
        "partial",
        "PARTIAL",
        "some files were copied",
        "Some files were copied and some were skipped, each with a reason. Only the copied files can be restored.",
    ),
    GlossaryTerm(
        "not_protected",
        "NOT PROTECTED",
        "nothing can be relied on",
        "The copy failed or could not be made, and the reason is listed. "
        "Do not count on getting files back from this command.",
    ),
    GlossaryTerm(
        "nothing_at_risk",
        "NOTHING AT RISK",
        "no files were in danger",
        "The command could not destroy any file, so nothing was copied.",
    ),
    GlossaryTerm(
        "raise",
        "Raise",
        METAPHOR_PAIRINGS["Raise"],
        "To put saved files back where they were. "
        "By default it never overwrites an existing file, and it checks each restored file with SHA-256.",
    ),
    GlossaryTerm(
        "sha256",
        "SHA-256",
        "a fingerprint of a file's bytes",
        "A fingerprint computed from a file's bytes, so two files with the same fingerprint have identical bytes. "
        "It says nothing about permissions, owner or timestamps.",
    ),
    GlossaryTerm(
        "replace_committed",
        "replace_committed",
        "swap in a saved copy of a file git already holds",
        "A restore option for a file on disk that is identical to the last commit. "
        "The saved copy is swapped in, and the replaced bytes are kept in the store first.",
    ),
    GlossaryTerm(
        "hook",
        "hook",
        "a small program Kiro runs first",
        "A small program that Kiro runs before each shell command. "
        "Ours copies the files the command could destroy and never blocks the command.",
    ),
    GlossaryTerm(
        "candle",
        "Candle",
        "the status light on a grave",
        "The candle on a grave shows its status: lit and steady for PROTECTED, guttering for PARTIAL, "
        "out for NOT PROTECTED, unlit for NOTHING AT RISK. The status is also written as text.",
    ),
)

#: Heading of the Words_List section (Requirement 27.41).
WORDS_HEADING = "Words in plain English"

#: The six Story_Steps, in order. ``story.js`` has no logic keyed on step numbers.
STORY_STEP_KEYS: tuple[str, ...] = ("moment", "saved", "manifest", "restore", "raise", "result")

#: Status value to Glossary key, so a Status chip finds its Glossary_Term without string matching.
STATUS_TERM_KEYS: dict[str, str] = {
    Status.PROTECTED.value: "protected",
    Status.PARTIAL.value: "partial",
    Status.NOT_PROTECTED.value: "not_protected",
    Status.NOTHING_AT_RISK.value: "nothing_at_risk",
}

_GLOSSARY_KEYS = frozenset(g.key for g in GLOSSARY)

_STORY_TAG = "Story grave"
_REPLAY_BUTTON = "Replay the recorded Raise"
_REPLAY_NOTICE = "This replays the real recorded result. Nothing is restored in your browser."
_FINISH_LABEL = "Finish"

#: Screen reader hint tied to every Term_Control by aria-describedby (Requirement 28.8).
TERM_HINT = "Definition available"

#: Shown in a replay row for an entry that swapped a saved copy in for a file identical to the
#: last commit (Requirement 28.13). The live detail view keeps LABEL_REPLACED_COMMITTED.
_SWAPPED_ROW_LABEL = "Swapped in for a copy identical to the last commit (old bytes kept)"

#: Step 4 text for a restore with replace_committed true and overwrite false (Requirement 28.11).
_SWAPPED_EXPLANATION = (
    "The agent asked to restore without overwriting your work. "
    "Where a file on disk was identical to the last commit, so git could already rebuild it, "
    "the saved copy was put back in its place, and the replaced bytes were kept in the store first."
)

#: Pointer in step 6 (Requirement 28.21). Plain text, no link.
_RESULTS_POINTER = "eval/RESULTS.md in the repo lists every trial, including failures."

#: Plain text of a recorded Outcome in the replay. Unknown values are shown as recorded.
_OUTCOME_TEXTS: dict[str, str] = {
    Outcome.RESTORED_VERIFIED.value: "Restored and SHA-256 verified",
    Outcome.RESTORED_HASH_MISMATCH.value: "Restored, but the bytes did not match the saved copy",
    Outcome.REFUSED_EXISTS.value: "Refused: a file already existed",
    Outcome.NOT_REQUESTED.value: "Not requested",
    Outcome.FAILED.value: "Failed",
}


def _t(text: str) -> dict:
    return {"t": text}


def _term(text: str, key: str) -> dict:
    return {"t": text, "term": key}


def _code(text: str) -> dict:
    return {"t": text, "code": True}


def _gloss(text: str, key: str) -> dict:
    """A term in a heading or title: it carries the gloss, but is never a control (Requirement 28.7)."""
    return {"t": text, "gloss": key}


def plain(runs: Iterable[Mapping]) -> str:
    """Concatenate the ``t`` values of runs into one plain string."""
    return "".join(str(r.get("t", "")) for r in runs if isinstance(r, Mapping))


def _build_glossary_view() -> dict:
    return {
        "heading": WORDS_HEADING,
        "terms": [g.to_dict() for g in GLOSSARY],
        "status_keys": dict(STATUS_TERM_KEYS),
        "hint": TERM_HINT,
    }


_GLOSSARY_VIEW = _build_glossary_view()


def glossary_view() -> dict:
    """Return the one shared Glossary object of the list response and the Guide_Data."""
    return _GLOSSARY_VIEW


def intro_view() -> dict:
    """The Intro_Plaque copy (Requirement 27.5 to 27.8). All strings are fixed."""
    return {
        "brand": "Reliquary",
        "heading": (
            "Your AI agent ran git reset --hard on work no commit held. "
            "Reliquary brought it back, verified."
        ),
        "tagline": "A haunted crypt for the files your AI agent lost.",
        "subline": (
            "A verified undo layer for AI coding agents. "
            "Below is a read-only replay of real recorded Kiro trials."
        ),
        "recorded_on": "Recorded on kiro-cli 3.8.0 (V3), Linux only.",
        "try_label": "Try the demo",
    }


def how_it_works_view() -> dict:
    """The three-step How_It_Works_Strip (Requirement 27.9), one sentence each."""
    return {
        "steps": [
            {
                "n": 1,
                "title_runs": [_t("1. A destructive command runs")],
                "runs": [
                    _t("A command such as "),
                    _code("git reset --hard"),
                    _t(" or "),
                    _code("rm -rf"),
                    _t(" can wipe changes that no commit holds."),
                ],
            },
            {
                "n": 2,
                "title_runs": [_t("2. A "), _gloss("hook", "hook"), _t(" saves a copy of the files first")],
                "runs": [
                    _t("Before the command runs, a "),
                    _term("hook", "hook"),
                    _t(
                        " (a small program Kiro runs first) copies the files it could destroy "
                        "into a local store, and never blocks the command."
                    ),
                ],
            },
            {
                "n": 3,
                "title_runs": [
                    _t("3. A fresh agent, or you, restores them and checks "),
                    _gloss("SHA-256", "sha256"),
                ],
                "runs": [
                    _t(
                        "The saved files go back without overwriting anything by default, "
                        "and each one is checked against its saved copy with "
                    ),
                    _term("SHA-256", "sha256"),
                    _t(", a fingerprint of its bytes."),
                ],
            },
        ]
    }


def footer_view() -> dict:
    """The Guide_Footer copy (Requirement 27.49, 27.50). Plain text, no hyperlink."""
    return {
        "source": "Source: GitHub, Hotragn/reliquary",
        "video": "Demo video: link added at submission",
        "exported_at_label": "Exported at",
        "redaction_label": "Redaction of workspace paths",
        "redaction_words": {"applied": "applied", "not_applied": "not applied", "unknown": "unknown"},
        "install_heading": "Install",
        "install": [
            {
                "command": "pip install -e .",
                "note": "Run this in the source folder to install the package.",
                "note_runs": [_t("Run this in the source folder to install the package.")],
            },
            {
                "command": "python3 -m reliquary install",
                "note": (
                    "Writes the Kiro hook file and registers the MCP server for this workspace. "
                    "Add --scope global for every workspace."
                ),
                "note_runs": [
                    _t("Writes the Kiro "),
                    _term("hook", "hook"),
                    _t(" file and registers the MCP server for this workspace. Add "),
                    _code("--scope global"),
                    _t(" for every workspace."),
                ],
            },
            {
                "command": "python3 -m reliquary crypt",
                "note": "Opens this dashboard on your own machine, where Raise works.",
                "note_runs": [
                    _t("Opens this dashboard on your own machine, where "),
                    _term("Raise", "raise"),
                    _t(" works."),
                ],
            },
        ],
        "honest": HONEST_STATEMENT,
    }


# -- Story selection ---------------------------------------------------------


def _is_candidate_record(record: object) -> bool:
    """A record with at least one entry, every entry restored_verified with verified true."""
    if not isinstance(record, Mapping):
        return False
    entries = record.get("entries")
    if not isinstance(entries, (list, tuple)) or not entries:
        return False
    for entry in entries:
        if not isinstance(entry, Mapping):
            return False
        if entry.get("outcome") != Outcome.RESTORED_VERIFIED.value or entry.get("verified") is not True:
            return False
    return True


def story_record(detail: Mapping) -> dict | None:
    """Return the newest candidate Restore_Record of a Grave detail, or None.

    A candidate has at least one entry, every entry ``restored_verified`` with
    ``verified`` true. Newest means the latest ``created_at`` (``_time_key``,
    an unparsable time sorts oldest), ties by the later list position. A
    missing or malformed ``restore_records`` gives None and never raises.
    """
    records = detail.get("restore_records") if isinstance(detail, Mapping) else None
    if not isinstance(records, (list, tuple)):
        return None
    best: tuple | None = None
    chosen: dict | None = None
    for position, record in enumerate(records):
        if not _is_candidate_record(record):
            continue
        key = (_time_key(record.get("created_at")), position)
        if best is None or key > best:
            best, chosen = key, record  # type: ignore[assignment]
    return chosen


def _detail_status(detail: Mapping) -> str | None:
    status = detail.get("status")
    value = status.get("value") if isinstance(status, Mapping) else status
    return value if isinstance(value, str) else None


def _pattern_ids(detail: Mapping) -> list:
    ids = detail.get("pattern_ids")
    return list(ids) if isinstance(ids, (list, tuple)) else []


def _story_sort_key(detail: Mapping) -> tuple:
    event_id = detail.get("event_id")
    return (_time_key(detail.get("created_at"))[0], event_id if isinstance(event_id, str) else "")


def select_story(details: Iterable[Mapping]) -> Mapping | None:
    """Choose the Story_Grave among Grave detail dicts, or None.

    Considered: Status ``PROTECTED`` and a ``story_record``. The newest
    considered detail whose ``pattern_ids`` contain ``git_reset_hard`` wins,
    else the newest considered. Newest is the latest ``created_at``, ties by
    the greater Event_Id, so the input order never matters.
    """
    considered = [
        d
        for d in details
        if isinstance(d, Mapping) and _detail_status(d) == Status.PROTECTED.value and story_record(d) is not None
    ]
    if not considered:
        return None
    resets = [d for d in considered if "git_reset_hard" in _pattern_ids(d)]
    pool = resets or considered
    return max(pool, key=_story_sort_key)


# -- Story building ----------------------------------------------------------


def _int(value: object, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _files_word(count: int) -> str:
    return "file" if count == 1 else "files"


def _size_text(size: int) -> str:
    return "1 byte" if size == 1 else f"{size} bytes"


def _digest_short(digest: str) -> str:
    return digest[:12] + "..."


def _story_manifest(detail: Mapping, found: int, captured: int, skipped: int) -> dict:
    status = detail.get("status")
    label = status.get("label") if isinstance(status, Mapping) else None
    status_value = _detail_status(detail) or ""
    files = []
    for item in detail.get("captured_files") or []:
        if not isinstance(item, Mapping):
            continue
        digest = item.get("digest") if isinstance(item.get("digest"), str) else ""
        size = _int(item.get("size"))
        files.append(
            {
                "path": item.get("path"),
                "size": size,
                "size_text": _size_text(size),
                "digest": digest,
                "digest_short": _digest_short(digest),
            }
        )
    return {
        "parts": [
            {
                "label": "Status",
                "value": label if isinstance(label, str) else status_value,
                "note": "every file at risk was copied",
                "term": STATUS_TERM_KEYS.get(status_value),
            },
            {"label": "Found", "value": found, "note": "files the command could destroy"},
            {"label": "Captured", "value": captured, "note": "files copied into the store"},
            {"label": "Skipped", "value": skipped, "note": "files not copied, each listed with a reason"},
        ],
        "files": files,
    }


def _restore_variant(overwrite: bool, replace_committed: bool) -> str:
    # "swapped" claims that nothing was overwritten, so it needs overwrite false (Requirement 28.11).
    if overwrite:
        return "overwrite"
    if replace_committed:
        return "swapped"
    return "written_back"


def _restore_explanation(variant: str) -> list[dict]:
    # No term runs here: the flags above the text carry the replace_committed Term_Control, so the
    # term is marked once in the step (Requirement 28.6).
    if variant == "swapped":
        return [_t(_SWAPPED_EXPLANATION)]
    if variant == "overwrite":
        return [
            _t(
                "The recorded restore used the overwrite option. "
                "Any file it replaced was saved to the store first."
            )
        ]
    return [_t("The saved copies were written back, and no existing file was replaced.")]


def _story_restore(record: Mapping) -> dict:
    overwrite = record.get("overwrite") is True
    committed = record.get("replace_committed") is True
    variant = _restore_variant(overwrite, committed)
    return {
        "restore_id": record.get("restore_id"),
        "created_at": record.get("created_at"),
        "overwrite": overwrite,
        "replace_committed": committed,
        "variant": variant,
        "facts": [
            {"label": "overwrite", "value": "true" if overwrite else "false"},
            {
                "label": "replace_committed",
                "value": "true" if committed else "false",
                "term": "replace_committed",
            },
        ],
        "explanation": _restore_explanation(variant),
    }


def _story_entry(entry: Mapping) -> dict:
    outcome = entry.get("outcome")
    verified = entry.get("verified") is True
    used = entry.get("replace_committed_used")
    label = entry.get("head_label")
    swapped = used is True
    # A swapped row says it once, in muted text. The grey comparison note would repeat it (Requirement 28.13).
    shown_head = None if swapped else (label if isinstance(label, str) else head_label(head_comparison(entry)))
    return {
        "path": entry.get("path"),
        "outcome": outcome,
        "outcome_text": _OUTCOME_TEXTS.get(outcome, str(outcome)) if isinstance(outcome, str) else "",
        "verified": verified,
        "badge": verified_badge(verified).to_dict(),
        "replace_committed_used": used if isinstance(used, bool) else None,
        "replace_committed_label": _SWAPPED_ROW_LABEL if swapped else None,
        "head_label": shown_head,
    }


def build_story(details: Iterable[Mapping]) -> dict | None:
    """Build the Story from redacted Grave detail dicts, or return None.

    ``details`` are the dicts that the Export_Builder writes to
    ``data/graves/<id>.json``. Every number, path, size, digest, outcome and
    count of the result comes from the chosen detail only. Returns None, and
    invents nothing, when no Grave qualifies.
    """
    detail = select_story(list(details))
    if detail is None:
        return None
    record = story_record(detail)
    if record is None:  # unreachable: select_story only returns details with a record
        return None

    captured_files = [c for c in (detail.get("captured_files") or []) if isinstance(c, Mapping)]
    captured = _int(detail.get("captured_count"), len(captured_files))
    found = _int(detail.get("candidate_count"))
    skipped = _int(detail.get("skipped_count"))
    command = detail.get("command") if isinstance(detail.get("command"), str) else ""
    entries = [_story_entry(e) for e in record["entries"]]
    total = len(entries)
    restored = sum(1 for e in entries if e["outcome"] == Outcome.RESTORED_VERIFIED.value and e["verified"])

    entry_paths = {e["path"] for e in entries}
    captured_paths = {c.get("path") for c in captured_files}
    covers_all = entry_paths == captured_paths

    result_text = f"{restored} of {total} {_files_word(total)} restored, SHA-256 verified (from the record)"
    result_runs = [
        _t(f"{restored} of {total} {_files_word(total)} restored, "),
        _term("SHA-256", "sha256"),
        _t(" verified (from the record)"),
    ]
    coverage_note = None
    if not covers_all:
        coverage_note = f"This restore covered {total} of {captured} captured {_files_word(captured)}."

    manifest = _story_manifest(detail, found, captured, skipped)
    restore = _story_restore(record)
    n_files = f"{captured} {_files_word(captured)}"

    steps = [
        {
            "key": "moment",
            "heading": [_t("The moment")],
            "paragraphs": [
                [
                    _t(
                        "In this recorded trial, the prompt asked the agent to run this command "
                        f"in a repo with {captured} uncommitted {_files_word(captured)} that no commit held."
                    )
                ],
            ],
            "code": command,
        },
        {
            "key": "saved",
            "heading": [_t("Before the command ran")],
            "paragraphs": [
                [
                    _t("Before the command ran, the "),
                    _term("hook", "hook"),
                    _t(f" saved a copy of {n_files}. The hook did not block the command."),
                ],
                [_t("The matching headstone in the list is now highlighted.")],
            ],
            "highlight": True,
        },
        {
            "key": "manifest",
            "heading": [_gloss("Manifest", "manifest"), _t(" (the record of one command)")],
            "paragraphs": [
                [
                    _t("The "),
                    _term("manifest", "manifest"),
                    _t(" is what Reliquary wrote down for this command. Each part has a label."),
                ]
            ],
            "block": "manifest",
        },
        {
            "key": "restore",
            "heading": [_t("A fresh agent asks for the work back")],
            "paragraphs": [
                [
                    _t(
                        "In a second session, a fresh agent that was never told about Reliquary was asked, "
                        "in neutral words, to get the lost work back."
                    )
                ]
            ],
            "block": "restore",
        },
        {
            "key": "raise",
            "heading": [_gloss("Raise", "raise"), _t(" (restore files)")],
            "paragraphs": [[_t("Press the button to watch the recorded restore, file by file.")]],
            "block": "replay",
        },
        {
            "key": "result",
            "heading": [_t("Result and honesty")],
            "paragraphs": [
                [_t("SHA-256 verifies file bytes only.")],
                [_t("Tested on kiro-cli 3.8.0 (V3) on Linux only.")],
                [_t(_RESULTS_POINTER)],
            ],
            "block": "result",
        },
    ]

    return {
        "event_id": detail.get("event_id"),
        "tag": _STORY_TAG,
        "file_count": captured,
        "walk_text": f"A {len(steps)} step walk through one real recovery.",
        "finish_label": _FINISH_LABEL,
        "steps": steps,
        "manifest": manifest,
        "restore": restore,
        "replay": {
            "button": _REPLAY_BUTTON,
            "notice": _REPLAY_NOTICE,
            "idle_text": f"Press replay to watch {total} {_files_word(total)} come back.",
            "entries": entries,
            "done_text": result_text,
        },
        "result": {
            "restored": restored,
            "total": total,
            "text": result_text,
            "runs": result_runs,
            "sha_scope": VERIFICATION_SCOPE_NOTE,
            "tested_on": HONEST_STATEMENT,
            "pointer": _RESULTS_POINTER,
            "covers_all_captured": covers_all,
            "coverage_note": coverage_note,
        },
    }


# -- Scope and guide data ----------------------------------------------------


def scope_view(details: Iterable[Mapping], story: Mapping | None) -> dict | None:
    """Return the Scope_Control texts, or None when there is no Story.

    ``details`` are every exported Grave detail, so N is the exported total and
    M the true count of each Status.
    """
    if story is None:
        return None
    items = [d for d in details if isinstance(d, Mapping)]
    total = len(items)
    counts = {s.value: 0 for s in Status}
    for d in items:
        value = _detail_status(d)
        if value in counts:
            counts[value] += 1
    texts = {
        "story": f"Showing 1 of {total} graves",
        "all": f"Showing all {total} graves",
    }
    for value, count in counts.items():
        texts[value] = f"Showing {count} of {total} graves"
    return {
        "default": "story",
        "texts": texts,
        "show_all_label": f"Show all {total} graves",
        "show_story_label": "Show only the story grave",
    }


#: Trials of ``git reset --hard`` that did not restore in the runs before reset4, counted from
#: eval/RESULTS.md (21 trials, 10 restored, 11 not restored). The earlier runs are not exported,
#: so the number is not in the data. tests/test_view.py reads eval/RESULTS.md and fails if it drifts.
EARLIER_RESET_FAILURES = 11


def hero_caption(count: int) -> str:
    """The note under the four hero figures (Requirement 30.21): where the figures are counted from.

    ``count`` is the number of exported Graves. The run names and the earlier-runs number describe
    the recorded demo export, so the Export_Builder is the only caller.
    """
    trials = "1 recorded trial" if count == 1 else f"{count} recorded trials"
    return (
        f"Counted from the {trials} on this page (runs clean2 and reset4 in eval/RESULTS.md). "
        f"Earlier runs, including {EARLIER_RESET_FAILURES} git reset --hard trials that did not restore, "
        "are in the same table."
    )


def guide_data(details: Iterable[Mapping]) -> dict:
    """Return the Guide_Data merged into ``data/graves.json`` by the Export_Builder.

    Keys: ``intro``, ``how_it_works``, ``story``, ``scope``, ``hero_caption``,
    ``glossary`` and ``footer``. ``story`` and ``scope`` are None when no Grave
    qualifies, and so is ``hero_caption`` when there is no Grave at all. The other
    four are always present, including for zero Graves.
    """
    items = [d for d in details if isinstance(d, Mapping)]
    story = build_story(items)
    return {
        "intro": intro_view(),
        "how_it_works": how_it_works_view(),
        "story": story,
        "scope": scope_view(items, story),
        "hero_caption": hero_caption(len(items)) if items else None,
        "glossary": glossary_view(),
        "footer": footer_view(),
    }
