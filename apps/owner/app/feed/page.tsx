"use client";
import { useCallback, useEffect, useState } from "react";
import { ApiError, generateIdempotencyKey, ownerFetch, ownerLoginUrl, setTabSessionSlot } from "../../lib/api";
import { ServiceStaffItem, TrackingServiceOption, VisitServiceLine, formatMoneyMinor } from "../../lib/tracking";
import { LoadingPanel, OwnerShell, formatLocalDateTime } from "../../lib/ui";
import { VisitDetailsPicker } from "../../components/VisitDetailsPicker";
import Link from "next/link";

type MeResponse = {
  user: { role: string; salon_id: string | null };
  salons: { id: string; name: string }[];
};

type Checkin = {
  visit_id: string;
  customer_name: string;
  member_code: string;
  loyalty_badge: string;
  stamps_balance: number;
  lifetime_stamps: number;
  status: "stamped" | "voided";
  distance_meters: number | null;
  accuracy_meters: number | null;
  stamped_at: string;
  void_reason: string | null;
  rewards_unlocked: { id: string; reward_name: string; redemption_code: string; status: string }[];
  triggered_referral: boolean;
  service_id: string | null;
  service_name: string | null;
  tracking_enabled_at_visit?: boolean;
  details_status?: "not_tracked" | "pending" | "saved" | "skipped";
  details_locked?: boolean;
  seconds_remaining?: number;
  is_timed_out?: boolean;
  services?: VisitServiceLine[];
  listed_value_minor?: number;
};

type ServiceOption = { id: string; name: string; reminder_days: number | null };

