"use client";

import { useCallback, useState, type ReactNode } from "react";

import type { DomainSettings } from "@/lib/api";

import { DomainSetup } from "./settings-domain";
import { Button } from "./ui";

export function DomainStep({ onBack, onDone, skip }: { onBack: () => void; onDone: () => void; skip: ReactNode }) {
  const [linked, setLinked] = useState<string | null>(null);
  const remember = useCallback((settings: DomainSettings) => setLinked(settings.domain), []);

  return (
    <section className="auth-card onboard" aria-labelledby="auth-title">
      <div className="onboard-head">
        <h1 id="auth-title">Your domain</h1>
        {skip}
      </div>
      <p className="lede">
        Optional. Link a domain or subdomain to open Volrix Trade from anywhere over HTTPS. You can also do it later in
        Settings → Domain.
      </p>

      <DomainSetup onboarding onChange={remember} />

      <div className="onboard-actions">
        <Button variant="ghost" onClick={onBack}>
          Back
        </Button>
        <Button variant={linked ? "primary" : "secondary"} onClick={onDone}>
          {linked ? "Continue" : "Skip for now"}
        </Button>
      </div>
    </section>
  );
}
