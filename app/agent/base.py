"""Shared agent result type and evidence / grounding post-processing."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

from ..data_store import SalesStore
from ..playbook import Playbook
from ..tools import record_view

RECORD_ID_RE = re.compile(r"\bD-\d{4}\b")
ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
AMOUNT_RE = re.compile(r"\b\d{1,3}(?:,\d{2,3})+\b")  # 125,000 or 1,25,000
DATE_FIELDS = {"created_date": "created", "last_interaction_date": "last interaction",
               "next_follow_up_date": "follow-up"}
AGGREGATE_KEYS = {"overdue_total_value_inr", "won_total_inr", "remaining_to_target_inr", "monthly_target_inr"}
# Matches "Playbook 02", "§4", "Section 05", and lists such as "Playbook 02, 04 and 05".
_SECTION_REF = re.compile(
    r"(?:Playbook|§|[Ss]ections?)\s*§?\s*(0?[1-9](?:\s*(?:,|and|&|/)\s*§?\s*0?[1-9]\b)*)\b"
)


def cited_sections(text: str) -> list[str]:
    """Playbook section numbers cited in a piece of text, as two-digit strings, in order."""
    found: list[str] = []
    for group in _SECTION_REF.findall(text):
        for number in re.findall(r"\d+", group):
            section = f"{int(number):02d}"
            if section not in found:
                found.append(section)
    return found


@dataclass
class ToolCall:
    name: str
    input: dict[str, Any]
    output: dict[str, Any]
    is_error: bool = False


@dataclass
class AgentResult:
    answer: str
    mode: str  # "demo" | "anthropic"
    model: str
    simulated: bool
    tool_calls: list[ToolCall] = field(default_factory=list)
    evidence_records: list[dict[str, Any]] = field(default_factory=list)
    playbook_sections: list[dict[str, str]] = field(default_factory=list)
    proposals: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    reference_date: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _walk(value: Any):
    """Yield (key, value) pairs from nested tool output."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield k, v
            yield from _walk(v)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


def check_values(answer: str, store: SalesStore, tool_calls: list[ToolCall], ref: date) -> list[str]:
    """Check the values written next to each record ID against that record.

    For every line that mentions record IDs, each date, amount, owner name and customer name
    on that line has to belong to one of those records. A few values that legitimately sit
    beside records are also allowed: reference dates, reporting-period bounds, proposed dates
    and the totals the tools computed. Anything else is reported, because it usually means
    the model has mixed up details from different records.
    """
    rows = store.all()
    owners = {r["owner_name"] for r in rows if r["owner_name"]}
    customers = {r["customer_name"] for r in rows}

    shared_dates = {ref.isoformat()}
    proposed: dict[str, set[str]] = {}
    totals: set[int] = set()
    for call in tool_calls:
        for key, value in _walk(call.output):
            if key == "reference_date" and isinstance(value, str):
                shared_dates.add(value)
            elif key == "window" and isinstance(value, str):
                shared_dates.update(ISO_DATE_RE.findall(value))
            elif key in AGGREGATE_KEYS and isinstance(value, int):
                totals.add(value)
        proposal = call.output.get("proposal")
        if proposal:
            proposed.setdefault(proposal["record_id"], set()).add(proposal["new_follow_up_date"])
    shared_dates.update(str(a) for a in (call.input.get("reference_date") for call in tool_calls) if a)

    problems: list[str] = []
    for line in answer.splitlines():
        ids = list(dict.fromkeys(RECORD_ID_RE.findall(line)))
        records = [r for r in (store.get(i) for i in ids) if r]
        if not records:
            continue
        label = ", ".join(r["record_id"] for r in records)

        allowed_dates = set(shared_dates)
        for r in records:
            allowed_dates.update(r[f] for f in DATE_FIELDS if r[f])
            allowed_dates.update(proposed.get(r["record_id"], set()))
        for d in dict.fromkeys(ISO_DATE_RE.findall(line)):
            if d not in allowed_dates:
                known = "; ".join(f"{name} {r[f]}" for r in records for f, name in DATE_FIELDS.items() if r[f])
                problems.append(f"{label}: the date {d} in the answer does not match the record ({known}).")

        allowed_amounts = set(totals)
        for r in records:
            for f in ("deal_value_inr", "monthly_target_inr"):
                if r[f].isdigit():
                    allowed_amounts.add(int(r[f]))
        for raw in dict.fromkeys(AMOUNT_RE.findall(line)):
            if int(raw.replace(",", "")) not in allowed_amounts:
                values = ", ".join(f"{r['record_id']} value {int(r['deal_value_inr']):,}" for r in records
                                   if r["deal_value_inr"].isdigit())
                problems.append(f"{label}: the amount {raw} in the answer does not match the record ({values}).")

        record_owners = {r["owner_name"] for r in records}
        for name in sorted(n for n in owners if n in line and n not in record_owners):
            problems.append(f"{label}: {name} is named on the same line but does not own "
                            f"{'this record' if len(records) == 1 else 'these records'}.")
        record_customers = {r["customer_name"] for r in records}
        for name in sorted(c for c in customers if c in line and c not in record_customers):
            problems.append(f"{label}: customer {name} is named on the same line but belongs to a different record.")
    return list(dict.fromkeys(problems))


