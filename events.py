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
    """Check geofences for the new points, store alerts, send notifications."""
    if not new_points:
        return []
    places = db.list_places(c)
    if not places:
        return []
    state = {r["place_id"]: bool(r["inside"]) for r in
             c.execute("SELECT place_id, inside FROM presence WHERE device_id=?", (device_id,))}
    events = analysis.geofence_events(new_points, places, state)
    for pid, inside in state.items():
        c.execute("INSERT OR REPLACE INTO presence(device_id, place_id, inside) VALUES (?,?,?)",
                  (device_id, pid, 1 if inside else 0))

    url = db.get_settings(c).get("notify_url", "")
    for place, event, ts in events:
        when = datetime.datetime.fromtimestamp(ts).strftime("%d %b %H:%M")
        verb = "arrived at" if event == "enter" else "left"
        msg = f"{device_name} {verb} {place['name']} ({when})"
        db.add_alert(c, device_id, place["id"], event, ts, msg)
        print(f"[alert] {msg}")
        if notify:
            send_notification(url, "TagTrail", msg)
    return events
