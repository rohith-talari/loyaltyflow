"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { customerFetch } from "../lib/api";

type PushStatus = {
  configured: boolean;
  public_key: string | null;
  salon_id: string;
  salon_name: string;
  push_ok: boolean;
  active_devices: number;
  unread_count: number;
};

function urlBase64ToUint8Array(base64String: string): Uint8Array {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const rawData = atob(base64);
  const output = new Uint8Array(rawData.length);
  for (let i = 0; i < rawData.length; ++i) {
    output[i] = rawData.charCodeAt(i);
  }
  return output;
}

export function PushOptInCard({
  salonName,
  mode = "prompt",
  onChanged,
}: {
  salonName?: string | null;
  mode?: "prompt" | "settings";
  onChanged?: (pushOk: boolean) => void;
}) {
  const [status, setStatus] = useState<PushStatus | null>(null);
  const [isIos, setIsIos] = useState(false);
  const [isStandalone, setIsStandalone] = useState(false);
  const [supported, setSupported] = useState(true);
  const [permission, setPermission] = useState<NotificationPermission | "unsupported">("default");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [errMsg, setErrMsg] = useState("");
  const [dismissed, setDismissed] = useState(false);

  const load = useCallback(async () => {
    try {
      const s = await customerFetch<PushStatus>("/api/customer/push/status");
      setStatus(s);
    } catch {}
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const ua = window.navigator.userAgent || "";
    const iosDevice = /iPad|iPhone|iPod/.test(ua) && !(window as Window & { MSStream?: unknown }).MSStream;
    const standalone =
      window.matchMedia?.("(display-mode: standalone)").matches ||
      Boolean((window.navigator as Navigator & { standalone?: boolean }).standalone);
    setIsIos(iosDevice);
    setIsStandalone(standalone);

    const hasPush =
      "serviceWorker" in navigator &&
      "PushManager" in window &&
      typeof Notification !== "undefined";
    setSupported(hasPush);
    setPermission(hasPush ? Notification.permission : "unsupported");

    void load();
  }, [load]);

  async function enablePush() {
    setBusy(true);
    setErrMsg("");
    setNotice("");
    try {
      if (!status?.configured || !status.public_key) {
        setErrMsg("Push notifications aren't switched on yet. You can still read every offer in Updates.");
        return;
      }
      if (!supported) {
        setErrMsg("This browser doesn't support app notifications. Read all offers in Updates anytime.");
        return;
      }
      const perm = await Notification.requestPermission();
      setPermission(perm);
      if (perm !== "granted") {
        setErrMsg("Notifications are blocked. You can allow them in browser settings, or read offers in Updates.");
        return;
      }
      const reg = await navigator.serviceWorker.ready;
      let sub = await reg.pushManager.getSubscription();
      if (!sub) {
        sub = await reg.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlBase64ToUint8Array(status.public_key) as BufferSource,
        });
      }
      const json = sub.toJSON();
      await customerFetch("/api/customer/push/subscribe", {
        body: { subscription: json },
      });
      setNotice(`Notifications turned on for ${salonName || status.salon_name || "this salon"}.`);
      onChanged?.(true);
      await load();
    } catch (e) {
      setErrMsg((e as Error).message || "Could not turn on notifications. Try again.");
    } finally {
      setBusy(false);
    }
  }

  async function disablePush() {
    setBusy(true);
    setErrMsg("");
    setNotice("");
    try {
      let endpoint = "";
      if (supported) {
        const reg = await navigator.serviceWorker.ready;
        const sub = await reg.pushManager.getSubscription();
        if (sub) {
          endpoint = sub.endpoint;
        }
      }
      await customerFetch("/api/customer/push/unsubscribe", {
        body: { endpoint, all_devices: true },
      });
      setNotice(`Notifications turned off for ${salonName || status?.salon_name || "this salon"}.`);
      onChanged?.(false);
      await load();
    } catch (e) {
      setErrMsg((e as Error).message || "Could not turn off notifications.");
    } finally {
      setBusy(false);
    }
  }

  if (mode === "prompt" && dismissed) return null;
  if (mode === "prompt" && status?.push_ok) return null;

  const displayName = salonName || status?.salon_name || "this salon";

  return (
    <section className={mode === "prompt" ? "a2hs-card" : "panel"} aria-label="Salon notifications">
      <p className="eyebrow" style={{ marginBottom: 4 }}>
        {mode === "prompt" ? "Offers & reminders" : `Notifications for ${displayName}`}
      </p>
      {mode === "prompt" ? (
        <h3 style={{ margin: "0 0 6px", fontSize: 22 }}>Get offers from {displayName}</h3>
      ) : (
        <div className="row between" style={{ marginBottom: 8 }}>
          <strong>App notifications</strong>
          <span className={status?.push_ok ? "pill ok" : "pill"}>
            {status?.push_ok ? "On" : "Off"}
          </span>
        </div>
      )}

      <p className="small muted" style={{ margin: "0 0 12px" }}>
        No app store needed. Turn notifications on or off anytime for {displayName} only. You can also read every offer in your{" "}
        <Link href="/updates">Updates inbox</Link>.
      </p>

      {notice && (
        <p className="toast ok" role="status" style={{ marginBottom: 10 }}>
          {notice}
        </p>
      )}
      {errMsg && (
        <p className="toast error" role="alert" style={{ marginBottom: 10 }}>
          {errMsg}
        </p>
      )}

      {isIos && !isStandalone && (
        <div className="steps-list" style={{ marginBottom: 12 }}>
          <div>
            <h3>On iPhone (required for notifications)</h3>
            <p>
              1. Tap the <strong>Share</strong> button in Safari.
              <br />
              2. Tap <strong>Add to Home Screen</strong>.
              <br />
              3. Open LoyaltyFlow from your Home Screen and sign in with your email code.
              <br />
              4. Tap <strong>Turn on notifications</strong> below.
            </p>
          </div>
        </div>
      )}

      {permission === "denied" && (
        <p className="small muted" style={{ margin: "0 0 10px" }}>
          Notifications are currently blocked in your browser settings. Allow notifications for this site, then try again.
        </p>
      )}

      {status && !status.configured && (
        <p className="small muted" style={{ margin: "0 0 10px" }}>
          Live alerts aren&apos;t active on this site yet. All offers and reminders still appear in your Updates inbox.
        </p>
      )}

      <div style={{ display: "grid", gap: 8 }}>
        {status?.push_ok ? (
          <button type="button" className="button secondary lg" disabled={busy} onClick={() => void disablePush()}>
            {busy ? "Turning off…" : `Turn off notifications for ${displayName}`}
          </button>
        ) : (
          <button
            type="button"
            className="button lg"
            disabled={busy || (isIos && !isStandalone) || !status?.configured}
            onClick={() => void enablePush()}
          >
            {busy ? "Turning on…" : "Turn on notifications"}
          </button>
        )}
        {mode === "prompt" && (
          <button type="button" className="link-dismiss" onClick={() => setDismissed(true)}>
            Not now
          </button>
        )}
      </div>
    </section>
  );
}
