"""Tests for reliquary.crypt.view.

Sections (one per property, appended in task order):

1. Shared helpers and strategies.
2. Property 29: status rendering is exact, distinct, and reserves favorable
   language (task 4.4).

Later tasks (4.5 to 4.19) append their own sections below, one at a time.

All data is synthetic. Nothing here touches the Store or the file system.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

import crypt_helpers as ch
from reliquary.crypt import view
from reliquary.manifest import Manifest, Outcome, OutcomeReason, Status

# At least 100 examples per property, as the spec requires.
PBT = settings(max_examples=150, deadline=None)

# ---------------------------------------------------------------------------
# 1. Shared helpers and strategies
# ---------------------------------------------------------------------------

FAVORABLE = re.compile(r"protected|safety net", re.IGNORECASE)

# Keys that hold data recorded in the Manifest (or ids and times), not wording
# written by view.py. Recorded text may legitimately say anything, so the
# favorable-language check does not apply to these.
RECORDED_KEYS = frozenset(
    {
        "event_id",
        "created_at",
        "command",
        "short_command",  # a cut of the recorded command, so recorded data (task 13)
        "pattern_ids",
        "workspace",
        "git_root",
        "base_cwd",
        "effective_cwd",
        "raw_tool_input_cwd",
        "raw_top_level_cwd",
        "status_reasons",
        "warnings",
        "captured_files",
        "restore_records",
        "path",
        "reason_code",
    }
)

# The four fields of a status view that carry the status name by design:
# the value, label, icon id and css class (for example "NOT PROTECTED").
STATUS_NAME_KEYS = ("value", "label", "icon", "css_class")

EXPECTED_LABELS = {
    Status.PROTECTED: "PROTECTED",
    Status.PARTIAL: "PARTIAL",
    Status.NOT_PROTECTED: "NOT PROTECTED",
    Status.NOTHING_AT_RISK: "NOTHING AT RISK",
}
EXPECTED_ICONS = {
    Status.PROTECTED: "icon-protected",
    Status.PARTIAL: "icon-partial",
    Status.NOT_PROTECTED: "icon-not-protected",
    Status.NOTHING_AT_RISK: "icon-nothing-at-risk",
}
EXPECTED_CLASSES = {
    Status.PROTECTED: "status-protected",
    Status.PARTIAL: "status-partial",
    Status.NOT_PROTECTED: "status-not-protected",
    Status.NOTHING_AT_RISK: "status-nothing-at-risk",
}
# A word the candle text must carry for each Status (Requirement 15.3).
CANDLE_KEYWORDS = {
    Status.PROTECTED: "steady",
    Status.PARTIAL: "guttering",
    Status.NOT_PROTECTED: "extinguished",
    Status.NOTHING_AT_RISK: "unlit",
}

statuses = st.sampled_from(list(Status))
# A Status given either as the enum member or as its plain string value.
status_inputs = statuses.flatmap(
    lambda s: st.sampled_from([s, s.value]).map(lambda v: (s, v))
)
non_favorable_statuses = st.sampled_from([s for s in Status if s is not Status.PROTECTED])


def _strings(obj: Any, skip: frozenset[str] = RECORDED_KEYS) -> list[str]:
    """Every string in a nested structure, skipping values under `skip` keys."""
    found: list[str] = []
    if isinstance(obj, str):
        found.append(obj)
    elif isinstance(obj, dict):
        for key, value in obj.items():
            if key not in skip:
                found.extend(_strings(value, skip))
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            found.extend(_strings(value, skip))
    return found


def _without_status_names(status: dict) -> dict:
    """A status view minus the fields that carry the status name by design."""
    return {k: v for k, v in status.items() if k not in STATUS_NAME_KEYS}


def authored_strings_of_detail(detail: dict) -> list[str]:
    """Strings in a grave detail that view.py wrote (not recorded Manifest data)."""
    rest = {k: v for k, v in detail.items() if k != "status"}
    return _strings(rest) + _strings(_without_status_names(detail["status"]))


def authored_strings_of_summary(summary: dict) -> list[str]:
    """Strings in a grave summary that view.py wrote (not recorded Manifest data)."""
    rest = {k: v for k, v in summary.items() if k not in ("status", "status_view")}
    return _strings(rest) + _strings(_without_status_names(summary["status_view"]))


def manifests_with(status: Status) -> st.SearchStrategy[Manifest]:
    return ch.manifest_objects(statuses=(status,))


@st.composite
def preview_results(draw: Any, m: Manifest) -> dict:
    """A restore.preview-shaped result for a Manifest, with any Outcome pairing."""
    paths = [c.path for c in m.captured_files] + [s.path for s in m.skipped_files]
    entries = []
    for path in paths:
        entries.append(
            {
                "path": path,
                "outcome": draw(st.sampled_from([o.value for o in Outcome])),
                "outcome_reason": draw(
                    st.none() | st.sampled_from([r.value for r in OutcomeReason])
                ),
                "skip_reason_code": None,
            }
        )
    return {"entries": entries}


# ---------------------------------------------------------------------------
# 2. Property 29: status rendering is exact, distinct, and reserves favorable
#    language (task 4.4)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 29: Status rendering is exact, distinct, and reserves favorable language
# Validates: Requirements 5.1, 5.2, 5.3, 5.4, 5.5, 5.7, 5.8, 15.3


@PBT
@given(status_inputs)
def test_status_view_labels_are_exact(pair: tuple[Status, Any]) -> None:
    # Feature: crypt-dashboard, Property 29: Status rendering is exact, distinct, and reserves favorable language
    # **Validates: Requirements 5.1, 5.3, 5.8**
    status, given_value = pair
    sv = view.status_view(given_value)
    assert sv["value"] == status.value
    assert sv["label"] == EXPECTED_LABELS[status]
    assert sv["icon"] == EXPECTED_ICONS[status]
    assert sv["css_class"] == EXPECTED_CLASSES[status]
    # The candle mapping is stated as text (Requirement 15.3).
    assert sv["candle"] and sv["candle_text"]
    assert CANDLE_KEYWORDS[status] in sv["candle_text"].lower()


@PBT
@given(statuses, statuses)
def test_each_status_is_visually_and_textually_distinct(a: Status, b: Status) -> None:
    # Feature: crypt-dashboard, Property 29: Status rendering is exact, distinct, and reserves favorable language
    # **Validates: Requirements 5.2, 5.3, 15.3**
    va, vb = view.status_view(a), view.status_view(b)
    for key in ("value", "label", "icon", "css_class", "candle", "candle_text"):
        if a is b:
            assert va[key] == vb[key]
        else:
            assert va[key] != vb[key], key


def test_all_status_views_cover_the_closed_set_without_collisions() -> None:
    # **Validates: Requirements 5.2, 5.3**
    views = view.all_status_views()
    assert [v["value"] for v in views] == [s.value for s in Status]
    for key in ("label", "icon", "css_class", "candle", "candle_text"):
        assert len({v[key] for v in views}) == len(Status), key


@PBT
@given(non_favorable_statuses)
def test_favorable_language_absent_outside_protected(status: Status) -> None:
    # Feature: crypt-dashboard, Property 29: Status rendering is exact, distinct, and reserves favorable language
    # **Validates: Requirements 5.7**
    sv = view.status_view(status)
    for key in ("candle", "candle_text", "notice"):
        text = sv[key]
        if text is not None:
            assert not FAVORABLE.search(text), (key, text)
    # The name of the status itself is the only place the word may appear,
    # and only as NOT PROTECTED.
    if status is Status.NOT_PROTECTED:
        assert sv["label"] == "NOT PROTECTED"
    else:
        assert not FAVORABLE.search(sv["label"])
        assert not FAVORABLE.search(sv["icon"])
        assert not FAVORABLE.search(sv["css_class"])


def test_not_protected_carries_its_notice() -> None:
    # **Validates: Requirements 5.4**
    notice = view.status_view(Status.NOT_PROTECTED)["notice"]
    assert notice == view.NOT_PROTECTED_NOTICE
    assert "no files from this command can be relied on" in notice
    assert "recoverable from the Store" in notice
    assert view.status_view(Status.PROTECTED)["notice"] is None
    assert view.status_view(Status.PARTIAL)["notice"] is None


@PBT
@given(
    st.one_of(
        st.text(max_size=20),
        st.none(),
        st.integers(),
        st.sampled_from(["protected", "PROTECTED ", "not_protected", "Partial", ""]),
    )
)
def test_unknown_status_is_never_shown_with_a_favorable_look(value: Any) -> None:
    # Feature: crypt-dashboard, Property 29: Status rendering is exact, distinct, and reserves favorable language
    # **Validates: Requirements 5.8**
    if value in {s.value for s in Status}:
        assert view.status_view(value)["value"] == value
    else:
        with pytest.raises(ValueError):
            view.status_view(value)


# --- through to_grave_summary and to_grave_detail -------------------------


@PBT
@given(statuses.flatmap(lambda s: manifests_with(s).map(lambda m: (s, m))))
def test_summary_and_detail_render_the_recorded_status_exactly(
    pair: tuple[Status, Manifest],
) -> None:
    # Feature: crypt-dashboard, Property 29: Status rendering is exact, distinct, and reserves favorable language
    # **Validates: Requirements 5.1, 5.2, 5.8**
    status, m = pair
    assert m.status is status or m.status == status
    summary = view.to_grave_summary(m).to_dict()
    detail = view.to_grave_detail(m)

    expected = view.status_view(status)
    assert summary["status"] == status.value
    assert summary["status_view"] == expected
    assert detail["status"] == expected
    assert detail["status"]["label"] == EXPECTED_LABELS[status]
    assert detail["status"]["icon"] == EXPECTED_ICONS[status]
    assert detail["status"]["css_class"] == EXPECTED_CLASSES[status]

    # Status_Reasons are shown exactly as recorded (Requirement 5.8).
    assert detail["status_reasons"] == [
        {"code": r.code, "message": r.message, "detail": r.detail}
        for r in m.status_reasons
    ]
    # Skipped files keep their recorded Reason_Code.
    assert [s["reason_code"] for s in detail["skipped_files"]] == [
        sk.reason_code.value for sk in m.skipped_files
    ]


@PBT
@given(manifests_with(Status.NOT_PROTECTED))
def test_not_protected_grave_shows_label_notice_and_every_reason(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 29: Status rendering is exact, distinct, and reserves favorable language
    # **Validates: Requirements 5.3, 5.4**
    detail = view.to_grave_detail(m)
    assert detail["status"]["label"] == "NOT PROTECTED"
    assert detail["status"]["notice"] == view.NOT_PROTECTED_NOTICE
    assert len(detail["status_reasons"]) == len(m.status_reasons) >= 1
    summary = view.to_grave_summary(m).to_dict()
    assert summary["status_view"]["label"] == "NOT PROTECTED"
    assert summary["status_view"]["css_class"] == "status-not-protected"


@PBT
@given(manifests_with(Status.PARTIAL))
def test_partial_grave_shows_counts_and_every_reason(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 29: Status rendering is exact, distinct, and reserves favorable language
    # **Validates: Requirements 5.5**
    detail = view.to_grave_detail(m)
    assert detail["captured_count"] == len(m.captured_files)
    assert detail["skipped_count"] == len(m.skipped_files)
    assert len(detail["status_reasons"]) == len(m.status_reasons) >= 1
    summary = view.to_grave_summary(m).to_dict()
    assert summary["captured_count"] == len(m.captured_files)
    assert summary["skipped_count"] == len(m.skipped_files)


@PBT
@given(manifests_with(Status.NOTHING_AT_RISK))
def test_nothing_at_risk_grave_states_nothing_was_captured(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 29: Status rendering is exact, distinct, and reserves favorable language
    # **Validates: Requirements 5.2, 15.3**
    detail = view.to_grave_detail(m)
    assert detail["status"]["notice"] == "no files were at risk, nothing was captured"
    assert detail["captured_count"] == 0
    assert detail["can_be_raised_count"] == 0


@PBT
@given(
    non_favorable_statuses.flatmap(lambda s: manifests_with(s)).flatmap(
        lambda m: st.tuples(st.just(m), st.none() | preview_results(m))
    )
)
def test_favorable_language_absent_from_non_protected_summary_and_detail(
    pair: tuple[Manifest, Any],
) -> None:
    # Feature: crypt-dashboard, Property 29: Status rendering is exact, distinct, and reserves favorable language
    # **Validates: Requirements 5.7**
    m, preview = pair
    detail = view.to_grave_detail(m, preview)
    summary = view.to_grave_summary(m).to_dict()
    for text in authored_strings_of_detail(detail) + authored_strings_of_summary(summary):
        assert not FAVORABLE.search(text), text

    # The status name fields are the only authored place the word appears.
    status = detail["status"]
    if m.status is Status.NOT_PROTECTED:
        assert status["label"] == "NOT PROTECTED"
    else:
        for key in STATUS_NAME_KEYS:
            assert not FAVORABLE.search(status[key]), key


@PBT
@given(manifests_with(Status.NOT_PROTECTED).map(lambda m: [m]) | st.just([]))
def test_not_protected_list_rows_carry_their_status_and_no_favorable_wording(
    items: list[Manifest],
) -> None:
    # Feature: crypt-dashboard, Property 29: Status rendering is exact, distinct, and reserves favorable language
    # **Validates: Requirements 5.3, 5.7**
    listing = view.to_grave_list(items)
    for grave in listing["graves"]:
        assert grave["status_view"]["label"] == "NOT PROTECTED"
        for text in authored_strings_of_summary(grave):
            assert not FAVORABLE.search(text), text
    # The hero figure "N NOT PROTECTED" (Requirement 25.2) carries the status name by design,
    # like status_view.label, so `hero` is exempt here. Property 80 pins its exact wording.
    for text in _strings(
        {k: v for k, v in listing.items() if k not in ("graves", "errors", "hero", "glossary")}
    ):
        assert not FAVORABLE.search(text), text


# ---------------------------------------------------------------------------
# 3. Property 20: verified-badge rendering is total and exact (task 4.5)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 20: Verified-badge rendering is total and exact
# Validates: Requirements 11.1, 11.2, 11.3, 11.4, 11.5

EXPECTED_BADGE_TEXT = {True: "SHA-256 verified", False: "NOT verified", None: "not restored"}

verified_states = st.sampled_from([True, False, None])


def _all_restore_entries(m: Manifest) -> list:
    return [e for record in m.restore_records for e in record.entries]


def test_badge_text_is_exact_for_the_three_states() -> None:
    # **Validates: Requirements 11.1, 11.2, 11.3**
    assert view.verified_badge(True).text == "SHA-256 verified"
    assert view.verified_badge(False).text == "NOT verified"
    assert view.verified_badge(None).text == "not restored"


def test_badges_are_distinct_in_every_visual_field() -> None:
    # **Validates: Requirements 11.4**
    badges = [view.verified_badge(v).to_dict() for v in (True, False, None)]
    for key in ("text", "css_class", "icon", "accessible_name"):
        assert len({b[key] for b in badges}) == 3, key


@PBT
@given(verified_states)
def test_verified_badge_is_total_exact_and_carries_the_scope_note(verified: Any) -> None:
    # Feature: crypt-dashboard, Property 20: Verified-badge rendering is total and exact
    # **Validates: Requirements 11.1, 11.2, 11.3, 11.4, 11.5**
    badge = view.verified_badge(verified)
    assert badge.text == EXPECTED_BADGE_TEXT[verified]
    assert badge.css_class and badge.icon and badge.accessible_name
    assert badge.text in badge.accessible_name
    assert badge.note == view.VERIFICATION_SCOPE_NOTE == "SHA-256 verifies file bytes only"
    assert badge.to_dict()["note"] == view.VERIFICATION_SCOPE_NOTE


@PBT
@given(verified_states, verified_states)
def test_badge_css_class_is_distinct_exactly_when_the_state_differs(a: Any, b: Any) -> None:
    # Feature: crypt-dashboard, Property 20: Verified-badge rendering is total and exact
    # **Validates: Requirements 11.4**
    ba, bb = view.verified_badge(a), view.verified_badge(b)
    assert (ba.css_class == bb.css_class) == (a is b)
    assert (ba.icon == bb.icon) == (a is b)


@PBT
@given(
    st.one_of(
        st.integers(),
        st.text(max_size=12),
        st.floats(allow_nan=True),
        st.lists(st.integers(), max_size=2),
        st.sampled_from([0, 1, "true", "false", "True"]),
    )
)
def test_a_value_that_is_not_a_bool_is_never_shown_as_verified(value: Any) -> None:
    # Feature: crypt-dashboard, Property 20: Verified-badge rendering is total and exact
    # **Validates: Requirements 11.1, 11.3**
    badge = view.verified_badge(value)
    assert badge.text == "not restored"
    assert badge.text != "SHA-256 verified"


@PBT
@given(ch.manifest_objects())
def test_every_recorded_restore_entry_gets_the_matching_badge_and_note(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 20: Verified-badge rendering is total and exact
    # **Validates: Requirements 11.1, 11.2, 11.3, 11.4, 11.5**
    detail = view.to_grave_detail(m)
    shown = [e for record in detail["restore_records"] for e in record["entries"]]
    recorded = _all_restore_entries(m)
    assert len(shown) == len(recorded)

    for record in detail["restore_records"]:
        assert record["badge_note"] == view.VERIFICATION_SCOPE_NOTE
    for entry in shown:
        badge = entry["badge"]
        assert badge["text"] == EXPECTED_BADGE_TEXT[entry["verified"]]
        assert badge["note"] == view.VERIFICATION_SCOPE_NOTE
        assert badge["css_class"] == view.verified_badge(entry["verified"]).css_class

    # The multiset of badges equals the multiset of recorded verified values.
    expected = sorted(EXPECTED_BADGE_TEXT[e.verified] for e in recorded)
    assert sorted(e["badge"]["text"] for e in shown) == expected
    # An entry is never shown as verified unless it was recorded as verified true.
    assert sum(e["badge"]["text"] == "SHA-256 verified" for e in shown) == sum(
        e.verified is True for e in recorded
    )


# ---------------------------------------------------------------------------
# 4. Property 11: recoverability labeling is total and exact (task 4.6)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 11: Recoverability labeling is total and exact
# Validates: Requirements 7.2, 7.3, 7.4, 7.5, 7.6

from reliquary.manifest import ReasonCode  # noqa: E402

ALL_OUTCOMES = list(Outcome)
ALL_OUTCOME_REASONS: list[OutcomeReason | None] = [None, *OutcomeReason]
ALL_REASON_CODES: list[ReasonCode | None] = [None, *ReasonCode]

# Reasons that win over the Outcome in the mapping table.
PRIORITY_REASONS = {
    OutcomeReason.NOT_CAPTURED,
    OutcomeReason.BLOB_MISSING,
    OutcomeReason.OUTSIDE_WORKSPACE,
}

DESIGN_LABELS = {
    "Can be raised",
    "Refused: a file already exists at the target",
    "Cannot be raised: stored copy is missing",
    "Refused: target is outside the recorded workspace",
    "Not captured",
}

outcomes = st.sampled_from(ALL_OUTCOMES)
outcome_reasons = st.sampled_from(ALL_OUTCOME_REASONS)
reason_codes = st.sampled_from(ALL_REASON_CODES)
# Each of the three may be given as the enum member or as its plain value.
as_member_or_value = st.booleans()


def _plain(item: Any, as_value: bool) -> Any:
    return item.value if (as_value and item is not None) else item


def test_design_label_constants_match_the_design_table() -> None:
    # **Validates: Requirements 7.2, 7.3, 7.4, 7.5, 7.6**
    assert {
        view.LABEL_CAN_BE_RAISED,
        view.LABEL_REFUSED_EXISTS,
        view.LABEL_BLOB_MISSING,
        view.LABEL_OUTSIDE_WORKSPACE,
        view.LABEL_NOT_CAPTURED,
    } == DESIGN_LABELS


def test_every_combination_of_the_closed_sets_gets_a_non_empty_label() -> None:
    # Feature: crypt-dashboard, Property 11: Recoverability labeling is total and exact
    # **Validates: Requirements 7.2, 7.3, 7.4, 7.5, 7.6**
    count = 0
    for outcome in ALL_OUTCOMES:
        for reason in ALL_OUTCOME_REASONS:
            for code in ALL_REASON_CODES:
                label = view.recoverability_label(outcome, reason, code)
                assert isinstance(label, str) and label.strip()
                assert view.recoverability_label(outcome.value, _plain(reason, True), _plain(code, True)) == label
                v = view.recoverability_view(outcome, reason, code)
                assert v["label"] == label and v["css_class"]
                count += 1
    assert count == len(ALL_OUTCOMES) * len(ALL_OUTCOME_REASONS) * len(ALL_REASON_CODES)


@PBT
@given(outcomes, outcome_reasons, reason_codes, as_member_or_value)
def test_recoverability_label_is_total_and_never_empty(
    outcome: Outcome, reason: OutcomeReason | None, code: ReasonCode | None, as_value: bool
) -> None:
    # Feature: crypt-dashboard, Property 11: Recoverability labeling is total and exact
    # **Validates: Requirements 7.2, 7.3, 7.4, 7.5, 7.6**
    label = view.recoverability_label(
        _plain(outcome, as_value), _plain(reason, as_value), _plain(code, as_value)
    )
    assert isinstance(label, str) and label.strip()
    assert "\u2014" not in label and "\u2013" not in label


@PBT
@given(
    st.one_of(st.none(), st.text(max_size=15), st.integers()),
    st.one_of(st.none(), st.text(max_size=15), st.integers()),
    st.one_of(st.none(), st.text(max_size=15), st.integers()),
)
def test_recoverability_label_never_raises_on_values_outside_the_closed_sets(
    outcome: Any, reason: Any, code: Any
) -> None:
    # Feature: crypt-dashboard, Property 11: Recoverability labeling is total and exact
    # **Validates: Requirements 7.2, 7.3, 7.4, 7.5, 7.6**
    label = view.recoverability_label(outcome, reason, code)
    assert isinstance(label, str) and label.strip()
    # An unknown combination is never shown as raisable.
    assert label != view.LABEL_CAN_BE_RAISED or outcome == Outcome.RESTORED_VERIFIED.value
    assert view.recoverability_view(outcome, reason, code)["label"] == label


@PBT
@given(outcomes, as_member_or_value)
def test_design_table_row_can_be_raised(outcome: Outcome, as_value: bool) -> None:
    # Feature: crypt-dashboard, Property 11: Recoverability labeling is total and exact
    # **Validates: Requirements 7.2**
    assert (
        view.recoverability_label(_plain(Outcome.RESTORED_VERIFIED, as_value), None, None)
        == "Can be raised"
    )
    # Raisable wording never appears for any other Outcome without a reason.
    if outcome is not Outcome.RESTORED_VERIFIED:
        assert view.recoverability_label(outcome, None, None) != "Can be raised"


@PBT
@given(
    st.sampled_from([r for r in OutcomeReason if r not in PRIORITY_REASONS] + [None]),
    reason_codes,
)
def test_design_table_row_refused_exists(reason: OutcomeReason | None, code: ReasonCode | None) -> None:
    # Feature: crypt-dashboard, Property 11: Recoverability labeling is total and exact
    # **Validates: Requirements 7.3**
    assert (
        view.recoverability_label(Outcome.REFUSED_EXISTS, reason, code)
        == "Refused: a file already exists at the target"
    )


@PBT
@given(outcomes, reason_codes)
def test_design_table_rows_blob_missing_and_outside_workspace_for_any_outcome(
    outcome: Outcome, code: ReasonCode | None
) -> None:
    # Feature: crypt-dashboard, Property 11: Recoverability labeling is total and exact
    # **Validates: Requirements 7.4, 7.5**
    assert (
        view.recoverability_label(outcome, OutcomeReason.BLOB_MISSING, code)
        == "Cannot be raised: stored copy is missing"
    )
    assert (
        view.recoverability_label(outcome, OutcomeReason.OUTSIDE_WORKSPACE, code)
        == "Refused: target is outside the recorded workspace"
    )


@PBT
@given(outcomes, outcome_reasons, reason_codes)
def test_not_captured_label_if_and_only_if_the_reason_is_not_captured(
    outcome: Outcome, reason: OutcomeReason | None, code: ReasonCode | None
) -> None:
    # Feature: crypt-dashboard, Property 11: Recoverability labeling is total and exact
    # **Validates: Requirements 7.6**
    label = view.recoverability_label(outcome, reason, code)
    assert (label == "Not captured") == (reason is OutcomeReason.NOT_CAPTURED)


@PBT
@given(reason_codes)
def test_not_captured_carries_the_original_reason_code_label(code: ReasonCode | None) -> None:
    # Feature: crypt-dashboard, Property 11: Recoverability labeling is total and exact
    # **Validates: Requirements 7.6**
    v = view.recoverability_view(Outcome.FAILED, OutcomeReason.NOT_CAPTURED, code)
    assert v["label"] == "Not captured"
    if code is None:
        assert v["reason_code"] is None and v["reason_label"] is None
    else:
        assert v["reason_code"] == code.value
        assert v["reason_label"] == view.REASON_CODE_LABELS[code.value]
        assert v["reason_label"].strip()


@PBT
@given(outcomes, outcome_reasons, reason_codes)
def test_reason_code_is_carried_only_with_the_not_captured_label(
    outcome: Outcome, reason: OutcomeReason | None, code: ReasonCode | None
) -> None:
    # Feature: crypt-dashboard, Property 11: Recoverability labeling is total and exact
    # **Validates: Requirements 7.6**
    v = view.recoverability_view(outcome, reason, code)
    if v["label"] != "Not captured":
        assert v["reason_code"] is None and v["reason_label"] is None


@PBT
@given(outcomes, outcome_reasons, reason_codes)
def test_favorable_wording_is_reserved_for_a_restorable_outcome(
    outcome: Outcome, reason: OutcomeReason | None, code: ReasonCode | None
) -> None:
    # Feature: crypt-dashboard, Property 11: Recoverability labeling is total and exact
    # **Validates: Requirements 7.2, 7.3, 7.4, 7.5, 7.6**
    v = view.recoverability_view(outcome, reason, code)
    label = v["label"]
    # The favorable label and the favorable css class need a predicted
    # restored_verified outcome and no blocking reason.
    if label == view.LABEL_CAN_BE_RAISED:
        assert outcome is Outcome.RESTORED_VERIFIED
        assert reason is None or reason not in PRIORITY_REASONS
    assert (v["css_class"] == "recover-can") == (label == view.LABEL_CAN_BE_RAISED)
    # No label claims protection or a safety net (those words belong to Status).
    assert not FAVORABLE.search(label)
    # A blocked or refused file never reads as raisable.
    if outcome is not Outcome.RESTORED_VERIFIED:
        assert "can be raised" not in label.lower().replace("cannot be raised", "")


# ---------------------------------------------------------------------------
# 5. Property 12: the "can be raised" count matches the tally (task 4.7)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 12: The "can be raised" count matches the tally
# Validates: Requirements 7.8

# Biased so that "Can be raised" entries are common: restored_verified always has
# no reason in a real preview.
_outcome_and_reason = st.one_of(
    st.just((Outcome.RESTORED_VERIFIED.value, None)),
    st.tuples(
        st.sampled_from([o.value for o in Outcome]),
        st.none() | st.sampled_from([r.value for r in OutcomeReason]),
    ),
)


@st.composite
def free_preview_entries(draw: Any) -> list[dict]:
    """Preview-shaped entries with arbitrary paths and outcome pairings."""
    n = draw(st.integers(min_value=0, max_value=12))
    entries = []
    for i in range(n):
        outcome, reason = draw(_outcome_and_reason)
        entries.append(
            {
                "path": f"synthetic/file_{i}.txt",
                "outcome": outcome,
                "outcome_reason": reason,
                "skip_reason_code": draw(st.none() | st.sampled_from([c.value for c in ReasonCode])),
            }
        )
    return entries


def _independent_tally(entries: list[dict]) -> int:
    return sum(
        1
        for e in entries
        if view.recoverability_label(e["outcome"], e["outcome_reason"], e["skip_reason_code"])
        == "Can be raised"
    )


@PBT
@given(ch.manifest_objects(), free_preview_entries())
def test_can_be_raised_count_equals_the_number_of_can_be_raised_entries(
    m: Manifest, entries: list[dict]
) -> None:
    # Feature: crypt-dashboard, Property 12: The "can be raised" count matches the tally
    # **Validates: Requirements 7.8**
    detail = view.to_grave_detail(m, {"entries": entries})
    shown = detail["recoverability"]
    assert len(shown) == len(entries)
    expected = sum(1 for e in shown if e["label"] == "Can be raised")
    assert detail["can_be_raised_count"] == expected == _independent_tally(entries)
    assert 0 <= detail["can_be_raised_count"] <= len(entries)
    assert detail["recoverability_checked"] is True
    n = detail["can_be_raised_count"]
    assert detail["can_be_raised_text"] == (
        "1 file can be raised" if n == 1 else f"{n} files can be raised"
    )


@PBT
@given(ch.manifest_objects().flatmap(lambda m: st.tuples(st.just(m), preview_results(m))))
def test_can_be_raised_count_matches_a_preview_built_from_the_grave_files(
    pair: tuple[Manifest, dict],
) -> None:
    # Feature: crypt-dashboard, Property 12: The "can be raised" count matches the tally
    # **Validates: Requirements 7.8**
    m, preview = pair
    detail = view.to_grave_detail(m, preview)
    assert detail["can_be_raised_count"] == _independent_tally(preview["entries"])
    assert [e["path"] for e in detail["recoverability"]] == [e["path"] for e in preview["entries"]]


@PBT
@given(ch.manifest_objects(), free_preview_entries())
def test_can_be_raised_count_is_the_same_for_a_preview_given_as_objects(
    m: Manifest, entries: list[dict]
) -> None:
    # Feature: crypt-dashboard, Property 12: The "can be raised" count matches the tally
    # **Validates: Requirements 7.8**
    from types import SimpleNamespace

    as_objects = SimpleNamespace(entries=[SimpleNamespace(**e) for e in entries])
    assert (
        view.to_grave_detail(m, as_objects)["can_be_raised_count"]
        == view.to_grave_detail(m, {"entries": entries})["can_be_raised_count"]
        == _independent_tally(entries)
    )


@PBT
@given(ch.manifest_objects())
def test_without_a_preview_nothing_is_counted_and_the_text_says_not_checked(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 12: The "can be raised" count matches the tally
    # **Validates: Requirements 7.8**
    detail = view.to_grave_detail(m)
    assert detail["can_be_raised_count"] == 0
    assert detail["recoverability"] == []
    assert detail["recoverability_checked"] is False
    assert detail["can_be_raised_text"] == view.NOT_CHECKED_TEXT


@PBT
@given(ch.manifest_objects())
def test_can_be_raised_count_singular_and_plural_text(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 12: The "can be raised" count matches the tally
    # **Validates: Requirements 7.8**
    one = {"entries": [{"path": "a", "outcome": "restored_verified", "outcome_reason": None}]}
    two = {"entries": one["entries"] * 2}
    zero = {"entries": []}
    assert view.to_grave_detail(m, one)["can_be_raised_text"] == "1 file can be raised"
    assert view.to_grave_detail(m, two)["can_be_raised_text"] == "2 files can be raised"
    assert view.to_grave_detail(m, zero)["can_be_raised_text"] == "0 files can be raised"


# ---------------------------------------------------------------------------
# 6. Property 30: grave detail rendering is complete and counts are consistent
#    (task 4.8)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 30: Grave detail rendering is complete and counts are consistent
# Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5

from dataclasses import replace  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402

from reliquary.manifest import ManifestParseError, SkippedFile  # noqa: E402


def _fixed_manifest() -> Manifest:
    """A small synthetic Manifest for example tests that need no generated data."""
    return Manifest(
        event_id="evt-fixed",
        created_at="2026-01-01T00:00:00Z",
        command="rm -rf synthetic-target",
        workspace="/reliquary-synthetic/ws",
        status=Status.NOTHING_AT_RISK,
    )


def _parsed(text: str) -> datetime:
    return datetime.fromisoformat(text)


@PBT
@given(ch.manifest_objects())
def test_detail_includes_every_recorded_header_field(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 30: Grave detail rendering is complete and counts are consistent
    # **Validates: Requirements 6.1**
    detail = view.to_grave_detail(m)
    assert detail["command"] == m.command
    assert detail["pattern_ids"] == list(m.pattern_ids)
    assert detail["event_id"] == m.event_id
    assert detail["created_at"] == m.created_at
    assert detail["workspace"] == m.workspace
    assert detail["git_root"] == m.git_root
    assert detail["effective_cwd"] == m.effective_cwd
    assert detail["status"] == view.status_view(m.status)
    assert detail["status_reasons"] == [
        {"code": r.code, "message": r.message, "detail": r.detail} for r in m.status_reasons
    ]
    assert detail["warnings"] == list(m.warnings)


@PBT
@given(ch.manifest_objects(), st.booleans())
def test_detail_lists_one_entry_per_captured_file_with_path_size_digest(
    m: Manifest, exporting: bool
) -> None:
    # Feature: crypt-dashboard, Property 30: Grave detail rendering is complete and counts are consistent
    # **Validates: Requirements 6.2**
    present = {c.digest: True for c in m.captured_files} if exporting else None
    detail = view.to_grave_detail(m, blob_present=present)
    shown = detail["captured_files"]
    assert len(shown) == len(m.captured_files)
    for entry, recorded in zip(shown, m.captured_files):
        assert entry["path"] == recorded.path
        assert entry["size"] == recorded.size
        assert entry["digest"] == recorded.digest


@PBT
@given(ch.manifest_objects())
def test_detail_lists_one_entry_per_skipped_file_with_a_non_empty_label(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 30: Grave detail rendering is complete and counts are consistent
    # **Validates: Requirements 6.3**
    detail = view.to_grave_detail(m)
    shown = detail["skipped_files"]
    assert len(shown) == len(m.skipped_files)
    for entry, recorded in zip(shown, m.skipped_files):
        assert entry["path"] == recorded.path
        assert entry["reason_code"] == recorded.reason_code.value
        assert isinstance(entry["plain_label"], str) and entry["plain_label"].strip()
        assert entry["plain_label"] == view.REASON_CODE_LABELS[recorded.reason_code.value]


@PBT
@given(ch.manifest_objects())
def test_plain_labels_are_distinct_per_reason_code(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 30: Grave detail rendering is complete and counts are consistent
    # **Validates: Requirements 6.3**
    # One Skipped_File for every Reason_Code in the closed set.
    every = [SkippedFile(path=f"synthetic/skipped_{i}.txt", reason_code=c) for i, c in enumerate(ReasonCode)]
    detail = view.to_grave_detail(replace(m, skipped_files=every))
    labels = {s["reason_code"]: s["plain_label"] for s in detail["skipped_files"]}
    assert set(labels) == {c.value for c in ReasonCode}
    assert all(label.strip() for label in labels.values())
    assert len(set(labels.values())) == len(ReasonCode)


@PBT
@given(ch.manifest_objects())
def test_detail_restore_records_are_newest_first_with_every_field(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 30: Grave detail rendering is complete and counts are consistent
    # **Validates: Requirements 6.5**
    detail = view.to_grave_detail(m)
    shown = detail["restore_records"]
    assert len(shown) == len(m.restore_records)
    # Same records, none lost or duplicated.
    assert sorted(r["restore_id"] for r in shown) == sorted(r.restore_id for r in m.restore_records)
    # Newest first.
    times = [_parsed(r["created_at"]) for r in shown]
    assert times == sorted(times, reverse=True)

    by_id = {}
    for record in m.restore_records:
        by_id.setdefault(record.restore_id, []).append(record)
    for record_view in shown:
        candidates = by_id[record_view["restore_id"]]
        match = [
            r
            for r in candidates
            if r.created_at == record_view["created_at"]
            and r.overwrite == record_view["overwrite"]
            and [(e.path, _plain(e.outcome, True), _plain(e.outcome_reason, True)) for e in r.entries]
            == [(e["path"], e["outcome"], e["outcome_reason"]) for e in record_view["entries"]]
        ]
        assert match, record_view["restore_id"]
        assert isinstance(record_view["overwrite"], bool)
        for entry in record_view["entries"]:
            assert entry["badge"]["text"]

    if m.restore_records:
        assert detail["restore_empty_text"] is None
    else:
        assert detail["restore_empty_text"] == view.NO_RESTORE_TEXT


@PBT
@given(
    ch.manifest_objects().flatmap(
        lambda m: st.tuples(
            st.just(m),
            st.none() | preview_results(m),
            st.none() | st.just({c.digest: True for c in m.captured_files}),
            st.sampled_from([[], ["unrelated/synthetic.txt"]]),
        )
    )
)
def test_displayed_counts_always_add_up_to_the_candidate_count(
    case: tuple[Manifest, Any, Any, list[str]],
) -> None:
    # Feature: crypt-dashboard, Property 30: Grave detail rendering is complete and counts are consistent
    # **Validates: Requirements 6.4**
    m, preview, present, candidates = case
    # The recorded candidate list does not change what is displayed: the three
    # numbers shown always agree with each other.
    odd = replace(m, candidates=candidates)
    for manifest in (m, odd):
        detail = view.to_grave_detail(manifest, preview, present)
        assert detail["captured_count"] == len(manifest.captured_files)
        assert detail["skipped_count"] == len(manifest.skipped_files)
        assert detail["captured_count"] + detail["skipped_count"] == detail["candidate_count"]
        assert len(detail["captured_files"]) == detail["captured_count"]
        assert len(detail["skipped_files"]) == detail["skipped_count"]
    # A valid recorded Manifest shows the recorded candidate count.
    assert view.to_grave_detail(m)["candidate_count"] == len(m.candidates)
    summary = view.to_grave_summary(m).to_dict()
    assert summary["captured_count"] + summary["skipped_count"] == summary["candidate_count"]


def test_detail_restore_records_are_newest_first_for_a_fixed_example() -> None:
    # **Validates: Requirements 6.5**
    from reliquary.manifest import RestoreEntry, RestoreRecord

    def record(rid: str, at: str) -> RestoreRecord:
        entry = RestoreEntry(
            path="synthetic/a.txt",
            outcome=Outcome.RESTORED_VERIFIED,
            outcome_reason=None,
            verified=True,
        )
        return RestoreRecord(
            restore_id=rid, created_at=at, overwrite=False, requested_paths=None,
            summary={"restored_verified": 1}, entries=[entry],
        )

    base = _fixed_manifest()
    m = replace(
        base,
        restore_records=[
            record("r1", "2026-01-01T00:00:01Z"),
            record("r3", "2026-01-01T00:00:03Z"),
            record("r2", "2026-01-01T00:00:02Z"),
        ],
    )
    assert [r["restore_id"] for r in view.to_grave_detail(m)["restore_records"]] == ["r3", "r2", "r1"]


# ---------------------------------------------------------------------------
# 7. Property 7: grave list ordering, status filter, limit bounds and total
#    (task 4.9). Workspace scope is covered by the server list test (task 5.4).
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 7: Grave list respects ordering, workspace scope, status filter, and limit bounds
# Validates: Requirements 4.1, 4.3, 4.4, 4.5, 4.6, 4.7

_BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _expected_cap(limit: int) -> int:
    return max(1, min(500, limit))


def _bulk(base: Manifest, n: int, statuses_for: list[Status] | None = None) -> list[Manifest]:
    """n cheap Manifests derived from one drawn Manifest, each with a unique id and time."""
    out = []
    for i in range(n):
        status = statuses_for[i % len(statuses_for)] if statuses_for else base.status
        # Status is only a recorded label here, so the other fields need not agree.
        out.append(
            replace(
                base,
                event_id=f"evt{i:05d}",
                created_at=(_BASE_TIME + timedelta(seconds=i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                status=status,
            )
        )
    return out


def _ids(listing: dict) -> list[str]:
    return [g["event_id"] for g in listing["graves"]]


@st.composite
def shuffled_manifests(draw: Any, **kwargs: Any) -> list[Manifest]:
    items = draw(ch.manifest_lists(**kwargs))
    return draw(st.permutations(items))


@PBT
@given(shuffled_manifests(max_size=6))
def test_graves_are_ordered_newest_first_whatever_the_input_order(items: list[Manifest]) -> None:
    # Feature: crypt-dashboard, Property 7: Grave list respects ordering, workspace scope, status filter, and limit bounds
    # **Validates: Requirements 4.1**
    listing = view.to_grave_list(items)
    expected = [m.event_id for m in sorted(items, key=lambda m: m.created_at, reverse=True)]
    assert _ids(listing) == expected
    times = [g["created_at"] for g in listing["graves"]]
    assert times == sorted(times, reverse=True)


@PBT
@given(
    st.lists(
        st.tuples(
            st.datetimes(min_value=datetime(2026, 1, 1), max_value=datetime(2026, 1, 1, 0, 5)),
            st.sampled_from(["", ".5", ".25"]),
        ),
        min_size=0,
        max_size=8,
    ),
    st.data(),
)
def test_fractional_seconds_are_parsed_and_ties_break_by_event_id(
    times: list[tuple[datetime, str]], data: Any
) -> None:
    # Feature: crypt-dashboard, Property 7: Grave list respects ordering, workspace scope, status filter, and limit bounds
    # **Validates: Requirements 4.1**
    base = data.draw(ch.manifest_objects())
    items = []
    for i, (when, fraction) in enumerate(times):
        stamp = when.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S") + fraction + "Z"
        items.append(replace(base, event_id=f"evt{i:03d}", created_at=stamp))
    items = data.draw(st.permutations(items))
    listing = view.to_grave_list(items)

    def key(m: Manifest) -> tuple[datetime, str]:
        return (_parsed(m.created_at), m.event_id)

    assert _ids(listing) == [m.event_id for m in sorted(items, key=key, reverse=True)]


@PBT
@given(shuffled_manifests(max_size=6), st.sampled_from(list(Status)), st.booleans())
def test_status_filter_keeps_exactly_the_matching_subset(
    items: list[Manifest], wanted: Status, as_value: bool
) -> None:
    # Feature: crypt-dashboard, Property 7: Grave list respects ordering, workspace scope, status filter, and limit bounds
    # **Validates: Requirements 4.3, 4.6**
    listing = view.to_grave_list(items, status=_plain(wanted, as_value))
    matching = [m for m in items if m.status is wanted]
    assert sorted(_ids(listing)) == sorted(m.event_id for m in matching)
    assert all(g["status"] == wanted.value for g in listing["graves"])
    assert listing["total"] == len(matching)
    # Newest first still holds inside the filtered result.
    assert _ids(listing) == [m.event_id for m in sorted(matching, key=lambda m: m.created_at, reverse=True)]


@PBT
@given(shuffled_manifests(max_size=6), st.sampled_from([None, ""]))
def test_no_status_filter_keeps_every_grave(items: list[Manifest], nothing: Any) -> None:
    # Feature: crypt-dashboard, Property 7: Grave list respects ordering, workspace scope, status filter, and limit bounds
    # **Validates: Requirements 4.3**
    listing = view.to_grave_list(items, status=nothing)
    assert sorted(_ids(listing)) == sorted(m.event_id for m in items)
    assert listing["total"] == len(items)


@PBT
@given(shuffled_manifests(max_size=6), st.text(max_size=12) | st.integers() | st.floats(allow_nan=True))
def test_a_status_filter_outside_the_closed_set_matches_nothing(
    items: list[Manifest], bad: Any
) -> None:
    # Feature: crypt-dashboard, Property 7: Grave list respects ordering, workspace scope, status filter, and limit bounds
    # **Validates: Requirements 4.3**
    if bad in {s.value for s in Status} or bad == "":
        return
    listing = view.to_grave_list(items, status=bad)
    assert listing["graves"] == [] and listing["total"] == 0


@PBT
@given(
    ch.manifest_objects(),
    st.integers(min_value=0, max_value=120),
    st.integers(min_value=-1000, max_value=2000),
)
def test_limit_is_clamped_and_total_is_the_true_match_count(
    base: Manifest, n: int, limit: int
) -> None:
    # Feature: crypt-dashboard, Property 7: Grave list respects ordering, workspace scope, status filter, and limit bounds
    # **Validates: Requirements 4.5, 4.6, 4.7**
    items = _bulk(base, n)
    listing = view.to_grave_list(items, limit=limit)
    cap = _expected_cap(limit)
    assert 1 <= listing["limit"] <= 500
    assert listing["limit"] == cap
    assert len(listing["graves"]) == min(n, cap) == listing["shown"]
    assert listing["total"] == n
    # The newest ones are the ones kept.
    assert _ids(listing) == [m.event_id for m in sorted(items, key=lambda m: m.created_at, reverse=True)][:cap]
    # The "shown N of total" text appears exactly when fewer are shown.
    if listing["shown"] < n:
        assert listing["count_text"]
        assert str(listing["shown"]) in listing["count_text"] and str(n) in listing["count_text"]
    else:
        assert listing["count_text"] == ""


@PBT
@given(
    ch.manifest_objects(),
    st.integers(min_value=0, max_value=120),
    st.sampled_from([None, "x", "10", 3.5, True, False, [], {}]),
)
def test_a_limit_that_is_not_an_int_gives_the_default_of_50(
    base: Manifest, n: int, limit: Any
) -> None:
    # Feature: crypt-dashboard, Property 7: Grave list respects ordering, workspace scope, status filter, and limit bounds
    # **Validates: Requirements 4.5**
    listing = view.to_grave_list(_bulk(base, n), limit=limit)
    assert listing["limit"] == view.DEFAULT_LIMIT == 50
    assert len(listing["graves"]) == min(n, 50)
    assert listing["total"] == n


def test_default_limit_is_50_and_the_maximum_is_500() -> None:
    # **Validates: Requirements 4.5**
    items = _bulk(_fixed_manifest(), 520)
    default = view.to_grave_list(items)
    assert len(default["graves"]) == 50 and default["total"] == 520
    for asked, expected in ((10**6, 500), (501, 500), (500, 500), (0, 1), (-7, 1), (1, 1)):
        listing = view.to_grave_list(items, limit=asked)
        assert len(listing["graves"]) == expected, asked
        assert listing["total"] == 520


@PBT
@given(
    ch.manifest_objects(),
    st.integers(min_value=0, max_value=90),
    st.sampled_from(list(Status)),
    st.integers(min_value=-5, max_value=120),
)
def test_total_counts_only_the_status_matches_whatever_the_limit(
    base: Manifest, n: int, wanted: Status, limit: int
) -> None:
    # Feature: crypt-dashboard, Property 7: Grave list respects ordering, workspace scope, status filter, and limit bounds
    # **Validates: Requirements 4.3, 4.6, 4.7**
    items = _bulk(base, n, statuses_for=list(Status))
    matching = [m for m in items if m.status is wanted]
    listing = view.to_grave_list(items, status=wanted, limit=limit)
    cap = _expected_cap(limit)
    assert listing["total"] == len(matching)
    assert len(listing["graves"]) == min(len(matching), cap)
    assert all(g["status"] == wanted.value for g in listing["graves"])
    # Same total whatever the limit.
    assert view.to_grave_list(items, status=wanted, limit=500)["total"] == listing["total"]


def test_empty_list_states_that_nothing_has_been_recorded() -> None:
    # **Validates: Requirements 4.9**
    listing = view.to_grave_list([])
    assert listing["graves"] == [] and listing["total"] == 0 and listing["empty"] is True
    assert listing["empty_text"] == view.EMPTY_LIST_TEXT


# ---------------------------------------------------------------------------
# 8. Property 8: a corrupted Manifest is reported, not fatal, in the list
#    (task 4.10)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 8: A corrupted Manifest is reported, not fatal, in the list
# Validates: Requirements 4.8


@st.composite
def good_and_bad(draw: Any) -> tuple[list[Manifest], list[ManifestParseError], list[Any]]:
    """Well-formed Manifests, unreadable-file errors, and one mixed, shuffled input."""
    good = draw(ch.manifest_lists(max_size=5))
    n_bad = draw(st.integers(min_value=0, max_value=5))
    bad = [
        ManifestParseError(
            f"/synthetic/manifests/bad{i}.json",
            draw(st.sampled_from(["invalid JSON", "missing field: command", "unreadable file"])),
        )
        for i in range(n_bad)
    ]
    mixed = draw(st.permutations([*good, *bad]))
    return good, bad, mixed


@PBT
@given(good_and_bad())
def test_every_bad_file_is_reported_once_and_every_good_file_is_listed(
    case: tuple[list[Manifest], list[ManifestParseError], list[Any]],
) -> None:
    # Feature: crypt-dashboard, Property 8: A corrupted Manifest is reported, not fatal, in the list
    # **Validates: Requirements 4.8**
    good, bad, mixed = case
    listing = view.to_grave_list(mixed)
    assert sorted(_ids(listing)) == sorted(m.event_id for m in good)
    assert listing["total"] == len(good)
    assert sorted(listing["errors"], key=lambda e: e["path"]) == sorted(
        ({"path": e.path, "reason": e.reason} for e in bad), key=lambda e: e["path"]
    )
    # The good Graves are still newest first.
    assert _ids(listing) == [m.event_id for m in sorted(good, key=lambda m: m.created_at, reverse=True)]


@PBT
@given(good_and_bad(), st.sampled_from([None, *Status]), st.integers(min_value=-3, max_value=10))
def test_errors_are_reported_whatever_the_status_filter_and_limit(
    case: tuple[list[Manifest], list[ManifestParseError], list[Any]],
    wanted: Status | None,
    limit: int,
) -> None:
    # Feature: crypt-dashboard, Property 8: A corrupted Manifest is reported, not fatal, in the list
    # **Validates: Requirements 4.8**
    good, bad, mixed = case
    listing = view.to_grave_list(mixed, status=wanted, limit=limit)
    assert len(listing["errors"]) == len(bad)
    assert {e["path"] for e in listing["errors"]} == {e.path for e in bad}
    matching = [m for m in good if wanted is None or m.status is wanted]
    assert listing["total"] == len(matching)
    assert len(listing["graves"]) == min(len(matching), _expected_cap(limit))


@PBT
@given(st.lists(st.text(alphabet="abc/._-", min_size=1, max_size=15), min_size=1, max_size=6))
def test_a_list_with_only_unreadable_files_is_not_fatal(paths: list[str]) -> None:
    # Feature: crypt-dashboard, Property 8: A corrupted Manifest is reported, not fatal, in the list
    # **Validates: Requirements 4.8**
    bad = [ManifestParseError(p, "invalid JSON") for p in paths]
    listing = view.to_grave_list(bad)
    assert listing["graves"] == [] and listing["total"] == 0
    assert [e["path"] for e in listing["errors"]] == paths
    assert all(e["reason"] == "invalid JSON" for e in listing["errors"])


def test_an_error_entry_never_carries_the_offending_value() -> None:
    # **Validates: Requirements 4.8**
    err = ManifestParseError("/synthetic/manifests/x.json", "bad field", value="SECRET-SYNTHETIC-VALUE")
    listing = view.to_grave_list([err])
    assert listing["errors"] == [{"path": "/synthetic/manifests/x.json", "reason": "bad field"}]
    assert "SECRET-SYNTHETIC-VALUE" not in repr(listing)


def test_real_corrupt_files_flow_from_read_all_into_the_list(tmp_path: Any, monkeypatch: Any) -> None:
    # **Validates: Requirements 4.8**
    from reliquary import manifest as manifest_mod

    store = ch.make_store(tmp_path, monkeypatch)
    good = store.add_grave({"a.txt": b"synthetic one"}, event_id="good1")
    store.add_grave({"b.txt": b"synthetic two"}, event_id="good2")
    store.write_corrupt_manifest("broken1", "{ not json")
    store.write_corrupt_manifest("broken2", "[]")

    listing = view.to_grave_list(manifest_mod.read_all())
    assert sorted(_ids(listing)) == ["good1", "good2"]
    assert listing["total"] == 2
    assert len(listing["errors"]) == 2
    assert all(e["path"].endswith((".json")) and e["reason"] for e in listing["errors"])
    assert good.event_id in _ids(listing)


# ---------------------------------------------------------------------------
# 13. Property 14: raise preview faithfully reflects restore.preview and never
#     mutates (task 4.11)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 14: Raise preview faithfully reflects restore.preview and never mutates
# Validates: Requirements 9.2, 9.4

import copy  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402

from hypothesis import HealthCheck  # noqa: E402

from reliquary import restore  # noqa: E402
from reliquary.manifest import RestoreEntry  # noqa: E402

PBT_FS = settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)


def _entry_objects(entries: list[dict]) -> list[RestoreEntry]:
    return [
        RestoreEntry(
            path=e["path"],
            outcome=Outcome(e["outcome"]),
            outcome_reason=OutcomeReason(e["outcome_reason"]) if e["outcome_reason"] else None,
            skip_reason_code=ReasonCode(e["skip_reason_code"]) if e["skip_reason_code"] else None,
        )
        for e in entries
    ]


def _as_result(entries: list[dict], *, as_dict: bool, overwrite: bool = False, note: str | None = None) -> Any:
    result = restore.RestoreResult(
        event_id="synthetic-event",
        is_preview=True,
        overwrite=overwrite,
        entries=_entry_objects(entries),
        note=note,
    )
    return result.to_dict() if as_dict else result


def _tally(entries: list[dict]) -> tuple[int, int]:
    restorable = sum(1 for e in entries if e["outcome"] == Outcome.RESTORED_VERIFIED.value)
    refused = sum(
        1
        for e in entries
        if e["outcome"] not in (Outcome.RESTORED_VERIFIED.value, Outcome.NOT_REQUESTED.value)
    )
    return restorable, refused


def _all_keys(obj: Any) -> list[str]:
    keys: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.append(str(k))
            keys.extend(_all_keys(v))
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            keys.extend(_all_keys(v))
    return keys


@PBT
@given(free_preview_entries(), st.booleans(), st.booleans())
def test_raise_preview_entries_and_counts_match_the_result(
    entries: list[dict], as_dict: bool, overwrite: bool
) -> None:
    # Feature: crypt-dashboard, Property 14: Raise preview faithfully reflects restore.preview and never mutates
    # **Validates: Requirements 9.2, 9.4**
    result = _as_result(entries, as_dict=as_dict, overwrite=overwrite)
    before = copy.deepcopy(result.to_dict() if not as_dict else result)
    preview = view.to_raise_preview(result)

    # Entries are reproduced unchanged, in order.
    assert [(e["path"], e["outcome"], e["outcome_reason"]) for e in preview["entries"]] == [
        (e["path"], e["outcome"], e["outcome_reason"]) for e in entries
    ]
    # The fixed statement and the counts equal the actual tally.
    assert preview["existing_files_note"] == "Existing files will not be overwritten"
    restorable, refused = _tally(entries)
    assert preview["restorable_count"] == restorable
    assert preview["refused_count"] == refused
    assert str(restorable) in preview["counts_text"] and str(refused) in preview["counts_text"]
    assert preview["event_id"] == "synthetic-event"

    # No overwrite option is offered anywhere, whatever the result said.
    assert not [k for k in _all_keys(preview) if "overwrite" in k.lower()]

    # The input is not mutated.
    after = result if as_dict else result.to_dict()
    assert after == before


@PBT
@given(free_preview_entries())
def test_raise_preview_is_the_same_for_a_result_object_and_its_dict(entries: list[dict]) -> None:
    # Feature: crypt-dashboard, Property 14: Raise preview faithfully reflects restore.preview and never mutates
    # **Validates: Requirements 9.2, 9.4**
    as_object = view.to_raise_preview(_as_result(entries, as_dict=False))
    as_mapping = view.to_raise_preview(_as_result(entries, as_dict=True))
    assert as_object == as_mapping


def _tree_snapshot(root: Path) -> tuple[dict[str, bytes], frozenset[str]]:
    """Relative path to bytes for every file, and the set of directories."""
    files: dict[str, bytes] = {}
    dirs: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root):
        for d in dirnames:
            dirs.add(os.path.relpath(os.path.join(dirpath, d), root))
        for f in filenames:
            p = os.path.join(dirpath, f)
            files[os.path.relpath(p, root)] = Path(p).read_bytes()
    return files, frozenset(dirs)


@st.composite
def real_graves(draw: Any) -> dict:
    """A synthetic Grave spec: files with a kind, skipped paths, requested paths."""
    n = draw(st.integers(min_value=0, max_value=4))
    kinds = draw(
        st.lists(st.sampled_from(["free", "exists", "missing_blob"]), min_size=n, max_size=n)
    )
    contents = draw(st.lists(st.binary(max_size=24), min_size=n, max_size=n))
    files = {f"dir{i}/file{i}.bin": (kinds[i], contents[i]) for i in range(n)}
    skipped = draw(
        st.lists(st.sampled_from(list(ReasonCode)), max_size=2).map(
            lambda codes: {f"skipped/s{i}.txt": c for i, c in enumerate(codes)}
        )
    )
    pool = [*files, *skipped, "unknown/extra.txt"]
    requested = draw(st.none() | st.lists(st.sampled_from(pool), max_size=len(pool), unique=True))
    return {"files": files, "skipped": skipped, "requested": requested}


@PBT_FS
@given(real_graves())
def test_raise_preview_matches_a_real_preview_and_changes_nothing(tmp_path: Path, spec: dict) -> None:
    # Feature: crypt-dashboard, Property 14: Raise preview faithfully reflects restore.preview and never mutates
    # **Validates: Requirements 9.2, 9.4**
    with ch.scratch_store(tmp_path) as store:
        m = store.add_grave(
            {p: data for p, (_, data) in spec["files"].items()},
            skipped=spec["skipped"],
            missing_blobs={p for p, (kind, _) in spec["files"].items() if kind == "missing_blob"},
        )
        for path, (kind, data) in spec["files"].items():
            if kind == "exists":
                target = store.workspace / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"synthetic existing " + data)

        ws_before = _tree_snapshot(store.workspace)
        store_before = ch.store_snapshot(store.home)

        result = restore.preview(m.event_id, spec["requested"], overwrite=False)
        raised = view.to_raise_preview(result, captured_count=len(spec["files"]))
        as_dict = view.to_raise_preview(result.to_dict(), captured_count=len(spec["files"]))

        # Nothing in the workspace or the Store changed: no file, no Blob, no Restore_Record.
        assert _tree_snapshot(store.workspace) == ws_before
        assert ch.store_snapshot(store.home) == store_before
        assert as_dict == raised

        # Entries are the real preview's entries, unchanged.
        assert [(e["path"], e["outcome"], e["outcome_reason"]) for e in raised["entries"]] == [
            (
                e.path,
                e.outcome.value,
                e.outcome_reason.value if e.outcome_reason else None,
            )
            for e in result.entries
        ]
        assert raised["existing_files_note"] == "Existing files will not be overwritten"
        restorable = sum(e.outcome is Outcome.RESTORED_VERIFIED for e in result.entries)
        refused = sum(
            e.outcome not in (Outcome.RESTORED_VERIFIED, Outcome.NOT_REQUESTED)
            for e in result.entries
        )
        assert (raised["restorable_count"], raised["refused_count"]) == (restorable, refused)

        # The real engine predicts what the synthetic Grave was built to show.
        by_path = {e["path"]: e for e in raised["entries"]}
        for path, (kind, _) in spec["files"].items():
            if spec["requested"] is not None and path not in spec["requested"]:
                continue
            if kind == "free":
                assert by_path[path]["outcome"] == Outcome.RESTORED_VERIFIED.value
            elif kind == "exists":
                assert by_path[path]["outcome"] == Outcome.REFUSED_EXISTS.value


# ---------------------------------------------------------------------------
# 14. Property 15: default raise selection is exactly the restorable subset
#     (task 4.12)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 15: Default raise selection is exactly the restorable subset
# Validates: Requirements 9.5


@PBT
@given(free_preview_entries(), st.booleans())
def test_default_selection_is_exactly_the_restorable_subset(
    entries: list[dict], as_dict: bool
) -> None:
    # Feature: crypt-dashboard, Property 15: Default raise selection is exactly the restorable subset
    # **Validates: Requirements 9.5**
    preview = view.to_raise_preview(_as_result(entries, as_dict=as_dict))
    expected = [e["path"] for e in entries if e["outcome"] == Outcome.RESTORED_VERIFIED.value]

    # No more and no less, in the order of the preview.
    assert preview["default_selected"] == expected
    assert len(set(preview["default_selected"])) == len(preview["default_selected"])
    assert preview["restorable_count"] == len(expected)

    # The per-entry flag agrees with the list, and every other entry is unselected.
    flagged = [e["path"] for e in preview["entries"] if e["selected_by_default"]]
    assert flagged == expected
    for e in preview["entries"]:
        assert e["selected_by_default"] == (e["outcome"] == Outcome.RESTORED_VERIFIED.value)


@PBT
@given(free_preview_entries())
def test_default_selection_gives_the_same_confirm_state_as_no_selection(entries: list[dict]) -> None:
    # Feature: crypt-dashboard, Property 15: Default raise selection is exactly the restorable subset
    # **Validates: Requirements 9.5**
    result = _as_result(entries, as_dict=True)
    preview = view.to_raise_preview(result)
    assert view.raise_confirm_state(result, preview["default_selected"]) == view.raise_confirm_state(result)


@PBT_FS
@given(real_graves())
def test_default_selection_of_a_real_preview_is_the_restorable_subset(tmp_path: Path, spec: dict) -> None:
    # Feature: crypt-dashboard, Property 15: Default raise selection is exactly the restorable subset
    # **Validates: Requirements 9.5**
    with ch.scratch_store(tmp_path) as store:
        m = store.add_grave(
            {p: data for p, (_, data) in spec["files"].items()},
            skipped=spec["skipped"],
            missing_blobs={p for p, (kind, _) in spec["files"].items() if kind == "missing_blob"},
        )
        for path, (kind, data) in spec["files"].items():
            if kind == "exists":
                target = store.workspace / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"synthetic existing " + data)
        result = restore.preview(m.event_id, None, overwrite=False)
        preview = view.to_raise_preview(result, captured_count=len(spec["files"]))
        expected = [e.path for e in result.entries if e.outcome is Outcome.RESTORED_VERIFIED]
        assert preview["default_selected"] == expected
        # A skipped file or unknown path is never in the default selection.
        assert not set(preview["default_selected"]) & set(spec["skipped"])


# ---------------------------------------------------------------------------
# 15. Property 16: confirm enablement tracks selection restorability (task 4.13)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 16: Confirm enablement tracks selection restorability
# Validates: Requirements 9.8


@st.composite
def entries_and_selection(draw: Any) -> tuple[list[dict], list[str]]:
    entries = draw(free_preview_entries())
    paths = [e["path"] for e in entries]
    chosen = draw(st.lists(st.sampled_from(paths), unique=True) if paths else st.just([]))
    stray = draw(st.lists(st.sampled_from(["unlisted/a.txt", "unlisted/b.txt"]), max_size=2))
    selection = draw(st.permutations([*chosen, *stray]))
    # Duplicates in the selection must not matter.
    if selection and draw(st.booleans()):
        selection = [*selection, selection[0]]
    return entries, list(selection)


@PBT
@given(entries_and_selection(), st.booleans())
def test_confirm_is_enabled_iff_a_selected_entry_is_restorable(
    pair: tuple[list[dict], list[str]], as_dict: bool
) -> None:
    # Feature: crypt-dashboard, Property 16: Confirm enablement tracks selection restorability
    # **Validates: Requirements 9.8**
    entries, selection = pair
    result = _as_result(entries, as_dict=as_dict)
    state = view.raise_confirm_state(result, selection)

    chosen = set(selection)
    expected = any(
        e["path"] in chosen and e["outcome"] == Outcome.RESTORED_VERIFIED.value for e in entries
    )
    assert state["confirm_enabled"] is expected
    if expected:
        assert state["nothing_text"] is None
    else:
        assert state["nothing_text"] == view.NOTHING_WOULD_BE_RESTORED_TEXT
        assert "nothing would be restored" in state["nothing_text"].lower()


@PBT
@given(free_preview_entries(), st.sampled_from([set(), frozenset(), [], ()]))
def test_an_empty_selection_disables_confirm(entries: list[dict], empty: Any) -> None:
    # Feature: crypt-dashboard, Property 16: Confirm enablement tracks selection restorability
    # **Validates: Requirements 9.8**
    state = view.raise_confirm_state(_as_result(entries, as_dict=True), empty)
    assert state == {
        "confirm_enabled": False,
        "nothing_text": view.NOTHING_WOULD_BE_RESTORED_TEXT,
    }


@PBT
@given(free_preview_entries(), st.integers(min_value=0, max_value=6) | st.none())
def test_default_preview_confirm_state_follows_restorability_and_captured_files(
    entries: list[dict], captured_count: int | None
) -> None:
    # Feature: crypt-dashboard, Property 16: Confirm enablement tracks selection restorability
    # **Validates: Requirements 9.8, 9.7**
    preview = view.to_raise_preview(_as_result(entries, as_dict=True), captured_count)
    any_restorable = any(e["outcome"] == Outcome.RESTORED_VERIFIED.value for e in entries)
    if captured_count is None:
        # Derived: skipped files and unknown paths do not count as Captured_Files.
        captured_count = sum(
            1 for e in entries if e["outcome_reason"] not in ("not_captured", "not_in_grave")
        )
    zero = captured_count == 0

    assert preview["raise_disabled"] is zero
    assert preview["confirm_enabled"] is (any_restorable and not zero)
    if preview["confirm_enabled"]:
        assert preview["nothing_text"] is None
    else:
        assert preview["nothing_text"] == view.NOTHING_WOULD_BE_RESTORED_TEXT
    if zero:
        assert preview["raise_disabled_text"] == view.NO_CAPTURED_FILES_TEXT
        assert preview["raise_disabled_text"]
    else:
        assert preview["raise_disabled_text"] is None


@PBT
@given(ch.manifest_objects())
def test_a_grave_with_zero_captured_files_shows_the_raise_control_disabled(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 16: Confirm enablement tracks selection restorability
    # **Validates: Requirements 9.7, 9.8**
    from dataclasses import replace

    empty = replace(m, captured_files=[])
    detail = view.to_grave_detail(empty)
    assert detail["raise_control"]["disabled"] is True
    assert view.NO_CAPTURED_FILES_TEXT in detail["raise_control"]["note"]
    # A preview with no entries shows confirm disabled with the nothing text.
    preview = view.to_raise_preview({"event_id": empty.event_id, "entries": []}, captured_count=0)
    assert preview["raise_disabled"] is True and preview["confirm_enabled"] is False
    assert preview["nothing_text"] == view.NOTHING_WOULD_BE_RESTORED_TEXT


# ---------------------------------------------------------------------------
# 16. Property 18: raise response mirrors the engine result unchanged (task 4.14)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 18: Raise response mirrors the engine result unchanged
# Validates: Requirements 10.5


@st.composite
def restore_outcomes(draw: Any) -> list[dict]:
    """Restore-shaped entries: a verified state of true, false or null on every one."""
    n = draw(st.integers(min_value=0, max_value=10))
    entries = []
    for i in range(n):
        outcome, reason = draw(_outcome_and_reason)
        entries.append(
            {
                "path": f"synthetic/restored_{i}.txt",
                "outcome": outcome,
                "outcome_reason": reason,
                "skip_reason_code": None,
                "verified": draw(st.sampled_from([True, False, None])),
                "error_class": draw(st.none() | st.sampled_from(["PermissionError", "OSError"])),
            }
        )
    return entries


def _entry_objects_with_verified(entries: list[dict]) -> list[RestoreEntry]:
    return [
        RestoreEntry(
            path=e["path"],
            outcome=Outcome(e["outcome"]),
            outcome_reason=OutcomeReason(e["outcome_reason"]) if e["outcome_reason"] else None,
            verified=e["verified"],
            error_class=e["error_class"],
        )
        for e in entries
    ]


def _summary_of(entries: list[dict]) -> dict[str, int]:
    summary = {o.value: 0 for o in Outcome}
    for e in entries:
        summary[e["outcome"]] += 1
    return summary


@st.composite
def raise_results(draw: Any, *, entries: Any = None) -> dict:
    """A spec for a restore result: entries, summary, note and the flags.

    The summary is either the true tally of the entries or arbitrary counts, so
    the response is checked against whatever the engine says, not a recount.
    """
    chosen = draw(restore_outcomes() if entries is None else entries)
    summary = draw(
        st.just(_summary_of(chosen))
        | st.fixed_dictionaries({o.value: st.integers(min_value=0, max_value=50) for o in Outcome})
    )
    return {
        "entries": chosen,
        "summary": summary,
        "all_selected_verified": draw(st.booleans()),
        "recorded": draw(st.booleans()),
        "note": draw(st.none() | st.just("nothing_to_restore")),
        "overwrite": draw(st.booleans()),
    }


def _build_raise_result(spec: dict, *, as_dict: bool) -> Any:
    result = restore.RestoreResult(
        event_id="synthetic-event",
        is_preview=False,
        overwrite=spec["overwrite"],
        entries=_entry_objects_with_verified(spec["entries"]),
        summary=dict(spec["summary"]),
        all_selected_verified=spec["all_selected_verified"],
        note=spec["note"],
        recorded=spec["recorded"],
    )
    return result.to_dict() if as_dict else result


@PBT
@given(raise_results(), st.booleans())
def test_raise_response_reproduces_the_engine_result_unchanged(spec: dict, as_dict: bool) -> None:
    # Feature: crypt-dashboard, Property 18: Raise response mirrors the engine result unchanged
    # **Validates: Requirements 10.5**
    response = view.to_raise_response(_build_raise_result(spec, as_dict=as_dict))

    assert response["event_id"] == "synthetic-event"
    assert response["summary"] == spec["summary"]
    assert response["all_selected_verified"] is spec["all_selected_verified"]
    assert response["recorded"] is spec["recorded"]
    assert response["note"] == spec["note"]
    assert len(response["entries"]) == len(spec["entries"])
    for got, want in zip(response["entries"], spec["entries"]):
        assert got["path"] == want["path"]
        assert got["outcome"] == want["outcome"]
        assert got["outcome_reason"] == want["outcome_reason"]
        assert got["verified"] is want["verified"]
        assert got["error_class"] == want["error_class"]


@PBT
@given(raise_results())
def test_raise_response_is_the_same_for_an_object_and_its_dict(spec: dict) -> None:
    # Feature: crypt-dashboard, Property 18: Raise response mirrors the engine result unchanged
    # **Validates: Requirements 10.5**
    assert view.to_raise_response(_build_raise_result(spec, as_dict=False)) == view.to_raise_response(
        _build_raise_result(spec, as_dict=True)
    )


@PBT
@given(raise_results(), st.booleans())
def test_each_entry_badge_follows_verified_badge(spec: dict, as_dict: bool) -> None:
    # Feature: crypt-dashboard, Property 18: Raise response mirrors the engine result unchanged
    # **Validates: Requirements 10.5, 11.2, 11.3, 11.4**
    response = view.to_raise_response(_build_raise_result(spec, as_dict=as_dict))
    for got in response["entries"]:
        assert got["badge"] == view.verified_badge(got["verified"]).to_dict()
    assert response["verification_scope_note"] == view.VERIFICATION_SCOPE_NOTE


@PBT
@given(raise_results())
def test_raise_response_has_no_overwrite_key_even_when_the_result_had_one(spec: dict) -> None:
    # Feature: crypt-dashboard, Property 18: Raise response mirrors the engine result unchanged
    # **Validates: Requirements 10.5, 9.9**
    for as_dict in (False, True):
        response = view.to_raise_response(_build_raise_result(spec, as_dict=as_dict))
        assert not [k for k in _all_keys(response) if "overwrite" in k.lower()]


def test_raise_response_has_the_documented_keys() -> None:
    # Feature: crypt-dashboard, Property 18: Raise response mirrors the engine result unchanged
    # **Validates: Requirements 10.5**
    spec = {
        "entries": [],
        "summary": _summary_of([]),
        "all_selected_verified": False,
        "recorded": True,
        "note": None,
        "overwrite": False,
    }
    response = view.to_raise_response(_build_raise_result(spec, as_dict=False))
    assert set(response) == {
        "event_id", "entries", "summary", "all_selected_verified", "recorded", "note",
        "warnings", "not_recorded_warning", "hash_mismatch_warning", "nothing_to_restore_text",
        "announcement", "reload", "ghost", "verification_scope_note", "honest_statement",
    }


def test_real_engine_restore_is_mirrored_by_the_raise_response(tmp_path: Path) -> None:
    # Feature: crypt-dashboard, Property 18: Raise response mirrors the engine result unchanged
    # **Validates: Requirements 10.5**
    with ch.scratch_store(tmp_path) as store:
        m = store.add_grave(
            {"docs/a.txt": b"synthetic alpha", "docs/b.txt": b"synthetic beta"},
            skipped={"build/out.bin": ReasonCode.IGNORED},
        )
        # One target already exists, so the engine refuses it.
        (store.workspace / "docs").mkdir(parents=True)
        (store.workspace / "docs" / "b.txt").write_bytes(b"synthetic existing")

        result = restore.restore(m.event_id, None, overwrite=False)
        response = view.to_raise_response(result)

        assert [e["path"] for e in response["entries"]] == [e.path for e in result.entries]
        for got, want in zip(response["entries"], result.entries):
            assert got["outcome"] == want.outcome.value
            assert got["outcome_reason"] == (want.outcome_reason.value if want.outcome_reason else None)
            assert got["verified"] is want.verified
            assert got["badge"] == view.verified_badge(want.verified).to_dict()
        assert response["summary"] == result.summary
        assert response["all_selected_verified"] is result.all_selected_verified
        assert response["recorded"] is result.recorded is True
        assert response["reload"] is True and response["announcement"]
        assert not [k for k in _all_keys(response) if "overwrite" in k.lower()]

        by_path = {e["path"]: e for e in response["entries"]}
        assert by_path["docs/a.txt"]["outcome"] == Outcome.RESTORED_VERIFIED.value
        assert by_path["docs/a.txt"]["verified"] is True
        assert by_path["docs/a.txt"]["badge"]["text"] == "SHA-256 verified"
        assert by_path["docs/b.txt"]["outcome"] == Outcome.REFUSED_EXISTS.value
        # The engine records verified false for a refused file. The view shows it as given.
        assert by_path["docs/b.txt"]["verified"] is False
        assert by_path["docs/b.txt"]["badge"]["text"] == "NOT verified"
        assert (store.workspace / "docs" / "a.txt").read_bytes() == b"synthetic alpha"
        assert (store.workspace / "docs" / "b.txt").read_bytes() == b"synthetic existing"
        assert response["not_recorded_warning"] is None
        assert response["hash_mismatch_warning"] is None


# ---------------------------------------------------------------------------
# 17. Property 21: warnings appear exactly when triggered (task 4.15)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 21: Warnings appear exactly when triggered
# Validates: Requirements 11.7, 11.8


@PBT
@given(raise_results(), st.booleans())
def test_not_recorded_warning_appears_iff_recorded_is_false(spec: dict, as_dict: bool) -> None:
    # Feature: crypt-dashboard, Property 21: Warnings appear exactly when triggered
    # **Validates: Requirements 11.7**
    response = view.to_raise_response(_build_raise_result(spec, as_dict=as_dict))
    codes = [w["code"] for w in response["warnings"]]
    if spec["recorded"]:
        assert response["not_recorded_warning"] is None
        assert "not_recorded" not in codes
    else:
        assert response["not_recorded_warning"] == view.NOT_RECORDED_WARNING
        assert "may not be recorded" in response["not_recorded_warning"]
        assert codes.count("not_recorded") == 1
        assert {"code": "not_recorded", "text": view.NOT_RECORDED_WARNING} in response["warnings"]


@PBT
@given(raise_results(), st.booleans())
def test_hash_mismatch_warning_appears_iff_an_entry_is_restored_hash_mismatch(
    spec: dict, as_dict: bool
) -> None:
    # Feature: crypt-dashboard, Property 21: Warnings appear exactly when triggered
    # **Validates: Requirements 11.8**
    response = view.to_raise_response(_build_raise_result(spec, as_dict=as_dict))
    codes = [w["code"] for w in response["warnings"]]
    triggered = any(e["outcome"] == Outcome.RESTORED_HASH_MISMATCH.value for e in spec["entries"])
    if triggered:
        assert response["hash_mismatch_warning"] == view.HASH_MISMATCH_WARNING
        assert "did not match the captured digest" in response["hash_mismatch_warning"]
        assert codes.count("hash_mismatch") == 1
        assert {"code": "hash_mismatch", "text": view.HASH_MISMATCH_WARNING} in response["warnings"]
    else:
        assert response["hash_mismatch_warning"] is None
        assert "hash_mismatch" not in codes


@PBT
@given(raise_results(), st.booleans())
def test_the_warning_list_holds_exactly_the_triggered_warnings(spec: dict, as_dict: bool) -> None:
    # Feature: crypt-dashboard, Property 21: Warnings appear exactly when triggered
    # **Validates: Requirements 11.7, 11.8**
    response = view.to_raise_response(_build_raise_result(spec, as_dict=as_dict))
    expected = []
    if not spec["recorded"]:
        expected.append("not_recorded")
    if any(e["outcome"] == Outcome.RESTORED_HASH_MISMATCH.value for e in spec["entries"]):
        expected.append("hash_mismatch")
    assert sorted(w["code"] for w in response["warnings"]) == sorted(expected)
    # A clean result carries no warning text anywhere.
    if not expected:
        assert response["warnings"] == []


@PBT
@given(
    raise_results(
        entries=restore_outcomes().filter(
            lambda es: not any(e["outcome"] == Outcome.RESTORED_HASH_MISMATCH.value for e in es)
        )
    ),
    st.sampled_from(sorted(o.value for o in Outcome if o is not Outcome.RESTORED_HASH_MISMATCH)),
)
def test_a_single_hash_mismatch_entry_triggers_only_the_mismatch_warning(
    spec: dict, replaced: str
) -> None:
    # Feature: crypt-dashboard, Property 21: Warnings appear exactly when triggered
    # **Validates: Requirements 11.8**
    # Adding one mismatch entry to a result that had none flips exactly that warning.
    spec = dict(spec, recorded=True)
    before = view.to_raise_response(_build_raise_result(spec, as_dict=True))
    assert before["hash_mismatch_warning"] is None
    extra = {
        "path": "synthetic/mismatch.txt",
        "outcome": Outcome.RESTORED_HASH_MISMATCH.value,
        "outcome_reason": None,
        "skip_reason_code": None,
        "verified": False,
        "error_class": None,
    }
    after = view.to_raise_response(
        _build_raise_result(dict(spec, entries=[*spec["entries"], extra]), as_dict=True)
    )
    assert after["hash_mismatch_warning"] == view.HASH_MISMATCH_WARNING
    assert after["not_recorded_warning"] is None
    assert [w["code"] for w in after["warnings"]] == ["hash_mismatch"]


def test_real_engine_clean_restore_has_no_warnings(tmp_path: Path) -> None:
    # Feature: crypt-dashboard, Property 21: Warnings appear exactly when triggered
    # **Validates: Requirements 11.7, 11.8**
    with ch.scratch_store(tmp_path) as store:
        m = store.add_grave({"docs/a.txt": b"synthetic alpha"})
        result = restore.restore(m.event_id, None, overwrite=False)
        response = view.to_raise_response(result)
        assert result.recorded is True
        assert response["warnings"] == []
        assert response["not_recorded_warning"] is None
        assert response["hash_mismatch_warning"] is None


# ---------------------------------------------------------------------------
# 18. Property 22: a completed raise always announces and reloads (task 4.16)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 22: A completed raise always announces and reloads
# Validates: Requirements 11.9
# Python side only. The JavaScript consumer is covered by the manual review items.


@PBT
@given(raise_results(), st.booleans())
def test_every_raise_response_has_a_non_empty_announcement_and_reload_true(
    spec: dict, as_dict: bool
) -> None:
    # Feature: crypt-dashboard, Property 22: A completed raise always announces and reloads
    # **Validates: Requirements 11.9**
    response = view.to_raise_response(_build_raise_result(spec, as_dict=as_dict))
    assert isinstance(response["announcement"], str)
    assert response["announcement"].strip() != ""
    assert response["reload"] is True


@PBT
@given(raise_results(), st.booleans())
def test_the_announcement_is_derived_from_the_summary(spec: dict, as_dict: bool) -> None:
    # Feature: crypt-dashboard, Property 22: A completed raise always announces and reloads
    # **Validates: Requirements 11.9**
    response = view.to_raise_response(_build_raise_result(spec, as_dict=as_dict))
    announcement = response["announcement"]
    # The announcement starts with the text built from the summary alone.
    base = view.announcement_text(spec["summary"], spec["note"])
    assert announcement.startswith(base)
    # Every non-zero count of the summary is named in it.
    for key, count in spec["summary"].items():
        if count > 0:
            assert str(count) in base
    # With no counts at all it still says something about the result.
    if not any(spec["summary"].values()):
        if spec["note"] == "nothing_to_restore":
            assert view.NOTHING_TO_RESTORE_TEXT in announcement
        else:
            assert "no files were restored" in announcement


@PBT
@given(
    st.one_of(
        st.none(),
        st.dictionaries(st.text(max_size=8), st.integers(min_value=-5, max_value=5), max_size=4),
        st.dictionaries(st.sampled_from([o.value for o in Outcome]), st.integers() | st.none() | st.text(max_size=3)),
        st.text(max_size=5),
        st.integers(),
    ),
    st.none() | st.just("nothing_to_restore") | st.text(max_size=8),
)
def test_a_malformed_summary_still_gives_a_non_empty_announcement(summary: Any, note: Any) -> None:
    # Feature: crypt-dashboard, Property 22: A completed raise always announces and reloads
    # **Validates: Requirements 11.9**
    response = view.to_raise_response(
        {"event_id": "synthetic-event", "entries": [], "summary": summary, "note": note, "recorded": True}
    )
    assert response["announcement"].strip() != ""
    assert response["reload"] is True


@PBT
@given(raise_results())
def test_the_announcement_mentions_each_triggered_warning(spec: dict) -> None:
    # Feature: crypt-dashboard, Property 22: A completed raise always announces and reloads
    # **Validates: Requirements 11.9, 11.7, 11.8**
    response = view.to_raise_response(_build_raise_result(spec, as_dict=True))
    text = response["announcement"].lower()
    assert ("may not be recorded" in text) is (response["not_recorded_warning"] is not None)
    assert ("did not match the captured digest" in text) is (response["hash_mismatch_warning"] is not None)


def test_real_engine_restore_announces_and_reloads(tmp_path: Path) -> None:
    # Feature: crypt-dashboard, Property 22: A completed raise always announces and reloads
    # **Validates: Requirements 11.9**
    with ch.scratch_store(tmp_path) as store:
        m = store.add_grave({"docs/a.txt": b"synthetic alpha", "docs/b.txt": b"synthetic beta"})
        result = restore.restore(m.event_id, None, overwrite=False)
        response = view.to_raise_response(result)
        assert response["reload"] is True
        assert "2 restored and SHA-256 verified" in response["announcement"]


# ---------------------------------------------------------------------------
# 19. Property 31: metaphor terms are paired with their plain meaning at first
#     use (task 4.17)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 31: Metaphor terms are paired with their plain meaning at first use
# Validates: Requirements 15.2
#
# Model of a rendered view: the shared page header (title and intro, which sit
# before <main> and so are present on every view) followed by the text that
# view.py authors for that view. The first occurrence of each term in that text
# must be followed by its plain-language pairing. view.py holds two fixed texts
# that name a term without a pairing (the export Raise note, whose wording is
# fixed by Requirement 18.2, and the "Not part of this Grave" label). They are
# later uses, after the paired first use in the header, and are the only
# unpaired uses a view output may contain.

import base64  # noqa: E402
import html as _html  # noqa: E402
import json  # noqa: E402
import random as _random  # noqa: E402

from reliquary import manifest as manifest_mod  # noqa: E402
from reliquary import store as store_mod  # noqa: E402

EXPECTED_PAIRINGS = {
    "Grave": "destructive command",
    "Raise": "restore files",
    "Crypt": "recorded commands",
}
INDEX_HTML = Path(view.__file__).parent / "static" / "index.html"
# EXPORT_BANNER_TEXT is a third fixed text of this kind. Requirement 23.1 fixes its
# wording exactly ("Raise is disabled here"), so it names Raise without a pairing.
# It sits above the page heading in Export_Mode, so unlike the other two it is not
# strictly a later use. The Crypt_UI pairs the terms in the header right below it.
LATER_USES = (view.EXPORT_RAISE_DISABLED_NOTE, view.LABEL_NOT_IN_GRAVE, view.EXPORT_BANNER_TEXT)
_TERM = re.compile(r"\b(Grave|Raise|Crypt)")


def _page_text(source: str) -> str:
    """Visible text of an HTML fragment: no comments, scripts, styles, svg or tags."""
    s = re.sub(r"<!--.*?-->", " ", source, flags=re.S)
    s = re.sub(r"<(script|style|svg)\b.*?</\1\s*>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", _html.unescape(s)).strip()


def _is_paired(text: str, match: re.Match) -> bool:
    """True when the term at ``match`` is followed by ``(plain meaning)``."""
    plain = EXPECTED_PAIRINGS[match.group(1)]
    return re.match(rf"\s*\({re.escape(plain)}\)", text[match.end():]) is not None


def first_use_problems(text: str) -> list[str]:
    """Terms whose first occurrence in ``text`` is not followed by its pairing."""
    problems = []
    for term in EXPECTED_PAIRINGS:
        m = re.search(rf"\b({term})", text)
        if m is not None and not _is_paired(text, m):
            problems.append(term)
    return problems


def unpaired_uses(text: str) -> list[str]:
    """Every term occurrence in ``text`` that is not followed by its pairing."""
    return [m.group(1) for m in _TERM.finditer(text) if not _is_paired(text, m)]


def _header_html() -> str:
    source = INDEX_HTML.read_text(encoding="utf-8")
    start = source.index('<header id="site-header"')
    return source[start : source.index("</header>", start)]


def _title_html() -> str:
    source = INDEX_HTML.read_text(encoding="utf-8")
    return re.search(r"<title>.*?</title>", source, flags=re.S).group(0)


def rendered_view_text(authored: list[str]) -> str:
    """Page header text followed by the strings view.py authored for the view."""
    header = _page_text(_title_html() + _header_html())
    return " ".join([header, *authored])


def _without_later_uses(text: str) -> str:
    for fixed in LATER_USES:
        text = text.replace(fixed, " ")
    return text


@st.composite
def view_outputs(draw: Any) -> tuple[str, Any]:
    """One output of every kind of view function, with its authored strings."""
    kind = draw(
        st.sampled_from(["list", "detail_live", "detail_export", "preview", "response"])
    )
    if kind == "list":
        items: list[Any] = draw(st.lists(ch.manifest_objects(), max_size=4))
        items += [ManifestParseError("/synthetic/manifests/bad.json", "invalid JSON")] * draw(
            st.integers(min_value=0, max_value=2)
        )
        out = view.to_grave_list(
            items,
            status=draw(st.none() | statuses),
            limit=draw(st.integers(min_value=-5, max_value=600)),
        )
        return kind, out
    if kind in ("detail_live", "detail_export"):
        m = draw(ch.manifest_objects())
        if kind == "detail_live":
            preview = draw(st.none() | preview_results(m) | free_preview_entries().map(lambda e: {"entries": e}))
            return kind, view.to_grave_detail(m, preview)
        present = {c.digest: draw(st.booleans()) for c in m.captured_files}
        return kind, view.to_grave_detail(m, None, blob_present=present)
    if kind == "preview":
        entries = draw(free_preview_entries())
        result = _as_result(entries, as_dict=draw(st.booleans()))
        return kind, view.to_raise_preview(result)
    spec = draw(raise_results())
    return kind, view.to_raise_response(_build_raise_result(spec, as_dict=draw(st.booleans())))


def authored_strings_of(kind: str, out: dict) -> list[str]:
    if kind == "list":
        grave_text = [t for g in out["graves"] for t in authored_strings_of_summary(g)]
        # The Glossary (task 15.3) defines Grave and Raise and names PROTECTED itself, so it is the
        # source of the pairings and is checked by its own properties, not by the first-use scan.
        rest = {k: v for k, v in out.items() if k not in ("graves", "errors", "glossary")}
        return _strings(rest) + grave_text
    if kind in ("detail_live", "detail_export"):
        return authored_strings_of_detail(out)
    return _strings(out)


def test_metaphor_pairing_table_and_phrase_helper() -> None:
    # **Validates: Requirements 15.2**
    assert view.METAPHOR_PAIRINGS == EXPECTED_PAIRINGS
    for term, plain in EXPECTED_PAIRINGS.items():
        assert view.metaphor_phrase(term) == f"{term} ({plain})"
    with pytest.raises(KeyError):
        view.metaphor_phrase("Tomb")


def test_pairing_checker_detects_a_missing_pairing() -> None:
    # Sanity check of the scanner itself.
    # **Validates: Requirements 15.2**
    assert first_use_problems("Raise files now") == ["Raise"]
    assert first_use_problems("Raise (restore files) now. Raise again") == []
    assert first_use_problems("A Grave (restore files)") == ["Grave"]
    assert first_use_problems("Reliquary Crypt (recorded commands)") == []
    assert first_use_problems("no terms here, only grave and raise in lower case") == []


def test_index_html_first_uses_carry_the_plain_term() -> None:
    # **Validates: Requirements 15.2**
    source = INDEX_HTML.read_text(encoding="utf-8")
    text = _page_text(source)
    for term in EXPECTED_PAIRINGS:
        assert re.search(rf"\b{term}", text), term
    assert first_use_problems(text) == []
    # The first uses sit in the title and the header, which come before <main>
    # and carry no hidden attribute, so they are visible on every view.
    assert source.index('<header id="site-header"') < source.index("<main")
    header_open = re.search(r'<header id="site-header"[^>]*>', source).group(0)
    assert "hidden" not in header_open
    header_text = _page_text(_title_html() + _header_html())
    assert first_use_problems(header_text) == []
    for term, plain in EXPECTED_PAIRINGS.items():
        assert f"{term} ({plain})" in header_text, term


@PBT
@given(view_outputs())
def test_first_use_in_every_rendered_view_is_paired(pair: tuple[str, Any]) -> None:
    # Feature: crypt-dashboard, Property 31: Metaphor terms are paired with their plain meaning at first use
    # **Validates: Requirements 15.2**
    kind, out = pair
    authored = authored_strings_of(kind, out)
    assert first_use_problems(rendered_view_text(authored)) == []


@PBT
@given(view_outputs())
def test_view_outputs_use_a_term_unpaired_only_in_the_known_later_uses(
    pair: tuple[str, Any],
) -> None:
    # Feature: crypt-dashboard, Property 31: Metaphor terms are paired with their plain meaning at first use
    # **Validates: Requirements 15.2**
    kind, out = pair
    for text in authored_strings_of(kind, out):
        assert unpaired_uses(_without_later_uses(text)) == [], text


def test_the_known_later_uses_name_one_term_each() -> None:
    # They are only acceptable because the paired first use precedes them.
    # **Validates: Requirements 15.2**
    assert unpaired_uses(view.EXPORT_RAISE_DISABLED_NOTE) == ["Raise"]
    assert unpaired_uses(view.LABEL_NOT_IN_GRAVE) == ["Grave"]
    assert first_use_problems(rendered_view_text([view.EXPORT_RAISE_DISABLED_NOTE, view.LABEL_NOT_IN_GRAVE])) == []


def test_every_fixed_view_text_pairs_or_avoids_the_terms() -> None:
    # **Validates: Requirements 15.2**
    fixed: list[str] = []
    for name in view.__all__:
        value = getattr(view, name)
        if isinstance(value, str):
            fixed.append(value)
        elif isinstance(value, dict):
            fixed.extend(v for v in value.values() if isinstance(v, str))
    assert fixed
    for text in fixed:
        if text in EXPECTED_PAIRINGS or text in EXPECTED_PAIRINGS.values():
            continue  # the pairing table itself
        assert unpaired_uses(_without_later_uses(text)) == [], text


# ---------------------------------------------------------------------------
# 20. Property 32: the honesty statement is on every view (task 4.18)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 32: The honesty statement is on every view
# Validates: Requirements 16.1

STATEMENT = "Tested on kiro-cli 3.8.0 (V3) on Linux only"


def _element(source: str, tag: str) -> tuple[str, str]:
    """Opening tag and inner HTML of the first ``tag`` element."""
    m = re.search(rf"(<{tag}\b[^>]*>)(.*?)</{tag}\s*>", source, flags=re.S)
    assert m is not None, tag
    return m.group(1), m.group(2)


def test_the_honest_statement_constant_is_exact_and_dash_free() -> None:
    # **Validates: Requirements 16.1**
    assert view.HONEST_STATEMENT == STATEMENT
    assert "\u2014" not in STATEMENT and "\u2013" not in STATEMENT


@PBT
@given(view_outputs())
def test_every_view_model_carries_the_exact_honest_statement(pair: tuple[str, Any]) -> None:
    # Feature: crypt-dashboard, Property 32: The honesty statement is on every view
    # **Validates: Requirements 16.1**
    kind, out = pair
    assert out["honest_statement"] == STATEMENT
    assert STATEMENT in json.dumps(out)


@PBT
@given(
    st.lists(ch.manifest_objects(), max_size=3),
    st.none() | statuses | st.text(max_size=6),
    st.one_of(st.integers(), st.none(), st.text(max_size=3)),
)
def test_the_list_carries_the_statement_empty_filtered_or_with_errors(
    items: list[Manifest], status: Any, limit: Any
) -> None:
    # Feature: crypt-dashboard, Property 32: The honesty statement is on every view
    # **Validates: Requirements 16.1**
    bad = ManifestParseError("/synthetic/manifests/bad.json", "invalid JSON")
    for batch in ([], items, [*items, bad], [bad]):
        out = view.to_grave_list(batch, status=status, limit=limit)
        assert out["honest_statement"] == STATEMENT


@PBT
@given(ch.manifest_objects(), st.booleans())
def test_the_export_mode_detail_carries_the_statement(m: Manifest, present: bool) -> None:
    # Feature: crypt-dashboard, Property 32: The honesty statement is on every view
    # **Validates: Requirements 16.1**
    out = view.to_grave_detail(m, None, blob_present={c.digest: present for c in m.captured_files})
    assert out["export"] is True
    assert out["honest_statement"] == STATEMENT


def test_index_html_footer_and_raise_dialog_show_the_statement() -> None:
    # **Validates: Requirements 16.1**
    source = INDEX_HTML.read_text(encoding="utf-8")
    footer_open, footer_inner = _element(source, "footer")
    assert 'id="site-footer"' in footer_open and "hidden" not in footer_open
    assert STATEMENT in _page_text(footer_inner)
    dialog_open, dialog_inner = _element(source, "dialog")
    assert 'id="raise-dialog"' in dialog_open
    assert STATEMENT in _page_text(dialog_inner)
    # The footer sits outside every view section, so it is shown in each view
    # and in the export, where the banner is shown in addition to it.
    assert source.index("</main>") < source.index(footer_open)
    assert "honest-statement" in footer_inner


# ---------------------------------------------------------------------------
# 21. Property 13: no file content ever appears in a crypt output, at the view
#     model level (task 4.19)
# ---------------------------------------------------------------------------

# Feature: crypt-dashboard, Property 13: No file content ever appears in a crypt output
# Validates: Requirements 8.1, 8.2, 8.3
#
# Detector: a secret leaks when it shares any 8 character window with an output
# in one of its text forms (utf-8 text, latin-1 text, hex, upper case hex,
# base64, and the JSON escaped text forms). Any leaked substring of 8 or more
# characters therefore counts, wherever it sits. Windows that also occur in the
# allowed text (view wording, the Manifest's own paths and digests, the
# workspace path) are ignored, so a path or digest is never read as a leak.
# Failure messages name a file index and a form, never the content.

_GRAM = 8


def _grams(text: str) -> set[str]:
    return {text[i : i + _GRAM] for i in range(len(text) - _GRAM + 1)}


def _forms(content: bytes) -> dict[str, str]:
    """Text forms of file bytes that a leak could take."""
    forms = {
        "latin1": content.decode("latin-1"),
        "hex": content.hex(),
        "HEX": content.hex().upper(),
        "b64": base64.b64encode(content).decode("ascii"),
    }
    forms["latin1_escaped"] = json.dumps(forms["latin1"])[1:-1]
    try:
        forms["utf8"] = content.decode("utf-8")
        forms["utf8_escaped"] = json.dumps(forms["utf8"])[1:-1]
    except UnicodeDecodeError:
        pass
    return forms


def build_secrets(contents: list[bytes]) -> list[tuple[int, str, set[str]]]:
    """(file index, form name, windows) for every text form of every content."""
    return [
        (i, name, _grams(text))
        for i, content in enumerate(contents)
        for name, text in _forms(content).items()
    ]


def _view_vocabulary() -> str:
    """Every fixed string of view.py, as one text.

    Walks the module constants: strings, dict keys and values, lists, tuples,
    sets, and the fields of module-level dataclass instances (such as the
    fixed VerifiedBadge objects), at any depth. Classes, functions and modules
    are not walked, and no runtime data is involved.
    """
    parts: list[str] = []

    def walk(value: Any, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, dict):
            for k, v in value.items():
                walk(k, depth + 1)
                walk(v, depth + 1)
        elif isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                walk(item, depth + 1)
        elif dataclasses.is_dataclass(value) and not isinstance(value, type):
            for f in dataclasses.fields(value):
                walk(getattr(value, f.name), depth + 1)

    for value in vars(view).values():
        walk(value)
    # Also every string constant written in the source: dict keys and text built inside functions
    # (such as the hero keys) are fixed view wording too, and are not module level values.
    import ast
    from pathlib import Path

    tree = ast.parse(Path(view.__file__).read_text(encoding="utf-8"))
    parts.extend(n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str))
    return "\n".join(parts)


def allowed_text(manifests: list[Manifest], *extra: str) -> str:
    """Text a view may legitimately show: wording, Manifest fields, and ``extra``."""
    # Both JSON escapings: the scanner reads the output as ASCII escaped and as raw text, so a
    # Manifest field with non ASCII characters (a warning, a path) must be allowed in both.
    dumps = [
        json.dumps(manifest_mod.manifest_to_dict(m), ensure_ascii=ascii_only)
        for m in manifests
        for ascii_only in (True, False)
    ]
    return "\n".join([_view_vocabulary(), *dumps, *extra])


def _haystack(output: Any) -> str:
    return "\n".join(
        [
            json.dumps(output, ensure_ascii=False),
            json.dumps(output, ensure_ascii=True),
            repr(output),
        ]
    )


def find_leaks(
    output: Any, secrets: list[tuple[int, str, set[str]]], allowed: set[str]
) -> list[str]:
    """Descriptions ("file 0 hex") of every secret form that shares a window with ``output``."""
    seen = _grams(_haystack(output)) - allowed
    if not seen:
        return []
    return [f"file {i} {name}" for i, name, grams in secrets if not grams.isdisjoint(seen)]


@st.composite
def secret_contents(draw: Any) -> bytes:
    """Random, large, binary or unicode bytes of at least 12 bytes."""
    kind = draw(st.sampled_from(["random", "large", "unicode", "text_unicode"]))
    if kind == "random":
        return draw(st.binary(min_size=16, max_size=600))
    if kind == "large":
        seed = draw(st.integers(min_value=0, max_value=2**32))
        size = draw(st.integers(min_value=8_000, max_value=40_000))
        return _random.Random(seed).randbytes(size)
    text = draw(
        st.text(
            alphabet=st.characters(
                blacklist_categories=("Cs",),
                min_codepoint=0x80 if kind == "unicode" else 0x20,
            ),
            min_size=12,
            max_size=1500,
        )
    )
    return text.encode("utf-8")


@st.composite
def content_graves(draw: Any) -> dict:
    """Files with secret bytes and a kind, skipped paths, and bytes of existing targets."""
    n = draw(st.integers(min_value=1, max_value=3))
    contents = [draw(secret_contents()) for _ in range(n)]
    kinds = draw(
        st.lists(st.sampled_from(["free", "exists", "missing_blob"]), min_size=n, max_size=n)
    )
    existing = [draw(st.binary(min_size=16, max_size=300)) for _ in range(n)]
    skipped = draw(
        st.lists(st.sampled_from(list(ReasonCode)), max_size=2).map(
            lambda codes: {f"skipped/s{i}.txt": c for i, c in enumerate(codes)}
        )
    )
    return {"contents": contents, "kinds": kinds, "existing": existing, "skipped": skipped}


def _all_view_outputs(store: Any, m: Manifest, files: dict[str, bytes], phase: str) -> list[Any]:
    """Every list, detail, preview and raise structure for the current Store state."""
    current = manifest_mod.read(m.event_id)
    preview = restore.preview(m.event_id, None, overwrite=False)
    present = {c.digest: store_mod.blob_exists(c.digest) for c in current.captured_files}
    return [
        view.to_grave_list(list(manifest_mod.read_all())),
        view.to_grave_list(list(manifest_mod.read_all(str(store.workspace))), status=current.status, limit=1),
        view.to_grave_detail(current, preview),
        view.to_grave_detail(current, preview.to_dict()),
        view.to_grave_detail(current),
        view.to_grave_detail(current, None, blob_present=present),
        view.to_raise_preview(preview, captured_count=len(files)),
        view.to_raise_preview(preview.to_dict()),
        view.to_raise_preview(restore.preview(m.event_id, list(files)[:1], overwrite=False)),
    ]


@PBT_FS
@given(content_graves())
def test_no_view_output_contains_file_content(tmp_path: Path, spec: dict) -> None:
    # Feature: crypt-dashboard, Property 13: No file content ever appears in a crypt output
    # **Validates: Requirements 8.1, 8.2, 8.3**
    with ch.scratch_store(tmp_path) as store:
        files = {f"dir{i}/file{i}.bin": data for i, data in enumerate(spec["contents"])}
        missing = {p for (p, _), k in zip(files.items(), spec["kinds"]) if k == "missing_blob"}
        m = store.add_grave(files, skipped=spec["skipped"], missing_blobs=missing)
        for (path, _), kind, other in zip(files.items(), spec["kinds"], spec["existing"]):
            if kind == "exists":
                target = store.workspace / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(other)

        contents = list(spec["contents"]) + [
            other for kind, other in zip(spec["kinds"], spec["existing"]) if kind == "exists"
        ]
        secrets = build_secrets(contents)

        outputs = _all_view_outputs(store, m, files, "before")

        # A real restore through the shared engine, then the response models.
        result = restore.restore(m.event_id, None, overwrite=False)
        outputs.append(view.to_raise_response(result))
        outputs.append(view.to_raise_response(result.to_dict()))
        outputs.extend(_all_view_outputs(store, m, files, "after"))

        after = manifest_mod.read(m.event_id)
        assert after.restore_records, "the restore must have been recorded"
        allowed = _grams(allowed_text([m, after], str(store.root), str(store.workspace)))
        for n, out in enumerate(outputs):
            assert find_leaks(out, secrets, allowed) == [], f"output {n}"


@PBT_FS
@given(content_graves())
def test_restored_files_are_verified_but_their_bytes_stay_out_of_the_response(
    tmp_path: Path, spec: dict
) -> None:
    # Feature: crypt-dashboard, Property 13: No file content ever appears in a crypt output
    # **Validates: Requirements 8.1, 8.2**
    with ch.scratch_store(tmp_path) as store:
        files = {f"dir{i}/file{i}.bin": data for i, data in enumerate(spec["contents"])}
        m = store.add_grave(files)
        result = restore.restore(m.event_id, None, overwrite=False)
        response = view.to_raise_response(result)
        # The engine did restore real bytes, so a clean response is not vacuous.
        for path, data in files.items():
            assert (store.workspace / path).read_bytes() == data
        assert response["summary"].get("restored_verified") == len(files)
        allowed = _grams(allowed_text([manifest_mod.read(m.event_id)], str(store.root)))
        assert find_leaks(response, build_secrets(list(files.values())), allowed) == []


@PBT
@given(
    secret_contents(),
    st.sampled_from(["latin1", "hex", "HEX", "b64", "utf8"]),
    st.sampled_from(["top_level", "nested_list", "dict_key"]),
    st.data(),
)
def test_the_scanner_detects_leaked_bytes_in_every_form_and_place(
    content: bytes, form: str, place: str, data: st.DataObject
) -> None:
    # Sanity check of the scanner: it must flag a leak and stay quiet otherwise.
    # Feature: crypt-dashboard, Property 13: No file content ever appears in a crypt output
    # **Validates: Requirements 8.1, 8.2, 8.3**
    forms = _forms(content)
    if form not in forms:
        form = "latin1"
    text = forms[form]
    m = data.draw(ch.manifest_objects())
    allowed = _grams(allowed_text([m]))
    clean = view.to_grave_detail(m)
    secrets = build_secrets([content])

    assert find_leaks(clean, secrets, allowed) == []

    # Leak any slice of at least 8 characters, from the whole text down to 8.
    length = data.draw(st.integers(min_value=_GRAM, max_value=min(len(text), 4000)))
    start = data.draw(st.integers(min_value=0, max_value=len(text) - length))
    piece = text[start : start + length]
    assume(not _grams(piece) <= allowed)

    leaky = copy.deepcopy(clean)
    if place == "top_level":
        leaky["note"] = f"see {piece} here"
    elif place == "nested_list":
        leaky["captured_files"] = [*leaky["captured_files"], {"path": "x", "extra": [piece]}]
    else:
        leaky["status"] = {**leaky["status"], piece: "x"}
    assert find_leaks(leaky, secrets, allowed) != []


# ---------------------------------------------------------------------------
# 22. Task 12.1: restore fields, comparison with the last commit, epitaph,
#     ghost flag and export banner text (Properties 54 to 60)
# ---------------------------------------------------------------------------

import dataclasses  # noqa: E402
from types import SimpleNamespace  # noqa: E402

DASHES = ("\u2014", "\u2013")
ABSENT = object()
flag_or_absent = st.sampled_from([True, False, None, ABSENT])
head_flags = st.sampled_from([True, False, None])
HEAD_LABELS = {
    True: "Identical to the last commit",
    False: "Differs from the last commit",
    None: "Not compared with the last commit",
}


def _compare_entry(path: str, new: Any = ABSENT, old: Any = ABSENT, *, shape: str = "dict") -> Any:
    """A preview-shaped entry carrying either, both or neither comparison field name."""
    d: dict[str, Any] = {
        "path": path,
        "outcome": "refused_exists",
        "outcome_reason": "target_exists",
        "skip_reason_code": None,
    }
    if new is not ABSENT:
        d["current_file_matches_head"] = new
    if old is not ABSENT:
        d["matches_head"] = old
    return d if shape == "dict" else SimpleNamespace(**d)


def _expected_comparison(new: Any, old: Any) -> bool | None:
    if isinstance(new, bool):
        return new
    if isinstance(old, bool):
        return old
    return None


def test_new_fixed_texts_are_exact_and_dash_free() -> None:
    # Feature: crypt-dashboard, Property 54: Comparison values are read under either field name and labelled exactly
    # **Validates: Requirements 22.1, 22.4, 22.5, 22.10, 23.1, 23.5**
    assert view.EXPORT_BANNER_TEXT == "Read-only replay of real recorded trials. Nothing runs or restores in your browser."
    assert view.LABEL_REPLACED_COMMITTED == "Replaced a file that was identical to the last commit"
    assert view.HEAD_LABEL_IDENTICAL == HEAD_LABELS[True]
    assert view.HEAD_LABEL_DIFFERS == HEAD_LABELS[False]
    assert view.HEAD_LABEL_NOT_COMPARED == HEAD_LABELS[None]
    for text in (
        view.EXPORT_BANNER_TEXT,
        view.LABEL_REPLACED_COMMITTED,
        view.HEAD_EXPLANATION,
        view.HEAD_NOTE_EXPORT,
        *view.OUTCOME_REASON_LABELS.values(),
    ):
        assert not any(d in text for d in DASHES), text


@PBT
@given(flag_or_absent, flag_or_absent, st.sampled_from(["dict", "object"]))
def test_comparison_reads_the_new_name_then_the_old_name(new: Any, old: Any, shape: str) -> None:
    # Feature: crypt-dashboard, Property 54: Comparison values are read under either field name and labelled exactly
    # **Validates: Requirements 22.3, 22.4**
    entry = _compare_entry("synthetic/a.txt", new, old, shape=shape)
    expected = _expected_comparison(new, old)
    assert view.head_comparison(entry) is expected
    assert view.head_label(expected) == HEAD_LABELS[expected]

    preview = view.to_raise_preview({"event_id": "synthetic-event", "entries": [entry]}, captured_count=1)
    shown = preview["entries"][0]
    assert shown["current_file_matches_head"] is expected
    assert shown["head_label"] == HEAD_LABELS[expected]
    # The comparison never changes the predicted Outcome or reason.
    assert (shown["outcome"], shown["outcome_reason"]) == ("refused_exists", "target_exists")
    assert preview["identical_to_head_count"] == (1 if expected is True else 0)


@PBT
@given(
    st.one_of(
        st.integers(),
        st.text(max_size=8),
        st.lists(st.integers(), max_size=2),
        st.sampled_from([0, 1, "true", "false"]),
    ),
    st.sampled_from(["current_file_matches_head", "matches_head"]),
)
def test_a_comparison_value_that_is_not_a_bool_is_never_identical(value: Any, name: str) -> None:
    # Feature: crypt-dashboard, Property 54: Comparison values are read under either field name and labelled exactly
    # **Validates: Requirements 22.4**
    entry = {"path": "a", "outcome": "refused_exists", "outcome_reason": "target_exists", name: value}
    assert view.head_comparison(entry) is None
    assert view.head_label(view.head_comparison(entry)) == HEAD_LABELS[None]
    assert view.to_raise_preview({"entries": [entry]})["head_explanation"] is None


@PBT
@given(head_flags, st.booleans())
def test_restore_entry_objects_and_their_dicts_give_the_same_comparison(flag: Any, as_dict: bool) -> None:
    # Feature: crypt-dashboard, Property 54: Comparison values are read under either field name and labelled exactly
    # **Validates: Requirements 22.3, 22.4**
    entry = RestoreEntry(
        path="synthetic/b.txt",
        outcome=Outcome.REFUSED_EXISTS,
        outcome_reason=OutcomeReason.TARGET_EXISTS,
        current_file_matches_head=flag,
    )
    as_object = view.to_raise_preview(
        restore.RestoreResult(event_id="e", is_preview=True, entries=[entry]), captured_count=1
    )
    as_mapping = view.to_raise_preview(
        restore.RestoreResult(event_id="e", is_preview=True, entries=[entry]).to_dict(), captured_count=1
    )
    assert as_object == as_mapping
    assert as_object["entries"][0]["current_file_matches_head"] is flag
    # The deprecated alias on the object reads the same value.
    assert view.head_comparison(entry) is flag


# --- Property 55: the explanation appears if and only if some entry is identical


@st.composite
def compared_entries(draw: Any) -> list[dict]:
    n = draw(st.integers(min_value=0, max_value=8))
    entries = []
    for i in range(n):
        outcome, reason = draw(_outcome_and_reason)
        entries.append(
            {
                "path": f"synthetic/c{i}.txt",
                "outcome": outcome,
                "outcome_reason": reason,
                "skip_reason_code": None,
                "current_file_matches_head": draw(head_flags),
            }
        )
    return entries


@PBT
@given(compared_entries())
def test_explanation_is_shown_if_and_only_if_some_entry_is_identical(entries: list[dict]) -> None:
    # Feature: crypt-dashboard, Property 55: The identical-to-commit explanation is shown if and only if an entry is identical
    # **Validates: Requirements 22.4, 22.5**
    preview = view.to_raise_preview({"event_id": "e", "entries": entries})
    identical = sum(1 for e in entries if e["current_file_matches_head"] is True)
    assert preview["identical_to_head_count"] == identical
    if identical:
        assert preview["head_explanation"] == view.HEAD_EXPLANATION
    else:
        assert preview["head_explanation"] is None
    # The flags change nothing but their own fields.
    without = view.to_raise_preview(
        {"event_id": "e", "entries": [{k: v for k, v in e.items() if k != "current_file_matches_head"} for e in entries]}
    )
    for with_flag, bare in zip(preview["entries"], without["entries"]):
        for key in ("path", "outcome", "outcome_reason", "label", "selectable", "selected_by_default"):
            assert with_flag[key] == bare[key], key
    for key in ("restorable_count", "refused_count", "default_selected", "confirm_enabled"):
        assert preview[key] == without[key], key
    # No key anywhere offers an overwrite.
    assert not [k for k in _all_keys(preview) if "overwrite" in k.lower()]


def test_explanation_says_what_the_spec_requires() -> None:
    # Feature: crypt-dashboard, Property 55: The identical-to-commit explanation is shown if and only if an entry is identical
    # **Validates: Requirements 22.5**
    text = view.HEAD_EXPLANATION
    assert "identical to the last commit" in text
    assert "git can bring it back" in text
    assert "never overwrites an existing file" in text
    assert "stays untouched" in text
    assert "reliquary CLI or MCP server" in text
    assert "replace_committed" in text
    # It pairs the metaphor term at its use and offers no control.
    assert "Raise (restore files)" in text
    assert unpaired_uses(text) == []


@PBT
@given(compared_entries())
def test_the_explanation_keeps_the_metaphor_pairing_rules(entries: list[dict]) -> None:
    # Feature: crypt-dashboard, Property 55: The identical-to-commit explanation is shown if and only if an entry is identical
    # **Validates: Requirements 22.5, 15.2**
    preview = view.to_raise_preview({"event_id": "e", "entries": entries})
    authored = _strings(preview)
    assert first_use_problems(rendered_view_text(authored)) == []
    for text in authored:
        assert unpaired_uses(_without_later_uses(text)) == [], text


# --- Property 56: replaced label

@st.composite
def manifests_with_used_flags(draw: Any) -> Manifest:
    m = draw(ch.manifest_objects())
    for record in m.restore_records:
        for entry in record.entries:
            entry.replace_committed_used = draw(head_flags)
            entry.current_file_matches_head = draw(head_flags)
    return m


@PBT
@given(manifests_with_used_flags())
def test_the_replaced_label_is_shown_exactly_for_entries_that_replaced_a_committed_file(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 56: The replaced label follows replace_committed_used exactly
    # **Validates: Requirements 22.1, 22.3**
    detail = view.to_grave_detail(m)
    shown = [e for r in detail["restore_records"] for e in r["entries"]]
    recorded = [e for r in m.restore_records for e in r.entries]
    assert len(shown) == len(recorded)
    ordered = [e for r in view._restore_records_newest_first(m.restore_records) for e in r.entries]
    for got, want in zip(shown, ordered):
        assert got["replace_committed_used"] is want.replace_committed_used
        if want.replace_committed_used is True:
            assert got["replace_committed_label"] == "Replaced a file that was identical to the last commit"
        else:
            assert got["replace_committed_label"] is None
        # The badge is still the entry's own verified badge.
        assert got["badge"] == view.verified_badge(want.verified).to_dict()
        assert got["current_file_matches_head"] is want.current_file_matches_head
        assert got["head_label"] == HEAD_LABELS[want.current_file_matches_head]


@PBT
@given(
    st.lists(st.tuples(head_flags, st.sampled_from([True, False, None])), max_size=6),
    st.booleans(),
)
def test_the_raise_response_carries_the_replaced_label(items: list[tuple[Any, Any]], as_dict: bool) -> None:
    # Feature: crypt-dashboard, Property 56: The replaced label follows replace_committed_used exactly
    # **Validates: Requirements 22.1**
    entries = [
        RestoreEntry(
            path=f"synthetic/r{i}.txt",
            outcome=Outcome.RESTORED_VERIFIED,
            verified=verified,
            replace_committed_used=used,
        )
        for i, (used, verified) in enumerate(items)
    ]
    result = restore.RestoreResult(event_id="e", is_preview=False, entries=entries)
    response = view.to_raise_response(result.to_dict() if as_dict else result)
    for got, (used, verified) in zip(response["entries"], items):
        assert got["replace_committed_used"] is used
        assert got["replace_committed_label"] == (view.LABEL_REPLACED_COMMITTED if used is True else None)
        assert got["verified"] is verified
        assert got["badge"] == view.verified_badge(verified).to_dict()


# --- Property 57: every Outcome_Reason has a plain label

def test_every_outcome_reason_has_a_distinct_plain_label_not_the_raw_code() -> None:
    # Feature: crypt-dashboard, Property 57: Every Outcome_Reason has a plain label
    # **Validates: Requirements 22.2**
    assert set(view.OUTCOME_REASON_LABELS) == {r.value for r in OutcomeReason}
    assert OutcomeReason.NOT_IN_HEAD.value in view.OUTCOME_REASON_LABELS
    assert OutcomeReason.HEAD_UNAVAILABLE.value in view.OUTCOME_REASON_LABELS
    labels = [view.outcome_reason_label(r) for r in OutcomeReason]
    assert len(set(labels)) == len(OutcomeReason)
    for reason, label in zip(OutcomeReason, labels):
        assert label and label.strip()
        assert label != reason.value
        assert "_" not in label  # never a raw code
        assert not FAVORABLE.search(label)
        assert view.outcome_reason_label(reason.value) == label
    assert "last commit" in view.outcome_reason_label(OutcomeReason.NOT_IN_HEAD)
    assert "last commit" in view.outcome_reason_label(OutcomeReason.HEAD_UNAVAILABLE)
    assert view.outcome_reason_label(None) is None


@PBT
@given(outcomes, outcome_reasons, reason_codes)
def test_outcome_reason_label_travels_with_every_view_that_shows_a_reason(
    outcome: Outcome, reason: OutcomeReason | None, code: ReasonCode | None
) -> None:
    # Feature: crypt-dashboard, Property 57: Every Outcome_Reason has a plain label
    # **Validates: Requirements 22.2**
    expected = None if reason is None else view.OUTCOME_REASON_LABELS[reason.value]
    assert view.recoverability_view(outcome, reason, code)["outcome_reason_label"] == expected
    entry = {
        "path": "a",
        "outcome": outcome.value,
        "outcome_reason": None if reason is None else reason.value,
        "skip_reason_code": None if code is None else code.value,
    }
    assert view.to_raise_preview({"entries": [entry]})["entries"][0]["outcome_reason_label"] == expected
    restored = RestoreEntry(path="a", outcome=outcome, outcome_reason=reason, skip_reason_code=code)
    response = view.to_raise_response(restore.RestoreResult(event_id="e", is_preview=False, entries=[restored]))
    assert response["entries"][0]["outcome_reason_label"] == expected


@PBT
@given(st.one_of(st.text(max_size=12), st.integers(), st.lists(st.integers(), max_size=2)))
def test_outcome_reason_label_is_total_on_unknown_values(value: Any) -> None:
    # Feature: crypt-dashboard, Property 57: Every Outcome_Reason has a plain label
    # **Validates: Requirements 22.2**
    label = view.outcome_reason_label(value)
    assert isinstance(label, str) and label.strip()
    if not isinstance(value, str) or value not in view.OUTCOME_REASON_LABELS:
        assert label == view._UNKNOWN_OUTCOME_REASON_LABEL


@PBT
@given(ch.manifest_objects())
def test_recorded_restore_entries_show_a_plain_reason_label(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 57: Every Outcome_Reason has a plain label
    # **Validates: Requirements 22.2**
    detail = view.to_grave_detail(m)
    for record in detail["restore_records"]:
        for entry in record["entries"]:
            if entry["outcome_reason"] is None:
                assert entry["outcome_reason_label"] is None
            else:
                assert entry["outcome_reason_label"] == view.OUTCOME_REASON_LABELS[entry["outcome_reason"]]


# --- Property 58: epitaph

_EPITAPH_VERIFIED = re.compile(r"Here lie (\d+) (files?), raised and verified")
_EPITAPH_CAPTURED = re.compile(
    r"Here lie (\d+) (files?), captured(?: and waiting to be raised|, but no stored copy can be relied on)"
    r"(?:, (\d+) skipped)?"
)


def _check_epitaph(m: Manifest, text: str) -> None:
    verified = {
        e.path for r in m.restore_records for e in r.entries if e.verified is True
    }
    captured, skipped = len(m.captured_files), len(m.skipped_files)
    assert isinstance(text, str) and text.strip()
    assert "Here lie 1 files" not in text
    assert not any(d in text for d in DASHES)
    if verified:
        found = _EPITAPH_VERIFIED.fullmatch(text)
        assert found, text
        assert int(found.group(1)) == len(verified)
        assert found.group(2) == ("file" if len(verified) == 1 else "files")
    elif captured:
        found = _EPITAPH_CAPTURED.fullmatch(text)
        assert found, text
        assert int(found.group(1)) == captured
        assert found.group(2) == ("file" if captured == 1 else "files")
        assert (found.group(3) is not None) == (skipped > 0)
        if skipped:
            assert int(found.group(3)) == skipped
        if m.status is Status.NOT_PROTECTED:
            assert "no stored copy can be relied on" in text
            assert "waiting to be raised" not in text
        else:
            assert "waiting to be raised" in text
    elif m.status is Status.NOT_PROTECTED:
        assert "No stored copy exists" in text
    elif m.status is Status.NOTHING_AT_RISK:
        assert "No files were at risk" in text
    # Favorable words are reserved for the status label, never in an epitaph.
    assert not FAVORABLE.search(text), text
    assert "waiting to be raised" not in text or m.status is not Status.NOT_PROTECTED


@PBT
@given(ch.manifest_objects())
def test_epitaph_states_only_what_is_recorded_in_every_view(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 58: The epitaph states only what is recorded
    # **Validates: Requirements 24.6**
    summary = view.to_grave_summary(m).to_dict()
    detail = view.to_grave_detail(m)
    exported = view.to_grave_detail(m, None, blob_present={})
    listing = view.to_grave_list([m])
    assert summary["epitaph"] == detail["epitaph"] == exported["epitaph"] == listing["graves"][0]["epitaph"] == view.epitaph(m)
    _check_epitaph(m, summary["epitaph"])


@PBT
@given(st.integers(min_value=1, max_value=6), st.integers(min_value=0, max_value=3), statuses)
def test_epitaph_counts_distinct_verified_paths_and_singular_wording(n: int, extra_records: int, status: Status) -> None:
    # Feature: crypt-dashboard, Property 58: The epitaph states only what is recorded
    # **Validates: Requirements 24.6**
    paths = [f"synthetic/v{i}.txt" for i in range(n)]
    entries = [
        RestoreEntry(path=p, outcome=Outcome.RESTORED_VERIFIED, verified=True) for p in paths
    ] + [RestoreEntry(path="synthetic/other.txt", outcome=Outcome.RESTORED_HASH_MISMATCH, verified=False)]
    records = [
        manifest_mod.RestoreRecord(
            restore_id=f"r{i}", created_at="2026-01-01T00:00:00Z", overwrite=False,
            requested_paths=None, summary={}, entries=list(entries),
        )
        for i in range(1 + extra_records)
    ]
    m = Manifest(
        event_id="synthetic-event", created_at="2026-01-01T00:00:00Z", command="rm x",
        workspace="/synthetic/ws", status=status, restore_records=records,
    )
    text = view.epitaph(m)
    assert text == (f"Here lie 1 file, raised and verified" if n == 1 else f"Here lie {n} files, raised and verified")


def test_epitaph_examples_for_each_status() -> None:
    # Feature: crypt-dashboard, Property 58: The epitaph states only what is recorded
    # **Validates: Requirements 24.6**
    def grave(status: Status, captured: int, skipped: int) -> Manifest:
        return Manifest(
            event_id="synthetic-event", created_at="2026-01-01T00:00:00Z", command="rm x",
            workspace="/synthetic/ws", status=status,
            captured_files=[
                manifest_mod.CapturedFile(path=f"c{i}", digest="0" * 64, size=1, mode=0o644, mtime="2026-01-01T00:00:00Z")
                for i in range(captured)
            ],
            skipped_files=[
                manifest_mod.SkippedFile(path=f"s{i}", reason_code=ReasonCode.IGNORED) for i in range(skipped)
            ],
        )

    assert view.epitaph(grave(Status.PROTECTED, 3, 0)) == "Here lie 3 files, captured and waiting to be raised"
    assert view.epitaph(grave(Status.PROTECTED, 1, 0)) == "Here lie 1 file, captured and waiting to be raised"
    assert view.epitaph(grave(Status.PARTIAL, 3, 2)) == "Here lie 3 files, captured and waiting to be raised, 2 skipped"
    assert view.epitaph(grave(Status.NOT_PROTECTED, 0, 2)) == "No stored copy exists for this command"
    assert view.epitaph(grave(Status.NOTHING_AT_RISK, 0, 0)) == "No files were at risk"
    # A failed capture that stored some files never reads as waiting to be raised.
    assert "relied on" in view.epitaph(grave(Status.NOT_PROTECTED, 2, 1))


# --- Property 59: ghost flag

def _spec_for_ghost(entries: list[dict], all_verified: bool) -> dict:
    return {
        "entries": entries,
        "summary": _summary_of(entries),
        "all_selected_verified": all_verified,
        "recorded": True,
        "note": None,
        "overwrite": False,
    }


@PBT
@given(raise_results(), st.booleans())
def test_ghost_is_true_only_for_all_verified_with_a_restored_entry(spec: dict, as_dict: bool) -> None:
    # Feature: crypt-dashboard, Property 59: The ghost flag follows the verified restore exactly
    # **Validates: Requirements 24.7**
    response = view.to_raise_response(_build_raise_result(spec, as_dict=as_dict))
    expected = spec["all_selected_verified"] is True and any(
        e["outcome"] == Outcome.RESTORED_VERIFIED.value for e in spec["entries"]
    )
    assert response["ghost"] is expected
    # The ARIA text still carries the same facts: announced from the summary.
    assert response["announcement"].startswith("Restore finished:")


@PBT
@given(st.lists(st.sampled_from([o.value for o in Outcome]), max_size=6), st.booleans(), st.booleans())
def test_a_preview_result_never_sets_the_ghost(outcome_values: list[str], all_verified: bool, as_dict: bool) -> None:
    # Feature: crypt-dashboard, Property 59: The ghost flag follows the verified restore exactly
    # **Validates: Requirements 24.7**
    entries = [
        RestoreEntry(path=f"synthetic/p{i}.txt", outcome=Outcome(o), verified=None)
        for i, o in enumerate(outcome_values)
    ]
    result = restore.RestoreResult(
        event_id="e", is_preview=True, entries=entries, all_selected_verified=all_verified
    )
    response = view.to_raise_response(result.to_dict() if as_dict else result)
    assert response["ghost"] is False
    assert "ghost" not in view.to_raise_preview(result)


def test_ghost_examples() -> None:
    # Feature: crypt-dashboard, Property 59: The ghost flag follows the verified restore exactly
    # **Validates: Requirements 24.7**
    ok = RestoreEntry(path="a", outcome=Outcome.RESTORED_VERIFIED, verified=True)
    refused = RestoreEntry(path="b", outcome=Outcome.REFUSED_EXISTS, outcome_reason=OutcomeReason.TARGET_EXISTS)

    def ghost(entries: list[RestoreEntry], all_verified: bool) -> bool:
        result = restore.RestoreResult(
            event_id="e", is_preview=False, entries=entries, all_selected_verified=all_verified
        )
        return view.to_raise_response(result)["ghost"]

    assert ghost([ok], True) is True
    assert ghost([ok, refused], True) is True
    assert ghost([ok], False) is False
    assert ghost([refused], True) is False  # nothing was restored
    assert ghost([], True) is False


# --- Property 60: export banner text

@PBT
@given(ch.manifest_objects(), st.data())
def test_the_banner_text_is_in_no_live_view_output(m: Manifest, data: st.DataObject) -> None:
    # Feature: crypt-dashboard, Property 60: The export banner text is defined once and absent from live views
    # **Validates: Requirements 23.1, 23.3, 23.4**
    preview = data.draw(preview_results(m))
    outputs = [
        view.to_grave_list([m]),
        view.to_grave_detail(m, preview),
        view.to_raise_preview(preview),
        view.to_raise_response(_build_raise_result(data.draw(raise_results()), as_dict=True)),
    ]
    for out in outputs:
        assert view.EXPORT_BANNER_TEXT not in json.dumps(out)
        assert "banner_text" not in out


@PBT
@given(ch.manifest_objects())
def test_export_detail_shows_recorded_comparisons_only_with_the_no_live_note(m: Manifest) -> None:
    # Feature: crypt-dashboard, Property 60: The export banner text is defined once and absent from live views
    # **Validates: Requirements 22.10**
    exported = view.to_grave_detail(m, None, blob_present={})
    live = view.to_grave_detail(m, None)
    assert exported["head_note_export"] == view.HEAD_NOTE_EXPORT
    assert "No live comparison was made" in exported["head_note_export"]
    assert live["head_note_export"] is None
    # No live preview exists in an export, so no recoverability entry carries a comparison.
    assert exported["recoverability"] == [] and exported["recoverability_checked"] is False
    recorded = [e for r in m.restore_records for e in r.entries]
    shown = [e for r in exported["restore_records"] for e in r["entries"]]
    assert sorted(str(e["current_file_matches_head"]) for e in shown) == sorted(
        str(e.current_file_matches_head) for e in recorded
    )


@PBT
@given(ch.manifest_objects(), st.data())
def test_new_view_strings_hold_no_file_content_and_no_dashes(m: Manifest, data: st.DataObject) -> None:
    # Feature: crypt-dashboard, Property 61: New view strings carry no dash and no file content
    # **Validates: Requirements 22.2, 23.5, 24.6**
    preview = data.draw(preview_results(m))
    outputs = [
        view.to_grave_summary(m).to_dict(),
        view.to_grave_detail(m, preview),
        view.to_grave_detail(m, None, blob_present={}),
        view.to_raise_preview(preview),
    ]
    new_keys = {
        "epitaph", "head_note_export", "head_label", "head_explanation", "replace_committed_label",
        "outcome_reason_label",
    }

    def walk(obj: Any) -> list[str]:
        found: list[str] = []
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in new_keys and isinstance(v, str):
                    found.append(v)
                found.extend(walk(v))
        elif isinstance(obj, list):
            for v in obj:
                found.extend(walk(v))
        return found

    for out in outputs:
        for text in walk(out):
            assert not any(d in text for d in DASHES), text
            assert len(text) < 400  # a sentence, never a payload


# ===========================================================================
# Task 13: graveyard presentation data (Properties 80 to 83)
# ===========================================================================

import dataclasses  # noqa: E402

from reliquary import manifest as manifest_mod  # noqa: E402


def _hero_tally(manifests: list[Manifest]) -> dict:
    """An independent tally from plain dicts, not from view.py or the dataclass attributes."""
    docs = [dataclasses.asdict(m) for m in manifests]
    pairs = set()
    for doc in docs:
        for record in doc["restore_records"]:
            for entry in record["entries"]:
                if entry["verified"] is True:
                    pairs.add((doc["event_id"], entry["path"]))
    return {
        "commands": len(docs),
        "files": sum(len(d["captured_files"]) for d in docs),
        "raised": len(pairs),
        "not_protected": sum(1 for d in docs if str(getattr(d["status"], "value", d["status"])) == "NOT_PROTECTED"),
    }


def _hero_text(commands: int, files: int, raised: int, not_protected: int) -> list[str]:
    return [
        "1 command recorded" if commands == 1 else f"{commands} commands recorded",
        "1 file captured" if files == 1 else f"{files} files captured",
        f"{raised} file restored and SHA-256 verified" if raised == 1 else f"{raised} files restored and SHA-256 verified",
        f"{not_protected} NOT PROTECTED",
    ]


# Feature: crypt-dashboard, Property 80: Hero figures equal an independent tally over every matching Manifest
# Validates: Requirements 25.2, 25.3, 25.4
@PBT
@given(
    items=ch.manifest_lists(max_size=8, with_restore_records=True),
    wanted=st.none() | st.sampled_from(list(Status)),
    limit=st.integers(min_value=1, max_value=4),
    broken=st.integers(min_value=0, max_value=3),
)
def test_hero_figures_equal_an_independent_tally_and_ignore_limit_and_unreadable_files(
    items: list[Manifest], wanted: Status | None, limit: int, broken: int
) -> None:
    matching = [m for m in items if wanted is None or m.status is wanted]
    expected = _hero_tally(matching)
    errors = [manifest_mod.ManifestParseError(f"/synthetic/bad{i}.json", "not valid JSON") for i in range(broken)]
    listing = view.to_grave_list([*errors, *items], status=wanted, limit=limit)
    hero = listing["hero"]
    assert hero["commands_recorded"] == expected["commands"] == listing["total"]
    assert hero["files_captured"] == expected["files"]
    assert hero["raised_verified"] == expected["raised"]
    assert hero["not_protected"] == expected["not_protected"]
    assert hero["hero_text"] == _hero_text(expected["commands"], expected["files"], expected["raised"], expected["not_protected"])
    # Not limited by the page size, and the same for any limit.
    assert listing["shown"] <= limit
    assert view.to_grave_list(items, status=wanted, limit=view.MAX_LIMIT)["hero"] == hero
    # Counts only: no path, no command, no digest in the figures.
    assert set(hero) == {"commands_recorded", "files_captured", "raised_verified", "not_protected", "hero_text"}


# Feature: crypt-dashboard, Property 80: Hero figures equal an independent tally over every matching Manifest
# Validates: Requirements 25.3
@PBT
@given(m=ch.manifest_objects(statuses=(Status.PROTECTED,), with_restore_records=True))
def test_raised_verified_counts_distinct_event_and_path_pairs(m: Manifest) -> None:
    once = view.hero_figures([m])["raised_verified"]
    # The same restore recorded twice in one Grave counts each path once.
    doubled = dataclasses.replace(m, restore_records=m.restore_records * 2)
    assert view.hero_figures([doubled])["raised_verified"] == once
    # The same paths in a second Grave (another Event_Id) count again.
    other = dataclasses.replace(m, event_id=m.event_id + "-copy")
    assert view.hero_figures([m, other])["raised_verified"] == 2 * once
    assert view.hero_figures([m])["files_captured"] == len(m.captured_files)


# Feature: crypt-dashboard, Property 80: Hero figures equal an independent tally over every matching Manifest
# Validates: Requirements 25.2
@PBT
@given(m=ch.manifest_objects().filter(lambda m: len(m.captured_files) == 1))
def test_hero_wording_uses_the_singular_for_exactly_one(m: Manifest) -> None:
    text = view.hero_figures([m])["hero_text"]
    assert text[0] == "1 command recorded"
    assert text[1] == "1 file captured"
    two = view.hero_figures([m, dataclasses.replace(m, event_id=m.event_id + "-b")])["hero_text"]
    assert two[0] == "2 commands recorded" and two[1] == "2 files captured"


def test_hero_of_an_empty_list_is_zeros_with_plural_wording() -> None:
    hero = view.to_grave_list([])["hero"]
    assert hero == {
        "commands_recorded": 0,
        "files_captured": 0,
        "raised_verified": 0,
        "not_protected": 0,
        "hero_text": ["0 commands recorded", "0 files captured", "0 files restored and SHA-256 verified", "0 NOT PROTECTED"],
    }


# --- Property 81: short_command ------------------------------------------

_WORD = st.from_regex(r"[a-z][a-z0-9]{0,5}", fullmatch=True)
_SEPARATORS = st.sampled_from([" && ", " || ", "; ", " | ", ";", "&&"])


@st.composite
def _segmented_commands(draw: Any) -> tuple[str, list[list[str]], list[str]]:
    """A command of several segments, each a list of words and flags, plus matched pattern ids."""
    segments = draw(st.lists(st.lists(st.one_of(_WORD, _WORD.map(lambda w: "-" + w), _WORD.map(lambda w: "--" + w)), min_size=1, max_size=4), min_size=1, max_size=4))
    separators = [draw(_SEPARATORS) for _ in segments[1:]]
    command = " ".join(segments[0])
    for sep, seg in zip(separators, segments[1:]):
        command += sep + " ".join(seg)
    return command, segments, separators


def _words_of(segment: list[str]) -> set[str]:
    return {w.lstrip("-") for w in segment if w.lstrip("-")}


# Feature: crypt-dashboard, Property 81: short_command is the first segment that holds every word of a matched pattern
# Validates: Requirements 25.9, 25.10
@PBT
@given(case=_segmented_commands(), data=st.data())
def test_short_command_is_the_first_segment_with_every_pattern_word(case: tuple, data: st.DataObject) -> None:
    command, segments, _ = case
    picked = data.draw(st.sampled_from(segments))
    words = sorted(_words_of(picked))
    assume(words)
    pattern_id = "_".join(words)
    expected_segment = next(seg for seg in segments if set(words) <= _words_of(seg))
    expected = " ".join(expected_segment)
    # A matched segment is returned whole, even above the fallback limit.
    assert view.short_command(command, [pattern_id]) == expected


# Feature: crypt-dashboard, Property 81: short_command is the first segment that holds every word of a matched pattern
# Validates: Requirements 25.10
@pytest.mark.parametrize(
    ("command", "patterns", "expected"),
    [
        ('git reset --hard && git status --short && echo "clean"', ["git_reset_hard"], "git reset --hard"),
        ("git status && git reset --hard", ["git_reset_hard"], "git reset --hard"),
        ("cd /tmp || git clean -fdx", ["git_clean"], "git clean -fdx"),
        ("ls; rm -rf build | cat", ["rm_rf"], "rm -rf build"),
        # a separator inside quotes does not split
        ('echo "a && b" && git reset --hard', ["git_reset_hard"], "git reset --hard"),
        ("echo 'x; git reset --hard' ; ls", ["git_reset_hard"], "echo 'x; git reset --hard'"),
        # no segment holds every word: the first segment, unchanged when short
        ("git status && git log", ["git_reset_hard"], "git status"),
        # the first of two matching segments wins
        ("git reset --hard && git reset --hard HEAD~1", ["git_reset_hard"], "git reset --hard"),
        # any of several matched ids may match
        ("echo hi && rm -rf x", ["git_clean", "rm_rf"], "rm -rf x"),
    ],
)
def test_short_command_examples(command: str, patterns: list[str], expected: str) -> None:
    assert view.short_command(command, patterns) == expected


# Feature: crypt-dashboard, Property 81: short_command is the first segment that holds every word of a matched pattern
# Validates: Requirements 25.10
def test_short_command_cuts_the_fallback_to_forty_characters_and_three_dots() -> None:
    long_first = "x" * 55 + " && git status"
    cut = view.short_command(long_first, ["git_reset_hard"])
    assert cut == "x" * 40 + "..." and len(cut) == 43
    exactly = "y" * 40
    assert view.short_command(exactly, []) == exactly  # not cut, no dots
    assert view.short_command("z" * 41, None) == "z" * 40 + "..."


# Feature: crypt-dashboard, Property 81: short_command is the first segment that holds every word of a matched pattern
# Validates: Requirements 25.10
@PBT
@given(
    command=st.text(alphabet=st.characters(blacklist_characters="'\"\\", blacklist_categories=("Cs",)), max_size=120),
    patterns=st.lists(st.sampled_from(["git_reset_hard", "rm_rf", "git_clean", "x"]), max_size=2),
)
def test_short_command_fallback_is_total_bounded_and_never_empty(command: str, patterns: list[str]) -> None:
    result = view.short_command(command, patterns)
    pieces = [p.strip() for p in re.split(r"&&|\|\||;|\|", command)]
    first = next((p for p in pieces if p), command.strip())
    if not command.strip():
        assert result == ""
        return
    assert result != ""
    matched = any(result == p for p in pieces if p)
    if not matched:  # the fallback
        assert result == (first[:40] + "..." if len(first) > 40 else first)
    assert len(result) <= 43 or matched


# Feature: crypt-dashboard, Property 81: short_command is the first segment that holds every word of a matched pattern
# Validates: Requirements 25.10
@PBT
@given(value=st.one_of(st.none(), st.integers(), st.binary(max_size=8), st.lists(st.text(max_size=4), max_size=3), st.text(max_size=80)))
def test_short_command_never_raises_on_odd_input(value: Any) -> None:
    for patterns in (None, [], ["git_reset_hard"], [None, 3, ""], "git_reset_hard"):
        result = view.short_command(value, patterns)
        assert isinstance(result, str)


# Feature: crypt-dashboard, Property 81: short_command is the first segment that holds every word of a matched pattern
# Validates: Requirements 25.10
@PBT
@given(m=ch.manifest_objects())
def test_short_command_is_in_summary_and_detail_and_the_full_command_is_unchanged(m: Manifest) -> None:
    summary = view.to_grave_summary(m).to_dict()
    detail = view.to_grave_detail(m)
    exported = view.to_grave_detail(m, None, blob_present={})
    expected = view.short_command(m.command, m.pattern_ids)
    assert summary["short_command"] == detail["short_command"] == exported["short_command"] == expected
    assert summary["command"] == detail["command"] == exported["command"] == m.command
    assert view.to_grave_list([m])["graves"][0]["short_command"] == expected
    if m.command.strip():
        assert expected != ""


# --- Property 82: outcome glyphs -----------------------------------------

_GLYPH_ENTRY_STATES = [
    (outcome.value, reason.value if reason else None)
    for outcome in Outcome
    for reason in [None, *OutcomeReason]
]


def _preview_entry(outcome: str, reason: str | None) -> dict:
    return {"path": "p.txt", **view.recoverability_view(outcome, reason)}


# Feature: crypt-dashboard, Property 82: Every captured file has one glyph from a closed set, distinct in shape
# Validates: Requirements 25.11, 25.12
def test_glyph_set_is_closed_and_every_key_has_its_own_text() -> None:
    assert len(set(view.GLYPH_KEYS)) == len(view.GLYPH_KEYS) == 7
    assert set(view.GLYPH_TEXTS) == set(view.GLYPH_KEYS)
    assert len(set(view.GLYPH_TEXTS.values())) == len(view.GLYPH_KEYS)
    assert all(isinstance(t, str) and t for t in view.GLYPH_TEXTS.values())


# Feature: crypt-dashboard, Property 82: Every captured file has one glyph from a closed set, distinct in shape
# Validates: Requirements 25.11, 25.12
@pytest.mark.parametrize(("outcome", "reason"), _GLYPH_ENTRY_STATES)
@pytest.mark.parametrize("verified", [True, False, None])
def test_glyph_is_total_over_every_outcome_reason_and_verified_state(outcome: str, reason: str | None, verified: Any) -> None:
    preview = _preview_entry(outcome, reason)
    restored = {"path": "p.txt", "outcome": outcome, "outcome_reason": reason, "verified": verified}
    for rec, entries in ((None, []), (preview, []), (None, [restored]), (preview, [restored])):
        got = view.outcome_glyph(rec, entries)
        assert set(got) == {"glyph", "glyph_text"}
        assert got["glyph"] in view.GLYPH_KEYS
        assert isinstance(got["glyph_text"], str) and got["glyph_text"]
    # Preview only: the glyph text is the recoverability label itself.
    assert view.outcome_glyph(preview, [])["glyph_text"] == preview["label"]


def test_glyph_precedence_is_documented_and_applied() -> None:
    can = _preview_entry("restored_verified", None)
    refused = _preview_entry("refused_exists", "target_exists")
    missing = _preview_entry("failed", "blob_missing")
    verified = {"outcome": "restored_verified", "outcome_reason": None, "verified": True}
    mismatch = {"outcome": "restored_hash_mismatch", "outcome_reason": "hash_mismatch", "verified": False}
    failed = {"outcome": "failed", "outcome_reason": "write_failed", "verified": None}
    assert view.outcome_glyph(can, [])["glyph"] == "can_raise"
    assert view.outcome_glyph(refused, [])["glyph"] == "refused_exists"
    assert view.outcome_glyph(missing, [])["glyph"] == "not_captured"
    assert view.outcome_glyph(None, [])["glyph"] == "unknown"
    # A verified restore wins over a later refusal in the preview and over older failures.
    assert view.outcome_glyph(refused, [verified])["glyph"] == "restored_verified"
    assert view.outcome_glyph(refused, [failed, verified])["glyph"] == "restored_verified"
    # The newest entry decides between not verified and failed, before the preview.
    assert view.outcome_glyph(can, [mismatch])["glyph"] == "restored_not_verified"
    assert view.outcome_glyph(can, [failed])["glyph"] == "failed"
    assert view.outcome_glyph(can, [failed])["glyph_text"] == view.GLYPH_TEXTS["failed"]
    assert view.outcome_glyph(None, [{"outcome": "refused_exists", "verified": None}])["glyph"] == "refused_exists"


# Feature: crypt-dashboard, Property 82: Every captured file has one glyph from a closed set, distinct in shape
# Validates: Requirements 25.11, 25.12
@PBT
@given(m=ch.manifest_objects(), data=st.data())
def test_every_captured_file_of_a_detail_has_a_glyph_and_a_verified_restore_wins(m: Manifest, data: st.DataObject) -> None:
    preview = data.draw(st.none() | preview_results(m))
    detail = view.to_grave_detail(m, preview)
    exported = view.to_grave_detail(m, None, blob_present={})
    verified_paths = {
        e.path for r in m.restore_records for e in r.entries if e.verified is True
    }
    for out in (detail, exported):
        assert [f["path"] for f in out["captured_files"]] == [c.path for c in m.captured_files]
        for f in out["captured_files"]:
            assert f["glyph"] in view.GLYPH_KEYS
            assert isinstance(f["glyph_text"], str) and f["glyph_text"]
            if f["path"] in verified_paths:
                assert f["glyph"] == "restored_verified"
                assert f["glyph_text"] == view.GLYPH_TEXTS["restored_verified"]
            elif out is exported and not any(e.path == f["path"] for r in m.restore_records for e in r.entries):
                assert f["glyph"] == "unknown"
    assert not any(d in f["glyph_text"] for f in detail["captured_files"] for d in "\u2013\u2014")


# Feature: crypt-dashboard, Property 83: Redaction and export keep the new fields
# Validates: Requirements 25.3, 25.4, 25.10
@PBT
@given(m=ch.manifest_objects())
def test_redaction_keeps_short_command_glyphs_and_changes_no_hero_count(m: Manifest) -> None:
    from reliquary.crypt import redact

    detail = view.to_grave_detail(m, None, blob_present={})
    redacted = redact.apply(detail, m.workspace)
    assert redacted["short_command"] == detail["short_command"]
    assert redacted["command"] == m.command
    assert [(f["glyph"], f["glyph_text"]) for f in redacted["captured_files"]] == [
        (f["glyph"], f["glyph_text"]) for f in detail["captured_files"]
    ]
    hero = view.hero_figures([m])
    assert all(isinstance(hero[k], int) for k in ("commands_recorded", "files_captured", "raised_verified", "not_protected"))


# ---------------------------------------------------------------------------
# Task 14: Raise dialog and detail fixes from a live Raise (Properties 93 and up)
# ---------------------------------------------------------------------------

_NOT_GIT_RESET = "Not a git reset case"


def _expected_preview_label(compared: bool | None, outcome: str, reason: str | None) -> str:
    """The rule of Requirement 26.6, written independently of view.py."""
    if compared is None and outcome == "restored_verified" and reason is None:
        return _NOT_GIT_RESET
    return HEAD_LABELS[compared]


@PBT
@given(
    outcome=st.sampled_from([o.value for o in Outcome]),
    reason=st.one_of(st.none(), st.sampled_from([r.value for r in OutcomeReason])),
    new=flag_or_absent,
    old=flag_or_absent,
    shape=st.sampled_from(["dict", "object"]),
)
def test_preview_comparison_label_is_not_a_git_reset_case_only_when_the_target_does_not_exist(
    outcome: str, reason: str | None, new: Any, old: Any, shape: str
) -> None:
    # Feature: crypt-dashboard, Property 93: A preview entry with no file at the target is labelled "Not a git reset case"
    # **Validates: Requirements 26.6**
    entry = _compare_entry("synthetic/a.txt", new, old, shape=shape)
    if shape == "dict":
        entry["outcome"], entry["outcome_reason"] = outcome, reason
    else:
        entry.outcome, entry.outcome_reason = outcome, reason
    compared = _expected_comparison(new, old)

    shown = view.to_raise_preview({"event_id": "synthetic-event", "entries": [entry]}, captured_count=1)["entries"][0]
    assert shown["head_label"] == _expected_preview_label(compared, outcome, reason)
    # The data is untouched: the comparison value is the one the Restore_Engine reported.
    assert shown["current_file_matches_head"] is compared
    assert (shown["outcome"], shown["outcome_reason"]) == (outcome, reason)
    # The new wording is never used for an entry that has a comparison or a refusal reason.
    if shown["head_label"] == _NOT_GIT_RESET:
        assert compared is None and outcome == "restored_verified" and reason is None


def test_not_a_git_reset_case_is_a_fixed_dash_free_text_and_head_label_is_unchanged() -> None:
    # Feature: crypt-dashboard, Property 93: A preview entry with no file at the target is labelled "Not a git reset case"
    # **Validates: Requirements 26.6**
    assert view.HEAD_LABEL_NOT_GIT_RESET == _NOT_GIT_RESET
    assert not any(d in view.HEAD_LABEL_NOT_GIT_RESET for d in DASHES)
    # head_label itself, used for restore records and exports, keeps its three texts.
    assert [view.head_label(v) for v in (True, False, None)] == [HEAD_LABELS[True], HEAD_LABELS[False], HEAD_LABELS[None]]
    # An existing file whose comparison is null still reads "Not compared with the last commit".
    existing = {"path": "a", "outcome": "refused_exists", "outcome_reason": "target_exists"}
    absent = {"path": "b", "outcome": "restored_verified", "outcome_reason": None}
    labels = [e["head_label"] for e in view.to_raise_preview({"entries": [existing, absent]}, captured_count=2)["entries"]]
    assert labels == [HEAD_LABELS[None], _NOT_GIT_RESET]
    # Not captured and a missing blob are not "no file at the target" either.
    others = [
        {"path": "c", "outcome": "failed", "outcome_reason": "blob_missing"},
        {"path": "d", "outcome": "failed", "outcome_reason": "not_captured"},
    ]
    assert [e["head_label"] for e in view.to_raise_preview({"entries": others}, captured_count=2)["entries"]] == [HEAD_LABELS[None]] * 2


# ---------------------------------------------------------------------------
# Task 15: first-time visitor guide (Properties 100 to 107)
#
# The helpers below build Grave detail dicts through the real
# `to_grave_detail`, from synthetic Manifests whose restore records are drawn
# here. Nothing touches the Store or the file system.
# ---------------------------------------------------------------------------

import datetime as _dt  # noqa: E402
import json  # noqa: E402

from reliquary.manifest import RestoreEntry, RestoreRecord  # noqa: E402

# Canonical times: equal instants have equal text, so "ties by later position" is unambiguous.
STORY_TIMES = (
    "2026-01-01T00:00:00Z",
    "2026-01-01T00:00:01Z",
    "2026-01-01T00:00:02Z",
    "2026-01-01T00:00:03Z",
    "not a time",  # unparsable, sorts as the oldest
)
STORY_PATTERNS = ("git_reset_hard", "git_clean", "rm", "mv_overwrite", "find_delete")


def _oracle_instant(text: Any) -> float:
    """The instant of a recorded time. Written here, not taken from view.py."""
    if not isinstance(text, str):
        return float("-inf")
    try:
        parsed = _dt.datetime.fromisoformat(text)
    except ValueError:
        return float("-inf")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_dt.timezone.utc)
    return parsed.timestamp()


def _is_candidate(record: Any) -> bool:
    entries = record.get("entries") if isinstance(record, dict) else None
    return bool(entries) and all(e["outcome"] == "restored_verified" and e["verified"] is True for e in entries)


def oracle_story_record(detail: dict) -> dict | None:
    """Brute force: the candidate record with the greatest (instant, list position)."""
    best = None
    for pos, rec in enumerate(detail.get("restore_records") or []):
        if _is_candidate(rec):
            key = (_oracle_instant(rec["created_at"]), pos)
            if best is None or key > best[0]:
                best = (key, rec)
    return best[1] if best else None


def oracle_select_story(details: list[dict]) -> dict | None:
    """Brute force selection of Requirement 27.16 to 27.18, one pass over every pair."""
    considered = [d for d in details if d["status"]["value"] == "PROTECTED" and oracle_story_record(d) is not None]
    if not considered:
        return None
    resets = [d for d in considered if "git_reset_hard" in d["pattern_ids"]]
    pool = resets or considered

    def newer(a: dict, b: dict) -> bool:
        ka = (_oracle_instant(a["created_at"]), a["event_id"])
        kb = (_oracle_instant(b["created_at"]), b["event_id"])
        return ka > kb

    return next(d for d in pool if not any(newer(o, d) for o in pool))


@st.composite
def _story_entries(draw: Any, paths: list[str], kind: str) -> list[RestoreEntry]:
    if kind == "empty" or not paths:
        return []
    chosen = draw(st.lists(st.sampled_from(paths), min_size=1, max_size=len(paths), unique=True))
    bad_index = draw(st.integers(0, len(chosen) - 1)) if kind == "bad" else -1
    entries: list[RestoreEntry] = []
    for index, path in enumerate(chosen):
        used = draw(st.sampled_from([True, False, None]))
        matches = draw(st.sampled_from([True, False, None]))
        if index != bad_index:
            outcome, reason, verified = Outcome.RESTORED_VERIFIED, None, True
        else:
            outcome = draw(st.sampled_from(list(Outcome)))
            verified = draw(st.sampled_from([True, False, None]))
            if outcome is Outcome.RESTORED_VERIFIED:
                verified = draw(st.sampled_from([False, None]))
            reason = None if outcome is Outcome.RESTORED_VERIFIED else draw(st.sampled_from(list(OutcomeReason)))
        entries.append(
            RestoreEntry(
                path=path,
                outcome=outcome,
                outcome_reason=reason,
                verified=verified,
                current_file_matches_head=matches,
                replace_committed_used=used,
            )
        )
    return entries


@st.composite
def _story_records(draw: Any, paths: list[str]) -> RestoreRecord:
    kind = draw(st.sampled_from(["good", "good", "good", "empty", "bad"]))
    entries = draw(_story_entries(paths, kind))
    return RestoreRecord(
        restore_id=draw(st.text(alphabet="abcdef0123456789", min_size=3, max_size=8)),
        created_at=draw(st.sampled_from(STORY_TIMES)),
        overwrite=draw(st.booleans()),
        requested_paths=None,
        summary={o.value: sum(1 for e in entries if e.outcome is o) for o in Outcome},
        entries=entries,
        replace_committed=draw(st.booleans()),
    )


@st.composite
def story_details(draw: Any, statuses: tuple[Status, ...] = tuple(Status), min_records: int = 0) -> dict:
    """One synthetic Grave detail, built by the real `to_grave_detail`, with story-shaped records."""
    m = draw(ch.manifest_objects(statuses=statuses, with_restore_records=False))
    paths = [c.path for c in m.captured_files]
    records = [draw(_story_records(paths)) for _ in range(draw(st.integers(min_records, 3)))]
    patterns = draw(st.lists(st.sampled_from(STORY_PATTERNS), max_size=3, unique=True))
    m = dataclasses.replace(
        m,
        created_at=draw(st.sampled_from(STORY_TIMES)),
        pattern_ids=patterns,
        restore_records=records,
    )
    return view.to_grave_detail(m, None, blob_present={})


@st.composite
def story_detail_lists(draw: Any, max_size: int = 5) -> list[dict]:
    """Details with unique Event_Ids, repeated times and mostly PROTECTED Graves."""
    n = draw(st.integers(0, max_size))
    ids = draw(st.lists(st.text(alphabet="abc012", min_size=1, max_size=3), min_size=n, max_size=n, unique=True))
    out = []
    for event_id in ids:
        statuses = draw(st.sampled_from([(Status.PROTECTED,)] * 3 + [tuple(Status)]))
        out.append({**draw(story_details(statuses=statuses)), "event_id": event_id})
    return out


@st.composite
def qualifying_detail_lists(draw: Any, max_size: int = 4) -> list[dict]:
    """Non-empty lists where the first detail is PROTECTED with at least one candidate record."""
    first = draw(story_details(statuses=(Status.PROTECTED,)))
    paths = [c["path"] for c in first["captured_files"]]
    rec = draw(_story_records(paths))
    good = view._restore_record_view(
        dataclasses.replace(rec, entries=[RestoreEntry(p, Outcome.RESTORED_VERIFIED, None, True) for p in paths])
    )
    first = {**first, "restore_records": [*first["restore_records"], good], "event_id": "zz0"}
    rest = draw(story_detail_lists(max_size=max_size - 1))
    rest = [{**d, "event_id": "a" + d["event_id"]} for d in rest]
    return draw(st.permutations([first, *rest]))


# Feature: crypt-dashboard, Property 100: Story selection is deterministic and correct
# Validates: Requirements 27.16, 27.17, 27.18, 27.19
@PBT
@given(details=story_detail_lists(), data=st.data())
def test_story_selection_matches_a_brute_force_oracle_for_any_order(details: list[dict], data: st.DataObject) -> None:
    expected = oracle_select_story(details)
    chosen = view.select_story(details)
    if expected is None:
        assert chosen is None
        assert view.build_story(details) is None
    else:
        assert chosen is not None and chosen["event_id"] == expected["event_id"]
        assert view.story_record(chosen) == oracle_story_record(expected)
        assert view.build_story(details)["event_id"] == expected["event_id"]
    # Shuffling the input never changes the result, and neither does reversing it.
    shuffled = data.draw(st.permutations(details))
    again = view.select_story(shuffled)
    assert (again["event_id"] if again else None) == (expected["event_id"] if expected else None)
    assert view.build_story(shuffled) == view.build_story(details)
    assert view.build_story(list(reversed(details))) == view.build_story(details)


# Feature: crypt-dashboard, Property 100: Story selection is deterministic and correct
@PBT
@given(detail=story_details(), time_pool=st.lists(st.sampled_from(STORY_TIMES), min_size=0, max_size=4))
def test_story_record_is_the_newest_candidate_and_ties_go_to_the_later_position(detail: dict, time_pool: list[str]) -> None:
    records = [{**r, "created_at": time_pool[i % len(time_pool)]} if time_pool else r for i, r in enumerate(detail["restore_records"])]
    detail = {**detail, "restore_records": records}
    expected = oracle_story_record(detail)
    chosen = view.story_record(detail)
    assert chosen == expected
    if expected is not None:
        assert chosen is expected or any(chosen is r for r in records)
        assert _is_candidate(chosen)


# Feature: crypt-dashboard, Property 100: Story selection is deterministic and correct
def test_story_selection_prefers_git_reset_hard_then_newest_then_greater_event_id() -> None:
    def make(event_id: str, created_at: str, patterns: list[str], status: str = "PROTECTED", records: Any = "ok") -> dict:
        if records == "ok":
            records = [
                {
                    "created_at": "2026-01-01T00:00:00Z",
                    "entries": [{"path": "a", "outcome": "restored_verified", "verified": True}],
                }
            ]
        return {
            "event_id": event_id,
            "created_at": created_at,
            "pattern_ids": patterns,
            "status": {"value": status},
            "restore_records": records,
        }

    older_reset = make("b", "2026-01-01T00:00:01Z", ["git_reset_hard"])
    newer_rm = make("c", "2026-01-01T00:00:05Z", ["rm"])
    assert view.select_story([newer_rm, older_reset]) is older_reset
    assert view.select_story([newer_rm]) is newer_rm
    # Same instant: the greater Event_Id wins in either input order.
    low, high = make("m1", "2026-01-01T00:00:03Z", ["rm"]), make("m2", "2026-01-01T00:00:03Z", ["rm"])
    assert view.select_story([low, high]) is high and view.select_story([high, low]) is high
    # Not PROTECTED, no record, an empty record and an unverified entry are never considered.
    unverified = [{"created_at": "t", "entries": [{"path": "a", "outcome": "restored_verified", "verified": False}]}]
    refused = [{"created_at": "t", "entries": [{"path": "a", "outcome": "refused_exists", "verified": None}]}]
    nothing = [
        make("p", "2026-01-01T00:00:09Z", ["git_reset_hard"], status="PARTIAL"),
        make("q", "2026-01-01T00:00:09Z", ["git_reset_hard"], records=[]),
        make("r", "2026-01-01T00:00:09Z", ["git_reset_hard"], records=[{"created_at": "t", "entries": []}]),
        make("s", "2026-01-01T00:00:09Z", ["git_reset_hard"], records=unverified),
        make("t", "2026-01-01T00:00:09Z", ["git_reset_hard"], records=refused),
    ]
    assert view.select_story(nothing) is None and view.build_story(nothing) is None and view.build_story([]) is None
    # A malformed or missing restore_records is skipped and never raises.
    broken = [
        make("u", "2026-01-01T00:00:09Z", [], records=None),
        make("v", "2026-01-01T00:00:09Z", [], records="oops"),
        make("w", "2026-01-01T00:00:09Z", [], records=[None, 3, {"entries": "x"}, {"entries": [None]}]),
        {"event_id": "x"},
        "not a detail",
    ]
    assert view.select_story(broken) is None and view.build_story(broken) is None
    assert view.select_story([*broken, low]) is low
    # An unparsable time sorts oldest.
    old = make("o", "garbage", ["rm"])
    assert view.select_story([old, low]) is low


# Feature: crypt-dashboard, Property 100: Story selection is deterministic and correct
@PBT
@given(details=story_detail_lists())
def test_story_selection_never_mutates_its_input(details: list[dict]) -> None:
    before = json.dumps(details, sort_keys=True)
    view.select_story(details)
    view.build_story(details)
    assert json.dumps(details, sort_keys=True) == before


# Fields of a Story that hold a recorded value rather than wording written by view.py.
_STORY_RECORDED_KEYS = frozenset({"path", "digest", "digest_short", "code", "event_id", "restore_id", "created_at"})
# Closed-set identifiers (a Glossary key such as "sha256"), not wording. Property 105 and 106 check them.
_STORY_IDENTIFIER_KEYS = frozenset({"term"})
# Fixed copy that carries digits of its own. Removed before the digit scan.
_STORY_FIXED_COPY = ("kiro-cli 3.8.0 (V3)", "SHA-256")


def _story_walk(obj: Any, texts: list[str], ints: list[int], recorded: list[str]) -> None:
    """Split a Story into wording, plain integers and recorded strings."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in _STORY_RECORDED_KEYS:
                if isinstance(value, str):
                    recorded.append(value)
                continue
            if key in _STORY_IDENTIFIER_KEYS:
                continue
            _story_walk(value, texts, ints, recorded)
    elif isinstance(obj, list):
        for value in obj:
            _story_walk(value, texts, ints, recorded)
    elif isinstance(obj, str):
        texts.append(obj)
    elif isinstance(obj, int) and not isinstance(obj, bool):
        ints.append(obj)


