from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from sqlalchemy import select, update

from app.api.dependencies import DbSession, IncidentIdQuery, OperatorIdentity, get_incident_or_default
from app.engine.routing import calculate_candidate_routes
from app.models import (
    AuditRecord,
    Inventory,
    ReliefCentre,
    ResourceAllocation,
    RoadEdge,
    RoadNode,
    Supplier,
    SupplyItem,
    SupplyRequirement,
)
from app.schemas import InventoryAdjustRequest, RouteQueryRequest
from app.ws import ws_manager

router = APIRouter(tags=["resources"])


@router.get("/relief-centres")
def list_relief_centres(db: DbSession) -> list[dict[str, Any]]:
    centres = db.scalars(select(ReliefCentre).order_by(ReliefCentre.id.asc())).all()
    return [
        {
            "id": c.id,
            "code": c.code,
            "name": c.name,
            "location_name": c.location_name,
            "latitude": c.latitude,
            "longitude": c.longitude,
            "road_node_id": c.road_node_id,
            "population_affected": c.population_affected,
            "vulnerability_index": c.vulnerability_index,
            "vulnerability_notes": c.vulnerability_notes,
            "accessibility_level": c.accessibility_level,
            "accessibility_notes": c.accessibility_notes,
            "status": c.status,
            "data_source": c.data_source,
            "verification_status": c.verification_status,
        }
        for c in centres
    ]


@router.get("/items")
def list_supply_items(db: DbSession) -> list[dict[str, Any]]:
    items = db.scalars(select(SupplyItem).order_by(SupplyItem.id.asc())).all()
    return [
        {
            "id": i.id,
            "code": i.code,
            "name": i.name,
            "category": i.category,
            "unit": i.unit,
            "criticality": i.criticality,
            "weight_kg_per_unit": i.weight_kg_per_unit,
            "shelf_life_hours": i.shelf_life_hours,
            "handling_requirements": i.handling_requirements,
        }
        for i in items
    ]


@router.get("/suppliers")
def list_suppliers(db: DbSession) -> list[dict[str, Any]]:
    suppliers = db.scalars(select(Supplier).order_by(Supplier.id.asc())).all()
    items = {i.id: i for i in db.scalars(select(SupplyItem)).all()}
    invs = db.scalars(select(Inventory)).all()
    inv_by_sup: dict[int, list[dict[str, Any]]] = {}
    for inv in invs:
        item = items[inv.item_id]
        inv_by_sup.setdefault(inv.supplier_id, []).append(
            {
                "id": inv.id,
                "supplier_id": inv.supplier_id,
                "item_id": inv.item_id,
                "item_code": item.code,
                "item_name": item.name,
                "category": item.category,
                "unit": item.unit,
                "total_stock": inv.total_stock,
                "reserved_stock": inv.reserved_stock,
                "available_stock": inv.available_stock,
                "data_source": inv.data_source,
                "verification_status": inv.verification_status,
                "last_updated_at": inv.last_updated_at.isoformat(),
            }
        )
    return [
        {
            "id": s.id,
            "code": s.code,
            "name": s.name,
            "location_name": s.location_name,
            "latitude": s.latitude,
            "longitude": s.longitude,
            "road_node_id": s.road_node_id,
            "organisation_type": s.organisation_type,
            "availability_status": s.availability_status,
            "fulfilment_capacity_per_dispatch": s.fulfilment_capacity_per_dispatch,
            "data_source": s.data_source,
            "verification_status": s.verification_status,
            "inventory_items": inv_by_sup.get(s.id, []),
        }
        for s in suppliers
    ]


@router.patch("/inventory/{supplier_id}/{item_id}")
async def adjust_inventory(
    supplier_id: int,
    item_id: int,
    body: InventoryAdjustRequest,
    db: DbSession,
    operator: OperatorIdentity,
) -> dict[str, Any]:
    existing = db.scalar(select(Inventory).where(Inventory.supplier_id == supplier_id, Inventory.item_id == item_id))
    if not existing:
        raise HTTPException(status_code=404, detail="Inventory record not found")

    prev = {
        "total_stock": existing.total_stock,
        "reserved_stock": existing.reserved_stock,
        "available_stock": existing.available_stock,
    }
    now = datetime.now(timezone.utc)
    stmt = (
        update(Inventory)
        .where(
            Inventory.supplier_id == supplier_id,
            Inventory.item_id == item_id,
            Inventory.reserved_stock <= body.total_stock,
        )
        .values(
            total_stock=body.total_stock,
            available_stock=body.total_stock - Inventory.reserved_stock,
            data_source="user_observation",
            last_updated_at=now,
        )
    )
    res = db.execute(stmt)
    if res.rowcount != 1:
        db.rollback()
        db.expire(existing)
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot set total_stock ({body.total_stock}) below reserved_stock ({existing.reserved_stock}); "
                "use disruption stock-reduction for automatic replanning."
            ),
        )

    db.expire(existing)
    inv = db.scalar(select(Inventory).where(Inventory.supplier_id == supplier_id, Inventory.item_id == item_id))
    assert inv is not None
    actor_label = "warehouse_manager" if operator == "eoc_operator" else operator
    db.add(
        AuditRecord(
            actor_type="user",
            actor_id=actor_label,
            action="adjust_inventory",
            entity_type="inventory",
            entity_id=inv.id,
            previous_state=prev,
            new_state={"total_stock": inv.total_stock, "available_stock": inv.available_stock},
            reason=body.reason,
        )
    )
    db.commit()
    await ws_manager.broadcast("inventory_adjusted", {"supplier_id": supplier_id, "item_id": item_id})
    return {
        "supplier_id": supplier_id,
        "item_id": item_id,
        "total_stock": inv.total_stock,
        "reserved_stock": inv.reserved_stock,
        "available_stock": inv.available_stock,
    }


