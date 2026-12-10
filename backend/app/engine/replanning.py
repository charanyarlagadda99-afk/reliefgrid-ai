from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.engine.allocation import release_inventory_atomic, run_priority_equity_allocation
from app.engine.fleet import ACTIVE_MISSION_STATUSES, plan_and_assign_missions, validate_vehicle_for_trip
from app.engine.mission_lifecycle import (
    advance_fleet_simulation,
    confirm_mission_delivery,
    dispatch_all_assigned_missions,
    dispatch_mission,
    refresh_requirement_status,
)
from app.engine.plan_snapshots import (
    compare_plan_snapshots,
    get_next_plan_version,
    serialize_missions_for_snapshot,
    snapshot_plan_state,
)
from app.engine.priority import recompute_incident_priorities
from app.engine.routing import (
    PreloadedGraph,
    RouteOption,
    TransportMode,
    build_all_mode_graphs,
    calculate_candidate_routes,
)
from app.models import (
    AuditRecord,
    DeliveryMission,
    Incident,
    Inventory,
    OperationalEvent,
    ReliefCentre,
    ResourceAllocation,
    RoadEdge,
    RoadNode,
    Supplier,
    SupplyItem,
    SupplyRequirement,
    Vehicle,
)

__all__ = [
    "advance_fleet_simulation",
    "compare_plan_snapshots",
    "confirm_mission_delivery",
    "dispatch_all_assigned_missions",
    "dispatch_mission",
    "get_next_plan_version",
    "inject_disruption_and_replan",
    "snapshot_plan_state",
]

_MID_TRANSIT_PROGRESS_THRESHOLD = 5.0


@dataclass
class _DisruptionContext:
    incident_id: int
    payload: dict[str, Any]
    new_version: int
    auto_replan: bool
    evt: OperationalEvent
    replan_notes: list[str] = field(default_factory=list)
    affected_mission_codes: list[str] = field(default_factory=list)
    inventory_discrepancy: dict[str, Any] | None = None


def _apply_routes_to_mission(
    mission: DeliveryMission,
    routes: list[RouteOption],
    *,
    selection_reason: str,
    replan_reason: str,
    new_plan_version: int,
) -> None:
    best = routes[0]
    mission.route_node_ids = best.node_ids
    mission.route_edge_ids = best.edge_ids
    mission.route_coordinates = best.coordinates
    mission.alternative_routes = [
        {
            "edge_codes": a.edge_codes,
            "distance_km": a.distance_km,
            "estimated_travel_time_min": a.estimated_travel_time_min,
            "risk_score": a.risk_score,
            "risk_summary": a.risk_summary,
        }
        for a in routes[1:]
    ]
    mission.estimated_distance_km = best.distance_km
    mission.estimated_travel_time_min = best.estimated_travel_time_min
    mission.route_risk_score = best.risk_score
    mission.route_risk_summary = best.risk_summary
    mission.route_selection_reason = selection_reason
    mission.replan_reason = replan_reason
    mission.plan_version = new_plan_version


