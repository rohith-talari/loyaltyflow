"use client";
import { useEffect, useRef, useState } from "react";
import { ownerFetch } from "../lib/api";

type LeafletLike = {
  map: (el: HTMLElement, opts?: Record<string, unknown>) => any;
  tileLayer: (url: string, opts?: Record<string, unknown>) => any;
  marker: (ll: [number, number], opts?: Record<string, unknown>) => any;
  circle: (ll: [number, number], opts?: Record<string, unknown>) => any;
};

type LocationPickerProps = {
  latitude: string;
  longitude: string;
  radiusMeters?: number;
  disabled?: boolean;
  onChange: (lat: string, lng: string) => void;
  onAddressDetected?: (address: string) => void;
};

const LEAFLET_CSS = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
const LEAFLET_JS = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
const CARTO_DARK_TILES = "https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png";
const DEFAULT_CENTER: [number, number] = [20.5937, 78.9629]; // India overview when unset

function parseCoordPair(latStr: string, lngStr: string): [number, number] | null {
  if (latStr.trim() === "" || lngStr.trim() === "") return null;
  const lat = Number(latStr);
  const lng = Number(lngStr);
  if (!Number.isFinite(lat) || !Number.isFinite(lng)) return null;
  if (lat < -90 || lat > 90 || lng < -180 || lng > 180) return null;
  if (Math.abs(lat) < 1e-6 && Math.abs(lng) < 1e-6) return null;
  return [lat, lng];
}

function loadLeaflet(): Promise<LeafletLike | null> {
  if (typeof window === "undefined") return Promise.resolve(null);
  const w = window as unknown as { L?: LeafletLike };
  if (w.L) return Promise.resolve(w.L);
  return new Promise((resolve) => {
    if (!document.querySelector(`link[href="${LEAFLET_CSS}"]`)) {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = LEAFLET_CSS;
      document.head.appendChild(link);
    }
    const existing = document.querySelector(`script[src="${LEAFLET_JS}"]`) as HTMLScriptElement | null;
    if (existing) {
      existing.addEventListener("load", () => resolve(w.L || null), { once: true });
      existing.addEventListener("error", () => resolve(null), { once: true });
      return;
    }
    const script = document.createElement("script");
    script.src = LEAFLET_JS;
    script.async = true;
    script.onload = () => resolve(w.L || null);
    script.onerror = () => resolve(null);
    document.head.appendChild(script);
  });
}

