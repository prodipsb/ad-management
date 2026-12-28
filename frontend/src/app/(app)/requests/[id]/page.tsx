"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Alert, Badge, Button, Card, Field, Input, Modal, PageHeader, SecretBox, Spinner, Table, Textarea, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useCan } from "@/lib/auth";
import { STATUS, type Req } from "@/lib/requests";

type Version = { version_no: number; display_name: string; sam: string; upn: string; ou_dn: string; comment: string; created_by: string; created_at: string };
type Decision = { action: string; version_no: number; actor: string; reason: string; valid: boolean; at: string };
type Detail = Req & {
  versions: Version[]; decisions: Decision[]; approved_version: number | null; supervisor_username: string; groups: string[];
  ad_dn: string | null; ad_guid: string | null; ad_sid: string | null; provisioned_at: string | null; provisioned_by: string; attempts: number; last_error: string | null;
};

export default function RequestDetail() {
  const { id } = useParams<{ id: string }>();
  const can = useCan();
  const qc = useQueryClient();
  const { data: r, isLoading } = useQuery({ queryKey: ["request", id], queryFn: () => api<Detail>(`/requests/${id}`) });
  const [error, setError] = useState("");
  const [notes, setNotes] = useState<string[]>([]);
  const [dialog, setDialog] = useState<null | "reject" | "return" | "edit" | "provision">(null);
  const [reason, setReason] = useState("");
  const [pw, setPw] = useState("");

  const done = () => { setError(""); setDialog(null); setReason(""); qc.invalidateQueries({ queryKey: ["request", id] }); qc.invalidateQueries({ queryKey: ["requests"] }); };
  const act = useMutation({
    mutationFn: ({ path, body }: { path: string; body?: unknown }) => api(`/requests/${id}/${path}`, { method: "POST", body: body ?? {} }),
    onSuccess: done, onError: (e: Error) => setError(e.message),
  });
  const check = useMutation({
    mutationFn: () => api<{ available: boolean; problems: string[] }>(`/requests/${id}/check`, { method: "POST" }),
    onSuccess: (x) => { setError(""); setNotes(x.available ? ["Available in AD and in open requests."] : x.problems); },
    onError: (e: Error) => setError(e.message),
  });
  const reveal = useMutation({
    mutationFn: () => api<{ password: string }>(`/requests/${id}/initial-password`),
    onSuccess: (x) => setPw(x.password), onError: (e: Error) => setError(e.message),
  });

  if (isLoading || !r) return <Spinner />;
  const v = r.versions[r.versions.length - 1];
  const ver = r.current_version;
  const s = r.status;

  return (
    <>
      <PageHeader title={`Request #${r.id} — ${r.first_name} ${r.last_name}`}
        subtitle={<><Badge tone={STATUS[s]?.tone}>{STATUS[s]?.label || s}</Badge> <span className="ml-2 text-ink-500">current version v{ver}{r.approved_version ? `, approved v${r.approved_version}` : ""}</span></>} />
      {error && <div className="mb-4"><Alert>{error}</Alert></div>}
      {notes.length > 0 && <div className="mb-4"><Alert tone={notes[0].startsWith("Available") ? "green" : "amber"}>{notes.join(" ")}</Alert></div>}
      {r.last_error && s === "provisioned" && <div className="mb-4"><Alert tone="amber">{r.last_error}</Alert></div>}
      {r.last_error && s === "failed" && <div className="mb-4"><Alert>Last error: {r.last_error}</Alert></div>}

      <div className="grid gap-4 lg:grid-cols-3">
        <Card title={`Suggestion v${v.version_no}`} className="lg:col-span-2">
          <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
            <div><dt className="text-xs uppercase text-ink-500">Display name</dt><dd>{v.display_name}</dd></div>
            <div><dt className="text-xs uppercase text-ink-500">sAMAccountName</dt><dd><code>{v.sam}</code> <span className="text-xs text-ink-400">({v.sam.length}/20)</span></dd></div>
            <div><dt className="text-xs uppercase text-ink-500">UPN</dt><dd><code>{v.upn}</code></dd></div>
            <div><dt className="text-xs uppercase text-ink-500">Target OU</dt><dd className="break-all"><code className="text-xs">{v.ou_dn}</code></dd></div>
            <div><dt className="text-xs uppercase text-ink-500">Team / department</dt><dd>{r.team || "—"} / {r.department || "—"}</dd></div>
            <div><dt className="text-xs uppercase text-ink-500">Groups</dt><dd>{r.groups?.join(", ") || "—"}</dd></div>
            <div><dt className="text-xs uppercase text-ink-500">Supervisor</dt><dd>{r.supervisor_username || "—"}</dd></div>
            {v.comment && <div className="sm:col-span-2"><dt className="text-xs uppercase text-ink-500">SOC comment</dt><dd>{v.comment}</dd></div>}
          </dl>
          <div className="mt-4 flex flex-wrap gap-2 border-t border-ink-100 pt-4">
            {can("request.soc_edit") && ["pending_soc", "pending_confirmation", "pending_approval", "approved", "rejected"].includes(s) && (
              <>
                <Button variant="secondary" onClick={() => setDialog("edit")}>Edit (new version)</Button>
                <Button variant="secondary" loading={check.isPending} onClick={() => check.mutate()}>Check availability</Button>
              </>
            )}
            {can("request.soc_edit") && s === "pending_soc" && <Button loading={act.isPending} onClick={() => act.mutate({ path: "submit" })}>Send for confirmation</Button>}
            {can("request.confirm") && s === "pending_confirmation" && (
              <>
                <Button loading={act.isPending} onClick={() => act.mutate({ path: "confirm", body: { version_no: ver } })}>Confirm v{ver}</Button>
                <Button variant="secondary" onClick={() => setDialog("return")}>Return to SOC</Button>
              </>
            )}
            {can("request.approve") && s === "pending_approval" && (
              <>
                <Button loading={act.isPending} onClick={() => act.mutate({ path: "approve", body: { version_no: ver } })}>Approve v{ver}</Button>
                <Button variant="danger" onClick={() => setDialog("reject")}>Reject…</Button>
              </>
            )}
            {can("request.provision") && ["approved", "failed"].includes(s) && <Button onClick={() => setDialog("provision")}>{s === "failed" ? "Retry provisioning" : "Provision in AD"}</Button>}
            {can("request.provision") && s === "provisioned" && <Button variant="secondary" loading={reveal.isPending} onClick={() => reveal.mutate()}>Show initial password (once)</Button>}
          </div>
          {pw && <div className="mt-3"><SecretBox label="Initial password — shown once, user must change it at first sign-in" value={pw} /></div>}
        </Card>

        <Card title="Active Directory">
          {s === "provisioned" ? (
            <dl className="space-y-2 text-sm">
              <div><dt className="text-xs uppercase text-ink-500">Distinguished name</dt><dd className="break-all text-xs">{r.ad_dn}</dd></div>
              <div><dt className="text-xs uppercase text-ink-500">Object GUID</dt><dd className="text-xs">{r.ad_guid}</dd></div>
              <div><dt className="text-xs uppercase text-ink-500">SID</dt><dd className="break-all text-xs">{r.ad_sid}</dd></div>
              <div><dt className="text-xs uppercase text-ink-500">Provisioned</dt><dd>{fmtDate(r.provisioned_at)} by {r.provisioned_by}</dd></div>
            </dl>
          ) : <div className="text-sm text-ink-500">Not provisioned yet. Attempts: {r.attempts}.</div>}
        </Card>
      </div>

      <Card title="Version history (immutable)" className="mt-4">
        <Table>
          <thead><tr><th className={th}>v</th><th className={th}>Display name</th><th className={th}>Username</th><th className={th}>UPN</th><th className={th}>By</th><th className={th}>Comment</th></tr></thead>
          <tbody>{[...r.versions].reverse().map((x) => (
            <tr key={x.version_no}><td className={td}>{x.version_no}</td><td className={td}>{x.display_name}</td><td className={td}><code className="text-xs">{x.sam}</code></td>
              <td className={td + " text-xs"}>{x.upn}</td><td className={td}>{x.created_by}<div className="text-xs text-ink-400">{fmtDate(x.created_at)}</div></td><td className={td}>{x.comment}</td></tr>
          ))}</tbody>
        </Table>
      </Card>
      <Card title="Decisions" className="mt-4">
        <Table>
          <thead><tr><th className={th}>Action</th><th className={th}>Version</th><th className={th}>By</th><th className={th}>Reason</th><th className={th}>Still valid</th></tr></thead>
          <tbody>{[...r.decisions].reverse().map((d, i) => (
            <tr key={i}><td className={td}>{d.action}</td><td className={td}>v{d.version_no}</td><td className={td}>{d.actor}<div className="text-xs text-ink-400">{fmtDate(d.at)}</div></td><td className={td}>{d.reason}</td>
              <td className={td}>{["confirm", "approve", "submit"].includes(d.action) ? <Badge tone={d.valid ? "green" : "gray"}>{d.valid ? "yes" : "superseded"}</Badge> : ""}</td></tr>
          ))}</tbody>
        </Table>
      </Card>

      <Modal open={dialog === "reject" || dialog === "return"} title={dialog === "reject" ? "Reject this version" : "Return to SOC"} onClose={() => setDialog(null)}
        footer={<><Button variant="secondary" onClick={() => setDialog(null)}>Cancel</Button>
          <Button variant="danger" loading={act.isPending} disabled={reason.trim().length < 3}
            onClick={() => act.mutate(dialog === "reject" ? { path: "reject", body: { version_no: ver, reason } } : { path: "return", body: { reason } })}>
            {dialog === "reject" ? "Reject" : "Return"}</Button></>}>
        <Field label="Reason (required)"><Textarea rows={4} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
      </Modal>
      <Modal open={dialog === "provision"} title="Provision this account in Active Directory?" onClose={() => setDialog(null)}
        footer={<><Button variant="secondary" onClick={() => setDialog(null)}>Cancel</Button><Button loading={act.isPending} onClick={() => act.mutate({ path: "provision" })}>Provision</Button></>}>
        <p className="text-sm text-ink-700">This creates <b>{v.display_name}</b> (<code>{v.sam}</code>) in <code className="text-xs">{v.ou_dn}</code>. AD uniqueness and the approval are re-checked first.</p>
      </Modal>
      {dialog === "edit" && <EditDialog v={v} onClose={() => setDialog(null)} onSaved={done} setError={setError} id={id} warn={s === "approved" || s === "pending_approval"} />}
    </>
  );
}

