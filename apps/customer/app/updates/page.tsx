"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, customerFetch } from "../../lib/api";
import { CustomerShell, LoadingPanel, formatLocalDateTime } from "../../lib/ui";
import { PushOptInCard } from "../../components/PushOptInCard";

type InboxItem = {
  id: string;
  update_id: string | null;
  kind: string;
  title: string;
  body: string;
  read: boolean;
  read_at: string | null;
  created_at: string | null;
};

type UpdatesPayload = {
  salon_id: string;
  salon_name: string;
  push_configured: boolean;
  push_ok: boolean;
  active_devices: number;
  unread_count: number;
  items: InboxItem[];
};

const KIND_LABEL: Record<string, string> = {
  salon_update: "Offer",
  birthday: "Birthday",
  winback: "We miss you",
  service_reminder: "Reminder",
};

export default function UpdatesInboxPage() {
  const [data, setData] = useState<UpdatesPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await customerFetch<UpdatesPayload>("/api/customer/updates");
      setData(res);
      setError("");
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = "/login";
        return;
      }
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function markAllRead() {
    setBusy(true);
    try {
      await customerFetch("/api/customer/updates/read", { body: {} });
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function markOneRead(id: string) {
    try {
      await customerFetch("/api/customer/updates/read", { body: { id } });
      setData((prev) =>
        prev
          ? {
              ...prev,
              unread_count: Math.max(0, prev.unread_count - 1),
              items: prev.items.map((x) => (x.id === id ? { ...x, read: true } : x)),
            }
          : prev
      );
    } catch {}
  }

  return (
    <CustomerShell title="UPDATES" brandName={data?.salon_name || undefined}>
      <div className="row between" style={{ marginBottom: 6 }}>
        <div>
          <p className="eyebrow" style={{ marginBottom: 2 }}>
            Inbox
          </p>
          <h1 className="title" style={{ margin: 0 }}>
            Salon <em>updates.</em>
          </h1>
        </div>
        {data && data.unread_count > 0 && (
          <button
            type="button"
            className="button secondary"
            disabled={busy}
            onClick={() => void markAllRead()}
          >
            Mark all read
          </button>
        )}
      </div>

      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {loading && !data && <LoadingPanel text="Loading your updates…" />}

      {data && (
        <>
          <PushOptInCard
            salonName={data.salon_name}
            mode="settings"
            onChanged={() => {
              void load();
            }}
          />

          <section className="panel" aria-label="Messages from this salon">
            <div className="row between" style={{ marginBottom: 8 }}>
              <h2 style={{ margin: 0, fontSize: 22 }}>
                From {data.salon_name}
              </h2>
              <Link href="/my-salons" className="small">
                Switch salon
              </Link>
            </div>

            {data.items.length === 0 ? (
              <p className="muted small" style={{ margin: "12px 0 4px" }}>
                No updates or reminders yet from {data.salon_name}. Offers and reminders will appear here even if notifications are turned off.
              </p>
            ) : (
              data.items.map((item) => (
                <article
                  key={item.id}
                  className="item"
                  style={{
                    display: "block",
                    borderLeft: item.read ? "none" : "3px solid var(--accent-amber)",
                    paddingLeft: item.read ? 0 : 12,
                  }}
                >
                  <div className="row between" style={{ gap: 8, alignItems: "flex-start" }}>
                    <div style={{ minWidth: 0 }}>
                      <span className="pill" style={{ marginBottom: 6 }}>
                        {KIND_LABEL[item.kind] || "Update"}
                      </span>
                      <h3 style={{ margin: "4px 0 4px", fontSize: 17 }}>{item.title}</h3>
                    </div>
                    {!item.read && (
                      <button
                        type="button"
                        className="link-dismiss"
                        style={{ marginTop: 0, whiteSpace: "nowrap" }}
                        onClick={() => void markOneRead(item.id)}
                      >
                        Mark read
                      </button>
                    )}
                  </div>
                  <p className="muted small" style={{ margin: "2px 0 6px", whiteSpace: "pre-wrap" }}>
                    {item.body}
                  </p>
                  <div className="muted" style={{ fontSize: 12 }}>
                    {formatLocalDateTime(item.created_at)}
                  </div>
                </article>
              ))
            )}
          </section>
        </>
      )}
    </CustomerShell>
  );
}
