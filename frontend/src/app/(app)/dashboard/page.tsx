"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { Badge, Card, Empty, PageHeader, Spinner, Table, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useMe } from "@/lib/auth";
import { JobStatus } from "../imports/status";

type Dash = {
  ad_mode: string;
  users_created_30d: number;
  ad_failures_30d: number;
  imports_30d: number;
  app_users: number | null;
  recent_jobs: { id: number; file_name: string; mode: string; status: string; total: number; created_count: number; created_at: string; uploaded_by: string }[];
  recent_activity: { id: number; created_at: string; actor: string; action: string; target: string; result: string }[] | null;
};

function Stat({ label, value, note }: { label: string; value: number | string; note?: string }) {
  return (
    <div className="rounded-lg border border-ink-200 bg-white px-5 py-4">
      <div className="text-xs font-medium uppercase tracking-wide text-ink-500">{label}</div>
      <div className="mt-1 text-2xl font-semibold text-ink-900">{value}</div>
      {note && <div className="text-xs text-ink-500">{note}</div>}
    </div>
  );
}

export default function Dashboard() {
  const { data: me } = useMe();
  const { data, isLoading } = useQuery({ queryKey: ["dashboard"], queryFn: () => api<Dash>("/dashboard") });
  if (isLoading || !data) return <Spinner />;

  return (
    <>
      <PageHeader title={`Welcome, ${me?.full_name || me?.username}`} subtitle="Last 30 days" />
      {data.ad_mode === "mock" && (
        <div className="mb-5 rounded-md bg-amber-50 px-4 py-2.5 text-sm text-amber-800 ring-1 ring-amber-200">
          Test mode: the app is using the built-in mock directory, not your domain. An admin can switch to LDAP in AD settings.
        </div>
      )}
      <div className="mb-6 grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="AD users created" value={data.users_created_30d} />
        <Stat label="Bulk imports" value={data.imports_30d} />
        <Stat label="Failed AD actions" value={data.ad_failures_30d} />
        {data.app_users !== null && <Stat label="App users" value={data.app_users} />}
      </div>
      <div className="grid gap-6 xl:grid-cols-2">
        <Card title="Recent imports" actions={<Link className="text-sm text-brand-600 hover:underline" href="/imports">All imports</Link>}>
          {data.recent_jobs.length === 0 ? (
            <Empty>No imports yet.</Empty>
          ) : (
            <Table>
              <thead>
                <tr><th className={th}>File</th><th className={th}>Mode</th><th className={th}>Rows</th><th className={th}>Status</th><th className={th}>When</th></tr>
              </thead>
              <tbody>
                {data.recent_jobs.map((j) => (
                  <tr key={j.id}>
                    <td className={td}><Link className="text-brand-700 hover:underline" href={`/imports/${j.id}`}>{j.file_name}</Link></td>
                    <td className={td}>{j.mode}</td>
                    <td className={td}>{j.total}</td>
                    <td className={td}><JobStatus status={j.status} /></td>
                    <td className={td}>{fmtDate(j.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
        </Card>
        {data.recent_activity && (
          <Card title="Recent activity" actions={<Link className="text-sm text-brand-600 hover:underline" href="/audit">Audit log</Link>}>
            <Table>
              <tbody>
                {data.recent_activity.map((a) => (
                  <tr key={a.id}>
                    <td className={td + " whitespace-nowrap text-ink-500"}>{fmtDate(a.created_at)}</td>
                    <td className={td}>{a.actor}</td>
                    <td className={td}><code className="text-xs">{a.action}</code></td>
                    <td className={td + " max-w-[220px] truncate"} title={a.target}>{a.target}</td>
                    <td className={td}><Badge tone={a.result === "success" ? "green" : "red"}>{a.result}</Badge></td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </Card>
        )}
      </div>
    </>
  );
}
