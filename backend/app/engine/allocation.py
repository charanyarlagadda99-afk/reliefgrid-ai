from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import networkx as nx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.engine.priority import recompute_incident_priorities
from app.engine.routing import (
    PreloadedGraph,
    RouteOption,
    TransportMode,
    build_all_mode_graphs,
    calculate_shortest_route,
)
from app.models import (
    AuditRecord,
    Inventory,
    ReliefCentre,
    ResourceAllocation,
    Supplier,
    SupplyItem,
    SupplyRequirement,
    Vehicle,
)

_MAX_PRIORITY_OFFSET = 200_000
_EQUITY_BASELINE_SHARE = 0.40


class InsufficientInventoryError(RuntimeError):
    """Raised when an atomic reservation fails due to insufficient available stock."""


@dataclass
class AllocationSummary:
    """Structured output returned after a Min-Cost Max-Flow allocation pass."""

    incident_id: int
    plan_version: int
    allocations_created: list[dict[str, Any]] = field(default_factory=list)
    unmet_requirements: list[dict[str, Any]] = field(default_factory=list)
    total_requested_remaining: int = 0
    total_newly_allocated: int = 0
    total_unmet: int = 0
    notes: list[str] = field(default_factory=list)


def reserve_inventory_atomic(
    db: Session,
    *,
    supplier_id: int,
    item_id: int,
    quantity: int,
) -> Inventory:
    """Atomically reserve inventory using a conditional SQL UPDATE inside the active transaction."""
    if quantity <= 0:
        raise ValueError("Reservation quantity must be positive")

    now = datetime.now(timezone.utc)
    stmt = (
        update(Inventory)
        .where(
            Inventory.supplier_id == supplier_id,
            Inventory.item_id == item_id,
            (Inventory.total_stock - Inventory.reserved_stock) >= quantity,
        )
        .values(
            reserved_stock=Inventory.reserved_stock + quantity,
            available_stock=Inventory.total_stock - (Inventory.reserved_stock + quantity),
            last_updated_at=now,
        )
    )
    result = db.execute(stmt)
    if result.rowcount != 1:
        raise InsufficientInventoryError(
            f"Insufficient available inventory at supplier {supplier_id} for item {item_id} (requested {quantity})."
        )

    inv = db.scalar(select(Inventory).where(Inventory.supplier_id == supplier_id, Inventory.item_id == item_id))
    assert inv is not None
    db.expire(inv)
    return inv


def release_inventory_atomic(
    db: Session,
    *,
    supplier_id: int,
    item_id: int,
    quantity: int,
) -> None:
    """Release reserved stock back to available stock safely inside a transaction."""
    if quantity <= 0:
        return
    now = datetime.now(timezone.utc)
    stmt = (
        update(Inventory)
        .where(
            Inventory.supplier_id == supplier_id,
            Inventory.item_id == item_id,
            Inventory.reserved_stock >= quantity,
        )
        .values(
            reserved_stock=Inventory.reserved_stock - quantity,
            available_stock=Inventory.total_stock - (Inventory.reserved_stock - quantity),
            last_updated_at=now,
        )
    )
    res = db.execute(stmt)
    if res.rowcount != 1:
        raise ValueError(f"Cannot release {quantity} reserved units from supplier {supplier_id}, item {item_id}")


def consume_reserved_inventory_atomic(
    db: Session,
    *,
    supplier_id: int,
    item_id: int,
    delivered_qty: int,
    released_qty: int = 0,
) -> None:
    """Reconcile inventory on delivery confirmation by consuming delivered and releasing unused stock."""
    if delivered_qty < 0 or released_qty < 0:
        raise ValueError("Quantities must be non-negative")
    total_unreserve = delivered_qty + released_qty
    if total_unreserve == 0:
        return

    now = datetime.now(timezone.utc)
    stmt = (
        update(Inventory)
        .where(
            Inventory.supplier_id == supplier_id,
            Inventory.item_id == item_id,
            Inventory.total_stock >= delivered_qty,
            Inventory.reserved_stock >= total_unreserve,
        )
        .values(
            total_stock=Inventory.total_stock - delivered_qty,
            reserved_stock=Inventory.reserved_stock - total_unreserve,
            available_stock=(Inventory.total_stock - delivered_qty) - (Inventory.reserved_stock - total_unreserve),
            last_updated_at=now,
        )
    )
    res = db.execute(stmt)
    if res.rowcount != 1:
        raise InsufficientInventoryError(
            f"Inventory reconciliation failed for supplier {supplier_id}, item {item_id}"
        )


