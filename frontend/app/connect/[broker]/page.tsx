import type { Metadata } from "next";
import { Suspense } from "react";

import { AppShell } from "@/components/app-shell";
import { ConnectCallback } from "@/components/connect-callback";
import { Skeleton } from "@/components/ui";

export const metadata: Metadata = { title: "Finishing broker login" };

export default function ConnectPage() {
  return (
    <AppShell>
      <div className="connections connections-callback">
        <Suspense fallback={<Skeleton lines={2} />}>
          <ConnectCallback />
        </Suspense>
      </div>
    </AppShell>
  );
}
