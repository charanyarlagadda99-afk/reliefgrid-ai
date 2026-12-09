# ReliefGrid — Judge Demonstration Runbook (**Varuna District Flood Response**)

> **Operational Boundary**: All vehicle positions, simulated dispatches, and flood disruption injections run inside ReliefGrid's explicit sandbox simulation against an isolated demonstration database. External Open-Meteo weather advisories and optional Google Gemini API responses are strictly labelled by provenance and never auto-close physical roads or bypass deterministic constraints.

---

## 1. Clean Environment & Isolated Startup

Use a dedicated isolated SQLite database path (`DATABASE_URL`) so demonstration runs remain cleanly repeatable without polluting other datasets.

### PowerShell (Windows)

**Terminal 1 — Backend API (`http://127.0.0.1:8000`)**
```powershell
cd "d:\prompt wars\backend"
$env:DATABASE_URL = "sqlite:///./demo_varuna.db"
# Optional: set live Gemini API access in-memory (fallback runs automatically if unset)
# $env:GEMINI_API_KEY = "<your-key>"
# $env:GEMINI_MODEL = "gemini-4-hydrogen"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

**Terminal 2 — Frontend Console (`http://127.0.0.1:5173`)**
```powershell
cd "d:\prompt wars\frontend"
npm run dev
```

Open `http://127.0.0.1:5173` in a modern desktop or mobile browser.

### Starting State Verification
On initial load, ReliefGrid seeds **Operation JalSetu (`INC-2026-JALSETU`)**:
- **4 relief centres** (`RC-MAJ`, `RC-DHE`, `RC-BAR`, `RC-MOR`)
- **3 supply depots** (`SUP-GUW`, `SUP-TEZ`, `SUP-JOR`) with deliberate water scarcity (`130` jerrycans stocked vs `170` required)
- **5 heterogeneous vehicles** (`VEH-101`, `VEH-102`, cold-chain/medical `VEH-201`, 4x4 `VEH-301`, rescue boat `VEH-401`)
- **16 bidirectional road & waterway corridors** (`EDG-SUBA-DHE` marked `unknown_unverified`)
- **Plan v1**: `457` units allocated, `40` water units honestly unmet, `5` assigned missions (including `VEH-201`), `6` queued `planned` missions awaiting freed fleet.

To reset cleanly at any point, click **Reset Demo** in the sidebar footer (development mode) or run **1. Reset & Load Flood Scenario** inside `/simulation`.

---

## 2. 16-Step Repeatable Demonstration Sequence (**Varuna District Flood Response**)

