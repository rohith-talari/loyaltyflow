"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, customerFetch } from "../../lib/api";
import { CustomerShell, LoadingPanel, formatLocalDateTime } from "../../lib/ui";

type RewardItem = {
  id: string;
  reward_name: string;
  redemption_code: string;
  qr: string | null;
  status: "available" | "redeemed" | "expired" | "voided";
  expires_at: string;
  redeemed_at: string | null;
  void_reason: string | null;
};

export default function RewardsPage() {
  const [items, setItems] = useState<RewardItem[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    customerFetch<{ items: RewardItem[] }>("/api/customer/rewards")
      .then((res) => setItems(res.items))
      .catch((e) => {
        if (e instanceof ApiError && e.status === 401) {
          window.location.href = "/login";
          return;
        }
        setError((e as Error).message);
      });
  }, []);

  const active = items?.filter((r) => r.status === "available") ?? [];
  const past = items?.filter((r) => r.status !== "available") ?? [];

  return (
    <CustomerShell title="REWARDS">
      <p className="eyebrow">Unlocked Perks</p>
      <h1 className="title">
        Your <em>rewards.</em>
      </h1>

      {!items && !error && <LoadingPanel text="Loading your rewards…" />}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {items && items.length === 0 && (
        <section className="panel empty-state">
          <h2 style={{ fontSize: 26 }}>No rewards yet</h2>
          <p className="small">Scan the salon QR with your phone camera on your next visit to collect stamps.</p>
          <Link href="/card" className="button lg">
            View my card
          </Link>
        </section>
      )}

      {active.map((r) => (
        <div key={r.id} className="reward-box">
          <div style={{ flex: "1 1 180px" }}>
            <p className="eyebrow" style={{ color: "rgba(244,237,226,0.9)" }}>
              Ready to redeem
            </p>
            <h2 style={{ margin: "0 0 6px", fontFamily: "var(--font-serif)", fontSize: 28 }}>{r.reward_name}</h2>
            <p className="mono" style={{ margin: "0 0 4px" }}>
              {r.redemption_code}
            </p>
            <p className="small" style={{ margin: 0, opacity: 0.92 }}>
              Expires {formatLocalDateTime(r.expires_at)}
            </p>
          </div>
          {r.qr && <img className="qr-sm" src={r.qr} alt={`Reward code ${r.redemption_code}`} />}
        </div>
      ))}

      {past.length > 0 && (
        <section className="panel">
          <h3 style={{ marginTop: 0 }}>Past rewards</h3>
          {past.map((r) => (
            <div className="item" key={r.id}>
              <div>
                <strong>{r.reward_name}</strong>
                <div className="mono muted small">{r.redemption_code}</div>
                {r.void_reason && <div className="muted small">Voided: {r.void_reason}</div>}
              </div>
              <span className={r.status === "redeemed" ? "pill ok" : "pill warn"}>{r.status}</span>
            </div>
          ))}
        </section>
      )}
    </CustomerShell>
  );
}
