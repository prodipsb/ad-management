"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, XCircle } from "lucide-react";
import { useState } from "react";
import { Alert, Badge, Button, Card, Checkbox, Field, Input, PageHeader } from "@/components/ui";
import { api } from "@/lib/api";

type Check = { check: string; ok: boolean; detail: string };
type Inspect = { sam: string; info: Record<string, unknown> | null; checks: Check[]; all_ok: boolean; manual_checks: string[]; validated: boolean };

const MANUAL: Record<string, string> = {
  authentication: "The account can sign in to the domain (after the forced password change)",
  password_set: "Set-ADAccountPassword works on this object",
  enable_disable: "Enable-ADAccount / Disable-ADAccount work",
  group_membership: "Group membership can be added and removed",
  must_change_at_logon: "pwdLastSet=0 forces a password change at next logon in this domain",
};

export default function ValidationPage() {
  const qc = useQueryClient();
  const [sam, setSam] = useState("");
  const [manual, setManual] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [data, setData] = useState<Inspect | null>(null);
  const status = useQuery({ queryKey: ["validation-status"], queryFn: () => api<Inspect>("/validation/inspect?sam=__none__").catch(() => null) });
  const inspect = useMutation({ mutationFn: () => api<Inspect>(`/validation/inspect?sam=${encodeURIComponent(sam)}`), onSuccess: (d) => { setData(d); setError(""); }, onError: (e: Error) => setError(e.message) });
  const confirm = useMutation({
    mutationFn: () => api("/validation/confirm", { body: { sam, confirmed_manual: manual } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["validation-status"] }); setError(""); inspect.mutate(); },
    onError: (e: Error) => setError(e.message),
  });
  const revoke = useMutation({ mutationFn: () => api("/validation/revoke", { method: "POST" }), onSuccess: () => { qc.invalidateQueries({ queryKey: ["validation-status"] }); inspect.mutate(); } });
  const validated = (data ?? status.data)?.validated;

  return (
    <>
      <PageHeader title="inetOrgPerson validation" subtitle="Production account creation stays blocked until an operator proves the existing creation method works in this domain."
        actions={<Badge tone={validated ? "green" : "amber"}>{validated ? "Production writes released" : "Production writes blocked"}</Badge>} />
      {error && <div className="mb-4"><Alert>{error}</Alert></div>}
      <Card title="1. Inspect an account created by the existing process" className="mb-4">
        <form className="flex max-w-md gap-2" onSubmit={(e) => { e.preventDefault(); inspect.mutate(); }}>
          <Input value={sam} onChange={(e) => setSam(e.target.value)} placeholder="e.g. genex.mjahan" required /><Button type="submit" loading={inspect.isPending}>Inspect</Button>
        </form>
        {data && (
          <ul className="mt-4 space-y-1.5 text-sm">
            {data.checks.map((c) => (
              <li key={c.check} className="flex items-start gap-2">
                {c.ok ? <CheckCircle2 className="mt-0.5 h-4 w-4 text-green-600" /> : <XCircle className="mt-0.5 h-4 w-4 text-red-600" />}
                <span><b>{c.check}</b>{c.detail && <span className="ml-2 text-xs text-ink-500">{c.detail}</span>}</span>
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card title="2. Confirm the checks only a person can do">
        <div className="space-y-2">
          {Object.entries(MANUAL).map(([k, label]) => (
            <div key={k}><Checkbox label={label} checked={manual.includes(k)} onChange={(v) => setManual(v ? [...manual, k] : manual.filter((x) => x !== k))} /></div>
          ))}
        </div>
        <div className="mt-4 flex gap-2">
          <Field label=""><Button loading={confirm.isPending} disabled={!data?.all_ok || manual.length < Object.keys(MANUAL).length} onClick={() => confirm.mutate()}>Confirm and release production writes</Button></Field>
          {validated && <Button variant="danger" onClick={() => revoke.mutate()}>Revoke</Button>}
        </div>
        <p className="mt-2 text-xs text-ink-500">The server re-runs the automated checks when you confirm; the result shown above is not trusted. The confirmation is audited.</p>
      </Card>
    </>
  );
}
