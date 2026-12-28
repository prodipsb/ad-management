"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState, type FormEvent } from "react";
import { Alert, Badge, Button, Card, Field, Input, PageHeader } from "@/components/ui";
import { api } from "@/lib/api";
import { type Me, useMe } from "@/lib/auth";

function Account() {
  const { data: me } = useMe();
  const qc = useQueryClient();
  const router = useRouter();
  const forced = useSearchParams().get("force") === "1" || me?.must_change_password;
  const [pw, setPw] = useState({ current_password: "", new_password: "", confirm: "" });
  const [setup, setSetup] = useState<{ secret: string; qr_svg_data_url: string } | null>(null);
  const [otp, setOtp] = useState("");
  const [disable, setDisable] = useState({ password: "", otp: "" });

  const change = useMutation({
    mutationFn: () => api<Me>("/auth/change-password", { body: { current_password: pw.current_password, new_password: pw.new_password } }),
    onSuccess: (res) => {
      qc.setQueryData(["me"], res);
      qc.resetQueries({ queryKey: ["domains"] }); // refused while the password change was pending
      setPw({ current_password: "", new_password: "", confirm: "" });
      if (forced) router.replace("/dashboard");
    },
  });
  const start = useMutation({ mutationFn: () => api<{ secret: string; qr_svg_data_url: string }>("/auth/mfa/setup", { method: "POST" }), onSuccess: setSetup });
  const enable = useMutation({ mutationFn: () => api<Me>("/auth/mfa/enable", { body: { otp } }), onSuccess: (res) => { qc.setQueryData(["me"], res); setSetup(null); setOtp(""); } });
  const off = useMutation({ mutationFn: () => api<Me>("/auth/mfa/disable", { body: disable }), onSuccess: (res) => { qc.setQueryData(["me"], res); setDisable({ password: "", otp: "" }); } });

  function submit(e: FormEvent) {
    e.preventDefault();
    if (pw.new_password !== pw.confirm) return;
    change.mutate();
  }
  if (!me) return null;
  const mismatch = pw.confirm && pw.new_password !== pw.confirm;

  return (
    <>
      <PageHeader title="My account" subtitle={`${me.username} · ${me.roles.join(", ") || "no role"}`} />
      {forced && <div className="mb-4"><Alert tone="amber">Choose a new password before you continue.</Alert></div>}
      <div className="grid gap-6 xl:grid-cols-2">
        {me.auth_source === "local" ? (
          <Card title="Change password">
            <form onSubmit={submit} className="space-y-4">
              <Field label="Current password"><Input type="password" autoComplete="current-password" value={pw.current_password} onChange={(e) => setPw({ ...pw, current_password: e.target.value })} required /></Field>
              <Field label="New password" hint="At least 10 characters with upper case, lower case and a digit.">
                <Input type="password" autoComplete="new-password" value={pw.new_password} onChange={(e) => setPw({ ...pw, new_password: e.target.value })} required />
              </Field>
              <Field label="Repeat new password"><Input type="password" autoComplete="new-password" value={pw.confirm} onChange={(e) => setPw({ ...pw, confirm: e.target.value })} required /></Field>
              {mismatch && <Alert tone="amber">The passwords do not match.</Alert>}
              {change.error && <Alert>{(change.error as Error).message}</Alert>}
              {change.isSuccess && <Alert tone="green">Password changed.</Alert>}
              <Button type="submit" loading={change.isPending} disabled={!!mismatch}>Change password</Button>
            </form>
          </Card>
        ) : (
          <Card title="Password"><p className="text-sm text-ink-600">You sign in with your Active Directory password. Change it in Windows.</p></Card>
        )}

        {!forced && (
          <Card title={<span className="flex items-center gap-2">Two-factor sign-in {me.mfa_enabled ? <Badge tone="green">On</Badge> : <Badge>Off</Badge>}</span>}>
            {me.mfa_enabled ? (
              <div className="space-y-3">
                <p className="text-sm text-ink-600">To turn it off, confirm with your password and a current code.</p>
                {me.auth_source === "local" && <Field label="Password"><Input type="password" value={disable.password} onChange={(e) => setDisable({ ...disable, password: e.target.value })} /></Field>}
                <Field label="Code"><Input inputMode="numeric" value={disable.otp} onChange={(e) => setDisable({ ...disable, otp: e.target.value })} /></Field>
                {off.error && <Alert>{(off.error as Error).message}</Alert>}
                <Button variant="danger" loading={off.isPending} onClick={() => off.mutate()}>Turn off</Button>
              </div>
            ) : setup ? (
              <div className="space-y-3">
                <p className="text-sm text-ink-600">Scan with Microsoft Authenticator, Google Authenticator or similar, then enter the 6-digit code.</p>
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img src={setup.qr_svg_data_url} alt="QR code" className="h-44 w-44 rounded border border-ink-200 bg-white p-2" />
                <div className="text-xs text-ink-500">Or enter this key: <code className="text-ink-800">{setup.secret}</code></div>
                <Field label="Code"><Input inputMode="numeric" value={otp} onChange={(e) => setOtp(e.target.value)} /></Field>
                {enable.error && <Alert>{(enable.error as Error).message}</Alert>}
                <Button loading={enable.isPending} onClick={() => enable.mutate()}>Turn on</Button>
              </div>
            ) : (
              <div className="space-y-3">
                <p className="text-sm text-ink-600">Ask for a code from your phone at every sign-in. Recommended for admins.</p>
                {start.error && <Alert>{(start.error as Error).message}</Alert>}
                <Button loading={start.isPending} onClick={() => start.mutate()}>Set up</Button>
              </div>
            )}
          </Card>
        )}
      </div>
    </>
  );
}

export default function AccountPage() {
  return <Suspense><Account /></Suspense>;
}
