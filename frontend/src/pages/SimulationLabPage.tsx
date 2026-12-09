import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  apiFetch,
  ReliefCentreRecord,
  RoadNetworkData,
  SupplierRecord,
  SupplyItemRecord,
  VehicleRecord,
} from "@/api/client";
import { Button, Card, CardHeader, ProvenanceTag, StatusBadge } from "@/components/ui/primitives";
import { useOperationalContext } from "@/context/OperationalContext";

interface DisruptionResult {
  duplicate_ignored?: boolean;
  message?: string;
  plan_version?: number;
  affected_missions?: string[];
  notes?: string[];
  inventory_discrepancy?: {
    supplier_code: string;
    item_code: string;
    reported_physical_stock: number;
    protected_in_transit_reserved: number;
    shortfall_gap: number;
    message: string;
  } | null;
  replan_explanation?: string;
  explanation_fallback_used?: boolean;
  comparison?: {
    has_comparison: boolean;
    old_version?: number;
    new_version?: number;
    old_summary?: string;
    new_summary?: string;
    modified_missions?: Array<{
      mission_code: string;
      centre_code: string;
      old_status: string;
      new_status: string;
      old_distance_km: number;
      new_distance_km: number;
      old_eta_min: number;
      new_eta_min: number;
      old_vehicle: string | null;
      new_vehicle: string | null;
      reason: string;
    }>;
    preserved_missions?: Array<{ mission_code: string }>;
    lifecycle_transitions?: Array<{ mission_code: string; from_status: string; to_status: string }>;
  };
}

