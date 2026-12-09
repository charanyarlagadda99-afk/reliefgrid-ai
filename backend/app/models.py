from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    incident_type: Mapped[str] = mapped_column(String(60))  # flood, landslide, cyclone, earthquake, etc.
    severity: Mapped[int] = mapped_column(Integer)  # 1..5
    description: Mapped[str] = mapped_column(Text)
    geographical_area: Mapped[str] = mapped_column(String(160))
    center_lat: Mapped[float] = mapped_column(Float)
    center_lon: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(40), default="detected", index=True)
    data_source: Mapped[str] = mapped_column(String(40), default="user_observation")
    verification_status: Mapped[str] = mapped_column(String(40), default="unverified")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    requirements: Mapped[list[SupplyRequirement]] = relationship(back_populates="incident", cascade="all, delete-orphan")
    missions: Mapped[list[DeliveryMission]] = relationship(back_populates="incident")

    __table_args__ = (
        CheckConstraint("severity >= 1 AND severity <= 5", name="ck_incident_severity_range"),
    )


class ReliefCentre(Base):
    __tablename__ = "relief_centres"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    location_name: Mapped[str] = mapped_column(String(160))
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    road_node_id: Mapped[int | None] = mapped_column(ForeignKey("road_nodes.id", ondelete="SET NULL"), nullable=True)
    population_affected: Mapped[int] = mapped_column(Integer, default=0)
    vulnerability_index: Mapped[float] = mapped_column(Float, default=0.5)
    vulnerability_notes: Mapped[str] = mapped_column(Text, default="")
    accessibility_level: Mapped[str] = mapped_column(String(40), default="open")  # open, restricted, critical_access, cut_off
    accessibility_notes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(40), default="active")
    data_source: Mapped[str] = mapped_column(String(40), default="seeded_demo")
    verification_status: Mapped[str] = mapped_column(String(40), default="simulated")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    requirements: Mapped[list[SupplyRequirement]] = relationship(back_populates="relief_centre")

    __table_args__ = (
        CheckConstraint("population_affected >= 0", name="ck_rc_population_nonneg"),
        CheckConstraint("vulnerability_index >= 0.0 AND vulnerability_index <= 1.0", name="ck_rc_vuln_range"),
    )


class SupplyItem(Base):
    __tablename__ = "supply_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(140))
    category: Mapped[str] = mapped_column(String(60))  # water, medical, food, shelter, power, sanitation
    unit: Mapped[str] = mapped_column(String(40))
    criticality: Mapped[int] = mapped_column(Integer, default=3)  # 1..5
    weight_kg_per_unit: Mapped[float] = mapped_column(Float, default=10.0)
    shelf_life_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    handling_requirements: Mapped[str] = mapped_column(String(160), default="standard")

    __table_args__ = (
        CheckConstraint("criticality >= 1 AND criticality <= 5", name="ck_item_criticality_range"),
        CheckConstraint("weight_kg_per_unit > 0", name="ck_item_weight_pos"),
    )


class Supplier(Base):
    __tablename__ = "suppliers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    location_name: Mapped[str] = mapped_column(String(160))
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    road_node_id: Mapped[int | None] = mapped_column(ForeignKey("road_nodes.id", ondelete="SET NULL"), nullable=True)
    organisation_type: Mapped[str] = mapped_column(String(60), default="government_depot")
    availability_status: Mapped[str] = mapped_column(String(40), default="available")  # available, limited, unavailable
    fulfilment_capacity_per_dispatch: Mapped[int] = mapped_column(Integer, default=5000)
    data_source: Mapped[str] = mapped_column(String(40), default="seeded_demo")
    verification_status: Mapped[str] = mapped_column(String(40), default="simulated")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    inventory_items: Mapped[list[Inventory]] = relationship(back_populates="supplier", cascade="all, delete-orphan")


class Inventory(Base):
    __tablename__ = "inventory"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("supply_items.id", ondelete="CASCADE"), index=True)
    total_stock: Mapped[int] = mapped_column(Integer, default=0)
    reserved_stock: Mapped[int] = mapped_column(Integer, default=0)
    available_stock: Mapped[int] = mapped_column(Integer, default=0)
    data_source: Mapped[str] = mapped_column(String(40), default="seeded_demo")
    verification_status: Mapped[str] = mapped_column(String(40), default="simulated")
    last_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    supplier: Mapped[Supplier] = relationship(back_populates="inventory_items")
    item: Mapped[SupplyItem] = relationship()

    __table_args__ = (
        UniqueConstraint("supplier_id", "item_id", name="uq_inventory_supplier_item"),
        CheckConstraint("total_stock >= 0", name="ck_inv_total_nonneg"),
        CheckConstraint("reserved_stock >= 0", name="ck_inv_reserved_nonneg"),
        CheckConstraint("reserved_stock <= total_stock", name="ck_inv_reserved_le_total"),
        CheckConstraint("available_stock = total_stock - reserved_stock", name="ck_inv_available_invariant"),
    )


