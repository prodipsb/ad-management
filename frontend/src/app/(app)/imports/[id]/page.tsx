"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, KeyRound, Pencil, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { Alert, Badge, Button, Card, Field, Input, Modal, PageHeader, Select, Spinner, Table, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useCan, useMe } from "@/lib/auth";
import { JobStatus, RUNNING, RowState } from "../status";

type Job = {
  id: number; mode: string; file_name: string; status: string; uploaded_by: string; total: number; processed: number;
  ok_count: number; warn_count: number; error_count: number; created_count: number; failed_count: number;
  has_passwords: boolean; message: string | null; created_at: string; finished_at: string | null; eligible: number;
};
type Row = {
  id: number; row_no: number; raw: Record<string, string>; result: Record<string, string>; state: string;
  messages: string[]; excluded: boolean; create_status: string | null; create_message: string | null; ad_dn: string | null;
};

const EDIT_FIELDS = ["FirstName", "LastName", "DisplayName", "OU", "Email", "Department", "Title", "Office", "Phone", "Mobile", "Company", "EmployeeID", "Description", "Groups", "Supervisor", "Template"];

function Changed({ from, to }: { from?: string; to?: string }) {
  if (!to) return <span className="text-ink-400">—</span>;
  if (from && to !== from) return <span className="font-medium text-amber-800">{to}</span>;
  return <span>{to}</span>;
}

