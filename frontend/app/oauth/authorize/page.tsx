import type { Metadata } from "next";
import { Suspense } from "react";

import { OAuthAuthorize } from "@/components/oauth-authorize";

export const metadata: Metadata = { title: "Connect an assistant" };

export default function OAuthAuthorizePage() {
  return (
    <Suspense fallback={null}>
      <OAuthAuthorize />
    </Suspense>
  );
}
