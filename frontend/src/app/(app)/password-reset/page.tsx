"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Alert, Badge, Button, Card, Empty, Field, Input, Modal, PageHeader, Spinner, Table, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useCan } from "@/lib/auth";

type Emp = { employee_sam: string; employee_name: string };
type Hist = { id: number; requester: string; scope: string; target: string; delivered_to: string; reset: string; delivery: string; at: string };

export default function PasswordResetPage() {
  const can = useCan();
  const qc = useQueryClient();
  const supervisor = can("password.reset.assigned");
  const monitoring = can("password.reset.monitoring");
  const [target, setTarget] = useState<{ sam: string; scope: "supervisor" | "monitoring" } | null>(null);
  const [manual, setManual] = useState("");
  const [msg, setMsg] = useState<{ tone: "green" | "red"; text: string } | null>(null);
  const emps = useQuery({ queryKey: ["reset-emps"], queryFn: () => api<Emp[]>("/password-reset/employees"), enabled: supervisor });
  const hist = useQuery({ queryKey: ["reset-hist"], queryFn: () => api<Hist[]>("/password-reset/history") });
  const reset = useMutation({
    mutationFn: () => api<{ delivered_to: string; target: string }>("/password-reset", { body: target }),
    onSuccess: (r) => { setMsg({ tone: "green", text: `Temporary password for ${r.target} was e-mailed to ${r.delivered_to}. It is not shown here.` }); setTarget(null); qc.invalidateQueries({ queryKey: ["reset-hist"] }); },
    onError: (e: Error) => { setMsg({ tone: "red", text: e.message }); setTarget(null); qc.invalidateQueries({ queryKey: ["reset-hist"] }); },
  });

  return (
    <>
      <PageHeader title="Password reset" subtitle="A new temporary password is set in AD (change required at next sign-in) and e-mailed to you. It is never displayed or stored." />
      {msg && <div className="mb-4"><Alert tone={msg.tone}>{msg.text}</Alert></div>}
      {supervisor && (
        <Card title="Your employees" className="mb-4">
          {emps.isLoading ? <Spinner /> : !emps.data?.length ? <Empty>No employees are assigned to you.</Empty> : (
            <Table><thead><tr><th className={th}>Employee</th><th className={th}>Username</th><th className={th}></th></tr></thead>
              <tbody>{emps.data.map((e) => <tr key={e.employee_sam}><td className={td}>{e.employee_name}</td><td className={td}><code className="text-xs">{e.employee_sam}</code></td>
                <td className={td + " text-right"}><Button size="sm" variant="secondary" onClick={() => setTarget({ sam: e.employee_sam, scope: "supervisor" })}>Reset password</Button></td></tr>)}</tbody></Table>
          )}
        </Card>
      )}
      {monitoring && (
        <Card title="Monitoring reset (within your OU scope)" className="mb-4">
          <form className="flex max-w-md gap-2" onSubmit={(e) => { e.preventDefault(); setTarget({ sam: manual.trim(), scope: "monitoring" }); }}>
            <Input value={manual} onChange={(e) => setManual(e.target.value)} placeholder="genex.…" maxLength={20} required /><Button type="submit" variant="secondary">Reset…</Button>
          </form>
        </Card>
      )}
      <Card title="Recent resets">
        {hist.isLoading ? <Spinner /> : !hist.data?.length ? <Empty>No resets yet.</Empty> : (
          <Table><thead><tr><th className={th}>When</th><th className={th}>By</th><th className={th}>Account</th><th className={th}>Scope</th><th className={th}>Reset</th><th className={th}>E-mail</th></tr></thead>
            <tbody>{hist.data.map((h) => <tr key={h.id}><td className={td + " text-ink-500"}>{fmtDate(h.at)}</td><td className={td}>{h.requester}</td><td className={td}><code className="text-xs">{h.target}</code></td><td className={td}>{h.scope}</td>
              <td className={td}><Badge tone={h.reset === "success" ? "green" : "red"}>{h.reset}</Badge></td><td className={td}><Badge tone={h.delivery === "sent" ? "green" : "red"}>{h.delivery}</Badge></td></tr>)}</tbody></Table>
        )}
      </Card>
      <Modal open={!!target} title="Reset this password?" onClose={() => setTarget(null)}
        footer={<><Button variant="secondary" onClick={() => setTarget(null)}>Cancel</Button><Button variant="danger" loading={reset.isPending} onClick={() => reset.mutate()}>Reset and e-mail me</Button></>}>
        <p className="text-sm text-ink-700">The current password of <b>{target?.sam}</b> stops working immediately. The employee must choose a new password at next sign-in.</p>
      </Modal>
    </>
  );
}
