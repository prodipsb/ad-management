"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Upload } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { TemplateButton } from "@/components/TemplateButton";
import { SupervisorSelect } from "@/components/SupervisorSelect";
import { Alert, Badge, Button, Card, Empty, Field, Input, Modal, PageHeader, Select, Spinner, Table, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { Can } from "@/lib/auth";
import { STATUS, type Req } from "@/lib/requests";

type UploadResult = { total: number; created: number; failed: number; rows: { row: number; ok: boolean; sam?: string; error?: string }[] };

export default function RequestsPage() {
  const qc = useQueryClient();
  // the dashboard links here with ?status=…
  const [status, setStatus] = useState(() => (typeof window === "undefined" ? "" : new URLSearchParams(window.location.search).get("status") ?? ""));
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const [creating, setCreating] = useState(false);
  const [result, setResult] = useState<UploadResult | null>(null);
  const [error, setError] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const { data, isLoading } = useQuery({
    queryKey: ["requests", status, q, page],
    queryFn: () => api<{ total: number; items: Req[] }>(`/requests?status=${status}&q=${encodeURIComponent(q)}&page=${page}`),
    placeholderData: (p) => p,
  });
  const upload = useMutation({
    mutationFn: (f: File) => { const form = new FormData(); form.append("file", f); return api<UploadResult>("/requests/upload", { form }); },
    onSuccess: (r) => { setResult(r); setError(""); qc.invalidateQueries({ queryKey: ["requests"] }); },
    onError: (e: Error) => setError(e.message),
  });
  const pages = data ? Math.max(1, Math.ceil(data.total / 25)) : 1;

  return (
    <>
      <PageHeader title="Provisioning requests" subtitle="Upload → SOC review → confirmation → approval → IT provisioning."
        actions={<Can perm="request.create"><div className="flex flex-wrap gap-2">
          <TemplateButton mode="request" />
          <input ref={file} type="file" accept=".csv,.xlsx" hidden onChange={(e) => { const f = e.target.files?.[0]; if (f) upload.mutate(f); e.target.value = ""; }} />
          <Button variant="secondary" loading={upload.isPending} onClick={() => file.current?.click()}><Upload className="h-4 w-4" /> Upload CSV / Excel</Button>
          <Button onClick={() => setCreating(true)}><Plus className="h-4 w-4" /> New request</Button>
        </div></Can>} />
      {error && <div className="mb-4"><Alert>{error}</Alert></div>}
      {result && (
        <Card className="mb-4" title={`Upload: ${result.created} of ${result.total} rows became requests`}>
          {result.failed > 0 ? (
            <ul className="space-y-1 text-sm">{result.rows.filter((r) => !r.ok).map((r) => <li key={r.row}><b>Row {r.row}:</b> {r.error}</li>)}</ul>
          ) : <div className="text-sm text-ink-600">All rows were accepted. SOC can now review the suggestions.</div>}
        </Card>
      )}
      <Card className="mb-4">
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="Search"><Input value={q} onChange={(e) => { setPage(1); setQ(e.target.value); }} placeholder="name or username" /></Field>
          <Field label="Status">
            <Select value={status} onChange={(e) => { setPage(1); setStatus(e.target.value); }}>
              <option value="">All</option>
              {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
            </Select>
          </Field>
        </div>
      </Card>
      <Card>
        {isLoading || !data ? <Spinner /> : !data.items.length ? <Empty>No requests match.</Empty> : (
          <>
            <Table>
              <thead><tr><th className={th}>#</th><th className={th}>Employee</th><th className={th}>Suggestion (v)</th><th className={th}>Team</th><th className={th}>Status</th><th className={th}>Created</th></tr></thead>
              <tbody>
                {data.items.map((r) => (
                  <tr key={r.id} className="hover:bg-ink-50">
                    <td className={td}><Link className="text-brand-700 underline" href={`/requests/${r.id}`}>{r.id}</Link></td>
                    <td className={td}>{r.first_name} {r.last_name}</td>
                    <td className={td}><div>{r.current?.display_name}</div><code className="text-xs text-ink-500">{r.current?.sam}</code> <span className="text-xs text-ink-400">v{r.current_version}</span></td>
                    <td className={td}>{r.team || r.department || "—"}</td>
                    <td className={td}><Badge tone={STATUS[r.status]?.tone}>{STATUS[r.status]?.label || r.status}</Badge></td>
                    <td className={td + " text-ink-500"}>{fmtDate(r.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <div className="mt-3 flex items-center justify-between text-sm text-ink-500">
              <span>{data.total} requests</span>
              <div className="flex items-center gap-2">
                <Button size="sm" variant="secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
                <span>{page} / {pages}</span>
                <Button size="sm" variant="secondary" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</Button>
              </div>
            </div>
          </>
        )}
      </Card>
      <NewRequest open={creating} onClose={() => setCreating(false)} />
    </>
  );
}

function NewRequest({ open, onClose }: { open: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const empty = { first_name: "", last_name: "", team: "", department: "", employee_type: "", supervisor_username: "" };
  const [f, setF] = useState(empty);
  const [error, setError] = useState("");
  const m = useMutation({
    mutationFn: () => api("/requests", { body: f }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["requests"] }); setF(empty); setError(""); onClose(); },
    onError: (e: Error) => setError(e.message),
  });
  const set = (k: keyof typeof empty) => ({ value: f[k], onChange: (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value }) });
  return (
    <Modal open={open} title="New provisioning request" onClose={onClose}
      footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button loading={m.isPending} disabled={!f.first_name.trim() || !f.last_name.trim()} onClick={() => m.mutate()}>Create</Button></>}>
      <form className="grid gap-3 sm:grid-cols-2" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
        <Field label="First name"><Input {...set("first_name")} required maxLength={128} /></Field>
        <Field label="Last name"><Input {...set("last_name")} required maxLength={128} /></Field>
        <Field label="Team"><Input {...set("team")} /></Field>
        <Field label="Department"><Input {...set("department")} /></Field>
        <Field label="Employee type"><Input {...set("employee_type")} /></Field>
        <SupervisorSelect value={f.supervisor_username} onChange={(v) => setF({ ...f, supervisor_username: v })} />
        <div className="sm:col-span-2 text-xs text-ink-500">Display name, username and UPN are suggested automatically and checked against AD and open requests.</div>
        {error && <div className="sm:col-span-2"><Alert>{error}</Alert></div>}
      </form>
    </Modal>
  );
}
