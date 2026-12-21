import type { Metadata } from "next";

import { HistoryPage } from "@/components/history";

export const instant = false;

export const metadata: Metadata = { title: "Historical data" };

export default function HistoryRoute() {
  return (
    <div className="connections connections-history">
      <HistoryPage />
    </div>
  );
}
