import React from "react";
import { DisruptionResult } from "@/api/client";
import { Card, CardHeader, StatusBadge } from "@/components/ui/primitives";

export const DisruptionDiffPanel: React.FC<{ result: DisruptionResult }> = ({ result }) => (
  <Card className="border-[var(--rg-accent-primary)]">
    <CardHeader
      title="Disruption & Surgical Replan Diff"
      action={result.plan_version ? <StatusBadge status={`Plan v${result.plan_version}`} tone="info" /> : null}
    />
    <div className="space-y-2.5 text-xs">
      {result.replan_explanation && <p className="font-medium">{result.replan_explanation}</p>}
      {result.inventory_discrepancy && (
        <div className="rounded border border-[var(--rg-status-critical)] bg-[var(--rg-status-critical-bg)] p-2.5 text-[var(--rg-status-critical)]">
          <div className="font-semibold">Protected In-Transit Discrepancy Flagged</div>
          <div>{result.inventory_discrepancy.message}</div>
        </div>
      )}
      {result.notes?.length ? (
        <ul className="list-disc pl-4 text-[var(--rg-text-secondary)]">
          {result.notes.map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      ) : null}
      {result.comparison?.has_comparison && (
        <div className="rounded bg-[var(--rg-bg-subtle)] p-3 space-y-1.5">
          <div className="font-semibold">
            Before vs After Plan Comparison: v{result.comparison.old_version} → v{result.comparison.new_version}
          </div>
          <div className="flex flex-wrap gap-4 text-[var(--rg-text-secondary)]">
            <span>Preserved: {result.comparison.preserved_missions?.length ?? 0}</span>
            <span>Disruption-modified: {result.comparison.modified_missions?.length ?? 0}</span>
            <span>
              Pre-disruption lifecycle transitions: {result.comparison.lifecycle_transitions?.length ?? 0}
            </span>
          </div>
          {(result.comparison.modified_missions ?? []).map((m) => (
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
);
