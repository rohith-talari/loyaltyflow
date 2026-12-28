"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  ApiError,
  clearJustSignedUp,
  clearPendingScan,
  customerFetch,
  generateIdempotencyKey,
  peekJustSignedUp,
  readPendingRef,
  readPendingScan,
  savePendingRef,
  savePendingScan,
} from "../../lib/api";
import { AddToHomeScreen, CustomerShell, Stamps, formatLocalDateTime } from "../../lib/ui";
import { ReviewPrompt, ReviewStatus } from "../../components/ReviewPrompt";
import { PushOptInCard } from "../../components/PushOptInCard";

type ScanResult = {
  already_stamped: boolean;
  member_code: string;
  salon_id?: string;
  salon_name: string | null;
  google_review_url?: string | null;
  google_review_direct?: boolean;
  google_review_status?: ReviewStatus;
  google_review_supported?: boolean;
  timezone: string | null;
  stamps: number;
  lifetime_stamps: number;
  required: number;
  program_reward_name: string | null;
  loyalty_badge: string;
  badge_display: string;
  reward_ready: boolean;
  newly_unlocked_badges: string[];
  next_badge: string | null;
  stamps_to_next_badge: number;
  badge_progress_pct: number;
  reward_unlocked: boolean;
  reward_name: string | null;
  reward_code: string | null;
  distance_meters: number | null;
  next_eligible_at: string | null;
};

type FriendlyError = {
  kind:
    | "expired_after_signup"
    | "expired"
    | "cooldown"
    | "too_far"
    | "weak_accuracy"
    | "location_blocked"
    | "gps_off"
    | "location_timeout"
    | "location_unavailable"
    | "salon_location_not_set"
    | "wrong_salon"
    | "offline"
    | "generic";
  eyebrow: string;
  title: string;
  message: string;
  actionLabel: string;
  actionHref?: string;
  salonName?: string;
  showLocationSteps?: boolean;
  showBronzeBadge?: boolean;
};

function badgeClass(tier: string): string {
  const k = tier.toLowerCase();
  if (k === "vip") return "badge-hero vip";
  if (k === "gold") return "badge-hero gold";
  if (k === "silver") return "badge-hero silver";
  return "badge-hero bronze";
}

function mapGeolocationError(err: GeolocationPositionError | { code?: number }): FriendlyError {
  if (err && err.code === 1) {
    return {
      kind: "location_blocked",
      eyebrow: "Location blocked",
      title: "Location permission is blocked",
      message: "Allow location so we can confirm you are inside the salon, then tap Try again.",
      actionLabel: "Try again",
      showLocationSteps: true,
    };
  }
  if (err && err.code === 2) {
    return {
      kind: "gps_off",
      eyebrow: "GPS off",
      title: "Your phone's GPS is off",
      message: "Turn on Location / GPS services with Precise location enabled, then tap Try again.",
      actionLabel: "Try again",
      showLocationSteps: true,
    };
  }
  if (err && err.code === 3) {
    return {
      kind: "location_timeout",
      eyebrow: "Timed out",
      title: "Location check timed out",
      message: "We tried twice to get a fresh GPS reading. Step closer to a window or door and tap Try again.",
      actionLabel: "Try again",
      showLocationSteps: true,
    };
  }
  return {
    kind: "location_unavailable",
    eyebrow: "Location unavailable",
    title: "Couldn't find your location",
    message: "Turn on location services, step closer to a window if needed, and try again.",
    actionLabel: "Try again",
    showLocationSteps: true,
  };
}

function getFreshPosition(timeoutMs = 15000): Promise<GeolocationPosition> {
  return new Promise((resolve, reject) => {
    navigator.geolocation.getCurrentPosition(resolve, reject, {
      enableHighAccuracy: true,
      timeout: timeoutMs,
      maximumAge: 0,
    });
  });
}

