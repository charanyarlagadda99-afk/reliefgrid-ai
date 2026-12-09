from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.engine.allocation import (
    consume_reserved_inventory_atomic,
    release_inventory_atomic,
    run_priority_equity_allocation,
)
from app.engine.fleet import ACTIVE_MISSION_STATUSES, plan_and_assign_missions, validate_vehicle_for_trip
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
    MissionPlanSnapshot,
    OperationalEvent,
    ReliefCentre,
    ResourceAllocation,
    RoadEdge,
    Supplier,
    SupplyItem,
    SupplyRequirement,
    Vehicle,
)
from app.schemas import is_valid_mission_transition


def get_next_plan_version(db: Session, incident_id: int) -> int:
    max_ver = db.scalar(
        select(func.max(MissionPlanSnapshot.plan_version)).where(MissionPlanSnapshot.incident_id == incident_id)
    )
    return int(max_ver or 0) + 1


def _serialize_missions_for_snapshot(db: Session, incident_id: int) -> list[dict[str, Any]]:
    missions = list(db.scalars(select(DeliveryMission).where(DeliveryMission.incident_id == incident_id)).all())
    centres = {c.id: c.code for c in db.scalars(select(ReliefCentre)).all()}
    suppliers = {s.id: s.code for s in db.scalars(select(Supplier)).all()}
    vehicles = {v.id: v.registration_code for v in db.scalars(select(Vehicle)).all()}
    return [
        {
            "id": m.id,
            "mission_code": m.mission_code,
            "status": m.mission_status,
            "supplier_code": suppliers.get(m.origin_supplier_id),
            "centre_code": centres.get(m.destination_centre_id),
            "vehicle_code": vehicles.get(m.vehicle_id) if m.vehicle_id else None,
            "route_node_ids": m.route_node_ids,
            "route_edge_ids": m.route_edge_ids,
            "distance_km": m.estimated_distance_km,
            "eta_min": m.estimated_travel_time_min,
            "total_weight_kg": m.total_weight_kg,
            "progress_pct": m.progress_pct,
            "replan_reason": m.replan_reason,
            "parent_mission_id": m.parent_mission_id,
        }
        for m in missions
    ]


def snapshot_plan_state(
    db: Session,
    incident_id: int,
    *,
    plan_version: int,
    trigger_event_id: int | None,
    summary: str,
    pre_event_missions: list[dict[str, Any]] | None = None,
) -> MissionPlanSnapshot:
    reqs = list(db.scalars(select(SupplyRequirement).where(SupplyRequirement.incident_id == incident_id)).all())
    missions_serialized = _serialize_missions_for_snapshot(db, incident_id)
    centres = {c.id: c.code for c in db.scalars(select(ReliefCentre)).all()}
    items = {i.id: i.code for i in db.scalars(select(SupplyItem)).all()}

    total_req = sum(r.required_quantity for r in reqs)
    total_alloc_or_deliv = sum(min(r.required_quantity, r.allocated_quantity + r.delivered_quantity) for r in reqs)
    total_unmet = max(0, total_req - total_alloc_or_deliv)
    active_count = sum(1 for m in missions_serialized if m["status"] in ACTIVE_MISSION_STATUSES)

    payload: dict[str, Any] = {
        "requirements": [
            {
                "id": r.id,
                "centre_code": centres.get(r.relief_centre_id),
                "item_code": items.get(r.item_id),
                "required": r.required_quantity,
                "allocated": r.allocated_quantity,
                "delivered": r.delivered_quantity,
                "remaining": r.remaining_quantity,
                "priority_score": r.priority_score,
                "status": r.status,
            }
            for r in reqs
        ],
        "missions": missions_serialized,
    }
    if pre_event_missions is not None:
        payload["pre_event_missions"] = pre_event_missions

    snap = MissionPlanSnapshot(
        incident_id=incident_id,
        plan_version=plan_version,
        trigger_event_id=trigger_event_id,
        summary=summary,
        total_required=total_req,
        total_allocated=total_alloc_or_deliv,
        total_unmet=total_unmet,
        active_mission_count=active_count,
        snapshot_payload=payload,
    )
    db.add(snap)
    db.flush()
    return snap


