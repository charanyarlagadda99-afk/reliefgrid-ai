# Operational Decision Engine — Methods, Formulas & Assumptions

## 1. Needs Prioritisation Formula (`priority-v1.0`)

Each `SupplyRequirement` receives a score in `[0, 100]`:

$$\text{Priority} = 100 \times \sum_k w_k f_k$$

| Factor | Weight | Formula | Purpose |
|---|---:|---|---|
| Incident severity | `0.22` | $\text{severity} / 5$ | Reflects disaster intensity |
| Item criticality | `0.22` | $\text{criticality} / 5$ | Elevates water & trauma medical supplies |
| Unserved demand gap | `0.16` | $\text{unallocated} / \text{required}$ | Targets unfilled need |
| Equity coverage deficit | `0.12` | $1 - \text{centre\_coverage\_ratio}$ | Boosts poorly served relief centres |
| Vulnerability index | `0.12` | $v \in [0, 1]$ | Accounts for infants, elderly, sanitation exposure |
| Log-bounded population | `0.06` | $\min(1, \log_{10}(\max(P, 10)) / 4.5)$ | Prevents large cities from starving small remote camps |
| Waiting time | `0.05` | $\min(1, \text{hours\_waiting} / 24)$ | Prevents prolonged starvation |
| Accessibility urgency | `0.05` | `open=0.2, restricted=0.6, critical_access=0.9, cut_off=1.0` | Elevates harder-to-reach camps |

Every requirement persists `priority_breakdown` JSON documenting each numeric contribution.

## 2. Supply Discovery & Allocation (`run_priority_equity_allocation`)

For each commodity independently, ReliefGrid solves a **Priority-Aware Min-Cost Max-Flow** problem on a directed acyclic network (`SOURCE → SUPPLIER → REQUIREMENT → TIER → SINK`) via `networkx.max_flow_min_cost`:

- **Reachability Filtering**: An edge `SUPPLIER → REQUIREMENT` is added only if an open path exists in the road graph (or a waterway path when the supplier operates a rescue boat supporting that commodity).
- **Two-Tier Equity Split**: Each requirement is split into a `40%` baseline equity tier (receiving a `+25.0` priority bonus) and a `60%` residual tier. All edge costs are strictly positive (`200_000 - priority_score * 1000`), ensuring:
  1. Total deliverable relief flow is maximized (no reachable stock left idle while demand exists).
  2. Every reachable camp receives baseline coverage before any single camp absorbs scarce stock.
  3. Transport time and route risk break ties toward closer, safer suppliers.
- **Atomic Inventory Lock**: Allocations execute conditional SQL `UPDATE inventory SET reserved_stock = reserved_stock + q, available_stock = total_stock - (reserved_stock + q) WHERE (total_stock - reserved_stock) >= q` inside the transaction.

**Assumptions & Limitations**: Commodities are allocated independently per SKU (no multi-commodity warehouse bundle coupling inside the flow graph), and vehicle packing splits loads afterward by weight capacity.

## 3. Hazard-Aware Route Optimisation (`calculate_candidate_routes`)

- **Hard Closure Exclusion**: `is_closed == True` edges are omitted from the NetworkX graph before pathfinding.
- **Edge Weight**: `base_travel_time_min * weather_caution_factor * hazard_multiplier * unknown_factor`, where `hazard_multiplier` ranges from `1.0` (`none`) to `3.5` (`critical`), and `unknown_unverified` segments carry a `1.25` caution multiplier and explicit warning (`not guaranteed safe`).
- **Clear Provenance**: Only segments with `condition_status == "clear_no_known_hazard"` and zero hazard warnings report `"No known hazard in the available data"`.

## 4. Fleet Assignment & Surgical Replanning

- **Load Splitting & Capacity Guard**: Shipment groups exceeding the largest compatible available vehicle are split cleanly into compliant trip manifests (`<= capacity_kg`).
- **Bipartite Matching**: `networkx.max_weight_matching` assigns available compatible vehicles minimizing deadhead travel time, transit duration, capacity waste, and cold-chain mismatch.
- **Surgical Replanning**: Disruptions inspect only directly impacted routes, vehicles, inventory rows, or requirements; unaffected in-transit and completed (`delivered`) missions are preserved intact across `MissionPlanSnapshot` versions.