def _merge_mid_transit_route(
    mission: DeliveryMission,
    anchor_idx: int,
    tail_routes: list[RouteOption],
    nodes_by_id: dict[int, RoadNode],
    edges_by_id: dict[int, RoadEdge],
) -> tuple[list[RouteOption], float, float, float, int]:
    """Stitch traveled prefix [0..anchor_idx] onto open tail routes when mid-transit."""
    if anchor_idx <= 0 or not tail_routes:
        return tail_routes, 0.0, 0.0, 0.0, mission.origin_node_id or tail_routes[0].origin_node_id

    prefix_nodes = list((mission.route_node_ids or [])[: anchor_idx + 1])
    prefix_edges = list((mission.route_edge_ids or [])[:anchor_idx])
    anchor_node_id = prefix_nodes[-1]
    prefix_coords = [
        [nodes_by_id[nid].latitude, nodes_by_id[nid].longitude]
        for nid in prefix_nodes
        if nid in nodes_by_id
    ]
    prefix_codes = [edges_by_id[eid].code for eid in prefix_edges if eid in edges_by_id]
    prefix_dist = sum(edges_by_id[eid].distance_km for eid in prefix_edges if eid in edges_by_id)
    prefix_time = sum(
        edges_by_id[eid].base_travel_time_min * max(1.0, edges_by_id[eid].weather_caution_factor)
        for eid in prefix_edges
        if eid in edges_by_id
    )

    anchor_code = nodes_by_id[anchor_node_id].code if anchor_node_id in nodes_by_id else anchor_node_id
    merged = [
        RouteOption(
            reachable=True,
            origin_node_id=prefix_nodes[0],
            destination_node_id=tail.destination_node_id,
            node_ids=prefix_nodes + tail.node_ids[1:],
            edge_ids=prefix_edges + tail.edge_ids,
            edge_codes=prefix_codes + tail.edge_codes,
            coordinates=prefix_coords + tail.coordinates[1:],
            distance_km=round(prefix_dist + tail.distance_km, 2),
            estimated_travel_time_min=round(prefix_time + tail.estimated_travel_time_min, 1),
            weighted_cost=tail.weighted_cost,
            risk_score=tail.risk_score,
            risk_summary=tail.risk_summary,
            selection_reason=f"Mid-transit reroute from node {anchor_code}: {tail.selection_reason}",
            hazard_records=tail.hazard_records,
        )
        for tail in tail_routes
    ]

    new_progress = round(min(99.0, max(1.0, (prefix_dist / max(0.1, merged[0].distance_km)) * 100.0)), 1)
    anchor_node = nodes_by_id.get(anchor_node_id)
    anchor_lat = float(mission.current_lat if mission.current_lat is not None else (anchor_node.latitude if anchor_node else 0.0))
    anchor_lon = float(mission.current_lon if mission.current_lon is not None else (anchor_node.longitude if anchor_node else 0.0))
    return merged, new_progress, anchor_lat, anchor_lon, anchor_node_id


def _candidate_anchor_indices(
    mission: DeliveryMission,
    affected_edge_ids: set[int],
    nodes_by_id: dict[int, RoadNode],
    edges_by_id: dict[int, RoadEdge],
) -> list[int]:
    """Order safe prefix node indices closest to current vehicle location for mid-transit rerouting."""
    node_ids = list(mission.route_node_ids or [])
    edge_ids = list(mission.route_edge_ids or [])
    is_mid_transit = (
        mission.mission_status in {"en_route", "delayed", "rerouted"}
        and (mission.progress_pct or 0.0) > _MID_TRANSIT_PROGRESS_THRESHOLD
        and mission.current_lat is not None
        and mission.current_lon is not None
        and len(node_ids) >= 2
    )
    if not is_mid_transit:
        return [0]

    safe_indices: list[tuple[float, int]] = [(float("inf"), 0)]
    for idx in range(1, len(node_ids) - 1):
        if any(
            eid in affected_edge_ids or (eid in edges_by_id and edges_by_id[eid].is_closed)
            for eid in edge_ids[:idx]
        ):
            break
        node = nodes_by_id.get(node_ids[idx])
        if node is None:
            continue
        dist2 = (node.latitude - float(mission.current_lat)) ** 2 + (node.longitude - float(mission.current_lon)) ** 2
        safe_indices.append((dist2, idx))

    safe_indices.sort(key=lambda item: (item[0], -item[1]))
    return [idx for _d, idx in safe_indices if idx != 0] + [0]


