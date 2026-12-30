"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import type { Account, Broker, StaticIp } from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { AuthSteps } from "./auth-card";
import { Brand } from "./brand";
import { ConnectBroker } from "./connect-broker";
import { CopyIcon } from "./copy-field";
import { queueStarPrompt } from "./github-star";
import { ConnectedAccounts } from "./onboarding-account";
import { DomainStep } from "./onboarding-domain";
import { MarketDataStep, useInstrumentDownload } from "./onboarding-market-data";
import { VolrixStep } from "./onboarding-volrix";
import { proxyTypeName, StaticIpForm, staticIpState } from "./static-ips";
import { Button, Notice, Skeleton, StatusPill } from "./ui";

type Step = "network" | "domain" | "brokers" | "market" | "volrix";

const STEP_INDEX: Record<Step, number> = { network: 0, domain: 1, brokers: 2, market: 3, volrix: 4 };

export function Onboarding({ initialStep = "network" }: { initialStep?: Step }) {
  const router = useRouter();
  const [step, setStepState] = useState<Step>(initialStep);
  const instruments = useInstrumentDownload();
  const [addingIp, setAddingIp] = useState(false);
  const [changed, setChanged] = useState<Record<number, Account>>({});
  const [added, setAdded] = useState(0);
  const [addingBroker, setAddingBroker] = useState(true);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [preferredBroker, setPreferredBroker] = useState<string | undefined>();
  const [marketOpened, setMarketOpened] = useState(initialStep === "market");
  const serverIp = useApi<{ ip: string }>("/network/public-ip");
  const staticIps = useApi<StaticIp[]>("/static-ips");
  const brokers = useApi<Broker[]>("/brokers");
  const existing = useApi<Account[]>("/accounts");
  const byId = new Map<number, Account>((existing.data ?? []).map((account) => [account.id, account]));
  for (const account of Object.values(changed)) byId.set(account.id, account);
  const connected = [...byId.values()].sort((a, b) => a.id - b.id);
  const simulatedIds = new Set((brokers.data ?? []).filter((broker) => broker.simulated).map((broker) => broker.id));
  const hasPaper = connected.some((account) => simulatedIds.has(account.broker));
  const ips = staticIps.data ?? [];
  const editing = editingId !== null;
  const allLive = connected.length > 0 && connected.every((account) => account.session.status === "active");
  const used = new Set(connected.map((account) => account.static_ip_id));
  const working = ips.filter((ip) => ip.exit_ip && !ip.last_error);
  const defaultStaticIpId = (working.find((ip) => !used.has(ip.id)) ?? working[0])?.id ?? null;

  function setStep(next: Step) {
    setStepState(next);
    if (next === "market") setMarketOpened(true);
    if (next === "market") instruments.check();
    window.history.replaceState(null, "", next === "network" ? "/onboarding" : `/onboarding?step=${next}`);
    window.scrollTo({ top: 0 });
  }

  function remember(account: Account) {
    setChanged((current) => ({ ...current, [account.id]: account }));
  }

  function edit(id: number | null) {
    setEditingId(id);
    if (id === null) staticIps.reload();
  }

  function savedIp(ip: StaticIp) {
    staticIps.setData([...ips.filter((item) => item.id !== ip.id), ip]);
  }

  function finish() {
    queueStarPrompt();
    router.replace("/");
  }

  const skip = (
    <Button variant="ghost" size="sm" onClick={finish}>
      Skip setup
    </Button>
  );

  return (
    <main className="auth-page auth-page-top">
      <div className="auth-column auth-column-wide">
        <div className="auth-head">
          <Brand />
          <AuthSteps current={STEP_INDEX[step]} />
        </div>

        {marketOpened && (
          <div hidden={step !== "market"}>
            <MarketDataStep
              instruments={instruments}
              active={step === "market"}
              onBack={() => setStep("brokers")}
              onDone={() => setStep("volrix")}
              onAddAccount={(broker) => {
                setPreferredBroker(broker);
                setAddingBroker(true);
                setAdded(added + 1);
                setStep("brokers");
              }}
              skip={skip}
            />
          </div>
        )}
        {step === "market" ? null : step === "volrix" ? (
          <VolrixStep onBack={() => setStep("market")} onFinish={finish} />
        ) : step === "domain" ? (
          <DomainStep onBack={() => setStep("network")} onDone={() => setStep("brokers")} skip={skip} />
        ) : step === "network" ? (
          <section className="auth-card onboard" aria-labelledby="auth-title">
            <div className="onboard-head">
              <h1 id="auth-title">Static IPs</h1>
              {skip}
            </div>
            <p className="lede">
              Brokers accept orders only from an IP registered in your API app. You&apos;ll pick one per broker next.
            </p>

            <div className="ip-list ip-list-manage">
              <div className="ip-row">
                <span className="ip-name">
                  This server
                  <span className="ip-meta">Detected automatically</span>
                </span>
                <span className="ip-address">
                  <span className="mono">
                    {serverIp.data?.ip ?? (serverIp.loading ? "Detecting…" : "Not detected")}
                  </span>
                  {serverIp.data ? (
                    <CopyIcon value={serverIp.data.ip} label={`Copy ${serverIp.data.ip}`} />
                  ) : (
                    !serverIp.loading && (
                      <Button size="sm" variant="ghost" onClick={serverIp.reload}>
                        Retry
                      </Button>
                    )
                  )}
                </span>
                <span className="ip-status" />
              </div>
              {ips.map((ip) => {
                const state = staticIpState(ip);
                return (
                  <div key={ip.id} className="ip-row">
                    <span className="ip-name">
                      {ip.label}
                      <span className="ip-meta mono">
                        {proxyTypeName(ip.type)} · {ip.host}:{ip.port}
                      </span>
                    </span>
                    <span className="ip-address">
                      <span className="mono">{ip.exit_ip ?? "—"}</span>
                      {ip.exit_ip && <CopyIcon value={ip.exit_ip} label={`Copy ${ip.exit_ip}`} />}
                    </span>
                    <span className="ip-status">
                      <StatusPill tone={state.tone}>{state.label}</StatusPill>
                    </span>
                  </div>
                );
              })}
            </div>
            {serverIp.error && <p className="field-error">{serverIp.error.message}</p>}
            {staticIps.error && <p className="field-error">{staticIps.error.message}</p>}

            {addingIp ? (
              <StaticIpForm
                onSaved={(ip) => {
                  savedIp(ip);
                  setAddingIp(false);
                }}
                onCancel={() => setAddingIp(false)}
              />
            ) : (
              <div>
                <Button size="sm" onClick={() => setAddingIp(true)}>
                  + Add your own static IP
                </Button>
              </div>
            )}

            <div className="onboard-actions">
              <Button variant="primary" onClick={() => setStep("domain")} disabled={addingIp}>
                Continue
              </Button>
            </div>
          </section>
        ) : (
          <section className="auth-card onboard" aria-labelledby="auth-title">
            <div className="onboard-head">
              <h1 id="auth-title">
                {editing
                  ? "Edit broker"
                  : addingBroker
                    ? "Connect a broker"
                    : allLive
                      ? "You're all set"
                      : "Log in to your brokers"}
              </h1>
              {addingBroker && !editing && skip}
            </div>
            {!editing && (
              <p className="lede">
                {addingBroker
                  ? hasPaper
                    ? "Pick your broker and paste its API keys. Your Paper account is ready for forward testing."
                    : "Pick your broker and paste its API keys."
                  : allLive
                    ? "Every account is logged in for today. Next, choose what to stream."
                    : "Brokers end sessions daily, so log in once each day."}
              </p>
            )}

            <ConnectedAccounts
              accounts={connected}
              brokers={brokers.data}
              editingId={editingId}
              onEdit={edit}
              onChange={remember}
            />

            {brokers.error && <Notice tone="danger">{brokers.error.message}</Notice>}
            {editing ? null : addingBroker ? (
              brokers.data && staticIps.data ? (
                <ConnectBroker
                  key={added}
                  initialBroker={preferredBroker}
                  brokers={brokers.data.filter((broker) => !broker.simulated)}
                  serverIp={serverIp.data?.ip ?? null}
                  staticIps={ips}
                  defaultStaticIpId={defaultStaticIpId}
                  onStaticIpSaved={savedIp}
                  onSaved={(account) => {
                    remember(account);
                    setAdded(added + 1);
                    setAddingBroker(false);
                  }}
                  onBack={() => (connected.length > 0 ? setAddingBroker(false) : setStep("domain"))}
                  backLabel={connected.length > 0 ? "Cancel" : "Back"}
                />
              ) : (
                !brokers.error && <Skeleton lines={6} />
              )
            ) : (
              <div className="onboard-actions">
                <Button onClick={() => setAddingBroker(true)}>+ Add another broker</Button>
                <Button variant="primary" onClick={() => setStep("market")}>
                  Continue
                </Button>
              </div>
            )}
          </section>
        )}
      </div>
    </main>
  );
}
