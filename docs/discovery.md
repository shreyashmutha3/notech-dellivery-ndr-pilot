# Dellivery NDR Rescue Pilot — Discovery Brief

> **Source note:** Grounded strictly in [client_brief.md](file:///c:/accojob.project/client_brief.md), [kickoff_transcript.md](file:///c:/accojob.project/kickoff_transcript.md), [README.md](file:///c:/accojob.project/README.md), and the 2,000-event sample feed ([ndr_events.jsonl](file:///c:/accojob.project/ndr_events.jsonl)). `docs/assignment.md` is not present in this repository, so rubric-specific items should be cross-checked once that file is added.

---

## 1. Users & Stakeholders

| Stakeholder | Role | Primary Need |
| :--- | :--- | :--- |
| **Ritu Malhotra** | Head of Last-Mile Operations | Cut pilot-brand RTO rate (`31% → < 24%`), track rescued shipments & cost/rescue (`≤ ₹10`). |
| **Fatima** | Gurugram NDR Desk Lead (40 agents) | Single screen to see every chat, spot escalations, take over any thread, avoid spamming customers. |
| **Karan** | TMS Engineer | Respect 30 req/min limit, survive flaky `5xx`s, send `Idempotency-Key` on writes, check pincodes first. |
| **D2C Brands (10 in sample)** | Wakefit, Plum, boAt, Snitch, etc. | Recover COD orders without unauthorized discounts, refunds, or free-delivery promises. |
| **COD Customers** | North, West & South India buyers | Fast, polite resolution in their language/script (English, Hinglish, Hindi Devanagari, Tamil). |

## 2. Today's Process (Baseline Pain)

- ~18% of COD shipments fail on the first attempt (NDR).
- The 40-person Gurugram NDR desk calls customers manually from a spreadsheet, reaching only **~35%**—often **after** the courier has already marked the parcel for return.
- Each RTO costs the brand **₹150–₹200** in two-way freight, driving brand churn.
- Previous operational incidents:
  - A vendor retried a reschedule without `Idempotency-Key` → **duplicate courier runs** & penalties.
  - A desk agent offered **10% off** to save an RTO → brand billed Dellivery.
  - Webhooks silently dropped NDR events; legacy TMS returns intermittent `5xx` and `429`.

## 3. Pilot Success Metrics (4 Weeks)

| Metric | Baseline | Target | Notes |
| :--- | :---: | :---: | :--- |
| RTO rate (pilot brands) | 31% | **< 24%** | Primary brand-retention metric |
| Re-attempt success rate | Unoptimized | **> 70%** | Delivered on scheduled next run |
| Median time to resolve | Hours / days | **< 2 hours** | `resolved_at - attempted_at` |
| First outreach speed (SLA) | Manual / late | **≤ 30 min** | From `attempted_at` |
| Cost per rescued shipment | Manual 40-agent desk | **≤ ₹10** | Modelled estimates clearly labelled until live billing |
| Safety violations | — | **0** | PII leaks, post-`STOP` sends, illegal promises, duplicate writes |

## 4. In Scope (Pilot)

- Dual-path ingestion: paginated TMS feed (`50/page`, `per_page`, `next_page`) + webhook fast path, deduplicated by `ndr_id` and `awb`, with malformed JSONL quarantined to a redacted DLQ.
- Multilingual chat resolution across **English**, **Roman-script Hinglish**, **Devanagari Hindi**, and **Tamil** (city fallback when `preferred_language` is `null` — 613/2,000 rows).
- Three automated rescue flows + safe closure:
  1. **Slot reschedule** (today..`+3 days` IST, no Sundays, `morning`/`afternoon`/`evening`).
  2. **Address fix** (house/flat no. + landmark + pincode serviceability check before write).
  3. **COD-to-prepaid link** (exact amount; sends TMS `payment_link` noting payment is pending).
  4. **Refusal / "never ordered"** → calm confirmation and RTO; **Abusive** → polite close, no write-back.
- `STOP` opt-out suppression, max **1 reminder**, **encrypted resumable outbox** with `Idempotency-Key`, read-before-retry after timeout/`5xx`, and Gurugram desk takeover lock (`X-Lock-Version` `409 Conflict`).
- Zero-PII boundary: raw phone, street address, and pincode masked before any AI call, transcript log, or telemetry.

## 5. Out of Scope (Pilot)

- Offering discounts, coupons, cashback, refunds, or free delivery.
- Scheduling re-attempts on Sundays or beyond `+3` calendar days (escalates to human desk).
- Multi-reminder spam sequences (hard cap: 1 reminder).
- Automated voice calling *(deferred to Phase 7 pending explicit approval)*.
- Direct brand billing, refund execution, or courier payout reconciliation.

## 6. Key Risks & Mitigations

| Risk | Mitigation |
| :--- | :--- |
| Double-booked courier runs on flaky TMS `5xx`/timeouts | Encrypted persistent outbox before send + deterministic `Idempotency-Key` + exact-value `GET /v1/shipments/{awb}` read-before-retry. |
| Raw PII leaking into third-party AI logs or transcripts | `PIIVault` tokenization + scrubbing phones, emails, street addresses, and 6-digit pincodes in stored transcripts and LLM prompts. |
| Rate-limit exhaustion (`30 req/min/key`) | Per-key token bucket capped at 28 req/min with priority lanes (`P0` opt-out never starved by `P3` polling) and `429 Retry-After` handling. |
| Hostile idiom `"stop wasting my time"` misread as opt-out | Scoped explicit opt-out matching; abusive messages route to polite de-escalation with **no TMS write-back**. |
| Seed/TMS data quirks (`null` lang, Sunday `attempted_at`, `PREPAID_PENDING`) | City fallback router, explicit IST Sunday filter, and live-verified TMS status/payload normalization. |
| Ephemeral cloud storage resetting state on redeploy | SQLite WAL locally; Phase 4 moves conversations, STOP list, outbox, and timeline to hosted Postgres. |
