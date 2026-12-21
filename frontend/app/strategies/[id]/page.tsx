import type { Metadata } from "next";
import { Suspense } from "react";

import { AppShell } from "@/components/app-shell";
import { StrategyDetailPage } from "@/components/strategy-detail";
import { Skeleton } from "@/components/ui";

export const metadata: Metadata = { title: "Strategy" };

export default function StrategyRoute() {
  return (
    <AppShell>
      <div className="strategy-area">
        <Suspense fallback={<Skeleton lines={6} />}>
          <StrategyDetailPage />
        </Suspense>
      </div>
    </AppShell>
  );
}
