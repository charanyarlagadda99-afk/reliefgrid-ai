import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Send } from "lucide-react";
import {
  AgentExecutionRecord,
  apiFetch,
  AuditRecordEntry,
  OperationalEventRecord,
} from "@/api/client";
import { Button, Card, CardHeader, StatePanel, StatusBadge } from "@/components/ui/primitives";
import { useOperationalContext } from "@/context/OperationalContext";

export const AgentTracePage: React.FC = () => {
  const queryClient = useQueryClient();
  const { activeIncidentId } = useOperationalContext();
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [activeTab, setActiveTab] = useState<"executions" | "events" | "audit">("executions");
  const [eventFilter, setEventFilter] = useState<string>("all");
  const [prompt, setPrompt] = useState(
    "Summarize current unmet water demand, any closed road corridors, and available vehicles."
  );

  const execsQuery = useQuery({
    queryKey: ["agent-executions"],
    queryFn: () => apiFetch<AgentExecutionRecord[]>("/api/agents/executions?limit=60"),
  });
  const eventsQuery = useQuery({
    queryKey: ["events"],
    queryFn: () => apiFetch<OperationalEventRecord[]>("/api/events?limit=80"),
  });
  const auditQuery = useQuery({
    queryKey: ["audit-records"],
    queryFn: () => apiFetch<AuditRecordEntry[]>("/api/audit-records?limit=80"),
  });

  const copilotMutation = useMutation({
    mutationFn: () =>
      apiFetch<{
        answer: string;
        model_used: string;
        fallback_used: boolean;
        api_mode: string;
        tool_calls: Array<{ tool: string; arguments: Record<string, unknown>; result_summary: string }>;
        execution_id: number;
      }>("/api/agents/copilot", {
        method: "POST",
        body: JSON.stringify({ prompt, incident_id: activeIncidentId }),
      }),
    onSuccess: (res) => {
      setSelectedId(res.execution_id);
      setActiveTab("executions");
      queryClient.invalidateQueries();
    },
  });

  const executions = execsQuery.data ?? [];
  const selected = executions.find((e) => e.id === selectedId) ?? executions[0] ?? null;

  // Latest coordinator pipeline handoff chain
  const latestCoord = executions.find(
    (e) => e.agent_id === "agent_central_coordinator" && Array.isArray(e.output_payload?.handoff_chain)
  );
  const handoffStages = [
    "Incident & Needs",
    "Hazard Intel",
    "Supply Discovery",
    "Allocation Opt",
    "Route Intel",
    "Fleet Mission",
  ];

  const eventsList = (eventsQuery.data ?? []).filter(
    (ev) => eventFilter === "all" || ev.event_type === eventFilter
  );
  const uniqueEventTypes = Array.from(new Set((eventsQuery.data ?? []).map((e) => e.event_type)));

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Agent Operations, Decision Trace & Audit Log</h1>
        <p className="text-xs text-[var(--rg-text-secondary)]">
          Inspect multi-agent handoff sequences, allowlisted Gemini tool calls, validation outcomes, operational events, and audit records.
        </p>
      </div>

      {/* Connected Multi-Agent Pipeline Strip */}
      <Card className="p-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
          <span className="text-xs font-semibold">Latest Closed-Loop Agent Handoff Pipeline</span>
          {latestCoord && <StatusBadge status={`Coord Exec #${latestCoord.id}`} tone="info" />}
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          {handoffStages.map((stage, i) => (
            <React.Fragment key={stage}>
              <div className="rounded-[var(--rg-radius-md)] border border-[var(--rg-border-default)] bg-[var(--rg-bg-pure)] px-2.5 py-1.5 font-medium">
                {stage}
                {latestCoord?.output_payload?.handoff_chain &&
                  Array.isArray(latestCoord.output_payload.handoff_chain) &&
                  latestCoord.output_payload.handoff_chain[i] && (
                    <span className="ml-1.5 font-mono text-[10px] text-[var(--rg-text-muted)]">
                      #{String(latestCoord.output_payload.handoff_chain[i]).split(":")[1]}
                    </span>
                  )}
              </div>
              {i < handoffStages.length - 1 && <ArrowRight className="h-3.5 w-3.5 text-[var(--rg-text-muted)]" />}
            </React.Fragment>
          ))}
        </div>
      </Card>

      {/* AI Operations Copilot */}
      <Card>
        <CardHeader
          title="Central Coordinator AI Tool-Calling Console"
          subtitle="Uses official google-genai allowlisted function calling with Pydantic validation and deterministic fallback"
        />
        <div className="flex flex-col sm:flex-row gap-2">
          <input
            type="text"
            aria-label="Ask AI Operations Coordinator"
            className="flex-1 rounded-[var(--rg-radius-md)] border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] px-3 py-2 text-sm"
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
          />
          <Button
            onClick={() => copilotMutation.mutate()}
            disabled={copilotMutation.isPending || prompt.trim().length < 4}
          >
            <Send className="h-4 w-4" />
            {copilotMutation.isPending ? "Running…" : "Query Coordinator"}
          </Button>
        </div>
        {copilotMutation.data && (
          <div className="mt-3 rounded-[var(--rg-radius-md)] border border-[var(--rg-border-default)] bg-[var(--rg-bg-subtle)] p-3 text-xs space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold">Coordinator Output</span>
              <StatusBadge
                status={`${copilotMutation.data.model_used} (${copilotMutation.data.api_mode})`}
                tone={copilotMutation.data.fallback_used ? "warn" : "ok"}
              />
            </div>
            <p className="text-[var(--rg-text-primary)] whitespace-pre-wrap">{copilotMutation.data.answer}</p>
            <div className="text-[11px] text-[var(--rg-text-secondary)]">
              Executed Tools: {copilotMutation.data.tool_calls.map((t) => `${t.tool} [${t.result_summary}]`).join(" · ")}
            </div>
          </div>
        )}
      </Card>

      {/* Workspace Tabs: Executions | Operational Events | Audit Trail */}
      <div className="flex gap-2 border-b border-[var(--rg-border-default)] pb-2" role="tablist">
        {(
          [
            ["executions", `Agent Executions (${executions.length})`],
            ["events", `Operational Events (${eventsQuery.data?.length ?? 0})`],
            ["audit", `Audit Records (${auditQuery.data?.length ?? 0})`],
          ] as const
        ).map(([tabKey, tabLabel]) => (
          <Button
            key={tabKey}
            size="sm"
            variant={activeTab === tabKey ? "primary" : "ghost"}
            role="tab"
            aria-selected={activeTab === tabKey}
            onClick={() => setActiveTab(tabKey)}
          >
            {tabLabel}
          </Button>
        ))}
      </div>

      {activeTab === "executions" && (
        <StatePanel loading={execsQuery.isLoading} error={execsQuery.error} empty={!executions.length}>
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-5">
            <Card className="lg:col-span-2 max-h-[560px] overflow-y-auto space-y-2">
              <CardHeader title="Execution Timeline" subtitle={`${executions.length} persisted run(s)`} />
              {executions.map((ex) => (
                <button
                  key={ex.id}
                  type="button"
                  onClick={() => setSelectedId(ex.id)}
                  className={`w-full text-left rounded-[var(--rg-radius-md)] border p-2.5 text-xs transition-colors cursor-pointer ${
                    selected?.id === ex.id
                      ? "border-[var(--rg-accent-primary)] bg-[var(--rg-accent-soft)]"
                      : "border-[var(--rg-border-default)] bg-[var(--rg-bg-pure)] hover:bg-[var(--rg-bg-subtle)]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold">{ex.agent_name}</span>
                    <StatusBadge status={ex.final_status} />
                  </div>
                  <div className="mt-1 font-mono text-[11px] text-[var(--rg-text-muted)]">
                    #{ex.id} · {ex.task_type} · {ex.duration_ms}ms
                  </div>
                  <div className="mt-1 line-clamp-2 text-[var(--rg-text-secondary)]">{ex.decision_summary}</div>
                </button>
              ))}
            </Card>

            <Card className="lg:col-span-3">
              {selected ? (
                <div className="space-y-3 text-xs">
                  <CardHeader
                    title={`${selected.agent_name} (#${selected.id})`}
                    subtitle={`Task ID: ${selected.task_id} · Trigger Event: ${selected.triggering_event_id ?? "Direct"}`}
                    action={<StatusBadge status={selected.final_status} />}
                  />
                  <div className="grid grid-cols-2 gap-2 rounded bg-[var(--rg-bg-subtle)] p-2.5">
                    <div><span className="font-semibold">Task Type:</span> {selected.task_type}</div>
                    <div><span className="font-semibold">Duration:</span> {selected.duration_ms} ms</div>
                    <div><span className="font-semibold">Model:</span> {selected.model_used ?? "deterministic-engine"}</div>
                    <div><span className="font-semibold">Fallback Used:</span> {selected.fallback_used ? "Yes" : "No"}</div>
                    <div><span className="font-semibold">Prompt Version:</span> {selected.prompt_version ?? "N/A"}</div>
                    <div><span className="font-semibold">Validation:</span> {selected.validation_status}</div>
                  </div>
                  <div>
                    <div className="font-semibold mb-1">Decision Summary</div>
                    <p className="rounded border border-[var(--rg-border-default)] bg-[var(--rg-bg-pure)] p-2 text-[var(--rg-text-secondary)]">
                      {selected.decision_summary}
                    </p>
                  </div>
                  {selected.error_message && (
                    <div className="rounded border border-[var(--rg-status-warn)] bg-[var(--rg-status-warn-bg)] p-2 text-[var(--rg-status-warn)]">
                      <span className="font-semibold">Integration Notice:</span> {selected.error_message}
                    </div>
                  )}
                  {selected.tool_calls.length > 0 && (
                    <div>
                      <div className="font-semibold mb-1">Allowlisted Tool Calls</div>
                      <pre
                        tabIndex={0}
                        aria-label="Allowlisted tool calls trace"
                        className="overflow-x-auto rounded bg-[#283136] p-2.5 text-[11px] text-[#FCFBF7] focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]"
                      >
                        {JSON.stringify(selected.tool_calls, null, 2)}
                      </pre>
                    </div>
                  )}
                  <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                    <div>
                      <div className="font-semibold mb-1">Input & Handoff Refs</div>
                      <pre
                        tabIndex={0}
                        aria-label="Agent execution input payload"
                        className="max-h-48 overflow-auto rounded bg-[var(--rg-bg-subtle)] p-2 font-mono text-[11px] focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]"
                      >
                        {JSON.stringify(selected.input_payload, null, 2)}
                      </pre>
                    </div>
                    <div>
                      <div className="font-semibold mb-1">Structured Output & Consequences</div>
                      <pre
                        tabIndex={0}
                        aria-label="Agent execution structured output payload"
                        className="max-h-48 overflow-auto rounded bg-[var(--rg-bg-subtle)] p-2 font-mono text-[11px] focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]"
                      >
                        {JSON.stringify({ state_changes: selected.state_changes, output: selected.output_payload }, null, 2)}
                      </pre>
                    </div>
                  </div>
                </div>
              ) : null}
            </Card>
          </div>
        </StatePanel>
      )}

      {activeTab === "events" && (
        <Card>
          <CardHeader
            title="Operational Event History"
            subtitle="Filterable persistent stream of coordination cycles and disruption injections"
            action={
              <select
                aria-label="Filter events by type"
                className="rounded border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] px-2 py-1 text-xs"
                value={eventFilter}
                onChange={(e) => setEventFilter(e.target.value)}
              >
                <option value="all">All Event Types</option>
                {uniqueEventTypes.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            }
          />
          <StatePanel loading={eventsQuery.isLoading} error={eventsQuery.error} empty={!eventsList.length}>
            <div tabIndex={0} role="region" aria-label="Operational events table" className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]">
              <table className="w-full text-left text-xs">
                <caption className="sr-only">Operational disruption and coordination events</caption>
                <thead className="border-b border-[var(--rg-border-default)] text-[var(--rg-text-muted)]">
                  <tr>
                    <th scope="col" className="py-2 pr-2">ID</th>
                    <th scope="col" className="py-2 pr-2">Event Type</th>
                    <th scope="col" className="py-2 pr-2">Entity</th>
                    <th scope="col" className="py-2 pr-2">Source</th>
                    <th scope="col" className="py-2 pr-2">Status</th>
                    <th scope="col" className="py-2 pr-2">Payload</th>
                    <th scope="col" className="py-2">Timestamp</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--rg-border-default)]">
                  {eventsList.map((ev) => (
                    <tr key={ev.id}>
                      <td className="py-2 pr-2 font-mono">#{ev.id}</td>
                      <td className="py-2 pr-2 font-medium">{ev.event_type}</td>
                      <td className="py-2 pr-2 font-mono">
                        {ev.entity_type}:{ev.entity_id ?? "—"}
                      </td>
                      <td className="py-2 pr-2">{ev.source}</td>
                      <td className="py-2 pr-2">
                        <StatusBadge status={ev.processing_status} />
                      </td>
                      <td className="py-2 pr-2 font-mono text-[11px] max-w-xs truncate">
                        {JSON.stringify(ev.payload)}
                      </td>
                      <td className="py-2 font-mono text-[11px]">{new Date(ev.created_at).toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </StatePanel>
        </Card>
      )}

      {activeTab === "audit" && (
        <Card>
          <CardHeader title="Audit Trail" subtitle="Every consequential state transition with actor, previous state, new state, and rationale" />
          <StatePanel loading={auditQuery.isLoading} error={auditQuery.error} empty={!auditQuery.data?.length}>
            <div tabIndex={0} role="region" aria-label="Operational audit trail table" className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]">
              <table className="w-full text-left text-xs">
                <caption className="sr-only">Operational state transition audit trail</caption>
                <thead className="border-b border-[var(--rg-border-default)] text-[var(--rg-text-muted)]">
                  <tr>
                    <th scope="col" className="py-2 pr-2">Actor</th>
                    <th scope="col" className="py-2 pr-2">Action</th>
                    <th scope="col" className="py-2 pr-2">Entity</th>
                    <th scope="col" className="py-2 pr-2">Previous → New State</th>
                    <th scope="col" className="py-2 pr-2">Reason</th>
                    <th scope="col" className="py-2">Timestamp</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--rg-border-default)]">
                  {(auditQuery.data ?? []).map((a) => (
                    <tr key={a.id}>
                      <td className="py-2 pr-2 font-mono">
                        {a.actor_type}:{a.actor_id}
                      </td>
                      <td className="py-2 pr-2 font-medium">{a.action}</td>
                      <td className="py-2 pr-2 font-mono">
                        {a.entity_type}:{a.entity_id ?? "—"}
                      </td>
                      <td className="py-2 pr-2 font-mono text-[11px] max-w-xs truncate">
                        {JSON.stringify(a.previous_state)} → {JSON.stringify(a.new_state)}
                      </td>
                      <td className="py-2 pr-2 text-[var(--rg-text-secondary)] max-w-sm">{a.reason}</td>
                      <td className="py-2 font-mono text-[11px]">{new Date(a.timestamp).toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </StatePanel>
        </Card>
      )}
    </div>
  );
};