def finalize(answer: str, *, mode: str, model: str, simulated: bool, tool_calls: list[ToolCall],
             store: SalesStore, playbook: Playbook, ref: date, warnings: list[str] | None = None) -> AgentResult:
    """Attach evidence and run a light grounding check on the model's answer."""
    warnings = list(warnings or [])
    tool_ids: list[str] = []  # primary evidence IDs, in tool order
    seen_ids: set[str] = set()  # every record ID that appears anywhere in tool output
    tool_secs: list[str] = []
    proposals: list[dict[str, Any]] = []
    for c in tool_calls:
        seen_ids.update(RECORD_ID_RE.findall(json.dumps(c.output, default=str)))
        for rid in c.output.get("record_ids", []) or []:
            if rid not in tool_ids:
                tool_ids.append(rid)
        for s in c.output.get("playbook_sections", []) or []:
            if s not in tool_secs:
                tool_secs.append(s)
        if c.output.get("proposal"):
            proposals.append(c.output["proposal"])

    answer_ids = list(dict.fromkeys(RECORD_ID_RE.findall(answer)))
    answer_secs = cited_sections(answer)

    unknown = [i for i in answer_ids if store.get(i) is None]
    if unknown:
        warnings.append(f"Answer mentions record IDs that do not exist in the data: {', '.join(unknown)}.")
    unsupported = [i for i in answer_ids if i not in seen_ids and i not in unknown]
    if unsupported:
        warnings.append("Answer mentions record IDs that no tool returned in this turn "
                        f"(not verified by a tool call): {', '.join(unsupported)}.")
    bad_secs = [s for s in answer_secs if playbook.get(s) is None]
    if bad_secs:
        warnings.append(f"Answer cites playbook sections that do not exist: {', '.join(bad_secs)}.")
    unretrieved = [s for s in answer_secs if s not in tool_secs and s not in bad_secs]
    if unretrieved:
        warnings.append("Answer cites playbook sections that were not retrieved by a tool in this turn: "
                        + ", ".join(unretrieved) + ".")

    warnings.extend(check_values(answer, store, tool_calls, ref))

    # Evidence = primary tool records the answer refers to (falls back to whatever the answer cites).
    show_ids = [i for i in tool_ids if i in answer_ids] or answer_ids
    evidence = [record_view(r, ref) for r in (store.get(i) for i in show_ids) if r]
    show_secs = answer_secs or tool_secs
    sections = [playbook.get(s).to_dict() for s in show_secs if playbook.get(s)]

    return AgentResult(
        answer=answer, mode=mode, model=model, simulated=simulated, tool_calls=tool_calls,
        evidence_records=evidence, playbook_sections=sections, proposals=proposals,
        warnings=warnings, reference_date=ref.isoformat(),
    )
