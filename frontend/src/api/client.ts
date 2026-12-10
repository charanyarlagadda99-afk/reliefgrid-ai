export type * from "./types.ts";

const VITE_ENV = (import.meta as { env?: Record<string, string | undefined> }).env ?? {};
const API_BASE = (VITE_ENV.VITE_API_BASE_URL || "").replace(/\/+$/, "");

let _csrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  _csrfToken = token && token.trim() ? token.trim() : null;
}

export function getCsrfToken(): string | null {
  return _csrfToken;
}

export function resolveWsUrl(): string {
  const explicit = VITE_ENV.VITE_WS_BASE_URL || VITE_ENV.VITE_WS_URL;
  if (explicit) return explicit;
  if (API_BASE && /^https?:\/\//.test(API_BASE)) {
    return `${API_BASE.replace(/^http/, "ws")}/ws/operations`;
  }
  if (typeof window !== "undefined") {
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${protocol}//${window.location.host}/ws/operations`;
  }
  return "ws://127.0.0.1:8000/ws/operations";
}

export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method || "GET").toUpperCase();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((init?.headers as Record<string, string> | undefined) ?? {}),
  };
  if (_csrfToken && method !== "GET" && method !== "HEAD" && method !== "OPTIONS" && !headers["X-CSRF-Token"]) {
    headers["X-CSRF-Token"] = _csrfToken;
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: init?.credentials ?? "include",
    headers,
  });
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      detail = body.detail || JSON.stringify(body);
    } catch {
      // ignore non-json body
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}
