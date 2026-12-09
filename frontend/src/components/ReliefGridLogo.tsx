import React from "react";

export const ReliefGridLogo: React.FC<{ compact?: boolean }> = ({ compact = false }) => (
  <div className="inline-flex items-center gap-2.5 select-none">
    <svg
      width="26"
      height="26"
      viewBox="0 0 28 28"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      aria-hidden="true"
    >
      <rect width="28" height="28" rx="6" fill="#344F5B" />
      <path
        d="M7 20L13.5 9.5L21 17.5"
        stroke="#E6ECEC"
        strokeWidth="1.75"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M7 20L21 17.5"
        stroke="#607D88"
        strokeWidth="1.4"
        strokeDasharray="2.5 2.5"
        strokeLinecap="round"
      />
      <circle cx="7" cy="20" r="2.2" fill="#FCFBF7" />
      <circle cx="13.5" cy="9.5" r="2.3" fill="#B9864D" />
      <circle cx="21" cy="17.5" r="2.2" fill="#FCFBF7" />
    </svg>
    {!compact && (
      <div className="leading-tight">
        <div className="text-[15px] font-semibold tracking-tight text-[var(--rg-text-primary)]">
          ReliefGrid
        </div>
        <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--rg-text-muted)]">
          Logistics EOC
        </div>
      </div>
    )}
  </div>
);
