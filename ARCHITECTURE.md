# Architecture — Notech × Dellivery NDR Rescue Pilot

## 1. High-Level System Diagram

```mermaid
flowchart LR
  subgraph Client["Ops Browser (Vercel)"]
    UI["React + Vite Console\n(ErrorBoundary + Login Gate)"]
  end

  subgraph Backend["FastAPI Backend (Render)"]
    AUTH["Ops Auth\n(HMAC Bearer, fail-closed)"]
    API["API Routers\n/desk/* · /ndr/*/reply · /webhooks/ndr\n/api/eval/conversations* · /health"]
    ORCH["NDROrchestrator\n(per-ndr_id asyncio.Lock,\ntenant-scoped STOP hash)"]
    GR["4-Layer Deterministic Guardrails\n(STOP · Abuse · No-Promise ·\nIST Dates & Pincode Validation)"]
    SM["NDRStateMachine\n(30m SLA · 1-reminder cap ·\nlock_version fencing)"]
    VAULT["PIIVault + OutboxCipher\n(Fernet AES-128-CBC + HMAC)"]
    TMS["TMSClient\n(28 rpm P0-P3 Token Bucket ·\nRetry-After · Circuit Breaker ·\nRead-Before-Retry)"]
    POLL["Background Poller\n(50/page, asyncio.to_thread)"]
  end

  subgraph Data["Persistence (Neon Postgres)"]
    PG[("ndr_records (encrypted state)\npii_vault_entries (encrypted)\ntms_outbox (encrypted wire copy)\nopted_out_phones (SHA-256)\neval_conversations · audit_timeline\ndlq_entries · telemetry_events")]
  end

  subgraph Ext["Dellivery TMS Sandbox"]
    FEED["GET /v1/ndr (paginated / ?awb=)"]
    SHIP["GET/POST /v1/shipments/{awb}/*\n(Idempotency-Key)"]
    PIN["GET /v1/pincodes/{pincode}"]
  end

  UI -- "HTTPS + Bearer Token\n(CORS: Vercel + localhost)" --> AUTH --> API
  API --> ORCH
  POLL -- "P3 backfill (off event loop)" --> TMS
  POLL --> ORCH
  ORCH --> GR --> SM
  ORCH --> VAULT
  ORCH --> TMS
  ORCH --> PG
  SM --> PG
  TMS --> PG
  TMS -- "Bearer key + Idempotency-Key" --> FEED
  TMS --> SHIP
  TMS --> PIN
```

---

## 2. End-to-End Request Flow

1. **Dual-Path Ingestion:** Background poller fetches `GET /v1/ndr` (50/page on `P3_POLL_BACKFILL`) inside `asyncio.to_thread` alongside `POST /webhooks/ndr`, deduplicating on `(ndr_id, attempt_no)` and `(awb, attempt_no)`. Malformed JSONL lines go to the redacted **DLQ** (`line_no`, `error`, `detail`, `payload_sha256` — zero raw PII).
2. **PII Boundary & Normalization:** `PIIVault` immediately tokenizes `phone`, `full_name`, `line1`, and `pincode` (`<PII:PHONE_...>`, `<PII:ADDR_...>`), infers fallback language from city when `preferred_language` is `null` (613/2,000 rows), and checks address hygiene using `courier_remark` + pincode checks (not just numeric prefixes on `line1`).
3. **4-Layer Deterministic Guardrails (Before Any Write or LLM):**
   - **Layer 1 — Opt-Out:** Explicit EN/Hinglish/HI/TA opt-outs trigger `P0_OPT_OUT_SLA` TMS opt-out (`{}`) and permanent suppression. Idioms like `"stop wasting my time"` are excluded so they route to abuse handling instead.
   - **Layer 2 — Abuse / Escalation:** Closes politely with zero TMS write and keeps reminders permanently off. Repeated abuse stays suppressed; a later real request hands off to the Gurugram human desk (`ESCALATED_DESK`, `owner_type=HUMAN`, zero write).
   - **Layer 3 — No-Promise:** Blocks refund, discount, cashback, or free-delivery demands across all four languages.
   - **Layer 4 — Confirmation & Domain Validation:** Requires an explicit confirmation turn before any mutation. Enforces IST `today..+3 days` (no Sundays), slots in `{morning, afternoon, evening}`, and 6-digit serviceable pincodes (rejecting truncated 5-digit pincodes).
