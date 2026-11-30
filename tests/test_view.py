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
