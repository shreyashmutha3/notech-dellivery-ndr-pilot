# Notech × Dellivery — NDR Rescue Pilot

Automated, policy-safe Cash-on-Delivery (COD) recovery system for Dellivery's Gurugram last-mile operations desk. Reaches failed-delivery (NDR) customers in **English, Hinglish (Roman), Hindi (Devanagari), and Tamil**, fixes delivery issues safely without violating brand or legal rules, writes verified outcomes back to the TMS with duplicate protection, and gives ops agents a login-protected live console.

- **Live Frontend (Vercel):** https://notech-dellivery-ndr-pil.vercel.app
- **Live Backend (Render):** https://notech-dellivery-ndr-pilot.onrender.com
- **Health Check:** https://notech-dellivery-ndr-pilot.onrender.com/health
- **Architecture:** [ARCHITECTURE.md](./ARCHITECTURE.md)
- **Discovery Brief:** [docs/discovery.md](./docs/discovery.md)
- **Pilot Pack Inputs:** `client_brief.md`, `kickoff_transcript.md`, `ndr_events.jsonl` (2,000 events), `sample_conversations.jsonl` (300 gold conversations)

---

## Quick Setup (Local, Zero Docker)

### 1. Backend (FastAPI)

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env: set OPS_PASSWORD (required for ops login). Leave TMS_BASE_URL/TMS_API_KEY blank for offline mock mode.
uvicorn backend.main:app --reload --port 8000
```

### 2. Frontend (React + Vite + Tailwind)

```bash
cd frontend
npm install
cp .env.example .env   # optional locally; Vite proxies /desk, /ndr, /health, /webhooks to 127.0.0.1:8000
npm run dev            # http://localhost:5173
```

### 3. Tests & Evaluation

```bash
pytest -v                         # 54/54 backend, contract, auth, CORS, Postgres encryption, concurrency tests
python -X utf8 eval_harness.py    # 300/300 sample conversations (11/11 5-digit pincodes blocked, 0 PII leaks)
node frontend/tests/smoke_tabs.mjs # 5/5 frontend render, ErrorBoundary & null-guard smoke tests
npm --prefix frontend run build   # production bundle check
```

---

## Environment Variables

See [`.env.example`](./.env.example) for the complete template (no secrets are committed).

| Variable | Where | Purpose |
| :--- | :--- | :--- |
| `TMS_BASE_URL`, `TMS_API_KEY` | Render / `.env` | Both must be set to switch `/health` from `transport=mock` to `transport=http`. |
| `DATABASE_URL` | Render / `.env` | Hosted Postgres URL (e.g., Neon). Auto-selects `db_backend=postgres` with `DB_BACKEND=postgres`. |
| `OUTBOX_ENCRYPTION_KEY` | Render / `.env` | Fernet key encrypting PII vault entries, conversation state, transcripts, and pending outbox payloads at rest. |
| `OPS_USERNAME`, `OPS_PASSWORD` | Render / `.env` | Backend-only ops login credentials (never placed in `VITE_*` or frontend code). |
| `OPS_AUTH_REQUIRED` | Render / `.env` | Defaults to `true` (fail-closed: `503` if `OPS_PASSWORD` unset, `401` without valid Bearer token). |
| `CORS_ORIGINS` | Render / `.env` | Comma-separated allowlist (`https://notech-dellivery-ndr-pil.vercel.app,http://localhost:5173,http://127.0.0.1:5173`). |
| `ENABLE_EVAL_HOOKS` | Render / `.env` | Gates `/api/eval/conversations` and `/api/eval/conversations/{id}/messages`. |
| `VITE_API_BASE_URL` | Vercel | Public Render backend URL (`https://notech-dellivery-ndr-pilot.onrender.com`). |

---

## Ops Console Test Login

- Open **Live Desk Console** on https://notech-dellivery-ndr-pil.vercel.app.
- **Username:** configured via `OPS_USERNAME` on Render (default: `gurugram_ops`).
- **Password:** configured exclusively via `OPS_PASSWORD` on Render (not committed to this repository; reviewers should request it out-of-band or set their own in local `.env`).
- All ops endpoints (`/desk/*`, `/ndr/{id}/reply`, `/auth/me`) return `HTTP 401` without login. The legacy unauthenticated `/desk` HTML page has been retired (`HTTP 410 Gone`).

