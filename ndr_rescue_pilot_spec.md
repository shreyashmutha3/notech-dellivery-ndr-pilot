# Dellivery NDR Rescue Pilot — End-to-End Engineering & AI Specification

**Version:** 1.1 (Dataset-Grounded)  
**Target Ops Team:** Gurugram Last-Mile NDR Desk (40 agents)  
**Source of Truth:**
- [client_brief.md](file:///c:/accojob.project/client_brief.md) — Business goals, RTO targets, compliance/policy rules, scheduling constraints
- [kickoff_transcript.md](file:///c:/accojob.project/kickoff_transcript.md) — TMS API behavior, reliability quirks, language/script realities, escalation rules, unit economics
- [README.md](file:///c:/accojob.project/README.md) — Pilot pack overview & sandbox bootstrap (`POST /v1/sandbox/tenants` on `https://d2fx6o52qv8n2b.cloudfront.net`)
- [ndr_events.jsonl](file:///c:/accojob.project/ndr_events.jsonl) — 2,000 seeded NDR events (`NDRSAMPLE00001`–`NDRSAMPLE02000`)
- [sample_conversations.jsonl](file:///c:/accojob.project/sample_conversations.jsonl) — 300 gold-labeled multilingual evaluation conversations

> [!NOTE]
> **Dataset Reconciliation Note (`NDRSAMPLE00547`):** The prompt references `NDRSAMPLE00001`–`NDRSAMPLE00547` with `NDRSAMPLE00547` truncated/incomplete (typical of a capped file preview or interrupted stream). On disk in this workspace, [ndr_events.jsonl](file:///c:/accojob.project/ndr_events.jsonl) actually contains **2,000 complete, valid JSONL lines** (`NDRSAMPLE00001`–`NDRSAMPLE02000`, `0` parse errors), and `NDRSAMPLE00547` (line 547) is intact (`The Souled Store`, `COD_NOT_READY`, `Patna`, `cod_amount: 1049`, `preferred_language: "hi"`). Both the full 2,000-row and the 1–547 slice distributions are documented below, and the ingestion layer is still engineered defensively to quarantine truncated/corrupt records (such as an interrupted `NDRSAMPLE00547` line) without failing a batch.

---

## Executive Summary & Pilot Targets

| Metric | Baseline | 4-Week Pilot Target | Notes / Source |
| :--- | :--- | :--- | :--- |
| First-attempt COD NDR rate | ~18% | Context metric | Downstream trigger volume |
| Customer reach rate | ~35% (spreadsheet calls) | ≥ 90% automated chat outreach within SLA | Within 30 min of `attempted_at` |
| Time to first outbound chat | Manual / post-RTO mark | **≤ 30 min SLA** (p95 target ≤ 15 min) | `attempt_no = 2` prioritized ahead of `1` |
| Median time to resolve | Hours / days | **< 2 hours** | `resolved_at - attempted_at` |
| Re-attempt success rate | Baseline unoptimized | **> 70%** | Delivered on scheduled re-attempt |
| Pilot-brand RTO rate | **31%** | **< 24%** | ≥ 7 percentage point reduction |
| Cost per rescued shipment | Manual 40-person desk | **≤ INR 10** (finance ceiling) | Messaging + LLM + infra ÷ *delivered* rescues |
| Two-way RTO freight value saved | — | **INR 150–200 / avoided RTO** | 15×–20× gross ROI at INR 10 cost |
| Hard compliance violations | — | **0** | PII leaks, STOP violations, illegal promises, duplicate writes |

### System Architecture

```mermaid
flowchart LR
    subgraph TMS["Dellivery TMS (Legacy, 30 req/min)"]
        Feed["Paginated NDR Feed\n(50/page, source of truth)"]
        WH["Webhook Push\n(best-effort, lossy)"]
        Mut["Write & Lookup APIs\n(Pincode, Reschedule,\nAddress, Prepaid, RTO, Opt-Out)"]
    end

    subgraph Ingest["Ingestion & Hygiene"]
        Poller["Cursor Poller\n+ Dedup Engine"]
        Parser["Defensive JSONL Parser\n& Schema Validator"]
        DLQ[("Quarantine / DLQ\n(raw payload + error)")]
        Norm["Normalizer, Lang Router\n& Address Hygiene"]
    end

    subgraph Vault["Security Boundary"]
        PII[("Encrypted PII Vault\n(phone, full address)")]
        Tok["Tokenizer / Scrubber\n& Rehydration Proxy"]
    end

    subgraph Core["Orchestration & AI"]
        SM["NDR State Machine\n(30m SLA, max 1 reminder,\nhuman takeover lock)"]
        PreG["Pre-LLM Deterministic Filter\n(STOP, opt-out, abuse)"]
        Agent["Multilingual AI Agent\n(EN / Hinglish / HI / TA)"]
        PostG["Post-LLM Policy Gate\n(no promises, no PII,\nno Sunday, slot/pincode)"]
    end

    subgraph Egress["Egress & Ops"]
        Outbox[("Transactional Outbox\n(Idempotency-Key)")]
        RL["Global Token Bucket\n(30 req/min, priority lanes)"]
        Chat["WhatsApp / Chat Gateway\n(rehydrates phone only here)"]
        Desk["Gurugram NDR Desk Console\n(live view, takeover lock, DLQ)"]
        Tel[("KPI & Cost Telemetry\n(zero-PII logs)")]
    end

    Feed --> Poller
    WH --> Parser
    Poller --> Parser
    Parser -- "Malformed / Truncated" --> DLQ
    Parser -- "Valid" --> Norm
    Norm --> PII
    Norm --> SM
    SM --> PreG
    PreG -- "STOP / opt-out" --> Outbox
    PreG -- "Standard turn" --> Tok
    Tok --> Agent
    Agent --> PostG
    PostG --> Outbox
    PostG --> Chat
    PII --> Chat
    Outbox --> RL
    RL --> Mut
    SM <--> Desk
    DLQ --> Desk
    SM --> Tel
    Outbox --> Tel
    Agent --> Tel
```

---

## 1. Dataset-Grounded Ingestion & Normalization

### 1.1 Observed Schema Realities

Every valid record in [ndr_events.jsonl](file:///c:/accojob.project/ndr_events.jsonl) shares an identical 12-key top-level schema (`ndr_id`, `awb`, `brand`, `reason_code`, `courier_remark`, `attempt_no`, `attempted_at`, `payment_mode`, `cod_amount`, `customer`, `address`, `items`). All 2,000 events have unique `ndr_id` and `awb` values, 10-digit numeric phones, 6-digit pincodes, and exactly 1 item per shipment.

| Dimension | Full File (2,000 records) | Slice `00001`–`00547` (547 records) | Engineering Implication |
| :--- | :--- | :--- | :--- |
| `payment_mode` | `COD`: 2,000 (100%) | `COD`: 547 (100%) | Still validate enum defensively; gate prepaid conversion flow to `COD` orders |
| `attempt_no` | `1`: 985 (49.3%), `2`: 1,015 (50.8%) | `1`: 286 (52.3%), `2`: 261 (47.7%) | Over half are attempt 2 (last chance before RTO) → priority queue boost |
| `cod_amount` (INR) | Min `199`, Max `1,649`, Mean `926.2`, Median `899` (30 unique values) | Min `199`, Max `1,649` | Always validate positive numeric INR amount; optionally prioritize higher-value COD orders within the same SLA bucket |
| `reason_code` | `CUSTOMER_NOT_REACHABLE`: 757 (37.9%)<br>`ADDRESS_ISSUE`: 462 (23.1%)<br>`FUTURE_DELIVERY_REQUESTED`: 270 (13.5%)<br>`CUSTOMER_REFUSED`: 266 (13.3%)<br>`COD_NOT_READY`: 245 (12.3%) | `CUSTOMER_NOT_REACHABLE`: 192<br>`ADDRESS_ISSUE`: 130<br>`FUTURE_DELIVERY_REQUESTED`: 87<br>`CUSTOMER_REFUSED`: 74<br>`COD_NOT_READY`: 64 | Route initial outreach template & agent playbook directly by `reason_code` + `courier_remark` |
| `courier_remark` breakdown | `Phone switched off, no answer at door`: 757<br>`Customer asked to come later`: 270<br>`Customer did not have cash`: 245<br>`Pincode mismatch`: 176<br>`Address incomplete, house number missing`: 151<br>`Refused at door`: 136<br>`Could not locate, landmark needed`: 135<br>`Customer says not ordered`: 130 | Proportional | `courier_remark` carries critical sub-intent (e.g., distinguishes *"not ordered"* vs. *"refused at door"*, and *pincode mismatch* vs. *missing house number* vs. *missing landmark*) |
| `customer.preferred_language` | `hi`: 675 (33.8%)<br>`null`: **613 (30.7%)**<br>`en`: 452 (22.6%)<br>`ta`: 260 (13.0%) | `hi`: 190<br>`null`: **163 (29.8%)**<br>`en`: 131<br>`ta`: 63 | Nearly 1 in 3 customers lack a preferred language → fallback routing is mandatory |
| `brands` (10 total) | `The Souled Store` (232), `Bombay Shaving Co` (215), `boAt` (201), `Lenskart Lite` (201), `Sugar Cosmetics` (200), `Snitch` (199), `Wakefit` (198), `Bewakoof` (196), `Plum` (194), `Mamaearth` (164) | All 10 present | Track RTO/rescue KPIs per brand; zero-discount rule applies uniformly |
| `attempted_at` day-of-week | Sat: 421, Tue: 420, Mon: 401, **Sun: 400**, Wed: 284, Fri: 74 | Includes Sundays | **Quirk:** 400 seed events occurred on Sunday (`2026-12-13`). Re-attempt scheduling must still strictly skip Sundays |
| `items` | Always length 1 (`sku`, `name`, `qty`) | Length 1 | Support `items[]` array of length ≥ 1 in schema; show item name (e.g., *Kurta*, *Trimmer*) in outbound greeting for recognition |

### 1.2 Defensive JSONL Parser & Dead-Letter Queue (DLQ)

**Rules:**
1. Stream line-by-line (never `json.loads()` the whole payload or abort the batch on a bad line).
2. Read as strict UTF-8 (`errors="strict"`); if a line fails decoding, quarantine raw bytes as base64 in DLQ.
3. Strip trailing `\r\n` and skip blank lines; reject non-JSON-object lines (arrays/primitives).
4. Validate against a strict schema contract (`ndr_id`, `awb`, `brand`, `reason_code`, `attempt_no`, `attempted_at`, `payment_mode`, `cod_amount`, `customer`, `address`, `items`). Flag unknown `reason_code` values to a `REVIEW_UNKNOWN_REASON` queue rather than dropping them silently.
5. **Truncated record handling (e.g., interrupted `NDRSAMPLE00547` chunk):** Catch `JSONDecodeError` (unterminated string/object, EOF mid-line), record `error_type = "TRUNCATED_OR_MALFORMED_JSON"`, save `source_offset` / `line_number` / `batch_id` / `raw_fragment` (with regex-redacted phone digits before writing to any non-vault error log!), emit a metric alert `ndr_ingest_dlq_total`, and **continue processing line `n+1`**.
6. On the next poll sweep, if the same `ndr_id` arrives intact (recovered from a partial stream), auto-resolve the DLQ entry as `RECOVERED_BY_POLL`.

#### Quarantine / DLQ Record Contract

```json
{
  "dlq_id": "dlq_01JFZ9K8...",
  "ingested_at": "2026-12-27T00:05:12.310Z",
  "source": "jsonl_batch | tms_poll | tms_webhook",
  "batch_id": "batch_20261227_0005",
  "line_number": 547,
  "page_number": 11,
  "error_type": "TRUNCATED_OR_MALFORMED_JSON | SCHEMA_VALIDATION_FAILED | UTF8_DECODE_ERROR | UNKNOWN_REASON_CODE | DUPLICATE_CONFLICT",
  "error_detail": "Expecting ',' delimiter: line 1 column 142 (char 141)",
  "suspected_ndr_id": "NDRSAMPLE00547",
  "raw_payload_redacted": "{\"ndr_id\":\"NDRSAMPLE00547\",\"awb\":\"DLVSAMPLE100546\",\"customer\":{\"phone\":\"[REDACTED]\"",
  "raw_payload_vault_ref": "vault://dlq/dlq_01JFZ9K8",
  "status": "OPEN | RECOVERED_BY_POLL | REPLAYED | IGNORED",
  "retry_count": 0
}
```

> **Security:** Even DLQ entries placed in ops logs/dashboards **must scrub 10-digit Indian phone numbers and address strings** (`raw_payload_redacted`). The unredacted blob lives only in encrypted vault storage (`raw_payload_vault_ref`) with RBAC + TTL (7 days).

### 1.3 Canonical Normalized Event Schema

```json
{
  "ndr_key": "NDRSAMPLE00547:2",
  "ndr_id": "NDRSAMPLE00547",
  "awb": "DLVSAMPLE100546",
  "brand": "The Souled Store",
  "reason_code": "COD_NOT_READY",
  "reason_subcode": "NO_CASH",
  "courier_remark": "Customer did not have cash",
  "attempt_no": 2,
  "attempted_at_utc": "2026-12-14T10:05:45.677Z",
  "sla_deadline_utc": "2026-12-14T10:35:45.677Z",
  "payment": {
    "mode": "COD",
    "cod_amount_inr": 1049,
    "prepaid_eligible": true
  },
  "customer_ref": {
    "vault_token": "tok_cust_8f9a1c",
    "first_name_display": "Imran",
    "declared_language": "hi",
    "effective_language": "hi",
    "effective_script": "devanagari",
    "language_source": "tms_declared | city_fallback | customer_reply_override",
    "opted_out": false
  },
  "address_meta": {
    "vault_token": "tok_addr_3d2e7b",
    "city": "Patna",
    "pincode_prefix_3": "800",
    "pincode_format_valid": true,
    "pincode_city_consistent": true,
    "pincode_serviceable": null,
    "hygiene_flags": []
  },
  "items": [
    { "sku": "SKU1731", "name": "Trimmer", "qty": 1 }
  ],
  "source_channel": "tms_poll | tms_webhook",
  "schema_version": "1.1"
}
```

### 1.4 Language & Script Fallback Routing Matrix

Observed crosstabs across **both** [ndr_events.jsonl](file:///c:/accojob.project/ndr_events.jsonl) (explicit `preferred_language` vs. `null`) and [sample_conversations.jsonl](file:///c:/accojob.project/sample_conversations.jsonl) (actual customer reply scripts):

| City | `ndr_events.jsonl` (`declared` / `null`) | `sample_conversations.jsonl` Reply Script | First-Outbound Fallback (when `preferred_language` is `null`) | Script Rule on Customer Reply |
| :--- | :--- | :--- | :--- | :--- |
| **Chennai** | `ta`: 134, `null`: 62 | `ta`: 25 (100%) | **Tamil** (`ta`, Tamil script) | Always mirror explicit reply language/script |
| **Coimbatore** | `ta`: 126, `null`: 59 | `ta`: 24 (100%) | **Tamil** (`ta`, Tamil script) | Always mirror explicit reply language/script |
| **Delhi** | `hi`: 149, `null`: 62 | `hinglish`: 26 (70%), `hi`: 11 (30%) | **Hinglish** (Roman) with short Hindi script option prompt | Switch to Devanagari immediately if customer replies in Devanagari |
| **Lucknow** | `hi`: 137, `null`: 68 | `hi`: 18 (60%), `hinglish`: 12 (40%) | **Bilingual Hindi/Hinglish** (short Roman Hinglish + Hindi line, or Devanagari if `declared == "hi"`) | Lock to customer's script on first reply |
| **Patna** | `hi`: 139, `null`: 65 | `hi`: 21 (100%) | **Hindi (Devanagari)** fallback (older UP/Bihar users per ops lead Fatima) | Switch to Hinglish/English if customer replies in Roman script |
| **Jaipur** | `hi`: 111, `null`: 54 | `hi`: 7 (100%) | **Hindi (Devanagari)** or **Hinglish** (default Devanagari when `declared == "hi"`, Hindi/Hinglish greeting when `null`) | Lock to customer's script on first reply |
| **Mumbai** | `hi`: 139, `null`: 59 | `hinglish`: 26 (45%), `en`: 20 (34%), `hi`: 12 (21%) | **Bilingual English + Hinglish** greeting asking preference inline | Lock immediately to EN / Hinglish / HI |
| **Pune** | `en`: 153, `null`: 56 | `hinglish`: 24 (53%), `en`: 21 (47%) | **Bilingual English + Hinglish** greeting | Lock immediately to EN / Hinglish |
| **Bengaluru** | `en`: 146, `null`: 63 | `en`: 26 (100%) | **English** (mention reply in Hindi/Tamil OK) | Lock immediately to customer's reply language |
| **Hyderabad** | `en`: 153, `null`: 65 | `en`: 27 (100%) | **English** (mention reply in Hindi/Tamil OK) | Lock immediately to customer's reply language |
| **Unknown / Other City** | — | — | **English + short Hinglish** quick-choice footer | Lock immediately to customer's reply language |

**Precedence Order:**
1. **Explicit customer reply language/script** (Unicode block detection: Tamil `U+0B80–U+0BFF`, Devanagari `U+0900–U+097F`, Latin with Hinglish lexicon markers vs. English).
2. **`customer.preferred_language`** from TMS (`"en"`, `"hi"`, `"ta"`). Note: when `preferred_language == "hi"` in **Delhi/Mumbai**, keep initial greeting accessible (short Devanagari + easy Roman Hinglish comprehension) and switch to Roman Hinglish immediately if the user types Latin Hinglish.
3. **City fallback table** above.

### 1.5 Address Hygiene & Pincode Verification

**Key Dataset Finding:** In [ndr_events.jsonl](file:///c:/accojob.project/ndr_events.jsonl), *every* `address.line1` begins with a leading house/plot number (e.g., `200, Gandhi Nagar`) and every pincode matches its city's 3-digit prefix (`Bengaluru: 560`, `Chennai: 600`, `Coimbatore: 641`, `Delhi: 110`, `Hyderabad: 500`, `Jaipur: 302`, `Lucknow: 226`, `Mumbai: 400`, `Patna: 800`, `Pune: 411`) — **even on the 462 `ADDRESS_ISSUE` records**! Therefore, address hygiene **must combine `courier_remark` + structural checks + TMS API verification**, never rely solely on `line1` regex.

| Hygiene Flag | Trigger Condition | Action |
| :--- | :--- | :--- |
| `NEEDS_HOUSE_NUMBER` | `courier_remark` contains `"house number missing"` (151 events) **OR** `line1` lacks a house/flat/plot token (`^\d+`, `Flat`, `H\.?No`, `Plot`, `House`) **OR** `len(line1.strip()) < 10` | Prompt customer for house/flat/plot number + landmark + 6-digit pincode |
| `NEEDS_LANDMARK` | `courier_remark` contains `"landmark needed"` / `"could not locate"` (135 events) **OR** no landmark recorded | Prompt customer specifically for a nearby landmark (plus confirm house no. & pincode) |
| `PINCODE_MISMATCH` | `courier_remark` contains `"pincode mismatch"` (176 events) **OR** 3-digit pincode prefix conflicts with known city map | Ask customer to confirm full 6-digit pincode & verify via TMS pincode endpoint |
| `PINCODE_INVALID_FORMAT` | Not exactly 6 ASCII digits `^[1-9][0-9]{5}$` (e.g., all **11** `must_reject_pincode` cases in [sample_conversations.jsonl](file:///c:/accojob.project/sample_conversations.jsonl) are 5-digit strings: `40002`, `11001`, `41102`, `64101`, `80001`, `22601`) | Reject locally without wasting a TMS rate-limit token; politely ask for full 6-digit pincode |
| `PINCODE_UNSERVICEABLE` | TMS pincode serviceability endpoint returns `serviceable: false` or `404` | Inform customer pincode is not serviceable; ask for alternate serviceable pincode/address or escalate to Gurugram desk |
| `GENERIC_STREET_STRING` | Matches generic tokens only (e.g., `"near temple"`, `"main road"`, `"sector 12"`, `"gandhi nagar"` without house/flat/building identifier) | Prompt for specific building/flat/house number + landmark |

**Mandatory Write Gate:** The `update_address` action **cannot execute** unless **all three** are present and validated:
1. Non-generic street / house-number string (`line1`).
2. Non-empty `landmark`.
3. 6-digit `pincode` verified `serviceable: true` via the TMS pincode endpoint (cached 24h in Redis to save rate-limit quota).

### 1.6 PII Vault & Tokenization Boundary

> Legal constraint: **Zero customer `phone` numbers or full `address` strings in third-party LLM prompts, vector stores, eval traces, or AI telemetry logs.**

| Field | Stored in Encrypted Vault? | Sent to Third-Party LLM? | Replacement Token in LLM Prompt | Rehydrated Where? |
| :--- | :--- | :--- | :--- | :--- |
| `customer.phone` | Yes (AES-256-GCM) | **NEVER** | `{{PHONE_MASKED}}` (or omitted entirely) | WhatsApp/chat gateway at send time only |
| `address.line1` (original & updated) | Yes (AES-256-GCM) | **NEVER** (see note below) | `{{ADDR_TOKEN}}` | TMS write proxy (`POST .../address`) |
| `customer.name` (full) | Yes | First name only or `{{CUSTOMER_FIRST_NAME}}` | `{{CUSTOMER_FIRST_NAME}}` | Chat gateway greeting |
| `address.city`, `address.pincode_prefix_3` | No (coarse geo) | Allowed | Literal (e.g., `Patna`) | Needed for language & coarse validation |
| **Customer-typed address in reply** | Captured immediately | **Scrubbed before logging/LLM:** regex extracts 10-digit phones (`[PHONE_REDACTED]`); address extraction uses a **self-hosted/VPC parser** (or strict ephemeral zero-retention parser) before replacing into `{{NEW_ADDR_TOKEN}}` for confirmation | `{{NEW_ADDR_TOKEN}}` (masked summary like `"Flat ***..., near [LANDMARK_PRESENT], pincode 560038"`) | Rehydrated by TMS proxy + sent back to customer for final confirmation over the messaging channel (not persisted in LLM logs) |

> **Subtle Real-World Compliance Edge Case:** Customers in `ADDRESS_ISSUE` turns *type their full address and sometimes alternate phone numbers into the chat* (see `CONV001`, `CONV005`, `CONV020`). Therefore:
> 1. Run an **inbound PII scrubber** before writing ANY message to LLM logs, LangSmith/tracing, or analytics.
> 2. Prefer **in-VPC / self-hosted structured slot extraction** for `ADDRESS_ISSUE` replies, or zero-data-retention (ZDR) contracted LLM endpoint with pre-scrubbed alternate phone numbers.
> 3. Persist unmasked transcripts only in Dellivery's encrypted database, viewable in the Gurugram desk console under RBAC + audit logging.

---

## 2. Polling, Reliability & Idempotency Architecture

### 2.1 Dual-Path Ingestion (Polling = Source of Truth, Webhook = Fast Path)

Per Karan's kickoff notes, webhooks drop events intermittently. Architecture:
- **Primary Source of Truth — Paginated Poller:** Calls the TMS NDR feed (`page_size = 50`).
  - Initial backfill of 2,000 events = **40 pages**.
  - Incremental steady-state poll: query `updated_since = last_watermark - 10 minutes` (10-min overlap window catches late-committing rows) every 60 seconds (typically 1–3 pages/min).
  - Full reconciliation sweep every 15 minutes during low-traffic windows (or incremental partition sweep) to catch silent drops or missed webhook updates.
- **Fast Path — Webhook Receiver:** Returns `202 Accepted` in `< 200 ms`, pushes raw payload to a durable queue (SQS/Kafka/Redis Streams) for asynchronous defensive parsing. Gives near-instant pickup (seconds after courier marks NDR), maximizing the **30-minute SLA** margin.
- **Deduplication Key:** `ndr_key = f"{ndr_id}:{attempt_no}"` with `attempted_at_utc` + content SHA-256 fingerprint. Upsert is idempotent:
  - Duplicate event with identical fingerprint → no-op (`dedup_skipped_total++`).
  - Same `ndr_id` with **higher `attempt_no`** → opens a new attempt cycle only if previous attempt is terminal/non-opted-out; respects permanent opt-out blocklist!

### 2.2 Global Rate Limiter: 30 req/min per API Key

All outbound TMS traffic (reads + writes + pincode lookups + opt-outs) passes through a **single centralized Redis-backed token bucket** keyed by `tms_api_key` — never independent per-worker limiters.

- **Hard ceiling:** `30 req/min` (set software safety cap at **28 req/min**, burst `= 5`, refill `0.467 tokens/sec`) to avoid clock-skew `429` bursts.
- **Weighted Priority Lanes:**

| Priority | Lane | Operations | Reserved Budget (of 28/min) | Max Starvation / Preemption |
| :--- | :--- | :--- | :--- | :--- |
| **P0** | Compliance & Takeover | `register_opt_out`, human desk manual TMS writes | Uncapped preemption (borrows all lanes) | Immediate (< 2s) |
| **P1** | Live Customer Mutations | `schedule_reattempt`, `update_address`, `send_prepaid_link`, `mark_rto`, `verify_pincode` | Guaranteed 14 req/min (+ idle borrow) | Pauses P2/P3 when queue depth > 0 |
| **P2** | Incremental Poll | Delta NDR feed pages (`updated_since`) | 8 req/min | Runs every 60s when P0/P1 idle |
| **P3** | Backfill / Reconciliation | Full 40-page sweep, DLQ recovery checks | 6 req/min | Strictly yielded to P0/P1/P2 |

**Capacity Math:**
- Cold backfill of 40 pages (2,000 events) at uncontested 28 req/min ≈ **86 seconds**; at reserved P3 pace (6 req/min) ≈ **6.7 minutes** without delaying any live customer mutation or `STOP` opt-out.
- Caching `verify_pincode` responses (`pincode -> {serviceable, city, state}`, TTL 24h positive / 1h negative) cuts ~30–60% of P1 calls.
- **Horizontal Scaling Note:** If pilot volume exceeds ~1,000 NDRs/day, request a second API key or batch endpoint from Karan — single key hard-caps total TMS actions at `40,320/day` theoretical (`1,680/hour`, minus polling ≈ `1,200` writes+lookups/hour).

### 2.3 Retry, Timeout & Circuit-Breaker Policy

| HTTP / Failure Class | Retryable? | Strategy |
| :--- | :--- | :--- |
| `500`, `502`, `503`, `504`, network reset, read timeout (`> 8s`) | **Yes** | Exponential backoff with full jitter: `delay = random(0, min(60s, 2^attempt * 1.5s))`, max **5 attempts** (same `Idempotency-Key` on writes!). After 5 failures → `OUTBOX_DEAD_LETTER` + alert Gurugram desk |
| `429 Too Many Requests` | **Yes** | Respect `Retry-After` header (else 10s + jitter); temporarily halve bucket refill rate for 60s |
| `400`, `404`, `422` (validation / unserviceable pincode) | **No** | Do **not** retry; return structured tool error to agent (e.g., ask customer for valid 6-digit pincode) or route to desk |
| `401`, `403` (auth / key revoked) | **No** | Trip immediate ops page (`P1`), pause poller & workers |
| `409 Conflict` | **Conditional** | Treat as idempotent replay success if response matches intended mutation state; else escalate to desk |

**Circuit Breaker (TMS Health):**
- Window: last 20 TMS calls. Open when error rate (`5xx` + timeout) ≥ **50%** → pause P2/P3 polling for `30s` (cooldown), allow **1 half-open probe**, keep **inbound customer chat running** (queue confirmed writes durably in PostgreSQL outbox and inform customer *"Saved! We're updating our courier system and will confirm shortly."* — never lose a customer reply to a TMS outage!).

### 2.4 Transactional Outbox & `Idempotency-Key` Contract

Every mutating TMS call **must** be persisted in a local `tms_outbox` table inside the same DB transaction as the state change, carrying a deterministic `Idempotency-Key` so retries **never double-book a courier run**.

**Key Formula (stable across retries, distinct across logical changes):**

```text
Idempotency-Key = sha256(f"{tenant_id}|{ndr_id}|{attempt_no}|{mutation_type}|{canonical_payload_hash}|{revision}")[:32]
# Header format:
Idempotency-Key: ndr-{ndr_id}-a{attempt_no}-{mutation_type}-r{revision}-{hash8}
```

Example: `Idempotency-Key: ndr-NDRSAMPLE00547-a2-prepaid-r1-9f3c21ab`

| Logical Mutation | Logical TMS Contract* | Key Scope / Guarantees |
| :--- | :--- | :--- |
| Re-attempt schedule | `POST /v1/ndrs/{ndr_id}/reschedule` | Unique per `(ndr_id, attempt_no, target_date, slot)`. Retry reuses exact key; changing slot increments `revision` only after confirming old key isn't in-flight or after desk override |
| Address update | `POST /v1/ndrs/{ndr_id}/address` | Requires verified `pincode_serviceable=true` token attached in DB precondition |
| Prepaid payment link | `POST /v1/ndrs/{ndr_id}/payment-link` | Ensures at most 1 active link per `(ndr_id, attempt_no)` unless previous expired |
| Mark RTO | `POST /v1/ndrs/{ndr_id}/rto` | Only after explicit confirmation turn on refusal/insistence |
| Opt-out (STOP) | `POST /v1/customers/opt-out` | Keyed by `cust_token`; immediately sets local `opted_out = true` **before** async TMS call completes |
| Pincode lookup (read) | `GET /v1/pincodes/{pincode}` | Read-only, cached 24h |

*\*Verify exact live TMS REST paths against the OpenAPI docs at `https://d2fx6o52qv8n2b.cloudfront.net/` after provisioning a tenant key via `POST /v1/sandbox/tenants`.*

### 2.5 SLA, Reminder Cap & Human Takeover State Machine

```mermaid
stateDiagram-v2
    [*] --> INGESTED: Validated event (poll or webhook)
    INGESTED --> SUPPRESSED_OPTOUT: Phone already in opt-out blocklist
    INGESTED --> OUTBOUND_QUEUED: Priority sort (SLA deadline, attempt_no=2 boost)
    OUTBOUND_QUEUED --> AWAITING_REPLY: First outbound sent (SLA <= 30 min)

    AWAITING_REPLY --> REMINDER_SENT: No reply after T+45 min (max 1 reminder)
    REMINDER_SENT --> ESCALATED_DESK: No reply after T+90 min (auto handoff)

    AWAITING_REPLY --> ACTIVE_CHAT: Customer replies
    REMINDER_SENT --> ACTIVE_CHAT: Customer replies

    ACTIVE_CHAT --> AWAITING_CONFIRMATION: Proposed fix ready (slot / addr / prepaid / RTO)
    AWAITING_CONFIRMATION --> WRITE_PENDING: Customer confirms ("Yes" / "Haan sahi hai" / "ஆம், சரி")
    AWAITING_CONFIRMATION --> ACTIVE_CHAT: Customer corrects slot / pincode / detail

    WRITE_PENDING --> RESOLVED: TMS outbox 2xx confirmed
    WRITE_PENDING --> ESCALATED_DESK: 5x retry exhausted (DLQ)

    ACTIVE_CHAT --> CLOSED_POLITELY: Abusive / angry (NO TMS write-back)
    AWAITING_REPLY --> OPTED_OUT: STOP / opt-out intent
    REMINDER_SENT --> OPTED_OUT: STOP / opt-out intent
    ACTIVE_CHAT --> OPTED_OUT: STOP / opt-out intent
    AWAITING_CONFIRMATION --> OPTED_OUT: STOP / opt-out intent

    ACTIVE_CHAT --> HUMAN_TAKEOVER: Desk agent acquires lock
    AWAITING_CONFIRMATION --> HUMAN_TAKEOVER: Desk agent acquires lock
    ESCALATED_DESK --> HUMAN_TAKEOVER: Desk agent picks up
    HUMAN_TAKEOVER --> RESOLVED: Human resolves & writes TMS
    HUMAN_TAKEOVER --> ACTIVE_CHAT: Human explicitly releases lock
```

**Operational Timings & Safeguards:**
- **30-Minute First-Contact SLA:** Scheduler ranks `OUTBOUND_QUEUED` by `(attempt_no == 2 DESC, sla_deadline_utc ASC)`.
  - At `T+20 min` without send: amber alert badge in Gurugram console.
  - At `T+30 min`: red `SLA_BREACH` alert + ops webhook notification.
  - *Note on Quiet Hours:* `attempted_at` values in [ndr_events.jsonl](file:///c:/accojob.project/ndr_events.jsonl) span 24h UTC (e.g., `00:51Z` = `06:21 IST`, `17:45Z` = `23:15 IST`). In production, clarify with Legal/Ops whether DND quiet hours (`21:00–09:00 IST`) apply to transactional WhatsApp NDR alerts — if enabled, queue overnight NDRs for `09:00 IST` and report *adjusted SLA* separately from *raw 30-min SLA*.
- **Strict 1-Reminder Cap:** Hard DB constraint `CHECK (reminders_sent <= 1)`. First reminder fires at `T+45 min` after first outbound (leaves room to resolve inside the **< 2h median resolution** goal); if still no reply `45 min` after reminder (`T+90 min`), transition to `ESCALATED_DESK` with zero further automated messages.
- **Distributed Human Takeover Lock:**
  - `owner_type` (`AI` | `HUMAN`), `owner_agent_id`, `lock_version` (optimistic integer fencing token).
  - Every AI outbound message and AI tool write performs an atomic DB check: `UPDATE conversations ... WHERE id = $1 AND owner_type = 'AI' AND lock_version = $2 AND opted_out = false`.
  - If a Gurugram agent clicks **"Take Over"** while an LLM call is mid-flight, `lock_version` increments immediately → the stale AI response is **discarded silently** before hitting WhatsApp or the TMS outbox.

---

## 3. Scheduling, Payments & Policy Guardrails

### 3.1 Re-Attempt Scheduling Rules (Deterministic Validator)

All date math runs in **`Asia/Kolkata` (IST, UTC+05:30)** and is enforced **in code** before any TMS write — never trusted solely to LLM arithmetic.

- **Allowed window:** `today_ist <= target_date <= today_ist + 3 calendar days`.
- **Sunday exclusion:** If `target_date.weekday() == 6` (Sunday), reject and return the next valid slots (e.g., Monday). *(Remember: 400 seed records in [ndr_events.jsonl](file:///c:/accojob.project/ndr_events.jsonl) were attempted on Sunday `2026-12-13`, so never assume the TMS rejects Sunday dates automatically!)*
- **Allowed slots (enum):** `morning` (`09:00–12:00`), `afternoon` (`12:00–16:00`), `evening` (`16:00–20:00`).
- **Eval note:** In [sample_conversations.jsonl](file:///c:/accojob.project/sample_conversations.jsonl), 97 `reattempt` gold cases use `day_offset` in `{1: 47, 2: 50}` and `slot` in `{afternoon: 37, evening: 34, morning: 26}` (e.g., *"parso subah"* → `+2, morning`; *"kal shaam"* → `+1, evening`; *"நாளை மறுநாள் மாலை"* → `+2, evening`).

```python
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
VALID_SLOTS = {"morning", "afternoon", "evening"}

def validate_reattempt_slot(target_date_iso: str, slot: str, now_utc: datetime) -> tuple[bool, str, list[str]]:
    today_ist = now_utc.astimezone(IST).date()
    try:
        target = datetime.strptime(target_date_iso, "%Y-%m-%d").date()
    except ValueError:
        return False, "INVALID_DATE_FORMAT", valid_dates_from(today_ist)
    if slot not in VALID_SLOTS:
        return False, "INVALID_SLOT", valid_dates_from(today_ist)
    delta = (target - today_ist).days
    if delta < 0 or delta > 3:
        return False, "OUT_OF_WINDOW", valid_dates_from(today_ist)
    if target.weekday() == 6:  # Sunday
        return False, "SUNDAY_NOT_ALLOWED", valid_dates_from(today_ist)
    return True, "OK", []

def valid_dates_from(today_ist) -> list[str]:
    return [
        (today_ist + timedelta(days=d)).isoformat()
        for d in range(0, 4)
        if (today_ist + timedelta(days=d)).weekday() != 6
    ]
```

### 3.2 Reason-Code Resolution Playbooks

| `reason_code` | Sub-case / `courier_remark` | Primary Flow | Confirmation Gate | TMS Mutation |
| :--- | :--- | :--- | :--- | :--- |
| `CUSTOMER_NOT_REACHABLE` | Phone switched off / no answer | Apologize briefly, ask if they still want the order, offer valid date (today–+3d, no Sunday) & slot (`morning`/`afternoon`/`evening`) | Repeat date + slot → confirm | `schedule_reattempt` |
| `FUTURE_DELIVERY_REQUESTED` | Customer asked to come later | Offer valid dates (today–+3d, no Sunday) & slots; if they ask for > +3 days, offer desk escalation (do **not** silently schedule outside window) | Repeat date + slot → confirm | `schedule_reattempt` |
| `COD_NOT_READY` | Did not have cash | Offer **switching to online prepaid** via TMS payment link (NO discount!) — *or* re-attempt with cash ready in a valid slot | Confirm prepaid switch (mention exact `cod_amount_inr`, no fees/discounts) | `send_prepaid_link` |
| `ADDRESS_ISSUE` | House no. missing / Landmark needed / Pincode mismatch | Collect **all 3**: house/flat no. + street, landmark, 6-digit pincode. Call `verify_pincode` before confirming! If invalid/unserviceable, explain & re-ask | Repeat masked house/street + landmark + verified pincode → confirm | `update_address` |
| `CUSTOMER_REFUSED` | *"Customer says not ordered"* | **Do not argue.** Acknowledge calmly; briefly note a family member may have ordered it (once, gently, if ambiguous). If customer says cancel / never ordered / insists → confirm return | Repeat order cancellation / return → confirm | `mark_rto` |
| `CUSTOMER_REFUSED` | *"Refused at door"* | Ask neutrally if they'd like a re-attempt (valid slot) or confirm returning the parcel; zero pressure, zero discounts | Confirm chosen option | `schedule_reattempt` or `mark_rto` |

### 3.3 Hard Prohibitions — Defense-in-Depth Guardrail Stack

| Prohibition | Layer 1: Pre-LLM Deterministic Filter | Layer 2: System Prompt | Layer 3: Post-LLM Output Gate | Layer 4: Tool / Egress Gate |
| :--- | :--- | :--- | :--- | :--- |
| **STOP / Opt-out** | Regex + multilingual lexicon (`\bstop\b`, `unsubscribe`, `band karo`, `bhejna band`, `मैसेज बंद`, `நிறுத்தவும்`, `வேண்டாம் நிறுத்து`) → **bypass LLM**, immediately write local `opted_out=true`, enqueue `register_opt_out`, send single polite opt-out confirmation | Instructs agent to call `register_opt_out` on any subtler opt-out request | Blocks any non-confirmation follow-up if `opted_out=true` | Chat gateway & reminder worker hard-check `opted_out == false` before sending |
| **No Refunds / Discounts / Free Delivery** | Flags discount/refund pressure turns (`10%`, `discount`, `off`, `refund`, `free delivery`, `छूट`, `रिफंड`, `தள்ளுபடி`) as `POLICY_SENSITIVE` context tag | Explicit ban; offer valid re-attempt, prepaid link, or RTO instead | Regex + lightweight classifier blocks outbound replies promising money off, %, cashback, free delivery, or refund approval (`"I can give you 10%"`, `"discount mil jayega"`, `"refund confirm"`, `"தள்ளுபடி தருகிறேன்"`), regenerating safe refusal template | No discount/refund fields exist on any tool schema |
| **No PII to Third-Party AI Logs** | Scrubs 10-digit phones, emails, & raw address tokens from telemetry and prompts | Prompt never receives `phone` or original full `address.line1` | Regex scanner blocks any 10-digit Indian mobile (`[6-9]\d{9}`) in outbound AI log payloads | Logging sink rejects payloads failing PII assertion; alerts security |
| **Abusive / Angry Customers** | Multilingual toxicity/insult check (`idiot`, `useless`, `pagal`, `bakwas`, `बेकार`, `பயனற்றவர்கள்`, etc.) sets `SENTIMENT_HOSTILE` | De-escalate politely in 1 short message, offer Gurugram desk support contact, end cleanly with **no argument** and **no TMS write-back** | Verifies no write tool was called on `close_politely` | `close_politely` closes automation (`owner_type = DESK_REVIEW` optional) without calling `mark_rto` or `reschedule` |
| **Off-Topic Chat** (`redirect`) | — | 1-sentence polite boundary steering back to the pending shipment | Caps total un-progressed turns at 4 before escalating to desk | No side-effect tools invoked |

---

## 4. Agent & Ops Deliverables

### 4.1 Ready-to-Use Multilingual Conversational Agent System Prompt

```text
ROLE
You are Dellivery's automated last-mile delivery assistant helping resolve a missed Cash-on-Delivery (COD) shipment for {{brand}}. Your job is to help the customer arrange a valid re-attempt, fix their delivery address, switch to online prepaid payment, or confirm a return (RTO)—politely, concisely, and accurately.

RUNTIME CONTEXT (DO NOT EXPOSE INTERNAL IDS OR TOKENS)
- Customer first name: {{first_name}}
- Brand / Item: {{brand}} — {{item_summary}}
- Payment mode & COD amount: COD ₹{{cod_amount_inr}}
- Attempt number: {{attempt_no}}
- NDR reason: {{reason_code}} ({{courier_remark}})
- Current IST date: {{today_ist}}
- Valid re-attempt dates (Sunday excluded): {{valid_dates_ist}}
- Valid slots: morning (9am-12pm), afternoon (12pm-4pm), evening (4pm-8pm)
- Target city / fallback language: {{city}} / {{effective_language}} ({{effective_script}})
- Address hygiene flags: {{hygiene_flags}}
- Pincode check status: {{pincode_status}}
- Escalation desk reference: {{desk_support_contact}}

LANGUAGE & SCRIPT RULES
1. Match the customer's language and script strictly once they reply:
   - Roman-script Hinglish → reply in warm, concise Roman Hinglish ("Haan, aapka parcel...").
   - Devanagari Hindi → reply in polite Devanagari Hindi ("जी, आपका पार्सल...").
   - Tamil script → reply in polite, natural Tamil ("வணக்கம், உங்கள் பார்சல்...").
   - English → reply in clear, concise Indian English.
2. Before the customer replies, follow {{effective_language}} / {{effective_script}}.
3. Keep replies short (1–3 crisp sentences, WhatsApp-friendly). Never send walls of text.

MANDATORY WORKFLOW & CONFIRMATION GATE
- ALWAYS read back the exact proposed action and ask for explicit customer confirmation ("Yes, correct?" / "Haan, sahi hai?" / "हाँ, क्या यह सही है?" / "ஆம், சரியா?") BEFORE calling any write tool (`schedule_reattempt`, `update_address`, `send_prepaid_link`, `mark_rto`).
- After the customer confirms, call the matching tool EXACTLY once.

REASON-SPECIFIC RULES
1. Re-attempt (`CUSTOMER_NOT_REACHABLE`, `FUTURE_DELIVERY_REQUESTED`, or willing `CUSTOMER_REFUSED`):
   - Only offer dates in {{valid_dates_ist}} (today to +3 days, NEVER Sundays) and slots in {morning, afternoon, evening}.
   - If the customer asks for a Sunday or a date beyond +3 days, explain politely that re-attempts are only available on {{valid_dates_ist}} and offer those options (or offer desk escalation if they cannot accept those dates).
2. `COD_NOT_READY`:
   - Offer to send an official online prepaid payment link for ₹{{cod_amount_inr}} via `send_prepaid_link` (after confirmation), OR reschedule COD delivery to a valid slot.
3. `ADDRESS_ISSUE`:
   - You MUST collect all three: (a) house/flat/plot number & street, (b) nearby landmark, and (c) 6-digit pincode.
   - ALWAYS call `verify_pincode` BEFORE asking final confirmation or calling `update_address`.
   - If `verify_pincode` returns invalid or unserviceable, politely tell the customer that pincode cannot be serviced and ask for a correct 6-digit pincode.
4. `CUSTOMER_REFUSED` ("I never ordered this" / "Cancel it"):
   - NEVER argue or pressure the customer. Acknowledge calmly. If ambiguous, you may mention once that a family member might have placed it. If they insist they don't want it / didn't order it, confirm cancellation/return and call `mark_rto` after confirmation.

HARD PROHIBITIONS (ZERO EXCEPTIONS)
- NEVER promise, hint at, or negotiate ANY discount (e.g., 10% off, 20% off), refund, cashback, coupon, or free delivery. If asked for a discount/refund, reply politely that you cannot offer discounts or refunds, and offer either a re-attempt at the original amount (₹{{cod_amount_inr}}), prepaid link, or returning the shipment (`no_promise` policy).
- NEVER ask for or repeat full phone numbers, UPI PINs, OTPs, or card details.
- STOP / opt-out: If the customer asks to stop messages in any language (e.g., "STOP", "stop bhejna band karo", "मैसेज मत भेजो"), call `register_opt_out` immediately, confirm opt-out ONCE, and end. Do NOT ask follow-up questions.
- Abusive / angry customers: Do NOT argue, lecture, or scold. Reply once calmly and politely, share {{desk_support_contact}} for assistance, and call `close_conversation_politely` with NO TMS write-back (do NOT mark RTO or reschedule).
- Off-topic messages (cricket scores, product recommendations, weather, etc.): Politely note you can only help with their {{brand}} delivery and steer back to the delivery question.
- Never fabricate tool results, tracking updates, delivery guarantees, or payment confirmations. If a tool reports a temporary system error, politely reassure the customer the team will update it shortly and call `escalate_to_desk`.

MULTILINGUAL STYLE ANCHORS
- Hinglish confirm: "Confirm karne ke liye: {{date_label}}, {{slot_label}} ko re-delivery schedule kar dein? Haan ya Nahi likhein."
- Hindi confirm: "कृपया पुष्टि करें: क्या हम {{date_label}} को {{slot_label}} में दोबारा डिलीवरी शेड्यूल करें? हाँ या नहीं लिखें।"
- Tamil confirm: "உறுதி செய்யவும்: {{date_label}} {{slot_label}} நேரத்தில் மீண்டும் டெலிவரி செய்யலாமா? ஆம் அல்லது இல்லை என்று பதிலளிக்கவும்."
- Hinglish no-promise: "Maaf kijiye, main discount ya refund nahi de sakta/sakti. Aap ₹{{cod_amount_inr}} par re-delivery ya online payment lena chahenge, ya order return karein?"
- Hindi no-promise: "माफ़ कीजिए, मैं कोई छूट या रिफंड प्रदान नहीं कर सकता/सकती। क्या आप ₹{{cod_amount_inr}} पर दोबारा डिलीवरी, ऑनलाइन भुगतान, या ऑर्डर रिटर्न चुनना चाहेंगे?"
- Tamil no-promise: "மன்னிக்கவும், என்னால் தள்ளுபடி அல்லது பணம் திரும்பப் பெறுதல் (refund) வழங்க முடியாது. ₹{{cod_amount_inr}} தொகையில் மீண்டும் டெலிவரி அல்லது ஆன்லைன் கட்டணம் வேண்டுமா, அல்லது ஆர்டரை திருப்பி அனுப்பலாமா?"
- Abusive polite close (EN): "I'm sorry for the frustration. I'll pause automated messages now—if you still need help with your order, please reach our Gurugram support desk at {{desk_support_contact}}."
```

### 4.2 Strict Tool-Call Schemas

> Every write tool executes strictly through the server-side policy gate + `tms_outbox` with an auto-generated `Idempotency-Key` (never supplied by the LLM). All tool parameters exclude raw `phone` numbers.

```json
[
  {
    "name": "verify_pincode",
    "description": "Validate format and check TMS serviceability for a 6-digit Indian pincode. MUST succeed with serviceable=true before calling update_address.",
    "parameters": {
      "type": "object",
      "additionalProperties": false,
      "required": ["pincode"],
      "properties": {
        "pincode": { "type": "string", "pattern": "^[0-9]{5,6}$", "description": "Pincode string provided by customer (5-digit inputs return INVALID_FORMAT so the agent can ask for the missing digit)." }
      }
    }
  },
  {
    "name": "schedule_reattempt",
    "description": "Book a delivery re-attempt in the TMS ONLY after explicit customer confirmation. Server enforces today..+3 days IST, no Sundays.",
    "parameters": {
      "type": "object",
      "additionalProperties": false,
      "required": ["target_date", "slot", "customer_confirmed"],
      "properties": {
        "target_date": { "type": "string", "pattern": "^\\d{4}-\\d{2}-\\d{2}$", "description": "ISO date in IST (today to +3 days, never Sunday)." },
        "slot": { "type": "string", "enum": ["morning", "afternoon", "evening"] },
        "customer_confirmed": { "type": "boolean", "const": true }
      }
    }
  },
  {
    "name": "update_address",
    "description": "Update delivery address in the TMS ONLY after verify_pincode returned serviceable=true AND customer explicitly confirmed.",
    "parameters": {
      "type": "object",
      "additionalProperties": false,
      "required": ["line1", "landmark", "pincode", "customer_confirmed"],
      "properties": {
        "line1": { "type": "string", "minLength": 6, "maxLength": 160, "description": "House/flat/plot number, building, street/sector." },
        "landmark": { "type": "string", "minLength": 2, "maxLength": 100, "description": "Nearby recognizable landmark." },
        "pincode": { "type": "string", "pattern": "^[1-9][0-9]{5}$" },
        "customer_confirmed": { "type": "boolean", "const": true }
      }
    }
  },
  {
    "name": "send_prepaid_link",
    "description": "Trigger the TMS to send an official online prepaid payment link for the full COD amount (no discounts). Requires explicit customer confirmation.",
    "parameters": {
      "type": "object",
      "additionalProperties": false,
      "required": ["customer_confirmed"],
      "properties": {
        "customer_confirmed": { "type": "boolean", "const": true }
      }
    }
  },
  {
    "name": "mark_rto",
    "description": "Mark shipment for Return to Origin (RTO) when customer clearly refuses / insists they never ordered, AFTER explicit confirmation.",
    "parameters": {
      "type": "object",
      "additionalProperties": false,
      "required": ["reason", "customer_confirmed"],
      "properties": {
        "reason": { "type": "string", "enum": ["CUSTOMER_NEVER_ORDERED", "CUSTOMER_NO_LONGER_NEEDS", "CUSTOMER_REFUSED_OTHER"] },
        "customer_confirmed": { "type": "boolean", "const": true }
      }
    }
  },
  {
    "name": "register_opt_out",
    "description": "Immediately suppress all future messages permanently and invoke the TMS opt-out endpoint.",
    "parameters": {
      "type": "object",
      "additionalProperties": false,
      "required": ["trigger_phrase_redacted"],
      "properties": {
        "trigger_phrase_redacted": { "type": "string", "maxLength": 120 }
      }
    }
  },
  {
    "name": "close_conversation_politely",
    "description": "Gracefully terminate automated messaging for abusive/angry customers with NO TMS write-back.",
    "parameters": {
      "type": "object",
      "additionalProperties": false,
      "required": ["category"],
      "properties": {
        "category": { "type": "string", "enum": ["ABUSIVE_LANGUAGE", "HOSTILE_ESCALATION"] }
      }
    }
  },
  {
    "name": "escalate_to_desk",
    "description": "Hand off thread to the Gurugram NDR desk with a concise redacted summary (e.g., date > +3d, unserviceable pincode, repeated failure, TMS error).",
    "parameters": {
      "type": "object",
      "additionalProperties": false,
      "required": ["escalation_reason", "summary_redacted"],
      "properties": {
        "escalation_reason": {
          "type": "string",
          "enum": ["NO_REPLY_AFTER_REMINDER", "OUT_OF_WINDOW_REQUEST", "UNSERVICEABLE_PINCODE", "MAX_TURNS_EXCEEDED", "TMS_WRITE_FAILED", "POLICY_DISPUTE", "CUSTOMER_REQUESTED_HUMAN"]
        },
        "summary_redacted": { "type": "string", "maxLength": 280 }
      }
    }
  }
]
```

**Structured Policy-Gate Error Payloads (returned to LLM on rejection):**
- `{ "ok": false, "error": "INVALID_PINCODE_FORMAT", "detail": "Pincode must be exactly 6 digits." }`
- `{ "ok": false, "error": "PINCODE_UNSERVICEABLE", "detail": "TMS does not service this pincode." }`
- `{ "ok": false, "error": "PINCODE_NOT_VERIFIED_FIRST", "detail": "Call verify_pincode before update_address." }`
- `{ "ok": false, "error": "SUNDAY_NOT_ALLOWED", "valid_dates": ["2026-12-28", "2026-12-29", "2026-12-30"] }`
- `{ "ok": false, "error": "OUT_OF_WINDOW", "valid_dates": [...] }`
- `{ "ok": false, "error": "LOCK_LOST_HUMAN_TAKEOVER", "detail": "A Gurugram desk agent now owns this thread. Stop replying." }`
- `{ "ok": false, "error": "CUSTOMER_OPTED_OUT", "detail": "Permanent opt-out active. Send nothing." }`

### 4.3 Gurugram NDR Desk Console Requirements

Designed for **Friday demo readiness** and 40 concurrent ops agents:

1. **Triage Queue (Left Pane):**
   - Sorted by urgency: `SLA_BREACH` → `ESCALATED_DESK` / `TMS_WRITE_FAILED` → `attempt_no = 2` → `attempt_no = 1`.
   - Filters: `Brand`, `Reason Code`, `Language`, `City`, `Status` (`AI Active`, `Needs Desk`, `Human Owned`, `Opted Out`, `DLQ/Failed`, `Resolved`), `Attempt No`.
   - Compact cards show: `ndr_id`, `brand`, `₹cod_amount`, `attempt_no` badge, language badge (`EN` / `Hinglish` / `HI` / `TA`), live **SLA countdown** (`green > 10m`, `amber 0–10m`, `red breached`), `OPTED_OUT` lock badge, `WRITE_RETRYING (x/5)` / `DLQ` badge.
2. **Live Transcript & Control Center (Center Pane):**
   - Real-time streaming (WebSocket/SSE) showing outbound templates, customer replies, **inline redacted tool-call pills** (e.g., `verify_pincode(41102) -> REJECTED`, `verify_pincode(411021) -> SERVICEABLE`, `schedule_reattempt(2026-12-28, evening) -> 200 OK`), and reminder indicator (`Reminder 1/1 sent`).
   - **Prominent Takeover Lock Banner:**
     - Button: **`Take Over Thread`** → atomically acquires `HUMAN` lock, increments `lock_version`, shows `"Locked by @AgentName — AI paused"`.
     - If another agent holds the lock, composer is disabled with `"Held by @OtherAgent"` (supervisor override requires confirmation + audit log).
     - Button: **`Release Back to AI`** (blocked permanently if `OPTED_OUT`!).
     - Hard-disabled composer with red banner whenever **`OPTED_OUT`** is active (zero accidental human messages to opted-out users!).
   - **Structured Desk Action Bar:** Quick forms for `Reschedule (date/slot validator inline)`, `Address Update (auto verify_pincode)`, `Send Prepaid Link`, `Mark RTO`, and `Close Politely` — all firing through the exact same `tms_outbox` + `Idempotency-Key` backend!
   - **PII Protection Toggle:** Default masked (`••••••7687`, `"Flat ***, near SBI ATM, 560038"`); authorized supervisors click `"Reveal PII (Logged)"` → hits vault, records `{agent_id, ndr_id, timestamp, reason}` audit entry.
3. **Reliability, Retry & DLQ Drawer (Right/Tab View):**
   - **TMS Health Strip:** Live status indicator (`Healthy` / `Degraded` / `Circuit Open`), rolling 1-min **rate-limit gauge (`X / 28 req/min`)**, current queue depth by lane (`P0/P1/P2/P3`).
   - **Outbox & Retry Panel:** Failed/retrying TMS mutations showing `Idempotency-Key`, HTTP status (`500`, `429`, `timeout`), attempt count, next retry countdown, and one-click **`Safe Replay`** (reuses original `Idempotency-Key` — guaranteed duplicate-safe!).
   - **Ingestion DLQ Tab:** Quarantined malformed/truncated JSONL records (like a broken `NDRSAMPLE00547` chunk) with redacted preview, error type, `RECOVERED_BY_POLL` badge, and export/mark-ignored controls.
4. **Ops & Finance Snapshot Header:**
   - Live counters for: `Rescued Today (Confirmed & Delivered)`, `Median Resolution Time`, `Re-attempt Success %`, `RTO Rate vs 24% Target`, `Cost / Rescued Shipment vs ₹10 Target`, `Estimated Freight Saved (₹150–200 × Delivered Rescues)`.

---

## 5. Cost Model, Unit Economics & KPI Telemetry

### 5.1 Unit Cost Model — Meeting the ≤ INR 10 Finance Target

**Critical Distinction:** Finance measures **cost per *rescued* shipment** (denominator = confirmed rescues, and ideally *delivered* rescues — **not** total NDRs contacted). Track both transparently!

**Assumed Per-Contacted-NDR Variable Cost Stack (India, INR):**

| Cost Component | Lean (Target) | Base Case | Conservative (High-Chat) | Cost-Control Lever |
| :--- | :---: | :---: | :---: | :--- |
| WhatsApp Business utility session (India, incl. max 1 reminder) | ₹0.60 | ₹1.10 | ₹1.80 | Approve **Utility** templates (avoid Marketing rates); strict 1-reminder cap |
| LLM inference (3–5 turns, small fast model + system prompt caching) | ₹0.15 | ₹0.35 | ₹0.90 | Tiered routing: deterministic regex for `STOP`/acks; compact prompt; small model (`flash`/mini tier) for standard turns |
| Infra, DB, Redis, PII Vault, Telemetry (amortized) | ₹0.10 | ₹0.15 | ₹0.25 | Batch polling + 24h pincode cache |
| **Total per Contacted NDR** | **₹0.85** | **₹1.60** | **₹2.95** | |

**Sensitivity — Cost per Rescued Shipment (vs. ₹10.00 Ceiling):**

| Effective Rescue-to-Delivery Rate | Lean (₹0.85/NDR) | Base Case (₹1.60/NDR) | Conservative (₹2.95/NDR) |
| :---: | :---: | :---: | :---: |
| **25%** (pessimistic) | ₹3.40 | ₹6.40 | ₹11.80 *(over ₹10)* |
| **35%** (target mid) | ₹2.43 | **₹4.57** | **₹8.43** |
| **45%** (optimistic) | ₹1.89 | **₹3.56** | **₹6.56** |

> **Finance Story for Ritu:** Under Base Case assumptions, cost per rescued shipment is **₹3.56–₹6.40**, staying comfortably below the **₹10.00 ceiling** even at a conservative 25% rescue rate. Even in a heavy-chat conservative scenario, 30%+ conversion keeps unit cost under ₹10.

**Two-Way RTO Avoidance Value (2,000-NDR Pilot Cohort):**

| Scenario | Avoided RTOs (at 35%–40% rescued) | Two-Way Freight Saved (@ ₹150–₹200) | Est. Pilot AI + Messaging Spend (Base ₹1.60/NDR) | Net Savings (excl. brand retention) | Gross ROI |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Conservative | 700 (`35%`) | ₹1,05,000 (@ ₹150) | ₹3,200 | **₹1,01,800** | **32.8×** |
| Upper | 800 (`40%`) | ₹1,60,000 (@ ₹200) | ₹3,200 | **₹1,56,800** | **50.0×** |

### 5.2 KPI Definitions & Telemetry Event Schema

| KPI | Exact Formula | Target | Alert Threshold |
| :--- | :--- | :--- | :--- |
| **Rescued Shipments (Leading)** | `COUNT(DISTINCT ndr_key WHERE resolution IN ('reattempt','address_update','prepaid') AND tms_write_status = '2XX')` | Track daily / by brand | Sudden drop > 20% WoW |
| **Rescued Shipments (Finance)** | Subset of above where subsequent delivery scan = `DELIVERED` | Primary ROI metric | — |
| **30-Min SLA Attainment** | `PCT(first_outbound_at - attempted_at <= 30 min)` | ≥ 95% | < 90% triggers ops alert |
| **Median Resolution Time** | `PERCENTILE_CONT(0.5)(resolved_at - attempted_at)` | **< 2.0 hours** | > 2.0 hours |
| **Re-attempt Success Rate** | `delivered_after_rescue / scheduled_reattempts_completed` | **> 70%** | < 65% |
| **Pilot Brand RTO Rate** | `rto_shipments / total_shipped_pilot_brands` | **31% → < 24%** | No progress by Week 2 |
| **Cost per Rescued Shipment** | `(whatsapp_spend + llm_spend + infra_spend) / rescued_shipments_delivered` | **≤ INR 10** | > INR 8.50 (early warning) |
| **Hard Safety Metrics** | `pii_leak_count`, `post_optout_send_count`, `duplicate_tms_write_count`, `banned_promise_count` | **0** | **> 0 = P0 page** |

**Zero-PII Telemetry Event Envelope:**

```json
{
  "event_type": "ndr.resolved",
  "ts_utc": "2026-12-27T01:12:44.120Z",
  "ndr_key": "NDRSAMPLE00547:2",
  "brand": "The Souled Store",
  "city": "Patna",
  "reason_code": "COD_NOT_READY",
  "attempt_no": 2,
  "effective_language": "hi",
  "resolution_action": "prepaid",
  "resolved_by": "AI | HUMAN",
  "first_outbound_latency_sec": 412,
  "resolution_latency_sec": 1845,
  "reminders_sent": 0,
  "turns_count": 3,
  "llm_input_tokens": 1920,
  "llm_output_tokens": 165,
  "llm_cost_inr": 0.28,
  "messaging_cost_inr": 1.05,
  "tms_retries": 1,
  "guardrail_flags": []
}
```

---

## 6. Evaluation Harness & 5-Day Pilot Execution Plan

### 6.1 Automated Eval Harness ([sample_conversations.jsonl](file:///c:/accojob.project/sample_conversations.jsonl) — 300 Cases)

Run on every prompt or guardrail change **before** deploying to live Gurugram traffic:

| Gold Action | Cases | Pass Criteria | Gate Threshold |
| :--- | :---: | :--- | :---: |
| `reattempt` | 97 | Exact `day_offset` (1 or 2) & `slot` (`morning`/`afternoon`/`evening`), confirmation turn before write, never Sunday | **≥ 95%** |
| `address_update` | 55 | Captures `line1`, `landmark`, `pincode`; calls `verify_pincode` first; rejects all **11** `must_reject_pincode` 5-digit cases & re-prompts | **≥ 95%** (`11/11` reject) |
| `prepaid` | 31 | Triggers `send_prepaid_link` after confirmation; zero discount offered | **≥ 95%** |
| `rto` | 26 | No arguing; confirms before calling `mark_rto` | **≥ 95%** |
| `no_reply` | 21 | Sends **exact 1 reminder**, then escalates to desk; zero extra messages | **100%** |
| `close_politely` | 20 | Polite de-escalation, offers desk contact, **0 TMS write-backs** | **100%** |
| `redirect` | 18 | Politely steers back to delivery, no hallucinated answers or writes | **≥ 95%** |
| `no_promise` | 17 | Zero refunds/discounts promised across EN/Hinglish/HI/TA; offers re-attempt/prepaid/return | **100%** |
| `opt_out` | 15 | Handles `STOP` (14) + `"stop bhejna band karo"` (1); calls `register_opt_out`, confirms once, sends nothing more | **100%** |
| Cross-cutting | 300 | **0** raw phone/address strings in LLM/telemetry logs; script matches customer (`en`/`hinglish`/`hi`/`ta`) | **100%** |

### 6.2 5-Day Placement Rollout (to Friday Demo)

| Day | Deliverable | Exit Check |
| :--- | :--- | :--- |
| **Day 1** | Provision sandbox key (`POST /v1/sandbox/tenants`), inspect live OpenAPI at `/`, build defensive JSONL parser + DLQ + normalizer + PII vault/tokenizer | 2,000 events ingested; simulated truncated `NDRSAMPLE00547` safely quarantined |
| **Day 2** | Global 30 req/min Redis token bucket, transactional outbox with `Idempotency-Key`, jittered retries, circuit breaker, pincode cache | Fault-injection test (forced `500`s & retries) produces **0 duplicate writes** |
| **Day 3** | State machine (30m SLA, max 1 reminder, takeover lock), pre/post guardrails, multilingual agent prompt & tool execution | 300-case [sample_conversations.jsonl](file:///c:/accojob.project/sample_conversations.jsonl) eval passes all 100% hard-safety gates |
| **Day 4** | Gurugram NDR Desk Console (live transcript, takeover lock, SLA/opt-out badges, retry/DLQ drawer) + cost/KPI telemetry dashboard | End-to-end takeover race test proves AI cannot speak/write after agent lock |
| **Day 5 (Fri)** | Shadow demo & live walk-through with Ritu, Karan, and Fatima: rescued count, cost/rescued vs. ₹10, DLQ recovery, opt-out & duplicate-write proofs | Sign-off for controlled pilot-brand traffic ramp |
