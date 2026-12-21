"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

export const CONNECTION_TABS = [
  { href: "/connections/brokers", label: "Brokers", match: ["/connections/brokers", "/connect"] },
  { href: "/connections/streams", label: "Streaming", match: ["/connections/streams"] },
  { href: "/connections/history", label: "History", match: ["/connections/history"] },
];

function active(pathname: string | null, prefixes: string[]) {
  return !!pathname && prefixes.some((prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`));
}

function Tabs({ pathname }: { pathname: string | null }) {
  return (
    <nav className="section-tabs" aria-label="Connections">
      {CONNECTION_TABS.map((tab) => (
        <Link
          key={tab.href}
          href={tab.href}
          className="section-tab"
          aria-current={active(pathname, tab.match) ? "page" : undefined}
        >
          {tab.label}
        </Link>
      ))}
    </nav>
  );
}

function LiveTabs() {
  return <Tabs pathname={usePathname()} />;
}

export function ConnectionTabs({ pathname }: { pathname?: string | null }) {
  return pathname === undefined ? <LiveTabs /> : <Tabs pathname={pathname} />;
}
