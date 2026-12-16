"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { HealthCheckResult } from "@/lib/api/health";

export const HEALTH_POLL_INTERVAL_MS = 15_000;
/** Longer than the server-side backend timeout (5 s) so that one reports first. */
export const HEALTH_REQUEST_TIMEOUT_MS = 10_000;

type State = {
  result: HealthCheckResult | null;
  loading: boolean;
};

function failure(error: string): HealthCheckResult {
  return {
    reachable: false,
    healthy: false,
    latencyMs: null,
    checkedAt: new Date().toISOString(),
    error,
  };
}

/**
 * Polls the Control Center's /api/health route. Each new check aborts the
 * previous one, so a slow, superseded response can never overwrite a newer
 * result, and every check is bounded by a timeout.
 */
export function useBackendHealth(
  intervalMs = HEALTH_POLL_INTERVAL_MS,
  timeoutMs = HEALTH_REQUEST_TIMEOUT_MS,
) {
  const [state, setState] = useState<State>({ result: null, loading: true });
  const inFlight = useRef<AbortController | null>(null);

  const refresh = useCallback(async () => {
    inFlight.current?.abort();
    const controller = new AbortController();
    inFlight.current = controller;
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);

    setState((s) => ({ ...s, loading: true }));
    let result: HealthCheckResult;
    try {
      const res = await fetch("/api/health", {
        cache: "no-store",
        signal: controller.signal,
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      result = (await res.json()) as HealthCheckResult;
    } catch {
      result = timedOut
        ? failure(`Health check did not complete within ${timeoutMs} ms`)
        : failure("Control Center server could not run the health check");
    } finally {
      clearTimeout(timer);
    }

    // Superseded by a newer check, or the component unmounted.
    if (inFlight.current !== controller || (controller.signal.aborted && !timedOut)) return;
    inFlight.current = null;
    setState({ result, loading: false });
  }, [timeoutMs]);

  useEffect(() => {
    void refresh();
    const id = setInterval(() => void refresh(), intervalMs);
    return () => {
      clearInterval(id);
      inFlight.current?.abort();
      inFlight.current = null;
    };
  }, [refresh, intervalMs]);

  return { ...state, refresh };
}