function mapApiError(e: unknown, justSignedUp: boolean): FriendlyError {
  if (e instanceof ApiError) {
    if (e.isNetworkError || e.code === "network_error") {
      return {
        kind: "offline",
        eyebrow: "Offline",
        title: "No internet connection",
        message: "Check your mobile data or Wi-Fi and try again.",
        actionLabel: "Try again",
      };
    }

    const tz = typeof e.data.timezone === "string" ? e.data.timezone : undefined;
    const salonName = typeof e.data.salon_name === "string" ? e.data.salon_name : "the salon";
    const nextEligible = typeof e.data.next_eligible_at === "string" ? e.data.next_eligible_at : null;
    const distance = typeof e.data.distance_meters === "number" ? Math.round(e.data.distance_meters) : null;
    const radius = typeof e.data.radius_meters === "number" ? Math.round(e.data.radius_meters) : null;
    const accuracy = typeof e.data.accuracy_meters === "number" ? Math.round(e.data.accuracy_meters) : null;
    const maxAccuracy = typeof e.data.max_accuracy_meters === "number" ? Math.round(e.data.max_accuracy_meters) : null;

    if (e.status === 410 || e.code === "qr_expired") {
      if (justSignedUp) {
        return {
          kind: "expired_after_signup",
          eyebrow: "Account saved",
          title: "Please scan again",
          message:
            "Your account and Bronze badge are safe. The salon QR expired while you signed up — scan the new QR on screen for your first stamp.",
          actionLabel: "View my card",
          actionHref: "/card",
          showBronzeBadge: true,
        };
      }
      return {
        kind: "expired",
        eyebrow: "Expired QR",
        title: "This QR expired",
        message: "Scan the latest QR on the salon screen to collect your stamp.",
        actionLabel: "View my card",
        actionHref: "/card",
      };
    }

    if (e.code === "cooldown_active") {
      const returnAt = nextEligible ? formatLocalDateTime(nextEligible, tz) : "tomorrow";
      return {
        kind: "cooldown",
        eyebrow: "Already stamped",
        title: "Already stamped today",
        message: `You can collect your next stamp after ${returnAt}.`,
        actionLabel: "View my card",
        actionHref: "/card",
        salonName: typeof e.data.salon_name === "string" ? e.data.salon_name : undefined,
      };
    }

    if (e.code === "weak_accuracy" || e.code === "invalid_accuracy") {
      return {
        kind: "weak_accuracy",
        eyebrow: "Weak GPS signal",
        title: "Location accuracy is too weak",
        message: accuracy
          ? `Your phone reported ±${accuracy} m accuracy${maxAccuracy ? ` (need within ±${maxAccuracy} m)` : ""}. Enable Precise location, step near a window, and try again.`
          : "We couldn't get a precise GPS reading. Enable Precise location, step near a window, and try again.",
        actionLabel: "Try again",
        showLocationSteps: true,
        salonName: typeof e.data.salon_name === "string" ? e.data.salon_name : undefined,
      };
    }

    if (e.code === "salon_mismatch") {
      return {
        kind: "wrong_salon",
        eyebrow: "Different salon",
        title: "Wrong salon account",
        message: "This QR is for a different salon than the account you're signed into.",
        actionLabel: "View my card",
        actionHref: "/card",
      };
    }

    if (e.code === "out_of_range") {
      return {
        kind: "too_far",
        eyebrow: "Too far away",
        title: "Move closer to the salon",
        message: distance
          ? `You look about ${distance} m away from ${salonName}${radius ? ` (must be within ${radius} m)` : ""}. Step inside and try again.`
          : `Step inside ${salonName} and try again.`,
        actionLabel: "Try again",
        salonName: typeof e.data.salon_name === "string" ? e.data.salon_name : undefined,
      };
    }

    if (e.code === "salon_location_not_set") {
      return {
        kind: "salon_location_not_set",
        eyebrow: "Setup needed",
        title: "Salon location isn't set",
        message: "Ask the salon staff to save their location in Settings, then try again.",
        actionLabel: "Try again",
      };
    }

    if (e.status === 403) {
      return {
        kind: "generic",
        eyebrow: "Access blocked",
        title: "Couldn't add your stamp",
        message: e.message || "Please try again or ask salon staff for help.",
        actionLabel: "Try again",
      };
    }
  }

  return {
    kind: "generic",
    eyebrow: "Try again",
    title: "Couldn't add your stamp",
    message: "Something got in the way. Please try again.",
    actionLabel: "Try again",
  };
}

