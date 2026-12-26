"""
TagTrail - turn newly saved points into enter/exit alerts and push notifications.

Notification target (Settings > "Notification URL") can be:
  - an ntfy.sh topic, e.g. https://ntfy.sh/my-secret-tagtrail-topic
    (install the ntfy app on the phone and subscribe to the same topic)
  - any webhook that accepts a plain-text POST body
"""
import datetime
import json
import time
import urllib.request

import analysis
import db


PRIORITY = {"watch": "urgent", "silent": "high", "move": "high", "exit": "default", "enter": "default",
            "watchmove": "high", "summary": "low", "weekly": "low", "panic": "urgent", "system": "high", "guard": "low",
            "ignition": "high", "ignoff": "default", "lowvolt": "high", "voltok": "low",
            "alarm": "urgent", "alarminfo": "default", "speed": "high", "backup": "urgent",
            "parkmove": "urgent", "parkmovelow": "low", "offline": "urgent", "offlinelow": "high", "online": "low",
            "tripstart": "high", "tripend": "default", "away": "urgent", "unusual": "urgent", "care": "default",
            "theftmode": "urgent", "knock": "low", "sysinfo": "low", "fuel": "default", "celllow": "high", "parkmine": "low"}
TAGS = {"watch": "rotating_light", "watchmove": "rotating_light", "silent": "zzz", "move": "warning",
        "enter": "house", "exit": "walking", "summary": "spiral_calendar", "weekly": "bar_chart", "panic": "sos",
        "system": "warning", "guard": "shield",
        "ignition": "key", "ignoff": "stop_button", "lowvolt": "low_battery", "voltok": "battery",
        "alarm": "rotating_light", "alarminfo": "warning", "speed": "racing_car", "backup": "mag",
        "parkmove": "rotating_light", "parkmovelow": "warning", "offline": "rotating_light", "offlinelow": "warning",
        "online": "white_check_mark", "tripstart": "motor_scooter", "tripend": "round_pushpin", "away": "rotating_light",
        "unusual": "rotating_light", "care": "wrench", "theftmode": "rotating_light",
        "knock": "warning", "sysinfo": "information_source", "fuel": "fuelpump", "celllow": "low_battery", "parkmine": "walking"}
URGENT = {"watch", "watchmove", "alarm", "ignition", "backup", "parkmove", "offline", "away", "unusual", "theftmode"}   # never silenced by quiet hours


# Phone alerts per device and per kind (Me > Notifications). Out of the box only the
# security alerts ring the phone; everything else is kept quietly in the Alerts tab until
# the owner switches it on. A switched-off alert is still stored and listed in Alerts.
GROUPS = {
    # on by default: the theft signals
    "theft": ("parkmove", "parkmovelow", "watch", "watchmove", "move"),   # moved while parked
    "engine": ("ignition",),                                             # engine started (it was parked)
    "away": ("away",),                                                   # riding without the owner's phone
    "unusual": ("unusual",),                                             # ridden at an hour it never is
    # also on by default: needed for safety
    "alarm": ("alarm", "backup"),
    "offline": ("offline", "celllow"),                                   # gone silent, or about to: its own battery is nearly empty
    "care": ("care",),                                                   # service due, papers expiring (Garage)
    "fuel": ("fuel",),                                                   # reserve is near / reached (Garage)
    # everything else - off by default, one switch each (Monitor > bell, or Me > Notifications)
    "knock": ("knock", "parkmine"),                                      # one knock, bike did not move; or the owner moved it
    "sysinfo": ("sysinfo",),                                             # short outages, "working again"
    "tripstart": ("tripstart",),
    "tripend": ("tripend",),
    "engineoff": ("ignoff",),
    "places": ("enter", "exit"),
    "speed": ("speed",),
    "battery": ("lowvolt", "voltok", "alarminfo"),
    "online": ("offlinelow", "online"),
    "silent": ("silent",),
    "guard": ("guard",),
    "reports": ("summary", "weekly"),
    "system": ("system",),                                               # on by default
}
DEFAULT_ON = {"theft", "engine", "away", "unusual", "alarm", "offline", "system", "care", "fuel"}
# "Theft sound" in Settings (off by default) gives only these a sound: the bike moved from where it
# was parked, was started, or rides away from the phone. Everything else always only vibrates.
THEFT_SOUND = {"watch", "watchmove", "parkmove", "move", "ignition", "away", "unusual"}
GROUP_OF = {ev: g for g, evs in GROUPS.items() for ev in evs}
NEVER_MUTED = {"panic"}                    # you pressed it yourself


def notify_prefs(settings):
    """{device_id or "*": {group: True/False}} - only the switches the owner changed."""
    try:
        p = json.loads(settings.get("notify_prefs") or "{}") or {}
    except ValueError:
        p = {}
    try:                                   # the first version stored only what was muted
        for dev, groups in (json.loads(settings.get("notify_mute") or "{}") or {}).items():
            for g in groups:
                p.setdefault(dev, {}).setdefault(g, False)
    except ValueError:
        pass
    return p


def group_on(settings, device_id, group, prefs=None):
    prefs = notify_prefs(settings) if prefs is None else prefs
    for key in (device_id or "*", "*"):
        v = (prefs.get(key) or {}).get(group)
        if v is not None:
            return bool(v)
    return group in DEFAULT_ON


def muted(settings, device_id, event):
    """True when this kind of alert should not ring the phone for this device."""
    if event in NEVER_MUTED:
        return False
    g = GROUP_OF.get(event)
    return bool(g) and not group_on(settings, device_id, g)


# Theft mode (one tap when the bike is stolen): every movement / engine / tracker alert reaches
# the phone, even kinds that are switched off. It ends by itself after its time.
THEFT_KINDS = {"watch", "watchmove", "parkmove", "parkmovelow", "move", "ignition", "ignoff", "away", "unusual",
              "alarm", "backup", "offline", "offlinelow", "online", "tripstart", "tripend", "speed", "theftmode"}


# News that is only worth a ring while it is news. The tracker (or a passing phone) can hand over
# an event long after it happened; older than this it goes to the Alerts tab without a notification.
STALE_AFTER_S = {"ignition": 1800, "ignoff": 1800, "parkmove": 1800, "parkmovelow": 1800, "unusual": 1800,
                 "speed": 1800, "alarm": 3600, "alarminfo": 1800, "knock": 900, "tripstart": 1800, "tripend": 1800,
                 "away": 1800, "enter": 7200, "exit": 7200, "move": 7200}


def too_old(event, ts):
    return time.time() - ts > STALE_AFTER_S.get(event, float("inf"))


def theft_mode_on(settings):
    try:
        t = json.loads(settings.get("theft_mode") or "{}") or {}
    except ValueError:
        return False
    return bool(t) and (t.get("until") or 0) > time.time()


def silent_kind(settings, event):
    """True when this alert only vibrates: every kind, except the theft ones once the owner has
    switched on Theft sound."""
    return settings.get("theft_sound", "0") != "1" or event not in THEFT_SOUND


