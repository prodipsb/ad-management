"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useState } from "react";
import { Alert, Badge, Button, Checkbox, CopyButton, Field, Input, Modal, Select, Spinner } from "./ui";
import { api, fmtDate } from "@/lib/api";
import { Can } from "@/lib/auth";

export type AdUser = {
  guid: string; sam: string; display_name: string; dn: string; ou: string; given_name: string; sn: string; upn: string;
  mail: string; enabled: boolean; locked: boolean; department: string; title: string; office: string; phone: string;
  mobile: string; company: string; employee_id: string; description: string; when_created: string | null;
  last_logon: string | null; groups: string[];
};
type Group = { dn: string; name: string; manageable: boolean };
type Profile = {
  user: AdUser; groups: Group[]; can_manage_groups: boolean; domain: string;
  supervisor: { username: string; since: string } | null;
  requests: { id: number; status: string; created_at: string }[] | null;
  resets: { at: string; by: string; scope: string; result: string; delivery: string }[] | null;
};

export function UserState({ u }: { u: { enabled: boolean; locked: boolean } }) {
  return (
    <span className="flex gap-1">
      {u.enabled ? <Badge tone="green">Enabled</Badge> : <Badge>Disabled</Badge>}
      {u.locked && <Badge tone="red">Locked</Badge>}
    </span>
  );
}

function GroupEditor({ guid, groups, canManage }: { guid: string; groups: Group[]; canManage: boolean }) {
  const qc = useQueryClient();
  const [pick, setPick] = useState("");
  const [term, setTerm] = useState("");
  const found = useQuery({
    queryKey: ["group-find", term], enabled: canManage && term.length >= 2,
    queryFn: () => api<{ name: string; dn: string }[]>(`/ad/groups?q=${encodeURIComponent(term)}`),
  });
  const refresh = () => { qc.invalidateQueries({ queryKey: ["ad-profile", guid] }); qc.invalidateQueries({ queryKey: ["group-members"] }); };
  const add = useMutation({
    mutationFn: () => api(`/ad/users/${guid}/groups`, { body: { group_dn: pick } }),
    onSuccess: () => { setPick(""); setTerm(""); refresh(); },
  });
  const remove = useMutation({
    mutationFn: (dn: string) => api(`/ad/users/${guid}/groups?group_dn=${encodeURIComponent(dn)}`, { method: "DELETE" }),
    onSuccess: refresh,
  });
  const have = new Set(groups.map((g) => g.dn.toLowerCase()));
  const options = (found.data ?? []).filter((g) => !have.has(g.dn.toLowerCase()));

  return (
    <div>
      <div className="flex flex-wrap gap-1">
        {groups.length ? groups.map((g) => (
          <span key={g.dn} className="inline-flex items-center gap-1 rounded-full bg-ink-100 px-2 py-0.5 text-xs text-ink-800"
            title={g.manageable ? g.dn : `${g.dn}\nCannot be changed from here`}>
            {g.name}
            {canManage && g.manageable && (
              <button aria-label={`Remove from ${g.name}`} disabled={remove.isPending} className="text-ink-500 hover:text-red-600"
                onClick={() => confirm(`Remove this user from “${g.name}”?`) && remove.mutate(g.dn)}>
                <X className="h-3 w-3" />
              </button>
            )}
          </span>
        )) : "—"}
      </div>
      {canManage && (
        <div className="mt-3 space-y-2">
          <div className="flex gap-2">
            <Input placeholder="Find a group to add…" value={term} onChange={(e) => { setTerm(e.target.value); setPick(""); }} />
            <Select value={pick} onChange={(e) => setPick(e.target.value)} disabled={!options.length}>
              <option value="">{options.length ? "Choose…" : term.length >= 2 ? "No match" : "—"}</option>
              {options.map((g) => <option key={g.dn} value={g.dn}>{g.name}</option>)}
            </Select>
            <Button size="sm" disabled={!pick} loading={add.isPending} onClick={() => add.mutate()}>Add</Button>
          </div>
          {(add.error || remove.error) && <Alert>{((add.error || remove.error) as Error).message}</Alert>}
        </div>
      )}
    </div>
  );
}

type Credentials = {
  username: string; password: string;
  mail: { to: string; status: "sent" | "no_address" | "not_configured" | "failed"; error: string };
};

