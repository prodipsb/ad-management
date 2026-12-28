"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Alert, Button, Card, Field, Input, PageHeader, Select, Spinner } from "@/components/ui";
import { api } from "@/lib/api";

type S = {
  host: string; port: number; tls_mode: string; username: string; sender: string;
  has_password: boolean; source: "app" | "env"; configured: boolean;
};

export default function MailSettingsPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["mail-settings"], queryFn: () => api<S>("/settings/mail") });
  const [s, setS] = useState<S | null>(null);
  const [pw, setPw] = useState("");
  const [to, setTo] = useState("");
  useEffect(() => { if (q.data) setS(q.data); }, [q.data]);

  const save = useMutation({
    mutationFn: () => api<S>("/settings/mail", {
      method: "PUT",
      body: { host: s!.host, port: s!.port, tls_mode: s!.tls_mode, username: s!.username, sender: s!.sender, password: pw || null },
    }),
    onSuccess: (res) => { setPw(""); qc.setQueryData(["mail-settings"], res); },
  });
  const test = useMutation({ mutationFn: () => api<{ ok: boolean; message: string }>("/settings/mail/test", { body: { to } }) });

  if (q.error) return <Alert>{(q.error as Error).message}</Alert>;
  if (!s) return <Spinner />;
  const set = (patch: Partial<S>) => setS({ ...s, ...patch });

  return (
    <>
      <PageHeader title="Mail settings" subtitle="The SMTP server used for password e-mails and security alerts, for all domains."
        actions={<Button loading={save.isPending} onClick={() => save.mutate()}>Save</Button>} />
      <div className="mb-4 space-y-2">
        {save.error && <Alert>{(save.error as Error).message}</Alert>}
        {save.isSuccess && <Alert tone="green">Saved.</Alert>}
        {!s.configured && <Alert tone="amber">Mail is not configured yet, so nothing is e-mailed.</Alert>}
        {s.configured && s.source === "env" && <Alert tone="blue">These values come from the server&apos;s .env file. Saving here replaces them.</Alert>}
      </div>
      <div className="grid gap-6 xl:grid-cols-2">
        <Card title="SMTP server">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Server" className="sm:col-span-2"><Input value={s.host} onChange={(e) => set({ host: e.target.value })} placeholder="smtp.office365.com" /></Field>
            <Field label="Port"><Input type="number" value={String(s.port)} onChange={(e) => set({ port: Number(e.target.value) })} /></Field>
            <Field label="Security">
              <Select value={s.tls_mode === "ssl" ? "ssl" : "starttls"} onChange={(e) => set({ tls_mode: e.target.value })}>
                <option value="starttls">STARTTLS (usually port 587)</option>
                <option value="ssl">SSL/TLS (usually port 465)</option>
              </Select>
            </Field>
            <Field label="Username" hint="Leave empty for a relay without sign-in."><Input autoComplete="off" value={s.username} onChange={(e) => set({ username: e.target.value })} /></Field>
            <Field label="Password" hint={s.has_password ? "Stored. Leave empty to keep it." : undefined}><Input type="password" autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} /></Field>
            <Field label="Sender address" className="sm:col-span-2"><Input type="email" value={s.sender} onChange={(e) => set({ sender: e.target.value })} placeholder="ad-admin@example.com" /></Field>
          </div>
        </Card>
        <Card title="Send a test e-mail">
          <p className="mb-3 text-sm text-ink-600">Save first: the test uses the saved settings.</p>
          <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); test.mutate(); }}>
            <Input type="email" required value={to} onChange={(e) => setTo(e.target.value)} placeholder="you@example.com" />
            <Button type="submit" variant="secondary" loading={test.isPending}>Send test</Button>
          </form>
          <div className="mt-3 space-y-2">
            {test.data && <Alert tone={test.data.ok ? "green" : "red"}>{test.data.message}</Alert>}
            {test.error && <Alert>{(test.error as Error).message}</Alert>}
          </div>
        </Card>
      </div>
    </>
  );
}
