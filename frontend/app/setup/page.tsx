import type { Metadata } from "next";

import { AuthCard } from "@/components/auth-card";
import { SetupForm } from "@/components/setup-form";

export const metadata: Metadata = { title: "Set up" };

export default function SetupPage() {
  return (
    <AuthCard
      eyebrow="First-time setup"
      title="Create your owner account"
      description="This is the only account in this workspace. It controls your broker connections, strategies and orders."
    >
      <SetupForm />
    </AuthCard>
  );
}
