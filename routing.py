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
DETOUR = 3.0             # a road route this many times longer than the straight line is not trusted
UA = "TagTrail/1.0 (personal tag tracker; https://github.com/shovon-mandal/tagtrail)"
_last_call = [0.0]


def _key(profile, a, b):
    raw = f"{profile}|{a['lat']:.5f},{a['lon']:.5f}|{b['lat']:.5f},{b['lon']:.5f}"
    return hashlib.sha1(raw.encode()).hexdigest()


def _cached(c, key):
    r = c.execute("SELECT coords FROM route_cache WHERE key=?", (key,)).fetchone()
    return json.loads(r["coords"]) if r else None


def _store(c, key, coords):
    c.execute("INSERT OR REPLACE INTO route_cache(key, coords, created_at) VALUES (?,?,?)",
              (key, json.dumps(coords), int(time.time())))


def _osrm(profile, pts):
    """One request for a run of waypoints. Returns per-leg coordinate lists ([[lat, lon], ...])."""
    wait = 1.1 - (time.time() - _last_call[0])          # at most one request per second
    if wait > 0:
        time.sleep(wait)
    _last_call[0] = time.time()
    coords = ";".join(f"{p['lon']:.6f},{p['lat']:.6f}" for p in pts)
    url = f"{SERVERS[profile]}/route/v1/driving/{coords}?overview=false&steps=true&geometries=geojson&continue_straight=false"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode())
    if data.get("code") != "Ok" or not data.get("routes"):
        raise RuntimeError(data.get("message") or data.get("code") or "no route")
    legs = []
    for leg in data["routes"][0]["legs"]:
        line = []
        for st in leg.get("steps", []):
            for lon, lat in st["geometry"]["coordinates"]:
                if not line or line[-1] != [round(lat, 6), round(lon, 6)]:
                    line.append([round(lat, 6), round(lon, 6)])
        legs.append({"coords": line, "distance": leg.get("distance", 0)})
    return legs


def road_route(c, clean, profile="bike"):
    """Turn the cleaned path into legs: [{a, b (timestamps), coords, routed, gap}].
    Legs across a long gap (no reports) stay straight and are marked gap."""
    profile = profile if profile in SERVERS else "bike"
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
            hit = _cached(c, _key(profile, a, b))
            if hit:
                leg["coords"], leg["routed"] = hit, len(hit) > 2
            else:
                todo.append((len(legs), a, b))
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
            straight_m = analysis.haversine(a["lat"], a["lon"], b["lat"], b["lon"])
            coords = leg["coords"]
            if len(coords) < 2 or leg["distance"] > DETOUR * straight_m + 300:
                coords = [[a["lat"], a["lon"]], [b["lat"], b["lon"]]]       # not believable: keep it straight
            else:   # join the road route to the exact report positions
                start, end = [round(a["lat"], 6), round(a["lon"], 6)], [round(b["lat"], 6), round(b["lon"], 6)]
                coords = ([start] if coords[0] != start else []) + coords + ([end] if coords[-1] != end else [])
            _store(c, _key(profile, a, b), coords)
            legs[idx]["coords"], legs[idx]["routed"] = coords, len(coords) > 2
    return {"legs": legs, "profile": profile, "errors": errors,
            "routed": sum(1 for l in legs if l["routed"]), "total": len(legs)}
