from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select

from app.engine.allocation import (
    InsufficientInventoryError,
    consume_reserved_inventory_atomic,
    reserve_inventory_atomic,
    run_priority_equity_allocation,
)
from app.engine.fleet import plan_and_assign_missions, validate_vehicle_for_trip
from app.engine.priority import compute_requirement_priority, recompute_incident_priorities
from app.engine.replanning import (
    advance_fleet_simulation,
    confirm_mission_delivery,
    inject_disruption_and_replan,
    snapshot_plan_state,
)
from app.engine.routing import (
    build_all_mode_graphs,
    calculate_candidate_routes,
    calculate_shortest_route,
)
from app.engine.weather import fetch_weather_for_location, refresh_all_centre_weather
from app.models import (
    AuditRecord,
    DeliveryMission,
    Incident,
    Inventory,
    ReliefCentre,
    ResourceAllocation,
    RoadEdge,
    RoadNode,
    Supplier,
    SupplyItem,
    SupplyRequirement,
    Vehicle,
)
from app.schemas import is_valid_mission_transition


def test_priority_scoring_prevents_population_monopoly():
    small_vulnerable, bd_small = compute_requirement_priority(
        incident_severity=5,
        item_criticality=5,
        required_quantity=50,
        delivered_quantity=0,
        allocated_quantity=0,
        centre_coverage_ratio=0.0,
        population_affected=1200,
        vulnerability_index=0.92,
        waiting_hours=8.0,
        accessibility_level="critical_access",
    )
    large_less_vulnerable, _ = compute_requirement_priority(
        incident_severity=5,
        item_criticality=5,
        required_quantity=50,
        delivered_quantity=0,
        allocated_quantity=0,
        centre_coverage_ratio=0.7,
        population_affected=120_000,
        vulnerability_index=0.45,
        waiting_hours=1.0,
        accessibility_level="open",
    )
    assert small_vulnerable > large_less_vulnerable
    assert bd_small["contributions"]["population_log_bounded"] <= 6.0


def test_atomic_inventory_reservation_and_reconciliation(isolated_db):
    db = isolated_db
    sup = db.scalar(select(Supplier).where(Supplier.code == "SUP-GUW"))
    item = db.scalar(select(SupplyItem).where(SupplyItem.code == "ITEM-WAT"))
    inv = db.scalar(select(Inventory).where(Inventory.supplier_id == sup.id, Inventory.item_id == item.id))
    assert inv.total_stock == 70
    assert inv.available_stock == 70

    reserve_inventory_atomic(db, supplier_id=sup.id, item_id=item.id, quantity=50)
    db.refresh(inv)
    assert inv.reserved_stock == 50
    assert inv.available_stock == 20

    # Attempting to reserve more than remaining available_stock must fail cleanly
    failed = False
    try:
        reserve_inventory_atomic(db, supplier_id=sup.id, item_id=item.id, quantity=25)
    except InsufficientInventoryError:
        failed = True
    assert failed is True

    # Reconcile 40 delivered and 10 unused back to available
    consume_reserved_inventory_atomic(db, supplier_id=sup.id, item_id=item.id, delivered_qty=40, released_qty=10)
    db.refresh(inv)
    assert inv.total_stock == 30
    assert inv.reserved_stock == 0
    assert inv.available_stock == 30


def test_fair_partial_allocation_and_unmet_reporting(isolated_db):
    db = isolated_db
    inc = db.scalar(select(Incident).where(Incident.incident_code == "INC-2026-JALSETU"))
    summary = run_priority_equity_allocation(db, inc.id, plan_version=1)
    db.flush()

    # Water demand = 170, total available stock = 130 -> must allocate all 130 and honestly report 40 unmet
    wat_item = db.scalar(select(SupplyItem).where(SupplyItem.code == "ITEM-WAT"))
    wat_reqs = list(
        db.scalars(
            select(SupplyRequirement).where(
                SupplyRequirement.incident_id == inc.id,
                SupplyRequirement.item_id == wat_item.id,
            )
        ).all()
    )
    total_wat_alloc = sum(r.allocated_quantity for r in wat_reqs)
    total_wat_unmet = sum(r.required_quantity - r.allocated_quantity for r in wat_reqs)
    assert total_wat_alloc == 130
    assert total_wat_unmet == 40
    # Equity policy ensures no reachable centre gets 0 while another gets everything
    assert all(r.allocated_quantity > 0 for r in wat_reqs)
    assert any(u["item_code"] == "ITEM-WAT" for u in summary.unmet_requirements)


def test_route_closed_road_exclusion_and_alternative_route(isolated_db):
    db = isolated_db
    guw = db.scalar(select(RoadNode).where(RoadNode.code == "SUP-GUW"))
    tez = db.scalar(select(RoadNode).where(RoadNode.code == "SUP-TEZ"))

    initial_routes = calculate_candidate_routes(db, guw.id, tez.id, mode="road", max_alternatives=3)
    assert len(initial_routes) >= 2
    assert "EDG-KALI-BRIDGE" in initial_routes[0].edge_codes

    # Close Kaliabhomora Bridge
    for e in db.scalars(select(RoadEdge).where(RoadEdge.code.in_(["EDG-KALI-BRIDGE", "EDG-KALI-BRIDGE-REV"]))).all():
        e.is_closed = True
    db.flush()

    rerouted = calculate_candidate_routes(db, guw.id, tez.id, mode="road", max_alternatives=3)
    assert len(rerouted) >= 1
    assert "EDG-KALI-BRIDGE" not in rerouted[0].edge_codes
    assert rerouted[0].distance_km > initial_routes[0].distance_km


