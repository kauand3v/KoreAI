import { DashboardShell } from "@/components/ui/dashboard-shell";
import { StatusOverview } from "@/features/status/status-overview";

export default function OverviewPage() {
  return (
    <DashboardShell
      title="Overview"
      description="Live status of the KoreAI services. Refreshes every 15 seconds."
    >
      <div className="max-w-3xl space-y-6">
        <StatusOverview />
      </div>
    </DashboardShell>
  );
}
