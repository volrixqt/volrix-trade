import type { Metadata } from "next";
import { Suspense } from "react";

import { AccountList } from "@/components/account-list";
import { Skeleton } from "@/components/ui";

export const instant = false;

export const metadata: Metadata = { title: "Brokers" };

export default function BrokersPage() {
  return (
    <div className="connections connections-brokers">
      <Suspense fallback={<Skeleton lines={6} />}>
        <AccountList />
      </Suspense>
    </div>
  );
}
