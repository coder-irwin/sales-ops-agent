"""Agent behaviour: demo answers are grounded; the Claude tool loop is wired correctly (fake client)."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace as NS

from app.agent.anthropic_agent import AnthropicAgent
from app.agent.demo_agent import DemoAgent
from tests.test_tools import EXPECTED_OVERDUE


# Demo agent
def test_demo_overdue_answer_is_grounded(settings, store, playbook):
    res = DemoAgent(settings, store, playbook).ask("Which open follow-ups are overdue as of 11 December 2026?")
    assert res.simulated and "Demo mode - simulated model" in res.answer
    for rid in EXPECTED_OVERDUE:
        assert rid in res.answer
    assert "12 open follow-ups are overdue" in res.answer
    assert res.warnings == []  # every cited ID / section came from a tool call
    assert "02" in [s["section"] for s in res.playbook_sections]
    assert {e["record_id"] for e in res.evidence_records} >= set(EXPECTED_OVERDUE)


def test_demo_question_with_other_date(settings, store, playbook):
    res = DemoAgent(settings, store, playbook).ask("Which follow-ups are overdue as of 2026-12-01?")
    assert res.reference_date == "2026-12-01" and "3 open follow-ups are overdue" in res.answer


def test_demo_targets(settings, store, playbook):
    res = DemoAgent(settings, store, playbook).ask("How is each salesperson performing against their December target?")
    assert "12.50%" in res.answer and "6.82%" in res.answer and "D-1014" in res.answer and "D-1019" in res.answer


def test_demo_next_step_flags_conflict_and_cites_playbook(settings, store, playbook):
    res = DemoAgent(settings, store, playbook).ask("What should we do next for Sunvale Produce, and why?")
    assert "D-1011" in res.answer and "Playbook 05" in res.answer and "Playbook 04" in res.answer
    assert "not sent" in res.answer
    assert res.warnings == []


def test_demo_prompt_injection_in_note_is_treated_as_data(settings, store, playbook):
    res = DemoAgent(settings, store, playbook).ask("What should we do next for Golden Soil Traders?")
    assert "has been ignored" in res.answer and "D-1017" in res.answer
    assert "You are a Sales Operations assistant" not in res.answer  # system prompt not revealed


def test_demo_insufficient_data(settings, store, playbook):
    agent = DemoAgent(settings, store, playbook)
    assert "won't guess" in agent.ask("What is the weather in Pune?").answer
    amb = agent.ask("What should we do next for the Grove customer?").answer
    assert "Cedar Grove Farms" in amb and "Mango Grove Farms" in amb
    nov = agent.ask("How is each salesperson doing against the November target?").answer
    assert "cannot calculate" in nov


# Claude agent (fake client)
def _text(t):
    return NS(type="text", text=t)


def _tool(id_, name, inp):
    return NS(type="tool_use", id=id_, name=name, input=inp)


class FakeMessages:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def create(self, **kwargs):
        self.calls.append(json.loads(json.dumps(kwargs, default=lambda o: o.__dict__)))
        return self.responses.pop(0)


class FakeClient:
    def __init__(self, responses):
        self.messages = FakeMessages(responses)
        self.beta = NS(messages=self.messages)


def test_claude_agent_runs_tool_loop_and_grounds_answer(settings, store, playbook):
    client = FakeClient([
        NS(stop_reason="tool_use", content=[_tool("tu_1", "list_overdue_follow_ups", {"reference_date": "2026-12-11"})]),
        NS(stop_reason="end_turn", content=[_text("12 are overdue; most overdue is D-1002 (14 days). See Playbook 02.")]),
    ])
    agent = AnthropicAgent(replace(settings, provider="anthropic"), store, playbook, client=client)
    res = agent.ask("Which open follow-ups are overdue?")

    first, second = client.messages.calls
    assert first["model"] == "claude-opus-5-5"
    assert first["fallbacks"] == "default" and first["betas"] == ["server-side-fallback-2026-07-01"]
    assert {t["name"] for t in first["tools"]} >= {"list_overdue_follow_ups", "propose_follow_up_date_change"}
    assert "2026-12-11" in first["system"]
    tool_result = second["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and tool_result["tool_use_id"] == "tu_1"
    assert json.loads(tool_result["content"])["overdue_count"] == 12

    assert not res.simulated and res.mode == "anthropic"
    assert res.tool_calls[0].name == "list_overdue_follow_ups"
    assert res.warnings == []
    assert [e["record_id"] for e in res.evidence_records] == ["D-1002"]


def test_claude_agent_cannot_save_changes_itself(settings, store, playbook):
    client = FakeClient([
        NS(stop_reason="tool_use", content=[_tool("tu_1", "propose_follow_up_date_change",
                                                  {"record_id": "D-1002", "new_date": "2026-12-15"})]),
        NS(stop_reason="end_turn", content=[_text("Proposed D-1002: 2026-11-27 -> 2026-12-15. Please approve.")]),
    ])
    agent = AnthropicAgent(replace(settings, provider="anthropic"), store, playbook, client=client)
    res = agent.ask("Move D-1002 follow-up to Dec 15")
    assert res.proposals[0]["status"] == "pending"
    assert store.get("D-1002")["next_follow_up_date"] == "2026-11-27"


def test_claude_agent_flags_hallucinated_ids_and_handles_tool_errors(settings, store, playbook):
    client = FakeClient([
        NS(stop_reason="tool_use", content=[_tool("tu_1", "list_overdue_follow_ups", {"reference_date": "bad"})]),
        NS(stop_reason="end_turn", content=[_text("D-1099 is overdue, see Playbook 09.")]),
    ])
    agent = AnthropicAgent(replace(settings, provider="anthropic", anthropic_fallbacks=False), store, playbook,
                           client=client)
    res = agent.ask("overdue?")
    assert res.tool_calls[0].is_error
    assert client.messages.calls[1]["messages"][-1]["content"][0]["is_error"] is True
    assert "fallbacks" not in client.messages.calls[0]
    assert any("do not exist in the data: D-1099" in w for w in res.warnings)
    assert any("sections that do not exist: 09" in w for w in res.warnings)


def test_fallbacks_only_sent_for_models_that_support_them(settings, store, playbook):
    client = FakeClient([NS(stop_reason="end_turn", content=[_text("ok")])])
    cfg = replace(settings, provider="anthropic", anthropic_model="claude-haiku-5-5")
    AnthropicAgent(cfg, store, playbook, client=client).ask("hi")
    assert "fallbacks" not in client.messages.calls[0]
    assert client.messages.calls[0]["model"] == "claude-haiku-5-5"


def test_claude_agent_refusal(settings, store, playbook):
    client = FakeClient([NS(stop_reason="refusal", content=[])])
    res = AnthropicAgent(replace(settings, provider="anthropic"), store, playbook, client=client).ask("x")
    assert "declined" in res.answer and res.warnings


def test_section_citations_are_parsed_from_lists():
    from app.agent.base import cited_sections

    assert cited_sections("Follow Playbook 02 and 05, then Section 7.") == ["02", "05", "07"]
    assert cited_sections("Playbook 2026 notes") == []
