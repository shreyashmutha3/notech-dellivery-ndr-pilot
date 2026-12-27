"""Tests for PostgresPilotRepository (via DATABASE_URL) and at-rest PII encryption.

Uses an in-memory fake psycopg connection so CI/offline tests verify:
  - Config auto-selects db_backend='postgres' when DATABASE_URL is set.
  - Raw phone, name, address, pincode, transcript, and eval API keys are NEVER stored in plaintext.
  - Full state (STOP list, vault entries, conversations, outbox, eval sessions) survives a restart.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.core.config import Settings
from backend.core.crypto import OutboxCipher
from backend.domain.models import NDRState, OutboxEntry, PriorityLane
from backend.integrations.tms_client import MockTMSTransport, TMSClient
from backend.pipeline.orchestrator import NDROrchestrator
from backend.store.postgres_repository import PostgresPilotRepository

ROOT = Path(__file__).resolve().parent.parent


class _FakeCursor:
    def __init__(self, tables: dict[str, list[dict[str, Any]]], seqs: dict[str, int]) -> None:
        self.tables = tables
        self.seqs = seqs
        self._results: list[dict[str, Any]] = []

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        s = " ".join(sql.strip().split())
        low = s.lower()
        self._results = []

        if low.startswith("create table") or low.startswith("create index"):
            return
        if low.startswith("insert into pii_vault_entries"):
            tok, blob, ts = params
            self._upsert("pii_vault_entries", "token", {"token": tok, "encrypted_blob": blob, "created_at": ts})
        elif low.startswith("select token, encrypted_blob from pii_vault_entries"):
            self._results = list(self.tables["pii_vault_entries"])
        elif low.startswith("insert into ndr_records"):
            ndr_id, ev_j, st_e, ts = params
            self._upsert("ndr_records", "ndr_id", {"ndr_id": ndr_id, "event_json": ev_j, "state_encrypted": st_e, "updated_at": ts})
        elif low.startswith("select ndr_id, event_json, state_encrypted from ndr_records"):
            self._results = list(self.tables["ndr_records"])
        elif low.startswith("insert into opted_out_phones"):
            ph, ts = params
            if not any(r["phone_hash"] == ph for r in self.tables["opted_out_phones"]):
                self.tables["opted_out_phones"].append({"phone_hash": ph, "created_at": ts})
        elif low.startswith("select phone_hash from opted_out_phones"):
            self._results = list(self.tables["opted_out_phones"])
        elif low.startswith("insert into telemetry_events"):
            ev, ndr_id, rescued, cost, res_s, meta, ts = params
            self.seqs["telemetry"] += 1
            self.tables["telemetry_events"].append({
                "id": self.seqs["telemetry"], "event": ev, "ndr_id": ndr_id,
                "rescued": rescued, "cost_inr": cost, "resolution_seconds": res_s,
                "meta_json": meta, "ts_utc": ts,
            })
        elif low.startswith("select event, ndr_id, rescued"):
            self._results = list(self.tables["telemetry_events"])
        elif low.startswith("insert into audit_timeline"):
            ts, ndr_id, ev_t, actor, lv, ik, ac, sc, dj = params
            self.seqs["audit"] += 1
            row = {
                "seq": self.seqs["audit"], "ts_utc": ts, "ndr_id": ndr_id, "event_type": ev_t,
                "actor": actor, "lock_version": lv, "idempotency_key": ik,
                "attempt_count": ac, "status_code": sc, "details_json": dj,
            }
            self.tables["audit_timeline"].append(row)
            self._results = [{"seq": row["seq"]}]
        elif low.startswith("select seq, ts_utc, ndr_id"):
            self._results = [r for r in self.tables["audit_timeline"] if r["ndr_id"] == params[0]]
        elif low.startswith("insert into tms_outbox"):
            ik, ndr_id, awb, att_no, mt, pj, wpe, lane, status, attempts, lsc, le, rj, ua = params
            self._upsert("tms_outbox", "idempotency_key", {
                "idempotency_key": ik, "ndr_id": ndr_id, "awb": awb, "attempt_no": att_no,
                "mutation_type": mt, "payload_json": pj, "wire_payload_encrypted": wpe,
                "lane": lane, "status": status, "attempts": attempts, "last_status_code": lsc,
                "last_error": le, "response_json": rj, "updated_at": ua,
            })
        elif low.startswith("select * from tms_outbox where idempotency_key"):
            self._results = [r for r in self.tables["tms_outbox"] if r["idempotency_key"] == params[0]]
        elif low.startswith("select * from tms_outbox where status = 'pending'"):
            self._results = [r for r in self.tables["tms_outbox"] if r["status"] == "PENDING"]
        elif low.startswith("select * from tms_outbox"):
            self._results = list(self.tables["tms_outbox"])
        elif low.startswith("insert into eval_conversations"):
            cid, kh, nid, awb, burl, enc_k, ts = params
            if not any(r["conversation_id"] == cid for r in self.tables["eval_conversations"]):
                self.tables["eval_conversations"].append({
                    "conversation_id": cid, "key_hash": kh, "ndr_id": nid,
                    "awb": awb, "base_url": burl, "api_key_encrypted": enc_k, "created_at": ts,
                })
        elif low.startswith("select conversation_id, key_hash"):
            self._results = [r for r in self.tables["eval_conversations"] if r["conversation_id"] == params[0]]

    def _upsert(self, table: str, key: str, row: dict[str, Any]) -> None:
        rows = self.tables[table]
        for i, existing in enumerate(rows):
            if existing[key] == row[key]:
                rows[i] = row
                return
        rows.append(row)

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._results)

    def fetchone(self) -> dict[str, Any] | None:
        return self._results[0] if self._results else None


class _FakePostgresConn:
    def __init__(self, tables: dict[str, list[dict[str, Any]]], seqs: dict[str, int]) -> None:
        self.tables = tables
        self.seqs = seqs

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self.tables, self.seqs)

    def close(self) -> None:
        return None


def test_config_auto_selects_postgres_from_database_url(monkeypatch) -> None:
    monkeypatch.delenv("DB_BACKEND", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@host:5432/ndr")
    settings = Settings.from_env(enable_background_poller=False)
    assert settings.db_backend == "postgres"
    assert settings.database_url == "postgresql://user:pass@host:5432/ndr"


def test_postgres_repo_encrypts_all_pii_at_rest_and_survives_restart() -> None:
    tables: dict[str, list[dict[str, Any]]] = {
        "pii_vault_entries": [],
        "ndr_records": [],
        "opted_out_phones": [],
        "telemetry_events": [],
        "audit_timeline": [],
        "tms_outbox": [],
        "eval_conversations": [],
        "dlq_entries": [],
        "reversal_flags": [],
    }
    seqs = {"audit": 0, "telemetry": 0}
    secret = "pg-test-encryption-key-2026"
    now = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)

    raw_line = (ROOT / "ndr_events.jsonl").read_text(encoding="utf-8").splitlines()[0]
    raw_obj = json.loads(raw_line)
    raw_phone = str(raw_obj["customer"]["phone"])
    raw_line1 = str(raw_obj["address"]["line1"])
    raw_pin = str(raw_obj["address"]["pincode"])
    ndr_id = str(raw_obj["ndr_id"])

    # Instance 1: ingest, process turn 1, persist eval conversation, opt-out a second shipment
    repo1 = PostgresPilotRepository(
        database_url="postgresql://fake/db",
        cipher=OutboxCipher(secret),
        conn_factory=lambda: _FakePostgresConn(tables, seqs),
    )
    orch1 = NDROrchestrator(
        repository=repo1,
        tms_client=TMSClient(transport=MockTMSTransport(seed_path=ROOT / "ndr_events.jsonl"), outbox_store=repo1, outbox_cipher=OutboxCipher(secret)),
    )
    orch1.ingest_raw_bytes(raw_line.encode("utf-8"))
    r1 = asyncio.run(orch1.handle_reply(ndr_id=ndr_id, message="Deliver tomorrow morning", now_utc=now))
    assert r1["decision"] == "ASK_EXPLICIT_CONFIRMATION"
    repo1.persist_opt_out("hash-stop-user-1")
    repo1.save_eval_conversation(
        conversation_id="eval_restart1",
        key_hash="sha256hash",
        ndr_id=ndr_id,
        awb=raw_obj["awb"],
        base_url="https://d2fx6o52qv8n2b.cloudfront.net",
        api_key="dlv_super_secret_key",
    )
    repo1.close()

    # Verify ZERO plaintext phone, street address, pincode, or API key anywhere in Postgres rows!
    raw_db_dump = json.dumps(tables, ensure_ascii=False)
    for sensitive in (raw_phone[-10:], raw_line1, raw_pin, "dlv_super_secret_key", "Deliver tomorrow morning"):
        assert sensitive not in raw_db_dump, f"Plaintext leak found in Postgres table dump: {sensitive!r}"

    # Instance 2: simulated restart with same OUTBOX_ENCRYPTION_KEY
    repo2 = PostgresPilotRepository(
        database_url="postgresql://fake/db",
        cipher=OutboxCipher(secret),
        conn_factory=lambda: _FakePostgresConn(tables, seqs),
    )
    try:
        assert "hash-stop-user-1" in repo2.state_machine.opted_out_phones
        restored = repo2.state_machine.get(ndr_id)
        assert restored is not None
        assert restored.state == NDRState.AWAITING_CONFIRMATION
        assert restored.pending_action == {"action": "reattempt", "target_date": "2026-12-15", "slot": "morning"}
        # Vault rehydrates exact phone & address after restart!
        assert repo2.vault.rehydrate_phone(restored.event.customer_token) == raw_phone[-10:]
        assert repo2.vault.rehydrate_address(restored.event.address_token)["line1"] == raw_line1
        # Eval conversation resumes seamlessly with decrypted key
        ev_c = repo2.get_eval_conversation("eval_restart1")
        assert ev_c is not None and ev_c["api_key"] == "dlv_super_secret_key"
        # Turn 2 confirmation completes after restart!
        t2 = MockTMSTransport(seed_path=ROOT / "ndr_events.jsonl")
        orch2 = NDROrchestrator(
            repository=repo2,
            tms_client=TMSClient(transport=t2, outbox_store=repo2, outbox_cipher=OutboxCipher(secret)),
        )
        r2 = asyncio.run(orch2.handle_reply(ndr_id=ndr_id, message="Yes, correct", now_utc=now))
        assert r2["decision"] == "WRITE_EXECUTED"
        assert r2["state"] == "RESOLVED"
        assert len(t2.applied_mutations) == 1
    finally:
        repo2.close()
