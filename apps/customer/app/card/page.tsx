"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, customerFetch } from "../../lib/api";
import { BadgeItem, CustomerShell, LoadingPanel, Stamps, badgePillClass, formatLocalDateTime } from "../../lib/ui";
import { ReviewPrompt, ReviewStatus } from "../../components/ReviewPrompt";

type CardData = {
  customer_id: string;
  member_code: string;
  salon_id: string;
  salon_code?: string;
  salon: string;
  google_review_url?: string | null;
  google_review_direct?: boolean;
  google_review_status?: ReviewStatus;
  google_review_supported?: boolean;
  timezone: string;
  name: string;
  stamps: number;
  lifetime_stamps: number;
  required: number;
  reward: string;
  referral_bonus_stamps: number;
  referral_code?: string | null;
  referral_url: string | null;
  referral_count: number;
  referrals_per_badge?: number;
  referrals_to_next_badge?: number;
  loyalty_badge: string;
  badge_display: string;
  reward_ready: boolean;
  badges: BadgeItem[];
  next_badge: string | null;
  stamps_to_next_badge: number;
  badge_progress_pct: number;
  next_eligible_at: string | null;
  unread_updates_count?: number;
  push_ok?: boolean;
  public_updates?: { id: string; title: string; body: string; created_at: string }[];
};

