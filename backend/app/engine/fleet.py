from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import networkx as nx
from sqlalchemy import select
from sqlalchemy.orm import Session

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
    ReliefCentre,
    ResourceAllocation,
    Supplier,
    SupplyItem,
    SupplyRequirement,
    Vehicle,
)

ACTIVE_MISSION_STATUSES = {
    "planned",
    "assigned",
    "dispatched",
    "en_route",
    "delayed",
    "rerouted",
    "replanning_required",
}

_DEFAULT_TRIP_CAPACITY_KG = 1500.0
_TRIP_PACK_FILL_RATIO = 0.98
_DEPARTURE_LEAD_MINUTES = 10


@dataclass
class FleetAssignmentResult:
    """Result summary produced by two-pass mission recovery and fleet assignment."""

    incident_id: int
    plan_version: int
    missions_created: list[dict[str, Any]] = field(default_factory=list)
    missions_reclaimed: list[dict[str, Any]] = field(default_factory=list)
    unassigned_trips: list[dict[str, Any]] = field(default_factory=list)


def _serialize_alt_routes(routes: list[RouteOption]) -> list[dict[str, Any]]:
    return [
        {
            "edge_codes": alt.edge_codes,
            "distance_km": alt.distance_km,
            "estimated_travel_time_min": alt.estimated_travel_time_min,
            "risk_score": alt.risk_score,
            "risk_summary": alt.risk_summary,
        }
        for alt in routes[1:]
    ]


def _get_manifested_allocation_ids(db: Session, incident_id: int) -> set[int]:
    """Return allocation IDs already represented by any active or delivered mission."""
    missions = db.scalars(
        select(DeliveryMission).where(
            DeliveryMission.incident_id == incident_id,
            DeliveryMission.mission_status.in_(ACTIVE_MISSION_STATUSES | {"delivered"}),
        )
    ).all()
    manifested: set[int] = set()
    for mission in missions:
        for entry in mission.allocated_supplies or []:
            if "allocation_id" in entry:
                manifested.add(int(entry["allocation_id"]))
    return manifested


def _routes_for_mode(
    db: Session,
    origin_node_id: int,
    destination_node_id: int,
    mode: TransportMode,
    precomputed_routes: dict[tuple[int, int, TransportMode], list[RouteOption]] | None = None,
    mode_graphs: dict[TransportMode, PreloadedGraph] | None = None,
) -> list[RouteOption]:
    preloaded = mode_graphs.get(mode) if mode_graphs else None
    key = (origin_node_id, destination_node_id, mode)
    if precomputed_routes is not None and key in precomputed_routes:
        cached = precomputed_routes[key]
        if cached:
            if preloaded is None:
                return calculate_candidate_routes(
                    db, origin_node_id, destination_node_id, mode=mode, max_alternatives=3
                )
            edges_by_id = preloaded[2]
            first_open = all(eid in edges_by_id and not edges_by_id[eid].is_closed for eid in cached[0].edge_ids)
            if first_open:
                return cached
    return calculate_candidate_routes(
        db,
        origin_node_id,
        destination_node_id,
        mode=mode,
        max_alternatives=3,
        preloaded_graph=preloaded,
    )


def _filter_feasible_mode_vehicles(pool: list[Vehicle], *, road_open: bool, water_open: bool) -> list[Vehicle]:
    return [
        v
        for v in pool
        if (v.vehicle_type == "rescue_boat" and water_open) or (v.vehicle_type != "rescue_boat" and road_open)
    ]


def _supporting_vehicles(cats: set[str], pool: list[Vehicle]) -> list[Vehicle]:
    return [v for v in pool if cats.issubset(set(v.supported_categories or []))]


def _effective_cap_for_cats(
    cats: set[str],
    *,
    has_cold: bool,
    avail_pool: list[Vehicle],
    fleet_pool: list[Vehicle],
) -> float:
    supp_pool = _supporting_vehicles(cats, avail_pool) or _supporting_vehicles(cats, fleet_pool)
    if not supp_pool:
        return _DEFAULT_TRIP_CAPACITY_KG
    if has_cold:
        cold_vans = [v for v in supp_pool if v.vehicle_type == "refrigerated_van"]
        if cold_vans:
            return max(v.capacity_kg for v in cold_vans)
    return max(v.capacity_kg for v in supp_pool)


