"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { API, ApiError, ownerFetch, ownerLoginUrl } from "../../lib/api";
import { formatCountdown } from "../../lib/ui";

type DisplayData = {
  salon_id: string;
  salon_code?: string;
  salon_name: string;
  timezone: string;
  local_date: string;
  qr_data_url: string;
  scan_url: string;
  location_configured: boolean;
  geofence_radius_meters: number;
  window_start: string;
  expires_at: string;
  rotation_minutes: number;
  total_rotation_seconds: number;
  seconds_until_rotation: number;
};

type WakeLockSentinelLike = { release: () => Promise<void> };

export default function DisplayPage() {
  const [kioskToken, setKioskToken] = useState<string | null>(null);
  const [salonId, setSalonId] = useState("");
  const [ready, setReady] = useState(false);
  const [data, setData] = useState<DisplayData | null>(null);
  const [remaining, setRemaining] = useState(0);
  const [error, setError] = useState("");
  const [isFullscreen, setIsFullscreen] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const kiosk = params.get("kiosk");
    if (kiosk) {
      setKioskToken(kiosk);
      setReady(true);
      return;
    }
    const explicitSalon = params.get("salonId") || "";
    const curNext = window.location.pathname + window.location.search;
    ownerFetch<{ user: { role: string; salon_id: string | null } }>("/api/auth/me")
      .then((res) => {
        if (res.user.role === "platform_admin" && explicitSalon) {
          setSalonId(explicitSalon);
        } else if (res.user.role !== "platform_admin" && explicitSalon && res.user.salon_id !== explicitSalon) {
          window.location.href = ownerLoginUrl(curNext, { add: true });
          return;
        } else {
          setSalonId(res.user.salon_id || "");
        }
        setReady(true);
      })
      .catch(() => {
        window.location.href = ownerLoginUrl(curNext);
      });
  }, []);

  const load = useCallback(async () => {
    if (!ready) return;
    try {
      let d: DisplayData;
      if (kioskToken) {
        const res = await fetch(`${API}/api/kiosk/display-qr?kiosk=${encodeURIComponent(kioskToken)}`, {
          cache: "no-store",
        });
        const body = await res.json().catch(() => ({}));
        if (!res.ok) {
          throw new ApiError(body.error || "This kiosk link is invalid or has been revoked.", res.status, body.code);
        }
        d = body as DisplayData;
      } else {
        const url = salonId ? `/api/salons/${encodeURIComponent(salonId)}/display-qr` : "/api/owner/display-qr";
        d = await ownerFetch<DisplayData>(url);
      }
      setData(d);
      setRemaining(d.seconds_until_rotation);
      setError("");
    } catch (e) {
      if (!kioskToken && e instanceof ApiError && e.status === 401) {
        window.location.href = ownerLoginUrl(window.location.pathname + window.location.search);
        return;
      }
      setError((e as Error).message || "Unable to refresh QR. Retrying…");
    }
  }, [ready, kioskToken, salonId]);

  useEffect(() => {
    if (!ready) return;
    void load();
    const poll = setInterval(() => void load(), 15000);
    return () => clearInterval(poll);
  }, [ready, load]);

  useEffect(() => {
    const tick = () => {
      if (data?.expires_at) {
        const diff = Math.max(0, Math.floor((new Date(data.expires_at).getTime() - Date.now()) / 1000));
        setRemaining(diff);
        if (diff === 0) void load();
      }
    };
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, [data, load]);

  useEffect(() => {
    const onFs = () => setIsFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", onFs);
    return () => document.removeEventListener("fullscreenchange", onFs);
  }, []);

  // Keep reception screen awake where supported (re-acquired when tab returns to foreground).
  useEffect(() => {
    const nav = navigator as Navigator & { wakeLock?: { request: (type: "screen") => Promise<WakeLockSentinelLike> } };
    if (!nav.wakeLock) return;
    let sentinel: WakeLockSentinelLike | null = null;
    const acquire = async () => {
      try {
        sentinel = await nav.wakeLock!.request("screen");
      } catch {}
    };
    void acquire();
    const onVis = () => {
      if (document.visibilityState === "visible") void acquire();
    };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      document.removeEventListener("visibilitychange", onVis);
      void sentinel?.release().catch(() => {});
    };
  }, []);

  function toggleFullscreen() {
    if (document.fullscreenElement) {
      document.exitFullscreen().catch(() => {});
    } else {
      document.documentElement.requestFullscreen?.().catch(() => {});
    }
  }

  const total = data?.total_rotation_seconds ?? 3600;
  const pct = Math.min(100, Math.max(0, (remaining / Math.max(1, total)) * 100));

  return (
    <div className="kiosk-screen">
      <div className="page-bg kiosk-bg" aria-hidden="true">
        <img src="/images/hero-1.jpg" alt="" className="page-bg-img" decoding="async" />
      </div>
      {!isFullscreen && (
        <div className="kiosk-controls no-print">
          {!kioskToken ? (
            <Link href="/dashboard" className="kiosk-chip">
              ← Dashboard
            </Link>
          ) : (
            <span className="kiosk-chip">Kiosk Mode</span>
          )}
          <button type="button" className="kiosk-chip" onClick={toggleFullscreen}>
            Fullscreen
          </button>
        </div>
      )}

      <main className="kiosk-main">
        <p className="eyebrow" style={{ marginBottom: 6 }}>
          {data?.salon_name ?? "Loyalty Stamp"}
          {data?.salon_code ? ` · ${data.salon_code}` : ""}
        </p>
        <h1 className="kiosk-heading">Scan to collect your stamp</h1>

        {error && !data && (
          <p className="toast error kiosk-banner" role="alert">
            {error}
          </p>
        )}

        <div className="kiosk-qr-wrap">
          {data ? (
            <img className="kiosk-qr" src={data.qr_data_url} alt="Scan to collect your stamp" />
          ) : (
            <div className="kiosk-qr kiosk-qr-placeholder">Loading QR…</div>
          )}
        </div>

        <div className="kiosk-timer">
          <p className="kiosk-timer-label">Refreshes in</p>
          <div className="countdown-big" aria-live="off">
            {data ? formatCountdown(remaining) : "--:--"}
          </div>
          <div className="progress-track kiosk-progress">
            <div className="progress-fill" style={{ width: `${pct}%` }} />
          </div>
          {error && data && (
            <p className="muted small" role="status" style={{ margin: "6px 0 0" }}>
              Connection issue — retrying automatically…
            </p>
          )}
        </div>
      </main>
    </div>
  );
}
