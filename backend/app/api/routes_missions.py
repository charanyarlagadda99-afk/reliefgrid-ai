from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import (
    DbSession,
    IncidentIdQuery,
    OperatorIdentity,
    coordinator,
    get_incident_or_default,
)
from app.engine.replanning import (
    advance_fleet_simulation,
    confirm_mission_delivery,
    dispatch_all_assigned_missions,
    dispatch_mission,
)
from app.models import DeliveryMission, ReliefCentre, Supplier, Vehicle
from app.schemas import (
    BridgeClosureRequest,
    DeliveryConfirmRequest,
    DemandIncreaseRequest,
    HazardChangeRequest,
    SimulationAdvanceRequest,
    StockReductionRequest,
    VehicleFailureRequest,
)
from app.ws import ws_manager

router = APIRouter(tags=["missions"])


@router.get("/vehicles")
def list_vehicles(db: DbSession) -> list[dict[str, Any]]:
    vehs = db.scalars(select(Vehicle).order_by(Vehicle.id.asc())).all()
    return [
        {
            "id": v.id,
            "registration_code": v.registration_code,
            "name": v.name,
            "vehicle_type": v.vehicle_type,
            "capacity_kg": v.capacity_kg,
            "supported_categories": v.supported_categories,
            "speed_kmh": v.speed_kmh,
            "current_lat": v.current_lat,
            "current_lon": v.current_lon,
            "current_node_id": v.current_node_id,
            "status": v.status,
            "current_mission_id": v.current_mission_id,
            "data_source": v.data_source,
            "verification_status": v.verification_status,
        }
        for v in vehs
    ]


@router.get("/missions")
def list_missions(db: DbSession, incident_id: IncidentIdQuery = None) -> list[dict[str, Any]]:
    inc = get_incident_or_default(db, incident_id)
    missions = db.scalars(
        select(DeliveryMission).where(DeliveryMission.incident_id == inc.id).order_by(DeliveryMission.id.desc())
    ).all()
    vehs = {v.id: v for v in db.scalars(select(Vehicle)).all()}
    sups = {s.id: s for s in db.scalars(select(Supplier)).all()}
    centres = {c.id: c for c in db.scalars(select(ReliefCentre)).all()}
    return [
        {
            "id": m.id,
            "mission_code": m.mission_code,
            "incident_id": m.incident_id,
            "vehicle_id": m.vehicle_id,
            "vehicle_registration": vehs[m.vehicle_id].registration_code if m.vehicle_id and m.vehicle_id in vehs else None,
            "vehicle_name": vehs[m.vehicle_id].name if m.vehicle_id and m.vehicle_id in vehs else None,
            "origin_supplier_id": m.origin_supplier_id,
            "origin_supplier_code": sups[m.origin_supplier_id].code,
            "origin_supplier_name": sups[m.origin_supplier_id].name,
            "destination_centre_id": m.destination_centre_id,
            "destination_centre_code": centres[m.destination_centre_id].code,
            "destination_centre_name": centres[m.destination_centre_id].name,
            "allocated_supplies": m.allocated_supplies,
            "total_weight_kg": m.total_weight_kg,
            "route_node_ids": m.route_node_ids,
            "route_edge_ids": m.route_edge_ids,
            "route_coordinates": m.route_coordinates,
            "alternative_routes": m.alternative_routes,
            "estimated_distance_km": m.estimated_distance_km,
            "estimated_travel_time_min": m.estimated_travel_time_min,
            "route_risk_score": m.route_risk_score,
            "route_risk_summary": m.route_risk_summary,
            "route_selection_reason": m.route_selection_reason,
            "estimated_departure": m.estimated_departure.isoformat() if m.estimated_departure else None,
            "estimated_arrival": m.estimated_arrival.isoformat() if m.estimated_arrival else None,
            "actual_delivery_time": m.actual_delivery_time.isoformat() if m.actual_delivery_time else None,
            "progress_pct": m.progress_pct,
            "current_lat": m.current_lat,
            "current_lon": m.current_lon,
            "mission_status": m.mission_status,
            "plan_version": m.plan_version,
            "replan_reason": m.replan_reason,
            "is_simulated": m.is_simulated,
            "data_source": m.data_source,
            "verification_status": m.verification_status,
        }
        for m in missions
    ]


@router.post("/missions/dispatch-all")
async def dispatch_all(
    db: DbSession,
    _operator: OperatorIdentity,
    incident_id: IncidentIdQuery = None,
) -> dict[str, Any]:
    inc = get_incident_or_default(db, incident_id)
    dispatched = dispatch_all_assigned_missions(db, inc.id)
    db.commit()
    await ws_manager.broadcast("missions_dispatched", {"incident_id": inc.id, "count": len(dispatched)})
    return {
        "dispatched_count": len(dispatched),
        "mission_codes": [m.mission_code for m in dispatched],
        "is_simulated": True,
    }


