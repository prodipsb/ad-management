"use client";

import { useQuery } from "@tanstack/react-query";
import { Field, Select } from "@/components/ui";
import { api } from "@/lib/api";

type Candidate = { id: number; username: string; full_name: string };

export function SupervisorSelect({ value, onChange, className }: { value: string; onChange: (v: string) => void; className?: string }) {
  const q = useQuery({ queryKey: ["sup-cands"], queryFn: () => api<Candidate[]>("/supervisors/candidates") });
  return (
    <Field label="Supervisor" className={className}
      hint={q.error ? (q.error as Error).message : q.data && !q.data.length ? "No supervisor has access to this domain. Grant it under App users." : "Assigned when the account is created."}>
      <Select value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">None</option>
        {q.data?.map((c) => <option key={c.id} value={c.username}>{c.full_name ? `${c.full_name} (${c.username})` : c.username}</option>)}
      </Select>
    </Field>
  );
}
