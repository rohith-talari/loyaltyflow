"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, generateIdempotencyKey, ownerFetch, ownerLoginUrl, setTabSessionSlot } from "../../lib/api";
import { LoadingPanel, OwnerShell, formatLocalDateTime } from "../../lib/ui";

type MeResponse = {
  user: { role: string; salon_id: string | null };
  salons: { id: string; name: string }[];
};

type Overview = {
  salon: { timezone: string };
  rewards: {
    id: string;
    name: string;
    member_code?: string;
    reward: string;
    redemption_code: string;
    expires_at: string;
  }[];
  recent_redeemed: {
    id: string;
    name: string;
    member_code?: string;
    reward: string;
    redemption_code: string;
  }[];
  messages: { id: string; kind: string; status: string; text: string }[];
};

export default function RewardsPage() {
  const [salonId, setSalonId] = useState("");
  const [overview, setOverview] = useState<Overview | null>(null);
  const [code, setCode] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [voidTarget, setVoidTarget] = useState<{ id: string; label: string; restore: boolean } | null>(null);
  const [reason, setReason] = useState("");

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
      const ov = await ownerFetch<Overview>(`/api/salons/${encodeURIComponent(salonId)}/overview`);
      setOverview(ov);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = ownerLoginUrl(window.location.pathname + window.location.search);
        return;
      }
      setError((e as Error).message);
    }
  }, [salonId]);

  useEffect(() => {
    if (salonId) void load();
  }, [salonId, load]);

  async function redeemByCode(e: FormEvent) {
    e.preventDefault();
    setError("");
    setNotice("");
    try {
      const d = await ownerFetch<{ reward_name: string; redemption_code: string }>(
        `/api/salons/${encodeURIComponent(salonId)}/rewards/redeem-by-code`,
        { idempotencyKey: generateIdempotencyKey(), body: { redemption_code: code } }
      );
      setCode("");
      setNotice(`Redeemed ${d.reward_name} (${d.redemption_code}).`);
      await load();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  async function redeem(id: string, redemptionCode: string) {
    setError("");
    setNotice("");
    try {
      await ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/rewards/${id}/redeem`, {
        idempotencyKey: generateIdempotencyKey(),
        body: {},
      });
      setNotice(`Redeemed ${redemptionCode}.`);
      await load();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  async function confirmRewardAction(e: FormEvent) {
    e.preventDefault();
    if (!voidTarget) return;
    setError("");
    setNotice("");
    try {
      const res = await ownerFetch<{ status: string }>(
        `/api/salons/${encodeURIComponent(salonId)}/rewards/${voidTarget.id}/void`,
        { idempotencyKey: generateIdempotencyKey(), body: { reason, restore: voidTarget.restore } }
      );
      setNotice(`Reward ${res.status}: ${reason}`);
      setVoidTarget(null);
      setReason("");
      await load();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  return (
    <OwnerShell title="REWARDS" salonId={salonId}>
      <p className="eyebrow">Counter Redemption</p>
      <h1 className="title">
        Rewards &amp; <em>codes.</em>
      </h1>

      <form className="panel" onSubmit={redeemByCode}>
        <label htmlFor="r-code">
          Redeem by code
          <input
            id="r-code"
            className="field mono"
            value={code}
            onChange={(e) => setCode(e.target.value.toUpperCase())}
            placeholder="LF-XXXX-XXXX"
            required
          />
        </label>
        <button className="button lg">Redeem code</button>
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

      {!overview && !error && <LoadingPanel text="Loading rewards…" />}

      {overview && (
        <>
          <section className="panel">
            <h2 style={{ marginTop: 0 }}>Available ({overview.rewards.length})</h2>
            {overview.rewards.length === 0 ? (
              <p className="muted small empty-state">No open rewards waiting to be redeemed.</p>
            ) : (
              overview.rewards.map((r) => (
                <div className="item" key={r.id}>
                  <div style={{ flex: "1 1 200px" }}>
                    <strong>{r.name}</strong>: {r.reward}
                    <div className="mono muted small">
                      {r.redemption_code} • exp {formatLocalDateTime(r.expires_at, overview.salon.timezone)}
                    </div>
                  </div>
                  <div className="row">
                    <button type="button" className="button" onClick={() => void redeem(r.id, r.redemption_code)}>
                      Redeem
                    </button>
                    <button
                      type="button"
                      className="button danger"
                      onClick={() => {
                        setReason("");
                        setVoidTarget({ id: r.id, label: r.redemption_code, restore: false });
                      }}
                    >
                      Void
                    </button>
                  </div>
                </div>
              ))
            )}
          </section>

          <section className="panel">
            <h2 style={{ marginTop: 0 }}>Recently redeemed ({overview.recent_redeemed.length})</h2>
            {overview.recent_redeemed.length === 0 ? (
              <p className="muted small">None redeemed yet.</p>
            ) : (
              overview.recent_redeemed.map((r) => (
                <div className="item" key={r.id}>
                  <div>
                    <strong>{r.name}</strong> • {r.reward}
                    <div className="mono muted small">{r.redemption_code}</div>
                  </div>
                  <button
                    type="button"
                    className="button secondary"
                    onClick={() => {
                      setReason("");
                      setVoidTarget({ id: r.id, label: `Reverse ${r.redemption_code}`, restore: true });
                    }}
                  >
                    Reverse
                  </button>
                </div>
              ))
            )}
          </section>

          {overview.messages.length > 0 && (
            <section className="panel">
              <h2 style={{ marginTop: 0 }}>Campaign emails</h2>
              {overview.messages.map((m) => (
                <div className="item" key={m.id}>
                  <div className="small" style={{ flex: 1 }}>
                    <strong>{m.kind}:</strong> {m.text}
                  </div>
                  <span className={m.status === "sent" ? "pill ok" : m.status === "suppressed" ? "pill warn" : "pill"}>
                    {m.status}
                  </span>
                </div>
              ))}
            </section>
          )}
        </>
      )}

      {voidTarget && (
        <div className="modal-backdrop">
          <form className="modal" onSubmit={confirmRewardAction}>
            <p className="eyebrow">Audit Action</p>
            <h2 style={{ marginTop: 0 }}>
              {voidTarget.restore ? "Reverse redemption" : "Void reward"}: {voidTarget.label}
            </h2>
            <label htmlFor="rw-reason">
              Reason (required)
              <input id="rw-reason" className="field" value={reason} onChange={(e) => setReason(e.target.value)} required />
            </label>
            <div className="grid-2">
              <button className={voidTarget.restore ? "button" : "button danger"}>Confirm</button>
              <button type="button" className="button secondary" onClick={() => setVoidTarget(null)}>
                Cancel
              </button>
            </div>
          </form>
        </div>
      )}
    </OwnerShell>
  );
}