def _select_reroute_option(
    db: Session,
    mission: DeliveryMission,
    affected_edge_ids: set[int],
    mode: TransportMode,
    preloaded: PreloadedGraph,
) -> tuple[list[RouteOption], int]:
    if not (mission.origin_node_id and mission.destination_node_id):
        return [], 0
    nodes_by_id, edges_by_id = preloaded[1], preloaded[2]
    for anchor_idx in _candidate_anchor_indices(mission, affected_edge_ids, nodes_by_id, edges_by_id):
        anchor_nid = mission.route_node_ids[anchor_idx] if anchor_idx > 0 and mission.route_node_ids else mission.origin_node_id
        tail_routes = calculate_candidate_routes(
            db,
            anchor_nid,
            mission.destination_node_id,
            mode=mode,
            max_alternatives=3,
            preloaded_graph=preloaded,
        )
        if tail_routes:
            return tail_routes, anchor_idx
    return [], 0


def _reset_reroute_origin(mission: DeliveryMission, veh: Vehicle | None, orig_node: RoadNode | None) -> None:
    if mission.mission_status in {"en_route", "delayed", "rerouted"} and (mission.progress_pct or 0.0) > _MID_TRANSIT_PROGRESS_THRESHOLD:
        mission.progress_pct = 0.0
        if orig_node:
            mission.current_lat = orig_node.latitude
            mission.current_lon = orig_node.longitude
            if veh:
                veh.current_node_id = orig_node.id
                veh.current_lat = orig_node.latitude
                veh.current_lon = orig_node.longitude


def _reroute_affected_missions(
    db: Session,
    *,
    ctx: _DisruptionContext,
    affected_edge_ids: set[int],
    mode_graphs: dict[TransportMode, PreloadedGraph],
    trigger_edge_code: str,
    replan_reason: str,
    selection_prefix: str,
    cancel_reason: str,
) -> None:
    active = list(
        db.scalars(
            select(DeliveryMission).where(
                DeliveryMission.incident_id == ctx.incident_id,
                DeliveryMission.mission_status.in_(ACTIVE_MISSION_STATUSES),
            )
        ).all()
    )
    for mission in active:
        if not (set(mission.route_edge_ids or []) & affected_edge_ids):
            continue
        ctx.affected_mission_codes.append(mission.mission_code)
        veh = db.get(Vehicle, mission.vehicle_id) if mission.vehicle_id else None
        mode: TransportMode = "waterway" if (veh and veh.vehicle_type == "rescue_boat") else "road"
        preloaded = mode_graphs[mode]
        selected_routes, anchor_idx = _select_reroute_option(db, mission, affected_edge_ids, mode, preloaded)

        if not selected_routes:
            _cancel_mission_and_release_stock(db, mission, reason=cancel_reason)
            ctx.replan_notes.append(f"Cancelled unreachable mission {mission.mission_code} to re-source from open suppliers.")
            continue

        if anchor_idx > 0:
            merged_routes, new_pct, cur_lat, cur_lon, anchor_nid = _merge_mid_transit_route(
                mission, anchor_idx, selected_routes, preloaded[1], preloaded[2]
            )
            mission.progress_pct, mission.current_lat, mission.current_lon = new_pct, cur_lat, cur_lon
            if veh:
                veh.current_node_id, veh.current_lat, veh.current_lon = anchor_nid, cur_lat, cur_lon
            final_routes = merged_routes
        else:
            orig_node = preloaded[1].get(mission.origin_node_id) if mission.origin_node_id else None
            _reset_reroute_origin(mission, veh, orig_node)
            final_routes = selected_routes

        best = final_routes[0]
        _apply_routes_to_mission(
            mission,
            final_routes,
            selection_reason=f"{selection_prefix} ({trigger_edge_code}): {best.selection_reason}",
            replan_reason=replan_reason,
            new_plan_version=ctx.new_version,
        )
        if mission.mission_status in {"dispatched", "en_route", "assigned", "delayed", "rerouted"}:
            mission.mission_status = "rerouted"
        ctx.replan_notes.append(f"Rerouted mission {mission.mission_code} onto {best.edge_codes} ({best.distance_km} km)")


def _release_vehicle_from_mission(db: Session, mission: DeliveryMission) -> None:
    if not mission.vehicle_id:
        return
    veh = db.get(Vehicle, mission.vehicle_id)
    if veh and veh.current_mission_id == mission.id:
        veh.current_mission_id = None
        if veh.status != "fault":
            veh.status = "available"