def compare_plan_snapshots(
    db: Session,
    incident_id: int,
    old_version: int | None = None,
    new_version: int | None = None,
) -> dict[str, Any]:
    snaps = list(
        db.scalars(
            select(MissionPlanSnapshot)
            .where(MissionPlanSnapshot.incident_id == incident_id)
            .order_by(MissionPlanSnapshot.plan_version.asc())
        ).all()
    )
    if not snaps:
        return {"has_comparison": False, "message": "No plan snapshots exist yet."}

    new_snap = snaps[-1] if new_version is None else next((s for s in snaps if s.plan_version == new_version), snaps[-1])
    if old_version is None:
        earlier = [s for s in snaps if s.plan_version < new_snap.plan_version]
        old_snap = earlier[-1] if earlier else snaps[0]
    else:
        old_snap = next((s for s in snaps if s.plan_version == old_version), snaps[0])

    # When comparing adjacent disruption version that recorded pre_event_missions,
    # diff against the immediate pre-disruption baseline so normal pre-event dispatch
    # transitions (assigned -> dispatched) are separated cleanly from disruption edits.
    use_pre_event = (
        old_snap.plan_version == new_snap.plan_version - 1
        and "pre_event_missions" in (new_snap.snapshot_payload or {})
    )
    baseline_list = (
        new_snap.snapshot_payload["pre_event_missions"]
        if use_pre_event
        else old_snap.snapshot_payload.get("missions", [])
    )
    old_snap_missions = {m["mission_code"]: m for m in old_snap.snapshot_payload.get("missions", [])}
    baseline_missions = {m["mission_code"]: m for m in baseline_list}
    new_missions = {m["mission_code"]: m for m in new_snap.snapshot_payload.get("missions", [])}

    preserved: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    cancelled_or_failed: list[dict[str, Any]] = []
    newly_created: list[dict[str, Any]] = []
    lifecycle_transitions: list[dict[str, Any]] = []

    if use_pre_event:
        for code, bm in baseline_missions.items():
            om = old_snap_missions.get(code)
            if om and om["status"] != bm["status"] and om["route_edge_ids"] == bm["route_edge_ids"] and om["vehicle_code"] == bm["vehicle_code"]:
                lifecycle_transitions.append(
                    {"mission_code": code, "from_status": om["status"], "to_status": bm["status"]}
                )

    for code, nm in new_missions.items():
        if code not in baseline_missions:
            newly_created.append(nm)
            continue
        bm = baseline_missions[code]
        if nm["status"] in {"cancelled", "failed"} and bm["status"] not in {"cancelled", "failed"}:
            cancelled_or_failed.append({"mission_code": code, "old": bm, "new": nm})
        elif (
            bm["route_edge_ids"] != nm["route_edge_ids"]
            or bm["vehicle_code"] != nm["vehicle_code"]
            or bm["status"] != nm["status"]
            or abs(float(bm.get("total_weight_kg", 0)) - float(nm.get("total_weight_kg", 0))) > 0.01
        ):
            modified.append(
                {
                    "mission_code": code,
                    "centre_code": nm["centre_code"],
                    "supplier_code": nm["supplier_code"],
                    "old_status": bm["status"],
                    "new_status": nm["status"],
                    "old_vehicle": bm["vehicle_code"],
                    "new_vehicle": nm["vehicle_code"],
                    "old_distance_km": bm["distance_km"],
                    "new_distance_km": nm["distance_km"],
                    "old_eta_min": bm["eta_min"],
                    "new_eta_min": nm["eta_min"],
                    "old_weight_kg": bm.get("total_weight_kg"),
                    "new_weight_kg": nm.get("total_weight_kg"),
                    "reason": nm.get("replan_reason") or new_snap.summary,
                }
            )
        else:
            preserved.append(nm)

    return {
        "has_comparison": True,
        "old_version": old_snap.plan_version,
        "new_version": new_snap.plan_version,
        "old_summary": old_snap.summary,
        "new_summary": new_snap.summary,
        "metrics_delta": {
            "total_required_old": old_snap.total_required,
            "total_required_new": new_snap.total_required,
            "total_allocated_old": old_snap.total_allocated,
            "total_allocated_new": new_snap.total_allocated,
            "total_unmet_old": old_snap.total_unmet,
            "total_unmet_new": new_snap.total_unmet,
        },
        "preserved_missions": preserved,
        "modified_missions": modified,
        "cancelled_or_failed_missions": cancelled_or_failed,
        "newly_created_missions": newly_created,
        "lifecycle_transitions": lifecycle_transitions,
    }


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
    m: DeliveryMission,
    anchor_idx: int,
    tail_routes: list[RouteOption],
    nodes_by_id: dict[int, Any],
    edges_by_id: dict[int, RoadEdge],
) -> tuple[list[RouteOption], float, float, float, int]:
    """Stitch traveled prefix [0..anchor_idx] onto open tail routes when mid-transit."""
    if anchor_idx <= 0 or not tail_routes:
        return tail_routes, 0.0, 0.0, 0.0, m.origin_node_id or tail_routes[0].origin_node_id

    prefix_nodes = list((m.route_node_ids or [])[: anchor_idx + 1])
    prefix_edges = list((m.route_edge_ids or [])[:anchor_idx])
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

    merged: list[RouteOption] = []
    for tail in tail_routes:
        total_dist = round(prefix_dist + tail.distance_km, 2)
        total_time = round(prefix_time + tail.estimated_travel_time_min, 1)
        merged.append(
            RouteOption(
                reachable=True,
                origin_node_id=prefix_nodes[0],
                destination_node_id=tail.destination_node_id,
                node_ids=prefix_nodes + tail.node_ids[1:],
                edge_ids=prefix_edges + tail.edge_ids,
                edge_codes=prefix_codes + tail.edge_codes,
                coordinates=prefix_coords + tail.coordinates[1:],
                distance_km=total_dist,
                estimated_travel_time_min=total_time,
                weighted_cost=tail.weighted_cost,
                risk_score=tail.risk_score,
                risk_summary=tail.risk_summary,
                selection_reason=(
                    f"Mid-transit reroute from node {nodes_by_id[anchor_node_id].code if anchor_node_id in nodes_by_id else anchor_node_id}: "
                    f"{tail.selection_reason}"
                ),
                hazard_records=tail.hazard_records,
            )
        )

    new_progress = round(min(99.0, max(1.0, (prefix_dist / max(0.1, merged[0].distance_km)) * 100.0)), 1)
    anchor_node = nodes_by_id.get(anchor_node_id)
    anchor_lat = float(m.current_lat if m.current_lat is not None else (anchor_node.latitude if anchor_node else 0.0))
    anchor_lon = float(m.current_lon if m.current_lon is not None else (anchor_node.longitude if anchor_node else 0.0))
    return merged, new_progress, anchor_lat, anchor_lon, anchor_node_id


