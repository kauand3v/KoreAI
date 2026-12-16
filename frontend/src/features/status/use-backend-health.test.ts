import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { HealthCheckResult } from "@/lib/api/health";
import { useBackendHealth } from "./use-backend-health";

const ok = (version: string): HealthCheckResult => ({
  reachable: true,
  healthy: true,
  latencyMs: 1,
  checkedAt: "2026-01-01T00:00:00.000Z",
  backend: { status: "ok", version },
});

/** fetch stub whose responses are resolved manually, honouring abort signals. */
function controllableFetch() {
  const pending: Array<(body: HealthCheckResult) => void> = [];
  const fn = vi.fn(
    (_url: string, init?: RequestInit) =>
      new Promise<Response>((resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          const err = new Error("aborted");
          err.name = "AbortError";
          reject(err);
        });
        pending.push((body) => resolve(new Response(JSON.stringify(body))));
      }),
  );
  return { fn, pending };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("useBackendHealth", () => {
  it("ignores a superseded request that resolves after a newer one", async () => {
    const { fn, pending } = controllableFetch();
    vi.stubGlobal("fetch", fn);
    const { result } = renderHook(() => useBackendHealth(60_000));

    await waitFor(() => expect(fn).toHaveBeenCalledTimes(1));
    act(() => void result.current.refresh());
    await waitFor(() => expect(fn).toHaveBeenCalledTimes(2));

    await act(async () => pending[1](ok("new")));
    await act(async () => pending[0](ok("old")));

    await waitFor(() => expect(result.current.loading).toBe(false));
    const r = result.current.result;
    expect(r?.reachable && r.backend.version).toBe("new");
  });

  it("fails cleanly when /api/health stalls past the timeout", async () => {
    const { fn } = controllableFetch();
    vi.stubGlobal("fetch", fn);
    const { result } = renderHook(() => useBackendHealth(60_000, 20));

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.result).toMatchObject({
      reachable: false,
      error: "Health check did not complete within 20 ms",
    });
  });
});
