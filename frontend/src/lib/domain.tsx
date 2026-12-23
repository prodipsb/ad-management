"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, setActiveDomain } from "./api";

export type Domain = {
  id: number; name: string; is_default: boolean; is_active: boolean; mode: string; base_dn: string;
  upn_suffix: string; writes_validated: boolean;
};

const KEY = "adm.domain";
// Queries that do not depend on which domain is selected survive a switch.
const DOMAIN_FREE = new Set(["me", "domains", "domain-options", "roles", "permissions", "role-options", "app-users"]);

type Ctx = { domains: Domain[]; domain: Domain | null; setDomain: (id: number) => void; loading: boolean };
const DomainCtx = createContext<Ctx>({ domains: [], domain: null, setDomain: () => undefined, loading: true });

export function DomainProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["domains"], queryFn: () => api<Domain[]>("/domains"), staleTime: 60_000 });
  const [id, setId] = useState<number | null>(null);

  // Pick the stored domain if the caller still has it, else the first (the default comes first).
  useEffect(() => {
    if (!list.data) return;
    const stored = Number(localStorage.getItem(KEY));
    const pick = list.data.find((d) => d.id === stored) ?? list.data[0] ?? null;
    setActiveDomain(pick?.id ?? null);
    setId(pick?.id ?? null);
  }, [list.data]);

  const setDomain = useCallback(
    (next: number) => {
      localStorage.setItem(KEY, String(next));
      setActiveDomain(next);
      setId(next);
      qc.resetQueries({ predicate: (q) => !DOMAIN_FREE.has(String(q.queryKey[0])) });
    },
    [qc],
  );

  const value = useMemo<Ctx>(
    () => ({ domains: list.data ?? [], domain: list.data?.find((d) => d.id === id) ?? null, setDomain, loading: list.isLoading || (!!list.data?.length && id === null) }),
    [list.data, list.isLoading, id, setDomain],
  );
  return <DomainCtx.Provider value={value}>{children}</DomainCtx.Provider>;
}

export const useDomain = () => useContext(DomainCtx);
