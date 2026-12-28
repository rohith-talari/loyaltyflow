export type ServiceStaffItem = {
  id: string;
  name: string;
  phone: string;
  is_active: boolean;
  created_at: string | null;
  updated_at: string | null;
};

export type TrackingServiceOption = {
  id: string;
  name: string;
  category: string;
  duration_minutes: number;
  price_minor: number;
  currency: string;
  is_active: boolean;
  is_featured: boolean;
};

export type VisitServiceLine = {
  id: string;
  service_id: string | null;
  service_staff_id: string | null;
  service_name: string;
  price_minor: number;
  currency: string;
  staff_name: string;
  sort_order: number;
  created_at: string | null;
};

export type QueueVisitItem = {
  visit_id: string;
  customer_id: string;
  customer_name: string;
  member_code: string;
  stamped_at: string;
  details_expires_at: string;
  seconds_remaining: number;
};

export type QueueResponse = {
  enabled: boolean;
  server_time: string;
  timezone: string;
  popup_window_seconds: number;
  active_popup_queue: QueueVisitItem[];
  pending_count: number;
  service_staff: ServiceStaffItem[];
  services: TrackingServiceOption[];
};

export function formatMoneyMinor(amountMinor: number, currency = "INR"): string {
  const value = (amountMinor || 0) / 100;
  try {
    return new Intl.NumberFormat("en-IN", {
      style: "currency",
      currency: currency || "INR",
      maximumFractionDigits: value % 1 === 0 ? 0 : 2,
      minimumFractionDigits: value % 1 === 0 ? 0 : 2,
    }).format(value);
  } catch {
    return `${currency} ${value.toFixed(value % 1 === 0 ? 0 : 2)}`;
  }
}

export function getDefaultServiceStaffId(salonId: string, staffList: ServiceStaffItem[]): string {
  const active = staffList.filter((s) => s.is_active);
  if (active.length === 0) return "";
  if (active.length === 1) return active[0].id;
  if (typeof window !== "undefined" && salonId) {
    try {
      const saved = localStorage.getItem(`lf_last_svc_staff_${salonId}`);
      if (saved && active.some((s) => s.id === saved)) return saved;
    } catch {}
  }
  return active[0].id;
}

export function setLastServiceStaffId(salonId: string, staffId: string): void {
  if (typeof window === "undefined" || !salonId || !staffId) return;
  try {
    localStorage.setItem(`lf_last_svc_staff_${salonId}`, staffId);
  } catch {}
}
