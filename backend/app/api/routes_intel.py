from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import (
    DbSession,
    IncidentIdQuery,
    LimitQuery,
    OperatorIdentity,
    coordinator,
    get_incident_or_default,
)
from app.engine.weather import refresh_all_centre_weather
from app.models import (
    AgentExecution,
    AuditRecord,
    DeliveryMission,
    Inventory,
    OperationalEvent,
    ReliefCentre,
    Supplier,
    SupplyItem,
    SupplyRequirement,
    WeatherObservation,
)
from app.schemas import AICopilotRequest
from app.ws import ws_manager

router = APIRouter(tags=["intelligence"])


@router.get("/agents/executions")
def list_agent_executions(db: DbSession, limit: LimitQuery = 50) -> list[dict[str, Any]]:
    execs = db.scalars(select(AgentExecution).order_by(AgentExecution.id.desc()).limit(limit)).all()
    return [
        {
            "id": e.id,
            "agent_id": e.agent_id,
            "agent_name": e.agent_name,
            "task_id": e.task_id,
            "triggering_event_id": e.triggering_event_id,
            "task_type": e.task_type,
            "input_payload": e.input_payload,
            "output_payload": e.output_payload,
            "prompt_version": e.prompt_version,
            "model_used": e.model_used,
            "fallback_used": e.fallback_used,
            "tool_calls": e.tool_calls,
            "validation_status": e.validation_status,
            "final_status": e.final_status,
            "decision_summary": e.decision_summary,
            "state_changes": e.state_changes,
            "error_message": e.error_message,
            "started_at": e.started_at.isoformat(),
            "completed_at": e.completed_at.isoformat() if e.completed_at else None,
            "duration_ms": e.duration_ms,
        }
        for e in execs
    ]


