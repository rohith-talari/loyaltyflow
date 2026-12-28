"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, customerFetch } from "../../lib/api";
import { CustomerShell, LoadingPanel } from "../../lib/ui";

type JoinedSalon = {
  salon_id: string;
  salon_code?: string;
  salon_name: string;
  salon_timezone: string;
  customer_id: string;
  member_code: string;
  stamps_balance: number;
  lifetime_stamps: number;
  loyalty_badge: string;
};

type MySalonsData = {
  email: string;
  active_salon_id: string | null;
  salons: JoinedSalon[];
};

export default function MySalonsPage() {
  const [data, setData] = useState<MySalonsData | null>(null);
  const [busyId, setBusyId] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const res = await customerFetch<MySalonsData>("/api/customer/my-salons");
      setData(res);
      setError("");
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = "/login";
        return;
      }
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function openSalon(salonId: string) {
    setBusyId(salonId);
    setError("");
    try {
      await customerFetch("/api/customer/auth/switch-salon", { body: { salon_id: salonId } });
      window.location.href = "/card";
    } catch (e) {
      setError((e as Error).message);
      setBusyId("");
    }
  }

  async function logout() {
    await customerFetch("/api/customer/auth/logout", { body: {}, skipRefresh: true }).catch(() => {});
    window.location.href = "/login";
  }

  const hasActiveCard = Boolean(data?.active_salon_id);

  return (
    <CustomerShell title="MY CARDS" showNav={hasActiveCard}>
      <p className="eyebrow">Your Memberships</p>
      <h1 className="title">
        My <em>cards.</em>
      </h1>
      {data && (
        <p className="subtitle" style={{ marginTop: -4 }}>
          Signed in as <strong>{data.email}</strong>. Only salons you have joined appear here.
        </p>
      )}

      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {!data && !error && <LoadingPanel text="Loading your cards…" />}

      {data && data.salons.length === 0 && (
        <section className="panel empty-state">
          <p style={{ marginTop: 0 }}>You haven&apos;t joined a salon yet.</p>
          <p className="muted small" style={{ marginBottom: 16 }}>
            Point your phone camera at your salon&apos;s counter QR code to start your first stamp card.
          </p>
          <button type="button" className="button secondary lg" onClick={logout}>
            Log out
          </button>
        </section>
      )}

      {data && data.salons.length > 0 && (
        <div className="grid-cards">
          {data.salons.map((s) => {
            const isCurrent = s.salon_id === data.active_salon_id;
            return (
              <section className="panel" key={s.salon_id} style={{ margin: 0 }}>
                <div className="row between" style={{ marginBottom: 6 }}>
                  <strong style={{ fontSize: 18 }}>{s.salon_name}</strong>
                  <span className="pill">{s.loyalty_badge}</span>
                </div>
                <p className="mono muted small" style={{ margin: "0 0 8px" }}>
                  ID: {s.member_code}
                  {s.salon_code ? ` · ${s.salon_code}` : ""}
                </p>
                <p className="small" style={{ margin: "0 0 12px" }}>
                  <strong>{s.stamps_balance}</strong> {s.stamps_balance === 1 ? "stamp" : "stamps"} • {s.lifetime_stamps} lifetime
                </p>
                <div className="grid-2">
                  <button
                    type="button"
                    className={isCurrent ? "button secondary" : "button"}
                    disabled={busyId === s.salon_id}
                    onClick={() => void openSalon(s.salon_id)}
                  >
                    {busyId === s.salon_id ? "Opening…" : isCurrent ? "Open card" : "Switch card"}
                  </button>
                  <Link className="button secondary" href={`/menu?salon=${encodeURIComponent(s.salon_id)}`}>
                    Menu
                  </Link>
                </div>
              </section>
            );
          })}
        </div>
      )}
    </CustomerShell>
  );
}
