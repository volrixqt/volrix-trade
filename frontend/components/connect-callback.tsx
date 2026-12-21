"use client";

import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { ApiError, api, type Account } from "@/lib/api";

import { Notice, PageHeader } from "./ui";

const submitted = new Set<string>();

export function ConnectCallback() {
  const { broker } = useParams<{ broker: string }>();
  const searchParams = useSearchParams();
  const router = useRouter();
  const [failure, setFailure] = useState<string | null>(null);

  useEffect(() => {
    const params = Object.fromEntries(searchParams.entries());
    const key = searchParams.toString();
    if (submitted.has(key)) return;
    submitted.add(key);
    api<Account>("/broker-login/callback", { body: { broker, params } }).then(
      (account) => router.replace(`/connections/brokers?account=${account.id}&connected=1`),
      (error: unknown) =>
        setFailure(error instanceof ApiError ? error.message : "The broker login couldn't be completed."),
    );
  }, [broker, searchParams, router]);

  return (
    <>
      <PageHeader title="Finishing broker login" />
      {failure ? (
        <Notice tone="danger" title="Login didn't complete">
          {failure} <Link href="/connections/brokers">Back to broker accounts</Link>
        </Notice>
      ) : (
        <div className="conn-callback-progress" role="status">
          <span className="spinner" aria-hidden="true" />
          Saving your session…
        </div>
      )}
    </>
  );
}
