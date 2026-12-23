"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Play } from "lucide-react";
import { Fragment, useEffect, useState } from "react";
import { Alert, Badge, Button, Card, Checkbox, Empty, Field, Input, PageHeader, Select, Spinner, Table, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useCan } from "@/lib/auth";

type Run = {
  id: number; trigger: string; started_by: string; force: boolean; status: string; started_at: string; finished_at: string | null;
  users_seen: number; users_added: number; users_changed: number; users_removed: number; groups_seen: number;
  groups_added: number; groups_removed: number; changes_total: number; error: string | null;
};
type Change = { type: string; sam?: string; name?: string; fields?: Record<string, unknown> };
type Summary = {
  users: number; enabled: number; disabled: number; locked: number; groups: number; last_run: Run | null; last_success_at: string | null;
  schedule: { enabled: boolean; interval_minutes: number; next_due: string | null };
};
type SUser = {
  guid: string; sam: string; display_name: string; mail: string; dn: string; enabled: boolean; locked: boolean; department: string;
  title: string; groups: string[]; last_logon: string | null; removed_at: string | null;
};

const TONE: Record<string, "green" | "red" | "amber" | "blue" | "gray"> = { success: "green", failed: "red", running: "blue", queued: "amber" };

function Stat({ label, value }: { label: string; value: number | string }) {
  return (
    <div className="rounded-lg border border-ink-200 bg-white px-4 py-3">
      <div className="text-xs uppercase tracking-wide text-ink-500">{label}</div>
      <div className="text-2xl font-semibold text-ink-900">{value}</div>
    </div>
  );
}

function RunDetail({ id }: { id: number }) {
  const q = useQuery({ queryKey: ["sync-run", id], queryFn: () => api<{ changes: Change[]; changes_hidden?: boolean; changes_total: number }>(`/sync/runs/${id}`) });
  if (q.isLoading) return <Spinner />;
  if (q.data?.changes_hidden) return <p className="text-sm text-ink-500">Change details are hidden for scoped roles.</p>;
  const rows = q.data?.changes ?? [];
  if (!rows.length) return <p className="text-sm text-ink-500">No changes in this run.</p>;
  return (
    <div className="max-h-72 overflow-auto text-sm">
      {rows.map((c, i) => (
        <div key={i} className="border-b border-ink-100 py-1">
          <Badge tone={c.type === "removed" || c.type === "group_removed" ? "red" : c.type === "added" || c.type === "group_added" ? "green" : "amber"}>{c.type.replace("_", " ")}</Badge>{" "}
          <span className="font-medium">{c.sam || c.name}</span>
          {c.fields && Object.entries(c.fields).map(([k, v]) => (
            <span key={k} className="ml-2 text-xs text-ink-600">
              {k}: {Array.isArray(v) && v.length === 2 && !k.startsWith("groups_") ? `${String(v[0] || "—")} → ${String(v[1] || "—")}` : (v as string[]).join(", ")}
            </span>
          ))}
        </div>
      ))}
      {(q.data?.changes_total ?? 0) > rows.length && <p className="pt-2 text-xs text-ink-500">Showing the first {rows.length} of {q.data?.changes_total} changes.</p>}
    </div>
  );
}

