"""NDR State Machine enforcing 30-min SLA, hard 1-reminder cap, permanent OPT_OUT,
and optimistic lock_version human takeover fencing.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from backend.domain.models import (
    NDRRecordState,
    NDRState,
    NormalizedNDREvent,
    TakeoverConflictError,
)


class NDRStateMachine:
    """Thread-safe state machine keyed by ndr_id (deduped against ndr_id + attempt_no)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.records: dict[str, NDRRecordState] = {}
        self.seen_keys: set[str] = set()  # ndr_id:attempt_no dedup set
        self.seen_awb_attempts: dict[str, str] = {}  # awb:attempt_no -> ndr_id dedup map
        self.opted_out_phones: set[str] = set()  # keyed by phone_hash (zero raw PII)

    def upsert_event(self, event: NormalizedNDREvent) -> tuple[NDRRecordState, bool]:
        """Insert event if (ndr_id, attempt_no) and (awb, attempt_no) are new; return (record_state, is_new)."""
        with self._lock:
            if event.ndr_key in self.seen_keys:
                return self.records[event.ndr_id], False
            awb_key = f"{event.awb}:{event.attempt_no}"
            existing_ndr_for_awb = self.seen_awb_attempts.get(awb_key)
            if existing_ndr_for_awb is not None:
                return self.records[existing_ndr_for_awb], False
            existing = self.records.get(event.ndr_id)
            if existing is not None and event.attempt_no <= existing.event.attempt_no:
                return existing, False
            rec = NDRRecordState(event=event)
            if event.phone_hash in self.opted_out_phones:
                rec.opted_out = True
                rec.state = NDRState.OPTED_OUT
            self.records[event.ndr_id] = rec
            self.seen_keys.add(event.ndr_key)
            self.seen_awb_attempts[awb_key] = event.ndr_id
            return rec, True

    def get(self, ndr_id: str) -> NDRRecordState | None:
        with self._lock:
            return self.records.get(ndr_id)

    def mark_first_outbound(self, ndr_id: str, now_utc: datetime | None = None) -> NDRRecordState:
        now = now_utc or datetime.now(timezone.utc)
        with self._lock:
            rec = self.records[ndr_id]
            if rec.opted_out:
                raise PermissionError("Cannot send outbound message to opted-out customer")
            if rec.first_outbound_at is None:
                rec.first_outbound_at = now.isoformat()
                rec.state = NDRState.OUTBOUND_SENT
                rec.cost_inr += 0.65  # utility template estimate (INR)
            return rec

    def send_reminder(self, ndr_id: str) -> bool:
        """Enforce HARD cap of at most 1 reminder; escalate to desk after cap."""
        with self._lock:
            rec = self.records[ndr_id]
            if rec.opted_out or rec.owner_type != "AI":
                return False
            if rec.state in {
                NDRState.RESOLVED,
                NDRState.CLOSED_POLITELY,
                NDRState.OPTED_OUT,
                NDRState.ESCALATED_DESK,
            }:
                return False
            if rec.reminders_sent >= 1:
                rec.state = NDRState.ESCALATED_DESK
                return False
            rec.reminders_sent += 1
            rec.state = NDRState.REMINDER_SENT
            rec.cost_inr += 0.45
            return True

    def trigger_opt_out(self, ndr_id: str, *, reason: str = "STOP") -> NDRRecordState:
        with self._lock:
            rec = self.records[ndr_id]
            rec.opted_out = True
            rec.state = NDRState.OPTED_OUT
            rec.pending_action = None
            rec.lock_version += 1
            self.opted_out_phones.add(rec.event.phone_hash)
            rec.transcript.append(
                {
                    "role": "system",
                    "text": f"OPT_OUT_ENFORCED ({reason})",
                    "ts_utc": datetime.now(timezone.utc).isoformat(),
                }
            )
            return rec

    def can_ai_write(self, ndr_id: str, expected_lock_version: int) -> bool:
        with self._lock:
            rec = self.records[ndr_id]
            return (
                not rec.opted_out
                and rec.owner_type == "AI"
                and rec.lock_version == expected_lock_version
                and rec.state not in {NDRState.OPTED_OUT, NDRState.CLOSED_POLITELY}
            )

    def acquire_takeover(self, ndr_id: str, *, agent_id: str, expected_lock_version: int) -> NDRRecordState:
        with self._lock:
            rec = self.records.get(ndr_id)
            if rec is None:
                raise KeyError(ndr_id)
            if rec.lock_version != expected_lock_version:
                raise TakeoverConflictError(
                    f"Stale lock_version: expected {expected_lock_version}, current {rec.lock_version}"
                )
            rec.owner_type = "HUMAN"
            rec.owner_agent_id = agent_id
            rec.lock_version += 1
            if not rec.opted_out and rec.state not in {NDRState.RESOLVED, NDRState.CLOSED_POLITELY}:
                rec.state = NDRState.HUMAN_TAKEOVER
            return rec

    def release_takeover(self, ndr_id: str, *, agent_id: str, expected_lock_version: int) -> NDRRecordState:
        with self._lock:
            rec = self.records.get(ndr_id)
            if rec is None:
                raise KeyError(ndr_id)
            if rec.opted_out:
                raise PermissionError("Cannot release an opted-out thread back to AI")
            if rec.lock_version != expected_lock_version:
                raise TakeoverConflictError(
                    f"Stale lock_version: expected {expected_lock_version}, current {rec.lock_version}"
                )
            rec.owner_type = "AI"
            rec.owner_agent_id = None
            rec.lock_version += 1
            if rec.state == NDRState.HUMAN_TAKEOVER:
                rec.state = NDRState.OUTBOUND_SENT
            return rec

    def sla_status(self, rec: NDRRecordState, now_utc: datetime | None = None) -> str:
        now = now_utc or datetime.now(timezone.utc)
        deadline = datetime.fromisoformat(rec.event.sla_deadline_utc.replace("Z", "+00:00"))
        if rec.first_outbound_at is not None:
            sent_dt = datetime.fromisoformat(rec.first_outbound_at.replace("Z", "+00:00"))
            return "MET" if sent_dt <= deadline else "BREACHED"
        remaining_sec = (deadline - now).total_seconds()
        if remaining_sec < 0:
            return "BREACHED"
        if remaining_sec <= 600:
            return "AT_RISK"
        return "ON_TRACK"

    def queue_snapshot(self, now_utc: datetime | None = None) -> list[dict[str, Any]]:
        now = now_utc or datetime.now(timezone.utc)
        with self._lock:
            items = []
            for rec in self.records.values():
                items.append(
                    {
                        "ndr_id": rec.event.ndr_id,
                        "brand": rec.event.brand,
                        "city": rec.event.city,
                        "reason_code": rec.event.reason_code,
                        "attempt_no": rec.event.attempt_no,
                        "cod_amount_inr": rec.event.cod_amount_inr,
                        "effective_language": rec.effective_language,
                        "state": rec.state.value,
                        "sla_status": self.sla_status(rec, now),
                        "sla_deadline_utc": rec.event.sla_deadline_utc,
                        "attempted_at_utc": rec.event.attempted_at_utc,
                        "needs_address_hygiene": rec.event.address_hygiene.needs_address_hygiene,
                        "hygiene_flags": list(rec.event.address_hygiene.flags),
                        "reminders_sent": rec.reminders_sent,
                        "opted_out": rec.opted_out,
                        "owner_type": rec.owner_type,
                        "owner_agent_id": rec.owner_agent_id,
                        "lock_version": rec.lock_version,
                        "resolution_action": rec.resolution_action,
                        "reversal_flagged": rec.reversal_flagged,
                    }
                )
        priority_rank = {"BREACHED": 0, "AT_RISK": 1, "ON_TRACK": 2, "MET": 3}
        items.sort(
            key=lambda x: (
                0 if x["state"] == NDRState.ESCALATED_DESK.value else 1,
                priority_rank.get(x["sla_status"], 4),
                -int(x["attempt_no"]),
                x["ndr_id"],
            )
        )
        return items
