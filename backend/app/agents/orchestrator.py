from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.gemini_client import GeminiLogisticsGateway
from app.engine.allocation import run_priority_equity_allocation
from app.engine.fleet import plan_and_assign_missions, validate_vehicle_for_trip
from app.engine.priority import recompute_incident_priorities
from app.engine.replanning import (
    get_next_plan_version,
    inject_disruption_and_replan,
    snapshot_plan_state,
)
from app.engine.routing import RouteOption, TransportMode, build_all_mode_graphs, calculate_candidate_routes
from app.engine.weather import refresh_all_centre_weather
from app.models import (
    AgentExecution,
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
from app.schemas import ParsedIncidentNeeds


def _record_execution(
    db: Session,
    *,
    agent_id: str,
    agent_name: str,
    task_type: str,
    triggering_event_id: int | None,
    input_payload: dict[str, Any],
    output_payload: dict[str, Any],
    decision_summary: str,
    state_changes: list[str],
    started_at: datetime,
    start_perf: float,
    prompt_version: str | None = None,
    model_used: str = "deterministic-engine",
    fallback_used: bool = False,
    tool_calls: list[dict[str, Any]] | None = None,
    validation_status: str = "passed",
    final_status: str = "completed",
    error_message: str | None = None,
) -> AgentExecution:
    completed_at = datetime.now(timezone.utc)
    duration_ms = max(1, int((time.perf_counter() - start_perf) * 1000))
    rec = AgentExecution(
        agent_id=agent_id,
        agent_name=agent_name,
        task_id=f"TSK-{uuid.uuid4().hex[:10].upper()}",
        triggering_event_id=triggering_event_id,
        task_type=task_type,
        input_payload=input_payload,
        output_payload=output_payload,
        prompt_version=prompt_version,
        model_used=model_used,
        fallback_used=fallback_used,
        tool_calls=tool_calls or [],
        validation_status=validation_status,
        final_status=final_status,
        decision_summary=decision_summary,
        state_changes=state_changes,
        error_message=error_message,
        started_at=started_at,
        completed_at=completed_at,
        duration_ms=duration_ms,
    )
    db.add(rec)
    db.flush()
    return rec


# --- Typed Specialist Agent Interfaces & Handoffs ---


class IncidentAssessmentResult(BaseModel):
    incident_id: int
    prioritised_count: int
    top_requirements: list[dict[str, Any]]
    execution_id: int


class HazardAssessmentResult(BaseModel):
    weather_observations: list[dict[str, Any]]
    closed_edges: list[str]
    high_hazard_edges: list[str]
    unknown_condition_edges: list[str]
    weather_caution_edges: list[str] = Field(default_factory=list)
    execution_id: int


class SupplyDiscoveryResult(BaseModel):
    incident_id: int
    discovery_timestamp: str
    suppliers_available: int
    eligible_supplier_ids: list[int]
    supplier_catalog: list[dict[str, Any]]
    candidate_sourcing_options: list[dict[str, Any]]
    shortages: list[dict[str, Any]]
    total_available_units: int
    provenance: str = "live_db_inventory_snapshot"
    validation_status: str = "passed"
    execution_id: int


class AllocationAgentResult(BaseModel):
    plan_version: int
    newly_allocated: int
    unmet_count: int
    unmet_requirements: list[dict[str, Any]]
    allocated_corridor_pairs: list[tuple[int, int]] = Field(default_factory=list)
    consumed_supply_execution_id: int | None = None
    execution_id: int


class RouteAssessmentResult(BaseModel):
    incident_id: int
    assessment_timestamp: str
    open_edges_count: int
    closed_edges_count: int
    corridors_evaluated: list[dict[str, Any]]
    unreachable_corridors: list[dict[str, Any]]
    execution_id: int


class FleetAgentResult(BaseModel):
    missions_created: int
    missions_reclaimed: int = 0
    unassigned_trips: int
    consumed_route_execution_id: int | None = None
    execution_id: int


# --- Pydantic Tool Argument Schemas (Allowlisted Function Calling) ---


class ToolParseIncidentArgs(BaseModel):
    report_text: str = Field(min_length=10, max_length=4000)


class ToolIncidentIdArgs(BaseModel):
    incident_id: int = Field(ge=1)


class ToolItemFilterArgs(BaseModel):
    item_code: str | None = Field(default=None, max_length=40)


class ToolCandidateRoutesArgs(BaseModel):
    origin_node_code: str = Field(min_length=2, max_length=40)
    destination_node_code: str = Field(min_length=2, max_length=40)
    mode: str = Field(default="road", pattern="^(road|waterway)$")


class ToolValidateVehicleArgs(BaseModel):
    vehicle_code: str = Field(min_length=2, max_length=40)
    supplier_code: str = Field(min_length=2, max_length=40)
    centre_code: str = Field(min_length=2, max_length=40)
    item_code: str = Field(min_length=2, max_length=40)
    quantity: int = Field(ge=1, le=50_000)


class ToolTriggerReplanArgs(BaseModel):
    incident_id: int = Field(ge=1)
    event_type: str = Field(pattern="^(bridge_closure|vehicle_breakdown|demand_increase|stock_reduction|hazard_change)$")
    target_code: str = Field(min_length=2, max_length=60)
    reason: str = Field(default="AI-proposed operational replan check", max_length=240)


ALLOWLISTED_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "get_incident_context",
        "description": "Retrieve current incident metadata, relief requirements, and priority rankings.",
        "parameters": ToolIncidentIdArgs.model_json_schema(),
    },
    {
        "name": "get_available_inventory",
        "description": "Retrieve verified supplier inventory (total, reserved, available) optionally filtered by item_code.",
        "parameters": ToolItemFilterArgs.model_json_schema(),
    },
    {
        "name": "get_supplier_information",
        "description": "List all registered relief suppliers/warehouses and their availability status.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "get_vehicle_availability",
        "description": "List fleet vehicles, capacities, supported categories, and current assignment status.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "get_hazard_information",
        "description": "List closed roads, hazard-affected edges, unknown road segments, and recent weather observations.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "calculate_candidate_routes",
        "description": "Calculate open shortest and alternative routes between two network node codes.",
        "parameters": ToolCandidateRoutesArgs.model_json_schema(),
    },
    {
        "name": "parse_incident_report",
        "description": "Parse a natural-language incident report into structured supply requirements.",
        "parameters": ToolParseIncidentArgs.model_json_schema(),
    },
    {
        "name": "execute_allocation_optimisation",
        "description": "Run priority-aware constrained allocation and vehicle assignment for an incident.",
        "parameters": ToolIncidentIdArgs.model_json_schema(),
    },
    {
        "name": "validate_vehicle_assignment",
        "description": "Validate whether a specific vehicle can legally and feasibly carry cargo from a supplier to a centre.",
        "parameters": ToolValidateVehicleArgs.model_json_schema(),
    },
    {
        "name": "create_simulated_delivery_mission",
        "description": "Generate simulated delivery missions for currently reserved unmanifested allocations of an incident.",
        "parameters": ToolIncidentIdArgs.model_json_schema(),
    },
    {
        "name": "trigger_replanning",
        "description": "Trigger an operational disruption replan check (simulated hackathon sandbox only).",
        "parameters": ToolTriggerReplanArgs.model_json_schema(),
    },
]


