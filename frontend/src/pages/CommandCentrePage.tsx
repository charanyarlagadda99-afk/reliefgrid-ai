import React from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CloudRain, Play, RefreshCw, Send } from "lucide-react";
import {
  apiFetch,
  DashboardData,
  DeliveryMissionRecord,
  ReliefCentreRecord,
  RoadNetworkData,
  SupplierRecord,
  VehicleRecord,
} from "@/api/client";
import { OperationsMapCanvas } from "@/components/OperationsMapCanvas";
import { Button, Card, CardHeader, ProvenanceTag, StatePanel, StatusBadge } from "@/components/ui/primitives";
import { useOperationalContext } from "@/context/OperationalContext";

export const CommandCentrePage: React.FC = () => {
  const queryClient = useQueryClient();
  const { activeIncidentId, activeIncident } = useOperationalContext();

  const dashQuery = useQuery({
    queryKey: ["dashboard", activeIncidentId],
    enabled: activeIncidentId !== null,
    queryFn: () => apiFetch<DashboardData>(`/api/dashboard?incident_id=${activeIncidentId}`),
  });

  const networkQuery = useQuery({ queryKey: ["network"], queryFn: () => apiFetch<RoadNetworkData>("/api/network") });
  const centresQuery = useQuery({ queryKey: ["relief-centres"], queryFn: () => apiFetch<ReliefCentreRecord[]>("/api/relief-centres") });
  const suppliersQuery = useQuery({ queryKey: ["suppliers"], queryFn: () => apiFetch<SupplierRecord[]>("/api/suppliers") });
  const vehiclesQuery = useQuery({ queryKey: ["vehicles"], queryFn: () => apiFetch<VehicleRecord[]>("/api/vehicles") });
  const missionsQuery = useQuery({
    queryKey: ["missions", activeIncidentId],
    enabled: activeIncidentId !== null,
    queryFn: () => apiFetch<DeliveryMissionRecord[]>(`/api/missions?incident_id=${activeIncidentId}`),
  });

  const coordinateMutation = useMutation({
    mutationFn: () => apiFetch(`/api/incidents/${activeIncidentId}/coordinate`, { method: "POST" }),
    onSuccess: () => queryClient.invalidateQueries(),
  });

  const dispatchAllMutation = useMutation({
    mutationFn: () => apiFetch(`/api/missions/dispatch-all?incident_id=${activeIncidentId}`, { method: "POST" }),
    onSuccess: () => queryClient.invalidateQueries(),
  });

  const advanceMutation = useMutation({
    mutationFn: () =>
      apiFetch(`/api/simulation/advance?incident_id=${activeIncidentId}`, {
        method: "POST",
        body: JSON.stringify({ progress_increment_pct: 35 }),
      }),
    onSuccess: () => queryClient.invalidateQueries(),
  });

  const weatherMutation = useMutation({
    mutationFn: () => apiFetch(`/api/weather/refresh`, { method: "POST" }),
    onSuccess: () => queryClient.invalidateQueries(),
  });

  const dash = dashQuery.data;

  return (
    <div className="space-y-4">
      {/* Flagship Header & Action Strip */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Command Centre</h1>
          <p className="text-xs text-[var(--rg-text-secondary)]">
            Operational picture uniting priority needs, verified inventory, hazard-aware routes, and fleet status.
          </p>
        </div>

        {dash && (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              onClick={() => coordinateMutation.mutate()}
              disabled={coordinateMutation.isPending || !activeIncidentId}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Run Coordination
            </Button>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => dispatchAllMutation.mutate()}
              disabled={dispatchAllMutation.isPending || !activeIncidentId}
            >
              <Send className="h-3.5 w-3.5" />
              Dispatch Assigned (Sim)
            </Button>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => advanceMutation.mutate()}
              disabled={advanceMutation.isPending || !activeIncidentId}
            >
              <Play className="h-3.5 w-3.5" />
              Advance Transit
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => weatherMutation.mutate()}
              disabled={weatherMutation.isPending}
            >
              <CloudRain className="h-3.5 w-3.5" />
              Sync Weather
            </Button>
          </div>
        )}
      </div>

      <StatePanel
        loading={dashQuery.isLoading}
        error={dashQuery.error}
        empty={!activeIncidentId}
        emptyMessage="No incidents registered. Create one under Incidents & Needs or reset the demo scenario."
      >
        {dash && (
          <>
            {/* Compact Operational Metric Ribbon + Incident Banner */}
            <Card className="p-3.5">
              <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-[var(--rg-border-default)]">
                <div className="space-y-0.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-xs font-semibold text-[var(--rg-accent-primary)]">
                      {dash.incident.incident_code}
                    </span>
                    <StatusBadge status={dash.incident.status} />
                    <StatusBadge status={`severity ${dash.incident.severity}/5`} tone="critical" />
                    <ProvenanceTag
                      source={dash.incident.data_source}
                      verification={dash.incident.verification_status}
                    />
                  </div>
                  <div className="text-sm font-semibold">{dash.incident.name}</div>
                </div>
                <div className="flex flex-wrap items-center gap-4 text-xs tabular-nums">
                  <div>
                    <div className="text-[10px] uppercase text-[var(--rg-text-muted)]">Coverage</div>
                    <div className="text-base font-semibold">
                      {dash.kpis.coverage_pct}%{" "}
                      <span className="text-xs font-normal text-[var(--rg-text-secondary)]">
                        ({dash.kpis.delivered_units} deliv)
                      </span>
                    </div>
                  </div>
                  <div className="h-7 w-px bg-[var(--rg-border-default)]" />
                  <div>
                    <div className="text-[10px] uppercase text-[var(--rg-text-muted)]">Unmet Deficit</div>
                    <div className="text-base font-semibold text-[var(--rg-status-warn)]">
                      {dash.kpis.unmet_units} units
                    </div>
                  </div>
                  <div className="h-7 w-px bg-[var(--rg-border-default)]" />
                  <div>
                    <div className="text-[10px] uppercase text-[var(--rg-text-muted)]">Available Stock</div>
                    <div className="text-base font-semibold">
                      {dash.kpis.inventory_available_units}{" "}
                      <span className="text-xs font-normal text-[var(--rg-text-muted)]">
                        / {dash.kpis.inventory_total_units}
                      </span>
                    </div>
                  </div>
                  <div className="h-7 w-px bg-[var(--rg-border-default)]" />
                  <div>
                    <div className="text-[10px] uppercase text-[var(--rg-text-muted)]">Active Missions</div>
                    <div className="text-base font-semibold">
                      {dash.kpis.active_missions}{" "}
                      <span className="text-xs font-normal text-[var(--rg-text-secondary)]">
                        ({dash.kpis.vehicles_available}/{dash.kpis.vehicles_total} free)
                      </span>
                    </div>
                  </div>
                  <div className="h-7 w-px bg-[var(--rg-border-default)]" />
                  <div>
                    <div className="text-[10px] uppercase text-[var(--rg-text-muted)]">Plan / Closures</div>
                    <div className="text-base font-semibold">
                      v{dash.kpis.latest_plan_version}{" "}
                      <span className="text-xs font-normal text-[var(--rg-status-critical)]">
                        ({dash.kpis.closed_road_segments} closed)
                      </span>
                    </div>
                  </div>
                </div>
              </div>

              {(dash.kpis.unmet_units > 0 || dash.kpis.closed_road_segments > 0 || dash.kpis.vehicles_fault > 0) && (
                <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-[var(--rg-radius-md)] bg-[var(--rg-status-warn-bg)] border border-[#EADBC4] px-3 py-1.5 text-xs text-[var(--rg-status-warn)]">
                  <div className="flex items-center gap-2 font-medium">
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                    <span>
                      Operational exceptions: {dash.kpis.unmet_units} unmet unit(s) · {dash.kpis.closed_road_segments} closed road(s) · {dash.kpis.vehicles_fault} faulted vehicle(s)
                    </span>
                  </div>
                  <Link to="/simulation" className="font-semibold underline">
                    Inspect in Disruption Lab →
                  </Link>
                </div>
              )}
            </Card>

            {/* Flagship Workspace: Central Geospatial Map + Right Priority Queue */}
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
              <Card className="lg:col-span-7 p-3">
                <CardHeader
                  title="Geospatial Common Operational Picture"
                  subtitle="Mineral-slate active corridors · amber caution/unverified · terracotta confirmed closures"
                  action={
                    <Link to="/map" className="text-xs font-medium text-[var(--rg-accent-primary)] hover:underline">
                      Full Map & Route Tool →
                    </Link>
                  }
                />
                <OperationsMapCanvas
                  edges={networkQuery.data?.edges ?? []}
                  centres={centresQuery.data ?? []}
                  suppliers={suppliersQuery.data ?? []}
                  missions={missionsQuery.data ?? []}
                  vehicles={vehiclesQuery.data ?? []}
                  heightClass="h-[390px]"
                />
              </Card>

              <Card className="lg:col-span-5 flex flex-col">
                <CardHeader
                  title="Priority Relief Queue"
                  subtitle="Equity-bounded urgency ranking"
                  action={
                    <Link to="/incidents" className="text-xs font-medium text-[var(--rg-accent-primary)] hover:underline">
                      All needs →
                    </Link>
                  }
                />
                <div tabIndex={0} role="region" aria-label="Priority relief queue table" className="flex-1 overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]">
                  <table className="w-full text-left text-xs">
                    <caption className="sr-only">Critical relief priorities and allocations</caption>
                    <thead className="border-b border-[var(--rg-border-default)] text-[var(--rg-text-muted)]">
                      <tr>
                        <th scope="col" className="py-1.5 pr-2">Centre</th>
                        <th scope="col" className="py-1.5 pr-2">Item</th>
                        <th scope="col" className="py-1.5 pr-2">Score</th>
                        <th scope="col" className="py-1.5 pr-2">Req/Alloc/Deliv</th>
                        <th scope="col" className="py-1.5">State</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--rg-border-default)]">
                      {(activeIncident?.requirements ?? []).slice(0, 8).map((r) => (
                        <tr key={r.id}>
                          <td className="py-2 pr-2 font-medium">{r.relief_centre_code}</td>
                          <td className="py-2 pr-2 truncate max-w-[140px]" title={r.item_name}>
                            {r.item_name}
                          </td>
                          <td className="py-2 pr-2 font-mono font-semibold">{r.priority_score.toFixed(1)}</td>
                          <td className="py-2 pr-2 font-mono tabular-nums">
                            {r.required_quantity}/{r.allocated_quantity}/{r.delivered_quantity}
                          </td>
                          <td className="py-2">
                            <StatusBadge status={r.status} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Card>
            </div>

            {/* Bottom Row: Activity Timeline & Recent Agent Executions */}
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <Card>
                <CardHeader
                  title="Operational Event Timeline"
                  subtitle="Persisted coordination & disruption event stream"
                  action={
                    <Link to="/agents" className="text-xs font-medium text-[var(--rg-accent-primary)] hover:underline">
                      Event & Audit Logs →
                    </Link>
                  }
                />
                <div className="space-y-2">
                  {dash.recent_events.slice(0, 5).map((ev) => (
                    <div
                      key={ev.id}
                      className="flex items-start justify-between gap-2 rounded-[var(--rg-radius-md)] border border-[var(--rg-border-default)] bg-[var(--rg-bg-pure)] px-3 py-2 text-xs"
                    >
                      <div>
                        <div className="font-medium text-[var(--rg-text-primary)]">
                          {ev.event_type.replace(/_/g, " ")}
                        </div>
                        <div className="font-mono text-[11px] text-[var(--rg-text-muted)]">
                          {ev.source} · {new Date(ev.created_at).toLocaleTimeString()}
                        </div>
                      </div>
                      <StatusBadge status={ev.processing_status} />
                    </div>
                  ))}
                </div>
              </Card>

              <Card>
                <CardHeader
                  title="Specialist & Coordinator Activity"
                  subtitle="Traceable database-backed agent executions"
                  action={
                    <Link to="/agents" className="text-xs font-medium text-[var(--rg-accent-primary)] hover:underline">
                      Inspect Traces →
                    </Link>
                  }
                />
                <div className="space-y-2">
                  {dash.recent_executions.slice(0, 5).map((ex) => (
                    <div
                      key={ex.id}
                      className="rounded-[var(--rg-radius-md)] border border-[var(--rg-border-default)] bg-[var(--rg-bg-pure)] px-3 py-2 text-xs"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold">{ex.agent_name}</span>
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono text-[10px] text-[var(--rg-text-muted)]">{ex.duration_ms}ms</span>
                          <StatusBadge status={ex.final_status} />
                        </div>
                      </div>
                      <p className="mt-1 text-[var(--rg-text-secondary)] line-clamp-2">{ex.decision_summary}</p>
                    </div>
                  ))}
                </div>
              </Card>
            </div>
          </>
        )}
      </StatePanel>
    </div>
  );
};
