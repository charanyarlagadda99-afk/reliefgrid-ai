from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Incident, ReliefCentre, SupplyItem, SupplyRequirement

ACCESSIBILITY_SCORES: dict[str, float] = {
    "open": 0.20,
    "restricted": 0.60,
    "critical_access": 0.90,
    "cut_off": 1.00,
}


def compute_requirement_priority(
    *,
    incident_severity: int,
    item_criticality: int,
    required_quantity: int,
    delivered_quantity: int,
    allocated_quantity: int,
    centre_coverage_ratio: float,
    population_affected: int,
    vulnerability_index: float,
    waiting_hours: float,
    accessibility_level: str,
) -> tuple[float, dict[str, Any]]:
    """
    Compute a transparent [0, 100] priority score and full factor breakdown.

    Population is log-normalized and capped at 6% weight so larger population centres
    cannot systematically starve smaller remote camps with high vulnerability.
    """
    settings = get_settings()

    rem = max(0, required_quantity - delivered_quantity)
    unallocated = max(0, rem - allocated_quantity)

    f_severity = min(1.0, max(0.0, incident_severity / 5.0))
    f_criticality = min(1.0, max(0.0, item_criticality / 5.0))
    f_unserved_gap = min(1.0, unallocated / max(1, required_quantity))
    f_equity_deficit = min(1.0, max(0.0, 1.0 - centre_coverage_ratio))
    f_vulnerability = min(1.0, max(0.0, vulnerability_index))
    f_population_log = min(1.0, math.log10(max(population_affected, 10)) / 4.5)
    f_waiting = min(1.0, max(0.0, waiting_hours / 24.0))
    f_accessibility = ACCESSIBILITY_SCORES.get(accessibility_level, 0.50)

    contributions = {
        "incident_severity": round(f_severity * settings.weight_severity * 100.0, 2),
        "item_criticality": round(f_criticality * settings.weight_criticality * 100.0, 2),
        "unserved_demand_ratio": round(f_unserved_gap * settings.weight_unserved_gap * 100.0, 2),
        "equity_coverage_deficit": round(f_equity_deficit * settings.weight_equity_deficit * 100.0, 2),
        "centre_vulnerability": round(f_vulnerability * settings.weight_vulnerability * 100.0, 2),
        "population_log_bounded": round(f_population_log * settings.weight_population_log * 100.0, 2),
        "waiting_time": round(f_waiting * settings.weight_waiting_time * 100.0, 2),
        "accessibility_constraint": round(f_accessibility * settings.weight_accessibility * 100.0, 2),
    }

    score = round(sum(contributions.values()), 2)
    explanation = (
        f"Severity {incident_severity}/5, criticality {item_criticality}/5, "
        f"vulnerability {vulnerability_index:.2f}, accessibility '{accessibility_level}', "
        f"centre coverage {centre_coverage_ratio * 100:.0f}%, waiting {waiting_hours:.1f}h."
    )
    breakdown = {
        "formula_version": "priority-v1.0",
        "score": score,
        "contributions": contributions,
        "raw_inputs": {
            "incident_severity": incident_severity,
            "item_criticality": item_criticality,
            "unallocated_ratio": round(f_unserved_gap, 3),
            "centre_coverage_ratio": round(centre_coverage_ratio, 3),
            "population_affected": population_affected,
            "vulnerability_index": round(vulnerability_index, 3),
            "waiting_hours": round(waiting_hours, 2),
            "accessibility_level": accessibility_level,
        },
        "explanation": explanation,
    }
    return score, breakdown


def recompute_incident_priorities(db: Session, incident_id: int) -> list[SupplyRequirement]:
    """Recompute and persist priority scores for all open requirements of an incident."""
    incident = db.get(Incident, incident_id)
    if not incident:
        raise ValueError(f"Incident {incident_id} not found")

    reqs = list(
        db.scalars(
            select(SupplyRequirement).where(SupplyRequirement.incident_id == incident_id)
        ).all()
    )
    if not reqs:
        return []

    centres = {c.id: c for c in db.scalars(select(ReliefCentre)).all()}
    items = {i.id: i for i in db.scalars(select(SupplyItem)).all()}

    # Compute current coverage ratio per centre across its requirements
    centre_totals: dict[int, tuple[int, int]] = {}
    for req in reqs:
        tot_req, tot_cov = centre_totals.get(req.relief_centre_id, (0, 0))
        covered = min(req.required_quantity, req.delivered_quantity + req.allocated_quantity)
        centre_totals[req.relief_centre_id] = (tot_req + req.required_quantity, tot_cov + covered)

    now = datetime.now(timezone.utc)
    for req in reqs:
        centre = centres[req.relief_centre_id]
        item = items[req.item_id]
        tot_req, tot_cov = centre_totals[req.relief_centre_id]
        coverage_ratio = (tot_cov / tot_req) if tot_req > 0 else 0.0

        waiting_since = req.waiting_since
        if waiting_since.tzinfo is None:
            waiting_since = waiting_since.replace(tzinfo=timezone.utc)
        waiting_hours = max(0.0, (now - waiting_since).total_seconds() / 3600.0)

        score, breakdown = compute_requirement_priority(
            incident_severity=incident.severity,
            item_criticality=item.criticality,
            required_quantity=req.required_quantity,
            delivered_quantity=req.delivered_quantity,
            allocated_quantity=req.allocated_quantity,
            centre_coverage_ratio=coverage_ratio,
            population_affected=centre.population_affected,
            vulnerability_index=centre.vulnerability_index,
            waiting_hours=waiting_hours,
            accessibility_level=centre.accessibility_level,
        )
        req.priority_score = score
        req.priority_breakdown = breakdown
        if req.status == "pending":
            req.status = "prioritised"

    db.flush()
    return sorted(reqs, key=lambda r: r.priority_score, reverse=True)
