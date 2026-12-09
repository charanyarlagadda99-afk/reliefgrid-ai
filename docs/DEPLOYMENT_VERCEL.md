# ReliefGrid AI — Vercel Serverless & Neon PostgreSQL Deployment Guide

## 1. Hosting Architecture (Vercel-Only Compute + Neon Postgres)

ReliefGrid deploys cleanly across **two Vercel projects** connected to the same GitHub repository (recommended per modular boundaries):

| Component | Vercel Project Root | Framework / Runtime | Entrypoint / Output | Compute Plan Target |
|---|---|---|---|---|
| **Frontend SPA** | `frontend/` | Vite + React 19 + TS | `dist/` ([vercel.json](file:///d:/prompt%20wars/frontend/vercel.json)) | Vercel Hobby |
| **Backend API** | `backend/` | Python 3.12+ / FastAPI ASGI | `app/main.py` via [pyproject.toml](file:///d:/prompt%20wars/backend/pyproject.toml) & [vercel.json](file:///d:/prompt%20wars/backend/vercel.json) | Vercel Hobby (Fluid Compute) |
| **Managed PostgreSQL** | Vercel Marketplace (`neon`) | PostgreSQL 16/17 (SSL/TLS) | `POSTGRES_URL` / `DATABASE_URL` | Neon Free Plan |

> **Transparency Note**: Managed PostgreSQL storage is provisioned via **Neon** through the **Vercel Marketplace** integration; all application hosting and compute runs strictly on Vercel Functions and Vercel CDN.

---

## 2. Database Migration & Initialisation (`SQLite` Local → `Neon PostgreSQL` Production)

### Connection Strings & Co-location
- **App Runtime (`POSTGRES_URL` — Pooled):** Must use Neon's `-pooler` PgBouncer transaction endpoint:
  ```text
  postgresql://USER:PASSWORD@ep-<project-id>-pooler.<region>.aws.neon.tech/neondb?sslmode=require
  ```
  ReliefGrid detects `-pooler` hosts (`is_pooled_postgres_url()`) and `VERCEL=1`, enabling `NullPool`, enforcing `sslmode=require`, setting `connect_timeout=10` (accommodating Neon 5-minute idle auto-suspend cold wakes of ~0.5–2s), and setting `prepare_threshold=None` so `psycopg3` server-side prepared statements do not conflict with PgBouncer transaction pooling.
- **Schema Migrations & `pg_dump` / `pg_restore` (`POSTGRES_URL_NON_POOLING` / `DIRECT_URL`):** Alembic prefers the direct non-pooling endpoint when set:
  ```text
  postgresql://USER:PASSWORD@ep-<project-id>.<region>.aws.neon.tech/neondb?sslmode=require
  ```
- **Region Co-location:** Vercel Functions default to `iad1` (Washington, D.C.); provision Neon PostgreSQL in **`aws-us-east-1`** (`N. Virginia`) so compute-to-database RTT remains within the same US-East corridor on Hobby/Free tiers.
- Run schema migrations once against the direct/non-pooling URL:
   ```bash
   cd backend
   alembic upgrade head
   ```
- On first startup, `ensure_runtime_initialized()` seeds **Operation JalSetu** **only when zero incidents and zero items exist** (`IntegrityError` caught safely across concurrent cold starts). Existing production data is never overwritten.

---

## 3. Authentication, CSRF & Fail-Closed Production Behaviour

- When `APP_ENV=production`:
  - `auth_enforced` is always `True`. If `SESSION_SECRET` (`>= 16` chars) + account credentials (or valid API tokens) are **missing or invalid**, `read_only_mode` activates automatically and **all mutating endpoints fail closed** (`503 Service Unavailable`) while `GET` telemetry stays readable.
  - Interactive browser login uses `POST /api/auth/login` -> DB-backed `auth_sessions` + HMAC-signed `HttpOnly; Secure; SameSite=None` cookies (for cross-origin Vercel projects) paired with per-session `X-CSRF-Token` validation and `CORS_ORIGINS` origin verification. No operator/admin secrets are ever placed in `VITE_*` variables.
  - `operator` sessions cannot invoke `POST /api/demo/reset` (`403 Forbidden`); `admin` role or `X-Demo-Reset-Token` is required.

### Backend Project (`backend/`) Environment Variables (Set via Vercel Settings — Never Commit `.env`)

| Variable | Required in Prod | Description |
|---|---|---|
| `APP_ENV` | Yes (`production`) | Enforces authentication & fails closed if auth secrets are absent |
| `POSTGRES_URL` | Yes | Neon **pooled** `-pooler` PostgreSQL connection string |
| `POSTGRES_URL_NON_POOLING` | Recommended | Neon **direct** (non-pooler) connection string for `alembic upgrade head` & dumps |
| `SESSION_SECRET` | Yes (for browser login) | High-entropy secret (`>= 16` chars) for HMAC-signing session cookies |
| `OPERATOR_USERNAME` / `OPERATOR_PASSWORD` | Yes (for operator login) | Browser sign-in credentials for `operator` role (or `OPERATOR_PASSWORD_HASH`) |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | Yes (for admin login) | Browser sign-in credentials for `admin` role (`DEMO_RESET_TOKEN` optional for CLI) |
| `CORS_ORIGINS` | Yes | Exact HTTPS origin of the Frontend Vercel URL (e.g. `https://reliefgrid-web.vercel.app`) |
| `GEMINI_API_KEY` | Optional (Recommended) | Google AI Studio key (backend-only) |
| `GEMINI_MODEL` | Optional | Default `gemini-flash-lite-latest`; secondary `503` switch `GEMINI_FALLBACK_MODEL=gemini-3.5-flash-lite` |
| `GOOGLE_TRANSLATE_API_KEY` | Optional | Google Cloud Translation v2 REST key |
| `PUBLIC_READ_ONLY` | Optional (`false`) | Explicitly lock deployment to read-only observer mode |

### Frontend Project (`frontend/`)

| Variable | Value in Production | Description |
|---|---|---|
| `VITE_API_BASE_URL` | `https://<backend-project>.vercel.app` | Public HTTPS URL of the deployed FastAPI Vercel project |
| `VITE_WS_BASE_URL` | Optional (`wss://...`) | Optional explicit WebSocket URL; client auto-detects serverless mode and switches cleanly |

---

## 4. Serverless Real-Time Architecture & Limitations (Honest Sync Behaviour)

Vercel Functions run on stateless Fluid Compute containers:
- Individual connections are subject to the **300s Hobby maxDuration**, and **process memory is not shared across concurrent instances**, so in-memory `ws_manager` broadcasts cannot reach browsers connected to a different function instance.
- **How ReliefGrid solves this honestly**:
  - When `/api/health` reports `serverless_mode: true` (`realtime_transport: "event_cursor_polling_fallback"`), or after WebSocket disconnects across instances, the frontend (`OperationalContext.tsx`) switches explicitly to **DB Cursor Event Sync** (`GET /api/events?since_id=<cursor>` every 4 seconds) and displays **`Event Sync`** (never falsely displaying `"Live WS"` during polling).
  - Under local stateful Uvicorn/FastAPI (`serverless_mode: false`), WebSockets run live (`Live WS`) with `since_id` cursor catch-up recovery upon reconnection.
