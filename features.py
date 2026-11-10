"""
TagTrail - things the collector does between location checks:

  poll_interval()    adaptive polling: moving / watched tags are checked often, parked ones rarely
  check_silent()     alert when a tag has sent no report for a long time
  daily_summary()    yesterday's distance, stops and places, pushed every morning
  suggest_places()   places where the tags stop again and again, so the owner can name them
"""
import datetime
import time

import analysis
import db
import events

ACTIVE_WINDOW_S = 30 * 60      # a tag counts as moving if it moved in the last 30 minutes ...
ACTIVE_MOVE_M = 150            # ... by more than this


def _num(settings, key, default):
    try:
        return float(settings.get(key, default))
    except (TypeError, ValueError):
        return float(default)


# ---------------------------------------------------------------- adaptive polling
def poll_interval(c, device_id):
    """Seconds until this tag should be checked again.

    Every check is one request to Google. Asking for a parked tag every 10 seconds
    brings no new data and raises the chance that Google blocks the login, so a tag
    that has not moved is checked every `idle_poll_seconds` (default 5 min). A tag
    that is moving, being watched, or has no location yet is checked every `poll_seconds`."""
    s = db.get_settings(c)
    base = max(10.0, _num(s, "poll_seconds", 10))
    idle = max(base, _num(s, "idle_poll_seconds", 300))
    d = db.get_device(c, device_id) or {}
    if d.get("watch_on"):
        return base
    now = time.time()
    recent = c.execute("SELECT lat, lon, ts FROM points WHERE device_id=? AND lat IS NOT NULL AND ts>=? ORDER BY ts",
                       (device_id, int(now - ACTIVE_WINDOW_S))).fetchall()
    if not c.execute("SELECT 1 FROM points WHERE device_id=? LIMIT 1", (device_id,)).fetchone():
        return base                                   # still waiting for the first location
    if len(recent) >= 2:
        first = recent[0]
        if any(analysis.haversine(first["lat"], first["lon"], p["lat"], p["lon"]) > ACTIVE_MOVE_M for p in recent[1:]):
            return base
    return idle


# ---------------------------------------------------------------- silent tag
def check_silent(c):
    """One alert per silence: when a tag has not been seen for `silent_hours`."""
    s = db.get_settings(c)
    hours = _num(s, "silent_hours", 12)
    if hours <= 0:
        return
    now = int(time.time())
    places = db.list_places(c)
    for d in db.list_devices(c):
        last = d.get("last_ts")
        if not last or now - last < hours * 3600 or d.get("silent_alerted") == last:
            continue
        c.execute("UPDATE devices SET silent_alerted=? WHERE id=?", (last, d["id"]))
        lp = d.get("last") or {}
        where = ""
        if lp.get("lat") is not None:
            name = analysis.label_place(lp["lat"], lp["lon"], places)
            where = f", last near {name}" if name else ""
        when = datetime.datetime.fromtimestamp(last).strftime("%d %b %H:%M")
        events.emit(c, d["id"], None, "silent", now,
                    f"{d['name']} has not been seen for {_fmt_dur((now - last) / 60)} (last seen {when}{where})",
                    lp.get("lat"), lp.get("lon"))


# ---------------------------------------------------------------- daily summary
def _fmt_dur(minutes):
    h, m = divmod(int(round(minutes)), 60)
    return f"{h} h {m:02d} m" if h else f"{m} min"


def build_summary(c, day_start, day_end):
    """Plain-text summary of one day for every tag."""
    s = db.get_settings(c)
    places = db.list_places(c)
    lines = []
    for d in db.list_devices(c):
        if d.get("hidden"):
            continue
        pts = db.get_points(c, d["id"], day_start, day_end)
        geo = analysis.geo_points(pts)
        if not geo:
            lines.append(f"{d['name']}: not seen")
            continue
        stops = analysis.detect_stops(pts, _num(s, "stop_radius_m", 60), _num(s, "stop_min_minutes", 10))
        clean = analysis.clean_track(pts, stops, _num(s, "path_max_speed_kmh", 120),
                                     _num(s, "path_max_accuracy_m", 200), 150, _num(s, "path_gap_minutes", 30))
        km = analysis.path_distance(clean) / 1000
        time_at = {}
        for st in stops:
            name = analysis.label_place(st["lat"], st["lon"], places) or "unnamed place"
            time_at[name] = time_at.get(name, 0) + st["minutes"]
        top = sorted(time_at.items(), key=lambda kv: -kv[1])[:3]
        where = "; ".join(f"{n} {_fmt_dur(m)}" for n, m in top)
        lines.append(f"{d['name']}: {km:.1f} km, {len(stops)} stop{'s' if len(stops) != 1 else ''}"
                     + (f". {where}" if where else ""))
    return "\n".join(lines) or "No tags."


