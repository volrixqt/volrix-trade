"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { ApiError, api, type LoginReply, type User } from "@/lib/api";
import { sitePath } from "@/lib/safe-url";

import { FormAlert } from "./form-alert";
import { TextField } from "./text-field";

type Errors = Partial<Record<"email" | "password" | "code", string>>;

function returnPath(): string {
  return sitePath(new URLSearchParams(window.location.search).get("next"));
}

export function LoginForm() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [challenge, setChallenge] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [recovery, setRecovery] = useState(false);
  const [errors, setErrors] = useState<Errors>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const found: Errors = {};
    if (!email.trim()) found.email = "Enter your email address.";
    if (!password) found.password = "Enter your password.";
    setErrors(found);
    setFailure(null);
    if (Object.keys(found).length > 0) return;

    setPending(true);
    try {
      const reply = await api<LoginReply>("/auth/login", { body: { email, password } });
      setPassword("");
      if (reply.two_factor_required && reply.challenge) {
        setChallenge(reply.challenge);
        setPending(false);
        return;
      }
      router.replace(returnPath());
    } catch (error) {
      setFailure(error instanceof ApiError ? error.message : "Something went wrong. Try again.");
      setPassword("");
      setPending(false);
    }
  }

  async function onVerify(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    if (!code.trim()) {
      setErrors({ code: recovery ? "Enter one of your recovery codes." : "Enter the 6-digit code." });
      return;
    }
    setErrors({});
    setPending(true);
    try {
      await api<User>("/auth/login/verify", { body: { challenge, code } });
      router.replace(returnPath());
    } catch (error) {
      setCode("");
      setPending(false);
      if (error instanceof ApiError && error.fields.code) {
        setErrors({ code: error.fields.code });
      } else if (error instanceof ApiError && error.status === 401) {
        setChallenge(null);
        setFailure(error.message);
      } else {
        setFailure(error instanceof ApiError ? error.message : "Something went wrong. Try again.");
      }
    }
  }

  function startOver() {
    setChallenge(null);
    setCode("");
    setRecovery(false);
    setErrors({});
    setFailure(null);
  }

  if (challenge) {
    return (
      <form className="form auth-entry-form" onSubmit={onVerify} noValidate>
        {failure && <FormAlert>{failure}</FormAlert>}
        <p className="field-hint">
          {recovery
            ? "Enter one of the recovery codes you saved when you turned on two-factor sign-in. Each works once."
            : "Open your authenticator app and enter the 6-digit code for Volrix Trade."}
        </p>
        <TextField
          key={recovery ? "recovery" : "code"}
          id="code"
          label={recovery ? "Recovery code" : "Authentication code"}
          inputMode={recovery ? "text" : "numeric"}
          autoComplete="one-time-code"
          autoCapitalize="off"
          spellCheck={false}
          autoFocus
          maxLength={recovery ? 32 : 6}
          value={code}
          onChange={(event) => setCode(recovery ? event.target.value : event.target.value.replace(/\D/g, ""))}
          error={errors.code}
        />
        <button className="button button-primary" type="submit" disabled={pending}>
          {pending ? "Checking…" : "Verify"}
        </button>
        <div className="auth-alt-actions">
          <button
            type="button"
            className="button button-ghost button-sm"
            onClick={() => {
              setRecovery((value) => !value);
              setCode("");
              setErrors({});
            }}
          >
            {recovery ? "Use the authenticator app" : "Use a recovery code"}
          </button>
          <button type="button" className="button button-ghost button-sm" onClick={startOver}>
            Back
          </button>
        </div>
      </form>
    );
  }

  return (
    <form className="form auth-entry-form" onSubmit={onSubmit} noValidate>
      {failure && <FormAlert>{failure}</FormAlert>}
      <TextField
        id="email"
        label="Email"
        type="email"
        autoComplete="username"
        autoFocus
        value={email}
        onChange={(event) => setEmail(event.target.value)}
        error={errors.email}
      />
      <TextField
        id="password"
        label="Password"
        type="password"
        autoComplete="current-password"
        value={password}
        onChange={(event) => setPassword(event.target.value)}
        error={errors.password}
      />
      <button className="button button-primary" type="submit" disabled={pending}>
        {pending ? "Signing in…" : "Sign in"}
      </button>
    </form>
  );
}
