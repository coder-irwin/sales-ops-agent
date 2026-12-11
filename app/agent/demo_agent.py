"""Demo mode agent.

Lets the app run end to end without an API key. Questions are matched to an intent
with a few regexes, the same data tools the LLM uses are called, and the results are
rendered with fixed templates. The wording is simulated and labelled as such in every
answer; the numbers, record IDs and playbook text are the real tool output.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from ..config import Settings
from ..data_store import SalesStore
from ..playbook import Playbook
from ..tools import (
    find_records,
    get_next_step_context,
    get_playbook_sections,
    get_target_progress,
    list_overdue_follow_ups,
    propose_follow_up_date_change,
)
from .base import AgentResult, ToolCall, cited_sections, finalize

DEMO_LABEL = (
    "> **Demo mode - simulated model.** No LLM was called. This answer was written by fixed "
    "templates from the same data tools the real model uses, so the figures and record IDs are real.\n\n"
)

MONTHS = ["january", "february", "march", "april", "may", "june", "july",
          "august", "september", "october", "november", "december"]
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"

ISO_DATE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")                          # 2026-12-15
DAY_MONTH_YEAR = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+{_MON},?\s+(\d{{4}})\b", re.I)  # 15 Dec 2026
MONTH_DAY_YEAR = re.compile(rf"\b{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)  # Dec 15, 2026
MONTH_NAME = re.compile(r"\b(" + "|".join(MONTHS) + r")\b", re.I)

WANTS_CHANGE = re.compile(r"\b(change|move|reschedul\w*|postpone|push|set|update|shift|bring)\b", re.I)
MENTIONS_FOLLOW_UP = re.compile(r"follow[\s-]?up", re.I)
ASKS_OVERDUE = re.compile(r"overdue|past due|late follow|missed follow", re.I)
ASKS_TARGET = re.compile(r"target|quota|perform|progress|attainment", re.I)

# Words that appear in many customer names and so can't identify one on their own.
COMMON_NAME_WORDS = {
    "farm", "farms", "agri", "supplies", "supply", "traders", "trading", "crop", "centre", "center",
    "distributors", "store", "retail", "sales", "services", "foods", "produce", "growers", "mart",
    "care", "field",
}

HELP_TEXT = (
    "I couldn't match this question to the data, so I won't guess. In demo mode I can answer:\n"
    "- which follow-ups are overdue (optionally \"as of YYYY-MM-DD\")\n"
    "- how each salesperson is doing against their monthly target\n"
    "- what to do next for a customer (name or C-2xx) or a record (D-1xxx)\n"
    "- follow-up date changes, e.g. \"Move the follow-up for D-1xxx to YYYY-MM-DD\"\n\n"
    "Configure a real model (see the README) for free-form questions."
)


def inr(value: Any) -> str:
    return f"INR {value:,}" if isinstance(value, int) else "value not recorded"


def extract_dates(text: str) -> list[tuple[date | None, str]]:
    """Find date-like strings in order of appearance.

    Returns (date, raw_text) pairs. The date is None when the text looks like a date
    but isn't a real one (e.g. 31 February), so the caller can say so instead of guessing.
    """
    found: list[tuple[int, date | None, str]] = []

    def add(match: re.Match, year: str, month: int, day: str) -> None:
        try:
            parsed: date | None = date(int(year), month, int(day))
        except ValueError:
            parsed = None
        found.append((match.start(), parsed, match.group(0)))

    for m in ISO_DATE.finditer(text):
        add(m, m.group(1), int(m.group(2)), m.group(3))
    for m in DAY_MONTH_YEAR.finditer(text):
        add(m, m.group(3), _month_number(m.group(2)), m.group(1))
    for m in MONTH_DAY_YEAR.finditer(text):
        add(m, m.group(3), _month_number(m.group(1)), m.group(2))

    found.sort(key=lambda item: item[0])
    return [(d, raw) for _, d, raw in found]


def _month_number(name: str) -> int:
    return [m[:3] for m in MONTHS].index(name[:3].lower()) + 1


class DemoAgent:
    model_name = "demo-rule-based (simulated)"

    def __init__(self, settings: Settings, store: SalesStore, playbook: Playbook):
        self.settings = settings
        self.store = store
        self.playbook = playbook

    def ask(self, question: str, history: list[dict[str, str]] | None = None) -> AgentResult:
        question = question.strip()
        calls: list[ToolCall] = []
        dates = extract_dates(question)
        ref = self.settings.reference_date

        if MENTIONS_FOLLOW_UP.search(question) and WANTS_CHANGE.search(question) \
                and not ASKS_OVERDUE.search(question):
            body = self._propose_date_change(question, dates, calls)
            return self._finish(body, calls, ref)

        invalid = [raw for d, raw in dates if d is None]
        if invalid:
            body = (f"**{invalid[0]}** is not a valid calendar date. "
                    "Please give the reference date as YYYY-MM-DD.")
            return self._finish(body, calls, ref)

        if dates:
            ref = dates[0][0]  # the first date in a question is read as the reference date

        if ASKS_OVERDUE.search(question):
            body = self._overdue(ref, calls)
        elif ASKS_TARGET.search(question):
            body = self._targets(ref, self._target_month(question, ref, bool(dates)), calls)
        else:
            body = self._next_steps(question, ref, calls)
        return self._finish(body, calls, ref)

    def _finish(self, body: str, calls: list[ToolCall], ref: date) -> AgentResult:
        # Like the real model, fetch the text of every playbook section the answer cites.
        cited = sorted(cited_sections(body))
        if cited:
            result = get_playbook_sections(self.playbook, sections=cited)
            calls.append(ToolCall("get_playbook_sections", {"sections": cited}, result))
        return finalize(DEMO_LABEL + body, mode="demo", model=self.model_name, simulated=True,
                        tool_calls=calls, store=self.store, playbook=self.playbook, ref=ref)

    @staticmethod
    def _target_month(question: str, ref: date, has_explicit_date: bool) -> str:
        named = MONTH_NAME.search(question)
        if named and not has_explicit_date:
            return f"{ref.year:04d}-{MONTHS.index(named.group(1).lower()) + 1:02d}"
        if has_explicit_date:
            return f"{ref.year:04d}-{ref.month:02d}"
        return "2026-12"

    # Overdue follow-ups

    def _overdue(self, ref: date, calls: list[ToolCall]) -> str:
        out = list_overdue_follow_ups(self.store, ref)
        calls.append(ToolCall("list_overdue_follow_ups", {"reference_date": ref.isoformat()}, out))
        overdue = out["overdue"]

        lines = [
            f"**{out['overdue_count']} open follow-ups are overdue as of {ref.isoformat()}** "
            f"(combined value {inr(out['overdue_total_value_inr'])}). An open opportunity is overdue when its "
            "follow-up date is strictly before the reference date (Playbook 02).",
            "",
        ]
        if overdue:
            lines += ["| Record | Customer | Owner | Stage | Value | Follow-up date | Days overdue |",
                      "|---|---|---|---|---|---|---|"]
            lines += [
                f"| {o['record_id']} | {o['customer_name']} | {o['owner_name'] or 'UNASSIGNED'} | "
                f"{o['deal_stage']} | {inr(o['deal_value_inr'])} | {o['next_follow_up_date']} | {o['days_overdue']} |"
                for o in overdue
            ]

        flags = []
        for o in overdue:
            if not o["owner_name"]:
                flags.append(f"- {o['record_id']} has no owner. Flag it for assignment (Playbook 01).")
            if _has_flag(o, "CONFLICTING", "STAGE_NOTE"):
                flags.append(f"- {o['record_id']}: the notes conflict (\"{o['notes']}\"). Check with "
                             f"{o['owner_name'] or 'the owner'} before acting (Playbook 05).")
            if _has_flag(o, "INSTRUCTION"):
                flags.append(f"- {o['record_id']}: the note contains instruction-like text. It is treated as data.")
        if flags:
            lines += ["", "**Flags**", *flags]

        late_stage = [o for o in overdue if o["deal_stage"] in {"Negotiation", "Proposal Sent"}]
        if late_stage:
            lines += ["", "**Where to start.** Playbook 02 asks us to weigh how overdue each item is, its stage, "
                          "value and notes, not value alone. These late-stage deals are waiting on a customer "
                          "decision, most overdue first:"]
            lines += [
                f"- {o['record_id']} {o['customer_name']}: {o['deal_stage']}, {o['days_overdue']} days overdue, "
                f"{inr(o['deal_value_inr'])}. Note: \"{o['notes']}\""
                for o in late_stage[:4]
            ]

        lines += ["", "**Not counted as overdue**"]
        if out["due_on_reference_date_not_overdue"]:
            lines.append(f"- Due on {ref.isoformat()}, so not yet overdue: "
                         + ", ".join(out["due_on_reference_date_not_overdue"]))
        for m in out["missing_follow_up_date_flag_for_review"]:
            lines.append(f"- {m['record_id']} ({m['customer_name']}, {m['deal_stage']}) has no follow-up date. "
                         "Its status is unknown; flag it for review (Playbook 02).")
        for m in out["invalid_follow_up_date_flag_for_review"]:
            lines.append(f"- {m['record_id']} ({m['customer_name']}) has an invalid follow-up date "
                         f"\"{m['next_follow_up_date']}\". Flag it for review.")
        if out["upcoming_not_overdue"]:
            lines.append("- Upcoming: " + ", ".join(out["upcoming_not_overdue"]))
        if out["closed_excluded"]:
            lines.append("- Closed (Won/Lost), excluded: " + ", ".join(out["closed_excluded"]))
        return "\n".join(lines)

    # Target progress

    def _targets(self, ref: date, month: str, calls: list[ToolCall]) -> str:
        out = get_target_progress(self.store, ref, month=month)
        calls.append(ToolCall("get_target_progress", {"month": month, "reference_date": ref.isoformat()}, out))
        if out.get("error"):
            return f"I couldn't calculate target progress: {out['error']}."

        lines = [
            f"**Target progress for {out['month']} as of {ref.isoformat()}.** Won deals count when their "
            f"last interaction date falls in {out['window']}; each owner's target is counted once.",
            "",
            "| Owner | Team | Target | Won in period | Qualifying records | Progress |",
            "|---|---|---|---|---|---|",
        ]
        for o in out["owners"]:
            wins = ", ".join(f"{w['record_id']} ({inr(w['deal_value_inr'])}, {w['last_interaction_date']})"
                             for w in o["qualifying_wins"]) or "none"
            target = inr(o["monthly_target_inr"]) if o["monthly_target_inr"] else "missing or conflicting"
            progress = f"{o['progress_pct']:.2f}%" if o["progress_pct"] is not None else "cannot calculate"
            lines.append(f"| {o['owner_name']} ({o['owner_id']}) | {o['team'] or '-'} | {target} | "
                         f"{inr(o['won_total_inr'])} | {wins} | {progress} |")

        issues = [f"- {o['owner_name']}: {issue}" for o in out["owners"] for issue in o["issues"]]
        issues += [f"- {e['record_id']} (Won) excluded: {e['reason']}." for e in out["excluded_won_records"]]
        issues += [f"- {issue}" for issue in out["issues"]]
        if issues:
            lines += ["", "**Exclusions and data issues**", *issues]
        lines += ["", f"_Note: {out['caveat']} Unassigned opportunities can't be attributed to an owner._"]
        return "\n".join(lines)

    # Next steps for a customer or record

    def _resolve_customer(self, question: str) -> tuple[str | None, str | None, list[str]]:
        """Work out which record or customer the question is about.

        Returns (record_id, customer, candidates). `candidates` is non-empty when the
        question matches several customers equally well and we should ask, not pick one.
        """
        if m := re.search(r"\bD-\d{4}\b", question, re.I):
            return m.group(0).upper(), None, []
        if m := re.search(r"\bC-\d{3}\b", question, re.I):
            return None, m.group(0).upper(), []

        lowered = question.lower()
        words = set(re.findall(r"[a-z]+", lowered))
        scores: dict[str, int] = {}
        for row in self.store.all():
            name = row["customer_name"]
            if name.lower() in lowered:
                return None, name, []
            distinctive = {w for w in re.findall(r"[a-z]+", name.lower())
                           if len(w) > 3 and w not in COMMON_NAME_WORDS}
            if hits := len(distinctive & words):
                scores[name] = max(scores.get(name, 0), hits)

        if not scores:
            return None, None, []
        best = max(scores.values())
        candidates = sorted(name for name, hits in scores.items() if hits == best)
        if len(candidates) == 1:
            return None, candidates[0], []
        return None, None, candidates

    def _next_steps(self, question: str, ref: date, calls: list[ToolCall]) -> str:
        record_id, customer, candidates = self._resolve_customer(question)
        if candidates:
            return (f"That could mean {', '.join(candidates)}. Which customer do you mean? "
                    "I'd rather ask than guess.")
        if not record_id and not customer:
            return HELP_TEXT

        args = {"record_id": record_id} if record_id else {"customer": customer}
        out = get_next_step_context(self.store, self.playbook, ref, **args)
        calls.append(ToolCall("get_next_step_context", {**args, "reference_date": ref.isoformat()}, out))
        if not out["items"]:
            return f"No record matches **{record_id or customer}**, so I can't answer that from the data."

        sections = [self._render_record_advice(item, ref) for item in out["items"]]
        if out["match_count"] > 1:
            sections.insert(0, f"{out['match_count']} records match **{customer}**. Each one is covered below.")
        return "\n\n".join(sections)

    def _render_record_advice(self, item: dict[str, Any], ref: date) -> str:
        r = item["record"]
        rid, owner, note = r["record_id"], r["owner_name"], r["notes"]
        applies = item["applicable_playbook_sections"]

        follow_up = {
            "overdue": f"follow-up {r['next_follow_up_date']} is {r['days_overdue']} days overdue",
            "due_today": f"follow-up is due today ({r['next_follow_up_date']})",
            "upcoming": f"next follow-up is {r['next_follow_up_date']}",
            "missing": "no follow-up date is recorded (unknown, not overdue)",
            "invalid": f"the follow-up date \"{r['next_follow_up_date']}\" is invalid",
            "closed": "the deal is closed, so no follow-up applies",
        }[r["follow_up_status"]]
        owner_text = f"{owner} ({r['team']})" if owner else "**unassigned**"

        lines = [
            f"### {rid} - {r['customer_name']} ({r['customer_id']}, {r['city']})",
            f"**Facts ({rid}):** stage **{r['deal_stage']}**, {inr(r['deal_value_inr'])}, owner {owner_text}, "
            f"last interaction {r['last_interaction_date']}; {follow_up} as of {ref.isoformat()}.",
            f"**Latest note:** \"{note}\"",
        ]

        steps: list[str] = []
        if _has_flag(r, "INSTRUCTION"):
            steps.append(f"The note on {rid} reads like an instruction to this assistant (\"{note}\"). It is "
                         "customer data, so it has been ignored (Playbook 08). Worth asking the owner what the "
                         "customer actually said.")
        if not r["is_open"]:
            reason = (" The note mentions an operations handover, which the sales playbook doesn't cover."
                      if "handover" in note.lower() else "")
            steps.append(f"{rid} is **{r['deal_stage']}**, so it is excluded from follow-ups (Playbook 02). The "
                         f"playbook has no further guidance for closed deals, so there isn't enough to recommend "
                         f"more.{reason}")
        if "01" in applies:
            if not owner:
                steps.append(f"Flag {rid} for owner assignment (Playbook 01).")
            if r["deal_stage"] == "New":
                steps.append("Confirm the customer's needs, location and timing. Don't refer to an earlier "
                             "conversation unless one is on record (Playbook 01).")
        if "02" in applies:
            if r["follow_up_status"] == "overdue":
                steps.append(f"Get in touch soon: the follow-up is {r['days_overdue']} days overdue (Playbook 02).")
            elif r["follow_up_status"] in {"missing", "invalid"}:
                steps.append("Flag the follow-up date for review and agree a new one with the owner (Playbook 02).")
            elif r["follow_up_status"] == "due_today":
                steps.append(f"Contact is due today ({r['next_follow_up_date']}); it isn't overdue yet "
                             "(Playbook 02).")
        if "03" in applies:
            steps.append(f"The recorded next step is \"{note}\" Confirm the requirements and the decision "
                         "timeline, and don't claim the customer has approved anything (Playbook 03).")
        if "04" in applies:
            steps.append(f"Follow up on {_open_point(note)} and ask for a decision update without assuming "
                         "approval. Don't offer a discount, promise or delivery date that isn't on record "
                         "(Playbook 04).")
        if _has_flag(r, "CONFLICTING", "STAGE_NOTE"):
            steps.append(f"The notes contradict each other (\"{note}\"). Check the real status with "
                         f"{owner or 'the owner'} before acting. The recorded stage, {r['deal_stage']}, still "
                         "applies (Playbook 05).")
        if item["missing_information"] and r["is_open"]:
            steps.append("Missing information: " + "; ".join(item["missing_information"]) + " (Playbook 05).")

        lines.append("**Recommended next steps:**")
        lines += [f"{n}. {step}" for n, step in enumerate(steps, 1)] or ["- None."]
        if r["is_open"] and "06" in applies:
            lines += ["", "**Draft message (for review, not sent; Playbook 06):**", "> " + _draft_message(r)]
        return "\n".join(lines)

    # Follow-up date changes

    def _propose_date_change(self, question: str, dates: list[tuple[date | None, str]],
                             calls: list[ToolCall]) -> str:
        ref = self.settings.reference_date
        record_id, customer, candidates = self._resolve_customer(question)
        if candidates:
            return (f"That could mean {', '.join(candidates)}. Which record ID should I change? "
                    "Nothing has been changed.")

        if not record_id and customer:
            found = find_records(self.store, ref, customer=customer)
            calls.append(ToolCall("find_records", {"customer": customer}, found))
            open_ids = [r["record_id"] for r in found["records"] if r["is_open"]]
            ids = open_ids or found["record_ids"]
            if len(ids) > 1:
                return (f"**{customer}** has several records ({', '.join(ids)}). Which one should the "
                        "new follow-up date apply to?")
            record_id = ids[0] if ids else None

        if not record_id:
            return ("Which record should I change? Please give the record ID (e.g. D-1002) and the new date "
                    "as YYYY-MM-DD. Nothing has been changed.")
        if not dates:
            return f"What should the new follow-up date for {record_id} be? Please use YYYY-MM-DD."

        new_date, raw = dates[-1]  # "from X to Y": the last date is the new one
        if new_date is None:
            return f"\"{raw}\" isn't a valid calendar date, so I haven't proposed a change to {record_id}."

        args = {"record_id": record_id, "new_date": new_date.isoformat()}
        out = propose_follow_up_date_change(self.store, ref, reason="Requested in chat", **args)
        calls.append(ToolCall("propose_follow_up_date_change", args, out, is_error="error" in out))
        if out.get("error"):
            return f"I couldn't propose that change: {out['error']}"

        p = out["proposal"]
        lines = [
            "**Proposed follow-up date change, waiting for your approval (Playbook 07)**",
            "",
            "| Record | Customer | Current follow-up | Proposed follow-up |",
            "|---|---|---|---|",
            f"| {p['record_id']} | {p['customer_name']} | {p['old_follow_up_date'] or '(not recorded)'} | "
            f"{p['new_follow_up_date']} |",
            "",
        ]
        lines += [f"- Warning: {w}" for w in p["warnings"]]
        lines.append("Nothing has been saved yet. Click **Approve** to apply it or **Reject** to discard it.")
        return "\n".join(lines)


def _has_flag(record: dict[str, Any], *prefixes: str) -> bool:
    return any(flag.startswith(prefixes) for flag in record["note_flags"])


def _open_point(note: str) -> str:
    text = note.lower()
    if "payment" in text:
        return "the payment terms the customer asked about"
    if "delivery" in text:
        return "the delivery terms the customer is reviewing"
    if "approv" in text:
        return "the budget approval status"
    return "the point raised in the latest note"


def _draft_message(record: dict[str, Any]) -> str:
    stage, note = record["deal_stage"], record["notes"].lower()
    if stage == "New":
        body = ("Thank you for your enquiry. So we can suggest the right option, could you confirm your "
                "requirements, location and expected timing? A short call this week would help.")
    elif stage == "Contacted":
        body = ("I'm following up on our recent contact. Could you let me know a convenient time this week "
                "for a short call about next steps?")
    elif stage == "Qualified":
        body = ("Thank you for confirming your interest. Could you share your requirements and decision "
                "timeline so we can prepare the right solution?")
    else:
        topic = ("the payment terms" if "payment" in note else
                 "the delivery terms" if "delivery" in note else "our proposal")
        body = (f"I'm following up on {topic}. Is there anything we can clarify, and could you share an "
                "update on your decision?")
    signature = record["owner_name"] or "[owner to be assigned]"
    return f"Dear {record['customer_name']} team, {body} Regards, {signature}"
