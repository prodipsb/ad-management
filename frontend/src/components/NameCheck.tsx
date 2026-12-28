"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Badge, Table, td, th } from "./ui";

export type CheckResult = {
  result: {
    FirstName: string;
    LastName: string;
    DisplayName: string;
    SuggestedDisplayName: string;
    RequestedLogin: string;
    SuggestedLogin: string;
    Status: string;
    DisplayNameExists: string;
    LogOnExists: string;
  };
  messages: string[];
  existingMatches: { displayName: string; sAMAccountName: string; ou: string; enabled: boolean; department: string; guid: string }[];
};

export function useDebounced<T>(value: T, ms = 400): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function useNameCheck(first: string, last: string, display: string) {
  const f = useDebounced(first.trim());
  const l = useDebounced(last.trim());
  const d = useDebounced(display.trim());
  return useQuery({
    queryKey: ["name-check", f, l, d],
    enabled: !!f && !!l,
    queryFn: () => {
      const q = new URLSearchParams({ first_name: f, last_name: l, display_name: d });
      return api<CheckResult>(`/ad/name-check?${q}`);
    },
  });
}

export function statusTone(s: string): "green" | "amber" | "red" {
  return s === "Available" ? "green" : s === "Suggested" ? "amber" : "red";
}

export function ExistingMatches({ matches }: { matches: CheckResult["existingMatches"] }) {
  if (!matches.length) return null;
  return (
    <div className="mt-4">
      <div className="mb-1 text-xs font-medium uppercase tracking-wide text-ink-500">
        Existing accounts with this name. Is one of them the same person?
      </div>
      <Table>
        <thead>
          <tr><th className={th}>Display name</th><th className={th}>Username</th><th className={th}>OU</th><th className={th}>State</th></tr>
        </thead>
        <tbody>
          {matches.map((m) => (
            <tr key={m.sAMAccountName + m.ou}>
              <td className={td}>{m.displayName}</td>
              <td className={td}><code className="text-xs">{m.sAMAccountName}</code></td>
              <td className={td + " max-w-[320px] truncate text-xs text-ink-500"} title={m.ou}>{m.ou}</td>
              <td className={td}>{m.enabled ? <Badge tone="green">Enabled</Badge> : <Badge>Disabled</Badge>}</td>
            </tr>
          ))}
        </tbody>
      </Table>
    </div>
  );
}
