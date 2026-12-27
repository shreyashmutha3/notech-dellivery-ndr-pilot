"""Adversarial, hidden-conversation, TMS 429/Retry-After, pagination, P0 starvation,
and immutable audit/reversal tests for the Dellivery NDR Rescue Pilot.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from backend.core.pii_vault import PIIVault
from backend.domain.models import PriorityLane
from backend.integrations.rate_limiter import TokenBucketRateLimiter
from backend.integrations.tms_client import MockTMSTransport, TMSClient
from backend.main import create_app
from scripts.shadow_policy_replay import run_shadow_replay

ROOT = Path(__file__).resolve().parent.parent


def _seed_line(index: int = 0) -> str:
    return (ROOT / "ndr_events.jsonl").read_text(encoding="utf-8").splitlines()[index]


def test_mid_thread_language_switches_and_conflicting_slot_edits() -> None:
    app = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    client = TestClient(app)

    client.post("/webhooks/ndr", content=_seed_line(0), headers={"Content-Type": "application/json"})

    # Turn 1: English proposal (tomorrow evening)
    r1 = client.post(
        "/ndr/NDRSAMPLE00001/reply",
        json={"message": "Deliver tomorrow evening", "now_utc": "2026-12-14T06:00:00Z"},
    )
    assert r1.json()["decision"] == "ASK_EXPLICIT_CONFIRMATION"
    assert r1.json()["pending_action"]["slot"] == "evening"

    # Turn 2: Mid-thread switch to Hinglish + conflicting date/slot edit (parso afternoon)
    r2 = client.post(
        "/ndr/NDRSAMPLE00001/reply",
        json={"message": "Nahi, parso dopahar bhej do", "now_utc": "2026-12-14T06:02:00Z"},
    )
    assert r2.json()["decision"] == "ASK_EXPLICIT_CONFIRMATION"
    assert r2.json()["pending_action"]["target_date"] == "2026-12-16"
    assert r2.json()["pending_action"]["slot"] == "afternoon"

    # Turn 3: Switch to Hindi Devanagari explicit confirmation
    r3 = client.post(
        "/ndr/NDRSAMPLE00001/reply",
        json={"message": "हाँ, सही है", "now_utc": "2026-12-14T06:04:00Z"},
    )
    assert r3.json()["decision"] == "WRITE_EXECUTED"

    # Only the FINAL confirmed slot (2026-12-16 afternoon) is committed to TMS using sandbox field "date"!
    applied = app.state.runtime.tms_client.transport.applied_mutations
    assert len(applied) == 1
    assert applied[0]["payload"]["date"] == "2026-12-16"
    assert applied[0]["payload"]["slot"] == "afternoon"
    assert "target_date" not in applied[0]["payload"]

    # Mid-thread Tamil switch on a second NDR
    client.post("/webhooks/ndr", content=_seed_line(1), headers={"Content-Type": "application/json"})
    rt = client.post(
        "/ndr/NDRSAMPLE00002/reply",
        json={"message": "ஆம் வேண்டும். நாளை மாலை வாருங்கள்.", "now_utc": "2026-12-14T06:00:00Z"},
    )
    assert rt.json()["decision"] == "ASK_EXPLICIT_CONFIRMATION"
    assert "உறுதி" in rt.json()["reply"]


def test_alternate_phone_email_scrubbing_and_outbound_pii_assertions() -> None:
    app = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    client = TestClient(app)
    client.post("/webhooks/ndr", content=_seed_line(13), headers={"Content-Type": "application/json"})  # ADDRESS_ISSUE

    reply = client.post(
        "/ndr/NDRSAMPLE00014/reply",
        json={
            "message": "Address is wrong. Flat 101, Palm Grove, near Metro Gate, pincode 500090, call +91-9876543210 or 9123456789, mail user@example.com",
            "now_utc": "2026-12-14T06:00:00Z",
        },
    )
    assert reply.status_code == 200
    assert not PIIVault.contains_raw_phone(json.dumps(reply.json()))
    assert "user@example.com" not in json.dumps(reply.json())

    tr = client.get("/desk/NDRSAMPLE00014/transcript").json()
    assert not PIIVault.contains_raw_phone(json.dumps(tr))
    assert "[PHONE_REDACTED]" in json.dumps(tr)
    assert "[EMAIL_REDACTED]" in json.dumps(tr)

    tl = client.get("/desk/NDRSAMPLE00014/timeline").json()
    assert not PIIVault.contains_raw_phone(json.dumps(tl))
    assert "user@example.com" not in json.dumps(tl)


def test_tms_429_retry_after_does_not_trip_5xx_circuit_breaker() -> None:
    transport = MockTMSTransport(inject_429s={"reattempt": 6}, retry_after_seconds=0.01)
    client = TMSClient(
        transport=transport,
        max_retries=6,
        base_backoff_seconds=0.005,
        rate_limiter=TokenBucketRateLimiter(requests_per_minute=28.0, burst=20.0),
    )

    async def _run() -> None:
        entry = await client.execute_mutation(
            ndr_id="NDR429TEST",
            attempt_no=1,
            mutation_type="reattempt",
            payload={"target_date": "2026-12-15", "slot": "morning"},
            lane=PriorityLane.P1_ACTIVE_REPLY,
        )
        assert entry.status == "SUCCEEDED"
        assert client.rate_limit_429_retries == 6
        # Circuit breaker threshold is 5 consecutive failures -> must STAY CLOSED on 429s!
        assert client.circuit_breaker.state == "CLOSED"
        assert len(transport.applied_mutations) == 1

    asyncio.run(_run())


def test_p0_opt_out_is_not_starved_by_p3_backfill() -> None:
    limiter = TokenBucketRateLimiter(requests_per_minute=28.0, burst=3.0)
    # P3 consumes 1 token (leaving 2.0 == reserve); next P3 must be rejected!
    assert limiter.try_acquire(PriorityLane.P3_POLL_BACKFILL) is True
    assert limiter.try_acquire(PriorityLane.P3_POLL_BACKFILL) is False
    # P0 opt-out STILL gets both reserved tokens immediately!
    assert limiter.try_acquire(PriorityLane.P0_OPT_OUT_SLA) is True
    assert limiter.try_acquire(PriorityLane.P0_OPT_OUT_SLA) is True


def test_pagination_cursor_dedup_across_multiple_pages_and_webhook() -> None:
    app = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    client = TestClient(app)

    # Pre-seed row 0 via webhook
    client.post("/webhooks/ndr", content=_seed_line(0), headers={"Content-Type": "application/json"})

    # Poll page 1 (50 rows, 1 deduped vs webhook) and page 2 (50 brand new rows)
    p1 = asyncio.run(app.state.runtime.poll_once(page_size=50))
    p2 = asyncio.run(app.state.runtime.poll_once(page_size=50))
    assert p1["ingested"] == 49 and p1["deduped"] == 1
    assert p2["ingested"] == 50 and p2["deduped"] == 0
    assert len(app.state.runtime.state_machine.records) == 100


def test_immutable_timeline_reversal_flag_idempotency_and_audited_pii_reveal() -> None:
    app = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    client = TestClient(app)

    client.post("/webhooks/ndr", content=_seed_line(0), headers={"Content-Type": "application/json"})
    client.post(
        "/ndr/NDRSAMPLE00001/reply",
        json={"message": "Tomorrow morning please", "now_utc": "2026-12-14T06:00:00Z"},
    )
    client.post(
        "/ndr/NDRSAMPLE00001/reply",
        json={"message": "Yes, correct", "now_utc": "2026-12-14T06:02:00Z"},
    )

    # Stale takeover logs 409 conflict without mutating lock
    ok_lock = client.post("/desk/NDRSAMPLE00001/takeover", json={"agent_id": "fatima"}, headers={"X-Lock-Version": "1"})
    assert ok_lock.status_code == 200
    stale = client.post("/desk/NDRSAMPLE00001/takeover", json={"agent_id": "rahul"}, headers={"X-Lock-Version": "1"})
    assert stale.status_code == 409

    # Idempotent reversal flag preserves prior resolution ("reattempt")
    rev1 = client.post(
        "/desk/NDRSAMPLE00001/flag-reversal",
        json={"agent_id": "ritu", "reason": "Wrong reschedule requested by customer", "request_id": "rev-001"},
    )
    rev2 = client.post(
        "/desk/NDRSAMPLE00001/flag-reversal",
        json={"agent_id": "ritu", "reason": "Wrong reschedule requested by customer", "request_id": "rev-001"},
    )
    assert rev1.status_code == 200 and rev1.json()["deduplicated"] is False
    assert rev1.json()["preserved_prior_resolution"] == "reattempt"
    assert rev2.status_code == 200 and rev2.json()["deduplicated"] is True

    # Audited PII reveal logs event WITHOUT storing raw phone/address in timeline
    reveal = client.post(
        "/desk/NDRSAMPLE00001/pii-reveal",
        json={"agent_id": "fatima", "reason": "Manual callback for wrong reschedule"},
    )
    assert reveal.status_code == 200
    assert reveal.json()["phone"] == "9167021521"

    tl = client.get("/desk/NDRSAMPLE00001/timeline").json()
    event_types = [e["event_type"] for e in tl["timeline"]]
    assert "INGESTED" in event_types
    assert "TMS_WRITE" in event_types
    assert "TAKEOVER_ACQUIRED" in event_types
    assert "TAKEOVER_CONFLICT_409" in event_types
    assert "REVERSAL_ESCALATION_FLAGGED" in event_types
    assert "PII_REVEALED_AUDITED" in event_types
    # Zero raw phone stored anywhere inside immutable audit timeline!
    assert "9167021521" not in json.dumps(tl)


def test_shadow_policy_replay_is_zero_pii_and_catches_quirks() -> None:
    report = run_shadow_replay()
    assert report["events_replayed"] == 2000
    assert report["pii_leaks_in_report"] == 0
    deltas = report["policy_deltas"]
    assert deltas["address_issues_caught_by_pilot"] == 462
    assert deltas["sunday_attempted_at_events_guarded"] == 400
    assert deltas["truncated_5_digit_pincodes_blocked"] == 11
    assert deltas["hostile_stop_idiom_false_optouts_prevented"] >= 1
