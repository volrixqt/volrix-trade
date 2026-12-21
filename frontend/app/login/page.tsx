import type { Metadata } from "next";

import { AuthCard } from "@/components/auth-card";
import { LoginForm } from "@/components/login-form";

export const metadata: Metadata = { title: "Sign in" };

export default function LoginPage() {
  return (
    <AuthCard title="Welcome back" description="Sign in to your Volrix Trade workspace.">
      <LoginForm />
    </AuthCard>
  );
}