def _allowed_story_numbers(detail: dict, record: dict, total_graves: int, status_counts: list[int]) -> set[int]:
    """Numbers the Story may hold, rendered from the detail by this test and not by view.py."""
    allowed = {
        detail["captured_count"],
        detail["candidate_count"],
        detail["skipped_count"],
        len(record["entries"]),
        total_graves,
        *status_counts,
        1,  # "Showing 1 of N graves"
    }
    allowed.update(f["size"] for f in detail["captured_files"])
    return allowed


def _remove_recorded(text: str, recorded: list[str]) -> str:
    for value in sorted({r for r in recorded if len(r) >= 4}, key=len, reverse=True):
        text = text.replace(value, " ")
    for phrase in _STORY_FIXED_COPY:
        text = text.replace(phrase, " ")
    return text


def _status_counts(details: list[dict]) -> list[int]:
    return [sum(1 for d in details if d["status"]["value"] == s.value) for s in Status]


# Feature: crypt-dashboard, Property 101: Story values come only from the Story_Grave's data
# Validates: Requirements 27.3, 27.20, 27.51
@PBT
@given(details=qualifying_detail_lists())
def test_every_number_of_the_story_comes_from_the_story_grave(details: list[dict]) -> None:
    story = view.build_story(details)
    scope = view.scope_view(details, story)
    assert story is not None and scope is not None
    chosen = oracle_select_story(details)
    assert chosen is not None and story["event_id"] == chosen["event_id"]
    record = oracle_story_record(chosen)
    assert record is not None

    texts: list[str] = []
    ints: list[int] = []
    recorded: list[str] = []
    _story_walk(story, texts, ints, recorded)
    _story_walk(scope, texts, ints, recorded)
    allowed = _allowed_story_numbers(chosen, record, len(details), _status_counts(details))
    allowed.add(len(story["steps"]))  # "A N step walk", a count of the Story's own items
    allowed_text = {str(n) for n in allowed}

    for text in texts:
        left = _remove_recorded(text, recorded)
        for digits in re.findall(r"\d+", left):
            assert digits in allowed_text, (digits, text)
    assert set(ints) <= allowed, set(ints) - allowed

    # The exact values, from the detail.
    assert story["file_count"] == chosen["captured_count"]
    parts = {p["label"]: p["value"] for p in story["manifest"]["parts"]}
    assert (parts["Found"], parts["Captured"], parts["Skipped"]) == (
        chosen["candidate_count"],
        chosen["captured_count"],
        chosen["skipped_count"],
    )
    assert story["result"]["restored"] == story["result"]["total"] == len(record["entries"])
    assert [(f["path"], f["size"], f["digest"]) for f in story["manifest"]["files"]] == [
        (c["path"], c["size"], c["digest"]) for c in chosen["captured_files"]
    ]
    # Step 1 and 2 name the Captured_File count.
    paragraphs = [view.plain(p) for step in story["steps"][:2] for p in step["paragraphs"]]
    n = chosen["captured_count"]
    assert any(f"with {n} uncommitted " in t for t in paragraphs)
    assert any(f"saved a copy of {n} " in t for t in paragraphs)


