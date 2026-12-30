"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import { API, ApiError, ownerFetch, ownerLoginUrl, ownerUpload, setTabSessionSlot } from "../../lib/api";
import { OwnerShell, formatLocalDateTime } from "../../lib/ui";

type MeResponse = {
  user: { email: string; role: string; salon_id: string | null };
  salons: { id: string; name: string; timezone: string }[];
};

type Service = {
  id: string;
  name: string;
  category: string;
  audience: string;
  duration_minutes: number;
  price_minor: number;
  reminder_days: number | null;
  sort_order?: number;
  is_active: boolean;
  is_featured: boolean;
};

type DraftService = {
  include: boolean;
  name: string;
  category: string;
  audience: "unisex" | "women" | "men";
  duration_minutes: number;
  price_minor: number;
  reminder_days: number | null;
  is_featured: boolean;
};

type MenuPhoto = {
  id: string;
  extractor: string;
  show_on_menu: boolean;
  image_url: string;
  created_at: string | null;
};

type UpdateItem = {
  id: string;
  kind?: string;
  title: string;
  body: string;
  send_email: boolean;
  send_push?: boolean;
  send_sms: boolean;
  is_public: boolean;
  status?: string;
  queued_count?: number;
  sent_count?: number;
  failed_count?: number;
  suppressed_count?: number;
  push_target_count?: number;
  push_queued_count?: number;
  push_accepted_count?: number;
  push_failed_count?: number;
  push_unsubscribed_count?: number;
  created_at: string | null;
};

type UpdatePreview = {
  salon_code?: string;
  email_codes_only?: boolean;
  send_push?: boolean;
  inbox_recipients: number;
  push_recipients: number;
  push_active_devices: number;
  push_unsubscribed_customers: number;
  push_monthly_limit: number;
  push_used_this_month: number;
  push_remaining_this_month: number;
  email_daily_limit?: number;
  email_sent_today?: number;
  email_remaining_today?: number;
  push_provider: { configured: boolean; public_key: string | null };
  notification_preview: { title: string; body: string };
  sms_preview?: string | null;
  sms_recipients: number;
  salon_sms_daily_limit?: number;
  salon_sms_sent_today?: number;
  salon_sms_remaining_today?: number;
  global_sms_marketing_remaining?: number;
  sms_otp_reserved_daily?: number;
  sms_provider?: { provider: string; configured: boolean };
};

type Tab = "services" | "import" | "updates";

