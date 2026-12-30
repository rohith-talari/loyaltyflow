"use client";
import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { ownerFetch, setTabSessionSlot } from "../../lib/api";
import { OwnerShell } from "../../lib/ui";

export default function LoginPage() {
  const [rememberMe, setRememberMe] = useState(true);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const reason = params.get("reason");
    const addMode = params.get("add") === "1";
    if (reason === "reverify") {
      setNotice("Please sign in again to continue.");
    } else if (reason === "reset") {
      setNotice("Password updated. Sign in with your new password.");
    } else if (addMode) {
      setNotice("Sign in to another salon — your existing salon sessions in this browser stay active.");
    }
  }, []);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const f = new FormData(e.currentTarget);
    const body = {
      email: f.get("email"),
      password: f.get("password"),
      remember_me: rememberMe,
    };
    try {
      const d = await ownerFetch<{ salon_id: string | null; session_slot?: string }>("/api/auth/login", {
        skipRefresh: true,
        body,
      });
      setTabSessionSlot(d.session_slot || d.salon_id || "admin");
      const nextParam = new URLSearchParams(window.location.search).get("next");
      if (nextParam && nextParam.startsWith("/")) {
        window.location.href = nextParam;
      } else if (d.salon_id) {
        window.location.href = `/dashboard?salonId=${encodeURIComponent(d.salon_id)}`;
      } else {
        window.location.href = "/salons";
      }
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <OwnerShell title="SIGN IN" showNav={false}>
      <p className="eyebrow">Authorized Access</p>
      <h1 className="title">
        Owner &amp; staff <em>sign in.</em>
      </h1>
      <p className="subtitle">Sign in to manage your counter QR, stamp cards, and menu.</p>

      {notice && (
        <p className="toast ok" role="status">
          {notice}
        </p>
      )}
      {error && (
        <div className="toast error" role="alert">
          <p style={{ margin: 0 }}>{error}</p>
          {error.toLowerCase().includes("password") ? (
            <p style={{ margin: "6px 0 0" }} className="small">
              <Link href="/forgot-password" className="inline-link" style={{ textDecoration: "underline" }}>
                Reset your password →
              </Link>
            </p>
          ) : (
            <p style={{ margin: "6px 0 0" }} className="small">
              Not registered yet?{" "}
              <Link href="/signup" className="inline-link" style={{ textDecoration: "underline" }}>
                Create a salon account →
              </Link>
            </p>
          )}
        </div>
      )}

      <form className="panel" onSubmit={submit}>
        <label htmlFor="o-email">
          Email
          <input id="o-email" className="field" name="email" type="email" required autoComplete="email" />
        </label>
        <label htmlFor="o-pass">
          <span className="row between" style={{ marginBottom: 4 }}>
            <span>Password</span>
            <Link href="/forgot-password" className="small" style={{ textTransform: "none", letterSpacing: 0 }}>
              Forgot password?
            </Link>
          </span>
          <input
            id="o-pass"
            className="field"
            name="password"
            type="password"
            minLength={10}
            required
            autoComplete="current-password"
          />
        </label>
        <label className="check" style={{ margin: "6px 0 14px" }}>
          <input
            type="checkbox"
            checked={rememberMe}
            onChange={(e) => setRememberMe(e.target.checked)}
          />
          <span>
            Remember me — stay signed in on this device until I log out (re-verify every 10 days).
          </span>
        </label>
        <button className="button lg" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
        <p className="muted small" style={{ textAlign: "center", marginBottom: 0, marginTop: 14 }}>
          New salon? <Link href="/signup">Register here</Link>
        </p>
      </form>
    </OwnerShell>
  );
}
