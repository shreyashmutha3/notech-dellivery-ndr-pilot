"""Persistent PostgreSQL repository (via psycopg 3 + DATABASE_URL) with at-rest PII encryption.

Persists across deploys/restarts:
  - opted_out_phones       (SHA-256 phone hashes — permanent STOP list)
  - pii_vault_entries      (Fernet-encrypted raw phone, name, line1, landmark, pincode)
  - ndr_records            (zero-PII public event JSON + Fernet-encrypted state/transcript/pending_action)
  - tms_outbox             (zero-PII payload JSON + Fernet-encrypted wire payload)
  - eval_conversations     (SHA-256 key_hash + Fernet-encrypted key solely to resume in-flight eval sessions)
  - audit_timeline         (immutable zero-PII timeline)
  - dlq_entries            (redacted DLQ)
  - reversal_flags         (idempotent reversal flags)
  - telemetry_events       (zero-PII telemetry)
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

import psycopg
from psycopg.rows import dict_row

from backend.core.crypto import OutboxCipher
from backend.core.telemetry import FORBIDDEN_TELEMETRY_KEYS, TelemetryEvent
from backend.domain.models import (
    AddressHygieneResult,
    AuditEvent,
    DLQEntry,
    NDRRecordState,
    NDRState,
    NormalizedNDREvent,
    OutboxEntry,
    PriorityLane,
)
from backend.store.repository import PilotRepository, _scrub_audit_value


def _deserialize_event(d: dict[str, Any]) -> NormalizedNDREvent:
    hygiene = AddressHygieneResult(
        needs_address_hygiene=bool(d.get("needs_address_hygiene")),
        flags=list(d.get("hygiene_flags") or []),
        pincode_format_valid=bool(d.get("pincode_format_valid", True)),
        pincode_city_consistent=bool(d.get("pincode_city_consistent", True)),
        pincode_serviceable=d.get("pincode_serviceable"),
    )
    return NormalizedNDREvent(
        ndr_key=str(d["ndr_key"]),
        ndr_id=str(d["ndr_id"]),
        awb=str(d["awb"]),
        brand=str(d["brand"]),
        reason_code=str(d["reason_code"]),
        courier_remark=str(d.get("courier_remark") or ""),
        attempt_no=int(d["attempt_no"]),
        attempted_at_utc=str(d["attempted_at_utc"]),
        sla_deadline_utc=str(d["sla_deadline_utc"]),
        payment_mode=str(d["payment_mode"]),
        cod_amount_inr=float(d["cod_amount_inr"]),
        customer_token=str(d["customer_token"]),
        address_token=str(d["address_token"]),
        phone_hash=str(d.get("phone_hash") or ""),
        masked_phone=str(d["masked_phone"]),
        first_name_display=str(d["first_name_display"]),
        declared_language=d.get("declared_language"),
        effective_language=str(d["effective_language"]),
        effective_script=str(d["effective_script"]),
        language_source=str(d["language_source"]),
        confirm_language_preference=bool(d.get("confirm_language_preference")),
        city=str(d["city"]),
        pincode_prefix_3=str(d["pincode_prefix_3"]),
        address_hygiene=hygiene,
        items=list(d.get("items") or []),
        source_channel=str(d.get("source_channel") or "tms_poll"),
        payload_sha256=str(d.get("payload_sha256") or ""),
        is_sunday_attempt=bool(d.get("is_sunday_attempt")),
        warnings=list(d.get("warnings") or []),
    )


class PostgresPilotRepository(PilotRepository):
    """Drop-in persistent PostgreSQL replacement for PilotRepository."""

    backend_name = "postgres"

    def __init__(
        self,
        *,
        database_url: str,
        cipher: OutboxCipher,
        conn_factory: Any = None,
    ) -> None:
        super().__init__()
        self._db_lock = threading.RLock()
        self._database_url = database_url
        self._cipher = cipher
        self._conn_factory = conn_factory
        self._conn = (
            conn_factory()
            if conn_factory is not None
            else psycopg.connect(database_url, autocommit=True, row_factory=dict_row)
        )
        self._init_schema()
        self._hydrate_memory_caches()

    @property
    def at_rest_encryption_configured(self) -> bool:
        return self._cipher.configured

    def _init_schema(self) -> None:
        ddl = """
        CREATE TABLE IF NOT EXISTS dlq_entries (
            dlq_id TEXT PRIMARY KEY,
            ingested_at TEXT NOT NULL,
            source TEXT NOT NULL,
            line_no INTEGER,
            error TEXT NOT NULL,
            detail TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL,
            suspected_ndr_id TEXT,
            status TEXT NOT NULL DEFAULT 'OPEN'
        );

        CREATE TABLE IF NOT EXISTS audit_timeline (
            seq BIGSERIAL PRIMARY KEY,
            ts_utc TEXT NOT NULL,
            ndr_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            actor TEXT NOT NULL,
            lock_version INTEGER,
            idempotency_key TEXT,
            attempt_count INTEGER,
            status_code INTEGER,
            details_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_audit_ndr_id ON audit_timeline (ndr_id, seq);

        CREATE TABLE IF NOT EXISTS reversal_flags (
            idem_key TEXT PRIMARY KEY,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS telemetry_events (
            id BIGSERIAL PRIMARY KEY,
            event TEXT NOT NULL,
            ndr_id TEXT NOT NULL,
            rescued INTEGER NOT NULL,
            cost_inr DOUBLE PRECISION NOT NULL,
            resolution_seconds DOUBLE PRECISION NOT NULL,
            meta_json TEXT NOT NULL,
            ts_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS opted_out_phones (
            phone_hash TEXT PRIMARY KEY,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS pii_vault_entries (
            token TEXT PRIMARY KEY,
            encrypted_blob TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ndr_records (
            ndr_id TEXT PRIMARY KEY,
            event_json TEXT NOT NULL,
            state_encrypted TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tms_outbox (
            idempotency_key TEXT PRIMARY KEY,
            ndr_id TEXT NOT NULL,
            awb TEXT NOT NULL DEFAULT '',
            attempt_no INTEGER NOT NULL,
            mutation_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            wire_payload_encrypted TEXT,
            lane INTEGER NOT NULL,
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL,
            last_status_code INTEGER,
            last_error TEXT,
            response_json TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS eval_conversations (
            conversation_id TEXT PRIMARY KEY,
            key_hash TEXT NOT NULL,
            ndr_id TEXT NOT NULL,
            awb TEXT NOT NULL,
            base_url TEXT NOT NULL,
            api_key_encrypted TEXT,
            created_at TEXT NOT NULL
        );
        """
        with self._db_lock:
            with self._conn.cursor() as cur:
                for stmt in (s.strip() for s in ddl.split(";") if s.strip()):
                    cur.execute(stmt)

    def _hydrate_memory_caches(self) -> None:
        with self._db_lock:
            with self._conn.cursor() as cur:
                # 1. Permanent STOP list (SHA-256 phone hashes)
                cur.execute("SELECT phone_hash FROM opted_out_phones")
                for row in cur.fetchall():
                    self.state_machine.opted_out_phones.add(row["phone_hash"])

                # 2. Encrypted PII vault entries
                cur.execute("SELECT token, encrypted_blob FROM pii_vault_entries")
                for row in cur.fetchall():
                    try:
                        data = self._cipher.decrypt_payload(row["encrypted_blob"])
                    except ValueError:
                        continue
                    self.vault._store[row["token"]] = {str(k): str(v) for k, v in data.items()}
                    if "phone_hash" in data:
                        self.vault._phone_index[str(data["phone_hash"])] = row["token"]

                # 3. NDR conversations & state machine records
                cur.execute("SELECT ndr_id, event_json, state_encrypted FROM ndr_records")
                for row in cur.fetchall():
                    ev_dict = json.loads(row["event_json"])
                    ev = _deserialize_event(ev_dict)
                    try:
                        st = self._cipher.decrypt_payload(row["state_encrypted"])
                    except ValueError:
                        continue
                    rec = NDRRecordState(
                        event=ev,
                        state=NDRState(str(st.get("state", NDRState.INGESTED.value))),
                        owner_type=str(st.get("owner_type", "AI")),
                        owner_agent_id=st.get("owner_agent_id"),
                        lock_version=int(st.get("lock_version", 1)),
                        first_outbound_at=st.get("first_outbound_at"),
                        reminders_sent=int(st.get("reminders_sent", 0)),
                        opted_out=bool(st.get("opted_out", False)),
                        effective_language=str(st.get("effective_language", ev.effective_language)),
                        pending_action=st.get("pending_action"),
                        resolution_action=st.get("resolution_action"),
                        resolved_at=st.get("resolved_at"),
                        cost_inr=float(st.get("cost_inr", 0.0)),
                        transcript=list(st.get("transcript") or []),
                    )
                    if ev.phone_hash and ev.phone_hash in self.state_machine.opted_out_phones:
                        rec.opted_out = True
                        rec.state = NDRState.OPTED_OUT
                    self.state_machine.records[ev.ndr_id] = rec
                    self.state_machine.seen_keys.add(ev.ndr_key)
                    self.state_machine.seen_awb_attempts[f"{ev.awb}:{ev.attempt_no}"] = ev.ndr_id

                # 4. Zero-PII telemetry history
                cur.execute(
                    "SELECT event, ndr_id, rescued, cost_inr, resolution_seconds, meta_json, ts_utc "
                    "FROM telemetry_events ORDER BY id ASC"
                )
                for r in cur.fetchall():
                    self.telemetry.events.append(
                        TelemetryEvent(
                            event=r["event"],
                            ndr_id=r["ndr_id"],
                            rescued=bool(r["rescued"]),
                            cost_inr=float(r["cost_inr"]),
                            resolution_seconds=float(r["resolution_seconds"]),
                            meta=json.loads(r["meta_json"]),
                            ts_utc=r["ts_utc"],
                        )
                    )

        # Persist future telemetry emissions
        orig_emit = self.telemetry.emit

        def persistent_emit(
            *,
            event: str,
            ndr_id: str,
            rescued: bool,
            cost_inr: float,
            resolution_seconds: float,
            meta: dict[str, Any] | None = None,
        ) -> TelemetryEvent:
            te = orig_emit(
                event=event,
                ndr_id=ndr_id,
                rescued=rescued,
                cost_inr=cost_inr,
                resolution_seconds=resolution_seconds,
                meta=meta,
            )
            safe_meta = {
                k: v for k, v in te.meta.items() if k.lower() not in FORBIDDEN_TELEMETRY_KEYS
            }
            with self._db_lock:
                with self._conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO telemetry_events "
                        "(event, ndr_id, rescued, cost_inr, resolution_seconds, meta_json, ts_utc) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (
                            te.event,
                            te.ndr_id,
                            1 if te.rescued else 0,
                            te.cost_inr,
                            te.resolution_seconds,
                            json.dumps(safe_meta, ensure_ascii=False),
                            te.ts_utc,
                        ),
                    )
            return te

        self.telemetry.emit = persistent_emit  # type: ignore[method-assign]

    def save_vault_entry(self, token: str, data: dict[str, str]) -> None:
        encrypted = self._cipher.encrypt_payload({str(k): str(v) for k, v in data.items()})
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO pii_vault_entries (token, encrypted_blob, created_at) "
                    "VALUES (%s, %s, %s) "
                    "ON CONFLICT (token) DO UPDATE SET encrypted_blob = EXCLUDED.encrypted_blob",
                    (token, encrypted, datetime.now(timezone.utc).isoformat()),
                )

    def save_record_state(self, rec: NDRRecordState) -> None:
        public_ev = rec.event.to_public_dict()
        public_ev["phone_hash"] = rec.event.phone_hash
        public_ev["payload_sha256"] = rec.event.payload_sha256
        state_payload = {
            "state": rec.state.value,
            "owner_type": rec.owner_type,
            "owner_agent_id": rec.owner_agent_id,
            "lock_version": rec.lock_version,
            "first_outbound_at": rec.first_outbound_at,
            "reminders_sent": rec.reminders_sent,
            "opted_out": rec.opted_out,
            "effective_language": rec.effective_language,
            "pending_action": rec.pending_action,
            "resolution_action": rec.resolution_action,
            "resolved_at": rec.resolved_at,
            "cost_inr": rec.cost_inr,
            "transcript": rec.transcript,
        }
        state_encrypted = self._cipher.encrypt_payload(state_payload)
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO ndr_records (ndr_id, event_json, state_encrypted, updated_at) "
                    "VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (ndr_id) DO UPDATE SET "
                    "event_json = EXCLUDED.event_json, "
                    "state_encrypted = EXCLUDED.state_encrypted, "
                    "updated_at = EXCLUDED.updated_at",
                    (
                        rec.event.ndr_id,
                        json.dumps(public_ev, ensure_ascii=False),
                        state_encrypted,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )

    def persist_opt_out(self, phone_hash: str) -> None:
        self.state_machine.opted_out_phones.add(phone_hash)
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO opted_out_phones (phone_hash, created_at) "
                    "VALUES (%s, %s) ON CONFLICT (phone_hash) DO NOTHING",
                    (phone_hash, datetime.now(timezone.utc).isoformat()),
                )

    def add_dlq(self, entry: DLQEntry) -> None:
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO dlq_entries "
                    "(dlq_id, ingested_at, source, line_no, error, detail, payload_sha256, suspected_ndr_id, status) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (dlq_id) DO UPDATE SET status = EXCLUDED.status",
                    (
                        entry.dlq_id,
                        entry.ingested_at,
                        entry.source,
                        entry.line_no,
                        entry.error,
                        entry.detail,
                        entry.payload_sha256,
                        entry.suspected_ndr_id,
                        entry.status,
                    ),
                )
            self.dlq.append(entry)

    def list_dlq(self) -> list[dict[str, Any]]:
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT dlq_id, ingested_at, source, line_no, error, detail, payload_sha256, suspected_ndr_id, status "
                    "FROM dlq_entries ORDER BY ingested_at ASC"
                )
                return [dict(r) for r in cur.fetchall()]

    def dlq_count(self) -> int:
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS cnt FROM dlq_entries")
                row = cur.fetchone()
                return int(row["cnt"]) if row else 0

    def append_audit(
        self,
        *,
        ndr_id: str,
        event_type: str,
        actor: str,
        lock_version: int | None = None,
        idempotency_key: str | None = None,
        attempt_count: int | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> AuditEvent:
        safe_details = _scrub_audit_value(details or {})
        ts_utc = datetime.now(timezone.utc).isoformat()
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO audit_timeline "
                    "(ts_utc, ndr_id, event_type, actor, lock_version, idempotency_key, attempt_count, status_code, details_json) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING seq",
                    (
                        ts_utc,
                        ndr_id,
                        event_type,
                        actor,
                        lock_version,
                        idempotency_key,
                        attempt_count,
                        status_code,
                        json.dumps(safe_details, ensure_ascii=False),
                    ),
                )
                row = cur.fetchone()
                seq = int(row["seq"]) if row else 0
        return AuditEvent(
            seq=seq,
            ts_utc=ts_utc,
            ndr_id=ndr_id,
            event_type=event_type,
            actor=actor,
            lock_version=lock_version,
            idempotency_key=idempotency_key,
            attempt_count=attempt_count,
            status_code=status_code,
            details=safe_details,
        )

    def get_timeline(self, ndr_id: str) -> list[dict[str, Any]]:
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT seq, ts_utc, ndr_id, event_type, actor, lock_version, idempotency_key, attempt_count, status_code, details_json "
                    "FROM audit_timeline WHERE ndr_id = %s ORDER BY seq ASC",
                    (ndr_id,),
                )
                rows = cur.fetchall()
        return [
            {
                "seq": r["seq"],
                "ts_utc": r["ts_utc"],
                "ndr_id": r["ndr_id"],
                "event_type": r["event_type"],
                "actor": r["actor"],
                "lock_version": r["lock_version"],
                "idempotency_key": r["idempotency_key"],
                "attempt_count": r["attempt_count"],
                "status_code": r["status_code"],
                "details": json.loads(r["details_json"]),
            }
            for r in rows
        ]

    def get_reversal(self, idem_key: str) -> dict[str, Any] | None:
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute("SELECT payload_json FROM reversal_flags WHERE idem_key = %s", (idem_key,))
                row = cur.fetchone()
                return json.loads(row["payload_json"]) if row else None

    def record_reversal(self, idem_key: str, payload: dict[str, Any]) -> None:
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO reversal_flags (idem_key, payload_json, created_at) "
                    "VALUES (%s, %s, %s) ON CONFLICT (idem_key) DO NOTHING",
                    (idem_key, json.dumps(payload, ensure_ascii=False), datetime.now(timezone.utc).isoformat()),
                )

    def save_outbox(self, entry: OutboxEntry) -> None:
        safe_payload = _scrub_audit_value(entry.payload)
        safe_response = _scrub_audit_value(entry.response) if entry.response is not None else None
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO tms_outbox "
                    "(idempotency_key, ndr_id, awb, attempt_no, mutation_type, payload_json, wire_payload_encrypted, "
                    "lane, status, attempts, last_status_code, last_error, response_json, updated_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (idempotency_key) DO UPDATE SET "
                    "awb = EXCLUDED.awb, wire_payload_encrypted = EXCLUDED.wire_payload_encrypted, "
                    "status = EXCLUDED.status, attempts = EXCLUDED.attempts, "
                    "last_status_code = EXCLUDED.last_status_code, last_error = EXCLUDED.last_error, "
                    "response_json = EXCLUDED.response_json, updated_at = EXCLUDED.updated_at",
                    (
                        entry.idempotency_key,
                        entry.ndr_id,
                        entry.awb,
                        entry.attempt_no,
                        entry.mutation_type,
                        json.dumps(safe_payload, ensure_ascii=False),
                        entry.wire_payload_encrypted,
                        int(entry.lane),
                        entry.status,
                        entry.attempts,
                        entry.last_status_code,
                        entry.last_error,
                        json.dumps(safe_response, ensure_ascii=False) if safe_response is not None else None,
                        entry.updated_at,
                    ),
                )

    @staticmethod
    def _row_to_outbox(r: dict[str, Any]) -> OutboxEntry:
        return OutboxEntry(
            idempotency_key=r["idempotency_key"],
            ndr_id=r["ndr_id"],
            awb=r["awb"] or "",
            attempt_no=int(r["attempt_no"]),
            mutation_type=r["mutation_type"],
            payload=json.loads(r["payload_json"]),
            wire_payload_encrypted=r["wire_payload_encrypted"],
            lane=PriorityLane(int(r["lane"])),
            status=r["status"],
            attempts=int(r["attempts"]),
            last_status_code=r["last_status_code"],
            last_error=r["last_error"],
            response=json.loads(r["response_json"]) if r["response_json"] else None,
            updated_at=r["updated_at"],
        )

    def get_outbox(self, idempotency_key: str) -> OutboxEntry | None:
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute("SELECT * FROM tms_outbox WHERE idempotency_key = %s", (idempotency_key,))
                row = cur.fetchone()
                return self._row_to_outbox(row) if row else None

    def list_outbox(self) -> list[OutboxEntry]:
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute("SELECT * FROM tms_outbox ORDER BY updated_at ASC")
                return [self._row_to_outbox(r) for r in cur.fetchall()]

    def list_pending_outbox(self) -> list[OutboxEntry]:
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute("SELECT * FROM tms_outbox WHERE status = 'PENDING' ORDER BY updated_at ASC")
                return [self._row_to_outbox(r) for r in cur.fetchall()]

    def save_eval_conversation(
        self,
        *,
        conversation_id: str,
        key_hash: str,
        ndr_id: str,
        awb: str,
        base_url: str,
        api_key: str | None = None,
    ) -> None:
        enc_key = (
            self._cipher.encrypt_payload({"api_key": api_key})
            if api_key and self._cipher.configured
            else None
        )
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO eval_conversations "
                    "(conversation_id, key_hash, ndr_id, awb, base_url, api_key_encrypted, created_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (conversation_id) DO NOTHING",
                    (
                        conversation_id,
                        key_hash,
                        ndr_id,
                        awb,
                        base_url,
                        enc_key,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )

    def get_eval_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        with self._db_lock:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT conversation_id, key_hash, ndr_id, awb, base_url, api_key_encrypted "
                    "FROM eval_conversations WHERE conversation_id = %s",
                    (conversation_id,),
                )
                row = cur.fetchone()
        if not row:
            return None
        api_key = None
        if row["api_key_encrypted"]:
            try:
                api_key = self._cipher.decrypt_payload(row["api_key_encrypted"]).get("api_key")
            except ValueError:
                api_key = None
        return {
            "conversation_id": row["conversation_id"],
            "key_hash": row["key_hash"],
            "ndr_id": row["ndr_id"],
            "awb": row["awb"],
            "base_url": row["base_url"],
            "api_key": api_key,
        }

    def close(self) -> None:
        with self._db_lock:
            self._conn.close()