export default function ImportJobPage() {
  const { id } = useParams<{ id: string }>();
  const qc = useQueryClient();
  const router = useRouter();
  const can = useCan();
  const { data: me } = useMe();
  const [filter, setFilter] = useState("");
  const [editing, setEditing] = useState<Row | null>(null);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [confirmOpen, setConfirmOpen] = useState(false);

  const job = useQuery({
    queryKey: ["import", id],
    queryFn: () => api<Job>(`/imports/${id}`),
    refetchInterval: (q) => (q.state.data && RUNNING.includes(q.state.data.status) ? 1500 : false),
  });
  const running = !!job.data && RUNNING.includes(job.data.status);
  const rows = useQuery({
    queryKey: ["import-rows", id, filter, running ? job.data?.processed : "idle"],
    queryFn: () => api<{ total: number; rows: Row[] }>(`/imports/${id}/rows?size=1000${filter ? `&state=${filter}` : ""}`),
    placeholderData: (prev) => prev,
  });

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["import", id] });
    qc.invalidateQueries({ queryKey: ["import-rows", id] });
  };
  const act = useMutation({
    mutationFn: (path: string) => api(`/imports/${id}/${path}`, { method: "POST" }),
    onSuccess: () => { setConfirmOpen(false); refresh(); },
  });
  const patch = useMutation({
    mutationFn: ({ row, body }: { row: number; body: unknown }) => api(`/imports/${id}/rows/${row}`, { method: "PATCH", body }),
    onSuccess: () => { setEditing(null); refresh(); },
  });
  const del = useMutation({
    mutationFn: () => api(`/imports/${id}`, { method: "DELETE" }),
    onSuccess: () => router.replace("/imports"),
  });

  if (job.isLoading || !job.data) return job.error ? <Alert>{(job.error as Error).message}</Alert> : <Spinner />;
  const j = job.data;
  const isCreate = j.mode === "create";
  const executed = isCreate && (j.status === "done" || j.status === "executing");
  const editable = !running && !executed && can(isCreate ? "ad.import.create" : "ad.import.check");
  const pending = rows.data?.rows.some((r) => r.state === "pending" && !r.excluded);
  const progressTotal = j.status === "executing" ? j.eligible : j.total;
  const pct = progressTotal ? Math.round((j.processed / progressTotal) * 100) : 0;

  return (
    <>
      <PageHeader
        title={j.file_name}
        subtitle={<>Import #{j.id} · {isCreate ? "Check + create" : "Check only"} · by {j.uploaded_by} · {fmtDate(j.created_at)}</>}
        actions={
          <>
            <Link href="/imports" className="text-sm text-brand-700 hover:underline">All imports</Link>
            {!running && <Button variant="ghost" size="sm" onClick={() => confirm("Delete this import and its rows?") && del.mutate()}>Delete</Button>}
          </>
        }
      />

      <div className="mb-6 grid gap-4 md:grid-cols-[1fr_auto]">
        <Card>
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-sm">
            <JobStatus status={j.status} />
            <span>Rows <b>{j.total}</b></span>
            <span className="text-emerald-700">OK <b>{j.ok_count}</b></span>
            <span className="text-amber-700">Changed <b>{j.warn_count}</b></span>
            <span className="text-red-700">Errors <b>{j.error_count}</b></span>
            {isCreate && (j.status === "done" || j.status === "executing") && (
              <>
                <span className="text-emerald-700">Created <b>{j.created_count}</b></span>
                <span className="text-red-700">Failed <b>{j.failed_count}</b></span>
              </>
            )}
          </div>
          {running && (
            <div className="mt-3">
              <div className="h-2 overflow-hidden rounded bg-ink-100"><div className="h-full bg-brand-500 transition-all" style={{ width: `${pct}%` }} /></div>
              <div className="mt-1 text-xs text-ink-500">{j.processed} of {progressTotal}</div>
            </div>
          )}
          {j.message && <div className="mt-3"><Alert>{j.message}</Alert></div>}
          {pending && <div className="mt-3"><Alert tone="amber">Some rows were changed. Run the check again.</Alert></div>}
        </Card>
        <Card>
          <div className="flex flex-wrap gap-2">
            <a href={`/api/v1/imports/${id}/result?format=csv`}><Button variant="secondary" size="sm"><Download className="h-3.5 w-3.5" /> Result CSV</Button></a>
            <a href={`/api/v1/imports/${id}/result?format=xlsx`}><Button variant="secondary" size="sm"><Download className="h-3.5 w-3.5" /> Excel</Button></a>
            {editable && <Button variant="secondary" size="sm" loading={act.isPending && act.variables === "revalidate"} onClick={() => act.mutate("revalidate")}><RefreshCw className="h-3.5 w-3.5" /> Check again</Button>}
            {isCreate && j.status === "validated" && can("ad.import.create") && can("ad.user.create_direct") && (
              <Button size="sm" disabled={!!pending || j.eligible === 0} onClick={() => setConfirmOpen(true)}>Create {j.eligible} users…</Button>
            )}
            {j.has_passwords && me?.username === j.uploaded_by && (
              <a href={`/api/v1/imports/${id}/passwords`} onClick={() => setTimeout(refresh, 1500)}>
                <Button size="sm"><KeyRound className="h-3.5 w-3.5" /> Download passwords (once)</Button>
              </a>
            )}
          </div>
          {act.error && <div className="mt-2"><Alert>{(act.error as Error).message}</Alert></div>}
        </Card>
      </div>

      <Card
        title="Rows"
        actions={
          <Select className="w-40" value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="">All rows</option>
            <option value="ok">OK</option>
            <option value="warn">Changed</option>
            <option value="error">Errors</option>
            <option value="pending">Not checked</option>
            <option value="excluded">Excluded</option>
          </Select>
        }
      >
        {!rows.data ? <Spinner /> : (
          <Table>
            <thead>
              <tr>
                <th className={th}>#</th><th className={th}>State</th><th className={th}>Name</th>
                <th className={th}>Suggested display name</th><th className={th}>Requested username</th><th className={th}>Suggested username</th>
                <th className={th}>Status</th><th className={th}>Notes</th>
                {isCreate && <th className={th}>Result</th>}
                {editable && <th className={th}></th>}
              </tr>
            </thead>
            <tbody>
              {rows.data.rows.map((r) => (
                <tr key={r.id} className={r.excluded ? "opacity-50" : ""}>
                  <td className={td + " text-ink-500"}>{r.row_no}</td>
                  <td className={td}><RowState state={r.excluded ? "excluded" : r.state} /></td>
                  <td className={td}>
                    <div>{r.raw.DisplayName}</div>
                    <div className="text-xs text-ink-500">{r.raw.FirstName} · {r.raw.LastName}</div>
                  </td>
                  <td className={td}><Changed from={r.raw.DisplayName} to={r.result.SuggestedDisplayName} /></td>
                  <td className={td}><code className="text-xs">{r.result.RequestedLogin || "—"}</code></td>
                  <td className={td}><code className="text-xs"><Changed from={r.result.RequestedLogin} to={r.result.SuggestedLogin} /></code></td>
                  <td className={td}>{r.result.Status ? <Badge tone={r.result.Status === "Available" ? "green" : r.result.Status === "Suggested" ? "amber" : "red"}>{r.result.Status}</Badge> : "—"}</td>
                  <td className={td + " max-w-[320px] text-xs text-ink-600"}>
                    {r.messages.map((m, i) => <div key={i}>{m}</div>)}
                    {isCreate && r.result.OU && <div className="truncate text-ink-400" title={r.result.OU}>→ {r.result.OU}</div>}
                  </td>
                  {isCreate && (
                    <td className={td + " max-w-[240px] text-xs"}>
                      {r.create_status === "created" && <Badge tone="green">Created</Badge>}
                      {r.create_status === "failed" && <><Badge tone="red">Failed</Badge><div className="mt-1 text-red-700">{r.create_message}</div></>}
                    </td>
                  )}
                  {editable && (
                    <td className={td + " whitespace-nowrap"}>
                      <button className="mr-2 text-ink-500 hover:text-brand-700" title="Edit row"
                        onClick={() => { setEditing(r); setDraft(Object.fromEntries(EDIT_FIELDS.map((k) => [k, r.raw[k] || ""]))); }}>
                        <Pencil className="h-3.5 w-3.5" />
                      </button>
                      <button className="text-xs text-ink-500 hover:text-brand-700" onClick={() => patch.mutate({ row: r.id, body: { excluded: !r.excluded } })}>
                        {r.excluded ? "Include" : "Exclude"}
                      </button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>

      <Modal open={!!editing} title={`Edit row ${editing?.row_no}`} onClose={() => setEditing(null)} wide
        footer={<>
          <Button variant="secondary" onClick={() => setEditing(null)}>Cancel</Button>
          <Button loading={patch.isPending} onClick={() => editing && patch.mutate({ row: editing.id, body: { raw: draft } })}>Save</Button>
        </>}>
        <div className="grid gap-3 sm:grid-cols-2">
          {EDIT_FIELDS.filter((k) => isCreate || ["FirstName", "LastName", "DisplayName"].includes(k)).map((k) => (
            <Field key={k} label={k}><Input value={draft[k] || ""} onChange={(e) => setDraft((d) => ({ ...d, [k]: e.target.value }))} /></Field>
          ))}
        </div>
        {patch.error && <div className="mt-3"><Alert>{(patch.error as Error).message}</Alert></div>}
      </Modal>

      <Modal open={confirmOpen} title="Create users in Active Directory" onClose={() => setConfirmOpen(false)}
        footer={<>
          <Button variant="secondary" onClick={() => setConfirmOpen(false)}>Cancel</Button>
          <Button loading={act.isPending} onClick={() => act.mutate("execute")}>Create {j.eligible} users</Button>
        </>}>
        <div className="space-y-2 text-sm text-ink-700">
          <p><b>{j.eligible}</b> accounts will be created using the suggested display names and usernames.</p>
          <p>Rows with errors or marked excluded are skipped. Every name is checked again just before it is created.</p>
          <p>Generated passwords can be downloaded <b>once</b> after the run (kept for 24 hours).</p>
        </div>
      </Modal>
    </>
  );
}
