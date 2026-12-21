import type { Metadata } from "next";

import { AppShell } from "@/components/app-shell";
import { SystemPage } from "@/components/system";

export const metadata: Metadata = { title: "System" };

export default function SystemRoute() {
  return (
    <AppShell>
      <SystemPage />
    </AppShell>
  );
}