def _candidate_anchor_indices(
    m: DeliveryMission,
    affected_edge_ids: set[int],
    nodes_by_id: dict[int, Any],
    edges_by_id: dict[int, RoadEdge],
) -> list[int]:
    """Order safe prefix node indices closest to current vehicle location for mid-transit rerouting."""
    node_ids = list(m.route_node_ids or [])
    edge_ids = list(m.route_edge_ids or [])
    is_mid_transit = (
        m.mission_status in {"en_route", "delayed", "rerouted"}
        and (m.progress_pct or 0.0) > 5.0
        and m.current_lat is not None
        and m.current_lon is not None
        and len(node_ids) >= 2
    )
    if not is_mid_transit:
        return [0]

    safe_indices: list[tuple[float, int]] = [(float("inf"), 0)]
    for idx in range(1, len(node_ids) - 1):
        prefix_edges = edge_ids[:idx]
        if any(
            eid in affected_edge_ids or (eid in edges_by_id and edges_by_id[eid].is_closed)
            for eid in prefix_edges
        ):
            break
        nid = node_ids[idx]
        node = nodes_by_id.get(nid)
        if node is None:
            continue
        dist2 = (node.latitude - m.current_lat) ** 2 + (node.longitude - m.current_lon) ** 2  # type: ignore[operator]
        safe_indices.append((dist2, idx))

    safe_indices.sort(key=lambda item: (item[0], -item[1]))
    ordered = [idx for _d, idx in safe_indices if idx != 0]
    ordered.append(0)
    return ordered


def _reroute_affected_missions(
    db: Session,
    *,
    incident_id: int,
    affected_edge_ids: set[int],
    new_version: int,
    mode_graphs: dict[TransportMode, PreloadedGraph],
    trigger_edge_code: str,
    replan_reason: str,
    selection_prefix: str,
    cancel_reason: str,
    replan_notes: list[str],
    affected_mission_codes: list[str],
) -> None:
    active = list(
        db.scalars(
            select(DeliveryMission).where(
                DeliveryMission.incident_id == incident_id,
                DeliveryMission.mission_status.in_(ACTIVE_MISSION_STATUSES),
            )
        ).all()
    )
    for m in active:
        if not (set(m.route_edge_ids or []) & affected_edge_ids):
            continue
        affected_mission_codes.append(m.mission_code)
        veh = db.get(Vehicle, m.vehicle_id) if m.vehicle_id else None
        mode: TransportMode = "waterway" if (veh and veh.vehicle_type == "rescue_boat") else "road"
        preloaded = mode_graphs[mode]
        nodes_by_id = preloaded[1]
        edges_by_id = preloaded[2]

        selected_routes: list[RouteOption] = []
        used_anchor_idx = 0
        if m.origin_node_id and m.destination_node_id:
            for anchor_idx in _candidate_anchor_indices(m, affected_edge_ids, nodes_by_id, edges_by_id):
                anchor_nid = m.route_node_ids[anchor_idx] if anchor_idx > 0 and m.route_node_ids else m.origin_node_id
                tail_routes = calculate_candidate_routes(
                    db,
                    anchor_nid,
                    m.destination_node_id,
                    mode=mode,
                    max_alternatives=3,
                    preloaded_graph=preloaded,
                )
                if tail_routes:
                    used_anchor_idx = anchor_idx
                    selected_routes = tail_routes
                    break

        if selected_routes:
            if used_anchor_idx > 0:
                merged_routes, new_pct, cur_lat, cur_lon, anchor_nid = _merge_mid_transit_route(
                    m, used_anchor_idx, selected_routes, nodes_by_id, edges_by_id
                )
                best = merged_routes[0]
                m.progress_pct = new_pct
                m.current_lat = cur_lat
                m.current_lon = cur_lon
                if veh:
                    veh.current_node_id = anchor_nid
                    veh.current_lat = cur_lat
                    veh.current_lon = cur_lon
                _apply_routes_to_mission(
                    m,
                    merged_routes,
                    selection_reason=f"{selection_prefix} ({trigger_edge_code}): {best.selection_reason}",
                    replan_reason=replan_reason,
                    new_plan_version=new_version,
                )
            else:
                best = selected_routes[0]
                if m.mission_status in {"en_route", "delayed", "rerouted"} and (m.progress_pct or 0.0) > 5.0:
                    orig_node = nodes_by_id.get(m.origin_node_id) if m.origin_node_id else None
                    m.progress_pct = 0.0
                    if orig_node:
                        m.current_lat = orig_node.latitude
                        m.current_lon = orig_node.longitude
                        if veh:
                            veh.current_node_id = orig_node.id
                            veh.current_lat = orig_node.latitude
                            veh.current_lon = orig_node.longitude
                _apply_routes_to_mission(
                    m,
                    selected_routes,
                    selection_reason=f"{selection_prefix} ({trigger_edge_code}): {best.selection_reason}",
                    replan_reason=replan_reason,
                    new_plan_version=new_version,
                )

            if m.mission_status in {"dispatched", "en_route", "assigned", "delayed"}:
                m.mission_status = "rerouted"
            elif m.mission_status == "rerouted":
                m.mission_status = "rerouted"
            replan_notes.append(f"Rerouted mission {m.mission_code} onto {best.edge_codes} ({best.distance_km} km)")
        else:
            _cancel_mission_and_release_stock(db, m, reason=cancel_reason)
            replan_notes.append(f"Cancelled unreachable mission {m.mission_code} to re-source from open suppliers.")


