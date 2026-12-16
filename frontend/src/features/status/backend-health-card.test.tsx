import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { BackendHealthCard } from "./backend-health-card";

const checkedAt = "2026-01-01T12:00:00.000Z";

describe("BackendHealthCard", () => {
  it("shows a checking state before the first result", () => {
    render(<BackendHealthCard result={null} loading onRefresh={() => {}} />);
    expect(screen.getByTestId("backend-status")).toHaveTextContent("Checking…");
  });

  it("shows healthy status with backend details", () => {
    render(
      <BackendHealthCard
        loading={false}
        onRefresh={() => {}}
        result={{
          reachable: true,
          healthy: true,
          latencyMs: 12,
          checkedAt,
          backend: { status: "ok", version: "0.1.0", environment: "dev" },
        }}
      />,
    );
    expect(screen.getByTestId("backend-status")).toHaveTextContent("Healthy");
    expect(screen.getByText("0.1.0")).toBeInTheDocument();
    expect(screen.getByText("Environment")).toBeInTheDocument();
    expect(screen.getByText("12 ms")).toBeInTheDocument();
  });

  it("shows degraded status when the backend reports a non-ok status", () => {
    render(
      <BackendHealthCard
        loading={false}
        onRefresh={() => {}}
        result={{ reachable: true, healthy: false, latencyMs: 5, checkedAt, backend: { status: "degraded" } }}
      />,
    );
    expect(screen.getByTestId("backend-status")).toHaveTextContent("Degraded");
  });

  it("shows the error and lets the user retry when unreachable", () => {
    const onRefresh = vi.fn();
    render(
      <BackendHealthCard
        loading={false}
        onRefresh={onRefresh}
        result={{ reachable: false, healthy: false, latencyMs: null, checkedAt, error: "Backend unreachable" }}
      />,
    );
    expect(screen.getByTestId("backend-status")).toHaveTextContent("Unreachable");
    expect(screen.getByRole("alert")).toHaveTextContent("Backend unreachable");
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(onRefresh).toHaveBeenCalledOnce();
  });
});
