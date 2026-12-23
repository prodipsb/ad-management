"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Alert, Badge, Button, Card, Checkbox, Empty, Field, Input, Modal, PageHeader, SecretBox, Spinner, Table, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { Can } from "@/lib/auth";

type AdUser = {
  guid: string;
  sam: string;
  display_name: string;
  dn: string;
  ou: string;
  given_name: string;
  sn: string;
  upn: string;
  mail: string;
  enabled: boolean;
  locked: boolean;
  department: string;
  title: string;
  office: string;
  phone: string;
  mobile: string;
  company: string;
  employee_id: string;
  description: string;
  when_created: string | null;
  last_logon: string | null;
  groups: string[];
};

function UserState({ u }: { u: AdUser }) {
  return (
    <span className="flex gap-1">
      {u.enabled ? <Badge tone="green">Enabled</Badge> : <Badge>Disabled</Badge>}
      {u.locked && <Badge tone="red">Locked</Badge>}
    </span>
  );
}

function cnOf(dn: string) {
  return dn.split(/(?<!\\),/)[0].replace(/^CN=/i, "");
}

function UserDetail({ guid, onClose }: { guid: string; onClose: () => void }) {
  const qc = useQueryClient();
  const { data: u, isLoading } = useQuery({ queryKey: ["ad-user", guid], queryFn: () => api<AdUser>(`/ad/users/${guid}`) });
  const [secret, setSecret] = useState("");
  const [resetOpen, setResetOpen] = useState(false);
  const [newPw, setNewPw] = useState("");
  const [mustChange, setMustChange] = useState(true);

  const action = useMutation({
    mutationFn: ({ path, body }: { path: string; body?: unknown }) =>
      api<{ user: AdUser; password?: string | null }>(`/ad/users/${guid}/${path}`, { method: "POST", body: body ?? {} }),
    onSuccess: (res) => {
      qc.setQueryData(["ad-user", guid], res.user);
      qc.invalidateQueries({ queryKey: ["ad-search"] });
      if (res.password) setSecret(res.password);
      setResetOpen(false);
      setNewPw("");
    },
  });

  return (
    <Modal open title={u?.display_name || "User"} onClose={onClose} wide>
      {isLoading || !u ? (
        <Spinner />
      ) : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <UserState u={u} />
            <div className="ml-auto flex flex-wrap gap-2">
              <Can perm="ad.user.enable_disable">
                <Button size="sm" variant="secondary" loading={action.isPending}
                  onClick={() => action.mutate({ path: u.enabled ? "disable" : "enable" })}>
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
          {secret && <SecretBox label={`New password for ${u.sam}`} value={secret} />}
          {resetOpen && (
            <div className="space-y-3 rounded-md border border-ink-200 p-3">
              <Field label="New password" hint="Leave empty to generate a strong random password.">
                <Input type="text" value={newPw} onChange={(e) => setNewPw(e.target.value)} autoComplete="off" />
              </Field>
              <Checkbox label="User must change password at next logon" checked={mustChange} onChange={setMustChange} />
              <div className="flex gap-2">
                <Button size="sm" loading={action.isPending}
                  onClick={() => action.mutate({ path: "reset-password", body: { password: newPw, must_change_password: mustChange } })}>
                  Reset password
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setResetOpen(false)}>Cancel</Button>
              </div>
            </div>
          )}
          <dl className="grid grid-cols-[150px_1fr] gap-x-4 gap-y-2 text-sm">
            {[
              ["Logon name", u.sam],
              ["UPN", u.upn],
              ["Email", u.mail],
              ["First / last name", `${u.given_name} ${u.sn}`],
              ["Department", u.department],
              ["Title", u.title],
              ["Office", u.office],
              ["Phone", [u.phone, u.mobile].filter(Boolean).join(" / ")],
              ["Company", u.company],
              ["Employee ID", u.employee_id],
              ["Description", u.description],
              ["Created", fmtDate(u.when_created)],
              ["Last logon", fmtDate(u.last_logon)],
              ["Distinguished name", u.dn],
            ].map(([k, v]) => (
              <div key={k} className="contents">
                <dt className="text-ink-500">{k}</dt>
                <dd className="break-all text-ink-900">{v || "—"}</dd>
              </div>
            ))}
            <dt className="text-ink-500">Groups</dt>
            <dd className="flex flex-wrap gap-1">{u.groups.length ? u.groups.map((g) => <Badge key={g}>{cnOf(g)}</Badge>) : "—"}</dd>
          </dl>
        </div>
      )}
    </Modal>
  );
}

export default function AdUsersPage() {
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const { data, isFetching, error } = useQuery({
    queryKey: ["ad-search", query],
    enabled: query.length >= 2,
    queryFn: () => api<AdUser[]>(`/ad/users?q=${encodeURIComponent(query)}`),
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    setQuery(q.trim());
  }

  return (
    <>
      <PageHeader title="Find users" subtitle="Search Active Directory by display name, logon name, email or employee ID." />
      <Card>
        <form onSubmit={submit} className="mb-4 flex gap-2">
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. Hossain, genex.papri, E10023" autoFocus />
          <Button type="submit" loading={isFetching}><Search className="h-4 w-4" /> Search</Button>
        </form>
        {error && <Alert>{(error as Error).message}</Alert>}
        {!query && <Empty>Enter at least 2 characters.</Empty>}
        {data && data.length === 0 && <Empty>No users found.</Empty>}
        {data && data.length > 0 && (
          <Table>
            <thead>
              <tr>
                <th className={th}>Display name</th><th className={th}>Logon</th><th className={th}>Department</th>
                <th className={th}>OU</th><th className={th}>State</th>
              </tr>
            </thead>
            <tbody>
              {data.map((u) => (
                <tr key={u.guid} className="cursor-pointer hover:bg-ink-50" onClick={() => setOpen(u.guid)}>
                  <td className={td + " font-medium"}>{u.display_name}</td>
                  <td className={td}><code className="text-xs">{u.sam}</code></td>
                  <td className={td}>{u.department || "—"}</td>
                  <td className={td + " max-w-[300px] truncate text-xs text-ink-500"} title={u.ou}>{u.ou}</td>
                  <td className={td}><UserState u={u} /></td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        {data && data.length >= 100 && <div className="mt-2 text-xs text-ink-500">Showing the first 100 matches. Refine the search.</div>}
      </Card>
      {open && <UserDetail guid={open} onClose={() => setOpen(null)} />}
    </>
  );
}
