"""Turn whatever the user typed (name, "name, area", or a Google Maps link) into shop details.

No paid APIs: Google Maps links are parsed from the URL itself, and coordinates are
reverse-geocoded through OpenStreetMap Nominatim (free, rate-limited, best effort).

Nominatim policy (operations wiki):
- send a descriptive User-Agent (NOMINATIM_USER_AGENT)
- space calls by at least NOMINATIM_MIN_INTERVAL_SEC (policy: max 1 req/s)
- cache results for the process lifetime (in-memory LRU) to avoid repeated calls
- retry on 429/5xx with backoff via services.retry, honoring Retry-After

A lookup failure never kills the pipeline: a minimal fallback result is returned
so the script can still be generated from the user's text.
"""
from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Optional, Tuple
from urllib.parse import unquote, urljoin, urlparse

import httpx

from config import NOMINATIM_MIN_INTERVAL_SEC, NOMINATIM_USER_AGENT, STEP_MAX_RETRIES
from services.retry import retry

_URL_RE = re.compile(r"https?://\S+", re.I)

# Hosts we treat as Google Maps. Short-link redirects are only followed onto
# these hosts (SSRF guard: we never follow a redirect to any other host).
_MAPS_HOSTS = (
    "google.com", "www.google.com", "maps.google.com",
    "goo.gl", "maps.app.goo.gl", "g.co", "google.co.in",
)

NOMINATIM_REVERSE = "https://nominatim.openstreetmap.org/reverse"
NOMINATIM_TIMEOUT = 8.0
NOMINATIM_MAX_HOPS = 5
_TRANSIENT_STATUS = (429, 500, 502, 503, 504)

# Process-wide Nominatim throttle + cache.
_lock = threading.Lock()
_last_call: float = 0.0
_CACHE: "OrderedDict[str, dict]" = OrderedDict()
_CACHE_LIMIT = 512


def _reset_nominatim_state() -> None:
    """Clear the Nominatim cache and throttle (test helper)."""
    global _last_call
    with _lock:
        _CACHE.clear()
        _last_call = 0.0


class TransientNominatimError(Exception):
    """Nominatim returned a retryable status (429/5xx); carries Retry-After."""

    def __init__(self, status_code: int, retry_after: Optional[float] = None):
        self.status_code = status_code
        self.retry_after = retry_after
        super().__init__(f"Nominatim transient {status_code}")


@dataclass
class ShopInfo:
    name: str
    area: str = ""
    city: str = ""
    lat: Optional[float] = None
    lng: Optional[float] = None
    cuisine_hint: str = ""
    source: str = "text"
    notes: list[str] = field(default_factory=list)

    @property
    def display(self) -> str:
        return f"{self.name}, {self.area}" if self.area else self.name


def parse_shop_input(raw: str) -> ShopInfo:
    """Parse a shop name, "name, area", or a Google Maps link into a ShopInfo.

    Never leaks network exceptions: short-link failures and Nominatim failures
    degrade to a best-effort / fallback result. Raises ValueError only for empty
    input or a non-Maps URL (input hygiene, not a network failure).
    """
    raw = (raw or "").strip()
    if not raw:
        raise ValueError("Please enter a shop name, location or Google Maps link.")

    m = _URL_RE.search(raw)
    if m:
        token = m.group(0).rstrip(".,)")
        if _is_maps_url(token):
            return _parse_maps_url(token, raw)
        raise ValueError("Only Google Maps links are supported; paste a shop name instead.")

    # Plain text: "Shop Name, Area" or just "Shop Name"
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    name = parts[0]
    area = ", ".join(parts[1:])
    return ShopInfo(name=name, area=area, source="text")


def _is_maps_url(token: str) -> bool:
    try:
        host = (urlparse(token).hostname or "").lower()
    except Exception:
        return False
    return _is_maps_host(host)


def _is_maps_host(host: str) -> bool:
    host = (host or "").lower()
    return host in _MAPS_HOSTS or any(host.endswith("." + h) for h in _MAPS_HOSTS)


def _resolve_short_link(url: str) -> str:
    """Follow short-link redirects (max 5 hops, 8s timeout) only onto Maps hosts.

    Any failure (network, timeout, redirect loop, non-Maps target) falls back to
    the original URL rather than leaking an exception.
    """
    current = url
    try:
        with httpx.Client(follow_redirects=False, timeout=NOMINATIM_TIMEOUT,
                          headers={"User-Agent": NOMINATIM_USER_AGENT}) as client:
            for _ in range(NOMINATIM_MAX_HOPS):
                try:
                    host = (urlparse(current).hostname or "").lower()
                except Exception:
                    break
                if not _is_maps_host(host):
                    break  # SSRF guard: never leave the Maps domains
                try:
                    resp = client.get(current)
                except Exception:
                    return current
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location")
                    if not loc:
                        return current
                    current = str(urljoin(current, loc))
                else:
                    return str(resp.url)
    except Exception:
        return current
    return current


