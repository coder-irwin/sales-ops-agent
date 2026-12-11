"""Claude agent: a tool-use loop over the data tools, using the Anthropic SDK."""

from __future__ import annotations

import json
from typing import Any

from ..config import Settings
from ..data_store import SalesStore
from ..playbook import Playbook
from ..tools import TOOL_SCHEMAS
from .base import AgentResult, ToolCall, finalize
from .common import execute_tool, recent_history, system_prompt

# Models that accept the server-side refusal fallback ("fallbacks": "default").
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-1", "claude-sonnet-5-5"}


class AnthropicAgent:
    def __init__(self, settings: Settings, store: SalesStore, playbook: Playbook, client: Any | None = None):
        self.settings = settings
        self.store = store
        self.playbook = playbook
        if client is None:
            import anthropic  # imported here so the other modes run without this dependency configured

            client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
        self.client = client

    @property
    def model_name(self) -> str:
        return self.settings.anthropic_model

    def _create(self, messages: list[dict[str, Any]], system: str):
        params: dict[str, Any] = dict(
            model=self.settings.anthropic_model,
            max_tokens=16000,
            system=system,
            tools=TOOL_SCHEMAS,
            messages=messages,
            output_config={"effort": self.settings.anthropic_effort},
        )
        if self.settings.anthropic_fallbacks and self.settings.anthropic_model in FALLBACK_MODELS:
            # If the primary model declines a request, the API retries it on a fallback model
            # within the same call. Turn off with ANTHROPIC_FALLBACKS=false.
            return self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **params)
        return self.client.messages.create(**params)

    def ask(self, question: str, history: list[dict[str, str]] | None = None) -> AgentResult:
        ref = self.settings.reference_date
        system = system_prompt(ref)
        messages: list[dict[str, Any]] = [*recent_history(history), {"role": "user", "content": question}]

        calls: list[ToolCall] = []
        warnings: list[str] = []
        answer = ""
        for _ in range(self.settings.max_agent_steps):
            response = self._create(messages, system)
            stop = response.stop_reason

            if stop == "refusal":
                answer = "The model declined to answer this request."
                warnings.append("Model stop_reason=refusal.")
                break
            if stop == "pause_turn":
                messages.append({"role": "assistant", "content": response.content})
                continue

            text = "".join(b.text for b in response.content if getattr(b, "type", None) == "text")
            tool_uses = [b for b in response.content if getattr(b, "type", None) == "tool_use"]

            if stop == "tool_use" and tool_uses:
                messages.append({"role": "assistant", "content": response.content})
                results = []
                for tu in tool_uses:
                    call = execute_tool(tu.name, tu.input, store=self.store, playbook=self.playbook, ref=ref)
                    calls.append(call)
                    results.append({
                        "type": "tool_result",
                        "tool_use_id": tu.id,
                        "content": json.dumps(call.output, default=str),
                        **({"is_error": True} if call.is_error else {}),
                    })
                messages.append({"role": "user", "content": results})  # all results in one message
                continue

            answer = text
            if stop == "max_tokens":
                warnings.append("Answer truncated (max_tokens reached).")
            break
        else:
            warnings.append(f"Stopped after {self.settings.max_agent_steps} agent steps without a final answer.")
            answer = answer or "I could not complete this request within the step limit."

        if not answer.strip():
            answer = "No answer text was returned by the model."
            warnings.append("Empty model answer.")
        return finalize(answer, mode="anthropic", model=self.model_name, simulated=False,
                        tool_calls=calls, store=self.store, playbook=self.playbook, ref=ref, warnings=warnings)
