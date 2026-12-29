"use client";
import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { HeroBackdrop } from "../components/HeroBackdrop";
import { customerFetch } from "../lib/api";

const OWNER_BASE_URL = (
  process.env.NEXT_PUBLIC_OWNER_APP_URL ||
  (process.env.NEXT_PUBLIC_MULTI_SERVICE === "1" ? "/owner" : "https://loyalityflow-owner.onrender.com")
).replace(/\/$/, "");

export default function HomePage() {
  const [splitting, setSplitting] = useState(false);
  const [hideLoader, setHideLoader] = useState(false);
  const [selectedTier, setSelectedTier] = useState("");
  const [salonId, setSalonId] = useState("");
  const [referralCode, setReferralCode] = useState("");

  useEffect(() => {
    customerFetch<{ customer: object | null; salons?: object[] }>("/api/customer/auth/me", { skipRefresh: true })
      .then((res) => {
        window.location.href = res.customer ? "/card" : "/my-salons";
      })
      .catch(() => {});

    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      setHideLoader(true);
      return;
    }

    const t1 = window.setTimeout(() => setSplitting(true), 600);
    const t2 = window.setTimeout(() => setHideLoader(true), 1300);
    return () => {
      window.clearTimeout(t1);
      window.clearTimeout(t2);
    };
  }, []);

  function pickTier(label: string) {
    setSelectedTier(label);
    document.getElementById("join")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function handleJoinSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const id = salonId.trim();
    if (!id) return;
    const params = new URLSearchParams({ salon: id });
    const ref = referralCode.trim().toUpperCase();
    if (ref) params.set("ref", ref);
    window.location.href = `/join?${params.toString()}`;
  }

  return (
    <div className="brut-page">
      {/* PRELOADER / INTRO ANIMATION (REAL LOYALTYFLOW BADGE CARDS) */}
      <div
        className={`brut-preloader${splitting ? " splitting" : ""}${hideLoader ? " hidden-loader" : ""}`}
        aria-hidden="true"
      >
        <div className="brut-loader-stage">
          <div className="brut-loader-card c1 brut-metal-bronze">
            <div className="brut-card-row">
              <span className="brut-card-label">LOYALTYFLOW</span>
              <span className="brut-card-pill">Bronze</span>
            </div>
            <div className="brut-card-row end">
              <div className="brut-chip" />
              <span className="brut-card-metric">ON SIGNUP</span>
            </div>
          </div>

          <div className="brut-loader-card c2 brut-metal-silver">
            <div className="brut-card-row">
              <span className="brut-card-label">LOYALTYFLOW</span>
              <span className="brut-card-pill">Silver</span>
            </div>
            <div className="brut-card-row end">
              <div className="brut-chip" />
              <span className="brut-card-metric">4 VISITS</span>
            </div>
          </div>

          <div className="brut-loader-card c3 brut-metal-black">
            <div className="brut-card-row">
              <span className="brut-card-label" style={{ fontWeight: 700, fontSize: 14 }}>
                LOYALTYFLOW<sup style={{ fontSize: 9, fontWeight: 400 }}>®</sup>
              </span>
              <span className="brut-card-pill vip">VIP</span>
            </div>
            <div className="brut-card-row end">
              <div className="brut-chip" />
              <div style={{ textAlign: "right" }}>
                <p style={{ margin: 0, fontSize: 9, letterSpacing: "0.22em", textTransform: "uppercase", color: "#a3a3a3" }}>
                  Black Tier
                </p>
                <p className="brut-card-metric" style={{ margin: "2px 0 0" }}>
                  16 VISITS
                </p>
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* HERO SECTION */}
      <section id="home" className="brut-hero">
        <HeroBackdrop parallaxTargetId="hero-marquee-parallax" />

        <div id="hero-marquee-parallax" className="brut-hero-marquee-wrap">
          <div className="brut-marquee">
            <span className="brut-hero-word">LoyaltyFlow</span>
            <span className="brut-hero-word">LoyaltyFlow</span>
            <span className="brut-hero-word">LoyaltyFlow</span>
            <span className="brut-hero-word">LoyaltyFlow</span>
          </div>
        </div>

        <div className="brut-hero-bottom">
          <p className="brut-hero-tagline">Scan once. Collect stamps. Unlock real rewards.</p>
          <p className="brut-hero-sub">Multi-Salon Loyalty, Menus &amp; Email Updates</p>
          <div className="brut-hero-ctas">
            <Link href="/login" className="brut-btn-white">
              My Cards Login <span>↗</span>
            </Link>
            <a href={`${OWNER_BASE_URL}/signup`} className="brut-btn-ghost">
              Register Your Salon
            </a>
          </div>
          <a href="#about" className="brut-scroll-anchor">
            Scroll for more <span>↗</span>
          </a>
        </div>
      </section>

      {/* VALUE PROPOSITION / HOW LOYALTYFLOW WORKS */}
      <section id="about" className="brut-about">
        <h2 className="brut-editorial">
          Built for salons that want repeat visits without paper punch cards. Customers scan a 60-minute rotating QR
          with their phone camera—no app install, no staff approval, and every salon&apos;s data stays strictly
          isolated.
        </h2>

        <div className="brut-about-body">
          <p>
            One verified email gives customers access to <strong style={{ color: "#ffffff" }}>My Cards</strong>—with
            separate cards, stamps, permanent badges, and service menus per salon. Owners get a full-screen reception QR
            (or revocable tablet kiosk link), menu photo-to-template conversion via OCR / Gemini Vision, haircut
            reminders, and Brevo email updates with per-salon one-click unsubscribe.
          </p>
          <div className="brut-stats">
            <div>
              <p className="brut-stat-val">60 Min QR</p>
              <p className="brut-stat-label">Rotating QR + 20h cooldown</p>
            </div>
            <div>
              <p className="brut-stat-val">3 Ref = 1</p>
              <p className="brut-stat-label">Badge per 3 friend visits</p>
            </div>
            <div>
              <p className="brut-stat-val">Strict RLS</p>
              <p className="brut-stat-label">Postgres tenant isolation</p>
            </div>
          </div>
          <a href="#tiers" className="brut-link-arrow">
            See badges &amp; rewards <span>↗</span>
          </a>
        </div>
      </section>

      {/* BADGES & REWARDS SHOWCASE */}
      <section id="tiers" className="brut-tiers">
        <div className="brut-section-head">
          <h2>Badges &amp; Tiers</h2>
          <p>
            Every customer starts at <strong style={{ color: "#ffffff" }}>Bronze</strong> upon signup &bull; Permanent
            badges, never removed on redeem
          </p>
        </div>

        <div className="brut-tier-grid">
          <button
            type="button"
            className={`brut-tier-card${selectedTier === "Silver (4 visits or 3 referrals)" ? " selected" : ""}`}
            onClick={() => pickTier("Silver (4 visits or 3 referrals)")}
          >
            <div className="brut-sheen" />
            <div style={{ position: "relative", zIndex: 1, width: "100%" }}>
              <div className="brut-tier-face brut-metal-silver">
                <div className="brut-card-row">
                  <span className="brut-card-label">LOYALTYFLOW</span>
                  <span className="brut-card-pill">01</span>
                </div>
                <div className="brut-card-row end">
                  <div className="brut-chip" />
                  <span className="brut-card-metric">4 VISITS</span>
                </div>
              </div>
              <h3>Silver Badge</h3>
              <p className="brut-tier-sub">4 stamped visits &mdash; or 3 referred friends who visit</p>
            </div>
            <div className="brut-tier-list" style={{ position: "relative", zIndex: 1, width: "100%" }}>
              <p>&bull; Unlocked automatically at 4 lifetime stamps</p>
              <p>&bull; Also completes after 3 visited referrals at the same salon</p>
              <p>&bull; Saved permanently in your badge shelf</p>
            </div>
          </button>

          <button
            type="button"
            className={`brut-tier-card${selectedTier === "Gold (8 visits)" ? " selected" : ""}`}
            onClick={() => pickTier("Gold (8 visits)")}
          >
            <div className="brut-sheen" />
            <div style={{ position: "relative", zIndex: 1, width: "100%" }}>
              <div className="brut-tier-face brut-metal-gold">
                <div className="brut-card-row">
                  <span className="brut-card-label">LOYALTYFLOW</span>
                  <span className="brut-card-pill">02</span>
                </div>
                <div className="brut-card-row end">
                  <div className="brut-chip" />
                  <span className="brut-card-metric">8 VISITS</span>
                </div>
              </div>
              <h3>Gold Badge</h3>
              <p className="brut-tier-sub">8 stamped visits &bull; Default reward cycle</p>
            </div>
            <div className="brut-tier-list" style={{ position: "relative", zIndex: 1, width: "100%" }}>
              <p>&bull; Matches default 8-stamp reward unlock (customizable 2&ndash;50)</p>
              <p>&bull; Instant redemption QR code verified by staff</p>
              <p>&bull; Or unlock the next tier every 3 visited referrals</p>
            </div>
          </button>

          <button
            type="button"
            className={`brut-tier-card vip-border${selectedTier === "VIP Black (16 visits)" ? " selected" : ""}`}
            onClick={() => pickTier("VIP Black (16 visits)")}
          >
            <div className="brut-sheen" />
            <div style={{ position: "relative", zIndex: 1, width: "100%" }}>
              <div className="brut-tier-face brut-metal-black">
                <div className="brut-card-row">
                  <span className="brut-card-label">LOYALTYFLOW</span>
                  <span className="brut-card-pill vip">VIP</span>
                </div>
                <div className="brut-card-row end">
                  <div className="brut-chip" />
                  <span className="brut-card-metric">16 VISITS</span>
                </div>
              </div>
              <h3>VIP / Black Badge</h3>
              <p className="brut-tier-sub">16 stamped visits &bull; Highest permanent status</p>
            </div>
            <div className="brut-tier-list" style={{ position: "relative", zIndex: 1, width: "100%" }}>
              <p>&bull; Separate progress, stamps &amp; rewards per salon</p>
              <p>&bull; Full immutable stamp &amp; consent ledger</p>
              <p>&bull; Shareable invite link with built-in copy &amp; mobile share</p>
            </div>
          </button>
        </div>
      </section>

      {/* REPEATED BRAND MARQUEE DIVIDER */}
      <div className="brut-divider" aria-hidden="true">
        <div className="brut-marquee-slow" style={{ marginBottom: 8 }}>
          <span className="brut-divider-word">LoyaltyFlow</span>
          <span className="brut-divider-word">LoyaltyFlow</span>
          <span className="brut-divider-word">LoyaltyFlow</span>
          <span className="brut-divider-word">LoyaltyFlow</span>
          <span className="brut-divider-word">LoyaltyFlow</span>
          <span className="brut-divider-word">LoyaltyFlow</span>
        </div>
        <div className="brut-marquee brut-marquee-reverse">
          <span className="brut-divider-word">LoyaltyFlow</span>
          <span className="brut-divider-word">LoyaltyFlow</span>
          <span className="brut-divider-word">LoyaltyFlow</span>
          <span className="brut-divider-word">LoyaltyFlow</span>
          <span className="brut-divider-word">LoyaltyFlow</span>
          <span className="brut-divider-word">LoyaltyFlow</span>
        </div>
      </div>

      {/* FEATURES / WHY SALONS SWITCH */}
      <section id="features" className="brut-quote-wrap">
        <div className="brut-surface-card">
          <div className="brut-quote-head">
            <h3>Why Salons Switch</h3>
            <span className="brut-quote-tag">Production Architecture</span>
          </div>
          <p className="brut-quote-text">
            &ldquo;Paper cards get lost, double scans sneak through, and clients forget when to book back. LoyaltyFlow
            puts every stamp, menu, reminder, and reward inside one fast mobile browser flow&mdash;backed by PostgreSQL
            row-level security.&rdquo;
          </p>
          <div className="brut-arch-grid">
            <div>
              <strong>Menu Photo Import:</strong> Upload a JPG/PNG/WebP menu and convert it with Gemini Vision or
              Tesseract OCR.
            </div>
            <div>
              <strong>Email Updates &amp; Quota:</strong> Preview counts, salon Reply-To, Brevo HTTPS delivery, and
              reserved OTP headroom.
            </div>
            <div>
              <strong>Owner Security:</strong> Email OTP password reset, Remember Me, 10-day re-verification, and
              revocable kiosk QR links.
            </div>
            <div>
              <strong>Audit &amp; Reversal:</strong> Voiding a visit reverses dependent rewards, referral bonuses, and
              unearned badges cleanly.
            </div>
          </div>
        </div>
      </section>

      {/* OPEN THE LIVE APP / JOIN BY SALON & REFERRAL CODE */}
      <section id="join" className="brut-join">
        <div className="brut-section-head">
          <h2>
            Launch
            <br />
            LoyaltyFlow
          </h2>
          {selectedTier && <span className="brut-join-pill">Highlighted milestone: {selectedTier}</span>}
        </div>

        <form className="brut-surface-card" onSubmit={handleJoinSubmit}>
          <p style={{ margin: 0, fontSize: 14, color: "#a3a3a3", lineHeight: 1.6 }}>
            Customers normally join by scanning the salon&apos;s counter QR code. Have a salon ID or friend&apos;s
            referral link? Enter it below to open the live signup page directly.
          </p>
          <div className="brut-form-grid">
            <div>
              <label htmlFor="salonId" className="brut-form-label">
                Salon ID
              </label>
              <input
                type="text"
                id="salonId"
                className="brut-form-input"
                placeholder="Paste salon UUID"
                value={salonId}
                onChange={(e) => setSalonId(e.target.value)}
                required
              />
            </div>
            <div>
              <label htmlFor="referralCode" className="brut-form-label">
                Referral Code (Optional)
              </label>
              <input
                type="text"
                id="referralCode"
                className="brut-form-input"
                placeholder="ABCD1234"
                maxLength={16}
                style={{ textTransform: "uppercase", letterSpacing: "0.08em" }}
                value={referralCode}
                onChange={(e) => setReferralCode(e.target.value.toUpperCase())}
              />
            </div>
          </div>

          <div className="brut-form-foot">
            <div className="brut-form-links">
              <a href={`${OWNER_BASE_URL}/signup`}>Register a Salon ↗</a>
              <a href={`${OWNER_BASE_URL}/login`}>Owner Login</a>
              <Link href="/login">Member Login</Link>
            </div>
            <button type="submit" className="brut-btn-white">
              Open Salon Signup <span>↗</span>
            </button>
          </div>
        </form>
      </section>

      {/* FOOTER */}
      <footer className="brut-footer">
        <div className="brut-footer-inner">
          <div className="brut-footer-mark">
            LoyaltyFlow<sup style={{ fontSize: "0.35em", fontWeight: 400 }}>®</sup>
          </div>
          <nav className="brut-footer-nav" aria-label="Landing navigation">
            <a href="#home">Home</a>
            <a href="#about">How It Works</a>
            <a href="#tiers">Badges &amp; Tiers</a>
            <a href="#features">Why Salons Switch</a>
          </nav>
          <div className="brut-footer-util">
            <Link href="/login">Customer App</Link>
            <a href={`${OWNER_BASE_URL}/login`}>Owner Portal</a>
            <a href={`${OWNER_BASE_URL}/signup`}>Register Salon</a>
            <a href={`${OWNER_BASE_URL}/forgot-password`}>Reset Password</a>
          </div>
          <div className="brut-footer-util" style={{ color: "#a3a3a3" }}>
            <a href="https://github.com/rohith-talari/Loyalityflow">GitHub Repository</a>
          </div>
          <p className="brut-footer-copy">© LOYALTYFLOW. ALL RIGHTS RESERVED</p>
        </div>
      </footer>
    </div>
  );
}
