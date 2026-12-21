"use client";

import Link from "next/link";

import type { Account, HistoryStatus, InstrumentStatus, StreamLive, VolrixAccount } from "@/lib/api";
import { formatCount, formatIstMoment } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";

type Tone = "ok" | "warn" | "busy" | "off";
type Check = { label: string; value: string; title: string; tone: Tone; href: string };

function brokers(all: Account[] | undefined): Check | null {
  if (!all) return null;
  const accounts = all.filter((account) => account.broker !== "paper");
  const live = accounts.filter((account) => account.session.status === "active").length;
  return {
    label: "Brokers",
    value: accounts.length ? `${live}/${accounts.length} logged in` : "none",
    title: `${live} of ${accounts.length} broker accounts logged in · Paper not counted`,
    tone: accounts.length && live === accounts.length ? "ok" : "warn",
    href: "/connections/brokers",
  };
}

function feed(live: StreamLive | undefined): Check | null {
  if (!live) return null;
  const status = live.status;
  if (!live.reachable || !status)
    return {
      label: "Feed",
      value: "down",
      title: "The stream service isn't reachable",
      tone: "warn",
      href: "/connections/streams",
    };
  if (status.running) {
    const counts = Object.values(status.hub?.active_by_account ?? {});
    const streaming = counts.length
      ? counts.reduce((sum, value) => sum + value, 0)
      : status.connections.reduce((sum, connection) => sum + connection.active, 0);
    const planned = status.plan?.instruments ?? null;
    const short = planned !== null && streaming < planned;
    return {
      label: "Feed",
      value: short ? `${formatCount(streaming)}/${formatCount(planned)} live` : `${formatCount(streaming)} live`,
      title: [
        planned !== null
          ? `${formatCount(streaming)} of ${formatCount(planned)} planned instruments streaming`
          : `${formatCount(streaming)} instruments streaming`,
        status.started_at ? `since ${formatIstMoment(status.started_at)}` : null,
      ]
        .filter(Boolean)
        .join(" · "),
      tone: short ? "warn" : "ok",
      href: "/connections/streams",
    };
  }
  const next = status.schedule.next_change;
  return {
    label: "Feed",
    value: status.state === "starting" ? "starting" : "idle",
    title: next ? `Starts ${formatIstMoment(next)}` : "Waiting for the next session",
    tone: status.state === "starting" ? "busy" : "off",
    href: "/connections/streams",
  };
}

function instruments(status: InstrumentStatus | undefined): Check | null {
  if (!status) return null;
  if (status.running)
    return {
      label: "Instruments",
      value: "updating",
      title: "Downloading today's lists",
      tone: "busy",
      href: "/?settings=instruments",
    };
  const fresh = status.current_date === status.today;
  return {
    label: "Instruments",
    value: fresh ? "today" : "old",
    title: status.instrument_count ? `${formatCount(status.instrument_count)} contracts` : "No list yet",
    tone: fresh ? "ok" : "warn",
    href: "/?settings=instruments",
  };
}

function history(status: HistoryStatus | undefined): Check | null {
  if (!status) return null;
  const service = status.service;
  if (service && (service.state === "downloading" || service.state === "planning"))
    return {
      label: "History",
      value: service.items ? `${Math.floor((100 * service.done) / service.items)}%` : "planning",
      title: service.items ? `${formatCount(service.done)} of ${formatCount(service.items)} downloaded` : "Planning",
      tone: "busy",
      href: "/connections/history",
    };
  return {
    label: "History",
    value: status.reachable ? "ok" : "down",
    title: `${formatCount(status.store.instruments)} instruments${status.reachable ? "" : " · service not reachable"}`,
    tone: status.reachable ? "ok" : "warn",
    href: "/connections/history",
  };
}

function volrix(accounts: VolrixAccount[] | undefined): Check | null {
  if (!accounts) return null;
  return {
    label: "Volrix",
    value: accounts.length ? String(accounts.length) : "off",
    title: accounts.length ? `${accounts.length} connected` : "Not connected",
    tone: accounts.length ? (accounts.some((account) => account.needs_reconnect) ? "warn" : "ok") : "off",
    href: "/settings?tab=volrix-accounts",
  };
}

export function SystemStrip() {
  const accounts = useApi<Account[]>("/accounts");
  const stream = useApi<StreamLive>("/streams/live/status");
  const instrumentStatus = useApi<InstrumentStatus>("/instruments/status");
  const historyStatus = useApi<HistoryStatus>("/history/status");
  const volrixAccounts = useApi<VolrixAccount[]>("/volrix/accounts");

  usePolling(() => {
    accounts.reload();
    stream.reload();
    historyStatus.reload();
  }, 30_000);

  const checks = [
    brokers(accounts.data),
    feed(stream.data),
    instruments(instrumentStatus.data),
    history(historyStatus.data),
    volrix(volrixAccounts.data),
  ];

  return (
    <nav className="db-system" aria-label="System">
      {checks.map((check, index) =>
        check ? (
          <Link
            key={check.label}
            href={check.href}
            className="db-system-chip"
            data-tone={check.tone}
            title={check.title}
          >
            <span className="db-dot" />
            {check.label}
            <span className="db-system-value">{check.value}</span>
          </Link>
        ) : (
          <span key={index} className="db-system-chip" data-loading="true" aria-hidden="true" />
        ),
      )}
    </nav>
  );
}
