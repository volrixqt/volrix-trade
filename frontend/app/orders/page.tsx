import type { Metadata } from "next";

import { AppShell } from "@/components/app-shell";
import { OrdersPage } from "@/components/orders";
import { StrategyNavigation } from "@/components/strategy-navigation";

export const metadata: Metadata = { title: "Orders" };

export default function OrdersRoute() {
  return (
    <AppShell>
      <div className="strategy-area">
        <StrategyNavigation current="/orders" />
        <OrdersPage />
      </div>
    </AppShell>
  );
}