| Step | Action in UI | Expected Operational & Visual Result |
| --- | --- | --- |
| **1** | Inspect **Command Centre** (`/`) | Header shows active incident selector, `Live WS`, `Simulation Mode`, and `Fallback Mode` (or `Gemini: gemini-4-hydrogen` if keyed). KPI strip displays `92%` coverage (`0 deliv`), `40 units` unmet, `131 / 588` available stock, `11` missions (`v1`). Map renders OpenStreetMap tiles + active mineral-slate corridors. |
| **2** | Go to **Incidents & Needs** (`/incidents`), enter field text:<br>`"Varuna District flash flooding impacting Majuli Riverbank Relief Camp; urgent request for 30 jerrycans drinking water and 12 medical kits; road access eroded."` | Ready in **Natural-Language Field Report Intake** without guessing missing coordinates. |
| **3** | Click **Extract Structured Needs** | Displays extracted needs, confidence notes, `location: resolved` (or `unresolved` for unknown areas, refusing auto-create unless confirmed), missing/ambiguous items, and honest provenance (`Gemini` or `deterministic-fallback`). |
| **4** | Click **New Structured Incident**, enter title **Varuna District Flood Response**, area `Varuna Upper Basin`, select `RC-MAJ` + `ITEM-WAT`, and click **Persist Structured Incident**; switch header **Active Incident** dropdown between incidents and back to `INC-2026-JALSETU` | Persistent `200 OK` creation; both incidents selectable globally across all 9 pages without resetting to Incident `#1`. |
| **5** | Open **Supply Network** (`/suppliers`) and inspect depots | `Available Stock = Total Stock - Reserved Stock` everywhere (`SUP-GUW` `ITEM-WAT`: `70 total`, `70 reserved`, `0 available`); zero negative inventory. |
| **6** | Open **Allocation & Equity** (`/allocations`) | Allocation ledger shows `457` allocated units across multi-supplier splits; **Unmet Demand & Shortages** explains `RC-DHE` (`19` unmet) and `RC-MOR` (`21` unmet) with reason `zero_available_inventory` rather than falsely claiming closed roads. |
| **7** | Open **Fleet & Missions** (`/fleet`) | Verifies `VEH-201` (`900 kg`, cold-chain/medical/water/sanitation only) received compatible cargo, while incompatible `ITEM-PWR`/`ITEM-FOOD` were split onto trucks or queued cleanly (`planned`). |
| **8** | Open **Live Map** (`/map`), toggle map layer checkboxes, click a marker/corridor, and run **Route & Alternative Explorer** (`SUP-GUW` → `RC-DHE`, Wheeled Road Fleet) | Markers/routes hide/show on toggle; clicking a marker opens the **Selected Map Entity** panel; Explorer lists primary route + alternatives with distance, ETA, and hazard risk summary. |
| **9** | In **Command Centre** or **Fleet & Missions**, click **Dispatch All Assigned (Sim)** | All `5` assigned missions transition cleanly to `dispatched`; **Agent Trace** / WebSocket status updates live. |
| **10** | Open **Simulation Lab** (`/simulation`), select `EDG-KALI-BRIDGE`, click **Inject Closure & Replan** | Bridge marks closed confirmed; `3` affected missions reroute onto open corridors (`v1 → v2`) while unaffected and unrelated missions remain untouched. |
| **11** | Inspect **Live Map** (`/map`) or mission cards after closure | `EDG-KALI-BRIDGE` renders dashed terracotta; rerouted missions highlight in amber with updated alternate corridor (`EDG-EAST-SUBA` / bypass) and ETA. |
| **12** | Open **Agent Trace** (`/agents`) | Displays causal pipeline (`Incident & Needs → Hazard Intel → Supply Discovery → Allocation Opt → Route Intel → Fleet Mission → Central Command`) plus real tool calls, validation status, durations, and `handoff_chain` JSON. |
| **13** | Return to **Simulation Lab** (`/simulation`), select `VEH-101`, click **Inject Vehicle Breakdown & Replan** (or test **Reduce Stock & Replan** on `SUP-GUW` `ITEM-WAT = 10`) | Marks `VEH-101` `fault` and updates affected mission cleanly; stock reduction trims only affected staged lines without cancelling unrelated bundled commodities and flags committed in-transit discrepancies explicitly. |
| **14** | Compare plans inside **Simulation Lab** (**Disruption & Surgical Replan Diff**) or **Allocation & Equity** (**Plan Comparison**) | Explicitly distinguishes pre-disruption `lifecycle_transitions` from true `modified_missions`, showing old vs new route, vehicle, distance, ETA, and plan summary. |
| **15** | Open **Fleet & Missions** (`/fleet`), click **Confirm Delivery** on a dispatched/rerouted mission, reduce one line's `Delivered Now` quantity (partial delivery), and click **Confirm Delivery & Reconcile Stock** | Mission moves to `delivered`, `VEH-201`/`VEH-102`/etc. returns to `available`, delivered stock deducts from `total_stock`, and unused short-delivered reservation returns to `available_stock`. |
| **16** | Inspect **Incidents & Needs**, **Agent Trace** (**Audit Records** tab), and **Analytics** (`/analytics`) | Partial deliveries update requirement status (`partially_delivered`), `AuditRecord` logs exact pre-mutation mission status + delivered lines, and Recharts bars reflect live database numbers. |

---

## 3. Known Limitations & Fallback Behaviour

- **Gemini Unavailable / Unconfigured / Rate-Limited:** Without `GEMINI_API_KEY` (or upon `401`/`403`/`429`/timeout), ReliefGrid immediately returns labelled deterministic outputs (`fallback_used: true`, `model_used: "deterministic-fallback"`) with no redundant retry loops.
- **Offline Weather (Open-Meteo Unreachable):** Unavailable weather lookups cache for `60s` (`data_status: "unavailable"`) and never mark physical roads closed. Route planning continues deterministically using local SQLite graph weights.
- **Production Demo Reset Safety:** When `APP_ENV=production`, `POST /api/demo/reset` returns `HTTP 403` unless `X-Demo-Reset-Token` matches `DEMO_RESET_TOKEN`.
