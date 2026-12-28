"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState, type FormEvent } from "react";
import { Alert, Button, Field, Input } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import type { Me } from "@/lib/auth";

function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const qc = useQueryClient();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [otp, setOtp] = useState("");
  const [needOtp, setNeedOtp] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const me = await api<Me>("/auth/login", { body: { username, password, otp: otp || null } });
      qc.setQueryData(["me"], me);
      const next = params.get("next");
      router.replace(me.must_change_password ? "/account?force=1" : next && next.startsWith("/") ? next : "/dashboard");
    } catch (err) {
      if (err instanceof ApiError && err.detail === "mfa_required") {
        setNeedOtp(true);
      } else {
        setError(err instanceof Error ? err.message : "Sign-in failed.");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      <Field label="Username">
        <Input autoFocus autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
      </Field>
      <Field label="Password">
        <Input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
      </Field>
      {needOtp && (
        <Field label="Authenticator code" hint="Enter the 6-digit code from your authenticator app.">
          <Input autoFocus inputMode="numeric" autoComplete="one-time-code" value={otp} onChange={(e) => setOtp(e.target.value)} required />
        </Field>
      )}
      <Alert>{error}</Alert>
      <Button type="submit" loading={busy} className="w-full">
        Sign in
      </Button>
    </form>
  );
}

export default function LoginPage() {
  return (
    <div className="flex min-h-screen">
      <div className="hidden w-[42%] flex-col justify-between bg-brand-900 p-10 text-brand-50 lg:flex">
        <div className="text-sm font-semibold tracking-wide">AD User Manager</div>
        <div>
          <h1 className="text-3xl font-semibold leading-tight">Create and look after Active Directory accounts.</h1>
          <p className="mt-3 max-w-sm text-sm text-brand-200">
            Unique display names and usernames, bulk imports from CSV or Excel, and a full audit trail.
          </p>
        </div>
        <div className="text-xs text-brand-300">Every action is logged.</div>
      </div>
      <div className="flex flex-1 items-center justify-center p-8">
        <div className="w-full max-w-sm">
          <h2 className="mb-6 text-lg font-semibold text-ink-900">Sign in</h2>
          <Suspense>
            <LoginForm />
          </Suspense>
        </div>
      </div>
    </div>
  );
}
