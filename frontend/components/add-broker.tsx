"use client";

import { useState } from "react";

import type { Account, Broker, StaticIp } from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { ConnectBroker } from "./connect-broker";
import { OnboardingAccount } from "./onboarding-account";
import { Button, Notice, Skeleton } from "./ui";

export function AddBroker({
  initialBroker,
  existing,
  onAdded,
  onClose,
}: {
  initialBroker?: string;
  existing: Account[];
  onAdded: (account: Account) => void;
  onClose: () => void;
}) {
  const brokers = useApi<Broker[]>("/brokers");
  const staticIps = useApi<StaticIp[]>("/static-ips");
  const serverIp = useApi<{ ip: string }>("/network/public-ip");
  const [added, setAdded] = useState<Account[]>([]);
  const [adding, setAdding] = useState(true);
  const [round, setRound] = useState(0);
  const ips = staticIps.data ?? [];
  const used = new Set([...existing, ...added].map((account) => account.static_ip_id));
  const working = ips.filter((ip) => ip.exit_ip && !ip.last_error);
  const defaultStaticIpId = (working.find((ip) => !used.has(ip.id)) ?? working[0])?.id ?? null;
  const allLive = added.length > 0 && added.every((account) => account.session.status === "active");

  function remember(account: Account) {
    setAdded((current) =>
      current.some((row) => row.id === account.id)
        ? current.map((row) => (row.id === account.id ? account : row))
        : [...current, account],
    );
    onAdded(account);
  }

  return (
    <section className="onboard cd-add" aria-labelledby="add-broker-title">
      <div className="onboard-head">
        <h2 id="add-broker-title">{adding ? "Connect a broker" : allLive ? "Connected" : "Log in to your broker"}</h2>
      </div>
      <p className="lede">
        {adding
          ? "Pick your broker, then paste its API keys. The Paper account is already set up."
          : allLive
            ? "The account is logged in for today."
            : "Log in once now so the account can trade today. Brokers end API sessions every day."}
      </p>

      {added.length > 0 && (
        <ul className="ip-list ip-list-connected">
          {added.map((account) => (
            <OnboardingAccount
              key={account.id}
              account={account}
              broker={brokers.data?.find((item) => item.id === account.broker)}
              onChange={remember}
            />
          ))}
        </ul>
      )}

      {brokers.error && <Notice tone="danger">{brokers.error.message}</Notice>}
      {staticIps.error && <Notice tone="danger">{staticIps.error.message}</Notice>}
      {adding ? (
        brokers.data && staticIps.data ? (
          <ConnectBroker
            key={round}
            initialBroker={initialBroker}
            brokers={brokers.data.filter((broker) => !broker.simulated)}
            serverIp={serverIp.data?.ip ?? null}
            staticIps={ips}
            defaultStaticIpId={defaultStaticIpId}
            onStaticIpSaved={(ip) => staticIps.setData([...ips.filter((item) => item.id !== ip.id), ip])}
            onSaved={(account) => {
              remember(account);
              setRound(round + 1);
              setAdding(false);
            }}
            onBack={() => (added.length > 0 ? setAdding(false) : onClose())}
            backLabel="Cancel"
            compact
          />
        ) : (
          !brokers.error && !staticIps.error && <Skeleton lines={6} />
        )
      ) : (
        <div className="onboard-actions">
          <Button onClick={() => setAdding(true)}>+ Add another broker</Button>
          <Button variant="primary" onClick={onClose}>
            Done
          </Button>
        </div>
      )}
    </section>
  );
}