def _should_split_cargo_from_trip(
    *,
    current_trip: list[dict[str, Any]],
    current_cats: set[str],
    current_weight: float,
    item: SupplyItem,
    avail_pool: list[Vehicle],
    fleet_pool: list[Vehicle],
) -> bool:
    """Determine if mixing an item onto current_trip breaks specialized compatibility or capacity."""
    curr_has_cold = any(e.get("handling_requirements") == "cold_chain_preferred" for e in current_trip)
    curr_supp_avail = _supporting_vehicles(current_cats, avail_pool)
    merged_cats = current_cats | {item.category}
    merged_supp_avail = _supporting_vehicles(merged_cats, avail_pool)
    merged_supp_fleet = _supporting_vehicles(merged_cats, fleet_pool)

    curr_has_specialized = curr_has_cold and any(
        v.vehicle_type in {"refrigerated_van", "rescue_boat"} for v in curr_supp_avail
    )
    merged_keeps_specialized = any(
        v.vehicle_type in {"refrigerated_van", "rescue_boat"} for v in merged_supp_avail
    )
    loses_all_avail = bool(curr_supp_avail) and not merged_supp_avail
    drops_specialized_asset = curr_has_specialized and not merged_keeps_specialized
    no_merged_support = not merged_supp_fleet
    merged_cap = _effective_cap_for_cats(
        merged_cats,
        has_cold=curr_has_cold or (item.handling_requirements == "cold_chain_preferred"),
        avail_pool=avail_pool,
        fleet_pool=fleet_pool,
    )
    return no_merged_support or loses_all_avail or drops_specialized_asset or (current_weight + item.weight_kg_per_unit) > merged_cap


def _build_trip_item_entry(
    alloc: ResourceAllocation,
    item: SupplyItem,
    quantity: int,
    *,
    oversize: bool = False,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "allocation_id": alloc.id,
        "item_id": item.id,
        "item_code": item.code,
        "item_name": item.name,
        "category": item.category,
        "handling_requirements": item.handling_requirements,
        "quantity": quantity,
        "weight_kg": round(quantity * item.weight_kg_per_unit, 2),
    }
    if oversize:
        entry["oversize_unassignable"] = True
    return entry