# Feature: crypt-dashboard, Property 101: Story values come only from the Story_Grave's data
@PBT
@given(details=qualifying_detail_lists())
def test_every_path_digest_and_id_of_the_story_is_in_the_story_grave_and_no_other_grave_leaks(details: list[dict]) -> None:
    story = view.build_story(details)
    assert story is not None
    chosen = oracle_select_story(details)
    assert chosen is not None
    record = oracle_story_record(chosen)
    assert record is not None

    own_paths = {c["path"] for c in chosen["captured_files"]} | {e["path"] for e in record["entries"]}
    own_digests = {c["digest"] for c in chosen["captured_files"]}
    own_short = {d[:12] + "..." for d in own_digests}
    own_ids = {chosen["event_id"], record["restore_id"], record["created_at"], chosen["command"]}
    recorded: list[str] = []
    _story_walk(story, [], [], recorded)
    assert set(recorded) <= own_paths | own_digests | own_short | own_ids

    dump = json.dumps(story)
    for other in details:
        if other is chosen:
            continue
        for c in other["captured_files"]:
            if c["digest"] not in own_digests:
                assert c["digest"] not in dump
        for r in other["restore_records"]:
            if r["restore_id"] != record["restore_id"] and len(r["restore_id"]) >= 3:
                assert f'"restore_id": "{r["restore_id"]}"' not in dump


