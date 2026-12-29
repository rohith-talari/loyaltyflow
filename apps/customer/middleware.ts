import { NextRequest, NextResponse } from "next/server";

export async function middleware(_req: NextRequest) {
  const api = process.env.API_PROXY_URL?.replace(/\/$/, "");
  if (!api) return NextResponse.next();

  try {
    const res = await fetch(`${api}/api/public/status`, {
      cache: "no-store",
      signal: AbortSignal.timeout(2500),
    });
    if (!res.ok) return NextResponse.next();
    const data = (await res.json()) as { suspended?: boolean };
    if (!data.suspended) return NextResponse.next();
  } catch {
    // API asleep or unreachable: do not take the site down.
    return NextResponse.next();
  }

  return new NextResponse(
    '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
      "<title>Maintenance</title><body style=\"font-family:sans-serif;text-align:center;padding:4rem 1rem\">" +
      "<h1>Back soon</h1><p>We are doing scheduled maintenance. Your stamps and rewards are safe.</p>",
    {
      status: 503,
      headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "retry-after": "300" },
    },
  );
}

// Pages only: API calls, build assets and files with an extension pass through.
export const config = { matcher: ["/((?!api/|_next/|.*\\..*).*)"] };
