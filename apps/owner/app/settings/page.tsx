"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, ownerFetch, ownerLoginUrl, setTabSessionSlot } from "../../lib/api";
import { COMMON_TIMEZONES, LoadingPanel, OwnerShell } from "../../lib/ui";
import { LocationPicker } from "../../components/LocationPicker";

type MeResponse = {
  user: { id: string; email: string; role: string; salon_id: string | null };
  salons: { id: string; name: string; timezone: string }[];
};

type SettingsData = {
  salon: {
    id: string;
    salon_code?: string;
    name: string;
    address: string;
    email: string;
    email_verified: boolean;
    email_verified_at: string | null;
    kiosk_link_enabled: boolean;
    kiosk_token_created_at: string | null;
    timezone: string;
    cooldown_hours: number;
    latitude: number | null;
    longitude: number | null;
    geofence_radius_meters: number;
    birthday_emails_enabled: boolean;
    winback_emails_enabled: boolean;
    service_reminders_enabled: boolean;
    sms_reminders_enabled: boolean;
    push_reminders_enabled?: boolean;
    monthly_push_limit?: number;
    track_staff_services?: boolean;
    winback_days: number;
    email_from_name: string;
    reply_to_email: string;
    google_review_url?: string;
    google_review_supported?: boolean;
  };
  program: {
    stamps_required: number;
    reward_name: string;
    reward_validity_days: number;
    referral_bonus_stamps: number;
  };
  email_stats: {
    opted_in: number;
    opted_out: number;
    smtp_configured: boolean;
    provider?: string;
    provider_configured?: boolean;
    from_email?: string | null;
    daily_limit?: number;
    sent_today?: number;
    global_marketing_remaining?: number;
    otp_reserved_daily?: number;
  };
  sms_stats?: {
    opted_in: number;
    provider_configured: boolean;
    provider: string;
    daily_limit?: number;
    sent_today?: number;
    global_marketing_remaining?: number;
    otp_reserved_daily?: number;
  };
  push_stats?: {
    provider_configured: boolean;
    monthly_limit: number;
    used_this_month: number;
    opted_in: number;
  };
  staff: { id: string; email: string; full_name: string; role: string; active: boolean }[];
};

