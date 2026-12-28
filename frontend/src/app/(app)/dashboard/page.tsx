"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { Bars, Donut, Heatmap, LineChart, SERIES, Sparkline } from "@/components/dashboard/charts";
import { Alert, Badge, Card, Empty, PageHeader, Spinner, Table, cx, td } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useCan, useMe } from "@/lib/auth";

type Kind = "created" | "resets" | "failed" | "changes";
type Dash = {
  ad_mode: string;
  days: number;
  activity: { totals: Record<Kind, number>; previous: Record<Kind, number>; hours: ({ at: string } & Record<Kind, number>)[] };
  directory: {
    synced_at: string | null; total: number; enabled: number; disabled: number; locked: number; new_in_ad: number;
    departments: { name: string; count: number }[];
  } | null;
  attention: { key: string; count: number; text: string; button: string; href: string; tone: "high" | "medium" }[];
  alerts: Partial<Record<"high" | "medium" | "low", number>> | null;
  recent_activity: { id: number; created_at: string; actor: string; action: string; target: string; result: string }[] | null;
};

/** Daily series and a weekday × hour grid, both in the viewer's local time. */
function bucket(hours: Dash["activity"]["hours"], days: number) {
  const dates = Array.from({ length: days }, (_, i) => {
    const d = new Date();
    d.setHours(12, 0, 0, 0);
    d.setDate(d.getDate() - (days - 1 - i));
    return d;
  });
  const index = new Map(dates.map((d, i) => [d.toDateString(), i]));
  const daily = { created: Array<number>(days).fill(0), resets: Array<number>(days).fill(0), failed: Array<number>(days).fill(0) };
  const grid = Array.from({ length: 7 }, () => Array<number>(24).fill(0));
  for (const h of hours) {
    const at = new Date(h.at);
    grid[at.getDay()][at.getHours()] += h.changes;
    const i = index.get(at.toDateString());
    if (i === undefined) continue;
    daily.created[i] += h.created;
    daily.resets[i] += h.resets;
    daily.failed[i] += h.failed;
  }
  return { labels: dates.map((d) => d.toLocaleDateString(undefined, { day: "numeric", month: "short" })), daily, grid };
}

function Kpi({ label, value, children }: { label: string; value: number; children: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-ink-200 bg-white px-5 py-4">
      <div className="text-xs font-medium uppercase tracking-wide text-ink-500">{label}</div>
      <div className="mt-1 text-3xl font-semibold text-ink-900">{value.toLocaleString()}</div>
      {children}
    </div>
  );
}

/** Change against the period before. `upIsGood` only picks the colour. */
function Trend({ now, before, days, upIsGood }: { now: number; before: number; days: number; upIsGood: boolean }) {
  if (!before) return <div className="text-xs text-ink-500">none in the previous {days} days</div>;
  const pct = Math.round(((now - before) / before) * 100);
  return (
    <div className="text-xs text-ink-500">
      <span className={cx("font-medium", pct === 0 ? "" : pct > 0 === upIsGood ? "text-emerald-700" : "text-red-700")}>
        {pct > 0 ? "▲" : pct < 0 ? "▼" : "■"} {Math.abs(pct)}%
      </span>{" "}
      vs previous {days} days
    </div>
  );
}

