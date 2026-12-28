"use client";
import { useEffect, useState } from "react";
import { ApiError, customerFetch } from "../../lib/api";
import { BadgeItem, CustomerShell, LoadingPanel, formatLocalDateTime } from "../../lib/ui";
import { ReviewPrompt, ReviewStatus } from "../../components/ReviewPrompt";

type BadgeShelf = {
  salon_id?: string;
  salon?: string | null;
  google_review_url?: string | null;
  google_review_direct?: boolean;
  google_review_status?: ReviewStatus;
  google_review_supported?: boolean;
  badges: BadgeItem[];
  lifetime_stamps: number;
  next_badge: string | null;
  next_badge_threshold: number | null;
  stamps_to_next_badge: number;
  progress_pct: number;
  referral_count?: number;
  referrals_per_badge?: number;
  referrals_to_next_badge?: number;
};

export default function BadgesPage() {
  const [data, setData] = useState<BadgeShelf | null>(null);
  const [error, setError] = useState("");
  const [reviewDismissed, setReviewDismissed] = useState(false);

  useEffect(() => {
    customerFetch<BadgeShelf>("/api/customer/badges")
      .then((res) => {
        setData(res);
        const earnedCount = res.badges.filter((b) => b.unlocked).length;
        try {
          if (localStorage.getItem(`lf_review_dismissed_${res.salon_id || "s"}_${earnedCount}`) === "1") {
            setReviewDismissed(true);
          }
        } catch {}
      })
      .catch((e) => {
        if (e instanceof ApiError && e.status === 401) {
          window.location.href = "/login";
          return;
        }
        setError((e as Error).message);
      });
  }, []);

  const earnedBadges = data?.badges.filter((b) => b.unlocked) ?? [];

  function dismissReview() {
    setReviewDismissed(true);
    if (!data) return;
    try {
      localStorage.setItem(`lf_review_dismissed_${data.salon_id || "s"}_${earnedBadges.length}`, "1");
    } catch {}
  }

  return (
    <CustomerShell title="BADGES" brandName={data?.salon || undefined}>
      <p className="eyebrow">Lifetime Milestones</p>
      <h1 className="title">
        Your badge <em>shelf.</em>
      </h1>
      <p className="subtitle">Redeeming rewards never removes an earned badge.</p>

      {!data && !error && <LoadingPanel text="Loading your badges…" />}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {data && (
        <>
          <section className="panel">
            <p className="muted small" style={{ marginTop: 0 }}>
              {data.next_badge
                ? `${data.lifetime_stamps} lifetime stamp(s) • ${data.stamps_to_next_badge} more to ${data.next_badge}`
                : `${data.lifetime_stamps} lifetime stamp(s) • Highest VIP tier unlocked!`}
            </p>
            <div
              className="progress-track"
              role="progressbar"
              aria-valuenow={data.progress_pct}
              aria-valuemin={0}
              aria-valuemax={100}
            >
              <div className="progress-fill" style={{ width: `${data.progress_pct}%` }} />
            </div>
            {data.next_badge && (
              <p className="muted small" style={{ margin: "10px 0 0" }}>
                Or invite <strong>{data.referrals_per_badge ?? 3}</strong> friends to visit this salon to complete{" "}
                <strong>{data.next_badge}</strong> ({(data.referral_count ?? 0) % (data.referrals_per_badge ?? 3)}/
                {data.referrals_per_badge ?? 3} visited referrals).
              </p>
            )}
          </section>

          {data.google_review_direct && data.google_review_url && !reviewDismissed && (
            <ReviewPrompt
              salonName={data.salon}
              reviewUrl={data.google_review_url}
              eyebrow="Share your feedback"
              title={`Review ${data.salon || "us"} on Google`}
              subtitle={`Leaving a Google review for ${data.salon || "this salon"} is optional and helps other guests.`}
              onDismiss={dismissReview}
            />
          )}

          <div style={{ display: "grid", gap: 12 }}>
            {data.badges.map((b) => {
              const tone = b.badge.toLowerCase();
              const swatchTone = tone === "bronze" || tone === "silver" || tone === "gold" || tone === "vip" ? tone : "gold";
              return (
                <section
                  key={b.badge}
                  className="panel"
                  style={{
                    margin: 0,
                    borderColor: b.unlocked ? "var(--accent-amber)" : "var(--border-soft)",
                    opacity: b.unlocked ? 1 : 0.72,
                  }}
                >
                  <div className={`lf-badge-swatch ${swatchTone}`} aria-hidden="true" />
                  <div className="row between">
                    <h2 style={{ margin: 0, fontSize: 28 }}>
                      {b.badge}
                    </h2>
                    <span className={b.unlocked ? "pill ok" : "pill"}>
                      {b.unlocked ? "Unlocked" : `${b.threshold}+ stamps`}
                    </span>
                  </div>
                  <p className="muted small" style={{ margin: "6px 0 0" }}>
                    {b.unlocked
                      ? `Earned ${formatLocalDateTime(b.unlocked_at)}`
                      : `Unlocks permanently at ${b.threshold} lifetime stamps.`}
                  </p>
                </section>
              );
            })}
          </div>
        </>
      )}
    </CustomerShell>
  );
}
