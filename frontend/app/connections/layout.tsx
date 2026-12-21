import type { ReactNode } from "react";
import { Suspense } from "react";

import { AppShell } from "@/components/app-shell";
import { ConnectionTabs } from "@/components/connection-tabs";

export default function ConnectionsLayout({ children }: { children: ReactNode }) {
  return (
    <AppShell>
      <Suspense fallback={<ConnectionTabs pathname={null} />}>
        <ConnectionTabs />
      </Suspense>
      {children}
    </AppShell>
  );
}
