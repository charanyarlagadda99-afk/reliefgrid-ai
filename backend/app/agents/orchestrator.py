from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.copilot_tools import (
    ALLOWLISTED_TOOL_SCHEMAS,
    ToolCandidateRoutesArgs,
    ToolIncidentIdArgs,
    ToolItemFilterArgs,
    ToolParseIncidentArgs,
    ToolTriggerReplanArgs,
    ToolValidateVehicleArgs,
    execute_copilot_tool,
    run_deterministic_copilot_fallback,
)
from app.agents.gemini_client import GeminiLogisticsGateway
from app.agents.trace import AgentExecutionSpec, record_agent_execution
from app.engine.allocation import run_priority_equity_allocation
from app.engine.fleet import plan_and_assign_missions
from app.engine.priority import recompute_incident_priorities
from app.engine.replanning import get_next_plan_version, inject_disruption_and_replan, snapshot_plan_state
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
    Supplier,
    SupplyItem,
    SupplyRequirement,
)
from app.schemas import ParsedIncidentNeeds

__all__ = [
    "ALLOWLISTED_TOOL_SCHEMAS",
    "AllocationAgentResult",
    "FleetAgentResult",
    "HazardAssessmentResult",
    "IncidentAssessmentResult",
    "MultiAgentCoordinator",
    "RouteAssessmentResult",
    "SupplyDiscoveryResult",
    "ToolCandidateRoutesArgs",
    "ToolIncidentIdArgs",
    "ToolItemFilterArgs",
    "ToolParseIncidentArgs",
    "ToolTriggerReplanArgs",
    "ToolValidateVehicleArgs",
]

_WEATHER_CAUTION_HIGHLIGHT_THRESHOLD = 1.05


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


def _collect_reserved_corridor_pairs(db: Session, incident_id: int) -> list[tuple[int, int]]:
    reqs = {r.id: r for r in db.scalars(select(SupplyRequirement).where(SupplyRequirement.incident_id == incident_id)).all()}
    if not reqs:
        return []
    allocs = db.scalars(
        select(ResourceAllocation).where(
            ResourceAllocation.requirement_id.in_(list(reqs.keys())),
            ResourceAllocation.reservation_status == "reserved",
        )
    ).all()
    return sorted({(a.supplier_id, reqs[a.requirement_id].relief_centre_id) for a in allocs})


