import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { apiFetch, IncidentRecord, ReliefCentreRecord, SupplyItemRecord } from "@/api/client";
import { Button, Card, CardHeader, ProvenanceTag, StatePanel, StatusBadge } from "@/components/ui/primitives";
import { useOperationalContext } from "@/context/OperationalContext";

interface ParseResult {
  parsed: {
    incident_name: string;
    incident_type: string;
    recommended_severity: number;
    geographical_area: string;
    affected_locations: string[];
    extracted_needs: Array<{
      item_code: string | null;
      item_name: string;
      quantity: number | null;
      unit: string | null;
      target_centre_name: string | null;
      confidence_note: string;
    }>;
    missing_or_ambiguous: string[];
    conflicting_details: string[];
    summary: string;
  };
  model_used: string;
  fallback_used: boolean;
  provenance_label: string;
  execution_id: number;
  location_resolution_status: string;
  resolved_centre_codes: string[];
  created_incident_id: number | null;
  detected_language?: string;
  canonical_report_text?: string;
  translation_provider?: string;
  suggested_centres?: Array<{ id: number; code: string; name: string; similarity: number; provider: string }>;
  similar_incidents?: Array<{ id: number; code: string; name: string; similarity: number; provider: string }>;
}

export const IncidentsNeedsPage: React.FC = () => {
  const queryClient = useQueryClient();
  const { activeIncidentId, setActiveIncidentId } = useOperationalContext();

  const [reportText, setReportText] = useState(
    "Flash flood surge reported at Majuli Riverbank Relief Camp and Dhemaji Primary School Shelter. Urgent need for 35 jerrycans clean drinking water and 12 medical kits; access road severely eroded."
  );
  const [autoCreate, setAutoCreate] = useState(false);
  const [confirmedCentreId, setConfirmedCentreId] = useState<string>("");

  // Structured Incident Creation State
  const [showManualForm, setShowManualForm] = useState(false);
  const [manualName, setManualName] = useState("");
  const [manualType, setManualType] = useState("flood");
  const [manualSeverity, setManualSeverity] = useState(4);
  const [manualArea, setManualArea] = useState("");
  const [manualDesc, setManualDesc] = useState("");
  const [manualLat, setManualLat] = useState("26.9544");
  const [manualLon, setManualLon] = useState("94.1670");
  const [manualReqs, setManualReqs] = useState<Array<{ relief_centre_id: string; item_id: string; required_quantity: number }>>([
    { relief_centre_id: "", item_id: "", required_quantity: 20 },
  ]);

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

  const parseMutation = useMutation({
    mutationFn: () =>
      apiFetch<ParseResult>("/api/incidents/parse-report", {
        method: "POST",
        body: JSON.stringify({
          report_text: reportText,
          auto_create: autoCreate,
          confirmed_centre_id: confirmedCentreId ? Number(confirmedCentreId) : null,
        }),
      }),
    onSuccess: (res) => {
      if (res.created_incident_id) {
        setActiveIncidentId(res.created_incident_id);
      }
      queryClient.invalidateQueries();
    },
  });

  const createStructuredMutation = useMutation({
    mutationFn: () =>
      apiFetch<{ id: number; incident_code: string }>("/api/incidents", {
        method: "POST",
        body: JSON.stringify({
          name: manualName,
          incident_type: manualType,
          severity: manualSeverity,
          description: manualDesc,
          geographical_area: manualArea,
          center_lat: Number(manualLat),
          center_lon: Number(manualLon),
          requirements: manualReqs
            .filter((r) => r.relief_centre_id && r.item_id && r.required_quantity > 0)
            .map((r) => ({
              relief_centre_id: Number(r.relief_centre_id),
              item_id: Number(r.item_id),
              required_quantity: r.required_quantity,
              required_by_hours: 12,
            })),
        }),
      }),
    onSuccess: (created) => {
      setShowManualForm(false);
      setManualName("");
      setManualDesc("");
      setActiveIncidentId(created.id);
      queryClient.invalidateQueries();
    },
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
          <Plus className="h-3.5 w-3.5" />
          {showManualForm ? "Close Structured Form" : "New Structured Incident"}
        </Button>
      </div>

      {/* Structured Incident Creation Panel (POST /api/incidents) */}
      {showManualForm && (
        <Card>
          <CardHeader
            title="Create Structured Incident & Requirements"
            subtitle="Directly persists validated incident metadata and multi-centre commodity needs"
          />
          <div className="space-y-3 text-xs">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
              <label className="md:col-span-2 block">
                <span className="font-medium">Incident Title</span>
                <input
                  type="text"
                  className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
                  placeholder="e.g. Subansiri Embankment Breach"
                  value={manualName}
                  onChange={(e) => setManualName(e.target.value)}
                />
              </label>
              <label className="block">
                <span className="font-medium">Type</span>
                <select
                  className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
                  value={manualType}
                  onChange={(e) => setManualType(e.target.value)}
                >
                  <option value="flood">flood</option>
                  <option value="landslide">landslide</option>
                  <option value="cyclone">cyclone</option>
                  <option value="earthquake">earthquake</option>
                </select>
              </label>
              <label className="block">
                <span className="font-medium">Severity (1–5)</span>
                <input
                  type="number"
                  min={1}
                  max={5}
                  className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
                  value={manualSeverity}
                  onChange={(e) => setManualSeverity(Number(e.target.value))}
                />
              </label>
            </div>

            <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
              <label className="block">
                <span className="font-medium">Geographical Area</span>
                <input
                  type="text"
                  className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
                  placeholder="e.g. Dhemaji North Basin"
                  value={manualArea}
                  onChange={(e) => setManualArea(e.target.value)}
                />
              </label>
              <label className="block">
                <span className="font-medium">Verified Latitude</span>
                <input
                  type="number"
                  step="0.0001"
                  className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
                  value={manualLat}
                  onChange={(e) => setManualLat(e.target.value)}
                />
              </label>
              <label className="block">
                <span className="font-medium">Verified Longitude</span>
                <input
                  type="number"
                  step="0.0001"
                  className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
                  value={manualLon}
                  onChange={(e) => setManualLon(e.target.value)}
                />
              </label>
            </div>

            <label className="block">
              <span className="font-medium">Operational Description</span>
              <textarea
                rows={2}
                className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
                placeholder="Describe affected routes, stranded population, and confirmed situation details"
                value={manualDesc}
                onChange={(e) => setManualDesc(e.target.value)}
              />
            </label>

            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-semibold">Supply Requirements</span>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() =>
                    setManualReqs((prev) => [...prev, { relief_centre_id: "", item_id: "", required_quantity: 10 }])
                  }
                >
                  <Plus className="h-3.5 w-3.5" />
                  Add Line Item
                </Button>
              </div>
              {manualReqs.map((row, idx) => (
                <div key={idx} className="grid grid-cols-1 gap-2 sm:grid-cols-7 items-center">
                  <select
                    aria-label="Requirement relief centre"
                    className="sm:col-span-3 rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                    value={row.relief_centre_id}
                    onChange={(e) =>
                      setManualReqs((prev) =>
                        prev.map((x, i) => (i === idx ? { ...x, relief_centre_id: e.target.value } : x))
                      )
                    }
                  >
                    <option value="">Select relief centre…</option>
                    {centres.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.code} — {c.name}
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label="Requirement item"
                    className="sm:col-span-2 rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                    value={row.item_id}
                    onChange={(e) =>
                      setManualReqs((prev) => prev.map((x, i) => (i === idx ? { ...x, item_id: e.target.value } : x)))
                    }
                  >
                    <option value="">Select supply item…</option>
                    {items.map((it) => (
                      <option key={it.id} value={it.id}>
                        {it.code} — {it.name}
                      </option>
                    ))}
                  </select>
                  <input
                    type="number"
                    min={1}
                    max={100000}
                    aria-label="Required quantity"
                    className="rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                    value={row.required_quantity}
                    onChange={(e) =>
                      setManualReqs((prev) =>
                        prev.map((x, i) => (i === idx ? { ...x, required_quantity: Number(e.target.value) } : x))
                      )
                    }
                  />
                  <button
                    type="button"
                    aria-label="Remove line item"
                    className="text-[var(--rg-status-critical)] hover:opacity-80 justify-self-start p-1"
                    onClick={() => setManualReqs((prev) => prev.filter((_, i) => i !== idx))}
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>
              ))}
            </div>

            {createStructuredMutation.error && (
              <div role="alert" className="text-[var(--rg-status-critical)]">{createStructuredMutation.error.message}</div>
            )}

            <Button
              size="sm"
              disabled={
                createStructuredMutation.isPending ||
                manualName.trim().length < 3 ||
                manualArea.trim().length < 2 ||
                manualDesc.trim().length < 5
              }
              onClick={() => createStructuredMutation.mutate()}
            >
              {createStructuredMutation.isPending ? "Saving Incident…" : "Persist Structured Incident"}
            </Button>
          </div>
        </Card>
      )}

      {/* Natural-Language Intake */}
      <Card>
        <CardHeader
          title="Natural-Language Field Report Intake"
          subtitle="Extracts structured supply suggestions and flags unresolved locations without guessing coordinates"
        />
        <div className="space-y-3">
          <textarea
            aria-label="Field emergency report text"
            aria-invalid={Boolean(parseMutation.error)}
            aria-describedby={parseMutation.error ? "parse-report-error" : undefined}
            rows={3}
            className="w-full rounded-[var(--rg-radius-md)] border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2.5 text-sm"
            value={reportText}
            onChange={(e) => setReportText(e.target.value)}
          />
          <div className="flex flex-wrap items-center justify-between gap-3 text-xs">
            <div className="flex flex-wrap items-center gap-3">
              <label className="inline-flex items-center gap-2 text-[var(--rg-text-secondary)]">
                <input type="checkbox" checked={autoCreate} onChange={(e) => setAutoCreate(e.target.checked)} />
                Persist extracted needs as new operational incident
              </label>
              <select
                aria-label="Optional confirmed relief centre for unresolved locations"
                className="rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] px-2 py-1"
                value={confirmedCentreId}
                onChange={(e) => setConfirmedCentreId(e.target.value)}
              >
                <option value="">Auto-resolve location from text…</option>
                {centres.map((c) => (
                  <option key={c.id} value={c.id}>
                    Confirm centre: {c.code} ({c.name})
                  </option>
                ))}
              </select>
            </div>
            <Button
              size="sm"
              onClick={() => parseMutation.mutate()}
              disabled={parseMutation.isPending || reportText.trim().length < 10}
            >
              {parseMutation.isPending ? "Analysing Report…" : "Extract Structured Needs"}
            </Button>
          </div>

          {parseMutation.error && (
            <div
              id="parse-report-error"
              role="alert"
              className="rounded border border-[var(--rg-status-critical)] bg-[var(--rg-status-critical-bg)] p-2.5 text-xs text-[var(--rg-status-critical)]"
            >
              {parseMutation.error.message}
            </div>
          )}

          {parseMutation.data && (
            <div className="rounded-[var(--rg-radius-md)] border border-[var(--rg-border-default)] bg-[var(--rg-bg-subtle)] p-3 text-xs space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold">{parseMutation.data.parsed.incident_name}</span>
                <div className="flex flex-wrap gap-1.5">
                  {parseMutation.data.detected_language && parseMutation.data.detected_language !== "en" && (
                    <StatusBadge
                      status={`lang: ${parseMutation.data.detected_language} (${parseMutation.data.translation_provider ?? "raw"})`}
                      tone="info"
                    />
                  )}
                  <StatusBadge status={`location: ${parseMutation.data.location_resolution_status}`} />
                  <StatusBadge
                    status={parseMutation.data.provenance_label}
                    tone={parseMutation.data.fallback_used ? "warn" : "ok"}
                  />
                </div>
              </div>
              {parseMutation.data.canonical_report_text &&
                parseMutation.data.detected_language &&
                parseMutation.data.detected_language !== "en" && (
                  <div className="rounded border border-[var(--rg-border-default)] bg-[var(--rg-bg-pure)] px-2 py-1 text-[11px] text-[var(--rg-text-secondary)]">
                    Canonical English normalization: {parseMutation.data.canonical_report_text}
                  </div>
                )}
              <p className="text-[var(--rg-text-secondary)]">{parseMutation.data.parsed.summary}</p>
              {((parseMutation.data.suggested_centres?.length ?? 0) > 0 ||
                (parseMutation.data.similar_incidents?.length ?? 0) > 0) && (
                <div className="flex flex-wrap gap-3 text-[11px] text-[var(--rg-text-secondary)]">
                  {(parseMutation.data.suggested_centres?.length ?? 0) > 0 && (
                    <div>
                      <span className="font-semibold text-[var(--rg-text-primary)]">Semantic centre suggestions: </span>
                      {parseMutation.data.suggested_centres!
                        .map((c) => `${c.code} (${Math.round(c.similarity * 100)}%)`)
                        .join(", ")}
                    </div>
                  )}
                  {(parseMutation.data.similar_incidents?.length ?? 0) > 0 && (
                    <div>
                      <span className="font-semibold text-[var(--rg-text-primary)]">Similar open incidents: </span>
                      {parseMutation.data.similar_incidents!
                        .map((s) => `${s.code} (${Math.round(s.similarity * 100)}%)`)
                        .join(", ")}
                    </div>
                  )}
                </div>
              )}
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                <div>
                  <div className="font-semibold mb-1">Extracted Needs</div>
                  <ul className="list-disc pl-4 space-y-0.5">
                    {parseMutation.data.parsed.extracted_needs.map((n, idx) => (
                      <li key={idx}>
                        {n.item_name}: {n.quantity ?? "unspecified"} {n.unit ?? ""} ({n.confidence_note})
                      </li>
                    ))}
                  </ul>
                </div>
                <div>
                  <div className="font-semibold mb-1">Missing / Ambiguous Details</div>
                  {parseMutation.data.parsed.missing_or_ambiguous.length === 0 ? (
                    <span className="text-[var(--rg-text-muted)]">None flagged</span>
                  ) : (
                    <ul className="list-disc pl-4 space-y-0.5 text-[var(--rg-status-warn)]">
                      {parseMutation.data.parsed.missing_or_ambiguous.map((m, idx) => (
                        <li key={idx}>{m}</li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
              {parseMutation.data.created_incident_id && (
                <div className="font-semibold text-[var(--rg-status-ok)]">
                  Created Incident #{parseMutation.data.created_incident_id} and switched active context.
                </div>
              )}
            </div>
          )}
        </div>
      </Card>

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