def _parse_maps_url(url: str, raw: str) -> ShopInfo:
    final_url = _resolve_short_link(url)

    name = ""
    pm = re.search(r"/maps/place/([^/@?]+)", final_url)
    if pm:
        name = unquote(pm.group(1)).replace("+", " ").strip()
    if not name:
        q = re.search(r"[?&]q=([^&]+)", final_url)
        if q:
            name = unquote(q.group(1)).replace("+", " ").strip()

    lat = lng = None
    cm = re.search(r"@(-?\d+\.\d+),(-?\d+\.\d+)", final_url) or re.search(
        r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)", final_url
    )
    if cm:
        try:
            lat, lng = float(cm.group(1)), float(cm.group(2))
        except ValueError:
            lat = lng = None

    area = city = cuisine = ""
    if lat is not None and lng is not None:
        area, city, cuisine = _reverse_geocode(lat, lng)

    # If the user typed extra words next to the link, treat them as the shop name.
    leftover = _URL_RE.sub("", raw).strip(" ,-")
    if not name and leftover:
        name = leftover
    if not name:
        name = "this local food spot"

    info = ShopInfo(name=name, area=area, city=city, lat=lat, lng=lng,
                    cuisine_hint=cuisine, source="google_maps")
    if not pm:
        info.notes.append("Could not read the shop name from the link; add it in the box for better results.")
    return info


def _reverse_geocode(lat: float, lng: float) -> Tuple[str, str, str]:
    """.reverse-geocode via Nominatim with throttle, cache, and retry.

    Returns (area, city, cuisine_hint). On any failure returns ("", "", "")
    so the caller degrades gracefully.
    """
    key = f"{float(lat):.5f},{float(lng):.5f}"
    with _lock:
        if key in _CACHE:
            entry = _CACHE[key]
            return entry["area"], entry["city"], entry["cuisine"]

    # Enforce the Nominatim minimum interval before the network call.
    global _last_call
    with _lock:
        now = time.time()
        wait = max(0.0, NOMINATIM_MIN_INTERVAL_SEC - (now - _last_call))
        _last_call = now + wait  # reserve the slot
    if wait:
        time.sleep(wait)

    data = _fetch_nominatim_reverse(lat, lng)
    if data is None:
        return "", "", ""

    addr = data.get("address", {}) or {}
    area = addr.get("suburb") or addr.get("neighbourhood") or addr.get("village") or ""
    city = (addr.get("city") or addr.get("town") or addr.get("county")
            or addr.get("state_district") or "")
    cuisine = data.get("category") or data.get("type") or data.get("addresstype") or ""

    entry = {"area": area, "city": city, "cuisine": cuisine}
    with _lock:
        _CACHE[key] = entry
        if len(_CACHE) > _CACHE_LIMIT:
            _CACHE.popitem(last=False)
    return area, city, cuisine


def _fetch_nominatim_reverse(lat: float, lng: float) -> Optional[dict]:
    """One Nominatim reverse call with retry on 429/5xx (honoring Retry-After).

    Returns the parsed JSON dict, or None on any failure (never raises).
    """
    def attempt() -> dict:
        resp = httpx.get(
            NOMINATIM_REVERSE,
            params={"lat": lat, "lon": lng, "format": "jsonv2", "zoom": 16},
            headers={"User-Agent": NOMINATIM_USER_AGENT},
            timeout=NOMINATIM_TIMEOUT,
        )
        if resp.status_code in _TRANSIENT_STATUS:
            retry_after = None
            try:
                retry_after = float(resp.headers.get("Retry-After", "") or "")
            except (TypeError, ValueError):
                retry_after = None
            raise TransientNominatimError(resp.status_code, retry_after=retry_after)
        resp.raise_for_status()  # non-transient 4xx -> not retried
        return resp.json()

    try:
        return retry(
            attempt,
            attempts=STEP_MAX_RETRIES + 1,
            base_delay=1.0,
            max_delay=8.0,
            jitter=True,
            retry_on=(TransientNominatimError, httpx.RequestError),
            retry_after_from=lambda exc: getattr(exc, "retry_after", None),
        )
    except Exception:
        # Any failure (exhausted retries, bad status, network) degrades to empty.
        return None
