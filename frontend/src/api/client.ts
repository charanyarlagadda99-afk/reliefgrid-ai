const VITE_ENV = (import.meta as { env?: Record<string, string | undefined> }).env ?? {};
const API_BASE = (VITE_ENV.VITE_API_BASE_URL || "").replace(/\/+$/, "");

let _csrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  _csrfToken = token && token.trim() ? token.trim() : null;
}

export function getCsrfToken(): string | null {
  return _csrfToken;
}

export function resolveWsUrl(): string {
  const explicit = VITE_ENV.VITE_WS_BASE_URL || VITE_ENV.VITE_WS_URL;
  if (explicit) return explicit;
  if (API_BASE && /^https?:\/\//.test(API_BASE)) {
    return `${API_BASE.replace(/^http/, "ws")}/ws/operations`;
  }
  if (typeof window !== "undefined") {
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${protocol}//${window.location.host}/ws/operations`;
  }
  return "ws://127.0.0.1:8000/ws/operations";
}

export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method || "GET").toUpperCase();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((init?.headers as Record<string, string> | undefined) ?? {}),
  };
  if (_csrfToken && method !== "GET" && method !== "HEAD" && method !== "OPTIONS" && !headers["X-CSRF-Token"]) {
    headers["X-CSRF-Token"] = _csrfToken;
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: init?.credentials ?? "include",
    headers,
  });
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      detail = body.detail || JSON.stringify(body);
    } catch {
      // ignore non-json body
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export interface AuthSessionStatus {
  auth_required: boolean;
  read_only_mode: boolean;
  session_login_enabled: boolean;
  authenticated: boolean;
  username: string | null;
  role: string;
  csrf_token: string | null;
  expires_at: string | null;
}

export interface HealthStatus {
  status: string;
  service: string;
  environment: string;
  database_connected: boolean;
  database_backend?: string;
  serverless_mode?: boolean;
  realtime_transport?: string;
  incidents_loaded: number;
  security?: {
    auth_enforced?: boolean;
    read_only_mode?: boolean;
    operator_auth_enabled?: boolean;
    session_login_enabled?: boolean;
    ai_rate_limit_per_minute?: number;
    rate_limiter_scope?: string;
  };
  gemini: {
    configured: boolean;
    model: string;
    fallback_model?: string | null;
    fallback_mode_active: boolean;
  };
  simulation_disclaimer: string;
  timestamp: string;
}

export interface DashboardData {
  incident: {
    id: number;
    incident_code: string;
    name: string;
    incident_type: string;
    severity: number;
    status: string;
    geographical_area: string;
    data_source: string;
    verification_status: string;
  };
  kpis: {
    total_required_units: number;
    currently_allocated_units: number;
    delivered_units: number;
    unmet_units: number;
    fulfilment_pct: number;
    coverage_pct: number;
    active_missions: number;
    delivered_missions: number;
    vehicles_available: number;
    vehicles_fault: number;
    vehicles_total: number;
    closed_road_segments: number;
    inventory_total_units: number;
    inventory_reserved_units: number;
    inventory_available_units: number;
    latest_plan_version: number;
  };
  recent_executions: Array<{
    id: number;
    agent_name: string;
    task_type: string;
    model_used: string;
    fallback_used: boolean;
    final_status: string;
    decision_summary: string;
    duration_ms: number;
    started_at: string;
  }>;
  recent_events: Array<{
    id: number;
    event_type: string;
    source: string;
    processing_status: string;
    payload: Record<string, unknown>;
    created_at: string;
  }>;
}

export interface SupplyItemRecord {
  id: number;
  code: string;
  name: string;
  category: string;
  unit: string;
  criticality: number;
  weight_kg_per_unit: number;
  shelf_life_hours: number | null;
  handling_requirements: string;
}

export interface SupplyRequirementItem {
  id: number;
  relief_centre_id: number;
  relief_centre_code: string;
  relief_centre_name: string;
  item_id: number;
  item_code: string;
  item_name: string;
  required_quantity: number;
  allocated_quantity: number;
  delivered_quantity: number;
  remaining_quantity: number;
  unallocated_quantity: number;
  priority_score: number;
  priority_breakdown: {
    formula_version?: string;
    score?: number;
    contributions?: Record<string, number>;
    explanation?: string;
  };
  unit: string;
  status: string;
  data_source: string;
  verification_status: string;
}

export interface IncidentRecord {
  id: number;
  incident_code: string;
  name: string;
  incident_type: string;
  severity: number;
  description: string;
  geographical_area: string;
  center_lat: number;
  center_lon: number;
  status: string;
  data_source: string;
  verification_status: string;
  created_at: string;
  requirements: SupplyRequirementItem[];
}

export interface ReliefCentreRecord {
  id: number;
  code: string;
  name: string;
  location_name: string;
  latitude: number;
  longitude: number;
  road_node_id: number | null;
  population_affected: number;
  vulnerability_index: number;
  vulnerability_notes: string;
  accessibility_level: string;
  accessibility_notes: string;
  status: string;
  data_source: string;
  verification_status: string;
}

export interface SupplierRecord {
  id: number;
  code: string;
  name: string;
  location_name: string;
  latitude: number;
  longitude: number;
  road_node_id: number | null;
  organisation_type: string;
  availability_status: string;
  fulfilment_capacity_per_dispatch: number;
  data_source: string;
  verification_status: string;
  inventory_items: Array<{
    id: number;
    supplier_id: number;
    item_id: number;
    item_code: string;
    item_name: string;
    category: string;
    unit: string;
    total_stock: number;
    reserved_stock: number;
    available_stock: number;
    data_source: string;
    verification_status: string;
    last_updated_at: string;
  }>;
}

export interface RoadNetworkData {
  nodes: Array<{
    id: number;
    code: string;
    name: string;
    node_type: string;
    latitude: number;
    longitude: number;
    elevation_m: number;
  }>;
  edges: Array<{
    id: number;
    code: string;
    name: string;
    from_node_id: number;
    to_node_id: number;
    from_coords: [number, number];
    to_coords: [number, number];
    distance_km: number;
    base_travel_time_min: number;
    road_type: string;
    hazard_level: string;
    hazard_type: string | null;
    is_closed: boolean;
    closure_reason: string | null;
    condition_status: string;
    weather_caution_factor: number;
    source: string;
  }>;
}

export interface VehicleRecord {
  id: number;
  registration_code: string;
  name: string;
  vehicle_type: string;
  capacity_kg: number;
  supported_categories: string[];
  speed_kmh: number;
  current_lat: number;
  current_lon: number;
  current_node_id: number | null;
  status: string;
  current_mission_id: number | null;
  data_source: string;
  verification_status: string;
}

export interface DeliveryMissionRecord {
  id: number;
  mission_code: string;
  incident_id: number;
  vehicle_id: number | null;
  vehicle_registration: string | null;
  vehicle_name: string | null;
  origin_supplier_id: number;
  origin_supplier_code: string;
  origin_supplier_name: string;
  destination_centre_id: number;
  destination_centre_code: string;
  destination_centre_name: string;
  allocated_supplies: Array<{
    allocation_id: number;
    item_code: string;
    item_name: string;
    quantity: number;
    weight_kg: number;
  }>;
  total_weight_kg: number;
  route_node_ids: number[];
  route_edge_ids: number[];
  route_coordinates: [number, number][];
  alternative_routes: Array<{
    edge_codes: string[];
    distance_km: number;
    estimated_travel_time_min: number;
    risk_score: number;
    risk_summary: string;
  }>;
  estimated_distance_km: number;
  estimated_travel_time_min: number;
  route_risk_score: number;
  route_risk_summary: string;
  route_selection_reason: string;
  estimated_departure: string | null;
  estimated_arrival: string | null;
  actual_delivery_time: string | null;
  progress_pct: number;
  current_lat: number;
  current_lon: number;
  mission_status: string;
  plan_version: number;
  replan_reason: string | null;
  is_simulated: boolean;
  data_source: string;
  verification_status: string;
}

export interface AllocationsResponse {
  incident_id: number;
  allocations: Array<{
    id: number;
    allocation_code: string;
    requirement_id: number;
    relief_centre_code: string;
    relief_centre_name: string;
    supplier_code: string;
    supplier_name: string;
    item_code: string;
    item_name: string;
    allocated_quantity: number;
    delivered_quantity: number;
    reservation_status: string;
    allocation_score: number;
    priority_factors: Record<string, unknown>;
    plan_version: number;
    created_at: string;
  }>;
  unmet_requirements: Array<{
    requirement_id: number;
    relief_centre_code: string;
    relief_centre_name: string;
    item_code: string;
    item_name: string;
    required_quantity: number;
    allocated_quantity: number;
    delivered_quantity: number;
    unmet_quantity: number;
    priority_score: number;
    status: string;
  }>;
}

export interface AgentExecutionRecord {
  id: number;
  agent_id: string;
  agent_name: string;
  task_id: string;
  triggering_event_id: number | null;
  task_type: string;
  input_payload: Record<string, unknown>;
  output_payload: Record<string, unknown>;
  prompt_version: string | null;
  model_used: string | null;
  fallback_used: boolean;
  tool_calls: Array<{ tool: string; arguments: Record<string, unknown>; result_summary: string }>;
  validation_status: string;
  final_status: string;
  decision_summary: string;
  state_changes: string[];
  error_message: string | null;
  started_at: string;
  completed_at: string | null;
  duration_ms: number;
}

export interface OperationalEventRecord {
  id: number;
  event_type: string;
  entity_type: string;
  entity_id: number | null;
  payload: Record<string, unknown>;
  source: string;
  idempotency_key: string | null;
  processing_status: string;
  error_message: string | null;
  created_at: string;
  processed_at: string | null;
}

export interface AuditRecordEntry {
  id: number;
  actor_type: string;
  actor_id: string;
  action: string;
  entity_type: string;
  entity_id: number | null;
  previous_state: Record<string, unknown>;
  new_state: Record<string, unknown>;
  reason: string;
  timestamp: string;
}
