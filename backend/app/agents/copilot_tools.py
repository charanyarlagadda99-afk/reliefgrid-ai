from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.engine.allocation import run_priority_equity_allocation
from app.engine.fleet import plan_and_assign_missions, validate_vehicle_for_trip
from app.engine.plan_snapshots import get_next_plan_version
from app.engine.replanning import inject_disruption_and_replan
from app.engine.routing import TransportMode, calculate_candidate_routes
from app.models import (
    Incident,
    Inventory,
    ReliefCentre,
    RoadEdge,
    RoadNode,
    Supplier,
    SupplyItem,
    SupplyRequirement,
    Vehicle,
)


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


def resolve_incident_id(db: Session, arg_id: int | None, default_incident_id: int | None) -> int:
    """Resolve an explicit, default, or earliest persisted incident ID."""
    if arg_id:
        return arg_id
    if default_incident_id:
        return default_incident_id
    inc = db.scalar(select(Incident).order_by(Incident.id.asc()))
    if not inc:
        raise ValueError("No incident exists in database")
    return inc.id


def _handle_get_incident_context(
    db: Session, raw_args: dict[str, Any], default_incident_id: int | None, _parse_report_fn: Callable[[Session, str], Any]
) -> dict[str, Any]:
    args = ToolIncidentIdArgs.model_validate({"incident_id": resolve_incident_id(db, raw_args.get("incident_id"), default_incident_id)})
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


def _handle_get_available_inventory(
    db: Session, raw_args: dict[str, Any], _default_inc: int | None, _parse_fn: Callable[[Session, str], Any]
) -> dict[str, Any]:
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


def _handle_get_supplier_information(
    db: Session, _raw_args: dict[str, Any], _default_inc: int | None, _parse_fn: Callable[[Session, str], Any]
) -> dict[str, Any]:
    sups = db.scalars(select(Supplier)).all()
    return {
        "summary": f"{len(sups)} suppliers",
        "suppliers": [
            {"code": s.code, "name": s.name, "status": s.availability_status, "type": s.organisation_type}
            for s in sups
        ],
    }


def _handle_get_vehicle_availability(
    db: Session, _raw_args: dict[str, Any], _default_inc: int | None, _parse_fn: Callable[[Session, str], Any]
) -> dict[str, Any]:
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


def _handle_get_hazard_information(
    db: Session, _raw_args: dict[str, Any], _default_inc: int | None, _parse_fn: Callable[[Session, str], Any]
) -> dict[str, Any]:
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


def _handle_calculate_candidate_routes(
    db: Session, raw_args: dict[str, Any], _default_inc: int | None, _parse_fn: Callable[[Session, str], Any]
) -> dict[str, Any]:
    args = ToolCandidateRoutesArgs.model_validate(raw_args)
    n1 = db.scalar(select(RoadNode).where(RoadNode.code == args.origin_node_code))
    n2 = db.scalar(select(RoadNode).where(RoadNode.code == args.destination_node_code))
    if not n1 or not n2:
        return {"summary": "Unknown node code", "error": "Invalid origin or destination node code"}
    mode: TransportMode = "waterway" if args.mode == "waterway" else "road"
    opts = calculate_candidate_routes(db, n1.id, n2.id, mode=mode, max_alternatives=2)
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


def _handle_parse_incident_report(
    db: Session, raw_args: dict[str, Any], _default_inc: int | None, parse_fn: Callable[[Session, str], Any]
) -> dict[str, Any]:
    args = ToolParseIncidentArgs.model_validate(raw_args)
    parsed, _ = parse_fn(db, args.report_text)
    return {"summary": "Parsed report", "parsed": parsed.model_dump()}


def _handle_execute_allocation_optimisation(
    db: Session, raw_args: dict[str, Any], default_incident_id: int | None, _parse_fn: Callable[[Session, str], Any]
) -> dict[str, Any]:
    args = ToolIncidentIdArgs.model_validate({"incident_id": resolve_incident_id(db, raw_args.get("incident_id"), default_incident_id)})
    ver = get_next_plan_version(db, args.incident_id)
    alloc_res = run_priority_equity_allocation(db, args.incident_id, plan_version=ver)
    return {
        "summary": f"Allocated {alloc_res.total_newly_allocated} units; unmet {alloc_res.total_unmet}",
        "unmet": alloc_res.unmet_requirements,
    }


