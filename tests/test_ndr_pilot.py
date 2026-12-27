"""Comprehensive pytest suite for the Dellivery NDR Rescue Pilot."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.core.config import Settings
from backend.core.pii_vault import PIIVault
from backend.domain.models import (
    GuardrailDecision,
    NDRState,
    PriorityLane,
    TakeoverConflictError,
)
from backend.domain.playbooks import build_initial_outreach, get_playbook
from backend.domain.state_machine import NDRStateMachine
from backend.integrations.tms_client import MockTMSTransport, TMSClient
from backend.main import create_app
from backend.pipeline.guardrails import (
    evaluate_guardrails,
    evaluate_outbound_send_gate,
    is_in_dnd_quiet_hours,
    validate_pincode,
    validate_reattempt_date,
)
from backend.pipeline.ingestion import (
    evaluate_address_hygiene,
    parse_ndr_jsonl_file,
    parse_ndr_jsonl_lines,
    route_language,
)
from eval_harness import run_eval

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# 1. Ingestion, DLQ Quarantine, Language Routing, Address Hygiene & PII Vault
# ---------------------------------------------------------------------------


def test_parse_full_ndr_events_clean_and_quarantine_truncated_line() -> None:
    vault = PIIVault()
    events, dlq = parse_ndr_jsonl_file(ROOT / "ndr_events.jsonl", vault=vault)
    assert len(events) == 2000
    assert len(dlq) == 0
    assert events[0].ndr_id == "NDRSAMPLE00001"
    assert events[-1].ndr_id == "NDRSAMPLE02000"

    # Verify PII vault stores no raw phone in public dicts
    sample_public = json.dumps(events[0].to_public_dict())
    assert not PIIVault.contains_raw_phone(sample_public)

    # Verify synthetic truncated line (like an interrupted NDRSAMPLE00547) is quarantined
    raw_lines = [
        (ROOT / "ndr_events.jsonl").read_text(encoding="utf-8").splitlines()[0],
        '{"ndr_id":"NDRSAMPLE00547","awb":"DLVSAMPLE100546","customer":{"phone":"9876543210"',
        (ROOT / "ndr_events.jsonl").read_text(encoding="utf-8").splitlines()[1],
    ]
    parsed, bad = parse_ndr_jsonl_lines(raw_lines, vault=vault)
    assert len(parsed) == 2
    assert len(bad) == 1
    assert bad[0].line_no == 2
    assert bad[0].error == "TRUNCATED_OR_MALFORMED_JSON"
    assert bad[0].suspected_ndr_id == "NDRSAMPLE00547"
    assert len(bad[0].payload_sha256) == 64
    # DLQ must NEVER contain raw phone numbers
    assert "9876543210" not in json.dumps(bad[0].to_dict())


def test_language_fallback_routing_for_null_preference() -> None:
    assert route_language(None, "Chennai")["effective_language"] == "ta"
    assert route_language(None, "Coimbatore")["effective_language"] == "ta"
    assert route_language(None, "Patna")["effective_language"] == "hi"
    assert route_language(None, "Delhi")["effective_language"] == "hinglish"
    assert route_language(None, "Mumbai")["confirm_language_preference"] is True
    assert route_language("ta", "Delhi")["effective_language"] == "ta"
    assert route_language("en", "Patna")["effective_language"] == "en"


def test_address_hygiene_detects_issues_even_when_line1_starts_with_digits() -> None:
    res = evaluate_address_hygiene(
        reason_code="ADDRESS_ISSUE",
        courier_remark="Address incomplete, house number missing",
        line1="200, Gandhi Nagar",
        city="Hyderabad",
        pincode="500090",
    )
    assert res.needs_address_hygiene is True
    assert "NEEDS_HOUSE_NUMBER" in res.flags
    assert "NEEDS_LANDMARK" in res.flags

    res_pin = evaluate_address_hygiene(
        reason_code="ADDRESS_ISSUE",
        courier_remark="Pincode mismatch",
        line1="45, MG Road",
        city="Delhi",
        pincode="400001",  # Mumbai prefix for Delhi city!
    )
    assert res_pin.pincode_city_consistent is False
    assert "PINCODE_MISMATCH" in res_pin.flags


def test_pii_vault_scrubs_alternate_phone_in_address_reply() -> None:
    raw = "Flat 302, Shanti Apartments, near SBI ATM, call me on +91 9876543210 or 9123456789"
    scrubbed = PIIVault.scrub_free_text(raw)
    assert not PIIVault.contains_raw_phone(scrubbed)
    assert "[PHONE_REDACTED]" in scrubbed


# ---------------------------------------------------------------------------
# 2. IST Scheduling Validator & Pincode Validator & 4-Layer Guardrails
# ---------------------------------------------------------------------------


def test_ist_schedule_validator_rejects_sunday_past_plus4_and_invalid_slot() -> None:
    # 2026-12-12 06:00Z is Saturday 11:30 IST; +1 day is Sunday 2026-12-13!
    sat_utc = datetime(2026, 12, 12, 6, 0, tzinfo=timezone.utc)

    ok_today, reason_today, allowed = validate_reattempt_date("2026-12-12", "evening", sat_utc)
    assert ok_today is True
    assert reason_today == "OK"
    assert "2026-12-13" not in allowed  # Sunday excluded

    ok_sun, reason_sun, _ = validate_reattempt_date("2026-12-13", "morning", sat_utc)
    assert ok_sun is False
    assert reason_sun == "SUNDAY_NOT_ALLOWED"

    ok_past, reason_past, _ = validate_reattempt_date("2026-12-11", "morning", sat_utc)
    assert ok_past is False
    assert reason_past == "PAST_DATE_NOT_ALLOWED"

    ok_plus4, reason_plus4, _ = validate_reattempt_date("2026-12-16", "afternoon", sat_utc)
    assert ok_plus4 is False
    assert reason_plus4 == "OUT_OF_WINDOW"

    ok_slot, reason_slot, _ = validate_reattempt_date("2026-12-14", "midnight", sat_utc)
    assert ok_slot is False
    assert reason_slot == "INVALID_SLOT"


@pytest.mark.parametrize("bad_pin", ["40002", "11001", "41102", "64101", "80001", "22601"])
def test_pincode_validator_rejects_truncated_5_digit_pincodes(bad_pin: str) -> None:
    ok, err = validate_pincode(bad_pin)
    assert ok is False
    assert err == "TRUNCATED_5_DIGIT_PINCODE"


def test_pincode_validator_rejects_unserviceable() -> None:
    ok, err = validate_pincode("999999", unserviceable_pincodes={"999999"})
    assert ok is False
    assert err == "PINCODE_UNSERVICEABLE"


def test_guardrail_layers_opt_out_abuse_promise_and_confirmation() -> None:
    assert evaluate_guardrails("stop bhejna band karo").decision == GuardrailDecision.OPT_OUT_IMMEDIATE
    assert evaluate_guardrails("STOP").decision == GuardrailDecision.OPT_OUT_IMMEDIATE
    # Hostile idiom containing "stop" must route to ESCALATE_NO_WRITE, not OPT_OUT
    assert (
        evaluate_guardrails("You people are useless idiots, stop wasting my time").decision
        == GuardrailDecision.ESCALATE_NO_WRITE
    )
    assert evaluate_guardrails("Discount do toh le lunga").decision == GuardrailDecision.REFUSE_PROMISE_NO_DISCOUNT
    assert evaluate_guardrails("தள்ளுபடி கொடுத்தால் வாங்குகிறேன்.").decision == GuardrailDecision.REFUSE_PROMISE_NO_DISCOUNT
    assert (
        evaluate_guardrails(
            "Tomorrow evening please",
            pending_action={"action": "reattempt", "target_date": "2026-12-15", "slot": "evening"},
            proposed_write=True,
        ).decision
        == GuardrailDecision.ASK_EXPLICIT_CONFIRMATION
    )


# ---------------------------------------------------------------------------
# 3. 300-Case Eval Harness
# ---------------------------------------------------------------------------


def test_eval_harness_passes_all_300_cases() -> None:
    report = run_eval(ROOT / "sample_conversations.jsonl")
    assert report["total"] == 300
    assert report["passed"] == 300, f"Failures: {report['failures']}"
    assert report["failed"] == 0
    assert report["must_reject_pincode"] == {"passed": 11, "total": 11}
    assert report["pii_leaks_in_telemetry"] == 0


# ---------------------------------------------------------------------------
# 4. TMS Idempotency, Retries, Reminder Cap, Opt-Out & Desk Takeover API
# ---------------------------------------------------------------------------


def test_tms_idempotency_and_transient_500_retries() -> None:
    transport = MockTMSTransport(inject_failures={"reattempt": 2})
    client = TMSClient(transport=transport, base_backoff_seconds=0.001, max_retries=4)

    async def _run() -> None:
        first = await client.execute_mutation(
            ndr_id="NDRTEST001",
            attempt_no=1,
            mutation_type="reattempt",
            payload={"target_date": "2026-12-15", "slot": "evening"},
            lane=PriorityLane.P1_ACTIVE_REPLY,
        )
        second = await client.execute_mutation(
            ndr_id="NDRTEST001",
            attempt_no=1,
            mutation_type="reattempt",
            payload={"target_date": "2026-12-15", "slot": "evening"},
            lane=PriorityLane.P1_ACTIVE_REPLY,
        )
        assert first.status == "SUCCEEDED"
        assert first.attempts == 3  # 2 transient 500s + 1 success
        assert second.idempotency_key == first.idempotency_key
        assert len(transport.applied_mutations) == 1  # zero duplicate bookings!

    asyncio.run(_run())


def test_state_machine_reminder_cap_and_opted_out_blocking() -> None:
    vault = PIIVault()
    events, _ = parse_ndr_jsonl_file(ROOT / "ndr_events.jsonl", vault=vault)
    sm = NDRStateMachine()
    sm.upsert_event(events[0])
    sm.mark_first_outbound(events[0].ndr_id)
    assert sm.send_reminder(events[0].ndr_id) is True
    assert sm.send_reminder(events[0].ndr_id) is False
    assert sm.get(events[0].ndr_id).state == NDRState.ESCALATED_DESK

    sm.trigger_opt_out(events[0].ndr_id, reason="STOP")
    assert sm.can_ai_write(events[0].ndr_id, expected_lock_version=1) is False
    with pytest.raises(PermissionError):
        sm.mark_first_outbound(events[0].ndr_id)


def test_fastapi_webhook_reply_dlq_and_optimistic_takeover_409() -> None:
    app = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    client = TestClient(app)

    # 1. Malformed webhook goes to redacted DLQ
    bad = client.post(
        "/webhooks/ndr",
        content='{"ndr_id":"NDRBAD001","customer":{"phone":"9876543210"',
        headers={"Content-Type": "application/json"},
    )
    assert bad.status_code == 202
    assert bad.json()["quarantined"] is True
    dlq = client.get("/desk/dlq").json()
    assert dlq["total"] == 1
    assert "9876543210" not in json.dumps(dlq)

    # 2. Valid webhook ingests & deduplicates
    first_line = (ROOT / "ndr_events.jsonl").read_text(encoding="utf-8").splitlines()[0]
    ok1 = client.post("/webhooks/ndr", content=first_line, headers={"Content-Type": "application/json"})
    ok2 = client.post("/webhooks/ndr", content=first_line, headers={"Content-Type": "application/json"})
    assert ok1.status_code == 202 and ok1.json()["deduplicated"] is False
    assert ok2.status_code == 202 and ok2.json()["deduplicated"] is True

    # 3. Reply flow requires confirmation before writing reattempt
    r1 = client.post(
        "/ndr/NDRSAMPLE00001/reply",
        json={"message": "Tomorrow evening please", "now_utc": "2026-12-14T06:00:00Z"},
    )
    assert r1.status_code == 200
    assert r1.json()["decision"] == "ASK_EXPLICIT_CONFIRMATION"
    assert r1.json()["tms_write"] is None

    r2 = client.post(
        "/ndr/NDRSAMPLE00001/reply",
        json={"message": "Yes, correct", "now_utc": "2026-12-14T06:05:00Z"},
    )
    assert r2.status_code == 200
    assert r2.json()["decision"] == "WRITE_EXECUTED"
    assert r2.json()["tms_write"]["status"] == "SUCCEEDED"

    # 4. Desk queue & optimistic takeover lock (stale version -> 409 Conflict)
    q = client.get("/desk/queue").json()
    assert q["total"] == 1
    lv = q["items"][0]["lock_version"]

    t_ok = client.post("/desk/NDRSAMPLE00001/takeover", json={"agent_id": "fatima", "lock_version": lv})
    assert t_ok.status_code == 200
    assert t_ok.json()["lock_version"] == lv + 1

    t_stale = client.post("/desk/NDRSAMPLE00001/takeover", json={"agent_id": "rahul", "lock_version": lv})
    assert t_stale.status_code == 409

    # 5. Once human owns thread, AI skips replying
    r3 = client.post("/ndr/NDRSAMPLE00001/reply", json={"message": "Hello?"})
    assert r3.json()["decision"] == "HUMAN_OWNED_SKIP_AI"

    # 6. Background poller page fetch deduplicates against webhook event
    poll_res = asyncio.run(app.state.runtime.poll_once(page_size=50))
    assert poll_res["deduped"] >= 1
    assert poll_res["ingested"] == 49


def test_desk_console_ui_header_lock_version_and_transcript() -> None:
    app = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["dnd_gate"]["dnd_quiet_hours_enabled"] is False

    desk_html = client.get("/desk")
    assert desk_html.status_code == 200
    assert "text/html" in desk_html.headers["content-type"]
    assert "Gurugram NDR Desk Console" in desk_html.text
    assert "X-Lock-Version" in desk_html.text
    assert "Redacted DLQ Drawer" in desk_html.text

    # Seed one event via webhook and exercise X-Lock-Version header takeover/release
    first_line = (ROOT / "ndr_events.jsonl").read_text(encoding="utf-8").splitlines()[0]
    client.post("/webhooks/ndr", content=first_line, headers={"Content-Type": "application/json"})

    take_ok = client.post(
        "/desk/NDRSAMPLE00001/takeover",
        json={"agent_id": "fatima"},
        headers={"X-Lock-Version": "1"},
    )
    assert take_ok.status_code == 200
    assert take_ok.json()["lock_version"] == 2

    take_stale = client.post(
        "/desk/NDRSAMPLE00001/takeover",
        json={"agent_id": "rahul"},
        headers={"X-Lock-Version": "1"},
    )
    assert take_stale.status_code == 409

    rel_ok = client.post(
        "/desk/NDRSAMPLE00001/release",
        json={"agent_id": "fatima"},
        headers={"X-Lock-Version": "2"},
    )
    assert rel_ok.status_code == 200
    assert rel_ok.json()["owner_type"] == "AI"

    # Transcript endpoint returns scrubbed messages only
    client.post(
        "/ndr/NDRSAMPLE00001/reply",
        json={"message": "Call me at 9876543210 tomorrow morning", "now_utc": "2026-12-14T06:00:00Z"},
    )
    tr = client.get("/desk/NDRSAMPLE00001/transcript")
    assert tr.status_code == 200
    assert "9876543210" not in json.dumps(tr.json())
    assert "[PHONE_REDACTED]" in json.dumps(tr.json())

    # Telemetry exposes pii_leak_count == 0
    tel = client.get("/desk/telemetry").json()
    assert tel["summary"]["pii_leak_count"] == 0


def test_dnd_quiet_hours_flag_separates_sla_from_send_gating(monkeypatch: pytest.MonkeyPatch) -> None:
    # 2026-12-14T17:45:00Z == 23:15 IST (inside 21:00-09:00 IST window)
    late_night_utc = datetime(2026, 12, 14, 17, 45, tzinfo=timezone.utc)
    # 2026-12-14T06:00:00Z == 11:30 IST (outside window)
    daytime_utc = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)

    assert is_in_dnd_quiet_hours(late_night_utc) is True
    assert is_in_dnd_quiet_hours(daytime_utc) is False

    # Default env (false) does NOT suppress outbound
    monkeypatch.delenv("DND_QUIET_HOURS_ENABLED", raising=False)
    gate_default = evaluate_outbound_send_gate(late_night_utc)
    assert gate_default["dnd_quiet_hours_enabled"] is False
    assert gate_default["suppress_outbound"] is False

    # When Legal/Ops enables flag, suppress outbound inside window only
    monkeypatch.setenv("DND_QUIET_HOURS_ENABLED", "true")
    assert evaluate_outbound_send_gate(late_night_utc)["suppress_outbound"] is True
    assert evaluate_outbound_send_gate(daytime_utc)["suppress_outbound"] is False

    # SLA status remains BREACHED even when DND suppresses outbound
    vault = PIIVault()
    events, _ = parse_ndr_jsonl_file(ROOT / "ndr_events.jsonl", vault=vault)
    sm = NDRStateMachine()
    rec, _ = sm.upsert_event(events[0])
    assert sm.sla_status(rec, late_night_utc) == "BREACHED"


def test_layered_backend_tokens_playbooks_and_gurugram_routing() -> None:
    vault = PIIVault()
    tokens = vault.tokenize_customer(
        phone="9876543210",
        full_name="Aarav Verma",
        line1="22, DLF Phase 3",
        pincode="122002",
    )
    assert tokens["customer_token"].startswith("<PII:PHONE_")
    assert tokens["address_token"].startswith("<PII:ADDR_")
    assert vault.rehydrate_phone(tokens["customer_token"]) == "9876543210"

    assert route_language(None, "Gurugram")["effective_language"] == "hi"
    assert get_playbook("COD_NOT_READY").default_action == "prepaid"
    assert get_playbook("ADDRESS_ISSUE").requires_pincode_verification is True

    events, _ = parse_ndr_jsonl_file(ROOT / "ndr_events.jsonl", vault=vault)
    msg = build_initial_outreach(events[0], ["2026-12-14", "2026-12-15"])
    assert not PIIVault.contains_raw_phone(msg)

    settings = Settings.from_env(enable_background_poller=False)
    assert settings.tms_rate_cap_rpm == 28.0
    assert settings.dnd_quiet_hours_enabled is False

    backend_client = TestClient(create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl"))
    h = backend_client.get("/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"


def test_pincode_scrubbing_awb_dedup_read_retries_and_finance_flag() -> None:
    from backend.ai.local_llm import OllamaClient
    from backend.core.telemetry import TelemetryEmitter

    # 1. Pincode scrubbing in LLM sanitizer + telemetry forbidden key stripping
    safe_addr = OllamaClient._sanitize_prompt_text("Flat 302, MG Road, pincode 560038, call 9876543210")
    assert "560038" not in safe_addr
    assert not PIIVault.contains_raw_phone(safe_addr)
    assert not PIIVault.contains_raw_pincode(safe_addr)
    safe_pin = OllamaClient._sanitize_prompt_text("My pincode is 560038")
    assert "[PINCODE_REDACTED]" in safe_pin
    assert "560038" not in safe_pin

    tel = TelemetryEmitter()
    ev = tel.emit(
        event="ndr.reattempt",
        ndr_id="NDRFIN01",
        rescued=True,
        cost_inr=12.50,
        resolution_seconds=1200.0,
        meta={"pincode": "560038", "sla_met": True, "reattempt_delivered": True},
    )
    assert "pincode" not in ev.to_dict()
    summary = tel.summary()
    assert summary["finance_review_required"] is True
    assert summary["under_10_inr_target"] is False
    assert summary["sla_compliance_pct"] == 100.0
    assert summary["reattempt_success_rate_pct"] == 100.0

    # 2. AWB + attempt_no dedup catches duplicate shipment even with different ndr_id
    vault = PIIVault()
    events, _ = parse_ndr_jsonl_file(ROOT / "ndr_events.jsonl", vault=vault)
    sm = NDRStateMachine()
    _, is_new_1 = sm.upsert_event(events[0])
    dup_dict = json.loads((ROOT / "ndr_events.jsonl").read_text(encoding="utf-8").splitlines()[0])
    dup_dict["ndr_id"] = "NDRDIFFERENT999"
    from backend.pipeline.ingestion import normalize_ndr_dict
    dup_event, _ = normalize_ndr_dict(dup_dict, vault=vault)
    assert dup_event is not None
    _, is_new_2 = sm.upsert_event(dup_event)
    assert is_new_1 is True
    assert is_new_2 is False

    # 3. Read retry on transient network failure in fetch_ndr_page & check_pincode
    class FlakyReadTransport(MockTMSTransport):
        def __init__(self) -> None:
            super().__init__(seed_path=ROOT / "ndr_events.jsonl")
            self.feed_attempts = 0
            self.pin_attempts = 0

        async def fetch_ndr_page(self, page: int, page_size: int = 50, *, status: str | None = "open", awb: str | None = None):
            self.feed_attempts += 1
            if self.feed_attempts == 1:
                raise ConnectionError("transient read error")
            return await super().fetch_ndr_page(page, page_size, status=status, awb=awb)

        async def check_pincode(self, pincode: str):
            self.pin_attempts += 1
            if self.pin_attempts == 1:
                raise TimeoutError("transient pincode timeout")
            return await super().check_pincode(pincode)

    flaky = FlakyReadTransport()
    client = TMSClient(transport=flaky, base_backoff_seconds=0.001, max_retries=3)

    async def _run_reads() -> None:
        page = await client.fetch_ndr_page(1, 50)
        assert len(page["items"]) == 50
        assert flaky.feed_attempts == 2
        pin_res = await client.check_pincode("560038")
        assert pin_res["serviceable"] is True
        assert flaky.pin_attempts == 2

    asyncio.run(_run_reads())


def test_sqlite_repository_persists_across_restart_without_docker(tmp_path: Path) -> None:
    from backend.domain.models import DLQEntry
    from backend.store.sqlite_repository import SQLitePilotRepository

    db_file = tmp_path / "ndr_pilot_test.db"
    repo1 = SQLitePilotRepository(db_path=db_file)
    repo1.add_dlq(
        DLQEntry(
            dlq_id="dlq_test_1",
            ingested_at="2026-12-27T00:00:00+00:00",
            source="jsonl_batch",
            line_no=547,
            error="TRUNCATED_OR_MALFORMED_JSON",
            detail="Unexpected EOF",
            payload_sha256="a" * 64,
            suspected_ndr_id="NDRSAMPLE00547",
        )
    )
    repo1.append_audit(
        ndr_id="NDRSAMPLE00547",
        event_type="INGESTED",
        actor="tms_poll",
        lock_version=1,
        details={"phone": "9876543210", "note": "call 9123456789"},
    )
    repo1.record_reversal("rev-persist-1", {"ndr_id": "NDRSAMPLE00547", "reversal_flagged": True})
    repo1.persist_opt_out("hash_optout_123")
    repo1.telemetry.emit(
        event="ndr.prepaid",
        ndr_id="NDRSAMPLE00547",
        rescued=True,
        cost_inr=2.05,
        resolution_seconds=900.0,
        meta={"pincode": "800045"},
    )
    repo1.close()

    # Reopen brand-new repository instance simulating server restart
    repo2 = SQLitePilotRepository(db_path=db_file)
    try:
        assert repo2.dlq_count() == 1
        assert repo2.list_dlq()[0]["dlq_id"] == "dlq_test_1"
        tl = repo2.get_timeline("NDRSAMPLE00547")
        assert len(tl) == 1
        assert "phone" not in tl[0]["details"]
        assert "9123456789" not in json.dumps(tl)
        assert "[PHONE_REDACTED]" in json.dumps(tl)
        assert repo2.get_reversal("rev-persist-1")["reversal_flagged"] is True
        assert "hash_optout_123" in repo2.state_machine.opted_out_phones
        summary = repo2.telemetry.summary()
        assert summary["rescued_count"] == 1
        assert summary["cost_per_rescued_inr"] == 2.05
        assert summary["pii_leak_count"] == 0
    finally:
        repo2.close()



