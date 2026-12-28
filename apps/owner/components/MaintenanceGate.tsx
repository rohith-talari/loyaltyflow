"use client";

import { useEffect, useState } from "react";

export const SALON_SUSPENDED_EVENT = "loyaltyflow:salon-suspended";

export type MaintenancePayload = {
  salonName?: string;
  message?: string;
};

export function emitSalonSuspended(payload: MaintenancePayload): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent<MaintenancePayload>(SALON_SUSPENDED_EVENT, { detail: payload }));
}

export function MaintenanceGate() {
  const [state, setState] = useState<MaintenancePayload | null>(null);
  const [checking, setChecking] = useState(false);

  useEffect(() => {
    const onSuspended = (event: Event) => {
      const detail = (event as CustomEvent<MaintenancePayload>).detail ?? {};
      setState({
        salonName: detail.salonName || "This salon portal",
        message:
          detail.message ||
          "This salon service is temporarily paused by the administrator. All customer records, stamps, and reports remain safely stored.",
      });
    };
    window.addEventListener(SALON_SUSPENDED_EVENT, onSuspended);

    fetch("/api/public/status", { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { suspended?: boolean; salon_name?: string; reason?: string | null } | null) => {
        if (data?.suspended) {
          setState({
            salonName: data.salon_name || "This salon portal",
            message:
              data.reason ||
              "This salon service is temporarily paused by the administrator. All customer records, stamps, and reports remain safely stored.",
          });
        }
      })
      .catch(() => {});

    return () => {
      window.removeEventListener(SALON_SUSPENDED_EVENT, onSuspended);
    };
  }, []);

  async function recheck() {
    setChecking(true);
    try {
      const res = await fetch("/api/public/status", { cache: "no-store" });
      if (res.ok) {
        const data = (await res.json()) as { suspended?: boolean; salon_name?: string; reason?: string | null };
        if (!data.suspended) {
          setState(null);
          window.location.reload();
          return;
        }
        setState({
          salonName: data.salon_name || "This salon portal",
          message:
            data.reason ||
            "This salon service is temporarily paused by the administrator. All customer records, stamps, and reports remain safely stored.",
        });
      }
    } catch {
      // Keep maintenance notice visible while unreachable.
    } finally {
      setChecking(false);
    }
  }

  if (!state) return null;

  return (
    <div
      role="alertdialog"
      aria-modal="true"
      aria-labelledby="lf-owner-maint-title"
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 9999,
        display: "grid",
        placeItems: "center",
        padding: 24,
        background: "rgba(8, 8, 8, 0.96)",
        color: "#f5f5f5",
        fontFamily: "system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
      }}
    >
      <div
        style={{
          maxWidth: 460,
          width: "100%",
          background: "#121212",
          border: "1px solid #262626",
          borderRadius: 16,
          padding: "32px 26px",
          textAlign: "center",
        }}
      >
        <div
          style={{
            display: "inline-block",
            fontSize: 11,
            fontWeight: 700,
            textTransform: "uppercase",
            letterSpacing: "0.12em",
            color: "#fcd34d",
            background: "#2d1b06",
            border: "1px solid #92400e",
            borderRadius: 999,
            padding: "5px 12px",
            marginBottom: 16,
          }}
        >
          Salon Paused
        </div>
        <h2 id="lf-owner-maint-title" style={{ margin: "0 0 10px", fontSize: 22 }}>
          {state.salonName} is in maintenance mode
        </h2>
        <p style={{ margin: "0 0 18px", color: "#9ca3af", fontSize: 14, lineHeight: 1.55 }}>{state.message}</p>
        <button
          type="button"
          disabled={checking}
          onClick={recheck}
          style={{
            borderRadius: 8,
            padding: "10px 18px",
            fontSize: 12,
            fontWeight: 700,
            textTransform: "uppercase",
            letterSpacing: "0.06em",
            border: "1px solid #3f3f46",
            background: "#f5f5f5",
            color: "#080808",
            cursor: checking ? "wait" : "pointer",
            opacity: checking ? 0.7 : 1,
          }}
        >
          {checking ? "Checking..." : "Check Again"}
        </button>
      </div>
    </div>
  );
}
