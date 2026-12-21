"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { Suspense, useEffect, useState, useSyncExternalStore, type ComponentType, type ReactNode } from "react";

import { ApiError, api, type User } from "@/lib/api";

import { Brand } from "./brand";
import {
  CalendarIcon,
  CollapseIcon,
  ConnectionsIcon,
  DashboardIcon,
  McpIcon,
  MenuIcon,
  StrategiesIcon,
} from "./icons";
import { MonitorProvider } from "@/lib/monitor";

import { MtmProvider } from "./mtm-dialog";
import { ProfileMenu } from "./profile-menu";
import { SoftwareUpdate } from "./software-update";
import { SettingsDialog } from "./settings";
import { StrategyPopupProvider } from "./strategy-popup";
import { KillSwitchButton } from "./kill-switch";
import { AccountsStatus, MarginStatus, PositionsStatus } from "./topbar-status";
import { Notice } from "./ui";
import { UpdatesBell } from "./updates-bell";

type NavItem = {
  href: string;
  label: string;
  icon: ComponentType<{ size?: number }>;
  match: string[];
  soon?: boolean;
};

const NAV: NavItem[] = [
  { href: "/", label: "Dashboard", icon: DashboardIcon, match: ["/"] },
  {
    href: "/strategies",
    label: "Strategies",
    icon: StrategiesIcon,
    match: ["/strategies", "/performance", "/positions", "/orders"],
  },
  {
    href: "/connections/brokers",
    label: "Connections",
    icon: ConnectionsIcon,
    match: ["/connections", "/connect"],
  },
  {
    href: "/calendar",
    label: "Calendar",
    icon: CalendarIcon,
    match: ["/calendar"],
  },
  { href: "/mcp", label: "API & MCP", icon: McpIcon, match: ["/mcp"] },
];

const COLLAPSED_KEY = "volrix.sidebar.collapsed";
const COLLAPSED_EVENT = "volrix-sidebar";

function readCollapsed(): boolean {
  try {
    return window.localStorage.getItem(COLLAPSED_KEY) === "1";
  } catch {
    return false;
  }
}

function writeCollapsed(next: boolean) {
  try {
    window.localStorage.setItem(COLLAPSED_KEY, next ? "1" : "0");
  } catch {}
  window.dispatchEvent(new Event(COLLAPSED_EVENT));
}

function subscribeCollapsed(onChange: () => void) {
  const onStorage = (event: StorageEvent) => event.key === COLLAPSED_KEY && onChange();
  window.addEventListener(COLLAPSED_EVENT, onChange);
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener(COLLAPSED_EVENT, onChange);
    window.removeEventListener("storage", onStorage);
  };
}

function useCollapsed(): boolean {
  return useSyncExternalStore(subscribeCollapsed, readCollapsed, () => false);
}

function matches(pathname: string | null, prefixes: string[]): boolean {
  if (!pathname) return false;
  return prefixes.some((prefix) =>
    prefix === "/" ? pathname === "/" : pathname === prefix || pathname.startsWith(`${prefix}/`),
  );
}

function SideLink({ item, pathname, collapsed }: { item: NavItem; pathname: string | null; collapsed: boolean }) {
  const Icon = item.icon;
  const active = matches(pathname, item.match);
  return (
    <Link
      href={item.href}
      className="side-link"
      aria-current={active ? "page" : undefined}
      title={collapsed ? item.label : undefined}
      aria-label={collapsed ? item.label : undefined}
    >
      <Icon size={16} />
      {!collapsed && (
        <span className="side-link-label">
          {item.label}
          {item.soon && <span className="side-soon">Soon</span>}
        </span>
      )}
    </Link>
  );
}

function SideNav({ pathname, collapsed }: { pathname: string | null; collapsed: boolean }) {
  return (
    <nav className="side-nav" aria-label="Main">
      {NAV.map((item) => (
        <SideLink key={item.href} item={item} pathname={pathname} collapsed={collapsed} />
      ))}
    </nav>
  );
}

