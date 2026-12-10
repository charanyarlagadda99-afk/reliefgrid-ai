from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.engine.fleet import ACTIVE_MISSION_STATUSES
from app.models import (
    DeliveryMission,
    MissionPlanSnapshot,
    ReliefCentre,
    Supplier,
    SupplyItem,
    SupplyRequirement,
    Vehicle,
)

_WEIGHT_DIFF_EPSILON = 0.01


def get_next_plan_version(db: Session, incident_id: int) -> int:
    """Return the next monotonically increasing plan version number for an incident."""
    max_ver = db.scalar(
        select(func.max(MissionPlanSnapshot.plan_version)).where(MissionPlanSnapshot.incident_id == incident_id)
    )
    return int(max_ver or 0) + 1


def serialize_missions_for_snapshot(db: Session, incident_id: int) -> list[dict[str, Any]]:
    """Serialize all missions of an incident into a deterministic plan-snapshot payload."""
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
    """Persist an immutable point-in-time snapshot of requirements and delivery missions."""
    reqs = list(db.scalars(select(SupplyRequirement).where(SupplyRequirement.incident_id == incident_id)).all())
    missions_serialized = serialize_missions_for_snapshot(db, incident_id)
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


def _mission_was_modified(baseline: dict[str, Any], current: dict[str, Any]) -> bool:
    weight_delta = abs(float(baseline.get("total_weight_kg", 0)) - float(current.get("total_weight_kg", 0)))
    return (
        baseline["route_edge_ids"] != current["route_edge_ids"]
        or baseline["vehicle_code"] != current["vehicle_code"]
        or baseline["status"] != current["status"]
        or weight_delta > _WEIGHT_DIFF_EPSILON
    )


def _format_modified_mission(code: str, bm: dict[str, Any], nm: dict[str, Any], fallback_summary: str) -> dict[str, Any]:
    return {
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
        "reason": nm.get("replan_reason") or fallback_summary,
    }


def _collect_lifecycle_transitions(
    old_missions: dict[str, dict[str, Any]],
    baseline_missions: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    transitions: list[dict[str, Any]] = []
    for code, bm in baseline_missions.items():
        om = old_missions.get(code)
        if (
            om
            and om["status"] != bm["status"]
            and om["route_edge_ids"] == bm["route_edge_ids"]
            and om["vehicle_code"] == bm["vehicle_code"]
        ):
            transitions.append({"mission_code": code, "from_status": om["status"], "to_status": bm["status"]})
    return transitions


def compare_plan_snapshots(
    db: Session,
    incident_id: int,
    old_version: int | None = None,
    new_version: int | None = None,
) -> dict[str, Any]:
    """Compare two plan snapshot versions, separating routine lifecycle transitions from disruptions."""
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

    lifecycle_transitions = (
        _collect_lifecycle_transitions(old_snap_missions, baseline_missions) if use_pre_event else []
    )
    preserved: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    cancelled_or_failed: list[dict[str, Any]] = []
    newly_created: list[dict[str, Any]] = []

    for code, nm in new_missions.items():
        if code not in baseline_missions:
            newly_created.append(nm)
            continue
        bm = baseline_missions[code]
        if nm["status"] in {"cancelled", "failed"} and bm["status"] not in {"cancelled", "failed"}:
            cancelled_or_failed.append({"mission_code": code, "old": bm, "new": nm})
        elif _mission_was_modified(bm, nm):
            modified.append(_format_modified_mission(code, bm, nm, new_snap.summary))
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
