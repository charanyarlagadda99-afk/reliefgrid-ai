# ReliefGrid AI — System Architecture & API Guide

## 1. Modular Monolith Design

ReliefGrid uses a single-process modular monolith so all agents, deterministic solvers, and API routes share one transactional operational database (`SQLAlchemy 2.x`).

```
backend/app/
├── main.py                  # FastAPI lifecycle, shared DB rate limiter (503 fail-closed), CSWSH WS guard
├── config.py                # Pydantic Settings (POSTGRES_URL/DIRECT_URL, fail-closed auth, Google & limits)
├── db.py                    # SQLAlchemy 2.x engine (SQLite WAL/busy_timeout + psycopg3 -pooler NullPool)
├── observability.py         # Cloud Logging JSON-formatted stdout telemetry & API-key/token redaction
├── models.py                # Normalized ORM schema (18 tables: CheckConstraints, AuthSession, RateLimitBucket)
├── schemas.py               # Strict Pydantic v2 validation + mission state transition matrix
├── seed.py                  # Idempotent non-destructive scenario loader ("Operation JalSetu")
├── ws.py                    # Local-dev WebSocket broadcaster
├── services/
│   └── google_services.py   # Cloud Translation v2 REST adapter + Gemini Embeddings semantic matching
├── api/
│   ├── dependencies.py      # Shared DbSession, Coordinator singleton, cookie/CSRF/Bearer RBAC guards
│   ├── routes.py            # Slim router aggregator (/api/...)
│   ├── routes_auth.py       # Interactive HttpOnly session auth (/auth/session, /auth/login, /auth/logout)
│   ├── routes_ops.py        # Health, demo reset, dashboard, incidents, NL intake, coordinate
│   ├── routes_resources.py  # Relief centres, items, suppliers, atomic inventory, network routes, allocations
│   ├── routes_missions.py   # Vehicles, missions, simulated dispatch, advance, confirm, disruptions
│   └── routes_intel.py      # Agent executions, copilot, cursor-synced events (?since_id=), audits, analytics
├── engine/
│   ├── priority.py          # Transparent bounded priority scoring
│   ├── routing.py           # Preloaded multi-mode NetworkX hazard-aware route solver
│   ├── allocation.py        # Priority-equity Min-Cost Max-Flow + atomic SQL reservations
│   ├── fleet.py             # Compatibility-aware trip packing & bipartite matching
│   ├── weather.py           # Open-Meteo adapter with timeout, failure cache, caution propagation
│   ├── plan_snapshots.py    # Versioned PlanSnapshot persistence & lifecycle-aware diff comparisons
│   ├── mission_lifecycle.py # Dispatch orchestration, transit interpolation & delivery reconciliation
│   └── replanning.py        # Mid-transit & surgical disruption replanner (dispatches table handlers)
└── agents/
    ├── gemini_client.py     # google-genai SDK + TTL cache + fail-fast classification + synthesis
    ├── copilot_tools.py     # Allowlisted Pydantic-validated tool handlers & deterministic briefing fallback
    ├── trace.py             # Typed AgentExecutionSpec execution trace persistence helper
    └── orchestrator.py      # 6 specialist agents + Central Coordinator + execution trace DB logging

frontend/src/
├── api/{types.ts,client.ts} # Strongly typed API DTOs & credential-aware HTTP/WS client helpers
├── context/                 # OperationalContext (active incident selector, auth session, cursor polling/WS)
├── components/              # Layout, AuthLoginModal, OperationsMapCanvas, StructuredIncidentForm, NlIntakePanel, DisruptionDiffPanel, ui/primitives
└── pages/                   # 9 route-lazy workspaces (CommandCentre .. AnalyticsReports)
```

## 2. Guardrails: Correctness Over Artificial Autonomy

- **LLM Boundary**: Google Gemini (`google-genai`) is used only for natural-language incident extraction, decision summarization, and allowlisted tool-calling copilot queries.
- **Deterministic Enforcement**: All inventory reservations (`reserve_inventory_atomic`), vehicle capacity/category checks (`validate_vehicle_for_trip`), road closure exclusions (`_edge_allowed_for_mode`), and mission transitions (`is_valid_mission_transition`) are enforced deterministically in Python and SQL constraints.
- **Idempotency**: Operational events and generated allocations support `idempotency_key` deduplication so repeated disruption replays do not corrupt inventory or duplicate missions.

## 3. Data Provenance Model

Every operational record carries explicit `data_source` (`live_external`, `user_observation`, `seeded_demo`, `simulated_event`, `calculated_estimate`, `unverified`) and `verification_status` (`verified`, `estimated`, `unverified`, `simulated`). Weather observations from Open-Meteo are never automatically converted into confirmed road closures.

## 4. Key API Endpoints

| Method & Path | Purpose |
|---|---|
| `GET /api/health` | Service health, DB status, Gemini configuration & fallback status |
| `POST /api/demo/reset` | Reset and seed synthetic scenario + initial coordination plan |
| `GET /api/dashboard` | Live KPIs, incident metadata, recent executions & events |
| `POST /api/incidents/parse-report` | Structured extraction via Gemini (or labeled deterministic fallback) |
| `POST /api/incidents/{id}/coordinate` | Run full 6-agent closed-loop coordination cycle |
| `GET /api/incidents/{id}/plan-comparison` | Compare baseline vs revised `MissionPlanSnapshot` versions |
| `GET /api/suppliers`, `PATCH /api/inventory/{s}/{i}` | Supplier stock (`available = total - reserved`) |
| `GET /api/network`, `POST /api/network/routes` | Road graph & hazard-aware alternative route explorer |
| `POST /api/missions/dispatch-all`, `POST /api/simulation/advance` | Simulated dispatch and transit progress |
| `POST /api/missions/{id}/confirm-delivery` | Atomic delivery reconciliation and vehicle release |
| `POST /api/disruptions/{bridge-closure,vehicle-failure,demand-increase,stock-reduction,hazard-change}` | Disruption injection & surgical adaptive replanning |
| `GET /api/agents/executions`, `POST /api/agents/copilot` | Prompt & Decision Trace and tool-calling copilot |
| `GET /api/analytics`, `GET /api/weather`, `POST /api/weather/refresh` | Live operational charts & Open-Meteo observations |
| `WS /ws/operations` | Real-time invalidation events to connected UIs |
