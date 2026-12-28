"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, ownerFetch, ownerLoginUrl, setTabSessionSlot } from "../../lib/api";
import { LoadingPanel, OwnerShell } from "../../lib/ui";

type MeResponse = { user: { role: string; salon_id: string | null }; salons: { id: string; name: string }[] };
type BillingData = {
  salon: { id: string; name: string };
  subscription: {
    plan: string;
    status: "free" | "active" | "expired" | "revoked";
    expires_at: string | null;
    days_remaining: number;
    revoke_reason: string | null;
    paused: boolean;
  };
  pricing: { plan: string; amount_paise: number; currency: string; period_days: number };
  razorpay_configured: boolean;
  razorpay_key_id: string | null;
  payments: { id: string; razorpay_order_id: string; amount_paise: number; currency: string; status: string; created_at: string }[];
};

declare global {
  interface Window {
    Razorpay?: new (opts: Record<string, unknown>) => { open: () => void };
  }
}

function formatPrice(paise: number, currency: string) {
  return new Intl.NumberFormat("en-IN", { style: "currency", currency, maximumFractionDigits: 2, minimumFractionDigits: 0 }).format(paise / 100);
}

function loadRazorpayScript(): Promise<boolean> {
  if (typeof window === "undefined") return Promise.resolve(false);
  if (window.Razorpay) return Promise.resolve(true);
  return new Promise((resolve) => {
    const s = document.createElement("script");
    s.src = "https://checkout.razorpay.com/v1/checkout.js";
    s.onload = () => resolve(true);
    s.onerror = () => resolve(false);
    document.body.appendChild(s);
  });
}