export const SimulationLabPage: React.FC = () => {
  const queryClient = useQueryClient();
  const { activeIncidentId } = useOperationalContext();

  const [selectedEdge, setSelectedEdge] = useState("EDG-KALI-BRIDGE");
  const [selectedVehicle, setSelectedVehicle] = useState("VEH-101");
  const [selectedCentre, setSelectedCentre] = useState("RC-MAJ");
  const [selectedItem, setSelectedItem] = useState("ITEM-WAT");
  const [addDemandQty, setAddDemandQty] = useState(25);
  const [stockSupplier, setStockSupplier] = useState("SUP-GUW");
  const [stockItem, setStockItem] = useState("ITEM-WAT");
  const [newStockVal, setNewStockVal] = useState(10);
  const [hazardEdge, setHazardEdge] = useState("EDG-SUBA-MAJ");
  const [hazardLevel, setHazardLevel] = useState("high");
  const [hazardType, setHazardType] = useState("flash_floodwater_encroachment");
  const [hazardFactor, setHazardFactor] = useState(1.6);
  const [lastResult, setLastResult] = useState<DisruptionResult | null>(null);

  const networkQuery = useQuery({ queryKey: ["network"], queryFn: () => apiFetch<RoadNetworkData>("/api/network") });
  const vehiclesQuery = useQuery({ queryKey: ["vehicles"], queryFn: () => apiFetch<VehicleRecord[]>("/api/vehicles") });
  const suppliersQuery = useQuery({ queryKey: ["suppliers"], queryFn: () => apiFetch<SupplierRecord[]>("/api/suppliers") });
  const centresQuery = useQuery({ queryKey: ["relief-centres"], queryFn: () => apiFetch<ReliefCentreRecord[]>("/api/relief-centres") });
  const itemsQuery = useQuery({ queryKey: ["items"], queryFn: () => apiFetch<SupplyItemRecord[]>("/api/items") });

  const runAction = useMutation({
    mutationFn: ({ url, body }: { url: string; body?: unknown }) =>
      apiFetch<DisruptionResult>(url, {
        method: "POST",
        body: body ? JSON.stringify(body) : undefined,
      }),
    onSuccess: (res) => {
      setLastResult(res);
      queryClient.invalidateQueries();
    },
  });

  const centres = centresQuery.data ?? [];
  const items = itemsQuery.data ?? [];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Simulation & Disruption Lab</h1>
          <p className="text-xs text-[var(--rg-text-secondary)]">
            Inject real disruption events into active operations and inspect before-and-after route, vehicle, and inventory replanning.
          </p>
        </div>
        <ProvenanceTag source="simulated_event" verification="explicit demo sandbox" />
      </div>

      {/* Guided Demo Sequence */}
      <Card className="bg-[var(--rg-bg-subtle)]">
        <CardHeader
          title="Flood Demo Sequence Controls"
          subtitle="Operate the end-to-end coordination workflow step-by-step or test individual disruptions"
        />
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="secondary"
            disabled={runAction.isPending}
            onClick={() => runAction.mutate({ url: "/api/demo/reset?auto_coordinate=true" })}
          >
            1. Reset & Load Flood Scenario
          </Button>
          <Button
            size="sm"
            disabled={!activeIncidentId || runAction.isPending}
            onClick={() => runAction.mutate({ url: `/api/incidents/${activeIncidentId}/coordinate`, body: {} })}
          >
            2. Run Coordination Cycle
          </Button>
          <Button
            size="sm"
            variant="secondary"
            disabled={!activeIncidentId || runAction.isPending}
            onClick={() => runAction.mutate({ url: `/api/missions/dispatch-all?incident_id=${activeIncidentId}` })}
          >
            3. Dispatch Missions (Sim)
          </Button>
          <Button
            size="sm"
            variant="secondary"
            disabled={!activeIncidentId || runAction.isPending}
            onClick={() =>
              runAction.mutate({
                url: `/api/simulation/advance?incident_id=${activeIncidentId}`,
                body: { progress_increment_pct: 40 },
              })
            }
          >
            4. Advance Transit (+40%)
          </Button>
        </div>
      </Card>

      {runAction.error && (
        <div
          role="alert"
          className="rounded border border-[var(--rg-status-critical)] bg-[var(--rg-status-critical-bg)] p-3 text-xs text-[var(--rg-status-critical)]"
        >
          {runAction.error.message}
        </div>
      )}

      {/* Prominent Before/After Outcome Panel */}
      {lastResult && (
        <Card className="border-[var(--rg-accent-primary)]">
          <CardHeader
            title="Disruption & Surgical Replan Diff"
            action={
              lastResult.plan_version ? <StatusBadge status={`Plan v${lastResult.plan_version}`} tone="info" /> : null
            }
          />
          <div className="space-y-2.5 text-xs">
            {lastResult.replan_explanation && <p className="font-medium">{lastResult.replan_explanation}</p>}
            {lastResult.inventory_discrepancy && (
              <div className="rounded border border-[var(--rg-status-critical)] bg-[var(--rg-status-critical-bg)] p-2.5 text-[var(--rg-status-critical)]">
                <div className="font-semibold">Protected In-Transit Discrepancy Flagged</div>
                <div>{lastResult.inventory_discrepancy.message}</div>
              </div>
            )}
            {lastResult.notes?.length ? (
              <ul className="list-disc pl-4 text-[var(--rg-text-secondary)]">
                {lastResult.notes.map((n, i) => (
                  <li key={i}>{n}</li>
                ))}
              </ul>
            ) : null}
            {lastResult.comparison?.has_comparison && (
              <div className="rounded bg-[var(--rg-bg-subtle)] p-3 space-y-1.5">
                <div className="font-semibold">
                  Before vs After Plan Comparison: v{lastResult.comparison.old_version} → v
                  {lastResult.comparison.new_version}
                </div>
                <div className="flex flex-wrap gap-4 text-[var(--rg-text-secondary)]">
                  <span>Preserved: {lastResult.comparison.preserved_missions?.length ?? 0}</span>
                  <span>Disruption-modified: {lastResult.comparison.modified_missions?.length ?? 0}</span>
                  <span>
                    Pre-disruption lifecycle transitions: {lastResult.comparison.lifecycle_transitions?.length ?? 0}
                  </span>
                </div>
                {(lastResult.comparison.modified_missions ?? []).map((m) => (
                  <div
                    key={m.mission_code}
                    className="rounded border border-[var(--rg-border-default)] bg-[var(--rg-bg-pure)] p-2 font-mono text-[11px]"
                  >
                    {m.mission_code} ({m.centre_code}): {m.old_status}→{m.new_status} · Route {m.old_distance_km}km→
                    {m.new_distance_km}km · ETA {m.old_eta_min}m→{m.new_eta_min}m · Vehicle {m.old_vehicle ?? "none"}→
                    {m.new_vehicle ?? "none"} · {m.reason}
                  </div>
                ))}
              </div>
            )}
          </div>
        </Card>
      )}

      {/* Disruption Injectors */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <Card>
          <CardHeader title="Inject Bridge / Road Closure" subtitle="Excludes closed corridor & reroutes affected missions" />
          <div className="space-y-2.5 text-xs">
            <select
              aria-label="Road edge to close"
              className="w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
              value={selectedEdge}
              onChange={(e) => setSelectedEdge(e.target.value)}
            >
              {(networkQuery.data?.edges ?? []).map((e) => (
                <option key={e.id} value={e.code}>
                  {e.code} — {e.name} {e.is_closed ? "(CLOSED)" : ""}
                </option>
              ))}
            </select>
            <Button
              variant="danger"
              size="sm"
              disabled={!activeIncidentId || runAction.isPending}
              onClick={() =>
                runAction.mutate({
                  url: `/api/disruptions/bridge-closure?incident_id=${activeIncidentId}`,
                  body: {
                    edge_code: selectedEdge,
                    reason: `Simulated bridge/corridor failure on ${selectedEdge}`,
                    auto_replan: true,
                  },
                })
              }
            >
              Inject Closure & Replan
            </Button>
          </div>
        </Card>

        <Card>
          <CardHeader title="Inject Vehicle Failure" subtitle="Marks vehicle FAULT & reassigns or splits affected cargo" />
          <div className="space-y-2.5 text-xs">
            <select
              aria-label="Vehicle to mark fault"
              className="w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
              value={selectedVehicle}
              onChange={(e) => setSelectedVehicle(e.target.value)}
            >
              {(vehiclesQuery.data ?? []).map((v) => (
                <option key={v.id} value={v.registration_code}>
                  {v.registration_code} — {v.name} ({v.status})
                </option>
              ))}
            </select>
            <Button
              variant="danger"
              size="sm"
              disabled={!activeIncidentId || runAction.isPending}
              onClick={() =>
                runAction.mutate({
                  url: `/api/disruptions/vehicle-failure?incident_id=${activeIncidentId}`,
                  body: {
                    registration_code: selectedVehicle,
                    reason: `Simulated mechanical breakdown of ${selectedVehicle}`,
                    auto_replan: true,
                  },
                })
              }
            >
              Inject Vehicle Breakdown & Replan
            </Button>
          </div>
        </Card>

        <Card>
          <CardHeader title="Inject Demand Surge" subtitle="Increases relief centre demand & runs incremental allocation" />
          <div className="space-y-2.5 text-xs">
            <div className="grid grid-cols-3 gap-2">
              <select
                aria-label="Relief centre code"
                className="rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                value={selectedCentre}
                onChange={(e) => setSelectedCentre(e.target.value)}
              >
                {centres.map((c) => (
                  <option key={c.id} value={c.code}>
                    {c.code}
                  </option>
                ))}
              </select>
              <select
                aria-label="Commodity code"
                className="rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                value={selectedItem}
                onChange={(e) => setSelectedItem(e.target.value)}
              >
                {items.map((it) => (
                  <option key={it.id} value={it.code}>
                    {it.code}
                  </option>
                ))}
              </select>
              <input
                type="number"
                aria-label="Additional demand quantity"
                min={1}
                max={1000}
                className="rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                value={addDemandQty}
                onChange={(e) => setAddDemandQty(Number(e.target.value))}
              />
            </div>
            <Button
              size="sm"
              disabled={!activeIncidentId || runAction.isPending}
              onClick={() =>
                runAction.mutate({
                  url: `/api/disruptions/demand-increase?incident_id=${activeIncidentId}`,
                  body: {
                    relief_centre_code: selectedCentre,
                    item_code: selectedItem,
                    additional_quantity: addDemandQty,
                    reason: `New displaced arrivals at ${selectedCentre}`,
                    auto_replan: true,
                  },
                })
              }
            >
              Inject Demand Surge & Replan
            </Button>
          </div>
        </Card>

        <Card>
          <CardHeader
            title="Inject Supplier Stock Reduction"
            subtitle="Commodity-specific trim preserving unrelated items & flagging transit discrepancies"
          />
          <div className="space-y-2.5 text-xs">
            <div className="grid grid-cols-3 gap-2">
              <select
                aria-label="Supplier code"
                className="rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                value={stockSupplier}
                onChange={(e) => setStockSupplier(e.target.value)}
              >
                {(suppliersQuery.data ?? []).map((s) => (
                  <option key={s.id} value={s.code}>
                    {s.code}
                  </option>
                ))}
              </select>
              <select
                aria-label="Item code"
                className="rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                value={stockItem}
                onChange={(e) => setStockItem(e.target.value)}
              >
                {items.map((it) => (
                  <option key={it.id} value={it.code}>
                    {it.code}
                  </option>
                ))}
              </select>
              <input
                type="number"
                aria-label="New total stock"
                min={0}
                className="rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                value={newStockVal}
                onChange={(e) => setNewStockVal(Number(e.target.value))}
              />
            </div>
            <Button
              size="sm"
              disabled={!activeIncidentId || runAction.isPending}
              onClick={() =>
                runAction.mutate({
                  url: `/api/disruptions/stock-reduction?incident_id=${activeIncidentId}`,
                  body: {
                    supplier_code: stockSupplier,
                    item_code: stockItem,
                    new_total_stock: newStockVal,
                    reason: `Simulated warehouse stock loss at ${stockSupplier}`,
                    auto_replan: true,
                  },
                })
              }
            >
              Reduce Stock & Replan
            </Button>
          </div>
        </Card>

        <Card className="md:col-span-2">
          <CardHeader
            title="Inject Corridor Hazard Escalation"
            subtitle="Updates road hazard level and weather caution factor (simulated_event) and re-evaluates affected routes"
          />
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-5 text-xs items-end">
            <label className="sm:col-span-2 block">
              <span className="font-medium">Road Segment</span>
              <select
                className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                value={hazardEdge}
                onChange={(e) => setHazardEdge(e.target.value)}
              >
                {(networkQuery.data?.edges ?? []).map((e) => (
                  <option key={e.id} value={e.code}>
                    {e.code} — {e.name} ({e.hazard_level})
                  </option>
                ))}
              </select>
            </label>
            <label className="block">
              <span className="font-medium">Hazard Level</span>
              <select
                className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                value={hazardLevel}
                onChange={(e) => setHazardLevel(e.target.value)}
              >
                <option value="low">low</option>
                <option value="moderate">moderate</option>
                <option value="high">high</option>
                <option value="critical">critical</option>
              </select>
            </label>
            <label className="block">
              <span className="font-medium">Caution Factor</span>
              <input
                type="number"
                step="0.1"
                min={1.0}
                max={5.0}
                className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                value={hazardFactor}
                onChange={(e) => setHazardFactor(Number(e.target.value))}
              />
            </label>
            <Button
              size="sm"
              disabled={!activeIncidentId || runAction.isPending}
              onClick={() =>
                runAction.mutate({
                  url: `/api/disruptions/hazard-change?incident_id=${activeIncidentId}`,
                  body: {
                    edge_code: hazardEdge,
                    hazard_level: hazardLevel,
                    hazard_type: hazardType,
                    weather_caution_factor: hazardFactor,
                    is_closed: false,
                    auto_replan: true,
                  },
                })
              }
            >
              Inject Hazard & Replan
            </Button>
          </div>
          <label className="mt-2 block text-xs">
            <span className="font-medium">Hazard Description</span>
            <input
              type="text"
              className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
              value={hazardType}
              onChange={(e) => setHazardType(e.target.value)}
            />
          </label>
        </Card>
      </div>
    </div>
  );
};
