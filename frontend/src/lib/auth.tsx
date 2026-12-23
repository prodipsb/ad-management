"use client";

import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { api } from "./api";

export type Me = {
  id: number;
  username: string;
  full_name: string;
  email: string | null;
  auth_source: string;
  roles: string[];
  permissions: string[];
  ou_scopes: string[] | null;
  must_change_password: boolean;
  mfa_enabled: boolean;
};

export function useMe() {
  return useQuery({ queryKey: ["me"], queryFn: () => api<Me>("/auth/me"), staleTime: 60_000 });
}

export function useCan() {
  const { data } = useMe();
  const perms = new Set(data?.permissions || []);
  return (...codes: string[]) => codes.some((c) => perms.has(c));
}

export function Can({ perm, children }: { perm: string | string[]; children: ReactNode }) {
  const can = useCan();
  const list = Array.isArray(perm) ? perm : [perm];
  return can(...list) ? <>{children}</> : null;
}
