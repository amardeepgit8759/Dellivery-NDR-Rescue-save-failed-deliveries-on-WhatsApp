# Dellivery NDR Rescue

An AI-powered **Non-Delivery Report (NDR)** recovery agent that engages customers in **English, Hindi (Devanagari), Hinglish, and Tamil**, enforces deterministic safety guardrails (reversible PII masking, pre-LLM `STOP` opt-out, false-promise blocker), writes structured outcomes back to Dellivery's mock TMS safely and idempotently, and gives operations a live control tower with human takeover and an append-only audit timeline.

## Architecture

```mermaid
flowchart LR
    C[Customer / Eval Harness] -->|POST /api/eval/conversations & /messages| API[FastAPI Backend]
    OPS[Ops Console - React/TS/Tailwind] <-->|REST /api/metrics, /conversations, /takeover, /reminder| API

    subgraph Safety_And_Agent ["Safety & Agent Pipeline"]
        API --> PII["mask_pii()"]
        PII --> STOP{"is_opt_out()?"}
        STOP -->|Yes| TMS_OPT[Immediate TMS Opt-Out]
        STOP -->|No| FSM["Agent FSM + Structured Extractor (Gemini / Fallback)"]
        FSM --> PROM["sanitize_reply() Promise Blocker"]
    end

    PROM --> GATE{"Explicit Confirmation?"}
    GATE -->|Yes| TMSClient["TMSClient (25 rpm, Backoff+Jitter, Idempotency-Key)"]
    TMSClient <-->|HTTPS Bearer| TMS["Dellivery TMS Sandbox"]
    API --> DB[("SQLAlchemy DB (SQLite / Postgres)\nshipments, conversations, messages,\ntimeline_events, idempotency_keys, brand_configs")]
```

## Live Deployment & Screenshots

- **Live Backend URL:** `https://ndr-rescue-api-07cp.onrender.com/docs` *(placeholder)*
- **Live Ops Console URL:** `ndr-rescue-dashboard.onrender.com/` *(placeholder)*
- **Screenshots:**
  - `docs/screenshots/ops-console.png` *(placeholder — MetricsBar + ShipmentList + ChatView + TimelinePanel)*
  - `docs/screenshots/human-takeover.png` *(placeholder — Human Takeover toggle & 1-reminder cap)*

## Environment Variables

Copy [.env.example](.env.example) to `.env`:

| Variable | Required | Default | Description |
|---|---|---|---|
| `ENABLE_EVAL_HOOKS` | Yes (for eval) | `false` | Gates `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages` (returns `404` when `false`). |
| `TMS_BASE_URL` | Yes | `https://d2fx6o52qv8n2b.cloudfront.net` | Base URL for Dellivery mock TMS sandbox. |
| `LLM_API_KEY` | No | `""` | Gemini API key for structured JSON extraction. Falls back to deterministic multilingual extractor when empty. |
| `DATABASE_URL` | Yes | `sqlite:///./ndr_rescue.db` | SQLAlchemy connection string (SQLite locally or PostgreSQL in production). |
| `TMS_RATE_LIMIT_RPM` | No | `25` | Client-side rate limit cap below the sandbox 30 req/min limit. |
| `CORS_ORIGINS` | No | `*` | Allowed origins for the Ops Console. |
| `VITE_API_BASE_URL` | Frontend | `http://localhost:8000` | Backend API base URL consumed by the React Ops Console. |

> **Note:** `POST /api/eval/conversations` always uses `tms_api_key` from the request body (never a global env var).

## Local Setup

### 1. Backend
```bash
cd backend
python -m pip install -r requirements.txt
python seed_demo.py                # Optional: seeds 5 multilingual demo NDRs
set ENABLE_EVAL_HOOKS=true         # PowerShell: $env:ENABLE_EVAL_HOOKS="true"
uvicorn app.main:app --reload --port 8000
```

### 2. Frontend Ops Console
```bash
cd frontend
npm install
npm run dev                        # Opens http://localhost:5173
```

## Verified Benchmarks & Test Results

| Suite | Result | Details |
|---|---|---|
| **Deterministic Eval Harness** (`eval_harness.py`) | **300/300 (100.0%)** | `en` 94/94, `hi` 69/69, `hinglish` 88/88, `ta` 49/49 • **11/11** invalid pincode rejections • **40/40** safety/opt-out checks • ₹0.00 API cost |
| **Live Gemini 2.5 Flash Check** (15 diverse convos) | **15/15 (100.0%)** | `en` 6/6, `hi` 3/3, `hinglish` 3/3, `ta` 3/3 • **0** PII leaks • **0** HTTP 429s • 8,131 total tokens (26 LLM calls / 27 turns; `STOP` bypasses LLM) • avg **3,177 ms** / p95 **5,358 ms** • **₹0.44 / rescued shipment** (target < ₹10.00) |
| **Backend Tests** (`pytest`) | **13/13 passed** | `test_tms_client.py`, `test_safety.py`, `test_eval_hooks.py` |
| **Frontend Build** (`npm run build`) | **0 errors** | Clean TypeScript + Vite production bundle |

## Running Tests & Eval Harness

```bash
# Unit & end-to-end tests (from backend/)
cd backend
python -m pytest -v tests/test_tms_client.py tests/test_safety.py tests/test_eval_hooks.py

# Eval harness (uses /data if present, otherwise built-in multilingual smoke set)
python -m app.eval_harness
python -m app.eval_harness --data-path ../data/sample_conversations.jsonl
```

## Deployment

### Docker (Backend)
```bash
docker build -t dellivery-ndr-rescue .
docker run -p 8000:8000 -e ENABLE_EVAL_HOOKS=true -e TMS_BASE_URL=https://d2fx6o52qv8n2b.cloudfront.net dellivery-ndr-rescue
```

### Render
A ready-to-use [render.yaml](render.yaml) blueprint is included for deploying both the Dockerized FastAPI backend and the static React Ops Console. Set `LLM_API_KEY` and `VITE_API_BASE_URL` in the Render dashboard.