export function LocationPicker({
  latitude,
  longitude,
  radiusMeters = 100,
  disabled = false,
  onChange,
  onAddressDetected,
}: LocationPickerProps) {
  const [busy, setBusy] = useState(false);
  const [accuracy, setAccuracy] = useState<number | null>(null);
  const [mapReady, setMapReady] = useState(false);
  const [mapUnavailable, setMapUnavailable] = useState(false);
  const [note, setNote] = useState<{ kind: "ok" | "warn" | "error"; text: string } | null>(null);

  const mapDivRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<any>(null);
  const markerRef = useRef<any>(null);
  const radiusCircleRef = useRef<any>(null);
  const accCircleRef = useRef<any>(null);
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  const savedPair = parseCoordPair(latitude, longitude);

  useEffect(() => {
    let cancelled = false;
    loadLeaflet().then((L) => {
      if (cancelled) return;
      if (!L || !mapDivRef.current) {
        setMapUnavailable(true);
        return;
      }
      if (mapRef.current) return;
      const startPair = parseCoordPair(latitude, longitude) || DEFAULT_CENTER;
      const map = L.map(mapDivRef.current, { zoomControl: true, attributionControl: true }).setView(
        startPair,
        parseCoordPair(latitude, longitude) ? 17 : 5
      );
      L.tileLayer(CARTO_DARK_TILES, {
        maxZoom: 20,
        subdomains: "abcd",
        attribution: "&copy; OpenStreetMap contributors &copy; CARTO",
      }).addTo(map);

      const marker = L.marker(startPair, { draggable: !disabled }).addTo(map);
      const radCircle = L.circle(startPair, {
        radius: Math.max(10, radiusMeters),
        color: "#f59e0b",
        fillColor: "#f59e0b",
        fillOpacity: 0.16,
        weight: 2,
      }).addTo(map);

      if (!disabled) {
        marker.on("dragend", () => {
          const p = marker.getLatLng();
          onChangeRef.current(p.lat.toFixed(6), p.lng.toFixed(6));
          setNote({ kind: "ok", text: "Pin moved. Save settings to keep this location." });
        });
        map.on("click", (evt: { latlng: { lat: number; lng: number } }) => {
          const p = evt.latlng;
          marker.setLatLng([p.lat, p.lng]);
          onChangeRef.current(p.lat.toFixed(6), p.lng.toFixed(6));
          setNote({ kind: "ok", text: "Pin placed. Save settings to keep this location." });
        });
      }

      mapRef.current = map;
      markerRef.current = marker;
      radiusCircleRef.current = radCircle;
      setMapReady(true);
    });
    return () => {
      cancelled = true;
    };
    // Mount map once; coordinate/radius updates handled below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    return () => {
      if (mapRef.current) {
        try {
          mapRef.current.remove();
        } catch {}
        mapRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!mapReady || !mapRef.current || !markerRef.current || !radiusCircleRef.current) return;
    const pair = parseCoordPair(latitude, longitude);
    if (!pair) return;
    markerRef.current.setLatLng(pair);
    radiusCircleRef.current.setLatLng(pair);
    radiusCircleRef.current.setRadius(Math.max(10, radiusMeters));
    if (mapRef.current.getZoom() < 13) {
      mapRef.current.setView(pair, 17);
    } else {
      mapRef.current.panTo(pair);
    }
    const w = window as unknown as { L?: LeafletLike };
    if (w.L) {
      if (accCircleRef.current) {
        try {
          accCircleRef.current.remove();
        } catch {}
        accCircleRef.current = null;
      }
      if (accuracy && accuracy > 0) {
        accCircleRef.current = w.L.circle(pair, {
          radius: accuracy,
          color: "#94a3b8",
          dashArray: "6 6",
          fillOpacity: 0.06,
          weight: 1.5,
        }).addTo(mapRef.current);
      }
    }
  }, [mapReady, latitude, longitude, radiusMeters, accuracy]);

  function detectLocation() {
    if (disabled) return;
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      setNote({ kind: "error", text: "Location is not supported in this browser. Drag the pin or enter coordinates below." });
      return;
    }
    setBusy(true);
    setNote(null);
    navigator.geolocation.getCurrentPosition(
      async (pos) => {
        const nextLat = pos.coords.latitude.toFixed(6);
        const nextLng = pos.coords.longitude.toFixed(6);
        const acc = Math.round(pos.coords.accuracy || 0);
        setAccuracy(acc > 0 ? acc : null);
        onChange(nextLat, nextLng);

        let addressMsg = "";
        if (onAddressDetected) {
          try {
            const res = await ownerFetch<{ address: string }>(
              `/api/public/reverse-geocode?lat=${encodeURIComponent(nextLat)}&lng=${encodeURIComponent(nextLng)}`,
              { skipRefresh: true }
            );
            if (res.address) {
              onAddressDetected(res.address);
              addressMsg = " Address updated from reading.";
            }
          } catch {}
        }
        setBusy(false);
        if (acc > 50) {
          setNote({
            kind: "warn",
            text: `Weak GPS accuracy (±${acc} m — over 50 m). Retry near a window or drag the pin onto your salon entrance before saving.${addressMsg}`,
          });
        } else {
          setNote({
            kind: "ok",
            text: `Location detected (±${acc || "good"} m). Fine-tune the pin if needed, then save.${addressMsg}`,
          });
        }
      },
      (err) => {
        setBusy(false);
        if (err.code === 1) {
          setNote({ kind: "error", text: "Location permission blocked. Allow location in browser settings, drag the map pin, or type coordinates below." });
        } else if (err.code === 3) {
          setNote({ kind: "error", text: "GPS timed out. Try again near a window, or set the pin / coordinates below." });
        } else {
          setNote({ kind: "error", text: "Could not read GPS. Turn on Location services, or set the pin / coordinates below." });
        }
      },
      { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 }
    );
  }

  return (
    <div style={{ margin: "6px 0 14px" }}>
      <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 8 }}>
        {!disabled && (
          <button type="button" className="button secondary" disabled={busy} onClick={detectLocation}>
            {busy ? "Detecting GPS…" : "Use my current location"}
          </button>
        )}
        {savedPair && <span className="pill ok">Location set</span>}
        {accuracy !== null && <span className={accuracy > 50 ? "pill warn" : "pill"}>±{accuracy} m</span>}
      </div>

      {note && (
        <p
          className={note.kind === "error" ? "toast error" : "toast"}
          role="status"
          style={{
            marginTop: 0,
            marginBottom: 8,
            ...(note.kind === "warn" ? { borderColor: "var(--accent-amber)" } : {}),
          }}
        >
          {note.text}
        </p>
      )}

      {!mapUnavailable && (
        <div
          ref={mapDivRef}
          aria-label="Draggable salon location map"
          style={{
            width: "100%",
            height: 240,
            borderRadius: 6,
            overflow: "hidden",
            border: "1px solid var(--border-hairline)",
            background: "#121212",
            marginBottom: 8,
          }}
        />
      )}
      {mapUnavailable && (
        <p className="muted small" style={{ margin: "0 0 8px" }}>
          Map preview unavailable offline. Use GPS above or enter latitude and longitude below.
        </p>
      )}
      {!mapUnavailable && (
        <p className="muted small" style={{ margin: "0 0 8px" }}>
          Amber circle = allowed check-in radius ({Math.max(10, radiusMeters)} m). Dashed circle = last GPS accuracy. Drag the pin or tap the map to adjust.
        </p>
      )}

      <div className="grid-2" style={{ gap: 8 }}>
        <label htmlFor="loc-lat" style={{ margin: 0 }}>
          Latitude
          <input
            id="loc-lat"
            className="field mono"
            type="number"
            step="any"
            min={-90}
            max={90}
            placeholder="e.g. 17.385044"
            value={latitude}
            onChange={(e) => onChange(e.target.value, longitude)}
            disabled={disabled}
          />
        </label>
        <label htmlFor="loc-lng" style={{ margin: 0 }}>
          Longitude
          <input
            id="loc-lng"
            className="field mono"
            type="number"
            step="any"
            min={-180}
            max={180}
            placeholder="e.g. 78.486671"
            value={longitude}
            onChange={(e) => onChange(latitude, e.target.value)}
            disabled={disabled}
          />
        </label>
      </div>
    </div>
  );
}