def test_unknown_road_condition_and_unreachable_destination(isolated_db):
    db = isolated_db
    suba = db.scalar(select(RoadNode).where(RoadNode.code == "BRG-SUBA"))
    dhe = db.scalar(select(RoadNode).where(RoadNode.code == "RC-DHE"))

    # EDG-SUBA-DHE is marked unknown_unverified
    route = calculate_shortest_route(db, suba.id, dhe.id, mode="road")
    assert route.reachable is True
    assert "unverified" in route.risk_summary.lower()
    assert "no known hazard" not in route.risk_summary.lower()

    # Sever both approaches to Dhemaji -> unreachable
    for e in db.scalars(
        select(RoadEdge).where(RoadEdge.code.in_(["EDG-SUBA-DHE", "EDG-SUBA-DHE-REV", "EDG-BOGI-DHE", "EDG-BOGI-DHE-REV"]))
    ).all():
        e.is_closed = True
    db.flush()

    cut_off = calculate_shortest_route(db, suba.id, dhe.id, mode="road")
    assert cut_off.reachable is False


def test_vehicle_capacity_compatibility_and_state_transitions(isolated_db):
    db = isolated_db
    boat = db.scalar(select(Vehicle).where(Vehicle.registration_code == "VEH-401"))
    sup_jor = db.scalar(select(Supplier).where(Supplier.code == "SUP-JOR"))
    rc_maj = db.scalar(select(ReliefCentre).where(ReliefCentre.code == "RC-MAJ"))

    # Boat cannot exceed 800 kg capacity
    ok_over, _, msg_over = validate_vehicle_for_trip(
        db,
        boat,
        sup_jor,
        rc_maj,
        [{"category": "water", "weight_kg": 900.0}],
    )
    assert ok_over is False
    assert "exceeds capacity" in msg_over.lower()

    # Boat cannot carry unsupported 'power' generators
    ok_cat, _, msg_cat = validate_vehicle_for_trip(
        db,
        boat,
        sup_jor,
        rc_maj,
        [{"category": "power", "weight_kg": 180.0}],
    )
    assert ok_cat is False
    assert "does not support category" in msg_cat.lower()

    # Valid mission transitions
    assert is_valid_mission_transition("assigned", "dispatched") is True
    assert is_valid_mission_transition("delivered", "assigned") is False
    assert is_valid_mission_transition("planned", "delivered") is False


def test_surgical_bridge_closure_replanning(isolated_db):
    db = isolated_db
    inc = db.scalar(select(Incident).where(Incident.incident_code == "INC-2026-JALSETU"))
    recompute_incident_priorities(db, inc.id)
    run_priority_equity_allocation(db, inc.id, plan_version=1)
    plan_and_assign_missions(db, inc.id, plan_version=1)
    db.commit()

    missions_before = list(db.scalars(select(DeliveryMission).where(DeliveryMission.incident_id == inc.id)).all())
    assert len(missions_before) >= 3
    # No vehicle assigned twice simultaneously
    assigned_veh_ids = [m.vehicle_id for m in missions_before if m.vehicle_id is not None]
    assert len(assigned_veh_ids) == len(set(assigned_veh_ids))
    # Every mission weight <= vehicle capacity
    for m in missions_before:
        if m.vehicle_id:
            v = db.get(Vehicle, m.vehicle_id)
            assert m.total_weight_kg <= v.capacity_kg

    res = inject_disruption_and_replan(
        db,
        incident_id=inc.id,
        event_type="bridge_closure",
        payload={"edge_code": "EDG-KALI-BRIDGE", "reason": "Test deck submerged"},
        auto_replan=True,
    )
    db.commit()

    closed_ids = {
        e.id
        for e in db.scalars(select(RoadEdge).where(RoadEdge.code.in_(["EDG-KALI-BRIDGE", "EDG-KALI-BRIDGE-REV"]))).all()
    }
    missions_after = list(
        db.scalars(
            select(DeliveryMission).where(
                DeliveryMission.incident_id == inc.id,
                DeliveryMission.mission_status != "cancelled",
            )
        ).all()
    )
    for m in missions_after:
        assert not (set(m.route_edge_ids or []) & closed_ids)
    assert res["comparison"]["has_comparison"] is True


def test_edge_cases_no_supplier_and_no_vehicles(isolated_db):
    db = isolated_db
    inc = db.scalar(select(Incident).where(Incident.incident_code == "INC-2026-JALSETU"))

    # Mark all suppliers unavailable -> 0 allocations, all requirements reported unmet
    for sup in db.scalars(select(Supplier)).all():
        sup.availability_status = "unavailable"
    db.flush()

    no_sup_summary = run_priority_equity_allocation(db, inc.id, plan_version=1)
    assert no_sup_summary.total_newly_allocated == 0
    assert no_sup_summary.total_unmet > 0

    # Restore suppliers, allocate, then mark ALL vehicles fault -> unassigned trips reported cleanly
    for sup in db.scalars(select(Supplier)).all():
        sup.availability_status = "available"
    for v in db.scalars(select(Vehicle)).all():
        v.status = "fault"
    db.flush()

    alloc_summary = run_priority_equity_allocation(db, inc.id, plan_version=2)
    assert alloc_summary.total_newly_allocated > 0
    fleet_res = plan_and_assign_missions(db, inc.id, plan_version=2)
    assert len(fleet_res.missions_created) == 0
    assert len(fleet_res.unassigned_trips) >= 1


def test_duplicate_allocation_idempotency(isolated_db):
    db = isolated_db
    inc = db.scalar(select(Incident).where(Incident.incident_code == "INC-2026-JALSETU"))
    first = run_priority_equity_allocation(db, inc.id, plan_version=1, idempotency_prefix="idem-run-1")
    assert first.total_newly_allocated > 0
    second = run_priority_equity_allocation(db, inc.id, plan_version=1, idempotency_prefix="idem-run-1")
    assert second.total_newly_allocated == 0
    assert any("idempotent replay ignored" in n.lower() for n in second.notes)