def in_hours(hour, start, end):
    """True if `hour` is inside [start, end), where the window may wrap past midnight."""
    start, end = int(start) % 24, int(end) % 24
    return start <= hour < end if start < end else (hour >= start or hour < end) if start != end else False


def quiet_now(settings):
    if settings.get("quiet_hours", "0") != "1":
        return False
    return in_hours(datetime.datetime.now().hour, settings.get("quiet_start", 23), settings.get("quiet_end", 7))


def deliver(settings, title, message, event=None, lat=None, lon=None, quiet=False, url=None, calm=False):
    """Push one alert (calm: without a sound, whatever its kind). First the main address (TagTrail's own ntfy on the board, or ntfy.sh),
    then - only if that fails - the backup address, so an alert is never lost because one
    server is down or over its limit. Returns which one took it: "main", "backup" or ""."""
    main = url or settings.get("notify_url", "")
    token = settings.get("notify_token", "") if main == settings.get("notify_url", "") else ""
    global MAIN_FAIL
    silent = calm or silent_kind(settings, event)
    if main and send_notification(main, title, message, event, lat, lon, quiet, token=token, silent=silent):
        MAIN_FAIL = None
        return "main"
    MAIN_FAIL = LAST_FAIL                  # why the main one failed (the backup's success resets LAST_FAIL)
    backup = settings.get("notify_url2", "")
    if backup and backup != main and settings.get("notify_backup", "1") == "1":
        if send_notification(backup, title, message, event, lat, lon, quiet,
                             token=settings.get("notify_token2", ""), silent=silent):
            return "backup"
    return ""


def priority_for(event, quiet, silent=False):
    """ntfy priority. An alert without a sound comes as 'low' and tagged tt_vibrate, so the TagTrail
    app vibrates for it. 'urgent', ntfy's repeating alarm, is never used: a theft alert with its
    sound on is 'high', the normal tone on top of the screen."""
    if quiet and event not in URGENT:
        return "min"
    if silent:
        return "low"
    p = PRIORITY.get(event, "default")
    return "high" if p == "urgent" else p


ASK_PHONE = {"ignition", "unusual", "parkmove"}      # started, or moved while parked: is the owner's phone with the bike?


def send_notification(url, title, message, event=None, lat=None, lon=None, quiet=False, token="", silent=False):
    """POST to ntfy.sh (or any webhook). ntfy reads the headers: priority, emoji tag,
    and a tap action that opens the location in Google Maps."""
    if not url:
        return False
    def ascii_header(s):   # ntfy headers must be ASCII; a stray non-ASCII char gives 400
        return str(s).encode("ascii", "ignore").decode()
    headers = {"Title": ascii_header(title) or "TagTrail",
               # tt_urgent: the app pops it up on the screen and vibrates longer, still without a sound
               # tt_where: the app answers with this phone's position (Whereabouts.java), for "Riding without you"
               # tt_vibrate: the TagTrail app shows it on its "vibrate, no sound" channel (other apps: just silent)
               "Tags": TAGS.get(event, "round_pushpin") + (",tt_vibrate" if silent and not (quiet and event not in URGENT) else "")
                       + (",tt_urgent" if event in URGENT or event in NEVER_MUTED else "")
                       + (",tt_where" if event in ASK_PHONE else ""),
               "Priority": priority_for(event, quiet, silent)}
    # Tapping the notification opens TagTrail itself at its Alerts page (the phone app catches
    # the tagtrail:// deep link; on anything else it harmlessly does nothing). Google Maps is a
    # separate "Open map" button, so a tap never jumps straight to the map.
    headers["Click"] = "tagtrail://alerts"
    if token:                              # a self-hosted ntfy with logins: TagTrail's access token
        headers["Authorization"] = f"Bearer {token}"
    if lat is not None and lon is not None:
        link = ascii_header(analysis.maps_link(lat, lon))   # comma already %2C-encoded in maps_link
        headers["Actions"] = f"view, Open map, {link}"
    global LAST_FAIL
    try:
        req = urllib.request.Request(url, data=message.encode("utf-8"), method="POST", headers=headers)
        urllib.request.urlopen(req, timeout=10).read()
        LAST_FAIL = None
        return True
    except Exception as e:  # never let a notification failure stop the collector
        code = getattr(e, "code", None)
        # ntfy.sh free: about 250 messages a day and short bursts; 429 = over the limit
        LAST_FAIL = {"ts": int(datetime.datetime.now().timestamp()), "code": code,
                     "why": "ntfy daily or burst limit reached" if code == 429 else str(e)[:120]}
        print(f"[notify] failed: {e}")
        return False


LAST_FAIL = None
MAIN_FAIL = None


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
        for place, event, ts in analysis.geofence_events(
                [p for p in new_points if (p.get("extra") or {}).get("valid") is not False], places, state):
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
    # a mobile-tower guess (valid=false) can be hundreds of metres off: never proof of movement
    geo = sorted((p for p in analysis.geo_points(new_points) if (p.get("extra") or {}).get("valid") is not False),
                 key=lambda p: p["ts"])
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

    # 4. GPS trackers only: the ignition was turned on or off, and a weak vehicle battery
    found += ignition_events(c, device_id, device_name, new_points, settings, places)
    found += voltage_events(c, device_id, device_name, new_points, settings)
    found += alarm_events(c, device_id, device_name, new_points, settings)
    found += speed_events(c, device_id, device_name, new_points, settings)
    found += backup_events(c, device_id, device_name, geo, settings, places)
    found += trip_events(c, device_id, device_name, new_points, settings, places)
    found += started_without_owner(c, device_id, device_name, settings, places)
    found += away_events(c, device_id, device_name, new_points, settings, places)

    for place_id, event, ts, text, lat, lon in found:
        emit(c, device_id, place_id, event, ts, text, lat, lon, url if notify else "")
    return found


def _where(c, lat, lon, places):
    """A named place if the spot is inside one, else the street address, else coordinates."""
    name = analysis.label_place(lat, lon, places)
    if name:
        return name
    try:
        import address
        a = address.lookup_with(c, lat, lon)
        if a:
            return a
    except Exception:
        pass
    return f"{lat:.5f}, {lon:.5f}"


