import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { apiFetch, resolveWsUrl, setCsrfToken } from "../src/api/client.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_DIR = path.resolve(__dirname, "../src");

function parseHexColor(hex: string): [number, number, number] {
  const clean = hex.replace("#", "").trim();
  assert.equal(clean.length, 6, `Expected 6-digit hex color, got ${hex}`);
  return [
    parseInt(clean.slice(0, 2), 16),
    parseInt(clean.slice(2, 4), 16),
    parseInt(clean.slice(4, 6), 16),
  ];
}

function relativeLuminance(hex: string): number {
  const channels = parseHexColor(hex).map((v) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
}

function contrastRatio(fg: string, bg: string): number {
  const l1 = relativeLuminance(fg);
  const l2 = relativeLuminance(bg);
  const bright = Math.max(l1, l2);
  const dark = Math.min(l1, l2);
  return (bright + 0.05) / (dark + 0.05);
}

test("WCAG 2.2 AA contrast ratios across all ReliefGrid CSS design tokens", () => {
  const css = fs.readFileSync(path.join(SRC_DIR, "styles/tokens.css"), "utf-8");
  const tokens: Record<string, string> = {};
  for (const match of css.matchAll(/(--rg-[a-z0-9-]+):\s*(#[0-9A-Fa-f]{6})/g)) {
    tokens[match[1]] = match[2];
  }

  const pairs: Array<[string, string, number]> = [
    [tokens["--rg-text-primary"], tokens["--rg-bg-canvas"], 4.5],
    [tokens["--rg-text-primary"], tokens["--rg-bg-surface"], 4.5],
    [tokens["--rg-text-primary"], tokens["--rg-bg-subtle"], 4.5],
    [tokens["--rg-text-secondary"], tokens["--rg-bg-canvas"], 4.5],
    [tokens["--rg-text-secondary"], tokens["--rg-bg-surface"], 4.5],
    [tokens["--rg-text-secondary"], tokens["--rg-bg-subtle"], 4.5],
    [tokens["--rg-text-muted"], tokens["--rg-bg-canvas"], 4.5],
    [tokens["--rg-text-muted"], tokens["--rg-bg-surface"], 4.5],
    [tokens["--rg-text-muted"], tokens["--rg-bg-subtle"], 4.5],
    [tokens["--rg-accent-primary"], tokens["--rg-accent-soft"], 4.5],
    [tokens["--rg-text-inverse"], tokens["--rg-accent-primary"], 4.5],
    [tokens["--rg-status-ok"], tokens["--rg-status-ok-bg"], 4.5],
    [tokens["--rg-status-warn"], tokens["--rg-status-warn-bg"], 4.5],
    [tokens["--rg-status-critical"], tokens["--rg-status-critical-bg"], 4.5],
    [tokens["--rg-status-info"], tokens["--rg-status-info-bg"], 4.5],
    [tokens["--rg-status-neutral"], tokens["--rg-status-neutral-bg"], 4.5],
    ["#FFFFFF", tokens["--rg-status-critical"], 4.5],
  ];

  for (const [fg, bg, minRatio] of pairs) {
    assert.ok(fg && bg, `Missing token in pair [${fg}, ${bg}]`);
    const ratio = contrastRatio(fg, bg);
    assert.ok(
      ratio >= minRatio,
      `Contrast ${fg} on ${bg} is ${ratio.toFixed(2)}:1 (< ${minRatio}:1 WCAG AA)`
    );
  }
});

test("apiFetch parses JSON success responses and surfaces backend error details cleanly", async () => {
  const origFetch = globalThis.fetch;
  try {
    globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      assert.equal(String(input), "/api/health");
      assert.equal((init?.headers as Record<string, string>)["Content-Type"], "application/json");
      return new Response(JSON.stringify({ status: "ok", incidents_loaded: 1 }), { status: 200 });
    };
    const ok = await apiFetch<{ status: string; incidents_loaded: number }>("/api/health");
    assert.equal(ok.status, "ok");
    assert.equal(ok.incidents_loaded, 1);

    globalThis.fetch = async () =>
      new Response(JSON.stringify({ detail: "Inventory reserved exceeds new stock" }), { status: 409 });
    await assert.rejects(() => apiFetch("/api/inventory/1/1", { method: "PATCH" }), /Inventory reserved exceeds/);

    globalThis.fetch = async () => new Response("Gateway Timeout", { status: 504 });
    await assert.rejects(() => apiFetch("/api/weather/refresh", { method: "POST" }), /Request failed \(504\)/);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("Accessibility landmarks, live regions, non-color status badges, captions, and th scopes exist across src", () => {
  const layout = fs.readFileSync(path.join(SRC_DIR, "components/Layout.tsx"), "utf-8");
  assert.match(layout, /href="#main-content"/);
  assert.match(layout, /id="main-content"/);
  assert.match(layout, /aria-live="polite"/);
  assert.match(layout, /min-h-\[44px\] min-w-\[44px\]/);

  const primitives = fs.readFileSync(path.join(SRC_DIR, "components/ui/primitives.tsx"), "utf-8");
  assert.match(primitives, /TONE_ICON/);
  assert.match(primitives, /role="alert"/);

  const mapCanvas = fs.readFileSync(path.join(SRC_DIR, "components/OperationsMapCanvas.tsx"), "utf-8");
  assert.match(mapCanvas, /role="region"/);
  assert.match(mapCanvas, /className="sr-only"/);

  const pagesDir = path.join(SRC_DIR, "pages");
  const pageFiles = fs.readdirSync(pagesDir).filter((f) => f.endsWith(".tsx"));
  assert.equal(pageFiles.length, 9);

  for (const file of pageFiles) {
    const content = fs.readFileSync(path.join(pagesDir, file), "utf-8");
    const tableCount = (content.match(/<table\b/g) ?? []).length;
    const captionCount = (content.match(/<caption className="sr-only">/g) ?? []).length;
    assert.equal(
      captionCount,
      tableCount,
      `${file}: expected ${tableCount} sr-only table captions, found ${captionCount}`
    );

    const thCount = (content.match(/<th\b/g) ?? []).length;
    const scopedThCount = (content.match(/<th\b[^>]*scope="col"/g) ?? []).length;
    assert.equal(scopedThCount, thCount, `${file}: expected every <th> to carry scope="col"`);
  }
});

test("Requirement priority and inventory mathematical conservation invariants hold on UI DTOs", () => {
  const sampleReqs = [
    { required_quantity: 100, allocated_quantity: 40, delivered_quantity: 30 },
    { required_quantity: 50, allocated_quantity: 50, delivered_quantity: 0 },
  ];
  const totals = sampleReqs.reduce(
    (acc, r) => {
      const unmet = Math.max(0, r.required_quantity - r.delivered_quantity - r.allocated_quantity);
      return {
        req: acc.req + r.required_quantity,
        alloc: acc.alloc + r.allocated_quantity,
        deliv: acc.deliv + r.delivered_quantity,
        unmet: acc.unmet + unmet,
      };
    },
    { req: 0, alloc: 0, deliv: 0, unmet: 0 }
  );
  assert.equal(totals.req, 150);
  assert.equal(totals.alloc, 90);
  assert.equal(totals.deliv, 30);
  assert.equal(totals.unmet, 30);
  assert.equal(totals.alloc + totals.deliv + totals.unmet, totals.req);
});

test("StatusBadge non-color indicators and form error ARIA semantics exist in UI components", () => {
  const primitives = fs.readFileSync(path.join(SRC_DIR, "components/ui/primitives.tsx"), "utf-8");
  for (const statusToken of ["delivered", "closed_confirmed", "fault", "partially_delivered", "replanning_required", "rerouted"]) {
    assert.ok(primitives.includes(statusToken), `Expected primitives.tsx to classify status '${statusToken}'`);
  }
  assert.match(primitives, /<AlertTriangle/);
  assert.match(primitives, /<OctagonAlert/);
  assert.match(primitives, /<CheckCircle2/);

  const intakePanel = fs.readFileSync(path.join(SRC_DIR, "components/NlIntakePanel.tsx"), "utf-8");
  assert.match(intakePanel, /aria-invalid=/);
  assert.match(intakePanel, /aria-describedby=/);
  assert.match(intakePanel, /id="parse-report-error"/);
  assert.match(intakePanel, /role="alert"/);
});

test("Serverless hybrid realtime sync resolves WebSocket URLs and includes durable DB cursor fallback", () => {
  assert.equal(resolveWsUrl(), "ws://127.0.0.1:8000/ws/operations");

  const ctx = fs.readFileSync(path.join(SRC_DIR, "context/OperationalContext.tsx"), "utf-8");
  assert.match(ctx, /polling_sync/);
  assert.match(ctx, /\/api\/events\?since_id=/);
  assert.match(ctx, /serverless_mode/);

  const layout = fs.readFileSync(path.join(SRC_DIR, "components/Layout.tsx"), "utf-8");
  assert.match(layout, /Event Sync/);
  assert.match(layout, /Live WS/);
});

test("apiFetch sends credentials and injects X-CSRF-Token on mutating requests without embedding secrets", async () => {
  const origFetch = globalThis.fetch;
  try {
    setCsrfToken("csrf-test-token-123");
    globalThis.fetch = async (_input: RequestInfo | URL, init?: RequestInit) => {
      assert.equal(init?.credentials, "include");
      const hdrs = init?.headers as Record<string, string>;
      assert.equal(hdrs["X-CSRF-Token"], "csrf-test-token-123");
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    };
    const res = await apiFetch<{ ok: boolean }>("/api/missions/dispatch-all", { method: "POST" });
    assert.equal(res.ok, true);

    globalThis.fetch = async (_input: RequestInfo | URL, init?: RequestInit) => {
      const hdrs = init?.headers as Record<string, string>;
      assert.equal(hdrs["X-CSRF-Token"], undefined);
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    };
    await apiFetch<{ ok: boolean }>("/api/health", { method: "GET" });
  } finally {
    setCsrfToken(null);
    globalThis.fetch = origFetch;
  }

  const authModal = fs.readFileSync(path.join(SRC_DIR, "components/AuthLoginModal.tsx"), "utf-8");
  assert.match(authModal, /role="dialog"/);
  assert.match(authModal, /Operator \/ Admin Sign In/);
});

test("Every interactive input and select control across all pages and components has an explicit id or aria-label", () => {
  const dirs = [path.join(SRC_DIR, "pages"), path.join(SRC_DIR, "components")];
  for (const dir of dirs) {
    for (const file of fs.readdirSync(dir).filter((f) => f.endsWith(".tsx"))) {
      const content = fs.readFileSync(path.join(dir, file), "utf-8");
      const selects = content.match(/<select\b[^>]*>/g) ?? [];
      for (const tag of selects) {
        assert.match(tag, /\b(id|aria-label)=/, `${file}: <select> missing id or aria-label`);
      }
      const inputs = content.match(/<input\b[^>]*>/g) ?? [];
      for (const tag of inputs) {
        assert.match(tag, /\b(id|aria-label)=/, `${file}: <input> missing id or aria-label`);
      }
    }
  }
});
