"""
TagTrail - draw the path along roads instead of straight lines between reports.

Reports are minutes apart, so a straight line between two of them cuts across
buildings and rivers. For each step between two points of the cleaned path we ask
an OSRM routing server (the free OpenStreetMap one by default) for the road route
and keep it in a cache, so every step is asked for only once.

The result is a *possible* route: the tag was seen at both ends, and the road route
is the most likely way between them, not a recorded track.
"""
import hashlib
import json
import threading
import time
import urllib.request

import analysis
import db

SERVERS = {   # profile -> OSRM base url (routing.openstreetmap.de, fair use: light traffic, cached)
    "bike": "https://routing.openstreetmap.de/routed-bike",
    "car": "https://routing.openstreetmap.de/routed-car",
    "foot": "https://routing.openstreetmap.de/routed-foot",
}
MIN_STEP_M = 80          # closer points are not routed (a straight line is fine there)
CHUNK = 25               # waypoints per request
# A predicted route is only shown when it passes every check below. Anything else is drawn
# as "path unknown" (a thin dotted straight line), never as a guessed road.
DETOUR = 1.6             # road route at most 1.6x the straight distance (+ DETOUR_M) ...
DETOUR_M = 150
MAX_STEP_M = 3000        # reports further apart than this: too many possible roads, no guess
SNAP_M = 60              # a report must be within this (or its own accuracy) of the road it is snapped to
CACHE_VER = "v2"         # stricter checks: do not reuse routes accepted by the old rules
# Bluetooth tags are seen only when a phone passes, often kilometres apart. For them the
# "probable path" is allowed to guess across longer steps, still marked as a prediction.
LENIENT = {"max_step": 10000, "detour": 2.0, "detour_m": 300, "snap": 120}
STRICT = {"max_step": MAX_STEP_M, "detour": DETOUR, "detour_m": DETOUR_M, "snap": SNAP_M}

UA = "TagTrail/1.0 (personal tag tracker; https://github.com/shovon-mandal/tagtrail)"
_last_call, _turn = [0.0], threading.Lock()


def _key(profile, a, b, lenient=False):
    raw = f"{CACHE_VER}{'L' if lenient else ''}|{profile}|{a['lat']:.5f},{a['lon']:.5f}|{b['lat']:.5f},{b['lon']:.5f}"
    return hashlib.sha1(raw.encode()).hexdigest()


def _cached(c, key):
    r = c.execute("SELECT coords FROM route_cache WHERE key=?", (key,)).fetchone()
    return json.loads(r["coords"]) if r else None


def _store(c, key, coords):
    c.execute("INSERT OR REPLACE INTO route_cache(key, coords, created_at) VALUES (?,?,?)",
              (key, json.dumps(coords), int(time.time())))


def _osrm(profile, pts, bearings=None):
    """One request for a run of waypoints. Returns per-leg coordinate lists ([[lat, lon], ...]).
    `bearings`: the direction of travel at each waypoint in degrees, None where it is not known."""
    with _turn:                                         # at most one request per second
        time.sleep(max(0, min(1.1, 1.1 - (time.time() - _last_call[0]))))
        _last_call[0] = time.time()
    coords = ";".join(f"{p['lon']:.6f},{p['lat']:.6f}" for p in pts)
    url = f"{SERVERS[profile]}/route/v1/driving/{coords}?overview=false&steps=true&geometries=geojson&continue_straight=false"
    if bearings and any(b is not None for b in bearings):
        url += "&bearings=" + ";".join("" if b is None else f"{round(b) % 360},50" for b in bearings)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode())
    if data.get("code") != "Ok" or not data.get("routes"):
        raise RuntimeError(data.get("message") or data.get("code") or "no route")
    snaps = [w.get("distance", 0) for w in data.get("waypoints", [])]
    legs = []
    for n, leg in enumerate(data["routes"][0]["legs"]):
        line = []
        for st in leg.get("steps", []):
            for lon, lat in st["geometry"]["coordinates"]:
                if not line or line[-1] != [round(lat, 6), round(lon, 6)]:
                    line.append([round(lat, 6), round(lon, 6)])
        legs.append({"coords": line, "distance": leg.get("distance", 0),
                     "snap_a": snaps[n] if n < len(snaps) else 0, "snap_b": snaps[n + 1] if n + 1 < len(snaps) else 0})
    return legs


