from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class DataSourceType(str, Enum):
    LIVE_EXTERNAL = "live_external"
    USER_OBSERVATION = "user_observation"
    SEEDED_DEMO = "seeded_demo"
    SIMULATED_EVENT = "simulated_event"
    CALCULATED_ESTIMATE = "calculated_estimate"
    UNVERIFIED = "unverified"


class VerificationStatus(str, Enum):
    VERIFIED = "verified"
    ESTIMATED = "estimated"
    UNVERIFIED = "unverified"
    SIMULATED = "simulated"


class MissionStatus(str, Enum):
    PLANNED = "planned"
    ASSIGNED = "assigned"
    DISPATCHED = "dispatched"
    EN_ROUTE = "en_route"
    DELAYED = "delayed"
    REROUTED = "rerouted"
    REPLANNING_REQUIRED = "replanning_required"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    FAILED = "failed"


ALLOWED_MISSION_TRANSITIONS: dict[MissionStatus, set[MissionStatus]] = {
    MissionStatus.PLANNED: {
        MissionStatus.ASSIGNED,
        MissionStatus.REPLANNING_REQUIRED,
        MissionStatus.CANCELLED,
    },
    MissionStatus.ASSIGNED: {
        MissionStatus.DISPATCHED,
        MissionStatus.REROUTED,
        MissionStatus.REPLANNING_REQUIRED,
        MissionStatus.CANCELLED,
    },
    MissionStatus.DISPATCHED: {
        MissionStatus.EN_ROUTE,
        MissionStatus.DELAYED,
        MissionStatus.REROUTED,
        MissionStatus.REPLANNING_REQUIRED,
        MissionStatus.DELIVERED,
        MissionStatus.FAILED,
        MissionStatus.CANCELLED,
    },
    MissionStatus.EN_ROUTE: {
        MissionStatus.DELAYED,
        MissionStatus.REROUTED,
        MissionStatus.REPLANNING_REQUIRED,
        MissionStatus.DELIVERED,
        MissionStatus.FAILED,
    },
    MissionStatus.DELAYED: {
        MissionStatus.EN_ROUTE,
        MissionStatus.REROUTED,
        MissionStatus.REPLANNING_REQUIRED,
        MissionStatus.DELIVERED,
        MissionStatus.FAILED,
    },
    MissionStatus.REROUTED: {
        MissionStatus.EN_ROUTE,
        MissionStatus.DELAYED,
        MissionStatus.REPLANNING_REQUIRED,
        MissionStatus.DELIVERED,
        MissionStatus.FAILED,
    },
    MissionStatus.REPLANNING_REQUIRED: {
        MissionStatus.ASSIGNED,
        MissionStatus.REROUTED,
        MissionStatus.CANCELLED,
        MissionStatus.FAILED,
    },
    MissionStatus.DELIVERED: set(),
    MissionStatus.CANCELLED: set(),
    MissionStatus.FAILED: {MissionStatus.REPLANNING_REQUIRED},
}


def is_valid_mission_transition(current: str, target: str) -> bool:
    try:
        curr_enum = MissionStatus(current)
        tgt_enum = MissionStatus(target)
    except ValueError:
        return False
    if curr_enum == tgt_enum:
        return True
    return tgt_enum in ALLOWED_MISSION_TRANSITIONS.get(curr_enum, set())


# --- Incident & Natural Language Intake Schemas ---


class RequirementCreateInput(BaseModel):
    relief_centre_id: int = Field(ge=1)
    item_id: int = Field(ge=1)
    required_quantity: int = Field(ge=1, le=100_000)
    required_by_hours: int = Field(default=12, ge=1, le=240)


class IncidentCreateRequest(BaseModel):
    name: str = Field(min_length=3, max_length=160)
    incident_type: str = Field(default="flood", min_length=2, max_length=60)
    severity: int = Field(default=4, ge=1, le=5)
    description: str = Field(min_length=5, max_length=4000)
    geographical_area: str = Field(min_length=2, max_length=160)
    center_lat: float = Field(ge=-90.0, le=90.0)
    center_lon: float = Field(ge=-180.0, le=180.0)
    data_source: DataSourceType = DataSourceType.USER_OBSERVATION
    requirements: list[RequirementCreateInput] = Field(default_factory=list)


class NaturalLanguageReportRequest(BaseModel):
    report_text: str = Field(min_length=10, max_length=4000)
    reporter_source: str = Field(default="field_report", max_length=80)
    auto_create: bool = False
    confirmed_centre_id: int | None = Field(default=None, ge=1)
    confirmed_lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    confirmed_lon: float | None = Field(default=None, ge=-180.0, le=180.0)


class ParsedNeedItem(BaseModel):
    item_code: str | None = None
    item_name: str = Field(min_length=1, max_length=120)
    quantity: int | None = Field(default=None, ge=1, le=100_000)
    unit: str | None = Field(default=None, max_length=40)
    target_centre_name: str | None = Field(default=None, max_length=160)
    confidence_note: str = Field(default="")


