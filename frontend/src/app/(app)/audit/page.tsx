"use client";

import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { Fragment, useState } from "react";
import { Badge, Button, Card, Empty, Field, Input, PageHeader, Select, Spinner, Table, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useDomain } from "@/lib/domain";

type Entry = { domain_id: number | null; id: number; created_at: string; actor: string; ip: string; action: string; target_type: string; target: string; details: Record<string, unknown>; result: string; message: string | null };

export default function AuditPage() {
  const { domains } = useDomain();
  const domainName = (id: number | null) => (id == null ? "—" : domains.find((d) => d.id === id)?.name ?? `#${id}`);
  const [filters, setFilters] = useState({ actor: "", action: "", result: "", q: "", domain_id: "", date_from: "", date_to: "" });
  const [page, setPage] = useState(1);
  const [open, setOpen] = useState<number | null>(null);
  const params = new URLSearchParams(Object.entries(filters).filter(([, v]) => v));
  const { data, isLoading } = useQuery({
    queryKey: ["audit", params.toString(), page],
    queryFn: () => api<{ total: number; items: Entry[] }>(`/audit?${params}&page=${page}&size=50`),
    placeholderData: (p) => p,
  });
  const f = (k: keyof typeof filters) => ({ value: filters[k], onChange: (e: { target: { value: string } }) => { setPage(1); setFilters({ ...filters, [k]: e.target.value }); } });
  const pages = data ? Math.max(1, Math.ceil(data.total / 50)) : 1;

  return (
    <>
      <PageHeader title="Audit log" subtitle="Every sign-in and change, with who, when and from where."
        actions={<a href={`/api/v1/audit/export?${params}`}><Button variant="secondary"><Download className="h-4 w-4" /> Export CSV</Button></a>} />
      <Card className="mb-4">
        <div className="grid gap-3 sm:grid-cols-3 xl:grid-cols-7">
          <Field label="Actor"><Input {...f("actor")} placeholder="username" /></Field>
          <Field label="Action starts with"><Input {...f("action")} placeholder="ad.user" /></Field>
          <Field label="Result"><Select {...f("result")}><option value="">Any</option><option value="success">Success</option><option value="failure">Failure</option></Select></Field>
          <Field label="Domain"><Select {...f("domain_id")}><option value="">Any</option>{domains.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</Select></Field>
          <Field label="Target contains"><Input {...f("q")} /></Field>
          <Field label="From"><Input type="date" {...f("date_from")} /></Field>
          <Field label="To (exclusive)"><Input type="date" {...f("date_to")} /></Field>
        </div>
      </Card>
      <Card>
        {isLoading || !data ? <Spinner /> : !data.items.length ? <Empty>No entries.</Empty> : (
          <>
            <Table>
              <thead><tr><th className={th}>Time</th><th className={th}>Actor</th><th className={th}>Domain</th><th className={th}>Action</th><th className={th}>Target</th><th className={th}>Result</th><th className={th}>IP</th></tr></thead>
              <tbody>
                {data.items.map((a) => (
                  <Fragment key={a.id}>
                    <tr className="cursor-pointer hover:bg-ink-50" onClick={() => setOpen(open === a.id ? null : a.id)}>
                      <td className={td + " whitespace-nowrap text-ink-500"}>{fmtDate(a.created_at)}</td>
                      <td className={td}>{a.actor || "—"}</td>
                      <td className={td + " text-xs"}>{domainName(a.domain_id)}</td>
                      <td className={td}><code className="text-xs">{a.action}</code></td>
                      <td className={td + " max-w-[360px] truncate"} title={a.target}>{a.target}</td>
                      <td className={td}><Badge tone={a.result === "success" ? "green" : "red"}>{a.result}</Badge></td>
                      <td className={td + " text-xs text-ink-500"}>{a.ip}</td>
                    </tr>
                    {open === a.id && (
                      <tr>
                        <td colSpan={7} className="bg-ink-50 px-3 py-2">
                          {a.message && <div className="mb-1 text-sm text-red-700">{a.message}</div>}
                          <pre className="overflow-x-auto text-xs text-ink-700">{JSON.stringify(a.details, null, 2)}</pre>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </Table>
            <div className="mt-3 flex items-center justify-between text-sm text-ink-500">
              <span>{data.total} entries</span>
              <div className="flex items-center gap-2">
                <Button size="sm" variant="secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
                <span>{page} / {pages}</span>
                <Button size="sm" variant="secondary" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</Button>
              </div>
            </div>
          </>
        )}
      </Card>
    </>
  );
}
