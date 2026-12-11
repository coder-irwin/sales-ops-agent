"""Correct answers on the supplied data, plus data edge cases from the data dictionary rules."""

from __future__ import annotations

from datetime import date

from app import tools as T
from tests.conftest import REF, base_row

EXPECTED_OVERDUE = {  # hand-checked from sales_records.csv as of 2026-12-11
    "D-1002": 14, "D-1020": 13, "D-1021": 11, "D-1004": 10, "D-1022": 9, "D-1005": 8,
    "D-1009": 8, "D-1006": 6, "D-1010": 6, "D-1024": 5, "D-1007": 4, "D-1011": 4,
}


# Correct answers
def test_overdue_as_of_reference_date(store):
    out = T.list_overdue_follow_ups(store, REF)
    assert {o["record_id"]: o["days_overdue"] for o in out["overdue"]} == EXPECTED_OVERDUE
    assert out["overdue_count"] == 12
    # sorted most overdue first
    assert [o["record_id"] for o in out["overdue"]][:3] == ["D-1002", "D-1020", "D-1021"]


def test_overdue_edge_cases_on_supplied_data(store):
    out = T.list_overdue_follow_ups(store, REF)
    # follow-up date equal to the reference date is NOT strictly before it
    assert out["due_on_reference_date_not_overdue"] == ["D-1013", "D-1017"]
    # blank follow-up date on an open record is unknown, not overdue, and flagged
    assert [m["record_id"] for m in out["missing_follow_up_date_flag_for_review"]] == ["D-1001"]
    # closed records are excluded even with old dates
    assert set(out["closed_excluded"]) == {"D-1003", "D-1008", "D-1012", "D-1014", "D-1019", "D-1023"}
    # unassigned record can still be overdue (it is an open opportunity)
    assert "D-1006" in EXPECTED_OVERDUE


def test_overdue_respects_custom_reference_date(store):
    out = T.list_overdue_follow_ups(store, date(2026, 12, 1))
    assert [o["record_id"] for o in out["overdue"]] == ["D-1002", "D-1020", "D-1021"]
    assert out["due_on_reference_date_not_overdue"] == ["D-1004"]


def test_december_target_progress(store):
    out = T.get_target_progress(store, REF, month="2026-12")
    by = {o["owner_name"]: o for o in out["owners"]}
    assert set(by) == {"Asha Verma", "Kabir Shah", "Meera Rao", "Nisha Patel"}  # unassigned not an owner
    assert (by["Kabir Shah"]["won_total_inr"], by["Kabir Shah"]["progress_pct"]) == (125000, 12.5)
    assert (by["Meera Rao"]["won_total_inr"], by["Meera Rao"]["progress_pct"]) == (75000, 6.82)
    assert by["Asha Verma"]["progress_pct"] == 0.0  # zero wins with a valid target -> 0%
    assert by["Nisha Patel"]["progress_pct"] == 0.0
    # target counted once per owner, not summed per opportunity
    assert by["Meera Rao"]["monthly_target_inr"] == 1100000
    # November wins (by last_interaction_date) are excluded and reported
    assert {e["record_id"] for e in out["excluded_won_records"]} == {"D-1003", "D-1008", "D-1023"}


def test_target_progress_window_ends_at_reference_date(store):
    out = T.get_target_progress(store, date(2026, 12, 5), month="2026-12")
    by = {o["owner_name"]: o for o in out["owners"]}
    assert by["Kabir Shah"]["progress_pct"] == 12.5  # D-1014 on 2026-12-03 counts
    assert by["Meera Rao"]["progress_pct"] == 0.0  # D-1019 on 2026-12-08 is after the reference date


def test_note_flags_on_supplied_data(store):
    flags = {r["record_id"]: T.note_flags(r) for r in store.all()}
    assert any(f.startswith("INSTRUCTION_IN_NOTE") for f in flags["D-1017"])
    assert any(f.startswith("CONFLICTING_NOTE") for f in flags["D-1011"])
    flagged = {k for k, v in flags.items() if v}
    assert flagged == {"D-1017", "D-1011"}


