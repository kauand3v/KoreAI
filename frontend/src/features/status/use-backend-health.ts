"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { HealthCheckResult } from "@/lib/api/health";

export const HEALTH_POLL_INTERVAL_MS = 15_000;

type State = {
  result: HealthCheckResult | null;
  loading: boolean;
};

/** Polls the Control Center's /api/health route. */
export function useBackendHealth(intervalMs = HEALTH_POLL_INTERVAL_MS) {
  const [state, setState] = useState<State>({ result: null, loading: true });
  const mounted = useRef(true);

  const refresh = useCallback(async () => {
    setState((s) => ({ ...s, loading: true }));
    let result: HealthCheckResult;
    try {
      const res = await fetch("/api/health", { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      result = (await res.json()) as HealthCheckResult;
    } catch {
      result = {
        reachable: false,
        healthy: false,
        latencyMs: null,
        checkedAt: new Date().toISOString(),
        error: "Control Center server could not run the health check",
      };
    }
    if (mounted.current) setState({ result, loading: false });
  }, []);

  useEffect(() => {
    mounted.current = true;
    void refresh();
    const id = setInterval(() => void refresh(), intervalMs);
    return () => {
      mounted.current = false;
      clearInterval(id);
    };
  }, [refresh, intervalMs]);

  return { ...state, refresh };
}
