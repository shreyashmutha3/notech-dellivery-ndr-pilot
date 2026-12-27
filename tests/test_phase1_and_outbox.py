"""Tests for encrypted resumable outbox, exact-value read-before-retry,
prepaid payment_link replies, and Phase 1 isolated /api/eval hooks.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from backend.core.crypto import OutboxCipher
from backend.domain.models import OutboxEntry, PriorityLane
from backend.integrations.tms_client import (
    MockTMSTransport,
    TMSClient,
    _is_mutation_present_on_shipment,
)
from backend.main import create_app
from backend.store.sqlite_repository import SQLitePilotRepository

ROOT = Path(__file__).resolve().parent.parent


def _seed_line(index: int = 0) -> str:
    return (ROOT / "ndr_events.jsonl").read_text(encoding="utf-8").splitlines()[index]


def test_encrypted_outbox_resumes_pending_entry_after_restart(tmp_path: Path) -> None:
    db_file = tmp_path / "resume_outbox.db"
    enc_key = "test-super-secret-outbox-key-for-restart"
    cipher = OutboxCipher(enc_key)

    repo1 = SQLitePilotRepository(db_path=db_file)
    wire_payload = {
        "line1": "Flat 404, Confidential Residency",
        "landmark": "Near City Park",
        "city": "Bengaluru",
        "pincode": "560038",
    }
    entry = OutboxEntry(
        idempotency_key="ndr-NDRRESTART1-a1-address_update-r1-deadbeef",
        ndr_id="NDRRESTART1",
        attempt_no=1,
        mutation_type="address_update",
        payload={"address_token": "<PII:ADDR_tok1>", "city": "Bengaluru"},
        lane=PriorityLane.P1_ACTIVE_REPLY,
        awb="DLVRESTART001",
        wire_payload_encrypted=cipher.encrypt_payload(wire_payload),
        status="PENDING",
        attempts=0,
    )
    repo1.save_outbox(entry)
    repo1.close()

    # Simulate restart with brand-new repository & TMSClient using same OUTBOX_ENCRYPTION_KEY
    repo2 = SQLitePilotRepository(db_path=db_file)
    transport = MockTMSTransport(seed_path=ROOT / "ndr_events.jsonl")
    client = TMSClient(transport=transport, outbox_store=repo2, outbox_cipher=OutboxCipher(enc_key))
    try:
        raw_saved = repo2.get_outbox(entry.idempotency_key)
        assert raw_saved is not None
        assert "Confidential Residency" not in json.dumps(raw_saved.payload)
        assert "560038" not in json.dumps(raw_saved.payload)
        assert raw_saved.wire_payload_encrypted is not None
        assert "Confidential Residency" not in raw_saved.wire_payload_encrypted

        drained = asyncio.run(client.drain_pending_outbox())
        assert len(drained) == 1
        assert drained[0].status == "SUCCEEDED"
        assert transport.applied_mutations[0]["payload"] == wire_payload
        assert repo2.get_outbox(entry.idempotency_key).status == "SUCCEEDED"
    finally:
        repo2.close()


def test_exact_value_read_before_retry_rejects_wrong_slot_or_address() -> None:
    ship_morning = {
        "status": "REATTEMPT_SCHEDULED",
        "next_attempt": {"date": "2026-12-28", "slot": "morning"},
        "address": {"line1": "Flat 1", "landmark": "Temple", "city": "Pune", "pincode": "411021"},
        "payment_mode": "PREPAID_PENDING",
        "opted_out": False,
        "timeline": [{"event": "RTO_CONFIRMED", "detail": "Wrong reason"}],
    }
    # Reattempt must match EXACT date AND slot
    assert _is_mutation_present_on_shipment(ship_morning, "reattempt", {"date": "2026-12-28", "slot": "morning"}) is True
    assert _is_mutation_present_on_shipment(ship_morning, "reattempt", {"date": "2026-12-28", "slot": "evening"}) is False
    assert _is_mutation_present_on_shipment(ship_morning, "reattempt", {"date": "2026-12-29", "slot": "morning"}) is False

    # Address must match EXACT line1, landmark, city, pincode
    assert _is_mutation_present_on_shipment(
        ship_morning, "address_update", {"line1": "Flat 1", "landmark": "Temple", "city": "Pune", "pincode": "411021"}
    ) is True
    assert _is_mutation_present_on_shipment(
        ship_morning, "address_update", {"line1": "Flat 2", "landmark": "Temple", "city": "Pune", "pincode": "411021"}
    ) is False

    # Prepaid accepts PREPAID_PENDING; opt_out requires explicit True
    assert _is_mutation_present_on_shipment(ship_morning, "prepaid", {"mode": "prepaid"}) is True
    assert _is_mutation_present_on_shipment(ship_morning, "opt_out", {}) is False
    assert _is_mutation_present_on_shipment({**ship_morning, "opted_out": True}, "opt_out", {}) is True


def test_prepaid_reply_shares_tms_payment_link_and_pending_status() -> None:
    app = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    client = TestClient(app)
    # Line index 5 is COD_NOT_READY
    client.post("/webhooks/ndr", content=_seed_line(5), headers={"Content-Type": "application/json"})

    r1 = client.post(
        "/ndr/NDRSAMPLE00006/reply",
        json={"message": "I did not have cash. Can I pay online instead?", "now_utc": "2026-12-14T06:00:00Z"},
    )
    assert r1.json()["decision"] == "ASK_EXPLICIT_CONFIRMATION"

    r2 = client.post(
        "/ndr/NDRSAMPLE00006/reply",
        json={"message": "Yes, correct", "now_utc": "2026-12-14T06:02:00Z"},
    )
    data = r2.json()
    assert data["decision"] == "WRITE_EXECUTED"
    assert "https://pay.dellivery.example/" in data["reply"]
    assert "pending" in data["reply"].lower()
    assert data["tms_write"]["payment_link"].startswith("https://pay.dellivery.example/")


def test_eval_hooks_gated_and_isolated_per_api_key(monkeypatch) -> None:
    # Disabled by default -> 404
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "false")
    app_off = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    c_off = TestClient(app_off)
    assert c_off.post("/api/eval/conversations", json={"awb": "DLV1", "tms_api_key": "secret-key-a"}).status_code == 404

    # Enabled -> exact shapes + strict per-key isolation (no raw key stored)
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
    app_on = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    mgr = app_on.state.runtime.eval_manager
    s_a = mgr.get_or_create_session("secret-key-aaa1")
    s_b = mgr.get_or_create_session("secret-key-bbb2")
    assert s_a is not s_b
    assert s_a.tms_client is not s_b.tms_client
    assert s_a.tms_client.rate_limiter is not s_b.tms_client.rate_limiter
    assert s_a.repo is not s_b.repo
    assert "secret-key-aaa1" not in s_a.key_hash

    # Swap transports to mocks to test full endpoint contract offline
    mock_a = MockTMSTransport(seed_path=ROOT / "ndr_events.jsonl")
    s_a.tms_client.transport = mock_a
    c_on = TestClient(app_on)

    created = c_on.post("/api/eval/conversations", json={"awb": "DLVSAMPLE100000", "tms_api_key": "secret-key-aaa1"})
    assert created.status_code == 200
    body = created.json()
    assert set(body.keys()) == {"conversation_id", "messages"}
    assert len(body["messages"]) == 1 and "text" in body["messages"][0]

    # Follow-up message uses exact same orchestrator & returns {"messages": [{"text"}]}
    turn1 = c_on.post(f"/api/eval/conversations/{body['conversation_id']}/messages", json={"text": "STOP"})
    assert turn1.status_code == 200
    t_body = turn1.json()
    assert set(t_body.keys()) == {"messages"}
    assert "will not receive" in t_body["messages"][0]["text"].lower()
    assert "opt-out" not in t_body["messages"][0]["text"].lower()
    assert mock_a.applied_mutations[0]["mutation_type"] == "opt_out"
    assert mock_a.applied_mutations[0]["payload"] == {}

    # Opening another conversation for the SAME opted-out phone returns 200 with messages: [] (never 500!)
    reopen = c_on.post("/api/eval/conversations", json={"awb": "DLVSAMPLE100000", "tms_api_key": "secret-key-aaa1"})
    assert reopen.status_code == 200
    assert reopen.json()["messages"] == []


def test_eval_stop_is_scoped_per_tenant_on_shared_repo() -> None:
    """When two tenants share Postgres (and the sandbox reuses the same synthetic phone),
    Tenant A's STOP must persist for Tenant A without poisoning Tenant B.
    """
    from backend.pipeline.orchestrator import NDROrchestrator
    from backend.store.repository import PilotRepository

    shared_repo = PilotRepository()
    mock_a = MockTMSTransport(seed_path=ROOT / "ndr_events.jsonl")
    mock_b = MockTMSTransport(seed_path=ROOT / "ndr_events.jsonl")
    orch_a = NDROrchestrator(repository=shared_repo, tms_client=TMSClient(transport=mock_a, outbox_store=shared_repo), tenant_scope="tenant_a_hash")
    orch_b = NDROrchestrator(repository=shared_repo, tms_client=TMSClient(transport=mock_b, outbox_store=shared_repo), tenant_scope="tenant_b_hash")

    raw_a = json.loads(_seed_line(0))
    raw_b = json.loads(_seed_line(0))
    raw_b["ndr_id"] = "NDRTENANTB001"
    raw_b["awb"] = "DLVTENANTB001"

    orch_a.ingest_polled_item(raw_a, line_no=1)
    r_stop = asyncio.run(orch_a.handle_reply(ndr_id=raw_a["ndr_id"], message="STOP"))
    assert r_stop["decision"] == "OPT_OUT_IMMEDIATE"

    # Tenant B with the SAME raw phone MUST NOT be opted out!
    orch_b.ingest_polled_item(raw_b, line_no=1)
    rec_b = shared_repo.state_machine.get("NDRTENANTB001")
    assert rec_b is not None and rec_b.opted_out is False
