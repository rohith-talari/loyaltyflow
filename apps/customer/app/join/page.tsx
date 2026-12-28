"use client";
import { FormEvent, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  clearPendingRef,
  customerFetch,
  markJustSignedUp,
  readPendingRef,
  readPendingScan,
  savePendingRef,
  savePendingScan,
} from "../../lib/api";
import { CustomerShell, friendlyAuthError } from "../../lib/ui";

type SalonPublic = {
  salon_id: string;
  salon_code?: string;
  name: string;
  stamps_required: number;
  reward_name: string;
  reward_validity_days: number;
  privacy_policy_version: string;
};

type Step = "email" | "code" | "details";

export default function JoinPage() {
  const [step, setStep] = useState<Step>("email");
  const [salonId, setSalonId] = useState("");
  const [qrToken, setQrToken] = useState("");
  const [salon, setSalon] = useState<SalonPublic | null>(null);
  const [email, setEmail] = useState("");
  const [maskedEmail, setMaskedEmail] = useState("");
  const [code, setCode] = useState("");
  const [onboardingToken, setOnboardingToken] = useState("");
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [birthday, setBirthday] = useState("");
  const [todayIso, setTodayIso] = useState("");
  const [refCode, setRefCode] = useState("");
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [termsAccepted, setTermsAccepted] = useState(false);
  const [marketingOk, setMarketingOk] = useState(false);
  const [smsOk, setSmsOk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const submitLockRef = useRef(false);

  useEffect(() => {
    setTodayIso(new Date().toISOString().slice(0, 10));
    const q = new URLSearchParams(window.location.search);
    const saved = readPendingScan();
    const explicitSalon = q.get("salon") || q.get("salonId") || saved?.salonId || "";
    const explicitToken = q.get("token") || saved?.qrToken || "";
    const urlRef = (q.get("ref") || "").trim().toUpperCase().slice(0, 16);
    const initialRef = urlRef || (explicitSalon ? readPendingRef(explicitSalon) : "");
    if (initialRef) {
      setRefCode(initialRef);
      setDetailsOpen(true);
    }
    if (explicitToken) setQrToken(explicitToken);
    if (explicitSalon && explicitToken) savePendingScan(explicitSalon, explicitToken);
    if (explicitSalon && urlRef) savePendingRef(explicitSalon, urlRef);

    if (!explicitSalon) {
      return;
    }
    setSalonId(explicitSalon);
    customerFetch<SalonPublic>(`/api/salons/${encodeURIComponent(explicitSalon)}/public`, {
      skipRefresh: true,
    })
      .then((d) => setSalon(d))
      .catch((e) => setError(friendlyAuthError(e)));
  }, []);

  const phoneDigits = phone.replace(/\D/g, "").length;
  const detailsReady =
    name.trim().length > 0 &&
    phoneDigits >= 10 &&
    phoneDigits <= 15 &&
    Boolean(birthday) &&
    termsAccepted;

  async function requestCode(e: FormEvent) {
    e.preventDefault();
    if (submitLockRef.current) return;
    submitLockRef.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await customerFetch<{ email_masked: string }>("/api/customer/auth/start/request-code", {
        skipRefresh: true,
        body: {
          email: email.trim(),
          ...(salonId ? { salon_id: salonId } : {}),
        },
      });
      setMaskedEmail(res.email_masked);
      setStep("code");
      setNotice(`We sent a 6-digit code to ${res.email_masked}.`);
    } catch (err) {
      setError(friendlyAuthError(err));
    } finally {
      setBusy(false);
      submitLockRef.current = false;
    }
  }

  async function verifyCode(e: FormEvent) {
    e.preventDefault();
    if (submitLockRef.current) return;
    submitLockRef.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await customerFetch<{
        status: "existing" | "new";
        welcome_back?: boolean;
        has_salon_card?: boolean | null;
        onboarding_token?: string;
        salons?: { salon_id: string }[];
      }>("/api/customer/auth/start/verify-code", {
        skipRefresh: true,
        body: {
          email: email.trim(),
          code: code.trim(),
          ...(salonId ? { salon_id: salonId } : {}),
        },
      });

      if (res.status === "existing") {
        setNotice("Welcome back! Opening your card…");
        const saved = readPendingScan();
        const targetSalon = salonId || saved?.salonId || "";
        const targetToken = qrToken || saved?.qrToken || "";
        if (targetSalon && targetToken) {
          savePendingScan(targetSalon, targetToken);
          window.location.replace(`/scan?salon=${encodeURIComponent(targetSalon)}&token=${encodeURIComponent(targetToken)}`);
          return;
        }
        window.location.replace((res.salons?.length ?? 0) > 1 ? "/my-salons" : "/card");
        return;
      }

      if (res.onboarding_token) setOnboardingToken(res.onboarding_token);
      setStep("details");
      setNotice("Email verified! Add your details below to finish your card.");
    } catch (err) {
      setError(friendlyAuthError(err));
    } finally {
      setBusy(false);
      submitLockRef.current = false;
    }
  }

  async function completeSignup(e: FormEvent) {
    e.preventDefault();
    if (submitLockRef.current) return;
    if (phoneDigits < 10 || phoneDigits > 15) {
      setError("Enter a valid phone number (10 to 15 digits, include country code if outside India).");
      return;
    }
    if (!birthday) {
      setError("Enter your date of birth so you can receive birthday rewards.");
      return;
    }
    submitLockRef.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await customerFetch("/api/customer/auth/start/complete", {
        skipRefresh: true,
        body: {
          onboarding_token: onboardingToken || undefined,
          ...(salonId ? { salon_id: salonId } : {}),
          name: name.trim(),
          phone: phone.trim(),
          birthday,
          ref: refCode.trim() || undefined,
          terms_accepted: termsAccepted,
          marketing_ok: marketingOk,
          sms_ok: smsOk && Boolean(phone.trim()),
        },
      });
      const saved = readPendingScan();
      const targetSalon = salonId || saved?.salonId || "";
      const targetToken = qrToken || saved?.qrToken || "";
      clearPendingRef();
      if (targetSalon && targetToken) {
        savePendingScan(targetSalon, targetToken);
        markJustSignedUp();
        window.location.replace(`/scan?salon=${encodeURIComponent(targetSalon)}&token=${encodeURIComponent(targetToken)}`);
        return;
      }
      window.location.replace(salonId ? "/card" : "/my-salons");
    } catch (err) {
      setError(friendlyAuthError(err));
    } finally {
      setBusy(false);
      submitLockRef.current = false;
    }
  }

  return (
    <CustomerShell title="JOIN" brandName={salon?.name} showNav={false}>
      <p className="eyebrow">
        {salon?.name ?? "Welcome"}
        {salon?.salon_code ? ` · ${salon.salon_code}` : ""}
      </p>
      <h1 className="title">
        {step === "details" ? (
          <>
            Create your <em>account.</em>
          </>
        ) : (
          <>
            Start or open your <em>card.</em>
          </>
        )}
      </h1>

      <div className="reward-banner">
        <strong>{salon?.reward_name ?? "A free reward"}</strong> after{" "}
        <strong>{salon?.stamps_required ?? 8}</strong> visits • Bronze badge on signup
        {salonId && (
          <div style={{ marginTop: 6 }}>
            <Link className="inline-link small" href={`/menu?salon=${encodeURIComponent(salonId)}`}>
              See services &amp; prices →
            </Link>
          </div>
        )}
      </div>

      {notice && (
        <p className="toast ok" role="status">
          {notice}
        </p>
      )}
      {refCode.trim() && step !== "code" && (
        <p className="toast ok" role="status">
          Invite code <strong className="mono">{refCode.trim().toUpperCase()}</strong> applied — your friend gets a bonus
          stamp after your first scan.
        </p>
      )}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}

      {step === "email" && (
        <form className="panel" onSubmit={requestCode}>
          <p className="small muted" style={{ marginTop: 0 }}>
            Enter your email — we&apos;ll send a 6-digit code. No password needed.
          </p>
          <label htmlFor="j-email">
            Email address
            <input
              id="j-email"
              className="field"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              maxLength={255}
              required
              autoComplete="email"
              autoFocus
              placeholder="alex@example.com"
            />
          </label>
          <button className="button lg" disabled={busy || !email.trim().includes("@")}>
            {busy ? "Sending code…" : "Send 6-digit code"}
          </button>
          <p className="muted small" style={{ textAlign: "center", marginBottom: 0, marginTop: 14 }}>
            Have an old card link?{" "}
            <Link href="/login?mode=claim" className="inline-link">
              Claim old card
            </Link>
          </p>
        </form>
      )}

      {step === "code" && (
        <form className="panel" onSubmit={verifyCode}>
          <p className="small muted" style={{ marginTop: 0 }}>
            Enter the code sent to <strong>{maskedEmail}</strong>. Check your Spam or Promotions folder if it does not
            arrive within 1 minute, or go back to double-check your email.
          </p>
          <label htmlFor="j-code">
            6-digit code
            <input
              id="j-code"
              className="field mono"
              inputMode="numeric"
              autoComplete="one-time-code"
              pattern="[0-9]{6}"
              maxLength={6}
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
              placeholder="123456"
              required
              autoFocus
              style={{ fontSize: 24, letterSpacing: "0.24em", textAlign: "center" }}
            />
          </label>
          <button className="button lg" disabled={busy || code.length !== 6}>
            {busy ? "Verifying…" : "Verify & continue"}
          </button>
          <button
            type="button"
            className="button secondary lg"
            style={{ marginTop: 10 }}
            disabled={busy}
            onClick={() => {
              setStep("email");
              setCode("");
              setError("");
            }}
          >
            Back / change email
          </button>
        </form>
      )}

      {step === "details" && (
        <form className="panel" onSubmit={completeSignup}>
          <label htmlFor="j-name">
            Your name
            <input
              id="j-name"
              className="field"
              value={name}
              onChange={(e) => setName(e.target.value)}
              maxLength={160}
              required
              autoComplete="name"
              autoFocus
              placeholder="Alex Morgan"
            />
          </label>
          <label htmlFor="j-phone">
            Phone number
            <input
              id="j-phone"
              className="field"
              type="tel"
              value={phone}
              onChange={(e) => {
                setPhone(e.target.value);
                if (!e.target.value.trim()) setSmsOk(false);
              }}
              maxLength={32}
              required
              autoComplete="tel"
              placeholder="+91 98765 43210"
            />
          </label>
          <p className="muted small" style={{ marginTop: -6, marginBottom: 12 }}>
            Include country code if outside India. You can verify your phone by SMS on your profile after joining.
          </p>
          <label htmlFor="j-bday">
            Date of birth (for birthday rewards)
            <input
              id="j-bday"
              className="field"
              type="date"
              value={birthday}
              max={todayIso || undefined}
              onChange={(e) => setBirthday(e.target.value)}
              required
            />
          </label>

          <label className="check">
            <input
              type="checkbox"
              checked={termsAccepted}
              onChange={(e) => setTermsAccepted(e.target.checked)}
              required
            />
            <span>I agree to the terms and privacy policy.</span>
          </label>
          <label className="check">
            <input type="checkbox" checked={marketingOk} onChange={(e) => setMarketingOk(e.target.checked)} />
            <span>Email me haircut reminders &amp; salon updates (optional).</span>
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={smsOk}
              disabled={phoneDigits < 10}
              onChange={(e) => setSmsOk(e.target.checked)}
            />
            <span>Text me haircut reminders &amp; salon updates (optional).</span>
          </label>

          <details
            className="details-optional"
            open={detailsOpen}
            onToggle={(e) => setDetailsOpen((e.currentTarget as HTMLDetailsElement).open)}
          >
            <summary>+ Have a referral code?</summary>
            <label htmlFor="j-ref">
              Referral code
              <input
                id="j-ref"
                className="field mono"
                value={refCode}
                onChange={(e) => {
                  const next = e.target.value.toUpperCase();
                  setRefCode(next);
                  if (salonId && next.trim()) savePendingRef(salonId, next);
                }}
                maxLength={16}
                placeholder="ABCD1234"
              />
            </label>
          </details>

          <button className="button lg" disabled={busy || !detailsReady}>
            {busy ? "Creating card…" : qrToken ? "Finish & collect stamp" : "Finish & open card"}
          </button>
        </form>
      )}
    </CustomerShell>
  );
}
