"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Alert, Badge, Button, Card, Empty, Field, Input, Modal, PageHeader, Select, Spinner, Table, td, th } from "@/components/ui";
import UserProfile from "@/components/UserProfile";
import { api, ApiError } from "@/lib/api";
import { useCan } from "@/lib/auth";

type Group = { name: string; dn: string; description?: string; scope?: string; category?: string; member_count?: number; manageable?: boolean };
type Dialog = { kind: "create" } | { kind: "edit"; g: Group } | { kind: "delete"; g: Group; needForce?: number } | null;
type Members = { group: { dn: string; name: string; manageable: boolean }; members: { guid: string; sam: string; display_name: string; enabled: boolean; department: string }[] };

export default function GroupsPage() {
  const [q, setQ] = useState("");
  const [sel, setSel] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const groups = useQuery({ queryKey: ["groups", q], queryFn: () => api<Group[]>(`/ad/groups?q=${encodeURIComponent(q.trim())}`) });
  const members = useQuery({
    queryKey: ["group-members", sel], enabled: !!sel,
    queryFn: () => api<Members>(`/ad/group-members?group_dn=${encodeURIComponent(sel!)}`),
  });

  const qc = useQueryClient();
  const can = useCan();
  const admin = can("ad.group.admin");
  const [dlg, setDlg] = useState<Dialog>(null);
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const [scope, setScope] = useState("global");
  const [category, setCategory] = useState("security");
  const [err, setErr] = useState("");
  const refresh = () => { qc.invalidateQueries({ queryKey: ["groups"] }); qc.invalidateQueries({ queryKey: ["group-members"] }); };
  const close = () => { setDlg(null); setErr(""); };
  const save = useMutation({
    mutationFn: async () => {
      if (dlg?.kind === "create") return api<{ dn: string }>("/ad/groups", { body: { name, description: desc, scope, category } });
      if (dlg?.kind === "edit") {
        const body: Record<string, string> = { group_dn: dlg.g.dn };
        if (name.trim() !== dlg.g.name) body.name = name;
        if (desc !== (dlg.g.description || "")) body.description = desc;
        return api<{ dn: string }>("/ad/groups", { method: "PATCH", body });
      }
      return null;
    },
    onSuccess: (r) => { if (r?.dn) setSel(r.dn); refresh(); close(); },
    onError: (e) => setErr((e as Error).message),
  });
  const del = useMutation({
    mutationFn: (force: boolean) => api(`/ad/groups?group_dn=${encodeURIComponent((dlg as { g: Group }).g.dn)}${force ? "&force=true" : ""}`, { method: "DELETE" }),
    onSuccess: () => { setSel(null); refresh(); close(); },
    onError: (e) => {
      const d = e instanceof ApiError ? (e.detail as { code?: string; member_count?: number } | string) : null;
      if (d && typeof d === "object" && d.code === "GROUP_NOT_EMPTY" && dlg?.kind === "delete") setDlg({ ...dlg, needForce: d.member_count });
      else setErr((e as Error).message);
    },
  });
  const openCreate = () => { setName(""); setDesc(""); setScope("global"); setCategory("security"); setErr(""); setDlg({ kind: "create" }); };
  const openEdit = (g: Group) => { setName(g.name); setDesc(g.description || ""); setErr(""); setDlg({ kind: "edit", g }); };
  const selected = groups.data?.find((g) => g.dn === sel);

  return (
    <>
      <PageHeader title="Groups" subtitle="Create, edit and delete groups, and browse their direct members. Open a member to change their group membership."
        actions={admin ? <Button onClick={openCreate}>Create group</Button> : undefined} />
      <div className="grid gap-6 lg:grid-cols-3">
        <Card title="Groups">
          <Input placeholder="Filter groups" value={q} onChange={(e) => setQ(e.target.value)} />
          <div className="mt-3 max-h-[60vh] overflow-auto">
            {groups.isLoading ? <Spinner /> : groups.error ? <Alert>{(groups.error as Error).message}</Alert> : !groups.data?.length ? <Empty>{q ? "No groups match." : admin ? "No groups yet. Use “Create group” to add the first one." : "No groups yet."}</Empty> : (
              <ul>
                {groups.data.map((g) => (
                  <li key={g.dn}>
                    <button onClick={() => setSel(g.dn)} className={`w-full rounded px-2 py-1.5 text-left text-sm hover:bg-ink-50 ${sel === g.dn ? "bg-brand-50 font-medium" : ""}`}>{g.name}{g.member_count !== undefined && <span className="ml-2 text-xs text-ink-400">{g.member_count}</span>}</button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </Card>
        <Card className="lg:col-span-2" title={members.data ? <span>{members.data.group.name} {members.data.group.manageable ? null : <Badge tone="amber">read-only</Badge>}</span> : "Members"}
          actions={admin && selected && selected.manageable !== false ? <div className="flex gap-2"><Button size="sm" variant="secondary" onClick={() => openEdit(selected)}>Edit</Button><Button size="sm" variant="danger" onClick={() => { setErr(""); setDlg({ kind: "delete", g: selected }); }}>Delete</Button></div> : undefined}>
          {selected && (selected.description || selected.scope) && <p className="mb-3 text-xs text-ink-500">{selected.description}{selected.description ? " · " : ""}{selected.scope} {selected.category}</p>}
          {!sel ? <Empty>Select a group.</Empty> : members.isLoading ? <Spinner /> : members.error ? <Alert>{(members.error as Error).message}</Alert> : !members.data?.members.length ? <Empty>No direct user members (within your scope).</Empty> : (
            <>
              <Table>
                <thead><tr><th className={th}>Name</th><th className={th}>Login</th><th className={th}>Department</th><th className={th}>State</th></tr></thead>
                <tbody>
                  {members.data.members.map((m) => (
                    <tr key={m.guid} className="cursor-pointer hover:bg-ink-50" onClick={() => setOpen(m.guid)}>
                      <td className={td + " font-medium"}>{m.display_name}</td><td className={td}><code className="text-xs">{m.sam}</code></td>
                      <td className={td}>{m.department || "—"}</td><td className={td}>{m.enabled ? <Badge tone="green">Enabled</Badge> : <Badge>Disabled</Badge>}</td>
                    </tr>
                  ))}
                </tbody>
              </Table>
              <p className="mt-2 text-xs text-ink-500">{members.data.members.length} direct members. Nested groups are not expanded.</p>
            </>
          )}
        </Card>
      </div>
      <Modal open={dlg?.kind === "create" || dlg?.kind === "edit"} title={dlg?.kind === "edit" ? "Edit group" : "Create group"} onClose={close}
        footer={<><Button variant="secondary" onClick={close}>Cancel</Button><Button loading={save.isPending} disabled={!name.trim()} onClick={() => { setErr(""); save.mutate(); }}>{dlg?.kind === "edit" ? "Save" : "Create"}</Button></>}>
        <div className="space-y-3">
          {err && <Alert>{err}</Alert>}
          <Field label="Name" hint={dlg?.kind === "edit" ? "Renaming is refused while an open request or template uses the group." : "1–64 characters; no \\ / [ ] : ; | = , + * ? < > \" @"}>
            <Input value={name} maxLength={64} onChange={(e) => setName(e.target.value)} autoFocus />
          </Field>
          <Field label="Description"><Input value={desc} maxLength={1024} onChange={(e) => setDesc(e.target.value)} /></Field>
          {dlg?.kind === "create" && (
            <div className="grid grid-cols-2 gap-3">
              <Field label="Scope" hint="Cannot be changed later."><Select value={scope} onChange={(e) => setScope(e.target.value)}><option value="global">Global</option><option value="domainlocal">Domain local</option><option value="universal">Universal</option></Select></Field>
              <Field label="Type"><Select value={category} onChange={(e) => setCategory(e.target.value)}><option value="security">Security</option><option value="distribution">Distribution</option></Select></Field>
            </div>
          )}
        </div>
      </Modal>
      <Modal open={dlg?.kind === "delete"} title="Delete group" onClose={close}
        footer={<><Button variant="secondary" onClick={close}>Cancel</Button><Button variant="danger" loading={del.isPending} onClick={() => { setErr(""); del.mutate(dlg?.kind === "delete" && dlg.needForce !== undefined); }}>{dlg?.kind === "delete" && dlg.needForce !== undefined ? `Delete and remove ${dlg.needForce} member(s)` : "Delete group"}</Button></>}>
        <div className="space-y-3 text-sm">
          {err && <Alert>{err}</Alert>}
          <p>Delete <strong>{dlg?.kind === "delete" ? dlg.g.name : ""}</strong> from the directory? This cannot be undone from here.</p>
          {dlg?.kind === "delete" && dlg.needForce !== undefined && <Alert tone="amber">This group still has {dlg.needForce} member(s). Deleting it removes them from the group (their accounts are not deleted).</Alert>}
        </div>
      </Modal>
      {open && <UserProfile guid={open} onClose={() => setOpen(null)} />}
    </>
  );
}
