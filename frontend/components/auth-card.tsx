import type { ReactNode } from "react";

import { Brand } from "./brand";

export const ONBOARDING_STEPS = ["Static IPs", "Domain", "Brokers", "Data streaming", "Volrix"];

export function AuthSteps({ current }: { current: number }) {
  return (
    <ol className="auth-steps" aria-label="Setup progress">
      {ONBOARDING_STEPS.map((step, index) => {
        const state = index < current ? "done" : index === current ? "current" : "next";
        return (
          <li
            key={step}
            className={`auth-step auth-step-${state}`}
            aria-current={state === "current" ? "step" : undefined}
          >
            <span className="auth-step-index" aria-hidden="true">
              {state === "done" ? "✓" : index + 1}
            </span>
            {step}
          </li>
        );
      })}
    </ol>
  );
}

export function AuthCard({
  eyebrow,
  title,
  description,
  wide = false,
  children,
}: {
  eyebrow?: string;
  title: string;
  description: ReactNode;
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <main className="auth-page auth-entry">
      <div className={wide ? "auth-column auth-column-wide" : "auth-column"}>
        <div className="auth-head">
          <Brand />
        </div>
        <section className="auth-card" aria-labelledby="auth-title">
          <header className="auth-entry-intro">
            {eyebrow && <p className="eyebrow">{eyebrow}</p>}
            <h1 id="auth-title">{title}</h1>
            <div className="lede">{description}</div>
          </header>
          {children}
        </section>
      </div>
    </main>
  );
}