def _best_feasible_mode_route(
    db: Session,
    supplier: Supplier,
    centre: ReliefCentre,
    item: SupplyItem,
    waterway_suppliers: set[int],
    *,
    mode_graphs: dict[TransportMode, PreloadedGraph] | None = None,
    route_memo: dict[tuple[int, int, TransportMode], RouteOption] | None = None,
) -> RouteOption | None:
    if not supplier.road_node_id or not centre.road_node_id:
        return None
    memo = route_memo if route_memo is not None else {}

    road_key: tuple[int, int, TransportMode] = (supplier.road_node_id, centre.road_node_id, "road")
    road_route = memo.get(road_key)
    if road_route is None:
        road_graph = mode_graphs.get("road") if mode_graphs else None
        road_route = calculate_shortest_route(
            db, supplier.road_node_id, centre.road_node_id, mode="road", preloaded_graph=road_graph
        )
        memo[road_key] = road_route
    if road_route.reachable:
        return road_route

    if supplier.id in waterway_suppliers and item.category in {"water", "medical", "food", "sanitation"}:
        water_key: tuple[int, int, TransportMode] = (supplier.road_node_id, centre.road_node_id, "waterway")
        boat_route = memo.get(water_key)
        if boat_route is None:
            water_graph = mode_graphs.get("waterway") if mode_graphs else None
            boat_route = calculate_shortest_route(
                db, supplier.road_node_id, centre.road_node_id, mode="waterway", preloaded_graph=water_graph
            )
            memo[water_key] = boat_route
        if boat_route.reachable:
            return boat_route
    return None


def _diagnose_unmet_reason(
    *,
    item_id: int,
    req_id: int,
    allocated_for_req: int,
    inventories: dict[tuple[int, int], Inventory],
    active_suppliers: dict[int, Supplier],
    supplier_nodes_with_stock: dict[int, str],
    route_cache: dict[tuple[int, int], Any],
) -> tuple[str, str]:
    carrying_suppliers = [
        sup_id for (sup_id, inv_item_id) in inventories if inv_item_id == item_id and sup_id in active_suppliers
    ]
    if not carrying_suppliers:
        return (
            "no_supplier_stocks_item",
            "No active supplier carries this commodity in registered inventory.",
        )

    total_avail_for_item = sum(inventories[(sup_id, item_id)].available_stock for sup_id in carrying_suppliers)
    if total_avail_for_item <= 0:
        return (
            "zero_available_inventory",
            "Suppliers carry this commodity, but zero unreserved inventory is currently available.",
        )

    if not any((sup_id, req_id) in route_cache for sup_id in supplier_nodes_with_stock):
        return (
            "destination_unreachable_or_route_closed",
            "Available inventory exists at suppliers, but no feasible open route reaches this destination under current closures.",
        )

    if allocated_for_req > 0:
        return (
            "partial_fulfilment_insufficient_stock",
            "Partially fulfilled; total available inventory across reachable suppliers is insufficient for full requirement.",
        )

    return (
        "insufficient_inventory_competing_priority",
        "Reachable inventory exists, but was exhausted by higher-priority competing relief requirements.",
    )