def dispatch_mission(db: Session, mission_id: int) -> DeliveryMission:
    mission = db.get(DeliveryMission, mission_id)
    if not mission:
        raise ValueError(f"Mission {mission_id} not found")
    prev_status = mission.mission_status
    if not is_valid_mission_transition(prev_status, "dispatched"):
        raise ValueError(f"Invalid mission transition from '{prev_status}' to 'dispatched'")
    if not mission.vehicle_id:
        raise ValueError("Cannot dispatch mission without an assigned vehicle")

    veh = db.get(Vehicle, mission.vehicle_id)
    if not veh or veh.status not in {"available", "assigned"}:
        raise ValueError("Assigned vehicle is not ready for dispatch")

    now = datetime.now(timezone.utc)
    mission.mission_status = "dispatched"
    mission.estimated_departure = now
    mission.estimated_arrival = now + timedelta(minutes=mission.estimated_travel_time_min)
    mission.is_simulated = True
    veh.status = "dispatched"

    alloc_ids = [int(e["allocation_id"]) for e in (mission.allocated_supplies or []) if "allocation_id" in e]
    if alloc_ids:
        for alloc in db.scalars(select(ResourceAllocation).where(ResourceAllocation.id.in_(alloc_ids))).all():
            alloc.reservation_status = "mobilised"
            req = db.get(SupplyRequirement, alloc.requirement_id)
            if req and req.status in {"allocated", "partially_allocated"}:
                req.status = "in_transit"

    db.add(
        AuditRecord(
            actor_type="user",
            actor_id="eoc_operator",
            action="dispatch_simulated_mission",
            entity_type="delivery_mission",
            entity_id=mission.id,
            previous_state={"status": prev_status},
            new_state={"status": "dispatched", "is_simulated": True},
            reason=f"Dispatched simulated mission {mission.mission_code} on vehicle {veh.registration_code}",
        )
    )
    db.flush()
    return mission


def dispatch_all_assigned_missions(db: Session, incident_id: int) -> list[DeliveryMission]:
    missions = list(
        db.scalars(
            select(DeliveryMission).where(
                DeliveryMission.incident_id == incident_id,
                DeliveryMission.mission_status == "assigned",
            )
        ).all()
    )
    dispatched = []
    for m in missions:
        if m.vehicle_id:
            dispatched.append(dispatch_mission(db, m.id))
    incident = db.get(Incident, incident_id)
    if incident and dispatched:
        incident.status = "active_response"
    db.flush()
    return dispatched


def _interpolate_along_polyline(coords: list[list[float]], progress_pct: float) -> tuple[float, float]:
    if not coords:
        return 0.0, 0.0
    if len(coords) == 1 or progress_pct <= 0.0:
        return coords[0][0], coords[0][1]
    if progress_pct >= 100.0:
        return coords[-1][0], coords[-1][1]

    segs = []
    total_len = 0.0
    for (lat1, lon1), (lat2, lon2) in zip(coords[:-1], coords[1:], strict=True):
        seg_len = math.hypot(lat2 - lat1, lon2 - lon1)
        segs.append((lat1, lon1, lat2, lon2, seg_len))
        total_len += seg_len

    if total_len <= 1e-9:
        return coords[-1][0], coords[-1][1]

    target = (progress_pct / 100.0) * total_len
    acc = 0.0
    for lat1, lon1, lat2, lon2, seg_len in segs:
        if acc + seg_len >= target:
            t = (target - acc) / max(1e-9, seg_len)
            return round(lat1 + t * (lat2 - lat1), 6), round(lon1 + t * (lon2 - lon1), 6)
        acc += seg_len
    return coords[-1][0], coords[-1][1]


