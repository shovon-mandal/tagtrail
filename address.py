"""
TagTrail - street address of a position, from OpenStreetMap (Nominatim), cached on the board.

Used by the map card ("Sheikhpara, Sonadanga") and by alerts, so "engine switched off"
says where. Positions are rounded to about 11 m, so a parked bike costs one lookup, not one
a minute. Nominatim asks for at most one request a second and a real User-Agent; both are
kept, across the web server and the collector (one lock per process, one cache table).
"""
import json
import threading
import time
import urllib.request

import db

_LOCK = threading.Lock()
_LAST = [0.0]
UA = "TagTrail/1.0 (self-hosted tracker; github.com/shovon-mandal/tagtrail)"


def key(lat, lon):
    return f"{float(lat):.4f},{float(lon):.4f}"


def cached(c, lat, lon):
    row = c.execute("SELECT text FROM addresses WHERE key=?", (key(lat, lon),)).fetchone()
    return row["text"] if row else None


def _fetch(lat, lon, timeout):
    """One Nominatim request, spaced at least a second from the last one. "" on failure."""
    with _LOCK:
        wait = 1.1 - (time.time() - _LAST[0])
        if wait > 0:
            time.sleep(wait)
        _LAST[0] = time.time()
        url = ("https://nominatim.openstreetmap.org/reverse?format=jsonv2&zoom=17&addressdetails=1"
               f"&accept-language=en&lat={float(lat):.6f}&lon={float(lon):.6f}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read())
        except Exception:                           # no address is never an error worth stopping for
            return ""
    a = data.get("address") or {}
    # short and readable: "Road, Area, City" rather than the full nine-part display name
    parts = [a.get("road") or a.get("pedestrian") or a.get("amenity"),
             a.get("suburb") or a.get("neighbourhood") or a.get("quarter") or a.get("village"),
             a.get("city") or a.get("town") or a.get("county")]
    return ", ".join(dict.fromkeys(x for x in parts if x)) or (data.get("display_name") or "")[:120]


def lookup_with(c, lat, lon, timeout=6):
    """Address using an open database session (the collector's, while it raises an alert).
    Reads and writes the cache through that same session: opening a second connection to
    write while this one holds the write lock would wait on itself."""
    if lat is None or lon is None or db.get_settings(c).get("show_address", "1") != "1":
        return ""
    hit = cached(c, lat, lon)
    if hit is not None:
        return hit
    text = _fetch(lat, lon, timeout)
    if text:
        c.execute("INSERT OR REPLACE INTO addresses(key, text, created_at) VALUES (?,?,?)",
                  (key(lat, lon), text, int(time.time())))
    return text


def lookup(lat, lon, timeout=10):
    """Address for the web server: short sessions of its own, none held during the request."""
    if lat is None or lon is None:
        return ""
    with db.session() as c:
        if db.get_settings(c).get("show_address", "1") != "1":
            return ""
        hit = cached(c, lat, lon)
    if hit is not None:
        return hit
    text = _fetch(lat, lon, timeout)
    if text:
        with db.session() as c:
            c.execute("INSERT OR REPLACE INTO addresses(key, text, created_at) VALUES (?,?,?)",
                      (key(lat, lon), text, int(time.time())))
    return text