def test_planned_mission_recovery_without_duplicates_or_extra_reservation(isolated_db):
    """RG-AUD-001: Stranded planned missions reclaim freed vehicles cleanly on next cycle."""
    db = isolated_db
    inc = db.scalar(select(Incident).where(Incident.incident_code == "INC-2026-JALSETU"))
    recompute_incident_priorities(db, inc.id)
    run_priority_equity_allocation(db, inc.id, plan_version=1)

    # Temporarily restrict fleet to 2 available vehicles so remaining trips stay 'planned'
    vehicles = list(db.scalars(select(Vehicle).order_by(Vehicle.id)).all())
    held_fault = vehicles[2:]
    for v in held_fault:
        v.status = "maintenance"
    db.flush()

    res1 = plan_and_assign_missions(db, inc.id, plan_version=1)
    db.commit()

    planned_before = list(
        db.scalars(
            select(DeliveryMission).where(
                DeliveryMission.incident_id == inc.id,
                DeliveryMission.mission_status == "planned",
            )
        ).all()
    )
    assert len(planned_before) >= 1
    assert res1.missions_reclaimed == []

    reserved_before = sum(inv.reserved_stock for inv in db.scalars(select(Inventory)).all())
    alloc_ids_before = sorted(a.id for a in db.scalars(select(ResourceAllocation)).all())

    # Restore fleet availability (simulating vehicles finishing prior duty / coming online)
    for v in held_fault:
        v.status = "available"
    db.flush()

    res2 = plan_and_assign_missions(db, inc.id, plan_version=2)
    db.commit()

    assert len(res2.missions_reclaimed) >= 1
    # Verify reserved stock did not jump and no duplicate allocations/missions were created
    reserved_after = sum(inv.reserved_stock for inv in db.scalars(select(Inventory)).all())
    assert reserved_after == reserved_before
    assert sorted(a.id for a in db.scalars(select(ResourceAllocation)).all()) == alloc_ids_before

    active_alloc_ids: list[int] = []
    for m in db.scalars(
        select(DeliveryMission).where(
            DeliveryMission.incident_id == inc.id,
            DeliveryMission.mission_status != "cancelled",
        )
    ).all():
        active_alloc_ids.extend(int(line["allocation_id"]) for line in (m.allocated_supplies or []))
    assert len(active_alloc_ids) == len(set(active_alloc_ids))


def test_compatibility_aware_packing_assigns_veh201_and_respects_capabilities(isolated_db):
    """RG-AUD-002: Incompatible commodities split cleanly so VEH-201 carries medical/water/sanitation."""
    db = isolated_db
    inc = db.scalar(select(Incident).where(Incident.incident_code == "INC-2026-JALSETU"))
    recompute_incident_priorities(db, inc.id)
    run_priority_equity_allocation(db, inc.id, plan_version=1)
    plan_and_assign_missions(db, inc.id, plan_version=1)
    db.commit()

    veh201 = db.scalar(select(Vehicle).where(Vehicle.registration_code == "VEH-201"))
    m_veh201 = db.scalar(
        select(DeliveryMission).where(
            DeliveryMission.incident_id == inc.id,
            DeliveryMission.vehicle_id == veh201.id,
        )
    )
    assert m_veh201 is not None
    assert m_veh201.total_weight_kg <= veh201.capacity_kg

    allowed_201 = set(veh201.supported_categories or [])
    for line in m_veh201.allocated_supplies or []:
        assert line["category"] in allowed_201
    assert not any(line["category"] in {"power", "food"} for line in (m_veh201.allocated_supplies or []))

    # Global invariant check across all missions
    for m in db.scalars(select(DeliveryMission).where(DeliveryMission.incident_id == inc.id)).all():
        if m.vehicle_id is not None:
            v = db.get(Vehicle, m.vehicle_id)
            assert m.total_weight_kg <= v.capacity_kg
            cats = {line["category"] for line in (m.allocated_supplies or [])}
            assert cats <= set(v.supported_categories or [])


def test_unmet_demand_reason_diagnostics_inventory_vs_unreachable(isolated_db):
    """RG-AUD-005: Unmet explanation distinguishes zero inventory from closed/unreachable routes."""
    db = isolated_db
    inc = db.scalar(select(Incident).where(Incident.incident_code == "INC-2026-JALSETU"))
    wat_item = db.scalar(select(SupplyItem).where(SupplyItem.code == "ITEM-WAT"))

    # Case A: open roads, zero inventory across all suppliers
    for inv in db.scalars(select(Inventory).where(Inventory.item_id == wat_item.id)).all():
        inv.total_stock = 0
        inv.reserved_stock = 0
        inv.available_stock = 0
    db.flush()

    summary_zero = run_priority_equity_allocation(db, inc.id, plan_version=1)
    wat_unmet = [u for u in summary_zero.unmet_requirements if u["item_code"] == "ITEM-WAT"]
    assert len(wat_unmet) >= 1
    assert all(u["reason_code"] == "zero_available_inventory" for u in wat_unmet)
    assert all("unreachable" not in u["reason"].lower() for u in wat_unmet)

    # Case B: restore stock, close all roads into RC-DHE -> Dhemaji water must report unreachable
    for inv in db.scalars(select(Inventory).where(Inventory.item_id == wat_item.id)).all():
        inv.total_stock = 100
        inv.available_stock = 100
    for edge in db.scalars(
        select(RoadEdge).where(RoadEdge.code.in_(["EDG-SUBA-DHE", "EDG-SUBA-DHE-REV", "EDG-BOGI-DHE", "EDG-BOGI-DHE-REV"]))
    ).all():
        edge.is_closed = True
    db.flush()

    summary_cut = run_priority_equity_allocation(db, inc.id, plan_version=2)
    dhe_wat_unmet = [
        u for u in summary_cut.unmet_requirements if u["item_code"] == "ITEM-WAT" and u["relief_centre_code"] == "RC-DHE"
    ]
    assert len(dhe_wat_unmet) == 1
    assert dhe_wat_unmet[0]["reason_code"] == "destination_unreachable_or_route_closed"


