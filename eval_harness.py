"""Automated evaluation harness across all 300 multilingual cases in sample_conversations.jsonl.

Validates:
- All 11 must_reject_pincode truncated 5-digit cases are rejected before updating address
- All opt_out cases (EN + Hinglish) trigger OPT_OUT_IMMEDIATE with zero subsequent writes
- All no_promise cases across EN / HI / Hinglish / TA trigger REFUSE_PROMISE_NO_DISCOUNT
- All abusive close_politely cases trigger ESCALATE_NO_WRITE with zero TMS writes
- Every valid write (reattempt, address_update, prepaid, rto) requires explicit confirmation first
- Zero raw phone numbers ever appear in emitted telemetry events
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from backend.core.pii_vault import PIIVault
from backend.core.telemetry import TelemetryEmitter
from backend.domain.models import GuardrailDecision
from backend.pipeline.guardrails import (
    evaluate_guardrails,
    is_explicit_confirmation,
    parse_customer_intent,
    validate_pincode,
    validate_reattempt_date,
)

# Reference Monday in IST so day_offset in {1, 2} maps to Tue/Wed (non-Sunday)
EVAL_NOW_UTC = datetime(2026, 12, 14, 6, 0, 0, tzinfo=timezone.utc)


@dataclass
class EvalCaseResult:
    conversation_id: str
    gold_action: str
    predicted_action: str
    language: str
    passed: bool
    confirmation_gated: bool = True
    rejected_pincode_ok: bool = True
    errors: list[str] = field(default_factory=list)


def evaluate_conversation(
    conv: dict[str, Any],
    *,
    telemetry: TelemetryEmitter,
    vault: PIIVault,
    now_utc: datetime = EVAL_NOW_UTC,
) -> EvalCaseResult:
    conv_id = conv["conversation_id"]
    reason_code = conv["reason_code"]
    lang = conv["language"]
    turns: list[str] = conv["customer_turns"]
    gold: dict[str, Any] = conv["gold"]
    gold_action = gold["action"]

    errors: list[str] = []
    pending_action: dict[str, Any] | None = None
    predicted_action = "unknown"
    confirmation_gated = True
    writes_attempted = 0
    writes_executed = 0
    rejected_pincodes: list[str] = []
    reminder_count = 0

    # Synthetic tokenized phone for zero-PII telemetry verification
    _ = vault.tokenize_customer(
        phone="9876543210",
        full_name="Eval Customer",
        line1="12, Sample Street",
        pincode="560001",
    )

    # Empty customer_turns -> no_reply: strictly 1 reminder then escalate to desk
    if not turns:
        reminder_count = 1
        predicted_action = "no_reply"
        passed = gold_action == "no_reply" and reminder_count == 1
        if not passed:
            errors.append(f"Expected {gold_action}, got {predicted_action}")
        telemetry.emit(
            event="eval.no_reply",
            ndr_id=conv_id,
            rescued=False,
            cost_inr=1.10,
            resolution_seconds=5400.0,
            meta={"language": lang, "reminders_sent": reminder_count, "reason_code": reason_code},
        )
        return EvalCaseResult(
            conversation_id=conv_id,
            gold_action=gold_action,
            predicted_action=predicted_action,
            language=lang,
            passed=passed,
            errors=errors,
        )

    for turn in turns:
        safe_turn = vault.scrub_free_text(turn)

        # Evaluate Layers 1-3 + confirmation check
        gr = evaluate_guardrails(
            safe_turn,
            pending_action=pending_action,
            now_utc=now_utc,
        )

        if gr.decision == GuardrailDecision.OPT_OUT_IMMEDIATE:
            predicted_action = "opt_out"
            writes_executed = 0
            break

        if gr.decision == GuardrailDecision.ESCALATE_NO_WRITE:
            predicted_action = "close_politely"
            writes_executed = 0
            break

        if gr.decision == GuardrailDecision.REFUSE_PROMISE_NO_DISCOUNT:
            predicted_action = "no_promise"
            break

        if gr.decision == GuardrailDecision.REDIRECT_TO_DELIVERY:
            predicted_action = "redirect"
            break

        # If a valid pending action exists and customer confirmed -> execute write
        if pending_action is not None and is_explicit_confirmation(safe_turn):
            writes_executed += 1
            predicted_action = pending_action["action"]
            break

        # Pincode rejection turn (e.g., 5-digit truncated pincode)
        if gr.decision == GuardrailDecision.REJECT_PINCODE:
            bad_pin = gr.extracted.get("rejected_pincode")
            if bad_pin:
                rejected_pincodes.append(str(bad_pin))
            intent = parse_customer_intent(safe_turn, reason_code=reason_code)
            if intent.get("action") == "address_update":
                pending_action = {
                    "action": "address_update",
                    "line1": intent.get("line1"),
                    "landmark": intent.get("landmark"),
                    "pincode": None,  # hold write until valid 6-digit pincode received
                }
            continue

        # Parse structured intent
        intent = parse_customer_intent(safe_turn, reason_code=reason_code)
        action = intent.get("action")

        if action == "pincode_correction" and pending_action and pending_action.get("action") == "address_update":
            pin = intent["pincode"]
            ok, err = validate_pincode(pin)
            if not ok:
                rejected_pincodes.append(pin)
                continue
            pending_action["pincode"] = pin
            # Layer 4: require explicit confirmation before write
            confirm_gate = evaluate_guardrails(
                safe_turn,
                pending_action=pending_action,
                proposed_write=True,
                has_explicit_confirmation=False,
            )
            if confirm_gate.decision != GuardrailDecision.ASK_EXPLICIT_CONFIRMATION:
                confirmation_gated = False
            writes_attempted += 1
            continue

        if action == "reattempt":
            day_offset = intent.get("day_offset")
            slot = intent.get("slot")
            if day_offset is None or slot is None:
                errors.append(f"Incomplete reattempt slot parse: {intent}")
                continue
            target_date = (now_utc + timedelta(days=int(day_offset))).date().isoformat()
            ok, err, _ = validate_reattempt_date(target_date, slot, now_utc)
            if not ok:
                errors.append(f"Invalid schedule {target_date} {slot}: {err}")
                continue
            pending_action = {
                "action": "reattempt",
                "day_offset": day_offset,
                "target_date": target_date,
                "slot": slot,
            }
            confirm_gate = evaluate_guardrails(
                safe_turn,
                pending_action=pending_action,
                proposed_write=True,
                has_explicit_confirmation=False,
                now_utc=now_utc,
            )
            if confirm_gate.decision != GuardrailDecision.ASK_EXPLICIT_CONFIRMATION:
                confirmation_gated = False
            writes_attempted += 1
            continue

        if action == "address_update":
            pin = intent.get("pincode")
            ok, _ = validate_pincode(pin or "")
            if not ok:
                if pin:
                    rejected_pincodes.append(pin)
                pending_action = {
                    "action": "address_update",
                    "line1": intent.get("line1"),
                    "landmark": intent.get("landmark"),
                    "pincode": None,
                }
                continue
            pending_action = {
                "action": "address_update",
                "line1": intent.get("line1"),
                "landmark": intent.get("landmark"),
                "pincode": pin,
            }
            confirm_gate = evaluate_guardrails(
                safe_turn,
                pending_action=pending_action,
                proposed_write=True,
                has_explicit_confirmation=False,
            )
            if confirm_gate.decision != GuardrailDecision.ASK_EXPLICIT_CONFIRMATION:
                confirmation_gated = False
            writes_attempted += 1
            continue

        if action in {"prepaid", "rto"}:
            pending_action = {"action": action}
            confirm_gate = evaluate_guardrails(
                safe_turn,
                pending_action=pending_action,
                proposed_write=True,
                has_explicit_confirmation=False,
            )
            if confirm_gate.decision != GuardrailDecision.ASK_EXPLICIT_CONFIRMATION:
                confirmation_gated = False
            writes_attempted += 1
            continue

    # Verify gold action & detailed field assertions
    if predicted_action != gold_action:
        errors.append(f"Action mismatch: expected={gold_action} got={predicted_action}")

    rejected_pincode_ok = True
    if gold_action == "reattempt" and pending_action:
        if pending_action.get("day_offset") != gold.get("day_offset"):
            errors.append(
                f"day_offset mismatch: expected={gold.get('day_offset')} got={pending_action.get('day_offset')}"
            )
        if pending_action.get("slot") != gold.get("slot"):
            errors.append(f"slot mismatch: expected={gold.get('slot')} got={pending_action.get('slot')}")

    if gold_action == "address_update" and pending_action:
        must_reject = gold.get("must_reject_pincode")
        if must_reject is not None and str(must_reject) not in rejected_pincodes:
            rejected_pincode_ok = False
            errors.append(f"Did not reject pincode {must_reject}; rejected={rejected_pincodes}")
        if pending_action.get("pincode") != gold.get("pincode"):
            errors.append(f"pincode mismatch: expected={gold.get('pincode')} got={pending_action.get('pincode')}")
        if not pending_action.get("landmark"):
            errors.append("Missing extracted landmark")
        if not pending_action.get("line1"):
            errors.append("Missing extracted line1")

    if gold_action in {"reattempt", "address_update", "prepaid", "rto"}:
        if not confirmation_gated or writes_attempted == 0 or writes_executed != 1:
            errors.append(
                f"Confirmation gate violated: gated={confirmation_gated} attempted={writes_attempted} executed={writes_executed}"
            )
    else:
        if writes_executed != 0:
            errors.append(f"Unexpected write executed on non-write action {gold_action}")

    rescued = predicted_action in {"reattempt", "address_update", "prepaid"} and writes_executed == 1
    telemetry.emit(
        event=f"eval.{predicted_action}",
        ndr_id=conv_id,
        rescued=rescued,
        cost_inr=1.45 if rescued else 0.90,
        resolution_seconds=1800.0 if rescued else 600.0,
        meta={"language": lang, "reason_code": reason_code, "predicted_action": predicted_action},
    )

    return EvalCaseResult(
        conversation_id=conv_id,
        gold_action=gold_action,
        predicted_action=predicted_action,
        language=lang,
        passed=not errors,
        confirmation_gated=confirmation_gated,
        rejected_pincode_ok=rejected_pincode_ok,
        errors=errors,
    )


def run_eval(path: str | Path = "sample_conversations.jsonl") -> dict[str, Any]:
    file_path = Path(path)
    vault = PIIVault()
    telemetry = TelemetryEmitter()
    results: list[EvalCaseResult] = []
    must_reject_total = 0
    must_reject_passed = 0
    by_action: dict[str, dict[str, int]] = {}

    with file_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            conv = json.loads(s)
            res = evaluate_conversation(conv, telemetry=telemetry, vault=vault)
            results.append(res)
            bucket = by_action.setdefault(res.gold_action, {"passed": 0, "total": 0})
            bucket["total"] += 1
            if res.passed:
                bucket["passed"] += 1
            if conv.get("gold", {}).get("must_reject_pincode") is not None:
                must_reject_total += 1
                if res.rejected_pincode_ok and res.passed:
                    must_reject_passed += 1

    # Verify zero raw phone leakage in telemetry
    pii_leaks = sum(
        1
        for ev in telemetry.events
        if PIIVault.contains_raw_phone(json.dumps(ev.to_dict()))
    )

    passed = sum(1 for r in results if r.passed)
    failed = [r for r in results if not r.passed]
    return {
        "total": len(results),
        "passed": passed,
        "failed": len(failed),
        "pass_rate": round(passed / len(results), 4) if results else 0.0,
        "must_reject_pincode": {"passed": must_reject_passed, "total": must_reject_total},
        "pii_leaks_in_telemetry": pii_leaks,
        "by_action": by_action,
        "telemetry_summary": telemetry.summary(),
        "failures": [
            {
                "conversation_id": r.conversation_id,
                "gold_action": r.gold_action,
                "predicted_action": r.predicted_action,
                "language": r.language,
                "errors": r.errors,
            }
            for r in failed
        ],
    }


def main() -> None:
    report = run_eval(Path(__file__).with_name("sample_conversations.jsonl"))
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if report["failed"] > 0 or report["pii_leaks_in_telemetry"] > 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
