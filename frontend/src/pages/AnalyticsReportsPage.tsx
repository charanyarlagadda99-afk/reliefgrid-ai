import React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { CloudRain } from "lucide-react";
import { apiFetch } from "@/api/client";
import { Button, Card, CardHeader, ProvenanceTag, StatePanel, StatusBadge } from "@/components/ui/primitives";
import { useOperationalContext } from "@/context/OperationalContext";

interface AnalyticsResponse {
  incident_id: number;
  fulfilment_by_centre: Array<{ name: string; code: string; required: number; allocated: number; delivered: number; unmet: number }>;
  fulfilment_by_item: Array<{ name: string; code: string; required: number; allocated: number; delivered: number; unmet: number }>;
  inventory_by_supplier: Array<{ code: string; name: string; total: number; reserved: number; available: number }>;
  mission_status_breakdown: Array<{ status: string; count: number }>;
  agent_execution_stats: Array<{ agent_name: string; runs: number; fallbacks: number; avg_duration_ms: number }>;
}

interface WeatherRow {
  id: number;
  location_name: string;
  temperature_c: number | null;
  precipitation_mm: number | null;
  wind_speed_kmh: number | null;
  weather_summary: string;
  hazard_advisory_level: string;
  source: string;
  data_status: string;
  retrieved_at: string;
}