def trip_events(c, device_id, device_name, new_points, settings, places):
    """Location change of a GPS tracker: one alert when the bike leaves the spot it stood
    at (moved more than trip_alert_m), and one when it stands still somewhere new for
    5 minutes. Only real GPS fixes count, so a jumpy tower guess never sets it off."""
    if not device_id.startswith("gps:") or settings.get("trip_alert", "1") != "1":
        return []
    try:
        far_m = max(50.0, float(settings.get("trip_alert_m") or 200))
    except ValueError:
        far_m = 200.0
    pts = [p for p in _gps_points(new_points)
           if p.get("lat") is not None and p["extra"].get("valid") is not False and p["extra"].get("src") != "where-old"]
    if not pts:
        return []
    key = f"trip_{device_id}"
    try:
        st = json.loads(db.get_status(c).get(key) or "{}")
    except ValueError:
        st = {}
    out = []
    for p in pts:
        if not st.get("rest"):                       # first fix ever: this is where it stands
            st = {"rest": [p["lat"], p["lon"], p["ts"]], "moving": False}
            continue
        r = st["rest"]
        if not st.get("moving"):
            if analysis.haversine(r[0], r[1], p["lat"], p["lon"]) > far_m:
                st.update(moving=True, cand=None, left=p["ts"])
                out.append((None, "tripstart", p["ts"], f"{device_name} left {_where(c, r[0], r[1], places)} - on the move",
                            p["lat"], p["lon"]))
            continue
        cand = st.get("cand")
        if not cand or analysis.haversine(cand[0], cand[1], p["lat"], p["lon"]) > 60 or (p.get("speed") or 0) > 5:
            st["cand"] = [p["lat"], p["lon"], p["ts"]]
        elif p["ts"] - cand[2] >= 300:               # still for 5 minutes: it has arrived
            gone = analysis.haversine(r[0], r[1], cand[0], cand[1])
            mins = round((cand[2] - (st.get("left") or cand[2])) / 60)
            out.append((None, "tripend", cand[2],
                        f"{device_name} stopped at {_where(c, cand[0], cand[1], places)}"
                        f" ({gone / 1000:.1f} km from where it was{f', {mins} min ride' if mins > 0 else ''})",
                        cand[0], cand[1]))
            st = {"rest": cand, "moving": False}
    db.set_status(c, **{key: json.dumps(st)})
    return out[-2:]                                  # a burst of backfilled history is not news


def owner_position(c, settings):
    """Where the owner's phone is: the TagTrail app's own GPS (sent while the app is open) or the
    Find Hub report of the device marked 'This is my phone'. Newest wins. None if neither."""
    best = None
    try:
        me = json.loads(db.get_status(c).get("me_loc") or "null")
        if me and me.get("lat") is not None:
            best = {"lat": me["lat"], "lon": me["lon"], "ts": me["ts"], "acc": me.get("acc") or 50, "src": "app"}
    except ValueError:
        pass
    phone = settings.get("my_phone")
    if phone:
        r = c.execute("SELECT ts, lat, lon, accuracy FROM points WHERE device_id=? AND lat IS NOT NULL ORDER BY ts DESC LIMIT 1",
                      (phone,)).fetchone()
        if r and (not best or r["ts"] > best["ts"]):
            best = {"lat": r["lat"], "lon": r["lon"], "ts": r["ts"], "acc": r["accuracy"] or 50, "src": "findhub"}
    return best


def owner_is_at(c, settings, lat, lon):
    """The owner's phone was right here in the last 10 minutes: it is the owner starting the bike."""
    me = owner_position(c, settings) if lat is not None and lon is not None else None
    return bool(me) and time.time() - me["ts"] < 600 and me["acc"] <= 100 \
        and analysis.haversine(me["lat"], me["lon"], lat, lon) <= 100 + me["acc"]


def engine_started_at(c, device_id):
    """When the engine that runs now was started (the time of its alert, which is stored even when that
    kind is switched off), or None when it is off."""
    if db.get_status(c).get(f"ign_{device_id}") != "1":
        return None
    r = c.execute("SELECT MAX(ts) FROM alerts WHERE device_id=? AND event IN ('ignition','unusual')", (device_id,)).fetchone()
    return r[0]


def told_away(c, device_id):
    """The owner already knows that this engine start was not theirs."""
    start = engine_started_at(c, device_id)
    return bool(start) and int(db.get_status(c).get(f"away_at_{device_id}") or 0) >= start


START_WINDOW_S = 900      # an engine start is compared with the phone for this long; later away_events does it
CITY_MPS = 17             # 60 km/h: how far the bike may have gone between its position and the phone's


def started_without_owner(c, device_id, device_name, settings, places):
    """Possible theft, known within a minute: the engine was just started and the owner's phone is far
    from the bike. The app sends its position by itself when an engine alert reaches it (see
    send_notification, tt_where). Needs a real fix of the bike and a phone position, both from
    after the start and at most 2 minutes apart."""
    if not device_id.startswith("gps:") or settings.get("away_alert", "1") != "1":
        return []
    start = engine_started_at(c, device_id)
    if not start or time.time() - start > START_WINDOW_S or told_away(c, device_id):
        return []
    me = owner_position(c, settings)
    if not me or me["ts"] < start - 60 or me["acc"] > 300:
        return []
    bike = None
    for r in c.execute("SELECT ts, lat, lon, extra FROM points WHERE device_id=? AND lat IS NOT NULL AND ts BETWEEN ? AND ? "
                       "ORDER BY ABS(ts - ?)", (device_id, max(start - 60, me["ts"] - 120), me["ts"] + 120, me["ts"])):
        if '"valid":false' not in (r["extra"] or "").replace(" ", ""):      # a mobile-tower guess proves nothing
            bike = r
            break
    if not bike:
        return []
    try:
        far_m = max(150.0, float(settings.get("away_m") or 500))
    except ValueError:
        far_m = 500.0
    apart = analysis.haversine(me["lat"], me["lon"], bike["lat"], bike["lon"])
    if apart - me["acc"] - abs(bike["ts"] - me["ts"]) * CITY_MPS <= far_m:
        return []
    db.set_status(c, **{f"away_at_{device_id}": int(time.time())})
    return [(None, "away", int(time.time()),
             f"Possible theft: {device_name} was started but your phone is {apart / 1000:.1f} km away"
             f" (near {_where(c, bike['lat'], bike['lon'], places)})", bike["lat"], bike["lon"])]


PHONE_TRACK = 12          # so many of the phone's newest positions are kept, for moved_by_owner


def _phone_track(c):
    try:
        return json.loads(db.get_status(c).get("me_track") or "[]")
    except ValueError:
        return []


def moved_by_owner(c, device_id, lat, lon):
    """True only when it is certain that the owner is pushing the parked bike: since the key was turned
    off the phone was beside the bike at two different places, the last time just now, so the two moved
    together. A phone that lies still, is somewhere else, is only roughly located or says nothing proves
    nothing, and neither does standing where the bike passes: the alert then comes as always."""
    parked = tracker_state(c, device_id).get("acc_since")
    if not parked or lat is None or lon is None:
        return False
    now, beside = time.time(), []
    for p in _phone_track(c):
        if p["acc"] > 40 or p["ts"] < parked + 60 or now - p["ts"] > 900:
            continue
        for b in c.execute("SELECT lat, lon, extra FROM points WHERE device_id=? AND lat IS NOT NULL AND ts BETWEEN ? AND ? "
                           "ORDER BY ABS(ts - ?)", (device_id, p["ts"] - 45, p["ts"] + 45, p["ts"])):
            if '"valid":false' in (b["extra"] or "").replace(" ", ""):       # a mobile-tower guess
                continue
            if analysis.haversine(p["lat"], p["lon"], b["lat"], b["lon"]) <= 60 + p["acc"]:
                beside.append((p, b))
            break
    if len(beside) < 2:
        return False
    p, b = beside[-1]
    age = now - p["ts"]
    if age > 180 or analysis.haversine(p["lat"], p["lon"], lat, lon) > 60 + p["acc"] + age * 1.5:
        return False
    return any(analysis.haversine(q["lat"], q["lon"], p["lat"], p["lon"]) >= 60 + q["acc"] + p["acc"]
               and analysis.haversine(a["lat"], a["lon"], b["lat"], b["lon"]) >= 60 for q, a in beside[:-1])


