"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { Upload } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";
import { TemplateButton } from "@/components/TemplateButton";
import { Alert, Button, Card, Empty, PageHeader, Spinner, Table, cx, td, th } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import { useCan } from "@/lib/auth";
import { JobStatus, RUNNING } from "./status";

type Job = {
  id: number; mode: string; file_name: string; status: string; uploaded_by: string; total: number;
  ok_count: number; warn_count: number; error_count: number; created_count: number; failed_count: number; created_at: string;
};

export default function ImportsPage() {
  const can = useCan();
  const router = useRouter();
  const canCheck = can("ad.import.check");
  const canCreate = can("ad.import.create") && can("ad.user.create_direct");
  const [mode, setMode] = useState<"check" | "create">(canCheck ? "check" : "create");
  const [file, setFile] = useState<File | null>(null);
  const input = useRef<HTMLInputElement>(null);

  const jobs = useQuery({
    queryKey: ["imports"],
    queryFn: () => api<Job[]>("/imports"),
    refetchInterval: (q) => (q.state.data?.some((j) => RUNNING.includes(j.status)) ? 2000 : false),
  });

  const upload = useMutation({
    mutationFn: () => {
      const form = new FormData();
      form.append("file", file!);
      form.append("mode", mode);
      return api<Job>("/imports", { form });
    },
    onSuccess: (job) => router.push(`/imports/${job.id}`),
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    if (file) upload.mutate();
  }

  return (
    <>
      <PageHeader title="Bulk import" subtitle="Upload a CSV or Excel file. Nothing is written to AD until you confirm." />
      {!canCreate && (
        <div className="mb-4"><Alert tone="amber">
          Creating accounts needs approval. To create users, upload your file under <Link className="font-semibold underline" href="/requests">Requests</Link>.
        </Alert></div>
      )}
      {(canCheck || canCreate) && (
        <Card title="New import" className="mb-6">
          <form onSubmit={submit} className="grid gap-5 lg:grid-cols-[1fr_1fr]">
            <div className="space-y-3">
              <div className="text-xs font-medium uppercase tracking-wide text-ink-500">Mode</div>
              {([
                ["check", "Check only", "Same result as the PowerShell script: suggested display names and usernames, saved as AD-Login-Result.csv.", canCheck],
                ["create", "Check + Preview", "Checks first and shows a preview you can fix. Accounts are created only when you confirm.", canCreate],
              ] as const).map(([value, title, desc, allowed]) =>
                allowed ? (
                  <label key={value} className={cx("flex cursor-pointer gap-3 rounded-md border p-3", mode === value ? "border-brand-500 bg-brand-50" : "border-ink-200")}>
                    <input type="radio" name="mode" className="mt-1 accent-brand-600" checked={mode === value} onChange={() => setMode(value)} />
                    <span>
                      <span className="block text-sm font-medium text-ink-900">{title}</span>
                      <span className="block text-xs text-ink-500">{desc}</span>
                    </span>
                  </label>
                ) : null,
              )}
            </div>
            <div className="space-y-3">
              <div className="text-xs font-medium uppercase tracking-wide text-ink-500">File</div>
              <button type="button" onClick={() => input.current?.click()}
                className="flex w-full flex-col items-center justify-center rounded-md border-2 border-dashed border-ink-200 px-4 py-6 text-sm text-ink-500 hover:border-brand-300">
                <Upload className="mb-2 h-5 w-5" />
                {file ? <span className="font-medium text-ink-900">{file.name}</span> : "Choose a .csv or .xlsx file"}
              </button>
              <input ref={input} type="file" accept=".csv,.xlsx" className="hidden" onChange={(e) => setFile(e.target.files?.[0] || null)} />
              <div className="flex flex-wrap items-center gap-3 text-xs text-ink-500">
                <span>Required columns: <code>FirstName</code>, <code>LastName</code>, <code>DisplayName</code>.
                  Optional: <code>EMP ID</code>, <code>Employee Cell</code>, <code>Skill</code>, <code>Site</code>.</span>
              </div>
              <TemplateButton mode={mode} />
              {upload.error && <Alert>{(upload.error as Error).message}</Alert>}
              <Button type="submit" disabled={!file} loading={upload.isPending}>Upload and check</Button>
            </div>
          </form>
        </Card>
      )}

      <Card title="Imports">
        {jobs.isLoading ? <Spinner /> : !jobs.data?.length ? <Empty>No imports yet.</Empty> : (
          <Table>
            <thead>
              <tr>
                <th className={th}>#</th><th className={th}>File</th><th className={th}>Mode</th><th className={th}>Rows</th>
                <th className={th}>OK / changed / errors</th><th className={th}>Created</th><th className={th}>Status</th>
                <th className={th}>By</th><th className={th}>When</th>
              </tr>
            </thead>
            <tbody>
              {jobs.data.map((j) => (
                <tr key={j.id} className="hover:bg-ink-50">
                  <td className={td}>{j.id}</td>
                  <td className={td}><Link className="font-medium text-brand-700 hover:underline" href={`/imports/${j.id}`}>{j.file_name}</Link></td>
                  <td className={td}>{j.mode === "create" ? "Preview" : "Check"}</td>
                  <td className={td}>{j.total}</td>
                  <td className={td}>
                    <span className="text-emerald-700">{j.ok_count}</span> / <span className="text-amber-700">{j.warn_count}</span> /{" "}
                    <span className="text-red-700">{j.error_count}</span>
                  </td>
                  <td className={td}>{j.mode === "create" ? j.created_count : "—"}</td>
                  <td className={td}><JobStatus status={j.status} /></td>
                  <td className={td}>{j.uploaded_by}</td>
                  <td className={td + " whitespace-nowrap"}>{fmtDate(j.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
    </>
  );
}
