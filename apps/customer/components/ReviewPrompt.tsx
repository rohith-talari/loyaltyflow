"use client";
import { customerFetch } from "../lib/api";

export type ReviewStatus = "pending" | "approved" | "rejected" | null | undefined;

export function ReviewPrompt({
  salonName,
  reviewUrl,
  visitId,
  eyebrow = "Share your feedback",
  title,
  subtitle,
  onDismiss,
}: {
  salonName?: string | null;
  reviewUrl?: string | null;
  visitId?: string | null;
  status?: ReviewStatus;
  supported?: boolean;
  eyebrow?: string;
  title: string;
  subtitle?: string;
  onStatusChange?: (next: ReviewStatus) => void;
  onDismiss?: () => void;
}) {
  if (!reviewUrl) return null;
  const label = salonName || "this salon";

  function handleClick() {
    // Record button click only — never claims a review was posted or grants stamps/rewards.
    void customerFetch("/api/customer/reviews/click", {
      body: visitId ? { visit_id: visitId } : {},
      skipRefresh: true,
    }).catch(() => {});
  }

  return (
    <section className="review-notice" role="region" aria-label="Review us on Google">
      <p className="eyebrow" style={{ margin: 0, color: "#f0cf7b" }}>
        {eyebrow}
      </p>
      <h3 className="review-notice-title">{title}</h3>
      <p className="muted small" style={{ margin: "0 0 14px" }}>
        {subtitle || `Enjoyed your visit to ${label}? Share honest feedback anytime on Google.`}
      </p>

      <a
        className="button lg"
        href={reviewUrl}
        target="_blank"
        rel="noopener noreferrer"
        onClick={handleClick}
      >
        Review us on Google ↗
      </a>

      <p className="muted small" style={{ margin: "10px 0 0", fontSize: 11 }}>
        Reviews are completely voluntary and never affect your stamps, badges, or rewards.
      </p>

      {onDismiss && (
        <button type="button" className="link-dismiss" onClick={onDismiss}>
          Maybe later
        </button>
      )}
    </section>
  );
}
