"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, ownerDownload, ownerFetch, ownerLoginUrl, setTabSessionSlot } from "../../lib/api";
import {
  ServiceStaffItem,
  TrackingServiceOption,
  VisitServiceLine,
  formatMoneyMinor,
} from "../../lib/tracking";
import { LoadingPanel, OwnerShell, formatLocalDateTime } from "../../lib/ui";
import { VisitDetailsPicker } from "../../components/VisitDetailsPicker";

type MeResponse = {
  user: { role: string; salon_id: string | null };
  salons: { id: string; name: string }[];
};

type HistoryItem = {
  visit_id: string;
  customer_id: string;
  customer_name: string;
  member_code: string;
  visit_status: "stamped" | "voided";
  included_in_reports: boolean;
  stamped_at: string;
  voided_at: string | null;
  void_reason: string | null;
  tracking_enabled_at_visit: boolean;
  details_status: "not_tracked" | "pending" | "saved" | "skipped";
  details_locked: boolean;
  details_saved_at: string | null;
  details_skipped_at: string | null;
  services: VisitServiceLine[];
  listed_value_minor: number;
};

type PendingResponse = {
  enabled: boolean;
  server_time: string;
  timezone: string;
  items: {
    visit_id: string;
    customer_name: string;
    member_code: string;
    stamped_at: string;
    details_status: "pending" | "skipped";
    details_skipped_at: string | null;
  }[];
  service_staff: ServiceStaffItem[];
  services: TrackingServiceOption[];
};

type HistoryResponse = {
  enabled: boolean;
  server_time: string;
  timezone: string;
  from: string;
  to: string;
  items: HistoryItem[];
  staff_options: ServiceStaffItem[];
  service_options: TrackingServiceOption[];
};

type ReportResponse = {
  enabled: boolean;
  timezone: string;
  from: string;
  to: string;
  value_label: string;
  value_note: string;
  totals: {
    visits_count: number;
    services_count: number;
    listed_value_minor: number;
    currency: string;
  };
  by_date: { date: string; visits_count: number; services_count: number; listed_value_minor: number }[];
  by_staff: {
    service_staff_id: string | null;
    staff_name: string;
    is_active: boolean;
    visits_count: number;
    services_count: number;
    listed_value_minor: number;
  }[];
  by_service: {
    service_id: string | null;
    service_name: string;
    is_active: boolean;
    services_count: number;
    listed_value_minor: number;
  }[];
  staff_options: ServiceStaffItem[];
  service_options: TrackingServiceOption[];
};

type Tab = "pending" | "history" | "report";

function isoToday(): string {
  return new Date().toISOString().slice(0, 10);
}

function isoDaysAgo(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toISOString().slice(0, 10);
}