export default function ScanPage() {
  const [salonId, setSalonId] = useState("");
  const [qrToken, setQrToken] = useState("");
  const [missingQr, setMissingQr] = useState(false);
  const [statusMsg, setStatusMsg] = useState("Checking your account…");
  const [busy, setBusy] = useState(true);
  const [joiningSalon, setJoiningSalon] = useState(false);
  const [needsJoinSalon, setNeedsJoinSalon] = useState(false);
  const [needsLocationConsent, setNeedsLocationConsent] = useState(false);
  const [targetSalonInfo, setTargetSalonInfo] = useState<{ name: string; reward_name?: string; stamps_required?: number } | null>(null);
  const [friendlyError, setFriendlyError] = useState<FriendlyError | null>(null);
  const [result, setResult] = useState<ScanResult | null>(null);
  const [wasNewSignup, setWasNewSignup] = useState(false);
  const [reviewDismissed, setReviewDismissed] = useState(false);
  const autoAttempted = useRef(false);
  const attemptKeyRef = useRef<string>("");
  const actionLockRef = useRef(false);

  const attemptStamp = useCallback(async (sid: string, tok: string, opts: { skipPrompt?: boolean } = {}) => {
    if (actionLockRef.current) return;
    actionLockRef.current = true;
    setBusy(true);
    setNeedsJoinSalon(false);
    setNeedsLocationConsent(false);
    setFriendlyError(null);
    setResult(null);
    setStatusMsg("Checking your account…");
    savePendingScan(sid, tok);

    try {
      const [me, pub] = await Promise.all([
        customerFetch<{ has_salon_card?: boolean | null }>(
          `/api/customer/auth/me?compact=1&salon=${encodeURIComponent(sid)}`
        ),
        customerFetch<{ name: string; reward_name: string; stamps_required: number }>(
          `/api/salons/${encodeURIComponent(sid)}/public`,
          { skipRefresh: true }
        ).catch(() => null),
      ]);
      if (pub) setTargetSalonInfo(pub);
      if (me.has_salon_card === false) {
        setNeedsJoinSalon(true);
        setBusy(false);
        actionLockRef.current = false;
        return;
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        const ref = readPendingRef(sid);
        const qp = new URLSearchParams({ salon: sid, token: tok });
        if (ref) qp.set("ref", ref);
        window.location.replace(`/join?${qp.toString()}`);
        return;
      }
      setFriendlyError(mapApiError(e, false));
      setBusy(false);
      actionLockRef.current = false;
      return;
    }

    const justSignedUp = peekJustSignedUp();
    setWasNewSignup(justSignedUp);

    if (!opts.skipPrompt) {
      setNeedsLocationConsent(true);
      setBusy(false);
      actionLockRef.current = false;
      return;
    }

    setStatusMsg("Getting a fresh high-accuracy GPS reading…");
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      setFriendlyError({
        kind: "location_unavailable",
        eyebrow: "Location unavailable",
        title: "Location isn't available",
        message: "Open this link in Chrome or Safari with location turned on, then try again.",
        actionLabel: "Try again",
        showLocationSteps: true,
      });
      setBusy(false);
      actionLockRef.current = false;
      return;
    }

    let pos: GeolocationPosition | null = null;
    let lastGeoErr: GeolocationPositionError | null = null;
    for (let attempt = 0; attempt < 2; attempt++) {
      if (attempt === 1) {
        setStatusMsg("Retrying location check for a stronger GPS signal…");
      }
      try {
        pos = await getFreshPosition(15000);
        break;
      } catch (geoErr) {
        lastGeoErr = geoErr as GeolocationPositionError;
        if (lastGeoErr.code === 1) break;
      }
    }
    if (!pos) {
      setFriendlyError(mapGeolocationError(lastGeoErr || {}));
      setBusy(false);
      actionLockRef.current = false;
      return;
    }

    setStatusMsg("Adding your stamp…");
    if (!attemptKeyRef.current) {
      attemptKeyRef.current = generateIdempotencyKey();
    }

    try {
      const data = await customerFetch<ScanResult>("/api/customer/scan", {
        idempotencyKey: attemptKeyRef.current,
        body: {
          salon_id: sid,
          qr_token: tok,
          latitude: pos.coords.latitude,
          longitude: pos.coords.longitude,
          accuracy_meters: pos.coords.accuracy,
        },
      });
      clearPendingScan();
      clearJustSignedUp();
      setResult(data);
    } catch (e) {
      if (e instanceof ApiError && e.code === "not_joined_salon") {
        setNeedsJoinSalon(true);
        setBusy(false);
        actionLockRef.current = false;
        return;
      }
      if (e instanceof ApiError && (e.status === 410 || e.code === "qr_expired" || e.code === "cooldown_active")) {
        clearPendingScan();
        clearJustSignedUp();
      }
      if (e instanceof ApiError && e.code !== "network_error") {
        attemptKeyRef.current = "";
      }
      setFriendlyError(mapApiError(e, justSignedUp));
    } finally {
      setBusy(false);
      actionLockRef.current = false;
    }
  }, []);

  const joinThisSalonAndStamp = useCallback(async () => {
    if (actionLockRef.current || !salonId) return;
    actionLockRef.current = true;
    setJoiningSalon(true);
    setFriendlyError(null);
    try {
      const ref = readPendingRef(salonId);
      await customerFetch("/api/customer/auth/join-salon", {
        body: {
          salon_id: salonId,
          ...(ref ? { ref } : {}),
        },
      });
      setNeedsJoinSalon(false);
      setJoiningSalon(false);
      actionLockRef.current = false;
      await attemptStamp(salonId, qrToken);
    } catch (e) {
      setJoiningSalon(false);
      actionLockRef.current = false;
      setFriendlyError(mapApiError(e, false));
    }
  }, [attemptStamp, qrToken, salonId]);

  useEffect(() => {
    const p = new URLSearchParams(window.location.search);
    let sid = p.get("salon") || p.get("salonId") || "";
    let tok = p.get("token") || "";
    const urlRef = (p.get("ref") || "").trim().toUpperCase().slice(0, 16);

    if (sid && tok) {
      savePendingScan(sid, tok);
    } else {
      const saved = readPendingScan();
      if (saved) {
        sid = sid || saved.salonId;
        tok = tok || saved.qrToken;
      }
    }
    if (sid && urlRef) {
      savePendingRef(sid, urlRef);
    }

    if (!sid || !tok) {
      setMissingQr(true);
      setBusy(false);
      return;
    }

    setSalonId(sid);
    setQrToken(tok);
    if (!autoAttempted.current) {
      autoAttempted.current = true;
      void attemptStamp(sid, tok);
    }
  }, [attemptStamp]);

  const showFirstStampOffer = Boolean(result && !result.already_stamped && result.lifetime_stamps === 1);
  const rewardLabel = result?.program_reward_name || "your free reward";
  const remainingForReward = result ? Math.max(0, result.required - result.stamps) : 0;

  return (
    <CustomerShell
      title="CHECK-IN"
      brandName={result?.salon_name ?? friendlyError?.salonName ?? undefined}
      showNav={!busy}
    >
      {missingQr && (
        <section className="card">
          <p className="eyebrow">Stamp Check-In</p>
          <h2>Scan the salon QR</h2>
          <p className="muted small" style={{ margin: "10px 0 20px" }}>
            Open your phone&apos;s normal camera and point it at the QR code on the salon screen.
          </p>
          <Link className="button lg" href="/card">
            View my card
          </Link>
        </section>
      )}

      {!missingQr && busy && (
        <section className="card" role="status" aria-live="polite">
          <p className="eyebrow">Just a moment</p>
          <h2>Collecting your stamp</h2>
          <p className="muted small" style={{ margin: "10px 0 0" }}>
            {statusMsg}
          </p>
          <div className="skeleton" style={{ width: "68%", margin: "18px auto 8px" }} />
          <div className="skeleton" style={{ width: "48%", margin: "8px auto" }} />
        </section>
      )}

      {!missingQr && !busy && needsJoinSalon && (
        <section className="card" role="status" aria-live="polite">
          <p className="eyebrow">Welcome back</p>
          <h2>Join {targetSalonInfo?.name ?? "this salon"}</h2>
          <p className="muted small" style={{ margin: "10px 0 18px" }}>
            You&apos;re already signed in. Tap once to start a separate stamp card here — earn{" "}
            <strong>{targetSalonInfo?.reward_name ?? "a free reward"}</strong> after{" "}
            <strong>{targetSalonInfo?.stamps_required ?? 8}</strong> visits.
          </p>
          <button
            type="button"
            className="button lg"
            disabled={joiningSalon}
            onClick={() => void joinThisSalonAndStamp()}
          >
            {joiningSalon ? "Joining…" : "Join this salon & collect stamp"}
          </button>
          <Link className="button secondary lg" href="/my-salons" style={{ marginTop: 10 }}>
            My Cards
          </Link>
        </section>
      )}

      {!missingQr && !busy && !needsJoinSalon && needsLocationConsent && (
        <section className="card" role="dialog" aria-labelledby="loc-why-title">
          <p className="eyebrow">One quick check</p>
          <h2 id="loc-why-title">Confirm you&apos;re at {targetSalonInfo?.name ?? "the salon"}</h2>
          <p className="muted small" style={{ margin: "10px 0 18px" }}>
            We check your location once to confirm you&apos;re inside the salon before adding your stamp. We don&apos;t
            save your location history.
          </p>
          <button
            type="button"
            className="button lg"
            onClick={() => void attemptStamp(salonId, qrToken, { skipPrompt: true })}
          >
            Allow location &amp; collect stamp
          </button>
          <Link className="button secondary lg" href="/card" style={{ marginTop: 10 }}>
            Not now
          </Link>
        </section>
      )}

      {!missingQr && !busy && !needsJoinSalon && !needsLocationConsent && friendlyError && (
        <section className="card" role="alert">
          <p className="eyebrow">{friendlyError.eyebrow}</p>
          <h2>{friendlyError.title}</h2>
          {friendlyError.showBronzeBadge && (
            <div>
              <span className="badge-hero bronze">Bronze badge unlocked</span>
            </div>
          )}
          <p className="muted small" style={{ margin: "10px 0 18px" }}>
            {friendlyError.message}
          </p>

          {friendlyError.showLocationSteps && (
            <div className="steps-list">
              <div>
                <h3>Android (Chrome)</h3>
                <p>Tap the lock or tune icon beside the address bar → Permissions → Location → Allow.</p>
              </div>
              <div>
                <h3>iPhone (Safari)</h3>
                <p>Open Settings → Privacy &amp; Security → Location Services → Safari Websites → While Using.</p>
              </div>
            </div>
          )}

          {friendlyError.actionHref ? (
            <Link className="button lg" href={friendlyError.actionHref}>
              {friendlyError.actionLabel}
            </Link>
          ) : (
            <button
              type="button"
              className="button lg"
              onClick={() => void attemptStamp(salonId, qrToken, { skipPrompt: true })}
            >
              {friendlyError.actionLabel}
            </button>
          )}
        </section>
      )}

      {!missingQr && !busy && result && (
        <>
          <section className="card stamp-pop" role="status" aria-live="polite">
            <p className="eyebrow">
              {result.already_stamped
                ? "Already stamped today"
                : wasNewSignup || result.lifetime_stamps === 1
                  ? "Welcome — first stamp added"
                  : "Stamp added"}
            </p>
            <h2>
              {result.already_stamped
                ? "Already checked in"
                : result.reward_unlocked
                  ? "Reward unlocked!"
                  : "You're stamped!"}
            </h2>

            {result.already_stamped && result.next_eligible_at && (
              <p className="muted small" style={{ margin: "8px 0 4px" }}>
                Come back after {formatLocalDateTime(result.next_eligible_at, result.timezone ?? undefined)} for your
                next stamp.
              </p>
            )}

            <div className="row" style={{ justifyContent: "center", gap: 8, flexWrap: "wrap", margin: "8px 0 4px" }}>
              <span className={badgeClass(result.loyalty_badge)}>{result.loyalty_badge} badge</span>
              <span className="pill mono">ID: {result.member_code}</span>
            </div>

            {result.newly_unlocked_badges.length > 0 && !result.already_stamped && (
              <p className="toast ok" style={{ margin: "12px 0 4px" }}>
                New badge: <strong>{result.newly_unlocked_badges.join(", ")}</strong>
              </p>
            )}

            <Stamps filled={result.stamps} total={result.required} animate={!result.already_stamped} />

            <p style={{ margin: "0 0 6px", fontWeight: 500 }}>
              {result.stamps} of {result.required} stamps
            </p>

            {result.reward_unlocked && result.reward_name ? (
              <div className="toast ok" style={{ margin: "12px 0" }}>
                <strong>{result.reward_name}</strong> is ready. Show code{" "}
                <span className="mono">{result.reward_code}</span> at the counter.
              </div>
            ) : (
              <p className="muted small" style={{ margin: "0 0 10px" }}>
                {result.reward_ready
                  ? `Your reward is ready: ${rewardLabel}`
                  : `${remainingForReward} more stamp${remainingForReward === 1 ? "" : "s"} to ${rewardLabel}`}
              </p>
            )}

            <div className="stat-summary">
              <div className="row between" style={{ gap: 6 }}>
                <span className="small" style={{ color: "var(--text-warm)", fontWeight: 500 }}>
                  {result.next_badge ? `Next badge: ${result.next_badge}` : "Top badge reached"}
                </span>
                <span className="small muted">
                  {result.next_badge ? `${result.stamps_to_next_badge} to go` : "VIP"}
                </span>
              </div>
              <div
                className="progress-track"
                role="progressbar"
                aria-valuenow={result.badge_progress_pct}
                aria-valuemin={0}
                aria-valuemax={100}
                style={{ marginBottom: 4 }}
              >
                <div className="progress-fill" style={{ width: `${result.badge_progress_pct}%` }} />
              </div>
            </div>

            <div style={{ display: "grid", gap: 10 }}>
              <Link className="button lg" href="/card">
                View my card
              </Link>
              <Link
                className="button secondary lg"
                href={`/menu?salon=${encodeURIComponent(result.salon_id || salonId)}`}
              >
                View {result.salon_name ? `${result.salon_name} ` : ""}menu
              </Link>
            </div>
          </section>

          {result.google_review_direct && result.google_review_url && !reviewDismissed && (
              <ReviewPrompt
                salonName={result.salon_name}
                reviewUrl={result.google_review_url}
                visitId={(result as { visit_id?: string }).visit_id}
                eyebrow="Share your feedback"
                title={`Review ${result.salon_name || "us"} on Google`}
                subtitle={`Thanks for visiting ${result.salon_name || "the salon"}! Leaving a Google review is optional and helps other guests.`}
                onDismiss={() => setReviewDismissed(true)}
              />
            )}

          <PushOptInCard salonName={result.salon_name} mode="prompt" />

          <AddToHomeScreen eligible={showFirstStampOffer} />
        </>
      )}
    </CustomerShell>
  );
}
