"""Server-side address geocoding (approximate & exact detection) with graceful fallback.

Uses OpenStreetMap Nominatim as primary and Komoot Photon as fallback, with
progressive query simplification from full street address down to area/city.
Never fabricates coordinates if no provider resolves the address.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import TypedDict

from flask import current_app

_USER_AGENT = "LoyaltyFlow/1.0 (+https://github.com/rohith-talari/Loyalityflow)"
_EXACT_TYPES = {
    "house",
    "building",
    "shop",
    "beauty",
    "hairdresser",
    "salon",
    "amenity",
    "commercial",
    "retail",
    "office",
    "apartments",
    "residential",
    "road",
    "street",
}


class GeocodeResult(TypedDict):
    latitude: float
    longitude: float
    precision: str  # "exact" | "approx"
    provider: str
    display_name: str


def _valid_pair(lat: float, lng: float) -> bool:
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return False
    return not (abs(lat) < 1e-6 and abs(lng) < 1e-6)


def _candidate_queries(address: str) -> list[str]:
    clean = " ".join(str(address or "").split()).strip()
    if not clean:
        return []
    candidates = [clean]
    parts = [p.strip() for p in clean.split(",") if p.strip()]
    if len(parts) >= 3:
        # Drop leading flat/unit/door number (often unmatched in public OSM data).
        dropped = ", ".join(parts[1:])
        if dropped not in candidates:
            candidates.append(dropped)
    if len(parts) >= 4:
        tail3 = ", ".join(parts[-3:])
        if tail3 not in candidates:
            candidates.append(tail3)
    if len(parts) >= 2:
        tail2 = ", ".join(parts[-2:])
        if tail2 not in candidates:
            candidates.append(tail2)
    return candidates[:4]


def _fetch_json(url: str, timeout: float = 6.0):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _query_nominatim(query: str, is_fallback: bool) -> GeocodeResult | None:
    params = urllib.parse.urlencode(
        {"format": "jsonv2", "limit": "1", "addressdetails": "1", "q": query}
    )
    url = f"https://nominatim.openstreetmap.org/search?{params}"
    try:
        rows = _fetch_json(url, timeout=6.0)
        if not isinstance(rows, list) or not rows:
            return None
        hit = rows[0]
        lat = float(hit["lat"])
        lng = float(hit["lon"])
        if not _valid_pair(lat, lng):
            return None
        place_rank = int(hit.get("place_rank") or 0)
        addr_type = str(hit.get("addresstype") or hit.get("type") or "").lower()
        exact = (not is_fallback) and (place_rank >= 22 or addr_type in _EXACT_TYPES)
        return {
            "latitude": round(lat, 6),
            "longitude": round(lng, 6),
            "precision": "exact" if exact else "approx",
            "provider": "nominatim",
            "display_name": str(hit.get("display_name") or "").strip()[:300],
        }
    except Exception:
        return None


def _query_photon(query: str, is_fallback: bool) -> GeocodeResult | None:
    params = urllib.parse.urlencode({"limit": "1", "q": query})
    url = f"https://photon.komoot.io/api/?{params}"
    try:
        payload = _fetch_json(url, timeout=6.0)
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list) or not features:
            return None
        feat = features[0]
        coords = (feat.get("geometry") or {}).get("coordinates") or []
        if len(coords) < 2:
            return None
        lng = float(coords[0])
        lat = float(coords[1])
        if not _valid_pair(lat, lng):
            return None
        props = feat.get("properties") or {}
        osm_type = str(props.get("type") or "").lower()
        exact = (not is_fallback) and osm_type in {"house", "street"}
        display = ", ".join(
            str(props.get(k)).strip()
            for k in ("name", "street", "city", "state", "country")
            if props.get(k)
        )[:300]
        return {
            "latitude": round(lat, 6),
            "longitude": round(lng, 6),
            "precision": "exact" if exact else "approx",
            "provider": "photon",
            "display_name": display,
        }
    except Exception:
        return None


def geocode_address(address: str) -> GeocodeResult | None:
    """Resolve a salon street address into approximate or exact GPS coordinates.

    Skipped automatically during offline unit tests (`TESTING=True`) unless
    `GEOCODING_ENABLED=True` is explicitly set (tests can also patch this function).
    """
    if not current_app.config.get("GEOCODING_ENABLED", not current_app.config.get("TESTING")):
        return None
    candidates = _candidate_queries(address)
    if not candidates:
        return None
    for idx, q in enumerate(candidates):
        hit = _query_nominatim(q, is_fallback=(idx > 0))
        if hit:
            return hit
    # Fallback provider when Nominatim returns no match or is unreachable.
    for idx, q in enumerate(candidates[:2]):
        hit = _query_photon(q, is_fallback=(idx > 0))
        if hit:
            return hit
    return None