export default function SyncPage() {
  const qc = useQueryClient();
  const can = useCan();
  const manage = can("sync.manage");
  const [open, setOpen] = useState<number | null>(null);
  const [force, setForce] = useState(false);
  const [state, setState] = useState("");
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const [sched, setSched] = useState({ enabled: false, interval_minutes: 60 });

  const sum = useQuery({
    queryKey: ["sync-summary"], queryFn: () => api<Summary>("/sync/summary"),
    refetchInterval: (query) => (["queued", "running"].includes(query.state.data?.last_run?.status ?? "") ? 2000 : false),
  });
  const runs = useQuery({
    queryKey: ["sync-runs", sum.data?.last_run?.id, sum.data?.last_run?.status], queryFn: () => api<{ items: Run[] }>("/sync/runs?page_size=15"),
  });
  const users = useQuery({
    queryKey: ["sync-users", state, q, page, sum.data?.last_run?.id, sum.data?.last_run?.status],
    queryFn: () => api<{ total: number; items: SUser[] }>(`/sync/users?page=${page}&page_size=25&state=${state}&q=${encodeURIComponent(q)}`),
  });
  useEffect(() => { if (sum.data) setSched({ enabled: sum.data.schedule.enabled, interval_minutes: sum.data.schedule.interval_minutes }); }, [sum.data?.schedule.enabled, sum.data?.schedule.interval_minutes]); // eslint-disable-line react-hooks/exhaustive-deps

  const run = useMutation({
    mutationFn: () => api("/sync/run", { body: { force } }),
    onSuccess: () => { setForce(false); qc.invalidateQueries({ queryKey: ["sync-summary"] }); },
  });
  const save = useMutation({
    mutationFn: () => api("/sync/schedule", { method: "PUT", body: sched }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["sync-summary"] }),
  });

  const s = sum.data;
  const last = s?.last_run;
  const active = !!last && ["queued", "running"].includes(last.status);

  return (
    <>
      <PageHeader title="Directory sync" subtitle="Read-only copy of this domain's users and groups, refreshed on a schedule or on demand. Nothing is written to AD."
        actions={manage ? <Button loading={run.isPending || active} onClick={() => run.mutate()}><Play className="h-4 w-4" /> {active ? "Sync running…" : "Sync now"}</Button> : undefined} />
      {run.error && <div className="mb-4"><Alert>{(run.error as Error).message}</Alert></div>}
      {last?.status === "failed" && (
        <div className="mb-4">
          <Alert>
            Last sync failed: {last.error}
            {manage && last.error?.startsWith("Refusing") && (
              <div className="mt-2"><Checkbox label="Force the next run (I know this many accounts really were removed)" checked={force} onChange={setForce} /></div>
            )}
          </Alert>
        </div>
      )}
      {!s ? <Spinner /> : (
        <>
          <div className="mb-6 grid grid-cols-2 gap-3 md:grid-cols-5">
            <Stat label="Users" value={s.users} /><Stat label="Enabled" value={s.enabled} /><Stat label="Disabled" value={s.disabled} />
            <Stat label="Locked" value={s.locked} /><Stat label="Groups" value={s.groups} />
          </div>
          <div className="mb-6 grid gap-6 xl:grid-cols-3">
            <Card title="Schedule">
              <div className="space-y-3 text-sm">
                <Checkbox label="Sync automatically" checked={sched.enabled} disabled={!manage} onChange={(v) => setSched({ ...sched, enabled: v })} />
                <Field label="Every (minutes)" hint="5 to 10080">
                  <Input type="number" min={5} max={10080} disabled={!manage} value={sched.interval_minutes}
                    onChange={(e) => setSched({ ...sched, interval_minutes: Number(e.target.value) })} />
                </Field>
                <p className="text-ink-500">
                  Last successful sync: {fmtDate(s.last_success_at)}<br />
                  Next scheduled: {s.schedule.enabled ? fmtDate(s.schedule.next_due) : "off"}
                </p>
                {manage && <Button variant="secondary" loading={save.isPending} onClick={() => save.mutate()}>Save schedule</Button>}
                {save.error && <Alert>{(save.error as Error).message}</Alert>}
              </div>
            </Card>
            <Card title="Run history" className="xl:col-span-2">
              {!runs.data ? <Spinner /> : !runs.data.items.length ? <Empty>No sync has run yet.</Empty> : (
                <Table>
                  <thead><tr><th className={th}>Started</th><th className={th}>By</th><th className={th}>Result</th><th className={th}>Added</th><th className={th}>Changed</th><th className={th}>Removed</th><th className={th}></th></tr></thead>
                  <tbody>
                    {runs.data.items.map((r) => (
                      <Fragment key={r.id}>
                        <tr>
                          <td className={td + " whitespace-nowrap"}>{fmtDate(r.started_at)}</td>
                          <td className={td}>{r.trigger === "scheduled" ? "schedule" : r.started_by}{r.force && " (forced)"}</td>
                          <td className={td}><Badge tone={TONE[r.status] ?? "gray"}>{r.status}</Badge></td>
                          <td className={td}>{r.users_added}{r.groups_added ? ` +${r.groups_added}g` : ""}</td>
                          <td className={td}>{r.users_changed}</td>
                          <td className={td}>{r.users_removed}{r.groups_removed ? ` +${r.groups_removed}g` : ""}</td>
                          <td className={td + " text-right"}><Button size="sm" variant="ghost" onClick={() => setOpen(open === r.id ? null : r.id)}>{open === r.id ? "Hide" : "Details"}</Button></td>
                        </tr>
                        {open === r.id && (
                          <tr><td colSpan={7} className={td + " bg-ink-50"}>
                            {r.error && <p className="mb-2 text-sm text-red-700">{r.error}</p>}
                            <p className="mb-2 text-xs text-ink-500">Saw {r.users_seen} users and {r.groups_seen} groups; finished {fmtDate(r.finished_at)}.</p>
                            <RunDetail id={r.id} />
                          </td></tr>
                        )}
                      </Fragment>
                    ))}
                  </tbody>
                </Table>
              )}
            </Card>
          </div>
        </>
      )}
      <Card title="Synchronised users" actions={
        <div className="flex gap-2">
          <Input placeholder="Search name, login, mail" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} />
          <Select value={state} onChange={(e) => { setState(e.target.value); setPage(1); }}>
            <option value="">In AD</option><option value="enabled">Enabled</option><option value="disabled">Disabled</option>
            <option value="locked">Locked</option><option value="removed">Removed from AD</option>
          </Select>
        </div>}>
        {!users.data ? <Spinner /> : !users.data.items.length ? <Empty>No users yet. Run a sync.</Empty> : (
          <>
            <Table>
              <thead><tr><th className={th}>User</th><th className={th}>Department</th><th className={th}>Groups</th><th className={th}>State</th><th className={th}>Last logon</th></tr></thead>
              <tbody>
                {users.data.items.map((u) => (
                  <tr key={u.guid}>
                    <td className={td}><div className="font-medium">{u.display_name}</div><div className="text-xs text-ink-500">{u.sam} {u.mail && `· ${u.mail}`}</div></td>
                    <td className={td}>{u.department || "—"}<div className="text-xs text-ink-500">{u.title}</div></td>
                    <td className={td + " text-xs"}>{u.groups.join(", ") || "—"}</td>
                    <td className={td}><div className="flex gap-1">
                      {u.removed_at ? <Badge tone="red">Removed</Badge> : u.enabled ? <Badge tone="green">Enabled</Badge> : <Badge>Disabled</Badge>}
                      {u.locked && <Badge tone="red">Locked</Badge>}
                    </div></td>
                    <td className={td + " whitespace-nowrap"}>{fmtDate(u.last_logon)}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <div className="mt-3 flex items-center justify-between text-sm text-ink-500">
              <span>{users.data.total} users</span>
              <span className="flex gap-2">
                <Button size="sm" variant="secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
                <Button size="sm" variant="secondary" disabled={page * 25 >= users.data.total} onClick={() => setPage(page + 1)}>Next</Button>
              </span>
            </div>
          </>
        )}
      </Card>
    </>
  );
}