@router.post("/agents/copilot")
async def run_agent_copilot(
    body: AICopilotRequest,
    db: DbSession,
    _operator: OperatorIdentity,
) -> dict[str, Any]:
    try:
        res = await run_in_threadpool(
            lambda: coordinator.run_copilot_query(db, body.prompt, incident_id=body.incident_id)
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await ws_manager.broadcast("agent_execution_recorded", {"execution_id": res["execution_id"]})
    return res


@router.get("/events")
def list_events(
    db: DbSession,
    limit: LimitQuery = 50,
    since_id: Annotated[int | None, Query(ge=0)] = None,
) -> list[dict[str, Any]]:
    stmt = select(OperationalEvent)
    if since_id is not None:
        stmt = stmt.where(OperationalEvent.id > since_id).order_by(OperationalEvent.id.asc()).limit(limit)
    else:
        stmt = stmt.order_by(OperationalEvent.id.desc()).limit(limit)
    events = db.scalars(stmt).all()
    return [
        {
            "id": ev.id,
            "event_type": ev.event_type,
            "entity_type": ev.entity_type,
            "entity_id": ev.entity_id,
            "payload": ev.payload,
            "source": ev.source,
            "idempotency_key": ev.idempotency_key,
            "processing_status": ev.processing_status,
            "error_message": ev.error_message,
            "created_at": ev.created_at.isoformat(),
            "processed_at": ev.processed_at.isoformat() if ev.processed_at else None,
        }
        for ev in events
    ]


@router.get("/audit-records")
def list_audit_records(db: DbSession, limit: LimitQuery = 60) -> list[dict[str, Any]]:
    recs = db.scalars(select(AuditRecord).order_by(AuditRecord.id.desc()).limit(limit)).all()
    return [
        {
            "id": r.id,
            "actor_type": r.actor_type,
            "actor_id": r.actor_id,
            "action": r.action,
            "entity_type": r.entity_type,
            "entity_id": r.entity_id,
            "previous_state": r.previous_state,
            "new_state": r.new_state,
            "reason": r.reason,
            "timestamp": r.timestamp.isoformat(),
        }
        for r in recs
    ]


@router.get("/weather")
def list_weather(db: DbSession) -> list[dict[str, Any]]:
    obs = db.scalars(select(WeatherObservation).order_by(WeatherObservation.id.desc()).limit(24)).all()
    return [
        {
            "id": w.id,
            "location_name": w.location_name,
            "latitude": w.latitude,
            "longitude": w.longitude,
            "temperature_c": w.temperature_c,
            "precipitation_mm": w.precipitation_mm,
            "wind_speed_kmh": w.wind_speed_kmh,
            "weather_code": w.weather_code,
            "weather_summary": w.weather_summary,
            "hazard_advisory_level": w.hazard_advisory_level,
            "is_forecast": w.is_forecast,
            "observation_time": w.observation_time.isoformat(),
            "retrieved_at": w.retrieved_at.isoformat(),
            "source": w.source,
            "data_status": w.data_status,
        }
        for w in obs
    ]


@router.post("/weather/refresh")
async def refresh_weather(db: DbSession, _operator: OperatorIdentity) -> list[dict[str, Any]]:
    def _refresh() -> list[dict[str, Any]]:
        data = refresh_all_centre_weather(db, force_refresh=True)
        db.commit()
        return data

    return await run_in_threadpool(_refresh)


@router.get("/analytics")
def get_analytics(db: DbSession, incident_id: IncidentIdQuery = None) -> dict[str, Any]:
    inc = get_incident_or_default(db, incident_id)
    reqs = list(db.scalars(select(SupplyRequirement).where(SupplyRequirement.incident_id == inc.id)).all())
    centres = {c.id: c for c in db.scalars(select(ReliefCentre)).all()}
    items = {i.id: i for i in db.scalars(select(SupplyItem)).all()}
    invs = list(db.scalars(select(Inventory)).all())
    sups = {s.id: s for s in db.scalars(select(Supplier)).all()}
    missions = list(db.scalars(select(DeliveryMission).where(DeliveryMission.incident_id == inc.id)).all())
    execs = list(db.scalars(select(AgentExecution)).all())

    by_centre: dict[str, dict[str, Any]] = {}
    by_item: dict[str, dict[str, Any]] = {}
    for r in reqs:
        c = centres[r.relief_centre_id]
        it = items[r.item_id]
        unmet = max(0, r.required_quantity - r.delivered_quantity - r.allocated_quantity)

        c_entry = by_centre.setdefault(
            c.code, {"name": c.name, "code": c.code, "required": 0, "allocated": 0, "delivered": 0, "unmet": 0}
        )
        c_entry["required"] += r.required_quantity
        c_entry["allocated"] += r.allocated_quantity
        c_entry["delivered"] += r.delivered_quantity
        c_entry["unmet"] += unmet

        i_entry = by_item.setdefault(
            it.code, {"name": it.name, "code": it.code, "required": 0, "allocated": 0, "delivered": 0, "unmet": 0}
        )
        i_entry["required"] += r.required_quantity
        i_entry["allocated"] += r.allocated_quantity
        i_entry["delivered"] += r.delivered_quantity
        i_entry["unmet"] += unmet

    inv_by_supplier: dict[str, dict[str, Any]] = {}
    for inv in invs:
        s = sups[inv.supplier_id]
        s_entry = inv_by_supplier.setdefault(
            s.code, {"code": s.code, "name": s.name, "total": 0, "reserved": 0, "available": 0}
        )
        s_entry["total"] += inv.total_stock
        s_entry["reserved"] += inv.reserved_stock
        s_entry["available"] += inv.available_stock

    mission_status_counts: dict[str, int] = {}
    for m in missions:
        mission_status_counts[m.mission_status] = mission_status_counts.get(m.mission_status, 0) + 1

    agent_stats: dict[str, dict[str, Any]] = {}
    for e in execs:
        st = agent_stats.setdefault(
            e.agent_name, {"agent_name": e.agent_name, "runs": 0, "fallbacks": 0, "avg_duration_ms": 0, "total_ms": 0}
        )
        st["runs"] += 1
        st["fallbacks"] += 1 if e.fallback_used else 0
        st["total_ms"] += e.duration_ms
        st["avg_duration_ms"] = round(st["total_ms"] / st["runs"], 1)

    return {
        "incident_id": inc.id,
        "fulfilment_by_centre": list(by_centre.values()),
        "fulfilment_by_item": list(by_item.values()),
        "inventory_by_supplier": list(inv_by_supplier.values()),
        "mission_status_breakdown": [{"status": k, "count": v} for k, v in mission_status_counts.items()],
        "agent_execution_stats": list(agent_stats.values()),
    }
