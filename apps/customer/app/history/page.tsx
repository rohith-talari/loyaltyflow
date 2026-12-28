"use client";
import { useEffect, useState } from "react";
import { ApiError, customerFetch } from "../../lib/api";
import { CustomerShell, LoadingPanel, formatLocalDateTime } from "../../lib/ui";

type LedgerRow = {
  id: string;
  entry_type: string;
  delta: number;
  balance_after: number;
  metadata: Record<string, unknown>;
  created_at: string;
};

function label(entryType: string): string {
  switch (entryType) {
    case "visit_stamp":
      return "QR check-in stamp";
    case "referral_bonus":
      return "Referral bonus";
    case "reward_unlock":
      return "Reward unlocked";
    default:
      return "Stamp adjustment";
  }
}

export default function HistoryPage() {
  const [items, setItems] = useState<LedgerRow[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    customerFetch<{ items: LedgerRow[] }>("/api/customer/history")
      .then((res) => setItems(res.items))
      .catch((e) => {
        if (e instanceof ApiError && e.status === 401) {
          window.location.href = "/login";
          return;
        }
        setError((e as Error).message);
      });
  }, []);

  return (
    <CustomerShell title="HISTORY">
      <p className="eyebrow">Ledger</p>
      <h1 className="title">
        Stamp <em>history.</em>
      </h1>

      {!items && !error && <LoadingPanel text="Loading history…" />}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {items && items.length === 0 && (
        <section className="panel empty-state">
          <p className="muted">No stamps recorded yet. Scan the salon QR on your next visit.</p>
        </section>
      )}
      {items && items.length > 0 && (
        <section className="panel">
          {items.map((row) => (
            <div className="item" key={row.id}>
              <div>
                <strong>{label(row.entry_type)}</strong>
                <div className="muted small">{formatLocalDateTime(row.created_at)}</div>
              </div>
              <span className={row.delta > 0 ? "pill ok" : "pill"}>
                {row.delta > 0 ? `+${row.delta}` : row.delta} · Bal {row.balance_after}
              </span>
            </div>
          ))}
        </section>
      )}
    </CustomerShell>
  );
}
