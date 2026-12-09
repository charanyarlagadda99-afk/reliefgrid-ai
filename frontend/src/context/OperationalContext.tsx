import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  apiFetch,
  AuthSessionStatus,
  HealthStatus,
  IncidentRecord,
  OperationalEventRecord,
  resolveWsUrl,
  setCsrfToken,
} from "@/api/client";

export type SocketStatus = "connected" | "polling_sync" | "reconnecting" | "offline";

interface OperationalContextValue {
  incidents: IncidentRecord[];
  incidentsLoading: boolean;
  activeIncidentId: number | null;
  activeIncident: IncidentRecord | null;
  setActiveIncidentId: (id: number) => void;
  wsStatus: SocketStatus;
  lastUpdatedAt: string | null;
  liveAnnouncement: string;
  announce: (msg: string) => void;
  authSession: AuthSessionStatus | null;
  loginWithCredentials: (username: string, password: string) => Promise<AuthSessionStatus>;
  logoutSession: () => Promise<void>;
}

const OperationalContext = createContext<OperationalContextValue | undefined>(undefined);

const STORAGE_KEY = "reliefgrid_active_incident_id";
const INVALIDATE_KEYS = [
  "dashboard",
  "incidents",
  "missions",
  "vehicles",
  "suppliers",
  "allocations",
  "network",
  "agent-executions",
  "plan-comparison",
  "analytics",
  "events",
  "audit-records",
] as const;