class RoadNode(Base):
    __tablename__ = "road_nodes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    node_type: Mapped[str] = mapped_column(String(40))  # hub, junction, bridge, relief_centre, supplier
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    elevation_m: Mapped[float] = mapped_column(Float, default=50.0)
    data_source: Mapped[str] = mapped_column(String(40), default="seeded_demo")


class RoadEdge(Base):
    __tablename__ = "road_edges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    from_node_id: Mapped[int] = mapped_column(ForeignKey("road_nodes.id", ondelete="CASCADE"), index=True)
    to_node_id: Mapped[int] = mapped_column(ForeignKey("road_nodes.id", ondelete="CASCADE"), index=True)
    distance_km: Mapped[float] = mapped_column(Float)
    base_travel_time_min: Mapped[float] = mapped_column(Float)
    road_type: Mapped[str] = mapped_column(String(40), default="arterial")  # highway, arterial, bridge, rural_road, waterway
    hazard_level: Mapped[str] = mapped_column(String(40), default="none")  # none, low, moderate, high, critical
    hazard_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    is_closed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    closure_reason: Mapped[str | None] = mapped_column(String(240), nullable=True)
    condition_status: Mapped[str] = mapped_column(String(40), default="clear_no_known_hazard")
    weather_caution_factor: Mapped[float] = mapped_column(Float, default=1.0)
    source: Mapped[str] = mapped_column(String(40), default="seeded_demo")
    verification_status: Mapped[str] = mapped_column(String(40), default="simulated")
    last_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    from_node: Mapped[RoadNode] = relationship(foreign_keys=[from_node_id])
    to_node: Mapped[RoadNode] = relationship(foreign_keys=[to_node_id])

    __table_args__ = (
        CheckConstraint("distance_km > 0", name="ck_edge_distance_pos"),
        CheckConstraint("base_travel_time_min > 0", name="ck_edge_time_pos"),
        CheckConstraint("weather_caution_factor >= 1.0", name="ck_edge_weather_factor"),
    )


class Vehicle(Base):
    __tablename__ = "vehicles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    registration_code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(140))
    vehicle_type: Mapped[str] = mapped_column(String(40))  # heavy_truck, 4x4_utility, refrigerated_van, rescue_boat
    capacity_kg: Mapped[float] = mapped_column(Float)
    supported_categories: Mapped[list[str]] = mapped_column(JSON, default=list)
    speed_kmh: Mapped[float] = mapped_column(Float, default=45.0)
    current_lat: Mapped[float] = mapped_column(Float)
    current_lon: Mapped[float] = mapped_column(Float)
    current_node_id: Mapped[int | None] = mapped_column(ForeignKey("road_nodes.id", ondelete="SET NULL"), nullable=True)
    home_base_node_id: Mapped[int | None] = mapped_column(ForeignKey("road_nodes.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="available", index=True)
    current_mission_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    data_source: Mapped[str] = mapped_column(String(40), default="seeded_demo")
    verification_status: Mapped[str] = mapped_column(String(40), default="simulated")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    __table_args__ = (
        CheckConstraint("capacity_kg > 0", name="ck_vehicle_cap_pos"),
        CheckConstraint("speed_kmh > 0", name="ck_vehicle_speed_pos"),
    )


class SupplyRequirement(Base):
    __tablename__ = "supply_requirements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    relief_centre_id: Mapped[int] = mapped_column(ForeignKey("relief_centres.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("supply_items.id", ondelete="CASCADE"), index=True)
    required_quantity: Mapped[int] = mapped_column(Integer)
    allocated_quantity: Mapped[int] = mapped_column(Integer, default=0)
    delivered_quantity: Mapped[int] = mapped_column(Integer, default=0)
    remaining_quantity: Mapped[int] = mapped_column(Integer)
    priority_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    priority_breakdown: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    unit: Mapped[str] = mapped_column(String(40))
    required_by_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(40), default="pending", index=True)
    waiting_since: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    data_source: Mapped[str] = mapped_column(String(40), default="user_observation")
    verification_status: Mapped[str] = mapped_column(String(40), default="unverified")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    incident: Mapped[Incident] = relationship(back_populates="requirements")
    relief_centre: Mapped[ReliefCentre] = relationship(back_populates="requirements")
    item: Mapped[SupplyItem] = relationship()

    __table_args__ = (
        UniqueConstraint("incident_id", "relief_centre_id", "item_id", name="uq_req_incident_centre_item"),
        CheckConstraint("required_quantity > 0", name="ck_req_qty_pos"),
        CheckConstraint("allocated_quantity >= 0", name="ck_req_alloc_nonneg"),
        CheckConstraint("delivered_quantity >= 0", name="ck_req_deliv_nonneg"),
        CheckConstraint("remaining_quantity >= 0", name="ck_req_rem_nonneg"),
    )