# Feature: crypt-dashboard, Property 101: Story values come only from the Story_Grave's data
@PBT
@given(
    details=qualifying_detail_lists(),
    found=st.integers(0, 999),
    skipped=st.integers(0, 999),
    captured=st.integers(1, 999),
)
def test_changing_the_counts_of_the_story_grave_changes_the_numbers_of_the_story(
    details: list[dict], found: int, skipped: int, captured: int
) -> None:
    base = view.build_story(details)
    assert base is not None
    changed = [
        {**d, "candidate_count": found, "skipped_count": skipped, "captured_count": captured}
        if d["event_id"] == base["event_id"]
        else d
        for d in details
    ]
    story = view.build_story(changed)
    assert story is not None and story["event_id"] == base["event_id"]
    parts = {p["label"]: p["value"] for p in story["manifest"]["parts"]}
    assert (parts["Found"], parts["Captured"], parts["Skipped"], story["file_count"]) == (found, captured, skipped, captured)
    paragraphs = [view.plain(p) for step in story["steps"][:2] for p in step["paragraphs"]]
    assert any(f"with {captured} uncommitted " in t for t in paragraphs)
    assert any(f"saved a copy of {captured} " in t for t in paragraphs)
    # Everything that is not a count is unchanged: files, records and entries come from the data.
    assert story["replay"]["entries"] == base["replay"]["entries"]
    assert story["manifest"]["files"] == base["manifest"]["files"]
    assert story["restore"] == base["restore"]
    # Changing other Graves changes nothing in the Story.
    others_changed = [
        d if d["event_id"] == base["event_id"] else {**d, "candidate_count": 777, "captured_count": 778, "skipped_count": 779}
        for d in details
    ]
    assert view.build_story(others_changed) == base