export default function FeedPage() {
  const [me, setMe] = useState<MeResponse | null>(null);
  const [salonId, setSalonId] = useState("");
  const [items, setItems] = useState<Checkin[] | null>(null);
  const [services, setServices] = useState<ServiceOption[]>([]);
  const [trackingEnabled, setTrackingEnabled] = useState(false);
  const [trackingServices, setTrackingServices] = useState<TrackingServiceOption[]>([]);
  const [serviceStaff, setServiceStaff] = useState<ServiceStaffItem[]>([]);
  const [enterTarget, setEnterTarget] = useState<Checkin | null>(null);
  const [tz, setTz] = useState<string | undefined>();
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [voidTarget, setVoidTarget] = useState<Checkin | null>(null);
  const [voidReason, setVoidReason] = useState("");
  const [busy, setBusy] = useState(false);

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
      const [res, svcRes, tqRes] = await Promise.all([
        ownerFetch<{ timezone: string; track_staff_services?: boolean; items: Checkin[] }>(
          `/api/salons/${encodeURIComponent(salonId)}/checkins`
        ),
        ownerFetch<{ services: ServiceOption[] }>(`/api/salons/${encodeURIComponent(salonId)}/services`).catch(() => ({
          services: [],
        })),
        ownerFetch<{ enabled: boolean; service_staff: ServiceStaffItem[]; services: TrackingServiceOption[] }>(
          `/api/salons/${encodeURIComponent(salonId)}/tracking/queue`
        ).catch(() => ({ enabled: false, service_staff: [], services: [] })),
      ]);
      setTz(res.timezone);
      setItems(res.items);
      setServices(svcRes.services);
      setTrackingEnabled(Boolean(res.track_staff_services ?? tqRes.enabled));
      setServiceStaff(tqRes.service_staff || []);
      setTrackingServices(tqRes.services || []);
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
    const id = setInterval(() => void load(), 6000);
    return () => clearInterval(id);
  }, [salonId, load]);

  const canVoid = me && ["owner", "platform_admin"].includes(me.user.role);

  async function confirmVoid(e: React.FormEvent) {
    e.preventDefault();
    if (!voidTarget) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await ownerFetch<{ voided_rewards: unknown[]; revoked_badges: string[]; referral_reversed: boolean }>(
        `/api/salons/${encodeURIComponent(salonId)}/checkins/${voidTarget.visit_id}/void`,
        { idempotencyKey: generateIdempotencyKey(), body: { reason: voidReason } }
      );
      const parts = [`Voided stamp for ${voidTarget.member_code}`];
      if (res.voided_rewards.length) parts.push(`reversed ${res.voided_rewards.length} reward(s)`);
      if (res.revoked_badges.length) parts.push(`revoked badge(s): ${res.revoked_badges.join(", ")}`);
      if (res.referral_reversed) parts.push("referral bonus reversed");
      setNotice(parts.join(" • "));
      setVoidTarget(null);
      setVoidReason("");
      await load();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <OwnerShell title="FEED" salonId={salonId}>
      <div className="row between" style={{ marginBottom: 12 }}>
        <div>
          <p className="eyebrow">Live Scans</p>
          <h1 className="title" style={{ margin: 0 }}>
            Check-in <em>feed.</em>
          </h1>
        </div>
        <div className="row" style={{ gap: 8 }}>
          {trackingEnabled && (
            <Link href={`/reports?salonId=${encodeURIComponent(salonId)}`} className="button secondary">
              Reports
            </Link>
          )}
          <button type="button" className="button secondary" onClick={() => void load()}>
            Refresh
          </button>
        </div>
      </div>

      {notice && (
        <p className="toast ok" role="status">
          {notice}
        </p>
      )}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {!items && !error && <LoadingPanel text="Loading check-in feed…" />}
      {items && items.length === 0 && (
        <section className="panel empty-state">
          <p className="muted">No scans recorded yet.</p>
        </section>
      )}

      <div className="grid-cards">
        {items?.map((v) => (
          <article
            key={v.visit_id}
            className="panel"
            style={{
              margin: 0,
              borderColor: v.status === "voided" ? "var(--danger-border)" : "var(--border-hairline)",
            }}
          >
            <div className="row between" style={{ marginBottom: 6 }}>
              <div>
                <strong style={{ fontSize: 17 }}>{v.customer_name}</strong>
                <div className="mono muted small">{v.member_code}</div>
              </div>
              <span className={v.status === "voided" ? "pill warn" : "pill ok"}>{v.status}</span>
            </div>
            <div className="row" style={{ gap: 6, marginBottom: 8 }}>
              <span className="pill">{v.loyalty_badge}</span>
              <span className="pill">{v.stamps_balance} stamps</span>
              {v.distance_meters !== null && <span className="pill">{v.distance_meters} m</span>}
              {v.triggered_referral && <span className="pill ok">Referral</span>}
            </div>
            <p className="muted small" style={{ margin: 0 }}>
              {formatLocalDateTime(v.stamped_at, tz)}
            </p>
            {v.details_locked && v.services && v.services.length > 0 ? (
              <div style={{ marginTop: 10, borderTop: "1px solid var(--border-hairline)", paddingTop: 8 }}>
                <div className="row between" style={{ marginBottom: 4 }}>
                  <span className="pill ok" style={{ fontSize: 10 }}>
                    Locked
                  </span>
                  <strong className="small">
                    {formatMoneyMinor(v.listed_value_minor || 0, v.services[0]?.currency || "INR")}
                  </strong>
                </div>
                {v.services.map((line) => (
                  <div key={line.id} className="muted small">
                    {line.service_name} — {line.staff_name} ({formatMoneyMinor(line.price_minor, line.currency)})
                  </div>
                ))}
              </div>
            ) : trackingEnabled && v.status === "stamped" ? (
              <div style={{ marginTop: 10 }}>
                <button
                  type="button"
                  className="button secondary lg"
                  style={{ width: "100%" }}
                  onClick={() => {
                    setNotice("");
                    setEnterTarget(v);
                  }}
                >
                  {v.details_status === "skipped" || v.is_timed_out
                    ? "Enter details (Pending)"
                    : "Enter staff & services"}
                </button>
              </div>
            ) : (
              v.status === "stamped" && services.length > 0 && (
                <label style={{ margin: "10px 0 0" }}>
                  Service (for reminder timing)
                  <select
                    className="field"
                    style={{ marginTop: 4 }}
                    value={v.service_id ?? ""}
                    onChange={(e) => {
                      const nextSvc = e.target.value || null;
                      void ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/checkins/${v.visit_id}/service`, {
                        method: "PATCH",
                        body: { service_id: nextSvc },
                      })
                        .then(() => {
                          setNotice("Service tagged for reminder schedule.");
                          return load();
                        })
                        .catch((err) => setError((err as Error).message));
                    }}
                  >
                    <option value="">Untagged (default haircut)</option>
                    {services.map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.name}
                        {s.reminder_days ? ` (${s.reminder_days}d)` : ""}
                      </option>
                    ))}
                  </select>
                </label>
              )
            )}
            {v.void_reason && (
              <p className="small" style={{ color: "var(--danger-text)", margin: "6px 0 0" }}>
                Void reason: {v.void_reason}
              </p>
            )}
            {canVoid && v.status === "stamped" && (
              <div style={{ marginTop: 12 }}>
                <button
                  type="button"
                  className="button danger lg"
                  onClick={() => {
                    setVoidReason("");
                    setVoidTarget(v);
                  }}
                >
                  Void stamp
                </button>
              </div>
            )}
          </article>
        ))}
      </div>

      {voidTarget && (
        <div className="modal-backdrop">
          <form className="modal" onSubmit={confirmVoid}>
            <p className="eyebrow">Audit Action</p>
            <h2 style={{ marginTop: 0 }}>Void stamp for {voidTarget.customer_name}?</h2>
            <p className="muted small">Reverses dependent rewards, badges, and referral bonus, and writes an audit log.</p>
            <label htmlFor="v-reason">
              Reason (required)
              <input
                id="v-reason"
                className="field"
                value={voidReason}
                onChange={(e) => setVoidReason(e.target.value)}
                required
                placeholder="e.g. Accidental scan"
              />
            </label>
            <div className="grid-2">
              <button className="button danger" disabled={busy}>
                {busy ? "Voiding…" : "Confirm void"}
              </button>
              <button type="button" className="button secondary" onClick={() => setVoidTarget(null)}>
                Cancel
              </button>
            </div>
          </form>
        </div>
      )}
      {enterTarget && (
        <div className="modal-backdrop" role="dialog" aria-modal="true">
          <div className="modal" style={{ maxHeight: "90vh", overflowY: "auto", width: "min(440px, 100%)" }}>
            <div className="row between" style={{ alignItems: "center", marginBottom: 4 }}>
              <span className="eyebrow" style={{ margin: 0 }}>
                Enter visit details
              </span>
              <button
                type="button"
                className="button secondary"
                style={{ minHeight: 32, padding: "4px 10px", fontSize: 11 }}
                onClick={() => setEnterTarget(null)}
              >
                Close
              </button>
            </div>
            <h2 style={{ margin: "0 0 2px" }}>{enterTarget.customer_name}</h2>
            <p className="muted small" style={{ margin: "0 0 12px" }}>
              Scanned {formatLocalDateTime(enterTarget.stamped_at, tz)}
            </p>
            <VisitDetailsPicker
              salonId={salonId}
              visitId={enterTarget.visit_id}
              services={trackingServices}
              staffList={serviceStaff}
              allowSkip={enterTarget.details_status === "pending"}
              onClose={() => setEnterTarget(null)}
              onSaved={() => {
                setEnterTarget(null);
                setNotice("Visit details saved and locked.");
                void load();
              }}
              onSkipped={() => {
                setEnterTarget(null);
                setNotice("Moved to Pending details.");
                void load();
              }}
              onLocked={(msg) => {
                setEnterTarget(null);
                setNotice(msg);
                void load();
              }}
            />
          </div>
        </div>
      )}
    </OwnerShell>
  );
}
