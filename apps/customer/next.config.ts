import path from "path";
import type { NextConfig } from "next";

const onVercel = process.env.VERCEL === "1";

const nextConfig: NextConfig = {
  ...(onVercel ? {} : { output: "standalone" as const }),
  outputFileTracingRoot: path.join(__dirname),
  reactStrictMode: true,
  poweredByHeader: false,
  env: {
    NEXT_PUBLIC_ON_VERCEL: onVercel ? "1" : "",
  },
  async rewrites() {
    const api = process.env.API_PROXY_URL?.replace(/\/$/, "");
    if (!api) return [];
    // Strict allowlist: never proxy owner/staff/admin endpoints through the customer origin.
    return [
      { source: "/api/public/:path*", destination: `${api}/api/public/:path*` },
      { source: "/api/customer/:path*", destination: `${api}/api/customer/:path*` },
      { source: "/api/salons/:salonId/public", destination: `${api}/api/salons/:salonId/public` },
    ];
  },
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: [
          { key: "Permissions-Policy", value: "camera=(self), geolocation=(self), microphone=()" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "no-referrer" },
        ],
      },
      {
        source: "/sw.js",
        headers: [
          { key: "Cache-Control", value: "no-cache, no-store, must-revalidate" },
          { key: "Service-Worker-Allowed", value: "/" },
        ],
      },
    ];
  },
};

export default nextConfig;
