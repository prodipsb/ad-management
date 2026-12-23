"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useState } from "react";
import { Alert, Badge, Button, Card, Empty, Field, Input, Modal, PageHeader, SecretBox, Spinner, Table, td, th } from "@/components/ui";
import { api } from "@/lib/api";

type Worker = { id: number; name: string; is_active: boolean; token_hint: string; last_seen_at: string | null; last_seen_ip: string; version: string; host: string; created_by: string };
type Overview = { domain: { id: number; name: string; write_mode: "ldap" | "worker"; mode: string }; online: boolean; workers: Worker[] };
type Job = { id: number; op: string; status: string; worker: string; target: string; error: string | null; created_at: string; finished_at: string | null };

const when = (s: string | null) => (s ? new Date(s + "Z").toLocaleString() : "never");
const tone = (s: string) => ({ done: "green", failed: "red", expired: "amber", running: "blue", claimed: "blue", queued: "gray" } as const)[s as "done"] ?? "gray";

export default function WorkersPage() {
  const qc = useQueryClient();
  const ov = useQuery({ queryKey: ["workers"], queryFn: () => api<Overview>("/admin/workers"), refetchInterval: 15000 });
  const jobs = useQuery({ queryKey: ["worker-jobs"], queryFn: () => api<Job[]>("/admin/workers/jobs?limit=30"), refetchInterval: 15000 });
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [token, setToken] = useState<{ name: string; value: string } | null>(null);
  const [error, setError] = useState("");
  const refresh = () => { qc.invalidateQueries({ queryKey: ["workers"] }); qc.invalidateQueries({ queryKey: ["worker-jobs"] }); };
  const fail = (e: Error) => setError(e.message);

  const create = useMutation({
    mutationFn: () => api<Worker & { token: string }>("/admin/workers", { body: { name } }),
    onSuccess: (w) => { setOpen(false); setName(""); setToken({ name: w.name, value: w.token }); setError(""); refresh(); },
    onError: fail,
  });
  const rotate = useMutation({
    mutationFn: (w: Worker) => api<Worker & { token: string }>(`/admin/workers/${w.id}/rotate`, { method: "POST" }),
    onSuccess: (w) => { setToken({ name: w.name, value: w.token }); setError(""); refresh(); },
    onError: fail,
  });
  const toggle = useMutation({
    mutationFn: (w: Worker) => api(`/admin/workers/${w.id}`, { method: "PATCH", body: { is_active: !w.is_active } }),
    onSuccess: () => { setError(""); refresh(); },
    onError: fail,
  });
  const remove = useMutation({
    mutationFn: (w: Worker) => api(`/admin/workers/${w.id}`, { method: "DELETE" }),
    onSuccess: () => { setError(""); refresh(); },
    onError: fail,
  });
  const mode = useMutation({
    mutationFn: (write_mode: string) => api("/admin/workers/mode", { method: "PUT", body: { write_mode } }),
    onSuccess: () => { setError(""); refresh(); },
    onError: fail,
  });

  if (ov.isLoading) return <Spinner />;
  const d = ov.data;
  const viaWorker = d?.domain.write_mode === "worker";

  return (
    <>
      <PageHeader
        title="AD workers"
        subtitle={<>Windows PowerShell workers that perform Active Directory changes for <b>{d?.domain.name}</b>. The worker pulls jobs over HTTPS; the backend never connects to it.</>}
        actions={<Button onClick={() => setOpen(true)}><Plus className="h-4 w-4" /> Register worker</Button>}
      />
      {error && <div className="mb-4"><Alert>{error}</Alert></div>}
      {token && (
        <div className="mb-4 space-y-2">
          <SecretBox label={`Token for ${token.name}`} value={token.value} />
          <p className="text-xs text-ink-500">Put it in the worker&apos;s token file, readable by the service account only. It is stored hashed and cannot be shown again. <button className="underline" onClick={() => setToken(null)}>Hide</button></p>
        </div>
      )}

      <Card title="Where this domain's changes run" className="mb-4">
        <div className="flex flex-wrap items-center gap-3">
          <Badge tone={viaWorker ? "blue" : "gray"}>{viaWorker ? "Via Windows worker" : "Direct LDAP from the backend"}</Badge>
          <Badge tone={d?.online ? "green" : "amber"}>{d?.online ? "Worker online" : "No worker seen in the last 10 minutes"}</Badge>
          {viaWorker ? (
            <Button variant="secondary" loading={mode.isPending} onClick={() => mode.mutate("ldap")}>Switch back to direct LDAP</Button>
          ) : (
            <Button loading={mode.isPending} disabled={!d?.online || d?.domain.mode !== "ldap"} onClick={() => mode.mutate("worker")}>Send changes through the worker</Button>
          )}
        </div>
        <p className="mt-2 text-xs text-ink-500">
          With a worker, the backend&apos;s LDAP account can be read-only. Accounts are then created by the worker with <code>New-ADObject -Type inetOrgPerson</code> under its own scope limits.
          If no worker is online, changes fail with a clear message instead of waiting; nothing is queued for later.
        </p>
      </Card>

      <Card title="Registered workers" className="mb-4">
        {d?.workers.length ? (
          <Table>
            <thead><tr><th className={th}>Name</th><th className={th}>Status</th><th className={th}>Last contact</th><th className={th}>Host</th><th className={th}>Token</th><th className={th} /></tr></thead>
            <tbody>
              {d.workers.map((w) => (
                <tr key={w.id}>
                  <td className={td}>{w.name}</td>
                  <td className={td}><Badge tone={w.is_active ? "green" : "gray"}>{w.is_active ? "active" : "disabled"}</Badge></td>
                  <td className={td}>{when(w.last_seen_at)}{w.last_seen_ip && <span className="ml-1 text-xs text-ink-500">({w.last_seen_ip})</span>}</td>
                  <td className={td}>{w.host || "-"}{w.version && <span className="ml-1 text-xs text-ink-500">v{w.version}</span>}</td>
                  <td className={td}><code className="text-xs">…{w.token_hint}</code></td>
                  <td className={td + " whitespace-nowrap text-right"}>
                    <Button size="sm" variant="secondary" onClick={() => { if (confirm(`Issue a new token for ${w.name}? The old one stops working immediately.`)) rotate.mutate(w); }}>Rotate token</Button>{" "}
                    <Button size="sm" variant="secondary" onClick={() => toggle.mutate(w)}>{w.is_active ? "Disable" : "Enable"}</Button>{" "}
                    <Button size="sm" variant="danger" onClick={() => { if (confirm(`Remove worker ${w.name}?`)) remove.mutate(w); }}>Remove</Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        ) : <Empty>No worker registered for this domain yet.</Empty>}
      </Card>

      <Card title="Recent jobs">
        {jobs.data?.length ? (
          <Table>
            <thead><tr><th className={th}>#</th><th className={th}>Operation</th><th className={th}>Target</th><th className={th}>Worker</th><th className={th}>Status</th><th className={th}>Queued</th><th className={th}>Error</th></tr></thead>
            <tbody>
              {jobs.data.map((j) => (
                <tr key={j.id}>
                  <td className={td}>{j.id}</td><td className={td}>{j.op}</td><td className={td + " font-mono text-xs"}>{j.target}</td>
                  <td className={td}>{j.worker || "-"}</td><td className={td}><Badge tone={tone(j.status)}>{j.status}</Badge></td>
                  <td className={td}>{when(j.created_at)}</td><td className={td + " max-w-xs text-xs text-red-700"}>{j.error}</td>
                </tr>
              ))}
            </tbody>
          </Table>
        ) : <Empty>No jobs yet.</Empty>}
      </Card>

      <Modal open={open} title="Register a worker" onClose={() => setOpen(false)}
        footer={<><Button variant="secondary" onClick={() => setOpen(false)}>Cancel</Button><Button loading={create.isPending} disabled={name.length < 2} onClick={() => create.mutate()}>Create and show token</Button></>}>
        <Field label="Worker name" hint="Letters, digits, dots, dashes. For example the server it runs on."><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="dc01-worker" autoFocus /></Field>
      </Modal>
    </>
  );
}
