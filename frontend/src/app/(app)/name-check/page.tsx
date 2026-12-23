"use client";

import { Loader2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { ExistingMatches, statusTone, useNameCheck } from "@/components/NameCheck";
import { Alert, Badge, Card, Field, Input, PageHeader } from "@/components/ui";
import { Can } from "@/lib/auth";

function Row({ label, requested, exists, suggested }: { label: string; requested: string; exists: string; suggested: string }) {
  const changed = suggested && suggested !== requested;
  return (
    <div className="grid grid-cols-[140px_1fr] gap-3 border-b border-ink-100 py-3 last:border-0">
      <div className="text-xs font-medium uppercase tracking-wide text-ink-500">{label}</div>
      <div>
        <div className="flex items-center gap-2 text-sm">
          <span className={changed ? "text-ink-500 line-through" : "font-medium"}>{requested || "—"}</span>
          {exists === "Yes" ? <Badge tone="red">Exists</Badge> : exists === "No" ? <Badge tone="green">Free</Badge> : null}
        </div>
        {changed && (
          <div className="mt-1 text-sm">
            Suggested: <span className="font-semibold text-brand-700">{suggested}</span>
          </div>
        )}
      </div>
    </div>
  );
}

export default function NameCheckPage() {
  const [first, setFirst] = useState("");
  const [last, setLast] = useState("");
  const [display, setDisplay] = useState("");
  const { data, isFetching, error } = useNameCheck(first, last, display);
  const r = data?.result;

  return (
    <>
      <PageHeader title="Name check" subtitle="Checks the display name and logon name against AD and suggests the next free number." />
      <div className="grid gap-6 lg:grid-cols-[360px_1fr]">
        <Card title="Person">
          <div className="space-y-4">
            <Field label="First name"><Input value={first} onChange={(e) => setFirst(e.target.value)} placeholder="Md. Arif" autoFocus /></Field>
            <Field label="Last name"><Input value={last} onChange={(e) => setLast(e.target.value)} placeholder="Hossian" /></Field>
            <Field label="Display name" hint="Leave empty to use First + Last name.">
              <Input value={display} onChange={(e) => setDisplay(e.target.value)} placeholder={`${first} ${last}`.trim() || "Md. Arif Hossian"} />
            </Field>
          </div>
        </Card>
        <Card title="Result" actions={isFetching && <Loader2 className="h-4 w-4 animate-spin text-ink-400" />}>
          {error && <Alert>{(error as Error).message}</Alert>}
          {!r && !error && <div className="text-sm text-ink-500">Type a first and last name to check.</div>}
          {r && (
            <>
              <div className="mb-2 flex items-center gap-2">
                <span className="text-sm text-ink-500">Status</span>
                <Badge tone={statusTone(r.Status)}>{r.Status}</Badge>
              </div>
              <Row label="Display name" requested={r.DisplayName} exists={r.DisplayNameExists} suggested={r.SuggestedDisplayName} />
              <Row label="Logon name" requested={r.RequestedLogin} exists={r.LogOnExists} suggested={r.SuggestedLogin} />
              {data.messages.length > 0 && r.Status === "Invalid Input" && <Alert>{data.messages.join(" ")}</Alert>}
              <ExistingMatches matches={data.existingMatches} />
              {(r.Status === "Available" || r.Status === "Suggested") && (
                <Can perm="ad.user.create">
                  <Link
                    className="mt-4 inline-block text-sm font-medium text-brand-700 hover:underline"
                    href={`/ad-users/new?${new URLSearchParams({ first, last, display: r.SuggestedDisplayName })}`}
                  >
                    Create this user →
                  </Link>
                </Can>
              )}
            </>
          )}
        </Card>
      </div>
    </>
  );
}
