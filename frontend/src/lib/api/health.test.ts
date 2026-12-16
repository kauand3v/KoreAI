import { describe, expect, it, vi } from "vitest";
import { checkBackendHealth, isHealthyStatus } from "./health";

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

describe("isHealthyStatus", () => {
  it.each(["ok", "OK", " healthy ", "pass", "up"])("treats %s as healthy", (s) => {
    expect(isHealthyStatus(s)).toBe(true);
  });
  it.each(["degraded", "error", ""])("treats %s as unhealthy", (s) => {
    expect(isHealthyStatus(s)).toBe(false);
  });
});

describe("checkBackendHealth", () => {
  it("calls GET {apiUrl}/health and returns a healthy result", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(
      jsonResponse({ status: "ok", version: "0.1.0", extra: 1 }),
    );
    const result = await checkBackendHealth("http://api", { fetchImpl });

    expect(fetchImpl).toHaveBeenCalledWith("http://api/health", expect.any(Object));
    expect(result.reachable).toBe(true);
    expect(result.healthy).toBe(true);
    if (result.reachable) {
      expect(result.backend.version).toBe("0.1.0");
      expect(result.backend.extra).toBe(1);
    }
  });

  it("reports a reachable but unhealthy backend", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse({ status: "degraded" }));
    const result = await checkBackendHealth("http://api", { fetchImpl });
    expect(result).toMatchObject({ reachable: true, healthy: false });
  });

  it("reports HTTP errors", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse({}, 503));
    const result = await checkBackendHealth("http://api", { fetchImpl });
    expect(result).toMatchObject({ reachable: false, error: "Backend responded with HTTP 503" });
  });

  it("rejects payloads without a status field", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse({ healthy: true }));
    const result = await checkBackendHealth("http://api", { fetchImpl });
    expect(result.reachable).toBe(false);
  });

  it("rejects non-JSON responses", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(new Response("<html>", { status: 200 }));
    const result = await checkBackendHealth("http://api", { fetchImpl });
    expect(result).toMatchObject({ reachable: false, error: "Backend returned a non-JSON response" });
  });

  it("reports network failures without leaking the backend URL", async () => {
    const fetchImpl = vi.fn().mockRejectedValue(new TypeError("fetch failed"));
    const result = await checkBackendHealth("http://secret-host:8000", { fetchImpl });
    expect(result).toMatchObject({ reachable: false, latencyMs: null, error: "Backend unreachable" });
  });

  it("times out slow backends", async () => {
    const fetchImpl = vi.fn(
      (_url: string, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            const err = new Error("aborted");
            err.name = "AbortError";
            reject(err);
          });
        }),
    );
    const result = await checkBackendHealth("http://api", { fetchImpl, timeoutMs: 10 });
    expect(result).toMatchObject({
      reachable: false,
      error: "Backend did not respond within 10 ms",
    });
  });

  it("cancels the body of an HTTP error response", async () => {
    const cancel = vi.fn().mockResolvedValue(undefined);
    const res = jsonResponse({}, 500);
    Object.defineProperty(res, "body", { value: { cancel } });
    const result = await checkBackendHealth("http://api", { fetchImpl: vi.fn().mockResolvedValue(res) });
    expect(cancel).toHaveBeenCalledOnce();
    expect(result).toMatchObject({ reachable: false, error: "Backend responded with HTTP 500" });
  });

  it("reports a body that stalls past the timeout as a timeout", async () => {
    const fetchImpl = vi.fn(async (_url: string, init?: RequestInit) => {
      const body = new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode('{"status":'));
          init?.signal?.addEventListener("abort", () => {
            const err = new Error("aborted");
            err.name = "AbortError";
            controller.error(err);
          });
        },
      });
      return new Response(body, { status: 200 });
    });
    const result = await checkBackendHealth("http://api", { fetchImpl, timeoutMs: 20 });
    expect(result).toMatchObject({ reachable: false, error: "Backend did not respond within 20 ms" });
  });
});
