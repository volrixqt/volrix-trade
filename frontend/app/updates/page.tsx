import type { Metadata } from "next";

import { AppShell } from "@/components/app-shell";
import { UpdatesPage } from "@/components/updates";

export const metadata: Metadata = { title: "Updates" };

export default function UpdatesRoute() {
  return (
    <AppShell>
      <UpdatesPage />
    </AppShell>
  );
}
