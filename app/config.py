"""Runtime configuration, read from environment variables (optionally via a .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DEFAULT_REFERENCE_DATE = date(2026, 12, 11)


@dataclass(frozen=True)
class Settings:
    provider: str  # "demo", "anthropic" or "gemini"
    anthropic_model: str
    anthropic_effort: str
    anthropic_fallbacks: bool
    max_agent_steps: int
    reference_date: date
    data_dir: Path
    gemini_model: str = "gemini-3.5-flash"
    gemini_api_key: str = ""

    @property
    def records_path(self) -> Path:
        return self.data_dir / "sales_records.csv"

    @property
    def playbook_path(self) -> Path:
        return self.data_dir / "sales_playbook.txt"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _secret(name: str) -> str:
    """Read a key from the environment, treating the .env.example placeholders as unset."""
    value = os.getenv(name, "").strip()
    return "" if not value or value.lower().startswith("your-") else value


def load_settings() -> Settings:
    provider = os.getenv("LLM_PROVIDER", "auto").strip().lower()
    if provider == "auto":
        if _secret("ANTHROPIC_API_KEY"):
            provider = "anthropic"
        elif _secret("GEMINI_API_KEY"):
            provider = "gemini"
        else:
            provider = "demo"
    if provider not in {"demo", "anthropic", "gemini"}:
        raise ValueError(f"LLM_PROVIDER must be 'demo', 'anthropic', 'gemini' or 'auto', got {provider!r}")

    ref = os.getenv("REFERENCE_DATE", "").strip()
    reference_date = date.fromisoformat(ref) if ref else DEFAULT_REFERENCE_DATE

    return Settings(
        provider=provider,
        anthropic_model=os.getenv("ANTHROPIC_MODEL", "claude-opus-5-5").strip(),
        anthropic_effort=os.getenv("ANTHROPIC_EFFORT", "medium").strip(),
        anthropic_fallbacks=_env_bool("ANTHROPIC_FALLBACKS", True),
        max_agent_steps=int(os.getenv("MAX_AGENT_STEPS", "8")),
        reference_date=reference_date,
        data_dir=Path(os.getenv("DATA_DIR", str(ROOT / "data"))),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash").strip(),
        gemini_api_key=_secret("GEMINI_API_KEY"),
    )