function LiveSideNav({ collapsed }: { collapsed: boolean }) {
  return <SideNav pathname={usePathname()} collapsed={collapsed} />;
}

export function AppShell({ children }: { children: ReactNode }) {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [signingOut, setSigningOut] = useState(false);
  const collapsed = useCollapsed();
  const [drawer, setDrawer] = useState(false);

  useEffect(() => {
    let active = true;
    api<User>("/auth/me").then(
      (me) => active && setUser(me),
      (error: unknown) => {
        if (!active) return;
        if (error instanceof ApiError && error.status === 401) router.replace("/login");
        else setFailure(error instanceof ApiError ? error.message : "Couldn't load your workspace.");
      },
    );
    return () => {
      active = false;
    };
  }, [router]);

  function toggle() {
    writeCollapsed(!collapsed);
  }

  async function signOut() {
    setSigningOut(true);
    try {
      await api("/auth/logout", { method: "POST" });
      router.replace("/login");
    } catch (error) {
      setFailure(error instanceof ApiError ? error.message : "Couldn't sign out. Try again.");
      setSigningOut(false);
    }
  }

  const narrow = collapsed && !drawer;

  return (
    <MonitorProvider enabled={!!user}>
      <div className="shell" data-collapsed={narrow || undefined} data-drawer={drawer || undefined}>
        <aside className="sidebar" onClick={(event) => (event.target as HTMLElement).closest("a") && setDrawer(false)}>
          <div className="side-top">
            {narrow ? (
              <button
                type="button"
                className="side-icon-button side-logo-toggle"
                onClick={toggle}
                aria-label="Expand sidebar"
                title="Expand sidebar"
              >
                <span className="brand-mark side-logo-mark" aria-hidden="true" />
                <span className="side-logo-expand" aria-hidden="true">
                  <CollapseIcon open />
                </span>
              </button>
            ) : (
              <>
                <Link href="/" className="brand-link side-brand" aria-label="Volrix Trade, dashboard">
                  <Brand />
                </Link>
                <button
                  type="button"
                  className="side-icon-button"
                  onClick={drawer ? () => setDrawer(false) : toggle}
                  aria-label="Collapse sidebar"
                >
                  <CollapseIcon />
                </button>
              </>
            )}
          </div>
          <Suspense fallback={<SideNav pathname={null} collapsed={narrow} />}>
            <LiveSideNav collapsed={narrow} />
          </Suspense>
          <div className="side-fill" />
          <div className="side-bottom">
            {user && <SoftwareUpdate collapsed={narrow} />}
            <ProfileMenu user={user} collapsed={narrow} signingOut={signingOut} onSignOut={signOut} />
          </div>
        </aside>
        {drawer && (
          <button type="button" className="shell-scrim" aria-label="Close menu" onClick={() => setDrawer(false)} />
        )}
        <div className="shell-main">
          <header className="topbar">
            <button
              type="button"
              className="side-icon-button topbar-menu"
              onClick={() => setDrawer(true)}
              aria-label="Open menu"
            >
              <MenuIcon />
            </button>
            <Link href="/" className="topbar-brand" aria-label="Volrix Trade, dashboard">
              <span className="brand-mark" aria-hidden="true" />
            </Link>
            <div className="topbar-status">
              {user && (
                <>
                  <KillSwitchButton />
                  <div className="topbar-chips">
                    <AccountsStatus />
                    <MarginStatus />
                    <PositionsStatus />
                  </div>
                  <UpdatesBell />
                </>
              )}
            </div>
          </header>
          <main className="workspace">
            <MtmProvider enabled={!!user}>
              {failure && <Notice tone="danger">{failure}</Notice>}
              {user ? <StrategyPopupProvider>{children}</StrategyPopupProvider> : !failure && <p className="muted">Loading…</p>}
            </MtmProvider>
          </main>
          {user && (
            <Suspense fallback={null}>
              <SettingsDialog email={user.email} />
            </Suspense>
          )}
        </div>
      </div>
    </MonitorProvider>
  );
}
