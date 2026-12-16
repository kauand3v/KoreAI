"use client";

import { BackendHealthCard } from "./backend-health-card";
import { useBackendHealth } from "./use-backend-health";

export function StatusOverview() {
  const { result, loading, refresh } = useBackendHealth();
  return <BackendHealthCard result={result} loading={loading} onRefresh={refresh} />;
}
