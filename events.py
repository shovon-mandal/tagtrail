"""
TagTrail - turn newly saved points into enter/exit alerts and push notifications.

Notification target (Settings > "Notification URL") can be:
  - an ntfy.sh topic, e.g. https://ntfy.sh/my-secret-tagtrail-topic
    (install the ntfy app on the phone and subscribe to the same topic)
  - any webhook that accepts a plain-text POST body
"""
import datetime
import urllib.request

import analysis
import db


PRIORITY = {"watch": "urgent", "silent": "high", "move": "high", "exit": "default", "enter": "default",
            "watchmove": "high", "summary": "low", "system": "high", "guard": "low"}
TAGS = {"watch": "rotating_light", "watchmove": "rotating_light", "silent": "zzz", "move": "warning",
        "enter": "house", "exit": "walking", "summary": "spiral_calendar", "system": "warning", "guard": "shield"}
URGENT = {"watch", "watchmove", "system"}      # never silenced by quiet hours


def in_hours(hour, start, end):
    """True if `hour` is inside [start, end), where the window may wrap past midnight."""
    start, end = int(start) % 24, int(end) % 24
    return start <= hour < end if start < end else (hour >= start or hour < end) if start != end else False


def quiet_now(settings):
    if settings.get("quiet_hours", "0") != "1":
        return False
    return in_hours(datetime.datetime.now().hour, settings.get("quiet_start", 23), settings.get("quiet_end", 7))


def send_notification(url, title, message, event=None, lat=None, lon=None, quiet=False):
    """POST to ntfy.sh (or any webhook). ntfy reads the headers: priority, emoji tag,
    and a tap action that opens the location in Google Maps."""
    if not url:
        return False
    headers = {"Title": title.encode("ascii", "ignore").decode() or "TagTrail",
               "Tags": TAGS.get(event, "round_pushpin"),
               "Priority": "min" if quiet and event not in URGENT else PRIORITY.get(event, "default")}
    if lat is not None and lon is not None:
        headers["Click"] = analysis.maps_link(lat, lon)
        headers["Actions"] = f"view, Open map, {analysis.maps_link(lat, lon)}"
    try:
        req = urllib.request.Request(url, data=message.encode("utf-8"), method="POST", headers=headers)
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except Exception as e:  # never let a notification failure stop the collector
        print(f"[notify] failed: {e}")
        return False


def handle_new_points(c, device_id, device_name, new_points, notify=True):
    """Check geofences and big movements for the new points, store alerts, send notifications."""
    if not new_points:
        return []
    settings = db.get_settings(c)
    url = settings.get("notify_url", "")
    found = []   # (place_id or None, event, ts, message, lat, lon)

    # 1. geofences: arrive / leave a named place
    places = db.list_places(c)
    if places:
        state = {r["place_id"]: bool(r["inside"]) for r in
                 c.execute("SELECT place_id, inside FROM presence WHERE device_id=?", (device_id,))}
        for place, event, ts in analysis.geofence_events(new_points, places, state):
            verb = "arrived at" if event == "enter" else "left"
            found.append((place["id"], event, ts, f"{device_name} {verb} {place['name']}", place["lat"], place["lon"]))
        for pid, inside in state.items():
            c.execute("INSERT OR REPLACE INTO presence(device_id, place_id, inside) VALUES (?,?,?)",
                      (device_id, pid, 1 if inside else 0))

    # 2. anti-theft: the tag moved far from where it was before
    try:
        limit = float(settings.get("move_alert_m", "0") or 0)
    except ValueError:
        limit = 0
    geo = sorted(analysis.geo_points(new_points), key=lambda p: p["ts"])
    if limit > 0 and geo:
        prev = c.execute("SELECT lat, lon, ts FROM points WHERE device_id=? AND ts<? AND lat IS NOT NULL "
                         "ORDER BY ts DESC LIMIT 1", (device_id, geo[0]["ts"])).fetchone()
        if prev:
            far = max(geo, key=lambda p: analysis.haversine(prev["lat"], prev["lon"], p["lat"], p["lon"]))
            dist = analysis.haversine(prev["lat"], prev["lon"], far["lat"], far["lon"])
            last_key = f"move_alert_{device_id}"
            last_sent = int(db.get_status(c).get(last_key, "0") or 0)
            if dist >= limit and far["ts"] - last_sent > 30 * 60:     # at most one alert per 30 minutes
                where = analysis.label_place(far["lat"], far["lon"], places) or f"{far['lat']:.5f}, {far['lon']:.5f}"
                found.append((None, "move", far["ts"], f"{device_name} moved {round(dist)} m (now near {where})",
                              far["lat"], far["lon"]))
                db.set_status(c, **{last_key: far["ts"]})

    # 3. Watch mode: the tag was parked and is now somewhere else
    found += watch_events(c, device_id, device_name, geo, places)

    for place_id, event, ts, text, lat, lon in found:
        emit(c, device_id, place_id, event, ts, text, lat, lon, url if notify else "")
    return found


