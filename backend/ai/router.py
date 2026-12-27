"""3-Tier AI Orchestrator Router behind deterministic guardrails and PIIVault:
- Tier 0 (< 2 ms): Deterministic guardrails short-circuits (opt-out, abuse, no-promise, bare pincode, exact intent)
- Tier 1 (local LLM): Ambiguous/mixed-script structured JSON extraction (accept only confidence >= 0.80,
                      re-validate every extracted date, slot, and pincode through guardrails.py)
- Tier 2 (RAG + safe fallback): Policy snippet retrieval for clarification/reassurance or desk escalation
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from backend.ai.local_llm import OllamaClient
from backend.ai.rag_store import PolicyRAGStore
from backend.core.pii_vault import PIIVault
from backend.domain.models import GuardrailDecision
from backend.pipeline.guardrails import (
    check_outbound_for_banned_promises,
    detect_script_language,
    evaluate_guardrails,
    is_explicit_confirmation,
    parse_customer_intent,
    valid_reattempt_dates,
    validate_pincode,
    validate_reattempt_date,
)

CONFIDENCE_THRESHOLD = 0.80


@dataclass
class AIRouteResult:
    ai_tier_used: str  # tier0 | tier1 | tier2
    decision: str
    reply: str | None
    extracted_intent: dict[str, Any] = field(default_factory=dict)
    rag_hit_ids: list[str] = field(default_factory=list)
    cache_hit: bool = False
    escalate_to_desk: bool = False
    latency_ms: float = 0.0
    confidence: float | None = None
    validation_errors: list[str] = field(default_factory=list)

    def to_telemetry_meta(self) -> dict[str, Any]:
        """Zero-PII telemetry fields for TelemetryEmitter."""
        return {
            "ai_tier_used": self.ai_tier_used,
            "rag_hit_ids": list(self.rag_hit_ids),
            "latency_ms": round(self.latency_ms, 3),
            "cache_hit": self.cache_hit,
            "escalate_to_desk": self.escalate_to_desk,
        }


class AIOrchestratorRouter:
    """Coordinates Tier 0 guardrails -> Tier 1 local Ollama -> Tier 2 zero-PII RAG fallback."""

    def __init__(
        self,
        *,
        llm_client: OllamaClient | None = None,
        rag_store: PolicyRAGStore | None = None,
        confidence_threshold: float = CONFIDENCE_THRESHOLD,
    ) -> None:
        self.llm = llm_client or OllamaClient()
        self.rag = rag_store or PolicyRAGStore()
        self.confidence_threshold = confidence_threshold

    async def route(
        self,
        *,
        message: str,
        reason_code: str,
        effective_language: str | None = None,
        pending_action: dict[str, Any] | None = None,
        now_utc: datetime | None = None,
        unserviceable_pincodes: set[str] | None = None,
    ) -> AIRouteResult:
        t0 = time.perf_counter()
        now = now_utc or datetime.now(timezone.utc)
        # Always scrub raw phone numbers/emails before any AI/RAG step
        safe_text = PIIVault.scrub_free_text(message)
        lang = effective_language or detect_script_language(safe_text)

        # ------------------------------------------------------------------
        # TIER 0: Deterministic Guardrails & Exact Intent Short-Circuit
        # ------------------------------------------------------------------
        gr = evaluate_guardrails(
            safe_text,
            pending_action=pending_action,
            now_utc=now,
            unserviceable_pincodes=unserviceable_pincodes,
        )
        if gr.detected_language:
            lang = gr.detected_language

        if gr.decision in {
            GuardrailDecision.OPT_OUT_IMMEDIATE,
            GuardrailDecision.ESCALATE_NO_WRITE,
            GuardrailDecision.REFUSE_PROMISE_NO_DISCOUNT,
            GuardrailDecision.REDIRECT_TO_DELIVERY,
            GuardrailDecision.REJECT_PINCODE,
            GuardrailDecision.REJECT_SCHEDULE,
        }:
            return AIRouteResult(
                ai_tier_used="tier0",
                decision=gr.decision.value,
                reply=gr.safe_reply,
                extracted_intent=dict(gr.extracted),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if pending_action is not None and is_explicit_confirmation(safe_text):
            return AIRouteResult(
                ai_tier_used="tier0",
                decision="CONFIRMED_WRITE",
                reply=None,
                extracted_intent=dict(pending_action),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        det_intent = parse_customer_intent(safe_text, reason_code=reason_code)
        if det_intent.get("action") == "pincode_correction":
            return AIRouteResult(
                ai_tier_used="tier0",
                decision="PINCODE_CORRECTION",
                reply=None,
                extracted_intent=det_intent,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )
        if det_intent.get("action") == "reattempt" and det_intent.get("day_offset") is not None and det_intent.get("slot"):
            return AIRouteResult(
                ai_tier_used="tier0",
                decision="EXACT_INTENT",
                reply=None,
                extracted_intent=det_intent,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )
        if det_intent.get("action") in {"prepaid", "rto"}:
            return AIRouteResult(
                ai_tier_used="tier0",
                decision="EXACT_INTENT",
                reply=None,
                extracted_intent=det_intent,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )
        if det_intent.get("action") == "address_update" and det_intent.get("pincode"):
            ok, _ = validate_pincode(str(det_intent["pincode"]), unserviceable_pincodes=unserviceable_pincodes)
            if ok:
                return AIRouteResult(
                    ai_tier_used="tier0",
                    decision="EXACT_INTENT",
                    reply=None,
                    extracted_intent=det_intent,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                )

        # ------------------------------------------------------------------
        # TIER 1: Local Ollama Structured JSON Extraction (confidence >= 0.80)
        # ------------------------------------------------------------------
        allowed_dates = valid_reattempt_dates(now)
        validation_errors: list[str] = []
        llm_out = await self.llm.extract_intent_json(
            tokenized_message=safe_text,
            reason_code=reason_code,
            effective_language=lang,
            valid_dates_ist=allowed_dates,
        )
        if llm_out is not None:
            try:
                conf = float(llm_out.get("confidence", 0.0))
            except (TypeError, ValueError):
                conf = 0.0
            llm_action = str(llm_out.get("action", "")).strip().lower()
            if conf >= self.confidence_threshold and llm_action in {
                "reattempt",
                "address_update",
                "prepaid",
                "rto",
            }:
                # Deterministically re-validate EVERY extracted date, slot, and pincode!
                if llm_action == "reattempt":
                    t_date = str(llm_out.get("target_date") or "")
                    slot = str(llm_out.get("slot") or "")
                    ok, err, _ = validate_reattempt_date(t_date, slot, now)
                    if ok:
                        return AIRouteResult(
                            ai_tier_used="tier1",
                            decision="ASK_EXPLICIT_CONFIRMATION",
                            reply=None,
                            extracted_intent={"action": "reattempt", "target_date": t_date, "slot": slot},
                            confidence=conf,
                            latency_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                    validation_errors.append(f"LLM_INVALID_SCHEDULE:{err}")
                elif llm_action == "address_update":
                    pin = str(llm_out.get("pincode") or "")
                    ok, err = validate_pincode(pin, unserviceable_pincodes=unserviceable_pincodes)
                    if ok:
                        return AIRouteResult(
                            ai_tier_used="tier1",
                            decision="ASK_EXPLICIT_CONFIRMATION",
                            reply=None,
                            extracted_intent={"action": "address_update", "pincode": pin},
                            confidence=conf,
                            latency_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                    validation_errors.append(f"LLM_INVALID_PINCODE:{err}")
                else:
                    return AIRouteResult(
                        ai_tier_used="tier1",
                        decision="ASK_EXPLICIT_CONFIRMATION",
                        reply=None,
                        extracted_intent={"action": llm_action},
                        confidence=conf,
                        latency_ms=(time.perf_counter() - t0) * 1000.0,
                    )
            else:
                validation_errors.append(f"LLM_LOW_CONFIDENCE_OR_ACTION:{conf}:{llm_action}")

        # ------------------------------------------------------------------
        # TIER 2: Zero-PII Policy RAG + Safe Clarification / Desk Escalation
        # ------------------------------------------------------------------
        intent_hint = str(det_intent.get("action") or "")
        if intent_hint == "unknown":
            intent_hint = {
                "COD_NOT_READY": "prepaid",
                "ADDRESS_ISSUE": "address_update",
                "CUSTOMER_REFUSED": "rto",
                "FUTURE_DELIVERY_REQUESTED": "reattempt",
            }.get(reason_code, "reattempt")

        hits, cache_hit = self.rag.retrieve(
            query=safe_text,
            reason_code=reason_code,
            language=lang,
            intent=intent_hint,
            top_k=2,
        )
        safe_reply = hits[0].text if hits else "Please let us know how you'd like to proceed, or we will connect our Gurugram desk."
        ok_reply, _ = check_outbound_for_banned_promises(safe_reply)
        if not ok_reply:
            safe_reply = "I'll escalate this thread to our Gurugram support desk to assist you safely."

        return AIRouteResult(
            ai_tier_used="tier2",
            decision="RAG_CLARIFY_OR_ESCALATE",
            reply=safe_reply,
            rag_hit_ids=[h.doc_id for h in hits],
            cache_hit=cache_hit,
            escalate_to_desk=bool(validation_errors) or not hits,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            validation_errors=validation_errors,
        )
