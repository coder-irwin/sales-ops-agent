"""Gemini agent: the same tool-use loop as the Claude agent, using Google's google-genai SDK."""

from __future__ import annotations

import time
from typing import Any

from ..config import Settings
from ..data_store import SalesStore
from ..playbook import Playbook
from ..tools import TOOL_SCHEMAS
from .base import AgentResult, ToolCall, finalize
from .common import execute_tool, recent_history, system_prompt

RETRYABLE_STATUS = {429, 500, 503}


class GeminiAgent:
    def __init__(self, settings: Settings, store: SalesStore, playbook: Playbook, client: Any | None = None):
        from google.genai import types  # imported here so the other modes don't need the package

        self.types = types
        self.settings = settings
        self.store = store
        self.playbook = playbook
        if client is None:
            from google import genai

            client = genai.Client(api_key=settings.gemini_api_key)
        self.client = client
        # The tool schemas are plain JSON Schema, which Gemini accepts as-is.
        self.tools = [types.Tool(function_declarations=[
            types.FunctionDeclaration(name=t["name"], description=t["description"],
                                      parameters_json_schema=t["input_schema"])
            for t in TOOL_SCHEMAS
        ])]

    @property
    def model_name(self) -> str:
        return self.settings.gemini_model

    def _generate(self, contents: list[Any], system: str):
        config = self.types.GenerateContentConfig(
            system_instruction=system,
            tools=self.tools,
            # We run the tools ourselves so every call is recorded and checked.
            automatic_function_calling=self.types.AutomaticFunctionCallingConfig(disable=True),
        )
        delay = 2.0
        for attempt in range(3):
            try:
                return self.client.models.generate_content(model=self.model_name, contents=contents, config=config)
            except Exception as e:  # google.genai.errors.APIError carries the HTTP status as .code
                if getattr(e, "code", None) not in RETRYABLE_STATUS or attempt == 2:
                    raise
                time.sleep(delay)
                delay *= 2

    def _content(self, role: str, text: str):
        return self.types.Content(role=role, parts=[self.types.Part.from_text(text=text)])

    def ask(self, question: str, history: list[dict[str, str]] | None = None) -> AgentResult:
        ref = self.settings.reference_date
        system = system_prompt(ref)
        contents = [self._content("user" if t["role"] == "user" else "model", t["content"])
                    for t in recent_history(history)]
        contents.append(self._content("user", question))

        calls: list[ToolCall] = []
        warnings: list[str] = []
        answer = ""
        for _ in range(self.settings.max_agent_steps):
            response = self._generate(contents, system)
            candidate = (response.candidates or [None])[0]
            if candidate is None or candidate.content is None:
                feedback = getattr(response, "prompt_feedback", None)
                reason = getattr(getattr(feedback, "block_reason", None), "name", None) or "no candidate returned"
                answer = "The model did not return an answer for this request."
                warnings.append(f"Gemini returned no answer ({reason}).")
                break

            parts = candidate.content.parts or []
            function_calls = [p.function_call for p in parts if getattr(p, "function_call", None)]
            if function_calls:
                # Send the model's turn back unchanged so thinking models keep their state.
                contents.append(candidate.content)
                replies = []
                for fc in function_calls:
                    call = execute_tool(fc.name, dict(fc.args or {}), store=self.store,
                                        playbook=self.playbook, ref=ref)
                    calls.append(call)
                    payload = {"error": call.output["error"]} if call.is_error else {"result": call.output}
                    replies.append(self.types.Part(function_response=self.types.FunctionResponse(
                        id=getattr(fc, "id", None), name=fc.name, response=payload)))
                contents.append(self.types.Content(role="user", parts=replies))
                continue

            answer = "".join(p.text for p in parts if getattr(p, "text", None) and not getattr(p, "thought", False))
            finish = getattr(candidate.finish_reason, "name", str(candidate.finish_reason or ""))
            if finish == "MAX_TOKENS":
                warnings.append("Answer truncated (max output tokens reached).")
            elif finish not in {"STOP", "", "None", "FINISH_REASON_UNSPECIFIED"}:
                warnings.append(f"Gemini stopped early (finish reason {finish}).")
            break
        else:
            warnings.append(f"Stopped after {self.settings.max_agent_steps} agent steps without a final answer.")
            answer = answer or "I could not complete this request within the step limit."

        if not answer.strip():
            answer = "No answer text was returned by the model."
            warnings.append("Empty model answer.")
        return finalize(answer, mode="gemini", model=self.model_name, simulated=False,
                        tool_calls=calls, store=self.store, playbook=self.playbook, ref=ref, warnings=warnings)
