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

Later tasks add the summary, list, detail, raise preview and raise response
builders below the primitives, in this same file.

CSS classes and icon ids match ``static/index.html`` and ``static/css/theme.css``.
The closed sets come from ``reliquary.manifest``. The tables here are keyed by
the enum values, and tests iterate the real enums, so a new member without a
label is caught there.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ..manifest import Outcome, OutcomeReason, ReasonCode, Status

__all__ = [
    "HONEST_STATEMENT",
    "VERIFICATION_SCOPE_NOTE",
    "NO_OVERWRITE_NOTE",
    "NOT_PROTECTED_NOTICE",
    "NOTHING_AT_RISK_NOTICE",
    "IGNORED_FILES_STATEMENT",
    "EXPORT_RAISE_DISABLED_NOTE",
    "EXPORT_TARGET_NOT_CHECKED",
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
    ``reason_code`` and ``reason_label``. ``reason_code`` and ``reason_label``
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
        "reason_code": code,
        "reason_label": reason_code_label(code) if code is not None else None,
    }
