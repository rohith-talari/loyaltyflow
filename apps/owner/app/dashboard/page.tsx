"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, ownerFetch, ownerLoginUrl, ownerLogout, resolveCurrentSlot, setTabSessionSlot } from "../../lib/api";
import { LoadingPanel, OwnerShell, formatLocalDateTime } from "../../lib/ui";

type MeResponse = {
  user: {
    email: string;
    role: string;
    salon_id: string | null;
    email_verified?: boolean;
    needs_email_verification?: boolean;
  };
  salons: { id: string; name: string; timezone: string }[];
};

type Overview = {
  salon: {
    id: string;
    name: string;
    timezone: string;
    cooldown_hours: number;
    geofence_radius_meters: number;
    location_configured: boolean;
    stamps_required: number;
    reward_name: string;
  };
  members: number | null;
  visits: number | null;
  repeat: number | null;
  rewards: { id: string }[];
};

type Checkin = {
  visit_id: string;
  customer_name: string;
  member_code: string;
  loyalty_badge: string;
  status: "stamped" | "voided";
  distance_meters: number | null;
  stamped_at: string;
};

export default function DashboardPage() {
  const [me, setMe] = useState<MeResponse | null>(null);
  const [salonId, setSalonId] = useState("");
  const [overview, setOverview] = useState<Overview | null>(null);
  const [recent, setRecent] = useState<Checkin[]>([]);
  const [reviewClicks, setReviewClicks] = useState<number>(0);
  const [trackingEnabled, setTrackingEnabled] = useState(false);
  const [pendingDetailsCount, setPendingDetailsCount] = useState(0);
  const [error, setError] = useState("");

  useEffect(() => {
    const req = new URLSearchParams(window.location.search).get("salonId") ?? "";
    const curNext = window.location.pathname + window.location.search;
    ownerFetch<MeResponse>("/api/auth/me")
      .then((res) => {
        setMe(res);
        const isAdmin = res.user.role === "platform_admin";
        if (!isAdmin && req && res.user.salon_id !== req) {
          window.location.href = ownerLoginUrl(curNext, { add: true });
          return;
        }
        const chosen = isAdmin ? req || res.salons[0]?.id || "" : res.user.salon_id || "";
        if (!isAdmin && chosen) setTabSessionSlot(chosen);
        setSalonId(chosen);
      })
      .catch(() => {
        window.location.href = ownerLoginUrl(curNext);
      });
  }, []);

  const load = useCallback(async () => {
    if (!salonId) return;
    try {
      const [ov, ci, rv, tq] = await Promise.all([
        ownerFetch<Overview>(`/api/salons/${encodeURIComponent(salonId)}/overview`),
        ownerFetch<{ items: Checkin[] }>(`/api/salons/${encodeURIComponent(salonId)}/checkins`),
        ownerFetch<{ click_count?: number }>(`/api/salons/${encodeURIComponent(salonId)}/reviews`).catch(() => ({ click_count: 0 })),
        ownerFetch<{ enabled: boolean; pending_count: number }>(`/api/salons/${encodeURIComponent(salonId)}/tracking/queue`).catch(() => ({ enabled: false, pending_count: 0 })),
      ]);
      setOverview(ov);
      setRecent(ci.items.slice(0, 5));
      setReviewClicks(rv.click_count || 0);
      setTrackingEnabled(Boolean(tq.enabled));
      setPendingDetailsCount(Number(tq.pending_count || 0));
      setError("");
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = "/login";
        return;
      }
      setError((e as Error).message);
    }
  }, [salonId]);

  useEffect(() => {
    if (!salonId) return;
    void load();
    const id = setInterval(() => void load(), 10000);
    return () => clearInterval(id);
  }, [salonId, load]);

  const isAdminSession =
    typeof window !== "undefined" && new URLSearchParams(window.location.search).get("session") === "admin";
  const q = salonId
    ? `?salonId=${encodeURIComponent(salonId)}${isAdminSession ? "&session=admin" : ""}`
    : "";

  async function logout() {
    await ownerLogout(resolveCurrentSlot(), false);
    window.location.href = "/login";
  }

  return (
    <OwnerShell title="TODAY" brandName={overview?.salon.name} salonId={salonId}>
      <div className="row between" style={{ marginBottom: 10 }}>
        <div>
          <p className="eyebrow">Dashboard</p>
          <h1 className="title" style={{ margin: 0 }}>
            Today
          </h1>
          <p className="muted small" style={{ margin: "4px 0 0" }}>
            {me?.user.email} ({me?.user.role})
          </p>
        </div>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          {me?.user.role === "platform_admin" && (
            <Link href="/salons" className="button secondary">
              All Salons
            </Link>
          )}
          <button type="button" className="button secondary" onClick={logout}>
            Log out
          </button>
        </div>
      </div>

      {me && me.salons.length > 1 && (
        <label>
          Active salon
          <select
            className="field"
            value={salonId}
            onChange={(e) => {
              setSalonId(e.target.value);
              window.history.replaceState({}, "", `/dashboard?salonId=${encodeURIComponent(e.target.value)}`);
            }}
          >
            {me.salons.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name} ({s.timezone})
              </option>
            ))}
          </select>
        </label>
      )}

      {me?.user.needs_email_verification && (
        <p className="toast" role="status" style={{ borderColor: "var(--accent-amber)" }}>
          Please verify your salon email address. Your counter QR keeps working meanwhile.{" "}
          <Link href="/verify-email">Verify email →</Link>
        </p>
      )}

      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}

      {!overview && !error && <LoadingPanel text="Loading today's summary…" />}

      {overview && (
        <>
          <div className="stats">
            <div className="stat-card">
              <b>{overview.members ?? "–"}</b>
              <span>Members</span>
            </div>
            <div className="stat-card">
              <b>{overview.visits ?? "–"}</b>
              <span>Visits (30d)</span>
            </div>
            <div className="stat-card">
              <b>{overview.repeat ?? "–"}</b>
              <span>Repeat</span>
            </div>
            <div className="stat-card">
              <b>{overview.rewards.length}</b>
              <span>Open Rewards</span>
            </div>
          </div>

          <div className="grid-2" style={{ marginBottom: 16 }}>
            <Link href={`/display${q}`} className="button lg">
              Open QR screen
            </Link>
            <Link href={`/feed${q}`} className="button secondary lg">
              Live check-in feed
            </Link>
          </div>
          <div className="grid-2" style={{ marginBottom: 16 }}>
            <Link href={`/rewards${q}`} className="button secondary lg">
              Rewards ({overview.rewards.length})
            </Link>
            <Link href={`/referrals${q}`} className="button secondary lg">
              Referrals
            </Link>
          </div>
          {trackingEnabled && (
            <div style={{ marginBottom: 16 }}>
              <Link
                href={`/reports${q}${pendingDetailsCount > 0 ? "&tab=pending" : "&tab=report"}`}
                className="button secondary lg"
                style={{ width: "100%" }}
              >
                {pendingDetailsCount > 0
                  ? `Pending details (${pendingDetailsCount}) & reports`
                  : "Visits & reports"}
              </Link>
            </div>
          )}
          {reviewClicks > 0 && (
            <p className="muted small" style={{ margin: "-6px 0 12px" }}>
              Google review button clicks: <strong>{reviewClicks}</strong> (clicks only — not verified reviews).
            </p>
          )}

          <section className="panel">
            <div className="row between" style={{ marginBottom: 8 }}>
              <h2 style={{ margin: 0 }}>Recent check-ins</h2>
              <Link href={`/feed${q}`} className="small" style={{ minHeight: 44, display: "inline-flex", alignItems: "center" }}>
                View all →
              </Link>
            </div>
            {recent.length === 0 ? (
              <p className="muted small empty-state">No check-ins yet. Display the rotating QR at reception to begin.</p>
            ) : (
              recent.map((c) => (
                <div className="item" key={c.visit_id}>
                  <div>
                    <strong>{c.customer_name}</strong>{" "}
                    <span className="mono muted small">{c.member_code}</span>
                    <div className="muted small">
                      {formatLocalDateTime(c.stamped_at, overview.salon.timezone)}
                      {c.distance_meters !== null ? ` • ${c.distance_meters} m` : ""}
                    </div>
                  </div>
                  <div className="row" style={{ gap: 6 }}>
                    <span className="pill">{c.loyalty_badge}</span>
                    <span className={c.status === "voided" ? "pill warn" : "pill ok"}>{c.status}</span>
                  </div>
                </div>
              ))
            )}
          </section>
        </>
      )}
    </OwnerShell>
  );
}
