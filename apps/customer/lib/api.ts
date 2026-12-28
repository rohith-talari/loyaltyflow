"use client";

import { emitSalonSuspended } from "../components/MaintenanceGate";

export const API = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "").replace(/\/$/, "");

const PENDING_SCAN_KEY = "lf_pending_scan";
const PENDING_REF_KEY = "lf_pending_ref";
const JUST_SIGNED_UP_KEY = "lf_just_signed_up";

export type PendingScan = { salonId: string; qrToken: string };
export type PendingRef = { salonId: string; refCode: string };

export function savePendingRef(salonId: string, refCode: string): void {
  const clean = refCode.trim().toUpperCase().slice(0, 16);
  if (!salonId || !clean) return;
  try {
    sessionStorage.setItem(PENDING_REF_KEY, JSON.stringify({ salonId, refCode: clean }));
  } catch {}
}

export function readPendingRef(salonId?: string): string {
  try {
    const raw = sessionStorage.getItem(PENDING_REF_KEY);
    if (!raw) return "";
    const parsed = JSON.parse(raw) as { salonId?: string; refCode?: string };
    if (!parsed.refCode || !parsed.salonId) return "";
    if (salonId && parsed.salonId !== salonId) return "";
    return parsed.refCode;
  } catch {
    return "";
  }
}

export function clearPendingRef(): void {
  try {
    sessionStorage.removeItem(PENDING_REF_KEY);
  } catch {}
}

export function savePendingScan(salonId: string, qrToken: string): void {
  if (!salonId || !qrToken) return;
  try {
    sessionStorage.setItem(PENDING_SCAN_KEY, JSON.stringify({ salonId, qrToken }));
  } catch {}
}

export function readPendingScan(): PendingScan | null {
  try {
    const raw = sessionStorage.getItem(PENDING_SCAN_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { salonId?: string; qrToken?: string };
    if (parsed.salonId && parsed.qrToken) {
      return { salonId: parsed.salonId, qrToken: parsed.qrToken };
    }
  } catch {}
  return null;
}

export function clearPendingScan(): void {
  try {
    sessionStorage.removeItem(PENDING_SCAN_KEY);
  } catch {}
}

export function markJustSignedUp(): void {
  try {
    sessionStorage.setItem(JUST_SIGNED_UP_KEY, "1");
  } catch {}
}

export function peekJustSignedUp(): boolean {
  try {
    return sessionStorage.getItem(JUST_SIGNED_UP_KEY) === "1";
  } catch {
    return false;
  }
}

export function clearJustSignedUp(): void {
  try {
    sessionStorage.removeItem(JUST_SIGNED_UP_KEY);
  } catch {}
}

export class ApiError extends Error {
  status: number;
  code?: string;
  data: Record<string, unknown>;
  isNetworkError: boolean;

  constructor(
    message: string,
    status: number,
    code?: string,
    data: Record<string, unknown> = {},
    isNetworkError = false
  ) {
    super(message);
    this.status = status;
    this.code = code;
    this.data = data;
    this.isNetworkError = isNetworkError;
  }
}

function readCookie(name: string): string {
  if (typeof document === "undefined") return "";
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = document.cookie.match(new RegExp(`(?:^|; )${escaped}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : "";
}

let inFlightRefresh: Promise<boolean> | null = null;

async function tryRefreshCustomer(): Promise<boolean> {
  if (!inFlightRefresh) {
    inFlightRefresh = fetch(`${API}/api/customer/auth/refresh`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    })
      .then((r) => r.ok)
      .catch(() => false)
      .finally(() => {
        inFlightRefresh = null;
      });
  }
  return inFlightRefresh;
}

export function generateIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `lfc-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

type FetchOpts = {
  method?: "GET" | "POST" | "PATCH" | "DELETE";
  body?: object;
  idempotencyKey?: string;
  skipRefresh?: boolean;
};

export async function customerFetch<T = Record<string, unknown>>(path: string, opts: FetchOpts = {}): Promise<T> {
  if (typeof navigator !== "undefined" && navigator.onLine === false) {
    throw new ApiError("No internet connection.", 0, "network_error", {}, true);
  }

  const method = opts.method ?? (opts.body ? "POST" : "GET");
  const headers: Record<string, string> = {};
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") {
    const csrf = readCookie("lfc_csrf");
    if (csrf) headers["X-CSRF-Token"] = csrf;
  }
  if (opts.idempotencyKey) headers["Idempotency-Key"] = opts.idempotencyKey;

  const exec = async (): Promise<Response> => {
    try {
      return await fetch(`${API}${path}`, {
        method,
        cache: "no-store",
        credentials: "include",
        headers,
        body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      });
    } catch {
      throw new ApiError("No internet connection.", 0, "network_error", {}, true);
    }
  };

  let res = await exec();
  if (res.status === 401 && !opts.skipRefresh && !path.startsWith("/api/customer/auth/")) {
    const refreshed = await tryRefreshCustomer();
    if (refreshed) {
      const nextCsrf = readCookie("lfc_csrf");
      if (method !== "GET" && nextCsrf) headers["X-CSRF-Token"] = nextCsrf;
      res = await exec();
    }
  }

  const ct = res.headers.get("content-type") ?? "";
  const data = (ct.includes("application/json") ? await res.json() : {}) as Record<string, unknown>;
  if (!res.ok) {
    const message = typeof data.error === "string" ? data.error : "Something went wrong. Please try again.";
    const code = typeof data.code === "string" ? data.code : undefined;
    if (res.status === 503 && code === "salon_suspended") {
      emitSalonSuspended({
        salonName: typeof data.salon_name === "string" ? data.salon_name : undefined,
        message,
      });
    }
    throw new ApiError(message, res.status, code, data, false);
  }
  return data as T;
}
