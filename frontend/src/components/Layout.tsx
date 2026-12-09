import React, { useEffect, useRef, useState } from "react";
import { NavLink } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Bot,
  Boxes,
  FlaskConical,
  LayoutDashboard,
  Lock,
  LogOut,
  Map as MapIcon,
  Menu,
  RefreshCw,
  Scale,
  Truck,
  X,
} from "lucide-react";
import { apiFetch, HealthStatus } from "@/api/client";
import { ReliefGridLogo } from "@/components/ReliefGridLogo";
import { Button, StatusBadge } from "@/components/ui/primitives";
import { useOperationalContext } from "@/context/OperationalContext";
import { cn } from "@/lib/utils";

const NAV_GROUPS = [
  {
    label: "Operations",
    items: [
      { to: "/", label: "Command Centre", icon: LayoutDashboard },
      { to: "/map", label: "Live Map", icon: MapIcon },
      { to: "/incidents", label: "Incidents & Needs", icon: AlertTriangle },
    ],
  },
  {
    label: "Logistics",
    items: [
      { to: "/suppliers", label: "Supply Network", icon: Boxes },
      { to: "/allocations", label: "Allocation & Equity", icon: Scale },
      { to: "/fleet", label: "Fleet & Missions", icon: Truck },
    ],
  },
  {
    label: "Intelligence",
    items: [
      { to: "/agents", label: "Agent Trace", icon: Bot },
      { to: "/simulation", label: "Simulation Lab", icon: FlaskConical },
      { to: "/analytics", label: "Analytics", icon: BarChart3 },
    ],
  },
];

