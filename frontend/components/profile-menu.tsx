"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { api, type User, type VolrixAccount } from "@/lib/api";

import { ServerIcon, SettingsIcon, SignOutIcon } from "./icons";
import { openSettings } from "./settings";
import { Floating } from "./floating";
import { ThemeMenu } from "./theme-toggle";

function initials(name: string): string {
  const parts = name.split(/[\s._@-]+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "V") + (parts[1]?.[0] ?? "")).toUpperCase();
}

function fromEmail(email: string): string {
  const local = email.split("@")[0] ?? "";
  return local.replace(/[._-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()) || email;
}

export function ProfileMenu({
  user,
  collapsed,
  signingOut,
  onSignOut,
}: {
  user: User | null;
  collapsed: boolean;
  signingOut: boolean;
  onSignOut: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [volrixName, setVolrixName] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!user) return;
    let active = true;
    api<VolrixAccount[]>("/volrix/accounts").then(
      (accounts) => active && setVolrixName(accounts.find((a) => a.name)?.name ?? null),
      () => undefined,
    );
    return () => {
      active = false;
    };
  }, [user]);

  useEffect(() => {
    if (!open) return;
    function away(event: MouseEvent) {
      const target = event.target as Node;
      if (!box.current?.contains(target) && !menu.current?.contains(target)) setOpen(false);
    }
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  const name = volrixName ?? (user ? fromEmail(user.email) : "…");

  return (
    <div className="side-profile" ref={box}>
      <ThemeMenu />
      <button
        type="button"
        className="side-me"
        ref={button}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`${name}, account menu`}
        onClick={() => setOpen(!open)}
      >
        <span className="side-avatar" data-loading={user ? undefined : true} aria-hidden="true">
          {user ? initials(name) : null}
        </span>
        {!collapsed && (
          <span className="side-me-text" data-loading={user ? undefined : true}>
            <span className="side-me-name">{user ? name : null}</span>
            <span className="side-me-role">{user?.email}</span>
          </span>
        )}
      </button>
      {open && (
        <Floating anchor={button} panel={menu} placement="above-start">
          {(style) => (
            <div className="side-menu" role="menu" ref={menu} style={style}>
              <button
                type="button"
                role="menuitem"
                className="side-menu-item"
                onClick={() => {
                  setOpen(false);
                  openSettings();
                }}
              >
                <SettingsIcon />
                Settings
              </button>
              <Link href="/system" role="menuitem" className="side-menu-item" onClick={() => setOpen(false)}>
                <ServerIcon />
                System
              </Link>
              <button
                type="button"
                role="menuitem"
                className="side-menu-item"
                disabled={!user || signingOut}
                onClick={() => {
                  setOpen(false);
                  onSignOut();
                }}
              >
                <SignOutIcon />
                {signingOut ? "Signing out…" : "Sign out"}
              </button>
            </div>
          )}
        </Floating>
      )}
    </div>
  );
}
