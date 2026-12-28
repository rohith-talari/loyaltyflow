"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { API, customerFetch, readPendingRef, readPendingScan, savePendingRef } from "../../lib/api";
import { CustomerShell, LoadingPanel, formatLocalDateTime } from "../../lib/ui";

type Service = {
  id: string;
  name: string;
  category: string;
  audience: string;
  duration_minutes: number;
  price_minor: number;
  currency: string;
  reminder_days: number | null;
  is_featured: boolean;
};

type UpdateItem = {
  id: string;
  title: string;
  body: string;
  created_at: string;
};

type MenuPhoto = {
  id: string;
  image_url: string;
};

type Menu = {
  salon_id: string;
  salon: string;
  reward_name: string;
  stamps_required: number;
  categories: string[];
  services: Service[];
  updates: UpdateItem[];
  photos: MenuPhoto[];
};

export default function MenuPage() {
  const [menu, setMenu] = useState<Menu | null>(null);
  const [loggedIn, setLoggedIn] = useState(false);
  const [joinHref, setJoinHref] = useState("/join");
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    const saved = readPendingScan();
    (async () => {
      let sessionSalonId = "";
      try {
        const me = await customerFetch<{ customer: { salon_id?: string } | null }>("/api/customer/auth/me", {
          skipRefresh: true,
        });
        setLoggedIn(true);
        sessionSalonId = me.customer?.salon_id || "";
      } catch {
        setLoggedIn(false);
      }

      const urlParams = new URLSearchParams(location.search);
      const id =
        urlParams.get("salon") ||
        saved?.salonId ||
        sessionSalonId;
      if (!id) {
        setError("Scan a salon's QR code or log in to see its menu.");
        return;
      }
      const urlRef = (urlParams.get("ref") || "").trim().toUpperCase().slice(0, 16);
      const activeRef = urlRef || readPendingRef(id);
      if (urlRef) savePendingRef(id, urlRef);
      const params = new URLSearchParams({ salon: id });
      if (saved?.qrToken && saved.salonId === id) params.set("token", saved.qrToken);
      if (activeRef) params.set("ref", activeRef);
      setJoinHref(`/join?${params.toString()}`);

      const res = await fetch(`${API}/api/public/salons/${encodeURIComponent(id)}/menu`, {
        cache: "no-store",
      });
      if (!res.ok) throw new Error();
      setMenu(await res.json());
      history.replaceState(null, "", `/menu?salon=${encodeURIComponent(id)}`);
    })().catch(() => setError("The menu could not be loaded."));
  }, []);

  if (!menu) {
    return (
      <CustomerShell title="MENU" showNav={loggedIn}>
        {error ? (
          <p className="toast error" role="alert">
            {error}
          </p>
        ) : (
          <LoadingPanel text="Loading menu…" />
        )}
      </CustomerShell>
    );
  }

  return (
    <CustomerShell title="MENU" brandName={menu.salon} showNav={loggedIn}>
      <p className="eyebrow">{menu.salon}</p>
      <h1 className="title">
        Services &amp; <em>prices.</em>
      </h1>

      <div className="reward-banner">
        <strong>{menu.reward_name}</strong> after <strong>{menu.stamps_required}</strong> visits
        {!loggedIn && (
          <div style={{ marginTop: 8 }}>
            <Link className="inline-link small" href={joinHref}>
              Join &amp; collect stamps →
            </Link>
          </div>
        )}
      </div>

      {menu.updates.length > 0 && (
        <section className="panel" aria-label="Salon updates">
          <h3 style={{ marginTop: 0 }}>Salon updates</h3>
          {menu.updates.slice(0, 3).map((u) => (
            <div className="item" key={u.id} style={{ display: "block" }}>
              <strong>{u.title}</strong>
              <p className="small muted" style={{ margin: "4px 0" }}>
                {u.body}
              </p>
              <span className="muted" style={{ fontSize: 12 }}>
                {formatLocalDateTime(u.created_at)}
              </span>
            </div>
          ))}
        </section>
      )}

      {menu.categories.map((category) => {
        const rows = menu.services.filter((s) => s.category === category);
        return rows.length === 0 ? null : (
          <section className="panel" key={category}>
            <h2>{category}</h2>
            {rows.map((s) => (
              <div className="item" key={s.id} style={{ flexWrap: "nowrap", alignItems: "flex-start" }}>
                <div style={{ minWidth: 0 }}>
                  <strong style={{ display: "block" }}>
                    {s.is_featured && <span className="pill" style={{ marginRight: 6, fontSize: 10 }}>Popular</span>}
                    {s.name}
                  </strong>
                  <span className="muted small">
                    {s.duration_minutes} min · {s.audience}
                  </span>
                </div>
                <strong style={{ whiteSpace: "nowrap", flexShrink: 0 }}>
                  {new Intl.NumberFormat("en-IN", {
                    style: "currency",
                    currency: s.currency,
                    maximumFractionDigits: 2,
                    minimumFractionDigits: 0,
                  }).format(s.price_minor / 100)}
                </strong>
              </div>
            ))}
          </section>
        );
      })}

      {menu.services.length === 0 && (
        <section className="panel empty-state">
          <p className="muted" style={{ margin: 0 }}>
            The menu is coming soon.
          </p>
        </section>
      )}

      {menu.photos.length > 0 && (
        <details className="details-optional" style={{ marginBottom: 16 }}>
          <summary>View original menu photo ({menu.photos.length})</summary>
          <div style={{ display: "grid", gap: 10, paddingBottom: 10 }}>
            {menu.photos.map((p) => (
              <img
                key={p.id}
                src={`${API}${p.image_url}`}
                alt={`${menu.salon} menu photo`}
                style={{ width: "100%", height: "auto", border: "1px solid var(--border-hairline)" }}
              />
            ))}
          </div>
        </details>
      )}

      <div className="row" style={{ gap: 10 }}>
        <button type="button" className="button" style={{ flex: 1, whiteSpace: "nowrap" }} onClick={() => window.print()}>
          Print menu
        </button>
        <button
          type="button"
          className="button secondary"
          style={{ flex: 1, whiteSpace: "nowrap" }}
          onClick={() => navigator.clipboard.writeText(location.href).then(() => setCopied(true))}
        >
          {copied ? "Copied" : "Copy link"}
        </button>
      </div>
    </CustomerShell>
  );
}