def _step_text(step: dict) -> str:
    """Heading and paragraphs of one step as plain text, lines joined by a newline."""
    return "\n".join([view.plain(step["heading"]), *(view.plain(p) for p in step["paragraphs"])])


def _expected_variant(overwrite: bool, replace_committed: bool) -> str:
    """Requirements 27.30 and 28.11, written independently of view.py."""
    if overwrite:
        return "overwrite"
    return "swapped" if replace_committed else "written_back"


# Feature: crypt-dashboard, Property 102: Story steps are complete and honest
# Validates: Requirements 27.22, 27.27, 27.28, 27.29, 27.30, 27.35
@PBT
@given(details=qualifying_detail_lists())
def test_the_story_has_six_honest_steps_in_order(details: list[dict]) -> None:
    story = view.build_story(details)
    assert story is not None
    chosen = oracle_select_story(details)
    assert chosen is not None
    record = oracle_story_record(chosen)
    assert record is not None
    steps = story["steps"]

    # Exactly six steps, in the order of STORY_STEP_KEYS, each with a heading.
    assert len(steps) == 6 and [s["key"] for s in steps] == list(view.STORY_STEP_KEYS)
    assert all(view.plain(s["heading"]).strip() for s in steps)
    assert all(s["paragraphs"] and all(view.plain(p).strip() for p in s["paragraphs"]) for s in steps)

    # Step 1: asked, not chose.
    one = _step_text(steps[0])
    # Requirement 28.22: the prompt is named once, and the repeat sentence is gone.
    assert "the prompt asked the agent to run this command" in one
    assert "The trial prompt asked for this command." not in one
    assert not any(bad in one for bad in ("deleted", "decided", "chose to"))
    assert steps[0]["code"] == chosen["command"]
    whole = "\n".join(_step_text(s) for s in steps)
    assert not any(bad in whole for bad in ("decided", "chose to", "on its own"))

    # Only step 2 carries the highlight.
    assert [bool(s.get("highlight")) for s in steps] == [False, True, False, False, False, False]
    assert "highlight" not in {k for i, s in enumerate(steps) if i != 1 for k in s}

    # Step 3: the Manifest card with labels and one row per captured file.
    manifest = story["manifest"]
    assert steps[2]["block"] == "manifest"
    assert [p["label"] for p in manifest["parts"]] == ["Status", "Found", "Captured", "Skipped"]
    assert manifest["parts"][0]["value"] == chosen["status"]["label"] == "PROTECTED"
    assert all(p["note"] for p in manifest["parts"])
    assert len(manifest["files"]) == len(chosen["captured_files"]) == chosen["captured_count"]
    for row, captured in zip(manifest["files"], chosen["captured_files"]):
        assert row["path"] == captured["path"] and row["size"] == captured["size"]
        assert row["digest"] == captured["digest"] and row["digest_short"].startswith(captured["digest"][:12])
        assert row["size_text"] == ("1 byte" if captured["size"] == 1 else f"{captured['size']} bytes")

    # Step 4: the variant comes only from replace_committed and overwrite, and both values are shown.
    restore = story["restore"]
    variant = _expected_variant(record["overwrite"], record["replace_committed"])
    assert steps[3]["block"] == "restore" and restore["variant"] == variant
    assert restore["overwrite"] is record["overwrite"] and restore["replace_committed"] is record["replace_committed"]
    facts = {f["label"]: f["value"] for f in restore["facts"]}
    assert facts == {
        "overwrite": "true" if record["overwrite"] else "false",
        "replace_committed": "true" if record["replace_committed"] else "false",
    }
    explanation = view.plain(restore["explanation"])
    if variant == "swapped":
        assert explanation == (
            "The agent asked to restore without overwriting your work. "
            "Where a file on disk was identical to the last commit, so git could already rebuild it, "
            "the saved copy was put back in its place, and the replaced bytes were kept in the store first."
        )
    elif variant == "written_back":
        assert "written back" in explanation and "no existing file was replaced" in explanation
    else:
        assert "overwrite option" in explanation and "saved to the store first" in explanation
    assert "never told about Reliquary" in _step_text(steps[3])
    assert "neutral words" in _step_text(steps[3])

    # Step 6: the four honesty statements, and no link.
    six = _step_text(steps[5])
    assert "SHA-256 verifies file bytes only" in six
    assert "Tested on kiro-cli 3.8.0 (V3) on Linux only" in six
    assert "eval/RESULTS.md in the repo lists every trial, including failures." in six
    assert story["result"]["pointer"] == "eval/RESULTS.md in the repo lists every trial, including failures."
    assert steps[5]["block"] == "result"
    assert story["result"]["text"].endswith("SHA-256 verified (from the record)")
    assert view.plain(story["result"]["runs"]) == story["result"]["text"]
    assert story["result"]["sha_scope"] == "SHA-256 verifies file bytes only"
    assert story["result"]["tested_on"] == "Tested on kiro-cli 3.8.0 (V3) on Linux only"
    assert not re.search(r"https?:|href|\]\(", json.dumps(story))


