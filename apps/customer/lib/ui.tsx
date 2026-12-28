"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ApiError } from "./api";

export type BadgeItem = {
  badge: string;
  threshold: number;
  unlocked: boolean;
  unlocked_at: string | null;
};

function customerBgForPath(pathname: string): string {
  if (pathname === "/card" || pathname === "/rewards" || pathname === "/badges" || pathname === "/history") {
    return "/images/bg-rewards.jpg";
  }
  if (pathname === "/menu") return "/images/hero-3.jpg";
  if (pathname === "/join" || pathname === "/scan") return "/images/hero-2.jpg";
  if (pathname === "/my-salons") return "/images/hero-1.jpg";
  return "/images/bg-auth.jpg";
}

export function CustomerShell({
  title,
  brandName,
  showNav = true,
  wide = false,
  children,
}: {
  title?: string;
  brandName?: string;
  showNav?: boolean;
  wide?: boolean;
  children: React.ReactNode;
}) {
  const pathname = usePathname() || "";
  const displayBrand = brandName ? `${brandName.replace(/\.$/, "")}.` : "LoyaltyFlow.";
  const bgSrc = customerBgForPath(pathname);

  const navItems = [
    {
      href: "/card",
      label: "Card",
      match: pathname === "/card" || pathname === "/history",
      icon: (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <rect x="2" y="5" width="20" height="14" rx="2" />
          <path d="M2 10h20" />
        </svg>
      ),
    },
    {
      href: "/menu",
      label: "Menu",
      match: pathname === "/menu",
      icon: (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <path d="M4 6h16M4 12h16M4 18h10" />
        </svg>
      ),
    },
    {
      href: "/rewards",
      label: "Rewards",
      match: pathname === "/rewards",
      icon: (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <rect x="3" y="8" width="18" height="13" rx="1" />
          <path d="M12 8v13M3 12h18" />
          <path d="M12 8S9 3 6.5 5.5 12 8 12 8zm0 0s3-5 5.5-2.5S12 8 12 8z" />
        </svg>
      ),
    },
    {
      href: "/badges",
      label: "Badges",
      match: pathname === "/badges",
      icon: (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <circle cx="12" cy="9" r="5" />
          <path d="M8.5 13.5 7 21l5-2.5L17 21l-1.5-7.5" />
        </svg>
      ),
    },
    {
      href: "/profile",
      label: "Profile",
      match: pathname === "/profile",
      icon: (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <circle cx="12" cy="8" r="4" />
          <path d="M4 20c1.5-4 5-6 8-6s6.5 2 8 6" />
        </svg>
      ),
    },
  ];

  return (
    <div className="page-wrap">
      <div className="page-bg" aria-hidden="true">
        <img src={bgSrc} alt="" className="page-bg-img" decoding="async" />
      </div>
      <header className="topbar">
        <Link href={showNav ? "/card" : "/"} className="topbar-brand">
          <span className="topbar-title">{displayBrand}</span>
        </Link>
        {title && <span className="topbar-meta">{title}</span>}
      </header>

      <main className={`${showNav ? "shell" : "shell no-nav"}${wide ? " wide" : ""}`}>{children}</main>

      {showNav && (
        <nav className="bottom-nav" aria-label="Customer navigation">
          {navItems.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              className="bottom-nav-link"
              aria-current={item.match ? "page" : undefined}
            >
              {item.icon}
              <span>{item.label}</span>
            </Link>
          ))}
        </nav>
      )}
    </div>
  );
}

export function Stamps({ filled, total, animate = false }: { filled: number; total: number; animate?: boolean }) {
  return (
    <div
      className={animate ? "stamps stamp-success-anim" : "stamps"}
      role="img"
      aria-label={`${filled} of ${total} stamps`}
    >
      {Array.from({ length: total }, (_, i) => (
        <span key={i} className={i < filled ? "stamp on" : "stamp"}>
          {i < filled ? "✦" : i === total - 1 ? "◇" : i + 1}
        </span>
      ))}
    </div>
  );
}

export function LoadingPanel({ text = "Loading…" }: { text?: string }) {
  return (
    <section className="panel" aria-busy="true" aria-live="polite">
      <p className="muted small" style={{ marginTop: 0 }}>
        {text}
      </p>
      <div className="skeleton" style={{ width: "60%" }} />
      <div className="skeleton" style={{ width: "90%" }} />
      <div className="skeleton" style={{ width: "75%" }} />
    </section>
  );
}