class MultiAgentCoordinator:
    """
    Coordinates the 6 specialist operational agents + Central Command Agent
    using typed intermediate handoffs against the shared SQLAlchemy state:

    IncidentNeeds -> HazardIntel -> SupplyIntel -> AllocationOpt -> RouteIntel -> FleetMission -> CentralCommand
    """

    def __init__(self, gateway: GeminiLogisticsGateway | None = None) -> None:
        self.gateway = gateway or GeminiLogisticsGateway()

    # --- Agent 1: Incident & Needs Assessment Agent ---
    def parse_natural_language_report(
        self,
        db: Session,
        report_text: str,
        *,
        triggering_event_id: int | None = None,
    ) -> tuple[ParsedIncidentNeeds, AgentExecution]:
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        res = self.gateway.extract_structured_incident(report_text)
        parsed: ParsedIncidentNeeds = res.parsed_output

        final_status = "fallback_completed" if res.fallback_used else "completed"
        summary = (
            f"Parsed '{parsed.incident_type}' report for '{parsed.geographical_area}' "
            f"(severity {parsed.recommended_severity}/5, {len(parsed.extracted_needs)} item(s))."
        )
        if res.fallback_used:
            summary += " [Deterministic fallback used]"

        exec_rec = _record_execution(
            db,
            agent_id="agent_incident_needs",
            agent_name="Incident & Needs Assessment Agent",
            task_type="parse_natural_language_report",
            triggering_event_id=triggering_event_id,
            input_payload={"report_excerpt": report_text[:300]},
            output_payload=parsed.model_dump(),
            prompt_version=res.prompt_version,
            model_used=res.model_used,
            fallback_used=res.fallback_used,
            validation_status="passed",
            final_status=final_status,
            decision_summary=summary,
            state_changes=["structured_needs_extracted"],
            error_message=res.error_message,
            started_at=started,
            start_perf=t0,
        )
        return parsed, exec_rec

    def run_incident_assessment(
        self,
        db: Session,
        incident_id: int,
        *,
        triggering_event_id: int | None = None,
    ) -> IncidentAssessmentResult:
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        reqs = recompute_incident_priorities(db, incident_id)
        incident = db.get(Incident, incident_id)
        if incident and incident.status == "detected":
            incident.status = "assessed"
        centres = {c.id: c.code for c in db.scalars(select(ReliefCentre)).all()}
        items = {i.id: i.code for i in db.scalars(select(SupplyItem)).all()}

        top_reqs = [
            {
                "requirement_id": r.id,
                "centre": centres.get(r.relief_centre_id),
                "item": items.get(r.item_id),
                "remaining": r.remaining_quantity,
                "priority_score": r.priority_score,
            }
            for r in reqs[:5]
        ]
        exec_rec = _record_execution(
            db,
            agent_id="agent_incident_needs",
            agent_name="Incident & Needs Assessment Agent",
            task_type="assess_and_prioritise_needs",
            triggering_event_id=triggering_event_id,
            input_payload={"incident_id": incident_id},
            output_payload={"prioritised_count": len(reqs), "top_requirements": top_reqs},
            decision_summary=f"Scored and ranked {len(reqs)} supply requirement(s) with equity-bounded priority formula.",
            state_changes=[f"updated_priority_scores:{len(reqs)}"],
            started_at=started,
            start_perf=t0,
        )
        return IncidentAssessmentResult(
            incident_id=incident_id,
            prioritised_count=len(reqs),
            top_requirements=top_reqs,
            execution_id=exec_rec.id,
        )

    # --- Agent 2: Hazard & Environmental Intelligence Agent ---
    def run_hazard_assessment(
        self,
        db: Session,
        *,
        force_weather_refresh: bool = False,
        triggering_event_id: int | None = None,
    ) -> HazardAssessmentResult:
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        weather_obs = refresh_all_centre_weather(db, force_refresh=force_weather_refresh)
        edges = list(db.scalars(select(RoadEdge)).all())
        closed = sorted({e.code for e in edges if e.is_closed and not e.code.endswith("-REV")})
        high_haz = sorted({e.code for e in edges if e.hazard_level in {"high", "critical"} and not e.is_closed and not e.code.endswith("-REV")})
        unknown = sorted({e.code for e in edges if e.condition_status == "unknown_unverified" and not e.code.endswith("-REV")})
        weather_cautioned = sorted({e.code for e in edges if e.weather_caution_factor > 1.05 and not e.is_closed and not e.code.endswith("-REV")})

        exec_rec = _record_execution(
            db,
            agent_id="agent_hazard_intel",
            agent_name="Hazard & Environmental Intelligence Agent",
            task_type="assess_weather_and_road_hazards",
            triggering_event_id=triggering_event_id,
            input_payload={"force_weather_refresh": force_weather_refresh},
            output_payload={
                "weather_locations": len(weather_obs),
                "closed_edges": closed,
                "high_hazard_edges": high_haz,
                "unknown_condition_edges": unknown,
                "weather_caution_edges": weather_cautioned,
            },
            decision_summary=(
                f"Synced {len(weather_obs)} weather point(s); {len(closed)} closed corridor(s), "
                f"{len(high_haz)} high-hazard segment(s), {len(weather_cautioned)} weather-cautioned edge(s), "
                f"and {len(unknown)} unverified segment(s)."
            ),
            state_changes=[f"weather_records_checked:{len(weather_obs)}", f"weather_caution_edges:{len(weather_cautioned)}"],
            started_at=started,
            start_perf=t0,
        )
        return HazardAssessmentResult(
            weather_observations=weather_obs,
            closed_edges=closed,
            high_hazard_edges=high_haz,
            unknown_condition_edges=unknown,
            weather_caution_edges=weather_cautioned,
            execution_id=exec_rec.id,
        )

    # --- Agent 3: Supply Network Intelligence Agent ---
    def run_supply_intelligence(
        self,
        db: Session,
        incident_id: int,
        *,
        triggering_event_id: int | None = None,
    ) -> SupplyDiscoveryResult:
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        suppliers = list(db.scalars(select(Supplier)).all())
        avail_suppliers = [s for s in suppliers if s.availability_status != "unavailable"]
        invs = list(db.scalars(select(Inventory)).all())
        items = {i.id: i for i in db.scalars(select(SupplyItem)).all()}
        reqs = list(db.scalars(select(SupplyRequirement).where(SupplyRequirement.incident_id == incident_id)).all())

        avail_by_item: dict[int, int] = {}
        supplier_catalog: list[dict[str, Any]] = []
        candidate_options: list[dict[str, Any]] = []
        active_sup_ids = {s.id for s in avail_suppliers}
        sup_by_id = {s.id: s for s in avail_suppliers}

        for s in avail_suppliers:
            supplier_catalog.append(
                {
                    "supplier_id": s.id,
                    "supplier_code": s.code,
                    "name": s.name,
                    "location": s.location_name,
                    "capacity_per_dispatch": s.fulfilment_capacity_per_dispatch,
                    "availability_status": s.availability_status,
                }
            )

        for inv in invs:
            if inv.supplier_id not in active_sup_ids:
                continue
            avail_by_item[inv.item_id] = avail_by_item.get(inv.item_id, 0) + inv.available_stock
            if inv.available_stock > 0:
                item = items[inv.item_id]
                sup = sup_by_id[inv.supplier_id]
                candidate_options.append(
                    {
                        "supplier_id": sup.id,
                        "supplier_code": sup.code,
                        "item_id": item.id,
                        "item_code": item.code,
                        "available_stock": inv.available_stock,
                        "dispatch_cap": sup.fulfilment_capacity_per_dispatch,
                        "provenance": inv.data_source,
                    }
                )

        unalloc_by_item: dict[int, int] = {}
        for req in reqs:
            rem = max(0, req.required_quantity - req.delivered_quantity - req.allocated_quantity)
            unalloc_by_item[req.item_id] = unalloc_by_item.get(req.item_id, 0) + rem

        shortages = []
        for item_id, needed in unalloc_by_item.items():
            avail = avail_by_item.get(item_id, 0)
            if needed > avail:
                item = items[item_id]
                shortages.append(
                    {
                        "item_code": item.code,
                        "item_name": item.name,
                        "needed": needed,
                        "available": avail,
                        "deficit": needed - avail,
                    }
                )

        total_avail = sum(avail_by_item.values())
        disc_ts = datetime.now(timezone.utc).isoformat()
        exec_rec = _record_execution(
            db,
            agent_id="agent_supply_intel",
            agent_name="Supply Network Intelligence Agent",
            task_type="discover_supply_and_shortages",
            triggering_event_id=triggering_event_id,
            input_payload={"incident_id": incident_id, "requirement_ids": [r.id for r in reqs]},
            output_payload={
                "suppliers_available": len(avail_suppliers),
                "eligible_supplier_ids": [s.id for s in avail_suppliers],
                "total_available_units": total_avail,
                "candidate_sourcing_options": candidate_options,
                "shortages": shortages,
                "discovery_timestamp": disc_ts,
            },
            decision_summary=(
                f"Discovered {len(avail_suppliers)} eligible supplier(s) with {len(candidate_options)} stocked SKU option(s) "
                f"({total_avail} unreserved unit(s)); identified {len(shortages)} commodity shortage(s) for Allocation handoff."
            ),
            state_changes=[],
            started_at=started,
            start_perf=t0,
        )
        return SupplyDiscoveryResult(
            incident_id=incident_id,
            discovery_timestamp=disc_ts,
            suppliers_available=len(avail_suppliers),
            eligible_supplier_ids=[s.id for s in avail_suppliers],
            supplier_catalog=supplier_catalog,
            candidate_sourcing_options=candidate_options,
            shortages=shortages,
            total_available_units=total_avail,
            execution_id=exec_rec.id,
        )

    # --- Agent 4: Resource Allocation & Optimisation Agent ---
    def run_allocation_agent(
        self,
        db: Session,
        incident_id: int,
        *,
        plan_version: int,
        supply_discovery: SupplyDiscoveryResult | None = None,
        triggering_event_id: int | None = None,
    ) -> AllocationAgentResult:
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()

        eligible_ids = set(supply_discovery.eligible_supplier_ids) if supply_discovery else None
        alloc_summary = run_priority_equity_allocation(
            db,
            incident_id,
            plan_version=plan_version,
            eligible_supplier_ids=eligible_ids,
        )

        # Collect unique (supplier_id, centre_id) corridor pairs for downstream Route Intelligence handoff
        reqs = {r.id: r for r in db.scalars(select(SupplyRequirement).where(SupplyRequirement.incident_id == incident_id)).all()}
        reserved_allocs = list(
            db.scalars(
                select(ResourceAllocation).where(
                    ResourceAllocation.requirement_id.in_(list(reqs.keys())),
                    ResourceAllocation.reservation_status == "reserved",
                )
            ).all()
        ) if reqs else []
        corridor_pairs = sorted({(a.supplier_id, reqs[a.requirement_id].relief_centre_id) for a in reserved_allocs})

        deterministic_desc = (
            f"Consumed Supply Discovery (#{supply_discovery.execution_id if supply_discovery else 'direct'}); "
            f"allocated {alloc_summary.total_newly_allocated} unit(s) across {len(alloc_summary.allocations_created)} "
            f"assignment(s); unmet demand remaining: {alloc_summary.total_unmet} unit(s)."
        )
        gem_res = self.gateway.summarize_operational_decision(
            {
                "plan_version": plan_version,
                "handoff_supply_execution_id": supply_discovery.execution_id if supply_discovery else None,
                "newly_allocated": alloc_summary.total_newly_allocated,
                "allocations_count": len(alloc_summary.allocations_created),
                "unmet_requirements": alloc_summary.unmet_requirements,
            },
            deterministic_desc,
        )

        exec_rec = _record_execution(
            db,
            agent_id="agent_allocation_opt",
            agent_name="Resource Allocation & Optimisation Agent",
            task_type="optimise_and_reserve_allocations",
            triggering_event_id=triggering_event_id,
            input_payload={
                "incident_id": incident_id,
                "plan_version": plan_version,
                "handoff_supply_execution_id": supply_discovery.execution_id if supply_discovery else None,
                "eligible_supplier_ids": list(eligible_ids) if eligible_ids is not None else None,
            },
            output_payload={
                "newly_allocated": alloc_summary.total_newly_allocated,
                "corridor_pairs": corridor_pairs,
                "unmet_requirements": alloc_summary.unmet_requirements,
                "explanation": gem_res.text_output,
            },
            prompt_version=gem_res.prompt_version,
            model_used=gem_res.model_used,
            fallback_used=gem_res.fallback_used,
            final_status="fallback_completed" if gem_res.fallback_used else "completed",
            decision_summary=gem_res.text_output or deterministic_desc,
            state_changes=[f"created_allocations:{len(alloc_summary.allocations_created)}"],
            error_message=gem_res.error_message,
            started_at=started,
            start_perf=t0,
        )
        return AllocationAgentResult(
            plan_version=plan_version,
            newly_allocated=alloc_summary.total_newly_allocated,
            unmet_count=alloc_summary.total_unmet,
            unmet_requirements=alloc_summary.unmet_requirements,
            allocated_corridor_pairs=corridor_pairs,
            consumed_supply_execution_id=supply_discovery.execution_id if supply_discovery else None,
            execution_id=exec_rec.id,
        )

    # --- Agent 5: Route Intelligence Agent (Runs BEFORE Fleet Coordination) ---
    def run_route_intelligence(
        self,
        db: Session,
        incident_id: int,
        *,
        corridor_pairs: list[tuple[int, int]] | None = None,
        hazard_result: HazardAssessmentResult | None = None,
        triggering_event_id: int | None = None,
    ) -> tuple[RouteAssessmentResult, dict[tuple[int, int, TransportMode], list[RouteOption]]]:
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        mode_graphs = build_all_mode_graphs(db, modes=("road", "waterway"))
        edges = list(mode_graphs["road"][2].values())
        open_cnt = sum(1 for e in edges if not e.is_closed)
        closed_cnt = sum(1 for e in edges if e.is_closed)

        suppliers = {s.id: s for s in db.scalars(select(Supplier)).all()}
        centres = {c.id: c for c in db.scalars(select(ReliefCentre)).all()}
        if corridor_pairs is None:
            reqs = {r.id: r for r in db.scalars(select(SupplyRequirement).where(SupplyRequirement.incident_id == incident_id)).all()}
            allocs = db.scalars(
                select(ResourceAllocation).where(
                    ResourceAllocation.requirement_id.in_(list(reqs.keys())),
                    ResourceAllocation.reservation_status == "reserved",
                )
            ).all() if reqs else []
            corridor_pairs = sorted({(a.supplier_id, reqs[a.requirement_id].relief_centre_id) for a in allocs})

        precomputed: dict[tuple[int, int, TransportMode], list[RouteOption]] = {}
        corridors_evaluated: list[dict[str, Any]] = []
        unreachable_corridors: list[dict[str, Any]] = []

        for sup_id, rc_id in corridor_pairs:
            sup = suppliers.get(sup_id)
            rc = centres.get(rc_id)
            if not sup or not rc or not sup.road_node_id or not rc.road_node_id:
                continue
            for mode in ("road", "waterway"):
                opts = calculate_candidate_routes(
                    db,
                    sup.road_node_id,
                    rc.road_node_id,
                    mode=mode,
                    max_alternatives=3,
                    preloaded_graph=mode_graphs[mode],
                )
                precomputed[(sup.road_node_id, rc.road_node_id, mode)] = opts
                if opts:
                    best = opts[0]
                    corridors_evaluated.append(
                        {
                            "origin_code": sup.code,
                            "destination_code": rc.code,
                            "mode": mode,
                            "primary_edges": best.edge_codes,
                            "distance_km": best.distance_km,
                            "eta_min": best.estimated_travel_time_min,
                            "risk_score": best.risk_score,
                            "risk_summary": best.risk_summary,
                            "alternatives_count": len(opts) - 1,
                        }
                    )
                elif mode == "road":
                    unreachable_corridors.append({"origin_code": sup.code, "destination_code": rc.code, "mode": mode})

        ts = datetime.now(timezone.utc).isoformat()
        exec_rec = _record_execution(
            db,
            agent_id="agent_route_intel",
            agent_name="Route Intelligence Agent",
            task_type="evaluate_hazard_aware_routes",
            triggering_event_id=triggering_event_id,
            input_payload={
                "incident_id": incident_id,
                "handoff_hazard_execution_id": hazard_result.execution_id if hazard_result else None,
                "corridor_pairs_requested": len(corridor_pairs),
            },
            output_payload={
                "open_directed_edges": open_cnt,
                "closed_directed_edges": closed_cnt,
                "corridors_evaluated": corridors_evaluated,
                "unreachable_corridors": unreachable_corridors,
                "assessment_timestamp": ts,
            },
            decision_summary=(
                f"Evaluated {len(corridors_evaluated)} feasible route corridor(s) ({open_cnt} open, {closed_cnt} closed edges) "
                f"from Hazard Intel (#{hazard_result.execution_id if hazard_result else 'direct'}) for Fleet handoff."
            ),
            state_changes=[],
            started_at=started,
            start_perf=t0,
        )
        return (
            RouteAssessmentResult(
                incident_id=incident_id,
                assessment_timestamp=ts,
                open_edges_count=open_cnt,
                closed_edges_count=closed_cnt,
                corridors_evaluated=corridors_evaluated,
                unreachable_corridors=unreachable_corridors,
                execution_id=exec_rec.id,
            ),
            precomputed,
        )

    # --- Agent 6: Fleet & Mission Coordination Agent ---
    def run_fleet_coordination(
        self,
        db: Session,
        incident_id: int,
        *,
        plan_version: int,
        route_assessment: RouteAssessmentResult | None = None,
        precomputed_routes: dict[tuple[int, int, TransportMode], list[RouteOption]] | None = None,
        triggering_event_id: int | None = None,
    ) -> FleetAgentResult:
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        fleet_res = plan_and_assign_missions(
            db,
            incident_id,
            plan_version=plan_version,
            precomputed_routes=precomputed_routes,
        )
        exec_rec = _record_execution(
            db,
            agent_id="agent_fleet_mission",
            agent_name="Fleet & Mission Coordination Agent",
            task_type="assign_vehicles_and_generate_missions",
            triggering_event_id=triggering_event_id,
            input_payload={
                "incident_id": incident_id,
                "plan_version": plan_version,
                "handoff_route_execution_id": route_assessment.execution_id if route_assessment else None,
                "precomputed_corridors_count": len(precomputed_routes or {}),
            },
            output_payload={
                "missions_created": fleet_res.missions_created,
                "missions_reclaimed": fleet_res.missions_reclaimed,
                "unassigned_trips": fleet_res.unassigned_trips,
            },
            decision_summary=(
                f"Consumed Route Assessment (#{route_assessment.execution_id if route_assessment else 'direct'}); "
                f"assigned {len(fleet_res.missions_created)} simulated mission(s) "
                f"({len(fleet_res.missions_reclaimed)} reclaimed from planned); "
                f"{len(fleet_res.unassigned_trips)} trip(s) queued as planned."
            ),
            state_changes=[
                f"missions_assigned:{len(fleet_res.missions_created)}",
                f"missions_reclaimed:{len(fleet_res.missions_reclaimed)}",
            ],
            started_at=started,
            start_perf=t0,
        )
        return FleetAgentResult(
            missions_created=len(fleet_res.missions_created),
            missions_reclaimed=len(fleet_res.missions_reclaimed),
            unassigned_trips=len(fleet_res.unassigned_trips),
            consumed_route_execution_id=route_assessment.execution_id if route_assessment else None,
            execution_id=exec_rec.id,
        )

    # --- Central Command & Coordination Agent ---
    def run_full_coordination_pipeline(
        self,
        db: Session,
        incident_id: int,
        *,
        force_weather_refresh: bool = False,
    ) -> dict[str, Any]:
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        incident = db.get(Incident, incident_id)
        if not incident:
            raise ValueError(f"Incident {incident_id} not found")

        evt = OperationalEvent(
            event_type="coordination_cycle",
            entity_type="incident",
            entity_id=incident_id,
            payload={"force_weather_refresh": force_weather_refresh},
            source="central_coordinator",
            processing_status="processing",
        )
        db.add(evt)
        db.flush()

        plan_version = get_next_plan_version(db, incident_id)
        # Sequential dependency pipeline with verified structured handoffs:
        # Needs -> Hazard -> SupplyDiscovery -> Allocation -> RouteAssessment -> FleetCoordination
        inc_res = self.run_incident_assessment(db, incident_id, triggering_event_id=evt.id)
        haz_res = self.run_hazard_assessment(db, force_weather_refresh=force_weather_refresh, triggering_event_id=evt.id)
        sup_res = self.run_supply_intelligence(db, incident_id, triggering_event_id=evt.id)
        alloc_res = self.run_allocation_agent(
            db,
            incident_id,
            plan_version=plan_version,
            supply_discovery=sup_res,
            triggering_event_id=evt.id,
        )
        route_res, precomputed_routes = self.run_route_intelligence(
            db,
            incident_id,
            corridor_pairs=alloc_res.allocated_corridor_pairs,
            hazard_result=haz_res,
            triggering_event_id=evt.id,
        )
        fleet_res = self.run_fleet_coordination(
            db,
            incident_id,
            plan_version=plan_version,
            route_assessment=route_res,
            precomputed_routes=precomputed_routes,
            triggering_event_id=evt.id,
        )

        incident.status = "active_response"
        summary_msg = (
            f"Plan v{plan_version}: allocated {alloc_res.newly_allocated} unit(s), "
            f"assigned {fleet_res.missions_created} simulated delivery mission(s) "
            f"({fleet_res.missions_reclaimed} reclaimed), unmet units: {alloc_res.unmet_count}."
        )
        snapshot_plan_state(
            db,
            incident_id,
            plan_version=plan_version,
            trigger_event_id=evt.id,
            summary=summary_msg,
        )

        evt.processing_status = "processed"
        evt.processed_at = datetime.now(timezone.utc)

        coord_exec = _record_execution(
            db,
            agent_id="agent_central_coordinator",
            agent_name="Central Command & Coordination Agent",
            task_type="orchestrate_closed_loop_plan",
            triggering_event_id=evt.id,
            input_payload={"incident_id": incident_id, "plan_version": plan_version},
            output_payload={
                "plan_version": plan_version,
                "handoff_chain": [
                    f"incident:{inc_res.execution_id}",
                    f"hazard:{haz_res.execution_id}",
                    f"supply:{sup_res.execution_id}",
                    f"allocation:{alloc_res.execution_id}",
                    f"route:{route_res.execution_id}",
                    f"fleet:{fleet_res.execution_id}",
                ],
                "incident_assessment_exec": inc_res.execution_id,
                "hazard_exec": haz_res.execution_id,
                "supply_exec": sup_res.execution_id,
                "allocation_exec": alloc_res.execution_id,
                "route_exec": route_res.execution_id,
                "fleet_exec": fleet_res.execution_id,
            },
            decision_summary=summary_msg,
            state_changes=[f"plan_snapshot_v{plan_version}"],
            started_at=started,
            start_perf=t0,
        )
        db.commit()
        return {
            "event_id": evt.id,
            "coordinator_execution_id": coord_exec.id,
            "plan_version": plan_version,
            "summary": summary_msg,
            "newly_allocated": alloc_res.newly_allocated,
            "unmet_count": alloc_res.unmet_count,
            "unmet_requirements": alloc_res.unmet_requirements,
            "missions_created": fleet_res.missions_created,
            "missions_reclaimed": fleet_res.missions_reclaimed,
            "unassigned_trips": fleet_res.unassigned_trips,
        }

    def run_disruption_with_agent_trace(
        self,
        db: Session,
        *,
        incident_id: int,
        event_type: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
        auto_replan: bool = True,
    ) -> dict[str, Any]:
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        res = inject_disruption_and_replan(
            db,
            incident_id=incident_id,
            event_type=event_type,
            payload=payload,
            idempotency_key=idempotency_key,
            auto_replan=auto_replan,
        )
        if res.get("duplicate_ignored"):
            db.commit()
            return res

        det_summary = (
            f"Processed {event_type}; plan v{res['plan_version']} generated. "
            f"Affected missions: {res['affected_missions'] or ['none']}. "
            + " ".join(res.get("notes", []))
        )
        gem_res = self.gateway.summarize_operational_decision(
            {
                "event_type": event_type,
                "plan_version": res["plan_version"],
                "affected_missions": res["affected_missions"],
                "notes": res["notes"],
                "comparison_delta": res["comparison"].get("metrics_delta"),
            },
            det_summary,
        )
        exec_rec = _record_execution(
            db,
            agent_id="agent_central_coordinator",
            agent_name="Central Command & Coordination Agent",
            task_type=f"adaptive_replan_{event_type}",
            triggering_event_id=res.get("event_id"),
            input_payload={"event_type": event_type, **payload},
            output_payload={
                "plan_version": res["plan_version"],
                "affected_missions": res["affected_missions"],
                "inventory_discrepancy": res.get("inventory_discrepancy"),
                "notes": res["notes"],
            },
            prompt_version=gem_res.prompt_version,
            model_used=gem_res.model_used,
            fallback_used=gem_res.fallback_used,
            final_status="fallback_completed" if gem_res.fallback_used else "completed",
            decision_summary=gem_res.text_output or det_summary,
            state_changes=[f"replan_v{res['plan_version']}"],
            error_message=gem_res.error_message,
            started_at=started,
            start_perf=t0,
        )
        db.commit()
        res["coordinator_execution_id"] = exec_rec.id
        res["replan_explanation"] = gem_res.text_output or det_summary
        res["explanation_fallback_used"] = gem_res.fallback_used
        return res

    # --- Allowlisted Gemini Tool-Calling Copilot ---
    def run_copilot_query(self, db: Session, prompt: str, incident_id: int | None = None) -> dict[str, Any]:
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()

        def _resolve_incident_id(arg_id: int | None = None) -> int:
            if arg_id:
                return arg_id
            if incident_id:
                return incident_id
            inc = db.scalar(select(Incident).order_by(Incident.id.asc()))
            if not inc:
                raise ValueError("No incident exists in database")
            return inc.id

        def execute_tool(tool_name: str, raw_args: dict[str, Any]) -> dict[str, Any]:
            try:
                if tool_name == "get_incident_context":
                    args = ToolIncidentIdArgs.model_validate(
                        {"incident_id": _resolve_incident_id(raw_args.get("incident_id"))}
                    )
                    inc = db.get(Incident, args.incident_id)
                    reqs = db.scalars(select(SupplyRequirement).where(SupplyRequirement.incident_id == args.incident_id)).all()
                    centres = {c.id: c.code for c in db.scalars(select(ReliefCentre)).all()}
                    items = {i.id: i.code for i in db.scalars(select(SupplyItem)).all()}
                    return {
                        "summary": f"Incident {inc.incident_code if inc else args.incident_id} with {len(reqs)} requirements",
                        "incident": inc.name if inc else None,
                        "status": inc.status if inc else None,
                        "requirements": [
                            {
                                "centre": centres.get(r.relief_centre_id),
                                "item": items.get(r.item_id),
                                "required": r.required_quantity,
                                "allocated": r.allocated_quantity,
                                "delivered": r.delivered_quantity,
                                "remaining": r.remaining_quantity,
                                "priority": r.priority_score,
                                "status": r.status,
                            }
                            for r in reqs
                        ],
                    }

                if tool_name == "get_available_inventory":
                    args = ToolItemFilterArgs.model_validate(raw_args)
                    invs = db.scalars(select(Inventory)).all()
                    sups = {s.id: s.code for s in db.scalars(select(Supplier)).all()}
                    items = {i.id: i.code for i in db.scalars(select(SupplyItem)).all()}
                    rows = [
                        {
                            "supplier": sups.get(inv.supplier_id),
                            "item": items.get(inv.item_id),
                            "total": inv.total_stock,
                            "reserved": inv.reserved_stock,
                            "available": inv.available_stock,
                        }
                        for inv in invs
                        if not args.item_code or items.get(inv.item_id) == args.item_code
                    ]
                    return {"summary": f"Returned {len(rows)} inventory record(s)", "inventory": rows}

                if tool_name == "get_supplier_information":
                    sups = db.scalars(select(Supplier)).all()
                    return {
                        "summary": f"{len(sups)} suppliers",
                        "suppliers": [
                            {"code": s.code, "name": s.name, "status": s.availability_status, "type": s.organisation_type}
                            for s in sups
                        ],
                    }

                if tool_name == "get_vehicle_availability":
                    vehs = db.scalars(select(Vehicle)).all()
                    return {
                        "summary": f"{len(vehs)} fleet vehicles",
                        "vehicles": [
                            {
                                "code": v.registration_code,
                                "type": v.vehicle_type,
                                "capacity_kg": v.capacity_kg,
                                "status": v.status,
                                "mission_id": v.current_mission_id,
                            }
                            for v in vehs
                        ],
                    }

                if tool_name == "get_hazard_information":
                    edges = db.scalars(select(RoadEdge)).all()
                    return {
                        "summary": "Road closures and hazards retrieved",
                        "closed": [e.code for e in edges if e.is_closed and not e.code.endswith("-REV")],
                        "hazards": [
                            {"code": e.code, "level": e.hazard_level, "condition": e.condition_status}
                            for e in edges
                            if (e.hazard_level != "none" or e.condition_status == "unknown_unverified") and not e.code.endswith("-REV")
                        ],
                    }

                if tool_name == "calculate_candidate_routes":
                    args = ToolCandidateRoutesArgs.model_validate(raw_args)
                    n1 = db.scalar(select(RoadNode).where(RoadNode.code == args.origin_node_code))
                    n2 = db.scalar(select(RoadNode).where(RoadNode.code == args.destination_node_code))
                    if not n1 or not n2:
                        return {"summary": "Unknown node code", "error": "Invalid origin or destination node code"}
                    opts = calculate_candidate_routes(db, n1.id, n2.id, mode=args.mode, max_alternatives=2)  # type: ignore[arg-type]
                    return {
                        "summary": f"Found {len(opts)} route(s)",
                        "routes": [
                            {
                                "edge_codes": r.edge_codes,
                                "distance_km": r.distance_km,
                                "eta_min": r.estimated_travel_time_min,
                                "risk_score": r.risk_score,
                                "risk_summary": r.risk_summary,
                            }
                            for r in opts
                        ],
                    }

                if tool_name == "parse_incident_report":
                    args = ToolParseIncidentArgs.model_validate(raw_args)
                    parsed, _ = self.parse_natural_language_report(db, args.report_text)
                    return {"summary": "Parsed report", "parsed": parsed.model_dump()}

                if tool_name == "execute_allocation_optimisation":
                    args = ToolIncidentIdArgs.model_validate(
                        {"incident_id": _resolve_incident_id(raw_args.get("incident_id"))}
                    )
                    ver = get_next_plan_version(db, args.incident_id)
                    alloc_res = run_priority_equity_allocation(db, args.incident_id, plan_version=ver)
                    return {
                        "summary": f"Allocated {alloc_res.total_newly_allocated} units; unmet {alloc_res.total_unmet}",
                        "unmet": alloc_res.unmet_requirements,
                    }

                if tool_name == "validate_vehicle_assignment":
                    args = ToolValidateVehicleArgs.model_validate(raw_args)
                    v = db.scalar(select(Vehicle).where(Vehicle.registration_code == args.vehicle_code))
                    s = db.scalar(select(Supplier).where(Supplier.code == args.supplier_code))
                    c = db.scalar(select(ReliefCentre).where(ReliefCentre.code == args.centre_code))
                    it = db.scalar(select(SupplyItem).where(SupplyItem.code == args.item_code))
                    if not all([v, s, c, it]):
                        return {"summary": "Invalid entity codes", "valid": False}
                    ok, routes, msg = validate_vehicle_for_trip(
                        db, v, s, c,
                        [{"item_id": it.id, "category": it.category, "weight_kg": args.quantity * it.weight_kg_per_unit}],
                    )
                    return {"summary": msg, "valid": ok, "routes_found": len(routes)}

                if tool_name == "create_simulated_delivery_mission":
                    args = ToolIncidentIdArgs.model_validate(
                        {"incident_id": _resolve_incident_id(raw_args.get("incident_id"))}
                    )
                    ver = get_next_plan_version(db, args.incident_id)
                    fleet_res = plan_and_assign_missions(db, args.incident_id, plan_version=ver)
                    return {
                        "summary": f"Created {len(fleet_res.missions_created)} simulated missions",
                        "missions": fleet_res.missions_created,
                    }

                if tool_name == "trigger_replanning":
                    args = ToolTriggerReplanArgs.model_validate(raw_args)
                    payload: dict[str, Any] = {"reason": args.reason}
                    if args.event_type in {"bridge_closure", "hazard_change"}:
                        payload["edge_code"] = args.target_code
                        if args.event_type == "hazard_change":
                            payload["hazard_level"] = "high"
                    elif args.event_type == "vehicle_breakdown":
                        payload["registration_code"] = args.target_code
                    else:
                        return {"summary": "Use dedicated simulation controls for stock/demand edits", "executed": False}
                    res = inject_disruption_and_replan(
                        db,
                        incident_id=args.incident_id,
                        event_type=args.event_type,
                        payload=payload,
                    )
                    return {"summary": f"Replan v{res.get('plan_version')} complete", "affected": res.get("affected_missions", [])}

                return {"summary": "Tool rejected: not in allowlist", "error": f"Tool '{tool_name}' is not allowed."}
            except (ValidationError, ValueError) as exc:
                return {"summary": "Validation failed", "error": str(exc)}

        def deterministic_fallback(user_prompt: str) -> tuple[str, list[dict[str, Any]]]:
            inc_id = _resolve_incident_id(incident_id)
            ctx = execute_tool("get_incident_context", {"incident_id": inc_id})
            inv = execute_tool("get_available_inventory", {})
            haz = execute_tool("get_hazard_information", {})
            veh = execute_tool("get_vehicle_availability", {})
            calls = [
                {"tool": "get_incident_context", "arguments": {"incident_id": inc_id}, "result_summary": ctx["summary"]},
                {"tool": "get_available_inventory", "arguments": {}, "result_summary": inv["summary"]},
                {"tool": "get_hazard_information", "arguments": {}, "result_summary": haz["summary"]},
                {"tool": "get_vehicle_availability", "arguments": {}, "result_summary": veh["summary"]},
            ]
            unmet_reqs = [r for r in ctx["requirements"] if (r["required"] - r["delivered"] - r["allocated"]) > 0]
            avail_vehs = [v["code"] for v in veh["vehicles"] if v["status"] == "available"]
            text = (
                f"[Deterministic Operations Briefing] Incident '{ctx['incident']}' is '{ctx['status']}'. "
                f"Active unmet/unallocated demand rows: {len(unmet_reqs)}. "
                f"Closed corridors: {haz['closed'] or ['none']}. "
                f"Available vehicles: {avail_vehs or ['none']}. "
                f"(Responded deterministically to query: '{user_prompt[:80]}')"
            )
            return text, calls

        gem_res = self.gateway.run_tool_calling_copilot(
            prompt,
            ALLOWLISTED_TOOL_SCHEMAS,
            execute_tool,
            deterministic_fallback,
        )
        exec_rec = _record_execution(
            db,
            agent_id="agent_central_coordinator",
            agent_name="Central Command & Coordination Agent",
            task_type="copilot_tool_orchestration",
            triggering_event_id=None,
            input_payload={"prompt": prompt, "incident_id": incident_id},
            output_payload={"response": gem_res.text_output, "api_mode": gem_res.api_mode},
            prompt_version=gem_res.prompt_version,
            model_used=gem_res.model_used,
            fallback_used=gem_res.fallback_used,
            tool_calls=gem_res.tool_calls,
            final_status="fallback_completed" if gem_res.fallback_used else "completed",
            decision_summary=gem_res.text_output[:300],
            state_changes=[],
            error_message=gem_res.error_message,
            started_at=started,
            start_perf=t0,
        )
        db.commit()
        return {
            "answer": gem_res.text_output,
            "model_used": gem_res.model_used,
            "fallback_used": gem_res.fallback_used,
            "api_mode": gem_res.api_mode,
            "tool_calls": gem_res.tool_calls,
            "execution_id": exec_rec.id,
            "error_message": gem_res.error_message,
        }
