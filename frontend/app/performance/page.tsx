import type { Metadata } from "next";

import { AppShell } from "@/components/app-shell";
import { PerformancePage } from "@/components/performance-page";
import { StrategyNavigation } from "@/components/strategy-navigation";

export const metadata: Metadata = { title: "Performance" };

export default function PerformanceRoute() {
  return (
    <AppShell>
      <div className="strategy-area">
        <StrategyNavigation current="/performance" />
        <PerformancePage />
      </div>
    </AppShell>
  );
}
