"use client";

import { useQueryClient } from "@tanstack/react-query";
import {
  BellRing, ClipboardCheck, Server, ClipboardList, Globe, Activity, UsersRound, FileBarChart, RefreshCw, UserCog, FileSpreadsheet, KeyRound, LayoutDashboard, LayoutTemplate, LogOut, Search, Settings, ShieldCheck, SpellCheck, UserPlus, Users, Mail,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import type { ReactNode } from "react";
import { api } from "@/lib/api";
import { useCan, useMe } from "@/lib/auth";
import { DomainProvider, useDomain } from "@/lib/domain";
import { Spinner, cx } from "./ui";

type NavItem = { href: string; label: string; icon: typeof Users; perms?: string[] };

const NAV: { section: string; items: NavItem[] }[] = [
  { section: "", items: [{ href: "/dashboard", label: "Dashboard", icon: LayoutDashboard }] },
  {
    section: "Active Directory",
    items: [
      { href: "/name-check", label: "Name check", icon: SpellCheck, perms: ["ad.user.namecheck"] },
      { href: "/ad-users", label: "Find users", icon: Search, perms: ["ad.user.view"] },
      { href: "/groups", label: "Groups", icon: UsersRound, perms: ["ad.user.view"] },
      { href: "/ad-users/new", label: "Create user", icon: UserPlus, perms: ["ad.user.create_direct"] },
      { href: "/sync", label: "Directory sync", icon: RefreshCw, perms: ["sync.view"] },
      { href: "/monitoring", label: "Monitoring", icon: Activity, perms: ["monitoring.view"] },
      { href: "/alerts", label: "Alerts", icon: BellRing, perms: ["alert.view"] },
      { href: "/reports", label: "Reports", icon: FileBarChart, perms: ["report.view"] },
      { href: "/imports", label: "Bulk import", icon: FileSpreadsheet, perms: ["ad.import.check", "ad.import.create", "ad.import.view_all"] },
    ],
  },
  // {
  //   section: "Provisioning",
  //   items: [
  //     { href: "/requests", label: "Requests", icon: ClipboardCheck, perms: ["request.view"] },
  //     { href: "/supervisors", label: "Supervisors", icon: UserCog, perms: ["supervisor.view", "supervisor.manage"] },
  //     { href: "/password-reset", label: "Password reset", icon: KeyRound, perms: ["password.reset.assigned", "password.reset.monitoring"] },
  //   ],
  // },
  {
    section: "Administration",
    items: [
      { href: "/admin/users", label: "App users", icon: Users, perms: ["rbac.user.manage"] },
      { href: "/admin/roles", label: "Roles & permissions", icon: ShieldCheck, perms: ["rbac.role.manage"] },
      { href: "/admin/templates", label: "User templates", icon: LayoutTemplate, perms: ["template.manage"] },
      { href: "/admin/domains", label: "Domains", icon: Globe, perms: ["domain.manage"] },
      // { href: "/admin/workers", label: "AD workers", icon: Server, perms: ["worker.manage"] },
      { href: "/admin/settings", label: "AD settings", icon: Settings, perms: ["settings.manage"] },
      // { href: "/admin/validation", label: "inetOrgPerson validation", icon: ShieldCheck, perms: ["ad.validation.manage"] },
      { href: "/admin/mail", label: "Mail settings", icon: Mail, perms: ["settings.manage"] },
      { href: "/audit", label: "Audit log", icon: ClipboardList, perms: ["audit.view"] },
    ],
  },
];

export default function AppShell({ children }: { children: ReactNode }) {
  return (
    <DomainProvider>
      <Shell>{children}</Shell>
    </DomainProvider>
  );
}

function Shell({ children }: { children: ReactNode }) {
  const { data: me, isLoading } = useMe();
  const { domains, domain, setDomain, loading: domainsLoading } = useDomain();
  const can = useCan();
  const path = usePathname();
  const router = useRouter();
  const qc = useQueryClient();

  async function logout() {
    await api("/auth/logout", { method: "POST" }).catch(() => undefined);
    qc.clear();
    router.replace("/login");
  }

  if (isLoading || !me) return <div className="p-10"><Spinner /></div>;

  const forced = me.must_change_password;

  return (
    <div className="flex min-h-screen">
      <aside className="sticky top-0 flex h-screen w-60 shrink-0 flex-col bg-brand-900 text-brand-50">
        <div className="px-5 py-5">
          <div className="text-sm font-semibold tracking-wide">AD User Manager</div>
          {domains.length > 1 ? (
            <select
              aria-label="Active directory domain"
              value={domain?.id ?? ""}
              onChange={(e) => setDomain(Number(e.target.value))}
              className="mt-2 w-full rounded-md border border-white/20 bg-brand-700 px-2 py-1 text-xs text-white"
            >
              {domains.map((d) => (
                <option key={d.id} value={d.id}>{d.name}{d.mode === "mock" ? " (test)" : ""}</option>
              ))}
            </select>
          ) : (
            <div className="text-xs text-brand-200">{domain?.name ?? ""}</div>
          )}
        </div>
        <nav className="flex-1 space-y-5 overflow-y-auto px-3">
          {!forced &&
            NAV.map((group) => {
              const items = group.items.filter((i) => !i.perms || can(...i.perms));
              if (!items.length) return null;
              return (
                <div key={group.section}>
                  {group.section && <div className="px-2 pb-1 text-[11px] font-medium uppercase tracking-wider text-brand-300">{group.section}</div>}
                  {items.map((i) => {
                    const active = path === i.href || (i.href !== "/ad-users" && path.startsWith(i.href + "/"));
                    return (
                      <Link
                        key={i.href}
                        href={i.href}
                        className={cx(
                          "flex items-center gap-2.5 rounded-md px-2 py-1.5 text-sm",
                          active ? "bg-white/15 text-white" : "text-brand-100 hover:bg-white/10",
                        )}
                      >
                        <i.icon className="h-4 w-4 opacity-80" />
                        {i.label}
                      </Link>
                    );
                  })}
                </div>
              );
            })}
        </nav>
        <div className="border-t border-white/10 p-3">
          <Link href="/account" className="flex items-center gap-2 rounded-md px-2 py-1.5 text-sm text-brand-100 hover:bg-white/10">
            <KeyRound className="h-4 w-4" />
            <span className="truncate">{me.full_name || me.username}</span>
          </Link>
          <div className="px-2 pb-1 text-[11px] text-brand-300">{me.roles.join(", ") || "No role"}</div>
          <button onClick={logout} className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-sm text-brand-100 hover:bg-white/10">
            <LogOut className="h-4 w-4" /> Sign out
          </button>
        </div>
      </aside>
      {/* keyed by domain: switching domain remounts the page so no state from the other domain lingers */}
      <main key={domain?.id ?? "none"} className="min-w-0 flex-1 px-8 py-7">
        {!forced && !domainsLoading && !domain && !path.startsWith("/account") ? (
          <div className="rounded-md border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
            You have not been given access to any directory domain yet. Ask an administrator to assign one to your account.
          </div>
        ) : children}
      </main>
    </div>
  );
}
