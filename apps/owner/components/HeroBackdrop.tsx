"use client";
import { useEffect, useRef, useState } from "react";
import { ownerPath } from "../lib/paths";

const SLIDES = [
  { src: ownerPath("/images/hero-1.jpg"), alt: "Dark luxury hair salon interior with backlit arched mirrors", pos: "50% 45%" },
  { src: ownerPath("/images/hero-2.jpg"), alt: "Stylist blow-drying client hair inside warm salon", pos: "50% 24%" },
  { src: ownerPath("/images/hero-3.jpg"), alt: "Gold brushes, shears, and matte black styling tools flat-lay", pos: "50% 50%" },
] as const;

const SLIDE_INTERVAL_MS = 6500;

export function HeroBackdrop({ parallaxTargetId }: { parallaxTargetId?: string }) {
  const [activeIndex, setActiveIndex] = useState(0);
  const [mountedSlides, setMountedSlides] = useState<boolean[]>([true, false, false]);
  const [reducedMotion, setReducedMotion] = useState(false);
  const mediaRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (typeof window === "undefined") return;

    const mq = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    const prefersReduced = Boolean(mq?.matches);
    setReducedMotion(prefersReduced);

    if (prefersReduced) {
      return;
    }

    // Defer secondary slide image loads until after initial paint settles.
    const preloadTimer = window.setTimeout(() => {
      setMountedSlides([true, true, true]);
    }, 1200);

    const interval = window.setInterval(() => {
      setMountedSlides([true, true, true]);
      setActiveIndex((prev) => (prev + 1) % SLIDES.length);
    }, SLIDE_INTERVAL_MS);

    // Lightweight GPU-composited scroll parallax via requestAnimationFrame.
    let rafId = 0;
    let ticking = false;

    const applyParallax = () => {
      ticking = false;
      const y = window.scrollY || 0;
      const vh = window.innerHeight || 800;
      if (y > vh * 1.45) return;

      const isMobile = window.innerWidth <= 640;
      const bgShift = Math.round(y * (isMobile ? 0.1 : 0.18) * 10) / 10;
      if (mediaRef.current) {
        mediaRef.current.style.transform = `translate3d(0, ${bgShift}px, 0)`;
      }

      if (parallaxTargetId) {
        const fgEl = document.getElementById(parallaxTargetId);
        if (fgEl) {
          const fgShift = Math.round(y * (isMobile ? 0.05 : 0.09) * 10) / 10;
          fgEl.style.transform = `translate3d(0, ${fgShift}px, 0)`;
        }
      }
    };

    const onScroll = () => {
      if (!ticking) {
        ticking = true;
        rafId = window.requestAnimationFrame(applyParallax);
      }
    };

    window.addEventListener("scroll", onScroll, { passive: true });

    const onMotionChange = (evt: MediaQueryListEvent) => {
      setReducedMotion(evt.matches);
    };
    mq?.addEventListener?.("change", onMotionChange);

    return () => {
      window.clearTimeout(preloadTimer);
      window.clearInterval(interval);
      window.removeEventListener("scroll", onScroll);
      if (rafId) window.cancelAnimationFrame(rafId);
      mq?.removeEventListener?.("change", onMotionChange);
    };
  }, [parallaxTargetId]);

  return (
    <>
      {/* Layer 0: Inset salon photography container (Ken Burns + crossfade + scroll parallax) */}
      <div className="brut-hero-media" ref={mediaRef} aria-hidden="true">
        {SLIDES.map((slide, idx) => {
          const shouldRender = idx === 0 || (mountedSlides[idx] && !reducedMotion);
          if (!shouldRender) return null;
          const isActive = reducedMotion ? idx === 0 : idx === activeIndex;
          return (
            <img
              key={slide.src}
              src={slide.src}
              alt=""
              loading={idx === 0 ? "eager" : "lazy"}
              decoding={idx === 0 ? "sync" : "async"}
              fetchPriority={idx === 0 ? "high" : "low"}
              className={`brut-hero-slide brut-kb-${idx}${isActive ? " is-active" : ""}`}
              style={{ objectPosition: slide.pos }}
            />
          );
        })}
      </div>

      {/* Layer 1: Radial + vertical dark gradient scrim for crisp foreground legibility */}
      <div className="brut-hero-scrim" aria-hidden="true" />
    </>
  );
}
