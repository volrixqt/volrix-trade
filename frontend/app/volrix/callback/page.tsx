import type { Metadata } from "next";
import { Suspense } from "react";

import { VolrixCallback } from "@/components/volrix-callback";

export const metadata: Metadata = { title: "Connecting Volrix" };

export default function VolrixCallbackPage() {
  return (
    <Suspense fallback={null}>
      <VolrixCallback />
    </Suspense>
  );
}
