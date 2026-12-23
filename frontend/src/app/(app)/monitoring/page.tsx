"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { Alert, Badge, Card, Empty, Field, PageHeader, Select, Spinner } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useCan } from "@/lib/auth";

type Finding = { id: string; severity: "high" | "medium" | "low" | "info"; title: string; count: number; detail: string; report: string | null; report_params: Record<string, string | number> };
type Overview = {
  domain: { id: number; name: string }; data_as_of: string | null;
  metrics: { users: number; enabled: number; disabled: number; locked: number; created_30d: number; privileged: number; stale: number; stale_days: number };
  findings: Finding[];
  security: { failed_logins_24h: number; app_accounts_locked: number; failed_resets_24h: number } | null;
  trend: { at: string; users: number }[];
};

const TONE = { high: "red", medium: "amber", low: "blue", info: "gray" } as const;

function Stat({ label, value, tone }: { label: string; value: number | string; tone?: string }) {
  return (
    <div className="rounded-lg border border-ink-200 bg-white px-4 py-3">
      <div className="text-xs uppercase tracking-wide text-ink-500">{label}</div>
      <div className={`text-2xl font-semibold ${tone ?? "text-ink-900"}`}>{value}</div>
    </div>
  );
}

function Spark({ points }: { points: { users: number }[] }) {
  if (points.length < 2) return <p className="text-sm text-ink-500">Needs at least two successful syncs.</p>;
  const vals = points.map((p) => p.users);
  const lo = Math.min(...vals), hi = Math.max(...vals), span = hi - lo || 1;
  const d = vals.map((v, i) => `${(i / (vals.length - 1)) * 300},${46 - ((v - lo) / span) * 40}`).join(" ");
  return (
    <div>
      <svg viewBox="0 0 300 50" className="h-14 w-full" role="img" aria-label={`Users per sync, from ${vals[0]} to ${vals[vals.length - 1]}`}>
        <polyline points={d} fill="none" stroke="#195a54" strokeWidth="2" />
      </svg>
      <div className="flex justify-between text-xs text-ink-500"><span>{vals[0]}</span><span>last {vals.length} syncs</span><span>{vals[vals.length - 1]}</span></div>
    </div>
  );
}

export default function MonitoringPage() {
  const can = useCan();
  const [days, setDays] = useState(90);
  const q = useQuery({ queryKey: ["monitoring", days], queryFn: () => api<Overview>(`/monitoring/overview?stale_days=${days}`) });
  if (q.isLoading) return <Spinner />;
  if (q.error) return <Alert>{(q.error as Error).message}</Alert>;
  const o = q.data!;
  const m = o.metrics;
  const link = (f: Finding) => {
    if (!f.report || !can("report.view")) return null;
    const qs = new URLSearchParams({ key: f.report, ...Object.fromEntries(Object.entries(f.report_params).map(([k, v]) => [k, String(v)])) });
    return <Link className="text-sm text-brand-600 hover:underline" href={`/reports?${qs}`}>Open report</Link>;
  };

  return (
    <>
      <PageHeader title="Monitoring" subtitle={`Directory data as of ${o.data_as_of ? fmtDate(o.data_as_of) : "— (never synchronised)"}. Figures come from the last sync, not live AD.`} />
      <div className="mb-6 grid grid-cols-2 gap-3 md:grid-cols-6">
        <Stat label="Users" value={m.users} /><Stat label="Enabled" value={m.enabled} /><Stat label="Disabled" value={m.disabled} />
        <Stat label="Locked" value={m.locked} tone={m.locked ? "text-amber-700" : undefined} />
        <Stat label="New (30 d)" value={m.created_30d} /><Stat label="Privileged" value={m.privileged} />
      </div>
      <div className="grid gap-6 xl:grid-cols-3">
        <Card title="Findings" className="xl:col-span-2" actions={
          <Field label="Stale after"><Select value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {[30, 60, 90, 180, 365].map((d) => <option key={d} value={d}>{d} days</option>)}
          </Select></Field>}>
          {!o.findings.length ? <Empty>Nothing needs attention.</Empty> : (
            <ul className="divide-y divide-ink-100">
              {o.findings.map((f) => (
                <li key={f.id} className="flex items-start gap-3 py-3">
                  <Badge tone={TONE[f.severity]}>{f.severity}</Badge>
                  <div className="min-w-0 flex-1">
                    <div className="font-medium text-ink-900">{f.title}{f.count > 0 && <span className="ml-2 text-ink-500">· {f.count}</span>}</div>
                    <div className="text-sm text-ink-600">{f.detail}</div>
                  </div>
                  {link(f)}
                </li>
              ))}
            </ul>
          )}
        </Card>
        <div className="space-y-6">
          <Card title="Users per sync"><Spark points={o.trend} /></Card>
          {o.security && (
            <Card title="Application security (last 24 h, all domains)">
              <dl className="space-y-1 text-sm">
                <div className="flex justify-between"><dt>Failed sign-ins</dt><dd className="font-medium">{o.security.failed_logins_24h}</dd></div>
                <div className="flex justify-between"><dt>Locked app accounts</dt><dd className="font-medium">{o.security.app_accounts_locked}</dd></div>
                <div className="flex justify-between"><dt>Failed password resets</dt><dd className="font-medium">{o.security.failed_resets_24h}</dd></div>
              </dl>
            </Card>
          )}
        </div>
      </div>
    </>
  );
}
