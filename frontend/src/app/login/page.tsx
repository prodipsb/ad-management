"use client";

import { useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Eye, EyeOff, Loader2, Lock, ShieldCheck, User } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState, type FormEvent, type InputHTMLAttributes, type ReactNode } from "react";
import { Alert } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import type { Me } from "@/lib/auth";

function LoginField({ label, icon, hint, trailing, ...input }: {
  label: string; icon: ReactNode; hint?: string; trailing?: ReactNode;
} & InputHTMLAttributes<HTMLInputElement>) {
  return (
    <div>
      <label htmlFor={input.name} className="mb-1.5 block text-xs font-semibold text-ink-700">{label}</label>
      <div className="flex h-12 items-center gap-2.5 rounded-xl border border-ink-200 bg-white px-3.5 text-ink-400 transition focus-within:border-brand-500 focus-within:ring-4 focus-within:ring-brand-500/15">
        {icon}
        <input id={input.name} {...input} className="h-full w-full min-w-0 bg-transparent text-sm text-ink-900 outline-none placeholder:text-ink-400" />
        {trailing}
      </div>
      {hint && <p className="mt-1 text-xs text-ink-500">{hint}</p>}
    </div>
  );
}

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
  const [show, setShow] = useState(false);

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
      <LoginField label="Username" name="username" icon={<User className="h-[18px] w-[18px]" />} placeholder="Enter your username"
        autoFocus autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
      <LoginField label="Password" name="password" icon={<Lock className="h-[18px] w-[18px]" />} placeholder="Enter your password"
        type={show ? "text" : "password"} autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required
        trailing={
          <button type="button" onClick={() => setShow(!show)} aria-label={show ? "Hide password" : "Show password"} aria-pressed={show}
            className="rounded p-1 hover:text-ink-700">
            {show ? <EyeOff className="h-[18px] w-[18px]" /> : <Eye className="h-[18px] w-[18px]" />}
          </button>
        } />
      {needOtp && (
        <LoginField label="Authenticator code" name="otp" icon={<ShieldCheck className="h-[18px] w-[18px]" />} placeholder="6-digit code"
          hint="Enter the code from your authenticator app." autoFocus inputMode="numeric" autoComplete="one-time-code"
          value={otp} onChange={(e) => setOtp(e.target.value)} required />
      )}
      <Alert>{error}</Alert>
      <button type="submit" disabled={busy}
        className="flex h-12 w-full items-center justify-center gap-2 rounded-xl bg-brand-600 text-[15px] font-semibold text-white shadow-lg shadow-brand-600/30 transition hover:bg-brand-700 disabled:opacity-70">
        Sign in {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <ArrowRight className="h-4 w-4" />}
      </button>
    </form>
  );
}

function Brand({ dark }: { dark?: boolean }) {
  return (
    <div className={`flex items-center gap-2.5 text-base font-semibold ${dark ? "text-white" : "text-ink-900"}`}>
      <span className={`flex h-9 w-9 items-center justify-center rounded-[10px] text-white ${dark ? "bg-brand-500" : "bg-brand-600"}`}>
        <ShieldCheck className="h-5 w-5" />
      </span>
      AD User Manager
    </div>
  );
}

const glass = "rounded-2xl border border-white/15 bg-white/10 p-4 shadow-2xl shadow-black/30";

/** Decoration only: fixed values, because this page is visible before anyone signs in. */
function Preview() {
  return (
    <div aria-hidden className="grid max-w-2xl grid-cols-5 items-start gap-5 text-white">
      <div className={`${glass} col-span-3`}>
        <div className="mb-3 text-xs text-brand-200">Accounts created</div>
        <div className="flex h-28 items-end gap-2">
          {[35, 52, 41, 65, 58, 82, 71, 90, 79, 100].map((h, i) => (
            <span key={i} className="flex-1 rounded-t bg-brand-300" style={{ height: `${h}%`, opacity: 0.6 + h / 250 }} />
          ))}
        </div>
      </div>
      <div className={`${glass} col-span-2 mt-8`}>
        <div className="text-xs text-brand-200">Password resets</div>
        <div className="my-1 text-3xl font-semibold">431</div>
        <svg viewBox="0 0 150 36" className="h-9 w-full">
          <path d="M0,30 L18,24 36,27 54,16 72,20 90,10 108,15 126,6 150,9" fill="none" stroke="#7fb8ff" strokeWidth={2.5} />
        </svg>
      </div>
      <div className={`${glass} col-span-3 ml-8 flex items-center gap-3.5`}>
        <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-emerald-600"><ShieldCheck className="h-6 w-6" /></span>
        <div>
          <div className="text-sm font-semibold">Account created</div>
          <div className="text-xs text-brand-200">genex.rahman · just now</div>
        </div>
      </div>
      <div className={`${glass} col-span-2 mt-6`}>
        <div className="text-xs text-brand-200">Accounts enabled</div>
        <div className="mt-1 text-3xl font-semibold">86%</div>
        <div className="mt-2 h-2 rounded-full bg-white/15"><div className="h-2 w-[86%] rounded-full bg-brand-300" /></div>
      </div>
    </div>
  );
}

export default function LoginPage() {
  return (
    <div className="flex min-h-screen bg-white">
      <div className="hidden w-[55%] flex-col gap-10 bg-[radial-gradient(circle_at_20%_10%,#1f6f67,#0f3532_55%,#08201e)] p-12 lg:flex">
        <Brand dark />
        <div className="my-auto">
          <h1 className="text-4xl font-bold leading-tight text-white">Your Active Directory,<br />under control.</h1>
          <p className="mb-10 mt-3 max-w-md text-[15px] text-brand-200">Create accounts, reset passwords and track every change in one place.</p>
          <Preview />
        </div>
      </div>
      <div className="flex flex-1 items-center justify-center p-8">
        <div className="w-full max-w-sm">
          <div className="mb-10 lg:hidden"><Brand /></div>
          <h2 className="text-[27px] font-bold text-ink-900">Welcome back</h2>
          <p className="mb-7 mt-1 text-sm text-ink-500">Sign in to continue to your dashboard.</p>
          <Suspense>
            <LoginForm />
          </Suspense>
          <p className="mt-5 flex items-center justify-center gap-2 text-xs text-ink-500">
            <Lock className="h-3.5 w-3.5" /> Authorised users only. Every action is logged.
          </p>
        </div>
      </div>
    </div>
  );
}