class ParsedIncidentNeeds(BaseModel):
    incident_name: str = Field(min_length=3, max_length=160)
    incident_type: str = Field(min_length=2, max_length=60)
    recommended_severity: int = Field(ge=1, le=5)
    geographical_area: str = Field(min_length=2, max_length=160)
    affected_locations: list[str] = Field(default_factory=list)
    extracted_needs: list[ParsedNeedItem] = Field(default_factory=list)
    missing_or_ambiguous: list[str] = Field(default_factory=list)
    conflicting_details: list[str] = Field(default_factory=list)
    summary: str = Field(min_length=5, max_length=1000)


class ParseReportResponse(BaseModel):
    parsed: ParsedIncidentNeeds
    model_used: str
    fallback_used: bool
    provenance_label: str
    execution_id: int
    location_resolution_status: str = "unresolved"
    resolved_centre_codes: list[str] = Field(default_factory=list)
    created_incident_id: int | None = None
    detected_language: str = "en"
    canonical_report_text: str = ""
    translation_provider: str = "none"
    suggested_centres: list[dict[str, Any]] = Field(default_factory=list)
    similar_incidents: list[dict[str, Any]] = Field(default_factory=list)


class RouteQueryRequest(BaseModel):
    origin_node_id: int = Field(ge=1)
    destination_node_id: int = Field(ge=1)
    mode: Literal["road", "waterway", "any"] = "road"
    max_alternatives: int = Field(default=3, ge=1, le=5)


# --- Disruption & Operational Event Schemas ---


class BridgeClosureRequest(BaseModel):
    edge_id: int | None = Field(default=None, ge=1)
    edge_code: str | None = Field(default=None, max_length=60)
    reason: str = Field(default="Structural bridge closure / floodwaters over deck", min_length=3, max_length=240)
    idempotency_key: str | None = Field(default=None, max_length=120)
    auto_replan: bool = True


class VehicleFailureRequest(BaseModel):
    vehicle_id: int | None = Field(default=None, ge=1)
    registration_code: str | None = Field(default=None, max_length=40)
    reason: str = Field(default="Mechanical breakdown reported in transit", min_length=3, max_length=240)
    idempotency_key: str | None = Field(default=None, max_length=120)
    auto_replan: bool = True


class DemandIncreaseRequest(BaseModel):
    requirement_id: int | None = Field(default=None, ge=1)
    relief_centre_code: str | None = Field(default=None, max_length=40)
    item_code: str | None = Field(default=None, max_length=40)
    additional_quantity: int = Field(ge=1, le=50_000)
    reason: str = Field(default="Newly arrived displaced households at relief centre", min_length=3, max_length=240)
    idempotency_key: str | None = Field(default=None, max_length=120)
    auto_replan: bool = True


class StockReductionRequest(BaseModel):
    supplier_id: int | None = Field(default=None, ge=1)
    supplier_code: str | None = Field(default=None, max_length=40)
    item_code: str = Field(min_length=2, max_length=40)
    new_total_stock: int = Field(ge=0, le=500_000)
    reason: str = Field(default="Damaged/spoiled warehouse stock reported", min_length=3, max_length=240)
    idempotency_key: str | None = Field(default=None, max_length=120)
    auto_replan: bool = True


class HazardChangeRequest(BaseModel):
    edge_id: int | None = Field(default=None, ge=1)
    edge_code: str | None = Field(default=None, max_length=60)
    hazard_level: str = Field(pattern="^(none|low|moderate|high|critical)$")
    hazard_type: str = Field(default="floodwater_encroachment", max_length=80)
    weather_caution_factor: float = Field(default=1.4, ge=1.0, le=5.0)
    is_closed: bool = False
    idempotency_key: str | None = Field(default=None, max_length=120)
    auto_replan: bool = True


class DeliveryConfirmRequest(BaseModel):
    delivered_quantities: dict[int, int] | None = None  # allocation_id -> delivered qty (defaults to full allocated)
    notes: str = Field(default="Delivery confirmed by relief centre coordinator", max_length=300)

    @field_validator("delivered_quantities")
    @classmethod
    def check_positive_quantities(cls, value: dict[int, int] | None) -> dict[int, int] | None:
        if value is not None:
            for alloc_id, qty in value.items():
                if qty < 0 or qty > 100_000:
                    raise ValueError(f"Invalid delivered quantity {qty} for allocation {alloc_id}")
        return value


class SimulationAdvanceRequest(BaseModel):
    progress_increment_pct: float = Field(default=35.0, ge=5.0, le=100.0)


class InventoryAdjustRequest(BaseModel):
    total_stock: int = Field(ge=0, le=500_000)
    reason: str = Field(default="Manual inventory reconciliation", max_length=240)


class AICopilotRequest(BaseModel):
    prompt: str = Field(min_length=4, max_length=2000)
    incident_id: int | None = Field(default=None, ge=1)
