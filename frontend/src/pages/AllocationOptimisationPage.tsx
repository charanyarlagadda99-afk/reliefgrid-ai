import React, { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AllocationsResponse, apiFetch } from "@/api/client";
import { Card, CardHeader, StatePanel, StatusBadge } from "@/components/ui/primitives";
import { useOperationalContext } from "@/context/OperationalContext";

interface PlanComparisonApi {
  available_versions: Array<{
    plan_version: number;
    summary: string;
    total_required: number;
    total_allocated: number;
    total_unmet: number;
    active_mission_count: number;
    created_at: string;
  }>;
  comparison: {
    has_comparison: boolean;
    old_version?: number;
    new_version?: number;
    old_summary?: string;
    new_summary?: string;
    metrics_delta?: Record<string, number>;
    preserved_missions?: Array<{ mission_code: string; centre_code: string; status: string }>;
    modified_missions?: Array<{
      mission_code: string;
      centre_code: string;
      old_status: string;
      new_status: string;
      old_vehicle: string | null;
      new_vehicle: string | null;
      old_distance_km: number;
      new_distance_km: number;
      old_eta_min: number;
      new_eta_min: number;
      reason: string;
    }>;
    lifecycle_transitions?: Array<{ mission_code: string; from_status: string; to_status: string }>;
    cancelled_or_failed_missions?: Array<{ mission_code: string }>;
    newly_created_missions?: Array<{ mission_code: string; centre_code: string; supplier_code: string }>;
  };
}

