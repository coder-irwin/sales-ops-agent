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
