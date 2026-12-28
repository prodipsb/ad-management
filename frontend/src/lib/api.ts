export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, detail: unknown) {
    super(errorText(status, detail));
    this.status = status;
    this.detail = detail;
  }
}

const UNAVAILABLE = "The server is not responding. Wait a minute and try again.";
const BY_STATUS: Record<number, string> = {
  401: "Your session has ended. Sign in again.",
  403: "You do not have permission to do this.",
  404: "The item was not found. It may have been removed; reload the page.",
  409: "This conflicts with a recent change. Reload the page and try again.",
  413: "The file is too large.",
  422: "Some values are not valid. Check the form and try again.",
  429: "Too many attempts. Wait a few minutes and try again.",
  502: UNAVAILABLE,
  503: UNAVAILABLE,
  504: "The server took too long to answer. Check whether the change was made before trying again.",
};
// Default wording of the web framework, which tells the user nothing.
const GENERIC = new Set(["Not Found", "Forbidden", "Unauthorized", "Method Not Allowed", "Internal Server Error", "password_change_required"]);

type Invalid = { loc?: unknown[]; msg?: string };

/** "body.first_name: String should have at least 1 character" -> "First name must not be empty." */
function invalidField(d: Invalid): string {
  const field = String((d.loc || []).filter((x) => typeof x === "string" && x !== "body" && x !== "query").pop() || "value")
    .replace(/_(id|dn)$/, "").replace(/_/g, " ");
  const name = field.charAt(0).toUpperCase() + field.slice(1);
  const msg = d.msg || "";
  let m: RegExpMatchArray | null;
  if (/field required|at least 1 character/i.test(msg)) return `${name} must not be empty.`;
  if ((m = msg.match(/at least (\d+) characters?/i))) return `${name} needs at least ${m[1]} characters.`;
  if ((m = msg.match(/at most (\d+) characters?/i))) return `${name} can have at most ${m[1]} characters.`;
  if (/match pattern/i.test(msg)) return `${name} contains characters that are not allowed.`;
  if (/email/i.test(msg)) return `${name} is not a valid e-mail address.`;
  return `${name} is not valid.`;
}

function errorText(status: number, detail: unknown): string {
  const fallback = BY_STATUS[status] || `Something went wrong on the server. Try again, or tell your administrator (error ${status}).`;
  if (Array.isArray(detail)) return detail.map(invalidField).join(" ") || fallback;
  if (detail && typeof detail === "object") {
    const o = detail as { message?: string; errors?: string[] };
    return [o.message, ...(o.errors || [])].filter(Boolean).join(" ") || fallback;
  }
  // HTML error pages from the web server, stack traces and framework defaults are not shown.
  if (typeof detail !== "string" || !detail || GENERIC.has(detail) || detail.trimStart().startsWith("<")) return fallback;
  return detail;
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
  let res: Response;
  try {
    res = await fetch(`/api/v1${withDomain(path)}`, { method, headers, body, credentials: "same-origin" });
  } catch {
    throw new ApiError(0, "Cannot reach the server. Check your network connection and try again.");
  }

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
