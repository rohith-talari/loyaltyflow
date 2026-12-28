"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, generateIdempotencyKey, ownerFetch, ownerLoginUrl, setTabSessionSlot } from "../../lib/api";
import { LoadingPanel, OwnerShell } from "../../lib/ui";

type MeResponse = {
  user: { role: string; salon_id: string | null };
  salons: { id: string; name: string }[];
};

type CustomerRow = {
  id: string;
  member_code: string;
  name: string;
  email: string | null;
  phone: string | null;
  stamps: number;
  stamps_required: number;
  lifetime_stamps: number;
  loyalty_badge: string;
  badge_display: string;
  reward_ready: boolean;
  available_rewards: number;
  latest_visit_status: string;
  marketing_ok: boolean;
  opted_out_at: string | null;
};

export default function CustomersPage() {
  const [salonId, setSalonId] = useState("");
  const [query, setQuery] = useState("");
  const [verifyCode, setVerifyCode] = useState("");
  const [verifying, setVerifying] = useState(false);
  const [verifiedCustomer, setVerifiedCustomer] = useState<CustomerRow | null>(null);
  const [verifyError, setVerifyError] = useState("");
  const [items, setItems] = useState<CustomerRow[] | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [reissuedUrl, setReissuedUrl] = useState("");

  useEffect(() => {
    const req = new URLSearchParams(window.location.search).get("salonId") ?? "";
    const curNext = window.location.pathname + window.location.search;
    ownerFetch<MeResponse>("/api/auth/me")
      .then((res) => {
        const isAdmin = res.user.role === "platform_admin";
        if (!isAdmin && req && res.user.salon_id !== req) {
          window.location.href = ownerLoginUrl(curNext, { add: true });
          return;
        }
        const chosen = isAdmin ? req || res.salons[0]?.id || "" : res.user.salon_id || "";
        if (!isAdmin && chosen) setTabSessionSlot(chosen);
        setSalonId(chosen);
      })
      .catch(() => {
        window.location.href = ownerLoginUrl(curNext);
      });
  }, []);

  const load = useCallback(async () => {
    if (!salonId) return;
    try {
      const qs = query.trim() ? `?q=${encodeURIComponent(query.trim())}` : "";
      const res = await ownerFetch<{ items: CustomerRow[] }>(`/api/salons/${encodeURIComponent(salonId)}/customers${qs}`);
      setItems(res.items);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = ownerLoginUrl(window.location.pathname + window.location.search);
        return;
      }
      setError((e as Error).message);
    }
  }, [salonId, query]);

  useEffect(() => {
    if (salonId) void load();
  }, [salonId, load]);

  async function reissue(c: CustomerRow) {
    setError("");
    setNotice("");
    try {
      const d = await ownerFetch<{ card_url: string; token_version: number }>(
        `/api/salons/${encodeURIComponent(salonId)}/customers/${c.id}/reissue`,
        { idempotencyKey: generateIdempotencyKey(), body: { reason: "owner_counter_reissue" } }
      );
      setReissuedUrl(d.card_url);
      setNotice(`Created a new card link for ${c.name}. Previous link no longer works.`);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function optOut(c: CustomerRow) {
    setError("");
    setNotice("");
    try {
      await ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/customers/${c.id}/opt-out`, {
        body: { reason: "owner_stop_request" },
      });
      setNotice(`Opted out ${c.name} from promotional emails.`);
      await load();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function verifyMemberId(e: React.FormEvent) {
    e.preventDefault();
    if (!salonId || verifying) return;
    const cleaned = verifyCode.replace(/\s+/g, "");
    if (!cleaned) {
      setVerifyError("Enter the customer's numeric ID.");
      setVerifiedCustomer(null);
      return;
    }
    setVerifying(true);
    setVerifyError("");
    setVerifiedCustomer(null);
    try {
      const res = await ownerFetch<{ verified: boolean; customer: CustomerRow }>(
        `/api/salons/${encodeURIComponent(salonId)}/customers/verify?code=${encodeURIComponent(cleaned)}`
      );
      setVerifiedCustomer(res.customer);
    } catch (err) {
      setVerifyError((err as Error).message);
    } finally {
      setVerifying(false);
    }
  }

  return (
    <OwnerShell title="CUSTOMERS" salonId={salonId}>
      <div className="row between" style={{ gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
        <div>
          <p className="eyebrow">Directory</p>
          <h1 className="title" style={{ margin: 0 }}>
            Your <em>members.</em>
          </h1>
        </div>
        <Link href={salonId ? `/referrals?salonId=${encodeURIComponent(salonId)}` : "/referrals"} className="button secondary">
          Referrals →
        </Link>
      </div>

      <form className="panel" onSubmit={verifyMemberId}>
        <label htmlFor="c-verify" style={{ marginBottom: 10 }}>
          Verify customer ID (digits 0–9)
          <input
            id="c-verify"
            className="field mono"
            inputMode="numeric"
            value={verifyCode}
            onChange={(e) => setVerifyCode(e.target.value.replace(/[^0-9A-Za-z-]/g, "").slice(0, 20))}
            placeholder="e.g. 48291037"
            required
          />
        </label>
        <button className="button lg" disabled={verifying || !verifyCode.trim()}>
          {verifying ? "Verifying…" : "Verify ID"}
        </button>
        {verifyError && (
          <p className="toast error" role="alert" style={{ marginTop: 12, marginBottom: 0 }}>
            {verifyError}
          </p>
        )}
        {verifiedCustomer && (
          <div className="toast ok" role="status" style={{ marginTop: 12, marginBottom: 0 }}>
            <div className="row between" style={{ marginBottom: 4 }}>
              <strong>Verified: {verifiedCustomer.name}</strong>
              <span className="pill mono">ID: {verifiedCustomer.member_code}</span>
            </div>
            <div className="small">
              {verifiedCustomer.stamps}/{verifiedCustomer.stamps_required} stamps • {verifiedCustomer.lifetime_stamps}{" "}
              lifetime • {verifiedCustomer.badge_display}
              {verifiedCustomer.available_rewards > 0
                ? ` • ${verifiedCustomer.available_rewards} reward(s) ready`
                : ""}
            </div>
            {(verifiedCustomer.email || verifiedCustomer.phone) && (
              <div className="small muted" style={{ marginTop: 2 }}>
                {verifiedCustomer.email ?? "—"}
                {verifiedCustomer.phone ? ` • ${verifiedCustomer.phone}` : ""}
              </div>
            )}
          </div>
        )}
      </form>

      <form
        className="panel"
        onSubmit={(e) => {
          e.preventDefault();
          void load();
        }}
      >
        <label htmlFor="c-search" style={{ marginBottom: 10 }}>
          Search by 8-digit ID, name, email, or phone
          <input
            id="c-search"
            className="field"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="48291037, Priya, email…"
          />
        </label>
        <button className="button secondary lg">Search members</button>
      </form>

      {notice && (
        <p className="toast ok" role="status">
          {notice}
        </p>
      )}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {reissuedUrl && (
        <section className="panel" style={{ borderColor: "var(--accent-amber)" }}>
          <strong>New card URL (shown once):</strong>
          <p className="mono">{reissuedUrl}</p>
          <button type="button" className="button secondary" onClick={() => setReissuedUrl("")}>
            Dismiss
          </button>
        </section>
      )}

      {!items && !error && <LoadingPanel text="Loading customers…" />}
      {items && items.length === 0 && (
        <section className="panel empty-state">
          <p className="muted">No matching members found.</p>
        </section>
      )}

      <div className="grid-cards">
        {items?.map((c) => (
          <article className="panel" key={c.id} style={{ margin: 0 }}>
            <div className="row between" style={{ marginBottom: 6 }}>
              <strong style={{ fontSize: 18 }}>{c.name}</strong>
              <span className={c.reward_ready ? "pill ok" : "pill"}>{c.badge_display}</span>
            </div>
            <p className="mono muted small" style={{ margin: "0 0 6px" }}>
              ID: {c.member_code}
            </p>
            <div className="row" style={{ gap: 6, marginBottom: 8 }}>
              <span className="pill">
                {c.stamps}/{c.stamps_required} stamps
              </span>
              <span className="pill">{c.lifetime_stamps} lifetime</span>
              {c.available_rewards > 0 && <span className="pill ok">{c.available_rewards} reward(s)</span>}
            </div>
            <p className="muted small" style={{ margin: "0 0 12px" }}>
              {c.email ?? "—"} {c.opted_out_at ? "• Opted out" : c.marketing_ok ? "• Promo OK" : "• No promo"}
            </p>
            <div className="grid-2">
              <button type="button" className="button secondary" onClick={() => void reissue(c)}>
                Reset card link
              </button>
              {!c.opted_out_at && (
                <button type="button" className="button danger" onClick={() => void optOut(c)}>
                  STOP email
                </button>
              )}
            </div>
          </article>
        ))}
      </div>
    </OwnerShell>
  );
}
