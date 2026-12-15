"""Reverse geocoding: turn GPS coordinates into an area and city name (OpenStreetMap Nominatim)."""
import json
import urllib.parse
import urllib.request

_cache: dict = {}

_AREA_KEYS = ("suburb", "neighbourhood", "quarter", "city_district", "residential", "hamlet", "village")
_CITY_KEYS = ("city", "town", "municipality", "village", "county", "state_district")


def _first(addr: dict, keys):
    for k in keys:
        if addr.get(k):
            return str(addr[k])[:120]
    return None


def reverse_geocode(lat: float, lng: float) -> dict:
    """Returns {area, city, state, country, display}. Values are None when unknown."""
    key = (round(lat, 3), round(lng, 3))
    if key in _cache:
        return _cache[key]
    out = {"area": None, "city": None, "state": None, "country": None, "display": None}
    url = "https://nominatim.openstreetmap.org/reverse?" + urllib.parse.urlencode(
        {"format": "jsonv2", "lat": lat, "lon": lng, "zoom": 16, "addressdetails": 1, "accept-language": "en"}
    )
    req = urllib.request.Request(url, headers={"User-Agent": "TreeTalkAI/1.0 (tree identification app)"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.load(r)
        addr = data.get("address") or {}
        out["area"] = _first(addr, _AREA_KEYS)
        out["city"] = _first(addr, _CITY_KEYS)
        if out["area"] == out["city"]:
            out["area"] = None
        out["state"] = addr.get("state")
        out["country"] = addr.get("country")
        out["display"] = ", ".join(x for x in (out["area"], out["city"]) if x) or None
        if out["display"]:
            _cache[key] = out
    except Exception as e:
        print(f"[TreeTalk] reverse geocode failed: {e!r}")
    return out
