import React, { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { apiFetch, ReliefCentreRecord, SupplyItemRecord } from "@/api/client";
import { Button, Card, CardHeader } from "@/components/ui/primitives";

interface StructuredIncidentFormProps {
  centres: ReliefCentreRecord[];
  items: SupplyItemRecord[];
  onCreated: (incidentId: number) => void;
}

export const StructuredIncidentForm: React.FC<StructuredIncidentFormProps> = ({ centres, items, onCreated }) => {
  const queryClient = useQueryClient();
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
      setManualName("");
      setManualDesc("");
      onCreated(created.id);
      queryClient.invalidateQueries();
    },
  });

  return (
    <Card>
      <CardHeader
        title="Create Structured Incident & Requirements"
        subtitle="Directly persists validated incident metadata and multi-centre commodity needs"
      />
      <div className="space-y-3 text-xs">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
          <div className="md:col-span-2">
            <label htmlFor="manual-inc-title" className="block font-medium">
              Incident Title
            </label>
            <input
              id="manual-inc-title"
              type="text"
              className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
              placeholder="e.g. Subansiri Embankment Breach"
              value={manualName}
              onChange={(e) => setManualName(e.target.value)}
            />
          </div>
          <div>
            <label htmlFor="manual-inc-type" className="block font-medium">
              Type
            </label>
            <select
              id="manual-inc-type"
              className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
              value={manualType}
              onChange={(e) => setManualType(e.target.value)}
            >
              <option value="flood">flood</option>
              <option value="landslide">landslide</option>
              <option value="cyclone">cyclone</option>
              <option value="earthquake">earthquake</option>
            </select>
          </div>
          <div>
            <label htmlFor="manual-inc-severity" className="block font-medium">
              Severity (1–5)
            </label>
            <input
              id="manual-inc-severity"
              type="number"
              min={1}
              max={5}
              className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
              value={manualSeverity}
              onChange={(e) => setManualSeverity(Number(e.target.value))}
            />
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <div>
            <label htmlFor="manual-inc-area" className="block font-medium">
              Geographical Area
            </label>
            <input
              id="manual-inc-area"
              type="text"
              className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
              placeholder="e.g. Dhemaji North Basin"
              value={manualArea}
              onChange={(e) => setManualArea(e.target.value)}
            />
          </div>
          <div>
            <label htmlFor="manual-inc-lat" className="block font-medium">
              Verified Latitude
            </label>
            <input
              id="manual-inc-lat"
              type="number"
              step="0.0001"
              className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
              value={manualLat}
              onChange={(e) => setManualLat(e.target.value)}
            />
          </div>
          <div>
            <label htmlFor="manual-inc-lon" className="block font-medium">
              Verified Longitude
            </label>
            <input
              id="manual-inc-lon"
              type="number"
              step="0.0001"
              className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
              value={manualLon}
              onChange={(e) => setManualLon(e.target.value)}
            />
          </div>
        </div>

        <div>
          <label htmlFor="manual-inc-desc" className="block font-medium">
            Operational Description
          </label>
          <textarea
            id="manual-inc-desc"
            rows={2}
            className="mt-1 w-full rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-2"
            placeholder="Describe affected routes, stranded population, and confirmed situation details"
            value={manualDesc}
            onChange={(e) => setManualDesc(e.target.value)}
          />
        </div>

        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <span className="font-semibold">Supply Requirements</span>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setManualReqs((prev) => [...prev, { relief_centre_id: "", item_id: "", required_quantity: 10 }])}
            >
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              Add Line Item
            </Button>
          </div>
          {manualReqs.map((row, idx) => (
            <div key={idx} className="grid grid-cols-1 gap-2 sm:grid-cols-7 items-center">
              <select
                aria-label={`Requirement relief centre row ${idx + 1}`}
                className="sm:col-span-3 rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-1.5"
                value={row.relief_centre_id}
                onChange={(e) =>
                  setManualReqs((prev) => prev.map((x, i) => (i === idx ? { ...x, relief_centre_id: e.target.value } : x)))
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
                aria-label={`Requirement item row ${idx + 1}`}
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
                aria-label={`Required quantity row ${idx + 1}`}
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
                aria-label={`Remove line item ${idx + 1}`}
                className="text-[var(--rg-status-critical)] hover:opacity-80 justify-self-start p-1"
                onClick={() => setManualReqs((prev) => prev.filter((_, i) => i !== idx))}
              >
                <Trash2 className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>
          ))}
        </div>

        {createStructuredMutation.error && (
          <div role="alert" className="text-[var(--rg-status-critical)]">
            {createStructuredMutation.error.message}
          </div>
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
  );
};
