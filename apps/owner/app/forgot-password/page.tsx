"use client";
import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { ownerFetch } from "../../lib/api";
import { ownerPath } from "../../lib/paths";
import { OwnerShell } from "../../lib/ui";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [sent, setSent] = useState(false);
  const [cooldown, setCooldown] = useState(0);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  useEffect(() => {
    if (cooldown <= 0) return;
    const id = setInterval(() => setCooldown((c) => Math.max(0, c - 1)), 1000);
    return () => clearInterval(id);
  }, [cooldown]);

  async function requestCode(e?: FormEvent) {
    e?.preventDefault();
    setBusy(true);
    setNotice(null);
    try {
      const res = await ownerFetch<{ email_masked: string; resend_after_seconds: number }>(
        "/api/auth/password/forgot/request-code",
        { skipRefresh: true, body: { email } }
      );
      setSent(true);
      setCooldown(res.resend_after_seconds || 60);
      setNotice({
        kind: "ok",
        text: `If an account exists for ${res.email_masked}, we sent a 6-digit reset code.`,
      });
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function resetPassword(e: FormEvent) {
    e.preventDefault();
    if (newPassword !== confirmPassword) {
      setNotice({ kind: "error", text: "Passwords do not match." });
      return;
    }
    setBusy(true);
    setNotice(null);
    try {
      await ownerFetch("/api/auth/password/forgot/reset", {
        skipRefresh: true,
        body: { email, code: code.trim(), new_password: newPassword },
      });
      window.location.href = ownerPath("/login?reason=reset");
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
      setBusy(false);
    }
  }

  return (
    <OwnerShell title="RESET PASSWORD" showNav={false}>
      <p className="eyebrow">Account Recovery</p>
      <h1 className="title">
        Reset your <em>password.</em>
      </h1>
      <p className="subtitle">
        Enter your owner or staff email to receive a 6-digit verification code. Resetting signs out all other devices.
      </p>

      {notice && (
        <p className={`toast ${notice.kind === "error" ? "error" : "ok"}`} role="status">
          {notice.text}
        </p>
      )}

      {!sent ? (
        <form className="panel" onSubmit={requestCode}>
          <label htmlFor="fp-email">
            Email
            <input
              id="fp-email"
              className="field"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
              autoComplete="email"
              placeholder="owner@yoursalon.com"
            />
          </label>
          <button className="button lg" disabled={busy || !email.trim()}>
            {busy ? "Sending code…" : "Send 6-digit reset code"}
          </button>
          <p className="muted small" style={{ textAlign: "center", marginBottom: 0, marginTop: 14 }}>
            Remembered it? <Link href="/login">Back to sign in</Link>
          </p>
        </form>
      ) : (
        <form className="panel" onSubmit={resetPassword}>
          <label htmlFor="fp-code">
            6-digit code
            <input
              id="fp-code"
              className="field mono"
              inputMode="numeric"
              pattern="[0-9]{6}"
              maxLength={6}
              required
              autoComplete="one-time-code"
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
              placeholder="123456"
              style={{ fontSize: 24, letterSpacing: "0.24em", textAlign: "center" }}
            />
          </label>
          <label htmlFor="fp-new">
            New password (10+ characters)
            <input
              id="fp-new"
              className="field"
              type="password"
              minLength={10}
              required
              autoComplete="new-password"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
            />
          </label>
          <label htmlFor="fp-confirm">
            Confirm new password
            <input
              id="fp-confirm"
              className="field"
              type="password"
              minLength={10}
              required
              autoComplete="new-password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
            />
          </label>
          <button className="button lg" disabled={busy || code.length !== 6 || newPassword.length < 10}>
            {busy ? "Resetting…" : "Verify & reset password"}
          </button>
          <div className="row" style={{ gap: 8, marginTop: 10 }}>
            <button
              type="button"
              className="button secondary lg"
              style={{ flex: 1 }}
              disabled={busy || cooldown > 0}
              onClick={() => void requestCode()}
            >
              {cooldown > 0 ? `Resend in ${cooldown}s` : "Resend code"}
            </button>
            <button
              type="button"
              className="button secondary lg"
              style={{ flex: 1 }}
              onClick={() => {
                setSent(false);
                setCode("");
                setNotice(null);
              }}
            >
              Change email
            </button>
          </div>
        </form>
      )}
    </OwnerShell>
  );
}
