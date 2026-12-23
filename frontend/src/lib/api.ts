export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, detail: unknown) {
    super(errorText(detail) || `Request failed (${status})`);
    this.status = status;
    this.detail = detail;
  }
}

function errorText(detail: unknown): string {
  if (!detail) return "";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    // FastAPI validation errors
    return detail
      .map((d: { loc?: unknown[]; msg?: string }) => `${(d.loc || []).slice(1).join(".")}: ${d.msg}`)
      .join("; ");
  }
  if (typeof detail === "object") {
    const o = detail as { message?: string; errors?: string[] };
    return [o.message, ...(o.errors || [])].filter(Boolean).join(" ");
  }
  return String(detail);
}

function csrfToken(): string {
  const m = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}

let refreshing: Promise<boolean> | null = null;

async function refreshSession(): Promise<boolean> {
  if (!refreshing) {
    refreshing = fetch("/api/v1/auth/refresh", {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRF-Token": csrfToken() },
    })
      .then((r) => r.ok)
      .catch(() => false)
      .finally(() => {
        setTimeout(() => (refreshing = null), 0);
      });
  }
  return refreshing;
}

// The domain the user is working in. Sent with every request that is bound to a domain; the server
// still checks that the caller may use it, so this is a convenience, never an authorisation.
let activeDomain: number | null = null;
export function setActiveDomain(id: number | null) {
  activeDomain = id;
}
const DOMAIN_BOUND = ["/ad/", "/requests", "/supervisors", "/password-reset", "/validation", "/imports", "/sync", "/monitoring", "/reports", "/dashboard", "/settings/ad", "/admin/workers", "/alerts"];

function withDomain(path: string): string {
  if (activeDomain === null || path.includes("domain_id=")) return path;
  if (!DOMAIN_BOUND.some((p) => path.startsWith(p))) return path;
  return path + (path.includes("?") ? "&" : "?") + `domain_id=${activeDomain}`;
}

type Options = { method?: string; body?: unknown; form?: FormData; retry?: boolean };

export async function api<T = unknown>(path: string, opts: Options = {}): Promise<T> {
  const method = opts.method || (opts.body !== undefined || opts.form ? "POST" : "GET");
  const headers: Record<string, string> = {};
  if (method !== "GET") headers["X-CSRF-Token"] = csrfToken();
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  const res = await fetch(`/api/v1${withDomain(path)}`, { method, headers, body, credentials: "same-origin" });

  if (res.status === 401 && opts.retry !== false && !path.startsWith("/auth/login")) {
    if (await refreshSession()) return api<T>(path, { ...opts, retry: false });
    if (typeof window !== "undefined" && !window.location.pathname.startsWith("/login")) {
      window.location.href = `/login?next=${encodeURIComponent(window.location.pathname)}`;
    }
  }

  const ct = res.headers.get("content-type") || "";
  const data = ct.includes("json") ? await res.json() : await res.text();
  if (!res.ok) {
    const detail = (data as { detail?: unknown })?.detail ?? data;
    if (res.status === 403 && detail === "password_change_required" && typeof window !== "undefined") {
      if (!window.location.pathname.startsWith("/account")) window.location.href = "/account?force=1";
    }
    throw new ApiError(res.status, detail);
  }
  return data as T;
}

export function fmtDate(v?: string | null): string {
  if (!v) return "—";
  const d = new Date(v.endsWith("Z") || v.includes("+") ? v : v + "Z");
  return d.toLocaleString();
}