def _cancel_mission_and_release_stock(db: Session, mission: DeliveryMission, reason: str) -> None:
    """Safely cancel an undelivered mission, release un-delivered inventory, and free healthy vehicles."""
    for entry in mission.allocated_supplies or []:
        alloc = db.get(ResourceAllocation, int(entry["allocation_id"]))
        if not alloc or alloc.reservation_status in {"delivered", "released", "cancelled"}:
            continue
        release_qty = min(int(entry["quantity"]), alloc.allocated_quantity - alloc.delivered_quantity)
        if release_qty > 0:
            release_inventory_atomic(db, supplier_id=alloc.supplier_id, item_id=alloc.item_id, quantity=release_qty)
            alloc.reservation_status = "released"
            req = db.get(SupplyRequirement, alloc.requirement_id)
            if req:
                req.allocated_quantity = max(0, req.allocated_quantity - release_qty)
                refresh_requirement_status(req)

    _release_vehicle_from_mission(db, mission)
    mission.mission_status = "cancelled"
    mission.replan_reason = reason


def _trim_allocation_line(
    db: Session,
    entry: dict[str, Any],
    *,
    supplier_id: int,
    item_id: int,
    remaining_deficit: int,
) -> tuple[dict[str, Any] | None, int]:
    entry_qty = int(entry["quantity"])
    take_trim = min(entry_qty, remaining_deficit)
    if take_trim <= 0:
        return entry, 0

    alloc = db.get(ResourceAllocation, int(entry["allocation_id"]))
    release_inventory_atomic(db, supplier_id=supplier_id, item_id=item_id, quantity=take_trim)
    if alloc:
        new_alloc_qty = alloc.allocated_quantity - take_trim
        if new_alloc_qty <= alloc.delivered_quantity:
            if alloc.delivered_quantity > 0:
                alloc.allocated_quantity = alloc.delivered_quantity
                alloc.reservation_status = "delivered"
            else:
                alloc.reservation_status = "released"
        else:
            alloc.allocated_quantity = new_alloc_qty
        req = db.get(SupplyRequirement, alloc.requirement_id)
        if req:
            req.allocated_quantity = max(0, req.allocated_quantity - take_trim)
            refresh_requirement_status(req)

    rem_line_qty = entry_qty - take_trim
    if rem_line_qty <= 0:
        return None, take_trim
    unit_w = float(entry["weight_kg"]) / max(1, entry_qty)
    updated_entry = dict(entry)
    updated_entry["quantity"] = rem_line_qty
    updated_entry["weight_kg"] = round(rem_line_qty * unit_w, 2)
    return updated_entry, take_trim


def _trim_single_staged_mission(
    db: Session,
    mission: DeliveryMission,
    *,
    supplier_id: int,
    item_id: int,
    remaining_deficit: int,
    reason_label: str,
) -> int:
    supplies = list(mission.allocated_supplies or [])
    new_supplies: list[dict[str, Any]] = []
    reduced_here = 0

    for entry in supplies:
        if int(entry.get("item_id", -1)) != item_id or reduced_here >= remaining_deficit:
            new_supplies.append(entry)
            continue
        updated_entry, trimmed = _trim_allocation_line(
            db,
            entry,
            supplier_id=supplier_id,
            item_id=item_id,
            remaining_deficit=remaining_deficit - reduced_here,
        )
        reduced_here += trimmed
        if updated_entry is not None:
            new_supplies.append(updated_entry)

    if reduced_here <= 0:
        return 0

    mission.allocated_supplies = new_supplies
    mission.total_weight_kg = round(sum(float(e["weight_kg"]) for e in new_supplies), 2)
    if new_supplies:
        mission.replan_reason = f"{reason_label}; reduced affected item only, unrelated cargo preserved."
    else:
        mission.mission_status = "cancelled"
        mission.replan_reason = f"{reason_label}; all cargo lines removed."
        _release_vehicle_from_mission(db, mission)
    return reduced_here


