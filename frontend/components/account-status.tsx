import type { Account } from "@/lib/api";

import { InfoTip } from "./compact-ui";
import { StatusPill } from "./ui";

export function SessionPill({ account }: { account: Account }) {
  switch (account.session.status) {
    case "active":
      return <StatusPill tone="success">Logged in</StatusPill>;
    case "expired":
      return <StatusPill tone="warning">Session expired</StatusPill>;
    default:
      return account.last_error ? (
        <StatusPill tone="danger">Login failed</StatusPill>
      ) : (
        <StatusPill tone="neutral">Logged out</StatusPill>
      );
  }
}

export type Problem = { text: string; said?: string };

export function LoginProblem({ problem, brokerName }: { problem: Problem; brokerName: string }) {
  return (
    <p className="text-danger" role="alert">
      {problem.text}
      {problem.said && <InfoTip label={`What ${brokerName} said`}>{problem.said}</InfoTip>}
    </p>
  );
}
