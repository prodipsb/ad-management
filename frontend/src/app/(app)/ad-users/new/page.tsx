"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { CheckCircle2, Loader2 } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState, type FormEvent } from "react";
import { ExistingMatches, useNameCheck } from "@/components/NameCheck";
import { SupervisorSelect } from "@/components/SupervisorSelect";
import { Alert, Badge, Button, Card, Checkbox, Field, Input, PageHeader, SecretBox, Select } from "@/components/ui";
import { ApiError, api } from "@/lib/api";

type Ou = { name: string; dn: string; in_scope: boolean };
type Group = { name: string; dn: string };
type Template = { id: number; name: string; ou_dn: string; groups: string[]; department: string; company: string; title: string; office: string; user_description: string; must_change_password: boolean };
type Created = { dn: string; sam: string; upn: string; display_name: string; password: string | null; must_change_password: boolean; warnings: string[] };

const EMPTY = {
  first_name: "", last_name: "", display_name: "", sam: "", ou_dn: "", email: "", department: "", title: "",
  office: "", phone: "", mobile: "", company: "", employee_id: "", description: "", password: "", supervisor_username: "",
};

function CreateUserForm() {
  const params = useSearchParams();
  const [f, setF] = useState({ ...EMPTY, first_name: params.get("first") || "", last_name: params.get("last") || "", display_name: params.get("display") || "" });
  const [groups, setGroups] = useState<string[]>([]);
  const [templateId, setTemplateId] = useState<number | null>(null);
  const [mustChange, setMustChange] = useState(true);
  const [displayTouched, setDisplayTouched] = useState(!!params.get("display"));
  const [created, setCreated] = useState<Created | null>(null);

  const set = (k: keyof typeof EMPTY) => (e: { target: { value: string } }) => setF((s) => ({ ...s, [k]: e.target.value }));

  // Display name follows First + Last until the operator edits it.
  useEffect(() => {
    if (!displayTouched) setF((s) => ({ ...s, display_name: `${s.first_name} ${s.last_name}`.trim() }));
  }, [f.first_name, f.last_name, displayTouched]);

  const ous = useQuery({ queryKey: ["ous"], queryFn: () => api<Ou[]>("/ad/ous") });
  const allGroups = useQuery({ queryKey: ["groups"], queryFn: () => api<Group[]>("/ad/groups") });
  const templates = useQuery({ queryKey: ["templates"], queryFn: () => api<Template[]>("/templates") });
  const check = useNameCheck(f.first_name, f.last_name, f.display_name);
  const r = check.data?.result;

  const template = useMemo(() => templates.data?.find((t) => t.id === templateId) || null, [templates.data, templateId]);

  function applyTemplate(id: number | null) {
    setTemplateId(id);
    const t = templates.data?.find((x) => x.id === id);
    if (!t) return;
    setF((s) => ({
      ...s,
      ou_dn: t.ou_dn || s.ou_dn,
      department: t.department || s.department,
      company: t.company || s.company,
      title: t.title || s.title,
      office: t.office || s.office,
      description: t.user_description || s.description,
    }));
    setGroups((g) => Array.from(new Set([...g, ...t.groups])));
    setMustChange(t.must_change_password);
  }

  const create = useMutation({
    mutationFn: () =>
      api<Created>("/ad/users", {
        body: { ...f, groups, template_id: templateId, must_change_password: mustChange },
      }),
    onSuccess: (res) => setCreated(res),
  });

  const conflict = create.error instanceof ApiError && create.error.status === 409
    ? (create.error.detail as { suggestions?: { display_name?: string; sam?: string } }).suggestions
    : null;

  function submit(e: FormEvent) {
    e.preventDefault();
    create.mutate();
  }

  if (created) {
    return (
      <>
        <PageHeader title="User created" />
        <Card>
          <div className="mb-4 flex items-center gap-2 text-emerald-700">
            <CheckCircle2 className="h-5 w-5" /> <span className="font-medium">{created.display_name}</span>
          </div>
          <dl className="mb-4 grid grid-cols-[140px_1fr] gap-y-2 text-sm">
            <dt className="text-ink-500">Username</dt><dd><code>{created.sam}</code></dd>
            <dt className="text-ink-500">UPN</dt><dd>{created.upn}</dd>
            <dt className="text-ink-500">Location</dt><dd className="break-all">{created.dn}</dd>
            <dt className="text-ink-500">At first logon</dt><dd>{created.must_change_password ? "Must change password" : "Keeps this password"}</dd>
          </dl>
          {created.password && <SecretBox label="Initial password" value={created.password} />}
          {created.warnings.length > 0 && <div className="mt-3"><Alert tone="amber">{created.warnings.join(" ")}</Alert></div>}
          <div className="mt-5 flex gap-2">
            <Button onClick={() => { setCreated(null); setF(EMPTY); setGroups([]); setDisplayTouched(false); create.reset(); }}>
              Create another
            </Button>
          </div>
        </Card>
      </>
    );
  }

  const displayTaken = r?.DisplayNameExists === "Yes" && r.DisplayName === f.display_name.trim();
  const suggestedLogin = r?.SuggestedLogin || "";

  return (
    <>
      <PageHeader title="Create AD user" subtitle="Names are checked against AD as you type." />
      <form onSubmit={submit} className="grid gap-6 xl:grid-cols-[1fr_380px]">
        <div className="space-y-6">
          <Card title="Name">
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="First name"><Input value={f.first_name} onChange={set("first_name")} required autoFocus /></Field>
              <Field label="Last name"><Input value={f.last_name} onChange={set("last_name")} required /></Field>
              <Field
                label="Display name"
                className="sm:col-span-2"
                hint={
                  displayTaken && r ? (
                    <span className="text-amber-700">
                      Taken.{" "}
                      <button type="button" className="font-semibold underline"
                        onClick={() => { setDisplayTouched(true); setF((s) => ({ ...s, display_name: r.SuggestedDisplayName })); }}>
                        Use {r.SuggestedDisplayName}
                      </button>
                    </span>
                  ) : r && r.DisplayNameExists === "No" ? (
                    <span className="text-emerald-700">Available</span>
                  ) : null
                }
              >
                <Input value={f.display_name} onChange={(e) => { setDisplayTouched(true); set("display_name")(e); }} required />
              </Field>
              <Field
                label="Username"
                hint={suggestedLogin ? <>Leave empty to use <b>{suggestedLogin}</b>{r?.LogOnExists === "Yes" && ` (${r.RequestedLogin} is taken)`}.</> : "Generated from the name."}
              >
                <Input value={f.sam} onChange={set("sam")} placeholder={suggestedLogin} maxLength={20} />
              </Field>
              <Field label="Email"><Input type="email" value={f.email} onChange={set("email")} /></Field>
            </div>
            {check.data && <ExistingMatches matches={check.data.existingMatches} />}
          </Card>

          <Card title="Organisation">
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Template" className="sm:col-span-2">
                <Select value={templateId ?? ""} onChange={(e) => applyTemplate(e.target.value ? Number(e.target.value) : null)}>
                  <option value="">None</option>
                  {templates.data?.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                </Select>
              </Field>
              <Field label="OU (where the account is created)" className="sm:col-span-2" hint="Empty = template OU or the default OU.">
                <Select value={f.ou_dn} onChange={set("ou_dn")}>
                  <option value="">{template?.ou_dn ? `Template: ${template.ou_dn}` : "Default OU"}</option>
                  {ous.data?.map((o) => (
                    <option key={o.dn} value={o.dn} disabled={!o.in_scope}>
                      {o.dn}{o.in_scope ? "" : " (outside your scope)"}
                    </option>
                  ))}
                </Select>
              </Field>
              <SupervisorSelect className="sm:col-span-2" value={f.supervisor_username} onChange={(v) => setF((s) => ({ ...s, supervisor_username: v }))} />
              <Field label="Department"><Input value={f.department} onChange={set("department")} /></Field>
              <Field label="Title"><Input value={f.title} onChange={set("title")} /></Field>
              <Field label="Office"><Input value={f.office} onChange={set("office")} /></Field>
              <Field label="Company"><Input value={f.company} onChange={set("company")} /></Field>
              <Field label="Phone"><Input value={f.phone} onChange={set("phone")} /></Field>
              <Field label="Mobile"><Input value={f.mobile} onChange={set("mobile")} /></Field>
              <Field label="Employee ID"><Input value={f.employee_id} onChange={set("employee_id")} /></Field>
              <Field label="Description"><Input value={f.description} onChange={set("description")} /></Field>
            </div>
          </Card>
        </div>

        <div className="space-y-6">
          <Card title="Check" actions={check.isFetching && <Loader2 className="h-4 w-4 animate-spin text-ink-400" />}>
            {!r ? (
              <div className="text-sm text-ink-500">Enter first and last name.</div>
            ) : (
              <div className="space-y-2 text-sm">
                <div className="flex justify-between"><span className="text-ink-500">Status</span>
                  <Badge tone={r.Status === "Available" ? "green" : r.Status === "Suggested" ? "amber" : "red"}>{r.Status}</Badge></div>
                <div className="flex justify-between gap-2"><span className="text-ink-500">Display name</span><span className="text-right">{r.SuggestedDisplayName || "—"}</span></div>
                <div className="flex justify-between gap-2"><span className="text-ink-500">Username</span><code className="text-right">{f.sam || r.SuggestedLogin || "—"}</code></div>
                {r.Status === "Invalid Input" && <Alert>{check.data?.messages.join(" ")}</Alert>}
              </div>
            )}
            {check.error && <Alert>{(check.error as Error).message}</Alert>}
          </Card>

          <Card title="Groups">
            <div className="max-h-56 space-y-1.5 overflow-y-auto">
              {allGroups.data?.map((g) => (
                <Checkbox key={g.dn} label={g.name} checked={groups.includes(g.dn) || groups.includes(g.name)}
                  onChange={(on) => setGroups((s) => (on ? [...s, g.dn] : s.filter((x) => x !== g.dn && x !== g.name)))} />
              ))}
            </div>
          </Card>

          <Card title="Password">
            <div className="space-y-3">
              <Field label="Initial password" hint="Leave empty to generate a strong random password (shown once).">
                <Input value={f.password} onChange={set("password")} autoComplete="new-password" />
              </Field>
              <Checkbox label="Must change password at next logon" checked={mustChange} onChange={setMustChange} />
            </div>
          </Card>

          {create.error && (
            <Alert>
              {(create.error as Error).message}
              {conflict?.display_name && (
                <button type="button" className="ml-1 font-semibold underline"
                  onClick={() => { setDisplayTouched(true); setF((s) => ({ ...s, display_name: conflict.display_name! })); create.reset(); }}>
                  Use {conflict.display_name}
                </button>
              )}
            </Alert>
          )}
          <Button type="submit" className="w-full" loading={create.isPending} disabled={!r || r.Status === "Invalid Input" || displayTaken}>
            Create user
          </Button>
        </div>
      </form>
    </>
  );
}

export default function CreateUserPage() {
  return (
    <Suspense>
      <CreateUserForm />
    </Suspense>
  );
}