def _handle_validate_vehicle_assignment(
    db: Session, raw_args: dict[str, Any], _default_inc: int | None, _parse_fn: Callable[[Session, str], Any]
) -> dict[str, Any]:
    args = ToolValidateVehicleArgs.model_validate(raw_args)
    v = db.scalar(select(Vehicle).where(Vehicle.registration_code == args.vehicle_code))
    s = db.scalar(select(Supplier).where(Supplier.code == args.supplier_code))
    c = db.scalar(select(ReliefCentre).where(ReliefCentre.code == args.centre_code))
    it = db.scalar(select(SupplyItem).where(SupplyItem.code == args.item_code))
    if not (v and s and c and it):
        return {"summary": "Invalid entity codes", "valid": False}
    ok, routes, msg = validate_vehicle_for_trip(
        db,
        v,
        s,
        c,
        [{"item_id": it.id, "category": it.category, "weight_kg": args.quantity * it.weight_kg_per_unit}],
    )
    return {"summary": msg, "valid": ok, "routes_found": len(routes)}


def _handle_create_simulated_delivery_mission(
    db: Session, raw_args: dict[str, Any], default_incident_id: int | None, _parse_fn: Callable[[Session, str], Any]
) -> dict[str, Any]:
    args = ToolIncidentIdArgs.model_validate({"incident_id": resolve_incident_id(db, raw_args.get("incident_id"), default_incident_id)})
    ver = get_next_plan_version(db, args.incident_id)
    fleet_res = plan_and_assign_missions(db, args.incident_id, plan_version=ver)
    return {"summary": f"Created {len(fleet_res.missions_created)} simulated missions", "missions": fleet_res.missions_created}


def _handle_trigger_replanning(
    db: Session, raw_args: dict[str, Any], _default_inc: int | None, _parse_fn: Callable[[Session, str], Any]
) -> dict[str, Any]:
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
    res = inject_disruption_and_replan(db, incident_id=args.incident_id, event_type=args.event_type, payload=payload)
    return {"summary": f"Replan v{res.get('plan_version')} complete", "affected": res.get("affected_missions", [])}


_ToolFn = Callable[[Session, dict[str, Any], int | None, Callable[[Session, str], Any]], dict[str, Any]]
COPILOT_TOOL_HANDLERS: dict[str, _ToolFn] = {
    "get_incident_context": _handle_get_incident_context,
    "get_available_inventory": _handle_get_available_inventory,
    "get_supplier_information": _handle_get_supplier_information,
    "get_vehicle_availability": _handle_get_vehicle_availability,
    "get_hazard_information": _handle_get_hazard_information,
    "calculate_candidate_routes": _handle_calculate_candidate_routes,
    "parse_incident_report": _handle_parse_incident_report,
    "execute_allocation_optimisation": _handle_execute_allocation_optimisation,
    "validate_vehicle_assignment": _handle_validate_vehicle_assignment,
    "create_simulated_delivery_mission": _handle_create_simulated_delivery_mission,
    "trigger_replanning": _handle_trigger_replanning,
}


def execute_copilot_tool(
    db: Session,
    tool_name: str,
    raw_args: dict[str, Any],
    *,
    default_incident_id: int | None,
    parse_report_fn: Callable[[Session, str], Any],
) -> dict[str, Any]:
    """Validate tool name and arguments against the explicit allowlist and execute deterministically."""
    handler = COPILOT_TOOL_HANDLERS.get(tool_name)
    if handler is None:
        return {"summary": "Tool rejected: not in allowlist", "error": f"Tool '{tool_name}' is not allowed."}
    try:
        return handler(db, raw_args, default_incident_id, parse_report_fn)
    except (ValidationError, ValueError) as exc:
        return {"summary": "Validation failed", "error": str(exc)}


def run_deterministic_copilot_fallback(
    db: Session,
    user_prompt: str,
    *,
    default_incident_id: int | None,
    parse_report_fn: Callable[[Session, str], Any],
) -> tuple[str, list[dict[str, Any]]]:
    """Execute read-only operational tools deterministically when Gemini function calling is unavailable."""
    inc_id = resolve_incident_id(db, default_incident_id, None)
    ctx = execute_copilot_tool(db, "get_incident_context", {"incident_id": inc_id}, default_incident_id=inc_id, parse_report_fn=parse_report_fn)
    inv = execute_copilot_tool(db, "get_available_inventory", {}, default_incident_id=inc_id, parse_report_fn=parse_report_fn)
    haz = execute_copilot_tool(db, "get_hazard_information", {}, default_incident_id=inc_id, parse_report_fn=parse_report_fn)
    veh = execute_copilot_tool(db, "get_vehicle_availability", {}, default_incident_id=inc_id, parse_report_fn=parse_report_fn)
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
