"use client";

import { useState } from "react";

import type { StrategyDraft } from "@/lib/api";

import { StrategyEditor } from "./strategy-editor";
import { StrategyImport } from "./strategy-import";
import { PageHeader } from "./ui";

export function NewStrategy() {
  const [seed, setSeed] = useState<{ draft: StrategyDraft | null; key: number }>({ draft: null, key: 0 });

  return (
    <>
      <PageHeader
        back={{ href: "/strategies", label: "Strategies" }}
        title="New strategy"
        description="New strategies start on the Paper account."
      />
      <StrategyImport
        imported={seed.draft}
        onDraft={(draft) => {
          setSeed((current) => ({ draft, key: current.key + 1 }));
          window.scrollTo({ top: 0, behavior: "smooth" });
        }}
        onReset={() => setSeed((current) => ({ draft: null, key: current.key + 1 }))}
      />
      <StrategyEditor key={seed.key} seed={seed.draft ?? undefined} />
    </>
  );
}
