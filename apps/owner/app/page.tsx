"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { HeroBackdrop } from "../components/HeroBackdrop";
import { ownerFetch } from "../lib/api";
import { ownerPath } from "../lib/paths";

const CUSTOMER_BASE_URL = (
  process.env.NEXT_PUBLIC_CUSTOMER_APP_URL ??
  (process.env.NEXT_PUBLIC_BASE_PATH === "/owner" ? "" : "https://loyalityflow-customer.onrender.com")
).replace(/\/$/, "");

export default function OwnerHomePage() {
  const [splitting, setSplitting] = useState(false);
  const [hideLoader, setHideLoader] = useState(false);

  useEffect(() => {
    ownerFetch<{ user: { salon_id: string | null } }>("/api/auth/me", { skipRefresh: true })
      .then((res) => {
        window.location.href = res.user.salon_id
          ? ownerPath(`/dashboard?salonId=${encodeURIComponent(res.user.salon_id)}`)
          : ownerPath("/dashboard");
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

  return (
    <div className="brut-page">
      {/* PRELOADER / INTRO ANIMATION */}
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
          <p className="brut-hero-tagline">Owner &amp; Staff Portal — Rotating QR, Menus &amp; Email Updates</p>
          <p className="brut-hero-sub">Built for Multi-Salon Security &amp; Repeat Visits</p>
          <div className="brut-hero-ctas">
            <Link href="/signup" className="brut-btn-white">
              Register a New Salon <span>↗</span>
            </Link>
            <Link href="/login" className="brut-btn-ghost">
              Sign In
            </Link>
          </div>
          <a href="#about" className="brut-scroll-anchor">
            Scroll for more <span>↗</span>
          </a>
        </div>
      </section>

      {/* EDITORIAL ABOUT SECTION */}
      <section id="about" className="brut-about">
        <h2 className="brut-editorial">
          Run your salon&apos;s loyalty program, live counter QR, service menu, and customer email updates from one
          focused dashboard—with strict PostgreSQL row-level isolation for every branch.
        </h2>

        <div className="brut-about-body">
          <p>
            Display a full-screen 60-minute rotating QR at the front desk (or generate a revocable kiosk link for a
            reception tablet). Convert uploaded menu photos via Gemini Vision or Tesseract OCR, send opted-in updates
            from Brevo with your salon&apos;s Reply-To, and keep every stamp and badge permanently audited.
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
            See client badge tiers <span>↗</span>
          </a>
        </div>
      </section>

      {/* BADGES SHOWCASE */}
      <section id="tiers" className="brut-tiers">
        <div className="brut-section-head">
          <h2>Badges &amp; Tiers</h2>
          <p>
            Every client starts at <strong style={{ color: "#ffffff" }}>Bronze</strong> on signup &bull; Permanent
            milestones, never removed on redeem
          </p>
        </div>

        <div className="brut-tier-grid">
          <div className="brut-tier-card">
            <div style={{ width: "100%" }}>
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
            <div className="brut-tier-list">
              <p>&bull; Unlocked automatically at 4 lifetime stamps</p>
              <p>&bull; Also completes after 3 visited referrals</p>
              <p>&bull; Drives repeat visits with zero staff approval</p>
            </div>
          </div>

          <div className="brut-tier-card">
            <div style={{ width: "100%" }}>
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
            <div className="brut-tier-list">
              <p>&bull; Customizable 2&ndash;50 stamps per salon reward</p>
              <p>&bull; Instant redemption QR code verified by staff</p>
              <p>&bull; Or unlock next tier every 3 visited referrals</p>
            </div>
          </div>

          <div className="brut-tier-card vip-border">
            <div style={{ width: "100%" }}>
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
            <div className="brut-tier-list">
              <p>&bull; Separate progress, stamps &amp; rewards per salon</p>
              <p>&bull; Full immutable stamp &amp; consent ledger</p>
              <p>&bull; Voiding a visit reverses dependent rewards cleanly</p>
            </div>
          </div>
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

      {/* WHY SALONS SWITCH */}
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

      {/* OWNER CTA */}
      <section id="start" className="brut-join">
        <div className="brut-section-head">
          <h2>
            Launch Your
            <br />
            Salon Portal
          </h2>
          <p>Verify your email once and get your own rotating counter QR immediately</p>
        </div>
        <div className="brut-surface-card" style={{ textAlign: "center" }}>
          <div className="brut-hero-ctas" style={{ marginTop: 0 }}>
            <Link href="/signup" className="brut-btn-white">
              Register a New Salon <span>↗</span>
            </Link>
            <Link href="/login" className="brut-btn-ghost">
              Sign In
            </Link>
            <Link href="/forgot-password" className="brut-btn-ghost">
              Reset Password
            </Link>
          </div>
        </div>
      </section>

      {/* FOOTER */}
      <footer className="brut-footer">
        <div className="brut-footer-inner">
          <div className="brut-footer-mark">
            LoyaltyFlow<sup style={{ fontSize: "0.35em", fontWeight: 400 }}>®</sup>
          </div>
          <nav className="brut-footer-nav" aria-label="Owner landing navigation">
            <a href="#home">Home</a>
            <a href="#about">How It Works</a>
            <a href="#tiers">Badges &amp; Tiers</a>
            <a href="#features">Why Salons Switch</a>
          </nav>
          <div className="brut-footer-util">
            <Link href="/login">Sign In</Link>
            <Link href="/signup">Register Salon</Link>
            <Link href="/forgot-password">Reset Password</Link>
            <a href={`${CUSTOMER_BASE_URL}/login`}>Customer App</a>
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
