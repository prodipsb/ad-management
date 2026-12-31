"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import BulkSupervisor from "@/components/BulkSupervisor";
import { Alert, Button, Card, Empty, Field, Input, PageHeader, Select, Spinner, Table, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useCan, useMe } from "@/lib/auth";

type Row = { id: number; employee_sam: string; employee_name: string; supervisor: string; supervisor_id: number; effective_from: string; effective_to: string | null; changed_by: string; note: string };

export default function SupervisorsPage() {
  const can = useCan();
  const { data: me } = useMe();
  const qc = useQueryClient();
  const manage = can("supervisor.manage");
  const [sup, setSup] = useState<string>("");
  const [emp, setEmp] = useState("");
  const [lookup, setLookup] = useState("");
  const [form, setForm] = useState({ employee_sam: "", supervisor_id: "", note: "" });
  const [error, setError] = useState("");

  const sups = useQuery({ queryKey: ["sup-list"], queryFn: () => api<{ supervisor_id: number; supervisor: string; employees: number }[]>("/supervisors") });
  const cands = useQuery({ queryKey: ["sup-cands"], queryFn: () => api<{ id: number; username: string }[]>("/supervisors/candidates"), enabled: manage });
  const target = sup || (!manage && me ? String(me.id) : "");
  const list = useQuery({ queryKey: ["sup-emps", target], queryFn: () => api<Row[]>(`/supervisors/by-supervisor/${target}`), enabled: !!target });
  const byEmp = useQuery({ queryKey: ["sup-emp", lookup], queryFn: () => api<{ current: Row | null }>(`/supervisors/by-employee/${encodeURIComponent(lookup)}`), enabled: !!lookup, retry: false });
  const hist = useQuery({ queryKey: ["sup-hist", lookup], queryFn: () => api<Row[]>(`/supervisors/history/${encodeURIComponent(lookup)}`), enabled: !!lookup && manage, retry: false });

  const assign = useMutation({
    mutationFn: () => api("/supervisors", { body: { employee_sam: form.employee_sam, supervisor_id: Number(form.supervisor_id), note: form.note } }),
    onSuccess: () => { setError(""); setForm({ employee_sam: "", supervisor_id: "", note: "" }); qc.invalidateQueries({ queryKey: ["sup-list"] }); qc.invalidateQueries({ queryKey: ["sup-emps"] }); qc.invalidateQueries({ queryKey: ["sup-hist"] }); },
    onError: (e: Error) => setError(e.message),
  });

  return (
    <>
      <PageHeader title="Supervisors" subtitle="Who supervises whom, with full assignment history." />
      {error && <div className="mb-4"><Alert>{error}</Alert></div>}
      {manage && (
        <Card title="Assign or reassign an employee" className="mb-4">
          <form className="grid gap-3 sm:grid-cols-4" onSubmit={(e) => { e.preventDefault(); assign.mutate(); }}>
            <Field label="Employee username (sAMAccountName)"><Input value={form.employee_sam} onChange={(e) => setForm({ ...form, employee_sam: e.target.value })} maxLength={20} required /></Field>
            <Field label="Supervisor"><Select value={form.supervisor_id} onChange={(e) => setForm({ ...form, supervisor_id: e.target.value })} required>
              <option value="">Select…</option>{cands.data?.map((c) => <option key={c.id} value={c.id}>{c.username}</option>)}</Select></Field>
            <Field label="Note"><Input value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} maxLength={255} /></Field>
            <div className="flex items-end"><Button type="submit" loading={assign.isPending} disabled={!form.employee_sam || !form.supervisor_id}>Assign</Button></div>
          </form>
          <p className="mt-2 text-xs text-ink-500">The employee must exist in AD. Reassigning closes the previous assignment and keeps it in the history.</p>
        </Card>
      )}
      {manage && <BulkSupervisor candidates={cands.data ?? []} />}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Employees of a supervisor">
          {manage && (
            <Field label="Supervisor" className="mb-3"><Select value={sup} onChange={(e) => setSup(e.target.value)}>
              <option value="">Select…</option>{sups.data?.map((s) => <option key={s.supervisor_id} value={s.supervisor_id}>{s.supervisor} ({s.employees})</option>)}</Select></Field>
          )}
          {!target ? <Empty>Pick a supervisor.</Empty> : list.isLoading ? <Spinner /> : !list.data?.length ? <Empty>No employees assigned.</Empty> : (
            <Table><thead><tr><th className={th}>Employee</th><th className={th}>Username</th><th className={th}>Since</th></tr></thead>
              <tbody>{list.data.map((r) => <tr key={r.id}><td className={td}>{r.employee_name}</td><td className={td}><code className="text-xs">{r.employee_sam}</code></td><td className={td + " text-ink-500"}>{fmtDate(r.effective_from)}</td></tr>)}</tbody></Table>
          )}
        </Card>
        <Card title="Who supervises this employee?">
          <form onSubmit={(e) => { e.preventDefault(); setLookup(emp.trim()); }} className="mb-3 flex gap-2">
            <Input value={emp} onChange={(e) => setEmp(e.target.value)} placeholder="genex.…" /><Button type="submit" variant="secondary">Search</Button>
          </form>
          {lookup && byEmp.data && (byEmp.data.current ? <div className="text-sm"><b>{byEmp.data.current.supervisor}</b> since {fmtDate(byEmp.data.current.effective_from)}</div> : <Empty>No supervisor assigned.</Empty>)}
          {hist.data && hist.data.length > 0 && (
            <Table><thead><tr><th className={th}>Supervisor</th><th className={th}>From</th><th className={th}>To</th><th className={th}>Changed by</th></tr></thead>
              <tbody>{hist.data.map((r) => <tr key={r.id}><td className={td}>{r.supervisor}</td><td className={td}>{fmtDate(r.effective_from)}</td><td className={td}>{r.effective_to ? fmtDate(r.effective_to) : "current"}</td><td className={td}>{r.changed_by}</td></tr>)}</tbody></Table>
          )}
        </Card>
      </div>
    </>
  );
}
