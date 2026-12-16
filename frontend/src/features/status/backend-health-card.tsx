"use client";

import type { HealthCheckResult } from "@/lib/api/health";
import { cn } from "@/lib/utils";

type Props = {
  result: HealthCheckResult | null;
  loading: boolean;
  onRefresh: () => void;
};

const KNOWN_FIELDS = new Set(["status", "service", "version", "environment", "timestamp"]);

function statusView(result: HealthCheckResult | null) {
  if (!result) return { label: "Checking…", dot: "bg-zinc-500" };
  if (!result.reachable) return { label: "Unreachable", dot: "bg-red-500" };
  if (!result.healthy) return { label: "Degraded", dot: "bg-amber-500" };
  return { label: "Healthy", dot: "bg-emerald-500" };
}

function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export function BackendHealthCard({ result, loading, onRefresh }: Props) {
  const view = statusView(result);
  const rows: Array<[string, string]> = [];

  if (result?.reachable) {
    const b = result.backend;
    rows.push(["Reported status", b.status]);
    if (b.service) rows.push(["Service", b.service]);
    if (b.version) rows.push(["Version", b.version]);
    if (typeof b.environment === "string") rows.push(["Environment", b.environment]);
    if (b.timestamp) rows.push(["Backend time", b.timestamp]);
    for (const [key, value] of Object.entries(b)) {
      if (!KNOWN_FIELDS.has(key)) rows.push([key, formatValue(value)]);
    }
  }
  if (result) {
    rows.push([
      "Latency",
      result.latencyMs === null ? "—" : `${result.latencyMs} ms`,
    ]);
    rows.push(["Last checked", new Date(result.checkedAt).toLocaleTimeString()]);
  }

  return (
    <section
      aria-labelledby="backend-health-title"
      className="rounded-lg border border-zinc-800 bg-zinc-900/50 p-5"
    >
      <div className="flex items-start justify-between gap-4">
        <div>
          <h3 id="backend-health-title" className="text-sm font-medium text-zinc-400">
            Backend API
          </h3>
          <p className="mt-2 flex items-center gap-2 text-lg font-semibold">
            <span aria-hidden className={cn("h-2.5 w-2.5 rounded-full", view.dot)} />
            <span data-testid="backend-status">{view.label}</span>
          </p>
        </div>
        <button
          type="button"
          onClick={onRefresh}
          disabled={loading}
          className="rounded-md border border-zinc-700 px-3 py-1.5 text-sm text-zinc-200 transition-colors hover:bg-zinc-800 disabled:opacity-50"
        >
          {loading ? "Checking…" : "Refresh"}
        </button>
      </div>

      {result && !result.reachable && (
        <p role="alert" className="mt-3 text-sm text-red-400">
          {result.error}
        </p>
      )}

      {rows.length > 0 && (
        <dl className="mt-4 grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
          {rows.map(([label, value]) => (
            <div key={label} className="flex justify-between gap-4 border-b border-zinc-800/60 py-1">
              <dt className="text-zinc-500">{label}</dt>
              <dd className="truncate text-zinc-200">{value}</dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}