def phone_located(c):
    """The owner's phone just sent where it is: was a bike started without it?"""
    try:
        me = json.loads(db.get_status(c).get("me_loc") or "null")
    except ValueError:
        me = None
    if me:
        db.set_status(c, me_track=json.dumps((_phone_track(c) + [me])[-PHONE_TRACK:]))
    settings, places = db.get_settings(c), db.list_places(c)
    for d in c.execute("SELECT id, name FROM devices WHERE source='gps' AND removed=0 AND archived=0").fetchall():
        for _, event, ts, text, lat, lon in started_without_owner(c, d["id"], d["name"], settings, places):
            emit(c, d["id"], None, event, ts, text, lat, lon)


def away_events(c, device_id, device_name, new_points, settings, places):
    """Possible theft: the bike is riding (real GPS fix, 8 km/h or more) and the owner's phone,
    located AFTER the ride started, is further than away_m from it. Once per ride. No phone
    position from this ride = no guess (a stale phone fix would cry wolf on every normal ride)."""
    if not device_id.startswith("gps:") or settings.get("away_alert", "1") != "1":
        return []
    pts = [p for p in _gps_points(new_points) if p.get("lat") is not None and p["extra"].get("valid") is not False]
    if not pts:
        return []
    try:
        far_m = max(150.0, float(settings.get("away_m") or 500))
    except ValueError:
        far_m = 500.0
    key = f"away_{device_id}"
    try:
        st = json.loads(db.get_status(c).get(key) or "{}")
    except ValueError:
        st = {}
    out = []
    for p in pts:
        moving = (p.get("speed") or 0) >= 8
        if not moving:
            if st.get("ride") and p["ts"] - st.get("last_move", 0) > 300:
                st = {}                                   # parked 5 min: the ride is over
            continue
        if not st.get("ride"):
            st = {"ride": p["ts"], "last_move": p["ts"], "told": False}
        st["last_move"] = p["ts"]
        if st.get("told") or told_away(c, device_id):
            continue
        me = owner_position(c, settings)
        if not me or me["ts"] < st["ride"] - 120 or abs(p["ts"] - me["ts"]) > 900:
            continue                                      # no fresh phone position for this ride
        if me["acc"] > 300:
            continue                                      # a rough tower/WiFi guess of the phone proves nothing
        # compare like with like: where the BIKE was at the moment the phone was located
        # (riding at 40 km/h the bike moves 700 m a minute - a phone on it would look "away")
        bk = c.execute("SELECT ts, lat, lon, speed FROM points WHERE device_id=? AND lat IS NOT NULL AND ts BETWEEN ? AND ? "
                       "ORDER BY ABS(ts - ?) LIMIT 1", (device_id, me["ts"] - 90, me["ts"] + 90, me["ts"])).fetchone()
        if not bk or (bk["speed"] or 0) < 8:
            continue                                      # bike not riding at that moment: nothing to compare
        lag_m = abs(bk["ts"] - me["ts"]) * (bk["speed"] or 0) / 3.6
        gap = analysis.haversine(me["lat"], me["lon"], bk["lat"], bk["lon"]) - min(me["acc"], 300) - lag_m
        if gap > far_m:
            st["told"] = True
            db.set_status(c, **{f"away_at_{device_id}": int(time.time())})
            out.append((None, "away", p["ts"],
                        f"Possible theft: {device_name} is moving at {round(p.get('speed') or 0)} km/h but your phone is "
                        f"{analysis.haversine(me['lat'], me['lon'], bk['lat'], bk['lon']) / 1000:.1f} km away"
                        f" (near {_where(c, p['lat'], p['lon'], places)})", p["lat"], p["lon"]))
    db.set_status(c, **{key: json.dumps(st)})
    return out


WHERE_EVENTS = {"ignition", "ignoff", "alarm", "backup", "watch", "speed", "lowvolt", "parkmove", "parkmovelow", "offline", "knock"}


def emit(c, device_id, place_id, event, ts, text, lat=None, lon=None, url=None):
    """Store one alert and push it to the phone."""
    # say where, for the alerts you act on: a named place if there is one, else the street
    if event in WHERE_EVENTS and lat is not None and " at " not in text and " near " not in text:
        where = analysis.label_place(lat, lon, db.list_places(c))
        if not where:
            try:
                import address
                where = address.lookup_with(c, lat, lon)
            except Exception:
                where = ""
        if where:
            text = f"{text} at {where}"
    msg = text if event in ("summary", "weekly") else f"{text} ({analysis.ampm(ts)})"
    # which kind of tracker saw it: a live GPS fix, or a Bluetooth tag a passing phone happened to see
    # ("*" = about TagTrail itself or every device: no label)
    kind = "GPS" if (device_id or "").startswith("gps:") else "TAG" if device_id and device_id != "*" else ""
    if kind and not msg.startswith(("GPS ", "TAG ")):
        msg = f"{kind} \u00b7 {msg}"
    settings = db.get_settings(c)
    # this device's phone alerts switched off, or this kind muted for it: Alerts tab only, and not
    # counted in the red badge either. (Panic always reaches the phone.)
    hush = event not in NEVER_MUTED and not (theft_mode_on(settings) and event in THEFT_KINDS) \
        and (not db.device_notifies(c, device_id) or muted(settings, device_id, event))
    alert_id = db.add_alert(c, device_id, place_id, event, ts, msg, lat, lon, seen=1 if hush else 0)
    print(f"[alert] {msg}")
    if url is None:
        url = settings.get("notify_url", "")
    if hush:
        url = ""
    if url and too_old(event, ts) and not theft_mode_on(settings):
        url = ""
    if url:
        title = {"watch": "Moved while parked!", "watchmove": "Still moving", "silent": "Tag is silent",
                 "summary": "Yesterday", "weekly": "Your week", "panic": "PANIC - bike", "system": "TagTrail needs attention", "guard": "Night guard",
                 "ignition": "Engine started", "ignoff": "Engine off",
                 "lowvolt": "Battery low", "voltok": "Battery recovered",
                 "alarm": "Tracker alarm!", "alarminfo": "Tracker", "speed": "Speeding",
                 "backup": "GPS silent - tag found the bike",
                 "parkmove": "Moving while parked!", "parkmovelow": "Moved while parked",
                 "offline": "Tracker went silent!", "offlinelow": "Tracker offline", "online": "Tracker back online",
                 "unusual": "Ridden at an unusual hour!", "care": "Bike care", "theftmode": "Theft mode",
                 "knock": "Knock on the bike", "sysinfo": "TagTrail", "fuel": "Refuel",
                 "celllow": "Tracker battery nearly empty", "parkmine": "You moved the bike"}.get(event, "TagTrail")
        if kind:
            title = f"{title} ({kind})"
        via = deliver(settings, title, msg, event, lat, lon, quiet=quiet_now(settings), url=url,
                      calm=event == "ignition" and owner_is_at(c, settings, lat, lon))
        if via:
            db.set_alert_pushed(c, alert_id)
            db.set_status(c, notify_ok=int(ts), notify_via=via)
            if via == "backup" and MAIN_FAIL:      # the main one failed: show why on the System tab
                db.set_status(c, notify_fail=json.dumps(MAIN_FAIL))
        elif LAST_FAIL:
            db.set_status(c, notify_fail=json.dumps(LAST_FAIL))


