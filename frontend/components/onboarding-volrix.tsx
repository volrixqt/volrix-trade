"use client";

import { useEffect, useState } from "react";

import { historyApi, type HistoryStatus, type VolrixAccount } from "@/lib/api";
import { formatCount } from "@/lib/format";
import { useApi } from "@/lib/use-api";

import { Button, Skeleton } from "./ui";
import { useVolrixConnect, VolrixAccounts, VolrixMark } from "./volrix-accounts";

const RETURN_TO = "/onboarding?step=volrix";

function HistoryLine() {
  const [status, setStatus] = useState<HistoryStatus | null>(null);

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    async function tick() {
      try {
        const latest = await historyApi.status();
        if (active) setStatus(latest);
      } catch {
        if (active) setStatus(null);
      }
      if (active) timer = window.setTimeout(tick, 5000);
    }
    void tick();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, []);

  if (!status || !status.enabled) return null;
  const service = status.service;
  const loggedIn = status.sources.some((source) => source.logged_in);
  let text: React.ReactNode;
  let tone = "ok";
  if (service && (service.state === "downloading" || service.state === "planning")) {
    text =
      service.items > 0 ? (
        <>
          Downloading minute history in the background: {formatCount(service.done)} of {formatCount(service.items)}{" "}
          instruments
        </>
      ) : (
        "Planning the history download…"
      );
    tone = "busy";
  } else if (!status.reachable) {
    text = "The history service isn't running. Downloads start when it is.";
    tone = "bad";
  } else if (!loggedIn) {
    text = "Minute history downloads once a broker is logged in.";
    tone = "bad";
  } else {
    text = `Minute history: ${formatCount(status.store.instruments)} instruments stored. New ones download in the background.`;
  }
  return (
    <p className="data-line" aria-live="polite">
      {tone === "busy" ? (
        <span className="spinner" aria-hidden="true" />
      ) : (
        <span className="data-dot" aria-hidden="true" data-tone={tone} />
      )}
      {text}
    </p>
  );
}

export function VolrixStep({ onBack, onFinish }: { onBack: () => void; onFinish: () => void }) {
  const accounts = useApi<VolrixAccount[]>("/volrix/accounts");
  const connect = useVolrixConnect(RETURN_TO);
  const list = accounts.data ?? [];

  return (
    <section className="auth-card onboard" aria-labelledby="auth-title">
      <div className="onboard-head">
        <h1 id="auth-title">{list.length > 0 ? "Your Volrix strategies" : "Connect Volrix"}</h1>
      </div>
      <p className="lede">
        {list.length > 0
          ? "Import the strategies you want to run here. Imported strategies start stopped, on the Paper account."
          : "Bring in the strategies you built and backtested on volrix.ai. Volrix Trade can only read your saved strategies."}
      </p>
      <HistoryLine />

      {accounts.error && <p className="field-error">{accounts.error.message}</p>}
      {accounts.loading && !accounts.data ? (
        <Skeleton lines={4} />
      ) : list.length === 0 ? (
        <div className="volrix-connect">
          <VolrixMark />
          <div className="volrix-connect-text">
            <strong>Volrix account</strong>
            <span className="connect-help">
              Sign in on volrix.ai and allow access. You can connect more accounts later.
            </span>
          </div>
          <Button variant="primary" onClick={connect.connect} busy={connect.busy} busyLabel="Opening Volrix…">
            Connect Volrix ↗
          </Button>
        </div>
      ) : (
        <VolrixAccounts accounts={list} returnTo={RETURN_TO} onChanged={accounts.reload} />
      )}
      {connect.error && <p className="field-error">{connect.error}</p>}

      <div className="onboard-actions">
        <Button variant="ghost" onClick={onBack}>
          Back
        </Button>
        {list.length > 0 && (
          <Button onClick={connect.connect} busy={connect.busy} busyLabel="Opening Volrix…">
            + Connect another account
          </Button>
        )}
        <Button variant={list.length > 0 ? "primary" : "secondary"} onClick={onFinish}>
          {list.length > 0 ? "Finish" : "Skip for now"}
        </Button>
      </div>
    </section>
  );
}