@router.post("/missions/{mission_id}/dispatch")
async def dispatch_single_mission(
    mission_id: int,
    db: DbSession,
    _operator: OperatorIdentity,
) -> dict[str, Any]:
    try:
        m = dispatch_mission(db, mission_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit()
    await ws_manager.broadcast("missions_dispatched", {"mission_id": m.id})
    return {"mission_id": m.id, "mission_code": m.mission_code, "status": m.mission_status, "is_simulated": True}


@router.post("/simulation/advance")
async def advance_simulation(
    db: DbSession,
    _operator: OperatorIdentity,
    body: SimulationAdvanceRequest | None = None,
    incident_id: IncidentIdQuery = None,
) -> dict[str, Any]:
    req_body = body or SimulationAdvanceRequest()
    inc = get_incident_or_default(db, incident_id)
    updated = advance_fleet_simulation(db, inc.id, progress_increment_pct=req_body.progress_increment_pct)
    db.commit()
    await ws_manager.broadcast("simulation_tick", {"incident_id": inc.id, "updated_count": len(updated)})
    return {
        "updated_count": len(updated),
        "missions": [
            {"mission_code": m.mission_code, "status": m.mission_status, "progress_pct": m.progress_pct}
            for m in updated
        ],
        "is_simulated": True,
    }


@router.post("/missions/{mission_id}/confirm-delivery")
async def confirm_delivery_endpoint(
    mission_id: int,
    db: DbSession,
    _operator: OperatorIdentity,
    body: DeliveryConfirmRequest | None = None,
) -> dict[str, Any]:
    req_body = body or DeliveryConfirmRequest()
    try:
        m = confirm_mission_delivery(
            db,
            mission_id,
            delivered_quantities=req_body.delivered_quantities,
            notes=req_body.notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit()
    await ws_manager.broadcast("delivery_confirmed", {"mission_id": m.id, "incident_id": m.incident_id})
    return {
        "mission_id": m.id,
        "mission_code": m.mission_code,
        "status": m.mission_status,
        "actual_delivery_time": m.actual_delivery_time.isoformat() if m.actual_delivery_time else None,
    }


async def _handle_disruption(
    db: DbSession,
    *,
    incident_id: int | None,
    event_type: str,
    payload: dict[str, Any],
    idempotency_key: str | None,
    auto_replan: bool,
) -> dict[str, Any]:
    inc = get_incident_or_default(db, incident_id)
    try:
        res = await run_in_threadpool(
            lambda: coordinator.run_disruption_with_agent_trace(
                db,
                incident_id=inc.id,
                event_type=event_type,
                payload=payload,
                idempotency_key=idempotency_key,
                auto_replan=auto_replan,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await ws_manager.broadcast("disruption_replanned", {"incident_id": inc.id, "event_type": event_type})
    return res


@router.post("/disruptions/bridge-closure")
async def disrupt_bridge_closure(
    body: BridgeClosureRequest,
    db: DbSession,
    _operator: OperatorIdentity,
    incident_id: IncidentIdQuery = None,
) -> dict[str, Any]:
    return await _handle_disruption(
        db,
        incident_id=incident_id,
        event_type="bridge_closure",
        payload={"edge_id": body.edge_id, "edge_code": body.edge_code or "EDG-KALI-BRIDGE", "reason": body.reason},
        idempotency_key=body.idempotency_key,
        auto_replan=body.auto_replan,
    )


@router.post("/disruptions/vehicle-failure")
async def disrupt_vehicle_failure(
    body: VehicleFailureRequest,
    db: DbSession,
    _operator: OperatorIdentity,
    incident_id: IncidentIdQuery = None,
) -> dict[str, Any]:
    return await _handle_disruption(
        db,
        incident_id=incident_id,
        event_type="vehicle_breakdown",
        payload={"vehicle_id": body.vehicle_id, "registration_code": body.registration_code, "reason": body.reason},
        idempotency_key=body.idempotency_key,
        auto_replan=body.auto_replan,
    )


@router.post("/disruptions/demand-increase")
async def disrupt_demand_increase(
    body: DemandIncreaseRequest,
    db: DbSession,
    _operator: OperatorIdentity,
    incident_id: IncidentIdQuery = None,
) -> dict[str, Any]:
    return await _handle_disruption(
        db,
        incident_id=incident_id,
        event_type="demand_increase",
        payload={
            "requirement_id": body.requirement_id,
            "relief_centre_code": body.relief_centre_code,
            "item_code": body.item_code,
            "additional_quantity": body.additional_quantity,
            "reason": body.reason,
        },
        idempotency_key=body.idempotency_key,
        auto_replan=body.auto_replan,
    )


@router.post("/disruptions/stock-reduction")
async def disrupt_stock_reduction(
    body: StockReductionRequest,
    db: DbSession,
    _operator: OperatorIdentity,
    incident_id: IncidentIdQuery = None,
) -> dict[str, Any]:
    return await _handle_disruption(
        db,
        incident_id=incident_id,
        event_type="stock_reduction",
        payload={
            "supplier_id": body.supplier_id,
            "supplier_code": body.supplier_code,
            "item_code": body.item_code,
            "new_total_stock": body.new_total_stock,
            "reason": body.reason,
        },
        idempotency_key=body.idempotency_key,
        auto_replan=body.auto_replan,
    )


@router.post("/disruptions/hazard-change")
async def disrupt_hazard_change(
    body: HazardChangeRequest,
    db: DbSession,
    _operator: OperatorIdentity,
    incident_id: IncidentIdQuery = None,
) -> dict[str, Any]:
    return await _handle_disruption(
        db,
        incident_id=incident_id,
        event_type="hazard_change",
        payload={
            "edge_id": body.edge_id,
            "edge_code": body.edge_code,
            "hazard_level": body.hazard_level,
            "hazard_type": body.hazard_type,
            "weather_caution_factor": body.weather_caution_factor,
            "is_closed": body.is_closed,
        },
        idempotency_key=body.idempotency_key,
        auto_replan=body.auto_replan,
    )
