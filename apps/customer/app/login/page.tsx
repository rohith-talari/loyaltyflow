"use client";
import { FormEvent, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { customerFetch, markJustSignedUp, readPendingScan, savePendingScan } from "../../lib/api";
import { CustomerShell, friendlyAuthError } from "../../lib/ui";

type Mode = "login" | "claim";
type Step = "email" | "code" | "details";

export default function LoginPage() {
  const [mode, setMode] = useState<Mode>("login");
  const [step, setStep] = useState<Step>("email");
  const [salonId, setSalonId] = useState("");
  const [qrToken, setQrToken] = useState("");
  const [email, setEmail] = useState("");
  const [claimToken, setClaimToken] = useState("");
  const [maskedEmail, setMaskedEmail] = useState("");
  const [code, setCode] = useState("");
  const [onboardingToken, setOnboardingToken] = useState("");
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [birthday, setBirthday] = useState("");
  const [todayIso, setTodayIso] = useState("");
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
    const tok = q.get("claimToken") || "";
    if (tok) {
      setClaimToken(tok);
      setMode("claim");
    } else if (q.get("mode") === "claim") {
      setMode("claim");
    }
    const explicitSalon = q.get("salon") || q.get("salonId") || saved?.salonId || "";
    const explicitQrToken = q.get("token") || saved?.qrToken || "";
    if (explicitQrToken) setQrToken(explicitQrToken);
    if (explicitSalon && explicitQrToken) savePendingScan(explicitSalon, explicitQrToken);
    if (explicitSalon) setSalonId(explicitSalon);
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
      const res =
        mode === "claim"
          ? await customerFetch<{ email_masked: string; salon_id?: string }>("/api/customer/auth/claim/request-code", {
              skipRefresh: true,
              body: { token: claimToken },
            })
          : await customerFetch<{ email_masked: string }>("/api/customer/auth/start/request-code", {
              skipRefresh: true,
              body: salonId ? { salon_id: salonId, email: email.trim() } : { email: email.trim() },
            });
      if (mode === "claim" && "salon_id" in res && typeof res.salon_id === "string" && res.salon_id) {
        setSalonId(res.salon_id);
        if (qrToken) savePendingScan(res.salon_id, qrToken);
      }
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
      if (mode === "claim") {
        const verified = await customerFetch<{ customer: object | null; salons?: { salon_id: string }[] }>(
          "/api/customer/auth/verify-code",
          { skipRefresh: true, body: { token: claimToken, code: code.trim(), purpose: "claim" } }
        );
        const saved = readPendingScan();
        const targetSalon = salonId || saved?.salonId || "";
        const targetToken = qrToken || saved?.qrToken || "";
        if (targetSalon && targetToken) {
          savePendingScan(targetSalon, targetToken);
          window.location.replace(`/scan?salon=${encodeURIComponent(targetSalon)}&token=${encodeURIComponent(targetToken)}`);
          return;
        }
        window.location.replace(!verified.customer || (verified.salons?.length ?? 0) > 1 ? "/my-salons" : "/card");
        return;
      }

      const res = await customerFetch<{
        status: "existing" | "new";
        onboarding_token?: string;
        customer?: object | null;
        salons?: { salon_id: string }[];
      }>("/api/customer/auth/start/verify-code", {
        skipRefresh: true,
        body: salonId
          ? { salon_id: salonId, email: email.trim(), code: code.trim() }
          : { email: email.trim(), code: code.trim() },
      });

      if (res.status === "new") {
        if (res.onboarding_token) setOnboardingToken(res.onboarding_token);
        setStep("details");
        setNotice("This email isn't registered yet — create your account below.");
        return;
      }

      setNotice("Welcome back! Opening your account…");
      const saved = readPendingScan();
      const targetSalon = salonId || saved?.salonId || "";
      const targetToken = qrToken || saved?.qrToken || "";
      if (targetSalon && targetToken) {
        savePendingScan(targetSalon, targetToken);
        window.location.replace(`/scan?salon=${encodeURIComponent(targetSalon)}&token=${encodeURIComponent(targetToken)}`);
        return;
      }
      if (!res.customer) {
        window.location.replace("/my-salons");
        return;
      }
      window.location.replace((res.salons?.length ?? 0) > 1 ? "/my-salons" : "/card");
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
          terms_accepted: termsAccepted,
          marketing_ok: marketingOk,
          sms_ok: smsOk && Boolean(phone.trim()),
        },
      });
      const saved = readPendingScan();
      const targetSalon = salonId || saved?.salonId || "";
      const targetToken = qrToken || saved?.qrToken || "";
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

  const joinParams = new URLSearchParams();
  if (salonId) joinParams.set("salon", salonId);
  if (qrToken) joinParams.set("token", qrToken);
  const joinHref = joinParams.toString() ? `/join?${joinParams.toString()}` : "/join";

  return (
    <CustomerShell title={step === "details" ? "REGISTER" : "SIGN IN"} showNav={false}>
      <p className="eyebrow">{step === "details" ? "New Member" : "Member Access"}</p>
      <h1 className="title">
        {step === "details" ? (
          <>
            Create your <em>account.</em>
          </>
        ) : mode === "claim" ? (
          <>
            Claim your <em>old card.</em>
          </>
        ) : (
          <>
            Log in or <em>register.</em>
          </>
        )}
      </h1>
      <p className="subtitle">
        {step === "details"
          ? `Email ${maskedEmail} verified — finish your profile below.`
          : "No password — enter your email and we'll send a 6-digit code."}
      </p>

      {step !== "details" && (
        <div className="grid-2" style={{ marginBottom: 14 }}>
          <button
            type="button"
            className={mode === "login" ? "button" : "button secondary"}
            onClick={() => {
              setMode("login");
              setStep("email");
              setError("");
            }}
          >
            Email login
          </button>
          <button
            type="button"
            className={mode === "claim" ? "button" : "button secondary"}
            onClick={() => {
              setMode("claim");
              setStep("email");
              setError("");
            }}
          >
            Claim old card
          </button>
        </div>
      )}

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

      {step === "email" && (
        <form className="panel" onSubmit={requestCode}>
          {mode === "claim" ? (
            <label htmlFor="l-token">
              Old card link or token
              <input
                id="l-token"
                className="field mono"
                value={claimToken}
                onChange={(e) => setClaimToken(e.target.value)}
                required
                placeholder="Paste /card#<token> or member token"
              />
            </label>
          ) : (
            <label htmlFor="l-email">
              Email
              <input
                id="l-email"
                className="field"
                type="email"
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
                placeholder="you@example.com"
              />
            </label>
          )}
          <button className="button lg" disabled={busy}>
            {busy ? "Sending code…" : "Send 6-digit code"}
          </button>
          <p className="muted small" style={{ textAlign: "center", marginBottom: 0, marginTop: 14 }}>
            New here? Just enter your email above or{" "}
            <Link href={joinHref} className="inline-link">
              create an account
            </Link>
            .
          </p>
        </form>
      )}

      {step === "code" && (
        <form className="panel" onSubmit={verifyCode}>
          <p className="small muted" style={{ marginTop: 0 }}>
            Enter the code sent to <strong>{maskedEmail}</strong>. Check your Spam or Promotions folder if it does not
            arrive within 1 minute.
          </p>
          <label htmlFor="l-code">
            6-digit code
            <input
              id="l-code"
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
            {busy ? "Verifying…" : qrToken ? "Verify & collect stamp" : "Verify & continue"}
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
            Resend / go back
          </button>
        </form>
      )}

      {step === "details" && (
        <form className="panel" onSubmit={completeSignup}>
          <label htmlFor="l-name">
            Your name
            <input
              id="l-name"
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
          <label htmlFor="l-phone">
            Phone number
            <input
              id="l-phone"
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
          <label htmlFor="l-bday">
            Date of birth (for birthday rewards)
            <input
              id="l-bday"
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
          <button className="button lg" disabled={busy || !detailsReady}>
            {busy ? "Creating account…" : qrToken ? "Create account & collect stamp" : "Create account"}
          </button>
        </form>
      )}
    </CustomerShell>
  );
}
