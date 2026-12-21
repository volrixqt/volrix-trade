import { redirect } from "next/navigation";
import { Suspense } from "react";

type Params = Promise<{ tab?: string | string[] }>;

async function FromParams({ searchParams }: { searchParams: Params }) {
  const { tab } = await searchParams;
  redirect(`/?settings=${encodeURIComponent(typeof tab === "string" ? tab : "general")}`);
  return null;
}

export default function SettingsRoute({ searchParams }: { searchParams: Params }) {
  return (
    <Suspense fallback={null}>
      <FromParams searchParams={searchParams} />
    </Suspense>
  );
}
