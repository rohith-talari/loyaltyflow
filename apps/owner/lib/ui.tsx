"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  OwnerSessionInfo,
  ownerLoginUrl,
  ownerLogout,
  ownerSessions,
  resolveCurrentSlot,
} from "./api";
import { VisitTrackingQueue } from "../components/VisitTrackingQueue";

function ownerBgForPath(pathname: string): string {
  if (pathname === "/dashboard") return "/images/hero-1.jpg";
  if (pathname === "/services") return "/images/hero-3.jpg";
  if (pathname === "/customers" || pathname === "/feed" || pathname === "/rewards") {
    return "/images/bg-wash.jpg";
  }
  return "/images/bg-auth.jpg";
}

export function OwnerShell({
  title,
  brandName,
  salonId,
  showNav = true,
  wide = false,
  children,
}: {
  title?: string;
  brandName?: string;
  salonId?: string;
  showNav?: boolean;
  wide?: boolean;
  children: React.ReactNode;
}) {
  const pathname = usePathname() || "";
  const [adminMode, setAdminMode] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [sessions, setSessions] = useState<OwnerSessionInfo[]>([]);
  const [loadingSessions, setLoadingSessions] = useState(false);
  const [resolvedBrand, setResolvedBrand] = useState<string>("");

  useEffect(() => {
    if (typeof window === "undefined") return;
    setAdminMode(new URLSearchParams(window.location.search).get("session") === "admin");
  }, [pathname]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const slot = salonId || resolveCurrentSlot();
    const cacheKey = slot && slot !== "admin" ? `lf_brand_${slot.replace(/-/g, "").toLowerCase()}` : "";
    if (brandName && brandName.trim()) {
      const clean = brandName.trim();
      setResolvedBrand(clean);
      if (cacheKey) {
        try {
          sessionStorage.setItem(cacheKey, clean);
        } catch {}
      }
      return;
    }
    if (!showNav || slot === "admin") {
      setResolvedBrand("");
      return;
    }
    if (cacheKey) {
      try {
        const cached = sessionStorage.getItem(cacheKey);
        if (cached) {
          setResolvedBrand(cached);
          return;
        }
      } catch {}
    }
    let cancelled = false;
    ownerSessions()
      .then((list) => {
        if (cancelled) return;
        const normSlot = slot ? slot.replace(/-/g, "").toLowerCase() : "";
        const match =
          list.find((s) => s.slot === normSlot) ||
          list.find((s) => s.salon_id && s.salon_id.replace(/-/g, "").toLowerCase() === normSlot) ||
          (list.length === 1 && list[0].salon_id ? list[0] : undefined);
        if (match?.salon_name) {
          setResolvedBrand(match.salon_name);
          const mk = match.salon_id ? `lf_brand_${match.salon_id.replace(/-/g, "").toLowerCase()}` : cacheKey;
          if (mk) {
            try {
              sessionStorage.setItem(mk, match.salon_name);
            } catch {}
          }
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [brandName, salonId, showNav, pathname]);

  const qp = new URLSearchParams();
  if (salonId) qp.set("salonId", salonId);
  if (adminMode) qp.set("session", "admin");
  const q = qp.toString() ? `?${qp.toString()}` : "";
  const effectiveBrand = (brandName && brandName.trim()) || resolvedBrand;
  const displayBrand = effectiveBrand ? `${effectiveBrand.replace(/\.$/, "")}.` : "LoyaltyFlow.";
  const bgSrc = ownerBgForPath(pathname);

  async function toggleSwitcher() {
    const next = !menuOpen;
    setMenuOpen(next);
    if (next) {
      setLoadingSessions(true);
      const list = await ownerSessions();
      setSessions(list);
      setLoadingSessions(false);
    }
  }

  async function handleLogoutCurrent() {
    const slot = resolveCurrentSlot();
    await ownerLogout(slot, false);
    window.location.href = ownerLoginUrl();
  }

  async function handleLogoutAll() {
    await ownerLogout(undefined, true);
    window.location.href = ownerLoginUrl();
  }

  const navItems = [
    {
      href: `/dashboard${q}`,
      label: "Today",
      match: pathname === "/dashboard" || pathname === "/feed" || pathname === "/rewards",
      icon: (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <rect x="3" y="3" width="7" height="7" />
          <rect x="14" y="3" width="7" height="7" />
          <rect x="3" y="14" width="7" height="7" />
          <rect x="14" y="14" width="7" height="7" />
        </svg>
      ),
    },
    {
      href: `/customers${q}`,
      label: "Customers",
      match: pathname === "/customers",
      icon: (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <circle cx="9" cy="8" r="3.5" />
          <path d="M2 20c1.2-3.5 4-5.5 7-5.5s5.8 2 7 5.5" />
          <path d="M17 11a3 3 0 1 0 0-6M22 20c-.8-2.4-2.4-4-4.5-4.7" />
        </svg>
      ),
    },
    {
      href: `/services${q}`,
      label: "Menu",
      match: pathname === "/services",
      icon: (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <path d="M4 6h16M4 12h16M4 18h10" />
        </svg>
      ),
    },
    {
      href: `/display${q}`,
      label: "QR",
      match: pathname === "/display",
      icon: (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <rect x="3" y="3" width="7" height="7" />
          <rect x="14" y="3" width="7" height="7" />
          <rect x="3" y="14" width="7" height="7" />
          <path d="M14 14h3v3h-3zM18 18h3v3h-3zM18 14h3M14 21h3" />
        </svg>
      ),
    },
    {
      href: `/settings${q}`,
      label: "Settings",
      match: pathname === "/settings",
      icon: (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <circle cx="12" cy="12" r="3" />
          <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c0 .7.4 1.3 1 1.51H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
        </svg>
      ),
    },
  ];

  const activeSlot = typeof window !== "undefined" ? resolveCurrentSlot() : "";

  return (
    <div className="page-wrap">
      <div className="page-bg" aria-hidden="true">
        <img src={bgSrc} alt="" className="page-bg-img" decoding="async" />
      </div>
      <header className="topbar no-print" style={{ position: "relative" }}>
        <Link href={showNav ? `/dashboard${q}` : "/"} className="topbar-brand">
          <span className="topbar-title">{displayBrand}</span>
        </Link>
        <div className="row" style={{ gap: 8, alignItems: "center" }}>
          {showNav && (
            <button
              type="button"
              className="button secondary"
              style={{ padding: "6px 10px", fontSize: 11, minHeight: 32 }}
              onClick={() => void toggleSwitcher()}
              aria-expanded={menuOpen}
              aria-label="My Salons and sessions"
            >
              My Salons ▾
            </button>
          )}
          {title && <span className="topbar-meta">{title}</span>}
        </div>
        {menuOpen && (
          <div
            className="panel"
            role="menu"
            style={{
              position: "absolute",
              top: "100%",
              right: 12,
              zIndex: 60,
              width: "min(320px, calc(100vw - 24px))",
              marginTop: 6,
              padding: 12,
            }}
          >
            <p className="eyebrow" style={{ marginTop: 0, marginBottom: 8 }}>
              Signed-in salons
            </p>
            {loadingSessions && <p className="muted small">Checking active sessions…</p>}
            {!loadingSessions && sessions.length === 0 && (
              <p className="muted small" style={{ marginTop: 0 }}>
                No other active sessions found.
              </p>
            )}
            {!loadingSessions &&
              sessions.map((s) => {
                const href = s.salon_id
                  ? `/dashboard?salonId=${encodeURIComponent(s.salon_id)}`
                  : "/salons";
                const isHere = s.slot === activeSlot;
                return (
                  <Link
                    key={s.slot}
                    href={href}
                    className="item"
                    onClick={() => setMenuOpen(false)}
                    style={{
                      textDecoration: "none",
                      color: "inherit",
                      padding: "8px 6px",
                      borderColor: isHere ? "var(--accent-amber)" : undefined,
                    }}
                  >
                    <div>
                      <strong className="small">
                        {s.salon_name}
                        {isHere ? " (this tab)" : ""}
                      </strong>
                      <div className="muted small" style={{ fontSize: 11 }}>
                        {s.salon_code ? `${s.salon_code} · ` : ""}
                        {s.email}
                      </div>
                    </div>
                    <span className="pill" style={{ fontSize: 10 }}>
                      {isHere ? "Active" : "Switch"}
                    </span>
                  </Link>
                );
              })}
            <div className="grid-2" style={{ gap: 6, marginTop: 10 }}>
              <Link
                href={ownerLoginUrl(undefined, { add: true })}
                className="button secondary"
                style={{ fontSize: 11, padding: "8px 10px" }}
                onClick={() => setMenuOpen(false)}
              >
                + Add salon
              </Link>
              <button
                type="button"
                className="button secondary"
                style={{ fontSize: 11, padding: "8px 10px" }}
                onClick={() => void handleLogoutCurrent()}
              >
                Log out
              </button>
            </div>
            <button
              type="button"
              className="button danger"
              style={{ width: "100%", marginTop: 6, fontSize: 11, padding: "8px 10px" }}
              onClick={() => void handleLogoutAll()}
            >
              Log out of all salons
            </button>
          </div>
        )}
      </header>

      <main className={showNav ? "shell" : wide ? "shell no-nav" : "shell narrow no-nav"}>{children}</main>

      {showNav && <VisitTrackingQueue salonId={salonId} />}

      {showNav && (
        <nav className="bottom-nav no-print" aria-label="Owner navigation">
          {navItems.map((item) => (
            <Link
              key={item.label}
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

export function LoadingPanel({ text = "Loading…" }: { text?: string }) {
  return (
    <section className="panel" aria-busy="true" aria-live="polite">
      <p className="muted small" style={{ marginTop: 0 }}>
        {text}
      </p>
      <div className="skeleton" style={{ width: "60%" }} />
      <div className="skeleton" style={{ width: "90%" }} />
    </section>
  );
}

export function formatCountdown(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const mins = Math.floor(s / 60);
  const secs = s % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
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

export const COMMON_TIMEZONES = [
  "Asia/Kolkata",
  "UTC",
  "America/New_York",
  "America/Chicago",
  "America/Denver",
  "America/Los_Angeles",
  "America/Toronto",
  "Europe/London",
  "Europe/Paris",
  "Europe/Berlin",
  "Asia/Dubai",
  "Asia/Singapore",
  "Asia/Tokyo",
  "Australia/Sydney",
  "Pacific/Auckland",
  "Pacific/Honolulu",
];
