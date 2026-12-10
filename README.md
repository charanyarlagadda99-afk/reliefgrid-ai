# ReliefGrid AI — Emergency Response & Humanitarian Logistics Coordination Platform

> **Disclaimer**: ReliefGrid AI is a synthetic emergency logistics decision-support platform designed around Emergency Operations Centre (EOC) and Incident Response System (IRS) resource coordination concepts (referencing NDMA EOC principles conceptually). It is **not** officially integrated with, certified by, or authorised by any government agency. All dispatch, vehicle tracking, and flood disruption scenarios in the demonstration operate in explicit **simulation mode**.

---

## Core Closed-Loop Operational Workflow

ReliefGrid transforms evolving disaster reports, distributed warehouse stock, and road hazard conditions into feasible, explainable, and continuously updated delivery missions:

```
UNDERSTAND (NL Intake / Structured) → ASSESS (Needs & Open-Meteo Weather) → SOURCE (Verified Inventory)
→ ALLOCATE (Priority-Aware Equity Min-Cost Max-Flow) → OPTIMISE (Hazard-Aware NetworkX Routing + Fleet Matching)
→ DISPATCH (Simulated) → MONITOR (Live Map + WS) → REPLAN (Surgical Event Reassessment) → DELIVER (Atomic Reconciliation)
```

---

## Architecture Overview

- **Backend (`backend/`)**: Modular monolith built with Python, FastAPI, Pydantic v2, SQLAlchemy 2.x + Alembic, SQLite (local dev) & PostgreSQL (`psycopg3`, Neon production via Vercel Marketplace), NetworkX, HTTPX, and the official Google Gen AI SDK (`google-genai`).
- **Frontend (`frontend/`)**: React 19 + TypeScript + Vite + Tailwind CSS v4 + centralized design tokens (`src/styles/tokens.css`), React Router, TanStack Query, React Leaflet (OpenStreetMap attribution), Recharts, and Hybrid WebSocket (`/ws/operations`) + DB Cursor Event Sync (`/api/events?since_id=`).
- **Multi-Agent Coordination (`backend/app/agents/`)**:
  - `Incident & Needs Assessment Agent`
  - `Hazard & Environmental Intelligence Agent`
  - `Supply Network Intelligence Agent`
  - `Resource Allocation & Optimisation Agent`
  - `Route Intelligence Agent`
  - `Fleet & Mission Coordination Agent`
  - `Central Command & Coordination Agent`

Every execution is persisted in `agent_executions` and `audit_records` with timestamps, inputs, structured outputs, model/fallback status, allowlisted tool calls, validation status, and state changes.

---

## Prerequisites & Clean Setup

### 1. Environment Variables
Copy `.env.example` to `.env` at the repository root:

```bash
cp .env.example .env
```

Set `GEMINI_API_KEY` (optional — if omitted or quota-limited, ReliefGrid operates cleanly using documented deterministic fallback logic and explicitly labels every fallback output).

When `APP_ENV=production`, mutating endpoints enforce authentication and fail closed into safe **read-only mode** (`503`) unless `SESSION_SECRET` and operator/admin credentials (or API tokens) are configured server-side. `POST /api/demo/reset` requires an `admin` role or `X-Demo-Reset-Token`. Never place operator/admin credentials or API tokens inside `VITE_*` variables.

### 2. Backend Setup (`backend/`)

```bash
cd backend
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

On first startup, ReliefGrid initializes `reliefgrid.db`, seeds the synthetic Brahmaputra Valley Monsoon Flood scenario (**Operation JalSetu**), and computes Plan v1.

### 3. Frontend Setup (`frontend/`)

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`.

---

## Running Automated Tests

```bash
cd backend
.venv\Scripts\python -m pytest -v
```

Test suites across backend (`backend/tests/`: `test_unit_engine.py`, `test_api_and_e2e.py`, `test_security_and_google.py`) and frontend (`frontend/tests/frontend.test.ts`):
- **Backend (`pytest`, 60 tests)**: Priority scoring bounds, atomic inventory reservation & over-allocation rejection, fair two-tier equity allocation, unmet-demand root-cause diagnostics, closed-road exclusion & alternative routing, preloaded graph equivalence, weather failure caching + road-caution propagation, two-pass planned mission recovery & compatibility-aware fleet packing (`VEH-201`), mid-transit closure rerouting, partial delivery reconciliation, surgical stock reduction, snapshot delta comparisons, Alembic schema migrations, URL normalization & serverless guards, RBAC (`401`/`403`), shared DB rate limiting (`429`), payload bounds (`413`), security headers, WebSocket origin validation (`1008`) & `?since_id=` event cursor sync, secret redaction, Cloud Logging JSON formatting, Google Cloud Translation v2 fallback paths, typed agent tracing (`AgentExecutionSpec`), allowlisted copilot tool validation, Gemini exception classification, and Embeddings vector caching.
- **Frontend (`npm test`, 8 tests)**: Automated WCAG 2.2 AA contrast verification over `tokens.css`, `apiFetch` & `resolveWsUrl` URL helpers, accessibility landmarks (`aria-live`, `#main-content`, table captions/`scope="col"`, non-color `StatusBadge` icons, explicit `<input>`/`<select>` labeling across all 9 workspaces), and durable DB polling sync fallback.

Run checks locally:
```bash
cd backend && ruff check app tests migrations && pytest -v
cd frontend && npm run typecheck && npm test && npm run build
```

---

## Documentation & Vercel Deployment

- [Architecture & API Guide](docs/ARCHITECTURE.md)
- [Operational Decision Engine](docs/DECISION_ENGINE.md)
- [Judge Demo Runbook](docs/DEMO_RUNBOOK.md)
- [Vercel Serverless & Neon PostgreSQL Deployment Guide](docs/DEPLOYMENT_VERCEL.md)
- [Security Threat Model & Free-Tier Cost Controls](docs/SECURITY_AND_COST.md)

---

## Demonstration Sequence (Operation JalSetu)

Use the **Simulation & Disruption Lab** (`/simulation`) or API endpoints:
1. **Reset & Load Flood Scenario**: Seeds 4 relief centres (`RC-MAJ`, `RC-DHE`, `RC-BAR`, `RC-MOR`), 3 suppliers (`SUP-GUW`, `SUP-TEZ`, `SUP-JOR`), 5 varied-capacity vehicles (including `VEH-401` rescue boat for waterway corridors), and 16 bidirectional road corridors with deliberate water scarcity (`130` available vs `170` required).
2. **Inspect Allocations & Unmet Demand** (`/allocations`): Verify two-tier equity baseline protection and honest `40` jerrycans unmet water reporting.
3. **Dispatch & Advance Simulation** (`/fleet` & `/map`): Dispatch assigned vehicles in simulation mode and advance transit ticks.
4. **Inject Bridge Closure** (`EDG-KALI-BRIDGE`): Observe surgical rerouting around Kaliabhomora Bridge while leaving unaffected and delivered missions untouched.
5. **Inject Vehicle Failure**, **Demand Surge**, and **Stock Reduction**: Observe automatic vehicle reassignment, inventory re-sourcing, and **Plan Snapshot Comparison** (`v1` vs `vN`).
6. **Confirm Delivery**: Reconcile consumed stock (`total_stock -= delivered`), release unused reservations, update remaining centre demand, and return the vehicle to `available`.

---

## Further Documentation
- Live Interactive API Docs: `http://127.0.0.1:8000/docs` (when backend is running locally)
