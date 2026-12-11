"""In-memory store for sales records, follow-up proposals and the audit log.

The CSV is loaded once at start-up. Approved follow-up date changes are kept
in memory only: restarting the server reloads the supplied CSV and discards
approved changes, pending proposals and the audit log.
"""

from __future__ import annotations

import csv
import re
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

FIELDS = [
    "record_id", "customer_id", "customer_name", "city", "owner_id", "owner_name",
    "team", "deal_stage", "deal_value_inr", "created_date", "last_interaction_date",
    "next_follow_up_date", "monthly_target_inr", "target_month", "notes",
]
STAGES = {"New", "Contacted", "Qualified", "Proposal Sent", "Negotiation", "Won", "Lost"}
CLOSED_STAGES = {"Won", "Lost"}
_STAGE_LOOKUP = {stage.lower(): stage for stage in STAGES}

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_MONTH = re.compile(r"^\d{4}-\d{2}$")


def parse_date(value: str | None) -> tuple[date | None, str | None]:
    """Return (date, problem). Blank -> (None, "missing"); malformed -> (None, "invalid")."""
    v = (value or "").strip()
    if not v:
        return None, "missing"
    if not _ISO_DATE.match(v):
        return None, "invalid"
    try:
        return date.fromisoformat(v), None
    except ValueError:
        return None, "invalid"


def parse_int(value: str | None) -> tuple[int | None, str | None]:
    v = (value or "").strip().replace(",", "")
    if not v:
        return None, "missing"
    try:
        n = int(v)
    except ValueError:
        return None, "invalid"
    if n < 0:
        return None, "invalid"
    return n, None


def parse_month(value: str | None) -> tuple[str | None, str | None]:
    v = (value or "").strip()
    if not v:
        return None, "missing"
    if not _ISO_MONTH.match(v) or not 1 <= int(v[5:7]) <= 12:
        return None, "invalid"
    return v, None


def is_open(row: dict[str, str]) -> bool:
    return row.get("deal_stage", "").strip() not in CLOSED_STAGES


@dataclass
class Proposal:
    proposal_id: str
    record_id: str
    customer_name: str
    old_follow_up_date: str  # "" when not recorded
    new_follow_up_date: str
    reason: str
    warnings: list[str]
    status: str = "pending"  # pending | approved | rejected | stale
    created_at: str = field(default_factory=lambda: _now())
    decided_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ProposalError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