class ResourceAllocation(Base):
    __tablename__ = "resource_allocations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    allocation_code: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("supply_requirements.id", ondelete="CASCADE"), index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("supply_items.id", ondelete="CASCADE"), index=True)
    allocated_quantity: Mapped[int] = mapped_column(Integer)
    delivered_quantity: Mapped[int] = mapped_column(Integer, default=0)
    reservation_status: Mapped[str] = mapped_column(String(40), default="reserved", index=True)
    allocation_score: Mapped[float] = mapped_column(Float, default=0.0)
    priority_factors: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    plan_version: Mapped[int] = mapped_column(Integer, default=1)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    requirement: Mapped[SupplyRequirement] = relationship()
    supplier: Mapped[Supplier] = relationship()
    item: Mapped[SupplyItem] = relationship()

    __table_args__ = (
        CheckConstraint("allocated_quantity > 0", name="ck_alloc_qty_pos"),
        CheckConstraint("delivered_quantity >= 0", name="ck_alloc_deliv_nonneg"),
        CheckConstraint("delivered_quantity <= allocated_quantity", name="ck_alloc_deliv_le_alloc"),
    )


class DeliveryMission(Base):
    __tablename__ = "delivery_missions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mission_code: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id", ondelete="SET NULL"), nullable=True, index=True)
    origin_supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id", ondelete="CASCADE"))
    destination_centre_id: Mapped[int] = mapped_column(ForeignKey("relief_centres.id", ondelete="CASCADE"))
    origin_node_id: Mapped[int | None] = mapped_column(ForeignKey("road_nodes.id", ondelete="SET NULL"), nullable=True)
    destination_node_id: Mapped[int | None] = mapped_column(ForeignKey("road_nodes.id", ondelete="SET NULL"), nullable=True)
    allocated_supplies: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    total_weight_kg: Mapped[float] = mapped_column(Float, default=0.0)
    route_node_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    route_edge_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    route_coordinates: Mapped[list[list[float]]] = mapped_column(JSON, default=list)
    alternative_routes: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    estimated_distance_km: Mapped[float] = mapped_column(Float, default=0.0)
    estimated_travel_time_min: Mapped[float] = mapped_column(Float, default=0.0)
    route_risk_score: Mapped[float] = mapped_column(Float, default=0.0)
    route_risk_summary: Mapped[str] = mapped_column(Text, default="")
    route_selection_reason: Mapped[str] = mapped_column(Text, default="")
    estimated_departure: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    estimated_arrival: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    actual_delivery_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    progress_pct: Mapped[float] = mapped_column(Float, default=0.0)
    current_lat: Mapped[float] = mapped_column(Float, default=0.0)
    current_lon: Mapped[float] = mapped_column(Float, default=0.0)
    mission_status: Mapped[str] = mapped_column(String(40), default="planned", index=True)
    plan_version: Mapped[int] = mapped_column(Integer, default=1)
    parent_mission_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    replan_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)
    data_source: Mapped[str] = mapped_column(String(40), default="calculated_estimate")
    verification_status: Mapped[str] = mapped_column(String(40), default="simulated")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    incident: Mapped[Incident] = relationship(back_populates="missions")
    vehicle: Mapped[Vehicle | None] = relationship()
    origin_supplier: Mapped[Supplier] = relationship()
    destination_centre: Mapped[ReliefCentre] = relationship()

    __table_args__ = (
        CheckConstraint("total_weight_kg >= 0", name="ck_mission_weight_nonneg"),
        CheckConstraint("progress_pct >= 0.0 AND progress_pct <= 100.0", name="ck_mission_progress_range"),
    )