export const AnalyticsReportsPage: React.FC = () => {
  const queryClient = useQueryClient();
  const { activeIncidentId } = useOperationalContext();

  const analyticsQuery = useQuery({
    queryKey: ["analytics", activeIncidentId],
    enabled: activeIncidentId !== null,
    queryFn: () => apiFetch<AnalyticsResponse>(`/api/analytics?incident_id=${activeIncidentId}`),
  });

  const weatherQuery = useQuery({
    queryKey: ["weather"],
    queryFn: () => apiFetch<WeatherRow[]>("/api/weather"),
  });

  const refreshWeatherMutation = useMutation({
    mutationFn: () => apiFetch("/api/weather/refresh", { method: "POST" }),
    onSuccess: () => queryClient.invalidateQueries(),
  });

  // Deduplicate latest weather observation per location
  const latestWeatherByLocation = Array.from(
    (weatherQuery.data ?? []).reduce((map, row) => {
      if (!map.has(row.location_name)) map.set(row.location_name, row);
      return map;
    }, new Map<string, WeatherRow>()).values()
  );

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Analytics & Environmental Reports</h1>
        <p className="text-xs text-[var(--rg-text-secondary)]">
          All metrics and charts are computed strictly from persisted database records and live Open-Meteo telemetry.
        </p>
      </div>

      <StatePanel loading={analyticsQuery.isLoading} error={analyticsQuery.error} empty={!activeIncidentId}>
        {analyticsQuery.data && (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <Card>
              <CardHeader title="Demand Fulfilment by Relief Centre" subtitle="Delivered vs Allocated vs Unmet units" />
              <div className="h-60 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={analyticsQuery.data.fulfilment_by_centre}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#C9C8BE" />
                    <XAxis dataKey="code" fontSize={12} />
                    <YAxis fontSize={12} />
                    <Tooltip />
                    <Legend />
                    <Bar dataKey="delivered" stackId="a" fill="#2D5A4E" name="Delivered" />
                    <Bar dataKey="allocated" stackId="a" fill="#2D4652" name="Allocated" />
                    <Bar dataKey="unmet" stackId="a" fill="#96342C" name="Unmet" />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </Card>

            <Card>
              <CardHeader title="Supplier Stock Utilisation" subtitle="Reserved vs Available inventory across hubs" />
              <div className="h-60 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={analyticsQuery.data.inventory_by_supplier}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#C9C8BE" />
                    <XAxis dataKey="code" fontSize={12} />
                    <YAxis fontSize={12} />
                    <Tooltip />
                    <Legend />
                    <Bar dataKey="reserved" stackId="s" fill="#315973" name="Reserved" />
                    <Bar dataKey="available" stackId="s" fill="#2D5A4E" name="Available" />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </Card>

            <Card>
              <CardHeader title="Fulfilment by Commodity" />
              <div className="h-60 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={analyticsQuery.data.fulfilment_by_item}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#C9C8BE" />
                    <XAxis dataKey="code" fontSize={12} />
                    <YAxis fontSize={12} />
                    <Tooltip />
                    <Legend />
                    <Bar dataKey="delivered" stackId="i" fill="#2D5A4E" name="Delivered" />
                    <Bar dataKey="allocated" stackId="i" fill="#2D4652" name="Allocated" />
                    <Bar dataKey="unmet" stackId="i" fill="#96342C" name="Unmet" />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </Card>

            <Card>
              <CardHeader title="Mission Status Breakdown" subtitle="Live delivery mission distribution across operational lifecycle" />
              <div className="h-60 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={analyticsQuery.data.mission_status_breakdown}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#C9C8BE" />
                    <XAxis dataKey="status" fontSize={11} />
                    <YAxis allowDecimals={false} fontSize={12} />
                    <Tooltip />
                    <Bar dataKey="count" fill="#434E54" name="Missions" />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </Card>

            <Card className="lg:col-span-2">
              <CardHeader title="Agent Execution Performance" subtitle="Live counts and average execution latency from database records" />
              <div tabIndex={0} role="region" aria-label="Agent execution statistics table" className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]">
                <table className="w-full text-left text-xs">
                  <caption className="sr-only">Specialist agent execution statistics</caption>
                  <thead className="border-b border-[var(--rg-border-default)] text-[var(--rg-text-muted)]">
                    <tr>
                      <th scope="col" className="py-2 pr-2">Agent</th>
                      <th scope="col" className="py-2 pr-2">Runs</th>
                      <th scope="col" className="py-2 pr-2">Fallbacks</th>
                      <th scope="col" className="py-2">Avg Duration</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--rg-border-default)]">
                    {analyticsQuery.data.agent_execution_stats.map((st) => (
                      <tr key={st.agent_name}>
                        <td className="py-2 pr-2 font-medium">{st.agent_name}</td>
                        <td className="py-2 pr-2 font-mono">{st.runs}</td>
                        <td className="py-2 pr-2 font-mono">{st.fallbacks}</td>
                        <td className="py-2 font-mono">{st.avg_duration_ms} ms</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          </div>
        )}
      </StatePanel>

      <Card>
        <CardHeader
          title="Open-Meteo Weather Observations & Road Caution Status"
          subtitle="Advisories propagate caution multipliers onto proximate roads without marking roads closed"
          action={
            <Button size="sm" variant="secondary" onClick={() => refreshWeatherMutation.mutate()} disabled={refreshWeatherMutation.isPending}>
              <CloudRain className="h-3.5 w-3.5" />
              Refresh Live Open-Meteo
            </Button>
          }
        />
        <StatePanel loading={weatherQuery.isLoading} error={weatherQuery.error} empty={!latestWeatherByLocation.length}>
          <div tabIndex={0} role="region" aria-label="Open-Meteo weather observations table" className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]">
            <table className="w-full text-left text-xs">
              <caption className="sr-only">Open-Meteo weather observations and road caution advisories</caption>
              <thead className="border-b border-[var(--rg-border-default)] text-[var(--rg-text-muted)]">
                <tr>
                  <th scope="col" className="py-2 pr-2">Location</th>
                  <th scope="col" className="py-2 pr-2">Temp</th>
                  <th scope="col" className="py-2 pr-2">Precip</th>
                  <th scope="col" className="py-2 pr-2">Wind</th>
                  <th scope="col" className="py-2 pr-2">Advisory</th>
                  <th scope="col" className="py-2 pr-2">Summary</th>
                  <th scope="col" className="py-2">Provenance</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--rg-border-default)]">
                {latestWeatherByLocation.map((w) => (
                  <tr key={w.id}>
                    <td className="py-2 pr-2 font-medium">{w.location_name}</td>
                    <td className="py-2 pr-2 font-mono">{w.temperature_c != null ? `${w.temperature_c}°C` : "—"}</td>
                    <td className="py-2 pr-2 font-mono">{w.precipitation_mm != null ? `${w.precipitation_mm} mm` : "—"}</td>
                    <td className="py-2 pr-2 font-mono">{w.wind_speed_kmh != null ? `${w.wind_speed_kmh} km/h` : "—"}</td>
                    <td className="py-2 pr-2">
                      <StatusBadge status={w.hazard_advisory_level} />
                    </td>
                    <td className="py-2 pr-2 text-[var(--rg-text-secondary)]">{w.weather_summary}</td>
                    <td className="py-2">
                      <ProvenanceTag source={w.source} verification={w.data_status} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </StatePanel>
      </Card>
    </div>
  );
};
