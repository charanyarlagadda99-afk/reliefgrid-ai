import React, { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  apiFetch,
  DeliveryMissionRecord,
  ReliefCentreRecord,
  RoadNetworkData,
  SupplierRecord,
  VehicleRecord,
} from "@/api/client";
import { MapLayerVisibility, OperationsMapCanvas, SelectedMapEntity } from "@/components/OperationsMapCanvas";
import { Button, Card, CardHeader, ProvenanceTag, StatePanel, StatusBadge } from "@/components/ui/primitives";
import { useOperationalContext } from "@/context/OperationalContext";

export const LiveMapPage: React.FC = () => {
  const { activeIncidentId } = useOperationalContext();
  const [originNodeId, setOriginNodeId] = useState<string>("");
  const [destNodeId, setDestNodeId] = useState<string>("");
  const [mode, setMode] = useState<"road" | "waterway">("road");
  const [layers, setLayers] = useState<MapLayerVisibility>({
    roads: true,
    routes: true,
    suppliers: true,
    centres: true,
    vehicles: true,
  });
  const [selectedEntity, setSelectedEntity] = useState<SelectedMapEntity | null>(null);

  const networkQuery = useQuery({ queryKey: ["network"], queryFn: () => apiFetch<RoadNetworkData>("/api/network") });
  const centresQuery = useQuery({ queryKey: ["relief-centres"], queryFn: () => apiFetch<ReliefCentreRecord[]>("/api/relief-centres") });
  const suppliersQuery = useQuery({ queryKey: ["suppliers"], queryFn: () => apiFetch<SupplierRecord[]>("/api/suppliers") });
  const vehiclesQuery = useQuery({ queryKey: ["vehicles"], queryFn: () => apiFetch<VehicleRecord[]>("/api/vehicles") });
  const missionsQuery = useQuery({
    queryKey: ["missions", activeIncidentId],
    enabled: activeIncidentId !== null,
    queryFn: () => apiFetch<DeliveryMissionRecord[]>(`/api/missions?incident_id=${activeIncidentId}`),
  });

  const routeQueryMutation = useMutation({
    mutationFn: () =>
      apiFetch<{
        reachable: boolean;
        routes: Array<{
          edge_codes: string[];
          coordinates: [number, number][];
          distance_km: number;
          estimated_travel_time_min: number;
          risk_score: number;
          risk_summary: string;
          selection_reason: string;
        }>;
      }>("/api/network/routes", {
        method: "POST",
        body: JSON.stringify({
          origin_node_id: Number(originNodeId),
          destination_node_id: Number(destNodeId),
          mode,
          max_alternatives: 3,
        }),
      }),
  });

  const loading = networkQuery.isLoading || centresQuery.isLoading || suppliersQuery.isLoading;
  const error = networkQuery.error || centresQuery.error || suppliersQuery.error;
  const nodes = networkQuery.data?.nodes ?? [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Live Operations Map</h1>
          <p className="text-xs text-[var(--rg-text-secondary)]">
            Geospatial network showing suppliers, relief centres, road hazard status, closures, active routes, and simulated vehicles.
          </p>
        </div>
        <ProvenanceTag source="seeded_demo + simulated_event" verification="OSM tiles" />
      </div>

      <StatePanel loading={loading} error={error}>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          <Card className="lg:col-span-2 p-2">
            <OperationsMapCanvas
              edges={networkQuery.data?.edges ?? []}
              centres={centresQuery.data ?? []}
              suppliers={suppliersQuery.data ?? []}
              missions={missionsQuery.data ?? []}
              vehicles={vehiclesQuery.data ?? []}
              previewCoords={routeQueryMutation.data?.routes?.[0]?.coordinates}
              layers={layers}
              onSelectEntity={setSelectedEntity}
              heightClass="h-[540px]"
            />
          </Card>

          <div className="space-y-4">
            <Card>
              <CardHeader title="Geospatial Layers & Legend" subtitle="Toggle visibility or click map features to inspect" />
              <div className="space-y-1.5 text-xs">
                <label htmlFor="layer-suppliers" className="flex min-h-[28px] items-center justify-between gap-2 cursor-pointer">
                  <span className="flex items-center"><span className="inline-block h-2.5 w-2.5 rounded-full bg-[#527B94] mr-2" />Suppliers / Warehouses</span>
                  <input id="layer-suppliers" type="checkbox" className="h-6 w-6 shrink-0 accent-[var(--rg-accent-primary)]" checked={layers.suppliers} onChange={(e) => setLayers((l) => ({ ...l, suppliers: e.target.checked }))} />
                </label>
                <label htmlFor="layer-centres" className="flex min-h-[28px] items-center justify-between gap-2 cursor-pointer">
                  <span className="flex items-center"><span className="inline-block h-2.5 w-2.5 rounded-full bg-[#B75449] mr-2" />Relief Centres</span>
                  <input id="layer-centres" type="checkbox" className="h-6 w-6 shrink-0 accent-[var(--rg-accent-primary)]" checked={layers.centres} onChange={(e) => setLayers((l) => ({ ...l, centres: e.target.checked }))} />
                </label>
                <label htmlFor="layer-vehicles" className="flex min-h-[28px] items-center justify-between gap-2 cursor-pointer">
                  <span className="flex items-center"><span className="inline-block h-2.5 w-2.5 rounded-full bg-[#4D766B] mr-2" />Simulated Vehicles</span>
                  <input id="layer-vehicles" type="checkbox" className="h-6 w-6 shrink-0 accent-[var(--rg-accent-primary)]" checked={layers.vehicles} onChange={(e) => setLayers((l) => ({ ...l, vehicles: e.target.checked }))} />
                </label>
                <label htmlFor="layer-routes" className="flex min-h-[28px] items-center justify-between gap-2 cursor-pointer">
                  <span className="flex items-center"><span className="inline-block h-0.5 w-4 bg-[#344F5B] mr-2 align-middle" />Active Mission Routes</span>
                  <input id="layer-routes" type="checkbox" className="h-6 w-6 shrink-0 accent-[var(--rg-accent-primary)]" checked={layers.routes} onChange={(e) => setLayers((l) => ({ ...l, routes: e.target.checked }))} />
                </label>
                <label htmlFor="layer-roads" className="flex min-h-[28px] items-center justify-between gap-2 cursor-pointer">
                  <span className="flex items-center"><span className="inline-block h-0.5 w-4 bg-[#B9864D] mr-2 align-middle" />Road Network & Hazards</span>
                  <input id="layer-roads" type="checkbox" className="h-6 w-6 shrink-0 accent-[var(--rg-accent-primary)]" checked={layers.roads} onChange={(e) => setLayers((l) => ({ ...l, roads: e.target.checked }))} />
                </label>
                <div className="pt-1 text-[11px] text-[var(--rg-text-muted)]">
                  <span className="inline-block h-0.5 w-4 bg-[#B75449] mr-2 align-middle" />Confirmed Road Closures render dashed terracotta
                </div>
              </div>
            </Card>

            {selectedEntity && (
              <Card className="border-[var(--rg-accent-primary)]">
                <CardHeader
                  title={selectedEntity.title}
                  subtitle={`${selectedEntity.kind} · ${selectedEntity.subtitle}`}
                  action={
                    <Button size="sm" variant="ghost" onClick={() => setSelectedEntity(null)}>
                      Close
                    </Button>
                  }
                />
                <div className="space-y-1 text-xs">
                  {Object.entries(selectedEntity.details).map(([k, v]) => (
                    <div key={k} className="flex justify-between gap-2">
                      <span className="text-[var(--rg-text-muted)]">{k}</span>
                      <span className="font-mono font-medium text-right">{String(v)}</span>
                    </div>
                  ))}
                </div>
              </Card>
            )}

            <Card>
              <CardHeader title="Route & Alternative Explorer" subtitle="Evaluates live closures & hazards" />
              <div className="space-y-2.5 text-xs">
                <div>
                  <label htmlFor="route-origin-node" className="block font-medium">
                    Origin Node
                  </label>
                  <select
                    id="route-origin-node"
                    className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                    value={originNodeId}
                    onChange={(e) => setOriginNodeId(e.target.value)}
                  >
                    <option value="">Select origin…</option>
                    {nodes.map((n) => (
                      <option key={n.id} value={n.id}>
                        {n.code} — {n.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label htmlFor="route-dest-node" className="block font-medium">
                    Destination Node
                  </label>
                  <select
                    id="route-dest-node"
                    className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                    value={destNodeId}
                    onChange={(e) => setDestNodeId(e.target.value)}
                  >
                    <option value="">Select destination…</option>
                    {nodes.map((n) => (
                      <option key={n.id} value={n.id}>
                        {n.code} — {n.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label htmlFor="route-mode-select" className="block font-medium">
                    Mode
                  </label>
                  <select
                    id="route-mode-select"
                    className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                    value={mode}
                    onChange={(e) => setMode(e.target.value as "road" | "waterway")}
                  >
                    <option value="road">Wheeled Road Fleet</option>
                    <option value="waterway">Waterway Rescue Boat</option>
                  </select>
                </div>
                <Button
                  size="sm"
                  className="w-full"
                  disabled={!originNodeId || !destNodeId || routeQueryMutation.isPending}
                  onClick={() => routeQueryMutation.mutate()}
                >
                  Calculate Feasible Routes
                </Button>

                {routeQueryMutation.data && (
                  <div className="mt-2 space-y-2 border-t border-[var(--rg-border-default)] pt-2">
                    {!routeQueryMutation.data.reachable ? (
                      <StatusBadge status="Destination unreachable under current closures" tone="critical" />
                    ) : (
                      routeQueryMutation.data.routes.map((r, i) => (
                        <div key={i} className="rounded border border-[var(--rg-border-default)] bg-[var(--rg-bg-pure)] p-2">
                          <div className="font-semibold">
                            {i === 0 ? "Primary Selected Path" : `Alternative #${i}`} ({r.distance_km} km · {r.estimated_travel_time_min} min)
                          </div>
                          <div className="font-mono text-[11px] text-[var(--rg-text-muted)]">{r.edge_codes.join(" → ")}</div>
                          <div className="mt-1 text-[var(--rg-text-secondary)]">{r.risk_summary}</div>
                        </div>
                      ))
                    )}
                  </div>
                )}
              </div>
            </Card>
          </div>
        </div>
      </StatePanel>
    </div>
  );
};