export default function Dashboard() {
  const { data: me } = useMe();
  const can = useCan();
  const [days, setDays] = useState(30);
  const { data, error, isLoading } = useQuery({
    queryKey: ["dashboard", days], queryFn: () => api<Dash>(`/dashboard?days=${days}`), placeholderData: keepPreviousData,
  });
  if (error) return <Alert>{(error as Error).message}</Alert>;
  if (isLoading || !data) return <Spinner />;

  const { totals, previous, hours } = data.activity;
  const { labels, daily, grid } = bucket(hours, data.days);
  const dir = data.directory;
  const alertCount = data.alerts ? Object.values(data.alerts).reduce((a, b) => a + (b ?? 0), 0) : 0;

  return (
    <>
      <PageHeader title="Dashboard" subtitle={`Welcome back, ${me?.full_name || me?.username}.`}
        actions={
          <div className="flex overflow-hidden rounded-md border border-ink-200 bg-white text-sm" role="group" aria-label="Period">
            {[7, 30, 90].map((d) => (
              <button key={d} onClick={() => setDays(d)} aria-pressed={days === d}
                className={cx("px-3 py-1.5", days === d ? "bg-brand-600 text-white" : "text-ink-700 hover:bg-ink-50")}>{d}d</button>
            ))}
          </div>
        } />
      {data.ad_mode === "mock" && (
        <div className="mb-4"><Alert tone="amber">Test mode: the app is using the built-in mock directory, not your domain.</Alert></div>
      )}
      {dir && !dir.synced_at && (
        <div className="mb-4"><Alert tone="blue">Account figures are empty until the directory has been synchronised. {can("sync.view") && <Link className="underline" href="/sync">Open Directory sync</Link>}</Alert></div>
      )}

      <div className={cx("mb-4 grid gap-4 sm:grid-cols-2", dir ? "xl:grid-cols-4" : "xl:grid-cols-3")}>
        {dir && (
          <Kpi label="Total AD users" value={dir.total}>
            <div className="text-xs text-ink-500">{dir.new_in_ad.toLocaleString()} added in AD in {data.days} days</div>
            {dir.synced_at && <div className="mt-3 text-xs text-ink-400">Synced {fmtDate(dir.synced_at)}</div>}
          </Kpi>
        )}
        <Kpi label="Users created here" value={totals.created}>
          <Trend now={totals.created} before={previous.created} days={data.days} upIsGood />
          <Sparkline data={daily.created} color={SERIES.created} />
        </Kpi>
        <Kpi label="Password resets" value={totals.resets}>
          <Trend now={totals.resets} before={previous.resets} days={data.days} upIsGood={false} />
          <Sparkline data={daily.resets} color={SERIES.resets} />
        </Kpi>
        <Kpi label="Failed actions" value={totals.failed}>
          <Trend now={totals.failed} before={previous.failed} days={data.days} upIsGood={false} />
          <Sparkline data={daily.failed} color={SERIES.failed} />
        </Kpi>
      </div>

      <div className="mb-4 grid gap-4 xl:grid-cols-3">
        <div className={dir ? "xl:col-span-2" : "xl:col-span-3"}>
          <Card title="User activity per day">
            <LineChart labels={labels} series={[
              { name: "Users created", color: SERIES.created, data: daily.created },
              { name: "Password resets", color: SERIES.resets, data: daily.resets },
            ]} />
          </Card>
        </div>
        {dir && (
          <Card title="Account status">
            {dir.total ? (
              <Donut center={`${Math.round((dir.enabled / dir.total) * 100)}%`} caption="enabled" parts={[
                { name: "Enabled", value: dir.enabled, color: "#0ca30c" },
                { name: "Disabled", value: dir.disabled, color: "#c0c6cc" },
                { name: "Locked", value: dir.locked, color: "#d03b3b" },
              ]} />
            ) : <Empty>No synchronised accounts yet.</Empty>}
          </Card>
        )}
      </div>

      <div className="mb-4 grid gap-4 lg:grid-cols-2">
        <Card title="Needs your attention">
          {data.attention.length === 0 ? <Empty>Nothing is waiting for you.</Empty> : (
            <ul className="space-y-2">
              {data.attention.map((a) => (
                <li key={a.key} className={cx("flex items-center justify-between gap-3 rounded-md border border-l-4 border-ink-200 px-3 py-2 text-sm", a.tone === "high" ? "border-l-red-500" : "border-l-amber-400")}>
                  <span><b>{a.count.toLocaleString()}</b> {a.text}</span>
                  <Link href={a.href} className="rounded-md bg-brand-600 px-3 py-1 text-xs font-medium text-white hover:bg-brand-700">{a.button}</Link>
                </li>
              ))}
            </ul>
          )}
        </Card>
        {data.alerts && (
          <Card title="Open alerts by severity" actions={<Link className="text-sm text-brand-600 hover:underline" href="/alerts">All alerts</Link>}>
            <Donut center={String(alertCount)} caption="open" parts={[
              { name: "High", value: data.alerts.high ?? 0, color: "#d03b3b" },
              { name: "Medium", value: data.alerts.medium ?? 0, color: "#ec835a" },
              { name: "Low", value: data.alerts.low ?? 0, color: "#fab219" },
            ]} />
          </Card>
        )}
      </div>

      <div className="mb-4 grid gap-4 xl:grid-cols-3">
        <div className={dir ? "xl:col-span-2" : "xl:col-span-3"}>
          <Card title="When do changes happen?"><Heatmap grid={grid} /></Card>
        </div>
        {dir && (
          <Card title="Users by department">
            {dir.departments.length ? <Bars rows={dir.departments} /> : <Empty>No synchronised accounts yet.</Empty>}
          </Card>
        )}
      </div>

      {data.recent_activity && (
        <Card title="Recent activity" actions={<Link className="text-sm text-brand-600 hover:underline" href="/audit">Audit log</Link>}>
          {data.recent_activity.length === 0 ? <Empty>No activity yet.</Empty> : (
            <Table>
              <tbody>
                {data.recent_activity.map((a) => (
                  <tr key={a.id}>
                    <td className={td + " whitespace-nowrap text-ink-500"}>{fmtDate(a.created_at)}</td>
                    <td className={td}>{a.actor}</td>
                    <td className={td}><code className="text-xs">{a.action}</code></td>
                    <td className={td + " max-w-[320px] truncate"} title={a.target}>{a.target}</td>
                    <td className={td}><Badge tone={a.result === "success" ? "green" : "red"}>{a.result}</Badge></td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
        </Card>
      )}
    </>
  );
}