def _pack_compatibility_aware_trips(
    db: Session,
    supplier: Supplier,
    centre: ReliefCentre,
    pair_list: list[tuple[ResourceAllocation, SupplyItem, float]],
    all_healthy_vehicles: list[Vehicle],
    available_vehicles: list[Vehicle],
    precomputed_routes: dict[tuple[int, int, TransportMode], list[RouteOption]] | None = None,
    mode_graphs: dict[TransportMode, PreloadedGraph] | None = None,
) -> list[list[dict[str, Any]]]:
    """Pack allocations for (supplier, centre) respecting vehicle categories and capacity."""
    if not supplier.road_node_id or not centre.road_node_id:
        return []

    road_open = bool(_routes_for_mode(db, supplier.road_node_id, centre.road_node_id, "road", precomputed_routes, mode_graphs))
    water_open = bool(_routes_for_mode(db, supplier.road_node_id, centre.road_node_id, "waterway", precomputed_routes, mode_graphs))
    avail_pool = _filter_feasible_mode_vehicles(available_vehicles, road_open=road_open, water_open=water_open)
    fleet_pool = _filter_feasible_mode_vehicles(all_healthy_vehicles, road_open=road_open, water_open=water_open)
    active_pool = avail_pool or fleet_pool or all_healthy_vehicles

    sorted_pairs = sorted(pair_list, key=lambda x: (x[2], x[1].criticality), reverse=True)
    trips: list[list[dict[str, Any]]] = []
    current_trip: list[dict[str, Any]] = []
    current_weight = 0.0
    current_cats: set[str] = set()

    def _flush() -> None:
        nonlocal current_trip, current_weight, current_cats
        if current_trip:
            trips.append(current_trip)
        current_trip, current_weight, current_cats = [], 0.0, set()

    for alloc, item, _prio in sorted_pairs:
        rem_qty = alloc.allocated_quantity - alloc.delivered_quantity
        unit_w = item.weight_kg_per_unit
        item_is_cold = item.handling_requirements == "cold_chain_preferred"
        max_item_cap = max((v.capacity_kg for v in _supporting_vehicles({item.category}, active_pool)), default=0.0)

        while rem_qty > 0:
            if max_item_cap <= 0.0 or unit_w > max_item_cap:
                _flush()
                trips.append([_build_trip_item_entry(alloc, item, rem_qty, oversize=True)])
                break

            if current_trip and _should_split_cargo_from_trip(
                current_trip=current_trip,
                current_cats=current_cats,
                current_weight=current_weight,
                item=item,
                avail_pool=avail_pool,
                fleet_pool=fleet_pool,
            ):
                _flush()

            target_cats = current_cats | {item.category}
            has_cold = item_is_cold or any(e.get("handling_requirements") == "cold_chain_preferred" for e in current_trip)
            bin_cap = _effective_cap_for_cats(target_cats, has_cold=has_cold, avail_pool=avail_pool, fleet_pool=fleet_pool)
            fit_qty = int(max(0.0, bin_cap - current_weight) // unit_w)
            if fit_qty <= 0:
                _flush()
                bin_cap = _effective_cap_for_cats({item.category}, has_cold=item_is_cold, avail_pool=avail_pool, fleet_pool=fleet_pool)
                fit_qty = max(1, int(bin_cap // unit_w))

            take_qty = min(rem_qty, fit_qty)
            entry = _build_trip_item_entry(alloc, item, take_qty)
            current_trip.append(entry)
            current_weight += entry["weight_kg"]
            current_cats.add(item.category)
            rem_qty -= take_qty

            if current_weight >= bin_cap * _TRIP_PACK_FILL_RATIO:
                _flush()

    _flush()
    return trips


def validate_vehicle_for_trip(
    db: Session,
    vehicle: Vehicle,
    supplier: Supplier,
    centre: ReliefCentre,
    trip_items: list[dict[str, Any]],
    precomputed_routes: dict[tuple[int, int, TransportMode], list[RouteOption]] | None = None,
    mode_graphs: dict[TransportMode, PreloadedGraph] | None = None,
) -> tuple[bool, list[RouteOption], str]:
    """Deterministically validate capacity, category compatibility, availability, and route feasibility."""
    if vehicle.status != "available" or vehicle.current_mission_id is not None:
        return False, [], "Vehicle is unavailable or already assigned to an active mission"
    if not trip_items:
        return False, [], "Empty trip manifest"

    total_weight = sum(entry["weight_kg"] for entry in trip_items)
    if total_weight > vehicle.capacity_kg:
        return False, [], f"Cargo weight {total_weight:.1f} kg exceeds capacity {vehicle.capacity_kg:.1f} kg"

    supported = set(vehicle.supported_categories or [])
    for entry in trip_items:
        if entry["category"] not in supported:
            return False, [], f"Vehicle {vehicle.registration_code} does not support category '{entry['category']}'"

    if not supplier.road_node_id or not centre.road_node_id:
        return False, [], "Missing road node mapping for origin or destination"

    mode: TransportMode = "waterway" if vehicle.vehicle_type == "rescue_boat" else "road"
    routes = _routes_for_mode(
        db, supplier.road_node_id, centre.road_node_id, mode, precomputed_routes, mode_graphs=mode_graphs
    )
    if not routes:
        return False, [], f"No feasible {mode} route from {supplier.code} to {centre.code}"
    return True, routes, "Valid assignment"


def _compute_matching_cost(
    db: Session,
    vehicle: Vehicle,
    supplier: Supplier,
    trip_items: list[dict[str, Any]],
    routes: list[RouteOption],
    mode_graphs: dict[TransportMode, PreloadedGraph] | None = None,
    deadhead_cache: dict[tuple[int, int, TransportMode], float] | None = None,
) -> float:
    best_route = routes[0]
    deadhead_time = 0.0
    if vehicle.current_node_id and supplier.road_node_id and vehicle.current_node_id != supplier.road_node_id:
        mode: TransportMode = "waterway" if vehicle.vehicle_type == "rescue_boat" else "road"
        dh_key = (vehicle.current_node_id, supplier.road_node_id, mode)
        if deadhead_cache is not None and dh_key in deadhead_cache:
            deadhead_time = deadhead_cache[dh_key]
        else:
            preloaded = mode_graphs.get(mode) if mode_graphs else None
            dh_routes = calculate_candidate_routes(
                db, vehicle.current_node_id, supplier.road_node_id, mode=mode, max_alternatives=1, preloaded_graph=preloaded
            )
            deadhead_time = dh_routes[0].estimated_travel_time_min if dh_routes else 400.0
            if deadhead_cache is not None:
                deadhead_cache[dh_key] = deadhead_time

    total_weight = sum(entry["weight_kg"] for entry in trip_items)
    waste_ratio = (vehicle.capacity_kg - total_weight) / max(1.0, vehicle.capacity_kg)
    needs_cold = any(e.get("handling_requirements") == "cold_chain_preferred" for e in trip_items)
    cold_bonus = 35.0 if (needs_cold and vehicle.vehicle_type != "refrigerated_van") else 0.0
    return deadhead_time + best_route.estimated_travel_time_min * 0.5 + waste_ratio * 25.0 + cold_bonus


def _bipartite_match_trips(
    db: Session,
    trips_with_context: list[tuple[Supplier, ReliefCentre, list[dict[str, Any]], float]],
    available_vehicles: list[Vehicle],
    precomputed_routes: dict[tuple[int, int, TransportMode], list[RouteOption]] | None = None,
    mode_graphs: dict[TransportMode, PreloadedGraph] | None = None,
) -> tuple[dict[int, int], dict[tuple[int, int], list[RouteOption]]]:
    match_graph = nx.Graph()
    valid_routes_map: dict[tuple[int, int], list[RouteOption]] = {}
    deadhead_cache: dict[tuple[int, int, TransportMode], float] = {}

    for idx, (sup, rc, trip_items, prio) in enumerate(trips_with_context):
        t_node = f"TRIP_{idx}"
        match_graph.add_node(t_node, bipartite=0)
        for v in available_vehicles:
            v_node = f"VEH_{v.id}"
            match_graph.add_node(v_node, bipartite=1)
            ok, routes, _ = validate_vehicle_for_trip(
                db, v, sup, rc, trip_items, precomputed_routes=precomputed_routes, mode_graphs=mode_graphs
            )
            if ok:
                valid_routes_map[(idx, v.id)] = routes
                cost = _compute_matching_cost(
                    db, v, sup, trip_items, routes, mode_graphs=mode_graphs, deadhead_cache=deadhead_cache
                )
                match_graph.add_edge(t_node, v_node, weight=10_000.0 + prio * 100.0 - cost)

    trip_to_vehicle: dict[int, int] = {}
    for u, v in nx.max_weight_matching(match_graph, maxcardinality=True):
        if u.startswith("TRIP_"):
            trip_to_vehicle[int(u.split("_")[1])] = int(v.split("_")[1])
        else:
            trip_to_vehicle[int(v.split("_")[1])] = int(u.split("_")[1])
    return trip_to_vehicle, valid_routes_map


def _explain_unassigned_reason(
    db: Session,
    sup: Supplier,
    rc: ReliefCentre,
    trip_items: list[dict[str, Any]],
    available_vehicles: list[Vehicle],
    mode_graphs: dict[TransportMode, PreloadedGraph] | None = None,
) -> str:
    if not available_vehicles:
        return "No vehicles currently available in fleet; mission queued as planned."
    reasons = [
        f"{v.registration_code}: {validate_vehicle_for_trip(db, v, sup, rc, trip_items, mode_graphs=mode_graphs)[2]}"
        for v in available_vehicles
    ]
    return f"Awaiting compatible vehicle ({'; '.join(reasons[:3])})."


def _assign_vehicle_to_planned_mission(
    pm: DeliveryMission,
    veh: Vehicle,
    sup: Supplier,
    rc: ReliefCentre,
    routes: list[RouteOption],
    *,
    plan_version: int,
    now: datetime,
) -> dict[str, Any]:
    best = routes[0]
    pm.vehicle_id = veh.id
    pm.route_node_ids = best.node_ids
    pm.route_edge_ids = best.edge_ids
    pm.route_coordinates = best.coordinates
    pm.alternative_routes = _serialize_alt_routes(routes)
    pm.estimated_distance_km = best.distance_km
    pm.estimated_travel_time_min = best.estimated_travel_time_min
    pm.route_risk_score = best.risk_score
    pm.route_risk_summary = best.risk_summary
    pm.route_selection_reason = f"Recovered planned mission with {veh.registration_code}: {best.selection_reason}"
    pm.estimated_departure = now + timedelta(minutes=_DEPARTURE_LEAD_MINUTES)
    pm.estimated_arrival = now + timedelta(minutes=_DEPARTURE_LEAD_MINUTES + best.estimated_travel_time_min)
    pm.mission_status = "assigned"
    pm.plan_version = plan_version

    veh.status = "assigned"
    veh.current_mission_id = pm.id
    veh.current_lat = sup.latitude
    veh.current_lon = sup.longitude
    veh.current_node_id = sup.road_node_id
    return {
        "mission_id": pm.id,
        "mission_code": pm.mission_code,
        "vehicle_code": veh.registration_code,
        "supplier_code": sup.code,
        "centre_code": rc.code,
        "total_weight_kg": pm.total_weight_kg,
        "distance_km": best.distance_km,
        "eta_min": best.estimated_travel_time_min,
        "reclaimed_from_planned": True,
    }


def _recover_planned_missions(
    db: Session,
    *,
    incident_id: int,
    plan_version: int,
    reqs: dict[int, SupplyRequirement],
    alloc_by_id: dict[int, ResourceAllocation],
    suppliers: dict[int, Supplier],
    centres: dict[int, ReliefCentre],
    available_vehicles: list[Vehicle],
    all_healthy_vehicles: list[Vehicle],
    mode_graphs: dict[TransportMode, PreloadedGraph],
    precomputed_routes: dict[tuple[int, int, TransportMode], list[RouteOption]] | None,
    result: FleetAssignmentResult,
    now: datetime,
) -> list[Vehicle]:
    planned_missions = list(
        db.scalars(
            select(DeliveryMission).where(
                DeliveryMission.incident_id == incident_id,
                DeliveryMission.mission_status == "planned",
                DeliveryMission.vehicle_id.is_(None),
            )
        ).all()
    )
    if not planned_missions:
        return available_vehicles
    if not available_vehicles:
        for pm in planned_missions:
            pm.route_selection_reason = _explain_unassigned_reason(
                db, suppliers[pm.origin_supplier_id], centres[pm.destination_centre_id], pm.allocated_supplies or [], []
            )
        return available_vehicles

    planned_contexts = []
    for pm in planned_missions:
        trip_items = pm.allocated_supplies or []
        prios = [
            reqs[alloc_by_id[int(e["allocation_id"])].requirement_id].priority_score
            for e in trip_items
            if "allocation_id" in e and int(e["allocation_id"]) in alloc_by_id
        ]
        planned_contexts.append(
            (suppliers[pm.origin_supplier_id], centres[pm.destination_centre_id], trip_items, max(prios, default=50.0))
        )

    matched_planned, planned_routes_map = _bipartite_match_trips(
        db, planned_contexts, available_vehicles, precomputed_routes=precomputed_routes, mode_graphs=mode_graphs
    )
    vehicles_by_id = {v.id: v for v in available_vehicles}
    used_veh_ids: set[int] = set()

    for idx, pm in enumerate(planned_missions):
        veh_id = matched_planned.get(idx)
        sup, rc = suppliers[pm.origin_supplier_id], centres[pm.destination_centre_id]
        if veh_id is None:
            can_any_healthy = any(
                sum(e["weight_kg"] for e in (pm.allocated_supplies or [])) <= v.capacity_kg
                and {e["category"] for e in (pm.allocated_supplies or [])}.issubset(set(v.supported_categories or []))
                for v in all_healthy_vehicles
            )
            if not can_any_healthy and (pm.allocated_supplies or []):
                pm.mission_status = "cancelled"
                pm.replan_reason = "Dissolved oversized/incompatible planned bundle for Pass 6 re-packing."
            else:
                pm.route_selection_reason = _explain_unassigned_reason(
                    db, sup, rc, pm.allocated_supplies or [], available_vehicles, mode_graphs=mode_graphs
                )
            continue

        veh = vehicles_by_id[veh_id]
        entry = _assign_vehicle_to_planned_mission(
            pm, veh, sup, rc, planned_routes_map[(idx, veh_id)], plan_version=plan_version, now=now
        )
        used_veh_ids.add(veh.id)
        result.missions_reclaimed.append(entry)
        result.missions_created.append(entry)

    return [v for v in available_vehicles if v.id not in used_veh_ids]


def _persist_new_trip_mission(
    db: Session,
    *,
    incident_id: int,
    plan_version: int,
    sup: Supplier,
    rc: ReliefCentre,
    trip_items: list[dict[str, Any]],
    veh: Vehicle | None,
    routes: list[RouteOption],
    available_vehicles: list[Vehicle],
    mode_graphs: dict[TransportMode, PreloadedGraph],
    result: FleetAssignmentResult,
    now: datetime,
) -> None:
    total_weight = round(sum(e["weight_kg"] for e in trip_items), 2)
    best_r = routes[0] if routes else None
    is_assigned = veh is not None and best_r is not None
    reason_msg = (
        best_r.selection_reason
        if is_assigned and best_r is not None
        else _explain_unassigned_reason(db, sup, rc, trip_items, available_vehicles, mode_graphs=mode_graphs)
    )
    mission = DeliveryMission(
        mission_code=f"MSN-{plan_version}-{uuid.uuid4().hex[:7].upper()}",
        incident_id=incident_id,
        vehicle_id=veh.id if is_assigned and veh else None,
        origin_supplier_id=sup.id,
        destination_centre_id=rc.id,
        origin_node_id=sup.road_node_id,
        destination_node_id=rc.road_node_id,
        allocated_supplies=trip_items,
        total_weight_kg=total_weight,
        route_node_ids=best_r.node_ids if best_r else [],
        route_edge_ids=best_r.edge_ids if best_r else [],
        route_coordinates=best_r.coordinates if best_r else [],
        alternative_routes=_serialize_alt_routes(routes),
        estimated_distance_km=best_r.distance_km if best_r else 0.0,
        estimated_travel_time_min=best_r.estimated_travel_time_min if best_r else 0.0,
        route_risk_score=best_r.risk_score if best_r else 100.0,
        route_risk_summary=best_r.risk_summary if best_r else "No open route or vehicle available",
        route_selection_reason=reason_msg,
        estimated_departure=(now + timedelta(minutes=_DEPARTURE_LEAD_MINUTES)) if is_assigned else None,
        estimated_arrival=(now + timedelta(minutes=_DEPARTURE_LEAD_MINUTES + best_r.estimated_travel_time_min))
        if is_assigned and best_r is not None
        else None,
        progress_pct=0.0,
        current_lat=sup.latitude,
        current_lon=sup.longitude,
        mission_status="assigned" if is_assigned else "planned",
        plan_version=plan_version,
        is_simulated=True,
        data_source="calculated_estimate",
        verification_status="simulated",
    )
    db.add(mission)
    db.flush()

    if not is_assigned or veh is None or best_r is None:
        result.unassigned_trips.append(
            {
                "mission_code": mission.mission_code,
                "supplier_code": sup.code,
                "centre_code": rc.code,
                "total_weight_kg": total_weight,
                "reason": reason_msg,
            }
        )
        return

    veh.status = "assigned"
    veh.current_mission_id = mission.id
    veh.current_lat = sup.latitude
    veh.current_lon = sup.longitude
    veh.current_node_id = sup.road_node_id
    result.missions_created.append(
        {
            "mission_id": mission.id,
            "mission_code": mission.mission_code,
            "vehicle_code": veh.registration_code,
            "supplier_code": sup.code,
            "centre_code": rc.code,
            "total_weight_kg": total_weight,
            "distance_km": best_r.distance_km,
            "eta_min": best_r.estimated_travel_time_min,
        }
    )


def plan_and_assign_missions(
    db: Session,
    incident_id: int,
    *,
    plan_version: int = 1,
    precomputed_routes: dict[tuple[int, int, TransportMode], list[RouteOption]] | None = None,
) -> FleetAssignmentResult:
    """Two-pass fleet coordinator: recover planned missions first, then pack & assign new manifests."""
    result = FleetAssignmentResult(incident_id=incident_id, plan_version=plan_version)
    reqs = {r.id: r for r in db.scalars(select(SupplyRequirement).where(SupplyRequirement.incident_id == incident_id)).all()}
    if not reqs:
        return result

    suppliers = {s.id: s for s in db.scalars(select(Supplier)).all()}
    centres = {c.id: c for c in db.scalars(select(ReliefCentre)).all()}
    items = {i.id: i for i in db.scalars(select(SupplyItem)).all()}
    alloc_by_id = {
        a.id: a
        for a in db.scalars(select(ResourceAllocation).where(ResourceAllocation.requirement_id.in_(list(reqs.keys())))).all()
    }
    available_vehicles = list(
        db.scalars(select(Vehicle).where(Vehicle.status == "available", Vehicle.current_mission_id.is_(None))).all()
    )
    all_healthy_vehicles = list(db.scalars(select(Vehicle).where(Vehicle.status != "fault")).all())
    now = datetime.now(timezone.utc)
    mode_graphs = build_all_mode_graphs(db, modes=("road", "waterway"))

    available_vehicles = _recover_planned_missions(
        db,
        incident_id=incident_id,
        plan_version=plan_version,
        reqs=reqs,
        alloc_by_id=alloc_by_id,
        suppliers=suppliers,
        centres=centres,
        available_vehicles=available_vehicles,
        all_healthy_vehicles=all_healthy_vehicles,
        mode_graphs=mode_graphs,
        precomputed_routes=precomputed_routes,
        result=result,
        now=now,
    )

    manifested_alloc_ids = _get_manifested_allocation_ids(db, incident_id)
    allocs = [a for a in alloc_by_id.values() if a.reservation_status == "reserved" and a.id not in manifested_alloc_ids]
    if not allocs:
        db.flush()
        return result

    grouped: dict[tuple[int, int], list[tuple[ResourceAllocation, SupplyItem, float]]] = {}
    for alloc in allocs:
        req = reqs[alloc.requirement_id]
        grouped.setdefault((alloc.supplier_id, req.relief_centre_id), []).append((alloc, items[alloc.item_id], req.priority_score))

    candidate_trips: list[tuple[Supplier, ReliefCentre, list[dict[str, Any]], float]] = []
    for (sup_id, rc_id), pair_list in grouped.items():
        sup, rc = suppliers[sup_id], centres[rc_id]
        for trip in _pack_compatibility_aware_trips(
            db, sup, rc, pair_list, all_healthy_vehicles, available_vehicles,
            precomputed_routes=precomputed_routes, mode_graphs=mode_graphs,
        ):
            prios = [
                reqs[alloc_by_id[int(e["allocation_id"])].requirement_id].priority_score
                for e in trip
                if "allocation_id" in e and int(e["allocation_id"]) in alloc_by_id
            ]
            candidate_trips.append((sup, rc, trip, max(prios, default=50.0)))

    candidate_trips.sort(key=lambda t: t[3], reverse=True)
    trip_to_vehicle, valid_routes_map = (
        _bipartite_match_trips(db, candidate_trips, available_vehicles, precomputed_routes=precomputed_routes, mode_graphs=mode_graphs)
        if available_vehicles
        else ({}, {})
    )
    vehicles_by_id = {v.id: v for v in available_vehicles}

    for idx, (sup, rc, trip_items, _prio) in enumerate(candidate_trips):
        veh_id = trip_to_vehicle.get(idx)
        veh = vehicles_by_id[veh_id] if veh_id is not None else None
        routes = (
            valid_routes_map[(idx, veh_id)]
            if veh_id is not None
            else (
                _routes_for_mode(db, sup.road_node_id, rc.road_node_id, "road", precomputed_routes, mode_graphs=mode_graphs)
                if sup.road_node_id and rc.road_node_id
                else []
            )
        )
        _persist_new_trip_mission(
            db,
            incident_id=incident_id,
            plan_version=plan_version,
            sup=sup,
            rc=rc,
            trip_items=trip_items,
            veh=veh,
            routes=routes,
            available_vehicles=available_vehicles,
            mode_graphs=mode_graphs,
            result=result,
            now=now,
        )

    db.add(
        AuditRecord(
            actor_type="agent",
            actor_id="fleet_mission_agent",
            action="plan_and_assign_missions",
            entity_type="incident",
            entity_id=incident_id,
            previous_state={},
            new_state={
                "plan_version": plan_version,
                "assigned_missions": len(result.missions_created),
                "reclaimed_planned_missions": len(result.missions_reclaimed),
                "unassigned_trips": len(result.unassigned_trips),
            },
            reason="Assigned compatible vehicles to planned and new supply manifests respecting capacity and open paths",
        )
    )
    db.flush()
    return result
