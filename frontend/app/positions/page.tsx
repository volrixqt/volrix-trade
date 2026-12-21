import type { Metadata } from "next";

import { AppShell } from "@/components/app-shell";
import { BrokerPositionsPage } from "@/components/broker-positions";
import { StrategyNavigation } from "@/components/strategy-navigation";

export const metadata: Metadata = { title: "Broker positions" };

export default function PositionsRoute() {
  return (
    <AppShell>
      <div className="strategy-area">
        <StrategyNavigation current="/positions" />
        <BrokerPositionsPage />
      </div>
    </AppShell>
  );
}