export const AppLayout: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [loginOpen, setLoginOpen] = useState(false);
  const [loginUsername, setLoginUsername] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [loginError, setLoginError] = useState<string | null>(null);
  const [loginPending, setLoginPending] = useState(false);
  const usernameInputRef = useRef<HTMLInputElement | null>(null);

  const queryClient = useQueryClient();
  const {
    incidents,
    activeIncidentId,
    setActiveIncidentId,
    wsStatus,
    lastUpdatedAt,
    liveAnnouncement,
    authSession,
    loginWithCredentials,
    logoutSession,
  } = useOperationalContext();

  const healthQuery = useQuery({
    queryKey: ["health"],
    queryFn: () => apiFetch<HealthStatus>("/api/health"),
    refetchInterval: 20000,
  });

  const resetMutation = useMutation({
    mutationFn: () => apiFetch("/api/demo/reset?auto_coordinate=true", { method: "POST" }),
    onSuccess: () => {
      queryClient.invalidateQueries();
    },
  });

  useEffect(() => {
    if (loginOpen) {
      usernameInputRef.current?.focus();
    }
  }, [loginOpen]);

  useEffect(() => {
    if (!loginOpen) return;
    const onKeyDown = (evt: KeyboardEvent) => {
      if (evt.key === "Escape") {
        setLoginOpen(false);
        document.getElementById("sign-in-trigger-btn")?.focus();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [loginOpen]);

  const handleLoginSubmit = async (evt: React.FormEvent) => {
    evt.preventDefault();
    setLoginError(null);
    setLoginPending(true);
    try {
      await loginWithCredentials(loginUsername.trim(), loginPassword);
      setLoginPassword("");
      setLoginOpen(false);
      document.getElementById("main-content")?.focus();
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setLoginPending(false);
    }
  };

  const isReadOnlyDeployment = Boolean(authSession?.read_only_mode);
  const authRequired = Boolean(authSession?.auth_required);
  const resetForbiddenByRole =
    isReadOnlyDeployment || (authRequired && authSession?.role !== "admin");

  const geminiInfo = healthQuery.data?.gemini;
  const formattedUpdated = lastUpdatedAt
    ? new Date(lastUpdatedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })
    : "Initial";

  return (
    <div className="min-h-screen flex bg-[var(--rg-bg-canvas)] text-[var(--rg-text-primary)]">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded focus:bg-[var(--rg-accent-primary)] focus:px-3 focus:py-2 focus:text-white"
      >
        Skip to operational workspace
      </a>

      {mobileNavOpen && (
        <div
          aria-hidden="true"
          className="fixed inset-0 z-20 bg-black/25 lg:hidden"
          onClick={() => setMobileNavOpen(false)}
        />
      )}

      {/* Refined 216px Warm-Neutral Sidebar */}
      <aside
        aria-label="Primary navigation"
        className={cn(
          "fixed inset-y-0 left-0 z-30 w-[216px] shrink-0 border-r border-[var(--rg-border-default)] bg-[var(--rg-bg-sidebar)] flex flex-col transition-transform lg:sticky lg:top-0 lg:h-screen lg:overflow-y-auto lg:translate-x-0",
          mobileNavOpen ? "translate-x-0" : "-translate-x-full"
        )}
      >
        <div className="flex items-center justify-between border-b border-[var(--rg-border-default)] px-3.5 py-3">
          <ReliefGridLogo />
          <button
            type="button"
            aria-label="Close navigation menu"
            className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded p-2 text-[var(--rg-text-secondary)] hover:bg-[var(--rg-bg-surface)] lg:hidden"
            onClick={() => setMobileNavOpen(false)}
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <nav className="flex-1 space-y-4 overflow-y-auto px-2.5 py-3">
          {NAV_GROUPS.map((group) => (
            <div key={group.label}>
              <div className="px-2.5 pb-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--rg-text-muted)]">
                {group.label}
              </div>
              <div className="space-y-0.5">
                {group.items.map(({ to, label, icon: Icon }) => (
                  <NavLink
                    key={to}
                    to={to}
                    end={to === "/"}
                    onClick={() => setMobileNavOpen(false)}
                    className={({ isActive }) =>
                      cn(
                        "flex items-center gap-2.5 rounded-[var(--rg-radius-md)] px-2.5 py-1.5 text-[13px] font-medium transition-colors focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]",
                        isActive
                          ? "bg-[var(--rg-accent-soft)] text-[var(--rg-accent-primary)] border-l-2 border-[var(--rg-accent-primary)]"
                          : "text-[var(--rg-text-secondary)] hover:bg-[var(--rg-bg-surface)] hover:text-[var(--rg-text-primary)]"
                      )
                    }
                  >
                    <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                    <span>{label}</span>
                  </NavLink>
                ))}
              </div>
            </div>
          ))}
        </nav>

        <div className="border-t border-[var(--rg-border-default)] p-3 text-xs space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-[var(--rg-text-muted)]">Sync</span>
            <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-[var(--rg-text-primary)]">
              <span
                className={cn(
                  "h-2 w-2 rounded-full",
                  wsStatus === "connected"
                    ? "bg-[var(--rg-status-ok)]"
                    : wsStatus === "polling_sync"
                      ? "bg-[var(--rg-status-info)]"
                      : wsStatus === "reconnecting"
                        ? "bg-[var(--rg-status-warn)]"
                        : "bg-[var(--rg-status-critical)]"
                )}
              />
              {wsStatus === "connected"
                ? "Live WS"
                : wsStatus === "polling_sync"
                  ? "Event Sync"
                  : wsStatus === "reconnecting"
                    ? "Syncing"
                    : "Offline"}
            </span>
          </div>
          <div className="flex items-center justify-between">
            <span className="text-[var(--rg-text-muted)]">AI Mode</span>
            <span className="font-mono text-[10px] text-[var(--rg-text-secondary)]">
              {geminiInfo?.configured ? geminiInfo.model : "Deterministic"}
            </span>
          </div>
          <Button
            variant="secondary"
            size="sm"
            className="w-full"
            onClick={() => resetMutation.mutate()}
            disabled={resetMutation.isPending || resetForbiddenByRole}
            title={resetForbiddenByRole ? "Administrator role required for demo reset" : undefined}
          >
            <RefreshCw className={cn("h-3.5 w-3.5", resetMutation.isPending && "animate-spin")} />
            Reset Demo
          </Button>
          {resetMutation.error && (
            <div className="text-[11px] text-[var(--rg-status-critical)]">{resetMutation.error.message}</div>
          )}
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 flex flex-col min-w-0">
        <header className="sticky top-0 z-20 flex flex-wrap items-center justify-between gap-2 border-b border-[var(--rg-border-default)] bg-[var(--rg-bg-surface)] px-4 min-h-[50px] py-1.5">
          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              aria-label="Open navigation menu"
              className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded p-2 text-[var(--rg-text-secondary)] hover:bg-[var(--rg-bg-subtle)] lg:hidden"
              onClick={() => setMobileNavOpen(true)}
            >
              <Menu className="h-4 w-4" aria-hidden="true" />
            </button>

            <div className="flex items-center gap-2">
              <label
                htmlFor="global-incident-select"
                className="whitespace-nowrap text-[11px] font-semibold uppercase tracking-wide text-[var(--rg-text-muted)]"
              >
                Active Incident
              </label>
              <select
                id="global-incident-select"
                aria-label="Select active operational incident"
                className="rounded-[var(--rg-radius-sm)] border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] px-2 py-1 text-xs font-medium text-[var(--rg-text-primary)] max-w-[185px] sm:max-w-[260px]"
                value={activeIncidentId ?? ""}
                onChange={(e) => {
                  const val = Number(e.target.value);
                  if (Number.isFinite(val) && val > 0) setActiveIncidentId(val);
                }}
              >
                {incidents.length === 0 ? (
                  <option value="">No active incidents</option>
                ) : (
                  incidents.map((inc) => (
                    <option key={inc.id} value={inc.id}>
                      {inc.incident_code} — {inc.name}
                    </option>
                  ))
                )}
              </select>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="inline-flex items-center gap-1.5 text-[11px] text-[var(--rg-text-secondary)]">
              <Activity className="h-3.5 w-3.5 text-[var(--rg-accent-primary)]" aria-hidden="true" />
              <span>Simulation Mode</span>
              <span className="text-[var(--rg-text-muted)] hidden sm:inline">· Updated {formattedUpdated}</span>
            </span>
            {geminiInfo && (
              <StatusBadge
                status={geminiInfo.configured ? `Gemini: ${geminiInfo.model}` : "Fallback Mode"}
                tone={geminiInfo.configured ? "ok" : "warn"}
              />
            )}
            {isReadOnlyDeployment ? (
              <StatusBadge status="Read-Only Mode" tone="warn" />
            ) : authSession?.authenticated ? (
              <div className="inline-flex items-center gap-1.5">
                <StatusBadge status={`Role: ${authSession.role}`} tone="info" />
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label="Sign out"
                  onClick={() => void logoutSession()}
                >
                  <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>Sign Out</span>
                </Button>
              </div>
            ) : (
              (authRequired || authSession?.session_login_enabled) && (
                <Button
                  id="sign-in-trigger-btn"
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => setLoginOpen(true)}
                >
                  <Lock className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>Sign In</span>
                </Button>
              )
            )}
          </div>
        </header>

        {loginOpen && (
          <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
            role="presentation"
          >
            <div
              role="dialog"
              aria-modal="true"
              aria-labelledby="auth-dialog-title"
              className="w-full max-w-sm rounded-[var(--rg-radius-lg)] border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] p-5 shadow-lg"
            >
              <div className="flex items-center justify-between border-b border-[var(--rg-border-default)] pb-3">
                <h2 id="auth-dialog-title" className="text-sm font-semibold text-[var(--rg-text-primary)]">
                  Operator / Admin Sign In
                </h2>
                <button
                  type="button"
                  aria-label="Close sign in dialog"
                  className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded p-2 text-[var(--rg-text-secondary)] hover:bg-[var(--rg-bg-subtle)]"
                  onClick={() => {
                    setLoginOpen(false);
                    document.getElementById("sign-in-trigger-btn")?.focus();
                  }}
                >
                  <X className="h-4 w-4" aria-hidden="true" />
                </button>
              </div>
              <form onSubmit={handleLoginSubmit} className="mt-4 space-y-3">
                <div>
                  <label htmlFor="auth-username" className="block text-xs font-medium text-[var(--rg-text-secondary)]">
                    Operator / Admin Username
                  </label>
                  <input
                    ref={usernameInputRef}
                    id="auth-username"
                    type="text"
                    required
                    autoComplete="username"
                    value={loginUsername}
                    onChange={(e) => setLoginUsername(e.target.value)}
                    placeholder="operator@reliefgrid.local"
                    className="mt-1 w-full rounded-[var(--rg-radius-sm)] border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] px-2.5 py-2 text-xs text-[var(--rg-text-primary)]"
                  />
                </div>
                <div>
                  <label htmlFor="auth-password" className="block text-xs font-medium text-[var(--rg-text-secondary)]">
                    Passphrase
                  </label>
                  <input
                    id="auth-password"
                    type="password"
                    required
                    autoComplete="current-password"
                    value={loginPassword}
                    onChange={(e) => setLoginPassword(e.target.value)}
                    className="mt-1 w-full rounded-[var(--rg-radius-sm)] border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] px-2.5 py-2 text-xs text-[var(--rg-text-primary)]"
                  />
                </div>
                {loginError && (
                  <div role="alert" className="rounded bg-[var(--rg-status-critical-bg)] px-2.5 py-2 text-xs text-[var(--rg-status-critical)]">
                    {loginError}
                  </div>
                )}
                <div className="flex justify-end gap-2 pt-1">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={() => {
                      setLoginOpen(false);
                      document.getElementById("sign-in-trigger-btn")?.focus();
                    }}
                  >
                    Cancel
                  </Button>
                  <Button type="submit" size="sm" disabled={loginPending}>
                    {loginPending ? "Signing In..." : "Sign In"}
                  </Button>
                </div>
              </form>
            </div>
          </div>
        )}

        <div role="status" aria-live="polite" aria-atomic="true" className="sr-only">
          {liveAnnouncement}
        </div>

        <main id="main-content" tabIndex={-1} className="flex-1 p-4 md:p-5 max-w-[1440px] w-full mx-auto">
          {children}
        </main>
      </div>
    </div>
  );
};
