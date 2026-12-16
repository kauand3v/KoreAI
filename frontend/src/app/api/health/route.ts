import { NextResponse } from "next/server";
import { checkBackendHealth } from "@/lib/api/health";
import { getApiUrl } from "@/lib/config";

export const dynamic = "force-dynamic";

/**
 * Server-side proxy for the backend health check. The browser only talks to
 * the Control Center, so the backend does not need CORS and its URL stays a
 * runtime server setting.
 */
export async function GET() {
  const result = await checkBackendHealth(getApiUrl());
  return NextResponse.json(result, {
    headers: { "Cache-Control": "no-store" },
  });
}
