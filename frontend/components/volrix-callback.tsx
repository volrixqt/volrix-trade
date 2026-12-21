"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { ApiError, volrixApi } from "@/lib/api";
import { sitePath } from "@/lib/safe-url";

import { AuthCard } from "./auth-card";

const submitted = new Set<string>();

export function VolrixCallback() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const [failure, setFailure] = useState<string | null>(null);

  useEffect(() => {
    const key = searchParams.toString();
    if (submitted.has(key)) return;
    submitted.add(key);
    volrixApi
      .callback({
        state: searchParams.get("state") ?? "",
        code: searchParams.get("code"),
        error: searchParams.get("error"),
      })
      .then(
        ({ return_to }) => router.replace(sitePath(return_to)),
        (error: unknown) => setFailure(error instanceof ApiError ? error.message : "Volrix couldn't be connected."),
      );
  }, [searchParams, router]);

  return (
    <AuthCard
      title={failure ? "Volrix isn't connected" : "Connecting Volrix…"}
      description={
        <p className={failure ? "auth-callback-error" : "auth-callback-progress"} aria-live="polite">
          {!failure && <span className="spinner" aria-hidden="true" />}
          {failure ?? "Saving the connection to your Volrix account."}
        </p>
      }
    >
      {failure && (
        <div className="auth-callback-actions">
          <Link href="/onboarding?step=volrix" className="button button-secondary">
            Back to setup
          </Link>
          <Link href="/settings?tab=volrix-accounts" className="button button-ghost">
            Settings
          </Link>
        </div>
      )}
    </AuthCard>
  );
}
