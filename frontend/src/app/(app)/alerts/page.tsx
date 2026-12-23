"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Alert as Banner, Badge, Button, Card, Checkbox, Empty, Field, Input, PageHeader, Select, Spinner, Table, Textarea, td, th } from "@/components/ui";
import { api } from "@/lib/api";
import { useCan } from "@/lib/auth";

type AlertRow = { id: number; rule: string; severity: string; title: string; detail: string; subject: string; status: string; occurrences: number; first_seen_at: string; last_seen_at: string; notified: boolean; handled_by: string; note: string };
type Ev = { id: number; event_id: number; label: string; occurred_at: string; source_host: string; actor: string; target: string; group: string; member_dn: string; source_ip: string; workstation: string; detail: string };
type Rule = { enabled: boolean; title: string; severity: string; threshold?: number; window_minutes?: number };
type Config = { event_collection: boolean; alert_emails: string; expected_actors: string; mail_configured: boolean; rules: Record<string, Rule>; collectors: { worker: string; last_report: string | null; error: string }[] };

const when = (s: string | null) => (s ? new Date(s + "Z").toLocaleString() : "never");
const sevTone = (s: string) => (s === "high" ? "red" : s === "medium" ? "amber" : "gray");

export default function AlertsPage() {
  const qc = useQueryClient();
  const can = useCan();
  const manage = can("alert.manage");
  const [tab, setTab] = useState<"alerts" | "events" | "settings">("alerts");
  const [status, setStatus] = useState("active");
  const [error, setError] = useState("");
  const alerts = useQuery({ queryKey: ["alerts", status], queryFn: () => api<{ counts: Record<string, number>; alerts: AlertRow[] }>(`/alerts?status=${status}`), refetchInterval: 30000 });
  const [evQ, setEvQ] = useState("");
  const events = useQuery({ queryKey: ["alert-events", evQ], enabled: tab === "events", queryFn: () => api<Ev[]>(`/alerts/events?q=${encodeURIComponent(evQ)}`) });
  const cfg = useQuery({ queryKey: ["alert-config"], enabled: tab === "settings", queryFn: () => api<Config>("/alerts/config") });
  const act = useMutation({
    mutationFn: ({ id, what }: { id: number; what: "acknowledge" | "resolve" }) => {
      const note = what === "resolve" ? (prompt("Note (optional): what was done?") ?? "") : "";
      return api(`/alerts/${id}/${what}`, { body: { note } });
    },
    onSuccess: () => { setError(""); qc.invalidateQueries({ queryKey: ["alerts"] }); qc.invalidateQueries({ queryKey: ["monitoring"] }); },
    onError: (e: Error) => setError(e.message),
  });

  const counts = alerts.data?.counts ?? {};
  return (
    <>
      <PageHeader title="Alerts" subtitle="Conditions found in Windows security events collected from the domain controllers, plus the health of the collector itself."
        actions={<div className="flex gap-2">{(["high", "medium"] as const).map((k) => counts[k] ? <Badge key={k} tone={sevTone(k)}>{counts[k]} {k}</Badge> : null)}</div>} />
      {error && <div className="mb-4"><Banner>{error}</Banner></div>}
      <div className="mb-4 flex gap-1 border-b border-ink-200">
        {(["alerts", "events", "settings"] as const).map((t) => (
          <button key={t} onClick={() => setTab(t)} className={`px-3 py-2 text-sm font-medium ${tab === t ? "border-b-2 border-brand-700 text-brand-700" : "text-ink-500 hover:text-ink-800"}`}>{t === "alerts" ? "Alerts" : t === "events" ? "Events" : "Settings"}</button>
        ))}
      </div>

      {tab === "alerts" && (
        <Card actions={<Select value={status} onChange={(e) => setStatus(e.target.value)}><option value="active">Open and acknowledged</option><option value="open">Open</option><option value="resolved">Resolved</option><option value="all">All</option></Select>}>
          {alerts.isLoading ? <Spinner /> : alerts.data?.alerts.length ? (
            <Table>
              <thead><tr><th className={th}>Severity</th><th className={th}>Alert</th><th className={th}>Seen</th><th className={th}>Status</th><th className={th} /></tr></thead>
              <tbody>
                {alerts.data.alerts.map((a) => (
                  <tr key={a.id}>
                    <td className={td}><Badge tone={sevTone(a.severity)}>{a.severity}</Badge></td>
                    <td className={td}><div className="font-medium">{a.title}</div><div className="text-xs text-ink-600">{a.detail}</div>
                      {a.note && <div className="mt-1 text-xs text-ink-500">Note ({a.handled_by}): {a.note}</div>}</td>
                    <td className={td + " whitespace-nowrap text-xs"}>first {when(a.first_seen_at)}<br />last {when(a.last_seen_at)}<br />×{a.occurrences}{a.notified ? " · mailed" : ""}</td>
                    <td className={td}><Badge tone={a.status === "open" ? "amber" : a.status === "resolved" ? "green" : "blue"}>{a.status}</Badge></td>
                    <td className={td + " whitespace-nowrap text-right"}>
                      {manage && a.status === "open" && <Button size="sm" variant="secondary" onClick={() => act.mutate({ id: a.id, what: "acknowledge" })}>Acknowledge</Button>}{" "}
                      {manage && a.status !== "resolved" && <Button size="sm" onClick={() => act.mutate({ id: a.id, what: "resolve" })}>Resolve</Button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </Table>
          ) : <Empty>Nothing to look at.</Empty>}
        </Card>
      )}

      {tab === "events" && (
        <Card actions={<Input placeholder="Account, actor, group, address…" value={evQ} onChange={(e) => setEvQ(e.target.value)} />}>
          {events.isLoading ? <Spinner /> : events.data?.length ? (
            <Table>
              <thead><tr><th className={th}>Time (UTC)</th><th className={th}>Event</th><th className={th}>Account / group</th><th className={th}>By</th><th className={th}>From</th><th className={th}>DC</th></tr></thead>
              <tbody>
                {events.data.map((e) => (
                  <tr key={e.id}>
                    <td className={td + " whitespace-nowrap text-xs"}>{when(e.occurred_at)}</td>
                    <td className={td}>{e.label} <span className="text-xs text-ink-500">({e.event_id})</span></td>
                    <td className={td}>{e.target || e.group}{e.member_dn && <div className="text-xs text-ink-500">{e.member_dn}</div>}</td>
                    <td className={td}>{e.actor || "-"}</td>
                    <td className={td + " text-xs"}>{e.source_ip || e.workstation || "-"}{e.detail && <div className="text-ink-500">{e.detail}</div>}</td>
                    <td className={td + " text-xs"}>{e.source_host}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
          ) : <Empty>No events collected yet. Turn collection on under Settings and enable it on a worker.</Empty>}
        </Card>
      )}

      {tab === "settings" && (cfg.isLoading || !cfg.data ? <Spinner /> : <Settings cfg={cfg.data} manage={manage} onSaved={() => qc.invalidateQueries({ queryKey: ["alert-config"] })} />)}
    </>
  );
}

function Settings({ cfg, manage, onSaved }: { cfg: Config; manage: boolean; onSaved: () => void }) {
  const [collect, setCollect] = useState(cfg.event_collection);
  const [emails, setEmails] = useState(cfg.alert_emails);
  const [actors, setActors] = useState(cfg.expected_actors);
  const [rules, setRules] = useState(cfg.rules);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => { setCollect(cfg.event_collection); setEmails(cfg.alert_emails); setActors(cfg.expected_actors); setRules(cfg.rules); }, [cfg]);
  const save = useMutation({
    mutationFn: () => api("/alerts/config", { method: "PUT", body: {
      event_collection: collect, alert_emails: emails, expected_actors: actors,
      rules: Object.fromEntries(Object.entries(rules).map(([k, r]) => [k, { enabled: r.enabled, ...(r.threshold !== undefined ? { threshold: r.threshold } : {}), ...(r.window_minutes !== undefined ? { window_minutes: r.window_minutes } : {}) }])),
    } }),
    onSuccess: () => { setMsg({ ok: true, text: "Saved." }); onSaved(); },
    onError: (e: Error) => setMsg({ ok: false, text: e.message }),
  });
  const setRule = (k: string, patch: Partial<Rule>) => setRules({ ...rules, [k]: { ...rules[k], ...patch } });
  return (
    <div className="space-y-4">
      {msg && <Banner tone={msg.ok ? "green" : "red"}>{msg.text}</Banner>}
      <Card title="Event collection">
        <Checkbox label="Collect Windows security events for this domain" checked={collect} disabled={!manage} onChange={setCollect} />
        <p className="mt-2 text-xs text-ink-500">Collection also has to be switched on in the worker&apos;s config (<code>CollectEvents</code>), and its account needs to read the Security log on each DC. Only a fixed list of account, group, lockout and failed-logon events is read; successful logons are not.</p>
        {cfg.collectors.length > 0 && (
          <ul className="mt-3 space-y-1 text-sm">
            {cfg.collectors.map((c) => (
              <li key={c.worker}>{c.worker}: {c.error ? <Badge tone="red">{c.error}</Badge> : c.last_report ? <Badge tone="green">reported {when(c.last_report)}</Badge> : <Badge tone="gray">never reported</Badge>}</li>
            ))}
          </ul>
        )}
      </Card>
      <Card title="Notifications">
        <Field label="E-mail recipients" hint={cfg.mail_configured ? "High and medium alerts are mailed once, when they open." : "SMTP is not configured on the server (SMTP_HOST / SMTP_FROM), so nothing can be mailed yet."}>
          <Textarea rows={2} value={emails} disabled={!manage} onChange={(e) => setEmails(e.target.value)} placeholder="soc@example.com, it-lead@example.com" />
        </Field>
        <Field label="Accounts allowed to create users" hint="Account names (comma separated), e.g. the worker's service account. An account created by anyone else raises a high alert. Leave empty to turn this check off.">
          <Input value={actors} disabled={!manage} onChange={(e) => setActors(e.target.value)} placeholder="svc-adworker$, svc-admgr" />
        </Field>
      </Card>
      <Card title="Rules">
        <Table>
          <thead><tr><th className={th}>On</th><th className={th}>Rule</th><th className={th}>Severity</th><th className={th}>Threshold</th><th className={th}>Window (min)</th></tr></thead>
          <tbody>
            {Object.entries(rules).map(([k, r]) => (
              <tr key={k}>
                <td className={td}><Checkbox label="" checked={r.enabled} disabled={!manage} onChange={(v) => setRule(k, { enabled: v })} /></td>
                <td className={td}>{r.title}</td>
                <td className={td}><Badge tone={sevTone(r.severity)}>{r.severity}</Badge></td>
                <td className={td}>{r.threshold !== undefined ? <Input type="number" min={1} max={1000} className="w-24" value={r.threshold} disabled={!manage} onChange={(e) => setRule(k, { threshold: Number(e.target.value) })} /> : "any"}</td>
                <td className={td}>{r.window_minutes !== undefined ? <Input type="number" min={1} max={1440} className="w-24" value={r.window_minutes} disabled={!manage} onChange={(e) => setRule(k, { window_minutes: Number(e.target.value) })} /> : "-"}</td>
              </tr>
            ))}
          </tbody>
        </Table>
      </Card>
      {manage && <Button loading={save.isPending} onClick={() => save.mutate()}>Save settings</Button>}
    </div>
  );
}
