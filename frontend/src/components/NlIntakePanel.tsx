import React, { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { apiFetch, ParseResult, ReliefCentreRecord } from "@/api/client";
import { Button, Card, CardHeader, StatusBadge } from "@/components/ui/primitives";

interface NlIntakePanelProps {
  centres: ReliefCentreRecord[];
  onIncidentCreated: (incidentId: number) => void;
}

export const NlIntakePanel: React.FC<NlIntakePanelProps> = ({ centres, onIncidentCreated }) => {
  const queryClient = useQueryClient();
  const [reportText, setReportText] = useState(
    "Flash flood surge reported at Majuli Riverbank Relief Camp and Dhemaji Primary School Shelter. Urgent need for 35 jerrycans clean drinking water and 12 medical kits; access road severely eroded."
  );
  const [autoCreate, setAutoCreate] = useState(false);
  const [confirmedCentreId, setConfirmedCentreId] = useState<string>("");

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
        onIncidentCreated(res.created_incident_id);
      }
      queryClient.invalidateQueries();
    },
  });

  return (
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
            <label htmlFor="nl-auto-create" className="inline-flex items-center gap-2 text-[var(--rg-text-secondary)]">
              <input
                id="nl-auto-create"
                type="checkbox"
                checked={autoCreate}
                onChange={(e) => setAutoCreate(e.target.checked)}
              />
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
  );
};
