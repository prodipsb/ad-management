"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Alert, Badge, Card, Empty, Input, PageHeader, Spinner, Table, td, th } from "@/components/ui";
import UserProfile from "@/components/UserProfile";
import { api } from "@/lib/api";

type Group = { name: string; dn: string };
type Members = { group: { dn: string; name: string; manageable: boolean }; members: { guid: string; sam: string; display_name: string; enabled: boolean; department: string }[] };

export default function GroupsPage() {
  const [q, setQ] = useState("");
  const [sel, setSel] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const groups = useQuery({ queryKey: ["groups", q], queryFn: () => api<Group[]>(`/ad/groups?q=${encodeURIComponent(q.trim())}`) });
  const members = useQuery({
    queryKey: ["group-members", sel], enabled: !!sel,
    queryFn: () => api<Members>(`/ad/group-members?group_dn=${encodeURIComponent(sel!)}`),
  });

  return (
    <>
      <PageHeader title="Groups" subtitle="Browse groups and their direct members. Open a member to change their group membership." />
      <div className="grid gap-6 lg:grid-cols-3">
        <Card title="Groups">
          <Input placeholder="Filter groups" value={q} onChange={(e) => setQ(e.target.value)} />
          <div className="mt-3 max-h-[60vh] overflow-auto">
            {groups.isLoading ? <Spinner /> : groups.error ? <Alert>{(groups.error as Error).message}</Alert> : !groups.data?.length ? <Empty>No groups.</Empty> : (
              <ul>
                {groups.data.map((g) => (
                  <li key={g.dn}>
                    <button onClick={() => setSel(g.dn)} className={`w-full rounded px-2 py-1.5 text-left text-sm hover:bg-ink-50 ${sel === g.dn ? "bg-brand-50 font-medium" : ""}`}>{g.name}</button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </Card>
        <Card className="lg:col-span-2" title={members.data ? <span>{members.data.group.name} {members.data.group.manageable ? null : <Badge tone="amber">read-only</Badge>}</span> : "Members"}>
          {!sel ? <Empty>Select a group.</Empty> : members.isLoading ? <Spinner /> : members.error ? <Alert>{(members.error as Error).message}</Alert> : !members.data?.members.length ? <Empty>No direct user members (within your scope).</Empty> : (
            <>
              <Table>
                <thead><tr><th className={th}>Name</th><th className={th}>Login</th><th className={th}>Department</th><th className={th}>State</th></tr></thead>
                <tbody>
                  {members.data.members.map((m) => (
                    <tr key={m.guid} className="cursor-pointer hover:bg-ink-50" onClick={() => setOpen(m.guid)}>
                      <td className={td + " font-medium"}>{m.display_name}</td><td className={td}><code className="text-xs">{m.sam}</code></td>
                      <td className={td}>{m.department || "—"}</td><td className={td}>{m.enabled ? <Badge tone="green">Enabled</Badge> : <Badge>Disabled</Badge>}</td>
                    </tr>
                  ))}
                </tbody>
              </Table>
              <p className="mt-2 text-xs text-ink-500">{members.data.members.length} direct members. Nested groups are not expanded.</p>
            </>
          )}
        </Card>
      </div>
      {open && <UserProfile guid={open} onClose={() => setOpen(null)} />}
    </>
  );
}
