from __future__ import annotations

import csv
import shutil
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import ROOT, Settings
from app.data_store import FIELDS, SalesStore
from app.main import create_app
from app.playbook import Playbook

DATA = ROOT / "data"
REF = date(2026, 12, 11)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # Work on a copy so nothing can touch the supplied files.
    for f in ("sales_records.csv", "sales_playbook.txt", "data_dictionary.txt"):
        shutil.copy(DATA / f, tmp_path / f)
    return Settings(provider="demo", anthropic_model="claude-opus-5-5", anthropic_effort="medium",
                    anthropic_fallbacks=True, max_agent_steps=8, reference_date=REF, data_dir=tmp_path)


@pytest.fixture
def store(settings: Settings) -> SalesStore:
    return SalesStore(settings.records_path)


@pytest.fixture
def playbook(settings: Settings) -> Playbook:
    return Playbook(settings.playbook_path)


@pytest.fixture
def client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings))


def base_row(**overrides: str) -> dict[str, str]:
    row = {
        "record_id": "X-1", "customer_id": "C-900", "customer_name": "Test Co", "city": "Pune",
        "owner_id": "S09", "owner_name": "Test Owner", "team": "West", "deal_stage": "Contacted",
        "deal_value_inr": "100000", "created_date": "2026-10-01", "last_interaction_date": "2026-12-02",
        "next_follow_up_date": "2026-12-05", "monthly_target_inr": "1000000", "target_month": "2026-12",
        "notes": "",
    }
    row.update(overrides)
    return row


@pytest.fixture
def make_store(tmp_path: Path):
    """Build a SalesStore from custom rows (for data edge cases)."""

    def _make(rows: list[dict[str, str]]) -> SalesStore:
        path = tmp_path / "custom.csv"
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(rows)
        return SalesStore(path)

    return _make


@pytest.fixture
def settings_for(settings: Settings):
    def _for(store: SalesStore) -> Settings:
        return replace(settings, data_dir=store.records_path.parent)

    return _for
