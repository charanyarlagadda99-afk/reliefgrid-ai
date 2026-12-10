from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.engine.allocation import consume_reserved_inventory_atomic
from app.engine.priority import recompute_incident_priorities
from app.models import (
    AuditRecord,
    DeliveryMission,
    Incident,
    ReliefCentre,
    ResourceAllocation,
    SupplyRequirement,
    Vehicle,
)
from app.schemas import is_valid_mission_transition


def refresh_requirement_status(req: SupplyRequirement) -> None:
    """Recompute remaining quantity and canonical lifecycle status for a supply requirement."""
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


def dispatch_mission(db: Session, mission_id: int) -> DeliveryMission:
    """Transition an assigned mission into simulated dispatch and mobilise reservations."""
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
    """Dispatch all currently assigned missions for an incident into simulated transit."""
    missions = list(
        db.scalars(
            select(DeliveryMission).where(
                DeliveryMission.incident_id == incident_id,
                DeliveryMission.mission_status == "assigned",
            )
        ).all()
    )
    dispatched = [dispatch_mission(db, m.id) for m in missions if m.vehicle_id]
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

    segs: list[tuple[float, float, float, float, float]] = []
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
    """Advance simulated in-transit missions along active routes; all positions remain simulated."""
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
        if alloc_ids:
            for alloc in db.scalars(select(ResourceAllocation).where(ResourceAllocation.id.in_(alloc_ids))).all():
                if alloc.reservation_status == "mobilised":
                    alloc.reservation_status = "in_transit"

        updated.append(mission)

    db.flush()
    return updated


def _reconcile_delivery_line(
    db: Session,
    entry: dict[str, Any],
    delivered_quantities: dict[int, int] | None,
) -> dict[str, int] | None:
    alloc_id = int(entry["allocation_id"])
    manifested_qty = int(entry["quantity"])
    alloc = db.get(ResourceAllocation, alloc_id)
    if not alloc:
        return None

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
        refresh_requirement_status(req)

    return {"allocation_id": alloc_id, "manifested": manifested_qty, "delivered": actual_deliv, "released": unused_qty}


def confirm_mission_delivery(
    db: Session,
    mission_id: int,
    *,
    delivered_quantities: dict[int, int] | None = None,
    notes: str = "Confirmed delivered",
) -> DeliveryMission:
    """Confirm complete or partial mission delivery, reconcile stock/requirements, and release vehicle."""
    mission = db.get(DeliveryMission, mission_id)
    if not mission:
        raise ValueError(f"Mission {mission_id} not found")
    prev_status = mission.mission_status
    if prev_status in {"delivered", "cancelled", "failed"} or not is_valid_mission_transition(prev_status, "delivered"):
        raise ValueError(f"Mission in status '{prev_status}' cannot be confirmed delivered")

    deliv_summary: list[dict[str, int]] = []
    for entry in mission.allocated_supplies or []:
        line_summary = _reconcile_delivery_line(db, entry, delivered_quantities)
        if line_summary is not None:
            deliv_summary.append(line_summary)

    mission.mission_status = "delivered"
    mission.progress_pct = 100.0
    mission.actual_delivery_time = datetime.now(timezone.utc)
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