export default function SettingsPage() {
  const [me, setMe] = useState<MeResponse | null>(null);
  const [salonId, setSalonId] = useState("");
  const [data, setData] = useState<SettingsData | null>(null);
  const [addressInput, setAddressInput] = useState("");
  const [latInput, setLatInput] = useState("");
  const [lngInput, setLngInput] = useState("");
  const [radiusInput, setRadiusInput] = useState(100);
  const [kioskUrlOnce, setKioskUrlOnce] = useState("");
  const [kioskCopied, setKioskCopied] = useState(false);
  const [serviceStaff, setServiceStaff] = useState<{ id: string; name: string; phone: string; is_active: boolean }[]>([]);
  const [newStaffName, setNewStaffName] = useState("");
  const [newStaffPhone, setNewStaffPhone] = useState("");
  const [editingStaffId, setEditingStaffId] = useState<string | null>(null);
  const [editingStaffName, setEditingStaffName] = useState("");
  const [editingStaffPhone, setEditingStaffPhone] = useState("");
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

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
      const [d, stf] = await Promise.all([
        ownerFetch<SettingsData>(`/api/salons/${encodeURIComponent(salonId)}/settings`),
        ownerFetch<{ items: { id: string; name: string; phone: string; is_active: boolean }[] }>(
          `/api/salons/${encodeURIComponent(salonId)}/service-staff`
        ).catch(() => ({ items: [] })),
      ]);
      setData(d);
      setServiceStaff(stf.items || []);
      setAddressInput(d.salon.address || "");
      setLatInput(d.salon.latitude !== null ? String(d.salon.latitude) : "");
      setLngInput(d.salon.longitude !== null ? String(d.salon.longitude) : "");
      setRadiusInput(d.salon.geofence_radius_meters || 100);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = ownerLoginUrl(window.location.pathname + window.location.search);
        return;
      }
      setNotice({ kind: "error", text: (e as Error).message });
    }
  }, [salonId]);

  useEffect(() => {
    void load();
  }, [load]);

  const isOwner = me && ["owner", "platform_admin"].includes(me.user.role);
  const isAdmin = me?.user.role === "platform_admin";

  async function saveSettings(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    try {
      const nextName = String(f.get("name") || "").trim();
      const res = await ownerFetch<{ ok: boolean; location_detected?: boolean; location_precision?: string | null }>(
        `/api/salons/${encodeURIComponent(salonId)}/settings`,
        {
          method: "PATCH",
          body: {
            name: nextName,
            address: addressInput.trim(),
            ...(latInput.trim() !== "" || lngInput.trim() !== ""
              ? { latitude: latInput.trim() !== "" ? Number(latInput) : null, longitude: lngInput.trim() !== "" ? Number(lngInput) : null }
              : {}),
            timezone: f.get("timezone"),
            cooldown_hours: Number(f.get("cooldown_hours")),
            geofence_radius_meters: Number(f.get("geofence_radius_meters")),
            stamps_required: Number(f.get("stamps_required")),
            reward_name: f.get("reward_name"),
            reward_validity_days: Number(f.get("reward_validity_days")),
            referral_bonus_stamps: Number(f.get("referral_bonus_stamps")),
            birthday_emails_enabled: f.get("birthday_emails_enabled") === "on",
            winback_emails_enabled: f.get("winback_emails_enabled") === "on",
            service_reminders_enabled: f.get("service_reminders_enabled") === "on",
            sms_reminders_enabled: f.get("sms_reminders_enabled") === "on",
            push_reminders_enabled: f.get("push_reminders_enabled") === "on",
            track_staff_services: f.get("track_staff_services") === "on",
            winback_days: Number(f.get("winback_days")),
            email_from_name: f.get("email_from_name"),
            reply_to_email: f.get("reply_to_email"),
            ...(data?.salon.google_review_supported ? { google_review_url: String(f.get("google_review_url") || "").trim() } : {}),
          },
        }
      );
      if (salonId && nextName) {
        try {
          sessionStorage.setItem(`lf_brand_${salonId.replace(/-/g, "").toLowerCase()}`, nextName);
        } catch {}
      }
      const locMsg = res.location_precision === "exact"
        ? " Location updated accurately from address."
        : res.location_precision === "approx"
          ? " Approximate location detected from address."
          : "";
      setNotice({ kind: "ok", text: `Settings saved.${locMsg}` });
      window.dispatchEvent(new Event("lf:tracking-changed"));
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function addStaff(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    try {
      await ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/staff`, {
        body: {
          full_name: f.get("full_name"),
          email: f.get("email"),
          password: f.get("password"),
          role: f.get("role"),
        },
      });
      form.reset();
      setNotice({ kind: "ok", text: "Team member added." });
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function addServiceStaff(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const cleanName = newStaffName.trim();
    if (!cleanName) {
      setNotice({ kind: "error", text: "Enter a name for the service staff member." });
      return;
    }
    try {
      await ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/service-staff`, {
        body: { name: cleanName, phone: newStaffPhone.trim() || undefined },
      });
      setNewStaffName("");
      setNewStaffPhone("");
      setNotice({ kind: "ok", text: `Added ${cleanName} to service staff.` });
      window.dispatchEvent(new Event("lf:tracking-changed"));
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function saveServiceStaffEdit(id: string) {
    const cleanName = editingStaffName.trim();
    if (!cleanName) {
      setNotice({ kind: "error", text: "Staff name cannot be empty." });
      return;
    }
    try {
      await ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/service-staff/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: { name: cleanName, phone: editingStaffPhone.trim() },
      });
      setEditingStaffId(null);
      setNotice({ kind: "ok", text: "Service staff updated." });
      window.dispatchEvent(new Event("lf:tracking-changed"));
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function toggleServiceStaffActive(id: string, nextActive: boolean) {
    try {
      await ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/service-staff/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: { is_active: nextActive },
      });
      setNotice({ kind: "ok", text: nextActive ? "Service staff reactivated." : "Service staff deactivated. Past visits stay intact." });
      window.dispatchEvent(new Event("lf:tracking-changed"));
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function changePassword(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    try {
      await ownerFetch("/api/auth/change-password", {
        body: { current_password: f.get("current_password"), new_password: f.get("new_password") },
      });
      form.reset();
      setNotice({ kind: "ok", text: "Password updated and other sessions revoked." });
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function createSalon(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    try {
      const res = await ownerFetch<{ id: string; name: string }>("/api/admin/salons", {
        body: {
          name: f.get("name"),
          timezone: f.get("timezone"),
          owner_email: f.get("owner_email") || undefined,
          owner_password: f.get("owner_password") || undefined,
        },
      });
      form.reset();
      setNotice({ kind: "ok", text: `Created salon "${res.name}".` });
      const refreshed = await ownerFetch<MeResponse>("/api/auth/me");
      setMe(refreshed);
      setSalonId(res.id);
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function generateKioskLink() {
    setNotice(null);
    setKioskCopied(false);
    try {
      const url = isAdmin
        ? `/api/salons/${encodeURIComponent(salonId)}/kiosk-link`
        : "/api/owner/kiosk-link";
      const res = await ownerFetch<{ kiosk_url: string; kiosk_path: string }>(url, { body: {} });
      const resolved = res.kiosk_path?.startsWith("/")
        ? `${window.location.origin}${res.kiosk_path}`
        : res.kiosk_url;
      setKioskUrlOnce(resolved);
      setNotice({ kind: "ok", text: "New reception kiosk link generated. Copy it now — it is stored hashed and shown only once." });
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function revokeKioskLink() {
    setNotice(null);
    setKioskUrlOnce("");
    try {
      const url = isAdmin
        ? `/api/salons/${encodeURIComponent(salonId)}/kiosk-link`
        : "/api/owner/kiosk-link";
      await ownerFetch(url, { method: "DELETE" });
      setNotice({ kind: "ok", text: "Kiosk link revoked. Any tablet using it must be updated." });
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  return (
    <OwnerShell title="SETTINGS" brandName={data?.salon.name} salonId={salonId}>
      <div className="row between" style={{ gap: 8, flexWrap: "wrap" }}>
        <div>
          <p className="eyebrow">Configuration</p>
          <h1 className="title" style={{ marginTop: 0 }}>
            Salon <em>settings.</em>
          </h1>
        </div>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          {isOwner && (
            <Link href={salonId ? `/upgrade?salonId=${encodeURIComponent(salonId)}` : "/upgrade"} className="button secondary">
              Plan &amp; billing →
            </Link>
          )}
          {isAdmin && (
            <Link href="/salons" className="button secondary">
              ← All Salons
            </Link>
          )}
        </div>
      </div>

      {notice && (
        <p className={`toast ${notice.kind === "error" ? "error" : "ok"}`} role="status">
          {notice.text}
        </p>
      )}
      {!data && !notice && <LoadingPanel text="Loading settings…" />}

      {data && (
        <>
          {!data.salon.email_verified && isOwner && (
            <p className="toast" role="status" style={{ borderColor: "var(--accent-amber)" }}>
              Salon email ({data.salon.email || "not set"}) is not verified yet. Your QR keeps working.{" "}
              <Link href="/verify-email">Verify email →</Link>
            </p>
          )}

          <form className="panel" onSubmit={saveSettings}>
            <h2 style={{ marginTop: 0 }}>Location &amp; check-in rules</h2>
            <label htmlFor="st-name">
              Salon name
              <input id="st-name" className="field" name="name" defaultValue={data.salon.name} key={`n-${data.salon.id}`} required disabled={!isOwner} />
            </label>
            <label htmlFor="st-addr">
              Salon address
              <textarea
                id="st-addr"
                className="field"
                name="address"
                rows={2}
                maxLength={300}
                value={addressInput}
                onChange={(e) => setAddressInput(e.target.value)}
                disabled={!isOwner}
              />
            </label>
            <label htmlFor="st-review">
              Google review link (optional)
              <input
                id="st-review"
                className="field mono"
                name="google_review_url"
                type="url"
                maxLength={500}
                placeholder="https://g.page/r/.../review"
                defaultValue={data.salon.google_review_url || ""}
                key={`grv-${data.salon.id}`}
                disabled={!isOwner || data.salon.google_review_supported === false}
              />
            </label>
            <p className="muted small" style={{ margin: "-8px 0 14px" }}>
              {data.salon.google_review_supported === false
                ? "Google review links are not enabled yet. Contact support to turn them on."
                : "Shown equally to every customer after each visit as a voluntary 'Review us on Google' button. No stamps or rewards are ever given for reviews (Google policy)."}
            </p>
            <p className="muted small" style={{ marginTop: 0 }}>
              {data.salon.salon_code && (
                <>
                  Salon Code: <strong className="mono">{data.salon.salon_code}</strong> •{" "}
                </>
              )}
              Email: <strong>{data.salon.email || "—"}</strong>{" "}
              <span className={data.salon.email_verified ? "pill ok" : "pill warn"}>
                {data.salon.email_verified ? "Verified" : "Unverified"}
              </span>
            </p>
            <label htmlFor="st-tz">
              Timezone
              <input id="st-tz" className="field mono" name="timezone" list="iana-tz-list" defaultValue={data.salon.timezone} key={`tz-${data.salon.id}`} required disabled={!isOwner} />
              <datalist id="iana-tz-list">
                {COMMON_TIMEZONES.map((tz) => (
                  <option key={tz} value={tz} />
                ))}
              </datalist>
            </label>
            <LocationPicker
              latitude={latInput}
              longitude={lngInput}
              radiusMeters={radiusInput}
              disabled={!isOwner}
              onChange={(nextLat, nextLng) => {
                setLatInput(nextLat);
                setLngInput(nextLng);
              }}
              onAddressDetected={(addr) => {
                if (!addressInput.trim()) setAddressInput(addr);
              }}
            />
            <div className="grid-2">
              <label htmlFor="st-rad">
                Radius (meters)
                <input
                  id="st-rad"
                  className="field"
                  name="geofence_radius_meters"
                  type="number"
                  min={10}
                  max={5000}
                  value={radiusInput}
                  onChange={(e) => setRadiusInput(Number(e.target.value) || 100)}
                  disabled={!isOwner}
                />
              </label>
              <label htmlFor="st-cd">
                Cooldown (hours)
                <input id="st-cd" className="field" name="cooldown_hours" type="number" min={0} max={168} defaultValue={data.salon.cooldown_hours} key={`cd-${data.salon.id}`} disabled={!isOwner} />
              </label>
            </div>

            <h3>Reward rules</h3>
            <label htmlFor="st-rn">
              Reward name
              <input id="st-rn" className="field" name="reward_name" defaultValue={data.program.reward_name} key={`rn-${data.salon.id}`} required disabled={!isOwner} />
            </label>
            <div className="grid-2">
              <label htmlFor="st-sr">
                Stamps required
                <input id="st-sr" className="field" name="stamps_required" type="number" min={2} max={50} defaultValue={data.program.stamps_required} key={`sr-${data.salon.id}`} disabled={!isOwner} />
              </label>
              <label htmlFor="st-rv">
                Validity (days)
                <input id="st-rv" className="field" name="reward_validity_days" type="number" min={1} max={365} defaultValue={data.program.reward_validity_days} key={`rv-${data.salon.id}`} disabled={!isOwner} />
              </label>
              <label htmlFor="st-rb">
                Referral bonus
                <input id="st-rb" className="field" name="referral_bonus_stamps" type="number" min={0} max={10} defaultValue={data.program.referral_bonus_stamps} key={`rb-${data.salon.id}`} disabled={!isOwner} />
              </label>
              <label htmlFor="st-wb">
                Win-back (days)
                <input id="st-wb" className="field" name="winback_days" type="number" min={1} max={365} defaultValue={data.salon.winback_days} key={`wb-${data.salon.id}`} disabled={!isOwner} />
              </label>
            </div>

            <h3>Email campaigns</h3>
            <div className="grid-2">
              <label htmlFor="st-ef">
                From name
                <input id="st-ef" className="field" name="email_from_name" defaultValue={data.salon.email_from_name} key={`ef-${data.salon.id}`} disabled={!isOwner} />
              </label>
              <label htmlFor="st-rt">
                Reply-to email
                <input id="st-rt" className="field" name="reply_to_email" type="email" defaultValue={data.salon.reply_to_email} key={`rt-${data.salon.id}`} disabled={!isOwner} />
              </label>
            </div>
            <label className="check">
              <input type="checkbox" name="birthday_emails_enabled" defaultChecked={data.salon.birthday_emails_enabled} key={`be-${data.salon.id}`} disabled={!isOwner} />
              <span>Send birthday greetings in Updates inbox &amp; app notifications</span>
            </label>
            <label className="check">
              <input type="checkbox" name="winback_emails_enabled" defaultChecked={data.salon.winback_emails_enabled} key={`we-${data.salon.id}`} disabled={!isOwner} />
              <span>Send win-back reminders in Updates inbox &amp; app notifications</span>
            </label>
            <label className="check">
              <input type="checkbox" name="service_reminders_enabled" defaultChecked={data.salon.service_reminders_enabled} key={`sr-rem-${data.salon.id}`} disabled={!isOwner} />
              <span>Send haircut &amp; treatment reminders (per service schedule)</span>
            </label>
            <label className="check">
              <input type="checkbox" name="push_reminders_enabled" defaultChecked={data.salon.push_reminders_enabled ?? true} key={`pr-${data.salon.id}`} disabled={!isOwner} />
              <span>Deliver reminders via Web Push to opted-in customers</span>
            </label>
            <label className="check">
              <input type="checkbox" name="sms_reminders_enabled" defaultChecked={data.salon.sms_reminders_enabled} key={`sms-rem-${data.salon.id}`} disabled={!isOwner} />
              <span>Also send reminders by SMS (optional)</span>
            </label>
            <h3 style={{ marginTop: 18 }}>Optional visit tracking</h3>
            <label className="check">
              <input
                type="checkbox"
                name="track_staff_services"
                defaultChecked={Boolean(data.salon.track_staff_services)}
                key={`tss-${data.salon.id}`}
                disabled={!isOwner}
              />
              <span>Track staff and services after scans (optional, stamps stay automatic, locked once saved)</span>
            </label>
            <p className="muted small" style={{ margin: "10px 0 6px" }}>
              Email is reserved for one-time sign-in codes only ({data.email_stats.provider || "none"}{" "}
              {data.email_stats.provider_configured ? "ready" : "not set"}).
            </p>
            {data.push_stats && (
              <div className="row between muted small" style={{ margin: "0 0 6px", flexWrap: "wrap", gap: 6 }}>
                <span>
                  Push opt-in: {data.push_stats.opted_in} · {data.push_stats.provider_configured ? "Push ready" : "Push not set"}
                </span>
                <span>
                  Monthly push limit: {data.push_stats.used_this_month}/{data.push_stats.monthly_limit} accepted by push service
                </span>
              </div>
            )}
            {data.sms_stats && (
              <div style={{ margin: "0 0 14px" }}>
                <div className="row between muted small">
                  <span>SMS opt-in: {data.sms_stats.opted_in}</span>
                  <span>SMS: {data.sms_stats.provider_configured ? data.sms_stats.provider : "not set"}</span>
                </div>
                {data.sms_stats.daily_limit !== undefined && (
                  <div className="row between muted small" style={{ marginTop: 4 }}>
                    <span>
                      SMS sent today: {data.sms_stats.sent_today ?? 0}/{data.sms_stats.daily_limit}
                    </span>
                    <span>
                      Shared SMS left: {data.sms_stats.global_marketing_remaining ?? 0} ({data.sms_stats.otp_reserved_daily ?? 0} OTP reserved)
                    </span>
                  </div>
                )}
                <p className="muted small" style={{ margin: "4px 0 0" }}>
                  Daily email and SMS quotas are set per salon by the platform host.
                </p>
                {!data.sms_stats.provider_configured && (
                  <p className="small" style={{ color: "var(--danger-text)", margin: "4px 0 0" }}>
                    SMS reminders are not set up yet. Contact support to connect an SMS sender.
                  </p>
                )}
              </div>
            )}
            {isOwner && <button className="button lg">Save settings</button>}
          </form>

          <section className="panel">
            <h2 style={{ marginTop: 0 }}>Reception tablet kiosk link</h2>
            <p className="muted small" style={{ marginTop: 0 }}>
              Open your rotating QR on a reception tablet without logging in. This link can only view this salon&apos;s QR and is stored hashed.
            </p>
            <p className="small" style={{ margin: "0 0 10px" }}>
              Status:{" "}
              <span className={data.salon.kiosk_link_enabled ? "pill ok" : "pill"}>
                {data.salon.kiosk_link_enabled ? "Active" : "Not generated"}
              </span>
            </p>
            {kioskUrlOnce && (
              <div className="panel" style={{ borderColor: "var(--accent-amber)", marginBottom: 12 }}>
                <strong className="small">Copy this link now (shown once):</strong>
                <p className="mono small" style={{ wordBreak: "break-all" }}>
                  {kioskUrlOnce}
                </p>
                <div className="grid-2">
                  <button
                    type="button"
                    className="button secondary"
                    onClick={() => {
                      navigator.clipboard?.writeText(kioskUrlOnce).then(() => setKioskCopied(true)).catch(() => {});
                    }}
                  >
                    {kioskCopied ? "Copied!" : "Copy link"}
                  </button>
                  <a href={kioskUrlOnce} className="button" target="_blank" rel="noreferrer">
                    Open kiosk
                  </a>
                </div>
              </div>
            )}
            {isOwner && (
              <div className="grid-2">
                <button type="button" className="button lg" onClick={() => void generateKioskLink()}>
                  {data.salon.kiosk_link_enabled ? "Regenerate link" : "Generate kiosk link"}
                </button>
                {data.salon.kiosk_link_enabled && (
                  <button type="button" className="button danger lg" onClick={() => void revokeKioskLink()}>
                    Revoke link
                  </button>
                )}
              </div>
            )}
          </section>

          <section className="panel">
            <div className="row between" style={{ gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 6 }}>
              <h2 style={{ margin: 0 }}>Service staff (no login)</h2>
              <Link href={`/reports?salonId=${encodeURIComponent(salonId)}`} className="small">
                Visits &amp; reports →
              </Link>
            </div>
            <p className="muted small" style={{ marginTop: 0 }}>
              Stylists and staff shown when recording optional visit details. No email or password needed. Solo owner? Just add yourself — you will be preselected automatically.
            </p>
            {serviceStaff.length === 0 && (
              <p className="muted small" style={{ margin: "0 0 10px" }}>
                No service staff added yet.
              </p>
            )}
            {serviceStaff.map((s) => (
              <div className="item" key={s.id} style={{ flexDirection: "column", alignItems: "stretch", gap: 8 }}>
                {editingStaffId === s.id ? (
                  <div style={{ display: "grid", gap: 8 }}>
                    <input
                      className="field"
                      value={editingStaffName}
                      onChange={(e) => setEditingStaffName(e.target.value)}
                      placeholder="Staff name"
                      maxLength={120}
                    />
                    <input
                      className="field"
                      value={editingStaffPhone}
                      onChange={(e) => setEditingStaffPhone(e.target.value)}
                      placeholder="Phone (optional)"
                      maxLength={32}
                    />
                    <div className="grid-2" style={{ gap: 8 }}>
                      <button type="button" className="button" onClick={() => void saveServiceStaffEdit(s.id)}>
                        Save
                      </button>
                      <button type="button" className="button secondary" onClick={() => setEditingStaffId(null)}>
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="row between" style={{ gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                    <div>
                      <strong>{s.name}</strong>
                      <div className="muted small">
                        {s.phone || "No phone"} {!s.is_active && "• Inactive"}
                      </div>
                    </div>
                    {isOwner && (
                      <div className="row" style={{ gap: 6 }}>
                        <button
                          type="button"
                          className="button secondary"
                          style={{ minHeight: 36, padding: "6px 10px", fontSize: 11 }}
                          onClick={() => {
                            setEditingStaffId(s.id);
                            setEditingStaffName(s.name);
                            setEditingStaffPhone(s.phone || "");
                          }}
                        >
                          Rename
                        </button>
                        <button
                          type="button"
                          className={s.is_active ? "button danger" : "button secondary"}
                          style={{ minHeight: 36, padding: "6px 10px", fontSize: 11 }}
                          onClick={() => void toggleServiceStaffActive(s.id, !s.is_active)}
                        >
                          {s.is_active ? "Deactivate" : "Reactivate"}
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </div>
            ))}
            {isOwner && (
              <form
                onSubmit={addServiceStaff}
                style={{ marginTop: 14, paddingTop: 12, borderTop: "1px solid var(--border-hairline)" }}
              >
                <h3 style={{ marginTop: 0 }}>Add service staff</h3>
                <label htmlFor="ss-name">
                  Name (required)
                  <input
                    id="ss-name"
                    className="field"
                    value={newStaffName}
                    onChange={(e) => setNewStaffName(e.target.value)}
                    required
                    maxLength={120}
                    placeholder="e.g. Priya"
                  />
                </label>
                <label htmlFor="ss-phone">
                  Phone (optional)
                  <input
                    id="ss-phone"
                    className="field"
                    value={newStaffPhone}
                    onChange={(e) => setNewStaffPhone(e.target.value)}
                    maxLength={32}
                    placeholder="Optional"
                  />
                </label>
                <button className="button lg">Add service staff</button>
              </form>
            )}
          </section>

          <section className="panel">
            <h2 style={{ marginTop: 0 }}>Team members (login accounts)</h2>
            {data.staff.map((m) => (
              <div className="item" key={m.id}>
                <div>
                  <strong>{m.email}</strong>
                  <div className="muted small">
                    {m.role} {!m.active && "• deactivated"}
                  </div>
                </div>
                {isOwner && m.active && (m.role !== "owner" || isAdmin) && m.id !== me?.user.id && (
                  <button
                    type="button"
                    className="button danger"
                    onClick={() =>
                      ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/staff/${m.id}/deactivate`, { body: {} })
                        .then(() => {
                          setNotice({ kind: "ok", text: `Deactivated ${m.email}` });
                          return load();
                        })
                        .catch((err) => setNotice({ kind: "error", text: (err as Error).message }))
                    }
                  >
                    Deactivate
                  </button>
                )}
              </div>
            ))}
            {isOwner && (
              <form onSubmit={addStaff} style={{ marginTop: 18, paddingTop: 14, borderTop: "1px solid var(--border-hairline)" }}>
                <h3 style={{ marginTop: 0 }}>Add team member</h3>
                <label>
                  Full name
                  <input className="field" name="full_name" />
                </label>
                <label>
                  Email
                  <input className="field" name="email" type="email" required />
                </label>
                <label>
                  Temporary password (10+ chars)
                  <input className="field" name="password" type="password" minLength={10} required />
                </label>
                <label>
                  Role
                  <select className="field" name="role">
                    <option value="staff">Staff</option>
                    <option value="manager">Manager</option>
                    {isAdmin && <option value="owner">Owner</option>}
                  </select>
                </label>
                <button className="button lg">Add team member</button>
              </form>
            )}
          </section>

          <form className="panel" onSubmit={changePassword}>
            <h2 style={{ marginTop: 0 }}>Change my password</h2>
            <label htmlFor="pw-cur">
              Current password
              <input id="pw-cur" className="field" name="current_password" type="password" required />
            </label>
            <label htmlFor="pw-new">
              New password (10+ chars)
              <input id="pw-new" className="field" name="new_password" type="password" minLength={10} required />
            </label>
            <button className="button secondary lg">Update password</button>
          </form>

          {isAdmin && (
            <form className="panel" onSubmit={createSalon}>
              <h2 style={{ marginTop: 0 }}>Add a salon</h2>
              <label htmlFor="ad-name">
                Salon name
                <input id="ad-name" className="field" name="name" required />
              </label>
              <label htmlFor="ad-tz">
                Timezone
                <input id="ad-tz" className="field mono" name="timezone" list="iana-tz-list" defaultValue="Asia/Kolkata" required />
              </label>
              <label htmlFor="ad-email">
                Owner email (optional)
                <input id="ad-email" className="field" name="owner_email" type="email" />
              </label>
              <label htmlFor="ad-pass">
                Owner password (optional, 10+ chars)
                <input id="ad-pass" className="field" name="owner_password" type="password" minLength={10} />
              </label>
              <button className="button lg">Create salon</button>
            </form>
          )}
        </>
      )}
    </OwnerShell>
  );
}
