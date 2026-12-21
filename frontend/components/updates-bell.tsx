"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { api, type UnreadCount } from "@/lib/api";
import { usePolling } from "@/lib/use-polling";

export const UPDATES_READ_EVENT = "volrix:updates-read";

const POLL_MS = 15_000;

export function notifyUpdatesRead() {
  window.dispatchEvent(new Event(UPDATES_READ_EVENT));
}

function BellIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="18"
      height="18"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" />
      <path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" />
    </svg>
  );
}

function BellLink({ unread, current }: { unread: UnreadCount | null; current: boolean }) {
  const count = unread?.count ?? 0;
  return (
    <Link
      href="/updates"
      className="bell"
      aria-label={count > 0 ? `Updates, ${count} unread` : "Updates"}
      aria-current={current ? "page" : undefined}
      title={count > 0 ? `${count} unread` : "Updates"}
    >
      <BellIcon />
      {count > 0 && (
        <span className={`bell-badge bell-badge-${unread?.highest_level ?? "info"}`} aria-hidden="true">
          {count > 99 ? "99+" : count}
        </span>
      )}
    </Link>
  );
}

function LiveBell() {
  const pathname = usePathname();
  const [unread, setUnread] = useState<UnreadCount | null>(null);

  const refresh = useCallback(() => {
    api<UnreadCount>("/updates/unread-count").then(setUnread, () => undefined);
  }, []);

  useEffect(() => {
    refresh();
  }, [pathname, refresh]);

  useEffect(() => {
    window.addEventListener(UPDATES_READ_EVENT, refresh);
    return () => window.removeEventListener(UPDATES_READ_EVENT, refresh);
  }, [refresh]);

  usePolling(refresh, POLL_MS);

  return <BellLink unread={unread} current={pathname === "/updates"} />;
}

export function UpdatesBell() {
  return (
    <Suspense fallback={<BellLink unread={null} current={false} />}>
      <LiveBell />
    </Suspense>
  );
}
