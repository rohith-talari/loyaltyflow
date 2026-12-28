"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, customerFetch, generateIdempotencyKey } from "../../lib/api";
import { CustomerShell, LoadingPanel } from "../../lib/ui";
import { PushOptInCard } from "../../components/PushOptInCard";

type ServiceOption = { id: string; name: string; reminder_days: number | null };

type ProfileData = {
  member_code: string;
  salon_id: string;
  salon: string;
  name: string;
  email: string | null;
  email_verified: boolean;
  phone: string | null;
  phone_verified?: boolean;
  sms_verification_available?: boolean;
  birthday: string | null;
  marketing_ok: boolean;
  sms_ok: boolean;
  preferred_service_id: string | null;
  services: ServiceOption[];
};

export default function ProfilePage() {
  const [profile, setProfile] = useState<ProfileData | null>(null);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [birthday, setBirthday] = useState("");
  const [preferredServiceId, setPreferredServiceId] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [phoneCodeSent, setPhoneCodeSent] = useState(false);
  const [phoneCode, setPhoneCode] = useState("");
  const [phoneMasked, setPhoneMasked] = useState("");

  const load = useCallback(async () => {
    try {
      const d = await customerFetch<ProfileData>("/api/customer/card");
      setProfile(d);
      setName(d.name);
      setPhone(d.phone ?? "");
      setBirthday(d.birthday ?? "");
      setPreferredServiceId(d.preferred_service_id ?? "");
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = "/login";
        return;
      }
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await customerFetch("/api/customer/profile", {
        method: "PATCH",
        body: {
          name,
          phone,
          birthday: birthday || null,
          preferred_service_id: preferredServiceId || null,
        },
      });
      setNotice("Profile saved.");
      setPhoneCodeSent(false);
      setPhoneCode("");
      await load();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function requestPhoneOtp() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await customerFetch<{ phone_masked: string }>("/api/customer/auth/phone/request-code", {
        body: { phone: phone.trim() || undefined },
      });
      setPhoneMasked(res.phone_masked);
      setPhoneCodeSent(true);
      setNotice(`We texted a 6-digit code to ${res.phone_masked}.`);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function verifyPhoneOtp(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await customerFetch("/api/customer/auth/phone/verify-code", {
        body: { code: phoneCode.trim() },
      });
      setPhoneCodeSent(false);
      setPhoneCode("");
      setNotice("Phone number verified.");
      await load();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function toggleSms() {
    if (!profile) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = !profile.sms_ok;
      await customerFetch("/api/customer/preferences", {
        body: { marketing_ok: profile.marketing_ok, sms_ok: next },
      });
      setNotice(next ? "SMS reminders & updates enabled." : "Opted out of SMS reminders & updates.");
      await load();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function reissue() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await customerFetch<{ token_version: number }>("/api/customer/reissue", {
        idempotencyKey: generateIdempotencyKey(),
        body: { reason: "customer_profile_reissue" },
      });
      setNotice("Your old card link has been replaced. All stamps and badges are safe.");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    await customerFetch("/api/customer/auth/logout", { body: {}, skipRefresh: true }).catch(() => {});
    window.location.href = "/login";
  }

  return (
    <CustomerShell title="PROFILE" brandName={profile?.salon}>
      <p className="eyebrow">Account</p>
      <h1 className="title">
        Your <em>profile.</em>
      </h1>

      {!profile && !error && <LoadingPanel text="Loading profile…" />}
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

      {profile && (
        <>
          <form className="panel" onSubmit={save}>
            <div className="row between" style={{ marginBottom: 12, flexWrap: "wrap", gap: 6 }}>
              <span className="pill mono">ID: {profile.member_code}</span>
              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                <span className="pill ok">{profile.email_verified ? "Email verified" : "Email unverified"}</span>
                <span className={profile.phone_verified ? "pill ok" : "pill"}>
                  {profile.phone_verified ? "Phone verified" : "Phone unverified"}
                </span>
              </div>
            </div>
            <p className="small muted" style={{ marginTop: 0 }}>
              {profile.email}
            </p>
            <label htmlFor="p-name">
              Display name
              <input id="p-name" className="field" value={name} onChange={(e) => setName(e.target.value)} required />
            </label>
            <label htmlFor="p-phone">
              Phone (needed for SMS reminders)
              <input id="p-phone" className="field" type="tel" value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="+91 98765 43210" />
            </label>
            <label htmlFor="p-bday">
              Date of birth (for birthday rewards)
              <input
                id="p-bday"
                className="field"
                type="date"
                value={birthday}
                onChange={(e) => setBirthday(e.target.value)}
              />
            </label>
            {profile.services && profile.services.length > 0 && (
              <label htmlFor="p-svc">
                Usual haircut / treatment (for reminders)
                <select
                  id="p-svc"
                  className="field"
                  value={preferredServiceId}
                  onChange={(e) => setPreferredServiceId(e.target.value)}
                >
                  <option value="">Automatic (default haircut schedule)</option>
                  {profile.services.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                      {s.reminder_days ? ` (every ${s.reminder_days}d)` : ""}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button className="button lg" disabled={busy}>
              Save profile
            </button>
          </form>

          <section className="panel">
            <h3 style={{ marginTop: 0 }}>Phone verification</h3>
            {profile.phone_verified ? (
              <p className="small muted" style={{ marginBottom: 0 }}>
                Your phone number ({profile.phone}) is verified.
              </p>
            ) : !profile.phone ? (
              <p className="small muted" style={{ marginBottom: 0 }}>
                Add and save your phone number above to verify it.
              </p>
            ) : !profile.sms_verification_available ? (
              <p className="small muted" style={{ marginBottom: 0 }}>
                SMS verification isn&apos;t active for this server yet. Your stamp card still works with your verified email.
              </p>
            ) : !phoneCodeSent ? (
              <div className="item">
                <div>
                  <strong>{profile.phone}</strong>
                  <div className="muted small">Verify via 6-digit SMS code</div>
                </div>
                <button type="button" className="button secondary" disabled={busy} onClick={requestPhoneOtp}>
                  Send SMS code
                </button>
              </div>
            ) : (
              <form onSubmit={verifyPhoneOtp}>
                <p className="small muted" style={{ marginTop: 0 }}>
                  Enter the 6-digit code sent to <strong>{phoneMasked}</strong>.
                </p>
                <label htmlFor="p-phone-code">
                  SMS code
                  <input
                    id="p-phone-code"
                    className="field mono"
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    pattern="[0-9]{6}"
                    maxLength={6}
                    value={phoneCode}
                    onChange={(e) => setPhoneCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
                    placeholder="123456"
                    required
                    style={{ fontSize: 22, letterSpacing: "0.22em", textAlign: "center" }}
                  />
                </label>
                <div className="row" style={{ gap: 8 }}>
                  <button className="button" disabled={busy || phoneCode.length !== 6} style={{ flex: 1 }}>
                    Verify phone
                  </button>
                  <button
                    type="button"
                    className="button secondary"
                    disabled={busy}
                    onClick={() => {
                      setPhoneCodeSent(false);
                      setPhoneCode("");
                    }}
                  >
                    Cancel
                  </button>
                </div>
              </form>
            )}
          </section>

          <PushOptInCard
            salonName={profile.salon}
            mode="settings"
            onChanged={() => {
              void load();
            }}
          />

          <section className="panel">
            <h3 style={{ marginTop: 0 }}>Updates &amp; account</h3>
            <p className="muted small" style={{ marginTop: 0 }}>
              Email is used for one-time sign-in codes only. Offers and reminders for <strong>{profile.salon}</strong> arrive in your Updates inbox and as app notifications if turned on above.
            </p>
            <div className="item">
              <div>
                <strong>SMS reminders &amp; updates</strong>
                <div className="muted small">
                  {profile.phone ? (profile.sms_ok ? "Subscribed" : "Off") : "Save a phone number first"}
                </div>
              </div>
              <button
                type="button"
                className="button secondary"
                disabled={busy || (!profile.sms_ok && !profile.phone)}
                onClick={toggleSms}
              >
                {profile.sms_ok ? "Turn off" : "Turn on"}
              </button>
            </div>
            <div className="item">
              <div>
                <strong>Old card link</strong>
                <div className="muted small">Replace if you shared an old screenshot.</div>
              </div>
              <button type="button" className="button secondary" disabled={busy} onClick={reissue}>
                Reset card link
              </button>
            </div>
            <div className="row" style={{ marginTop: 14, flexWrap: "wrap", gap: 8 }}>
              <Link className="button secondary" href="/updates" style={{ flex: 1 }}>
                Updates inbox
              </Link>
              <Link className="button secondary" href="/my-salons" style={{ flex: 1 }}>
                My Cards
              </Link>
              <Link className="button secondary" href="/history" style={{ flex: 1 }}>
                History
              </Link>
            </div>
            <button type="button" className="button danger lg" style={{ marginTop: 14 }} onClick={logout}>
              Log out
            </button>
          </section>
        </>
      )}
    </CustomerShell>
  );
}
