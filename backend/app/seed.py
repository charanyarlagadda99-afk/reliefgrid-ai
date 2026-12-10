from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import (
    AgentExecution,
    AuditRecord,
    DeliveryMission,
    Incident,
    Inventory,
    MissionPlanSnapshot,
    OperationalEvent,
    ReliefCentre,
    ResourceAllocation,
    RoadEdge,
    RoadNode,
    Supplier,
    SupplyItem,
    SupplyRequirement,
    Vehicle,
    WeatherObservation,
)


def _utc_offset(hours: float) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def clear_all_operational_data(db: Session) -> None:
    """Clear all tables in FK-safe order for clean deterministic demo resets."""
    for model in (
        AgentExecution,
        AuditRecord,
        MissionPlanSnapshot,
        DeliveryMission,
        ResourceAllocation,
        OperationalEvent,
        SupplyRequirement,
        WeatherObservation,
        Vehicle,
        Inventory,
        RoadEdge,
        ReliefCentre,
        Supplier,
        RoadNode,
        SupplyItem,
        Incident,
    ):
        db.execute(delete(model))
    db.flush()


def _seed_supply_items_and_network(db: Session) -> tuple[dict[str, SupplyItem], dict[str, RoadNode]]:
    items_data = [
        dict(code="ITEM-WAT", name="Clean Drinking Water (20L Jerrycan)", category="water", unit="jerrycans", criticality=5, weight_kg_per_unit=20.0, shelf_life_hours=720, handling_requirements="standard"),
        dict(code="ITEM-MED", name="Trauma & Cholera Medical Kits", category="medical", unit="kits", criticality=5, weight_kg_per_unit=12.0, shelf_life_hours=168, handling_requirements="cold_chain_preferred"),
        dict(code="ITEM-FOOD", name="High-Energy Ration Packs", category="food", unit="packs", criticality=4, weight_kg_per_unit=8.0, shelf_life_hours=1440, handling_requirements="dry_storage"),
        dict(code="ITEM-SHLT", name="Waterproof Family Tarpaulin Shelters", category="shelter", unit="units", criticality=3, weight_kg_per_unit=15.0, shelf_life_hours=None, handling_requirements="standard"),
        dict(code="ITEM-PWR", name="Portable Emergency Generators", category="power", unit="units", criticality=4, weight_kg_per_unit=45.0, shelf_life_hours=None, handling_requirements="heavy_lift"),
        dict(code="ITEM-SAN", name="Water Purification & Hygiene Kits", category="sanitation", unit="kits", criticality=4, weight_kg_per_unit=6.0, shelf_life_hours=2160, handling_requirements="standard"),
    ]
    items_by_code: dict[str, SupplyItem] = {}
    for spec in items_data:
        item = SupplyItem(**spec)
        db.add(item)
        db.flush()
        items_by_code[item.code] = item

    nodes_data = [
        dict(code="SUP-GUW", name="Kamrup Central State Depot (Guwahati)", node_type="supplier", latitude=26.1445, longitude=91.7362, elevation_m=55.0),
        dict(code="SUP-TEZ", name="North Bank NGO Logistics Hub (Tezpur)", node_type="supplier", latitude=26.6528, longitude=92.7926, elevation_m=48.0),
        dict(code="SUP-JOR", name="Upper Basin Medical & Relief Hub (Jorhat)", node_type="supplier", latitude=26.7509, longitude=94.2037, elevation_m=91.0),
        dict(code="RC-MOR", name="Morigaon Community Relief Centre", node_type="relief_centre", latitude=26.2528, longitude=92.3396, elevation_m=52.0),
        dict(code="RC-BAR", name="Barpeta Flood Relief Shelter", node_type="relief_centre", latitude=26.3229, longitude=91.0067, elevation_m=38.0),
        dict(code="RC-MAJ", name="Majuli Riverbank Relief Camp", node_type="relief_centre", latitude=26.9544, longitude=94.1670, elevation_m=84.0),
        dict(code="RC-DHE", name="Dhemaji Primary School Shelter", node_type="relief_centre", latitude=27.4728, longitude=94.5554, elevation_m=102.0),
        dict(code="JCT-NH27", name="Nagaon Highway Junction (NH-27)", node_type="junction", latitude=26.3480, longitude=92.6838, elevation_m=62.0),
        dict(code="BRG-KALI", name="Kaliabhomora River Bridge Crossing", node_type="bridge", latitude=26.6095, longitude=92.8578, elevation_m=46.0),
        dict(code="JCT-NORTH", name="Biswanath Chariali North Junction", node_type="junction", latitude=26.7330, longitude=93.1476, elevation_m=72.0),
        dict(code="BRG-SUBA", name="Subansiri Bypass Causeway", node_type="bridge", latitude=27.0260, longitude=93.8400, elevation_m=86.0),
        dict(code="JCT-EAST", name="Bokakhat East Corridor Junction", node_type="junction", latitude=26.6333, longitude=93.5975, elevation_m=78.0),
        dict(code="BRG-BOGI", name="East Brahmaputra Bridge (Bogibeel Link)", node_type="bridge", latitude=27.4090, longitude=94.7600, elevation_m=104.0),
    ]
    nodes_by_code: dict[str, RoadNode] = {}
    for spec in nodes_data:
        node = RoadNode(**spec, data_source="seeded_demo")
        db.add(node)
        db.flush()
        nodes_by_code[node.code] = node

    corridors = [
        ("EDG-GUW-MOR", "Guwahati - Morigaon Highway", "SUP-GUW", "RC-MOR", 68.0, 85.0, "highway", "none", None, False, "clear_no_known_hazard", 1.0),
        ("EDG-MOR-NH27", "Morigaon - Nagaon NH-27 Link", "RC-MOR", "JCT-NH27", 42.0, 50.0, "highway", "none", None, False, "clear_no_known_hazard", 1.0),
        ("EDG-NH27-KALI", "NH-27 South Bridge Approach", "JCT-NH27", "BRG-KALI", 32.0, 36.0, "arterial", "low", "heavy_rain_spray", False, "caution_reported", 1.1),
        ("EDG-KALI-BRIDGE", "Kaliabhomora Main River Bridge", "BRG-KALI", "SUP-TEZ", 14.0, 16.0, "bridge", "low", "rising_river_level", False, "caution_reported", 1.1),
        ("EDG-GUW-BAR", "Guwahati - Barpeta West Highway", "SUP-GUW", "RC-BAR", 92.0, 115.0, "arterial", "low", "surface_water", False, "caution_reported", 1.15),
        ("EDG-BAR-TEZ", "Barpeta - Tezpur North Lateral Bypass", "RC-BAR", "SUP-TEZ", 178.0, 240.0, "rural_road", "moderate", "floodwater_encroachment", False, "caution_reported", 1.25),
        ("EDG-TEZ-NORTH", "Tezpur - Biswanath North Arterial", "SUP-TEZ", "JCT-NORTH", 46.0, 55.0, "highway", "none", None, False, "clear_no_known_hazard", 1.0),
        ("EDG-NORTH-SUBA", "Biswanath - Subansiri Causeway Approach", "JCT-NORTH", "BRG-SUBA", 82.0, 100.0, "arterial", "low", "waterlogging", False, "caution_reported", 1.1),
        ("EDG-SUBA-MAJ", "Subansiri - Majuli Embankment Road", "BRG-SUBA", "RC-MAJ", 48.0, 72.0, "rural_road", "moderate", "embankment_erosion", False, "caution_reported", 1.2),
        ("EDG-SUBA-DHE", "Subansiri - Dhemaji Feeder Road", "BRG-SUBA", "RC-DHE", 88.0, 110.0, "arterial", "low", None, False, "unknown_unverified", 1.15),
        ("EDG-NH27-EAST", "Nagaon - Bokakhat East Highway", "JCT-NH27", "JCT-EAST", 98.0, 118.0, "highway", "none", None, False, "clear_no_known_hazard", 1.0),
        ("EDG-EAST-JOR", "Bokakhat - Jorhat Upper Corridor", "JCT-EAST", "SUP-JOR", 64.0, 75.0, "highway", "none", None, False, "clear_no_known_hazard", 1.0),
        ("EDG-EAST-SUBA", "East Kaziranga Cross-River Causeway", "JCT-EAST", "BRG-SUBA", 76.0, 125.0, "bridge", "high", "submerged_shoulder", False, "caution_reported", 1.35),
        ("EDG-JOR-BOGI", "Jorhat - Bogibeel South Approach", "SUP-JOR", "BRG-BOGI", 95.0, 110.0, "arterial", "low", "monsoon_rain", False, "caution_reported", 1.1),
        ("EDG-BOGI-DHE", "Bogibeel Bridge - Dhemaji Link", "BRG-BOGI", "RC-DHE", 38.0, 48.0, "bridge", "none", None, False, "clear_no_known_hazard", 1.0),
        ("EDG-JOR-MAJ-FERRY", "Jorhat - Majuli Brahmaputra Boat Channel", "SUP-JOR", "RC-MAJ", 28.0, 55.0, "waterway", "moderate", "strong_river_current", False, "caution_reported", 1.2),
    ]
    for code, name, a, b, dist, mins, rtype, hlevel, htype, closed, cond, wfactor in corridors:
        for suffix, src_code, dst_code in (("FWD", a, b), ("REV", b, a)):
            db.add(
                RoadEdge(
                    code=f"{code}" if suffix == "FWD" else f"{code}-REV",
                    name=name if suffix == "FWD" else f"{name} (Return)",
                    from_node_id=nodes_by_code[src_code].id,
                    to_node_id=nodes_by_code[dst_code].id,
                    distance_km=dist,
                    base_travel_time_min=mins,
                    road_type=rtype,
                    hazard_level=hlevel,
                    hazard_type=htype,
                    is_closed=closed,
                    condition_status=cond,
                    weather_caution_factor=wfactor,
                    source="seeded_demo",
                    verification_status="simulated",
                )
            )
    db.flush()
    return items_by_code, nodes_by_code


