"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useMemo, useState } from "react";
import { Alert, Badge, Button, Card, Checkbox, Field, Input, Modal, PageHeader, Spinner, Textarea } from "@/components/ui";
import { api } from "@/lib/api";

type Role = { id: number; name: string; description: string; is_system: boolean; permissions: string[]; ou_scopes: string[]; user_count: number };
type Perm = { code: string; group: string; description: string };

const blank = { name: "", description: "", permissions: [] as string[], ou_scopes: "" };

export default function RolesPage() {
  const qc = useQueryClient();
  const roles = useQuery({ queryKey: ["roles"], queryFn: () => api<Role[]>("/admin/roles") });
  const perms = useQuery({ queryKey: ["permissions"], queryFn: () => api<Perm[]>("/admin/permissions") });
  const [edit, setEdit] = useState<Role | "new" | null>(null);
  const [form, setForm] = useState(blank);

  const groups = useMemo(() => {
    const m = new Map<string, Perm[]>();
    perms.data?.forEach((p) => m.set(p.group, [...(m.get(p.group) || []), p]));
    return Array.from(m.entries());
  }, [perms.data]);

  const save = useMutation({
    mutationFn: () => {
      const body = { name: form.name, description: form.description, permissions: form.permissions, ou_scopes: form.ou_scopes.split("\n").map((s) => s.trim()).filter(Boolean) };
      return edit === "new" ? api("/admin/roles", { body }) : api(`/admin/roles/${(edit as Role).id}`, { method: "PUT", body });
    },
    onSuccess: () => { setEdit(null); qc.invalidateQueries({ queryKey: ["roles"] }); qc.invalidateQueries({ queryKey: ["me"] }); },
  });
  const del = useMutation({
    mutationFn: (r: Role) => api(`/admin/roles/${r.id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["roles"] }),
  });

  function open(r: Role | "new") {
    save.reset();
    setEdit(r);
    setForm(r === "new" ? blank : { name: r.name, description: r.description, permissions: r.permissions, ou_scopes: r.ou_scopes.join("\n") });
  }
  const system = edit !== "new" && !!edit && edit.is_system;

  return (
    <>
      <PageHeader title="Roles & permissions" subtitle="A role is a set of permissions, optionally limited to some OUs."
        actions={<Button onClick={() => open("new")}><Plus className="h-4 w-4" /> New role</Button>} />
      {del.error && <div className="mb-4"><Alert>{(del.error as Error).message}</Alert></div>}
      {roles.isLoading ? <Spinner /> : (
        <div className="grid gap-4 lg:grid-cols-2 2xl:grid-cols-3">
          {roles.data?.map((r) => (
            <Card key={r.id} title={<span className="flex items-center gap-2">{r.name}{r.is_system && <Badge tone="blue">System</Badge>}</span>}
              actions={<>
                <Button size="sm" variant="ghost" onClick={() => open(r)}>Edit</Button>
                {!r.is_system && <Button size="sm" variant="ghost" className="text-red-600" onClick={() => confirm(`Delete role ${r.name}? ${r.user_count} user(s) will lose it.`) && del.mutate(r)}>Delete</Button>}
              </>}>
              <p className="mb-3 text-sm text-ink-600">{r.description || "—"}</p>
              <div className="mb-3 text-xs text-ink-500">{r.user_count} user(s) · {r.permissions.length} permission(s)</div>
              <div className="flex flex-wrap gap-1">{r.permissions.map((p) => <Badge key={p}>{p}</Badge>)}</div>
              <div className="mt-3 text-xs text-ink-500">
                OU scope: {r.is_system || r.ou_scopes.length === 0 ? <b>all OUs</b> : r.ou_scopes.map((o) => <div key={o} className="truncate font-mono" title={o}>{o}</div>)}
              </div>
            </Card>
          ))}
        </div>
      )}

      <Modal open={!!edit} wide title={edit === "new" ? "New role" : `Edit ${form.name}`} onClose={() => setEdit(null)}
        footer={<><Button variant="secondary" onClick={() => setEdit(null)}>Cancel</Button><Button loading={save.isPending} onClick={() => save.mutate()}>Save</Button></>}>
        <div className="space-y-4">
          {system && <Alert tone="blue">The Admin role always has every permission on all OUs, so nobody can lock everyone out. Only its description can change.</Alert>}
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Name"><Input value={form.name} disabled={system} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
            <Field label="Description"><Input value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} /></Field>
          </div>
          {!system && (
            <>
              <div className="space-y-4">
                {groups.map(([g, list]) => (
                  <div key={g}>
                    <div className="mb-1.5 text-xs font-medium uppercase tracking-wide text-ink-500">{g}</div>
                    <div className="grid gap-1.5 sm:grid-cols-2">
                      {list.map((p) => (
                        <Checkbox key={p.code} checked={form.permissions.includes(p.code)}
                          onChange={(on) => setForm({ ...form, permissions: on ? [...form.permissions, p.code] : form.permissions.filter((x) => x !== p.code) })}
                          label={<span>{p.description} <code className="text-[11px] text-ink-400">{p.code}</code></span>} />
                      ))}
                    </div>
                  </div>
                ))}
              </div>
              <Field label="Allowed OUs (one DN per line)" hint="Empty = all OUs. Users with this role can only create or change AD accounts inside these OUs (and below).">
                <Textarea rows={4} className="font-mono text-xs" value={form.ou_scopes} onChange={(e) => setForm({ ...form, ou_scopes: e.target.value })}
                  placeholder="OU=Dhaka,OU=Users,OU=Genex,DC=genexservices,DC=com" />
              </Field>
            </>
          )}
          {save.error && <Alert>{(save.error as Error).message}</Alert>}
        </div>
      </Modal>
    </>
  );
}
