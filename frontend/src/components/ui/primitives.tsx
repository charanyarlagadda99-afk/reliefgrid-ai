import React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { AlertCircle, AlertTriangle, CheckCircle2, Inbox, Info, Loader2, OctagonAlert } from "lucide-react";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 rounded-[var(--rg-radius-md)] text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--rg-accent-primary)] disabled:pointer-events-none disabled:opacity-50 cursor-pointer",
  {
    variants: {
      variant: {
        primary: "bg-[var(--rg-accent-primary)] text-[var(--rg-text-inverse)] hover:bg-[var(--rg-accent-primary-hover)] px-3.5 py-2",
        secondary:
          "border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] text-[var(--rg-text-primary)] hover:bg-[var(--rg-bg-subtle)] px-3.5 py-2",
        danger: "bg-[var(--rg-status-critical)] text-white hover:opacity-90 px-3.5 py-2",
        ghost: "text-[var(--rg-text-secondary)] hover:bg-[var(--rg-bg-subtle)] px-2.5 py-1.5",
      },
      size: {
        sm: "text-xs px-2.5 py-1.5",
        md: "text-sm px-3.5 py-2",
      },
    },
    defaultVariants: {
      variant: "primary",
      size: "md",
    },
  }
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {}

export const Button: React.FC<ButtonProps> = ({ className, variant, size, ...props }) => (
  <button className={cn(buttonVariants({ variant, size }), className)} {...props} />
);

export const Card: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({ className, ...props }) => (
  <div
    className={cn(
      "rounded-[var(--rg-radius-lg)] border border-[var(--rg-border-default)] bg-[var(--rg-bg-surface)] p-4",
      className
    )}
    {...props}
  />
);

export const CardHeader: React.FC<{ title: string; subtitle?: string; action?: React.ReactNode }> = ({
  title,
  subtitle,
  action,
}) => (
  <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
    <div>
      <h2 className="text-[15px] font-semibold text-[var(--rg-text-primary)]">{title}</h2>
      {subtitle && <p className="text-xs text-[var(--rg-text-secondary)]">{subtitle}</p>}
    </div>
    {action}
  </div>
);

type Tone = "ok" | "warn" | "critical" | "info" | "neutral";

const TONE_MAP: Record<Tone, string> = {
  ok: "bg-[var(--rg-status-ok-bg)] text-[var(--rg-status-ok)] border border-[#D4E2DA]",
  warn: "bg-[var(--rg-status-warn-bg)] text-[var(--rg-status-warn)] border border-[#EADBC4]",
  critical: "bg-[var(--rg-status-critical-bg)] text-[var(--rg-status-critical)] border border-[#EAD0CC]",
  info: "bg-[var(--rg-status-info-bg)] text-[var(--rg-status-info)] border border-[#D2DDE4]",
  neutral: "bg-[var(--rg-status-neutral-bg)] text-[var(--rg-status-neutral)] border border-[var(--rg-border-default)]",
};

export function inferStatusTone(status: string): Tone {
  const s = status.toLowerCase();
  if (
    ["delivered", "fulfilled", "available", "completed", "passed", "ok", "clear_no_known_hazard", "live_external", "open", "resolved"].includes(
      s
    )
  ) {
    return "ok";
  }
  if (["closed_confirmed", "fault", "critical", "failed", "unmet", "cut_off", "unavailable"].includes(s)) {
    return "critical";
  }
  if (
    [
      "replanning_required",
      "delayed",
      "partially_allocated",
      "partially_delivered",
      "fallback_completed",
      "moderate",
      "high",
      "caution_reported",
      "unknown_unverified",
      "restricted",
      "critical_access",
      "unresolved",
    ].includes(s)
  ) {
    return "warn";
  }
  if (
    ["dispatched", "en_route", "rerouted", "assigned", "active_response", "in_transit", "reserved", "mobilised", "prioritised"].includes(
      s
    )
  ) {
    return "info";
  }
  return "neutral";
}

const TONE_ICON: Record<Tone, React.ReactNode> = {
  ok: <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />,
  warn: <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />,
  critical: <OctagonAlert className="h-3 w-3 shrink-0" aria-hidden="true" />,
  info: <Info className="h-3 w-3 shrink-0" aria-hidden="true" />,
  neutral: null,
};

export const StatusBadge: React.FC<{ status: string; tone?: Tone; className?: string }> = ({
  status,
  tone,
  className,
}) => {
  const resolved = tone ?? inferStatusTone(status);
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium whitespace-nowrap",
        TONE_MAP[resolved],
        className
      )}
    >
      {TONE_ICON[resolved]}
      <span>{status.replace(/_/g, " ")}</span>
    </span>
  );
};

export const ProvenanceTag: React.FC<{ source: string; verification?: string }> = ({ source, verification }) => (
  <span className="inline-flex items-center gap-1 rounded border border-[var(--rg-border-default)] bg-[var(--rg-bg-subtle)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--rg-text-secondary)]">
    <span>{source}</span>
    {verification && <span className="text-[var(--rg-text-secondary)]">· {verification}</span>}
  </span>
);

export const MetricCard: React.FC<{
  label: string;
  value: string | number;
  detail?: string;
  tone?: Tone;
}> = ({ label, value, detail, tone = "neutral" }) => (
  <Card className="p-3.5">
    <div className="flex items-center justify-between gap-2">
      <span className="text-[11px] font-semibold uppercase tracking-wide text-[var(--rg-text-muted)]">{label}</span>
      {tone !== "neutral" && <StatusBadge status={tone === "ok" ? "nominal" : tone} tone={tone} />}
    </div>
    <div className="mt-1 text-xl font-semibold text-[var(--rg-text-primary)] tabular-nums">{value}</div>
    {detail && <div className="mt-1 text-xs text-[var(--rg-text-secondary)]">{detail}</div>}
  </Card>
);

export const StatePanel: React.FC<{
  loading?: boolean;
  error?: Error | string | null;
  empty?: boolean;
  emptyMessage?: string;
  children: React.ReactNode;
}> = ({ loading, error, empty, emptyMessage = "No operational records found.", children }) => {
  if (loading) {
    return (
      <div className="flex items-center justify-center gap-2 rounded-[var(--rg-radius-lg)] border border-[var(--rg-border-default)] bg-[var(--rg-bg-surface)] p-8 text-sm text-[var(--rg-text-secondary)]">
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>Loading operational state…</span>
      </div>
    );
  }
  if (error) {
    const msg = typeof error === "string" ? error : error.message;
    return (
      <div
        role="alert"
        className="flex items-start gap-2 rounded-[var(--rg-radius-lg)] border border-[var(--rg-status-critical)] bg-[var(--rg-status-critical-bg)] p-4 text-sm text-[var(--rg-status-critical)]"
      >
        <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
        <div>
          <div className="font-semibold">Operational request error</div>
          <div className="mt-0.5">{msg}</div>
        </div>
      </div>
    );
  }
  if (empty) {
    return (
      <div className="flex flex-col items-center justify-center gap-2 rounded-[var(--rg-radius-lg)] border border-dashed border-[var(--rg-border-strong)] bg-[var(--rg-bg-surface)] p-8 text-center text-sm text-[var(--rg-text-muted)]">
        <Inbox className="h-6 w-6" />
        <span>{emptyMessage}</span>
      </div>
    );
  }
  return <>{children}</>;
};
