"use client";

import { useQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Alert, Button, Card, Empty, Input, PageHeader, Table, td, th } from "@/components/ui";
import UserProfile, { UserState, type AdUser } from "@/components/UserProfile";
import { api } from "@/lib/api";

export default function AdUsersPage() {
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const { data, isFetching, error } = useQuery({
    queryKey: ["ad-search", query],
    enabled: query.length >= 2,
    queryFn: () => api<AdUser[]>(`/ad/users?q=${encodeURIComponent(query)}`),
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    setQuery(q.trim());
  }

  return (
    <>
      <PageHeader title="Find users" subtitle="Search Active Directory by display name, username, email or employee ID." />
      <Card>
        <form onSubmit={submit} className="mb-4 flex gap-2">
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. Hossain, genex.papri, E10023" autoFocus />
          <Button type="submit" loading={isFetching}><Search className="h-4 w-4" /> Search</Button>
        </form>
        {error && <Alert>{(error as Error).message}</Alert>}
        {!query && <Empty>Enter at least 2 characters.</Empty>}
        {data && data.length === 0 && <Empty>No users found.</Empty>}
        {data && data.length > 0 && (
          <Table>
            <thead>
              <tr>
                <th className={th}>Display name</th><th className={th}>Username</th><th className={th}>Department</th>
                <th className={th}>OU</th><th className={th}>State</th>
              </tr>
            </thead>
            <tbody>
              {data.map((u) => (
                <tr key={u.guid} className="cursor-pointer hover:bg-ink-50" onClick={() => setOpen(u.guid)}>
                  <td className={td + " font-medium"}>{u.display_name}</td>
                  <td className={td}><code className="text-xs">{u.sam}</code></td>
                  <td className={td}>{u.department || "—"}</td>
                  <td className={td + " max-w-[300px] truncate text-xs text-ink-500"} title={u.ou}>{u.ou}</td>
                  <td className={td}><UserState u={u} /></td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        {data && data.length >= 100 && <div className="mt-2 text-xs text-ink-500">Showing the first 100 matches. Refine the search.</div>}
      </Card>
      {open && <UserProfile guid={open} onClose={() => setOpen(null)} />}
    </>
  );
}