def _reduce_item_on_staged_missions(
    db: Session,
    *,
    incident_id: int,
    supplier_id: int,
    item_id: int,
    target_reduction: int,
    reason_label: str,
) -> tuple[int, list[str]]:
    """Surgically trim ONLY (supplier, item) from staged missions, preserving unrelated cargo lines."""
    if target_reduction <= 0:
        return 0, []

    staged = list(
        db.scalars(
            select(DeliveryMission).where(
                DeliveryMission.incident_id == incident_id,
                DeliveryMission.origin_supplier_id == supplier_id,
                DeliveryMission.mission_status.in_(["planned", "assigned"]),
            )
        ).all()
    )
    reduced_total = 0
    touched_mission_codes: list[str] = []

    for mission in staged:
        if reduced_total >= target_reduction:
            break
        trimmed = _trim_single_staged_mission(
            db,
            mission,
            supplier_id=supplier_id,
            item_id=item_id,
            remaining_deficit=target_reduction - reduced_total,
            reason_label=reason_label,
        )
        if trimmed > 0:
            reduced_total += trimmed
            touched_mission_codes.append(mission.mission_code)

    return reduced_total, touched_mission_codes


def _find_edge_pair(db: Session, edge_id: int | None, edge_code: str | None) -> list[RoadEdge]:
    primary: RoadEdge | None = None
    if edge_id is not None:
        primary = db.get(RoadEdge, edge_id)
    elif edge_code is not None:
        primary = db.scalar(select(RoadEdge).where(RoadEdge.code == edge_code))
    if not primary:
        raise ValueError("Target road edge not found")

    base_code = primary.code[:-4] if primary.code.endswith("-REV") else primary.code
    return list(db.scalars(select(RoadEdge).where(RoadEdge.code.in_([base_code, f"{base_code}-REV"]))).all())


def _handle_bridge_closure(db: Session, ctx: _DisruptionContext) -> None:
    edges = _find_edge_pair(db, ctx.payload.get("edge_id"), ctx.payload.get("edge_code"))
    reason = ctx.payload.get("reason", "Bridge closed due to floodwater")
    for edge in edges:
        edge.is_closed = True
        edge.closure_reason = reason
        edge.condition_status = "closed_confirmed"
        edge.hazard_level = "critical"
        edge.source = "simulated_event"
    db.flush()
    ctx.replan_notes.append(f"Closed road segment(s) {[e.code for e in edges]}: {reason}")
    if ctx.auto_replan:
        _reroute_affected_missions(
            db,
            ctx=ctx,
            affected_edge_ids={e.id for e in edges},
            mode_graphs=build_all_mode_graphs(db, modes=("road", "waterway")),
            trigger_edge_code=edges[0].code,
            replan_reason=f"Bridge/road closure on {edges[0].code}; rerouted to open alternative corridor.",
            selection_prefix="Rerouted around closure",
            cancel_reason=f"Route severed by closure on {edges[0].code}; releasing reservation for re-sourcing.",
        )


def _handle_hazard_change(db: Session, ctx: _DisruptionContext) -> None:
    edges = _find_edge_pair(db, ctx.payload.get("edge_id"), ctx.payload.get("edge_code"))
    for edge in edges:
        edge.hazard_level = ctx.payload["hazard_level"]
        edge.hazard_type = ctx.payload.get("hazard_type", edge.hazard_type)
        edge.weather_caution_factor = ctx.payload.get("weather_caution_factor", edge.weather_caution_factor)
        edge.is_closed = bool(ctx.payload.get("is_closed", False))
        edge.condition_status = "closed_confirmed" if edge.is_closed else "caution_reported"
        edge.source = "simulated_event"
    db.flush()
    ctx.replan_notes.append(f"Updated hazard on {[e.code for e in edges]} to '{ctx.payload['hazard_level']}'")
    if ctx.auto_replan:
        _reroute_affected_missions(
            db,
            ctx=ctx,
            affected_edge_ids={e.id for e in edges},
            mode_graphs=build_all_mode_graphs(db, modes=("road", "waterway")),
            trigger_edge_code=edges[0].code,
            replan_reason=f"Hazard changed on {edges[0].code}.",
            selection_prefix="Re-evaluated due to hazard update",
            cancel_reason="Route became impassable due to critical hazard.",
        )


