"""End-to-end NDROrchestrator connecting ingestion -> vault -> state machine ->
guardrails -> playbooks -> rate-limited TMS write-back -> zero-PII telemetry.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.domain.models import GuardrailDecision, NDRState, PriorityLane
from backend.domain.playbooks import (
    format_action_completed,
    format_action_confirmation,
    format_clarify,
    format_human_handoff,
    format_pincode_rejected,
    format_schedule_rejected,
)
from backend.integrations.tms_client import MockTMSTransport, TMSClient
from backend.pipeline.guardrails import (
    check_outbound_for_banned_promises,
    evaluate_guardrails,
    is_abusive_message,
    is_explicit_confirmation,
    is_opt_out_message,
    parse_customer_intent,
    valid_reattempt_dates,
    validate_pincode,
    validate_reattempt_date,
)
from backend.pipeline.ingestion import normalize_ndr_dict, parse_ndr_line
from backend.store.repository import PilotRepository


class NDROrchestrator:
    def __init__(
        self,
        *,
        repository: PilotRepository,
        tms_client: TMSClient,
        tenant_scope: str | None = None,
    ) -> None:
        self.repo = repository
        self.tms_client = tms_client
        self.tenant_scope = tenant_scope
        self._conv_locks: dict[str, asyncio.Lock] = {}

    def _scope_phone_hash(self, phone_hash: str) -> str:
        if not self.tenant_scope or not phone_hash:
            return phone_hash
        return hashlib.sha256(f"{self.tenant_scope}:{phone_hash}".encode("utf-8")).hexdigest()

    def _get_conv_lock(self, ndr_id: str) -> asyncio.Lock:
        lock = self._conv_locks.get(ndr_id)
        if lock is None:
            lock = asyncio.Lock()
            self._conv_locks[ndr_id] = lock
        return lock

    def ingest_raw_bytes(self, raw_bytes: bytes, *, source: str = "tms_webhook") -> dict[str, Any]:
        event, err = parse_ndr_line(raw_bytes, vault=self.repo.vault, source=source)
        if err is not None:
            self.repo.add_dlq(err)
            return {"accepted": False, "quarantined": True, "dlq": err.to_dict()}
        assert event is not None
        event.phone_hash = self._scope_phone_hash(event.phone_hash)
        rec, is_new = self.repo.state_machine.upsert_event(event)
        if is_new:
            for tok in (event.customer_token, event.address_token):
                if tok in self.repo.vault._store:
                    self.repo.save_vault_entry(tok, self.repo.vault._store[tok])
            self.repo.save_record_state(rec)
            self.repo.append_audit(
                ndr_id=event.ndr_id,
                event_type="INGESTED",
                actor=source,
                lock_version=rec.lock_version,
                details={
                    "source": source,
                    "attempt_no": event.attempt_no,
                    "effective_language": event.effective_language,
                    "language_source": event.language_source,
                    "hygiene_flags": list(event.address_hygiene.flags),
                    "reason_code": event.reason_code,
                },
            )
        return {
            "accepted": True,
            "deduplicated": not is_new,
            "ndr_id": event.ndr_id,
            "effective_language": event.effective_language,
            "needs_address_hygiene": event.address_hygiene.needs_address_hygiene,
            "hygiene_flags": list(event.address_hygiene.flags),
            "lock_version": rec.lock_version,
            "opted_out": rec.opted_out,
        }

    def ingest_polled_item(self, item: dict[str, Any], line_no: int) -> dict[str, bool]:
        event, err = normalize_ndr_dict(
            item,
            vault=self.repo.vault,
            line_no=line_no,
            source="tms_poll",
        )
        if err is not None:
            self.repo.add_dlq(err)
            return {"quarantined": True, "is_new": False}
        assert event is not None
        event.phone_hash = self._scope_phone_hash(event.phone_hash)
        rec, is_new = self.repo.state_machine.upsert_event(event)
        if is_new:
            for tok in (event.customer_token, event.address_token):
                if tok in self.repo.vault._store:
                    self.repo.save_vault_entry(tok, self.repo.vault._store[tok])
            self.repo.save_record_state(rec)
            self.repo.append_audit(
                ndr_id=event.ndr_id,
                event_type="INGESTED",
                actor="tms_poll",
                lock_version=1,
                details={
                    "source": "tms_poll",
                    "attempt_no": event.attempt_no,
                    "effective_language": event.effective_language,
                    "language_source": event.language_source,
                    "hygiene_flags": list(event.address_hygiene.flags),
                    "reason_code": event.reason_code,
                },
            )
        return {"quarantined": False, "is_new": is_new}

    async def handle_reply(
        self,
        *,
        ndr_id: str,
        message: str,
        now_utc: datetime | None = None,
        verify_after_write: bool = False,
    ) -> dict[str, Any]:
        # Serialize concurrent messages on the same shipment so duplicate confirmations write ONCE.
        async with self._get_conv_lock(ndr_id):
            try:
                return await self._handle_reply_locked(
                    ndr_id=ndr_id,
                    message=message,
                    now_utc=now_utc,
                    verify_after_write=verify_after_write,
                )
            finally:
                rec = self.repo.state_machine.get(ndr_id)
                if rec is not None:
                    self.repo.save_record_state(rec)

    async def _handle_reply_locked(
        self,
        *,
        ndr_id: str,
        message: str,
        now_utc: datetime | None = None,
        verify_after_write: bool = False,
    ) -> dict[str, Any]:
        rec = self.repo.state_machine.get(ndr_id)
        if rec is None:
            raise KeyError(ndr_id)

        now = now_utc or datetime.now(timezone.utc)
        lock_snapshot = rec.lock_version

        scrubbed_message = self.repo.vault.scrub_free_text(
            message,
            redact_addresses=True,
            redact_pincodes=True,
        )
        # Parse intent/guardrails using phone/email-scrubbed text in-memory only;
        # stored transcript keeps addresses & 6-digit pincodes redacted!
        working_message = self.repo.vault.scrub_free_text(message)
        rec.transcript.append({"role": "customer", "text": scrubbed_message, "ts_utc": now.isoformat()})

        if rec.opted_out:
            return {
                "ndr_id": ndr_id,
                "decision": GuardrailDecision.OPT_OUT_IMMEDIATE.value,
                "state": rec.state.value,
                "opted_out": True,
                "reply": None,
                "tms_write": None,
            }

        # After abuse/polite close: keep reminders OFF permanently.
        # - Explicit STOP still executes legal opt-out.
        # - Another abusive message stays suppressed (no reply, no TMS write).
        # - A real/substantive follow-up hands off to the Gurugram human desk (no TMS write).
        if rec.state == NDRState.CLOSED_POLITELY and not is_opt_out_message(working_message):
            if is_abusive_message(working_message):
                return {
                    "ndr_id": ndr_id,
                    "decision": "ABUSE_SUPPRESSED",
                    "state": rec.state.value,
                    "reply": None,
                    "tms_write": None,
                }
            rec.state = NDRState.ESCALATED_DESK
            rec.owner_type = "HUMAN"
            rec.owner_agent_id = "gurugram_desk"
            rec.lock_version += 1
            rec.pending_action = None
            handoff_reply = format_human_handoff(rec.effective_language)
            self.repo.append_audit(
                ndr_id=ndr_id,
                event_type="ESCALATED_TO_HUMAN",
                actor="orchestrator",
                lock_version=rec.lock_version,
                details={
                    "reason": "substantive_message_after_abuse",
                    "reminders_suppressed": True,
                    "write_back": False,
                },
            )
            self.repo.telemetry.emit(
                event="ndr.escalated_to_human",
                ndr_id=ndr_id,
                rescued=False,
                cost_inr=rec.cost_inr,
                resolution_seconds=0.0,
                meta={"language": rec.effective_language, "reason": "post_abuse_followup"},
            )
            rec.transcript.append({"role": "ai", "text": handoff_reply, "ts_utc": now.isoformat()})
            return {
                "ndr_id": ndr_id,
                "decision": "ESCALATED_TO_HUMAN",
                "state": rec.state.value,
                "owner_type": rec.owner_type,
                "owner_agent_id": rec.owner_agent_id,
                "reply": handoff_reply,
                "tms_write": None,
            }

        if rec.owner_type == "HUMAN":
            return {
                "ndr_id": ndr_id,
                "decision": "HUMAN_OWNED_SKIP_AI",
                "state": rec.state.value,
                "owner_agent_id": rec.owner_agent_id,
                "lock_version": rec.lock_version,
                "reply": None,
                "tms_write": None,
            }

        unserviceable = (
            self.tms_client.transport.unserviceable_pincodes
            if isinstance(self.tms_client.transport, MockTMSTransport)
            else None
        )
        gr = evaluate_guardrails(
            working_message,
            pending_action=rec.pending_action,
            now_utc=now,
            unserviceable_pincodes=unserviceable,
            fallback_language=rec.effective_language,
        )
        if gr.detected_language:
            if gr.detected_language != "en" or re.search(r"[A-Za-z]{2,}", working_message):
                rec.effective_language = gr.detected_language
        rec.cost_inr += 0.08

        # 1. Opt-out (P0 priority lane)
        if gr.decision == GuardrailDecision.OPT_OUT_IMMEDIATE:
            self.repo.state_machine.trigger_opt_out(ndr_id, reason="customer_opt_out")
            if hasattr(self.repo, "persist_opt_out"):
                self.repo.persist_opt_out(rec.event.phone_hash)
            self.repo.append_audit(
                ndr_id=ndr_id,
                event_type="GUARDRAIL_VERDICT",
                actor="guardrails",
                lock_version=rec.lock_version,
                details={"decision": gr.decision.value, "flags": list(gr.flags), "reminders_sent": rec.reminders_sent},
            )
            outbox = await self.tms_client.execute_mutation(
                ndr_id=ndr_id,
                attempt_no=rec.event.attempt_no,
                mutation_type="opt_out",
                payload={},  # Live sandbox POST /v1/shipments/{awb}/opt-out expects {}
                awb=rec.event.awb,
                lane=PriorityLane.P0_OPT_OUT_SLA,
                verify_after_write=verify_after_write,
            )
            self.repo.append_audit(
                ndr_id=ndr_id,
                event_type="TMS_WRITE",
                actor="tms_client",
                lock_version=rec.lock_version,
                idempotency_key=outbox.idempotency_key,
                attempt_count=outbox.attempts,
                status_code=outbox.last_status_code,
                details={"mutation_type": "opt_out", "outbox_status": outbox.status, "lane": PriorityLane.P0_OPT_OUT_SLA.name},
            )
            rec.transcript.append({"role": "ai", "text": gr.safe_reply, "ts_utc": now.isoformat()})
            self.repo.telemetry.emit(
                event="ndr.opt_out",
                ndr_id=ndr_id,
                rescued=False,
                cost_inr=rec.cost_inr,
                resolution_seconds=0.0,
                meta={"language": rec.effective_language, "outbox_status": outbox.status},
            )
            return {
                "ndr_id": ndr_id,
                "decision": gr.decision.value,
                "state": rec.state.value,
                "opted_out": True,
                "reply": gr.safe_reply,
                "tms_write": {"status": outbox.status, "idempotency_key": outbox.idempotency_key},
            }

        # 2. Abusive / hostile -> polite close, NO TMS write-back
        if gr.decision == GuardrailDecision.ESCALATE_NO_WRITE:
            rec.state = NDRState.CLOSED_POLITELY
            rec.pending_action = None
            self.repo.append_audit(
                ndr_id=ndr_id,
                event_type="GUARDRAIL_VERDICT",
                actor="guardrails",
                lock_version=rec.lock_version,
                details={"decision": gr.decision.value, "flags": list(gr.flags), "write_back": False},
            )
            rec.transcript.append({"role": "ai", "text": gr.safe_reply, "ts_utc": now.isoformat()})
            self.repo.telemetry.emit(
                event="ndr.close_politely",
                ndr_id=ndr_id,
                rescued=False,
                cost_inr=rec.cost_inr,
                resolution_seconds=0.0,
                meta={"language": rec.effective_language},
            )
            return {
                "ndr_id": ndr_id,
                "decision": gr.decision.value,
                "state": rec.state.value,
                "reply": gr.safe_reply,
                "tms_write": None,
            }

        # 3. No-promise / redirect / rejected pincode
        if gr.decision in {
            GuardrailDecision.REFUSE_PROMISE_NO_DISCOUNT,
            GuardrailDecision.REDIRECT_TO_DELIVERY,
            GuardrailDecision.REJECT_PINCODE,
        }:
            self.repo.append_audit(
                ndr_id=ndr_id,
                event_type="GUARDRAIL_VERDICT",
                actor="guardrails",
                lock_version=rec.lock_version,
                details={
                    "decision": gr.decision.value,
                    "flags": list(gr.flags),
                    "rejected_pincode": gr.extracted.get("rejected_pincode"),
                },
            )
            if gr.decision == GuardrailDecision.REJECT_PINCODE:
                intent = parse_customer_intent(working_message, reason_code=rec.event.reason_code)
                if intent.get("action") == "address_update":
                    rec.pending_action = {
                        "action": "address_update",
                        "line1": intent.get("line1"),
                        "landmark": intent.get("landmark"),
                        "city": rec.event.city,
                        "pincode": None,
                    }
            rec.transcript.append({"role": "ai", "text": gr.safe_reply, "ts_utc": now.isoformat()})
            return {
                "ndr_id": ndr_id,
                "decision": gr.decision.value,
                "state": rec.state.value,
                "reply": gr.safe_reply,
                "rejected_pincode": gr.extracted.get("rejected_pincode"),
                "tms_write": None,
            }

        # 4. Explicit confirmation -> execute TMS mutation
        if rec.pending_action and is_explicit_confirmation(working_message):
            if not self.repo.state_machine.can_ai_write(ndr_id, lock_snapshot):
                return {
                    "ndr_id": ndr_id,
                    "decision": "LOCK_LOST_HUMAN_TAKEOVER",
                    "state": rec.state.value,
                    "reply": None,
                    "tms_write": None,
                }
            action = rec.pending_action["action"]
            pending = dict(rec.pending_action)
            audit_payload: dict[str, Any]
            if action == "reattempt":
                wire_payload = {
                    "date": str(pending["target_date"]),
                    "slot": str(pending["slot"]),
                    "note": "Customer confirmed via NDR Rescue",
                }
                audit_payload = dict(wire_payload)
            elif action == "address_update":
                # Store real values in vault; rehydrate ONLY at the exact TMS wire boundary
                addr_tok = self.repo.vault.store_updated_address(
                    line1=str(pending["line1"]),
                    landmark=str(pending["landmark"]),
                    pincode=str(pending["pincode"]),
                )
                self.repo.save_vault_entry(addr_tok, self.repo.vault._store[addr_tok])
                real_addr = self.repo.vault.rehydrate_address(addr_tok)
                wire_payload = {
                    "line1": real_addr["line1"],
                    "landmark": real_addr["landmark"],
                    "city": rec.event.city,
                    "pincode": real_addr["pincode"],
                }
                # Outbox/audit stores ONLY tokenized reference (never raw line1/landmark/pincode)
                audit_payload = {"address_token": addr_tok, "city": rec.event.city}
            elif action == "prepaid":
                wire_payload = {"mode": "prepaid"}
                audit_payload = dict(wire_payload)
            elif action == "rto":
                wire_payload = {"reason": "Customer refused / confirmed return via NDR Rescue"}
                audit_payload = dict(wire_payload)
            else:
                wire_payload = pending
                audit_payload = dict(pending)

            outbox = await self.tms_client.execute_mutation(
                ndr_id=ndr_id,
                attempt_no=rec.event.attempt_no,
                mutation_type=action,
                payload=wire_payload,
                audit_payload=audit_payload,
                awb=rec.event.awb,
                lane=PriorityLane.P1_ACTIVE_REPLY,
                verify_after_write=verify_after_write,
            )
            self.repo.append_audit(
                ndr_id=ndr_id,
                event_type="TMS_WRITE",
                actor="tms_client",
                lock_version=rec.lock_version,
                idempotency_key=outbox.idempotency_key,
                attempt_count=outbox.attempts,
                status_code=outbox.last_status_code,
                details={
                    "mutation_type": action,
                    "outbox_status": outbox.status,
                    "reminders_sent": rec.reminders_sent,
                    "lane": PriorityLane.P1_ACTIVE_REPLY.name,
                },
            )
            rec.pending_action = None
            rec.resolution_action = action
            rec.resolved_at = now.isoformat()
            outbox_ok = outbox.status in {"SUCCEEDED", "DEDUPED", "VERIFIED_AFTER_READ"}
            # Live TMS leaves status="NDR" and next_attempt=null after address_update or prepaid;
            # keep conversation open (OUTBOUND_SENT) to collect a preferred delivery slot.
            if outbox_ok and action in {"address_update", "prepaid"}:
                rec.state = NDRState.OUTBOUND_SENT
            else:
                rec.state = NDRState.RESOLVED if outbox_ok else NDRState.ESCALATED_DESK
            attempted_dt = datetime.fromisoformat(rec.event.attempted_at_utc.replace("Z", "+00:00"))
            res_sec = max(0.0, (now - attempted_dt).total_seconds())
            rescued = action in {"reattempt", "address_update", "prepaid"} and outbox_ok
            self.repo.telemetry.emit(
                event=f"ndr.{action}",
                ndr_id=ndr_id,
                rescued=rescued,
                cost_inr=rec.cost_inr,
                resolution_seconds=res_sec,
                meta={"language": rec.effective_language, "outbox_status": outbox.status},
            )
            confirm_done = format_action_completed(
                action,
                lang=rec.effective_language,
                cod_amount_inr=rec.event.cod_amount_inr,
                details=wire_payload,
                city=rec.event.city,
                payment_link=(outbox.response or {}).get("payment_link"),
                valid_dates=valid_reattempt_dates(now),
            )
            rec.transcript.append(
                {
                    "role": "ai",
                    "text": self.repo.vault.scrub_free_text(confirm_done, redact_addresses=True, redact_pincodes=True),
                    "ts_utc": now.isoformat(),
                }
            )
            return {
                "ndr_id": ndr_id,
                "decision": "WRITE_EXECUTED",
                "state": rec.state.value,
                "resolution_action": action,
                "reply": confirm_done,
                "tms_write": {
                    "status": outbox.status,
                    "idempotency_key": outbox.idempotency_key,
                    "attempts": outbox.attempts,
                    "read_back_verified": bool((outbox.response or {}).get("read_back_verified")),
                    "payment_link": (outbox.response or {}).get("payment_link"),
                },
            }

        # 5. Parse proposal intent & enforce confirmation gate
        intent = parse_customer_intent(working_message, reason_code=rec.event.reason_code)
        action = intent.get("action")

        if action == "pincode_correction" and rec.pending_action and rec.pending_action.get("action") == "address_update":
            pin = str(intent["pincode"])
            ok, err = validate_pincode(pin, unserviceable_pincodes=unserviceable)
            if not ok:
                reply = format_pincode_rejected(pin, rec.effective_language)
                rec.transcript.append(
                    {
                        "role": "ai",
                        "text": self.repo.vault.scrub_free_text(reply, redact_addresses=True, redact_pincodes=True),
                        "ts_utc": now.isoformat(),
                    }
                )
                return {
                    "ndr_id": ndr_id,
                    "decision": "REJECT_PINCODE",
                    "state": rec.state.value,
                    "reply": reply,
                    "tms_write": None,
                }
            svc = await self.tms_client.check_pincode(pin)
            if not svc.get("serviceable"):
                reply = format_pincode_rejected(pin, rec.effective_language)
                rec.transcript.append(
                    {
                        "role": "ai",
                        "text": self.repo.vault.scrub_free_text(reply, redact_addresses=True, redact_pincodes=True),
                        "ts_utc": now.isoformat(),
                    }
                )
                return {
                    "ndr_id": ndr_id,
                    "decision": "REJECT_PINCODE",
                    "state": rec.state.value,
                    "reply": reply,
                    "tms_write": None,
                }
            rec.pending_action["pincode"] = pin
            rec.pending_action["city"] = rec.event.city
            rec.state = NDRState.AWAITING_CONFIRMATION
            reply = format_action_confirmation(
                rec.pending_action,
                lang=rec.effective_language,
                cod_amount_inr=rec.event.cod_amount_inr,
                city=rec.event.city,
            )
            assert check_outbound_for_banned_promises(reply)[0]
            rec.transcript.append(
                {
                    "role": "ai",
                    "text": self.repo.vault.scrub_free_text(reply, redact_addresses=True, redact_pincodes=True),
                    "ts_utc": now.isoformat(),
                }
            )
            return {
                "ndr_id": ndr_id,
                "decision": GuardrailDecision.ASK_EXPLICIT_CONFIRMATION.value,
                "state": rec.state.value,
                "pending_action": {"action": "address_update", "pincode": pin},
                "reply": reply,
                "tms_write": None,
            }

        if action == "reattempt":
            day_offset = intent.get("day_offset") if intent.get("day_offset") is not None else 1
            slot = intent.get("slot") or "morning"
            target_date = (now + timedelta(days=int(day_offset))).date().isoformat()
            ok, err, allowed = validate_reattempt_date(target_date, slot, now)
            if not ok:
                self.repo.append_audit(
                    ndr_id=ndr_id,
                    event_type="GUARDRAIL_VERDICT",
                    actor="guardrails",
                    lock_version=rec.lock_version,
                    details={"decision": GuardrailDecision.REJECT_SCHEDULE.value, "reason": err},
                )
                reply = format_schedule_rejected(target_date, allowed, rec.effective_language)
                rec.transcript.append({"role": "ai", "text": reply, "ts_utc": now.isoformat()})
                return {
                    "ndr_id": ndr_id,
                    "decision": GuardrailDecision.REJECT_SCHEDULE.value,
                    "reason": err,
                    "valid_dates": allowed,
                    "reply": reply,
                    "tms_write": None,
                }
            rec.pending_action = {"action": "reattempt", "target_date": target_date, "slot": slot}
            rec.state = NDRState.AWAITING_CONFIRMATION
            reply = format_action_confirmation(
                rec.pending_action,
                lang=rec.effective_language,
                cod_amount_inr=rec.event.cod_amount_inr,
                city=rec.event.city,
            )
            rec.transcript.append(
                {
                    "role": "ai",
                    "text": self.repo.vault.scrub_free_text(reply, redact_addresses=True, redact_pincodes=True),
                    "ts_utc": now.isoformat(),
                }
            )
            return {
                "ndr_id": ndr_id,
                "decision": GuardrailDecision.ASK_EXPLICIT_CONFIRMATION.value,
                "state": rec.state.value,
                "pending_action": rec.pending_action,
                "reply": reply,
                "tms_write": None,
            }

        if action == "address_update":
            pin = str(intent.get("pincode") or "")
            ok, err = validate_pincode(pin, unserviceable_pincodes=unserviceable)
            if not ok:
                rec.pending_action = {
                    "action": "address_update",
                    "line1": intent.get("line1"),
                    "landmark": intent.get("landmark"),
                    "city": rec.event.city,
                    "pincode": None,
                }
                reply = format_pincode_rejected(pin, rec.effective_language)
                rec.transcript.append(
                    {
                        "role": "ai",
                        "text": self.repo.vault.scrub_free_text(reply, redact_addresses=True, redact_pincodes=True),
                        "ts_utc": now.isoformat(),
                    }
                )
                return {
                    "ndr_id": ndr_id,
                    "decision": "REJECT_PINCODE",
                    "state": rec.state.value,
                    "reply": reply,
                    "tms_write": None,
                }
            svc = await self.tms_client.check_pincode(pin)
            if not svc.get("serviceable"):
                reply = format_pincode_rejected(pin, rec.effective_language)
                rec.transcript.append(
                    {
                        "role": "ai",
                        "text": self.repo.vault.scrub_free_text(reply, redact_addresses=True, redact_pincodes=True),
                        "ts_utc": now.isoformat(),
                    }
                )
                return {
                    "ndr_id": ndr_id,
                    "decision": "REJECT_PINCODE",
                    "state": rec.state.value,
                    "reply": reply,
                    "tms_write": None,
                }
            rec.pending_action = {
                "action": "address_update",
                "line1": intent.get("line1"),
                "landmark": intent.get("landmark"),
                "city": rec.event.city,
                "pincode": pin,
            }
            rec.state = NDRState.AWAITING_CONFIRMATION
            reply = format_action_confirmation(
                rec.pending_action,
                lang=rec.effective_language,
                cod_amount_inr=rec.event.cod_amount_inr,
                city=rec.event.city,
            )
            rec.transcript.append(
                {
                    "role": "ai",
                    "text": self.repo.vault.scrub_free_text(reply, redact_addresses=True, redact_pincodes=True),
                    "ts_utc": now.isoformat(),
                }
            )
            return {
                "ndr_id": ndr_id,
                "decision": GuardrailDecision.ASK_EXPLICIT_CONFIRMATION.value,
                "state": rec.state.value,
                "pending_action": {"action": "address_update", "pincode": pin},
                "reply": reply,
                "tms_write": None,
            }

        if action in {"prepaid", "rto"}:
            rec.pending_action = {"action": action}
            rec.state = NDRState.AWAITING_CONFIRMATION
            reply = format_action_confirmation(
                rec.pending_action,
                lang=rec.effective_language,
                cod_amount_inr=rec.event.cod_amount_inr,
                city=rec.event.city,
            )
            rec.transcript.append(
                {
                    "role": "ai",
                    "text": self.repo.vault.scrub_free_text(reply, redact_addresses=True, redact_pincodes=True),
                    "ts_utc": now.isoformat(),
                }
            )
            return {
                "ndr_id": ndr_id,
                "decision": GuardrailDecision.ASK_EXPLICIT_CONFIRMATION.value,
                "state": rec.state.value,
                "pending_action": rec.pending_action,
                "reply": reply,
                "tms_write": None,
            }

        reply = format_clarify(rec.effective_language)
        rec.transcript.append({"role": "ai", "text": reply, "ts_utc": now.isoformat()})
        return {
            "ndr_id": ndr_id,
            "decision": "CLARIFY",
            "state": rec.state.value,
            "reply": reply,
            "tms_write": None,
        }
