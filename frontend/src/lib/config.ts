const DEFAULT_API_URL = "http://localhost:8000";

/**
 * Base URL of the KoreAI backend. Read on the server at request time so the
 * same build works locally and inside Docker Compose.
 */
export function getApiUrl(env: NodeJS.ProcessEnv = process.env): string {
  const raw = env.API_URL || env.NEXT_PUBLIC_API_URL || DEFAULT_API_URL;
  return raw.replace(/\/+$/, "");
}