function CredentialsDialog({ c, onClose }: { c: Credentials; onClose: () => void }) {
  return (
    <Modal open title="Password reset" onClose={onClose} footer={<Button onClick={onClose}>Done</Button>}>
      <div className="space-y-3">
        {([["Username", c.username], ["Password", c.password]] as const).map(([label, value]) => (
          <div key={label}>
            <div className="mb-1 text-xs font-medium text-ink-500">{label}</div>
            <div className="flex items-center gap-2 rounded-md bg-ink-50 px-3 py-1.5">
              <code className="flex-1 break-all font-mono text-sm text-ink-900">{value}</code>
              <CopyButton value={value} label={label.toLowerCase()} />
            </div>
          </div>
        ))}
        {c.mail.status === "sent" && <Alert tone="green">Username and password were e-mailed to {c.mail.to}.</Alert>}
        {c.mail.status === "no_address" && <Alert tone="amber">User mail not set. Nothing was e-mailed.</Alert>}
        {c.mail.status === "not_configured" && <Alert tone="amber">Mail is not configured (Admin → Mail settings). Nothing was e-mailed.</Alert>}
        {c.mail.status === "failed" && <Alert>The e-mail to {c.mail.to} could not be sent. {c.mail.error}</Alert>}
        <p className="text-xs text-ink-500">The password is not shown again after you close this window.</p>
      </div>
    </Modal>
  );
}

const EDITABLE = [
  ["given_name", "First name"], ["sn", "Last name"], ["display_name", "Display name"], ["mail", "Email"],
  ["department", "Department"], ["title", "Title"], ["office", "Office"], ["phone", "Phone"], ["mobile", "Mobile"],
  ["company", "Company"], ["employee_id", "Employee ID"], ["description", "Description"],
] as const;

function EditDialog({ user, onClose }: { user: AdUser; onClose: () => void }) {
  const qc = useQueryClient();
  const [form, setForm] = useState<Record<string, string>>(() => Object.fromEntries(EDITABLE.map(([k]) => [k, user[k] ?? ""])));
  const save = useMutation({
    mutationFn: () => api(`/ad/users/${user.guid}`, {
      method: "PATCH",
      body: Object.fromEntries(EDITABLE.filter(([k]) => form[k] !== (user[k] ?? "")).map(([k]) => [k, form[k]])),
    }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["ad-profile", user.guid] });
      qc.invalidateQueries({ queryKey: ["ad-search"] });
      onClose();
    },
  });
  return (
    <Modal open title={`Edit ${user.sam}`} onClose={onClose}
      footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button loading={save.isPending} onClick={() => save.mutate()}>Save</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        {EDITABLE.map(([k, label]) => (
          <Field key={k} label={label} className={k === "description" ? "sm:col-span-2" : undefined}>
            <Input type={k === "mail" ? "email" : "text"} value={form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.value })} />
          </Field>
        ))}
      </div>
      {save.error && <div className="mt-3"><Alert>{(save.error as Error).message}</Alert></div>}
    </Modal>
  );
}

