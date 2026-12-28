"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, ownerFetch, ownerLoginUrl, setTabSessionSlot } from "../../lib/api";
import { LoadingPanel, OwnerShell, formatLocalDateTime } from "../../lib/ui";

type MeResponse = {
  user: { role: string; salon_id: string | null };
  salons: { id: string; name: string }[];
};

type ReferralCodeRow = {
  customer_id: string;
  customer_name: string;
  member_code: string;
  email: string | null;
  referral_code: string;
  disabled: boolean;
  share_url: string | null;
  completed_referrals: number;
};

type ReferralHistoryRow = {
  award_id: string | null;
  referral_code: string;
  referrer_name: string;
  referrer_member_code: string;
  referred_name: string;
  referred_member_code: string;
  status: "pending" | "awarded" | "reversed";
  bonus_stamps: number;
  awarded_at: string | null;
  reversed_at: string | null;
  reversal_reason: string | null;
};

type ReferralsData = {
  referrals_enabled: boolean;
  referral_bonus_stamps: number;
  summary: {
    total_codes: number;
    disabled_codes: number;
    pending: number;
    awarded: number;
    reversed: number;
    total_bonus_stamps: number;
  };
  codes: ReferralCodeRow[];
  history: ReferralHistoryRow[];
};

export default function ReferralsPage() {
  const [salonId, setSalonId] = useState("");
  const [data, setData] = useState<ReferralsData | null>(null);
  const [query, setQuery] = useState("");
  const [enabledInput, setEnabledInput] = useState(true);
  const [bonusInput, setBonusInput] = useState(1);
  const [reverseTarget, setReverseTarget] = useState<ReferralHistoryRow | null>(null);
  const [reverseReason, setReverseReason] = useState("");
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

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
      const res = await ownerFetch<ReferralsData>(`/api/salons/${encodeURIComponent(salonId)}/referrals${qs}`);
      setData(res);
      setEnabledInput(res.referrals_enabled);
      setBonusInput(res.referral_bonus_stamps);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = ownerLoginUrl(window.location.pathname + window.location.search);
        return;
      }
      setNotice({ kind: "error", text: (e as Error).message });
    }
  }, [salonId, query]);

  useEffect(() => {
    void load();
  }, [load]);

  async function saveSettings(e: FormEvent) {
    e.preventDefault();
    if (!salonId) return;
    setBusy(true);
    setNotice(null);
    try {
      await ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/referrals/settings`, {
        method: "PATCH",
        body: { referrals_enabled: enabledInput, referral_bonus_stamps: bonusInput },
      });
      setNotice({ kind: "ok", text: "Referral settings saved." });
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function toggleCode(row: ReferralCodeRow) {
    if (!salonId) return;
    setBusy(true);
    setNotice(null);
    try {
      await ownerFetch(
        `/api/salons/${encodeURIComponent(salonId)}/referrals/codes/${encodeURIComponent(row.customer_id)}/toggle`,
        { body: { disabled: !row.disabled } }
      );
      setNotice({
        kind: "ok",
        text: `Referral code ${row.referral_code} ${row.disabled ? "enabled" : "disabled"}.`,
      });
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function regenerateCode(row: ReferralCodeRow) {
    if (!salonId) return;
    setBusy(true);
    setNotice(null);
    try {
      const res = await ownerFetch<{ referral_code: string }>(
        `/api/salons/${encodeURIComponent(salonId)}/referrals/codes/${encodeURIComponent(row.customer_id)}/regenerate`,
        { body: {} }
      );
      setNotice({
        kind: "ok",
        text: `Regenerated code for ${row.customer_name}: ${res.referral_code} (old link disabled).`,
      });
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function confirmReverse(e: FormEvent) {
    e.preventDefault();
    if (!salonId || !reverseTarget?.award_id) return;
    setBusy(true);
    setNotice(null);
    try {
      await ownerFetch(
        `/api/salons/${encodeURIComponent(salonId)}/referrals/awards/${encodeURIComponent(reverseTarget.award_id)}/reverse`,
        { body: { reason: reverseReason.trim() } }
      );
      setNotice({
        kind: "ok",
        text: `Reversed ${reverseTarget.bonus_stamps} bonus stamp(s) from ${reverseTarget.referrer_name} (audit recorded).`,
      });
      setReverseTarget(null);
      setReverseReason("");
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <OwnerShell title="REFERRALS" salonId={salonId}>
      <p className="eyebrow">Growth &amp; Fraud Control</p>
      <h1 className="title">
        Referral <em>management.</em>
      </h1>

      {notice && (
        <p className={`toast ${notice.kind === "error" ? "error" : "ok"}`} role="status">
          {notice.text}
        </p>
      )}
      {!data && !notice && <LoadingPanel text="Loading referrals…" />}

      {data && (
        <>
          <div className="stats">
            <div className="stat-card">
              <b>{data.summary.awarded}</b>
              <span>Awarded</span>
            </div>
            <div className="stat-card">
              <b>{data.summary.pending}</b>
              <span>Pending</span>
            </div>
            <div className="stat-card">
              <b>{data.summary.reversed}</b>
              <span>Reversed</span>
            </div>
            <div className="stat-card">
              <b>{data.summary.total_bonus_stamps}</b>
              <span>Bonus Stamps</span>
            </div>
          </div>

          <form className="panel" onSubmit={saveSettings}>
            <h2 style={{ marginTop: 0 }}>Program settings</h2>
            <label className="check" style={{ marginBottom: 10 }}>
              <input
                type="checkbox"
                checked={enabledInput}
                onChange={(e) => setEnabledInput(e.target.checked)}
              />
              <span>Referrals enabled for this salon</span>
            </label>
            <label htmlFor="ref-bonus">
              Bonus stamps per referred friend&apos;s first visit (0–10)
              <input
                id="ref-bonus"
                className="field"
                type="number"
                min={0}
                max={10}
                value={bonusInput}
                onChange={(e) => setBonusInput(Math.max(0, Math.min(10, Number(e.target.value) || 0)))}
                required
              />
            </label>
            <button className="button lg" disabled={busy}>
              Save referral settings
            </button>
          </form>

          <section className="panel">
            <label htmlFor="ref-search" style={{ marginBottom: 0 }}>
              Search codes or customers
              <input
                id="ref-search"
                className="field"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Code, name, ID, or status…"
              />
            </label>
          </section>

          {reverseTarget && (
            <form className="panel" onSubmit={confirmReverse} style={{ borderColor: "var(--danger-text)" }}>
              <h3 style={{ marginTop: 0 }}>Reverse referral bonus</h3>
              <p className="muted small" style={{ marginTop: 0 }}>
                Debit <strong>{reverseTarget.bonus_stamps}</strong> bonus stamp(s) from{" "}
                <strong>{reverseTarget.referrer_name}</strong> for referring{" "}
                <strong>{reverseTarget.referred_name}</strong>. The friend&apos;s own visit is kept intact. An audit
                record is saved.
              </p>
              <label htmlFor="rev-reason">
                Reason
                <input
                  id="rev-reason"
                  className="field"
                  value={reverseReason}
                  onChange={(e) => setReverseReason(e.target.value)}
                  minLength={3}
                  required
                  placeholder="Duplicate / fraudulent referral"
                />
              </label>
              <div className="grid-2" style={{ gap: 8 }}>
                <button className="button danger" disabled={busy || reverseReason.trim().length < 3}>
                  Confirm reverse
                </button>
                <button
                  type="button"
                  className="button secondary"
                  onClick={() => {
                    setReverseTarget(null);
                    setReverseReason("");
                  }}
                >
                  Cancel
                </button>
              </div>
            </form>
          )}

          <section className="panel">
            <h2 style={{ marginTop: 0 }}>Who referred whom ({data.history.length})</h2>
            {data.history.length === 0 ? (
              <p className="muted small">No referral activity matches yet.</p>
            ) : (
              data.history.map((h, idx) => (
                <div className="item" key={h.award_id || `${h.referrer_member_code}-${h.referred_member_code}-${idx}`} style={{ alignItems: "flex-start", gap: 10 }}>
                  <div>
                    <strong className="small">
                      {h.referrer_name} → {h.referred_name}
                    </strong>
                    <div className="muted small mono">
                      {h.referral_code} · +{h.bonus_stamps} stamp{h.bonus_stamps === 1 ? "" : "s"}
                    </div>
                    {h.awarded_at && (
                      <div className="muted small">{formatLocalDateTime(h.awarded_at)}</div>
                    )}
                    {h.reversal_reason && (
                      <div className="small" style={{ color: "var(--danger-text)" }}>
                        Reversed: {h.reversal_reason}
                      </div>
                    )}
                  </div>
                  <div className="row" style={{ gap: 6, flexWrap: "wrap", justifyContent: "flex-end" }}>
                    <span className={h.status === "awarded" ? "pill ok" : h.status === "reversed" ? "pill warn" : "pill"}>
                      {h.status}
                    </span>
                    {h.status === "awarded" && h.award_id && (
                      <button
                        type="button"
                        className="button danger"
                        style={{ padding: "6px 10px", fontSize: 11 }}
                        disabled={busy}
                        onClick={() => {
                          setReverseTarget(h);
                          setReverseReason("");
                        }}
                      >
                        Reverse
                      </button>
                    )}
                  </div>
                </div>
              ))
            )}
          </section>

          <section className="panel">
            <h2 style={{ marginTop: 0 }}>Customer referral codes ({data.codes.length})</h2>
            {data.codes.length === 0 ? (
              <p className="muted small">No customer codes match your search.</p>
            ) : (
              data.codes.map((r) => (
                <div className="item" key={r.customer_id} style={{ flexDirection: "column", alignItems: "stretch", gap: 8 }}>
                  <div className="row between" style={{ gap: 8 }}>
                    <div>
                      <strong className="small">{r.customer_name}</strong>{" "}
                      <span className="muted small mono">ID: {r.member_code}</span>
                      <div className="muted small mono">
                        Code: {r.referral_code} · {r.completed_referrals} awarded
                      </div>
                    </div>
                    <span className={r.disabled ? "pill warn" : "pill ok"}>
                      {r.disabled ? "Disabled" : "Active"}
                    </span>
                  </div>
                  <div className="grid-2" style={{ gap: 8 }}>
                    <button
                      type="button"
                      className="button secondary"
                      disabled={busy}
                      onClick={() => void toggleCode(r)}
                    >
                      {r.disabled ? "Enable code" : "Disable code"}
                    </button>
                    <button
                      type="button"
                      className="button secondary"
                      disabled={busy}
                      onClick={() => void regenerateCode(r)}
                    >
                      Regenerate
                    </button>
                  </div>
                </div>
              ))
            )}
          </section>
        </>
      )}
    </OwnerShell>
  );
}