def _gps_points(points):
    """Only the points that carry a GPS tracker's extras, oldest first."""
    return sorted((p for p in points if isinstance(p.get("extra"), dict)), key=lambda p: p["ts"])


def ignition_events(c, device_id, device_name, new_points, settings, places):
    """The ignition (ACC) wire tells you the engine was started. On a parked bike that is
    the earliest sign of a theft - earlier than any movement - so it is worth its own alert."""
    if settings.get("ignition_alert", "1") != "1":
        return []
    pts = [p for p in _gps_points(new_points) if p["extra"].get("ignition") is not None]
    if not pts:
        return []
    # A tracker that answers STATUS# has one true engine state: that answer. The ignition flag in
    # its position packets is unreliable on many GT06 clones, and two sources that disagree
    # would announce "engine started" / "engine off" over and over on a parked bike. So here the
    # flag only prompts a STATUS# question; state_events() raises the alert from the reply.
    known = tracker_state(c, device_id).get("acc")
    if known is not None:
        if bool(pts[-1]["extra"].get("ignition")) != known and time.time() - pts[-1]["ts"] < 600:
            import gps
            gps.ask_status_soon(c, device_id)
        return []
    key = f"ign_{device_id}"
    prev = db.get_status(c).get(key)
    out, state = [], (prev == "1") if prev in ("0", "1") else None
    for p in pts:
        now_on = bool(p["extra"].get("ignition"))
        if state is None:                 # first ever reading: remember it, do not alert
            state = now_on
            continue
        if now_on == state:
            continue
        state = now_on
        where = analysis.label_place(p["lat"], p["lon"], places) if p.get("lat") is not None else None
        near = f" at {where}" if where else ""
        text = (f"{device_name}: engine started{near}" if now_on
                else f"{device_name}: engine switched off{near}")
        out.append((None, "ignition" if now_on else "ignoff", p["ts"], text, p.get("lat"), p.get("lon")))
    db.set_status(c, **{key: "1" if state else "0"})
    # One change at a time is the interesting one; a burst of backfilled history is not.
    out = out[-2:]
    for ev in list(out):
        if ev[1] == "ignition" and time.time() - ev[2] < 1800:
            why = unusual_hour(c, device_id, ev[2], settings)
            if why:
                out.remove(ev)            # one engine start is one alert
                out.append((None, "unusual", ev[2], f"{device_name}: engine started at {analysis.ampm(ev[2], date=False)} - {why}",
                            ev[4], ev[5]))
    return out


def ride_starts(c, device_id, days=60):
    """Unix times the engine was switched on during the last `days` days (from the ACC wire)."""
    since = int(time.time() - days * 86400)
    starts, prev = [], None
    for r in c.execute("SELECT ts, extra FROM points WHERE device_id=? AND ts>=? AND extra LIKE '%ignition%' ORDER BY ts",
                       (device_id, since)):
        try:
            on = bool(json.loads(r["extra"]).get("ignition"))
        except (ValueError, TypeError):
            continue
        if on and prev is False:
            starts.append(r["ts"])
        prev = on
    return starts