def _reassign_broken_mission(db: Session, ctx: _DisruptionContext, mission: DeliveryMission, faulted_veh: Vehicle, reason: str) -> None:
    ctx.affected_mission_codes.append(mission.mission_code)
    mission.vehicle_id = None
    mission.mission_status = "replanning_required"
    mission.replan_reason = f"Assigned vehicle {faulted_veh.registration_code} suffered fault: {reason}"
    mission.plan_version = ctx.new_version

    sup = db.get(Supplier, mission.origin_supplier_id)
    rc = db.get(ReliefCentre, mission.destination_centre_id)
    candidates = list(db.scalars(select(Vehicle).where(Vehicle.status == "available", Vehicle.current_mission_id.is_(None))).all())
    mode_graphs = build_all_mode_graphs(db, modes=("road", "waterway"))
    now = datetime.now(timezone.utc)

    for cand in candidates:
        if not (sup and rc):
            continue
        ok, routes, _ = validate_vehicle_for_trip(
            db, cand, sup, rc, mission.allocated_supplies or [], mode_graphs=mode_graphs
        )
        if not (ok and routes):
            continue
        best = routes[0]
        mission.vehicle_id = cand.id
        mission.mission_status = "rerouted"
        # Replacement dispatches from origin supplier -> reset progress & coordinates
        mission.progress_pct = 0.0
        mission.current_lat = sup.latitude
        mission.current_lon = sup.longitude
        mission.estimated_departure = now + timedelta(minutes=10)
        mission.estimated_arrival = now + timedelta(minutes=10 + best.estimated_travel_time_min)
        _apply_routes_to_mission(
            mission,
            routes,
            selection_reason=f"Reassigned to {cand.registration_code} from {sup.code} after {faulted_veh.registration_code} breakdown.",
            replan_reason=f"Replaced faulted vehicle {faulted_veh.registration_code} with {cand.registration_code} (origin dispatch).",
            new_plan_version=ctx.new_version,
        )
        cand.status = "assigned"
        cand.current_mission_id = mission.id
        cand.current_lat = sup.latitude
        cand.current_lon = sup.longitude
        cand.current_node_id = sup.road_node_id
        ctx.replan_notes.append(f"Reassigned mission {mission.mission_code} to replacement vehicle {cand.registration_code}")
        return

    _cancel_mission_and_release_stock(
        db,
        mission,
        reason=f"No single replacement vehicle available for {mission.mission_code}; releasing stock for split re-allocation.",
    )
    ctx.replan_notes.append(f"No single replacement vehicle fit {mission.mission_code}; released stock for re-planning.")


def _handle_vehicle_breakdown(db: Session, ctx: _DisruptionContext) -> None:
    veh = (
        db.get(Vehicle, ctx.payload["vehicle_id"])
        if ctx.payload.get("vehicle_id")
        else db.scalar(select(Vehicle).where(Vehicle.registration_code == ctx.payload.get("registration_code")))
    )
    if not veh:
        raise ValueError("Target vehicle not found")

    reason = ctx.payload.get("reason", "Mechanical breakdown")
    prev_mission_id = veh.current_mission_id
    veh.status = "fault"
    veh.current_mission_id = None
    veh.data_source = "simulated_event"
    ctx.replan_notes.append(f"Vehicle {veh.registration_code} marked FAULT: {reason}")

    if prev_mission_id and ctx.auto_replan:
        mission = db.get(DeliveryMission, prev_mission_id)
        if mission and mission.mission_status in ACTIVE_MISSION_STATUSES:
            _reassign_broken_mission(db, ctx, mission, veh, reason)


