"""Unit tests verifying all Step B live-sandbox contract fixes."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from backend.domain.models import PriorityLane
from backend.integrations.tms_client import (
    ConfigurableHTTPTMSTransport,
    DEFAULT_TMS_PATHS,
    MockTMSTransport,
    TMSClient,
)
from backend.main import create_app
from backend.store.sqlite_repository import SQLitePilotRepository

ROOT = Path(__file__).resolve().parent.parent


def _seed_line(index: int = 0) -> str:
    return (ROOT / "ndr_events.jsonl").read_text(encoding="utf-8").splitlines()[index]


def test_default_paths_match_live_sandbox_docs_and_format_awb() -> None:
    t = ConfigurableHTTPTMSTransport(base_url="https://example.invalid", api_key="dummy-key")
    assert t.paths["ndr_feed"] == "/v1/ndr"
    assert t.paths["shipment"] == "/v1/shipments/{awb}"
    assert t.paths["reattempt"] == "/v1/shipments/{awb}/reattempt"
    assert t.paths["address_update"] == "/v1/shipments/{awb}/address"
    assert t.paths["prepaid"] == "/v1/shipments/{awb}/payment-mode"
    assert t.paths["rto"] == "/v1/shipments/{awb}/rto"
    assert t.paths["opt_out"] == "/v1/shipments/{awb}/opt-out"
    assert t.paths["pincode"] == "/v1/pincodes/{pincode}"
    assert t.paths["webhooks"] == "/v1/webhooks"
    assert t.paths["sandbox_ndr"] == "/v1/sandbox/ndr"
    assert DEFAULT_TMS_PATHS["sandbox_tenants"] == "/v1/sandbox/tenants"
    # Formatting with {awb} works cleanly
    assert t.paths["reattempt"].format(awb="DLV123", ndr_id="NDR1") == "/v1/shipments/DLV123/reattempt"


def test_mock_pagination_next_page_awb_filter_and_new_endpoints() -> None:
    transport = MockTMSTransport(seed_path=ROOT / "ndr_events.jsonl")

    async def _run() -> None:
        p1 = await transport.fetch_ndr_page(1, page_size=50, status="open")
        assert p1["per_page"] == 50
        assert p1["next_page"] == 2
        target_awb = p1["items"][0]["awb"]
        one = await transport.fetch_ndr_page(1, page_size=50, status="open", awb=target_awb)
        assert len(one["items"]) == 1 and one["next_page"] is None
        ship = await transport.get_shipment(target_awb)
        assert ship["awb"] == target_awb
        wh = await transport.register_webhook("https://example.invalid/webhooks/ndr")
        assert wh["ok"] is True
        fresh = await transport.create_sandbox_ndr(reason_code="COD_NOT_READY", language="hi", customer_name="Test")
        assert fresh["awb"].startswith("DLVMOCK")

    asyncio.run(_run())


def test_lost_response_reads_shipment_first_and_does_not_retry() -> None:
    transport = MockTMSTransport(
        seed_path=ROOT / "ndr_events.jsonl",
        inject_lost_responses={"reattempt": 1},
    )
    client = TMSClient(transport=transport, base_backoff_seconds=0.001, max_retries=3)

    async def _run() -> None:
        entry = await client.execute_mutation(
            ndr_id="NDRSAMPLE00001",
            attempt_no=2,
            mutation_type="reattempt",
            payload={"date": "2026-12-16", "slot": "evening", "note": "confirmed"},
            awb="DLVSAMPLE100000",
            lane=PriorityLane.P1_ACTIVE_REPLY,
        )
        assert entry.status == "VERIFIED_AFTER_READ"
        assert client.read_back_verifications == 1
        # CRITICAL: server was mutated ONCE and client did NOT retry after read-back confirmed!
        assert transport.total_mutate_calls == 1
        assert len(transport.applied_mutations) == 1

    asyncio.run(_run())


def test_persistent_outbox_survives_restart_and_stores_no_raw_address(tmp_path: Path) -> None:
    db_file = tmp_path / "outbox_test.db"
    repo1 = SQLitePilotRepository(db_path=db_file)
    transport = MockTMSTransport(seed_path=ROOT / "ndr_events.jsonl")
    client = TMSClient(transport=transport, outbox_store=repo1)

    async def _run() -> None:
        entry = await client.execute_mutation(
            ndr_id="NDRSAMPLE00014",
            attempt_no=1,
            mutation_type="address_update",
            payload={
                "line1": "Flat 101, Secret Heights",
                "landmark": "Near Metro Gate",
                "city": "Hyderabad",
                "pincode": "500090",
            },
            audit_payload={"address_token": "<PII:ADDR_abc123>", "city": "Hyderabad"},
            awb="DLVSAMPLE100013",
            lane=PriorityLane.P1_ACTIVE_REPLY,
        )
        assert entry.status == "SUCCEEDED"
        # Wire payload received real line1/landmark/city/pincode
        assert transport.applied_mutations[0]["payload"]["line1"] == "Flat 101, Secret Heights"
        assert transport.applied_mutations[0]["payload"]["city"] == "Hyderabad"
        key = entry.idempotency_key
        repo1.close()

        repo2 = SQLitePilotRepository(db_path=db_file)
        try:
            persisted = repo2.get_outbox(key)
            assert persisted is not None
            assert persisted.status == "SUCCEEDED"
            raw_json = json.dumps(persisted.payload)
            assert "Secret Heights" not in raw_json
            assert "500090" not in raw_json
            assert "<PII:ADDR_abc123>" in raw_json
        finally:
            repo2.close()

    asyncio.run(_run())


def test_orchestrator_redacts_address_and_pincode_in_stored_transcript_and_uses_sandbox_bodies() -> None:
    app = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    client = TestClient(app)

    # ADDRESS_ISSUE record
    client.post("/webhooks/ndr", content=_seed_line(13), headers={"Content-Type": "application/json"})
    r1 = client.post(
        "/ndr/NDRSAMPLE00014/reply",
        json={
            "message": "Address is wrong. Flat 101, Palm Grove, near Metro Gate, pincode 500090, call 9876543210",
            "now_utc": "2026-12-14T06:00:00Z",
        },
    )
    assert r1.json()["decision"] == "ASK_EXPLICIT_CONFIRMATION"
    tr = json.dumps(client.get("/desk/NDRSAMPLE00014/transcript").json())
    assert "Flat 101" not in tr
    assert "500090" not in tr
    assert "9876543210" not in tr
    assert "[ADDRESS_REDACTED]" in tr
    assert "[PINCODE_REDACTED]" in tr
    assert "[PHONE_REDACTED]" in tr

    r2 = client.post(
        "/ndr/NDRSAMPLE00014/reply",
        json={"message": "Yes, correct", "now_utc": "2026-12-14T06:02:00Z"},
    )
    assert r2.json()["decision"] == "WRITE_EXECUTED"
    mut = app.state.runtime.tms_client.transport.applied_mutations[0]
    assert mut["awb"] == "DLVSAMPLE100013"
    assert set(["line1", "landmark", "city", "pincode"]).issubset(mut["payload"].keys())
    assert mut["payload"]["city"] == "Hyderabad"