def advance_fleet_simulation(
    db: Session,
    incident_id: int,
    *,
    progress_increment_pct: float = 35.0,
) -> list[DeliveryMission]:
    """
    Advance simulated in-transit missions along their active routes.
    Vehicle positions and ETAs are explicitly labelled simulated.
    """
    in_flight = list(
        db.scalars(
            select(DeliveryMission).where(
                DeliveryMission.incident_id == incident_id,
                DeliveryMission.mission_status.in_(["dispatched", "en_route", "rerouted", "delayed"]),
            )
        ).all()
    )
    now = datetime.now(timezone.utc)
    updated: list[DeliveryMission] = []
    for mission in in_flight:
        new_prog = min(98.0, mission.progress_pct + progress_increment_pct)
        mission.progress_pct = round(new_prog, 1)
        if mission.mission_status == "dispatched":
            mission.mission_status = "en_route"
        lat, lon = _interpolate_along_polyline(mission.route_coordinates or [], new_prog)
        if lat != 0.0 or lon != 0.0:
            mission.current_lat = lat
            mission.current_lon = lon

        rem_min = mission.estimated_travel_time_min * ((100.0 - new_prog) / 100.0)
        mission.estimated_arrival = now + timedelta(minutes=rem_min)

        if mission.vehicle_id:
            veh = db.get(Vehicle, mission.vehicle_id)
            if veh and veh.status != "fault":
                veh.status = "en_route"
                veh.current_lat = mission.current_lat
                veh.current_lon = mission.current_lon
                veh.data_source = "simulated_event"

        alloc_ids = [int(e["allocation_id"]) for e in (mission.allocated_supplies or []) if "allocation_id" in e]
        for alloc in db.scalars(select(ResourceAllocation).where(ResourceAllocation.id.in_(alloc_ids))).all():
            if alloc.reservation_status == "mobilised":
                alloc.reservation_status = "in_transit"

        updated.append(mission)

    db.flush()
    return updated


def _refresh_requirement_status(req: SupplyRequirement) -> None:
    req.remaining_quantity = max(0, req.required_quantity - req.delivered_quantity)
    if req.remaining_quantity == 0:
        req.status = "fulfilled"
    elif req.delivered_quantity > 0:
        req.status = "partially_delivered"
    elif req.allocated_quantity >= req.required_quantity:
        req.status = "allocated"
    elif req.allocated_quantity > 0:
        req.status = "partially_allocated"
    else:
        req.status = "pending"


def confirm_mission_delivery(
    db: Session,
    mission_id: int,
    *,
    delivered_quantities: dict[int, int] | None = None,
    notes: str = "Confirmed delivered",
) -> DeliveryMission:
    """
    Phase 10 Completion & Reconciliation:
    - Guard against invalid transitions and duplicate confirmations.
    - Deduct consumed inventory from total & reserved stock atomically.
    - Release any short-delivered unused reservation back to available stock.
    - Update requirement delivered/allocated/remaining quantities & accurate status.
    - Free vehicle back to available status at the relief centre.
    """
    mission = db.get(DeliveryMission, mission_id)
    if not mission:
        raise ValueError(f"Mission {mission_id} not found")
    prev_status = mission.mission_status
    if prev_status in {"delivered", "cancelled", "failed"} or not is_valid_mission_transition(prev_status, "delivered"):
        raise ValueError(f"Mission in status '{prev_status}' cannot be confirmed delivered")

    now = datetime.now(timezone.utc)
    deliv_summary: list[dict[str, Any]] = []
    for entry in mission.allocated_supplies or []:
        alloc_id = int(entry["allocation_id"])
        manifested_qty = int(entry["quantity"])
        alloc = db.get(ResourceAllocation, alloc_id)
        if not alloc:
            continue

        actual_deliv = manifested_qty
        if delivered_quantities and alloc_id in delivered_quantities:
            requested_deliv = int(delivered_quantities[alloc_id])
            if requested_deliv < 0 or requested_deliv > manifested_qty:
                raise ValueError(
                    f"Delivered quantity {requested_deliv} for allocation {alloc_id} must be between 0 and manifested {manifested_qty}"
                )
            actual_deliv = requested_deliv

        unused_qty = max(0, manifested_qty - actual_deliv)
        consume_reserved_inventory_atomic(
            db,
            supplier_id=alloc.supplier_id,
            item_id=alloc.item_id,
            delivered_qty=actual_deliv,
            released_qty=unused_qty,
        )

        alloc.delivered_quantity = min(alloc.allocated_quantity, alloc.delivered_quantity + actual_deliv)
        if unused_qty > 0 and alloc.delivered_quantity > 0:
            alloc.allocated_quantity = max(alloc.delivered_quantity, alloc.allocated_quantity - unused_qty)
        if alloc.delivered_quantity == 0 and unused_qty > 0:
            alloc.reservation_status = "released"
        elif alloc.delivered_quantity >= alloc.allocated_quantity:
            alloc.reservation_status = "delivered"
        elif actual_deliv > 0:
            alloc.reservation_status = "partially_delivered"

        req = db.get(SupplyRequirement, alloc.requirement_id)
        if req:
            req.delivered_quantity += actual_deliv
            req.allocated_quantity = max(0, req.allocated_quantity - manifested_qty)
            _refresh_requirement_status(req)

        deliv_summary.append({"allocation_id": alloc_id, "manifested": manifested_qty, "delivered": actual_deliv, "released": unused_qty})

    mission.mission_status = "delivered"
    mission.progress_pct = 100.0
    mission.actual_delivery_time = now
    centre = db.get(ReliefCentre, mission.destination_centre_id)
    if centre:
        mission.current_lat = centre.latitude
        mission.current_lon = centre.longitude

    if mission.vehicle_id:
        veh = db.get(Vehicle, mission.vehicle_id)
        if veh:
            veh.status = "available"
            veh.current_mission_id = None
            if centre:
                veh.current_lat = centre.latitude
                veh.current_lon = centre.longitude
                veh.current_node_id = centre.road_node_id

    recompute_incident_priorities(db, mission.incident_id)
    db.add(
        AuditRecord(
            actor_type="user",
            actor_id="relief_centre_coordinator",
            action="confirm_mission_delivery",
            entity_type="delivery_mission",
            entity_id=mission.id,
            previous_state={"status": prev_status},
            new_state={"status": "delivered", "notes": notes, "lines": deliv_summary},
            reason=notes,
        )
    )
    db.flush()
    return mission


