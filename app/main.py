"""FastAPI backend: question answering, evidence, and approval-gated follow-up date changes."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent.anthropic_agent import AnthropicAgent
from .agent.demo_agent import DemoAgent
from .config import ROOT, Settings, load_settings
from .data_store import ProposalError, SalesStore
from .playbook import Playbook
from .tools import record_view

log = logging.getLogger("sales_agent")


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    history: list[dict[str, str]] = Field(default_factory=list, max_length=12)


class ProposalRequest(BaseModel):
    record_id: str
    new_date: str
    reason: str = ""


def _build_agent(settings: Settings, store: SalesStore, playbook: Playbook) -> Any:
    if settings.provider == "anthropic":
        return AnthropicAgent(settings, store, playbook)
    if settings.provider == "gemini":
        from .agent.gemini_agent import GeminiAgent

        return GeminiAgent(settings, store, playbook)
    return DemoAgent(settings, store, playbook)


def create_app(settings: Settings | None = None, agent: Any | None = None) -> FastAPI:
    settings = settings or load_settings()
    store = SalesStore(settings.records_path)
    playbook = Playbook(settings.playbook_path)
    if agent is None:
        agent = _build_agent(settings, store, playbook)

    app = FastAPI(title="Sales Operations AI Agent")
    app.state.settings, app.state.store, app.state.playbook, app.state.agent = settings, store, playbook, agent

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "mode": settings.provider,
            "simulated": settings.provider == "demo",
            "model": agent.model_name,
            "reference_date": settings.reference_date.isoformat(),
            "record_count": len(store.records),
            "load_issues": store.load_issues,
            "storage": "in-memory; restart reloads data/sales_records.csv and discards approved changes",
        }

    @app.post("/api/ask")
    def ask(req: AskRequest) -> dict[str, Any]:
        try:
            result = agent.ask(req.question, req.history)
        except Exception as e:  # surface provider errors (bad key, rate limit, network) to the UI
            log.exception("agent failed")
            raise HTTPException(502, f"Agent error ({type(e).__name__}): {e}. "
                                     "Check the model configuration, or set LLM_PROVIDER=demo.") from e
        return result.to_dict()

    @app.get("/api/records")
    def records(ids: str | None = None) -> dict[str, Any]:
        rows = store.all()
        if ids:
            wanted = {i.strip().upper() for i in ids.split(",")}
            rows = [r for r in rows if r["record_id"] in wanted]
        return {"reference_date": settings.reference_date.isoformat(),
                "records": [record_view(r, settings.reference_date) for r in rows]}

    @app.get("/api/records/{record_id}")
    def record(record_id: str) -> dict[str, Any]:
        r = store.get(record_id)
        if r is None:
            raise HTTPException(404, f"Record {record_id} not found")
        return record_view(r, settings.reference_date)

    @app.get("/api/customers")
    def customers() -> list[dict[str, str]]:
        seen: dict[str, str] = {}
        for r in store.all():
            seen.setdefault(r["customer_id"], r["customer_name"])
        return [{"customer_id": k, "customer_name": v} for k, v in sorted(seen.items())]

    @app.get("/api/playbook")
    def get_playbook() -> list[dict[str, str]]:
        return [s.to_dict() for s in playbook.sections.values()]

    # Approval-gated follow-up date changes
    @app.get("/api/proposals")
    def proposals(status: str | None = None) -> list[dict[str, Any]]:
        return [p.to_dict() for p in store.proposals.values() if not status or p.status == status]

    @app.post("/api/proposals", status_code=201)
    def create_proposal(req: ProposalRequest) -> dict[str, Any]:
        try:
            p = store.propose_follow_up_change(req.record_id, req.new_date, req.reason,
                                               reference_date=settings.reference_date)
        except ProposalError as e:
            raise HTTPException(e.status_code, str(e)) from e
        return p.to_dict()

    @app.post("/api/proposals/{proposal_id}/approve")
    def approve(proposal_id: str) -> dict[str, Any]:
        try:
            p, row = store.approve(proposal_id)
        except ProposalError as e:
            raise HTTPException(e.status_code, str(e)) from e
        return {"proposal": p.to_dict(), "record": record_view(row, settings.reference_date)}

    @app.post("/api/proposals/{proposal_id}/reject")
    def reject(proposal_id: str) -> dict[str, Any]:
        try:
            p = store.reject(proposal_id)
        except ProposalError as e:
            raise HTTPException(e.status_code, str(e)) from e
        row = store.get(p.record_id)
        return {"proposal": p.to_dict(), "record": record_view(row, settings.reference_date) if row else None}

    @app.get("/api/audit")
    def audit() -> list[dict[str, Any]]:
        return list(store.audit)

    @app.post("/api/reset")
    def reset() -> dict[str, Any]:
        """Reload the CSV, discarding approved changes, proposals and the audit log (demo convenience)."""
        store.reset()
        return {"status": "reloaded", "record_count": len(store.records)}

    static_dir = Path(ROOT) / "static"
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(static_dir / "index.html")

    return app


app = create_app()
