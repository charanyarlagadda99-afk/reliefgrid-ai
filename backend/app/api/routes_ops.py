from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import (
    AdminIdentity,
    DbSession,
    IncidentIdQuery,
    OperatorIdentity,
    coordinator,
    get_incident_or_default,
    semantic_matcher,
    translation_service,
)
from app.config import get_settings
from app.engine.allocation import InsufficientInventoryError
from app.engine.priority import recompute_incident_priorities
from app.engine.replanning import compare_plan_snapshots
from app.models import (
    AgentExecution,
    AuditRecord,
    DeliveryMission,
    Incident,
    Inventory,
    MissionPlanSnapshot,
    OperationalEvent,
    ReliefCentre,
    RoadEdge,
    SupplyItem,
    SupplyRequirement,
    Vehicle,
)
from app.schemas import IncidentCreateRequest, NaturalLanguageReportRequest, ParseReportResponse
from app.seed import seed_demo_scenario
from app.ws import ws_manager

router = APIRouter(tags=["operations"])


@router.get("/health")
def health_check(db: DbSession) -> dict[str, Any]:
    settings = get_settings()
    inc_count = db.scalar(select(func.count(Incident.id))) or 0
    is_sqlite = str(db.get_bind().url).startswith("sqlite")
    is_vercel = os.environ.get("VERCEL") == "1" or bool(os.environ.get("VERCEL_ENV"))
    return {
        "status": "ok",
        "service": settings.app_name,
        "environment": settings.app_env,
        "database_connected": True,
        "database_backend": "sqlite" if is_sqlite else "postgresql",
        "serverless_mode": is_vercel,
        "realtime_transport": "event_cursor_polling_fallback" if is_vercel else "websocket_and_event_cursor_sync",
        "incidents_loaded": int(inc_count),
        "security": {
            "auth_enforced": settings.auth_enforced,
            "read_only_mode": settings.read_only_mode,
            "operator_auth_enabled": settings.operator_auth_configured,
            "session_login_enabled": settings.has_session_auth,
            "ai_rate_limit_per_minute": settings.ai_rate_limit_per_minute,
            "rate_limiter_scope": "shared_database_fixed_window",
        },
        "gemini": {
            "configured": settings.gemini_configured,
            "model": settings.gemini_model if settings.gemini_configured else "deterministic-fallback",
            "fallback_model": settings.gemini_fallback_model if settings.gemini_configured else None,
            "embedding_model": settings.gemini_embedding_model if settings.gemini_configured else "lexical-fallback",
            "fallback_mode_active": not settings.gemini_configured,
        },
        "google_services": {
            "gemini_developer_api": settings.gemini_configured,
            "gemini_embeddings": settings.gemini_configured,
            "cloud_translation_rest": settings.translate_configured,
            "cloud_logging_json_format": settings.google_cloud_logging_format,
            "cloud_logging_live_ingested": False,
            "cloud_project_configured": bool(settings.google_cloud_project.strip()),
        },
        "simulation_disclaimer": "All dispatch and vehicle tracking in this demo operates in explicit simulation mode.",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.post("/demo/reset")
async def reset_demo_scenario(
    db: DbSession,
    _admin: AdminIdentity,
    auto_coordinate: Annotated[bool, Query()] = True,
) -> dict[str, Any]:
    def _reset_and_coordinate() -> tuple[dict[str, Any], dict[str, Any] | None]:
        seed_info = seed_demo_scenario(db, reset=True)
        coord_result = (
            coordinator.run_full_coordination_pipeline(db, seed_info["incident_id"])
            if auto_coordinate
            else None
        )
        return seed_info, coord_result

    seed_info, coord_result = await run_in_threadpool(_reset_and_coordinate)
    await ws_manager.broadcast("demo_reset", {"incident_id": seed_info["incident_id"]})
    return {
        "status": "reset_complete",
        "seed": seed_info,
        "coordination": coord_result,
    }


@router.get("/dashboard")
def get_dashboard(db: DbSession, incident_id: IncidentIdQuery = None) -> dict[str, Any]:
    inc = get_incident_or_default(db, incident_id)
    reqs = list(db.scalars(select(SupplyRequirement).where(SupplyRequirement.incident_id == inc.id)).all())
    missions = list(db.scalars(select(DeliveryMission).where(DeliveryMission.incident_id == inc.id)).all())
    vehicles = list(db.scalars(select(Vehicle)).all())
    edges = list(db.scalars(select(RoadEdge)).all())
    invs = list(db.scalars(select(Inventory)).all())
    execs = list(db.scalars(select(AgentExecution).order_by(AgentExecution.id.desc()).limit(8)).all())
    events = list(db.scalars(select(OperationalEvent).order_by(OperationalEvent.id.desc()).limit(8)).all())
    snaps = list(
        db.scalars(
            select(MissionPlanSnapshot)
            .where(MissionPlanSnapshot.incident_id == inc.id)
            .order_by(MissionPlanSnapshot.plan_version.desc())
        ).all()
    )

    total_required = sum(r.required_quantity for r in reqs)
    total_allocated = sum(r.allocated_quantity for r in reqs)
    total_delivered = sum(r.delivered_quantity for r in reqs)
    total_unmet = sum(max(0, r.required_quantity - r.delivered_quantity - r.allocated_quantity) for r in reqs)

    return {
        "incident": {
            "id": inc.id,
            "incident_code": inc.incident_code,
            "name": inc.name,
            "incident_type": inc.incident_type,
            "severity": inc.severity,
            "status": inc.status,
            "geographical_area": inc.geographical_area,
            "data_source": inc.data_source,
            "verification_status": inc.verification_status,
        },
        "kpis": {
            "total_required_units": total_required,
            "currently_allocated_units": total_allocated,
            "delivered_units": total_delivered,
            "unmet_units": total_unmet,
            "fulfilment_pct": round((total_delivered / total_required) * 100.0, 1) if total_required else 0.0,
            "coverage_pct": round(((total_allocated + total_delivered) / total_required) * 100.0, 1) if total_required else 0.0,
            "active_missions": sum(
                1
                for m in missions
                if m.mission_status in {"planned", "assigned", "dispatched", "en_route", "delayed", "rerouted", "replanning_required"}
            ),
            "delivered_missions": sum(1 for m in missions if m.mission_status == "delivered"),
            "vehicles_available": sum(1 for v in vehicles if v.status == "available"),
            "vehicles_fault": sum(1 for v in vehicles if v.status == "fault"),
            "vehicles_total": len(vehicles),
            "closed_road_segments": len({e.code[:-4] if e.code.endswith("-REV") else e.code for e in edges if e.is_closed}),
            "inventory_total_units": sum(i.total_stock for i in invs),
            "inventory_reserved_units": sum(i.reserved_stock for i in invs),
            "inventory_available_units": sum(i.available_stock for i in invs),
            "latest_plan_version": snaps[0].plan_version if snaps else 0,
        },
        "recent_executions": [
            {
                "id": e.id,
                "agent_name": e.agent_name,
                "task_type": e.task_type,
                "model_used": e.model_used,
                "fallback_used": e.fallback_used,
                "final_status": e.final_status,
                "decision_summary": e.decision_summary,
                "duration_ms": e.duration_ms,
                "started_at": e.started_at.isoformat(),
            }
            for e in execs
        ],
        "recent_events": [
            {
                "id": ev.id,
                "event_type": ev.event_type,
                "source": ev.source,
                "processing_status": ev.processing_status,
                "payload": ev.payload,
                "created_at": ev.created_at.isoformat(),
            }
            for ev in events
        ],
    }


@router.get("/incidents")
def list_incidents(db: DbSession) -> list[dict[str, Any]]:
    incidents = db.scalars(select(Incident).order_by(Incident.id.desc())).all()
    centres = {c.id: c for c in db.scalars(select(ReliefCentre)).all()}
    items = {i.id: i for i in db.scalars(select(SupplyItem)).all()}
    all_reqs = db.scalars(select(SupplyRequirement).order_by(SupplyRequirement.priority_score.desc())).all()
    reqs_by_incident: dict[int, list[SupplyRequirement]] = {}
    for r in all_reqs:
        reqs_by_incident.setdefault(r.incident_id, []).append(r)

    out = []
    for inc in incidents:
        reqs = reqs_by_incident.get(inc.id, [])
        out.append(
            {
                "id": inc.id,
                "incident_code": inc.incident_code,
                "name": inc.name,
                "incident_type": inc.incident_type,
                "severity": inc.severity,
                "description": inc.description,
                "geographical_area": inc.geographical_area,
                "center_lat": inc.center_lat,
                "center_lon": inc.center_lon,
                "status": inc.status,
                "data_source": inc.data_source,
                "verification_status": inc.verification_status,
                "created_at": inc.created_at.isoformat(),
                "requirements": [
                    {
                        "id": r.id,
                        "relief_centre_id": r.relief_centre_id,
                        "relief_centre_code": centres[r.relief_centre_id].code,
                        "relief_centre_name": centres[r.relief_centre_id].name,
                        "item_id": r.item_id,
                        "item_code": items[r.item_id].code,
                        "item_name": items[r.item_id].name,
                        "required_quantity": r.required_quantity,
                        "allocated_quantity": r.allocated_quantity,
                        "delivered_quantity": r.delivered_quantity,
                        "remaining_quantity": r.remaining_quantity,
                        "unallocated_quantity": max(0, r.required_quantity - r.delivered_quantity - r.allocated_quantity),
                        "priority_score": r.priority_score,
                        "priority_breakdown": r.priority_breakdown,
                        "unit": r.unit,
                        "status": r.status,
                        "data_source": r.data_source,
                        "verification_status": r.verification_status,
                    }
                    for r in reqs
                ],
            }
        )
    return out


@router.post("/incidents")
async def create_incident(
    req: IncidentCreateRequest,
    db: DbSession,
    operator: OperatorIdentity,
) -> dict[str, Any]:
    inc = Incident(
        incident_code=f"INC-{uuid.uuid4().hex[:8].upper()}",
        name=req.name,
        incident_type=req.incident_type,
        severity=req.severity,
        description=req.description,
        geographical_area=req.geographical_area,
        center_lat=req.center_lat,
        center_lon=req.center_lon,
        status="detected",
        data_source=req.data_source.value,
        verification_status="unverified",
    )
    db.add(inc)
    db.flush()

    now = datetime.now(timezone.utc)
    for item_req in req.requirements:
        centre = db.get(ReliefCentre, item_req.relief_centre_id)
        item = db.get(SupplyItem, item_req.item_id)
        if not centre or not item:
            raise HTTPException(status_code=400, detail="Invalid relief_centre_id or item_id")
        db.add(
            SupplyRequirement(
                incident_id=inc.id,
                relief_centre_id=centre.id,
                item_id=item.id,
                required_quantity=item_req.required_quantity,
                allocated_quantity=0,
                delivered_quantity=0,
                remaining_quantity=item_req.required_quantity,
                unit=item.unit,
                required_by_time=now + timedelta(hours=item_req.required_by_hours),
                waiting_since=now,
                status="pending",
                data_source=req.data_source.value,
                verification_status="unverified",
            )
        )

    db.flush()
    recompute_incident_priorities(db, inc.id)
    db.add(
        AuditRecord(
            actor_type="user",
            actor_id=operator,
            action="create_incident",
            entity_type="incident",
            entity_id=inc.id,
            previous_state={},
            new_state={"incident_code": inc.incident_code, "requirements_count": len(req.requirements)},
            reason="Created incident via API",
        )
    )
    db.commit()
    await ws_manager.broadcast("incident_created", {"incident_id": inc.id})
    return {"id": inc.id, "incident_code": inc.incident_code, "status": inc.status}


def _create_incident_from_parsed(
    db: DbSession,
    req: NaturalLanguageReportRequest,
    parsed: Any,
    centres: list[ReliefCentre],
    target_default: ReliefCentre | None,
) -> int:
    center_lat = req.confirmed_lat if req.confirmed_lat is not None else target_default.latitude  # type: ignore[union-attr]
    center_lon = req.confirmed_lon if req.confirmed_lon is not None else target_default.longitude  # type: ignore[union-attr]
    items = {i.code: i for i in db.scalars(select(SupplyItem)).all()}
    inc = Incident(
        incident_code=f"INC-{uuid.uuid4().hex[:8].upper()}",
        name=parsed.incident_name,
        incident_type=parsed.incident_type,
        severity=parsed.recommended_severity,
        description=req.report_text,
        geographical_area=parsed.geographical_area,
        center_lat=center_lat,
        center_lon=center_lon,
        status="detected",
        data_source="user_observation",
        verification_status="unverified",
    )
    db.add(inc)
    db.flush()

    now = datetime.now(timezone.utc)
    added_keys: set[tuple[int, int]] = set()
    if target_default is not None:
        for need in parsed.extracted_needs:
            if not need.quantity or not need.item_code or need.item_code not in items:
                continue
            target_rc = next(
                (c for c in centres if need.target_centre_name and need.target_centre_name.lower() in c.name.lower()),
                target_default,
            )
            key = (target_rc.id, items[need.item_code].id)
            if key in added_keys:
                continue
            added_keys.add(key)
            item = items[need.item_code]
            db.add(
                SupplyRequirement(
                    incident_id=inc.id,
                    relief_centre_id=target_rc.id,
                    item_id=item.id,
                    required_quantity=need.quantity,
                    allocated_quantity=0,
                    delivered_quantity=0,
                    remaining_quantity=need.quantity,
                    unit=item.unit,
                    required_by_time=now + timedelta(hours=12),
                    waiting_since=now,
                    status="pending",
                    data_source="user_observation",
                    verification_status="unverified",
                )
            )
    db.flush()
    recompute_incident_priorities(db, inc.id)
    return inc.id


@router.post("/incidents/parse-report", response_model=ParseReportResponse)
async def parse_natural_language_report(
    req: NaturalLanguageReportRequest,
    db: DbSession,
    _operator: OperatorIdentity,
) -> ParseReportResponse:
    norm = await run_in_threadpool(translation_service.normalize_report, req.report_text)
    canonical_text = norm.canonical_english_text

    parsed, exec_rec = await run_in_threadpool(
        coordinator.parse_natural_language_report, db, canonical_text
    )
    if norm.error_note and norm.error_note not in parsed.missing_or_ambiguous:
        parsed.missing_or_ambiguous.append(norm.error_note)

    centres = list(db.scalars(select(ReliefCentre)).all())
    matched_centres = [
        c for c in centres
        if any(loc.lower() in c.name.lower() or c.code.lower() in loc.lower() for loc in parsed.affected_locations)
    ]
    confirmed_centre = db.get(ReliefCentre, req.confirmed_centre_id) if req.confirmed_centre_id else None
    has_explicit_coords = req.confirmed_lat is not None and req.confirmed_lon is not None

    resolved_codes = [c.code for c in matched_centres]
    if confirmed_centre and confirmed_centre.code not in resolved_codes:
        resolved_codes.append(confirmed_centre.code)

    resolution_status = "resolved" if (matched_centres or confirmed_centre or has_explicit_coords) else "unresolved"

    # Semantic matching for candidate relief centres & duplicate incident checks
    centre_items = [
        (c.id, c.code, c.name, f"{c.code} {c.name} {c.location_name} {c.vulnerability_notes or ''}")
        for c in centres
    ]
    existing_incidents = list(db.scalars(select(Incident).order_by(Incident.id.desc()).limit(25)).all())
    incident_items = [
        (inc.id, inc.incident_code, inc.name, f"{inc.incident_type} {inc.geographical_area} {inc.name} {inc.description[:250]}")
        for inc in existing_incidents
    ]
    centre_cands = await run_in_threadpool(
        lambda: semantic_matcher.rank_candidates(canonical_text, centre_items, min_score=0.2, limit=3)
    )
    dup_cands = await run_in_threadpool(
        lambda: semantic_matcher.rank_candidates(
            f"{parsed.incident_type} {parsed.geographical_area} {parsed.summary}",
            incident_items,
            min_score=0.35,
            limit=3,
        )
    )

    created_id: int | None = None
    if req.auto_create:
        if resolution_status == "unresolved":
            db.commit()
            raise HTTPException(
                status_code=422,
                detail=(
                    "Location unresolved: report did not match any registered relief centre and no verified "
                    "coordinates were confirmed. Select a relief centre or supply coordinates explicitly."
                ),
            )
        target_default = confirmed_centre or (matched_centres[0] if matched_centres else None)
        created_id = _create_incident_from_parsed(db, req, parsed, centres, target_default)

    db.commit()
    if created_id:
        await ws_manager.broadcast("incident_created", {"incident_id": created_id})

    label = (
        f"Deterministic fallback parser ({exec_rec.model_used})"
        if exec_rec.fallback_used
        else f"Google Gemini structured output ({exec_rec.model_used})"
    )
    return ParseReportResponse(
        parsed=parsed,
        model_used=exec_rec.model_used or "deterministic-fallback",
        fallback_used=exec_rec.fallback_used,
        provenance_label=label,
        execution_id=exec_rec.id,
        location_resolution_status=resolution_status,
        resolved_centre_codes=resolved_codes,
        created_incident_id=created_id,
        detected_language=norm.detected_language,
        canonical_report_text=canonical_text,
        translation_provider=norm.translation_provider,
        suggested_centres=[
            {"id": c.id, "code": c.code, "name": c.name, "similarity": c.similarity, "provider": c.provider}
            for c in centre_cands
        ],
        similar_incidents=[
            {"id": c.id, "code": c.code, "name": c.name, "similarity": c.similarity, "provider": c.provider}
            for c in dup_cands
        ],
    )


@router.post("/incidents/{incident_id}/coordinate")
async def coordinate_incident(
    incident_id: int,
    db: DbSession,
    _operator: OperatorIdentity,
    force_weather_refresh: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    try:
        result = await run_in_threadpool(
            lambda: coordinator.run_full_coordination_pipeline(
                db, incident_id, force_weather_refresh=force_weather_refresh
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InsufficientInventoryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    await ws_manager.broadcast("coordination_completed", {"incident_id": incident_id, "plan_version": result["plan_version"]})
    return result


@router.get("/incidents/{incident_id}/plan-comparison")
def get_plan_comparison(
    incident_id: int,
    db: DbSession,
    old_version: Annotated[int | None, Query()] = None,
    new_version: Annotated[int | None, Query()] = None,
) -> dict[str, Any]:
    get_incident_or_default(db, incident_id)
    snapshots = db.scalars(
        select(MissionPlanSnapshot)
        .where(MissionPlanSnapshot.incident_id == incident_id)
        .order_by(MissionPlanSnapshot.plan_version.asc())
    ).all()
    comparison = compare_plan_snapshots(db, incident_id, old_version=old_version, new_version=new_version)
    return {
        "available_versions": [
            {
                "plan_version": s.plan_version,
                "summary": s.summary,
                "total_required": s.total_required,
                "total_allocated": s.total_allocated,
                "total_unmet": s.total_unmet,
                "active_mission_count": s.active_mission_count,
                "created_at": s.created_at.isoformat(),
            }
            for s in snapshots
        ],
        "comparison": comparison,
    }
