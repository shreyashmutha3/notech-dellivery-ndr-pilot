"""In-memory repository implementing the clean persistence boundary for the pilot.

In production, swap this class for a Postgres + KMS vault implementation without
touching pipeline, orchestrator, or API routers.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from backend.core.pii_vault import PIIVault
from backend.core.telemetry import TelemetryEmitter
from backend.domain.models import AuditEvent, DLQEntry
from backend.domain.state_machine import NDRStateMachine

FORBIDDEN_AUDIT_KEYS = frozenset({"phone", "mobile", "address", "line1", "raw_address", "email"})


def _scrub_audit_value(val: Any) -> Any:
    if isinstance(val, str):
        return PIIVault.scrub_free_text(val)
    if isinstance(val, dict):
        return {
            k: _scrub_audit_value(v)
            for k, v in val.items()
            if str(k).lower() not in FORBIDDEN_AUDIT_KEYS
        }
    if isinstance(val, list):
        return [_scrub_audit_value(x) for x in val]
    return val


class PilotRepository:
    def __init__(self) -> None:
        self._dlq_lock = threading.RLock()
        self._audit_lock = threading.RLock()
        self._audit_seq = 0
        self._timelines: dict[str, list[AuditEvent]] = {}
        self._reversal_keys: dict[str, dict[str, Any]] = {}
        self.vault = PIIVault()
        self.state_machine = NDRStateMachine()
        self.telemetry = TelemetryEmitter()
        self.dlq: list[DLQEntry] = []

    def add_dlq(self, entry: DLQEntry) -> None:
        with self._dlq_lock:
            self.dlq.append(entry)

    def list_dlq(self) -> list[dict[str, Any]]:
        with self._dlq_lock:
            return [d.to_dict() for d in self.dlq]

    def dlq_count(self) -> int:
        with self._dlq_lock:
            return len(self.dlq)

    def append_audit(
        self,
        *,
        ndr_id: str,
        event_type: str,
        actor: str,
        lock_version: int | None = None,
        idempotency_key: str | None = None,
        attempt_count: int | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> AuditEvent:
        """Append an immutable, zero-PII audit event to the per-NDR timeline."""
        safe_details = _scrub_audit_value(details or {})
        with self._audit_lock:
            self._audit_seq += 1
            ev = AuditEvent(
                seq=self._audit_seq,
                ts_utc=datetime.now(timezone.utc).isoformat(),
                ndr_id=ndr_id,
                event_type=event_type,
                actor=actor,
                lock_version=lock_version,
                idempotency_key=idempotency_key,
                attempt_count=attempt_count,
                status_code=status_code,
                details=safe_details,
            )
            self._timelines.setdefault(ndr_id, []).append(ev)
            return ev

    def get_timeline(self, ndr_id: str) -> list[dict[str, Any]]:
        with self._audit_lock:
            return [ev.to_dict() for ev in self._timelines.get(ndr_id, [])]

    def get_reversal(self, idem_key: str) -> dict[str, Any] | None:
        with self._audit_lock:
            rec = self._reversal_keys.get(idem_key)
            return dict(rec) if rec is not None else None

    def record_reversal(self, idem_key: str, payload: dict[str, Any]) -> None:
        with self._audit_lock:
            self._reversal_keys[idem_key] = dict(payload)
