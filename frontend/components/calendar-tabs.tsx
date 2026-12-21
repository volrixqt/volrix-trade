"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const TABS = [
  { href: "/calendar", label: "Market" },
  { href: "/calendar/strategies", label: "Strategies" },
];

export function CalendarTabs() {
  const pathname = usePathname();
  return (
    <nav className="section-tabs" aria-label="Calendar">
      {TABS.map((tab) => (
        <Link
          key={tab.href}
          href={tab.href}
          className="section-tab"
          aria-current={pathname === tab.href ? "page" : undefined}
        >
          {tab.label}
        </Link>
      ))}
    </nav>
  );
}
