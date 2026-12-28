"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ownerFetch, setTabSessionSlot } from "../../lib/api";
import { COMMON_TIMEZONES, OwnerShell } from "../../lib/ui";
import { LocationPicker } from "../../components/LocationPicker";

export default function SignupPage() {
  const [allowed, setAllowed] = useState<boolean | null>(null);
  const [configError, setConfigError] = useState("");
  const [address, setAddress] = useState("");
  const [latInput, setLatInput] = useState("");
  const [lngInput, setLngInput] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const loadConfig = useCallback(() => {
    setConfigError("");
    setAllowed(null);
    ownerFetch<{ public_signup_enabled: boolean }>("/api/auth/config", { skipRefresh: true })
      .then((c) => setAllowed(Boolean(c.public_signup_enabled)))
      .catch(() => setConfigError("Cannot reach the server right now. Please try again in a moment."));
  }, []);

  useEffect(() => {
    loadConfig();
  }, [loadConfig]);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const f = new FormData(e.currentTarget);
    const salonName = String(f.get("salon_name") || "").trim();
    try {
      const res = await ownerFetch<{ salon_id: string | null; salon_name?: string; session_slot?: string }>("/api/auth/register", {
        skipRefresh: true,
        body: {
          salon_name: salonName,
          address: address.trim(),
          latitude: latInput.trim() !== "" ? Number(latInput) : undefined,
          longitude: lngInput.trim() !== "" ? Number(lngInput) : undefined,
          full_name: f.get("full_name"),
          timezone: f.get("timezone"),
          email: f.get("email"),
          password: f.get("password"),
        },
      });
      setTabSessionSlot(res.session_slot || res.salon_id || "");
      const registeredName = (res.salon_name || salonName).trim();
      if (res.salon_id && registeredName) {
        try {
          sessionStorage.setItem(`lf_brand_${res.salon_id.replace(/-/g, "").toLowerCase()}`, registeredName);
        } catch {}
      }
      window.location.href = res.salon_id
        ? `/verify-email?from=signup&salonId=${encodeURIComponent(res.salon_id)}`
        : "/verify-email?from=signup";
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <OwnerShell title="SIGN UP" showNav={false}>
      <p className="eyebrow">Create your salon account</p>
      <h1 className="title">
        Register your <em>salon.</em>
      </h1>
      <p className="subtitle">Get your own rotating QR, menu, rewards, and customer dashboard.</p>
      {configError && (
        <div className="panel">
          <p className="toast error" role="alert" style={{ marginTop: 0 }}>
            {configError}
          </p>
          <button type="button" className="button secondary lg" onClick={loadConfig}>
            Try again
          </button>
        </div>
      )}
      {allowed === false && !configError && (
        <p className="toast error" role="alert">
          New salon signups are paused right now. Please contact support to open your account.
        </p>
      )}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {allowed !== false && !configError && (
        <form className="panel" onSubmit={submit}>
          <label htmlFor="s-name">
            Salon name
            <input id="s-name" className="field" name="salon_name" maxLength={160} required placeholder="Your salon name" />
          </label>
          <label htmlFor="s-address">
            Salon address
            <textarea
              id="s-address"
              className="field"
              name="address"
              rows={2}
              maxLength={300}
              required
              value={address}
              onChange={(e) => setAddress(e.target.value)}
              placeholder="Door no, street, area, city, pincode"
            />
          </label>
          <p className="muted small" style={{ marginTop: -8, marginBottom: 8 }}>
            Set your exact salon pin with GPS, drag the map pin, or type coordinates — or leave blank to detect from your address.
          </p>
          <LocationPicker
            latitude={latInput}
            longitude={lngInput}
            radiusMeters={100}
            onChange={(nextLat, nextLng) => {
              setLatInput(nextLat);
              setLngInput(nextLng);
            }}
            onAddressDetected={(addr) => {
              if (!address.trim()) setAddress(addr);
            }}
          />
          <label htmlFor="s-owner">
            Your name
            <input id="s-owner" className="field" name="full_name" maxLength={160} defaultValue="Owner" />
          </label>
          <label htmlFor="s-tz">
            Timezone
            <input id="s-tz" className="field mono" name="timezone" list="tz-list" defaultValue="Asia/Kolkata" required />
            <datalist id="tz-list">
              {COMMON_TIMEZONES.map((tz) => (
                <option key={tz} value={tz} />
              ))}
            </datalist>
          </label>
          <label htmlFor="s-email">
            Owner email
            <input id="s-email" className="field" name="email" type="email" required autoComplete="email" />
          </label>
          <label htmlFor="s-pass">
            Password (10+ characters)
            <input id="s-pass" className="field" name="password" type="password" minLength={10} required autoComplete="new-password" />
          </label>
          <button className="button lg" disabled={busy}>
            {busy ? "Creating salon…" : "Create salon account"}
          </button>
          <p className="muted small" style={{ textAlign: "center", marginBottom: 0, marginTop: 14 }}>
            Already have an account? <Link href="/login">Sign in</Link>
          </p>
        </form>
      )}
    </OwnerShell>
  );
}