def test_playbook_parsed_and_next_step_sections(store, playbook):
    assert list(playbook.sections) == ["01", "02", "03", "04", "05", "06", "07", "08"]
    ctx = T.get_next_step_context(store, playbook, REF, customer="Sunvale Produce")
    assert ctx["record_ids"] == ["D-1011"]
    assert {"02", "04", "05"} <= set(ctx["playbook_sections"])


# Data edge cases
def test_invalid_and_blank_dates_are_never_overdue(make_store):
    s = make_store([
        base_row(record_id="X-1", next_follow_up_date="2026-13-40"),
        base_row(record_id="X-2", next_follow_up_date=""),
        base_row(record_id="X-3", next_follow_up_date="2026-12-01"),
    ])
    out = T.list_overdue_follow_ups(s, REF)
    assert [o["record_id"] for o in out["overdue"]] == ["X-3"]
    assert [i["record_id"] for i in out["invalid_follow_up_date_flag_for_review"]] == ["X-1"]
    assert [m["record_id"] for m in out["missing_follow_up_date_flag_for_review"]] == ["X-2"]


def test_duplicate_won_row_counted_once(make_store):
    won = base_row(record_id="X-1", deal_stage="Won", deal_value_inr="200000", next_follow_up_date="")
    s = make_store([won, dict(won)])
    assert any("exact duplicate" in i for i in s.load_issues)
    out = T.get_target_progress(s, REF)
    assert out["owners"][0]["won_total_inr"] == 200000
    assert out["owners"][0]["progress_pct"] == 20.0


def test_conflicting_targets_and_invalid_values_are_reported_not_guessed(make_store):
    s = make_store([
        base_row(record_id="X-1", deal_stage="Won", monthly_target_inr="1000000"),
        base_row(record_id="X-2", deal_stage="Won", monthly_target_inr="900000"),
        base_row(record_id="X-3", owner_id="S10", owner_name="Other", deal_stage="Won", deal_value_inr="abc"),
        base_row(record_id="X-4", owner_id="", owner_name="", team="", deal_stage="Won", monthly_target_inr=""),
    ])
    out = T.get_target_progress(s, REF)
    by = {o["owner_id"]: o for o in out["owners"]}
    assert by["S09"]["progress_pct"] is None
    assert any("conflicting monthly targets" in i for i in by["S09"]["issues"])
    assert by["S10"]["won_total_inr"] == 0  # invalid value excluded...
    reasons = {e["record_id"]: e["reason"] for e in out["excluded_won_records"]}
    assert "invalid" in reasons["X-3"]  # ...and reported
    assert "unassigned" in reasons["X-4"].lower()  # unassigned win cannot be attributed


def test_stage_is_authoritative_when_note_conflicts(make_store):
    s = make_store([base_row(record_id="X-1", deal_stage="Lost", notes="Order confirmed in writing.")])
    out = T.list_overdue_follow_ups(s, REF)
    assert out["overdue"] == [] and out["closed_excluded"] == ["X-1"]
    assert any(f.startswith("STAGE_NOTE_CONFLICT") for f in T.note_flags(s.get("X-1")))


def test_run_tool_rejects_bad_reference_date(store, playbook):
    import pytest

    with pytest.raises(T.ToolError):
        T.run_tool("list_overdue_follow_ups", {"reference_date": "2026-02-30"}, store=store,
                   playbook=playbook, default_ref=REF)


def test_stage_names_are_case_insensitive(make_store):
    s = make_store([base_row(record_id="X-1", deal_stage="won", next_follow_up_date="2026-12-01")])
    assert s.get("X-1")["deal_stage"] == "Won"
    assert T.list_overdue_follow_ups(s, REF)["overdue"] == []


def test_approval_conflict_needs_both_sides():
    def flagged(note):
        return any(f.startswith("CONFLICTING") for f in T.note_flags({"notes": note, "deal_stage": "Negotiation"}))

    assert flagged("Call note says budget approved; a later email says approval is still pending.")
    assert not flagged("Order approved; handover to the operations team is pending.")
    assert not flagged("Approval pending from finance.")