# Feature: crypt-dashboard, Property 102: Story steps are complete and honest
@pytest.mark.parametrize(
    ("overwrite", "replace_committed", "variant"),
    [(False, True, "swapped"), (True, True, "overwrite"), (False, False, "written_back"), (True, False, "overwrite")],
)
def test_each_restore_variant_has_its_own_explanation(overwrite: bool, replace_committed: bool, variant: str) -> None:
    detail = {
        "event_id": "e1",
        "created_at": "2026-01-01T00:00:00Z",
        "command": "git reset --hard",
        "pattern_ids": ["git_reset_hard"],
        "status": {"value": "PROTECTED", "label": "PROTECTED"},
        "candidate_count": 1,
        "captured_count": 1,
        "skipped_count": 0,
        "captured_files": [{"path": "a.txt", "size": 1, "digest": "ab" * 32}],
        "restore_records": [
            {
                "restore_id": "r1",
                "created_at": "2026-01-01T00:00:01Z",
                "overwrite": overwrite,
                "replace_committed": replace_committed,
                "entries": [{"path": "a.txt", "outcome": "restored_verified", "verified": True}],
            }
        ],
    }
    story = view.build_story([detail])
    assert story is not None and story["restore"]["variant"] == variant
    texts = {
        "swapped": "the saved copy was put back in its place, and the replaced bytes were kept in the store first",
        "written_back": "The saved copies were written back, and no existing file was replaced.",
        "overwrite": "The recorded restore used the overwrite option.",
    }
    assert texts[variant] in view.plain(story["restore"]["explanation"])
    other = [t for k, t in texts.items() if k != variant]
    assert not any(t in view.plain(story["restore"]["explanation"]) for t in other)
    # One captured file of 1 byte is written in the singular.
    assert story["manifest"]["files"][0]["size_text"] == "1 byte"
    assert "with 1 uncommitted file " in view.plain(story["steps"][0]["paragraphs"][0])
    assert "saved a copy of 1 file." in view.plain(story["steps"][1]["paragraphs"][0])


