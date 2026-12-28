"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Alert, Button, Card, Checkbox, Field, Input, PageHeader, Select, Spinner } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useDomain } from "@/lib/domain";

type S = {
  mode: string; hosts: string; port: number; use_ssl: boolean; verify_cert: boolean; base_dn: string; bind_dn: string;
  upn_suffix: string; mail_domain: string; default_ou: string; groups_ou: string; login_prefix: string; username_max_len: number;
  username_min_len: number; enforce_min_len: boolean; display_separator: string; display_max_suffix: number;
  login_max_suffix: number; has_bind_password: boolean; updated_at: string;
};

export default function SettingsPage() {
  const qc = useQueryClient();
  const { domain } = useDomain();
  const q = useQuery({ queryKey: ["ad-settings"], queryFn: () => api<S>("/settings/ad") });
  const [s, setS] = useState<S | null>(null);
  const [pw, setPw] = useState("");
  useEffect(() => { if (q.data) setS(q.data); }, [q.data]);

  const save = useMutation({
    mutationFn: () => api<S>("/settings/ad", { method: "PUT", body: { ...s, bind_password: pw || null } }),
    onSuccess: (res) => { setPw(""); qc.setQueryData(["ad-settings"], res); qc.invalidateQueries({ queryKey: ["dashboard"] }); qc.invalidateQueries({ queryKey: ["domains"] }); },
  });
  const test = useMutation({ mutationFn: () => api<{ ok: boolean; message: string; warning: string | null }>("/settings/ad/test", { method: "POST" }) });

  if (!s) return <Spinner />;
  const set = <K extends keyof S>(k: K, v: S[K]) => setS({ ...s, [k]: v });
  const txt = (k: keyof S) => ({ value: String(s[k] ?? ""), onChange: (e: { target: { value: string } }) => set(k, e.target.value as never) });
  const num = (k: keyof S) => ({ type: "number", value: String(s[k]), onChange: (e: { target: { value: string } }) => set(k, Number(e.target.value) as never) });
  const example = (n: number) => `Papri Mondal${s.display_separator}${n}`;

  return (
    <>
      <PageHeader title={`AD settings — ${domain?.name ?? ""}`} subtitle={`Last changed ${fmtDate(s.updated_at)}. These settings apply to this domain only; switch domain in the sidebar to edit another.`}
        actions={<>
          <Button variant="secondary" loading={test.isPending} onClick={() => test.mutate()}>Test saved settings</Button>
          <Button loading={save.isPending} onClick={() => save.mutate()}>Save</Button>
        </>} />
      <div className="mb-4 space-y-2">
        {save.error && <Alert>{(save.error as Error).message}</Alert>}
        {save.isSuccess && <Alert tone="green">Saved.</Alert>}
        {test.data && <Alert tone={test.data.ok ? "green" : "red"}>{test.data.message}</Alert>}
        {test.data?.warning && <Alert tone="amber">{test.data.warning}</Alert>}
        {test.error && <Alert>{(test.error as Error).message}</Alert>}
      </div>
      <div className="grid gap-6 xl:grid-cols-2">
        <Card title="Connection">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Mode" className="sm:col-span-2" hint="Mock = built-in test directory. LDAP = your real domain controllers.">
              <Select {...txt("mode")}><option value="mock">Mock (test)</option><option value="ldap">LDAP / Active Directory</option></Select>
            </Field>
            <Field label="Domain controllers" className="sm:col-span-2" hint="Comma separated; tried in order.">
              <Input {...txt("hosts")} placeholder="dc1.example.com, dc2.example.com" />
            </Field>
            <Field label="Port"><Input {...num("port")} /></Field>
            <div className="flex flex-col justify-end gap-2 pb-1">
              <Checkbox label="Use LDAPS (required to set passwords)" checked={s.use_ssl} onChange={(v) => set("use_ssl", v)} />
              <Checkbox label="Verify certificate (certs/ad-ca.pem)" checked={s.verify_cert} onChange={(v) => set("verify_cert", v)} />
            </div>
            <Field label="Base DN" className="sm:col-span-2"><Input {...txt("base_dn")} /></Field>
            <Field label="Service account (bind DN or user@domain)" className="sm:col-span-2"><Input {...txt("bind_dn")} placeholder="svc-admgr@example.com" /></Field>
            <Field label="Service account password" className="sm:col-span-2" hint={s.has_bind_password ? "A password is stored (encrypted). Leave empty to keep it." : "No password stored yet."}>
              <Input type="password" value={pw} onChange={(e) => setPw(e.target.value)} autoComplete="new-password" />
            </Field>
            <Field label="UPN suffix" hint="UPN = username@this"><Input {...txt("upn_suffix")} placeholder="example.com" /></Field>
            <Field label="Email domain" className="sm:col-span-2" hint="Email = username@this, unless one is entered. Empty = no automatic email.">
              <Input {...txt("mail_domain")} placeholder="example.com" />
            </Field>
            <Field label="Default OU for new users" className="sm:col-span-2"><Input {...txt("default_ou")} /></Field>
            <Field label="Groups OU" className="sm:col-span-2" hint="Only groups below this OU can be listed and assigned. Keeps built-in groups such as Domain Admins out of reach. Empty = whole domain.">
              <Input {...txt("groups_ou")} placeholder="OU=Groups,DC=example,DC=com" />
            </Field>
          </div>
        </Card>
        <Card title="Naming rules">
          <p className="mb-4 text-sm text-ink-500">Same rules as users_suggest_script_Version-02.ps1. Login = prefix + firstname+lastname, or initial+lastname when too long, then a number if taken.</p>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Username prefix"><Input {...txt("login_prefix")} /></Field>
            <Field label="Max username length (after prefix)" hint={`Prefix + this must be ≤ 20 (now ${s.login_prefix.length + s.username_max_len}).`}><Input {...num("username_max_len")} /></Field>
            <Field label="Min username length"><Input {...num("username_min_len")} /></Field>
            <div className="flex items-end pb-2"><Checkbox label="Reject shorter usernames" checked={s.enforce_min_len} onChange={(v) => set("enforce_min_len", v)} /></div>
            <Field label="Display name number separator" hint={`Example: ${example(1)}, ${example(2)}`}>
              <Select value={s.display_separator} onChange={(e) => set("display_separator", e.target.value)}>
                <option value="">None (Papri Mondal1)</option>
                <option value=" ">Space (Papri Mondal 1)</option>
              </Select>
            </Field>
            <div />
            <Field label="Highest display name number"><Input {...num("display_max_suffix")} /></Field>
            <Field label="Highest username number"><Input {...num("login_max_suffix")} /></Field>
          </div>
        </Card>
      </div>
    </>
  );
}