export const AllocationOptimisationPage: React.FC = () => {
  const { activeIncidentId } = useOperationalContext();
  const [oldVer, setOldVer] = useState<string>("");
  const [newVer, setNewVer] = useState<string>("");

  const allocQuery = useQuery({
    queryKey: ["allocations", activeIncidentId],
    enabled: activeIncidentId !== null,
    queryFn: () => apiFetch<AllocationsResponse>(`/api/allocations?incident_id=${activeIncidentId}`),
  });

  const planQuery = useQuery({
    queryKey: ["plan-comparison", activeIncidentId, oldVer, newVer],
    enabled: activeIncidentId !== null,
    queryFn: () => {
      const params = new URLSearchParams();
      if (oldVer) params.set("old_version", oldVer);
      if (newVer) params.set("new_version", newVer);
      const q = params.toString();
      return apiFetch<PlanComparisonApi>(`/api/incidents/${activeIncidentId}/plan-comparison${q ? `?${q}` : ""}`);
    },
  });

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Resource Allocation & Equity Optimisation</h1>
        <p className="text-xs text-[var(--rg-text-secondary)]">
          Priority-aware min-cost max-flow allocations with two-tier equity protection, unmet-demand diagnostics, and plan snapshot comparisons.
        </p>
      </div>

      <StatePanel loading={allocQuery.isLoading} error={allocQuery.error} empty={!activeIncidentId}>
        {allocQuery.data && (
          <>
            {allocQuery.data.unmet_requirements.length > 0 && (
              <Card className="border-[var(--rg-status-warn)]">
                <CardHeader
                  title="Unmet Demand & Shortages"
                  subtitle="Explicitly separates inventory exhaustion from closed-corridor unreachability"
                />
                <div tabIndex={0} role="region" aria-label="Unmet demand table" className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]">
                  <table className="w-full min-w-[680px] text-left text-xs">
                    <caption className="sr-only">Unmet humanitarian supply demand</caption>
                    <thead className="border-b border-[var(--rg-border-default)] text-[var(--rg-text-muted)]">
                      <tr>
                        <th scope="col" className="py-2 pr-2">Centre</th>
                        <th scope="col" className="py-2 pr-2">Item</th>
                        <th scope="col" className="py-2 pr-2">Priority</th>
                        <th scope="col" className="py-2 pr-2">Req</th>
                        <th scope="col" className="py-2 pr-2">Alloc</th>
                        <th scope="col" className="py-2 pr-2">Deliv</th>
                        <th scope="col" className="py-2 pr-2">Unmet Deficit</th>
                        <th scope="col" className="py-2">Status</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--rg-border-default)]">
                      {allocQuery.data.unmet_requirements.map((u) => (
                        <tr key={u.requirement_id}>
                          <td className="py-2 pr-2 font-medium">{u.relief_centre_name}</td>
                          <td className="py-2 pr-2">{u.item_name}</td>
                          <td className="py-2 pr-2 font-mono">{u.priority_score.toFixed(1)}</td>
                          <td className="py-2 pr-2 font-mono">{u.required_quantity}</td>
                          <td className="py-2 pr-2 font-mono">{u.allocated_quantity}</td>
                          <td className="py-2 pr-2 font-mono">{u.delivered_quantity}</td>
                          <td className="py-2 pr-2 font-mono font-bold text-[var(--rg-status-critical)]">
                            {u.unmet_quantity}
                          </td>
                          <td className="py-2">
                            <StatusBadge status={u.status} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Card>
            )}

            <Card>
              <CardHeader
                title="Reservation & Allocation Ledger"
                subtitle={`${allocQuery.data.allocations.length} allocation record(s) across multi-supplier sourcing`}
              />
              <div tabIndex={0} role="region" aria-label="Reservation and allocation ledger table" className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]">
                <table className="w-full min-w-[760px] text-left text-xs">
                  <caption className="sr-only">Reservation and allocation ledger</caption>
                  <thead className="border-b border-[var(--rg-border-default)] text-[var(--rg-text-muted)]">
                    <tr>
                      <th scope="col" className="py-2 pr-2">Code</th>
                      <th scope="col" className="py-2 pr-2">Plan</th>
                      <th scope="col" className="py-2 pr-2">Supplier</th>
                      <th scope="col" className="py-2 pr-2">Relief Centre</th>
                      <th scope="col" className="py-2 pr-2">Item</th>
                      <th scope="col" className="py-2 pr-2">Allocated</th>
                      <th scope="col" className="py-2 pr-2">Delivered</th>
                      <th scope="col" className="py-2 pr-2">Score</th>
                      <th scope="col" className="py-2">Reservation</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--rg-border-default)]">
                    {allocQuery.data.allocations.map((a) => (
                      <tr key={a.id}>
                        <td className="py-2 pr-2 font-mono">{a.allocation_code}</td>
                        <td className="py-2 pr-2 font-mono">v{a.plan_version}</td>
                        <td className="py-2 pr-2 font-medium">{a.supplier_code}</td>
                        <td className="py-2 pr-2 font-medium">{a.relief_centre_code}</td>
                        <td className="py-2 pr-2">{a.item_name}</td>
                        <td className="py-2 pr-2 font-mono">{a.allocated_quantity}</td>
                        <td className="py-2 pr-2 font-mono">{a.delivered_quantity}</td>
                        <td className="py-2 pr-2 font-mono">{a.allocation_score.toFixed(1)}</td>
                        <td className="py-2">
                          <StatusBadge status={a.reservation_status} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          </>
        )}
      </StatePanel>

      {planQuery.data && (
        <Card>
          <CardHeader
            title="Plan Snapshot Comparison (Previous vs Revised)"
            subtitle="Separates pre-disruption dispatch lifecycle changes from actual disruption modifications"
            action={
              <div className="flex gap-2 text-xs">
                <select
                  aria-label="Baseline plan version"
                  className="rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1"
                  value={oldVer}
                  onChange={(e) => setOldVer(e.target.value)}
                >
                  <option value="">Previous Version</option>
                  {planQuery.data.available_versions.map((v) => (
                    <option key={v.plan_version} value={v.plan_version}>
                      v{v.plan_version}
                    </option>
                  ))}
                </select>
                <select
                  aria-label="Target plan version"
                  className="rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1"
                  value={newVer}
                  onChange={(e) => setNewVer(e.target.value)}
                >
                  <option value="">Latest Version</option>
                  {planQuery.data.available_versions.map((v) => (
                    <option key={v.plan_version} value={v.plan_version}>
                      v{v.plan_version}
                    </option>
                  ))}
                </select>
              </div>
            }
          />
          {planQuery.data.comparison.has_comparison ? (
            <div className="space-y-3 text-xs">
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 rounded bg-[var(--rg-bg-subtle)] p-3">
                <div>
                  <span className="font-semibold">Baseline v{planQuery.data.comparison.old_version}:</span>{" "}
                  {planQuery.data.comparison.old_summary}
                </div>
                <div>
                  <span className="font-semibold">Revised v{planQuery.data.comparison.new_version}:</span>{" "}
                  {planQuery.data.comparison.new_summary}
                </div>
              </div>
              {(planQuery.data.comparison.modified_missions?.length ?? 0) > 0 && (
                <div>
                  <div className="font-semibold mb-1">Disruption-Modified / Rerouted Missions</div>
                  <div className="space-y-1.5">
                    {planQuery.data.comparison.modified_missions!.map((m) => (
                      <div key={m.mission_code} className="rounded border border-[var(--rg-border-default)] bg-[var(--rg-bg-pure)] p-2">
                        <span className="font-mono font-semibold">{m.mission_code}</span> ({m.centre_code}):{" "}
                        {m.old_status} → <span className="font-semibold">{m.new_status}</span> · Distance{" "}
                        {m.old_distance_km}km → {m.new_distance_km}km · Vehicle {m.old_vehicle ?? "none"} →{" "}
                        {m.new_vehicle ?? "none"} — {m.reason}
                      </div>
                    ))}
                  </div>
                </div>
              )}
              <div className="flex flex-wrap gap-4 text-[var(--rg-text-secondary)]">
                <span>Preserved missions: {planQuery.data.comparison.preserved_missions?.length ?? 0}</span>
                <span>Disruption-modified: {planQuery.data.comparison.modified_missions?.length ?? 0}</span>
                <span>Pre-disruption lifecycle transitions: {planQuery.data.comparison.lifecycle_transitions?.length ?? 0}</span>
                <span>Newly created: {planQuery.data.comparison.newly_created_missions?.length ?? 0}</span>
                <span>Cancelled/failed: {planQuery.data.comparison.cancelled_or_failed_missions?.length ?? 0}</span>
              </div>
            </div>
          ) : (
            <p className="text-xs text-[var(--rg-text-muted)]">No snapshots recorded yet.</p>
          )}
        </Card>
      )}
    </div>
  );
};