def _handle_demand_increase(db: Session, ctx: _DisruptionContext) -> None:
    req = db.get(SupplyRequirement, ctx.payload["requirement_id"]) if ctx.payload.get("requirement_id") else None
    if req is None:
        rc = db.scalar(select(ReliefCentre).where(ReliefCentre.code == ctx.payload.get("relief_centre_code")))
        item = db.scalar(select(SupplyItem).where(SupplyItem.code == ctx.payload.get("item_code")))
        if rc and item:
            req = db.scalar(
                select(SupplyRequirement).where(
                    SupplyRequirement.incident_id == ctx.incident_id,
                    SupplyRequirement.relief_centre_id == rc.id,
                    SupplyRequirement.item_id == item.id,
                )
            )
    if not req:
        raise ValueError("Target supply requirement not found")

    add_qty = int(ctx.payload["additional_quantity"])
    req.required_quantity += add_qty
    refresh_requirement_status(req)
    ctx.replan_notes.append(f"Increased requirement #{req.id} by +{add_qty} units ({ctx.payload.get('reason', '')})")


def _handle_stock_reduction(db: Session, ctx: _DisruptionContext) -> None:
    sup = (
        db.get(Supplier, ctx.payload["supplier_id"])
        if ctx.payload.get("supplier_id")
        else db.scalar(select(Supplier).where(Supplier.code == ctx.payload.get("supplier_code")))
    )
    item = db.scalar(select(SupplyItem).where(SupplyItem.code == ctx.payload.get("item_code")))
    if not sup or not item:
        raise ValueError("Supplier or SupplyItem not found")
    inv = db.scalar(select(Inventory).where(Inventory.supplier_id == sup.id, Inventory.item_id == item.id))
    if not inv:
        raise ValueError("Inventory record not found")

    new_total = int(ctx.payload["new_total_stock"])
    if new_total < inv.reserved_stock:
        trimmed_qty, touched = _reduce_item_on_staged_missions(
            db,
            incident_id=ctx.incident_id,
            supplier_id=sup.id,
            item_id=item.id,
            target_reduction=inv.reserved_stock - new_total,
            reason_label=f"Supplier {sup.code} {item.code} stock reduced to {new_total}",
        )
        ctx.affected_mission_codes.extend(touched)
        db.refresh(inv)
        if trimmed_qty > 0:
            ctx.replan_notes.append(
                f"Surgically reduced {trimmed_qty} staged {item.code} unit(s) across {touched}; unrelated commodities preserved."
            )

    if new_total < inv.reserved_stock:
        shortfall_gap = inv.reserved_stock - new_total
        inv.total_stock = inv.reserved_stock
        inv.available_stock = 0
        discrepancy = {
            "supplier_code": sup.code,
            "item_code": item.code,
            "reported_physical_stock": new_total,
            "protected_in_transit_reserved": inv.reserved_stock,
            "shortfall_gap": shortfall_gap,
            "message": (
                f"Inventory discrepancy: reported {sup.code} {item.code} physical stock ({new_total}) "
                f"is below committed in-transit reservations ({inv.reserved_stock}); "
                f"protected active transit by {shortfall_gap} unit(s) and flagged for reconciliation."
            ),
        }
        ctx.inventory_discrepancy = discrepancy
        ctx.replan_notes.append(discrepancy["message"])
        ctx.evt.payload = {**ctx.evt.payload, "inventory_discrepancy": discrepancy}
    else:
        inv.total_stock = new_total
        inv.available_stock = inv.total_stock - inv.reserved_stock
        ctx.replan_notes.append(
            f"Adjusted {sup.code} {item.code} total stock to {inv.total_stock} (available {inv.available_stock})."
        )
    inv.data_source = "simulated_event"