export const OperationalProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const queryClient = useQueryClient();
  const [wsStatus, setWsStatus] = useState<SocketStatus>("reconnecting");
  const [lastUpdatedAt, setLastUpdatedAt] = useState<string | null>(null);
  const [liveAnnouncement, setLiveAnnouncement] = useState<string>("");
  const lastEventIdRef = useRef<number>(0);
  const [selectedId, setSelectedId] = useState<number | null>(() => {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    const num = raw ? Number(raw) : NaN;
    return Number.isFinite(num) && num > 0 ? num : null;
  });

  const incidentsQuery = useQuery({
    queryKey: ["incidents"],
    queryFn: () => apiFetch<IncidentRecord[]>("/api/incidents"),
  });

  const healthQuery = useQuery({
    queryKey: ["health"],
    queryFn: () => apiFetch<HealthStatus>("/api/health"),
    refetchInterval: 30000,
  });

  const authQuery = useQuery({
    queryKey: ["auth-session"],
    queryFn: async () => {
      const sess = await apiFetch<AuthSessionStatus>("/api/auth/session");
      setCsrfToken(sess.csrf_token);
      return sess;
    },
    refetchInterval: 60000,
  });

  const incidents = incidentsQuery.data ?? [];

  const invalidateOperationalViews = useCallback(() => {
    for (const key of INVALIDATE_KEYS) {
      queryClient.invalidateQueries({ queryKey: [key] });
    }
  }, [queryClient]);

  const loginWithCredentials = useCallback(
    async (username: string, password: string): Promise<AuthSessionStatus> => {
      const res = await apiFetch<AuthSessionStatus>("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ username, password }),
      });
      setCsrfToken(res.csrf_token);
      await queryClient.invalidateQueries({ queryKey: ["auth-session"] });
      await queryClient.invalidateQueries({ queryKey: ["health"] });
      invalidateOperationalViews();
      setLiveAnnouncement(`Signed in as ${res.role}.`);
      return res;
    },
    [invalidateOperationalViews, queryClient]
  );

  const logoutSession = useCallback(async () => {
    await apiFetch("/api/auth/logout", { method: "POST" });
    setCsrfToken(null);
    await queryClient.invalidateQueries({ queryKey: ["auth-session"] });
    await queryClient.invalidateQueries({ queryKey: ["health"] });
    setLiveAnnouncement("Signed out to read-only observer session.");
  }, [queryClient]);

  // Recover missed operational events monotonically using persisted DB event cursor (?since_id=)
  const syncEventsSinceCursor = useCallback(async () => {
    try {
      const missed = await apiFetch<OperationalEventRecord[]>(
        `/api/events?since_id=${lastEventIdRef.current}&limit=25`
      );
      if (missed.length > 0) {
        const latest = missed[missed.length - 1];
        if (latest.id > lastEventIdRef.current) {
          lastEventIdRef.current = latest.id;
        }
        setLastUpdatedAt(new Date().toISOString());
        setLiveAnnouncement(`Operational update: ${latest.event_type.replace(/_/g, " ")}.`);
        invalidateOperationalViews();
      }
      return true;
    } catch {
      return false;
    }
  }, [invalidateOperationalViews]);

  // Resolve active incident safely when list loads, resets, or an incident is added/removed
  useEffect(() => {
    if (!incidents.length) {
      setSelectedId(null);
      window.sessionStorage.removeItem(STORAGE_KEY);
      return;
    }
    const stillExists = selectedId !== null && incidents.some((i) => i.id === selectedId);
    if (!stillExists) {
      const fallback = incidents[incidents.length - 1]?.id ?? incidents[0].id;
      setSelectedId(fallback);
      window.sessionStorage.setItem(STORAGE_KEY, String(fallback));
    }
  }, [incidents, selectedId]);

  const setActiveIncidentId = (id: number) => {
    setSelectedId(id);
    window.sessionStorage.setItem(STORAGE_KEY, String(id));
  };

  // Seed initial DB cursor once so reconnect recovery doesn't replay old historical events as new alerts
  useEffect(() => {
    apiFetch<OperationalEventRecord[]>("/api/events?limit=1")
      .then((evs) => {
        if (evs.length > 0 && evs[0].id > lastEventIdRef.current) {
          lastEventIdRef.current = evs[0].id;
        }
      })
      .catch(() => undefined);
  }, []);

  const realtimeMode = healthQuery.isError
    ? "polling"
    : healthQuery.data
      ? healthQuery.data.serverless_mode
        ? "polling"
        : "ws"
      : "pending";

  // Hybrid Realtime Coordinator: wait for health capability check before opening WebSocket vs DB cursor sync
  useEffect(() => {
    if (realtimeMode === "pending") {
      return;
    }
    const serverlessFallbackOnly = realtimeMode === "polling";
    let ws: WebSocket | null = null;
    let reconnectTimer: number | undefined;
    let pollTimer: number | undefined;
    let unmounted = false;
    let attempt = 0;

    const startDurablePollingFallback = () => {
      if (unmounted || pollTimer !== undefined) return;
      setWsStatus("polling_sync");
      const pollTick = async () => {
        if (unmounted) return;
        const ok = await syncEventsSinceCursor();
        setWsStatus(ok ? "polling_sync" : "offline");
        if (!unmounted) {
          pollTimer = window.setTimeout(pollTick, 4000);
        }
      };
      pollTimer = window.setTimeout(pollTick, 2500);
    };

    if (serverlessFallbackOnly) {
      startDurablePollingFallback();
      return () => {
        unmounted = true;
        if (pollTimer !== undefined) window.clearTimeout(pollTimer);
      };
    }

    const wsUrl = resolveWsUrl();
    const connect = () => {
      if (unmounted) return;
      try {
        ws = new WebSocket(wsUrl);
        ws.onopen = () => {
          const hadPriorFailures = attempt > 0;
          attempt = 0;
          setWsStatus("connected");
          setLastUpdatedAt(new Date().toISOString());
          if (pollTimer !== undefined) {
            window.clearTimeout(pollTimer);
            pollTimer = undefined;
          }
          if (hadPriorFailures) {
            void syncEventsSinceCursor();
          }
        };
        ws.onclose = () => {
          if (unmounted) return;
          attempt += 1;
          if (attempt >= 2) {
            startDurablePollingFallback();
            return;
          }
          setWsStatus("reconnecting");
          const delayMs = Math.min(8000, 1000 * Math.pow(2, attempt));
          reconnectTimer = window.setTimeout(connect, delayMs);
        };
        ws.onerror = () => {
          if (!unmounted && attempt < 2) setWsStatus("reconnecting");
        };
        ws.onmessage = (evt) => {
          setLastUpdatedAt(new Date().toISOString());
          try {
            const msg = JSON.parse(evt.data);
            const eventType = String(msg?.type || "");
            if (eventType === "demo_reset" && msg?.payload?.incident_id) {
              setActiveIncidentId(Number(msg.payload.incident_id));
              setLiveAnnouncement("Demonstration scenario reset and initial logistics plan generated.");
            } else if (eventType) {
              setLiveAnnouncement(`Operational update: ${eventType.replace(/_/g, " ")}.`);
            }
          } catch {
            // ignore non-json keepalive
          }
          invalidateOperationalViews();
        };
      } catch {
        startDurablePollingFallback();
      }
    };

    const connectTimer = window.setTimeout(connect, 40);
    return () => {
      unmounted = true;
      window.clearTimeout(connectTimer);
      if (reconnectTimer !== undefined) window.clearTimeout(reconnectTimer);
      if (pollTimer !== undefined) window.clearTimeout(pollTimer);
      ws?.close();
    };
  }, [realtimeMode, invalidateOperationalViews, syncEventsSinceCursor]);

  const activeIncident = incidents.find((i) => i.id === selectedId) ?? null;

  return (
    <OperationalContext.Provider
      value={{
        incidents,
        incidentsLoading: incidentsQuery.isLoading,
        activeIncidentId: activeIncident?.id ?? selectedId,
        activeIncident,
        setActiveIncidentId,
        wsStatus,
        lastUpdatedAt,
        liveAnnouncement,
        announce: setLiveAnnouncement,
        authSession: authQuery.data ?? null,
        loginWithCredentials,
        logoutSession,
      }}
    >
      {children}
    </OperationalContext.Provider>
  );
};

export function useOperationalContext(): OperationalContextValue {
  const ctx = useContext(OperationalContext);
  if (!ctx) {
    throw new Error("useOperationalContext must be used inside OperationalProvider");
  }
  return ctx;
}