def _cancel_mission_and_release_stock(db: Session, mission: DeliveryMission, reason: str) -> None:
    """Safely cancel an undelivered mission, release its un-delivered inventory, and free healthy vehicles."""
    for entry in mission.allocated_supplies or []:
        alloc_id = int(entry["allocation_id"])
        qty = int(entry["quantity"])
        alloc = db.get(ResourceAllocation, alloc_id)
        if not alloc or alloc.reservation_status in {"delivered", "released", "cancelled"}:
            continue
        release_qty = min(qty, alloc.allocated_quantity - alloc.delivered_quantity)
        if release_qty > 0:
            release_inventory_atomic(
                db,
                supplier_id=alloc.supplier_id,
                item_id=alloc.item_id,
                quantity=release_qty,
            )
            alloc.reservation_status = "released"
            req = db.get(SupplyRequirement, alloc.requirement_id)
            if req:
                req.allocated_quantity = max(0, req.allocated_quantity - release_qty)
                _refresh_requirement_status(req)

    if mission.vehicle_id:
        veh = db.get(Vehicle, mission.vehicle_id)
        if veh and veh.current_mission_id == mission.id:
            veh.current_mission_id = None
            if veh.status != "fault":
                veh.status = "available"

    mission.mission_status = "cancelled"
    mission.replan_reason = reason


def _reduce_item_on_staged_missions(
    db: Session,
    *,
    incident_id: int,
    supplier_id: int,
    item_id: int,
    target_reduction: int,
    reason_label: str,
) -> tuple[int, list[str]]:
    """
    Surgically trim ONLY the specified (supplier, item) from staged ('planned', 'assigned')
    missions, preserving unrelated commodity lines on bundled missions.
    """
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

    for m in staged:
        if reduced_total >= target_reduction:
            break
        supplies = list(m.allocated_supplies or [])
        if not any(int(e.get("item_id", -1)) == item_id for e in supplies):
            continue

        new_supplies: list[dict[str, Any]] = []
        mission_modified = False
        for entry in supplies:
            if int(entry.get("item_id", -1)) != item_id or reduced_total >= target_reduction:
                new_supplies.append(entry)
                continue

            entry_qty = int(entry["quantity"])
            take_trim = min(entry_qty, target_reduction - reduced_total)
            if take_trim <= 0:
                new_supplies.append(entry)
                continue

            alloc_id = int(entry["allocation_id"])
            alloc = db.get(ResourceAllocation, alloc_id)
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
                    _refresh_requirement_status(req)

            reduced_total += take_trim
            mission_modified = True
            rem_line_qty = entry_qty - take_trim
            if rem_line_qty > 0:
                unit_w = float(entry["weight_kg"]) / max(1, entry_qty)
                updated_entry = dict(entry)
                updated_entry["quantity"] = rem_line_qty
                updated_entry["weight_kg"] = round(rem_line_qty * unit_w, 2)
                new_supplies.append(updated_entry)

        if mission_modified:
            touched_mission_codes.append(m.mission_code)
            m.allocated_supplies = new_supplies
            m.total_weight_kg = round(sum(float(e["weight_kg"]) for e in new_supplies), 2)
            if not new_supplies:
                m.mission_status = "cancelled"
                m.replan_reason = f"{reason_label}; all cargo lines removed."
                if m.vehicle_id:
                    veh = db.get(Vehicle, m.vehicle_id)
                    if veh and veh.current_mission_id == m.id:
                        veh.current_mission_id = None
                        if veh.status != "fault":
                            veh.status = "available"
            else:
                m.replan_reason = f"{reason_label}; reduced affected item only, unrelated cargo preserved."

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
    return list(
        db.scalars(
            select(RoadEdge).where(RoadEdge.code.in_([base_code, f"{base_code}-REV"]))
        ).all()
    )