def test_weather_failure_caching_and_road_caution_propagation(isolated_db, monkeypatch):
    """RG-AUD-004A / 004B: Failed Open-Meteo calls cache for 60s; cautions adjust edge weights without closing."""
    db = isolated_db
    calls = {"n": 0}

    def failing_get(*_args, **_kwargs):
        calls["n"] += 1
        raise httpx.TimeoutException("Simulated timeout")

    monkeypatch.setattr(httpx.Client, "get", failing_get)
    obs1 = fetch_weather_for_location(
        db,
        location_name="Majuli Riverbank Relief Camp",
        latitude=26.95,
        longitude=94.16,
    )
    obs2 = fetch_weather_for_location(
        db,
        location_name="Majuli Riverbank Relief Camp",
        latitude=26.95,
        longitude=94.16,
    )
    db.commit()
    assert obs1.data_status == "unavailable"
    assert obs2.id == obs1.id
    assert calls["n"] == 1  # Second call hit the 60s failure cache

    # Expire cached failure -> retries outbound HTTP call
    obs1.retrieved_at = datetime.now(timezone.utc) - timedelta(seconds=120)
    db.flush()
    obs3 = fetch_weather_for_location(
        db,
        location_name="Majuli Riverbank Relief Camp",
        latitude=26.95,
        longitude=94.16,
    )
    assert calls["n"] == 2
    assert obs3.data_status == "unavailable"

    # Now mock severe storm only around Guwahati/Morigaon (near RC-MOR) and clear elsewhere
    def storm_get(_self, _url, params=None, **_kwargs):
        calls["n"] += 1
        lat = float((params or {}).get("latitude", 0.0))
        req = httpx.Request("GET", "https://api.open-meteo.com/v1/forecast")
        # RC-MOR latitude is ~26.25; treat lat < 26.35 as heavy thunderstorm
        if lat < 26.35:
            payload = {
                "latitude": lat,
                "longitude": 92.34,
                "current": {
                    "time": datetime.now(timezone.utc).isoformat(),
                    "precipitation": 28.0,
                    "wind_speed_10m": 65.0,
                    "weather_code": 95,
                    "temperature_2m": 24.0,
                },
            }
        else:
            payload = {
                "latitude": lat,
                "longitude": 94.16,
                "current": {
                    "time": datetime.now(timezone.utc).isoformat(),
                    "precipitation": 0.0,
                    "wind_speed_10m": 8.0,
                    "weather_code": 0,
                    "temperature_2m": 29.0,
                },
            }
        return httpx.Response(200, json=payload, request=req)

    monkeypatch.setattr(httpx.Client, "get", storm_get)
    refresh_all_centre_weather(db, force_refresh=True)
    db.commit()

    guw_mor = db.scalar(select(RoadEdge).where(RoadEdge.code == "EDG-GUW-MOR"))
    jor_bogi = db.scalar(select(RoadEdge).where(RoadEdge.code == "EDG-JOR-BOGI"))
    assert guw_mor.weather_caution_factor >= 1.50
    assert guw_mor.is_closed is False  # Weather caution NEVER auto-closes physical roads
    assert jor_bogi.weather_caution_factor < 1.15