def distrust(a, b, leg, max_speed_kmh, rules=None):
    """Why this road route is NOT believable for the step from report a to report b (None = believable)."""
    R = rules or STRICT
    straight = analysis.haversine(a["lat"], a["lon"], b["lat"], b["lon"])
    if len(leg["coords"]) < 2:
        return "no route"
    if straight > R["max_step"]:
        return "reports too far apart"
    if leg["distance"] > R["detour"] * straight + R["detour_m"]:
        return "detour"
    if max(leg.get("snap_a", 0), leg.get("snap_b", 0)) > max(R["snap"], min(a.get("accuracy") or 0, b.get("accuracy") or 0)):
        return "not near a road"
    dt = b["ts"] - a.get("ts_end", a["ts"])
    if dt > 0 and leg["distance"] / dt * 3.6 > max_speed_kmh * 1.2:
        return "too fast"
    return None


def road_route(c, clean, profile="bike", max_speed_kmh=120, lenient=False):
    """Turn the cleaned path into legs: [{a, b (timestamps), coords, routed, gap}].
    Legs across a long gap (no reports) stay straight and are marked gap."""
    profile = profile if profile in SERVERS else "bike"
    R = LENIENT if lenient else STRICT
    pts = []                      # waypoints: drop points closer than MIN_STEP_M to the last kept one
    for p in clean:
        if p.get("lat") is None:
            continue
        if pts and not p.get("gap_before") and analysis.haversine(pts[-1]["lat"], pts[-1]["lon"], p["lat"], p["lon"]) < MIN_STEP_M:
            pts[-1] = dict(pts[-1], ts_end=p["ts"])
            continue
        pts.append(dict(p))
    legs, todo = [], []
    for a, b in zip(pts, pts[1:]):
        straight = [[a["lat"], a["lon"]], [b["lat"], b["lon"]]]
        leg = {"a": a.get("ts_end", a["ts"]), "b": b["ts"], "coords": straight, "routed": False, "gap": bool(b.get("gap_before"))}
        if not leg["gap"]:
            hit = _cached(c, _key(profile, a, b, lenient))
            if hit:
                leg["coords"], leg["routed"], leg["uncertain"] = hit, len(hit) > 2, len(hit) <= 2
            else:
                todo.append((len(legs), a, b))
        if not leg["gap"] and analysis.haversine(a["lat"], a["lon"], b["lat"], b["lon"]) > R["max_step"]:
            todo = [x for x in todo if x[0] != len(legs)]            # too far apart to guess: never asked
            leg["uncertain"] = True
        legs.append(leg)

    errors = 0
    i = 0
    while i < len(todo):        # ask for runs of consecutive uncached legs in one request each
        run = [todo[i]]
        while i + len(run) < len(todo) and todo[i + len(run)][0] == run[-1][0] + 1 and len(run) < CHUNK - 1:
            run.append(todo[i + len(run)])
        i += len(run)
        way = [run[0][1]] + [b for _, _, b in run]
        try:
            got = _osrm(profile, way)
        except Exception as e:
            print(f"[route] {e}")
            errors += 1
            continue
        for (idx, a, b), leg in zip(run, got):
            coords = leg["coords"]
            if distrust(a, b, leg, max_speed_kmh, R):
                coords = [[a["lat"], a["lon"]], [b["lat"], b["lon"]]]       # not believable: no guess, path unknown
            else:   # join the road route to the exact report positions
                start, end = [round(a["lat"], 6), round(a["lon"], 6)], [round(b["lat"], 6), round(b["lon"], 6)]
                coords = ([start] if coords[0] != start else []) + coords + ([end] if coords[-1] != end else [])
            _store(c, _key(profile, a, b, lenient), coords)
            legs[idx]["coords"], legs[idx]["routed"] = coords, len(coords) > 2
            legs[idx]["uncertain"] = len(coords) <= 2
    return {"legs": legs, "profile": profile, "errors": errors, "lenient": lenient,
            "routed": sum(1 for l in legs if l["routed"]), "total": len(legs)}
