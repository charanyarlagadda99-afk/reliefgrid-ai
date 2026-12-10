import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { apiFetch, IncidentRecord, ReliefCentreRecord, SupplyItemRecord } from "@/api/client";
import { NlIntakePanel } from "@/components/NlIntakePanel";
import { StructuredIncidentForm } from "@/components/StructuredIncidentForm";
import { Button, Card, CardHeader, ProvenanceTag, StatePanel, StatusBadge } from "@/components/ui/primitives";
import { useOperationalContext } from "@/context/OperationalContext";

export const IncidentsNeedsPage: React.FC = () => {
  const queryClient = useQueryClient();
  const { activeIncidentId, setActiveIncidentId } = useOperationalContext();
  const [showManualForm, setShowManualForm] = useState(false);

  const incidentsQuery = useQuery({
    queryKey: ["incidents"],
    queryFn: () => apiFetch<IncidentRecord[]>("/api/incidents"),
  });
  const centresQuery = useQuery({
    queryKey: ["relief-centres"],
    queryFn: () => apiFetch<ReliefCentreRecord[]>("/api/relief-centres"),
  });
  const itemsQuery = useQuery({
    queryKey: ["items"],
    queryFn: () => apiFetch<SupplyItemRecord[]>("/api/items"),
  });

  const coordinateMutation = useMutation({
    mutationFn: (incidentId: number) =>
      apiFetch(`/api/incidents/${incidentId}/coordinate`, { method: "POST" }),
    onSuccess: () => queryClient.invalidateQueries(),
  });

  const centres = centresQuery.data ?? [];
  const items = itemsQuery.data ?? [];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Incidents & Relief Needs</h1>
          <p className="text-xs text-[var(--rg-text-secondary)]">
            Natural-language Gemini report extraction, structured incident intake, and equity-bounded priority scoring.
          </p>
        </div>
        <Button size="sm" variant="secondary" onClick={() => setShowManualForm((v) => !v)}>
          <Plus className="h-3.5 w-3.5" aria-hidden="true" />
          {showManualForm ? "Close Structured Form" : "New Structured Incident"}
        </Button>
      </div>

      {showManualForm && (
        <StructuredIncidentForm
          centres={centres}
          items={items}
          onCreated={(incidentId) => {
            setShowManualForm(false);
            setActiveIncidentId(incidentId);
          }}
        />
      )}

      <NlIntakePanel centres={centres} onIncidentCreated={setActiveIncidentId} />

      <StatePanel loading={incidentsQuery.isLoading} error={incidentsQuery.error} empty={!incidentsQuery.data?.length}>
        <div className="space-y-4">
          {(incidentsQuery.data ?? []).map((inc) => (
            <Card key={inc.id} className={inc.id === activeIncidentId ? "border-[var(--rg-accent-primary)]" : ""}>
              <CardHeader
                title={`${inc.incident_code}: ${inc.name}`}
                subtitle={`${inc.geographical_area} · ${inc.description}`}
                action={
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      variant={inc.id === activeIncidentId ? "primary" : "secondary"}
                      onClick={() => setActiveIncidentId(inc.id)}
                    >
                      {inc.id === activeIncidentId ? "Active Context" : "Switch Context"}
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={coordinateMutation.isPending}
                      onClick={() => coordinateMutation.mutate(inc.id)}
                    >
                      Coordinate Plan
                    </Button>
                    <StatusBadge status={inc.status} />
                    <ProvenanceTag source={inc.data_source} verification={inc.verification_status} />
                  </div>
                }
              />
              <div tabIndex={0} role="region" aria-label="Incident supply requirements table" className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]">
                <table className="w-full min-w-[820px] text-left text-xs">
                  <caption className="sr-only">Incident supply requirements ranked by priority</caption>
                  <thead className="border-b border-[var(--rg-border-default)] text-[var(--rg-text-muted)]">
                    <tr>
                      <th scope="col" className="py-2 pr-2">Relief Centre</th>
                      <th scope="col" className="py-2 pr-2">Supply Item</th>
                      <th scope="col" className="py-2 pr-2">Priority</th>
                      <th scope="col" className="py-2 pr-2">Priority Factors</th>
                      <th scope="col" className="py-2 pr-2">Req</th>
                      <th scope="col" className="py-2 pr-2">Alloc</th>
                      <th scope="col" className="py-2 pr-2">Deliv</th>
                      <th scope="col" className="py-2 pr-2">Unmet</th>
                      <th scope="col" className="py-2">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--rg-border-default)]">
                    {inc.requirements.map((r) => (
                      <tr key={r.id}>
                        <td className="py-2 pr-2 font-medium">{r.relief_centre_name}</td>
                        <td className="py-2 pr-2">{r.item_name}</td>
                        <td className="py-2 pr-2 font-mono font-semibold">{r.priority_score.toFixed(1)}</td>
                        <td className="py-2 pr-2 max-w-xs text-[11px] text-[var(--rg-text-secondary)]">
                          {r.priority_breakdown?.explanation ?? "Pending priority calculation"}
                        </td>
                        <td className="py-2 pr-2 font-mono">{r.required_quantity}</td>
                        <td className="py-2 pr-2 font-mono">{r.allocated_quantity}</td>
                        <td className="py-2 pr-2 font-mono">{r.delivered_quantity}</td>
                        <td className="py-2 pr-2 font-mono text-[var(--rg-status-warn)]">{r.unallocated_quantity}</td>
                        <td className="py-2">
                          <StatusBadge status={r.status} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          ))}
        </div>
      </StatePanel>

      <Card>
        <CardHeader title="Registered Relief Centres" subtitle="Vulnerability & accessibility constraints used in priority weighting" />
        <StatePanel loading={centresQuery.isLoading} error={centresQuery.error}>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {centres.map((c) => (
              <div key={c.id} className="rounded border border-[var(--rg-border-default)] bg-[var(--rg-bg-pure)] p-3 text-xs space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold">
                    {c.code} — {c.name}
                  </span>
                  <StatusBadge status={c.accessibility_level} />
                </div>
                <div>
                  Population: {c.population_affected.toLocaleString()} · Vulnerability: {c.vulnerability_index}
                </div>
                <div className="text-[var(--rg-text-secondary)]">{c.vulnerability_notes}</div>
                <div className="text-[var(--rg-text-muted)]">{c.accessibility_notes}</div>
              </div>
            ))}
          </div>
        </StatePanel>
      </Card>
    </div>
  );
};