def daily_summary(c, force=False):
    """Send yesterday's summary once a day after `summary_hour` (local time of the board)."""
    s = db.get_settings(c)
    if not force and s.get("daily_summary", "1") != "1":
        return None
    now = datetime.datetime.now()
    today = now.date().isoformat()
    if not force and (now.hour < int(_num(s, "summary_hour", 8)) or db.get_status(c).get("summary_sent") == today):
        return None
    start = datetime.datetime.combine(now.date(), datetime.time()) - datetime.timedelta(days=1)
    text = build_summary(c, int(start.timestamp()), int(start.timestamp()) + 86400)
    label = start.strftime("%a %d %b")
    db.set_status(c, summary_sent=today)
    events.emit(c, "*", None, "summary", int(time.time()), f"{label}\n{text}")
    return text


# ---------------------------------------------------------------- place suggestions
def suggest_places(c, days=30, min_visits=3, limit=5):
    """Stops that repeat at the same spot (within 150 m) and are not inside a named place yet."""
    s = db.get_settings(c)
    since = int(time.time() - days * 86400)
    places = db.list_places(c)
    dismissed = set(filter(None, db.get_status(c).get("dismissed_places", "").split("|")))
    stops = []
    for d in db.list_devices(c):
        pts = db.get_points(c, d["id"], since)
        for st in analysis.detect_stops(pts, _num(s, "stop_radius_m", 60), _num(s, "stop_min_minutes", 10)):
            stops.append(st)
    clusters = []
    for st in sorted(stops, key=lambda x: -x["minutes"]):
        for cl in clusters:
            if analysis.haversine(cl["lat"], cl["lon"], st["lat"], st["lon"]) <= 150:
                cl["visits"] += 1
                cl["minutes"] += st["minutes"]
                cl["_pts"].append((st["lat"], st["lon"]))
                break
        else:
            clusters.append({"lat": st["lat"], "lon": st["lon"], "visits": 1, "minutes": st["minutes"],
                             "_pts": [(st["lat"], st["lon"])], "last": st["end"]})
    out = []
    for cl in clusters:
        lat = sum(p[0] for p in cl["_pts"]) / len(cl["_pts"])
        lon = sum(p[1] for p in cl["_pts"]) / len(cl["_pts"])
        key = f"{lat:.3f},{lon:.3f}"
        if cl["visits"] < min_visits or key in dismissed:
            continue
        if any(analysis.haversine(lat, lon, p["lat"], p["lon"]) <= p["radius_m"] + 50 for p in places):
            continue
        out.append({"lat": lat, "lon": lon, "visits": cl["visits"], "minutes": round(cl["minutes"]), "key": key})
    return sorted(out, key=lambda x: (-x["visits"], -x["minutes"]))[:limit]


def dismiss_place(c, key):
    cur = [k for k in db.get_status(c).get("dismissed_places", "").split("|") if k]
    if key not in cur:
        cur.append(key)
    db.set_status(c, dismissed_places="|".join(cur[-100:]))


# ---------------------------------------------------------------- insights
def stats(c, device_id, days=30):
    """Per-day distance / stops / reports for the last `days` days, plus the places
    where the tag spent most time. Days are local days of the board."""
    s = db.get_settings(c)
    places = db.list_places(c)
    today = datetime.datetime.combine(datetime.date.today(), datetime.time())
    first = today - datetime.timedelta(days=days - 1)
    pts_all = db.get_points(c, device_id, int(first.timestamp()))
    out, time_at = [], {}
    for i in range(days):
        start = first + datetime.timedelta(days=i)
        a, b = int(start.timestamp()), int((start + datetime.timedelta(days=1)).timestamp())
        pts = [p for p in pts_all if a <= p["ts"] < b]
        geo = analysis.geo_points(pts)
        km = stops_n = 0
        if geo:
            stops = analysis.detect_stops(pts, _num(s, "stop_radius_m", 60), _num(s, "stop_min_minutes", 10))
            clean = analysis.clean_track(pts, stops, _num(s, "path_max_speed_kmh", 120),
                                         _num(s, "path_max_accuracy_m", 200), 150, _num(s, "path_gap_minutes", 30))
            km = analysis.path_distance(clean) / 1000
            stops_n = len(stops)
            for st in stops:
                name = analysis.label_place(st["lat"], st["lon"], places) or "Unnamed places"
                time_at[name] = time_at.get(name, 0) + st["minutes"]
        out.append({"day": a, "km": round(km, 2), "stops": stops_n, "reports": len(geo)})
    week = sum(d["km"] for d in out[-7:])
    active = [d for d in out if d["reports"]]
    top = sorted(time_at.items(), key=lambda kv: -kv[1])[:5]
    return {"days": out, "total_km": round(sum(d["km"] for d in out), 1), "week_km": round(week, 1),
            "active_days": len(active), "avg_km": round(sum(d["km"] for d in active) / len(active), 1) if active else 0,
            "best": max(out, key=lambda d: d["km"]) if active else None,
            "places": [{"name": n, "minutes": round(m)} for n, m in top]}
