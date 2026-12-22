"""
TagTrail - path analysis (pure Python, no extra packages).

- haversine distance
- stop / parking detection
- total distance + moving segments
- geofence (named place) enter / exit detection
"""
import math

EARTH_R = 6371008.8  # metres


def haversine(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def geo_points(points):
    """Only points that have coordinates (semantic-only reports have none)."""
    return [p for p in points if p.get("lat") is not None and p.get("lon") is not None]


def detect_stops(points, radius_m=60.0, min_minutes=10.0):
    """Group consecutive points that stay inside `radius_m` of the cluster centre.
    A group that lasts at least `min_minutes` is a stop (parking).

    Tag data is sparse, so the duration is measured from the first to the last
    report inside the cluster - the real stay was probably a bit longer."""
    pts = geo_points(points)
    stops = []
    i, n = 0, len(pts)
    while i < n:
        lat_sum, lon_sum, cnt = pts[i]["lat"], pts[i]["lon"], 1
        j = i + 1
        while j < n:
            clat, clon = lat_sum / cnt, lon_sum / cnt
            if haversine(clat, clon, pts[j]["lat"], pts[j]["lon"]) > radius_m:
                break
            lat_sum += pts[j]["lat"]
            lon_sum += pts[j]["lon"]
            cnt += 1
            j += 1
        start, end = pts[i]["ts"], pts[j - 1]["ts"]
        if (end - start) >= min_minutes * 60 and cnt >= 2:
            stops.append({
                "lat": lat_sum / cnt, "lon": lon_sum / cnt,
                "start": start, "end": end,
                "minutes": round((end - start) / 60),
                "reports": cnt,
            })
            i = j
        else:
            i += 1
    return stops


def total_distance(points, max_jump_m=20000):
    """Sum of distances between consecutive points. Very large single jumps
    (bad fixes) are ignored so one wrong report does not add 50 km."""
    pts = geo_points(points)
    d = 0.0
    for a, b in zip(pts, pts[1:]):
        step = haversine(a["lat"], a["lon"], b["lat"], b["lon"])
        if step <= max_jump_m:
            d += step
    return d


def label_place(lat, lon, places):
    """Return the name of the closest named place that contains (lat, lon), else None."""
    best, best_d = None, None
    for pl in places:
        d = haversine(lat, lon, pl["lat"], pl["lon"])
        if d <= pl["radius_m"] and (best_d is None or d < best_d):
            best, best_d = pl["name"], d
    return best


def summarize(points, stops):
    pts = geo_points(points)
    return {
        "points": len(points),
        "geo_points": len(pts),
        "stops": len(stops),
        "distance_m": round(total_distance(points)),
        "first_ts": pts[0]["ts"] if pts else None,
        "last_ts": pts[-1]["ts"] if pts else None,
        "own_reports": sum(1 for p in points if p.get("own_report")),
    }


def geofence_events(points, places, state):
    """Walk new points in time order and yield (place, event, ts) whenever the
    device crosses a place boundary. `state` is {place_id: inside_bool} and is
    updated in place. Places without alert=1 are ignored.

    Leaving needs more than arriving: a device parked near the edge of a place wobbles in
    and out by a few metres, which used to send left / arrived pairs all night."""
    events = []
    for p in geo_points(sorted(points, key=lambda x: x["ts"])):
        for pl in places:
            if not pl.get("alert"):
                continue
            dist = haversine(p["lat"], p["lon"], pl["lat"], pl["lon"])
            prev = state.get(pl["id"])
            margin = max(30.0, min(p.get("accuracy") or 0, 200)) if prev else 0
            inside = dist <= pl["radius_m"] + margin
            if prev is None:
                state[pl["id"]] = inside          # first time: just learn the state
            elif prev != inside:
                state[pl["id"]] = inside
                events.append((pl, "enter" if inside else "exit", p["ts"]))
    return events


# ---------------------------------------------------------------- path cleaning
def _dist(a, b):
    return haversine(a["lat"], a["lon"], b["lat"], b["lon"])


def _speed(a, b):
    return _dist(a, b) / max(1, b["ts"] - a["ts"])


def clean_track(points, stops, max_speed_kmh=120, max_accuracy_m=200, merge_m=150, gap_minutes=30):
    """Turn noisy crowdsourced reports into a readable path.

    1. drop reports with a very poor accuracy
    2. snap every report inside a stop to the stop centre
    3. drop spikes: a point reached at an impossible speed from the last good point,
       while the next report is back closer, or a single far report between two reports
       from the same place a few minutes apart (a wrong report, e.g. from a far-away phone)
    4. merge wobble: consecutive reports within `merge_m` become one point (their average),
       so a tag lying at home is one dot, not a star of lines
    5. mark long gaps, so the map does not draw a straight line across unknown time
    """
    max_v = max_speed_kmh / 3.6
    pts = [dict(p) for p in geo_points(points)]
    pts.sort(key=lambda p: p["ts"])

    # 1. accuracy
    pts = [p for p in pts if not p.get("accuracy") or p["accuracy"] <= max_accuracy_m]

    # 2. snap to stops
    for p in pts:
        for st in stops:
            if st["start"] <= p["ts"] <= st["end"]:
                p["lat"], p["lon"], p["_stop"] = st["lat"], st["lon"], True
                break

    # 3. spikes, repeated until nothing changes (handles several outliers in a row)
    changed = True
    while changed and len(pts) >= 3:
        changed = False
        keep = [pts[0]]
        for i in range(1, len(pts) - 1):
            a, p, b = keep[-1], pts[i], pts[i + 1]
            # p is reached impossibly fast from the last good point, and the next point
            # lies closer to that good point than p does: p is a detour = wrong report
            detour = _speed(a, p) > max_v and _dist(a, b) < _dist(a, p)
            # a single far report between two reports from the same place, a few minutes apart
            blip = (_dist(a, b) < merge_m and min(_dist(a, p), _dist(p, b)) > 3 * merge_m
                    and b["ts"] - a["ts"] < 45 * 60)
            if detour or blip:
                changed = True
                continue
            keep.append(p)
        keep.append(pts[-1])
        pts = keep
    # the last point has no "next" neighbour: drop it if it was reached impossibly fast
    while len(pts) >= 2 and _speed(pts[-2], pts[-1]) > max_v:
        pts.pop()

    # 4. merge wobble into clusters
    out, cl = [], None
    for p in pts:
        if cl and haversine(cl["lat"], cl["lon"], p["lat"], p["lon"]) < merge_m:
            n = cl["_n"] + 1
            cl["lat"] += (p["lat"] - cl["lat"]) / n
            cl["lon"] += (p["lon"] - cl["lon"]) / n
            cl["_n"], cl["ts_end"] = n, p["ts"]
            cl["own_report"] = cl.get("own_report") or p.get("own_report")
            continue
        cl = dict(p, _n=1, ts_end=p["ts"])
        out.append(cl)
    # a GPS tracker's path ends exactly where the bike is, not at the average of its last 150 m
    end = pts[-1] if pts else None
    if end and not end.get("_stop") and (end.get("extra") or {}).get("valid") and _dist(cl, end) > 10:
        cl["ts_end"] = max(cl["ts"], min(cl["ts_end"], end["ts"] - 1))
        out.append(dict(end, ts_end=end["ts"]))
    for c in out:
        c.pop("_n", None)
        c.pop("_stop", None)

    # 5. gaps
    gap_s = gap_minutes * 60
    for i, p in enumerate(out):
        p["gap_before"] = bool(i and p["ts"] - out[i - 1]["ts_end"] > gap_s)
    return out


def path_distance(track):
    """Distance along the cleaned path, not counting jumps across long gaps."""
    return sum(_dist(a, b) for a, b in zip(track, track[1:]) if not b.get("gap_before"))


# ---------------------------------------------------------------- best estimate
BURST_S, BURST_M, BLE_M = 20 * 60, 400, 15


def best_estimate(points):
    """A report is the finder phone's own GPS position (no Bluetooth distance is sent).
    Combine the latest burst of nearby reports, weighted by 1/accuracy^2.
    A GPS tracker is different: each fix is the bike's own position, so the newest real fix is
    the answer. Averaging would pull a bike that has just been ridden back along its road.
    Returns dict(lat, lon, radius, n, ts) or None."""
    pts = sorted(geo_points(points), key=lambda p: p["ts"])
    if not pts:
        return None
    fixes = [p for p in pts if "valid" in (p.get("extra") or {})]
    if fixes:
        p = next((x for x in reversed(fixes) if x["extra"]["valid"] is not False), fixes[-1])
        return {"lat": p["lat"], "lon": p["lon"], "radius": max(BLE_M, p.get("accuracy") or BLE_M), "n": 1, "ts": p["ts"]}
    last = pts[-1]
    burst = [p for p in pts if last["ts"] - p["ts"] <= BURST_S and _dist(p, last) <= BURST_M]
    sw = la = lo = 0.0
    for p in burst:
        a = max(p.get("accuracy") or 50, 5)
        w = 1 / (a * a)
        sw += w
        la += p["lat"] * w
        lo += p["lon"] * w
    return {"lat": la / sw, "lon": lo / sw, "radius": max(BLE_M, 1 / math.sqrt(sw)), "n": len(burst), "ts": last["ts"]}


def maps_link(lat, lon):
    # %2C for the comma between lat and lon: a raw comma breaks ntfy's Actions header, which
    # is itself comma-separated (it caused "400 Bad Request" on every alert that had a location)
    return f"https://www.google.com/maps/search/?api=1&query={lat:.6f}%2C{lon:.6f}"


def ampm(ts, date=True):
    """'1 Dec 2:32 PM' (or just '2:32 PM') - 12-hour time for texts and phone alerts."""
    import datetime
    d = datetime.datetime.fromtimestamp(ts)
    t = f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"
    return f"{d.day} {d.strftime('%b')} {t}" if date else t
