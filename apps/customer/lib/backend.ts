/**
 * Runtime-only internal backend URL helper for Server Components and Route Handlers.
 * On Vercel Services, BACKEND_URL is injected via the `backend` service binding (never set it manually).
 * Locally or on Render/Docker, falls back to API_PROXY_URL.
 */
export function getBackendBaseUrl(): string {
  const raw = (process.env.BACKEND_URL || process.env.API_PROXY_URL || "").trim().replace(/\/$/, "");
  if (!raw) {
    throw new Error("Missing BACKEND_URL binding (or API_PROXY_URL fallback) at runtime.");
  }
  return raw;
}

export async function fetchBackend(path: string, init?: RequestInit): Promise<Response> {
  const base = `${getBackendBaseUrl()}/`;
  const clean = path.replace(/^\/+/, "");
  return fetch(new URL(clean, base), init);
}