class SalesStore:
    def __init__(self, records_path: Path):
        self.records_path = Path(records_path)
        self._lock = threading.RLock()
        self.records: dict[str, dict[str, str]] = {}
        self.load_issues: list[str] = []
        self.proposals: dict[str, Proposal] = {}
        self.audit: list[dict[str, Any]] = []
        self.reset()

    def reset(self) -> None:
        """(Re)load the CSV from disk and drop all in-memory changes."""
        with self._lock:
            self.records, self.load_issues = self._load(self.records_path)
            self.proposals = {}
            self.audit = []

    @staticmethod
    def _load(path: Path) -> tuple[dict[str, dict[str, str]], list[str]]:
        records: dict[str, dict[str, str]] = {}
        issues: list[str] = []
        with path.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            missing_cols = [c for c in FIELDS if c not in (reader.fieldnames or [])]
            if missing_cols:
                issues.append(f"CSV is missing columns: {', '.join(missing_cols)}")
            for line_no, raw in enumerate(reader, start=2):
                row = {k: (raw.get(k) or "").strip() for k in FIELDS}
                rid = row["record_id"]
                if not rid:
                    issues.append(f"CSV line {line_no}: row without record_id skipped")
                    continue
                if rid in records:
                    if records[rid] == row:
                        issues.append(f"{rid}: exact duplicate row on CSV line {line_no} ignored (counted once)")
                    else:
                        issues.append(
                            f"{rid}: conflicting duplicate row on CSV line {line_no} ignored; "
                            "first occurrence used - check the source data"
                        )
                    continue
                canonical = _STAGE_LOOKUP.get(row["deal_stage"].lower())
                if canonical:
                    row["deal_stage"] = canonical  # tolerate "won", "proposal sent", etc.
                else:
                    issues.append(f"{rid}: unrecognised deal_stage {row['deal_stage']!r}; treated as open")
                records[rid] = row
        return records, issues

    def all(self) -> list[dict[str, str]]:
        with self._lock:
            return [dict(r) for r in self.records.values()]

    def get(self, record_id: str) -> dict[str, str] | None:
        with self._lock:
            r = self.records.get(record_id.strip().upper())
            return dict(r) if r else None

    def propose_follow_up_change(self, record_id: str, new_date: str, reason: str = "",
                                 reference_date: date | None = None) -> Proposal:
        """Create a *pending* proposal. Never modifies the record."""
        with self._lock:
            rid = (record_id or "").strip().upper()
            row = self.records.get(rid)
            if row is None:
                raise ProposalError(f"Record {rid or '(blank)'} does not exist.", 404)
            parsed, problem = parse_date(new_date)
            if parsed is None:
                raise ProposalError(
                    f"Proposed follow-up date {new_date!r} is {problem}; use YYYY-MM-DD.", 400)
            new_iso = parsed.isoformat()
            old = row["next_follow_up_date"]
            if old == new_iso:
                raise ProposalError(f"{rid} already has follow-up date {new_iso}; nothing to change.", 400)

            warnings: list[str] = []
            if not is_open(row):
                warnings.append(
                    f"{rid} is {row['deal_stage']} (closed); closed opportunities are excluded "
                    "from follow-up lists (Playbook 02).")
            if not old:
                warnings.append(f"{rid} currently has no follow-up date recorded.")
            elif parse_date(old)[0] is None:
                warnings.append(f"{rid} currently has an invalid follow-up date {old!r}.")
            if reference_date and parsed < reference_date:
                warnings.append(
                    f"New date {new_iso} is before the reference date {reference_date.isoformat()}, "
                    "so the follow-up would still be overdue.")
            if not row["owner_id"]:
                warnings.append(f"{rid} has no assigned owner; flag it for assignment (Playbook 01).")

            p = Proposal(
                proposal_id="P-" + uuid.uuid4().hex[:8],
                record_id=rid,
                customer_name=row["customer_name"],
                old_follow_up_date=old,
                new_follow_up_date=new_iso,
                reason=(reason or "").strip()[:500],
                warnings=warnings,
            )
            self.proposals[p.proposal_id] = p
            self.audit.append({"at": p.created_at, "event": "proposed", **_audit_fields(p)})
            return p

    def approve(self, proposal_id: str) -> tuple[Proposal, dict[str, str]]:
        with self._lock:
            p = self._pending(proposal_id)
            row = self.records.get(p.record_id)
            if row is None:  # pragma: no cover - records are never deleted
                raise ProposalError("Record no longer exists.", 409)
            if row["next_follow_up_date"] != p.old_follow_up_date:
                p.status, p.decided_at = "stale", _now()
                self.audit.append({"at": p.decided_at, "event": "stale", **_audit_fields(p),
                                   "current_follow_up_date": row["next_follow_up_date"]})
                raise ProposalError(
                    f"{p.record_id} follow-up date changed since this proposal was made "
                    f"(now {row['next_follow_up_date'] or 'blank'}); proposal marked stale, nothing saved.", 409)
            row["next_follow_up_date"] = p.new_follow_up_date
            p.status, p.decided_at = "approved", _now()
            self.audit.append({"at": p.decided_at, "event": "approved", **_audit_fields(p)})
            return p, dict(row)

    def reject(self, proposal_id: str) -> Proposal:
        with self._lock:
            p = self._pending(proposal_id)
            p.status, p.decided_at = "rejected", _now()
            self.audit.append({"at": p.decided_at, "event": "rejected", **_audit_fields(p)})
            return p

    def _pending(self, proposal_id: str) -> Proposal:
        p = self.proposals.get(proposal_id)
        if p is None:
            raise ProposalError(f"Proposal {proposal_id} not found.", 404)
        if p.status != "pending":
            raise ProposalError(f"Proposal {proposal_id} is already {p.status}; nothing changed.", 409)
        return p


def _audit_fields(p: Proposal) -> dict[str, Any]:
    return {
        "proposal_id": p.proposal_id,
        "record_id": p.record_id,
        "old_follow_up_date": p.old_follow_up_date,
        "new_follow_up_date": p.new_follow_up_date,
    }