export default function ReportsPage() {
  const [me, setMe] = useState<MeResponse | null>(null);
  const [salonId, setSalonId] = useState("");
  const [tab, setTab] = useState<Tab>("pending");
  const [fromDate, setFromDate] = useState(() => isoDaysAgo(29));
  const [toDate, setToDate] = useState(() => isoToday());
  const [staffFilter, setStaffFilter] = useState("");
  const [serviceFilter, setServiceFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");

  const [pending, setPending] = useState<PendingResponse | null>(null);
  const [history, setHistory] = useState<HistoryResponse | null>(null);
  const [report, setReport] = useState<ReportResponse | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [downloading, setDownloading] = useState(false);
  const [enterTarget, setEnterTarget] = useState<{ visit_id: string; customer_name: string; stamped_at: string } | null>(null);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const reqTab = params.get("tab");
    if (reqTab === "history" || reqTab === "report" || reqTab === "pending") {
      setTab(reqTab);
    }
    const req = params.get("salonId") ?? "";
    const curNext = window.location.pathname + window.location.search;
    ownerFetch<MeResponse>("/api/auth/me")
      .then((res) => {
        setMe(res);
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

  const canViewReport = me ? ["owner", "manager", "platform_admin"].includes(me.user.role) : false;

  const loadData = useCallback(async () => {
    if (!salonId) return;
    try {
      setError("");
      const qs = new URLSearchParams();
      if (fromDate) qs.set("from", fromDate);
      if (toDate) qs.set("to", toDate);
      if (staffFilter) qs.set("service_staff_id", staffFilter);
      if (serviceFilter) qs.set("service_id", serviceFilter);

      const hqs = new URLSearchParams(qs);
      if (statusFilter && statusFilter !== "all") hqs.set("status", statusFilter);

      const [pendRes, histRes, repRes] = await Promise.all([
        ownerFetch<PendingResponse>(`/api/salons/${encodeURIComponent(salonId)}/tracking/pending`),
        ownerFetch<HistoryResponse>(`/api/salons/${encodeURIComponent(salonId)}/tracking/history?${hqs.toString()}`),
        canViewReport
          ? ownerFetch<ReportResponse>(`/api/salons/${encodeURIComponent(salonId)}/tracking/report?${qs.toString()}`)
          : Promise.resolve(null),
      ]);
      setPending(pendRes);
      setHistory(histRes);
      setReport(repRes);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = ownerLoginUrl(window.location.pathname + window.location.search);
        return;
      }
      setError((e as Error).message);
    }
  }, [salonId, fromDate, toDate, staffFilter, serviceFilter, statusFilter, canViewReport]);

  useEffect(() => {
    if (!salonId) return;
    void loadData();
  }, [salonId, loadData]);

  const staffOptions = report?.staff_options || history?.staff_options || [];
  const serviceOptions = report?.service_options || history?.service_options || [];
  const tz = report?.timezone || history?.timezone || pending?.timezone;
  const trackingEnabled = pending?.enabled ?? history?.enabled ?? report?.enabled ?? false;
  const currency = report?.totals.currency || "INR";

  async function downloadCsv() {
    if (!salonId || downloading) return;
    setDownloading(true);
    setError("");
    try {
      const qs = new URLSearchParams();
      if (fromDate) qs.set("from", fromDate);
      if (toDate) qs.set("to", toDate);
      if (staffFilter) qs.set("service_staff_id", staffFilter);
      if (serviceFilter) qs.set("service_id", serviceFilter);
      if (statusFilter && statusFilter !== "all") qs.set("status", statusFilter);
      await ownerDownload(
        `/api/salons/${encodeURIComponent(salonId)}/tracking/export.csv?${qs.toString()}`,
        `visit-logs-${fromDate || "all"}-to-${toDate || "today"}.csv`
      );
      setNotice("Logs downloaded as CSV.");
    } catch (e) {
      setError((e as Error).message || "Could not download CSV logs.");
    } finally {
      setDownloading(false);
    }
  }

  return (
    <OwnerShell title="REPORTS" salonId={salonId}>
      <div className="row between" style={{ gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
        <div>
          <p className="eyebrow">Optional tracking</p>
          <h1 className="title" style={{ margin: 0 }}>
            Visits &amp; <em>reports.</em>
          </h1>
        </div>
        <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
          {canViewReport && (
            <button
              type="button"
              className="button secondary"
              disabled={downloading || !salonId}
              onClick={() => void downloadCsv()}
            >
              {downloading ? "Downloading…" : "Download logs (CSV)"}
            </button>
          )}
          <button type="button" className="button secondary" onClick={() => void loadData()}>
            Refresh
          </button>
        </div>
      </div>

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

      {pending && !trackingEnabled && (
        <p className="toast" role="status" style={{ borderColor: "var(--accent-amber)" }}>
          Staff and service tracking is currently off. Turn it on in{" "}
          <Link href={`/settings?salonId=${encodeURIComponent(salonId)}`}>Settings</Link> to prompt after scans.
        </p>
      )}

      <div style={{ display: "grid", gridTemplateColumns: canViewReport ? "1fr 1fr 1fr" : "1fr 1fr", gap: 6, marginBottom: 14 }}>
        <button
          type="button"
          className={tab === "pending" ? "button" : "button secondary"}
          style={{ padding: "10px 8px", fontSize: 12 }}
          onClick={() => setTab("pending")}
        >
          Pending ({pending?.items.length ?? 0})
        </button>
        <button
          type="button"
          className={tab === "history" ? "button" : "button secondary"}
          style={{ padding: "10px 8px", fontSize: 12 }}
          onClick={() => setTab("history")}
        >
          History
        </button>
        {canViewReport && (
          <button
            type="button"
            className={tab === "report" ? "button" : "button secondary"}
            style={{ padding: "10px 8px", fontSize: 12 }}
            onClick={() => setTab("report")}
          >
            Report
          </button>
        )}
      </div>

      {tab === "pending" && (
        <>
          {!pending && !error && <LoadingPanel text="Loading pending details…" />}
          {pending && pending.items.length === 0 && (
            <section className="panel empty-state">
              <p className="muted" style={{ margin: 0 }}>
                No visits waiting for details.
              </p>
            </section>
          )}
          <div style={{ display: "grid", gap: 10 }}>
            {pending?.items.map((v) => (
              <article key={v.visit_id} className="panel" style={{ margin: 0 }}>
                <div className="row between" style={{ gap: 8 }}>
                  <div>
                    <strong>{v.customer_name}</strong>
                    <div className="mono muted small">{v.member_code}</div>
                  </div>
                  <span className={v.details_status === "skipped" ? "pill" : "pill warn"}>
                    {v.details_status === "skipped" ? "Skipped" : "Pending"}
                  </span>
                </div>
                <p className="muted small" style={{ margin: "6px 0 10px" }}>
                  Scanned {formatLocalDateTime(v.stamped_at, tz)}
                </p>
                {trackingEnabled && (
                  <button
                    type="button"
                    className="button lg"
                    style={{ width: "100%" }}
                    onClick={() => {
                      setNotice("");
                      setEnterTarget({
                        visit_id: v.visit_id,
                        customer_name: v.customer_name,
                        stamped_at: v.stamped_at,
                      });
                    }}
                  >
                    Enter details
                  </button>
                )}
              </article>
            ))}
          </div>
        </>
      )}

      {(tab === "history" || tab === "report") && (
        <section className="panel" style={{ marginBottom: 14 }}>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 8 }}>
            <label style={{ margin: 0, minWidth: 0 }}>
              From
              <input
                type="date"
                className="field"
                style={{ minWidth: 0, fontSize: 13 }}
                value={fromDate}
                onChange={(e) => setFromDate(e.target.value)}
              />
            </label>
            <label style={{ margin: 0, minWidth: 0 }}>
              To
              <input
                type="date"
                className="field"
                style={{ minWidth: 0, fontSize: 13 }}
                value={toDate}
                onChange={(e) => setToDate(e.target.value)}
              />
            </label>
          </div>
          <div className="grid-2" style={{ gap: 8, marginTop: 8 }}>
            <label style={{ margin: 0 }}>
              Staff
              <select className="field" value={staffFilter} onChange={(e) => setStaffFilter(e.target.value)}>
                <option value="">All staff</option>
                {staffOptions.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                    {!s.is_active ? " (Inactive)" : ""}
                  </option>
                ))}
              </select>
            </label>
            <label style={{ margin: 0 }}>
              Service
              <select className="field" value={serviceFilter} onChange={(e) => setServiceFilter(e.target.value)}>
                <option value="">All services</option>
                {serviceOptions.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                    {!s.is_active ? " (Hidden)" : ""}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {tab === "history" && (
            <label style={{ margin: "8px 0 0" }}>
              Status
              <select className="field" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                <option value="all">All visits</option>
                <option value="saved">Saved (locked)</option>
                <option value="pending">Pending details</option>
                <option value="skipped">Skipped</option>
                <option value="voided">Voided</option>
              </select>
            </label>
          )}
        </section>
      )}

      {tab === "history" && (
        <>
          {!history && !error && <LoadingPanel text="Loading visit history…" />}
          {history && history.items.length === 0 && (
            <section className="panel empty-state">
              <p className="muted" style={{ margin: 0 }}>
                No visits match these filters.
              </p>
            </section>
          )}
          <div style={{ display: "grid", gap: 10 }}>
            {history?.items.map((v) => (
              <article
                key={v.visit_id}
                className="panel"
                style={{
                  margin: 0,
                  borderColor: v.visit_status === "voided" ? "var(--danger-border)" : "var(--border-hairline)",
                }}
              >
                <div className="row between" style={{ gap: 8, alignItems: "flex-start" }}>
                  <div>
                    <strong>{v.customer_name}</strong>
                    <div className="mono muted small">{v.member_code}</div>
                  </div>
                  <div className="row" style={{ gap: 4, flexWrap: "wrap", justifyContent: "flex-end" }}>
                    {v.visit_status === "voided" && <span className="pill warn">Voided</span>}
                    {v.details_locked && <span className="pill ok">Locked</span>}
                    {v.visit_status === "stamped" && v.details_status === "pending" && (
                      <span className="pill warn">Pending</span>
                    )}
                    {v.visit_status === "stamped" && v.details_status === "skipped" && (
                      <span className="pill">Skipped</span>
                    )}
                  </div>
                </div>
                <p className="muted small" style={{ margin: "4px 0 8px" }}>
                  {formatLocalDateTime(v.stamped_at, tz)}
                  {v.details_saved_at ? ` · Saved ${formatLocalDateTime(v.details_saved_at, tz)}` : ""}
                </p>

                {v.services.length > 0 && (
                  <div style={{ display: "grid", gap: 6, marginBottom: 8 }}>
                    {v.services.map((line) => (
                      <div key={line.id} className="item" style={{ padding: "6px 0" }}>
                        <div>
                          <strong className="small">{line.service_name}</strong>
                          <div className="muted small">{line.staff_name}</div>
                        </div>
                        <span className="small">{formatMoneyMinor(line.price_minor, line.currency)}</span>
                      </div>
                    ))}
                    <div className="row between small" style={{ paddingTop: 4 }}>
                      <span className="muted">Listed service value</span>
                      <strong>
                        {formatMoneyMinor(v.listed_value_minor, v.services[0]?.currency || currency)}
                      </strong>
                    </div>
                  </div>
                )}

                {v.visit_status === "voided" && (
                  <p className="small" style={{ color: "var(--danger-text)", margin: "4px 0 0" }}>
                    Excluded from reports{v.void_reason ? ` · ${v.void_reason}` : ""}
                  </p>
                )}

                {trackingEnabled && v.visit_status === "stamped" && !v.details_locked && (
                  <button
                    type="button"
                    className="button secondary lg"
                    style={{ width: "100%", marginTop: 6 }}
                    onClick={() => {
                      setNotice("");
                      setEnterTarget({
                        visit_id: v.visit_id,
                        customer_name: v.customer_name,
                        stamped_at: v.stamped_at,
                      });
                    }}
                  >
                    Enter details
                  </button>
                )}
              </article>
            ))}
          </div>
        </>
      )}

      {tab === "report" && canViewReport && (
        <>
          {!report && !error && <LoadingPanel text="Building report…" />}
          {report && (
            <>
              <p className="muted small" style={{ margin: "0 0 10px" }}>
                {report.value_note} Voided visits are excluded.
              </p>

              <div className="stats" style={{ marginBottom: 14 }}>
                <div className="stat-card">
                  <b>{report.totals.visits_count}</b>
                  <span>Visits saved</span>
                </div>
                <div className="stat-card">
                  <b>{report.totals.services_count}</b>
                  <span>Services</span>
                </div>
                <div className="stat-card" style={{ gridColumn: "span 2" }}>
                  <b>{formatMoneyMinor(report.totals.listed_value_minor, currency)}</b>
                  <span>{report.value_label}</span>
                </div>
              </div>

              <section className="panel">
                <h2 style={{ marginTop: 0 }}>By staff</h2>
                {report.by_staff.length === 0 ? (
                  <p className="muted small" style={{ margin: 0 }}>
                    No saved visits in this range.
                  </p>
                ) : (
                  report.by_staff.map((row, idx) => (
                    <div className="item" key={`${row.service_staff_id || "none"}-${row.staff_name}-${idx}`}>
                      <div>
                        <strong>
                          {row.staff_name}
                          {!row.is_active ? " (Inactive)" : ""}
                        </strong>
                        <div className="muted small">
                          {row.visits_count} {row.visits_count === 1 ? "visit" : "visits"} · {row.services_count}{" "}
                          {row.services_count === 1 ? "service" : "services"}
                        </div>
                      </div>
                      <strong>{formatMoneyMinor(row.listed_value_minor, currency)}</strong>
                    </div>
                  ))
                )}
              </section>

              <section className="panel">
                <h2 style={{ marginTop: 0 }}>By service</h2>
                {report.by_service.length === 0 ? (
                  <p className="muted small" style={{ margin: 0 }}>
                    No saved visits in this range.
                  </p>
                ) : (
                  report.by_service.map((row, idx) => (
                    <div className="item" key={`${row.service_id || "none"}-${row.service_name}-${idx}`}>
                      <div>
                        <strong>
                          {row.service_name}
                          {!row.is_active ? " (Hidden)" : ""}
                        </strong>
                        <div className="muted small">
                          {row.services_count} {row.services_count === 1 ? "time" : "times"}
                        </div>
                      </div>
                      <strong>{formatMoneyMinor(row.listed_value_minor, currency)}</strong>
                    </div>
                  ))
                )}
              </section>

              <section className="panel">
                <h2 style={{ marginTop: 0 }}>By date</h2>
                {report.by_date.length === 0 ? (
                  <p className="muted small" style={{ margin: 0 }}>
                    No saved visits in this range.
                  </p>
                ) : (
                  report.by_date.map((row) => (
                    <div className="item" key={row.date}>
                      <div>
                        <strong>{row.date}</strong>
                        <div className="muted small">
                          {row.visits_count} {row.visits_count === 1 ? "visit" : "visits"} · {row.services_count}{" "}
                          {row.services_count === 1 ? "service" : "services"}
                        </div>
                      </div>
                      <strong>{formatMoneyMinor(row.listed_value_minor, currency)}</strong>
                    </div>
                  ))
                )}
              </section>
            </>
          )}
        </>
      )}

      {enterTarget && pending && (
        <div className="modal-backdrop" role="dialog" aria-modal="true">
          <div className="modal" style={{ maxHeight: "90vh", overflowY: "auto", width: "min(440px, 100%)" }}>
            <div className="row between" style={{ alignItems: "center", marginBottom: 4 }}>
              <span className="eyebrow" style={{ margin: 0 }}>
                Enter visit details
              </span>
              <button
                type="button"
                className="button secondary"
                style={{ minHeight: 32, padding: "4px 10px", fontSize: 11 }}
                onClick={() => setEnterTarget(null)}
              >
                Close
              </button>
            </div>
            <h2 style={{ margin: "0 0 2px" }}>{enterTarget.customer_name}</h2>
            <p className="muted small" style={{ margin: "0 0 12px" }}>
              Scanned {formatLocalDateTime(enterTarget.stamped_at, tz)}
            </p>
            <VisitDetailsPicker
              salonId={salonId}
              visitId={enterTarget.visit_id}
              services={pending.services}
              staffList={pending.service_staff}
              allowSkip={false}
              onClose={() => setEnterTarget(null)}
              onSaved={() => {
                setEnterTarget(null);
                setNotice("Visit details saved and locked.");
                void loadData();
              }}
              onLocked={(msg) => {
                setEnterTarget(null);
                setNotice(msg);
                void loadData();
              }}
            />
          </div>
        </div>
      )}
    </OwnerShell>
  );
}