@router.get("/network")
def get_road_network(db: DbSession) -> dict[str, Any]:
    nodes = db.scalars(select(RoadNode).order_by(RoadNode.id.asc())).all()
    nodes_by_id = {n.id: n for n in nodes}
    edges = [e for e in db.scalars(select(RoadEdge).order_by(RoadEdge.id.asc())).all() if not e.code.endswith("-REV")]
    return {
        "nodes": [
            {
                "id": n.id,
                "code": n.code,
                "name": n.name,
                "node_type": n.node_type,
                "latitude": n.latitude,
                "longitude": n.longitude,
                "elevation_m": n.elevation_m,
            }
            for n in nodes
        ],
        "edges": [
            {
                "id": e.id,
                "code": e.code,
                "name": e.name,
                "from_node_id": e.from_node_id,
                "to_node_id": e.to_node_id,
                "from_coords": [nodes_by_id[e.from_node_id].latitude, nodes_by_id[e.from_node_id].longitude],
                "to_coords": [nodes_by_id[e.to_node_id].latitude, nodes_by_id[e.to_node_id].longitude],
                "distance_km": e.distance_km,
                "base_travel_time_min": e.base_travel_time_min,
                "road_type": e.road_type,
                "hazard_level": e.hazard_level,
                "hazard_type": e.hazard_type,
                "is_closed": e.is_closed,
                "closure_reason": e.closure_reason,
                "condition_status": e.condition_status,
                "weather_caution_factor": e.weather_caution_factor,
                "source": e.source,
            }
            for e in edges
        ],
    }


@router.post("/network/routes")
def query_candidate_routes(req: RouteQueryRequest, db: DbSession) -> dict[str, Any]:
    opts = calculate_candidate_routes(
        db,
        req.origin_node_id,
        req.destination_node_id,
        mode=req.mode,
        max_alternatives=req.max_alternatives,
    )
    return {
        "reachable": len(opts) > 0,
        "routes": [
            {
                "node_ids": r.node_ids,
                "edge_ids": r.edge_ids,
                "edge_codes": r.edge_codes,
                "coordinates": r.coordinates,
                "distance_km": r.distance_km,
                "estimated_travel_time_min": r.estimated_travel_time_min,
                "risk_score": r.risk_score,
                "risk_summary": r.risk_summary,
                "selection_reason": r.selection_reason,
                "hazard_records": r.hazard_records,
            }
            for r in opts
        ],
    }


@router.get("/allocations")
def list_allocations(db: DbSession, incident_id: IncidentIdQuery = None) -> dict[str, Any]:
    inc = get_incident_or_default(db, incident_id)
    reqs = list(db.scalars(select(SupplyRequirement).where(SupplyRequirement.incident_id == inc.id)).all())
    req_by_id = {r.id: r for r in reqs}
    centres = {c.id: c for c in db.scalars(select(ReliefCentre)).all()}
    sups = {s.id: s for s in db.scalars(select(Supplier)).all()}
    items = {i.id: i for i in db.scalars(select(SupplyItem)).all()}

    allocs = (
        db.scalars(
            select(ResourceAllocation)
            .where(ResourceAllocation.requirement_id.in_(list(req_by_id.keys())))
            .order_by(ResourceAllocation.id.desc())
        ).all()
        if req_by_id
        else []
    )

    unmet = [
        {
            "requirement_id": r.id,
            "relief_centre_code": centres[r.relief_centre_id].code,
            "relief_centre_name": centres[r.relief_centre_id].name,
            "item_code": items[r.item_id].code,
            "item_name": items[r.item_id].name,
            "required_quantity": r.required_quantity,
            "allocated_quantity": r.allocated_quantity,
            "delivered_quantity": r.delivered_quantity,
            "unmet_quantity": max(0, r.required_quantity - r.delivered_quantity - r.allocated_quantity),
            "priority_score": r.priority_score,
            "status": r.status,
        }
        for r in reqs
        if (r.required_quantity - r.delivered_quantity - r.allocated_quantity) > 0
    ]

    return {
        "incident_id": inc.id,
        "allocations": [
            {
                "id": a.id,
                "allocation_code": a.allocation_code,
                "requirement_id": a.requirement_id,
                "relief_centre_code": centres[req_by_id[a.requirement_id].relief_centre_id].code,
                "relief_centre_name": centres[req_by_id[a.requirement_id].relief_centre_id].name,
                "supplier_code": sups[a.supplier_id].code,
                "supplier_name": sups[a.supplier_id].name,
                "item_code": items[a.item_id].code,
                "item_name": items[a.item_id].name,
                "allocated_quantity": a.allocated_quantity,
                "delivered_quantity": a.delivered_quantity,
                "reservation_status": a.reservation_status,
                "allocation_score": a.allocation_score,
                "priority_factors": a.priority_factors,
                "plan_version": a.plan_version,
                "created_at": a.created_at.isoformat(),
            }
            for a in allocs
        ],
        "unmet_requirements": unmet,
    }
