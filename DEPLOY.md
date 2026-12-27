# Notech × Dellivery NDR Rescue Pilot — Deployment Guide (Zero-Docker)

This guide deploys both the **React Executive Showcase** (`frontend/` → [App.jsx](file:///c:/accojob.project/App.jsx)) and the **FastAPI Backend + Built-In Gurugram Desk Console** (`/desk`) with **no Docker required**, using built-in **SQLite (WAL mode)** for local persistence.

---

## Option A — Single-Service Deploy (Render / Railway / Any Linux Host)

The FastAPI server automatically serves the compiled React app (`frontend/dist`) at `/` while keeping `/desk`, `/health`, `/docs`, `/webhooks/*`, `/ndr/*`, and `/desk/*` on the same origin.

### Build Command
```bash
pip install --no-cache-dir -r requirements.txt && npm --prefix frontend ci && npm --prefix frontend run build
```

### Start Command
```bash
uvicorn backend.main:app --host 0.0.0.0 --port $PORT
```

### Health Check Path
```text
/health
```

- **Render Blueprint:** Commit and connect the repo — [render.yaml](file:///c:/accojob.project/render.yaml) is pre-configured.
- **Railway / Procfile hosts:** Automatically picks up [Procfile](file:///c:/accojob.project/Procfile).

---

## Option B — Separate Frontend (Vercel) + Backend (Render / Railway)

1. **Frontend (Vercel):**
   - Root Directory: `frontend`
   - Build Command: `npm run build`
   - Output Directory: `dist`
   - [frontend/vercel.json](file:///c:/accojob.project/frontend/vercel.json) handles SPA fallback rewrites.
2. **Backend (Render / Railway):**
   - Set `CORS_ORIGINS=https://your-vercel-app.vercel.app` (no trailing slash).

---

## Option C — Local / Windows VPS (Zero Docker)

```powershell
# 1. Install Python runtime deps
pip install -r requirements.txt

# 2. Build production React bundle (use npm.cmd if PowerShell blocks npm.ps1)
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build

# 3. Configure env (optional — mock TMS + SQLite work with zero edits)
Copy-Item .env.example .env

# 4. Run production server serving BOTH React UI (/) and Ops Desk (/desk)
uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

Endpoints:
- React Executive Showcase: `http://localhost:8000/`
- Gurugram NDR Desk Console: `http://localhost:8000/desk`
- Health Check: `http://localhost:8000/health`
- Swagger API Docs: `http://localhost:8000/docs`

---

## Database & Scaling Notes (No Docker Needed)

- **Default (single instance):** `DB_BACKEND=sqlite`, `SQLITE_DB_PATH=data/ndr_pilot.db` (WAL mode, zero external service).
- **Production multi-node (still zero Docker):**
  - Swap SQLite for managed **Neon Serverless Postgres**.
  - Add managed **Upstash Redis** and set `REDIS_URL=rediss://...` (uncomment `redis` in [requirements.txt](file:///c:/accojob.project/requirements.txt)) to share the 28 req/min Lua token bucket across multiple API workers.

---

## Pre-Deploy Checklist

- [ ] `pytest -v` passes (`34/34`+).
- [ ] `python -X utf8 eval_harness.py` passes (`300/300`, `pii_leak_count: 0`, `cost_per_rescued_inr <= 10`).
- [ ] `npm.cmd --prefix frontend run build` succeeds cleanly.
- [ ] Never commit `.env` or `data/*.db` (already excluded in [.gitignore](file:///c:/accojob.project/.gitignore)).
- [ ] Before enabling live TMS writes: provision sandbox key, verify exact OpenAPI paths, set `TMS_BASE_URL`, `TMS_API_KEY`, and `TMS_PATH_*` in host secrets, then run:
  ```powershell
  python -X utf8 scripts\sandbox_smoke.py --strict-paths
  ```
- [ ] Confirm with Legal/Ops whether `DND_QUIET_HOURS_ENABLED` should stay `false` or flip to `true` (`21:00–09:00 IST`).
