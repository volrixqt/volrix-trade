import type { Metadata } from "next";
import { Suspense } from "react";

import { Onboarding } from "@/components/onboarding";

export const metadata: Metadata = { title: "Set up" };

const STEPS = ["network", "domain", "brokers", "market", "volrix"] as const;

type Params = Promise<{ step?: string }>;

async function FromParams({ searchParams }: { searchParams: Params }) {
  const { step } = await searchParams;
  return <Onboarding initialStep={STEPS.find((item) => item === step) ?? "network"} />;
}

export default function OnboardingPage({ searchParams }: { searchParams: Params }) {
  return (
    <Suspense fallback={null}>
      <FromParams searchParams={searchParams} />
    </Suspense>
  );
}
