import { describe, expect, it } from "vitest";
import { getApiUrl } from "./config";

describe("getApiUrl", () => {
  it("defaults to the local backend", () => {
    expect(getApiUrl({} as NodeJS.ProcessEnv)).toBe("http://localhost:8000");
  });

  it("prefers API_URL over NEXT_PUBLIC_API_URL and strips trailing slashes", () => {
    const env = { API_URL: "http://backend:8000/", NEXT_PUBLIC_API_URL: "http://x" };
    expect(getApiUrl(env as unknown as NodeJS.ProcessEnv)).toBe("http://backend:8000");
  });

  it("falls back to NEXT_PUBLIC_API_URL", () => {
    const env = { NEXT_PUBLIC_API_URL: "http://api.local" };
    expect(getApiUrl(env as unknown as NodeJS.ProcessEnv)).toBe("http://api.local");
  });
});