4. **Chained Operational Flows:** Because the live TMS leaves `status="NDR"` and `next_attempt=null` after `ADDRESS_UPDATED` and `PAYMENT_LINK_SENT`, the orchestrator keeps the thread open (`OUTBOUND_SENT`) and asks for a preferred delivery date and slot to complete `REATTEMPT_SCHEDULED`.
5. **Safe TMS Write-Back:** Every write is persisted to `tms_outbox` **before** sending (with Fernet-encrypted wire payload). After a timeout or `5xx`, `TMSClient` calls `GET /v1/shipments/{awb}` and compares **exact values** (date+slot, address fields, `PREPAID_PENDING`, `opted_out`) before deciding whether to retry. `429 Retry-After` backs off without tripping the `5xx` circuit breaker.
6. **Human Ops Console:** All `/desk/*` and `/ndr/{id}/reply` endpoints require a valid Bearer token issued by `POST /auth/login` (fail-closed `503`/`401`). Optimistic locking via `X-Lock-Version` prevents conflicting takeovers (`HTTP 409 Conflict`).

---

## 3. Data Model (PostgreSQL via `DATABASE_URL`)

| Table | Stored Data | At-Rest Privacy |
| :--- | :--- | :--- |
| `pii_vault_entries` | `token`, `encrypted_blob`, `created_at` | **Fernet-encrypted** phone, full name, `line1`, `landmark`, `pincode` |
| `ndr_records` | `ndr_id`, `event_json`, `state_encrypted`, `updated_at` | Public fields zero-PII; transcript, `pending_action`, state, lock **Fernet-encrypted** |
| `tms_outbox` | `idempotency_key`, `ndr_id`, `awb`, `mutation_type`, `payload_json`, `wire_payload_encrypted`, `status`, `attempts` | `payload_json` scrubbed; exact wire payload **Fernet-encrypted** |
| `opted_out_phones` | `phone_hash`, `created_at` | SHA-256 hash only (scoped per `key_hash` in `/api/eval`) |
| `eval_conversations` | `conversation_id`, `key_hash`, `ndr_id`, `awb`, `base_url`, `api_key_encrypted` | SHA-256 `key_hash`; key **Fernet-encrypted** solely to resume in-flight eval turns across restarts |
| `audit_timeline` | `seq`, `ts_utc`, `ndr_id`, `event_type`, `actor`, `lock_version`, `idempotency_key`, `status_code`, `details_json` | Append-only, scrubbed, zero raw PII |
| `dlq_entries` | `dlq_id`, `line_no`, `error`, `detail`, `payload_sha256` | Zero raw PII |
| `reversal_flags` | `idem_key`, `payload_json`, `created_at` | Idempotent reversal escalation flags (never overwrites prior resolution) |
| `telemetry_events` | `event`, `ndr_id`, `rescued`, `cost_inr`, `resolution_seconds`, `meta_json` | Forbidden PII keys stripped before insert |

Local zero-Docker development defaults to SQLite WAL (`DB_BACKEND=sqlite`); `tests/conftest.py` isolates unit tests in memory (`DB_BACKEND=memory`).

---

## 4. Key Trade-Offs

| Decision | Trade-Off & Rationale |
| :--- | :--- |
| **Deterministic rules before optional LLM** | Guarantees zero-latency (`<2ms`) compliance on `STOP`, abuse, banned promises, Sunday dates, and 5-digit pincodes without risking hallucinations or sending PII to third-party APIs. Complex free-form phrasing falls back to clarifying questions rather than guessing. |
| **Fernet-encrypted Postgres rows vs. external KMS** | Zero extra cloud service needed for the pilot while keeping raw PII, transcripts, and outbox wire payloads encrypted at rest under `OUTBOX_ENCRYPTION_KEY`. Production would swap in AWS KMS / envelope encryption with automated key rotation. |
| **Synchronous `psycopg` + `asyncio.to_thread` poller** | Simple single-dependency stack (`psycopg[binary]`). Moving polled ingestion off the event loop cut live eval-hook max latency from `71.3s` to `2.9s`. Multi-worker scale would add a connection pool (`psycopg_pool`) and Redis-backed rate limiting (`REDIS_URL`). |
| **Per-tenant `phone_hash` scoping in `/api/eval`** | Prevents shared sandbox phone numbers from causing cross-tenant `STOP` bleed on shared Postgres, while still persisting `STOP` permanently for each tenant across restarts. |
| **Encrypted `api_key_encrypted` in `eval_conversations`** | Required so `POST /api/eval/conversations/{id}/messages` (which receives only `{"text"}`) can finish writing to the TMS after a server restart. Plaintext keys are never logged or stored; omitted if `OUTBOX_ENCRYPTION_KEY` is unset. |
| **Retiring legacy `/desk` HTML (`410 Gone`)** | Removes an unauthenticated UI surface in favor of the login-protected React console on Vercel. |
| **Stateless HMAC ops session vs. full OAuth/SSO** | Fast, zero-dependency, fail-closed login (`OPS_USERNAME`/`OPS_PASSWORD`) ideal for pilot demo. Production should move to SSO/RBAC with per-agent identity and audit attribution. |
| **Non-live Executive/Simulator/Economics tabs** | Kept clearly labeled as `(Dataset)`, `(Local)`, `(Estimates)` to preserve stakeholder storytelling while the `Live Desk Console` tab talks strictly to live FastAPI endpoints. |
