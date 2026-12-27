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
from backend.domain.models import AuditEvent, DLQEntry, OutboxEntry, PriorityLane
from backend.domain.state_machine import NDRStateMachine

FORBIDDEN_AUDIT_KEYS = frozenset({"phone", "mobile", "address", "line1", "landmark", "raw_address", "email", "pincode"})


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
        self._outbox_records: dict[str, OutboxEntry] = {}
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

    def save_outbox(self, entry: OutboxEntry) -> None:
        """Persist intended write state (scrubbed payload + encrypted wire payload) BEFORE sending."""
        safe_payload = _scrub_audit_value(entry.payload)
        safe_entry = OutboxEntry(
            idempotency_key=entry.idempotency_key,
            ndr_id=entry.ndr_id,
            attempt_no=entry.attempt_no,
            mutation_type=entry.mutation_type,
            payload=safe_payload,
            lane=entry.lane,
            awb=entry.awb,
            wire_payload_encrypted=entry.wire_payload_encrypted,
            status=entry.status,
            attempts=entry.attempts,
            last_status_code=entry.last_status_code,
            last_error=entry.last_error,
            response=_scrub_audit_value(entry.response) if entry.response is not None else None,
            updated_at=entry.updated_at,
        )
        with self._audit_lock:
            self._outbox_records[entry.idempotency_key] = safe_entry

    def get_outbox(self, idempotency_key: str) -> OutboxEntry | None:
        with self._audit_lock:
            return self._outbox_records.get(idempotency_key)

    def list_outbox(self) -> list[OutboxEntry]:
        with self._audit_lock:
            return list(self._outbox_records.values())

    def list_pending_outbox(self) -> list[OutboxEntry]:
        with self._audit_lock:
            return [e for e in self._outbox_records.values() if e.status == "PENDING"]

    # Optional persistent hooks (overridden by PostgresPilotRepository)
    def save_vault_entry(self, token: str, data: dict[str, str]) -> None:
        return None

    def save_record_state(self, rec: Any) -> None:
        return None

    def save_eval_conversation(
        self,
        *,
        conversation_id: str,
        key_hash: str,
        ndr_id: str,
        awb: str,
        base_url: str,
        api_key: str | None = None,
    ) -> None:
        return None

    def get_eval_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        return None
