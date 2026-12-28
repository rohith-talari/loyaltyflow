"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import { ownerFetch } from "../lib/api";
import {
  QueueResponse,
  QueueVisitItem,
  ServiceStaffItem,
  TrackingServiceOption,
} from "../lib/tracking";
import { VisitDetailsPicker } from "./VisitDetailsPicker";

function fmtTimer(totalSec: number): string {
  const s = Math.max(0, Math.floor(totalSec));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

function fmtTime(iso: string, tz?: string): string {
  try {
    return new Intl.DateTimeFormat(undefined, {
      hour: "numeric",
      minute: "2-digit",
      ...(tz ? { timeZone: tz } : {}),
    }).format(new Date(iso));
  } catch {
    return new Date(iso).toLocaleTimeString();
  }
}

const EXCLUDED_PATHS = new Set(["/", "/login", "/signup", "/forgot-password", "/verify-email", "/display", "/salons"]);

export function VisitTrackingQueue({ salonId }: { salonId?: string }) {
  const pathname = usePathname() || "";
  const isEligiblePath = !EXCLUDED_PATHS.has(pathname) && Boolean(salonId);

  const [enabled, setEnabled] = useState(false);
  const [timezone, setTimezone] = useState<string | undefined>();
  const [queue, setQueue] = useState<QueueVisitItem[]>([]);
  const [activeVisit, setActiveVisit] = useState<QueueVisitItem | null>(null);
  const [services, setServices] = useState<TrackingServiceOption[]>([]);
  const [staffList, setStaffList] = useState<ServiceStaffItem[]>([]);
  const [secondsLeft, setSecondsLeft] = useState(0);
  const [banner, setBanner] = useState<string>("");

  const serverOffsetRef = useRef(0);
  const activeVisitIdRef = useRef<string | null>(null);
  activeVisitIdRef.current = activeVisit?.visit_id ?? null;

  const pollQueue = useCallback(async () => {
    if (!isEligiblePath || !salonId) return;
    try {
      const res = await ownerFetch<QueueResponse>(
        `/api/salons/${encodeURIComponent(salonId)}/tracking/queue`
      );
      serverOffsetRef.current = Date.parse(res.server_time) - Date.now();
      setEnabled(Boolean(res.enabled));
      setTimezone(res.timezone);
      setServices(res.services || []);
      setStaffList(res.service_staff || []);

      if (!res.enabled) {
        setQueue([]);
        setActiveVisit(null);
        return;
      }

      const incoming = res.active_popup_queue || [];
      setQueue(incoming);

      // Pin the currently open popup so newer scans never overwrite an in-progress form.
      if (activeVisitIdRef.current) {
        const stillActive = incoming.find((v) => v.visit_id === activeVisitIdRef.current);
        if (!stillActive) {
          setActiveVisit(null);
        }
      } else if (incoming.length > 0) {
        setActiveVisit(incoming[0]);
      }
    } catch {
      // Quietly retry on next poll; never disrupt the owner's current page.
    }
  }, [isEligiblePath, salonId]);

  useEffect(() => {
    if (!isEligiblePath || !salonId) {
      setActiveVisit(null);
      setQueue([]);
      setEnabled(false);
      return;
    }
    void pollQueue();
    const id = setInterval(() => void pollQueue(), enabled ? 6000 : 12000);
    const onChange = () => void pollQueue();
    window.addEventListener("lf:tracking-changed", onChange);
    return () => {
      clearInterval(id);
      window.removeEventListener("lf:tracking-changed", onChange);
    };
  }, [isEligiblePath, salonId, enabled, pollQueue]);

  useEffect(() => {
    if (!activeVisit) {
      setSecondsLeft(0);
      return;
    }
    const tick = () => {
      const nowServerMs = Date.now() + serverOffsetRef.current;
      const diff = Math.max(0, Math.floor((Date.parse(activeVisit.details_expires_at) - nowServerMs) / 1000));
      setSecondsLeft(diff);
      if (diff === 0) {
        const expiredId = activeVisit.visit_id;
        activeVisitIdRef.current = null;
        setActiveVisit(null);
        setBanner(`Moved ${activeVisit.customer_name}'s visit to Pending details.`);
        setQueue((prev) => {
          const rest = prev.filter((v) => v.visit_id !== expiredId);
          return rest;
        });
        void pollQueue();
      }
    };
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, [activeVisit, pollQueue]);

  useEffect(() => {
    if (!banner) return;
    const t = setTimeout(() => setBanner(""), 4500);
    return () => clearTimeout(t);
  }, [banner]);

  function advanceAfterAction(handledVisitId: string, message: string) {
    setBanner(message);
    activeVisitIdRef.current = null;
    setActiveVisit(null);
    setQueue((prev) => prev.filter((v) => v.visit_id !== handledVisitId));
    void pollQueue();
  }

  const waitingCount = activeVisit
    ? queue.filter((v) => v.visit_id !== activeVisit.visit_id).length
    : 0;

  if (!isEligiblePath) return null;

  return (
    <>
      {banner && !activeVisit && (
        <div
          className="toast ok no-print"
          role="status"
          style={{
            position: "fixed",
            bottom: 76,
            left: 12,
            right: 12,
            maxWidth: 420,
            margin: "0 auto",
            zIndex: 70,
          }}
        >
          {banner}
        </div>
      )}

      {activeVisit && salonId && (
        <div className="modal-backdrop no-print" role="dialog" aria-modal="true" aria-labelledby="vtq-title">
          <div className="modal" style={{ maxHeight: "90vh", overflowY: "auto", width: "min(440px, 100%)" }}>
            <div className="row between" style={{ gap: 8, alignItems: "center", marginBottom: 6 }}>
              <span className="eyebrow" style={{ margin: 0 }}>
                New check-in
              </span>
              <div className="row" style={{ gap: 6 }}>
                {waitingCount > 0 && (
                  <span className="pill" style={{ fontSize: 11 }}>
                    +{waitingCount} waiting
                  </span>
                )}
                <span className={secondsLeft <= 60 ? "pill warn mono" : "pill mono"} style={{ fontSize: 12 }}>
                  {fmtTimer(secondsLeft)}
                </span>
              </div>
            </div>

            <h2 id="vtq-title" style={{ margin: "0 0 2px" }}>
              {activeVisit.customer_name}
            </h2>
            <p className="muted small" style={{ margin: "0 0 12px" }}>
              Scanned at {fmtTime(activeVisit.stamped_at, timezone)} · {activeVisit.member_code} · Stamp already added
            </p>

            <VisitDetailsPicker
              salonId={salonId}
              visitId={activeVisit.visit_id}
              services={services}
              staffList={staffList}
              allowSkip
              onSaved={() => advanceAfterAction(activeVisit.visit_id, "Visit details saved and locked.")}
              onSkipped={() => advanceAfterAction(activeVisit.visit_id, "Moved to Pending details.")}
              onLocked={(msg) => advanceAfterAction(activeVisit.visit_id, msg)}
            />
          </div>
        </div>
      )}
    </>
  );
}
