import type { Metadata } from "next";

import { Suspense } from "react";

import { AppShell } from "@/components/app-shell";
import { CalendarTabs } from "@/components/calendar-tabs";
import { MarketCalendarPage } from "@/components/market-calendar";

export const metadata: Metadata = { title: "Market calendar" };

export default function CalendarRoute() {
  return (
    <AppShell>
      <Suspense fallback={null}>
        <CalendarTabs />
      </Suspense>
      <MarketCalendarPage />
    </AppShell>
  );
}