def unusual_hour(c, device_id, ts, settings):
    """Why an engine start at `ts` looks wrong, or "" when it does not: inside the owner's night
    window (default 1-5 am), or at an hour the bike was almost never started in the last 60 days."""
    if settings.get("unusual_alert", "1") != "1":
        return ""
    h = datetime.datetime.fromtimestamp(ts).hour
    try:
        a, b = int(settings.get("unusual_from") or 1), int(settings.get("unusual_to") or 5)
    except ValueError:
        a, b = 1, 5
    if a != b and in_hours(h, a, b):
        return f"between {a % 12 or 12} {'AM' if a < 12 else 'PM'} and {b % 12 or 12} {'AM' if b < 12 else 'PM'}, when the bike is normally parked"
    starts = [t for t in ride_starts(c, device_id) if abs(t - ts) > 600]
    if len(starts) >= 30:
        near = sum(1 for t in starts if min((datetime.datetime.fromtimestamp(t).hour - h) % 24,
                                            (h - datetime.datetime.fromtimestamp(t).hour) % 24) <= 1)
        if near <= max(1, len(starts) // 50):
            return f"in the last 60 days it was started around this hour only {near} time{'s' if near != 1 else ''} out of {len(starts)}"
    return ""


# What the tracker's own alarms mean, in words, and whether they are worth waking you for.
DEVICE_ALARMS = {
    "powerCut":    ("the power wire was cut", True),
    "powerOff":    ("it lost power", True),
    "sos":         ("the SOS button was pressed", True),
    "vibration":   ("it felt a knock", True),
    "movement":    ("it moved while armed", True),
    "tampering":   ("someone is tampering with it", True),
    "removing":    ("it was pulled off", True),
    "lowBattery":  ("its own battery is low", False),
    "lowPower":    ("the vehicle battery is low", False),
    "overspeed":   ("it went over the speed set in the tracker", False),
    "hardAcceleration": ("a hard acceleration", False),
    "hardBraking": ("hard braking", False),
    "hardCornering": ("a hard turn", False),
    "fallDown":    ("it fell over", True),
    "geofenceExit": ("it left the area set in the tracker", True),
    "geofenceEnter": ("it entered the area set in the tracker", False),
}


# ---------------------------------------------------------------- is it a ride, or a theft?
def tracker_state(c, device_id):
    """The tracker's last STATUS# facts (see gps.save_status), {} when it never answered one."""
    row = c.execute("SELECT state FROM devices WHERE id=?", (device_id,)).fetchone()
    try:
        return json.loads(row["state"]) if row and row["state"] else {}
    except ValueError:
        return {}


STATE_FRESH_S = 10        # a STATUS# reply this recent is trusted as "now"
HOLD_S = 60               # wait this long for a fresh reply, then decide without it


def engine_fresh(c, device_id):
    """(engine on / off / None, is that fact fresh?)"""
    st = tracker_state(c, device_id)
    return st.get("acc"), time.time() - (st.get("ts") or 0) <= STATE_FRESH_S


def hold(c, device_id, kind, **facts):
    """Keep a suspicious event back for a few seconds while STATUS# is asked. The engine state
    comes every 10 minutes at best, so at the start of every normal ride TagTrail still believes
    the bike is parked; alerting on that old fact is what cried theft on the owner's own rides."""
    key = f"hold_{kind}_{device_id}"
    if db.get_status(c).get(key):
        return
    db.set_status(c, **{key: json.dumps({**facts, "asked": int(time.time())})})
    import gps
    gps.ask_status_soon(c, device_id, force=True)


def holding(c):
    """True while any event waits for a reply (the collector then looks again within seconds)."""
    return any(v and k.startswith("hold_") for k, v in db.get_status(c).items())


def settle_holds(c, device_id, device_name, st=None):
    """Decide the held events: with a fresh STATUS# reply `st`, or without one after HOLD_S.
    No answer means the tracker may be out of reach, so a possible theft is then announced."""
    status = db.get_status(c)
    for kind in ("move", "power"):
        key = f"hold_{kind}_{device_id}"
        try:
            h = json.loads(status.get(key) or "null")
        except ValueError:
            h = None
        if not h:
            continue
        answered = st is not None and st.get("acc") is not None and st.get("ts", 0) >= h["asked"] - 5
        if not answered and time.time() - h["asked"] < HOLD_S:
            continue
        db.set_status(c, **{key: ""})
        if kind == "move":
            if answered and st["acc"]:
                print(f"[guard] {device_id}: movement was a normal ride (engine on)")
                continue
            _send_moved(c, device_id, device_name, h["ts"], h.get("lat"), h.get("lon"), h.get("words"))
        else:
            if key_wired(c, device_id) and not (answered and st["acc"]):
                continue                  # the key was turned off, and the power with it
            _send_alarm(c, device_id, device_name, h["alarm"], h["ts"], h.get("lat"), h.get("lon"))


def key_wired(c, device_id, settings=None):
    """Does the tracker get its 12 V through the key? Set by the owner, or learned (state_events)."""
    settings = db.get_settings(c) if settings is None else settings
    return settings.get("red_on_ignition", "0") == "1" or db.get_status(c).get(f"keywired_{device_id}") == "1"


def alarm_events(c, device_id, device_name, new_points, settings):
    """Some things only the tracker itself can know - the power wire being cut, a knock
    on the bike, the SOS button. Traccar passes those through as an `alarm` attribute."""
    seen = set()
    for p in _gps_points(new_points):
        alarm = p["extra"].get("alarm")
        if not alarm or alarm in seen:
            continue
        seen.add(alarm)
        device_alarm(c, device_id, device_name, alarm, p["ts"], p.get("lat"), p.get("lon"))
    return []


MOVE_ALARMS = ("vibration", "movement", "tampering", "removing", "fallDown")
KNOCKS, KNOCK_WINDOW_S = 3, 600      # this many separate knocks in this time = someone is at the bike


def knock_alert(c, device_id, device_name, ts, lat=None, lon=None):
    """One knock is a passing truck, the wind, a cat. It makes the guard look closely (fast
    position checks) and is listed in Alerts, but it is not "moving". Only repeated knocks, or
    a position that really changed (gps._park_check), raise the theft alert."""
    if engine_fresh(c, device_id) == (True, True):
        return False
    key = f"knocks_{device_id}"
    try:
        seen = json.loads(db.get_status(c).get(key) or "[]")
    except ValueError:
        seen = []
    if any(abs(ts - t) < 20 for t in seen):          # the same knock, reported twice
        return False
    seen = [t for t in seen if ts - t < KNOCK_WINDOW_S] + [int(ts)]
    db.set_status(c, **{key: json.dumps(seen[-10:])})
    if len(seen) >= KNOCKS:
        return moved_alert(c, device_id, device_name, ts, lat, lon,
                           words=f"shaken {len(seen)} times in {KNOCK_WINDOW_S // 60} minutes while parked")
    if len(seen) == 1:
        emit(c, device_id, None, "knock", ts, f"{device_name}: felt a knock while parked - checking if it moves", lat, lon)
    return False


def device_alarm(c, device_id, device_name, alarm, ts, lat=None, lon=None):
    """One alarm from the tracker, whichever way it arrived (with a position, or as a
    Traccar alarm event when the GPS was asleep). A movement-type alarm (the tracker wakes
    on a knock and pushes one) tells the guard to poll fast and raises the moved-while-parked
    alert, which follows its own setting - switching off the other tracker alarms never
    silences it. Everything else: one alert per alarm per 5 minutes."""
    if alarm in MOVE_ALARMS:
        import gps
        if time.time() - ts < 600:
            gps.mark_moved(c, device_id, ts)
        if alarm == "vibration":
            return knock_alert(c, device_id, device_name, int(ts), lat, lon)
        return moved_alert(c, device_id, device_name, ts, lat, lon,
                           words=None if alarm == "movement" else f"{DEVICE_ALARMS[alarm][0]} while parked")
    settings = db.get_settings(c)
    if settings.get("device_alarm_alert", "1") != "1":
        return False
    if alarm in ("powerCut", "powerOff"):
        # With the 12 V wire on the key, power goes every time the key is turned off - and at that
        # moment the last known engine state still says "on". Ask, and decide on the answer.
        acc, fresh = engine_fresh(c, device_id)
        if key_wired(c, device_id, settings) and acc is not True:
            return False
        if acc is not None and not fresh:
            hold(c, device_id, "power", alarm=alarm, ts=int(ts), lat=lat, lon=lon)
            return False
    return _send_alarm(c, device_id, device_name, alarm, ts, lat, lon)


def _send_alarm(c, device_id, device_name, alarm, ts, lat=None, lon=None):
    words, urgent = DEVICE_ALARMS.get(alarm, (f"alarm: {alarm}", True))
    key = f"alarm_{device_id}_{alarm}"
    if abs(int(ts) - int(db.get_status(c).get(key, "0") or 0)) < 300:
        return False
    db.set_status(c, **{key: int(ts)})
    emit(c, device_id, None, "alarm" if urgent else "alarminfo", ts, f"{device_name}: {words}", lat, lon)
    return True


def moved_alert(c, device_id, device_name, ts, lat=None, lon=None, words=None):
    """The bike moved while parked - the guard saw it shift, or it was shaken again and again.
    First makes sure it is not simply the owner riding off (see hold)."""
    if db.get_settings(c).get("park_move_alert", "loud") == "off":
        return False
    acc, fresh = engine_fresh(c, device_id)
    if acc is not None:
        if not fresh:
            hold(c, device_id, "move", ts=int(ts), lat=lat, lon=lon, words=words)
            return False
        if acc:
            return False
    return _send_moved(c, device_id, device_name, ts, lat, lon, words)


def _send_moved(c, device_id, device_name, ts, lat=None, lon=None, words=None):
    """One of the most useful theft signals, so it notifies by default. The owner chooses:
      park_move_alert = loud  -> urgent, bypasses quiet hours (default)
                        quiet -> a low-priority notification, no sound
                        off   -> no notification (the guard still speeds up)
    Deduplicated to once every 2 minutes so a continuous move is one alert, not a stream."""
    mode = db.get_settings(c).get("park_move_alert", "loud")
    if mode == "off":
        return False
    key = f"moved_alert_{device_id}"
    if abs(int(ts) - int(db.get_status(c).get(key, "0") or 0)) < 120:
        return False
    if not theft_mode_on(db.get_settings(c)) and moved_by_owner(c, device_id, lat, lon):
        mine = f"moved_mine_{device_id}"
        if abs(int(ts) - int(db.get_status(c).get(mine, "0") or 0)) >= 900:       # listed once per walk
            db.set_status(c, **{mine: int(ts)})
            emit(c, device_id, None, "parkmine", ts, f"{device_name}: moved with the engine off, and your phone moved along with it", lat, lon)
        return False
    db.set_status(c, **{key: int(ts)})
    emit(c, device_id, None, "parkmove" if mode == "loud" else "parkmovelow", ts,
         f"{device_name}: {words or 'moving while parked'}", lat, lon)
    return True


def backup_events(c, device_id, device_name, geo, settings, places):
    """The backup tag saw the bike while its GPS tracker has gone quiet. That is what it
    looks like when someone finds the wired tracker and cuts it: the bike is still out
    there, and only the tag knows where. One alert per hour."""
    if device_id != settings.get("backup_tag") or not geo:
        return []
    row = c.execute("SELECT id, name FROM devices WHERE source='gps' AND removed=0 AND archived=0 "
                    "ORDER BY created_at LIMIT 1").fetchone()
    if not row:
        return []
    g_last = c.execute("SELECT MAX(ts) FROM points WHERE device_id=?", (row["id"],)).fetchone()[0] or 0
    p = geo[-1]
    if not g_last or p["ts"] - g_last < 1800:  # the GPS is reporting fine; nothing to say
        return []
    # A parked tracker with its GPS asleep stores no new position for hours, yet it is fine as long
    # as it is connected. And a tag seen where the bike was parked says nothing new either.
    if c.execute("SELECT gps_status FROM devices WHERE id=?", (row["id"],)).fetchone()["gps_status"] == "online":
        return []
    spot = c.execute("SELECT lat, lon FROM points WHERE device_id=? AND lat IS NOT NULL ORDER BY ts DESC LIMIT 1",
                     (row["id"],)).fetchone()
    if not spot or analysis.haversine(spot["lat"], spot["lon"], p["lat"], p["lon"]) - (p.get("accuracy") or 50) < 200:
        return []
    key = f"backup_alert_{device_id}"
    if p["ts"] - int(db.get_status(c).get(key, "0") or 0) < 3600:
        return []
    db.set_status(c, **{key: p["ts"]})
    where = analysis.label_place(p["lat"], p["lon"], places)
    silent_min = round((p["ts"] - g_last) / 60) if g_last else None
    quiet = f"silent for {silent_min} min" if silent_min and silent_min < 120 else \
            f"silent for {round(silent_min / 60)} h" if silent_min else "never reported"
    return [(None, "backup", p["ts"],
             f"{row['name']}: GPS {quiet}, but the backup tag {device_name} saw it{' at ' + where if where else ''}",
             p["lat"], p["lon"])]


ARM_TRIES = 3         # so often TagTrail arms a parked tracker that says it is not armed


def state_events(c, device_id, device_name, prev, st):
    """Alerts from the tracker's own STATUS# reply, which is the only place this tracker
    reports where its power comes from and its supply voltage.

    - bike -> own battery: the 12 V wire was disconnected or cut. Urgent: it is exactly
      what a thief does to a wired tracker, and the backup cell lasts hours, not days.
    - own battery -> bike: power back.
    - voltage under the Low battery alert setting, and back above it."""
    settings = db.get_settings(c)
    url = settings.get("notify_url", "")
    found = []
    ts = st.get("ts") or int(datetime.datetime.now().timestamp())
    # Engine: the same "ign_<id>" memory as the position-based check, so one change is
    # announced once, whichever of the two notices it first.
    if st.get("acc") is not None and settings.get("ignition_alert", "1") == "1":
        key = f"ign_{device_id}"
        before = db.get_status(c).get(key)
        now_on = bool(st["acc"])
        if before in ("0", "1") and (before == "1") != now_on:
            odd = unusual_hour(c, device_id, ts, settings) if now_on else ""
            if odd:
                found.append(("unusual", f"{device_name}: engine started at {analysis.ampm(ts, date=False)} - {odd}"))
            else:
                found.append(("ignition" if now_on else "ignoff",
                              f"{device_name}: engine started" if now_on else f"{device_name}: engine switched off"))
        db.set_status(c, **{key: "1" if now_on else "0"})
    # With the 12 V wire on the ignition line, the own battery takes over every time the key
    # is turned off. That is expected, not a cut - only the same change with the ignition ON is.
    # Learned by itself too: key and 12 V going off together is that wiring (nobody cuts the wire
    # in the same moment), and 12 V present with the key off is the opposite.
    if st.get("acc") is False and st.get("source") == "bike":
        db.set_status(c, **{f"keywired_{device_id}": "0"})
    elif prev and prev.get("acc") is True and st.get("acc") is False \
            and prev.get("source") == "bike" and st.get("source") == "battery":
        db.set_status(c, **{f"keywired_{device_id}": "1"})
    wired_to_key = key_wired(c, device_id, settings)
    expected = wired_to_key and st.get("acc") is False
    if prev and prev.get("source") and st.get("source") and prev["source"] != st["source"] and not expected:
        cut_key = f"alarm_{device_id}_powerCut"          # the tracker's own alarm may have said it already
        if st["source"] == "battery" and abs(ts - int(db.get_status(c).get(cut_key, "0") or 0)) < 300:
            pass
        elif st["source"] == "battery":
            db.set_status(c, **{cut_key: int(ts)})
            found.append(("alarm", f"{device_name}: power from the bike lost - running on its own battery"
                                   + (f" ({st['volts']:.1f} V)" if st.get("volts") else "")))
        else:
            found.append(("voltok", f"{device_name}: power from the bike is back"
                                    + (f" ({st['volts']:.1f} V)" if st.get("volts") else "")))
    try:
        limit = float(settings.get("low_volt_alert", "0") or 0)
    except ValueError:
        limit = 0.0
    v = st.get("volts")
    if limit > 0 and v is not None and st.get("source") == "bike":
        key = f"lowvolt_{device_id}"
        was_low = db.get_status(c).get(key) == "1"
        if v < limit and not was_low:
            db.set_status(c, **{key: "1"})
            found.append(("lowvolt", f"{device_name}: bike battery down to {v:.1f} V"))
        elif v >= limit + 0.3 and was_low:
            db.set_status(c, **{key: "0"})
            found.append(("voltok", f"{device_name}: bike battery back to {v:.1f} V"))
    # the tracker's own cell (about 4.2 V full) running down while it is off the bike's power:
    # warn once before it switches itself off and the bike goes dark
    if st.get("source") == "battery" and st.get("volts") is not None:
        # 3.6 V is nearly empty for this cell; it must climb back to 3.75 V (charged) before
        # the warning can come again, so a reading wobbling around one value never repeats it
        key = f"cell_low_{device_id}"
        if st["volts"] < 3.6 and db.get_status(c).get(key) != "1":
            db.set_status(c, **{key: "1"})
            found.append(("celllow", f"{device_name}: tracker's own battery at {st['volts']:.2f} V. It will switch off soon and the bike "
                                     "is then not guarded. Start the engine for a while to charge it."))
        elif st["volts"] >= 3.75:
            db.set_status(c, **{key: "0"})
    # Anti-theft check: parked for 10 minutes and the shock alarm still not armed (the tracker
    # forgets it after a full power loss or a reset). Said once per parking; armed again or the
    # engine started clears it.
    key = f"armwarn_{device_id}"
    if st.get("acc") is False and st.get("armed") is False and settings.get("park_move_alert", "loud") != "off":
        moved = int(float(db.get_status(c).get(f"moved_{device_id}", "0") or 0))
        # the tracker drops Defense for a while after a knock and re-arms once still: only
        # warn when it has been still for 10 minutes too
        stat = db.get_status(c)
        tried = int(float(stat.get(f"armtry_{device_id}", "0") or 0))
        tries = int(float(stat.get(f"armtries_{device_id}", "0") or 0))
        auto, parked = settings.get("auto_arm", "1") == "1", ts - int(st.get("acc_since") or ts)
        if parked >= 600 and ts - moved >= 600:
            if auto and tries < ARM_TRIES and ts - tried >= 540:
                # Full auto: arm it ourselves (it forgets after a full power loss or a reset)
                import gps
                try:
                    gps.send_text(c, device_id, "DEFENSE,1#")
                    gps.send_text(c, device_id, "SENALM,ON,0#")
                    db.set_status(c, **{f"armtry_{device_id}": int(ts), f"armtries_{device_id}": tries + 1})
                    print(f"[guard] {device_id}: not armed - sent DEFENSE,1# and SENALM,ON,0#")
                except Exception as e:           # not reached: the next STATUS# reply tries again
                    print(f"[guard] {device_id}: auto-arm failed: {e}")
            elif stat.get(key) != "1" and (not auto or parked >= 3600 or (tries >= ARM_TRIES and ts - tried >= 540)):
                # still not armed after every try: tell the owner
                db.set_status(c, **{key: "1"})
                found.append(("alarminfo", f"{device_name}: parked, but the shock alarm is not armed"
                                           + (" even after TagTrail tried to arm it" if tries else "")
                                           + " - send DEFENSE,1# and SENALM,ON,0# (bike card, Commands, Anti-theft)"))
    elif st.get("armed") is True or st.get("acc") is True:
        db.set_status(c, **{key: "0", f"armtry_{device_id}": 0, f"armtries_{device_id}": 0})
    settle_holds(c, device_id, device_name, st)
    last = c.execute("SELECT lat, lon FROM points WHERE device_id=? AND lat IS NOT NULL ORDER BY ts DESC LIMIT 1",
                     (device_id,)).fetchone()
    for event, text in found:
        emit(c, device_id, None, event, ts, text, last["lat"] if last else None, last["lon"] if last else None, url)
    return found


def speed_events(c, device_id, device_name, new_points, settings):
    """Alert above a speed you set. Useful when someone else is riding the bike."""
    try:
        limit = float(settings.get("speed_alert_kmh", "0") or 0)
    except ValueError:
        limit = 0.0
    if limit <= 0:
        return []
    over = [p for p in _gps_points(new_points) if isinstance(p.get("speed"), (int, float)) and p["speed"] > limit]
    if not over:
        return []
    fastest = max(over, key=lambda p: p["speed"])
    key = f"speed_{device_id}"
    if fastest["ts"] - int(db.get_status(c).get(key, "0") or 0) < 600:   # at most one every 10 minutes
        return []
    db.set_status(c, **{key: fastest["ts"]})
    return [(None, "speed", fastest["ts"],
             f"{device_name} reached {round(fastest['speed'])} km/h (limit {round(limit)})",
             fastest.get("lat"), fastest.get("lon"))]


def voltage_events(c, device_id, device_name, new_points, settings):
    """Warn once when the vehicle battery drops below the set voltage, and once when it
    recovers. A tracker wired to a flat battery is the usual reason one goes silent."""
    try:
        limit = float(settings.get("low_volt_alert", "0") or 0)
    except ValueError:
        limit = 0.0
    if limit <= 0:
        return []
    pts = [p for p in _gps_points(new_points) if isinstance(p["extra"].get("power"), (int, float))]
    if not pts:
        return []
    volts = float(pts[-1]["extra"]["power"])
    key = f"lowvolt_{device_id}"
    was_low = db.get_status(c).get(key) == "1"
    if volts < limit and not was_low:
        db.set_status(c, **{key: "1"})
        return [(None, "lowvolt", pts[-1]["ts"],
                 f"{device_name}: bike battery down to {volts:.1f} V", pts[-1].get("lat"), pts[-1].get("lon"))]
    if volts >= limit + 0.3 and was_low:      # a little hysteresis, or it flaps while cranking
        db.set_status(c, **{key: "0"})
        return [(None, "voltok", pts[-1]["ts"],
                 f"{device_name}: bike battery back to {volts:.1f} V", pts[-1].get("lat"), pts[-1].get("lon"))]
    return []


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
    # a report is the finder phone's position; give it the benefit of its own accuracy
    away = [p for p in geo if p["ts"] >= (d.get("watch_since") or 0) and
            analysis.haversine(d["watch_lat"], d["watch_lon"], p["lat"], p["lon"]) - (p.get("accuracy") or 0) > radius]
    far_key = f"watch_far_{device_id}"
    if not away or away[-1] is not geo[-1]:        # its newest report is at the parked spot: not gone
        db.set_status(c, **{far_key: 0})
        return []
    p = away[-1]
    # One stray report is not a move. A precise tag report is enough by itself (the next one may be
    # an hour away); a rough one, or a GPS tracker that reports again in seconds, needs a second.
    first = int(float(db.get_status(c).get(far_key) or 0)) >= (d.get("watch_since") or 1)
    if not d.get("watch_alerted") and len(away) < 2 and not first \
            and (device_id.startswith("gps:") or (p.get("accuracy") or 999) > 60):
        db.set_status(c, **{far_key: p["ts"]})
        return []
    dist = round(analysis.haversine(d["watch_lat"], d["watch_lon"], p["lat"], p["lon"]))
    where = analysis.label_place(p["lat"], p["lon"], places)
    near = f", now near {where}" if where else ""
    if not d.get("watch_alerted"):
        c.execute("UPDATE devices SET watch_alerted=? WHERE id=?", (int(p["ts"]), device_id))   # when it left
        out.append((None, "watch", p["ts"], f"{device_name} moved {dist} m from where it was parked{near}", p["lat"], p["lon"]))
    else:
        key = f"watch_update_{device_id}"
        if p["ts"] - int(db.get_status(c).get(key, "0") or 0) >= 120:
            db.set_status(c, **{key: p["ts"]})
            out.append((None, "watchmove", p["ts"], f"{device_name} is now {dist} m from where it was parked{near}", p["lat"], p["lon"]))
    return out
