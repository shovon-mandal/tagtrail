"""
TagTrail - ask an OpenStreetMap routing server (OSRM, the free public one) for the road between some spots.

roads.py decides what to ask, keeps the answers and says how long a road is. Only the spots are sent: never a name,
a device or a time.
"""
import json
import threading
import time
import urllib.request

SERVERS = {   # profile -> OSRM base url (routing.openstreetmap.de, fair use: light traffic, every answer is kept)
    "bike": "https://routing.openstreetmap.de/routed-bike",
    "car": "https://routing.openstreetmap.de/routed-car",
    "foot": "https://routing.openstreetmap.de/routed-foot",
}
UA = "TagTrail/1.0 (personal tag tracker; https://github.com/shovon-mandal/tagtrail)"
_last_call, _turn = [0.0], threading.Lock()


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
