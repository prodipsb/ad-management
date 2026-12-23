"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useState } from "react";
import { Alert, Badge, Button, Card, Checkbox, Field, Input, Modal, PageHeader, SecretBox, Select, Spinner, Table, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useMe } from "@/lib/auth";

type AppUser = {
  id: number; username: string; full_name: string; email: string | null; auth_source: string; is_active: boolean;
  mfa_enabled: boolean; must_change_password: boolean; locked: boolean; last_login_at: string | null;
  roles: { id: number; name: string }[]; domains: { id: number; name: string }[];
};
type RoleOpt = { id: number; name: string };
type DomOpt = { id: number; name: string; is_active: boolean };

const blank = { username: "", full_name: "", email: "", auth_source: "local", password: "", is_active: true, role_ids: [] as number[], domain_ids: [] as number[] };

export default function AppUsersPage() {
  const qc = useQueryClient();
  const { data: me } = useMe();
  const users = useQuery({ queryKey: ["app-users"], queryFn: () => api<AppUser[]>("/admin/users") });
  const roles = useQuery({ queryKey: ["role-options"], queryFn: () => api<RoleOpt[]>("/admin/roles/options") });
  const doms = useQuery({ queryKey: ["domain-options"], queryFn: () => api<DomOpt[]>("/admin/domains/options") });
  const [edit, setEdit] = useState<AppUser | "new" | null>(null);
  const [form, setForm] = useState(blank);
  const [secret, setSecret] = useState<{ user: string; pw: string } | null>(null);

  const done = () => qc.invalidateQueries({ queryKey: ["app-users"] });
  const save = useMutation({
    mutationFn: () =>
      edit === "new"
        ? api<AppUser & { temporary_password: string | null }>("/admin/users", { body: { ...form, email: form.email || null, password: form.password || null } })
        : api<AppUser>(`/admin/users/${(edit as AppUser).id}`, {
            method: "PATCH",
            body: { full_name: form.full_name, email: form.email, is_active: form.is_active, role_ids: form.role_ids, domain_ids: form.domain_ids },
          }),
    onSuccess: (res) => {
      const pw = (res as { temporary_password?: string | null }).temporary_password;
      if (pw) setSecret({ user: res.username, pw });
      setEdit(null);
      done();
    },
  });
  const op = useMutation({
    mutationFn: ({ u, path, method }: { u: AppUser; path: string; method?: string }) =>
      api<{ temporary_password?: string }>(`/admin/users/${u.id}${path}`, { method: method || "POST" }),
    onSuccess: (res, v) => {
      if (res?.temporary_password) setSecret({ user: v.u.username, pw: res.temporary_password });
      done();
    },
  });

  function open(u: AppUser | "new") {
    save.reset();
    setEdit(u);
    setForm(u === "new" ? blank : { ...blank, username: u.username, full_name: u.full_name, email: u.email || "", auth_source: u.auth_source, is_active: u.is_active, role_ids: u.roles.map((r) => r.id), domain_ids: u.domains.map((d) => d.id) });
  }

  return (
    <>
      <PageHeader title="App users" subtitle="People who can sign in to this application, and their roles."
        actions={<Button onClick={() => open("new")}><Plus className="h-4 w-4" /> Add user</Button>} />
      {secret && <div className="mb-4"><SecretBox label={`Temporary password for ${secret.user} (must change at first sign-in)`} value={secret.pw} /></div>}
      {op.error && <div className="mb-4"><Alert>{(op.error as Error).message}</Alert></div>}
      <Card>
        {users.isLoading ? <Spinner /> : (
          <Table>
            <thead>
              <tr><th className={th}>User</th><th className={th}>Roles</th><th className={th}>Domains</th><th className={th}>Sign-in</th><th className={th}>State</th><th className={th}>Last login</th><th className={th}></th></tr>
            </thead>
            <tbody>
              {users.data?.map((u) => (
                <tr key={u.id}>
                  <td className={td}><div className="font-medium">{u.username}</div><div className="text-xs text-ink-500">{u.full_name} {u.email && `· ${u.email}`}</div></td>
                  <td className={td}><div className="flex flex-wrap gap-1">{u.roles.map((r) => <Badge key={r.id} tone="blue">{r.name}</Badge>)}</div></td>
                  <td className={td}><div className="flex flex-wrap gap-1">{u.domains.length ? u.domains.map((d) => <Badge key={d.id}>{d.name}</Badge>) : <span className="text-xs text-ink-500">none</span>}</div></td>
                  <td className={td}>{u.auth_source === "ad" ? "AD password" : "Local"}{u.mfa_enabled && <span className="ml-1"><Badge tone="green">MFA</Badge></span>}</td>
                  <td className={td}>
                    <div className="flex flex-wrap gap-1">
                      {u.is_active ? <Badge tone="green">Active</Badge> : <Badge>Inactive</Badge>}
                      {u.locked && <Badge tone="red">Locked</Badge>}
                      {u.must_change_password && <Badge tone="amber">Must change password</Badge>}
                    </div>
                  </td>
                  <td className={td + " whitespace-nowrap"}>{fmtDate(u.last_login_at)}</td>
                  <td className={td + " whitespace-nowrap text-right"}>
                    <Button size="sm" variant="ghost" onClick={() => open(u)}>Edit</Button>
                    {u.locked && <Button size="sm" variant="ghost" onClick={() => op.mutate({ u, path: "/unlock" })}>Unlock</Button>}
                    {u.auth_source === "local" && <Button size="sm" variant="ghost" onClick={() => confirm(`Reset the password of ${u.username}?`) && op.mutate({ u, path: "/reset-password" })}>Reset password</Button>}
                    {u.mfa_enabled && <Button size="sm" variant="ghost" onClick={() => confirm(`Remove MFA from ${u.username}?`) && op.mutate({ u, path: "/reset-mfa" })}>Reset MFA</Button>}
                    {u.id !== me?.id && <Button size="sm" variant="ghost" className="text-red-600" onClick={() => confirm(`Delete ${u.username}? This cannot be undone.`) && op.mutate({ u, path: "", method: "DELETE" })}>Delete</Button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>

      <Modal open={!!edit} title={edit === "new" ? "Add user" : `Edit ${form.username}`} onClose={() => setEdit(null)}
        footer={<><Button variant="secondary" onClick={() => setEdit(null)}>Cancel</Button><Button loading={save.isPending} onClick={() => save.mutate()}>Save</Button></>}>
        <div className="space-y-4">
          <Field label="Username"><Input value={form.username} disabled={edit !== "new"} onChange={(e) => setForm({ ...form, username: e.target.value })} /></Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Full name"><Input value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} /></Field>
            <Field label="Email"><Input type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></Field>
          </div>
          {edit === "new" && (
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Sign-in with">
                <Select value={form.auth_source} onChange={(e) => setForm({ ...form, auth_source: e.target.value })}>
                  <option value="local">Local password</option>
                  <option value="ad">AD password (username = AD logon name)</option>
                </Select>
              </Field>
              {form.auth_source === "local" && (
                <Field label="Password" hint="Empty = generate a temporary one.">
                  <Input value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} autoComplete="new-password" />
                </Field>
              )}
            </div>
          )}
          <div>
            <div className="mb-1 text-xs font-medium uppercase tracking-wide text-ink-500">Roles</div>
            <div className="flex flex-wrap gap-4">
              {roles.data?.map((r) => (
                <Checkbox key={r.id} label={r.name} checked={form.role_ids.includes(r.id)}
                  onChange={(on) => setForm({ ...form, role_ids: on ? [...form.role_ids, r.id] : form.role_ids.filter((x) => x !== r.id) })} />
              ))}
            </div>
          </div>
          <div>
            <div className="mb-1 text-xs font-medium uppercase tracking-wide text-ink-500">Domains</div>
            <div className="flex flex-wrap gap-4">
              {doms.data?.map((d) => (
                <Checkbox key={d.id} label={d.name + (d.is_active ? "" : " (disabled)")} checked={form.domain_ids.includes(d.id)}
                  onChange={(on) => setForm({ ...form, domain_ids: on ? [...form.domain_ids, d.id] : form.domain_ids.filter((x) => x !== d.id) })} />
              ))}
            </div>
            <p className="mt-1 text-xs text-ink-500">The user can only see and act in the domains ticked here. Roles with “Add, disable and remove AD domains” see all of them.</p>
          </div>
          <Checkbox label="Active" checked={form.is_active} onChange={(v) => setForm({ ...form, is_active: v })} />
          {save.error && <Alert>{(save.error as Error).message}</Alert>}
        </div>
      </Modal>
    </>
  );
}
