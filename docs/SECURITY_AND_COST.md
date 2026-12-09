# ReliefGrid AI — Security Architecture, Threat Model & Free-Tier Cost Controls

## 1. Threat Model & Implemented Defences

| Threat Vector | Control Implemented | Source Location |
|---|---|---|
| **Cross-Origin Requests, CSRF & Cross-Site WebSocket Hijacking (CSWSH)** | Strict `CORS_ORIGINS` allowlist + WebSocket `Origin` validation (`1008`) + per-session `X-CSRF-Token` verification + `Origin` check on cookie-authenticated mutations | `backend/app/main.py`, `backend/app/api/dependencies.py` |
| **Unauthorised Mutations / Missing Production Auth** | `APP_ENV=production` always enforces RBAC; fails closed into **read-only mode** (`503`) if `SESSION_SECRET`/credentials or API tokens are absent; `/api/demo/reset` requires `admin` role (`403` for operators) | `backend/app/config.py`, `backend/app/api/dependencies.py`, `backend/app/api/routes_auth.py` |
| **Credential Leakage in Logs, Traces, Errors, or Bundles** | Backend-only `GEMINI_API_KEY` / `GOOGLE_TRANSLATE_API_KEY` / `SESSION_SECRET` (zero secrets in `VITE_*` or localStorage); `redact_secrets()` strips `AIza...`, `AQ....`, Bearer tokens, and `key=` query args (logs format structured stdout JSON; not direct GCP Log Ingestion unless exported) | `backend/app/observability.py` |
| **Inventory Double-Reservation / Over-Allocation Races** | Single-statement conditional SQL updates `WHERE (total_stock - reserved_stock) >= qty` executed inside ACID transactions (`rowcount == 1` verified on both SQLite WAL and PostgreSQL MVCC) | `backend/app/engine/allocation.py` |
| **Prompt Injection & Unsafe LLM Writes** | All Gemini structured outputs validated via strict Pydantic v2 schemas; copilot restricted to explicit read-only allowlist tools; LLM outputs never bypass deterministic stock/capacity/road-closure constraints | `backend/app/agents/gemini_client.py`, `backend/app/agents/orchestrator.py` |
| **Payload Exhaustion & Cross-Instance AI Quota Abuse** | Request body cap (`MAX_REQUEST_BODY_BYTES=1MB` -> `413`); atomic database-backed shared rate limiter (`rate_limit_buckets`, `AI_RATE_LIMIT_PER_MINUTE=30` -> `429` + `Retry-After`) effective across independent Vercel Function instances; fails closed (`503`) if shared limiter storage is unavailable | `backend/app/main.py`, `backend/app/models.py` |
| **Browser Hardening & Cache Control** | Response headers `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, and `Cache-Control: no-store` on `/api/*` | `backend/app/main.py`, `frontend/vercel.json` |

---

## 2. Free-Tier Quotas, Restrictions & Over-Limit Behaviour

ReliefGrid strictly targets **zero paid infrastructure upgrades**:

| Platform / Tier | Free Allowance | Key Hard Limits | What Happens When Reached | Cost Guardrail |
|---|---|---|---|---|
| **Vercel Hobby** (Frontend CDN + Backend Python Fluid Compute) | Generous personal/hackathon bandwidth & function invocations | **300s** max function duration; **2 GB / 1 vCPU** fixed; **500 MB** standard Python bundle; **4.5 MB** request/response payload cap; single execution region | Requests exceeding limits fail/pause (HTTP `413` / `504` / Hobby usage pause); **no automatic paid Pro upgrade** without explicit team upgrade | `excludeFiles` trims tests/caches; `1 MB` payload middleware stops bloat early |
| **Neon Free Plan** (via Vercel Marketplace PostgreSQL) | **1 GB** storage per project; **100 CU-hours/month** (autoscales up to 2 CU); **5 GB** egress/month; **10 branches** | Auto-suspends compute after **5 min inactivity** (~0.5–2s cold wake); 6-hour PITR history window | Write queries block at 1 GB; compute suspends until reset at 100 CU-hours; **no automatic overage charges** | `NullPool` on `VERCEL=1` prevents idle connection leaks; pruning old preview branches avoids the 10-branch cap |
| **Google Gemini Developer API** (Free Tier / Rate-Limited Key) | Model- & project-specific RPM/TPM/RPD quotas | Rate limited (`429`) when quotas exceeded; network timeouts possible under load | Returns HTTP `429` without billing surprise unless billed tier enabled explicitly | TTL SHA-256 prompt/vector cache (`300s`) + deterministic fallbacks prevent retry storms |
| **Open-Meteo + OpenStreetMap Tiles** | Free non-commercial API/tile access | Public rate/fair-use limits | Weather responses cached (`600s` TTL / `60s` negative error cache) cleanly | Deterministic local caution baseline keeps routing functional offline |