export default function UserProfile({ guid, onClose }: { guid: string; onClose: () => void }) {
  const qc = useQueryClient();
  const { data: p, isLoading, error } = useQuery({ queryKey: ["ad-profile", guid], queryFn: () => api<Profile>(`/ad/users/${guid}/profile`) });
  const [credentials, setCredentials] = useState<Credentials | null>(null);
  const [editing, setEditing] = useState(false);
  const [resetOpen, setResetOpen] = useState(false);
  const [newPw, setNewPw] = useState("");
  const [mustChange, setMustChange] = useState(true);

  const action = useMutation({
    mutationFn: ({ path, body }: { path: string; body?: unknown }) =>
      api<{ user: AdUser } & Partial<Credentials>>(`/ad/users/${guid}/${path}`, { method: "POST", body: body ?? {} }),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: ["ad-profile", guid] });
      qc.invalidateQueries({ queryKey: ["ad-search"] });
      if (res.password && res.username && res.mail) setCredentials({ username: res.username, password: res.password, mail: res.mail });
      setResetOpen(false);
      setNewPw("");
    },
  });

  const u = p?.user;
  return (
    <Modal open title={u?.display_name || "User"} onClose={credentials || editing ? () => undefined : onClose} wide>
      {error ? <Alert>{(error as Error).message}</Alert> : isLoading || !u || !p ? <Spinner /> : (
        <div className="space-y-5">
          <div className="flex flex-wrap items-center gap-2">
            <UserState u={u} />
            <span className="text-xs text-ink-500">{p.domain}</span>
            <div className="ml-auto flex flex-wrap gap-2">
              <Can perm="ad.user.edit">
                <Button size="sm" variant="secondary" onClick={() => setEditing(true)}>Edit</Button>
              </Can>
              <Can perm="ad.user.enable_disable">
                <Button size="sm" variant="secondary" loading={action.isPending} onClick={() => action.mutate({ path: u.enabled ? "disable" : "enable" })}>
                  {u.enabled ? "Disable" : "Enable"}
                </Button>
              </Can>
              <Can perm="ad.user.unlock">
                {u.locked && <Button size="sm" variant="secondary" onClick={() => action.mutate({ path: "unlock" })}>Unlock</Button>}
              </Can>
              <Can perm="ad.user.reset_password">
                <Button size="sm" variant="secondary" onClick={() => setResetOpen(true)}>Reset password</Button>
              </Can>
            </div>
          </div>
          {action.error && <Alert>{(action.error as Error).message}</Alert>}
          {credentials && <CredentialsDialog c={credentials} onClose={() => setCredentials(null)} />}
          {editing && <EditDialog user={u} onClose={() => setEditing(false)} />}
          {resetOpen && (
            <div className="space-y-3 rounded-md border border-ink-200 p-3">
              <Field label="New password" hint="Leave empty to generate a strong random password.">
                <Input type="text" value={newPw} onChange={(e) => setNewPw(e.target.value)} autoComplete="off" />
              </Field>
              <Checkbox label="User must change password at next logon" checked={mustChange} onChange={setMustChange} />
              <div className="flex gap-2">
                <Button size="sm" loading={action.isPending} onClick={() => action.mutate({ path: "reset-password", body: { password: newPw, must_change_password: mustChange } })}>Reset password</Button>
                <Button size="sm" variant="ghost" onClick={() => setResetOpen(false)}>Cancel</Button>
              </div>
            </div>
          )}
          <dl className="grid grid-cols-[150px_1fr] gap-x-4 gap-y-2 text-sm">
            {[
              ["Username", u.sam], ["UPN", u.upn], ["Email", u.mail], ["First / last name", `${u.given_name} ${u.sn}`],
              ["Department", u.department], ["Title", u.title], ["Office", u.office],
              ["Phone", [u.phone, u.mobile].filter(Boolean).join(" / ")], ["Company", u.company], ["Employee ID", u.employee_id],
              ["Description", u.description], ["Created", fmtDate(u.when_created)], ["Last logon", fmtDate(u.last_logon)],
              ["Distinguished name", u.dn],
              ...(p.supervisor ? [["Supervisor", `${p.supervisor.username} (since ${fmtDate(p.supervisor.since)})`]] : []),
            ].map(([k, v]) => (
              <div key={k} className="contents"><dt className="text-ink-500">{k}</dt><dd className="break-all text-ink-900">{v || "—"}</dd></div>
            ))}
          </dl>
          <div>
            <div className="mb-1 text-xs font-medium uppercase tracking-wide text-ink-500">Groups</div>
            <GroupEditor guid={guid} groups={p.groups} canManage={p.can_manage_groups} />
          </div>
          {p.requests && p.requests.length > 0 && (
            <div>
              <div className="mb-1 text-xs font-medium uppercase tracking-wide text-ink-500">Provisioning requests</div>
              <ul className="text-sm">{p.requests.map((r) => <li key={r.id}><a className="text-brand-600 hover:underline" href={`/requests/${r.id}`}>#{r.id}</a> · {r.status.replace(/_/g, " ")} · {fmtDate(r.created_at)}</li>)}</ul>
            </div>
          )}
          {p.resets && p.resets.length > 0 && (
            <div>
              <div className="mb-1 text-xs font-medium uppercase tracking-wide text-ink-500">Recent password resets</div>
              <ul className="text-sm">{p.resets.map((r, i) => <li key={i}>{fmtDate(r.at)} · by {r.by} ({r.scope}) · reset {r.result}, e-mail {r.delivery}</li>)}</ul>
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}