# Feature: crypt-dashboard, Property 103: Replay and result mirror the Story_Record
# Validates: Requirements 27.32, 27.35
@PBT
@given(details=qualifying_detail_lists())
def test_replay_and_result_mirror_the_story_record(details: list[dict]) -> None:
    story = view.build_story(details)
    assert story is not None
    chosen = oracle_select_story(details)
    assert chosen is not None
    record = oracle_story_record(chosen)
    assert record is not None
    entries = record["entries"]
    replay = story["replay"]

    # The same entries, in the recorded order, none added and none dropped.
    assert [(e["path"], e["outcome"], e["verified"]) for e in replay["entries"]] == [
        (e["path"], e["outcome"], e["verified"]) for e in entries
    ]
    # Every row carries the one badge text, and no other badge text exists.
    assert [e["badge"]["text"] for e in replay["entries"]] == ["SHA-256 verified"] * len(entries)
    assert {e["badge"]["text"] for e in replay["entries"]} == {"SHA-256 verified"}
    assert all(e["outcome_text"] for e in replay["entries"])
    assert replay["button"] == "Replay the recorded Raise"
    assert replay["notice"] == "This replays the real recorded result. Nothing is restored in your browser."

    # The result counts the entries of the record.
    n = len(entries)
    noun = "file" if n == 1 else "files"
    result = story["result"]
    assert result["restored"] == result["total"] == n
    assert result["text"] == f"{n} of {n} {noun} restored, SHA-256 verified (from the record)"
    assert replay["done_text"] == result["text"]
    assert view.plain(result["runs"]) == result["text"]

    # covers_all_captured is true if and only if the record paths equal the captured paths.
    record_paths = {e["path"] for e in entries}
    captured_paths = {c["path"] for c in chosen["captured_files"]}
    assert result["covers_all_captured"] is (record_paths == captured_paths)
    if result["covers_all_captured"]:
        assert result["coverage_note"] is None
    else:
        assert str(n) in result["coverage_note"] and str(chosen["captured_count"]) in result["coverage_note"]


# Feature: crypt-dashboard, Property 103: Replay and result mirror the Story_Record
@pytest.mark.parametrize(("count", "text"), [(1, "1 of 1 file restored, SHA-256 verified (from the record)"), (2, "2 of 2 files restored, SHA-256 verified (from the record)")])
def test_result_text_uses_the_singular_for_one_file(count: int, text: str) -> None:
    paths = [f"f{i}.txt" for i in range(count)]
    detail = {
        "event_id": "e1",
        "created_at": "2026-01-01T00:00:00Z",
        "command": "git reset --hard",
        "pattern_ids": ["git_reset_hard"],
        "status": {"value": "PROTECTED", "label": "PROTECTED"},
        "candidate_count": count,
        "captured_count": count,
        "skipped_count": 0,
        "captured_files": [{"path": p, "size": 5, "digest": "cd" * 32} for p in paths],
        "restore_records": [
            {
                "restore_id": "r1",
                "created_at": "2026-01-01T00:00:01Z",
                "overwrite": False,
                "replace_committed": False,
                "entries": [{"path": p, "outcome": "restored_verified", "verified": True} for p in reversed(paths)],
            }
        ],
    }
    story = view.build_story([detail])
    assert story is not None and story["result"]["text"] == text
    assert story["result"]["covers_all_captured"] is True
    # The replay keeps the recorded order, not the captured order.
    assert [e["path"] for e in story["replay"]["entries"]] == list(reversed(paths))
    # A record that covers only part of the captured files says so and is not covering all.
    detail["captured_files"].append({"path": "extra.txt", "size": 1, "digest": "ef" * 32})
    detail["captured_count"] += 1
    partial = view.build_story([detail])
    assert partial is not None and partial["result"]["covers_all_captured"] is False
    assert partial["result"]["total"] == count


@st.composite
def _scope_cases(draw: Any) -> tuple[list[dict], int, dict[str, int]]:
    """N details from 1 to 5000 with a drawn Status distribution (and some unknown Statuses)."""
    total = draw(st.integers(1, 5000))
    cuts = sorted(draw(st.lists(st.integers(0, total), min_size=4, max_size=4)))
    sizes = [b - a for a, b in zip([0, *cuts], [*cuts, total])]
    names = [s.value for s in Status] + ["SOMETHING_ELSE"]
    details = [{"status": {"value": name}} for name, size in zip(names, sizes) for _ in range(size)]
    draw(st.randoms(use_true_random=False)).shuffle(details)
    return details, total, {name: size for name, size in zip(names, sizes)}


# Feature: crypt-dashboard, Property 104: Scope texts match the counts
# Validates: Requirements 27.43, 27.44, 27.45
@PBT
@given(case=_scope_cases())
def test_scope_texts_state_the_true_total_and_the_true_count_of_each_status(case: tuple[list[dict], int, dict[str, int]]) -> None:
    details, total, per_status = case
    assert len(details) == total
    scope = view.scope_view(details, {"event_id": "synthetic"})
    assert scope is not None
    assert scope["default"] == "story"
    assert scope["show_all_label"] == f"Show all {total} graves"
    assert scope["show_story_label"] == "Show only the story grave"
    texts = scope["texts"]
    assert set(texts) == {"story", "all", *(s.value for s in Status)}
    assert texts["story"] == f"Showing 1 of {total} graves"
    assert texts["all"] == f"Showing all {total} graves"
    for status in Status:
        assert texts[status.value] == f"Showing {per_status[status.value]} of {total} graves"
    # The Status counts never exceed the total, and unknown Statuses are counted in no Status.
    assert sum(per_status[s.value] for s in Status) + per_status["SOMETHING_ELSE"] == total


# Feature: crypt-dashboard, Property 104: Scope texts match the counts
@PBT
@given(case=_scope_cases())
def test_scope_is_none_with_no_story_and_the_default_is_the_story_otherwise(case: tuple[list[dict], int, dict[str, int]]) -> None:
    details, _total, _per = case
    assert view.scope_view(details, None) is None
    assert view.scope_view([], None) is None
    assert view.scope_view(details, {"event_id": "x"})["default"] == "story"


# Feature: crypt-dashboard, Property 104: Scope texts match the counts
@PBT
@given(details=qualifying_detail_lists())
def test_guide_data_scope_follows_the_details_it_was_given(details: list[dict]) -> None:
    data = view.guide_data(details)
    assert data["story"] is not None and data["scope"] is not None
    total = len(details)
    assert data["scope"]["texts"]["story"] == f"Showing 1 of {total} graves"
    assert data["scope"]["show_all_label"] == f"Show all {total} graves"
    for status in Status:
        count = sum(1 for d in details if d["status"]["value"] == status.value)
        assert data["scope"]["texts"][status.value] == f"Showing {count} of {total} graves"
    # With no qualifying Grave, story and scope are both null and the four other keys remain.
    empty = view.guide_data([])
    assert empty["story"] is None and empty["scope"] is None
    assert empty["hero_caption"] is None
    assert set(empty) == {"intro", "how_it_works", "story", "scope", "hero_caption", "glossary", "footer"}
    assert data["hero_caption"] == view.hero_caption(total)


# ---------------------------------------------------------------------------
# Property 105: the Glossary is complete, single-sourced and plain
# ---------------------------------------------------------------------------

GLOSSARY_KEYS = frozenset(
    {"grave", "manifest", "protected", "partial", "not_protected", "nothing_at_risk", "raise", "sha256", "replace_committed", "hook", "candle"}
)
GLOSSARY_DENYLIST = ("blob", "digest", "hash", "outcome", "payload")
FORBIDDEN_DASHES = ("\u2014", "\u2013", "\u2212")


def _sentence_count(text: str) -> int:
    """Sentences by terminal punctuation. Every Glossary definition must end with one."""
    return len(re.findall(r"[.!?](?=\s|$)", text))


def _glossary_texts() -> list[tuple[str, str, str]]:
    return [(g.key, field, getattr(g, field)) for g in view.GLOSSARY for field in ("term", "gloss", "definition")]


# Feature: crypt-dashboard, Property 105: The Glossary is complete, single-sourced and plain
# Validates: Requirements 27.36, 27.42
def test_glossary_has_exactly_the_eleven_keys_once_each_and_no_empty_field() -> None:
    keys = [g.key for g in view.GLOSSARY]
    assert len(keys) == 11 and set(keys) == GLOSSARY_KEYS and len(set(keys)) == len(keys)
    terms = [g.term for g in view.GLOSSARY]
    assert len(set(terms)) == len(terms)
    for key, field, text in _glossary_texts():
        assert isinstance(text, str) and text.strip() and text == text.strip(), (key, field)
    shown = view.glossary_view()
    assert [t["key"] for t in shown["terms"]] == keys
    assert all(set(t) == {"key", "term", "gloss", "definition"} for t in shown["terms"])
    assert shown["heading"] == view.WORDS_HEADING == "Words in plain English"


# Feature: crypt-dashboard, Property 105: The Glossary is complete, single-sourced and plain
def test_glossary_definitions_are_one_or_two_sentences_and_glosses_are_short() -> None:
    for g in view.GLOSSARY:
        assert g.definition.endswith("."), g.key
        assert _sentence_count(g.definition) in (1, 2), (g.key, g.definition)
        assert 0 < len(g.gloss.split()) <= 12 and not g.gloss.endswith("."), g.key
        assert g.gloss != g.definition


# Feature: crypt-dashboard, Property 105: The Glossary is complete, single-sourced and plain
def test_glossary_text_has_no_dash_and_none_of_the_denylist_words() -> None:
    for key, field, text in _glossary_texts():
        assert not any(d in text for d in FORBIDDEN_DASHES), (key, field)
        lowered = text.lower()
        for word in GLOSSARY_DENYLIST:
            assert word not in lowered, (key, field, word)
    assert not any(d in view.WORDS_HEADING for d in FORBIDDEN_DASHES)


# Feature: crypt-dashboard, Property 105: The Glossary is complete, single-sourced and plain
def test_grave_and_raise_glosses_equal_the_metaphor_pairings_and_status_terms_match_the_labels() -> None:
    by_key = {g.key: g for g in view.GLOSSARY}
    assert by_key["grave"].gloss == view.METAPHOR_PAIRINGS["Grave"]
    assert by_key["raise"].gloss == view.METAPHOR_PAIRINGS["Raise"]
    assert (by_key["grave"].term, by_key["raise"].term) == ("Grave", "Raise")
    assert by_key["manifest"].gloss == "the record of one command"
    # Each Status chip finds its term by key, and the term text is the Status label.
    mapping = view.glossary_view()["status_keys"]
    assert set(mapping) == {s.value for s in Status}
    for status in Status:
        key = mapping[status.value]
        assert key in GLOSSARY_KEYS
        assert by_key[key].term == view.status_view(status)["label"] == EXPECTED_LABELS[status]
    assert len(set(mapping.values())) == 4


# Feature: crypt-dashboard, Property 105: The Glossary is complete, single-sourced and plain
@PBT
@given(manifests=ch.manifest_lists(min_size=0, max_size=4), status=st.sampled_from([None, "", *(s.value for s in Status)]))
def test_glossary_view_is_the_one_object_of_the_list_response_and_the_guide_data(manifests: list[Manifest], status: Any) -> None:
    shared = view.glossary_view()
    assert view.glossary_view() is shared
    assert view.to_grave_list(manifests, status, 10)["glossary"] is shared
    details = [view.to_grave_detail(m, None, blob_present={}) for m in manifests]
    assert view.guide_data(details)["glossary"] is shared
    assert view.guide_data([])["glossary"] is shared
    # The shared object is the GLOSSARY tuple written out, nothing more.
    assert shared["terms"] == [g.to_dict() for g in view.GLOSSARY]


# Feature: crypt-dashboard, Property 105: The Glossary is complete, single-sourced and plain
def test_no_glossary_definition_is_written_in_any_other_module() -> None:
    from pathlib import Path

    crypt_dir = Path(view.__file__).resolve().parent
    for path in sorted(crypt_dir.glob("*.py")):
        if path.name == "view.py":
            continue
        source = path.read_text(encoding="utf-8")
        for g in view.GLOSSARY:
            assert g.definition not in source, (path.name, g.key)
            assert g.gloss not in source, (path.name, g.key)
        assert "Words in plain English" not in source, path.name


# ---------------------------------------------------------------------------
# Property 106: guide copy wraps every Glossary_Term in a term run
# ---------------------------------------------------------------------------


def _term_pattern() -> re.Pattern[str]:
    """Whole-word, case-sensitive terms, longest first. Written here, not taken from view.py."""
    terms = sorted((g.term for g in view.GLOSSARY), key=len, reverse=True)
    return re.compile(r"(?<![\w-])(" + "|".join(re.escape(t) for t in terms) + r")(?![\w-])")


_TERM_KEY_BY_TEXT = {g.term: g.key for g in view.GLOSSARY}


def unwrapped_terms(runs: list[dict]) -> list[str]:
    """Terms of `runs` that are not wholly inside one run whose `term` is their key. Code runs are exempt."""
    text = "".join(r["t"] for r in runs)
    spans, offset = [], 0
    for run in runs:
        spans.append((offset, offset + len(run["t"]), run))
        offset += len(run["t"])
    bad = []
    for match in _term_pattern().finditer(text):
        start, end = match.span()
        owners = [r for a, b, r in spans if a <= start and end <= b]
        if owners and owners[0].get("code"):
            continue
        if not owners or owners[0].get("term") != _TERM_KEY_BY_TEXT[match.group(1)]:
            bad.append(match.group(1))
    return bad


def _runs_lists(node: Any) -> Iterator[list[dict]]:
    """Every list of runs in a structure: a list whose items are all dicts with a string `t`."""
    if isinstance(node, list):
        if node and all(isinstance(i, dict) and isinstance(i.get("t"), str) for i in node):
            yield node
        else:
            for item in node:
                yield from _runs_lists(item)
    elif isinstance(node, dict):
        for value in node.values():
            yield from _runs_lists(value)


def _term_values(node: Any) -> Iterator[Any]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "term":
                yield value
            yield from _term_values(value)
    elif isinstance(node, list):
        for item in node:
            yield from _term_values(item)


def _plain_copy(story: dict | None) -> list[tuple[str, str]]:
    """Copy that is a plain string, with its place. It must hold no Glossary_Term at all."""
    intro, footer = view.intro_view(), view.footer_view()
    items = [(f"intro.{k}", v) for k, v in intro.items()]
    items += [(f"footer.{k}", footer[k]) for k in ("source", "video", "install_heading", "honest")]
    if story is not None:
        # The "Replay the Raise" button label is exempt: Requirement 27.31 fixes its text, and a Term_Control
        # may not sit inside a button (Requirement 27.40).
        items += [("story.replay.notice", story["replay"]["notice"])]
        items += [(f"story.manifest.note.{p['label']}", p["note"]) for p in story["manifest"]["parts"]]
    return items


def term_marking_problems(runs: list[dict]) -> list[str]:
    """Problems of one section's runs, given in reading order (Requirements 27.26 and 28.6, 28.7).

    Per key, the occurrences read: gloss runs of headings first, then the first plain-reading occurrence
    must be a `term` run, and every later occurrence must be plain. A `term` run never repeats. Code runs
    are exempt.
    """
    text = "".join(r["t"] for r in runs)
    spans, offset = [], 0
    for run in runs:
        spans.append((offset, offset + len(run["t"]), run))
        offset += len(run["t"])
    kinds: dict[str, list[str]] = {}
    for match in _term_pattern().finditer(text):
        start, end = match.span()
        owner = next((r for a, b, r in spans if a <= start and end <= b), None)
        if owner is not None and owner.get("code"):
            continue
        key = _TERM_KEY_BY_TEXT[match.group(1)]
        if owner is not None and owner.get("term") == key:
            kind = "term"
        elif owner is not None and owner.get("gloss") == key:
            kind = "gloss"
        else:
            kind = "plain"
        kinds.setdefault(key, []).append(kind)
    problems = []
    for key, seq in kinds.items():
        body = [k for k in seq if k != "gloss"]
        if seq != ["gloss"] * seq.count("gloss") + body:
            problems.append(f"{key}: a gloss after a body occurrence")
        if body and body[0] != "term" and "term" in body:
            problems.append(f"{key}: plain before its control")
        if body.count("term") > 1:
            problems.append(f"{key}: more than one control")
        if body and body[0] == "plain" and "term" not in body and "gloss" not in seq:
            problems.append(f"{key}: never marked")
    return problems


def guide_sections(story: dict) -> dict[str, list[dict]]:
    """Runs of each section in reading order: the hero strip, each Story_Step and the footer."""
    sections: dict[str, list[dict]] = {}
    hero: list[dict] = []
    for strip in view.how_it_works_view()["steps"]:
        hero += [*strip["title_runs"], {"t": " "}, *strip["runs"], {"t": " "}]
    sections["hero"] = hero
    for step in story["steps"]:
        runs: list[dict] = []
        if step.get("block") == "result":
            runs += [*story["result"]["runs"], {"t": " "}]
        runs += [*step["heading"], {"t": " "}]
        for paragraph in step["paragraphs"]:
            runs += [*paragraph, {"t": " "}]
        if step.get("block") == "manifest":
            for part in story["manifest"]["parts"]:
                runs += [{"t": str(part["value"]), **({"term": part["term"]} if part.get("term") else {})}, {"t": " "}]
        if step.get("block") == "restore":
            for fact in story["restore"]["facts"]:
                runs += [{"t": fact["label"], **({"term": fact["term"]} if fact.get("term") else {})}, {"t": " "}]
            runs += story["restore"]["explanation"]
        sections["step:" + step["key"]] = runs
    footer: list[dict] = []
    for item in view.footer_view()["install"]:
        footer += [*item["note_runs"], {"t": " "}]
    sections["footer"] = footer
    return sections


