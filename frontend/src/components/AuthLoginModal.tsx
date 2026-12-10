import React, { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { Button } from "@/components/ui/primitives";

interface AuthLoginModalProps {
  open: boolean;
  onClose: () => void;
  onAuthenticate: (username: string, password: string) => Promise<void>;
}

export const AuthLoginModal: React.FC<AuthLoginModalProps> = ({ open, onClose, onAuthenticate }) => {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const usernameInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (open) {
      usernameInputRef.current?.focus();
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (evt: KeyboardEvent) => {
      if (evt.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) {
    return null;
  }

  const handleSubmit = async (evt: React.FormEvent) => {
    evt.preventDefault();
    setErrorMsg(null);
    setPending(true);
    try {
      await onAuthenticate(username.trim(), password);
      setPassword("");
      onClose();
      document.getElementById("main-content")?.focus();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setPending(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="presentation">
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
            className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded p-2 text-[var(--rg-text-secondary)] hover:bg-[var(--rg-bg-subtle)] focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]"
            onClick={onClose}
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="mt-4 space-y-3">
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
              value={username}
              onChange={(e) => setUsername(e.target.value)}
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
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="mt-1 w-full rounded-[var(--rg-radius-sm)] border border-[var(--rg-border-strong)] bg-[var(--rg-bg-pure)] px-2.5 py-2 text-xs text-[var(--rg-text-primary)]"
            />
          </div>
          {errorMsg && (
            <div role="alert" className="rounded bg-[var(--rg-status-critical-bg)] px-2.5 py-2 text-xs text-[var(--rg-status-critical)]">
              {errorMsg}
            </div>
          )}
          <div className="flex justify-end gap-2 pt-1">
            <Button type="button" variant="secondary" size="sm" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" size="sm" disabled={pending}>
              {pending ? "Signing In..." : "Sign In"}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
};
