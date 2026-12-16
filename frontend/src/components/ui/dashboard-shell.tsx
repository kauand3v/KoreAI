import type { ReactNode } from "react";

interface DashboardShellProps {
  title: string;
  description?: string;
  children: ReactNode;
}

export function DashboardShell({ title, description, children }: DashboardShellProps) {
  return (
    <div className="flex min-h-screen flex-col">
      <header className="border-b border-zinc-800">
        <div className="flex h-16 items-center gap-3 px-6">
          <span className="text-sm font-semibold tracking-wide text-zinc-400">
            KoreAI Control Center
          </span>
          <span className="text-zinc-700">/</span>
          <h1 className="text-lg font-semibold">{title}</h1>
        </div>
      </header>
      <main className="flex-1 p-6">
        {description && <p className="mb-6 max-w-2xl text-sm text-zinc-400">{description}</p>}
        {children}
      </main>
    </div>
  );
}