_DISRUPTION_HANDLERS: dict[str, Callable[[Session, _DisruptionContext], None]] = {
    "bridge_closure": _handle_bridge_closure,
    "hazard_change": _handle_hazard_change,
    "vehicle_breakdown": _handle_vehicle_breakdown,
    "demand_increase": _handle_demand_increase,
    "stock_reduction": _handle_stock_reduction,
}


def inject_disruption_and_replan(
    db: Session,
    *,
    incident_id: int,
    event_type: str,
    payload: dict[str, Any],
    idempotency_key: str | None = None,
    auto_replan: bool = True,
) -> dict[str, Any]:
    """Record a disruption event idempotently, mutate impacted entities, and execute adaptive replanning."""
    if idempotency_key:
        existing_evt = db.scalar(
            select(OperationalEvent).where(OperationalEvent.idempotency_key == idempotency_key)
        )
        if existing_evt:
            return {
                "duplicate_ignored": True,
                "event_id": existing_evt.id,
                "message": f"Duplicate event ignored for idempotency_key='{idempotency_key}'.",
                "comparison": compare_plan_snapshots(db, incident_id),
            }

    handler = _DISRUPTION_HANDLERS.get(event_type)
    if handler is None:
        raise ValueError(f"Unsupported event_type '{event_type}'")

    evt = OperationalEvent(
        event_type=event_type,
        entity_type=payload.get("entity_type", "incident"),
        entity_id=payload.get("entity_id", incident_id),
        payload=payload,
        source="simulation_disruption_lab",
        idempotency_key=idempotency_key,
        processing_status="processing",
    )
    db.add(evt)
    db.flush()

    incident = db.get(Incident, incident_id)
    if not incident:
        raise ValueError(f"Incident {incident_id} not found")

    pre_event_missions = serialize_missions_for_snapshot(db, incident_id)
    old_version = max(1, get_next_plan_version(db, incident_id) - 1)
    new_version = old_version + 1
    ctx = _DisruptionContext(
        incident_id=incident_id,
        payload=payload,
        new_version=new_version,
        auto_replan=auto_replan,
        evt=evt,
    )
    handler(db, ctx)

    alloc_summary = None
    fleet_result = None
    if auto_replan:
        incident.status = "replanning"
        recompute_incident_priorities(db, incident_id)
        alloc_summary = run_priority_equity_allocation(db, incident_id, plan_version=new_version)
        fleet_result = plan_and_assign_missions(db, incident_id, plan_version=new_version)
        incident.status = "active_response"

    summary_text = "; ".join(ctx.replan_notes) if ctx.replan_notes else f"Processed {event_type}"
    snapshot_plan_state(
        db,
        incident_id,
        plan_version=new_version,
        trigger_event_id=evt.id,
        summary=summary_text,
        pre_event_missions=pre_event_missions,
    )

    evt.processing_status = "processed"
    evt.processed_at = datetime.now(timezone.utc)
    db.add(
        AuditRecord(
            actor_type="agent",
            actor_id="central_coordinator_agent",
            action=f"replan_{event_type}",
            entity_type="incident",
            entity_id=incident_id,
            previous_state={"plan_version": old_version},
            new_state={
                "plan_version": new_version,
                "affected_missions": ctx.affected_mission_codes,
                "inventory_discrepancy": ctx.inventory_discrepancy,
            },
            reason=summary_text,
        )
    )
    db.flush()

    return {
        "duplicate_ignored": False,
        "event_id": evt.id,
        "plan_version": new_version,
        "affected_missions": ctx.affected_mission_codes,
        "notes": ctx.replan_notes,
        "inventory_discrepancy": ctx.inventory_discrepancy,
        "newly_allocated": alloc_summary.total_newly_allocated if alloc_summary else 0,
        "newly_created_missions": fleet_result.missions_created if fleet_result else [],
        "unmet_requirements": alloc_summary.unmet_requirements if alloc_summary else [],
        "comparison": compare_plan_snapshots(db, incident_id, old_version=old_version, new_version=new_version),
    }
