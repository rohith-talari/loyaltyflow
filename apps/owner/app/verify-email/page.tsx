"use client";
import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { ownerFetch } from "../../lib/api";
import { ownerPath } from "../../lib/paths";
import { LoadingPanel, OwnerShell } from "../../lib/ui";

type MeResponse = {
  user: {
    email: string;
    role: string;
    salon_id: string | null;
    salon_name: string | null;
    salon_email: string | null;
    email_verified: boolean;
  };
};

export default function VerifyEmailPage() {
  const [me, setMe] = useState<MeResponse | null>(null);
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [sent, setSent] = useState(false);
  const [cooldown, setCooldown] = useState(0);
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const fromSignup = new URLSearchParams(window.location.search).get("from") === "signup";
    ownerFetch<MeResponse>("/api/auth/me")
      .then((res) => {
        setMe(res);
        setEmail(res.user.salon_email || res.user.email || "");
        if (res.user.email_verified) {
          setNotice({ kind: "ok", text: "Your salon email is already verified." });
        } else if (fromSignup) {
          setSent(true);
          setCooldown(60);
          setNotice({ kind: "ok", text: "We sent a 6-digit code to your email address." });
        }
      })
      .catch(() => {
        window.location.href = ownerPath("/login?next=/verify-email");
      });
  }, []);

  useEffect(() => {
    if (cooldown <= 0) return;
    const id = setInterval(() => setCooldown((c) => Math.max(0, c - 1)), 1000);
    return () => clearInterval(id);
  }, [cooldown]);

  async function requestCode() {
    setBusy(true);
    setNotice(null);
    try {
      const res = await ownerFetch<{ email_masked: string; resend_after_seconds: number }>(
        "/api/auth/email/request-code",
        { body: { email } }
      );
      setSent(true);
      setCooldown(res.resend_after_seconds || 60);
      setNotice({ kind: "ok", text: `Sent a 6-digit code to ${res.email_masked}.` });
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function verifyCode(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setNotice(null);
    try {
      await ownerFetch("/api/auth/email/verify-code", { body: { code } });
      window.location.href = ownerPath("/dashboard");
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
      setBusy(false);
    }
  }

  if (!me) {
    return (
      <OwnerShell title="VERIFY EMAIL" showNav={false}>
        <LoadingPanel text="Loading salon account…" />
      </OwnerShell>
    );
  }

  return (
    <OwnerShell title="VERIFY EMAIL" brandName={me.user.salon_name || undefined} showNav={false}>
      <p className="eyebrow">Salon Verification</p>
      <h1 className="title">
        Verify your <em>email.</em>
      </h1>
      <p className="subtitle">
        Confirm your email address so customers can reply to your updates. Your counter QR keeps working while you verify.
      </p>

      {notice && (
        <p className={`toast ${notice.kind === "error" ? "error" : "ok"}`} role="status">
          {notice.text}
        </p>
      )}

      <div className="panel">
        <label htmlFor="v-email">
          Salon email
          <input
            id="v-email"
            className="field"
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
          />
        </label>
        <button
          type="button"
          className={sent ? "button secondary lg" : "button lg"}
          disabled={busy || cooldown > 0 || !email.trim()}
          onClick={() => void requestCode()}
        >
          {cooldown > 0 ? `Resend code in ${cooldown}s` : sent ? "Send new code" : "Send 6-digit code"}
        </button>
      </div>

      {sent && (
        <form className="panel" onSubmit={verifyCode}>
          <label htmlFor="v-code">
            6-digit code
            <input
              id="v-code"
              className="field mono"
              inputMode="numeric"
              pattern="[0-9]{6}"
              maxLength={6}
              required
              autoComplete="one-time-code"
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
              placeholder="123456"
            />
          </label>
          <button className="button lg" disabled={busy || code.length !== 6}>
            {busy ? "Verifying…" : "Verify email"}
          </button>
        </form>
      )}

      <p className="muted small" style={{ textAlign: "center" }}>
        <Link href="/dashboard">Skip for now and go to Dashboard</Link>
      </p>
    </OwnerShell>
  );
}
