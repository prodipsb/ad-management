import { Badge } from "@/components/ui";

const MAP: Record<string, { tone: "green" | "amber" | "red" | "gray" | "blue"; label: string }> = {
  queued: { tone: "gray", label: "Queued" },
  validating: { tone: "blue", label: "Checking…" },
  validated: { tone: "green", label: "Checked" },
  executing: { tone: "blue", label: "Creating…" },
  done: { tone: "green", label: "Done" },
  failed: { tone: "red", label: "Failed" },
};

export function JobStatus({ status }: { status: string }) {
  const s = MAP[status] || { tone: "gray" as const, label: status };
  return <Badge tone={s.tone}>{s.label}</Badge>;
}

export function RowState({ state }: { state: string }) {
  const m = {
    ok: ["green", "OK"],
    warn: ["amber", "Changed"],
    error: ["red", "Error"],
    pending: ["gray", "Not checked"],
    excluded: ["gray", "Excluded"],
  } as const;
  const [tone, label] = m[state as keyof typeof m] || ["gray", state];
  return <Badge tone={tone}>{label}</Badge>;
}

export const RUNNING = ["queued", "validating", "executing"];