export default function CardPage() {
  const [card, setCard] = useState<CardData | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [legacyToken, setLegacyToken] = useState("");
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState("");
  const [canShare, setCanShare] = useState(false);

  useEffect(() => {
    setCanShare(typeof navigator !== "undefined" && typeof navigator.share === "function");
  }, []);

  function fullReferralUrl(raw: string): string {
    if (/^https?:\/\//i.test(raw)) return raw;
    if (typeof window !== "undefined") {
      return new URL(raw.startsWith("/") ? raw : `/${raw}`, window.location.origin).toString();
    }
    return raw;
  }

  async function copyInviteLink(raw: string) {
    const url = fullReferralUrl(raw);
    setCopyError("");
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(url);
      } else {
        throw new Error("clipboard_unavailable");
      }
      setCopied(true);
      setTimeout(() => setCopied(false), 2500);
    } catch {
      try {
        const ta = document.createElement("textarea");
        ta.value = url;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.left = "-9999px";
        document.body.appendChild(ta);
        ta.select();
        const ok = document.execCommand("copy");
        document.body.removeChild(ta);
        if (!ok) throw new Error("exec_failed");
        setCopied(true);
        setTimeout(() => setCopied(false), 2500);
      } catch {
        setCopyError("Long-press the link above to copy it.");
      }
    }
  }

  async function shareInviteLink(raw: string, salonName: string) {
    const url = fullReferralUrl(raw);
    try {
      await navigator.share({
        title: `Join ${salonName}`,
        text: `Get your stamp card at ${salonName} using my invite link:`,
        url,
      });
    } catch {}
  }

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const d = await customerFetch<CardData>("/api/customer/card");
      setCard(d);
      setError("");
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        const hashTok = window.location.hash.slice(1).trim();
        if (hashTok) {
          setLegacyToken(hashTok);
          setLoading(false);
          return;
        }
        try {
          const me = await customerFetch<{ account: object | null }>("/api/customer/auth/me", { skipRefresh: true });
          if (me.account) {
            window.location.href = "/my-salons";
            return;
          }
        } catch {}
        window.location.href = "/login";
        return;
      }
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (legacyToken && !card) {
    return (
      <CustomerShell title="CLAIM CARD" showNav={false}>
        <section className="panel">
          <p className="eyebrow">Legacy Card Detected</p>
          <h1 className="title" style={{ fontSize: 34 }}>
            Claim your <em>account.</em>
          </h1>
          <p className="subtitle">
            We&apos;ve moved to secure email sign-in. Verify your registered email to keep all your stamps, rewards, and
            badges.
          </p>
          <Link className="button lg" href={`/login?claimToken=${encodeURIComponent(legacyToken)}`}>
            Claim this card via email OTP
          </Link>
        </section>
      </CustomerShell>
    );
  }

  return (
    <CustomerShell title="CARD" brandName={card?.salon}>
      {loading && !card && <LoadingPanel text="Loading your stamp card…" />}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {card && (
        <>
          <section className="card">
            <p className="eyebrow">
              {card.salon}
              {card.salon_code ? ` · ${card.salon_code}` : ""}
            </p>
            <h2>{card.name}</h2>
            <div className="row" style={{ justifyContent: "center", gap: 8, margin: "8px 0 4px" }}>
              <span className="pill mono" title="Show or tell this ID to salon staff to verify">
                ID: {card.member_code}
              </span>
              <span className={badgePillClass(card.loyalty_badge, card.reward_ready)}>{card.badge_display}</span>
            </div>
            <Stamps filled={card.stamps} total={card.required} />
            <p style={{ margin: "0 0 6px" }}>
              {card.reward_ready
                ? `Reward ready: ${card.reward}`
                : `${Math.max(0, card.required - card.stamps)} more stamp${card.required - card.stamps === 1 ? "" : "s"} to ${card.reward}`}
            </p>
            {card.next_eligible_at && (
              <p className="pill" style={{ marginTop: 8 }}>
                Next stamp after {formatLocalDateTime(card.next_eligible_at, card.timezone)}
              </p>
            )}
            <p className="muted small" style={{ margin: "16px 0 0" }}>
              To collect a stamp, scan the salon QR with your phone camera.
            </p>
          </section>

          <section className="panel">
            <div className="row between">
              <h2 style={{ margin: 0, fontSize: 24 }}>Badge progress</h2>
              <Link href="/badges" className="small" style={{ minHeight: 44, display: "inline-flex", alignItems: "center" }}>
                View shelf →
              </Link>
            </div>
            <p className="muted small" style={{ margin: "4px 0 0" }}>
              {card.next_badge
                ? `${card.lifetime_stamps} lifetime stamp(s) • ${card.stamps_to_next_badge} more to ${card.next_badge}`
                : `${card.lifetime_stamps} lifetime stamp(s) • Top VIP badge unlocked`}
            </p>
            <div
              className="progress-track"
              role="progressbar"
              aria-valuenow={card.badge_progress_pct}
              aria-valuemin={0}
              aria-valuemax={100}
            >
              <div className="progress-fill" style={{ width: `${card.badge_progress_pct}%` }} />
            </div>
            <div className="row between" style={{ marginTop: 10 }}>
              <Link href="/history" className="button secondary" style={{ flex: 1, whiteSpace: "nowrap" }}>
                History
              </Link>
              <Link href="/my-salons" className="button secondary" style={{ flex: 1, whiteSpace: "nowrap" }}>
                My Salons
              </Link>
            </div>
          </section>

          <section className="panel" aria-label="Salon updates">
            <div className="row between" style={{ marginBottom: 4 }}>
              <h2 style={{ margin: 0, fontSize: 24 }}>
                Salon updates
                {(card.unread_updates_count ?? 0) > 0 && (
                  <span className="pill ok" style={{ marginLeft: 8 }}>
                    {card.unread_updates_count} new
                  </span>
                )}
              </h2>
              <Link href="/updates" className="small" style={{ minHeight: 44, display: "inline-flex", alignItems: "center" }}>
                Inbox →
              </Link>
            </div>
            {card.public_updates && card.public_updates.length > 0 ? (
              card.public_updates.slice(0, 2).map((u) => (
                <div className="item" key={u.id} style={{ display: "block" }}>
                  <strong>{u.title}</strong>
                  <p className="muted small" style={{ margin: "4px 0 0" }}>
                    {u.body}
                  </p>
                </div>
              ))
            ) : (
              <p className="muted small" style={{ margin: "4px 0 0" }}>
                Read offers and visit reminders anytime in your <Link href="/updates">Updates inbox</Link>.
              </p>
            )}
          </section>

          {card.google_review_direct && card.google_review_url && (
            <ReviewPrompt
              salonName={card.salon}
              reviewUrl={card.google_review_url}
              eyebrow="Share your feedback"
              title={`Review ${card.salon} on Google`}
              subtitle={`Thanks for visiting ${card.salon}! Leaving a Google review is optional and helps other guests.`}
            />
          )}

          {card.referral_url && (
            <section className="panel">
              <h2 style={{ fontSize: 24 }}>Bring a friend</h2>
              <p className="muted small" style={{ marginTop: 0 }}>
                Earn <strong>{card.referral_bonus_stamps}</strong> bonus {card.referral_bonus_stamps === 1 ? "stamp" : "stamps"} per friend who visits, and complete your{" "}
                <strong>next badge</strong> after every <strong>{card.referrals_per_badge ?? 3}</strong> friends who
                visit this salon.
                <br />
                {card.next_badge
                  ? `${card.referral_count} completed • ${card.referrals_to_next_badge ?? Math.max(1, 3 - (card.referral_count % 3))} more referral${(card.referrals_to_next_badge ?? 3) === 1 ? "" : "s"} to unlock ${card.next_badge}`
                  : `${card.referral_count} completed • Highest VIP badge unlocked!`}
              </p>
              {card.referral_code && (
                <p className="small" style={{ margin: "0 0 8px" }}>
                  Code: <span className="pill mono">{card.referral_code}</span>
                </p>
              )}
              <input
                type="text"
                className="field mono"
                readOnly
                aria-label="Referral invite link"
                value={fullReferralUrl(card.referral_url)}
                onFocus={(e) => e.currentTarget.select()}
                style={{ fontSize: 13, marginBottom: 10 }}
              />
              {copyError && (
                <p className="muted small" role="status" style={{ margin: "0 0 8px" }}>
                  {copyError}
                </p>
              )}
              <div className="row" style={{ gap: 8 }}>
                <button
                  type="button"
                  className="button secondary lg"
                  style={{ flex: 1 }}
                  onClick={() => void copyInviteLink(card.referral_url!)}
                >
                  {copied ? "Invite link copied" : "Copy invite link"}
                </button>
                {canShare && (
                  <button
                    type="button"
                    className="button lg"
                    style={{ flex: 1 }}
                    onClick={() => void shareInviteLink(card.referral_url!, card.salon)}
                  >
                    Share
                  </button>
                )}
              </div>
            </section>
          )}
        </>
      )}
    </CustomerShell>
  );
}
