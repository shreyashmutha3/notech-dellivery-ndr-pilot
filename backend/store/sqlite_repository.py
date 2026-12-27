"""Zero-Docker persistent SQLite repository (WAL mode) for the Dellivery NDR Rescue Pilot.

Built entirely on Python's stdlib sqlite3 — zero Docker containers or external services needed.
Persists redacted DLQ entries, immutable append-only audit timelines, idempotent reversal flags,
zero-PII telemetry events, and hashed opt-out blocklists across restarts.

For multi-node cloud production without Docker, swap for managed Postgres (e.g., Neon).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.core.pii_vault import PIIVault
from backend.core.telemetry import FORBIDDEN_TELEMETRY_KEYS, TelemetryEmitter, TelemetryEvent
from backend.domain.models import AuditEvent, DLQEntry, OutboxEntry, PriorityLane
from backend.domain.state_machine import NDRStateMachine
from backend.store.repository import PilotRepository, _scrub_audit_value


class SQLitePilotRepository(PilotRepository):
    """Drop-in persistent SQLite (WAL) replacement for the in-memory PilotRepository."""

    backend_name = "sqlite"

    def __init__(self, db_path: str | Path = "data/ndr_pilot.db") -> None:
        super().__init__()
        self._db_lock = threading.RLock()
        self.db_path_str = str(db_path)
        if self.db_path_str != ":memory:":
            Path(self.db_path_str).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path_str, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._hydrate_memory_caches()

    def _init_schema(self) -> None:
        with self._db_lock:
            cur = self._conn.cursor()
            if self.db_path_str != ":memory:":
                cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.executescript(
                """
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
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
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
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event TEXT NOT NULL,
                    ndr_id TEXT NOT NULL,
                    rescued INTEGER NOT NULL,
                    cost_inr REAL NOT NULL,
                    resolution_seconds REAL NOT NULL,
                    meta_json TEXT NOT NULL,
                    ts_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS opted_out_phones (
                    phone_hash TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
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
                """
            )
            # Safe additive migration for pre-existing local SQLite databases
            cols = {r["name"] for r in cur.execute("PRAGMA table_info(tms_outbox)").fetchall()}
            if "awb" not in cols:
                cur.execute("ALTER TABLE tms_outbox ADD COLUMN awb TEXT NOT NULL DEFAULT ''")
            if "wire_payload_encrypted" not in cols:
                cur.execute("ALTER TABLE tms_outbox ADD COLUMN wire_payload_encrypted TEXT")
            self._conn.commit()

    def _hydrate_memory_caches(self) -> None:
        with self._db_lock:
            # Load permanent opt-out phone hashes
            rows = self._conn.execute("SELECT phone_hash FROM opted_out_phones").fetchall()
            for r in rows:
                self.state_machine.opted_out_phones.add(r["phone_hash"])

            # Load prior telemetry events so KPI summaries survive restart
            trows = self._conn.execute(
                "SELECT event, ndr_id, rescued, cost_inr, resolution_seconds, meta_json, ts_utc "
                "FROM telemetry_events ORDER BY id ASC"
            ).fetchall()
            for r in trows:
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

        # Hook telemetry.emit to also persist zero-PII rows to SQLite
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
                self._conn.execute(
                    "INSERT INTO telemetry_events (event, ndr_id, rescued, cost_inr, resolution_seconds, meta_json, ts_utc) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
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
                self._conn.commit()
            return te

        self.telemetry.emit = persistent_emit  # type: ignore[method-assign]

    def persist_opt_out(self, phone_hash: str) -> None:
        self.state_machine.opted_out_phones.add(phone_hash)
        with self._db_lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO opted_out_phones (phone_hash, created_at) VALUES (?, ?)",
                (phone_hash, datetime.now(timezone.utc).isoformat()),
            )
            self._conn.commit()

    def add_dlq(self, entry: DLQEntry) -> None:
        with self._db_lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO dlq_entries "
                "(dlq_id, ingested_at, source, line_no, error, detail, payload_sha256, suspected_ndr_id, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
            self._conn.commit()
            self.dlq.append(entry)

    def list_dlq(self) -> list[dict[str, Any]]:
        with self._db_lock:
            rows = self._conn.execute(
                "SELECT dlq_id, ingested_at, source, line_no, error, detail, payload_sha256, suspected_ndr_id, status "
                "FROM dlq_entries ORDER BY rowid ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def dlq_count(self) -> int:
        with self._db_lock:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM dlq_entries").fetchone()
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
            cur = self._conn.execute(
                "INSERT INTO audit_timeline "
                "(ts_utc, ndr_id, event_type, actor, lock_version, idempotency_key, attempt_count, status_code, details_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
            self._conn.commit()
            seq = int(cur.lastrowid or 0)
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
            rows = self._conn.execute(
                "SELECT seq, ts_utc, ndr_id, event_type, actor, lock_version, idempotency_key, attempt_count, status_code, details_json "
                "FROM audit_timeline WHERE ndr_id = ? ORDER BY seq ASC",
                (ndr_id,),
            ).fetchall()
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
            row = self._conn.execute(
                "SELECT payload_json FROM reversal_flags WHERE idem_key = ?",
                (idem_key,),
            ).fetchone()
            return json.loads(row["payload_json"]) if row else None

    def record_reversal(self, idem_key: str, payload: dict[str, Any]) -> None:
        with self._db_lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO reversal_flags (idem_key, payload_json, created_at) VALUES (?, ?, ?)",
                (idem_key, json.dumps(payload, ensure_ascii=False), datetime.now(timezone.utc).isoformat()),
            )
            self._conn.commit()

    def save_outbox(self, entry: OutboxEntry) -> None:
        """Persist intended TMS write (zero raw PII in payload_json; encrypted wire copy) BEFORE send."""
        safe_payload = _scrub_audit_value(entry.payload)
        safe_response = _scrub_audit_value(entry.response) if entry.response is not None else None
        with self._db_lock:
            self._conn.execute(
                "INSERT INTO tms_outbox "
                "(idempotency_key, ndr_id, awb, attempt_no, mutation_type, payload_json, wire_payload_encrypted, "
                "lane, status, attempts, last_status_code, last_error, response_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(idempotency_key) DO UPDATE SET "
                "awb=excluded.awb, wire_payload_encrypted=excluded.wire_payload_encrypted, "
                "status=excluded.status, attempts=excluded.attempts, "
                "last_status_code=excluded.last_status_code, last_error=excluded.last_error, "
                "response_json=excluded.response_json, updated_at=excluded.updated_at",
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
            self._conn.commit()

    def _row_to_outbox(self, r: sqlite3.Row) -> OutboxEntry:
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
            row = self._conn.execute(
                "SELECT * FROM tms_outbox WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return self._row_to_outbox(row) if row else None

    def list_outbox(self) -> list[OutboxEntry]:
        with self._db_lock:
            rows = self._conn.execute("SELECT * FROM tms_outbox ORDER BY updated_at ASC").fetchall()
            return [self._row_to_outbox(r) for r in rows]

    def list_pending_outbox(self) -> list[OutboxEntry]:
        with self._db_lock:
            rows = self._conn.execute(
                "SELECT * FROM tms_outbox WHERE status = 'PENDING' ORDER BY updated_at ASC"
            ).fetchall()
            return [self._row_to_outbox(r) for r in rows]

    def close(self) -> None:
        with self._db_lock:
            self._conn.close()
