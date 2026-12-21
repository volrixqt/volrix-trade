import type { Metadata } from "next";

import { AppShell } from "@/components/app-shell";
import { NewStrategy } from "@/components/strategy-new";

export const metadata: Metadata = { title: "New strategy" };

export default function NewStrategyRoute() {
  return (
    <AppShell>
      <div className="strategy-area">
        <NewStrategy />
      </div>
    </AppShell>
  );
}
