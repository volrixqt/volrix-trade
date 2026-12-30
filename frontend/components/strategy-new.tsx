"use client";

import { useLayoutEffect, useRef, useState } from "react";

import type { StrategyDraft } from "@/lib/api";

import { StrategyEditor } from "./strategy-editor";
import { StrategyImport } from "./strategy-import";
import { PageHeader } from "./ui";

export function NewStrategy() {
  const [seed, setSeed] = useState<{ draft: StrategyDraft | null; key: number }>({ draft: null, key: 0 });
  const created = useRef(false);

  // Next keeps this page's state after you leave it, so a created strategy is cleared when the page shows again.
  useLayoutEffect(() => {
    if (!created.current) return;
    created.current = false;
    setSeed((current) => ({ draft: null, key: current.key + 1 }));
  }, []);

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
      <StrategyEditor
        key={seed.key}
        seed={seed.draft ?? undefined}
        onCreated={() => {
          created.current = true;
        }}
      />
    </>
  );
}