def inject_disruption_and_replan(
    db: Session,
    *,
    incident_id: int,
    event_type: str,
    payload: dict[str, Any],
    idempotency_key: str | None = None,
    auto_replan: bool = True,
) -> dict[str, Any]:
    """
    Record an operational disruption event with idempotency protection, capture a
    pre-disruption baseline for accurate plan comparison, mutate only impacted
    entities, and execute surgical adaptive replanning.
    """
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

    pre_event_missions = _serialize_missions_for_snapshot(db, incident_id)
    old_version = max(1, get_next_plan_version(db, incident_id) - 1)
    new_version = old_version + 1
    replan_notes: list[str] = []
    affected_mission_codes: list[str] = []
    inventory_discrepancy: dict[str, Any] | None = None

    if event_type == "bridge_closure":
        edges = _find_edge_pair(db, payload.get("edge_id"), payload.get("edge_code"))
        reason = payload.get("reason", "Bridge closed due to floodwater")
        closed_ids = {e.id for e in edges}
        for e in edges:
            e.is_closed = True
            e.closure_reason = reason
            e.condition_status = "closed_confirmed"
            e.hazard_level = "critical"
            e.source = "simulated_event"
        db.flush()
        replan_notes.append(f"Closed road segment(s) {[e.code for e in edges]}: {reason}")

        if auto_replan:
            mode_graphs = build_all_mode_graphs(db, modes=("road", "waterway"))
            _reroute_affected_missions(
                db,
                incident_id=incident_id,
                affected_edge_ids=closed_ids,
                new_version=new_version,
                mode_graphs=mode_graphs,
                trigger_edge_code=edges[0].code,
                replan_reason=f"Bridge/road closure on {edges[0].code}; rerouted to open alternative corridor.",
                selection_prefix="Rerouted around closure",
                cancel_reason=f"Route severed by closure on {edges[0].code}; releasing reservation for re-sourcing.",
                replan_notes=replan_notes,
                affected_mission_codes=affected_mission_codes,
            )

    elif event_type == "hazard_change":
        edges = _find_edge_pair(db, payload.get("edge_id"), payload.get("edge_code"))
        for e in edges:
            e.hazard_level = payload["hazard_level"]
            e.hazard_type = payload.get("hazard_type", e.hazard_type)
            e.weather_caution_factor = payload.get("weather_caution_factor", e.weather_caution_factor)
            e.is_closed = bool(payload.get("is_closed", False))
            e.condition_status = "closed_confirmed" if e.is_closed else "caution_reported"
            e.source = "simulated_event"
        db.flush()
        edge_ids = {e.id for e in edges}
        replan_notes.append(f"Updated hazard on {[e.code for e in edges]} to '{payload['hazard_level']}'")
        if auto_replan:
            mode_graphs = build_all_mode_graphs(db, modes=("road", "waterway"))
            _reroute_affected_missions(
                db,
                incident_id=incident_id,
                affected_edge_ids=edge_ids,
                new_version=new_version,
                mode_graphs=mode_graphs,
                trigger_edge_code=edges[0].code,
                replan_reason=f"Hazard changed on {edges[0].code}.",
                selection_prefix="Re-evaluated due to hazard update",
                cancel_reason="Route became impassable due to critical hazard.",
                replan_notes=replan_notes,
                affected_mission_codes=affected_mission_codes,
            )

    elif event_type == "vehicle_breakdown":
        veh = (
            db.get(Vehicle, payload["vehicle_id"])
            if payload.get("vehicle_id")
            else db.scalar(select(Vehicle).where(Vehicle.registration_code == payload.get("registration_code")))
        )
        if not veh:
            raise ValueError("Target vehicle not found")

        reason = payload.get("reason", "Mechanical breakdown")
        prev_mission_id = veh.current_mission_id
        veh.status = "fault"
        veh.current_mission_id = None
        veh.data_source = "simulated_event"
        replan_notes.append(f"Vehicle {veh.registration_code} marked FAULT: {reason}")

        if prev_mission_id and auto_replan:
            m = db.get(DeliveryMission, prev_mission_id)
            if m and m.mission_status in ACTIVE_MISSION_STATUSES:
                affected_mission_codes.append(m.mission_code)
                m.vehicle_id = None
                m.mission_status = "replanning_required"
                m.replan_reason = f"Assigned vehicle {veh.registration_code} suffered fault: {reason}"
                m.plan_version = new_version

                sup = db.get(Supplier, m.origin_supplier_id)
                rc = db.get(ReliefCentre, m.destination_centre_id)
                candidates = list(
                    db.scalars(
                        select(Vehicle).where(Vehicle.status == "available", Vehicle.current_mission_id.is_(None))
                    ).all()
                )
                mode_graphs = build_all_mode_graphs(db, modes=("road", "waterway"))
                reassigned = False
                now = datetime.now(timezone.utc)
                for cand in candidates:
                    if sup and rc:
                        ok, routes, _ = validate_vehicle_for_trip(
                            db, cand, sup, rc, m.allocated_supplies or [], mode_graphs=mode_graphs
                        )
                        if ok and routes:
                            best = routes[0]
                            m.vehicle_id = cand.id
                            m.mission_status = "rerouted"
                            # Replacement dispatches from origin supplier -> reset progress & coordinates
                            m.progress_pct = 0.0
                            m.current_lat = sup.latitude
                            m.current_lon = sup.longitude
                            m.estimated_departure = now + timedelta(minutes=10)
                            m.estimated_arrival = now + timedelta(minutes=10 + best.estimated_travel_time_min)
                            _apply_routes_to_mission(
                                m,
                                routes,
                                selection_reason=f"Reassigned to {cand.registration_code} from {sup.code} after {veh.registration_code} breakdown.",
                                replan_reason=f"Replaced faulted vehicle {veh.registration_code} with {cand.registration_code} (origin dispatch).",
                                new_plan_version=new_version,
                            )
                            cand.status = "assigned"
                            cand.current_mission_id = m.id
                            cand.current_lat = sup.latitude
                            cand.current_lon = sup.longitude
                            cand.current_node_id = sup.road_node_id
                            reassigned = True
                            replan_notes.append(f"Reassigned mission {m.mission_code} to replacement vehicle {cand.registration_code}")
                            break
                if not reassigned:
                    _cancel_mission_and_release_stock(
                        db, m, reason=f"No single replacement vehicle available for {m.mission_code}; releasing stock for split re-allocation."
                    )
                    replan_notes.append(f"No single replacement vehicle fit {m.mission_code}; released stock for re-planning.")

    elif event_type == "demand_increase":
        req = None
        if payload.get("requirement_id"):
            req = db.get(SupplyRequirement, payload["requirement_id"])
        else:
            rc = db.scalar(select(ReliefCentre).where(ReliefCentre.code == payload.get("relief_centre_code")))
            item = db.scalar(select(SupplyItem).where(SupplyItem.code == payload.get("item_code")))
            if rc and item:
                req = db.scalar(
                    select(SupplyRequirement).where(
                        SupplyRequirement.incident_id == incident_id,
                        SupplyRequirement.relief_centre_id == rc.id,
                        SupplyRequirement.item_id == item.id,
                    )
                )
        if not req:
            raise ValueError("Target supply requirement not found")

        add_qty = int(payload["additional_quantity"])
        req.required_quantity += add_qty
        _refresh_requirement_status(req)
        replan_notes.append(f"Increased requirement #{req.id} by +{add_qty} units ({payload.get('reason', '')})")

    elif event_type == "stock_reduction":
        sup = (
            db.get(Supplier, payload["supplier_id"])
            if payload.get("supplier_id")
            else db.scalar(select(Supplier).where(Supplier.code == payload.get("supplier_code")))
        )
        item = db.scalar(select(SupplyItem).where(SupplyItem.code == payload.get("item_code")))
        if not sup or not item:
            raise ValueError("Supplier or SupplyItem not found")
        inv = db.scalar(
            select(Inventory).where(Inventory.supplier_id == sup.id, Inventory.item_id == item.id)
        )
        if not inv:
            raise ValueError("Inventory record not found")

        new_total = int(payload["new_total_stock"])
        if new_total < inv.reserved_stock:
            deficit = inv.reserved_stock - new_total
            trimmed_qty, touched = _reduce_item_on_staged_missions(
                db,
                incident_id=incident_id,
                supplier_id=sup.id,
                item_id=item.id,
                target_reduction=deficit,
                reason_label=f"Supplier {sup.code} {item.code} stock reduced to {new_total}",
            )
            affected_mission_codes.extend(touched)
            db.refresh(inv)
            if trimmed_qty > 0:
                replan_notes.append(
                    f"Surgically reduced {trimmed_qty} staged {item.code} unit(s) across {touched}; unrelated commodities preserved."
                )

        if new_total < inv.reserved_stock:
            shortfall_gap = inv.reserved_stock - new_total
            inv.total_stock = inv.reserved_stock
            inv.available_stock = 0
            inventory_discrepancy = {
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
            replan_notes.append(inventory_discrepancy["message"])
            evt.payload = {**evt.payload, "inventory_discrepancy": inventory_discrepancy}
        else:
            inv.total_stock = new_total
            inv.available_stock = inv.total_stock - inv.reserved_stock
            replan_notes.append(
                f"Adjusted {sup.code} {item.code} total stock to {inv.total_stock} (available {inv.available_stock})."
            )
        inv.data_source = "simulated_event"

    else:
        raise ValueError(f"Unsupported event_type '{event_type}'")

    alloc_summary = None
    fleet_result = None
    if auto_replan:
        incident.status = "replanning"
        recompute_incident_priorities(db, incident_id)
        alloc_summary = run_priority_equity_allocation(db, incident_id, plan_version=new_version)
        fleet_result = plan_and_assign_missions(db, incident_id, plan_version=new_version)
        incident.status = "active_response"

    summary_text = "; ".join(replan_notes) if replan_notes else f"Processed {event_type}"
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
                "affected_missions": affected_mission_codes,
                "inventory_discrepancy": inventory_discrepancy,
            },
            reason=summary_text,
        )
    )
    db.flush()

    comparison = compare_plan_snapshots(db, incident_id, old_version=old_version, new_version=new_version)
    return {
        "duplicate_ignored": False,
        "event_id": evt.id,
        "plan_version": new_version,
        "affected_missions": affected_mission_codes,
        "notes": replan_notes,
        "inventory_discrepancy": inventory_discrepancy,
        "newly_allocated": alloc_summary.total_newly_allocated if alloc_summary else 0,
        "newly_created_missions": fleet_result.missions_created if fleet_result else [],
        "unmet_requirements": alloc_summary.unmet_requirements if alloc_summary else [],
        "comparison": comparison,
    }