def emit(c, device_id, place_id, event, ts, text, lat=None, lon=None, url=None):
    """Store one alert and push it to the phone."""
    msg = text if event == "summary" else f"{text} ({datetime.datetime.fromtimestamp(ts).strftime('%d %b %H:%M')})"
    db.add_alert(c, device_id, place_id, event, ts, msg, lat, lon)
    print(f"[alert] {msg}")
    settings = db.get_settings(c)
    if url is None:
        url = settings.get("notify_url", "")
    if url:
        title = {"watch": "Moved while parked!", "watchmove": "Still moving", "silent": "Tag is silent",
                 "summary": "Yesterday", "system": "TagTrail needs attention", "guard": "Night guard"}.get(event, "TagTrail")
        send_notification(url, title, msg, event, lat, lon, quiet=quiet_now(settings))


def watch_events(c, device_id, device_name, geo, places):
    """Watch mode. First report outside the parked area -> urgent alert. While it keeps
    moving, send a position update at most every 2 minutes so the owner can follow it."""
    d = db.get_device(c, device_id)
    if not d or not d.get("watch_on") or not geo:
        return []
    if d.get("watch_lat") is None:
        # armed while the last known spot was old: the first fresh report becomes the parked spot
        fresh = [p for p in geo if p["ts"] >= (d.get("watch_since") or 0) - 120]
        if fresh:
            est = analysis.best_estimate(fresh)
            c.execute("UPDATE devices SET watch_lat=?, watch_lon=? WHERE id=?", (est["lat"], est["lon"], device_id))
            print(f"[watch] {device_name}: parked spot set from a fresh report")
        return []
    radius = d.get("watch_radius") or 150
    out = []
    # a report is the finder phone's position; give it the benefit of its own accuracy (max 100 m)
    away = [p for p in geo if p["ts"] >= (d.get("watch_since") or 0) and
            analysis.haversine(d["watch_lat"], d["watch_lon"], p["lat"], p["lon"]) - min(p.get("accuracy") or 0, 100) > radius]
    if not away:
        return []
    p = away[-1]
    dist = round(analysis.haversine(d["watch_lat"], d["watch_lon"], p["lat"], p["lon"]))
    where = analysis.label_place(p["lat"], p["lon"], places)
    near = f", now near {where}" if where else ""
    if not d.get("watch_alerted"):
        c.execute("UPDATE devices SET watch_alerted=1 WHERE id=?", (device_id,))
        out.append((None, "watch", p["ts"], f"{device_name} moved {dist} m from where it was parked{near}", p["lat"], p["lon"]))
    else:
        key = f"watch_update_{device_id}"
        if p["ts"] - int(db.get_status(c).get(key, "0") or 0) >= 120:
            db.set_status(c, **{key: p["ts"]})
            out.append((None, "watchmove", p["ts"], f"{device_name} is now {dist} m from where it was parked{near}", p["lat"], p["lon"]))
    return out
