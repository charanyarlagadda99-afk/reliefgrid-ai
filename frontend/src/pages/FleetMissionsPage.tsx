import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Play, Send } from "lucide-react";
import { apiFetch, DeliveryMissionRecord, VehicleRecord } from "@/api/client";
import { Button, Card, CardHeader, ProvenanceTag, StatePanel, StatusBadge } from "@/components/ui/primitives";
import { useOperationalContext } from "@/context/OperationalContext";

export const FleetMissionsPage: React.FC = () => {
  const queryClient = useQueryClient();
  const { activeIncidentId } = useOperationalContext();
  const [confirmingMission, setConfirmingMission] = useState<DeliveryMissionRecord | null>(null);
  const [lineQtys, setLineQtys] = useState<Record<number, number>>({});
  const [delivNotes, setDelivNotes] = useState("Confirmed by relief centre coordinator");

  const vehiclesQuery = useQuery({
    queryKey: ["vehicles"],
    queryFn: () => apiFetch<VehicleRecord[]>("/api/vehicles"),
  });
  const missionsQuery = useQuery({
    queryKey: ["missions", activeIncidentId],
    enabled: activeIncidentId !== null,
    queryFn: () => apiFetch<DeliveryMissionRecord[]>(`/api/missions?incident_id=${activeIncidentId}`),
  });

  const dispatchMutation = useMutation({
    mutationFn: (missionId: number) => apiFetch(`/api/missions/${missionId}/dispatch`, { method: "POST" }),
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
        body: JSON.stringify({ progress_increment_pct: 40 }),
      }),
    onSuccess: () => queryClient.invalidateQueries(),
  });

  const confirmMutation = useMutation({
    mutationFn: ({ missionId, delivered }: { missionId: number; delivered: Record<number, number> }) =>
      apiFetch(`/api/missions/${missionId}/confirm-delivery`, {
        method: "POST",
        body: JSON.stringify({ delivered_quantities: delivered, notes: delivNotes }),
      }),
    onSuccess: () => {
      setConfirmingMission(null);
      queryClient.invalidateQueries();
    },
  });

  const openConfirmModal = (mission: DeliveryMissionRecord) => {
    const defaults: Record<number, number> = {};
    for (const s of mission.allocated_supplies) {
      defaults[s.allocation_id] = s.quantity;
    }
    setLineQtys(defaults);
    setConfirmingMission(mission);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Fleet & Delivery Missions</h1>
          <p className="text-xs text-[var(--rg-text-secondary)]">
            Capacity-verified vehicle assignments, hazard-aware routes, simulated dispatch, and partial/full delivery reconciliation.
          </p>
        </div>
        <div className="flex gap-2">
          <Button
            size="sm"
            onClick={() => dispatchAllMutation.mutate()}
            disabled={!activeIncidentId || dispatchAllMutation.isPending}
          >
            <Send className="h-3.5 w-3.5" />
            Dispatch All Assigned (Sim)
          </Button>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => advanceMutation.mutate()}
            disabled={!activeIncidentId || advanceMutation.isPending}
          >
            <Play className="h-3.5 w-3.5" />
            Advance Transit (+40%)
          </Button>
        </div>
      </div>

      {(dispatchMutation.error || confirmMutation.error) && (
        <div
          role="alert"
          className="rounded border border-[var(--rg-status-critical)] bg-[var(--rg-status-critical-bg)] p-3 text-xs text-[var(--rg-status-critical)]"
        >
          {(dispatchMutation.error || confirmMutation.error)?.message}
        </div>
      )}

      {/* Partial / Full Delivery Confirmation Drawer */}
      {confirmingMission && (
        <div role="region" aria-label="Delivery confirmation">
          <Card className="border-[var(--rg-accent-primary)]">
          <CardHeader
            title={`Confirm Delivery & Reconcile — ${confirmingMission.mission_code}`}
            subtitle="Enter actual received quantities per line item; short-delivered quantities automatically release back to supplier stock"
            action={
              <Button size="sm" variant="ghost" onClick={() => setConfirmingMission(null)}>
                Cancel
              </Button>
            }
          />
          <div className="space-y-3 text-xs">
            <div tabIndex={0} role="region" aria-label="Mission delivery confirmation table" className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]">
              <table className="w-full text-left">
                <caption className="sr-only">Mission delivery confirmation quantities</caption>
                <thead className="border-b border-[var(--rg-border-default)] text-[var(--rg-text-muted)]">
                  <tr>
                    <th scope="col" className="py-1.5 pr-2">Commodity</th>
                    <th scope="col" className="py-1.5 pr-2">Manifested</th>
                    <th scope="col" className="py-1.5 pr-2">Delivered Now</th>
                    <th scope="col" className="py-1.5">Short / Released</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--rg-border-default)]">
                  {confirmingMission.allocated_supplies.map((line) => {
                    const val = lineQtys[line.allocation_id] ?? line.quantity;
                    const short = Math.max(0, line.quantity - val);
                    return (
                      <tr key={line.allocation_id}>
                        <td className="py-2 pr-2 font-medium">
                          {line.item_code} — {line.item_name}
                        </td>
                        <td className="py-2 pr-2 font-mono">{line.quantity}</td>
                        <td className="py-2 pr-2">
                          <input
                            type="number"
                            min={0}
                            max={line.quantity}
                            aria-label={`Delivered quantity for ${line.item_code}`}
                            className="w-24 rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] px-2 py-1 font-mono"
                            value={val}
                            onChange={(e) => {
                              const next = Math.max(0, Math.min(line.quantity, Number(e.target.value) || 0));
                              setLineQtys((prev) => ({ ...prev, [line.allocation_id]: next }));
                            }}
                          />
                        </td>
                        <td className="py-2 font-mono text-[var(--rg-text-secondary)]">{short}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div>
              <label htmlFor="delivery-signoff-note" className="block font-medium">
                Coordinator Sign-off Note
              </label>
              <input
                id="delivery-signoff-note"
                type="text"
                className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                value={delivNotes}
                onChange={(e) => setDelivNotes(e.target.value)}
              />
            </div>
            <Button
              size="sm"
              disabled={confirmMutation.isPending}
              onClick={() => confirmMutation.mutate({ missionId: confirmingMission.id, delivered: lineQtys })}
            >
              <CheckCircle2 className="h-3.5 w-3.5" />
              {confirmMutation.isPending ? "Reconciling Inventory…" : "Confirm Delivery & Reconcile Stock"}
            </Button>
          </div>
          </Card>
        </div>
      )}

      <Card>
        <CardHeader title="Fleet Assets" subtitle="Strict capacity & category enforcement; simulated GPS coordinates" />
        <StatePanel loading={vehiclesQuery.isLoading} error={vehiclesQuery.error}>
          <div tabIndex={0} role="region" aria-label="Fleet assets table" className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]">
            <table className="w-full min-w-[700px] text-left text-xs">
              <caption className="sr-only">Fleet assets and capacity compatibility</caption>
              <thead className="border-b border-[var(--rg-border-default)] text-[var(--rg-text-muted)]">
                <tr>
                  <th scope="col" className="py-2 pr-2">Registration</th>
                  <th scope="col" className="py-2 pr-2">Vehicle</th>
                  <th scope="col" className="py-2 pr-2">Type</th>
                  <th scope="col" className="py-2 pr-2">Capacity</th>
                  <th scope="col" className="py-2 pr-2">Supported Cargo</th>
                  <th scope="col" className="py-2 pr-2">Mission</th>
                  <th scope="col" className="py-2 pr-2">Provenance</th>
                  <th scope="col" className="py-2">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--rg-border-default)]">
                {(vehiclesQuery.data ?? []).map((v) => (
                  <tr key={v.id}>
                    <td className="py-2 pr-2 font-mono font-semibold">{v.registration_code}</td>
                    <td className="py-2 pr-2">{v.name}</td>
                    <td className="py-2 pr-2">{v.vehicle_type}</td>
                    <td className="py-2 pr-2 font-mono">{v.capacity_kg} kg</td>
                    <td className="py-2 pr-2">{v.supported_categories.join(", ")}</td>
                    <td className="py-2 pr-2 font-mono">{v.current_mission_id ?? "—"}</td>
                    <td className="py-2 pr-2">
                      <ProvenanceTag source={v.data_source} verification={v.verification_status} />
                    </td>
                    <td className="py-2">
                      <StatusBadge status={v.status} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </StatePanel>
      </Card>

      <Card>
        <CardHeader
          title="Delivery Missions"
          subtitle="Cargo manifests, selected route risk, alternatives, and simulated lifecycle actions"
        />
        <StatePanel loading={missionsQuery.isLoading} error={missionsQuery.error} empty={!missionsQuery.data?.length}>
          <div className="space-y-3">
            {(missionsQuery.data ?? []).map((m) => {
              const canDispatch = m.mission_status === "assigned" && !!m.vehicle_id;
              const canConfirm = ["dispatched", "en_route", "rerouted", "delayed"].includes(m.mission_status);
              return (
                <div key={m.id} className="rounded-[var(--rg-radius-md)] border border-[var(--rg-border-default)] bg-[var(--rg-bg-pure)] p-3.5 text-xs space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono font-bold text-sm">{m.mission_code}</span>
                      <StatusBadge status={m.mission_status} />
                      <StatusBadge status={`Plan v${m.plan_version}`} tone="neutral" />
                      {m.is_simulated && <ProvenanceTag source="simulated_mission" verification={m.verification_status} />}
                    </div>
                    <div className="flex items-center gap-2">
                      {canDispatch && (
                        <Button size="sm" onClick={() => dispatchMutation.mutate(m.id)} disabled={dispatchMutation.isPending}>
                          <Send className="h-3.5 w-3.5" />
                          Dispatch (Sim)
                        </Button>
                      )}
                      {canConfirm && (
                        <Button size="sm" variant="secondary" onClick={() => openConfirmModal(m)}>
                          <CheckCircle2 className="h-3.5 w-3.5" />
                          Confirm Delivery
                        </Button>
                      )}
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-2 md:grid-cols-4 text-[var(--rg-text-secondary)]">
                    <div>
                      <span className="font-semibold text-[var(--rg-text-primary)]">Route:</span>{" "}
                      {m.origin_supplier_code} → {m.destination_centre_code}
                    </div>
                    <div>
                      <span className="font-semibold text-[var(--rg-text-primary)]">Vehicle:</span>{" "}
                      {m.vehicle_registration ? `${m.vehicle_registration} (${m.vehicle_name})` : "Unassigned (Planned)"}
                    </div>
                    <div>
                      <span className="font-semibold text-[var(--rg-text-primary)]">Payload:</span>{" "}
                      {m.total_weight_kg} kg ({m.allocated_supplies.map((s) => `${s.quantity} ${s.item_code}`).join(", ")})
                    </div>
                    <div>
                      <span className="font-semibold text-[var(--rg-text-primary)]">Transit:</span>{" "}
                      {m.estimated_distance_km} km · {m.estimated_travel_time_min} min · {m.progress_pct}%
                    </div>
                  </div>

                  <div className="text-[11px] text-[var(--rg-text-secondary)] space-y-0.5">
                    <div>
                      <span className="font-semibold">Route Rationale:</span> {m.route_selection_reason}
                    </div>
                    <div>
                      <span className="font-semibold">Hazard & Risk ({m.route_risk_score}/100):</span> {m.route_risk_summary}
                    </div>
                    {m.replan_reason && (
                      <div className="text-[var(--rg-status-warn)] font-medium">Replan Note: {m.replan_reason}</div>
                    )}
                    {m.alternative_routes.length > 0 && (
                      <div className="text-[var(--rg-text-muted)]">
                        Alternatives evaluated: {m.alternative_routes.length} (
                        {m.alternative_routes.map((a) => `${a.distance_km}km/${a.estimated_travel_time_min}m`).join(" · ")})
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </StatePanel>
      </Card>
    </div>
  );
};
