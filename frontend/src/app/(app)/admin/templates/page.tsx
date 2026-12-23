"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useState } from "react";
import { Alert, Badge, Button, Card, Checkbox, Empty, Field, Input, Modal, PageHeader, Select, Spinner, Table, td, th } from "@/components/ui";
import { api } from "@/lib/api";

type Template = { id: number; name: string; description: string; ou_dn: string; groups: string[]; department: string; company: string; title: string; office: string; user_description: string; must_change_password: boolean };
type Ou = { name: string; dn: string };
type Group = { name: string; dn: string };

const blank: Omit<Template, "id"> = { name: "", description: "", ou_dn: "", groups: [], department: "", company: "", title: "", office: "", user_description: "", must_change_password: true };

export default function TemplatesPage() {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["templates"], queryFn: () => api<Template[]>("/templates") });
  const ous = useQuery({ queryKey: ["ous"], queryFn: () => api<Ou[]>("/ad/ous") });
  const groups = useQuery({ queryKey: ["groups"], queryFn: () => api<Group[]>("/ad/groups") });
  const [edit, setEdit] = useState<Template | "new" | null>(null);
  const [form, setForm] = useState(blank);

  const save = useMutation({
    mutationFn: () => (edit === "new" ? api("/templates", { body: form }) : api(`/templates/${(edit as Template).id}`, { method: "PUT", body: form })),
    onSuccess: () => { setEdit(null); qc.invalidateQueries({ queryKey: ["templates"] }); },
  });
  const del = useMutation({
    mutationFn: (t: Template) => api(`/templates/${t.id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["templates"] }),
  });

  function open(t: Template | "new") {
    save.reset();
    setEdit(t);
    setForm(t === "new" ? blank : { ...t });
  }
  const text = (k: keyof typeof blank) => ({
    value: form[k] as string,
    onChange: (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value }),
  });

  return (
    <>
      <PageHeader title="User templates" subtitle="Pick a template on the create form, or name it in the Template column of an import file."
        actions={<Button onClick={() => open("new")}><Plus className="h-4 w-4" /> New template</Button>} />
      <Card>
        {list.isLoading ? <Spinner /> : !list.data?.length ? <Empty>No templates yet. Example: “Finance Officer” → Finance OU, Finance Team group.</Empty> : (
          <Table>
            <thead><tr><th className={th}>Name</th><th className={th}>OU</th><th className={th}>Groups</th><th className={th}>Department</th><th className={th}></th></tr></thead>
            <tbody>
              {list.data.map((t) => (
                <tr key={t.id}>
                  <td className={td}><div className="font-medium">{t.name}</div><div className="text-xs text-ink-500">{t.description}</div></td>
                  <td className={td + " max-w-[280px] truncate text-xs text-ink-500"} title={t.ou_dn}>{t.ou_dn || "Default"}</td>
                  <td className={td}><div className="flex flex-wrap gap-1">{t.groups.map((g) => <Badge key={g}>{g.split(",")[0].replace(/^CN=/i, "")}</Badge>)}</div></td>
                  <td className={td}>{t.department || "—"}</td>
                  <td className={td + " whitespace-nowrap text-right"}>
                    <Button size="sm" variant="ghost" onClick={() => open(t)}>Edit</Button>
                    <Button size="sm" variant="ghost" className="text-red-600" onClick={() => confirm(`Delete template ${t.name}?`) && del.mutate(t)}>Delete</Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>

      <Modal open={!!edit} wide title={edit === "new" ? "New template" : `Edit ${form.name}`} onClose={() => setEdit(null)}
        footer={<><Button variant="secondary" onClick={() => setEdit(null)}>Cancel</Button><Button loading={save.isPending} onClick={() => save.mutate()}>Save</Button></>}>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Name"><Input {...text("name")} /></Field>
          <Field label="Description"><Input {...text("description")} /></Field>
          <Field label="OU" className="sm:col-span-2">
            <Select {...text("ou_dn")}>
              <option value="">Default OU</option>
              {ous.data?.map((o) => <option key={o.dn} value={o.dn}>{o.dn}</option>)}
            </Select>
          </Field>
          <Field label="Department"><Input {...text("department")} /></Field>
          <Field label="Title"><Input {...text("title")} /></Field>
          <Field label="Company"><Input {...text("company")} /></Field>
          <Field label="Office"><Input {...text("office")} /></Field>
          <Field label="User description" className="sm:col-span-2"><Input {...text("user_description")} /></Field>
          <div className="sm:col-span-2">
            <div className="mb-1 text-xs font-medium uppercase tracking-wide text-ink-500">Groups</div>
            <div className="grid max-h-48 gap-1.5 overflow-y-auto sm:grid-cols-2">
              {groups.data?.map((g) => (
                <Checkbox key={g.dn} label={g.name} checked={form.groups.includes(g.dn)}
                  onChange={(on) => setForm({ ...form, groups: on ? [...form.groups, g.dn] : form.groups.filter((x) => x !== g.dn) })} />
              ))}
            </div>
          </div>
          <Checkbox label="Must change password at next logon" checked={form.must_change_password} onChange={(v) => setForm({ ...form, must_change_password: v })} />
        </div>
        {save.error && <div className="mt-3"><Alert>{(save.error as Error).message}</Alert></div>}
      </Modal>
    </>
  );
}
