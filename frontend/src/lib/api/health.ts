import { z } from "zod";

/**
 * Shape of the backend's GET /health response. Only `status` is required;
 * any additional fields the backend reports are preserved and displayed.
 */
export const backendHealthSchema = z
  .object({
    status: z.string(),
    service: z.string().optional(),
    version: z.string().optional(),
    timestamp: z.string().optional(),
  })
  .passthrough();

export type BackendHealth = z.infer<typeof backendHealthSchema>;

/** What the Control Center's own /api/health route returns to the browser. */
export type HealthCheckResult =
  | {
      reachable: true;
      healthy: boolean;
      latencyMs: number;
      checkedAt: string;
      backend: BackendHealth;
    }
  | {
      reachable: false;
      healthy: false;
      latencyMs: number | null;
      checkedAt: string;
      error: string;
    };

const HEALTHY_STATUSES = new Set(["ok", "healthy", "pass", "up"]);

export function isHealthyStatus(status: string): boolean {
  return HEALTHY_STATUSES.has(status.trim().toLowerCase());
}

type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

/**
 * Calls the backend health endpoint and normalises every outcome (success,
 * HTTP error, invalid payload, timeout, network failure) into a result object.
 * It never throws.
 */
export async function checkBackendHealth(
  apiUrl: string,
  {
    fetchImpl = fetch,
    timeoutMs = 5000,
    now = () => Date.now(),
  }: { fetchImpl?: FetchLike; timeoutMs?: number; now?: () => number } = {},
): Promise<HealthCheckResult> {
  const started = now();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const elapsed = () => Math.max(0, Math.round(now() - started));
  const checkedAt = () => new Date(now()).toISOString();

  try {
    const res = await fetchImpl(`${apiUrl}/health`, {
      cache: "no-store",
      headers: { Accept: "application/json" },
      signal: controller.signal,
    });
    const latencyMs = elapsed();

    if (!res.ok) {
      // Release the connection instead of leaving an unread body open.
      await res.body?.cancel().catch(() => {});
      return {
        reachable: false,
        healthy: false,
        latencyMs,
        checkedAt: checkedAt(),
        error: `Backend responded with HTTP ${res.status}`,
      };
    }

    let body: unknown;
    try {
      body = await res.json();
    } catch (err) {
      // A body that stalls past the timeout is a timeout, not bad JSON.
      if (controller.signal.aborted) throw err;
      return {
        reachable: false,
        healthy: false,
        latencyMs,
        checkedAt: checkedAt(),
        error: "Backend returned a non-JSON response",
      };
    }

    const parsed = backendHealthSchema.safeParse(body);
    if (!parsed.success) {
      return {
        reachable: false,
        healthy: false,
        latencyMs,
        checkedAt: checkedAt(),
        error: "Backend health payload is missing a string `status` field",
      };
    }

    return {
      reachable: true,
      healthy: isHealthyStatus(parsed.data.status),
      latencyMs,
      checkedAt: checkedAt(),
      backend: parsed.data,
    };
  } catch (err) {
    const aborted = err instanceof Error && err.name === "AbortError";
    return {
      reachable: false,
      healthy: false,
      latencyMs: null,
      checkedAt: checkedAt(),
      error: aborted
        ? `Backend did not respond within ${timeoutMs} ms`
        : "Backend unreachable",
    };
  } finally {
    clearTimeout(timer);
  }
}
