"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { generateIdempotencyKey, ownerFetch } from "../lib/api";
import {
  ServiceStaffItem,
  TrackingServiceOption,
  formatMoneyMinor,
  getDefaultServiceStaffId,
  setLastServiceStaffId,
} from "../lib/tracking";

type SelectedLine = {
  key: string;
  service: TrackingServiceOption;
  staffId: string;
};

export function VisitDetailsPicker({
  salonId,
  visitId,
  services,
  staffList,
  allowSkip = true,
  onSaved,
  onSkipped,
  onLocked,
  onClose,
}: {
  salonId: string;
  visitId: string;
  services: TrackingServiceOption[];
  staffList: ServiceStaffItem[];
  allowSkip?: boolean;
  onSaved: () => void;
  onSkipped?: () => void;
  onLocked?: (msg: string) => void;
  onClose?: () => void;
}) {
  const activeStaff = useMemo(() => staffList.filter((s) => s.is_active), [staffList]);
  const activeServices = useMemo(() => services.filter((s) => s.is_active), [services]);
  const defaultStaffId = useMemo(
    () => getDefaultServiceStaffId(salonId, activeStaff),
    [salonId, activeStaff]
  );

  const [query, setQuery] = useState("");
  const [lines, setLines] = useState<SelectedLine[]>(() =>
    activeServices.length === 1 && defaultStaffId
      ? [{ key: `${activeServices[0].id}-init`, service: activeServices[0], staffId: defaultStaffId }]
      : []
  );
  const [busy, setBusy] = useState(false);
  const [skipping, setSkipping] = useState(false);
  const [error, setError] = useState("");
  const saveKeyRef = useRef<{ sig: string; key: string } | null>(null);
  const skipKeyRef = useRef<string | null>(null);

  useEffect(() => {
    setQuery("");
    setError("");
    saveKeyRef.current = null;
    skipKeyRef.current = null;
    setLines(
      activeServices.length === 1 && defaultStaffId
        ? [{ key: `${activeServices[0].id}-${visitId}`, service: activeServices[0], staffId: defaultStaffId }]
        : []
    );
    // Reset only when switching to a different visit so background polls never wipe selections.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visitId]);

  const filteredServices = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return activeServices;
    return activeServices.filter(
      (s) => s.name.toLowerCase().includes(q) || s.category.toLowerCase().includes(q)
    );
  }, [activeServices, query]);

  const listedTotalMinor = useMemo(
    () => lines.reduce((sum, ln) => sum + (ln.service.price_minor || 0), 0),
    [lines]
  );
  const currency = lines[0]?.service.currency || activeServices[0]?.currency || "INR";

  function addService(svc: TrackingServiceOption) {
    setError("");
    const nextStaff = lines[lines.length - 1]?.staffId || defaultStaffId;
    setLines((prev) => [
      ...prev,
      {
        key: `${svc.id}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        service: svc,
        staffId: nextStaff,
      },
    ]);
  }

  function updateLineStaff(lineKey: string, staffId: string) {
    setError("");
    setLastServiceStaffId(salonId, staffId);
    setLines((prev) => prev.map((ln) => (ln.key === lineKey ? { ...ln, staffId } : ln)));
  }

  function removeLine(lineKey: string) {
    setLines((prev) => prev.filter((ln) => ln.key !== lineKey));
  }

  async function handleSave() {
    if (busy || skipping) return;
    if (lines.length === 0) {
      setError("Pick at least one service first.");
      return;
    }
    if (lines.some((ln) => !ln.staffId)) {
      setError("Choose who did each service before saving.");
      return;
    }
    const items = lines.map((ln) => ({
      service_id: ln.service.id,
      service_staff_id: ln.staffId,
    }));
    const sig = JSON.stringify(items);
    if (!saveKeyRef.current || saveKeyRef.current.sig !== sig) {
      saveKeyRef.current = { sig, key: generateIdempotencyKey() };
    }
    setBusy(true);
    setError("");
    try {
      await ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/visits/${encodeURIComponent(visitId)}/details`, {
        method: "PUT",
        idempotencyKey: saveKeyRef.current.key,
        body: { items },
      });
      setLastServiceStaffId(salonId, items[items.length - 1].service_staff_id);
      onSaved();
    } catch (err) {
      const msg = (err as Error).message || "Could not save details.";
      const code = (err as { code?: string }).code;
      if (code === "details_locked" && onLocked) {
        onLocked(msg);
        return;
      }
      setError(msg);
    } finally {
      setBusy(false);
    }
  }

  async function handleSkip() {
    if (busy || skipping) return;
    if (!skipKeyRef.current) skipKeyRef.current = generateIdempotencyKey();
    setSkipping(true);
    setError("");
    try {
      await ownerFetch(
        `/api/salons/${encodeURIComponent(salonId)}/visits/${encodeURIComponent(visitId)}/details/skip`,
        {
          method: "POST",
          idempotencyKey: skipKeyRef.current,
          body: {},
        }
      );
      if (onSkipped) onSkipped();
      else if (onClose) onClose();
    } catch (err) {
      const msg = (err as Error).message || "Could not skip this visit.";
      const code = (err as { code?: string }).code;
      if (code === "details_locked" && onLocked) {
        onLocked(msg);
        return;
      }
      setError(msg);
    } finally {
      setSkipping(false);
    }
  }

  return (
    <div>
      {error && (
        <p className="toast error" role="alert" style={{ marginBottom: 10 }}>
          {error}
        </p>
      )}

      {activeStaff.length === 0 && (
        <p className="toast" role="status" style={{ marginBottom: 10, borderColor: "var(--accent-amber)" }}>
          Add a service staff member (or yourself) in{" "}
          <Link href={`/settings?salonId=${encodeURIComponent(salonId)}`} onClick={onClose}>
            Settings
          </Link>{" "}
          before saving. You can skip for now.
        </p>
      )}

      {activeServices.length === 0 && (
        <p className="toast" role="status" style={{ marginBottom: 10, borderColor: "var(--accent-amber)" }}>
          No active menu services yet. Add services in{" "}
          <Link href={`/services?salonId=${encodeURIComponent(salonId)}`} onClick={onClose}>
            Menu
          </Link>
          . You can skip for now.
        </p>
      )}

      {lines.length > 0 && (
        <div style={{ marginBottom: 12 }}>
          <p className="eyebrow" style={{ margin: "0 0 6px" }}>
            Selected ({lines.length}) · {formatMoneyMinor(listedTotalMinor, currency)}
          </p>
          <div style={{ display: "grid", gap: 8 }}>
            {lines.map((ln) => (
              <div
                key={ln.key}
                style={{
                  border: "1px solid var(--border-hairline)",
                  borderRadius: 6,
                  padding: 10,
                  background: "var(--bg-card)",
                }}
              >
                <div className="row between" style={{ gap: 8, alignItems: "flex-start" }}>
                  <div>
                    <strong className="small">{ln.service.name}</strong>
                    <div className="muted small">
                      {formatMoneyMinor(ln.service.price_minor, ln.service.currency)}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="button secondary"
                    style={{ minHeight: 34, padding: "4px 10px", fontSize: 11 }}
                    onClick={() => removeLine(ln.key)}
                    disabled={busy || skipping}
                  >
                    Remove
                  </button>
                </div>

                {activeStaff.length > 1 && (
                  <div style={{ marginTop: 8 }}>
                    {activeStaff.length <= 4 ? (
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                        {activeStaff.map((stf) => {
                          const selected = ln.staffId === stf.id;
                          return (
                            <button
                              key={stf.id}
                              type="button"
                              className={selected ? "button" : "button secondary"}
                              style={{ minHeight: 38, padding: "6px 12px", fontSize: 12 }}
                              onClick={() => updateLineStaff(ln.key, stf.id)}
                              disabled={busy || skipping}
                            >
                              {stf.name}
                            </button>
                          );
                        })}
                      </div>
                    ) : (
                      <select
                        className="field"
                        aria-label={`Staff for ${ln.service.name}`}
                        value={ln.staffId}
                        onChange={(e) => updateLineStaff(ln.key, e.target.value)}
                        style={{ marginTop: 2 }}
                      >
                        {activeStaff.map((stf) => (
                          <option key={stf.id} value={stf.id}>
                            {stf.name}
                          </option>
                        ))}
                      </select>
                    )}
                  </div>
                )}

                {activeStaff.length === 1 && (
                  <p className="muted small" style={{ margin: "6px 0 0" }}>
                    Done by: <strong>{activeStaff[0].name}</strong>
                  </p>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {activeServices.length > 0 && (
        <div style={{ marginBottom: 12 }}>
          <input
            type="search"
            className="field"
            placeholder="Search services…"
            aria-label="Search menu services"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            style={{ marginBottom: 8 }}
          />
          <div style={{ maxHeight: 200, overflowY: "auto", display: "grid", gap: 6 }}>
            {filteredServices.length === 0 ? (
              <p className="muted small" style={{ margin: "6px 0" }}>
                No matching services found.
              </p>
            ) : (
              filteredServices.map((svc) => (
                <button
                  key={svc.id}
                  type="button"
                  className="button secondary"
                  style={{
                    minHeight: 44,
                    width: "100%",
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    textAlign: "left",
                    padding: "10px 12px",
                  }}
                  onClick={() => addService(svc)}
                  disabled={busy || skipping || activeStaff.length === 0}
                >
                  <span>
                    <strong style={{ display: "block", fontSize: 13 }}>{svc.name}</strong>
                    <span className="muted" style={{ fontSize: 11, fontWeight: 400 }}>
                      {svc.category} · {svc.duration_minutes} min
                    </span>
                  </span>
                  <span className="small" style={{ whiteSpace: "nowrap", marginLeft: 8 }}>
                    {formatMoneyMinor(svc.price_minor, svc.currency)}
                  </span>
                </button>
              ))
            )}
          </div>
        </div>
      )}

      <p className="muted small" style={{ margin: "0 0 10px" }}>
        Optional. Once saved, these details are locked and cannot be changed.
      </p>

      <div className="grid-2" style={{ gap: 8 }}>
        <button
          type="button"
          className="button lg"
          disabled={busy || skipping || activeStaff.length === 0 || activeServices.length === 0 || lines.length === 0}
          onClick={() => void handleSave()}
        >
          {busy ? "Saving…" : "Save"}
        </button>
        {allowSkip ? (
          <button
            type="button"
            className="button secondary lg"
            disabled={busy || skipping}
            onClick={() => void handleSkip()}
          >
            {skipping ? "Skipping…" : "Skip"}
          </button>
        ) : (
          <button
            type="button"
            className="button secondary lg"
            disabled={busy || skipping}
            onClick={onClose}
          >
            Close
          </button>
        )}
      </div>
    </div>
  );
}
