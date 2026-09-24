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


def send_notification(url, title, message):
    if not url:
        return False
    try:
        req = urllib.request.Request(url, data=message.encode("utf-8"), method="POST",
                                     headers={"Title": title, "Tags": "round_pushpin"})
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
    found = []   # (place_id or None, event, ts, message)

    # 1. geofences: arrive / leave a named place
    places = db.list_places(c)
    if places:
        state = {r["place_id"]: bool(r["inside"]) for r in
                 c.execute("SELECT place_id, inside FROM presence WHERE device_id=?", (device_id,))}
        for place, event, ts in analysis.geofence_events(new_points, places, state):
            verb = "arrived at" if event == "enter" else "left"
            found.append((place["id"], event, ts, f"{device_name} {verb} {place['name']}"))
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
                found.append((None, "move", far["ts"], f"{device_name} moved {round(dist)} m (now near {where})"))
                db.set_status(c, **{last_key: far["ts"]})

    for place_id, event, ts, text in found:
        when = datetime.datetime.fromtimestamp(ts).strftime("%d %b %H:%M")
        msg = f"{text} ({when})"
        db.add_alert(c, device_id, place_id, event, ts, msg)
        print(f"[alert] {msg}")
        if notify:
            send_notification(url, "TagTrail", msg)
    return found
