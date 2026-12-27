"""Tests for full localization (zero internal jargon), full address preview before write,
exact change summaries, post-abuse suppression, and concurrent duplicate message locking.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from backend.integrations.tms_client import MockTMSTransport, TMSClient
from backend.pipeline.orchestrator import NDROrchestrator
from backend.store.repository import PilotRepository

ROOT = Path(__file__).resolve().parent.parent

BANNED_INTERNAL_JARGON = ("reattempt", "rto", "address_update", "opt-out", "opted out")


def _seed_bytes(index: int) -> bytes:
    return (ROOT / "ndr_events.jsonl").read_text(encoding="utf-8").splitlines()[index].encode("utf-8")


def _make_orch() -> tuple[PilotRepository, MockTMSTransport, NDROrchestrator]:
    repo = PilotRepository()
    transport = MockTMSTransport(seed_path=ROOT / "ndr_events.jsonl")
    tms = TMSClient(transport=transport, outbox_store=repo, max_retries=2, base_backoff_seconds=0.01)
    return repo, transport, NDROrchestrator(repository=repo, tms_client=tms)


def _assert_no_jargon(text: str) -> None:
    low = text.lower()
    for term in BANNED_INTERNAL_JARGON:
        assert term not in low, f"Found internal jargon {term!r} in customer reply: {text!r}"


def test_multilingual_confirmations_and_final_messages_zero_jargon() -> None:
    now = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)  # Monday IST

    # 1. English reattempt (line 0)
    repo, transport, orch = _make_orch()
    raw = _seed_bytes(0)
    ndr_id = json.loads(raw)["ndr_id"]
    orch.ingest_raw_bytes(raw)
    r1 = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="Deliver tomorrow morning", now_utc=now))
    _assert_no_jargon(r1["reply"])
    assert "2026-12-15" in r1["reply"] and "morning" in r1["reply"].lower()
    r2 = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="Yes, correct", now_utc=now))
    _assert_no_jargon(r2["reply"])
    assert "2026-12-15" in r2["reply"] and "morning" in r2["reply"].lower()

    # 2. Hinglish reattempt (line 1)
    raw = _seed_bytes(1)
    ndr_id = json.loads(raw)["ndr_id"]
    orch.ingest_raw_bytes(raw)
    r1 = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="Kal subah bhej dena", now_utc=now))
    _assert_no_jargon(r1["reply"])
    assert "2026-12-15" in r1["reply"] and "subah" in r1["reply"].lower()
    r2 = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="Haan sahi hai", now_utc=now))
    _assert_no_jargon(r2["reply"])
    assert "2026-12-15" in r2["reply"] and "subah" in r2["reply"].lower()

    # 3. Devanagari Hindi prepaid (line 5 is COD_NOT_READY)
    raw = _seed_bytes(5)
    ndr_id = json.loads(raw)["ndr_id"]
    orch.ingest_raw_bytes(raw)
    r1 = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="मैं ऑनलाइन भुगतान करना चाहता हूँ", now_utc=now))
    _assert_no_jargon(r1["reply"])
    assert "पुष्टि" in r1["reply"] and "ऑनलाइन भुगतान" in r1["reply"]
    r2 = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="हाँ, सही है", now_utc=now))
    _assert_no_jargon(r2["reply"])
    assert "https://pay.dellivery.example/" in r2["reply"]
    assert "लंबित" in r2["reply"]

    # 4. Tamil refusal / return cancellation (line 2)
    raw = _seed_bytes(2)
    ndr_id = json.loads(raw)["ndr_id"]
    orch.ingest_raw_bytes(raw)
    r1 = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="நான் ஆர்டர் செய்யவில்லை, திருப்பி அனுப்புங்கள்", now_utc=now))
    _assert_no_jargon(r1["reply"])
    assert "உறுதி" in r1["reply"] and "திருப்பி" in r1["reply"]
    r2 = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="ஆம், சரி", now_utc=now))
    _assert_no_jargon(r2["reply"])
    assert "ரத்து" in r2["reply"] and "திருப்பி" in r2["reply"]

    # 5. Tamil customer sending bare 5-digit pincode preserves Tamil reply
    raw = _seed_bytes(3)
    ndr_id = json.loads(raw)["ndr_id"]
    orch.ingest_raw_bytes(raw)
    asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="முகவரி தவறு, 12 எல்எல் சாலை, கோவில் அருகில், 60001", now_utc=now))
    r_pin = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="60001", now_utc=now))
    _assert_no_jargon(r_pin["reply"])
    assert "அஞ்சல் குறியீடு" in r_pin["reply"]


def test_address_confirmation_shows_full_address_while_transcript_and_outbox_redact() -> None:
    now = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)
    repo, transport, orch = _make_orch()
    raw = _seed_bytes(4)
    obj = json.loads(raw)
    ndr_id = obj["ndr_id"]
    city = obj["address"]["city"]
    orch.ingest_raw_bytes(raw)

    r1 = asyncio.run(
        orch.handle_reply(
            ndr_id=ndr_id,
            message="The address is wrong. Flat 402 Rose Tower, near Metro Gate 2, 560038",
            now_utc=now,
        )
    )
    assert r1["decision"] == "ASK_EXPLICIT_CONFIRMATION"
    _assert_no_jargon(r1["reply"])
    # Customer MUST see full line1, landmark, city, and pincode before write
    for expected in ("Flat 402 Rose Tower", "Metro Gate 2", city, "560038"):
        assert expected in r1["reply"], f"Missing {expected!r} in confirmation: {r1['reply']!r}"

    # Stored transcript & pending_action exposure must NOT leak raw address/pincode
    rec = repo.state_machine.get(ndr_id)
    assert rec is not None
    stored_text = json.dumps(rec.transcript)
    assert "Flat 402 Rose Tower" not in stored_text
    assert "560038" not in stored_text

    # After explicit confirmation, final message states exact updated address, outbox stays tokenized
    r2 = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="Yes, correct", now_utc=now))
    assert r2["decision"] == "WRITE_EXECUTED"
    _assert_no_jargon(r2["reply"])
    for expected in ("Flat 402 Rose Tower", "Metro Gate 2", city, "560038"):
        assert expected in r2["reply"]

    outbox_dump = json.dumps([e.payload for e in repo._outbox_records.values()])
    assert "Flat 402 Rose Tower" not in outbox_dump
    assert "560038" not in outbox_dump
    audit_dump = json.dumps(repo.get_timeline(ndr_id))
    assert "Flat 402 Rose Tower" not in audit_dump
    assert "560038" not in audit_dump


def test_post_abuse_suppresses_reminders_and_all_further_automated_messages() -> None:
    now = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)
    repo, transport, orch = _make_orch()
    raw = _seed_bytes(0)
    ndr_id = json.loads(raw)["ndr_id"]
    orch.ingest_raw_bytes(raw)

    r1 = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="Stop wasting my time, worst company!", now_utc=now))
    assert r1["decision"] == "ESCALATE_NO_WRITE"
    assert r1["state"] == "CLOSED_POLITELY"
    assert r1["tms_write"] is None
    _assert_no_jargon(r1["reply"])

    # Reminder must be permanently suppressed after abuse
    assert repo.state_machine.send_reminder(ndr_id) is False

    # Any follow-up message gets zero automated reply and zero TMS writes
    r2 = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="Deliver tomorrow morning", now_utc=now))
    assert r2["decision"] == "ABUSE_SUPPRESSED"
    assert r2["reply"] is None
    assert r2["tms_write"] is None
    assert len(transport.applied_mutations) == 0


def test_concurrent_duplicate_confirmations_execute_exactly_one_tms_write() -> None:
    now = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)
    repo, transport, orch = _make_orch()
    raw = _seed_bytes(0)
    ndr_id = json.loads(raw)["ndr_id"]
    orch.ingest_raw_bytes(raw)

    r1 = asyncio.run(orch.handle_reply(ndr_id=ndr_id, message="Deliver tomorrow morning", now_utc=now))
    assert r1["decision"] == "ASK_EXPLICIT_CONFIRMATION"

    async def _fire_duplicates() -> list[dict]:
        return list(
            await asyncio.gather(
                orch.handle_reply(ndr_id=ndr_id, message="Yes, correct", now_utc=now),
                orch.handle_reply(ndr_id=ndr_id, message="Yes, correct", now_utc=now),
                orch.handle_reply(ndr_id=ndr_id, message="Yes, correct", now_utc=now),
            )
        )

    results = asyncio.run(_fire_duplicates())
    assert len(transport.applied_mutations) == 1
    assert sum(1 for r in results if r["decision"] == "WRITE_EXECUTED") == 1