export default function ServicesPage() {
  const [tab, setTab] = useState<Tab>("services");
  const [salonId, setSalonId] = useState("");
  const [services, setServices] = useState<Service[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [photos, setPhotos] = useState<MenuPhoto[]>([]);
  const [updates, setUpdates] = useState<UpdateItem[]>([]);
  const [note, setNote] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  // Photo import & text conversion state
  const [uploading, setUploading] = useState(false);
  const [showPhotoPublic, setShowPhotoPublic] = useState(false);
  const [rawText, setRawText] = useState("");
  const [drafts, setDrafts] = useState<DraftService[]>([]);

  // Updates & reminders state
  const [updateTitle, setUpdateTitle] = useState("");
  const [updateBody, setUpdateBody] = useState("");
  const [sendPush, setSendPush] = useState(true);
  const [sendSms, setSendSms] = useState(false);
  const [isPublicUpdate, setIsPublicUpdate] = useState(true);
  const [preview, setPreview] = useState<UpdatePreview | null>(null);
  const [busyUpdate, setBusyUpdate] = useState(false);

  const base = salonId ? `/api/salons/${encodeURIComponent(salonId)}/services` : "";

  useEffect(() => {
    const req = new URLSearchParams(location.search).get("salonId") || "";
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
      const [svcRes, photoRes, updRes] = await Promise.all([
        ownerFetch<{ services: Service[]; categories: string[] }>(base),
        ownerFetch<{ photos: MenuPhoto[] }>(`/api/salons/${encodeURIComponent(salonId)}/menu-photos`),
        ownerFetch<{ items: UpdateItem[] }>(`/api/salons/${encodeURIComponent(salonId)}/updates`),
      ]);
      setServices(svcRes.services);
      setCategories(svcRes.categories);
      setPhotos(photoRes.photos);
      setUpdates(updRes.items);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = ownerLoginUrl(window.location.pathname + window.location.search);
        return;
      }
      setNote({ kind: "error", text: (e as Error).message });
    }
  }, [salonId, base]);

  useEffect(() => {
    void load();
  }, [load]);

  async function send(path: string, body: object, method: "POST" | "PATCH" = "POST") {
    try {
      await ownerFetch(path, { method, body });
      setNote({ kind: "ok", text: "Saved." });
      await load();
      return true;
    } catch (e) {
      setNote({ kind: "error", text: (e as Error).message });
      return false;
    }
  }

  async function addService(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!base) return;
    const form = e.currentTarget;
    const f = new FormData(form);
    const ok = await send(base, {
      name: f.get("name"),
      category: f.get("category"),
      audience: f.get("audience"),
      duration_minutes: Number(f.get("duration")),
      price_minor: Math.round(Number(f.get("price")) * 100),
      reminder_days: f.get("reminder") ? Number(f.get("reminder")) : null,
    });
    if (ok) form.reset();
  }

  async function handlePhotoUpload(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!base) return;
    const form = e.currentTarget;
    const input = form.querySelector('input[type="file"]') as HTMLInputElement | null;
    const file = input?.files?.[0];
    if (!file) {
      setNote({ kind: "error", text: "Choose a menu photo first." });
      return;
    }
    setUploading(true);
    setNote(null);
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("show_on_menu", showPhotoPublic ? "true" : "false");
      const res = await ownerUpload<{
        extractor: string;
        extracted_text: string | null;
        services: Omit<DraftService, "include">[];
        message: string;
      }>(`${base}/import-photo`, fd);
      if (res.extracted_text) setRawText(res.extracted_text);
      if (res.services.length > 0) {
        setDrafts(res.services.map((s) => ({ ...s, include: true })));
      }
      setNote({ kind: "ok", text: res.message });
      form.reset();
      await load();
    } catch (err) {
      setNote({ kind: "error", text: (err as Error).message });
    } finally {
      setUploading(false);
    }
  }

  async function convertText() {
    if (!base || !rawText.trim()) return;
    setUploading(true);
    setNote(null);
    try {
      const res = await ownerFetch<{ services: Omit<DraftService, "include">[]; count: number }>(`${base}/parse-text`, {
        body: { text: rawText },
      });
      setDrafts(res.services.map((s) => ({ ...s, include: true })));
      setNote({
        kind: res.count > 0 ? "ok" : "error",
        text: res.count > 0 ? `Converted ${res.count} service(s). Review and publish below.` : "No service/price lines matched. Try 'Haircut - 350'.",
      });
    } catch (err) {
      setNote({ kind: "error", text: (err as Error).message });
    } finally {
      setUploading(false);
    }
  }

  async function publishDrafts() {
    if (!base) return;
    const selected = drafts.filter((d) => d.include);
    if (!selected.length) {
      setNote({ kind: "error", text: "Select at least one service to publish." });
      return;
    }
    setUploading(true);
    setNote(null);
    try {
      const res = await ownerFetch<{ added: number; updated: number }>(`${base}/bulk`, {
        body: { services: selected },
      });
      setDrafts([]);
      setRawText("");
      setTab("services");
      setNote({ kind: "ok", text: `Published to customer menu (${res.added} added, ${res.updated} updated).` });
      await load();
    } catch (err) {
      setNote({ kind: "error", text: (err as Error).message });
    } finally {
      setUploading(false);
    }
  }

  async function previewUpdate() {
    if (!salonId || !updateTitle.trim() || !updateBody.trim()) return;
    setBusyUpdate(true);
    setNote(null);
    try {
      const res = await ownerFetch<UpdatePreview>(
        `/api/salons/${encodeURIComponent(salonId)}/updates/preview`,
        {
          body: {
            title: updateTitle,
            body: updateBody,
            send_push: sendPush,
            send_sms: sendSms,
          },
        }
      );
      setPreview(res);
    } catch (err) {
      setNote({ kind: "error", text: (err as Error).message });
    } finally {
      setBusyUpdate(false);
    }
  }

  async function postUpdate(e: FormEvent) {
    e.preventDefault();
    if (!salonId) return;
    if ((sendPush || sendSms) && !preview) {
      await previewUpdate();
      return;
    }
    setBusyUpdate(true);
    setNote(null);
    try {
      const res = await ownerFetch<{
        delivery: {
          queued: number;
          inbox_created?: number;
          sent: number;
          push_accepted?: number;
          push_failed?: number;
          push_unsubscribed?: number;
          sms_sent: number;
          suppressed: number;
          failed: number;
          deferred?: number;
        };
        push_provider?: { configured: boolean };
        sms_provider?: { provider: string; configured: boolean };
      }>(`/api/salons/${encodeURIComponent(salonId)}/updates`, {
        body: {
          title: updateTitle,
          body: updateBody,
          send_push: sendPush,
          send_sms: sendSms,
          is_public: isPublicUpdate,
        },
      });
      setUpdateTitle("");
      setUpdateBody("");
      setPreview(null);
      const deferredMsg = res.delivery.deferred ? `, ${res.delivery.deferred} queued for monthly push limit` : "";
      const pushWarn =
        sendPush && res.push_provider && !res.push_provider.configured
          ? " (Live push alerts aren't active yet, so customers will see this in their Updates inbox.)"
          : "";
      const smsWarn =
        sendSms && res.sms_provider && !res.sms_provider.configured
          ? " (SMS is not set up yet.)"
          : "";
      setNote({
        kind: (res.delivery.push_failed ?? 0) > 0 && (res.delivery.push_accepted ?? 0) === 0 ? "error" : "ok",
        text: `Update posted to ${res.delivery.inbox_created ?? 0} inbox(es). Accepted by push service: ${res.delivery.push_accepted ?? 0}, failed: ${res.delivery.push_failed ?? 0}, unsubscribed: ${res.delivery.push_unsubscribed ?? 0}${deferredMsg}.${pushWarn}${smsWarn}`,
      });
      await load();
    } catch (err) {
      setNote({ kind: "error", text: (err as Error).message });
    } finally {
      setBusyUpdate(false);
    }
  }

  async function sendDueReminders() {
    if (!salonId) return;
    setBusyUpdate(true);
    setNote(null);
    try {
      const res = await ownerFetch<{
        queued: number;
        inbox_created?: number;
        sent: number;
        push_accepted?: number;
        push_failed?: number;
        push_unsubscribed?: number;
        sms_sent: number;
        suppressed: number;
        failed: number;
      }>(`/api/salons/${encodeURIComponent(salonId)}/reminders/run`, { body: {} });
      setNote({
        kind: "ok",
        text: `Reminders checked: ${res.inbox_created ?? 0} inbox item(s) added, ${res.push_accepted ?? 0} accepted by push service, ${res.push_failed ?? 0} failed, ${res.push_unsubscribed ?? 0} unsubscribed (${res.sms_sent} SMS).`,
      });
    } catch (err) {
      setNote({ kind: "error", text: (err as Error).message });
    } finally {
      setBusyUpdate(false);
    }
  }

  async function moveService(svc: Service, direction: -1 | 1) {
    const inCategory = services.filter((x) => x.category === svc.category);
    const idx = inCategory.findIndex((x) => x.id === svc.id);
    const swapIdx = idx + direction;
    if (idx < 0 || swapIdx < 0 || swapIdx >= inCategory.length) return;
    const reorderedCat = [...inCategory];
    const tmp = reorderedCat[idx];
    reorderedCat[idx] = reorderedCat[swapIdx];
    reorderedCat[swapIdx] = tmp;

    // Preserve category order and send full ordered_ids list to /services/reorder
    const orderedIds: string[] = [];
    for (const cat of categories) {
      if (cat === svc.category) {
        orderedIds.push(...reorderedCat.map((x) => x.id));
      } else {
        orderedIds.push(...services.filter((x) => x.category === cat).map((x) => x.id));
      }
    }
    await send(`${base}/reorder`, { ordered_ids: orderedIds });
  }

  return (
    <OwnerShell title="MENU" salonId={salonId}>
      <p className="eyebrow">Menu &amp; Outreach</p>
      <h1 className="title">
        Services &amp; <em>updates.</em>
      </h1>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 8, marginBottom: 14 }}>
        <button
          type="button"
          className={tab === "services" ? "button" : "button secondary"}
          style={{ padding: "8px 4px", fontSize: 12 }}
          onClick={() => setTab("services")}
        >
          Services
        </button>
        <button
          type="button"
          className={tab === "import" ? "button" : "button secondary"}
          style={{ padding: "8px 4px", fontSize: 12 }}
          onClick={() => setTab("import")}
        >
          Photo import
        </button>
        <button
          type="button"
          className={tab === "updates" ? "button" : "button secondary"}
          style={{ padding: "8px 4px", fontSize: 12 }}
          onClick={() => setTab("updates")}
        >
          Updates
        </button>
      </div>

      {note && (
        <p className={`toast ${note.kind === "error" ? "error" : "ok"}`} role="status">
          {note.text}
        </p>
      )}

      {tab === "services" && (
        <>
          <div className="row" style={{ gap: 8, marginBottom: 14 }}>
            <button
              type="button"
              className="button lg"
              disabled={!base}
              onClick={() => void send(`${base}/preset`, {})}
            >
              Load sample unisex menu
            </button>
          </div>
          <form className="panel" onSubmit={addService}>
            <h2 style={{ marginTop: 0 }}>Add a service</h2>
            <input className="field" name="name" placeholder="Name" aria-label="Name" required />
            <select className="field" name="category" aria-label="Category">
              {categories.map((c) => (
                <option key={c}>{c}</option>
              ))}
            </select>
            <select className="field" name="audience" aria-label="For">
              <option value="unisex">Unisex</option>
              <option value="women">Women</option>
              <option value="men">Men</option>
            </select>
            <input className="field" name="price" type="number" min="0" step="0.01" placeholder="Price (₹)" aria-label="Price in rupees" required />
            <input className="field" name="duration" type="number" min="5" max="720" defaultValue={30} aria-label="Minutes" required />
            <input className="field" name="reminder" type="number" min="1" max="365" placeholder="Remind after (days)" aria-label="Reminder days" />
            <button className="button lg" disabled={!base} style={{ marginTop: 12 }}>
              Add service
            </button>
          </form>

          {services.map((s) => {
            const catItems = services.filter((x) => x.category === s.category);
            const catIdx = catItems.findIndex((x) => x.id === s.id);
            return (
              <div className="panel" key={s.id}>
                <div className="row between" style={{ marginBottom: 4 }}>
                  <h3 style={{ margin: 0 }}>{s.name}</h3>
                  {!s.is_active && <span className="pill warn">Hidden</span>}
                </div>
                <p className="muted small" style={{ margin: "2px 0 10px" }}>
                  {s.category} · {s.duration_minutes} min · {s.audience}
                  {s.reminder_days ? ` · Remind ${s.reminder_days}d` : ""}
                </p>
                <div className="grid-2" style={{ marginBottom: 10 }}>
                  <label style={{ margin: 0 }}>
                    Price (₹)
                    <input
                      className="field"
                      type="number"
                      min="0"
                      step="0.01"
                      defaultValue={s.price_minor / 100}
                      onBlur={(e) => {
                        const price = Math.round(Number(e.target.value) * 100);
                        if (e.target.value && price !== s.price_minor) {
                          void send(`${base}/${s.id}`, { price_minor: price }, "PATCH");
                        }
                      }}
                    />
                  </label>
                  <label style={{ margin: 0 }}>
                    Remind (days)
                    <input
                      className="field"
                      type="number"
                      min="1"
                      max="365"
                      placeholder="Off"
                      defaultValue={s.reminder_days ?? ""}
                      onBlur={(e) => {
                        const val = e.target.value.trim() === "" ? null : Number(e.target.value);
                        if (val !== s.reminder_days) {
                          void send(`${base}/${s.id}`, { reminder_days: val }, "PATCH");
                        }
                      }}
                    />
                  </label>
                </div>
                <div className="row" style={{ gap: 8 }}>
                  <button
                    type="button"
                    className="button secondary"
                    aria-label={`Move ${s.name} up`}
                    disabled={catIdx <= 0}
                    onClick={() => void moveService(s, -1)}
                  >
                    ↑
                  </button>
                  <button
                    type="button"
                    className="button secondary"
                    aria-label={`Move ${s.name} down`}
                    disabled={catIdx < 0 || catIdx >= catItems.length - 1}
                    onClick={() => void moveService(s, 1)}
                  >
                    ↓
                  </button>
                  <button
                    type="button"
                    className="button secondary"
                    style={{ flex: 1 }}
                    onClick={() => void send(`${base}/${s.id}`, { is_active: !s.is_active }, "PATCH")}
                  >
                    {s.is_active ? "Hide" : "Show"}
                  </button>
                  <button
                    type="button"
                    className="button secondary"
                    style={{ flex: 1 }}
                    onClick={() => void send(`${base}/${s.id}`, { is_featured: !s.is_featured }, "PATCH")}
                  >
                    {s.is_featured ? "Unfeature" : "Feature"}
                  </button>
                </div>
              </div>
            );
          })}
        </>
      )}

      {tab === "import" && (
        <>
          <form className="panel" onSubmit={handlePhotoUpload}>
            <h2 style={{ marginTop: 0 }}>Upload menu photo</h2>
            <p className="muted small" style={{ marginTop: 0 }}>
              Upload a clear JPG, PNG, or WebP photo. We convert it into your LoyaltyFlow menu template for review before publishing.
            </p>
            <input className="field" type="file" accept="image/jpeg,image/png,image/webp" required />
            <label className="check" style={{ marginTop: 10 }}>
              <input
                type="checkbox"
                checked={showPhotoPublic}
                onChange={(e) => setShowPhotoPublic(e.target.checked)}
              />
              <span>Also allow customers to view the original photo</span>
            </label>
            <button className="button lg" disabled={uploading || !base}>
              {uploading ? "Converting photo…" : "Upload & convert menu"}
            </button>
          </form>

          <section className="panel">
            <h2 style={{ marginTop: 0 }}>Or paste menu text</h2>
            <textarea
              className="field"
              rows={5}
              value={rawText}
              onChange={(e) => setRawText(e.target.value)}
              placeholder={"Haircuts\nHaircut & Styling 45 min - ₹350\nBeard Trim - 150\nFacials\nClassic Facial 60 min ₹1200"}
            />
            <button
              type="button"
              className="button secondary lg"
              style={{ marginTop: 10 }}
              disabled={uploading || !rawText.trim() || !base}
              onClick={() => void convertText()}
            >
              Convert text to template
            </button>
          </section>

          {drafts.length > 0 && (
            <section className="panel">
              <h2 style={{ marginTop: 0 }}>Review converted menu ({drafts.filter((d) => d.include).length})</h2>
              <p className="muted small" style={{ marginTop: 0 }}>
                Check prices and categories, then publish to the customer Menu tab.
              </p>
              {drafts.map((d, idx) => (
                <div
                  key={`${d.name}-${idx}`}
                  style={{ borderBottom: "1px solid var(--border-soft)", padding: "12px 0", display: "grid", gap: 8 }}
                >
                  <label className="check" style={{ margin: 0 }}>
                    <input
                      type="checkbox"
                      checked={d.include}
                      onChange={(e) =>
                        setDrafts((prev) => prev.map((x, i) => (i === idx ? { ...x, include: e.target.checked } : x)))
                      }
                    />
                    <span style={{ fontWeight: 600 }}>{d.name}</span>
                  </label>
                  <div className="grid-2">
                    <input
                      className="field"
                      style={{ marginTop: 0 }}
                      value={d.name}
                      aria-label="Service name"
                      onChange={(e) =>
                        setDrafts((prev) => prev.map((x, i) => (i === idx ? { ...x, name: e.target.value } : x)))
                      }
                    />
                    <input
                      className="field"
                      style={{ marginTop: 0 }}
                      type="number"
                      min="0"
                      step="0.01"
                      aria-label="Price in rupees"
                      value={d.price_minor / 100}
                      onChange={(e) =>
                        setDrafts((prev) =>
                          prev.map((x, i) =>
                            i === idx ? { ...x, price_minor: Math.round(Number(e.target.value || 0) * 100) } : x
                          )
                        )
                      }
                    />
                    <select
                      className="field"
                      style={{ marginTop: 0 }}
                      aria-label="Category"
                      value={d.category}
                      onChange={(e) =>
                        setDrafts((prev) => prev.map((x, i) => (i === idx ? { ...x, category: e.target.value } : x)))
                      }
                    >
                      {categories.map((c) => (
                        <option key={c}>{c}</option>
                      ))}
                    </select>
                    <input
                      className="field"
                      style={{ marginTop: 0 }}
                      type="number"
                      min="1"
                      max="365"
                      placeholder="Remind days"
                      aria-label="Reminder days"
                      value={d.reminder_days ?? ""}
                      onChange={(e) =>
                        setDrafts((prev) =>
                          prev.map((x, i) =>
                            i === idx
                              ? { ...x, reminder_days: e.target.value.trim() ? Number(e.target.value) : null }
                              : x
                          )
                        )
                      }
                    />
                  </div>
                </div>
              ))}
              <button type="button" className="button lg" style={{ marginTop: 14 }} disabled={uploading} onClick={() => void publishDrafts()}>
                Publish to customer menu
              </button>
            </section>
          )}

          {photos.length > 0 && (
            <section className="panel">
              <h3 style={{ marginTop: 0 }}>Uploaded menu photos</h3>
              {photos.map((p) => (
                <div className="item" key={p.id}>
                  <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
                    <img
                      src={`${API}${p.image_url}`}
                      alt="Uploaded salon menu"
                      style={{ width: 52, height: 52, objectFit: "cover", border: "1px solid var(--border-hairline)" }}
                    />
                    <div>
                      <strong className="small">Extracted via {p.extractor}</strong>
                      <div className="muted" style={{ fontSize: 12 }}>
                        {formatLocalDateTime(p.created_at)}
                      </div>
                    </div>
                  </div>
                  <button
                    type="button"
                    className="button secondary"
                    onClick={() =>
                      void send(
                        `/api/salons/${encodeURIComponent(salonId)}/menu-photos/${p.id}`,
                        { show_on_menu: !p.show_on_menu },
                        "PATCH"
                      )
                    }
                  >
                    {p.show_on_menu ? "Hide photo" : "Show photo"}
                  </button>
                </div>
              ))}
            </section>
          )}
        </>
      )}

      {tab === "updates" && (
        <>
          <form className="panel" onSubmit={postUpdate}>
            <h2 style={{ marginTop: 0 }}>Post a salon update</h2>
            <p className="muted small" style={{ marginTop: 0 }}>
              Share offers, holiday hours, or new treatments in every member&apos;s Updates inbox. App notifications go only to your salon&apos;s opted-in customers. Email is reserved for one-time sign-in codes only.
            </p>
            <label htmlFor="u-title">
              Headline
              <input
                id="u-title"
                className="field"
                value={updateTitle}
                onChange={(e) => {
                  setUpdateTitle(e.target.value);
                  setPreview(null);
                }}
                maxLength={120}
                required
                placeholder="Weekend keratin offer — 20% off"
              />
            </label>
            <label htmlFor="u-body">
              Message
              <textarea
                id="u-body"
                className="field"
                rows={4}
                value={updateBody}
                onChange={(e) => {
                  setUpdateBody(e.target.value);
                  setPreview(null);
                }}
                maxLength={2000}
                required
                placeholder="Drop in this Saturday or Sunday and collect your stamp."
              />
            </label>
            <label className="check">
              <input type="checkbox" checked={isPublicUpdate} onChange={(e) => setIsPublicUpdate(e.target.checked)} />
              <span>Show on customer card, menu &amp; Updates inbox</span>
            </label>
            <label className="check">
              <input
                type="checkbox"
                checked={sendPush}
                onChange={(e) => {
                  setSendPush(e.target.checked);
                  setPreview(null);
                }}
              />
              <span>Send app notification</span>
            </label>
            <label className="check">
              <input
                type="checkbox"
                checked={sendSms}
                onChange={(e) => {
                  setSendSms(e.target.checked);
                  setPreview(null);
                }}
              />
              <span>Also send SMS</span>
            </label>

            {preview && (
              <div className="panel" style={{ borderColor: "var(--accent-amber)", margin: "12px 0" }}>
                <p className="eyebrow" style={{ marginBottom: 4 }}>
                  Notification Preview{preview.salon_code ? ` · ${preview.salon_code}` : ""}
                </p>
                <p className="small" style={{ margin: "2px 0" }}>
                  <strong>Title:</strong> {preview.notification_preview.title}
                </p>
                <p className="small muted" style={{ margin: "2px 0 8px", whiteSpace: "pre-wrap" }}>
                  {preview.notification_preview.body}
                </p>
                <p className="muted small" style={{ margin: "0 0 4px" }}>
                  Inbox recipients: <strong>{preview.inbox_recipients}</strong> · Push-opted-in: <strong>{preview.push_recipients}</strong> ({preview.push_active_devices} device(s)) · Unsubscribed / not enabled: <strong>{preview.push_unsubscribed_customers}</strong>
                </p>
                <p className="muted small" style={{ margin: "0 0 4px" }}>
                  App push notifications limit: <strong>{preview.push_remaining_this_month}/{preview.push_monthly_limit}</strong> left this month ({preview.push_used_this_month} sent).
                </p>
                {preview.email_daily_limit !== undefined && (
                  <p className="muted small" style={{ margin: 0 }}>
                    Email quota (sign-in codes only): <strong>{preview.email_remaining_today ?? preview.email_daily_limit}/{preview.email_daily_limit}</strong> left today ({preview.email_sent_today ?? 0} sent today).
                  </p>
                )}
                {!preview.push_provider.configured && sendPush && (
                  <p className="small" style={{ color: "var(--accent-amber)", margin: "8px 0 0" }}>
                    Live push alerts aren&apos;t configured on the server yet — this will still appear in customers&apos; Updates inbox.
                  </p>
                )}
                {sendSms && preview.sms_preview && (
                  <div style={{ borderTop: "1px solid var(--border, #2a241f)", paddingTop: 8, marginTop: 8 }}>
                    <p className="small" style={{ margin: "0 0 4px" }}>
                      <strong>SMS preview ({preview.sms_recipients} recipients)</strong>
                    </p>
                    <pre className="small" style={{ whiteSpace: "pre-wrap", fontFamily: "inherit", margin: 0, opacity: 0.9 }}>
                      {preview.sms_preview}
                    </pre>
                  </div>
                )}
              </div>
            )}

            <button className="button lg" disabled={busyUpdate || !salonId} style={{ marginTop: 8 }}>
              {busyUpdate
                ? "Working…"
                : sendPush || sendSms
                  ? preview
                    ? "Confirm & send update"
                    : "Preview update"
                  : "Publish to Updates inbox"}
            </button>
          </form>

          <section className="panel">
            <h2 style={{ marginTop: 0 }}>Haircut &amp; treatment reminders</h2>
            <p className="muted small" style={{ marginTop: 0 }}>
              Reminders go to each customer&apos;s Updates inbox and as app notifications if they opted in. No emails are sent for reminders.
            </p>
            <button type="button" className="button secondary lg" disabled={busyUpdate || !salonId} onClick={() => void sendDueReminders()}>
              Send due reminders now
            </button>
          </section>

          {updates.length > 0 && (
            <section className="panel">
              <h3 style={{ marginTop: 0 }}>Recent updates</h3>
              <p className="muted small" style={{ marginTop: 0 }}>
                Accepted by push service means handed off to the device&apos;s notification service — it does not confirm the message was read.
              </p>
              {updates.map((u) => (
                <div className="item" key={u.id} style={{ display: "block" }}>
                  <div className="row between">
                    <strong>{u.title}</strong>
                    <span className={u.status === "sent" ? "pill ok" : u.status === "partial" ? "pill warn" : "pill"}>
                      {u.status || "published"}
                    </span>
                  </div>
                  <p className="muted small" style={{ margin: "4px 0" }}>
                    {u.body}
                  </p>
                  <div className="row between muted" style={{ fontSize: 12, flexWrap: "wrap", gap: 6 }}>
                    <span>
                      Accepted by push service: {u.push_accepted_count ?? 0} · Failed: {u.push_failed_count ?? 0} · Unsubscribed: {u.push_unsubscribed_count ?? 0}
                      {(u.push_queued_count ?? 0) > 0 ? ` · Queued: ${u.push_queued_count}` : ""}
                    </span>
                    <span>{formatLocalDateTime(u.created_at)}</span>
                  </div>
                </div>
              ))}
            </section>
          )}
        </>
      )}
    </OwnerShell>
  );
}
