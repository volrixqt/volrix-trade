import type { Metadata } from "next";

import { AppShell } from "@/components/app-shell";
import { StrategyList } from "@/components/strategy-list";
import { StrategyNavigation } from "@/components/strategy-navigation";

export const metadata: Metadata = { title: "Strategies" };

export default function StrategiesRoute() {
  return (
    <AppShell>
      <div className="strategy-area">
        <StrategyNavigation current="/strategies" />
        <StrategyList />
      </div>
    </AppShell>
  );
}