---

## Required Eval Hook Endpoints (Unchanged Paths & Shapes)

- `POST /api/eval/conversations` — `{ "awb", "tms_api_key" }` → `{ "conversation_id", "messages": [{ "text" }] }`
- `POST /api/eval/conversations/{id}/messages` — `{ "text" }` → `{ "messages": [{ "text" }] }`
- Strictly isolated per API key (rate limiter, client, cache, tenant-scoped `STOP` hash). Replies only after read-back verification from the TMS. Never logs or stores plaintext `tms_api_key`.

---

## Feature Status (Honest Snapshot)

| Area | Status | Evidence / Notes |
| :--- | :---: | :--- |
| Dual-path ingestion (`50/page` polling + webhook + DLQ) | **Live** | Live Render `/health`: `2,014` records polled, `transport=http`, `dlq_count=0` |
| Postgres persistence + Fernet encryption at rest | **Live** | Verified across Render restart: `eval_8c071b3157434b31` resumed, `reattempt_events=1`, `STOP` survived (`messages=[]`) |
| Multilingual zero-jargon flows (`en`, `hinglish`, `hi`, `ta`) | **Live** | 6/6 scenarios passed live on Render against the Dellivery TMS sandbox |
| Address fix + prepaid followed by slot reschedule | **Live** | TMS leaves `status=NDR, next_attempt=null`; agent collects slot and books `REATTEMPT_SCHEDULED` |
| Safety guardrails (`STOP`, abuse, no-promise, 5-digit pincode, Sunday block) | **Live** | `300/300` eval harness (`11/11` truncated pincodes rejected, `0` PII leaks); post-abuse keeps reminders off & hands real requests to human |
| Idempotent TMS writes + read-before-retry + `429 Retry-After` | **Live** | Local fault-injection tests (`11/11`) + live duplicate `Idempotency-Key` proof (`reattempt_events=1`) |
| Auth-protected React Live Desk Console + Error Boundary | **Live** | Vercel verified in headless Chrome CDP across all 4 tabs (`0` console errors); all 12 ops routes return `401` without login |
| `Executive Overview`, `Safety Simulator`, `Unit Economics` tabs | **Static / Local** | Clearly labeled `(Dataset)`, `(Local)`, `(Estimates)` — not live API feeds |
| Hosted LLM intent extractor (beyond deterministic rules) | **Not enabled yet** | Local Ollama router scaffold exists in `backend/ai/` (disabled by default); deterministic rules handle all current flows |
| Automated voice call fallback | **Out of scope** | Deferred pending approval |

---

## Verified Metrics Snapshot

- **Pytest suite:** `54 passed in 6.87s`
- **300-case eval harness:** `300/300 (100%)`, `pii_leaks_in_telemetry: 0`, modeled `cost_per_rescued_inr: ₹2.05` (target `≤ ₹10`, clearly labeled as an estimate)
- **Live Render eval-hook latency (with active poller):** `min=370ms`, `avg=1300ms`, `p95=2362ms`, `max=2949ms` across 25 calls
- **Frontend smoke test:** `5/5 passed` + live headless Chrome CDP check (`CONSOLE_ERRORS=[]`, `EXCEPTIONS=[]`, `FAILED_REQUESTS=[]`)

---

## AI Usage Log

This project was built with AI-assisted coding and review (Google Antigravity / Gemini) under direct engineering direction and live verification:
- **Used for:** repository scaffolding, layered FastAPI modules, guardrail & multilingual playbook drafting, React Live Desk Console + ErrorBoundary implementation, unit/adversarial/smoke test generation, and debugging live Render/Neon/Vercel deployment issues.
- **Human verification & real-world catches:** every claimed fix was executed against `pytest`, `eval_harness.py`, the live Dellivery TMS sandbox, Render + Neon Postgres, and headless Chrome on Vercel. Real bugs caught and fixed during live verification included: cross-tenant `STOP` collision on shared sandbox phones (`29df226`), synchronous poller DB contention causing 71s latency (`29df226`), undefined `dark` prop crashing the Live Desk tab (`8613c3a`), bare numeric replies overwriting Tamil language state (`a27d8a9`), and retiring the unauthenticated legacy `/desk` page (`ea2ede2`).
- **Privacy rule:** no real customer data or API keys were placed in prompts, commits, or git history.
