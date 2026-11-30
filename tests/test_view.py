"""Tests for reliquary.crypt.view.

Sections (one per property, appended in task order):

1. Shared helpers and strategies.
2. Property 29: status rendering is exact, distinct, and reserves favorable
   language (task 4.4).

Later tasks (4.5 to 4.19) append their own sections below, one at a time.

All data is synthetic. Nothing here touches the Store or the file system.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from hypothesis import given, settings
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
    for text in _strings(
        {k: v for k, v in listing.items() if k not in ("graves", "errors")}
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