class MultiAgentCoordinator:
    """
    Coordinates the 6 specialist operational agents + Central Command Agent
    using typed intermediate handoffs against the shared SQLAlchemy state:

    IncidentNeeds -> HazardIntel -> SupplyIntel -> AllocationOpt -> RouteIntel -> FleetMission -> CentralCommand
    """

    def __init__(self, gateway: GeminiLogisticsGateway | None = None) -> None:
        self.gateway = gateway or GeminiLogisticsGateway()

    def parse_natural_language_report(
        self,
        db: Session,
        report_text: str,
        *,
        triggering_event_id: int | None = None,
    ) -> tuple[ParsedIncidentNeeds, AgentExecution]:
        started, t0 = datetime.now(timezone.utc), time.perf_counter()
        res = self.gateway.extract_structured_incident(report_text)
        parsed: ParsedIncidentNeeds = res.parsed_output

        summary = (
            f"Parsed '{parsed.incident_type}' report for '{parsed.geographical_area}' "
            f"(severity {parsed.recommended_severity}/5, {len(parsed.extracted_needs)} item(s))."
        )
        if res.fallback_used:
            summary += " [Deterministic fallback used]"

        exec_rec = record_agent_execution(
            db,
            AgentExecutionSpec(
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
                final_status="fallback_completed" if res.fallback_used else "completed",
                decision_summary=summary,
                state_changes=["structured_needs_extracted"],
                error_message=res.error_message,
                started_at=started,
                start_perf=t0,
            ),
        )
        return parsed, exec_rec

    def run_incident_assessment(
        self,
        db: Session,
        incident_id: int,
        *,
        triggering_event_id: int | None = None,
    ) -> IncidentAssessmentResult:
        started, t0 = datetime.now(timezone.utc), time.perf_counter()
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
        exec_rec = record_agent_execution(
            db,
            AgentExecutionSpec(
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
            ),
        )
        return IncidentAssessmentResult(
            incident_id=incident_id,
            prioritised_count=len(reqs),
            top_requirements=top_reqs,
            execution_id=exec_rec.id,
        )

    def run_hazard_assessment(
        self,
        db: Session,
        *,
        force_weather_refresh: bool = False,
        triggering_event_id: int | None = None,
    ) -> HazardAssessmentResult:
        started, t0 = datetime.now(timezone.utc), time.perf_counter()
        weather_obs = refresh_all_centre_weather(db, force_refresh=force_weather_refresh)
        edges = list(db.scalars(select(RoadEdge)).all())
        closed = sorted({e.code for e in edges if e.is_closed and not e.code.endswith("-REV")})
        high_haz = sorted({e.code for e in edges if e.hazard_level in {"high", "critical"} and not e.is_closed and not e.code.endswith("-REV")})
        unknown = sorted({e.code for e in edges if e.condition_status == "unknown_unverified" and not e.code.endswith("-REV")})
        weather_cautioned = sorted(
            {e.code for e in edges if e.weather_caution_factor > _WEATHER_CAUTION_HIGHLIGHT_THRESHOLD and not e.is_closed and not e.code.endswith("-REV")}
        )

        exec_rec = record_agent_execution(
            db,
            AgentExecutionSpec(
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
            ),
        )
        return HazardAssessmentResult(
            weather_observations=weather_obs,
            closed_edges=closed,
            high_hazard_edges=high_haz,
            unknown_condition_edges=unknown,
            weather_caution_edges=weather_cautioned,
            execution_id=exec_rec.id,
        )

    def run_supply_intelligence(
        self,
        db: Session,
        incident_id: int,
        *,
        triggering_event_id: int | None = None,
    ) -> SupplyDiscoveryResult:
        started, t0 = datetime.now(timezone.utc), time.perf_counter()
        avail_suppliers = [s for s in db.scalars(select(Supplier)).all() if s.availability_status != "unavailable"]
        invs = list(db.scalars(select(Inventory)).all())
        items = {i.id: i for i in db.scalars(select(SupplyItem)).all()}
        reqs = list(db.scalars(select(SupplyRequirement).where(SupplyRequirement.incident_id == incident_id)).all())

        sup_by_id = {s.id: s for s in avail_suppliers}
        supplier_catalog = [
            {
                "supplier_id": s.id,
                "supplier_code": s.code,
                "name": s.name,
                "location": s.location_name,
                "capacity_per_dispatch": s.fulfilment_capacity_per_dispatch,
                "availability_status": s.availability_status,
            }
            for s in avail_suppliers
        ]

        avail_by_item: dict[int, int] = {}
        candidate_options: list[dict[str, Any]] = []
        for inv in invs:
            if inv.supplier_id not in sup_by_id:
                continue
            avail_by_item[inv.item_id] = avail_by_item.get(inv.item_id, 0) + inv.available_stock
            if inv.available_stock > 0:
                item, sup = items[inv.item_id], sup_by_id[inv.supplier_id]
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

        shortages = [
            {
                "item_code": items[item_id].code,
                "item_name": items[item_id].name,
                "needed": needed,
                "available": avail_by_item.get(item_id, 0),
                "deficit": needed - avail_by_item.get(item_id, 0),
            }
            for item_id, needed in unalloc_by_item.items()
            if needed > avail_by_item.get(item_id, 0)
        ]

        total_avail = sum(avail_by_item.values())
        disc_ts = datetime.now(timezone.utc).isoformat()
        exec_rec = record_agent_execution(
            db,
            AgentExecutionSpec(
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
            ),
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

    def run_allocation_agent(
        self,
        db: Session,
        incident_id: int,
        *,
        plan_version: int,
        supply_discovery: SupplyDiscoveryResult | None = None,
        triggering_event_id: int | None = None,
    ) -> AllocationAgentResult:
        started, t0 = datetime.now(timezone.utc), time.perf_counter()
        eligible_ids = set(supply_discovery.eligible_supplier_ids) if supply_discovery else None
        alloc_summary = run_priority_equity_allocation(
            db, incident_id, plan_version=plan_version, eligible_supplier_ids=eligible_ids
        )
        corridor_pairs = _collect_reserved_corridor_pairs(db, incident_id)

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

        exec_rec = record_agent_execution(
            db,
            AgentExecutionSpec(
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
            ),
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

    def run_route_intelligence(
        self,
        db: Session,
        incident_id: int,
        *,
        corridor_pairs: list[tuple[int, int]] | None = None,
        hazard_result: HazardAssessmentResult | None = None,
        triggering_event_id: int | None = None,
    ) -> tuple[RouteAssessmentResult, dict[tuple[int, int, TransportMode], list[RouteOption]]]:
        started, t0 = datetime.now(timezone.utc), time.perf_counter()
        mode_graphs = build_all_mode_graphs(db, modes=("road", "waterway"))
        edges = list(mode_graphs["road"][2].values())
        open_cnt = sum(1 for e in edges if not e.is_closed)
        closed_cnt = sum(1 for e in edges if e.is_closed)

        suppliers = {s.id: s for s in db.scalars(select(Supplier)).all()}
        centres = {c.id: c for c in db.scalars(select(ReliefCentre)).all()}
        pairs = _collect_reserved_corridor_pairs(db, incident_id) if corridor_pairs is None else corridor_pairs

        precomputed: dict[tuple[int, int, TransportMode], list[RouteOption]] = {}
        corridors_evaluated: list[dict[str, Any]] = []
        unreachable_corridors: list[dict[str, Any]] = []

        for sup_id, rc_id in pairs:
            sup, rc = suppliers.get(sup_id), centres.get(rc_id)
            if not sup or not rc or not sup.road_node_id or not rc.road_node_id:
                continue
            for mode in ("road", "waterway"):
                opts = calculate_candidate_routes(
                    db, sup.road_node_id, rc.road_node_id, mode=mode, max_alternatives=3, preloaded_graph=mode_graphs[mode]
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
        exec_rec = record_agent_execution(
            db,
            AgentExecutionSpec(
                agent_id="agent_route_intel",
                agent_name="Route Intelligence Agent",
                task_type="evaluate_hazard_aware_routes",
                triggering_event_id=triggering_event_id,
                input_payload={
                    "incident_id": incident_id,
                    "handoff_hazard_execution_id": hazard_result.execution_id if hazard_result else None,
                    "corridor_pairs_requested": len(pairs),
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
            ),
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
        started, t0 = datetime.now(timezone.utc), time.perf_counter()
        fleet_res = plan_and_assign_missions(
            db, incident_id, plan_version=plan_version, precomputed_routes=precomputed_routes
        )
        exec_rec = record_agent_execution(
            db,
            AgentExecutionSpec(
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
            ),
        )
        return FleetAgentResult(
            missions_created=len(fleet_res.missions_created),
            missions_reclaimed=len(fleet_res.missions_reclaimed),
            unassigned_trips=len(fleet_res.unassigned_trips),
            consumed_route_execution_id=route_assessment.execution_id if route_assessment else None,
            execution_id=exec_rec.id,
        )

    def run_full_coordination_pipeline(
        self,
        db: Session,
        incident_id: int,
        *,
        force_weather_refresh: bool = False,
    ) -> dict[str, Any]:
        """Run all 6 specialist agents in dependency order and persist snapshot & trace."""
        started, t0 = datetime.now(timezone.utc), time.perf_counter()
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
        inc_res = self.run_incident_assessment(db, incident_id, triggering_event_id=evt.id)
        haz_res = self.run_hazard_assessment(db, force_weather_refresh=force_weather_refresh, triggering_event_id=evt.id)
        sup_res = self.run_supply_intelligence(db, incident_id, triggering_event_id=evt.id)
        alloc_res = self.run_allocation_agent(
            db, incident_id, plan_version=plan_version, supply_discovery=sup_res, triggering_event_id=evt.id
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
        snapshot_plan_state(db, incident_id, plan_version=plan_version, trigger_event_id=evt.id, summary=summary_msg)
        evt.processing_status = "processed"
        evt.processed_at = datetime.now(timezone.utc)

        coord_exec = record_agent_execution(
            db,
            AgentExecutionSpec(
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
            ),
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
        started, t0 = datetime.now(timezone.utc), time.perf_counter()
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
        exec_rec = record_agent_execution(
            db,
            AgentExecutionSpec(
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
            ),
        )
        db.commit()
        res["coordinator_execution_id"] = exec_rec.id
        res["replan_explanation"] = gem_res.text_output or det_summary
        res["explanation_fallback_used"] = gem_res.fallback_used
        return res

    def run_copilot_query(self, db: Session, prompt: str, incident_id: int | None = None) -> dict[str, Any]:
        """Run allowlisted tool-calling Gemini operations copilot with deterministic fallback."""
        started, t0 = datetime.now(timezone.utc), time.perf_counter()
        gem_res = self.gateway.run_tool_calling_copilot(
            prompt,
            ALLOWLISTED_TOOL_SCHEMAS,
            lambda name, raw_args: execute_copilot_tool(
                db,
                name,
                raw_args,
                default_incident_id=incident_id,
                parse_report_fn=self.parse_natural_language_report,
            ),
            lambda user_prompt: run_deterministic_copilot_fallback(
                db,
                user_prompt,
                default_incident_id=incident_id,
                parse_report_fn=self.parse_natural_language_report,
            ),
        )
        exec_rec = record_agent_execution(
            db,
            AgentExecutionSpec(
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
            ),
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
