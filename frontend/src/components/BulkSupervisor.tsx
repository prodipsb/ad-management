"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { Alert, Button, Card, Empty, Input, Select, Spinner, Table, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Unassigned = {
  synced_at: string | null; total: number; departments: string[];
  rows: { sam: string; name: string; department: string; title: string }[];
};

const ALL = "\u0000all";

export default function BulkSupervisor({ candidates }: { candidates: { id: number; username: string }[] }) {
  const qc = useQueryClient();
  const [q, setQ] = useState("");
  const [department, setDepartment] = useState(ALL);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [supervisor, setSupervisor] = useState("");

  const params = new URLSearchParams();
  if (q.trim()) params.set("q", q.trim());
  if (department !== ALL) params.set("department", department);
  const list = useQuery({
    queryKey: ["sup-unassigned", q.trim(), department],
    queryFn: () => api<Unassigned>(`/supervisors/unassigned?${params}`),
    placeholderData: keepPreviousData,
  });

  const assign = useMutation({
    mutationFn: () => api<{ assigned: number; skipped: { sam: string; reason: string }[] }>("/supervisors/bulk", {
      body: { employee_sams: [...picked], supervisor_id: Number(supervisor) },
    }),
    onSuccess: () => {
      setPicked(new Set());
      for (const key of ["sup-unassigned", "sup-list", "sup-emps", "sup-hist", "sup-emp"]) qc.invalidateQueries({ queryKey: [key] });
    },
  });

  const rows = list.data?.rows ?? [];
  const allShown = rows.length > 0 && rows.every((r) => picked.has(r.sam));
  // Changing the filter clears the selection, so nobody hidden from view gets assigned.
  const filter = (change: () => void) => { change(); setPicked(new Set()); };
  const toggle = (sam: string) => {
    const next = new Set(picked);
    if (!next.delete(sam)) next.add(sam);
    setPicked(next);
  };

  return (
    <Card title={`Employees without a supervisor${list.data ? ` (${list.data.total})` : ""}`} className="mb-4">
      <div className="mb-3 flex flex-wrap gap-2">
        <Input className="max-w-xs" placeholder="Search name, username, title or OU" value={q} onChange={(e) => filter(() => setQ(e.target.value))} />
        <Select className="max-w-[220px]" aria-label="Department" value={department} onChange={(e) => filter(() => setDepartment(e.target.value))}>
          <option value={ALL}>All departments</option>
          {list.data?.departments.map((d) => <option key={d} value={d}>{d || "(no department)"}</option>)}
        </Select>
        <div className="ml-auto flex gap-2">
          <Select aria-label="Supervisor" value={supervisor} onChange={(e) => setSupervisor(e.target.value)}>
            <option value="">Choose supervisor…</option>
            {candidates.map((c) => <option key={c.id} value={c.id}>{c.username}</option>)}
          </Select>
          <Button loading={assign.isPending} disabled={!picked.size || !supervisor} onClick={() => assign.mutate()}>
            Assign {picked.size || ""}
          </Button>
        </div>
      </div>
      {assign.error && <div className="mb-3"><Alert>{(assign.error as Error).message}</Alert></div>}
      {assign.data && (
        <div className="mb-3">
          <Alert tone={assign.data.skipped.length ? "amber" : "green"}>
            {assign.data.assigned} assigned.{assign.data.skipped.map((s) => ` ${s.sam}: ${s.reason}`).join("")}
          </Alert>
        </div>
      )}
      {list.error ? <Alert>{(list.error as Error).message}</Alert> : !list.data ? <Spinner /> : !list.data.synced_at ? (
        <Empty>Run <Link className="underline" href="/sync">Directory sync</Link> first: this list comes from the synchronised directory.</Empty>
      ) : !rows.length ? <Empty>Nobody found without a supervisor.</Empty> : (
        <>
          <div className="max-h-96 overflow-y-auto">
            <Table>
              <thead><tr>
                <th className={th}><input type="checkbox" aria-label="Select all shown" className="h-4 w-4 accent-brand-600" checked={allShown}
                  onChange={() => setPicked(allShown ? new Set() : new Set(rows.map((r) => r.sam)))} /></th>
                <th className={th}>Name</th><th className={th}>Username</th><th className={th}>Department</th><th className={th}>Title</th>
              </tr></thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.sam} className="cursor-pointer hover:bg-ink-50" onClick={() => toggle(r.sam)}>
                    <td className={td}><input type="checkbox" aria-label={`Select ${r.sam}`} className="h-4 w-4 accent-brand-600" checked={picked.has(r.sam)} readOnly /></td>
                    <td className={td}>{r.name}</td><td className={td}><code className="text-xs">{r.sam}</code></td>
                    <td className={td}>{r.department || "—"}</td><td className={td}>{r.title || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </div>
          <div className="mt-2 text-xs text-ink-500">
            {list.data.total > rows.length && `Showing the first ${rows.length}. Filter to narrow it down. `}
            Enabled accounts only, as of the last sync ({fmtDate(list.data.synced_at)}).
          </div>
        </>
      )}
    </Card>
  );
}