def seed_demo_scenario(db: Session, reset: bool = False) -> dict[str, int]:
    """
    Seed the synthetic Brahmaputra Valley Monsoon Flood emergency scenario ("Operation JalSetu").
    All records are explicitly marked as seeded_demo / simulated provenance.
    Never overwrites existing operational data when reset=False.
    """
    existing_incident = db.scalar(select(Incident).order_by(Incident.id.asc()).limit(1))
    existing_item = db.scalar(select(SupplyItem.id).limit(1))
    if (existing_incident is not None or existing_item is not None) and not reset:
        return {"already_seeded": 1, "incident_id": existing_incident.id if existing_incident else 0}

    if reset:
        clear_all_operational_data(db)

    items_by_code, nodes_by_code = _seed_supply_items_and_network(db)

    # 4. Suppliers
    suppliers_spec = [
        dict(code="SUP-GUW", name="Kamrup Central State Depot", location_name="Guwahati Logistics Hub", latitude=26.1445, longitude=91.7362, node="SUP-GUW", organisation_type="government_depot", availability_status="available", cap=3500),
        dict(code="SUP-TEZ", name="North Bank NGO Logistics Warehouse", location_name="Tezpur Forward Base", latitude=26.6528, longitude=92.7926, node="SUP-TEZ", organisation_type="ngo_warehouse", availability_status="available", cap=2500),
        dict(code="SUP-JOR", name="Upper Basin Medical & Relief Hub", location_name="Jorhat Regional Warehouse", latitude=26.7509, longitude=94.2037, node="SUP-JOR", organisation_type="medical_hub", availability_status="available", cap=2500),
    ]
    suppliers_by_code: dict[str, Supplier] = {}
    for spec in suppliers_spec:
        sup = Supplier(
            code=spec["code"],
            name=spec["name"],
            location_name=spec["location_name"],
            latitude=spec["latitude"],
            longitude=spec["longitude"],
            road_node_id=nodes_by_code[spec["node"]].id,
            organisation_type=spec["organisation_type"],
            availability_status=spec["availability_status"],
            fulfilment_capacity_per_dispatch=spec["cap"],
            data_source="seeded_demo",
            verification_status="simulated",
        )
        db.add(sup)
        db.flush()
        suppliers_by_code[sup.code] = sup

    # 5. Inventory (Total Water = 130 vs Demand = 170 to force competitive equity & partial fulfilment!)
    inventory_matrix = {
        "SUP-GUW": {"ITEM-WAT": 70, "ITEM-MED": 15, "ITEM-FOOD": 90, "ITEM-SHLT": 35, "ITEM-PWR": 6, "ITEM-SAN": 50},
        "SUP-TEZ": {"ITEM-WAT": 35, "ITEM-MED": 10, "ITEM-FOOD": 60, "ITEM-SHLT": 40, "ITEM-PWR": 0, "ITEM-SAN": 45},
        "SUP-JOR": {"ITEM-WAT": 25, "ITEM-MED": 30, "ITEM-FOOD": 30, "ITEM-SHLT": 10, "ITEM-PWR": 2, "ITEM-SAN": 35},
    }
    for sup_code, stock_map in inventory_matrix.items():
        sup = suppliers_by_code[sup_code]
        for item_code, total_qty in stock_map.items():
            db.add(
                Inventory(
                    supplier_id=sup.id,
                    item_id=items_by_code[item_code].id,
                    total_stock=total_qty,
                    reserved_stock=0,
                    available_stock=total_qty,
                    data_source="seeded_demo",
                    verification_status="simulated",
                )
            )
    db.flush()

    # 6. Relief Centres (4 Centres)
    centres_spec = [
        dict(code="RC-MAJ", name="Majuli Riverbank Relief Camp", location_name="Majuli Island Sector 2", latitude=26.9544, longitude=94.1670, node="RC-MAJ", pop=4200, vuln=0.90, vnotes="High elderly & infant share; river island isolation risk", acc="critical_access", anotes="Only embankment road and boat corridor currently passable"),
        dict(code="RC-BAR", name="Barpeta Flood Relief Shelter", location_name="Barpeta Lowland Zone", latitude=26.3229, longitude=91.0067, node="RC-BAR", pop=3100, vuln=0.78, vnotes="Severe sanitation exposure from standing floodwater", acc="restricted", anotes="Moderate waterlogging on approach routes"),
        dict(code="RC-DHE", name="Dhemaji Primary School Shelter", location_name="Dhemaji North Basin", latitude=27.4728, longitude=94.5554, node="RC-DHE", pop=1900, vuln=0.82, vnotes="Remote underserved camp; medical clinic operating on backup battery", acc="restricted", anotes="Feeder road condition unverified in northern stretch"),
        dict(code="RC-MOR", name="Morigaon Community Centre", location_name="Morigaon District HQ", latitude=26.2528, longitude=92.3396, node="RC-MOR", pop=2400, vuln=0.65, vnotes="Mixed displaced families", acc="open", anotes="Main highway open"),
    ]
    centres_by_code: dict[str, ReliefCentre] = {}
    for spec in centres_spec:
        rc = ReliefCentre(
            code=spec["code"],
            name=spec["name"],
            location_name=spec["location_name"],
            latitude=spec["latitude"],
            longitude=spec["longitude"],
            road_node_id=nodes_by_code[spec["node"]].id,
            population_affected=spec["pop"],
            vulnerability_index=spec["vuln"],
            vulnerability_notes=spec["vnotes"],
            accessibility_level=spec["acc"],
            accessibility_notes=spec["anotes"],
            status="active",
            data_source="seeded_demo",
            verification_status="simulated",
        )
        db.add(rc)
        db.flush()
        centres_by_code[rc.code] = rc

    # 7. Fleet (5 Vehicles across varied capacities and types)
    vehicles_spec = [
        dict(reg="VEH-101", name="RG-TRK-101 Heavy Relief Carrier", vtype="heavy_truck", cap=2400.0, cats=["water", "food", "shelter", "power", "sanitation", "medical"], speed=45.0, node="SUP-GUW"),
        dict(reg="VEH-102", name="RG-TRK-102 Basin Logistics Truck", vtype="heavy_truck", cap=1800.0, cats=["water", "food", "shelter", "power", "sanitation"], speed=48.0, node="SUP-GUW"),
        dict(reg="VEH-201", name="RG-MED-201 Cold-Chain Medical 4x4", vtype="refrigerated_van", cap=900.0, cats=["medical", "water", "sanitation"], speed=55.0, node="SUP-JOR"),
        dict(reg="VEH-301", name="RG-UTL-301 Tezpur All-Terrain 4x4", vtype="4x4_utility", cap=1200.0, cats=["water", "medical", "food", "shelter", "sanitation", "power"], speed=44.0, node="SUP-TEZ"),
        dict(reg="VEH-401", name="RG-BOT-401 Brahmaputra Rescue Boat", vtype="rescue_boat", cap=800.0, cats=["water", "medical", "food", "sanitation"], speed=28.0, node="SUP-JOR"),
    ]
    for spec in vehicles_spec:
        node = nodes_by_code[spec["node"]]
        db.add(
            Vehicle(
                registration_code=spec["reg"],
                name=spec["name"],
                vehicle_type=spec["vtype"],
                capacity_kg=spec["cap"],
                supported_categories=spec["cats"],
                speed_kmh=spec["speed"],
                current_lat=node.latitude,
                current_lon=node.longitude,
                current_node_id=node.id,
                home_base_node_id=node.id,
                status="available",
                data_source="seeded_demo",
                verification_status="simulated",
            )
        )
    db.flush()

    # 8. Seeded Flood Emergency Incident & Competing Requirements
    incident = Incident(
        incident_code="INC-2026-JALSETU",
        name="Operation JalSetu — Brahmaputra Monsoon Flood Emergency (Synthetic Demo)",
        incident_type="flood",
        severity=5,
        description=(
            "Severe monsoon river swelling across four districts in the synthetic Brahmaputra Basin scenario. "
            "Multiple embankments strained; Majuli and Dhemaji camps report acute drinking water, medical, and backup power shortfalls."
        ),
        geographical_area="Central & Upper Brahmaputra Basin (Synthetic Demo)",
        center_lat=26.6800,
        center_lon=93.0500,
        status="detected",
        data_source="seeded_demo",
        verification_status="simulated",
    )
    db.add(incident)
    db.flush()

    requirements_spec = [
        # Majuli (very urgent, island access)
        ("RC-MAJ", "ITEM-WAT", 60, 6, 5.0),
        ("RC-MAJ", "ITEM-MED", 25, 6, 4.5),
        ("RC-MAJ", "ITEM-FOOD", 50, 10, 3.0),
        ("RC-MAJ", "ITEM-PWR", 3, 8, 4.0),
        # Dhemaji (remote, underserved, needs generator from SUP-GUW across Kaliabhomora bridge or Jorhat!)
        ("RC-DHE", "ITEM-WAT", 45, 8, 6.0),
        ("RC-DHE", "ITEM-MED", 20, 8, 5.5),
        ("RC-DHE", "ITEM-PWR", 4, 8, 6.0),
        ("RC-DHE", "ITEM-FOOD", 30, 12, 3.5),
        # Barpeta
        ("RC-BAR", "ITEM-WAT", 30, 10, 2.5),
        ("RC-BAR", "ITEM-FOOD", 60, 12, 2.5),
        ("RC-BAR", "ITEM-SHLT", 35, 16, 2.0),
        ("RC-BAR", "ITEM-SAN", 35, 12, 3.0),
        # Morigaon
        ("RC-MOR", "ITEM-WAT", 35, 12, 1.5),
        ("RC-MOR", "ITEM-FOOD", 40, 14, 1.5),
        ("RC-MOR", "ITEM-SHLT", 25, 18, 1.0),
    ]
    now = datetime.now(timezone.utc)
    for rc_code, item_code, qty, due_hours, wait_hours in requirements_spec:
        item = items_by_code[item_code]
        db.add(
            SupplyRequirement(
                incident_id=incident.id,
                relief_centre_id=centres_by_code[rc_code].id,
                item_id=item.id,
                required_quantity=qty,
                allocated_quantity=0,
                delivered_quantity=0,
                remaining_quantity=qty,
                unit=item.unit,
                required_by_time=_utc_offset(due_hours),
                waiting_since=now - timedelta(hours=wait_hours),
                status="pending",
                data_source="seeded_demo",
                verification_status="simulated",
            )
        )

    db.add(
        AuditRecord(
            actor_type="system",
            actor_id="seed_loader",
            action="seed_demo_scenario",
            entity_type="incident",
            entity_id=incident.id,
            previous_state={},
            new_state={"incident_code": incident.incident_code, "centres": 4, "suppliers": 3, "vehicles": 5},
            reason="Initialised synthetic Brahmaputra flood emergency dataset (Operation JalSetu)",
        )
    )
    db.commit()
    return {
        "incident_id": incident.id,
        "relief_centres": len(centres_by_code),
        "suppliers": len(suppliers_by_code),
        "vehicles": len(vehicles_spec),
        "requirements": len(requirements_spec),
    }
