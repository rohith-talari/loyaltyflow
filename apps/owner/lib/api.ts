"use client";

import { emitSalonSuspended } from "../components/MaintenanceGate";

export const API = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "").replace(/\/$/, "");
export const CUSTOMER_APP_URL = (process.env.NEXT_PUBLIC_CUSTOMER_APP_URL ?? "").replace(/\/$/, "");

const TAB_SLOT_KEY = "lf_tab_slot";

export type OwnerSessionInfo = {
  slot: string;
  salon_id: string | null;
  salon_code: string | null;
  salon_name: string;
  salon_timezone: string | null;
  email: string;
  full_name: string;
  role: string;
  email_verified: boolean;
  needs_email_verification: boolean;
};

export class ApiError extends Error {
  status: number;
  code?: string;
  constructor(message: string, status: number, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export function normalizeSessionSlot(raw?: string | null): string {
  if (!raw) return "";
  const val = raw.trim().toLowerCase();
  if (val === "admin") return "admin";
  if (/^[0-9a-f]{32}$/.test(val)) return val;
  if (/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(val)) {
    return val.replace(/-/g, "");
  }
  return "";
}

export function setTabSessionSlot(raw?: string | null): void {
  const slot = normalizeSessionSlot(raw);
  if (!slot || typeof window === "undefined") return;
  try {
    sessionStorage.setItem(TAB_SLOT_KEY, slot);
  } catch {}
}

export function clearTabSessionSlot(): void {
  if (typeof window === "undefined") return;
  try {
    sessionStorage.removeItem(TAB_SLOT_KEY);
  } catch {}
}

export function resolveCurrentSlot(): string {
  if (typeof window === "undefined") return "";
  const params = new URLSearchParams(window.location.search);
  const explicitSession = normalizeSessionSlot(params.get("session"));
  if (explicitSession) return explicitSession;
  if (window.location.pathname === "/salons") return "admin";
  const salonIdParam = normalizeSessionSlot(params.get("salonId"));
  if (salonIdParam) return salonIdParam;
  try {
    return normalizeSessionSlot(sessionStorage.getItem(TAB_SLOT_KEY));
  } catch {
    return "";
  }
}

export function ownerLoginUrl(nextPath?: string, extra?: { add?: boolean; reason?: string }): string {
  const p = new URLSearchParams();
  if (extra?.add) p.set("add", "1");
  if (extra?.reason) p.set("reason", extra.reason);
  if (nextPath && nextPath.startsWith("/")) p.set("next", nextPath);
  const qs = p.toString();
  return qs ? `/login?${qs}` : "/login";
}

function readCookie(name: string): string {
  if (typeof document === "undefined") return "";
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = document.cookie.match(new RegExp(`(?:^|; )${escaped}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : "";
}

function readCsrfForSlot(slot: string): string {
  if (slot) {
    return readCookie(`lf_csrf_${slot}`);
  }
  return readCookie("lf_csrf");
}

const inFlightRefreshes = new Map<string, Promise<boolean>>();

async function executeRefresh(slot: string): Promise<boolean> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (slot) headers["X-Salon-Session"] = slot;
  const body = slot ? { session_slot: slot } : {};
  try {
    const r = await fetch(`${API}/api/auth/refresh`, {
      method: "POST",
      credentials: "include",
      headers,
      body: JSON.stringify(body),
    });
    if (r.ok) return true;
    try {
      const data = (await r.json()) as { code?: string };
      if (data.code === "reverify_required" && typeof window !== "undefined") {
        window.location.href = ownerLoginUrl(window.location.pathname + window.location.search, {
          reason: "reverify",
        });
      }
    } catch {}
    return false;
  } catch {
    return false;
  }
}

async function tryRefreshOwner(slot: string): Promise<boolean> {
  const key = slot || "__default__";
  const existing = inFlightRefreshes.get(key);
  if (existing) return existing;

  const runner = async (): Promise<boolean> => {
    const nav = typeof navigator !== "undefined" ? (navigator as Navigator & { locks?: { request: <T>(name: string, cb: () => Promise<T>) => Promise<T> } }) : null;
    if (nav?.locks?.request) {
      return nav.locks.request(`lf_owner_refresh_${key}`, () => executeRefresh(slot));
    }
    return executeRefresh(slot);
  };

  const p = runner().finally(() => {
    inFlightRefreshes.delete(key);
  });
  inFlightRefreshes.set(key, p);
  return p;
}

export function generateIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `lf-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

type FetchOpts = {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  body?: object;
  idempotencyKey?: string;
  skipRefresh?: boolean;
  sessionSlot?: string;
};

const SLOTLESS_AUTH_PATHS = new Set([
  "/api/auth/login",
  "/api/auth/register",
  "/api/auth/config",
  "/api/auth/sessions",
  "/api/auth/password/forgot/request-code",
  "/api/auth/password/forgot/reset",
]);

function effectiveSlotFor(path: string, explicitSlot?: string): string {
  const normExplicit = normalizeSessionSlot(explicitSlot);
  if (normExplicit) return normExplicit;
  const cleanPath = path.split("?")[0];
  if (SLOTLESS_AUTH_PATHS.has(cleanPath)) return "";
  return resolveCurrentSlot();
}

export async function ownerFetch<T = Record<string, unknown>>(path: string, opts: FetchOpts = {}): Promise<T> {
  const method = opts.method ?? (opts.body ? "POST" : "GET");
  const slot = effectiveSlotFor(path, opts.sessionSlot);
  const headers: Record<string, string> = {};
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (slot) headers["X-Salon-Session"] = slot;
  if (method !== "GET") {
    const csrf = readCsrfForSlot(slot);
    if (csrf) headers["X-CSRF-Token"] = csrf;
  }
  if (opts.idempotencyKey) headers["Idempotency-Key"] = opts.idempotencyKey;

  const exec = () =>
    fetch(`${API}${path}`, {
      method,
      cache: "no-store",
      credentials: "include",
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });

  let res = await exec();
  if (res.status === 401 && !opts.skipRefresh && (!path.startsWith("/api/auth/") || path === "/api/auth/me")) {
    const refreshed = await tryRefreshOwner(slot);
    if (refreshed) {
      const nextCsrf = readCsrfForSlot(slot);
      if (method !== "GET" && nextCsrf) headers["X-CSRF-Token"] = nextCsrf;
      res = await exec();
    }
  }

  const ct = res.headers.get("content-type") ?? "";
  const data = ct.includes("application/json") ? await res.json() : {};
  if (!res.ok) {
    if (res.status === 503 && data.code === "salon_suspended") {
      emitSalonSuspended({
        salonName: typeof data.salon_name === "string" ? data.salon_name : undefined,
        message: typeof data.error === "string" ? data.error : undefined,
      });
    }
    throw new ApiError(data.error || "Something went wrong. Please try again.", res.status, data.code);
  }
  return data as T;
}

export async function ownerUpload<T = Record<string, unknown>>(
  path: string,
  formData: FormData,
  opts: { sessionSlot?: string } = {}
): Promise<T> {
  const slot = effectiveSlotFor(path, opts.sessionSlot);
  const exec = () => {
    const headers: Record<string, string> = {};
    if (slot) headers["X-Salon-Session"] = slot;
    const csrf = readCsrfForSlot(slot);
    if (csrf) headers["X-CSRF-Token"] = csrf;
    return fetch(`${API}${path}`, {
      method: "POST",
      cache: "no-store",
      credentials: "include",
      headers,
      body: formData,
    });
  };
  let res = await exec();
  if (res.status === 401) {
    const refreshed = await tryRefreshOwner(slot);
    if (refreshed) res = await exec();
  }
  const ct = res.headers.get("content-type") ?? "";
  const data = ct.includes("application/json") ? await res.json() : {};
  if (!res.ok) {
    if (res.status === 503 && data.code === "salon_suspended") {
      emitSalonSuspended({
        salonName: typeof data.salon_name === "string" ? data.salon_name : undefined,
        message: typeof data.error === "string" ? data.error : undefined,
      });
    }
    throw new ApiError(data.error || "Upload failed. Please try again.", res.status, data.code);
  }
  return data as T;
}

export async function ownerDownload(path: string, fallbackFilename: string): Promise<void> {
  const slot = effectiveSlotFor(path);
  const exec = () => {
    const headers: Record<string, string> = {};
    if (slot) headers["X-Salon-Session"] = slot;
    return fetch(`${API}${path}`, {
      method: "GET",
      cache: "no-store",
      credentials: "include",
      headers,
    });
  };
  let res = await exec();
  if (res.status === 401) {
    const refreshed = await tryRefreshOwner(slot);
    if (refreshed) res = await exec();
  }
  if (!res.ok) {
    const ct = res.headers.get("content-type") ?? "";
    const data = ct.includes("application/json") ? await res.json() : {};
    if (res.status === 503 && data.code === "salon_suspended") {
      emitSalonSuspended({
        salonName: typeof data.salon_name === "string" ? data.salon_name : undefined,
        message: typeof data.error === "string" ? data.error : undefined,
      });
    }
    throw new ApiError(data.error || "Download failed. Please try again.", res.status, data.code);
  }
  const cd = res.headers.get("content-disposition") ?? "";
  const match = cd.match(/filename="([^"]+)"/i);
  const filename = match ? match[1] : fallbackFilename;
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function ownerSessions(): Promise<OwnerSessionInfo[]> {
  try {
    const res = await ownerFetch<{ sessions: OwnerSessionInfo[] }>("/api/auth/sessions", { skipRefresh: true });
    return res.sessions || [];
  } catch {
    return [];
  }
}

export async function ownerLogout(slot?: string, all = false): Promise<void> {
  const target = all ? "" : normalizeSessionSlot(slot) || resolveCurrentSlot();
  await ownerFetch("/api/auth/logout", {
    body: all ? { all: true } : target ? { session_slot: target } : {},
    sessionSlot: target || undefined,
    skipRefresh: true,
  }).catch(() => {});
  if (all || !target || target === resolveCurrentSlot()) {
    clearTabSessionSlot();
  }
}
