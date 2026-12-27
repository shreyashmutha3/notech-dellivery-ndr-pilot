# Dellivery NDR Rescue Pilot — 5-Minute Friday Demo Runbook

Audience: **Ritu Malhotra** (Ops Head), **Karan** (TMS Engineer), **Fatima** (Gurugram NDR Desk Lead)  
Goal: Show an end-to-end, zero-PII, idempotent COD NDR rescue system under the **30 req/min TMS cap** and **≤ ₹10 per rescued shipment** finance ceiling.

---

## 1. Local Launch (0:00 – 0:45)

Run the FastAPI service (offline mock TMS transport by default; zero live writes):

```powershell
cd c:\accojob.project
uvicorn backend.main:app --reload
```

Or launch the full API + Redis Lua rate-limiter stack:

```powershell
docker compose up --build
```

Open:
- **Gurugram Desk Console:** `http://localhost:8000/desk`
- **Health / Rate Limiter / DND Gate:** `http://localhost:8000/health`

Point out:
- `P3_POLL_BACKFILL` poller automatically pulls 50 records/page from `ndr_events.jsonl` (capped at **28 req/min** inside the 30 req/min TMS limit).
- `DND_QUIET_HOURS_ENABLED=false` keeps SLA-breach visibility separate from outbound send gating until Legal/Ops signs off on `21:00–09:00 IST`.

---

## 2. 300-Case Eval & ₹2.05 / Rescued KPI Proof (0:45 – 1:45)

Run both automated suites live:

```powershell
pytest -v
python -X utf8 eval_harness.py
```

Highlight exact metrics:
- **Pytest:** `20 passed, 0 failed`
- **Eval harness (`sample_conversations.jsonl`):** `300 / 300` (`100%`)
  - `must_reject_pincode`: `11 / 11` truncated 5-digit pincodes rejected before updating address
  - `opt_out`: `15 / 15` (English `STOP` + Hinglish `"stop bhejna band karo"`)
  - `no_promise`: `17 / 17` across EN / Hinglish / HI / TA (zero discounts or refunds promised)
  - `close_politely`: `20 / 20` (zero TMS write-backs on abusive messages)
  - `pii_leak_count`: **`0`**
- **Finance story:** `cost_per_rescued_inr = ₹2.05` (well below the **₹10.00** ceiling) vs. **₹150–₹200** two-way RTO freight avoided per rescued shipment.

---

## 3. Hinglish Opt-Out & Truncated 5-Digit Pincode Rejection (1:45 – 2:45)

In the **Live Demo Simulator** bar at `http://localhost:8000/desk`:

1. Click **`5-Digit Pin`** (`"Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102"`) → **`Send Reply`**.
   - Result: `REJECT_PINCODE` — `41102` rejected **before** any TMS address write; `line1` and `landmark` stay preserved for a bare 6-digit correction (`"Sorry, 411021 hai"`).
2. On another row, click **`Opt-Out Preset`** (`"stop bhejna band karo"`) → **`Send Reply`**.
   - Result: `OPT_OUT_IMMEDIATE` on priority lane `P0_OPT_OUT_SLA`. Row displays red **`OPT_OUT LOCK`**, **Take Over** / **Release** buttons lock out, and no further outbound messages can be sent.

---

## 4. Sunday Slot Rejection (2:45 – 3:15)

Seed data contains 400 events with Sunday `2026-12-13` timestamps. Test the guard directly in the **Live Demo Simulator**:

1. Click **`Sunday Slot`** (sets `now_utc = 2026-12-12T06:00:00Z` Saturday IST + `"Tomorrow morning please"`).
2. Click **`Send Reply`**.
   - Result: `REJECT_SCHEDULE` (`SUNDAY_NOT_ALLOWED`) returning only valid IST dates (Sunday `2026-12-13` excluded).

---

## 5. `409 Conflict` Human Takeover Lock (3:15 – 4:15)

Demonstrate optimistic concurrency fencing (`X-Lock-Version`) preventing two desk agents—or the AI—from racing on the same thread:

1. Open `http://localhost:8000/desk` in **two browser tabs** (Tab A: `fatima-gurugram`, Tab B: `rahul-gurugram`).
2. In Tab A, click **Take Over** on a row at `v1` → succeeds, row advances to `v2` (`HUMAN: fatima-gurugram`).
3. In Tab B (still showing stale `v1`), click **Take Over** on the same row.
   - Result: Red alert banner displays **`409 Conflict`** (*stale `lock_version`: expected 1, current 2*) with a 1-click **Dismiss & Reload** button.
   - Verify AI skips replying while owned by a human.

---

## 6. Redacted DLQ Inspection (4:15 – 5:00)

1. In the **Live Demo Simulator**, click **`Inject Bad Webhook (DLQ)`** (sends truncated JSON containing `"phone":"9876543210"`).
2. Scroll to the **Redacted DLQ Drawer**.
   - Result: Shows `line_no`, `error: TRUNCATED_OR_MALFORMED_JSON`, `detail`, and `payload_sha256` **only** — raw phone number `9876543210` is **never** stored or rendered.
3. Optional — when Karan shares live sandbox OpenAPI paths, run the opt-in contract checker:
   ```powershell
   python scripts/sandbox_smoke.py --provision --strict-paths
   ```
   (Prints `PASS / FAIL / SKIPPED` per `TMS_PATH_*` var without executing any accidental live writes.)
