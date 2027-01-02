"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { ApiError, api, type User } from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { FormAlert } from "./form-alert";
import { TextField } from "./text-field";

const MIN_PASSWORD_LENGTH = 6;

type Errors = Partial<Record<"email" | "password" | "confirm" | "setup_code", string>>;

export function SetupForm() {
  const router = useRouter();
  const status = useApi<{ initialized: boolean; code_required: boolean }>("/setup/status");
  const codeRequired = status.data?.code_required ?? false;
  const [code, setCode] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [errors, setErrors] = useState<Errors>({});
  const [failure, setFailure] = useState<{ message: string; alreadySetUp: boolean } | null>(null);
  const [pending, setPending] = useState(false);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const found: Errors = {};
    if (!email.trim()) found.email = "Enter your email address.";
    if (password.length < MIN_PASSWORD_LENGTH) found.password = `Use at least ${MIN_PASSWORD_LENGTH} characters.`;
    if (confirm !== password) found.confirm = "Passwords don't match.";
    if (codeRequired && !code.trim()) found.setup_code = "Enter the setup code the installer printed.";
    setErrors(found);
    setFailure(null);
    if (Object.keys(found).length > 0) return;

    setPending(true);
    try {
      await api<User>("/setup", { body: { email, password, setup_code: codeRequired ? code : undefined } });
      router.replace("/onboarding");
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      setErrors({
        email: apiError?.fields.email,
        password: apiError?.fields.password,
        setup_code: apiError?.fields.setup_code,
      });
      if (apiError?.fields.setup_code && !apiError.fields.email && !apiError.fields.password) {
        setPending(false);
        return;
      }
      setFailure({
        message: apiError?.message ?? "Something went wrong. Try again.",
        alreadySetUp: apiError?.status === 409,
      });
      setPending(false);
    }
  }

  return (
    <form className="form auth-entry-form" onSubmit={onSubmit} noValidate>
      {failure && (
        <FormAlert>
          {failure.message} {failure.alreadySetUp && <Link href="/login">Go to sign in</Link>}
        </FormAlert>
      )}
      {codeRequired && (
        <TextField
          id="setup_code"
          label="Setup code"
          autoComplete="one-time-code"
          autoCapitalize="characters"
          spellCheck={false}
          placeholder="XXXX-XXXX-XXXX"
          hint="The installer printed it. Lost it? Run the install command again on the server for a new one."
          value={code}
          onChange={(event) => setCode(event.target.value)}
          error={errors.setup_code}
        />
      )}
      <TextField
        id="email"
        label="Email"
        type="email"
        autoComplete="email"
        autoFocus
        value={email}
        onChange={(event) => setEmail(event.target.value)}
        error={errors.email}
      />
      <TextField
        id="password"
        label="Password"
        type="password"
        autoComplete="new-password"
        hint={`At least ${MIN_PASSWORD_LENGTH} characters. A short phrase is easy to remember and hard to guess.`}
        value={password}
        onChange={(event) => setPassword(event.target.value)}
        error={errors.password}
      />
      <TextField
        id="confirm"
        label="Confirm password"
        type="password"
        autoComplete="new-password"
        value={confirm}
        onChange={(event) => setConfirm(event.target.value)}
        error={errors.confirm}
      />
      <button className="button button-primary" type="submit" disabled={pending}>
        {pending ? "Creating account…" : "Create account"}
      </button>
      <p className="footnote">Your password is stored only as a secure hash on this machine.</p>
    </form>
  );
}