class OperationalEvent(Base):
    __tablename__ = "operational_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(60), index=True)
    entity_type: Mapped[str] = mapped_column(String(60))
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    source: Mapped[str] = mapped_column(String(60), default="operator")
    idempotency_key: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    processing_status: Mapped[str] = mapped_column(String(40), default="pending", index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MissionPlanSnapshot(Base):
    __tablename__ = "mission_plan_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    plan_version: Mapped[int] = mapped_column(Integer)
    trigger_event_id: Mapped[int | None] = mapped_column(ForeignKey("operational_events.id", ondelete="SET NULL"), nullable=True)
    summary: Mapped[str] = mapped_column(Text)
    total_required: Mapped[int] = mapped_column(Integer, default=0)
    total_allocated: Mapped[int] = mapped_column(Integer, default=0)
    total_unmet: Mapped[int] = mapped_column(Integer, default=0)
    active_mission_count: Mapped[int] = mapped_column(Integer, default=0)
    snapshot_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    __table_args__ = (
        UniqueConstraint("incident_id", "plan_version", name="uq_snapshot_incident_version"),
    )


class AgentExecution(Base):
    __tablename__ = "agent_executions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_id: Mapped[str] = mapped_column(String(60), index=True)
    agent_name: Mapped[str] = mapped_column(String(120))
    task_id: Mapped[str] = mapped_column(String(64), index=True)
    triggering_event_id: Mapped[int | None] = mapped_column(ForeignKey("operational_events.id", ondelete="SET NULL"), nullable=True, index=True)
    task_type: Mapped[str] = mapped_column(String(80))
    input_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    output_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    prompt_version: Mapped[str | None] = mapped_column(String(60), nullable=True)
    model_used: Mapped[str | None] = mapped_column(String(80), nullable=True)
    fallback_used: Mapped[bool] = mapped_column(Boolean, default=False)
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    validation_status: Mapped[str] = mapped_column(String(40), default="passed")
    final_status: Mapped[str] = mapped_column(String(40), default="completed", index=True)
    decision_summary: Mapped[str] = mapped_column(Text, default="")
    state_changes: Mapped[list[str]] = mapped_column(JSON, default=list)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)


class AuditRecord(Base):
    __tablename__ = "audit_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_type: Mapped[str] = mapped_column(String(40))  # agent, user, system
    actor_id: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(80), index=True)
    entity_type: Mapped[str] = mapped_column(String(60))
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    previous_state: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    new_state: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)


class WeatherObservation(Base):
    __tablename__ = "weather_observations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    location_name: Mapped[str] = mapped_column(String(120), index=True)
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    temperature_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    precipitation_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_speed_kmh: Mapped[float | None] = mapped_column(Float, nullable=True)
    weather_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    weather_summary: Mapped[str] = mapped_column(String(200), default="Unknown")
    hazard_advisory_level: Mapped[str] = mapped_column(String(40), default="none")
    is_forecast: Mapped[bool] = mapped_column(Boolean, default=False)
    observation_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    source: Mapped[str] = mapped_column(String(60), default="open_meteo")
    data_status: Mapped[str] = mapped_column(String(40), default="live_external")


class AuthSession(Base):
    """Server-side persistent operator/admin browser session backed by shared PostgreSQL/SQLite."""

    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    username: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(32), default="operator")
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RateLimitBucket(Base):
    """Atomic shared fixed-window rate-limit counter across independent serverless instances."""

    __tablename__ = "rate_limit_buckets"

    bucket_key: Mapped[str] = mapped_column(String(180), primary_key=True)
    window_start: Mapped[int] = mapped_column(Integer, index=True)
    request_count: Mapped[int] = mapped_column(Integer, default=1)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


Index("ix_req_incident_priority", SupplyRequirement.incident_id, SupplyRequirement.priority_score.desc())
Index("ix_weather_loc_retrieved", WeatherObservation.location_name, WeatherObservation.retrieved_at.desc())
Index("ix_mission_incident_status", DeliveryMission.incident_id, DeliveryMission.mission_status)
Index("ix_audit_action_entity", AuditRecord.action, AuditRecord.entity_type, AuditRecord.entity_id)
Index("ix_alloc_req_status", ResourceAllocation.requirement_id, ResourceAllocation.reservation_status)