export default function OwnerUpgradePage() {
  const [salonId, setSalonId] = useState("");
  const [data, setData] = useState<BillingData | null>(null);
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [verifyingOrder, setVerifyingOrder] = useState("");

  useEffect(() => {
    const req = new URLSearchParams(window.location.search).get("salonId") ?? "";
    const curNext = window.location.pathname + window.location.search;
    ownerFetch<MeResponse>("/api/auth/me")
      .then((res) => {
        if (res.user.role !== "owner" && res.user.role !== "platform_admin") {
          setNotice({ kind: "error", text: "Only the salon owner can view or pay for subscriptions." });
          return;
        }
        const chosen = req || res.user.salon_id || "";
        if (res.user.role === "owner" && chosen) setTabSessionSlot(chosen);
        setSalonId(chosen);
      })
      .catch(() => {
        window.location.href = ownerLoginUrl(curNext);
      });
  }, []);

  const load = useCallback(async () => {
    if (!salonId) return;
    try {
      const res = await ownerFetch<BillingData>(`/api/salons/${encodeURIComponent(salonId)}/billing`);
      setData(res);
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

  // Poll webhook confirmation after checkout — browser NEVER activates Premium itself.
  useEffect(() => {
    if (!verifyingOrder || !salonId) return;
    let attempts = 0;
    const id = window.setInterval(async () => {
      attempts += 1;
      try {
        const res = await ownerFetch<{ subscription: BillingData["subscription"]; order_status: string | null }>(
          `/api/salons/${encodeURIComponent(salonId)}/billing/status?order_id=${encodeURIComponent(verifyingOrder)}`
        );
        if (res.order_status === "captured") {
          setVerifyingOrder("");
          setNotice({ kind: "ok", text: "Payment verified by server. Your Premium plan is updated." });
          await load();
        } else if (res.order_status === "failed") {
          setVerifyingOrder("");
          setNotice({ kind: "error", text: "Payment did not succeed. No charge was applied to your plan." });
        } else if (attempts >= 12) {
          setVerifyingOrder("");
          setNotice({ kind: "ok", text: "Still confirming with Razorpay. Your plan will activate automatically once verified." });
        }
      } catch {}
    }, 2500);
    return () => window.clearInterval(id);
  }, [verifyingOrder, salonId, load]);

  async function startPayment() {
    if (!salonId || !data) return;
    setBusy(true);
    setNotice(null);
    try {
      const okScript = await loadRazorpayScript();
      if (!okScript || !window.Razorpay) {
        setNotice({ kind: "error", text: "Could not load Razorpay Checkout. Check your internet connection and retry." });
        return;
      }
      const order = await ownerFetch<{
        key_id: string;
        order_id: string;
        amount_paise: number;
        currency: string;
        period_days: number;
        salon_name: string;
        owner_email: string;
      }>(`/api/salons/${encodeURIComponent(salonId)}/billing/create-order`, {
        method: "POST",
        body: {},
      });

      const rzp = new window.Razorpay({
        key: order.key_id,
        amount: order.amount_paise,
        currency: order.currency,
        name: "LoyaltyFlow",
        description: `${order.salon_name} — Owner Premium (${order.period_days} days)`,
        order_id: order.order_id,
        prefill: { email: order.owner_email },
        handler: () => {
          // Never activate Premium from the browser callback; poll server webhook state.
          setVerifyingOrder(order.order_id);
          setNotice({ kind: "ok", text: "Verifying your payment securely with Razorpay…" });
        },
      });
      rzp.open();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <OwnerShell title="PLAN" brandName={data?.salon.name} salonId={salonId}>
      <p className="eyebrow">Owner Billing</p>
      <h1 className="title">
        Plan &amp; <em>billing.</em>
      </h1>
      <p className="subtitle">Billed only to the salon owner — your customers are never charged.</p>

      {notice && (
        <p className={`toast ${notice.kind === "error" ? "error" : "ok"}`} role="status">
          {notice.text}
        </p>
      )}
      {!data && !notice && <LoadingPanel text="Loading plan…" />}

      {data && (
        <>
          {data.subscription.paused && (
            <p className="toast error" role="alert">
              Your salon plan is <strong>{data.subscription.status}</strong>. New stamps and email updates are paused. All salon data and customer cards are safe.
              {data.subscription.revoke_reason ? ` Reason: ${data.subscription.revoke_reason}` : ""}
            </p>
          )}

          <section className="panel">
            <div className="row between" style={{ gap: 8 }}>
              <h2 style={{ margin: 0 }}>{data.subscription.plan.toUpperCase()}</h2>
              <span className={data.subscription.status === "active" ? "pill ok" : "pill warn"}>
                {data.subscription.status}
              </span>
            </div>
            <p className="muted small" style={{ marginTop: 8 }}>
              {data.subscription.expires_at
                ? `Valid until ${new Date(data.subscription.expires_at).toLocaleDateString()} (${data.subscription.days_remaining} day(s) left)`
                : "Upgrade to keep stamps and email updates running smoothly."}
            </p>
            <p style={{ margin: "12px 0 6px" }}>
              <strong>{formatPrice(data.pricing.amount_paise, data.pricing.currency)}</strong> / {data.pricing.period_days} days
            </p>
            <p className="muted small" style={{ marginTop: 0 }}>
              Your plan activates automatically once Razorpay confirms your payment.
            </p>

            {data.subscription.status === "revoked" ? (
              <p className="muted small" style={{ marginBottom: 0 }}>
                Online checkout is disabled while your salon is revoked. Contact support to resolve.
              </p>
            ) : data.razorpay_configured ? (
              <button type="button" className="button lg" disabled={busy || Boolean(verifyingOrder)} onClick={() => void startPayment()}>
                {verifyingOrder
                  ? "Verifying payment…"
                  : busy
                    ? "Starting checkout…"
                    : `Pay ${formatPrice(data.pricing.amount_paise, data.pricing.currency)} (Owner only)`}
              </button>
            ) : (
              <p className="muted small" style={{ marginBottom: 0 }}>
                Online payments are not enabled yet. Contact support to renew your plan.
              </p>
            )}
          </section>

          <section className="panel">
            <h2 style={{ marginTop: 0 }}>Payment history</h2>
            {data.payments.length === 0 && <p className="muted small">No payments yet.</p>}
            {data.payments.map((p) => (
              <div key={p.id} className="item">
                <div>
                  <strong>{formatPrice(p.amount_paise, p.currency)}</strong>
                  <div className="muted small mono">{p.razorpay_order_id}</div>
                </div>
                <span className="pill">{p.status}</span>
              </div>
            ))}
          </section>

          <p className="small">
            <Link href={salonId ? `/settings?salonId=${encodeURIComponent(salonId)}` : "/settings"}>← Back to Settings</Link>
          </p>
        </>
      )}
    </OwnerShell>
  );
}