function EditDialog({ v, id, onClose, onSaved, setError, warn }: { v: Version; id: string; onClose: () => void; onSaved: () => void; setError: (s: string) => void; warn: boolean }) {
  const [f, setF] = useState({ display_name: v.display_name, sam: v.sam, upn: v.upn, ou_dn: v.ou_dn, comment: "" });
  const m = useMutation({ mutationFn: () => api(`/requests/${id}/versions`, { body: f }), onSuccess: onSaved, onError: (e: Error) => setError(e.message) });
  const regen = useMutation({ mutationFn: () => api<{ display_name: string; sam: string; upn: string }>(`/requests/${id}/suggest`), onSuccess: (x) => setF({ ...f, ...x }), onError: (e: Error) => setError(e.message) });
  const set = (k: keyof typeof f) => ({ value: f[k], onChange: (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value }) });
  return (
    <Modal open title="Edit suggestion (creates a new version)" onClose={onClose} wide
      footer={<><Button variant="secondary" loading={regen.isPending} onClick={() => regen.mutate()}>Regenerate from AD</Button><Button variant="secondary" onClick={onClose}>Cancel</Button><Button loading={m.isPending} onClick={() => m.mutate()}>Save as v{v.version_no + 1}</Button></>}>
      {warn && <div className="mb-3"><Alert tone="amber">Saving invalidates any confirmation/approval and sends the request back to SOC review.</Alert></div>}
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Display name"><Input {...set("display_name")} /></Field>
        <Field label="sAMAccountName" hint={`${f.sam.length}/20 characters`}><Input {...set("sam")} maxLength={20} /></Field>
        <Field label="UPN"><Input {...set("upn")} /></Field>
        <Field label="Target OU"><Input {...set("ou_dn")} /></Field>
        <Field label="Comment" className="sm:col-span-2"><Textarea rows={3} {...set("comment")} /></Field>
      </div>
    </Modal>
  );
}