def _build_item_flow_graph(
    db: Session,
    *,
    item: SupplyItem,
    item_reqs: list[SupplyRequirement],
    suppliers_by_id: dict[int, Supplier],
    centres_by_id: dict[int, ReliefCentre],
    inventories: dict[tuple[int, int], Inventory],
    waterway_suppliers: set[int],
    mode_graphs: dict[TransportMode, PreloadedGraph],
    route_memo: dict[tuple[int, int, TransportMode], RouteOption],
    summary: AllocationSummary,
) -> tuple[nx.DiGraph, dict[int, str], dict[int, str], dict[tuple[int, int], RouteOption]]:
    """Construct SOURCE -> SUPPLIER -> REQUIREMENT -> (EQUITY + RESIDUAL) -> SINK DAG for one item."""
    flow_graph = nx.DiGraph()
    source, sink = "SOURCE", "SINK"
    flow_graph.add_node(source)
    flow_graph.add_node(sink)

    supplier_nodes: dict[int, str] = {}
    for sup_id, sup in suppliers_by_id.items():
        inv = inventories.get((sup_id, item.id))
        cap = min(inv.available_stock if inv else 0, sup.fulfilment_capacity_per_dispatch)
        if cap > 0:
            s_node = f"SUP_{sup_id}"
            supplier_nodes[sup_id] = s_node
            flow_graph.add_edge(source, s_node, capacity=cap, weight=0)

    req_nodes: dict[int, str] = {}
    route_cache: dict[tuple[int, int], RouteOption] = {}
    for req in item_reqs:
        unalloc = max(0, req.required_quantity - req.delivered_quantity - req.allocated_quantity)
        summary.total_requested_remaining += unalloc
        r_node = f"REQ_{req.id}"
        req_nodes[req.id] = r_node
        centre = centres_by_id[req.relief_centre_id]

        feasible_for_req = False
        for sup_id, s_node in supplier_nodes.items():
            route = _best_feasible_mode_route(
                db,
                suppliers_by_id[sup_id],
                centre,
                item,
                waterway_suppliers,
                mode_graphs=mode_graphs,
                route_memo=route_memo,
            )
            if route and route.reachable:
                feasible_for_req = True
                route_cache[(sup_id, req.id)] = route
                transport_cost = int(round(route.estimated_travel_time_min * 4 + route.risk_score * 5))
                flow_graph.add_edge(s_node, r_node, capacity=unalloc, weight=max(1, transport_cost))

        if feasible_for_req:
            eq_share = max(1, int(round(unalloc * _EQUITY_BASELINE_SHARE)))
            rem_share = max(0, unalloc - eq_share)
            eq_node, res_node = f"REQ_EQ_{req.id}", f"REQ_RES_{req.id}"
            eq_cost = max(1, _MAX_PRIORITY_OFFSET - int(round((req.priority_score + 25.0) * 1000)))
            res_cost = max(1, _MAX_PRIORITY_OFFSET - int(round(req.priority_score * 1000)))
            flow_graph.add_edge(r_node, eq_node, capacity=eq_share, weight=0)
            flow_graph.add_edge(eq_node, sink, capacity=eq_share, weight=eq_cost)
            if rem_share > 0:
                flow_graph.add_edge(r_node, res_node, capacity=rem_share, weight=0)
                flow_graph.add_edge(res_node, sink, capacity=rem_share, weight=res_cost)

    return flow_graph, supplier_nodes, req_nodes, route_cache


def _commit_item_allocations(
    db: Session,
    *,
    item: SupplyItem,
    item_reqs: list[SupplyRequirement],
    flow_dict: dict[str, dict[str, int]],
    supplier_nodes: dict[int, str],
    req_nodes: dict[int, str],
    route_cache: dict[tuple[int, int], RouteOption],
    suppliers_by_id: dict[int, Supplier],
    centres_by_id: dict[int, ReliefCentre],
    inventories: dict[tuple[int, int], Inventory],
    plan_version: int,
    idempotency_prefix: str | None,
    summary: AllocationSummary,
) -> None:
    """Reserve allocated stock atomically, persist allocation records, and diagnose shortfalls."""
    for req in item_reqs:
        r_node = req_nodes[req.id]
        allocated_for_req = 0
        centre = centres_by_id[req.relief_centre_id]

        for sup_id, s_node in supplier_nodes.items():
            qty = int(flow_dict.get(s_node, {}).get(r_node, 0))
            if qty <= 0:
                continue

            reserve_inventory_atomic(db, supplier_id=sup_id, item_id=item.id, quantity=qty)
            route = route_cache[(sup_id, req.id)]
            idem_key = f"{idempotency_prefix}:{req.id}:{sup_id}:{item.id}" if idempotency_prefix else None
            alloc = ResourceAllocation(
                allocation_code=f"ALC-{plan_version}-{uuid.uuid4().hex[:8].upper()}",
                requirement_id=req.id,
                supplier_id=sup_id,
                item_id=item.id,
                allocated_quantity=qty,
                delivered_quantity=0,
                reservation_status="reserved",
                allocation_score=req.priority_score,
                priority_factors={
                    "priority_breakdown": req.priority_breakdown,
                    "estimated_travel_time_min": route.estimated_travel_time_min,
                    "route_risk_score": route.risk_score,
                    "equity_policy": "two_tier_40pct_baseline_protected",
                },
                plan_version=plan_version,
                idempotency_key=idem_key,
            )
            db.add(alloc)
            db.flush()

            allocated_for_req += qty
            summary.total_newly_allocated += qty
            summary.allocations_created.append(
                {
                    "allocation_id": alloc.id,
                    "allocation_code": alloc.allocation_code,
                    "requirement_id": req.id,
                    "relief_centre_code": centre.code,
                    "supplier_code": suppliers_by_id[sup_id].code,
                    "item_code": item.code,
                    "quantity": qty,
                    "priority_score": req.priority_score,
                }
            )

        req.allocated_quantity += allocated_for_req
        remaining_unalloc = max(0, req.required_quantity - req.delivered_quantity - req.allocated_quantity)
        if remaining_unalloc == 0:
            req.status = "allocated"
        elif req.delivered_quantity > 0:
            req.status = "partially_delivered"
        elif req.allocated_quantity > 0:
            req.status = "partially_allocated"
        else:
            req.status = "unmet"

        if remaining_unalloc > 0:
            summary.total_unmet += remaining_unalloc
            reason_code, reason_text = _diagnose_unmet_reason(
                item_id=item.id,
                req_id=req.id,
                allocated_for_req=allocated_for_req,
                inventories=inventories,
                active_suppliers=suppliers_by_id,
                supplier_nodes_with_stock=supplier_nodes,
                route_cache=route_cache,
            )
            summary.unmet_requirements.append(
                {
                    "requirement_id": req.id,
                    "relief_centre_code": centre.code,
                    "relief_centre_name": centre.name,
                    "item_code": item.code,
                    "item_name": item.name,
                    "required_quantity": req.required_quantity,
                    "allocated_total": req.allocated_quantity,
                    "delivered_total": req.delivered_quantity,
                    "unmet_quantity": remaining_unalloc,
                    "reason_code": reason_code,
                    "reason": reason_text,
                }
            )


