"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { API, ApiError, ownerFetch, ownerLogout, setTabSessionSlot } from "../../lib/api";
import { COMMON_TIMEZONES, LoadingPanel, OwnerShell } from "../../lib/ui";

type MeResponse = {
  user: { id: string; email: string; role: string; salon_id: string | null };
  salons: { id: string; name: string; timezone: string }[];
};

type AdminSalon = {
  id: string;
  salon_code?: string;
  name: string;
  timezone: string;
  is_active: boolean;
  cooldown_hours: number;
  members: number;
  staff_count: number;
  created_at: string;
};

export default function AdminSalonsPage() {
  const [me, setMe] = useState<MeResponse | null>(null);
  const [salons, setSalons] = useState<AdminSalon[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [togglingId, setTogglingId] = useState("");
  const [address, setAddress] = useState("");
  const [csvMeta, setCsvMeta] = useState<{ filename: string; row_count: number; updated_at: string | null } | null>(null);
  const [csvBusy, setCsvBusy] = useState(false);
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  const loadCsvMeta = useCallback(async (refresh = false) => {
    try {
      const qs = refresh ? "?format=json&refresh=1" : "?format=json";
      const meta = await ownerFetch<{ filename: string; row_count: number; updated_at: string | null }>(
        `/api/admin/salons/registry-csv${qs}`,
        { sessionSlot: "admin" }
      );
      setCsvMeta(meta);
    } catch {}
  }, []);

  const load = useCallback(async () => {
    try {
      const res = await ownerFetch<{ items: AdminSalon[] }>("/api/admin/salons", { sessionSlot: "admin" });
      setSalons(res.items || []);
      void loadCsvMeta(false);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = "/login?next=/salons";
        return;
      }
      setNotice({ kind: "error", text: (e as Error).message });
    } finally {
      setLoading(false);
    }
  }, [loadCsvMeta]);

  async function downloadCsv(refresh = false) {
    setCsvBusy(true);
    setNotice(null);
    try {
      const qs = refresh ? "?refresh=1" : "";
      const res = await fetch(`${API}/api/admin/salons/registry-csv${qs}`, {
        credentials: "include",
        headers: { "X-Salon-Session": "admin" },
      });
      if (!res.ok) {
        throw new Error(`Could not download CSV (HTTP ${res.status})`);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "registered_salons.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      await loadCsvMeta(false);
      setNotice({ kind: "ok", text: "Downloaded registered_salons.csv from database." });
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    } finally {
      setCsvBusy(false);
    }
  }

  useEffect(() => {
    setTabSessionSlot("admin");
    ownerFetch<MeResponse>("/api/auth/me", { sessionSlot: "admin" })
      .then((res) => {
        if (res.user.role !== "platform_admin") {
          window.location.href = res.user.salon_id
            ? `/dashboard?salonId=${encodeURIComponent(res.user.salon_id)}`
            : "/dashboard";
          return;
        }
        setMe(res);
        void load();
      })
      .catch(() => {
        window.location.href = "/login?next=/salons";
      });
  }, [load]);

  async function createSalon(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setNotice(null);
    const form = e.currentTarget;
    const f = new FormData(form);
    const payload: Record<string, unknown> = {
      name: String(f.get("name") || "").trim(),
      timezone: String(f.get("timezone") || "Asia/Kolkata").trim(),
      stamps_required: Number(f.get("stamps_required") || 8),
      reward_name: String(f.get("reward_name") || "Free service").trim(),
    };
    const addrVal = address.trim();
    const emailVal = String(f.get("email") || "").trim();
    const ownerEmail = String(f.get("owner_email") || "").trim();
    const ownerPass = String(f.get("owner_password") || "");
    if (addrVal) payload.address = addrVal;
    if (emailVal) payload.email = emailVal;
    if (ownerEmail) payload.owner_email = ownerEmail;
    if (ownerPass) payload.owner_password = ownerPass;
    try {
      const res = await ownerFetch<{ id: string; salon_code?: string; name: string; location_detected?: boolean }>("/api/admin/salons", {
        sessionSlot: "admin",
        body: payload,
      });
      form.reset();
      setAddress("");
      setNotice({
        kind: "ok",
        text: `Added "${res.name}"${res.salon_code ? ` (${res.salon_code})` : ""}. ${res.location_detected ? "Location detected from address. " : ""}Saved to your salon list.`,
      });
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function toggleActive(salon: AdminSalon) {
    setTogglingId(salon.id);
    setNotice(null);
    try {
      await ownerFetch(`/api/admin/salons/${encodeURIComponent(salon.id)}`, {
        method: "PATCH",
        sessionSlot: "admin",
        body: { is_active: !salon.is_active },
      });
      setNotice({
        kind: "ok",
        text: `${salon.name} is now ${!salon.is_active ? "active" : "paused"}.`,
      });
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    } finally {
      setTogglingId("");
    }
  }

  async function logout() {
    await ownerLogout("admin", false);
    window.location.href = "/login";
  }

  async function logoutAll() {
    await ownerLogout(undefined, true);
    window.location.href = "/login";
  }

  const activeCount = salons.filter((s) => s.is_active).length;
  const totalMembers = salons.reduce((sum, s) => sum + (s.members || 0), 0);
  const totalStaff = salons.reduce((sum, s) => sum + (s.staff_count || 0), 0);

  return (
    <OwnerShell title="ALL SALONS" showNav={false} wide>
      <div className="row between" style={{ marginBottom: 12, gap: 10, flexWrap: "wrap" }}>
        <div>
          <p className="eyebrow">Platform Admin</p>
          <h1 className="title" style={{ margin: 0 }}>
            Multi-salon <em>directory.</em>
          </h1>
          {me && (
            <p className="muted small" style={{ margin: "4px 0 0" }}>
              Signed in as <strong>{me.user.email}</strong> (admin)
            </p>
          )}
        </div>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <Link href="/login?add=1" className="button secondary">
            + Add salon
          </Link>
          <button type="button" className="button secondary" onClick={logout}>
            Log out
          </button>
          <button type="button" className="button danger" onClick={logoutAll}>
            Log out all
          </button>
        </div>
      </div>

      {notice && (
        <p className={`toast ${notice.kind === "error" ? "error" : "ok"}`} role="status">
          {notice.text}
        </p>
      )}

      <div className="stats">
        <div className="stat-card">
          <b>{salons.length}</b>
          <span>Total Salons</span>
        </div>
        <div className="stat-card">
          <b>{activeCount}</b>
          <span>Active</span>
        </div>
        <div className="stat-card">
          <b>{totalMembers}</b>
          <span>Members</span>
        </div>
        <div className="stat-card">
          <b>{totalStaff}</b>
          <span>Staff Logins</span>
        </div>
      </div>

      <div className="panel" style={{ marginBottom: 16 }}>
        <div className="row between" style={{ gap: 10, flexWrap: "wrap", alignItems: "center" }}>
          <div>
            <strong style={{ fontSize: 14 }}>Registered Salons CSV (Database)</strong>
            <p className="muted small" style={{ margin: "2px 0 0" }}>
              {csvMeta
                ? `${csvMeta.row_count} ${csvMeta.row_count === 1 ? "salon" : "salons"} saved (${csvMeta.filename})${csvMeta.updated_at ? ` · Updated ${new Date(csvMeta.updated_at).toLocaleString()}` : ""}.`
                : "Host-only CSV snapshot stored securely in the database. Auto-updates on every salon registration and edit."}
            </p>
          </div>
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            <button type="button" className="button" disabled={csvBusy} onClick={() => void downloadCsv(true)}>
              {csvBusy ? "Preparing…" : "Download Salons CSV"}
            </button>
          </div>
        </div>
      </div>

      {loading && <LoadingPanel text="Loading salons…" />}

      {!loading && salons.length === 0 && (
        <section className="panel empty-state">
          <p style={{ marginTop: 0 }}>No salons created yet.</p>
          <p className="muted small" style={{ marginBottom: 0 }}>
            Use the form below to onboard your first salon, or let salon owners self-register on{" "}
            <Link href="/signup">/signup</Link>.
          </p>
        </section>
      )}

      {!loading && salons.length > 0 && (
        <div className="grid-cards" style={{ marginBottom: 18 }}>
          {salons.map((s) => {
            const q = `?salonId=${encodeURIComponent(s.id)}&session=admin`;
            return (
              <section className="panel" key={s.id} style={{ margin: 0 }}>
                <div className="row between" style={{ gap: 8, marginBottom: 6 }}>
                  <strong style={{ fontSize: 18 }}>{s.name}</strong>
                  <span className={s.is_active ? "pill ok" : "pill"}>
                    {s.is_active ? "Active" : "Paused"}
                  </span>
                </div>
                <p className="mono muted small" style={{ margin: "0 0 8px" }}>
                  {s.salon_code || s.id.slice(0, 8)} · {s.timezone}
                </p>
                <p className="small" style={{ margin: "0 0 12px" }}>
                  <strong>{s.members}</strong> members · <strong>{s.staff_count}</strong> staff logins
                </p>
                <div className="row" style={{ gap: 6, flexWrap: "wrap", marginBottom: 10 }}>
                  <Link href={`/dashboard${q}`} className="button">
                    Dashboard
                  </Link>
                  <Link href={`/display${q}`} className="button secondary">
                    QR
                  </Link>
                  <Link href={`/customers${q}`} className="button secondary">
                    Customers
                  </Link>
                  <Link href={`/services${q}`} className="button secondary">
                    Menu
                  </Link>
                  <Link href={`/settings${q}`} className="button secondary">
                    Settings
                  </Link>
                </div>
                <button
                  type="button"
                  className={s.is_active ? "button danger" : "button secondary"}
                  disabled={togglingId === s.id}
                  onClick={() => void toggleActive(s)}
                >
                  {togglingId === s.id ? "Updating…" : s.is_active ? "Pause salon" : "Activate salon"}
                </button>
              </section>
            );
          })}
        </div>
      )}

      <form className="panel" onSubmit={createSalon}>
        <h2 style={{ marginTop: 0 }}>Add a new salon</h2>
        <p className="muted small" style={{ marginTop: 0 }}>
          Each salon gets its own QR, menu, customer list, and owner login.
        </p>
        <label htmlFor="ps-name">
          Salon name
          <input id="ps-name" className="field" name="name" maxLength={160} required placeholder="Your salon name" />
        </label>
        <label htmlFor="ps-address">
          Salon address (optional)
          <textarea
            id="ps-address"
            className="field"
            name="address"
            rows={2}
            maxLength={300}
            value={address}
            onChange={(e) => setAddress(e.target.value)}
            placeholder="Street address, area, city"
          />
        </label>
        <p className="muted small" style={{ marginTop: -8, marginBottom: 14 }}>
          Location is detected automatically from the salon address.
        </p>
        <div className="grid-2">
          <label htmlFor="ps-tz">
            Timezone
            <input id="ps-tz" className="field mono" name="timezone" list="admin-tz-list" defaultValue="Asia/Kolkata" required />
            <datalist id="admin-tz-list">
              {COMMON_TIMEZONES.map((tz) => (
                <option key={tz} value={tz} />
              ))}
            </datalist>
          </label>
          <label htmlFor="ps-email">
            Salon contact / Reply-To email (optional)
            <input id="ps-email" className="field" name="email" type="email" placeholder="hello@salon.com" />
          </label>
        </div>
        <div className="grid-2">
          <label htmlFor="ps-stamps">
            Stamps required for reward
            <input id="ps-stamps" className="field" name="stamps_required" type="number" min={1} max={50} defaultValue={8} required />
          </label>
          <label htmlFor="ps-reward">
            Reward name
            <input id="ps-reward" className="field" name="reward_name" maxLength={160} defaultValue="Free service" required />
          </label>
        </div>
        <div className="grid-2">
          <label htmlFor="ps-owner-email">
            Owner login email (optional)
            <input id="ps-owner-email" className="field" name="owner_email" type="email" placeholder="owner@salon.com" />
          </label>
          <label htmlFor="ps-owner-pass">
            Owner temporary password (10+ chars)
            <input id="ps-owner-pass" className="field" name="owner_password" type="password" minLength={10} />
          </label>
        </div>
        <button className="button lg" disabled={busy}>
          {busy ? "Creating salon…" : "Create salon"}
        </button>
      </form>
    </OwnerShell>
  );
}
