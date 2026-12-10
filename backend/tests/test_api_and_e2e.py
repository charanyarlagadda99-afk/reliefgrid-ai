from __future__ import annotations

from types import SimpleNamespace

import httpx
from sqlalchemy import select

from app.agents.gemini_client import GeminiLogisticsGateway
from app.agents.orchestrator import MultiAgentCoordinator
from app.config import get_settings
from app.engine.weather import fetch_weather_for_location
from app.models import (
    AgentExecution,
    Incident,
)


def test_parse_report_gemini_fallback_when_unconfigured(api_client):
    resp = api_client.post(
        "/api/incidents/parse-report",
        json={
            "report_text": "Severe flooding near Majuli Riverbank Relief Camp; urgent request for 40 jerrycans water and 15 medical kits.",
            "auto_create": False,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["fallback_used"] is True
    assert data["model_used"] == "deterministic-fallback"
    assert "Majuli Riverbank Relief Camp" in data["parsed"]["affected_locations"]
    assert any(n["item_code"] == "ITEM-WAT" and n["quantity"] == 40 for n in data["parsed"]["extracted_needs"])


def test_parse_report_with_mocked_gemini_interactions_and_rate_limit_fallback(isolated_db, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-test-key-not-real")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-4-hydrogen")
    get_settings.cache_clear()

    valid_json = (
        '{"incident_name":"Dhemaji Flash Flood","incident_type":"flood","recommended_severity":5,'
        '"geographical_area":"Dhemaji North Basin","affected_locations":["Dhemaji Primary School Shelter"],'
        '"extracted_needs":[{"item_code":"ITEM-WAT","item_name":"Clean Drinking Water (20L Jerrycan)",'
        '"quantity":30,"unit":"jerrycans","target_centre_name":"Dhemaji Primary School Shelter","confidence_note":"explicit"}],'
        '"missing_or_ambiguous":[],"conflicting_details":[],"summary":"Dhemaji camp needs 30 water jerrycans."}'
    )

    class FakeInteractions:
        def create(self, **_kwargs):
            return SimpleNamespace(output_text=valid_json)

    mock_gateway = GeminiLogisticsGateway(client_factory=lambda _k: SimpleNamespace(interactions=FakeInteractions()))
    coord = MultiAgentCoordinator(gateway=mock_gateway)
    parsed, exec_rec = coord.parse_natural_language_report(
        isolated_db,
        "Flash flood in Dhemaji Primary School Shelter requesting 30 jerrycans of drinking water.",
    )
    assert exec_rec.fallback_used is False
    assert exec_rec.model_used == "gemini-4-hydrogen"
    assert parsed.recommended_severity == 5
    assert parsed.extracted_needs[0].quantity == 30

    # Now test Gemini 429 rate-limit failure -> honest fallback without crashing
    class FailingClient:
        class _Models:
            @staticmethod
            def generate_content(**_kwargs):
                raise RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded")

        models = _Models

    rate_limited_gw = GeminiLogisticsGateway(client_factory=lambda _k: FailingClient())
    coord_rl = MultiAgentCoordinator(gateway=rate_limited_gw)
    parsed_fb, exec_fb = coord_rl.parse_natural_language_report(
        isolated_db,
        "Flooding at Barpeta requesting 20 ration packs.",
    )
    assert exec_fb.fallback_used is True
    assert exec_fb.final_status == "fallback_completed"
    assert "429" in (exec_fb.error_message or "")
    assert parsed_fb.incident_type == "flood"
    get_settings.cache_clear()


def test_malformed_external_weather_handling(isolated_db, monkeypatch):
    def fake_get(*_args, **_kwargs):
        req = httpx.Request("GET", "https://api.open-meteo.com/v1/forecast")
        return httpx.Response(200, json={"unexpected": "malformed"}, request=req)

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    obs = fetch_weather_for_location(
        isolated_db,
        location_name="Majuli Test",
        latitude=26.95,
        longitude=94.16,
        force_refresh=True,
    )
    assert obs.data_status == "unavailable"
    assert obs.source == "fallback_unavailable"
    assert obs.hazard_advisory_level == "unknown"


def test_full_end_to_end_flood_coordination_and_replanning_lifecycle(api_client):
    # 1. Verify dashboard & initial coordinated demo state
    dash1 = api_client.get("/api/dashboard").json()
    inc_id = dash1["incident"]["id"]
    assert dash1["kpis"]["latest_plan_version"] >= 1
    assert dash1["kpis"]["currently_allocated_units"] > 0
    assert dash1["kpis"]["unmet_units"] >= 40  # Water scarcity = 40 unmet

    # 2. Verify allocations & missions exist and respect stock invariant
    suppliers = api_client.get("/api/suppliers").json()
    for sup in suppliers:
        for inv in sup["inventory_items"]:
            assert inv["available_stock"] == inv["total_stock"] - inv["reserved_stock"]
            assert inv["available_stock"] >= 0

    missions_v1 = api_client.get("/api/missions").json()
    assert len(missions_v1) >= 3

    # 3. Dispatch all assigned missions in simulation mode & advance simulation
    disp = api_client.post(f"/api/missions/dispatch-all?incident_id={inc_id}").json()
    assert disp["is_simulated"] is True
    assert disp["dispatched_count"] >= 3

    tick = api_client.post(f"/api/simulation/advance?incident_id={inc_id}", json={"progress_increment_pct": 40.0}).json()
    assert tick["updated_count"] >= 3

    # 4. Inject Bridge Closure with idempotency key & verify duplicate replay protection
    closure_payload = {
        "edge_code": "EDG-KALI-BRIDGE",
        "reason": "Kaliabhomora approach pier scoured by floodwaters",
        "idempotency_key": "demo-bridge-close-001",
        "auto_replan": True,
    }
    r_close = api_client.post(f"/api/disruptions/bridge-closure?incident_id={inc_id}", json=closure_payload)
    assert r_close.status_code == 200
    close_data = r_close.json()
    assert close_data["duplicate_ignored"] is False
    assert close_data["comparison"]["has_comparison"] is True

    r_dup = api_client.post(f"/api/disruptions/bridge-closure?incident_id={inc_id}", json=closure_payload)
    assert r_dup.status_code == 200
    assert r_dup.json()["duplicate_ignored"] is True

    # 5. Inject Vehicle Breakdown on an active vehicle
    missions_after_close = api_client.get("/api/missions").json()
    active_m = next(m for m in missions_after_close if m["mission_status"] in {"dispatched", "en_route", "rerouted", "assigned"} and m["vehicle_registration"])
    r_veh = api_client.post(
        f"/api/disruptions/vehicle-failure?incident_id={inc_id}",
        json={"registration_code": active_m["vehicle_registration"], "reason": "Axle failure"},
    )
    assert r_veh.status_code == 200

    # 6. Inject Demand Increase + Stock Reduction
    r_dem = api_client.post(
        f"/api/disruptions/demand-increase?incident_id={inc_id}",
        json={"relief_centre_code": "RC-MOR", "item_code": "ITEM-FOOD", "additional_quantity": 10},
    )
    assert r_dem.status_code == 200

    r_stk = api_client.post(
        f"/api/disruptions/stock-reduction?incident_id={inc_id}",
        json={"supplier_code": "SUP-TEZ", "item_code": "ITEM-SHLT", "new_total_stock": 20},
    )
    assert r_stk.status_code == 200

    # 7. Confirm delivery on an active mission & verify reconciliation
    missions_live = api_client.get("/api/missions").json()
    deliverable = next(
        m for m in missions_live if m["mission_status"] in {"dispatched", "en_route", "rerouted", "delayed"}
    )
    r_deliv = api_client.post(f"/api/missions/{deliverable['id']}/confirm-delivery", json={"notes": "E2E test sign-off"})
    assert r_deliv.status_code == 200
    assert r_deliv.json()["status"] == "delivered"

    # 8. Verify dashboard delivered count, agent execution traces, and plan comparison
    dash_final = api_client.get("/api/dashboard").json()
    assert dash_final["kpis"]["delivered_units"] > 0
    assert dash_final["kpis"]["delivered_missions"] >= 1
    assert len(api_client.get("/api/agents/executions").json()) >= 7

    comp = api_client.get(f"/api/incidents/{inc_id}/plan-comparison").json()
    assert len(comp["available_versions"]) >= 3
    assert comp["comparison"]["has_comparison"] is True

    # 9. Verify Copilot endpoint works cleanly in fallback mode and logs execution
    cop = api_client.post("/api/agents/copilot", json={"prompt": "What are the current closed roads and shortages?", "incident_id": inc_id})
    assert cop.status_code == 200
    assert cop.json()["fallback_used"] is True
    assert len(cop.json()["tool_calls"]) >= 1

    # 10. Verify analytics, audit records, events, route explorer, and manual incident creation
    assert api_client.get("/api/analytics").status_code == 200
    assert len(api_client.get("/api/audit-records").json()) >= 2
    assert len(api_client.get("/api/events").json()) >= 2

    net = api_client.get("/api/network").json()
    n_src = next(n for n in net["nodes"] if n["code"] == "SUP-GUW")
    n_dst = next(n for n in net["nodes"] if n["code"] == "RC-MOR")
    rq = api_client.post(
        "/api/network/routes",
        json={"origin_node_id": n_src["id"], "destination_node_id": n_dst["id"], "mode": "road"},
    )
    assert rq.status_code == 200
    assert rq.json()["reachable"] is True

    # Reset demo cleanly via endpoint
    rst = api_client.post("/api/demo/reset?auto_coordinate=true")
    assert rst.status_code == 200
    assert rst.json()["status"] == "reset_complete"


def test_mocked_gemini_function_calling_allowlist_and_disallowed_tool(isolated_db, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-test-key-not-real")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-4-hydrogen")
    get_settings.cache_clear()

    call_count = {"n": 0}

    class FakeModels:
        def generate_content(self, **_kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return SimpleNamespace(
                    function_calls=[
                        SimpleNamespace(name="get_hazard_information", args={}),
                        SimpleNamespace(name="drop_database_unrestricted", args={}),  # must be rejected safely!
                    ],
                    candidates=[SimpleNamespace(content="tool_request")],
                    text=None,
                )
            return SimpleNamespace(
                function_calls=[],
                candidates=[],
                text="Verified road hazards via allowlisted tool; disallowed tool was rejected.",
            )

    gw = GeminiLogisticsGateway(client_factory=lambda _k: SimpleNamespace(models=FakeModels()))
    coord = MultiAgentCoordinator(gateway=gw)
    res = coord.run_copilot_query(isolated_db, "Check current road hazards")
    assert res["fallback_used"] is False
    assert res["api_mode"] == "gemini_models_function_calling"
    assert len(res["tool_calls"]) == 2
    assert res["tool_calls"][0]["tool"] == "get_hazard_information"
    assert "not allowed" in res["tool_calls"][1]["result_summary"].lower() or "rejected" in res["tool_calls"][1]["result_summary"].lower()
    get_settings.cache_clear()


def test_gemini_http_timeout_and_no_redundant_fallback_on_auth_or_429(isolated_db, monkeypatch):
    """RG-AUD-003: Verify HttpOptions(timeout=ms) wiring & single-shot fail-fast on auth/429/malformed errors."""
    monkeypatch.setenv("GEMINI_API_KEY", "fake-test-key-not-real")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("GEMINI_USE_INTERACTIONS_API", "true")
    monkeypatch.setenv("GEMINI_TIMEOUT_SECONDS", "12")
    get_settings.cache_clear()

    seen_timeouts: list[int] = []
    models_calls = {"n": 0}

    def run_case(err_to_raise: Exception):
        interactions_calls = {"n": 0}
        models_calls["n"] = 0

        class FakeInteractions:
            def create(self, **_kwargs):
                interactions_calls["n"] += 1
                raise err_to_raise

        class FakeModels:
            def generate_content(self, **_kwargs):
                models_calls["n"] += 1
                return SimpleNamespace(text="{}")

        def factory(_key: str, timeout_ms: int):
            seen_timeouts.append(timeout_ms)
            return SimpleNamespace(interactions=FakeInteractions(), models=FakeModels())

        coord = MultiAgentCoordinator(gateway=GeminiLogisticsGateway(client_factory=factory))
        return coord.parse_natural_language_report(
            isolated_db,
            "Flash flood at Majuli Riverbank Relief Camp requesting 15 jerrycans water.",
        ), interactions_calls["n"], models_calls["n"]

    # Auth error: must NOT retry through models.generate_content
    (parsed_auth, exec_auth), ic_auth, mc_auth = run_case(RuntimeError("401 API_KEY_INVALID bad key"))
    assert seen_timeouts[-1] == 12_000
    assert ic_auth == 1
    assert mc_auth == 0
    assert exec_auth.fallback_used is True
    assert parsed_auth.incident_type == "flood"

    # Rate-limit 429: must NOT retry through models.generate_content
    (_parsed_rl, exec_rl), ic_rl, mc_rl = run_case(RuntimeError("429 RESOURCE_EXHAUSTED quota"))
    assert ic_rl == 1
    assert mc_rl == 0
    assert exec_rl.fallback_used is True

    # Malformed JSON schema: must NOT fallback into another API call
    class MalformedInteractions:
        def create(self, **_kwargs):
            return SimpleNamespace(output_text='{"incident_name":"Bad","unexpected_missing_fields":true}')

    gw_bad = GeminiLogisticsGateway(
        client_factory=lambda _k, _t: SimpleNamespace(
            interactions=MalformedInteractions(),
            models=SimpleNamespace(generate_content=lambda **_kw: models_calls.__setitem__("n", models_calls["n"] + 1)),
        )
    )
    models_calls["n"] = 0
    _, exec_bad = MultiAgentCoordinator(gateway=gw_bad).parse_natural_language_report(
        isolated_db,
        "Flooding at Barpeta requesting 20 packs ration.",
    )
    assert models_calls["n"] == 0
    assert exec_bad.fallback_used is True

    # Auth error carrying AQ. key must be redacted in persisted execution logs
    aq_dummy = "AQ." + "FakeTestToken1234567890"
    (_p_aq, exec_aq), _, _ = run_case(RuntimeError(f"401 failed with key {aq_dummy}"))
    assert "FakeTestToken" not in (exec_aq.error_message or "")
    assert "[REDACTED_KEY]" in (exec_aq.error_message or "")

    # Legacy Interactions schema deprecation MUST fall back cleanly once to models.generate_content
    valid_json = (
        '{"incident_name":"Barpeta River Rise","incident_type":"flood","recommended_severity":4,'
        '"geographical_area":"Barpeta Flood Relief Shelter","affected_locations":["Barpeta Flood Relief Shelter"],'
        '"extracted_needs":[],"missing_or_ambiguous":[],"conflicting_details":[],'
        '"summary":"Flooding near Barpeta shelter monitored."}'
    )

    class LegacyInteractions:
        def create(self, **_kwargs):
            raise RuntimeError("The legacy Interactions API schema is no longer supported.")

    class OkModels:
        def generate_content(self, **_kwargs):
            return SimpleNamespace(parsed=None, text=valid_json)

    gw_compat = GeminiLogisticsGateway(
        client_factory=lambda _k, _t: SimpleNamespace(interactions=LegacyInteractions(), models=OkModels())
    )
    parsed_compat, exec_compat = MultiAgentCoordinator(gateway=gw_compat).parse_natural_language_report(
        isolated_db,
        "Rising water near Barpeta Flood Relief Shelter.",
    )
    assert exec_compat.fallback_used is False
    assert parsed_compat.incident_name == "Barpeta River Rise"
    get_settings.cache_clear()


def test_genuine_multi_agent_handoffs_and_trace_records(isolated_db):
    """RG-AUD-011: Supply -> Allocation and Route -> Fleet typed handoffs execute in order & persist traces."""
    db = isolated_db
    inc = db.scalar(select(Incident).where(Incident.incident_code == "INC-2026-JALSETU"))
    coord = MultiAgentCoordinator()
    res = coord.run_full_coordination_pipeline(db, inc.id)
    db.commit()

    coord_exec = db.get(AgentExecution, res["coordinator_execution_id"])
    assert coord_exec is not None
    exec_ids = [
        coord_exec.output_payload["incident_assessment_exec"],
        coord_exec.output_payload["hazard_exec"],
        coord_exec.output_payload["supply_exec"],
        coord_exec.output_payload["allocation_exec"],
        coord_exec.output_payload["route_exec"],
        coord_exec.output_payload["fleet_exec"],
        coord_exec.id,
    ]
    assert all(eid > 0 for eid in exec_ids)

    execs = list(
        db.scalars(
            select(AgentExecution)
            .where(AgentExecution.id.in_(exec_ids))
            .order_by(AgentExecution.id.asc())
        ).all()
    )
    agent_ids = [e.agent_id for e in execs]
    assert agent_ids == [
        "agent_incident_needs",
        "agent_hazard_intel",
        "agent_supply_intel",
        "agent_allocation_opt",
        "agent_route_intel",
        "agent_fleet_mission",
        "agent_central_coordinator",
    ]
    alloc_exec = execs[3]
    fleet_exec = execs[5]
    assert alloc_exec.input_payload.get("handoff_supply_execution_id") == execs[2].id
    assert fleet_exec.input_payload.get("handoff_route_execution_id") == execs[4].id
    assert "handoff_chain" in coord_exec.output_payload


def test_security_demo_reset_prod_guard_atomic_inventory_and_unresolved_nl_location(api_client, monkeypatch):
    """RG-AUD-009 / 010A / 010B: Prod demo reset guard, atomic PATCH 409 check, and unresolved NL 422 gate."""
    # RG-AUD-009: In production without valid X-Demo-Reset-Token -> 403 and data untouched
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DEMO_RESET_TOKEN", "super-secret-reset-key")
    get_settings.cache_clear()

    incidents_before = api_client.get("/api/incidents").json()
    denied = api_client.post("/api/demo/reset?auto_coordinate=true")
    assert denied.status_code in {401, 403}
    wrong_tok = api_client.post("/api/demo/reset?auto_coordinate=true", headers={"X-Demo-Reset-Token": "wrong"})
    assert wrong_tok.status_code == 403
    assert len(api_client.get("/api/incidents").json()) == len(incidents_before)

    allowed = api_client.post(
        "/api/demo/reset?auto_coordinate=true",
        headers={"X-Demo-Reset-Token": "super-secret-reset-key"},
    )
    assert allowed.status_code == 200
    monkeypatch.setenv("APP_ENV", "development")
    get_settings.cache_clear()

    # RG-AUD-010A: Atomic PATCH /api/inventory rejects setting stock below reserved with 409
    sup = next(s for s in api_client.get("/api/suppliers").json() if any(i["reserved_stock"] > 0 for i in s["inventory_items"]))
    reserved_item = next(i for i in sup["inventory_items"] if i["reserved_stock"] > 0)
    conflict = api_client.patch(
        f"/api/inventory/{sup['id']}/{reserved_item['item_id']}",
        json={"total_stock": max(0, reserved_item["reserved_stock"] - 1), "reason": "Test under-reserved"},
    )
    assert conflict.status_code == 409

    ok_inv = api_client.patch(
        f"/api/inventory/{sup['id']}/{reserved_item['item_id']}",
        json={"total_stock": reserved_item["total_stock"] + 15, "reason": "Verified emergency restock"},
    )
    assert ok_inv.status_code == 200
    assert ok_inv.json()["available_stock"] == (reserved_item["total_stock"] + 15) - reserved_item["reserved_stock"]

    # RG-AUD-010B: Unresolved NL report with auto_create=True rejects 422 without inventing centres[0]
    parse_preview = api_client.post(
        "/api/incidents/parse-report",
        json={"report_text": "Heavy flooding at Unlisted Remote Village requesting 25 jerrycans water.", "auto_create": False},
    )
    assert parse_preview.status_code == 200
    assert parse_preview.json()["location_resolution_status"] == "unresolved"

    parse_blocked = api_client.post(
        "/api/incidents/parse-report",
        json={"report_text": "Heavy flooding at Unlisted Remote Village requesting 25 jerrycans water.", "auto_create": True},
    )
    assert parse_blocked.status_code == 422


def test_manual_incident_creation_hazard_change_and_partial_delivery_analytics(api_client):
    """Phase 8 endpoints: structured POST /api/incidents, hazard-change disruption, partial delivery -> analytics."""
    centres = api_client.get("/api/relief-centres").json()
    items = api_client.get("/api/items").json()
    target_centre = centres[0]
    water_item = next(i for i in items if i["code"] == "ITEM-WAT")

    create_resp = api_client.post(
        "/api/incidents",
        json={
            "name": "Upper Assam Embankment Breach",
            "incident_type": "flood",
            "severity": 5,
            "description": "Embankment overtopped near northern camp.",
            "geographical_area": "Majuli North Sector",
            "center_lat": target_centre["latitude"],
            "center_lon": target_centre["longitude"],
            "requirements": [
                {
                    "relief_centre_id": target_centre["id"],
                    "item_id": water_item["id"],
                    "required_quantity": 10,
                    "required_by_hours": 6,
                }
            ],
        },
    )
    assert create_resp.status_code in {200, 201}
    new_inc_id = create_resp.json()["id"]

    # Hazard change endpoint records advisory without marking bridge closed
    haz_resp = api_client.post(
        f"/api/disruptions/hazard-change?incident_id={new_inc_id}",
        json={
            "edge_code": "EDG-KALI-BRIDGE",
            "hazard_level": "high",
            "hazard_type": "crosswind_embankment_scour",
            "weather_caution_factor": 1.65,
            "is_closed": False,
            "auto_replan": False,
        },
    )
    assert haz_resp.status_code == 200

    # Coordinate initial JalSetu incident, dispatch, and perform partial delivery on first active mission
    jal_id = next(i["id"] for i in api_client.get("/api/incidents").json() if i["incident_code"] == "INC-2026-JALSETU")
    api_client.post(f"/api/missions/dispatch-all?incident_id={jal_id}")
    missions = api_client.get(f"/api/missions?incident_id={jal_id}").json()
    active_m = next(m for m in missions if m["mission_status"] in {"dispatched", "en_route", "rerouted"})
    line0 = active_m["allocated_supplies"][0]
    partial_qty = max(1, line0["quantity"] // 2)

    deliv_resp = api_client.post(
        f"/api/missions/{active_m['id']}/confirm-delivery",
        json={"delivered_quantities": {str(line0["allocation_id"]): partial_qty}, "notes": "Partial gate drop"},
    )
    assert deliv_resp.status_code == 200
    assert deliv_resp.json()["status"] == "delivered"

    analytics = api_client.get(f"/api/analytics?incident_id={jal_id}").json()
    assert analytics["incident_id"] == jal_id
    assert sum(c["delivered"] for c in analytics["fulfilment_by_centre"]) >= partial_qty