def run_priority_equity_allocation(
    db: Session,
    incident_id: int,
    *,
    plan_version: int = 1,
    idempotency_prefix: str | None = None,
    eligible_supplier_ids: set[int] | None = None,
) -> AllocationSummary:
    """Deterministic priority-aware and equity-adjusted Min-Cost Max-Flow allocator."""
    if idempotency_prefix:
        existing = list(
            db.scalars(select(ResourceAllocation).where(ResourceAllocation.idempotency_key.like(f"{idempotency_prefix}:%"))).all()
        )
        if existing:
            return AllocationSummary(
                incident_id=incident_id,
                plan_version=plan_version,
                notes=[f"Idempotent replay ignored: {len(existing)} allocations already recorded for key {idempotency_prefix}."],
            )

    requirements = recompute_incident_priorities(db, incident_id)
    suppliers_by_id = {
        s.id: s
        for s in db.scalars(select(Supplier)).all()
        if s.availability_status != "unavailable" and (eligible_supplier_ids is None or s.id in eligible_supplier_ids)
    }
    centres_by_id = {c.id: c for c in db.scalars(select(ReliefCentre)).all()}
    items_by_id = {i.id: i for i in db.scalars(select(SupplyItem)).all()}

    boats = db.scalars(select(Vehicle).where(Vehicle.vehicle_type == "rescue_boat", Vehicle.status != "fault")).all()
    waterway_suppliers = {
        s.id
        for s in suppliers_by_id.values()
        if any(b.home_base_node_id == s.road_node_id or b.current_node_id == s.road_node_id for b in boats)
    }
    inventories = {(inv.supplier_id, inv.item_id): inv for inv in db.scalars(select(Inventory)).all()}

    open_reqs_by_item: dict[int, list[SupplyRequirement]] = {}
    for req in requirements:
        if max(0, req.required_quantity - req.delivered_quantity - req.allocated_quantity) > 0:
            open_reqs_by_item.setdefault(req.item_id, []).append(req)

    summary = AllocationSummary(incident_id=incident_id, plan_version=plan_version)
    mode_graphs = build_all_mode_graphs(db, modes=("road", "waterway"))
    route_memo: dict[tuple[int, int, TransportMode], RouteOption] = {}

    for item_id, item_reqs in open_reqs_by_item.items():
        item = items_by_id[item_id]
        flow_graph, supplier_nodes, req_nodes, route_cache = _build_item_flow_graph(
            db,
            item=item,
            item_reqs=item_reqs,
            suppliers_by_id=suppliers_by_id,
            centres_by_id=centres_by_id,
            inventories=inventories,
            waterway_suppliers=waterway_suppliers,
            mode_graphs=mode_graphs,
            route_memo=route_memo,
            summary=summary,
        )
        flow_dict = nx.max_flow_min_cost(flow_graph, "SOURCE", "SINK")
        _commit_item_allocations(
            db,
            item=item,
            item_reqs=item_reqs,
            flow_dict=flow_dict,
            supplier_nodes=supplier_nodes,
            req_nodes=req_nodes,
            route_cache=route_cache,
            suppliers_by_id=suppliers_by_id,
            centres_by_id=centres_by_id,
            inventories=inventories,
            plan_version=plan_version,
            idempotency_prefix=idempotency_prefix,
            summary=summary,
        )

    db.add(
        AuditRecord(
            actor_type="agent",
            actor_id="allocation_optimisation_agent",
            action="run_priority_equity_allocation",
            entity_type="incident",
            entity_id=incident_id,
            previous_state={},
            new_state={
                "plan_version": plan_version,
                "newly_allocated": summary.total_newly_allocated,
                "unmet": summary.total_unmet,
            },
            reason="Executed priority-aware min-cost max-flow allocation with atomic inventory reservation",
        )
    )
    db.flush()
    return summary
