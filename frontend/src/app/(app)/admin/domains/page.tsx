"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Alert, Badge, Button, Card, Field, Input, Modal, PageHeader, Select, Spinner, Table, td, th } from "@/components/ui";
import { api } from "@/lib/api";
import { useDomain, type Domain } from "@/lib/domain";

const blank = { name: "", mode: "ldap", hosts: "", port: 636, base_dn: "", bind_dn: "", bind_password: "", upn_suffix: "", default_ou: "", groups_ou: "" };

export default function DomainsPage() {
  const qc = useQueryClient();
  const router = useRouter();
  const { setDomain } = useDomain();
  const list = useQuery({ queryKey: ["domains", "all"], queryFn: () => api<Domain[]>("/domains?include_inactive=true") });
  const [open, setOpen] = useState(false);
  const [f, setF] = useState(blank);
  const refresh = () => { qc.invalidateQueries({ queryKey: ["domains"] }); };

  const create = useMutation({
    mutationFn: () => api<{ id: number }>("/domains", { body: { ...f, bind_password: f.bind_password || null } }),
    onSuccess: (d) => {
      refresh();
      setOpen(false);
      setF(blank);
      // The new domain still needs its naming rules and write validation: take the admin there.
      setTimeout(() => { setDomain(d.id); router.push("/admin/settings"); }, 300);
    },
  });
  const op = useMutation({
    mutationFn: ({ id, path, method, body }: { id: number; path: string; method?: string; body?: unknown }) =>
      api(`/domains/${id}${path}`, { method: method || "POST", body }),
    onSuccess: refresh,
  });
  const set = (k: keyof typeof blank, v: string | number) => setF({ ...f, [k]: v });

  return (
    <>
      <PageHeader title="Domains" subtitle="Each domain has its own connection, naming rules, requests, supervisors and write release. Users only see the domains they are given."
        actions={<Button onClick={() => { create.reset(); setOpen(true); }}><Plus className="h-4 w-4" /> Add domain</Button>} />
      {op.error && <div className="mb-4"><Alert>{(op.error as Error).message}</Alert></div>}
      <Card>
        {list.isLoading ? <Spinner /> : (
          <Table>
            <thead><tr><th className={th}>Name</th><th className={th}>Base DN</th><th className={th}>Mode</th><th className={th}>Account creation</th><th className={th}>State</th><th className={th}></th></tr></thead>
            <tbody>
              {list.data?.map((d) => (
                <tr key={d.id}>
                  <td className={td}><div className="font-medium">{d.name}</div><div className="text-xs text-ink-500">{d.upn_suffix}</div></td>
                  <td className={td + " break-all text-xs"}>{d.base_dn}</td>
                  <td className={td}>{d.mode === "mock" ? <Badge tone="amber">Test directory</Badge> : <Badge tone="blue">LDAP</Badge>}</td>
                  <td className={td}>{d.mode === "mock" ? "—" : d.writes_validated ? <Badge tone="green">Released</Badge> : <Badge tone="red">Blocked until validated</Badge>}</td>
                  <td className={td}><div className="flex flex-wrap gap-1">{d.is_default && <Badge tone="blue">Default</Badge>}{d.is_active ? <Badge tone="green">Active</Badge> : <Badge>Disabled</Badge>}</div></td>
                  <td className={td + " whitespace-nowrap text-right"}>
                    {d.is_active && !d.is_default && <Button size="sm" variant="ghost" onClick={() => op.mutate({ id: d.id, path: "/default" })}>Make default</Button>}
                    {!d.is_default && (
                      <Button size="sm" variant="ghost" onClick={() => op.mutate({ id: d.id, path: "", method: "PATCH", body: { is_active: !d.is_active } })}>
                        {d.is_active ? "Disable" : "Enable"}
                      </Button>
                    )}
                    {!d.is_default && (
                      <Button size="sm" variant="ghost" className="text-red-600"
                        onClick={() => confirm(`Remove ${d.name}? Only possible if it was never used; otherwise disable it.`) && op.mutate({ id: d.id, path: "", method: "DELETE" })}>
                        Remove
                      </Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>

      <Modal open={open} title="Add domain" onClose={() => setOpen(false)}
        footer={<><Button variant="secondary" onClick={() => setOpen(false)}>Cancel</Button><Button loading={create.isPending} disabled={!f.name || !f.base_dn} onClick={() => create.mutate()}>Add</Button></>}>
        <div className="space-y-4">
          <p className="text-sm text-ink-500">
            Only the connection is asked here. Afterwards you land in <b>AD settings</b> for this domain to set the naming rules, then run the
            <b> inetOrgPerson validation</b>: account creation in the new domain stays blocked until you do.
          </p>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Name" hint="Shown in the domain switcher."><Input value={f.name} onChange={(e) => set("name", e.target.value)} /></Field>
            <Field label="Mode">
              <Select value={f.mode} onChange={(e) => set("mode", e.target.value)}>
                <option value="ldap">LDAP / Active Directory</option>
                <option value="mock">Mock (test directory)</option>
              </Select>
            </Field>
            <Field label="Domain controllers" className="sm:col-span-2" hint="Comma separated; tried in order."><Input value={f.hosts} onChange={(e) => set("hosts", e.target.value)} placeholder="dc1.example.com" /></Field>
            <Field label="Base DN" className="sm:col-span-2"><Input value={f.base_dn} onChange={(e) => set("base_dn", e.target.value)} placeholder="DC=example,DC=com" /></Field>
            <Field label="Service account" className="sm:col-span-2"><Input value={f.bind_dn} onChange={(e) => set("bind_dn", e.target.value)} placeholder="svc-admgr@example.com" /></Field>
            <Field label="Service account password" className="sm:col-span-2" hint="Stored encrypted; never shown again.">
              <Input type="password" value={f.bind_password} onChange={(e) => set("bind_password", e.target.value)} autoComplete="new-password" />
            </Field>
            <Field label="UPN suffix"><Input value={f.upn_suffix} onChange={(e) => set("upn_suffix", e.target.value)} /></Field>
            <Field label="Default OU for new users"><Input value={f.default_ou} onChange={(e) => set("default_ou", e.target.value)} /></Field>
          </div>
          {create.error && <Alert>{(create.error as Error).message}</Alert>}
        </div>
      </Modal>
    </>
  );
}
