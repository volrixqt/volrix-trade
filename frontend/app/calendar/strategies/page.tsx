import type { Metadata } from "next";
import { Suspense } from "react";

import { AppShell } from "@/components/app-shell";
import { CalendarTabs } from "@/components/calendar-tabs";
import { StrategyCalendar } from "@/components/strategy-calendar";

export const metadata: Metadata = { title: "Strategy schedule" };

export default function StrategyCalendarRoute() {
  return (
    <AppShell>
      <Suspense fallback={null}>
        <CalendarTabs />
      </Suspense>
      <StrategyCalendar />
    </AppShell>
  );
}