export function formatLocalDateTime(iso: string | null | undefined, tz?: string): string {
  if (!iso) return "—";
  try {
    return new Intl.DateTimeFormat(undefined, {
      dateStyle: "medium",
      timeStyle: "short",
      ...(tz ? { timeZone: tz } : {}),
    }).format(new Date(iso));
  } catch {
    return new Date(iso).toLocaleString();
  }
}

export function badgePillClass(tier: string | undefined, rewardReady?: boolean): string {
  if (rewardReady) return "pill ok";
  if (tier === "VIP" || tier === "Gold") return "pill";
  return "pill";
}

export function friendlyAuthError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.isNetworkError || err.code === "network_error") {
      return "No internet connection. Check your signal and try again.";
    }
    switch (err.code) {
      case "email_exists":
        return "This email already has a card here. Log in instead.";
      case "code_expired":
        return "That code expired. Tap back to get a new one.";
      case "code_locked":
        return "Too many wrong codes. Tap back to request a new one.";
      case "invalid_code":
        return err.message;
      case "rate_limited":
        return "Please wait a minute before trying again.";
      case "email_unconfigured":
        return "Email isn't set up right now. Please ask the salon staff.";
      case "quota_exhausted":
      case "email_send_failed":
      case "sms_unconfigured":
      case "sms_send_failed":
        return err.message;
      default:
        break;
    }
  }
  return err instanceof Error && err.message ? err.message : "Something went wrong. Please try again.";
}

type BeforeInstallPromptEvent = Event & {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
};

const A2HS_DISMISSED_KEY = "lf_a2hs_dismissed";

export function AddToHomeScreen({ eligible }: { eligible: boolean }) {
  const [deferred, setDeferred] = useState<BeforeInstallPromptEvent | null>(null);
  const [isIos, setIsIos] = useState(false);
  const [installed, setInstalled] = useState(false);
  const [dismissed, setDismissed] = useState(true);

  useEffect(() => {
    if (!eligible || typeof window === "undefined") return;
    const standalone =
      window.matchMedia?.("(display-mode: standalone)").matches ||
      Boolean((window.navigator as Navigator & { standalone?: boolean }).standalone);
    if (standalone) {
      setInstalled(true);
      return;
    }
    try {
      setDismissed(localStorage.getItem(A2HS_DISMISSED_KEY) === "1");
    } catch {
      setDismissed(false);
    }
    const ua = window.navigator.userAgent || "";
    const iosDevice = /iPad|iPhone|iPod/.test(ua) && !(window as Window & { MSStream?: unknown }).MSStream;
    setIsIos(iosDevice);

    const onPrompt = (e: Event) => {
      e.preventDefault();
      setDeferred(e as BeforeInstallPromptEvent);
    };
    const onInstalled = () => setInstalled(true);
    window.addEventListener("beforeinstallprompt", onPrompt);
    window.addEventListener("appinstalled", onInstalled);
    return () => {
      window.removeEventListener("beforeinstallprompt", onPrompt);
      window.removeEventListener("appinstalled", onInstalled);
    };
  }, [eligible]);

  if (!eligible || installed || dismissed) return null;

  function dismiss() {
    setDismissed(true);
    try {
      localStorage.setItem(A2HS_DISMISSED_KEY, "1");
    } catch {}
  }

  async function install() {
    if (!deferred) return;
    await deferred.prompt();
    try {
      await deferred.userChoice;
    } catch {}
    setDeferred(null);
    dismiss();
  }

  return (
    <section className="a2hs-card" aria-label="Add to Home Screen">
      <p className="eyebrow" style={{ marginBottom: 4 }}>
        Keep your card handy
      </p>
      {deferred ? (
        <>
          <p className="small muted" style={{ margin: "0 0 12px" }}>
            Save your stamp card to your phone for quick access.
          </p>
          <button type="button" className="button lg" onClick={() => void install()}>
            Add to Home Screen
          </button>
          <button type="button" className="link-dismiss" onClick={dismiss}>
            Not now
          </button>
        </>
      ) : isIos ? (
        <>
          <p className="small" style={{ margin: "0 0 10px", color: "var(--text-warm)" }}>
            In Safari, tap <strong>Share</strong>, then <strong>Add to Home Screen</strong>.
          </p>
          <button type="button" className="button secondary lg" onClick={dismiss}>
            Got it
          </button>
        </>
      ) : (
        <>
          <p className="small" style={{ margin: "0 0 10px", color: "var(--text-warm)" }}>
            Open your browser menu and tap <strong>Add to Home Screen</strong>.
          </p>
          <button type="button" className="button secondary lg" onClick={dismiss}>
            Got it
          </button>
        </>
      )}
    </section>
  );
}