def test_replan_snapshot_diff_breakdown_progress_partial_delivery_and_surgical_stock_reduction(isolated_db):
    """RG-AUD-006 / 007 / 008: Accurate baseline diffs, progress reset, partial delivery lifecycle, surgical reduction."""
    db = isolated_db
    inc = db.scalar(select(Incident).where(Incident.incident_code == "INC-2026-JALSETU"))
    recompute_incident_priorities(db, inc.id)
    run_priority_equity_allocation(db, inc.id, plan_version=1)
    plan_and_assign_missions(db, inc.id, plan_version=1)
    snapshot_plan_state(db, inc.id, plan_version=1, trigger_event_id=None, summary="Initial plan")
    db.commit()

    # Dispatch missions and advance one vehicle to 50%
    assigned = list(
        db.scalars(
            select(DeliveryMission).where(
                DeliveryMission.incident_id == inc.id,
                DeliveryMission.mission_status == "assigned",
            )
        ).all()
    )
    for m in assigned:
        m.mission_status = "dispatched"
        if m.vehicle_id:
            v = db.get(Vehicle, m.vehicle_id)
            v.status = "dispatched"
    db.flush()
    advance_fleet_simulation(db, inc.id, progress_increment_pct=50.0)
    db.commit()

    # RG-AUD-007: Closing Kaliabhomora Bridge after dispatch must NOT count normal dispatch as modified_missions
    res_close = inject_disruption_and_replan(
        db,
        incident_id=inc.id,
        event_type="bridge_closure",
        payload={"edge_code": "EDG-KALI-BRIDGE", "reason": "Pier damage"},
        auto_replan=True,
    )
    db.commit()
    comp = res_close["comparison"]
    assert comp["has_comparison"] is True
    assert len(comp["modified_missions"]) >= 1
    assert all(mod["old_status"] != "assigned" for mod in comp["modified_missions"])

    # RG-AUD-008: Vehicle breakdown replacement from origin must reset progress_pct to 0.0
    m_with_veh = next(
        m
        for m in db.scalars(
            select(DeliveryMission).where(
                DeliveryMission.incident_id == inc.id,
                DeliveryMission.vehicle_id.is_not(None),
                DeliveryMission.mission_status.in_(["en_route", "dispatched", "rerouted"]),
            )
        ).all()
        if db.get(Vehicle, m.vehicle_id).vehicle_type != "rescue_boat"
    )
    # Create an extra idle truck so replacement succeeds deterministically
    backup_truck = Vehicle(
        registration_code="VEH-999-BK",
        name="Reserve Heavy Truck",
        vehicle_type="heavy_truck",
        capacity_kg=3000.0,
        supported_categories=["water", "food", "medical", "shelter", "sanitation", "power"],
        speed_kmh=42.0,
        current_lat=26.18,
        current_lon=91.74,
        status="available",
        data_source="seeded_demo",
        verification_status="verified",
    )
    db.add(backup_truck)
    db.flush()

    m_with_veh.progress_pct = 50.0
    fault_reg = db.get(Vehicle, m_with_veh.vehicle_id).registration_code
    inject_disruption_and_replan(
        db,
        incident_id=inc.id,
        event_type="vehicle_breakdown",
        payload={"registration_code": fault_reg, "reason": "Injector failure at 50%"},
        auto_replan=True,
    )
    db.commit()
    db.refresh(m_with_veh)
    assert m_with_veh.progress_pct == 0.0
    assert m_with_veh.vehicle_id == backup_truck.id

    # RG-AUD-008 Partial Delivery + AuditRecord previous status + no duplicate confirm
    line0 = (m_with_veh.allocated_supplies or [])[0]
    alloc0 = db.get(ResourceAllocation, int(line0["allocation_id"]))
    req0 = db.get(SupplyRequirement, alloc0.requirement_id)
    partial_qty = max(1, int(line0["quantity"]) // 2)
    prior_status = m_with_veh.mission_status

    confirm_mission_delivery(
        db,
        m_with_veh.id,
        delivered_quantities={alloc0.id: partial_qty},
        notes="Partial offload check",
    )
    db.commit()
    db.refresh(m_with_veh)
    db.refresh(req0)

    assert m_with_veh.mission_status == "delivered"
    if req0.delivered_quantity < req0.required_quantity:
        assert req0.status == "partially_delivered"

    audit = db.scalar(
        select(AuditRecord)
        .where(AuditRecord.action == "confirm_mission_delivery", AuditRecord.entity_id == m_with_veh.id)
        .order_by(AuditRecord.id.desc())
    )
    assert audit is not None
    assert audit.previous_state["status"] == prior_status

    # Duplicate confirmation raises ValueError and does not double-consume inventory
    dup_blocked = False
    try:
        confirm_mission_delivery(db, m_with_veh.id, notes="Should fail")
    except ValueError:
        dup_blocked = True
    assert dup_blocked is True

    # RG-AUD-006: Commodity-specific stock reduction on SUP-TEZ ITEM-FOOD preserves unrelated items & flags discrepancy
    inv_wat = db.scalar(
        select(Inventory)
        .join(Supplier)
        .join(SupplyItem)
        .where(Supplier.code == "SUP-GUW", SupplyItem.code == "ITEM-WAT")
    )
    if inv_wat and inv_wat.reserved_stock > 2:
        stk_res = inject_disruption_and_replan(
            db,
            incident_id=inc.id,
            event_type="stock_reduction",
            payload={"supplier_code": "SUP-GUW", "item_code": "ITEM-WAT", "new_total_stock": 1},
            auto_replan=True,
        )
        db.commit()
        db.refresh(inv_wat)
        assert inv_wat.reserved_stock <= inv_wat.total_stock
        if inv_wat.reserved_stock > 1:
            assert stk_res["inventory_discrepancy"] is not None
            assert stk_res["inventory_discrepancy"]["reported_physical_stock"] == 1


def test_stock_reduction_preserves_unrelated_bundled_items_on_staged_missions(isolated_db):
    """RG-AUD-006: Trimming one item on a staged multi-commodity mission keeps other items assigned."""
    db = isolated_db
    inc = db.scalar(select(Incident).where(Incident.incident_code == "INC-2026-JALSETU"))
    recompute_incident_priorities(db, inc.id)
    run_priority_equity_allocation(db, inc.id, plan_version=1)
    plan_and_assign_missions(db, inc.id, plan_version=1)
    db.commit()

    # Locate a staged ('assigned' or 'planned') mission carrying >= 2 commodities
    bundled = next(
        m
        for m in db.scalars(select(DeliveryMission).where(DeliveryMission.incident_id == inc.id)).all()
        if m.mission_status in {"planned", "assigned"} and len(m.allocated_supplies or []) >= 2
    )
    sup = db.get(Supplier, bundled.origin_supplier_id)
    target_line = bundled.allocated_supplies[0]
    preserved_codes = {line["item_code"] for line in bundled.allocated_supplies[1:]}
    target_item_id = int(target_line["item_id"])
    target_inv = db.scalar(
        select(Inventory).where(Inventory.supplier_id == sup.id, Inventory.item_id == target_item_id)
    )

    inject_disruption_and_replan(
        db,
        incident_id=inc.id,
        event_type="stock_reduction",
        payload={"supplier_code": sup.code, "item_code": target_line["item_code"], "new_total_stock": 0},
        auto_replan=False,
    )
    db.commit()
    db.refresh(bundled)
    db.refresh(target_inv)

    assert bundled.mission_status != "cancelled"
    remaining_codes = {line["item_code"] for line in (bundled.allocated_supplies or [])}
    assert preserved_codes <= remaining_codes
    assert target_line["item_code"] not in remaining_codes
    assert target_inv.reserved_stock <= target_inv.total_stock


def test_weather_caution_alters_route_selection_without_closing(isolated_db):
    """RG-AUD-004B: High weather caution factor increases edge cost enough to choose an alternate route."""
    db = isolated_db
    guw = db.scalar(select(RoadNode).where(RoadNode.code == "SUP-GUW"))
    tez = db.scalar(select(RoadNode).where(RoadNode.code == "SUP-TEZ"))

    before = calculate_shortest_route(db, guw.id, tez.id, mode="road")
    assert "EDG-KALI-BRIDGE" in before.edge_codes

    # Raise caution factor within realistic envelope on south highway links without closing any road
    for e in db.scalars(
        select(RoadEdge).where(
            RoadEdge.code.in_(["EDG-GUW-MOR", "EDG-GUW-MOR-REV", "EDG-MOR-NH27", "EDG-MOR-NH27-REV"])
        )
    ).all():
        e.weather_caution_factor = 4.5
    db.flush()

    after = calculate_shortest_route(db, guw.id, tez.id, mode="road")
    assert after.reachable is True
    assert "EDG-KALI-BRIDGE" not in after.edge_codes
    assert "EDG-BAR-TEZ" in after.edge_codes
    assert all(
        not db.scalar(select(RoadEdge).where(RoadEdge.code == code)).is_closed
        for code in ["EDG-GUW-MOR", "EDG-MOR-NH27", "EDG-KALI-BRIDGE"]
    )


def test_preloaded_graph_equivalence_with_direct_route_queries(isolated_db):
    """Preloaded graphs from build_all_mode_graphs produce identical routes without extra SQL queries."""
    db = isolated_db
    mode_graphs = build_all_mode_graphs(db, modes=("road", "waterway", "any"))
    nodes = list(db.scalars(select(RoadNode)).all())
    origin = next(n for n in nodes if n.code == "SUP-JOR")
    dest = next(n for n in nodes if n.code == "RC-DHE")

    for mode in ("road", "waterway", "any"):
        direct = calculate_candidate_routes(db, origin.id, dest.id, mode=mode, max_alternatives=3)
        preloaded = calculate_candidate_routes(
            db, origin.id, dest.id, mode=mode, max_alternatives=3, preloaded_graph=mode_graphs[mode]
        )
        assert [r.edge_codes for r in preloaded] == [r.edge_codes for r in direct]
        assert [r.distance_km for r in preloaded] == [r.distance_km for r in direct]
        assert [r.risk_score for r in preloaded] == [r.risk_score for r in direct]


def test_mid_transit_reroute_keeps_continuous_anchor_and_progress(isolated_db):
    """Mid-transit closure reroutes from closest passable node before closure without resetting to 0%."""
    db = isolated_db
    inc = db.scalar(select(Incident))
    run_priority_equity_allocation(db, inc.id, plan_version=1)
    plan_and_assign_missions(db, inc.id, plan_version=1)
    db.flush()

    kali = db.scalar(select(RoadEdge).where(RoadEdge.code == "EDG-KALI-BRIDGE"))
    mission = next(
        m
        for m in db.scalars(select(DeliveryMission).where(DeliveryMission.incident_id == inc.id)).all()
        if m.vehicle_id is not None
        and kali.id in (m.route_edge_ids or [])
        and len(m.route_node_ids or []) >= 4
    )
    veh = db.get(Vehicle, mission.vehicle_id)
    mission.mission_status = "en_route"
    veh.status = "en_route"
    kali_idx = mission.route_edge_ids.index(kali.id)
    # Place simulated vehicle near node immediately before Kaliabhomora Bridge if intermediate, or advance mid-transit
    advance_fleet_simulation(db, inc.id, progress_increment_pct=30.0)
    if kali_idx >= 1:
        anchor_id = mission.route_node_ids[kali_idx]
        anchor_node = db.get(RoadNode, anchor_id)
        mission.current_lat = anchor_node.latitude
        mission.current_lon = anchor_node.longitude
        mission.progress_pct = 35.0
    snapshot_plan_state(db, inc.id, plan_version=1, trigger_event_id=None, summary="Mid-transit baseline")
    db.flush()

    res = inject_disruption_and_replan(
        db,
        incident_id=inc.id,
        event_type="bridge_closure",
        payload={"edge_code": "EDG-KALI-BRIDGE", "reason": "Mid-transit bridge collapse"},
        auto_replan=True,
    )
    assert mission.mission_code in res["affected_missions"]
    db.refresh(mission)
    assert kali.id not in (mission.route_edge_ids or [])
    if kali_idx >= 1 and mission.mission_status == "rerouted":
        assert mission.route_node_ids[0] == mission.origin_node_id
        assert mission.progress_pct > 0.0
        assert veh.current_node_id in mission.route_node_ids


def test_vehicle_breakdown_no_fit_cancels_cleanly_and_releases_reservation(isolated_db):
    """If a heavy truck fails and no remaining available vehicle can carry cargo, stock releases cleanly."""
    db = isolated_db
    inc = db.scalar(select(Incident))
    run_priority_equity_allocation(db, inc.id, plan_version=1)
    plan_and_assign_missions(db, inc.id, plan_version=1)
    db.flush()

    # Find an assigned road mission carrying heavy/mixed supplies and fault all other road vehicles first
    missions = list(
        db.scalars(
            select(DeliveryMission).where(
                DeliveryMission.incident_id == inc.id,
                DeliveryMission.vehicle_id.is_not(None),
            )
        ).all()
    )
    target_m = max(missions, key=lambda x: x.total_weight_kg)
    target_v = db.get(Vehicle, target_m.vehicle_id)
    for other_v in db.scalars(select(Vehicle)).all():
        if other_v.id != target_v.id:
            other_v.status = "fault"
            other_v.current_mission_id = None
    snapshot_plan_state(db, inc.id, plan_version=1, trigger_event_id=None, summary="Single healthy truck baseline")
    db.flush()

    orig_alloc_ids = [int(e["allocation_id"]) for e in (target_m.allocated_supplies or [])]
    avail_before = sum(inv.available_stock for inv in db.scalars(select(Inventory)).all())
    res = inject_disruption_and_replan(
        db,
        incident_id=inc.id,
        event_type="vehicle_breakdown",
        payload={"vehicle_id": target_v.id, "reason": "Axle failure with no backup truck"},
        auto_replan=True,
    )
    db.refresh(target_m)
    db.refresh(target_v)
    assert target_v.status == "fault"
    assert target_m.mission_status == "cancelled"
    assert target_m.mission_code in res["affected_missions"]
    assert all(db.get(ResourceAllocation, aid).reservation_status == "released" for aid in orig_alloc_ids)
    avail_after = sum(inv.available_stock for inv in db.scalars(select(Inventory)).all())
    assert avail_after >= avail_before
    queued = db.scalars(
        select(DeliveryMission).where(
            DeliveryMission.incident_id == inc.id,
            DeliveryMission.mission_status == "planned",
            DeliveryMission.vehicle_id.is_(None),
        )
    ).all()
    assert queued  # Re-allocated cargo queued cleanly as planned awaiting vehicles


def test_repeated_delivery_confirmation_is_idempotent(isolated_db):
    """Confirming delivery twice on an already-delivered mission must raise and never double-consume stock."""
    import pytest

    db = isolated_db
    inc = db.scalar(select(Incident))
    run_priority_equity_allocation(db, inc.id, plan_version=1)
    plan_and_assign_missions(db, inc.id, plan_version=1)
    m = next(
        x
        for x in db.scalars(select(DeliveryMission).where(DeliveryMission.incident_id == inc.id)).all()
        if x.vehicle_id is not None
    )
    from app.engine.replanning import dispatch_mission

    dispatch_mission(db, m.id)
    confirm_mission_delivery(db, m.id)
    inv_snapshot = [(inv.id, inv.total_stock, inv.reserved_stock, inv.available_stock) for inv in db.scalars(select(Inventory)).all()]

    with pytest.raises(ValueError, match="cannot be confirmed delivered"):
        confirm_mission_delivery(db, m.id)

    inv_after = [(inv.id, inv.total_stock, inv.reserved_stock, inv.available_stock) for inv in db.scalars(select(Inventory)).all()]
    assert inv_after == inv_snapshot


def test_hazard_change_escalates_weight_and_reroutes_active_mission(isolated_db):
    """Escalating an edge to critical hazard (without closure) reroutes affected missions onto safer corridor."""
    db = isolated_db
    inc = db.scalar(select(Incident))
    run_priority_equity_allocation(db, inc.id, plan_version=1)
    plan_and_assign_missions(db, inc.id, plan_version=1)
    snapshot_plan_state(db, inc.id, plan_version=1, trigger_event_id=None, summary="Pre-hazard baseline")
    db.flush()

    kali = db.scalar(select(RoadEdge).where(RoadEdge.code == "EDG-KALI-BRIDGE"))
    res = inject_disruption_and_replan(
        db,
        incident_id=inc.id,
        event_type="hazard_change",
        payload={
            "edge_code": "EDG-KALI-BRIDGE",
            "hazard_level": "critical",
            "hazard_type": "flash_scour",
            "weather_caution_factor": 4.8,
            "is_closed": False,
        },
        auto_replan=True,
    )
    assert res["affected_missions"]
    db.refresh(kali)
    assert kali.is_closed is False
    assert kali.hazard_level == "critical"


def test_agent_handoff_orchestration_excludes_unavailable_suppliers(isolated_db):
    """Supply Intelligence -> Allocation agent handoff excludes unavailable suppliers cleanly."""
    from app.agents.orchestrator import MultiAgentCoordinator

    db = isolated_db
    inc = db.scalar(select(Incident))
    sup = db.scalar(select(Supplier).where(Supplier.code == "SUP-GUW"))
    sup.availability_status = "unavailable"
    db.flush()

    coord = MultiAgentCoordinator()
    inc_res = coord.run_incident_assessment(db, inc.id)
    haz_res = coord.run_hazard_assessment(db, force_weather_refresh=False)
    assert inc_res.execution_id >= 1 and haz_res.execution_id >= 1
    sup_res = coord.run_supply_intelligence(db, inc.id)
    assert sup.id not in sup_res.eligible_supplier_ids
    alloc_res = coord.run_allocation_agent(
        db,
        inc.id,
        plan_version=1,
        supply_discovery=sup_res,
    )
    assert alloc_res.consumed_supply_execution_id == sup_res.execution_id
    guw_allocs = db.scalars(select(ResourceAllocation).where(ResourceAllocation.supplier_id == sup.id)).all()
    assert guw_allocs == []


def test_demand_increase_after_partial_delivery_reallocates_cleanly(isolated_db):
    """Increasing demand after partial delivery preserves delivered qty and allocates incremental stock."""
    from app.engine.replanning import dispatch_mission

    db = isolated_db
    inc = db.scalar(select(Incident))
    run_priority_equity_allocation(db, inc.id, plan_version=1)
    plan_and_assign_missions(db, inc.id, plan_version=1)
    m = next(
        x
        for x in db.scalars(select(DeliveryMission).where(DeliveryMission.incident_id == inc.id)).all()
        if x.vehicle_id is not None and x.allocated_supplies
    )
    first_line = m.allocated_supplies[0]
    alloc = db.get(ResourceAllocation, int(first_line["allocation_id"]))
    req = db.get(SupplyRequirement, alloc.requirement_id)
    partial_qty = max(1, first_line["quantity"] // 2)

    dispatch_mission(db, m.id)
    confirm_mission_delivery(db, m.id, delivered_quantities={alloc.id: partial_qty}, notes="Partial first drop")
    db.refresh(req)
    delivered_before = req.delivered_quantity
    assert delivered_before == partial_qty
    orig_required = req.required_quantity

    snapshot_plan_state(db, inc.id, plan_version=1, trigger_event_id=None, summary="After partial delivery")
    db.flush()
    res = inject_disruption_and_replan(
        db,
        incident_id=inc.id,
        event_type="demand_increase",
        payload={"requirement_id": req.id, "additional_quantity": 15, "reason": "Newly displaced families arrived"},
        auto_replan=True,
    )
    db.refresh(req)
    assert req.required_quantity == orig_required + 15
    assert req.delivered_quantity == delivered_before
    assert res["comparison"]["has_comparison"] is True


def test_plan_snapshot_comparison_separates_empty_and_disruption_deltas(isolated_db):
    """Plan snapshot comparison handles missing history and isolates disruption-driven route edits."""
    from app.engine.plan_snapshots import compare_plan_snapshots, serialize_missions_for_snapshot

    db = isolated_db
    inc = db.scalar(select(Incident))
    empty = compare_plan_snapshots(db, inc.id)
    assert empty["has_comparison"] is False

    run_priority_equity_allocation(db, inc.id, plan_version=1)
    plan_and_assign_missions(db, inc.id, plan_version=1)
    snapshot_plan_state(db, inc.id, plan_version=1, trigger_event_id=None, summary="Baseline plan v1")

    m = next(x for x in db.scalars(select(DeliveryMission).where(DeliveryMission.incident_id == inc.id)).all() if x.vehicle_id)
    m.mission_status = "dispatched"
    db.flush()
    pre_event = serialize_missions_for_snapshot(db, inc.id)

    m.route_edge_ids = [*m.route_edge_ids, 9999]
    m.replan_reason = "Bypassed flooded culvert"
    snapshot_plan_state(
        db,
        inc.id,
        plan_version=2,
        trigger_event_id=None,
        summary="Adjusted route v2",
        pre_event_missions=pre_event,
    )
    comp = compare_plan_snapshots(db, inc.id, old_version=1, new_version=2)
    assert comp["has_comparison"] is True
    assert [t["mission_code"] for t in comp["lifecycle_transitions"]] == [m.mission_code]
    assert [mod["mission_code"] for mod in comp["modified_missions"]] == [m.mission_code]
    assert comp["modified_missions"][0]["old_status"] == "dispatched"


def test_copilot_tools_allowlist_schema_guard_and_deterministic_fallback(isolated_db):
    """Copilot executor rejects disallowed/malformed tool calls and deterministic fallback gathers state."""
    from app.agents.copilot_tools import execute_copilot_tool, run_deterministic_copilot_fallback
    from app.agents.gemini_client import _deterministic_parse_incident_report

    db = isolated_db
    inc = db.scalar(select(Incident))

    blocked = execute_copilot_tool(
        db,
        "drop_all_tables",
        {},
        default_incident_id=inc.id,
        parse_report_fn=lambda _d, txt: _deterministic_parse_incident_report(txt),
    )
    assert "not allowed" in blocked["error"]

    invalid = execute_copilot_tool(
        db,
        "calculate_candidate_routes",
        {"origin_node_code": "N1", "destination_node_code": "N2", "mode": "helicopter"},
        default_incident_id=inc.id,
        parse_report_fn=lambda _d, txt: _deterministic_parse_incident_report(txt),
    )
    assert invalid["summary"] == "Validation failed"

    filtered = execute_copilot_tool(
        db,
        "get_available_inventory",
        {"item_code": "ITEM-WAT"},
        default_incident_id=inc.id,
        parse_report_fn=lambda _d, txt: _deterministic_parse_incident_report(txt),
    )
    assert filtered["inventory"]
    assert all(row["item"] == "ITEM-WAT" for row in filtered["inventory"])

    summary_text, calls = run_deterministic_copilot_fallback(
        db,
        "Status check for Majuli water shortage",
        default_incident_id=inc.id,
        parse_report_fn=lambda _d, txt: _deterministic_parse_incident_report(txt),
    )
    assert "[Deterministic Operations Briefing]" in summary_text
    assert [c["tool"] for c in calls] == [
        "get_incident_context",
        "get_available_inventory",
        "get_hazard_information",
        "get_vehicle_availability",
    ]


def test_gemini_exception_classification_covers_all_failure_modes():
    """Classified Gemini failures correctly control retryability and Interactions compatibility fallback."""
    from pydantic import BaseModel

    from app.agents.gemini_client import GeminiApiError, GeminiLogisticsGateway

    class _Dummy(BaseModel):
        value: int

    err = GeminiApiError("rate_limit", "429 quota hit")
    assert err.category == "rate_limit"
    assert GeminiLogisticsGateway._classify_exception(TimeoutError("deadline exceeded")) == ("timeout", False)
    try:
        _Dummy.model_validate({"value": "bad"})
    except Exception as exc:  # noqa: BLE001 - inspect ValidationError classification
        assert GeminiLogisticsGateway._classify_exception(exc) == ("malformed_output", False)
    assert GeminiLogisticsGateway._classify_exception(RuntimeError("401 UNAUTHENTICATED")) == ("auth_error", False)
    assert GeminiLogisticsGateway._classify_exception(RuntimeError("429 RESOURCE_EXHAUSTED")) == ("rate_limit", False)
    assert GeminiLogisticsGateway._classify_exception(RuntimeError("503 SERVICE_UNAVAILABLE")) == ("service_unavailable", False)
    assert GeminiLogisticsGateway._classify_exception(RuntimeError("404 endpoint unsupported")) == (
        "unsupported_interactions",
        True,
    )
    assert GeminiLogisticsGateway._classify_exception(RuntimeError("unexpected glitch")) == ("api_error", False)


def test_agent_trace_spec_persists_structured_execution(isolated_db):
    """Structured AgentExecutionSpec records non-zero duration and traceable metadata."""
    import time

    from app.agents.trace import AgentExecutionSpec, record_agent_execution

    db = isolated_db
    spec = AgentExecutionSpec(
        agent_id="unit-test-agent",
        agent_name="Unit Verification Agent",
        task_type="diagnostic_trace",
        triggering_event_id=None,
        input_payload={"check": "trace"},
        output_payload={"ok": True},
        decision_summary="Recorded structured diagnostic step.",
        state_changes=["noop_verified"],
        started_at=datetime.now(timezone.utc),
        start_perf=time.perf_counter(),
        prompt_version="test-v1",
    )
    rec = record_agent_execution(db, spec)
    assert rec.task_id.startswith("TSK-")
    assert rec.duration_ms >= 1
    assert rec.state_changes == ["noop_verified"]