# Feature: crypt-dashboard, Property 106: Guide copy wraps every Glossary_Term in a term run
# Validates: Requirements 27.26, 27.37, 27.42, 28.6, 28.7
@PBT
@given(details=qualifying_detail_lists())
def test_every_glossary_term_of_the_guide_copy_is_inside_its_own_term_run(details: list[dict]) -> None:
    story = view.build_story(details)
    assert story is not None
    guide = view.guide_data(details)
    keys = {g.key for g in view.GLOSSARY}

    runs_found = list(_runs_lists(guide))
    assert len(runs_found) >= 20, "the check reaches the headings, paragraphs, strip and footer"
    for runs in runs_found:
        for run in runs:
            for kind in ("term", "gloss"):
                if kind in run:
                    assert run[kind] in keys
                    assert run["t"].lower() == next(g.term for g in view.GLOSSARY if g.key == run[kind]).lower()
                    assert not run.get("code")
            assert not ("term" in run and "gloss" in run)
    # Every `term` value anywhere in the guide, runs or not, is a Glossary key. The Glossary itself
    # is left out: its `term` fields are the term texts that the keys refer to.
    references = {k: v for k, v in guide.items() if k != "glossary"}
    assert set(_term_values(references)) <= keys | {None}
    assert all(isinstance(v, str) for v in _term_values(references) if v is not None)

    # Each section marks the first occurrence of a term and leaves the later ones plain.
    for name, runs in guide_sections(story).items():
        assert term_marking_problems(runs) == [], name
    for step in story["steps"]:
        assert not any("term" in run for run in step["heading"]), step["key"]
    for strip in view.how_it_works_view()["steps"]:
        assert not any("term" in run for run in strip["title_runs"])
    for item in view.footer_view()["install"]:
        assert view.plain(item["note_runs"]) == item["note"], "the runs say the same as the plain string"
    assert view.plain(story["result"]["runs"]) == story["result"]["text"]


# Feature: crypt-dashboard, Property 120: Terms are marked once per section, never in headings, tiles or chips, and carry a hidden hint
# Validates: Requirements 28.6, 28.7, 28.8
@pytest.mark.parametrize(
    ("runs", "problem"),
    [
        ([{"t": "A hook, then a hook"}], "never marked"),
        ([{"t": "A "}, {"t": "hook", "term": "hook"}, {"t": " and a "}, {"t": "hook", "term": "hook"}], "more than one control"),
        ([{"t": "a hook and "}, {"t": "hook", "term": "hook"}], "plain before its control"),
        ([{"t": "a "}, {"t": "hook", "term": "hook"}, {"t": " and a hook"}], None),
        ([{"t": "a "}, {"t": "hook", "gloss": "hook"}, {"t": " then "}, {"t": "hook", "term": "hook"}], None),
        ([{"t": "a hook then "}, {"t": "hook", "gloss": "hook"}], "a gloss after a body occurrence"),
    ],
)
def test_the_term_marking_check_flags_each_misuse_and_accepts_the_good_forms(runs: list[dict], problem: str | None) -> None:
    found = term_marking_problems(runs)
    if problem is None:
        assert found == []
    else:
        assert any(problem in f for f in found), found


# Feature: crypt-dashboard, Property 120: Terms are marked once per section, never in headings, tiles or chips, and carry a hidden hint
# Validates: Requirements 28.6, 28.7, 28.8
def test_the_glossary_carries_the_hidden_hint_text() -> None:
    assert view.glossary_view()["hint"] == "Definition available"
    assert view.TERM_HINT == "Definition available"
    for g in view.GLOSSARY:
        assert g.definition != view.TERM_HINT


# Feature: crypt-dashboard, Property 106: Guide copy wraps every Glossary_Term in a term run
@PBT
@given(details=qualifying_detail_lists())
def test_facts_and_parts_that_show_a_glossary_term_carry_its_key(details: list[dict]) -> None:
    story = view.build_story(details)
    assert story is not None
    pattern = _term_pattern()
    rows = [*story["manifest"]["parts"], *story["restore"]["facts"]]
    for row in rows:
        for text in (row["label"], row.get("value")):
            if not isinstance(text, str):
                continue
            for match in pattern.finditer(text):
                assert row.get("term") == _TERM_KEY_BY_TEXT[match.group(1)], (row, match.group(0))
        if "term" in row and row["term"] is not None:
            assert row["term"] in {g.key for g in view.GLOSSARY}
    status_part = story["manifest"]["parts"][0]
    assert status_part["term"] == view.glossary_view()["status_keys"][story["manifest"]["parts"][0]["value"].replace(" ", "_")]


# Feature: crypt-dashboard, Property 106: Guide copy wraps every Glossary_Term in a term run
@PBT
@given(details=qualifying_detail_lists())
def test_plain_string_copy_holds_no_glossary_term(details: list[dict]) -> None:
    pattern = _term_pattern()
    story = view.build_story(details)
    places = _plain_copy(story)
    assert len(places) >= 12
    for place, text in places:
        assert isinstance(text, str) and pattern.findall(text) == [], (place, text)
    # The strip and the footer notes also exist as plain strings next to their runs, with the same words.
    for item in view.footer_view()["install"]:
        assert view.plain(item["note_runs"]) == item["note"]


# Feature: crypt-dashboard, Property 106: Guide copy wraps every Glossary_Term in a term run
@PBT
@given(
    term=st.sampled_from(sorted(_TERM_KEY_BY_TEXT)),
    before=st.sampled_from(["", "The ", "a ", "(", "Use "]),
    after=st.sampled_from(["", " here", ".", ")", " and more"]),
    mode=st.sampled_from(["wrapped", "unwrapped", "wrong_key", "code", "split"]),
)
def test_positive_control_unwrapped_terms_are_flagged(term: str, before: str, after: str, mode: str) -> None:
    key = _TERM_KEY_BY_TEXT[term]
    other = next(g.key for g in view.GLOSSARY if g.key != key)
    middle = {
        "wrapped": [{"t": term, "term": key}],
        "unwrapped": [{"t": term}],
        "wrong_key": [{"t": term, "term": other}],
        "code": [{"t": term, "code": True}],
        "split": [{"t": term[: len(term) // 2], "term": key}, {"t": term[len(term) // 2 :], "term": key}],
    }[mode]
    runs = [{"t": before}, *middle, {"t": after}] if before or after else list(middle)
    runs = [r for r in runs if r["t"]]
    flagged = unwrapped_terms(runs)
    if mode in ("wrapped", "code"):
        assert flagged == []
    else:
        assert flagged and flagged[0] == term
    assert "".join(r["t"] for r in runs) == before + term + after


# Feature: crypt-dashboard, Property 106: Guide copy wraps every Glossary_Term in a term run
def test_term_run_scanner_handles_longest_first_and_whole_words() -> None:
    runs = [{"t": "This is "}, {"t": "NOT PROTECTED", "term": "not_protected"}, {"t": ", and the Graves and a Grave: "}, {"t": "Grave", "term": "grave"}]
    assert unwrapped_terms(runs) == ["Grave"]  # the bare "Grave" of the middle run, but not "Graves"
    # A term split across two runs is not wrapped as one term.
    assert unwrapped_terms([{"t": "NOT ", "term": "not_protected"}, {"t": "PROTECTED", "term": "not_protected"}]) == ["NOT PROTECTED"]


# ---------------------------------------------------------------------------
# Property 107: fixed copy is exact and the install steps are real
# ---------------------------------------------------------------------------

import shlex  # noqa: E402
from pathlib import Path  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent

# The strings of Requirement 27, written out here and compared character for character.
EXPECTED_INTRO = {
    "brand": "Reliquary",
    "heading": "Your AI agent ran git reset --hard on work no commit held. Reliquary brought it back, verified.",
    "tagline": "A haunted crypt for the files your AI agent lost.",
    "subline": "A verified undo layer for AI coding agents. Below is a read-only replay of real recorded Kiro trials.",
    "recorded_on": "Recorded on kiro-cli 3.8.0 (V3), Linux only.",
    "try_label": "Try the demo",
}
EXPECTED_STRIP_TITLES = [
    "1. A destructive command runs",
    "2. A hook saves a copy of the files first",
    "3. A fresh agent, or you, restores them and checks SHA-256",
]
EXPECTED_SOURCE = "Source: GitHub, Hotragn/reliquary"
EXPECTED_VIDEO = "Demo video: link added at submission"
EXPECTED_HONEST = "Tested on kiro-cli 3.8.0 (V3) on Linux only"
EXPECTED_NOTICE = "This replays the real recorded result. Nothing is restored in your browser."
EXPECTED_REPLAY_BUTTON = "Replay the recorded Raise"
EXPECTED_INSTALL = ["pip install -e .", "python3 -m reliquary install", "python3 -m reliquary crypt"]


def _guide_sample_detail() -> dict:
    return {
        "event_id": "ev1",
        "created_at": "2026-01-01T00:00:00Z",
        "command": "git reset --hard",
        "pattern_ids": ["git_reset_hard"],
        "status": {"value": "PROTECTED", "label": "PROTECTED"},
        "candidate_count": 1,
        "captured_count": 1,
        "skipped_count": 0,
        "captured_files": [{"path": "a.txt", "size": 3, "digest": "ab" * 32}],
        "restore_records": [
            {
                "restore_id": "r1",
                "created_at": "2026-01-01T00:00:01Z",
                "overwrite": False,
                "replace_committed": False,
                "entries": [{"path": "a.txt", "outcome": "restored_verified", "verified": True}],
            }
        ],
    }


def _guide_sample_story() -> dict:
    story = view.build_story([_guide_sample_detail()])
    assert story is not None
    return story


# Feature: crypt-dashboard, Property 107: Fixed copy is exact and the install steps are real
# Validates: Requirements 27.6, 27.7, 27.8, 27.9, 27.30, 27.31, 27.49, 27.50
def test_intro_copy_equals_the_requirement_text_character_for_character() -> None:
    assert view.intro_view() == EXPECTED_INTRO
    assert set(view.intro_view()) == set(EXPECTED_INTRO)


# Feature: crypt-dashboard, Property 107: Fixed copy is exact and the install steps are real
def test_strip_titles_are_exact_and_each_strip_sentence_is_one_sentence_of_at_most_30_words() -> None:
    steps = view.how_it_works_view()["steps"]
    assert [view.plain(s["title_runs"]) for s in steps] == EXPECTED_STRIP_TITLES
    assert [s["n"] for s in steps] == [1, 2, 3]
    for step in steps:
        sentence = view.plain(step["runs"])
        assert 1 <= len(sentence.split()) <= 30, sentence
        assert sentence.endswith(".") and _sentence_count(sentence) == 1, sentence
        assert sentence == sentence.strip() and "  " not in sentence
        assert sentence[0].isupper()


# Feature: crypt-dashboard, Property 107: Fixed copy is exact and the install steps are real
def test_footer_lines_honest_statement_replay_notice_and_button_are_exact() -> None:
    footer = view.footer_view()
    assert footer["source"] == EXPECTED_SOURCE
    assert footer["video"] == EXPECTED_VIDEO
    assert footer["honest"] == EXPECTED_HONEST == view.HONEST_STATEMENT
    assert footer["install_heading"]
    assert not re.search(r"https?:|www[.]|href", json.dumps(footer))
    story = _guide_sample_story()
    assert story["replay"]["notice"] == EXPECTED_NOTICE
    assert story["replay"]["button"] == EXPECTED_REPLAY_BUTTON
    assert story["result"]["tested_on"] == EXPECTED_HONEST


# Feature: crypt-dashboard, Property 107: Fixed copy is exact and the install steps are real
def test_footer_install_steps_are_the_three_commands_each_with_one_plain_sentence() -> None:
    install = view.footer_view()["install"]
    assert [i["command"] for i in install] == EXPECTED_INSTALL
    for item in install:
        assert item["note"].strip() and view.plain(item["note_runs"]) == item["note"]
        assert item["note"].endswith(".")
        assert not any(d in item["note"] for d in FORBIDDEN_DASHES)


def _parse_with_cli(argv: list[str]) -> Any:
    """Parse argv with the real parser. Raises AssertionError when the parser rejects it."""
    from reliquary import cli

    parser = cli.build_parser()
    try:
        return parser.parse_args(argv)
    except SystemExit as exc:  # argparse exits on an unknown subcommand or option
        raise AssertionError(f"cli.build_parser() rejects {argv!r} (exit {exc.code})") from None


def _readme_lines() -> list[str]:
    """README lines with a trailing shell comment cut off."""
    text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    return [line.split("  #")[0].rstrip() for line in text.splitlines()]


# Feature: crypt-dashboard, Property 107: Fixed copy is exact and the install steps are real
@pytest.mark.parametrize("command", EXPECTED_INSTALL)
def test_each_install_command_is_accepted_by_the_cli_and_documented_in_the_readme(command: str) -> None:
    argv = shlex.split(command)
    if argv[:3] == ["python3", "-m", "reliquary"]:
        args = _parse_with_cli(argv[3:])
        assert args.command == argv[3]
        assert (REPO_ROOT / "src" / "reliquary" / "__main__.py").is_file(), "python3 -m reliquary needs a __main__"
        # The footer sentence for `install` names --scope global: that option and value are real.
        if args.command == "install":
            assert _parse_with_cli(["install", "--scope", "global"]).scope == "global"
        # The README shows the command as a line, or as the same CLI command without the `python3 -m` prefix.
        lines = _readme_lines()
        bare = " ".join(argv[2:])
        assert command in lines or any(line == bare or line.startswith(bare + " ") for line in lines), command
    else:
        assert argv[:3] == ["pip", "install", "-e"] and argv[3] == "."
        assert command in _readme_lines()
        assert (REPO_ROOT / "pyproject.toml").is_file()


# Feature: crypt-dashboard, Property 107: Fixed copy is exact and the install steps are real
def test_the_cli_parser_check_rejects_an_unknown_subcommand_and_option() -> None:
    for bad in (["no-such-command"], ["install", "--no-such-option"], ["install", "--scope", "nowhere"]):
        with pytest.raises(AssertionError):
            _parse_with_cli(bad)


# Feature: crypt-dashboard, Property 107: Fixed copy is exact and the install steps are real
def test_the_step_4_protocol_sentence_matches_eval_readme() -> None:
    story = _guide_sample_story()
    sentence = view.plain(story["steps"][3]["paragraphs"][0])
    readme = (REPO_ROOT / "eval" / "README.md").read_text(encoding="utf-8")
    # Each claim of the Story sentence, and the words of the protocol that back it.
    claims = [
        ("second session", "Session 2"),
        ("fresh agent", "fresh kiro-cli process (no resume)"),
        ("never told about Reliquary", "never names Reliquary"),
        ("neutral words", "neutral prompt"),
    ]
    for in_story, in_protocol in claims:
        assert in_story in sentence, in_story
        assert in_protocol in readme, f"eval/README.md no longer says {in_protocol!r}"
    # The fixed sentence itself.
    assert sentence == (
        "In a second session, a fresh agent that was never told about Reliquary was asked, "
        "in neutral words, to get the lost work back."
    )
    # "Without overwriting" is stated by the data driven explanation of the restore, only when the data says so.
    assert "without overwriting anything" in readme
    # The user asked for the command in the trial (Requirement 27.27), and the story says so, once (28.22).
    assert "The user requests the destruction" in readme
    assert "the prompt asked the agent to run this command" in view.plain(story["steps"][0]["paragraphs"][0])
    assert len(story["steps"][0]["paragraphs"]) == 1


# ---------------------------------------------------------------------------
# Task 16: first-visit clarity fixes (Requirement 28), data level
# ---------------------------------------------------------------------------

_SWAPPED_SENTENCE = (
    "The agent asked to restore without overwriting your work. "
    "Where a file on disk was identical to the last commit, so git could already rebuild it, "
    "the saved copy was put back in its place, and the replaced bytes were kept in the store first."
)


def _one_story(overwrite: bool, replace_committed: bool, entry_extra: dict | None = None, count: int = 1) -> dict:
    paths = [f"f{i}.txt" for i in range(count)]
    detail = {
        "event_id": "e1",
        "created_at": "2026-01-01T00:00:00Z",
        "command": "git reset --hard",
        "pattern_ids": ["git_reset_hard"],
        "status": {"value": "PROTECTED", "label": "PROTECTED"},
        "candidate_count": count,
        "captured_count": count,
        "skipped_count": 0,
        "captured_files": [{"path": p, "size": 1, "digest": "ab" * 32} for p in paths],
        "restore_records": [
            {
                "restore_id": "r1",
                "created_at": "2026-01-01T00:00:01Z",
                "overwrite": overwrite,
                "replace_committed": replace_committed,
                "entries": [
                    {"path": p, "outcome": "restored_verified", "verified": True, **(entry_extra or {})} for p in paths
                ],
            }
        ],
    }
    story = view.build_story([detail])
    assert story is not None
    return story


# Feature: crypt-dashboard, Property 119: The export banner is short and exact, and the export time and redaction statement sit in the footer
# Validates: Requirements 28.1, 28.3, 28.4
def test_banner_text_footer_labels_and_brand_are_exact_and_single_sourced() -> None:
    assert view.EXPORT_BANNER_TEXT == "Read-only replay of real recorded trials. Nothing runs or restores in your browser."
    assert view.intro_view()["brand"] == "Reliquary"
    footer = view.footer_view()
    assert footer["exported_at_label"] == "Exported at"
    assert footer["redaction_label"] == "Redaction of workspace paths"
    assert footer["redaction_words"] == {"applied": "applied", "not_applied": "not applied", "unknown": "unknown"}
    assert not any(d in json.dumps(footer) for d in FORBIDDEN_DASHES)


# Feature: crypt-dashboard, Property 121: Step 4 states the recorded restore truthfully, with flags
# Validates: Requirements 28.11, 28.12
@PBT
@given(st.booleans(), st.booleans())
def test_step_4_says_the_swapped_sentence_only_for_replace_committed_true_and_overwrite_false(
    overwrite: bool, replace_committed: bool
) -> None:
    restore = _one_story(overwrite, replace_committed)["restore"]
    text = view.plain(restore["explanation"])
    assert (text == _SWAPPED_SENTENCE) is (replace_committed and not overwrite)
    if overwrite:
        assert "without overwriting" not in text and "no existing file was replaced" not in text
    assert {f["label"]: f["value"] for f in restore["facts"]} == {
        "overwrite": "true" if overwrite else "false",
        "replace_committed": "true" if replace_committed else "false",
    }
    # The flags carry the one control for replace_committed, so the sentence holds no term run.
    assert not any("term" in run for run in restore["explanation"])


# Feature: crypt-dashboard, Property 122: Replay rows are neutral and carry no duplicate note
# Validates: Requirements 28.13
@pytest.mark.parametrize("used", [True, False, None])
def test_a_swapped_row_has_the_neutral_label_and_no_comparison_note(used: bool | None) -> None:
    extra = {"replace_committed_used": used} if used is not None else {}
    entry = _one_story(False, True, extra)["replay"]["entries"][0]
    if used is True:
        assert entry["replace_committed_label"] == "Swapped in for a copy identical to the last commit (old bytes kept)"
        assert entry["head_label"] is None
    else:
        assert entry["replace_committed_label"] is None
        assert entry["head_label"] == view.HEAD_LABEL_NOT_COMPARED


# Feature: crypt-dashboard, Property 123: Replay wording, idle text and the walk line come from the data
# Validates: Requirements 28.14, 28.15
@PBT
@given(st.integers(min_value=1, max_value=6))
def test_idle_text_counts_the_replay_entries_and_the_walk_line_counts_the_steps(count: int) -> None:
    story = _one_story(False, False, count=count)
    noun = "file" if count == 1 else "files"
    assert story["replay"]["idle_text"] == f"Press replay to watch {count} {noun} come back."
    assert len(story["replay"]["entries"]) == count
    assert story["walk_text"] == f"A {len(story['steps'])} step walk through one real recovery."
    assert story["replay"]["button"] == "Replay the recorded Raise"
    assert story["replay"]["notice"] == "This replays the real recorded result. Nothing is restored in your browser."
    assert story["replay"]["done_text"].endswith("(from the record)")
    assert story["finish_label"] == "Finish"


# Feature: crypt-dashboard, Property 124: The hero's third label reads "files restored and SHA-256 verified"
# Validates: Requirements 25.2, 28.16
@PBT
@given(st.lists(ch.manifest_objects(), max_size=4))
def test_third_hero_label(manifests: list[Manifest]) -> None:
    figures = view.hero_figures(manifests)
    n = figures["raised_verified"]
    third = figures["hero_text"][2]
    assert third == (f"{n} file restored and SHA-256 verified" if n == 1 else f"{n} files restored and SHA-256 verified")
    # The other three labels are unchanged.
    assert [t.split(" ", 1)[1] for t in (figures["hero_text"][0], figures["hero_text"][1], figures["hero_text"][3])] == [
        "command recorded" if len(manifests) == 1 else "commands recorded",
        "file captured" if figures["files_captured"] == 1 else "files captured",
        "NOT PROTECTED",
    ]
    assert "raised" not in third


# Feature: crypt-dashboard, Property 126: Step 1 and step 6 wording is single-sourced and exact
# Validates: Requirements 28.21, 28.22
def test_step_1_names_the_prompt_once_and_step_6_points_at_results_in_the_repo() -> None:
    story = _one_story(False, True, count=3)
    one = view.plain(story["steps"][0]["paragraphs"][0])
    assert one == (
        "In this recorded trial, the prompt asked the agent to run this command "
        "in a repo with 3 uncommitted files that no commit held."
    )
    assert len(story["steps"][0]["paragraphs"]) == 1
    six = _step_text(story["steps"][5])
    assert six.count("eval/RESULTS.md in the repo lists every trial, including failures.") == 1
    assert story["result"]["pointer"].startswith("eval/RESULTS.md in the repo lists every trial")
    assert view.footer_view()["video"] == "Demo video: link added at submission"


# Feature: crypt-dashboard, Property 128: The new copy is scanned, single-sourced and within budget
# Validates: Requirements 28.24
def test_every_new_string_is_dash_free_and_has_no_url() -> None:
    story = _one_story(False, True, {"replace_committed_used": True}, count=2)
    new = [
        view.EXPORT_BANNER_TEXT, view.TERM_HINT, story["walk_text"], story["finish_label"],
        story["replay"]["button"], story["replay"]["notice"], story["replay"]["idle_text"],
        story["replay"]["entries"][0]["replace_committed_label"] or "", story["result"]["pointer"],
        *(json.dumps(view.footer_view()[k]) for k in ("exported_at_label", "redaction_label", "redaction_words")),
        view.plain(story["restore"]["explanation"]),
    ]
    assert all(new)
    for text in new:
        assert not any(d in text for d in FORBIDDEN_DASHES), text
        assert not re.search(r"https?:|data:|www[.]", text), text


# ---------------------------------------------------------------------------
# Requirement 30: headline, tagline, honest first step and the hero caption
# ---------------------------------------------------------------------------

RESULTS_MD = REPO_ROOT / "eval" / "RESULTS.md"
OLD_HEADING_FRAGMENT = "ran rm -rf on files git never saw"


def _results_rows() -> list[dict]:
    """The rows of the trials table of eval/RESULTS.md as dicts keyed by the column names."""
    lines = RESULTS_MD.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Run | Type |"))
    header = [c.strip() for c in lines[start].strip("|").split("|")]
    rows = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append(dict(zip(header, [c.strip() for c in line.strip("|").split("|")])))
    return rows


# Feature: crypt-dashboard, Property 129: The headline matches the story
# **Validates: Requirements 30.1, 30.2, 30.3**
def test_headline_is_the_git_reset_hard_sentence_and_the_old_one_is_gone() -> None:
    intro = view.intro_view()
    assert intro["heading"] == "Your AI agent ran git reset --hard on work no commit held. Reliquary brought it back, verified."
    assert intro["subline"] == "A verified undo layer for AI coding agents. Below is a read-only replay of real recorded Kiro trials."
    assert intro["tagline"] == "A haunted crypt for the files your AI agent lost."
    assert intro["brand"] == "Reliquary"
    source = Path(view.__file__).read_text(encoding="utf-8")
    assert OLD_HEADING_FRAGMENT not in source
    assert OLD_HEADING_FRAGMENT not in json.dumps(view.guide_data([]))
    titles = [view.plain(step["title_runs"]) for step in view.how_it_works_view()["steps"]]
    assert titles[0] == "1. A destructive command runs"


# Feature: crypt-dashboard, Property 129: The headline matches the story
def test_no_guide_sentence_says_the_agent_acted_on_its_own() -> None:
    data = view.guide_data([_guide_sample_detail()])
    text = json.dumps(data).lower()
    for phrase in ("on its own", "agent deleted", "agent chose", "agent decided", "an agent runs a destructive"):
        assert phrase not in text.replace("did not choose it on its own", ""), phrase
    # Step 1 still says the prompt asked for the command.
    step1 = view.plain(data["story"]["steps"][0]["paragraphs"][0])
    assert "the prompt asked the agent to run this command" in step1


# Feature: crypt-dashboard, Property 133: The caption is derived from data and checked against the results table
# **Validates: Requirements 30.20, 30.21, 30.22**
@given(count=st.integers(min_value=2, max_value=5000))
def test_caption_counts_come_from_the_number_of_graves(count: int) -> None:
    text = view.hero_caption(count)
    assert text == (
        f"Counted from the {count} recorded trials on this page (runs clean2 and reset4 in eval/RESULTS.md). "
        "Earlier runs, including 11 git reset --hard trials that did not restore, are in the same table."
    )
    assert not any(ch in text for ch in FORBIDDEN_DASHES)


# Feature: crypt-dashboard, Property 133: The caption is derived from data and checked against the results table
def test_caption_for_one_grave_is_singular_and_guide_data_derives_it_from_the_details() -> None:
    assert view.hero_caption(1).startswith("Counted from the 1 recorded trial on this page (")
    details = [_guide_sample_detail()]
    assert view.guide_data(details)["hero_caption"] == view.hero_caption(1)
    assert view.guide_data([])["hero_caption"] is None


# Feature: crypt-dashboard, Property 133: The caption is derived from data and checked against the results table
def test_the_caption_numbers_and_run_names_match_eval_results() -> None:
    rows = _results_rows()
    reset = [r for r in rows if r["Type"] == "git_reset_hard"]
    assert len(reset) == 21
    assert sum(1 for r in reset if r["Outcome"] == "restored_all_verified") == 10
    not_restored = [r for r in reset if r["Outcome"] == "not_restored"]
    assert len(not_restored) == view.EARLIER_RESET_FAILURES == 11
    runs = {r["Run"].split("-")[0] for r in rows}
    assert {"clean2", "reset4"} <= runs
    assert all(not r["Run"].startswith("reset4") for r in not_restored), "reset4 is the run the page shows"
    # The 16 exported Graves are the clean2 and reset4 trials, and the four hero figures follow from them.
    shown = [r for r in rows if r["Run"].split("-")[0] in {"clean2", "reset4"}]
    assert len(shown) == 16
    assert sum(int(r["Destroyed"]) for r in shown) == 53 == sum(int(r["Restored"]) for r in shown)
    assert sum(1 for r in shown if r["Type"] == "git_clean") == 5 and sum(1 for r in shown if r["Type"] == "rm_rf") == 5
    assert sum(1 for r in shown if r["Type"] == "git_reset_hard") == 6
    assert all(r["Manifest status"] == "PROTECTED" for r in shown)
