"use client";

import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { Alert, Button, Card, Empty, Field, Input, PageHeader, Select, Spinner, Table, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useCan } from "@/lib/auth";
import { useDomain } from "@/lib/domain";

type Param = { name: string; label: string; type: "text" | "number" | "date" | "select"; options?: string[]; default?: number };
type Rep = { key: string; title: string; description: string; params: Param[]; from_snapshot: boolean };
type Result = { title: string; columns: string[]; rows: (string | number)[][]; total: number; preview_only: boolean; truncated: boolean; data_as_of: string | null };

function ReportsInner() {
  const can = useCan();
  const { domain } = useDomain();
  const sp = useSearchParams();
  const cat = useQuery({ queryKey: ["report-catalogue"], queryFn: () => api<Rep[]>("/reports") });
  const [key, setKey] = useState(sp.get("key") || "");
  const [vals, setVals] = useState<Record<string, string>>(() => Object.fromEntries([...sp.entries()].filter(([k]) => k !== "key")));
  const [applied, setApplied] = useState<Record<string, string> | null>(sp.get("key") ? Object.fromEntries([...sp.entries()].filter(([k]) => k !== "key")) : null);

  const rep = cat.data?.find((r) => r.key === key);
  useEffect(() => { if (!key && cat.data?.length) setKey(cat.data[0].key); }, [cat.data, key]);

  const qs = (extra: Record<string, string> = {}) => {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries({ ...(applied ?? {}), ...extra })) if (v !== "") p.set(k, v);
    return p.toString();
  };
  const res = useQuery({
    queryKey: ["report", key, applied], enabled: !!rep && applied !== null, retry: false,
    queryFn: () => api<Result>(`/reports/${key}?${qs()}`),
  });

  function pick(k: string) {
    setKey(k); setApplied(null);
    const r = cat.data?.find((x) => x.key === k);
    setVals(Object.fromEntries((r?.params ?? []).filter((p) => p.default !== undefined).map((p) => [p.name, String(p.default)])));
  }
  const download = (format: string) => `/api/v1/reports/${key}?${qs({ format, domain_id: String(domain?.id ?? "") })}`;

  if (cat.isLoading) return <Spinner />;
  if (!cat.data?.length) return <Empty>No reports are available to your role.</Empty>;

  return (
    <>
      <PageHeader title="Reports" subtitle={`Domain: ${domain?.name ?? ""}. Exports are recorded in the audit log.`} />
      <div className="grid gap-6 xl:grid-cols-4">
        <Card title="Report" className="xl:col-span-1">
          <div className="space-y-4">
            <Select value={key} onChange={(e) => pick(e.target.value)}>
              {cat.data.map((r) => <option key={r.key} value={r.key}>{r.title}</option>)}
            </Select>
            {rep && <p className="text-sm text-ink-600">{rep.description}</p>}
            {rep?.params.map((p) => (
              <Field key={p.name} label={p.label}>
                {p.type === "select" ? (
                  <Select value={vals[p.name] ?? ""} onChange={(e) => setVals({ ...vals, [p.name]: e.target.value })}>
                    {p.options!.map((o) => <option key={o} value={o}>{o || "Any"}</option>)}
                  </Select>
                ) : (
                  <Input type={p.type} value={vals[p.name] ?? ""} onChange={(e) => setVals({ ...vals, [p.name]: e.target.value })} />
                )}
              </Field>
            ))}
            <Button onClick={() => setApplied({ ...vals })}>Run report</Button>
          </div>
        </Card>
        <Card className="xl:col-span-3" title={res.data?.title ?? "Result"} actions={
          res.data && can("report.export") ? (
            <div className="flex gap-2">
              {(["csv", "xlsx", "pdf"] as const).map((f) => (
                <a key={f} href={download(f)}><Button size="sm" variant="secondary"><Download className="h-3.5 w-3.5" /> {f.toUpperCase()}</Button></a>
              ))}
            </div>) : undefined}>
          {applied === null ? <Empty>Choose a report and run it.</Empty>
            : res.isLoading ? <Spinner />
            : res.error ? <Alert>{(res.error as Error).message}</Alert>
            : !res.data!.rows.length ? <Empty>No rows.</Empty> : (
              <>
                <p className="mb-2 text-sm text-ink-500">
                  {res.data!.total} row{res.data!.total === 1 ? "" : "s"}
                  {res.data!.preview_only && ` (showing the first ${res.data!.rows.length}; export for all)`}
                  {res.data!.truncated && " — capped at 50,000 rows"}
                  {res.data!.data_as_of && ` · directory data as of ${fmtDate(res.data!.data_as_of)}`}
                </p>
                <div className="overflow-x-auto">
                  <Table>
                    <thead><tr>{res.data!.columns.map((c) => <th key={c} className={th}>{c}</th>)}</tr></thead>
                    <tbody>{res.data!.rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j} className={td + " text-xs"}>{String(c)}</td>)}</tr>)}</tbody>
                  </Table>
                </div>
              </>
            )}
        </Card>
      </div>
    </>
  );
}

export default function ReportsPage() {
  return <Suspense fallback={<Spinner />}><ReportsInner /></Suspense>;
}
