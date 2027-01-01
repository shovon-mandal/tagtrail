"""
TagTrail - things the collector does between location checks:

  poll_interval()    adaptive polling: moving / watched tags are checked often, parked ones rarely
  check_silent()     alert when a tag has sent no report for a long time
  daily_summary()    yesterday's distance, stops and places, pushed every morning
  suggest_places()   places where the tags stop again and again, so the owner can name them
"""
import datetime
import json
import glob
import os
import sqlite3
import time

import analysis
import db
import events
import livestate
import track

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
    if d.get("last_result") in ("error", "noanswer"):
        return max(idle, 300.0)        # a tag that keeps failing is retried every few minutes, not hammered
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
        when = analysis.ampm(last)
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
        j = track.journey(c, d["id"], day_start, day_end - 1, s)
        if not analysis.geo_points(j["points"]) and not j["own"] and j["m"] < 100:
            lines.append(f"{d['name']}: not seen")
            continue
        km, stops = j["m"] / 1000, j["stops"]
        time_at = {}
        for st in stops:
            name = analysis.label_place(st["lat"], st["lon"], places) or "unnamed place"
            time_at[name] = time_at.get(name, 0) + st["minutes"]
        top = sorted(time_at.items(), key=lambda kv: -kv[1])[:3]
        where = "; ".join(f"{n} {_fmt_dur(m)}" for n, m in top)
        told = " (by your bike's meter)" if j["by_meter"] else "" if j["own"] else _told(km, j["tag_m"] / 1000)
        lines.append(f"{d['name']}: {km:.1f} km{told}, {len(stops)} stop{'s' if len(stops) != 1 else ''}"
                     + (f". {where}" if where else ""))
    return "\n".join(lines) or "No tags."


def _told(km, tag_km):
    """How much of these km is an estimate from the backup tag, in words for a message."""
    if tag_km < .1:
        return ""
    return " (estimated from the backup tag)" if tag_km > .95 * km else f" ({tag_km:.1f} km of it estimated from the backup tag)"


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


# ---------------------------------------------------------------- weekly report
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def build_weekly(c, end_day=None):
    """The last 7 days (up to yesterday) for every device: distance, and for a GPS tracker
    engine time, rides, top speed and the tracker's own battery; then the week's theft
    signals and other alerts. Plain text for the phone."""
    end = (datetime.date.fromisoformat(end_day) if end_day else datetime.date.today()) - datetime.timedelta(days=1)
    days = [(end - datetime.timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
    a = int(datetime.datetime.combine(datetime.date.fromisoformat(days[0]), datetime.time()).timestamp())
    b = a + 7 * 86400
    lines = [f"{datetime.date.fromisoformat(days[0]).strftime('%d %b')} - {end.strftime('%d %b')}"]
    for d in db.list_devices(c):
        if d.get("hidden"):
            continue
        sums = [day_summary(c, d["id"], day) for day in days]
        km = sum(x["km"] for x in sums)
        seen = sum(1 for x in sums if x["reports"])
        if d.get("source") == "gps":
            eng = sum(x.get("engine_minutes") or 0 for x in sums)
            rides = sum(len(x.get("rides") or []) for x in sums)
            top = max([x["max_speed"] for x in sums if x.get("max_speed")] or [0])
            busiest = max(sums, key=lambda x: x["km"])
            engine = "engine" if any(x.get("engine_known") for x in sums) else "riding"
            told = _told(km, sum(x["tag_km"] for x in sums if "gps_km" not in x))
            line = (f"{d['name']}: {km:.1f} km{told}, {rides} ride{'s' if rides != 1 else ''}, {engine} {_fmt_dur(eng)}"
                    + (f", top {top:.0f} km/h" if top else "")
                    + (f". Most: {datetime.date.fromisoformat(busiest['date']).strftime('%a')} {busiest['km']:.1f} km" if busiest["km"] else ""))
            st = d.get("state") or {}
            if isinstance(st, dict) and st.get("volts") is not None and st.get("source") == "battery":
                pct = max(0, min(100, round((st["volts"] - 3.5) / 0.7 * 100)))
                line += f". Tracker battery now {pct}% ({st['volts']:.2f} V)"
        else:
            line = f"{d['name']}: {km:.1f} km, seen on {seen} of 7 days"
        lines.append(line)
    q = ",".join("?" * len(db.THEFT_EVENTS))
    theft = c.execute(f"SELECT COUNT(*) FROM alerts WHERE ts>=? AND ts<? AND event IN ({q})", (a, b, *db.THEFT_EVENTS)).fetchone()[0]
    other = c.execute(f"SELECT COUNT(*) FROM alerts WHERE ts>=? AND ts<? AND event NOT IN ({q}) AND event!='summary'",
                      (a, b, *db.THEFT_EVENTS)).fetchone()[0]
    offline = c.execute("SELECT COUNT(*) FROM alerts WHERE ts>=? AND ts<? AND event IN ('offline','offlinelow')", (a, b)).fetchone()[0]
    lines.append(f"Theft signals: {theft or 'none'}" + (f" (tracker offline {offline}x)" if offline else "") + f". Other alerts: {other}.")
    return "\n".join(lines)


def weekly_report(c, force=False):
    """Once a week on `weekly_day` after `summary_hour`: last week's report to the phone."""
    s = db.get_settings(c)
    if not force and s.get("weekly_report", "1") != "1":
        return None
    now = datetime.datetime.now()
    today = now.date().isoformat()
    day = (s.get("weekly_day") or "fri").lower()[:3]
    if not force and (WEEKDAYS[now.weekday()] != day or now.hour < int(_num(s, "summary_hour", 8))
                      or db.get_status(c).get("weekly_sent") == today):
        return None
    text = build_weekly(c)
    db.set_status(c, weekly_sent=today)
    events.emit(c, "*", None, "weekly", int(time.time()), f"Last week\n{text}")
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
    places, x = db.list_places(c), _like_meter(c, device_id)
    out, time_at = [], {}
    for i in range(days - 1, -1, -1):
        n = day_item(c, device_id, datetime.date.today() - datetime.timedelta(days=i), x)
        for lat, lon, minutes in n["at"]:
            name = analysis.label_place(lat, lon, places) or "Unnamed places"
            time_at[name] = time_at.get(name, 0) + minutes
        out.append({"day": _day_bounds(n["date"])[0], "km": n["km"], "stops": len(n["at"]), "reports": n["reports"]})
    week = sum(d["km"] for d in out[-7:])
    active = [d for d in out if d["reports"] or d["km"] >= .1]
    top = sorted(time_at.items(), key=lambda kv: -kv[1])[:5]
    return {"days": out, "total_km": round(sum(d["km"] for d in out), 1), "week_km": round(week, 1),
            "active_days": len(active), "avg_km": round(sum(d["km"] for d in active) / len(active), 1) if active else 0,
            "best": max(out, key=lambda d: d["km"]) if active else None,
            "places": [{"name": n, "minutes": round(m)} for n, m in top]}


# ---------------------------------------------------------------- one day, in full
def _day_bounds(day=None):
    """Local midnight to midnight. `day` is 'YYYY-MM-DD', a unix time, or None for today."""
    if isinstance(day, str) and day:
        d = datetime.date.fromisoformat(day)
    elif isinstance(day, (int, float)) and day:
        d = datetime.date.fromtimestamp(day)
    else:
        d = datetime.date.today()
    start = datetime.datetime.combine(d, datetime.time())
    return int(start.timestamp()), int((start + datetime.timedelta(days=1)).timestamp()), d.isoformat()


def _changes(pts, field):
    """[(ts, value)] each time a GPS reading's `field` changed (ignition, charge ...)."""
    out, prev = [], None
    for p in pts:
        v = (p.get("extra") or {}).get(field)
        if v is None:
            continue
        if prev is None or v != prev:
            out.append((p["ts"], bool(v)))
        prev = v
    return out


def _latest(pts, field, fallback=None):
    """The newest value of one GPS reading (ignition, power ...) across a list of points."""
    for p in reversed(pts):
        v = (p.get("extra") or {}).get(field)
        if v is not None:
            return v
    return fallback


_EVER = {}


def _ever(c, device_id, field, now):
    """Does this tracker send this reading with its positions at all? (The EC33 tells the engine state only
    when it is asked.) Looked up once an hour, so the Today card need not read a month of points for nothing."""
    k = (db.DB_PATH, device_id, field)
    at, yes = _EVER.get(k, (0, True))
    if abs(now - at) > 3600:
        yes = c.execute("SELECT 1 FROM points WHERE device_id=? AND ts>=? AND extra LIKE ? LIMIT 1",
                        (device_id, now - 30 * 86400, f'%"{field}":%')).fetchone() is not None
        _EVER[k] = (now, yes)
    return yes


def _reading(c, device_id, field, a, b):
    """The newest value of one reading between two unix times, None when it was not sent."""
    r = c.execute("SELECT extra FROM points WHERE device_id=? AND ts>=? AND ts<? AND extra LIKE ? ORDER BY ts DESC LIMIT 1",
                  (device_id, a, b, f'%"{field}":%')).fetchone()
    return json.loads(r["extra"]).get(field) if r else None


def _recent_history(c, device_id, now, days=(2, 7, 30)):
    """The recent points the Today card needs for 'last engine on / off' and 'power lost /
    back'. Reading all 30 days (tens of thousands of points, each with its JSON) on every
    refresh made the card slow on the board, so start with 2 days and widen only while one of
    those four times is still unknown. A change counts only when the reading before it is in
    the window too (the window's first reading is not a real change), so the answer is the
    same as reading the full 30 days."""
    for n, d in enumerate(days):
        pts = db.get_points(c, device_id, now - d * 86400)
        if n == len(days) - 1:
            return pts
        ok = bool(pts) and (_latest(pts, "power") is not None or not _ever(c, device_id, "power", now))
        for field in ("ignition", "charge"):
            if not _ever(c, device_id, field, now):
                continue
            ch = _changes(pts, field)
            for want in (True, False):
                i = next((k for k in range(len(ch) - 1, -1, -1) if ch[k][1] is want), None)
                if i is None or i == 0:
                    ok = False
        if ok:
            return pts
    return []


def _last_turned(c, device_id, n, on, off):
    """When the engine was last turned on and off. on, off: by the flag that some trackers send with every position.
    The others say it only when asked, so it is worked out from their reports (livestate.since, and the ride before it)."""
    since = n.get("since")
    if n.get("engine") is None or not since:
        return on, off
    if n["engine"]:
        r = None if off else c.execute("SELECT MAX(ts) FROM points WHERE device_id=? AND ts<? AND ts>? AND speed>=3",
                                       (device_id, since - 60, since - 30 * 86400)).fetchone()
        return since, off or r[0]
    if not on:
        for r in c.execute("SELECT ts FROM points WHERE device_id=? AND ts BETWEEN ? AND ? ORDER BY ts DESC", (device_id, since - 6 * 3600, since)):
            if on and on - r["ts"] > track.RIDE_GAP_S:
                break
            on = r["ts"]
    return on, since


def _rides(c, device_id, j, a, b, places):
    """The rides of one day [a, b): ([{on, off (None = still riding), minutes, km, from, to}], seconds the
    engine ran, whether the tracker says so). A tracker that does not send the engine state with its
    positions gets its rides from the movement; the seconds are then the time on the road. Where the tracker was
    silent the rides are those that the backup tag tells of: "tag_km" is that part of their km."""
    pts, path, now = j["points"], j["path"], int(time.time())
    before = _reading(c, device_id, "ignition", a - 2 * 86400, a)      # a ride may have started before midnight
    known = before is not None or any("ignition" in (p.get("extra") or {}) for p in pts)
    rides = []
    if known:
        on_since = a if before else None
        for ts, on in _changes(pts, "ignition"):
            if on and on_since is None:
                on_since = ts
            elif not on and on_since is not None:
                rides.append({"on": on_since, "off": ts})
                on_since = None
        if on_since is not None:                    # still running at the end of the day (or now)
            rides.append({"on": on_since, "off": None})
        for r in track.rides(path):                 # while it was silent it did not say so
            if r["tag_m"] and not any(x["on"] < r["off"] and r["on"] < (x["off"] or now) for x in rides):
                rides.append({"on": r["on"], "off": r["off"], "told": True})
        rides.sort(key=lambda r: r["on"])
    else:
        rides = [{"on": r["on"], "off": r["off"]} for r in track.rides(path)]
        if rides and now < b and now - rides[-1]["off"] < track.RIDE_GAP_S:
            rides[-1]["off"] = None
    if rides and now < b and rides[-1]["off"] is None:      # its answer to STATUS# comes before a next report says so
        n = livestate.look(c, device_id).get(device_id) or {}
        if n.get("engine") is False and (n.get("since") or 0) >= rides[-1]["on"]:
            rides[-1]["off"] = n["since"]
    spot = lambda p: {"lat": p["lat"], "lon": p["lon"], "place": analysis.label_place(p["lat"], p["lon"], places)}
    seconds = 0
    for r, nxt in zip(rides, rides[1:] + [{"on": b}]):
        end = r["off"] or min(b, now)
        last = min(end + 120, nxt["on"] - 1)        # the spot it came to rest at is often reported just after
        seconds += 0 if r.pop("told", None) else max(0, end - r["on"])
        r["minutes"] = round(max(0, end - r["on"]) / 60)
        r["km"] = round(track.metres(path, r["on"] - 1, last) / 1000, 2)
        told = track.metres([p for p in path if p.get("by")], r["on"] - 1, last)
        if told:
            r["tag_km"] = round(told / 1000, 2)
        on_way = [p for p in path if p["ts"] <= last]
        if on_way:
            r["from"] = spot(next((p for p in reversed(on_way) if p["ts"] <= r["on"]), on_way[0]))
            r["to"] = spot(on_way[-1])
    return rides, seconds, known


def day_summary(c, device_id, day=None, brief=False, road=False):
    """Everything about one device on one day, for the Today card and the day details.

    For every device: distance, stops, reports, first and last report.
    For a GPS tracker also: how long the engine ran, top and average moving speed,
    rides (engine on -> off), battery low/high, and every engine and power change
    with its time - plus the last engine on/off and power change ever, even when
    that happened before this day. `brief`: only the numbers of the day itself; `road`: with the km of road (track.journey)."""
    import gps
    a, b, iso = _day_bounds(day)
    j = track.journey(c, device_id, a, b - 1, road=road)
    pts, geo = j["points"], analysis.geo_points(j["points"])
    out = {"date": iso, "start": a, "end": b, "km": round(j["m"] / 1000, 2), "stops": len(j["stops"]), "reports": len(geo),
           "first": geo[0]["ts"] if geo else None, "last": geo[-1]["ts"] if geo else None,
           "at": [[round(x["lat"], 6), round(x["lon"], 6), x["minutes"]] for x in j["stops"]],
           "gps": gps.is_gps(device_id)}
    if j["own"]:                                    # km typed by the owner: what the GPS measured is shown next to it
        out["gps_km"] = round(j["gps_m"] / 1000, 2)
    if j["by_meter"]:                               # no: put right by the bike's meter
        out["by_meter"] = True
    if road:
        out["fixed_km"] = round(j["fixed_m"] / 1000, 2)
    if not out["gps"]:
        out["with_km"] = round(j["with_m"] / 1000, 2)
        return out

    rides, engine_s, known = _rides(c, device_id, j, a, b, db.list_places(c))
    out.update(engine_minutes=round(engine_s / 60), engine_known=known, rides=rides, filled_km=round(j["filled_m"] / 1000, 2),
               tag_km=round(j["tag_m"] / 1000, 2))
    if brief:
        return out

    def real_changes(field):
        """Changes during the day. The first reading only says what the state was, so it
        counts as a change only when it differs from the last reading of the day before."""
        ch, prev = _changes(pts, field), _reading(c, device_id, field, a - 2 * 86400, a)
        # with no earlier reading, only the unremarkable state (engine off, power connected)
        # is dropped: an engine found running is worth listing as a start
        boring = {"ignition": False, "charge": True}[field]
        if ch and (ch[0][1] == prev or (prev is None and ch[0][1] == boring)):
            ch = ch[1:]
        return ch

    now = int(time.time())
    ign = real_changes("ignition")
    speeds = [p["speed"] for p in pts if isinstance(p.get("speed"), (int, float))]
    moving = [v for v in speeds if v >= 3]
    volts = [p["extra"]["power"] for p in pts if isinstance((p.get("extra") or {}).get("power"), (int, float))]

    # the last engine / power change ever, not just today (a bike parked since yesterday)
    hist = _recent_history(c, device_id, now)
    dev = db.get_device(c, device_id) or {}
    try:
        out["state"] = json.loads(dev.get("state") or "null")
    except ValueError:
        out["state"] = None
    last_ign = _changes(hist, "ignition")
    last_pwr = _changes(hist, "charge")
    live = livestate.look(c, device_id).get(device_id) or {}
    last_on, last_off = _last_turned(c, device_id, live, next((t for t, v in reversed(last_ign) if v), None),
                                     next((t for t, v in reversed(last_ign) if not v), None))
    latest = hist[-1] if hist else {}
    lx = latest.get("extra") or {}

    out.update({
        "max_speed": round(max(speeds), 1) if speeds else None,
        "avg_speed": round(sum(moving) / len(moving), 1) if moving else None,
        "volts_min": round(min(volts), 2) if volts else None,
        "volts_max": round(max(volts), 2) if volts else None,
        "events": [{"ts": t, "kind": "engine", "on": v} for t, v in ign],
        # a command reply is stored as a position too, without the engine state: take each
        # reading from the newest point that actually has it
        "now": {"ignition": live.get("engine"),
                "power": _latest(hist, "power"), "charge": lx.get("charge"),
                "speed": latest.get("speed"), "ts": latest.get("ts"),
                "last_on": last_on, "last_off": last_off,
                "battery": lx.get("battery"), "sat": lx.get("sat"), "rssi": lx.get("rssi"),
                "lat": latest.get("lat"), "lon": latest.get("lon"),
                "power_lost": next((t for t, v in reversed(last_pwr) if not v), None),
                "power_back": next((t for t, v in reversed(last_pwr) if v), None),
                "odometer": lx.get("total_km")},
    })
    out["events"].sort(key=lambda e: e["ts"])
    out["backup"] = backup_status(c, device_id, a, b)
    out["power_mode"] = dev.get("power_mode") or ""
    return out


def day_item(c, device_id, d, x=None):
    """The numbers of one day (a date) for the calendar and Insights. A finished day is measured once and kept
    until track.forget() drops it, because new reports or road lengths came in for it. Today is always fresh.
    `x`: like_meter() when it is known already."""
    iso, today = d.isoformat(), datetime.date.today()
    row = c.execute("SELECT data FROM day_cache WHERE device_id=? AND day=?", (device_id, iso)).fetchone() if d < today else None
    item = json.loads(row["data"]) if row else {}
    if item.get("v") != track.VERSION and item and not track.whole_day(c, device_id, d):
        item = {"at": [], **item}                   # its reports are deleted: the numbers from then stay
    elif item.get("v") != track.VERSION:
        n = day_summary(c, device_id, iso, brief=True, road=True)
        item = {"v": track.VERSION, "date": iso, "km": n["km"], "reports": n["reports"], "engine_minutes": n.get("engine_minutes"),
                "engine_known": n.get("engine_known"), "rides": len(n.get("rides") or []), "first": n["first"], "last": n["last"], "at": n["at"],
                **{k: n[k] for k in ("gps_km", "by_meter", "fixed_km", "with_km", "tag_km") if n.get(k) is not None}}
        if d < today:
            c.execute("INSERT OR REPLACE INTO day_cache(device_id, day, data) VALUES (?,?,?)", (device_id, iso, json.dumps(item)))
    return _shown(item, _like_meter(c, device_id) if x is None else x, device_id)


def _like_meter(c, device_id, s=None):
    """garage.like_meter() for the numbers of a day of this device: another bike's tracker has another meter."""
    import garage
    import gps
    return 1.0 if gps.is_gps(device_id) and device_id != garage.gps_device(c) else garage.like_meter(c, s)


def _shown(item, x, device_id):
    """The stored numbers of a day as they are shown. (The km of a tag from before it was known what it rode with the
    bike stay as they are: its reports are deleted.)"""
    import gps
    return track.like_meter(item if "fixed_km" in item or gps.is_gps(device_id) else dict(item, fixed_km=item["km"]), x)


def day_km(c, device_id, d):
    """The km of one day for the dialog that corrects them: as they count, what the GPS measured, how much of that has
    no positions or comes from the backup tag, and what the bike's meter counted when it was read that day."""
    import garage
    x = _like_meter(c, device_id)
    n = day_item(c, device_id, d, x) if track.pruned(c, d) else _shown(day_summary(c, device_id, d.isoformat(), brief=True, road=True), x, device_id)
    return {"km": n["km"], "gps_km": n.get("gps_km", n["km"]), "typed": "gps_km" in n, "by_meter": n.get("by_meter", False), "filled_km": n.get("filled_km") or 0, "tag_km": n.get("tag_km") or 0,
            "road_km": n.get("road_km"), "pct": round((x - 1) * 100, 1),
            "meter": garage.day_by_meter(c, d) if device_id == garage.gps_device(c) else None}


def calendar(c, device_id, month=None):
    """Distance and engine time for every day of a month, for the calendar view."""
    import gps
    today = datetime.date.today()
    first = datetime.date.fromisoformat(month + "-01") if month else today.replace(day=1)
    nxt = (first.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    days, d, x = [], first, _like_meter(c, device_id)
    while d < nxt:
        days.append({"date": d.isoformat(), "future": True} if d > today else
                    {k: v for k, v in day_item(c, device_id, d, x).items() if k not in ("v", "at")})
        d += datetime.timedelta(days=1)
    done = [x for x in days if not x.get("future")]
    return {"month": first.strftime("%Y-%m"), "gps": gps.is_gps(device_id), "days": days,
            "total_km": round(sum(x.get("km") or 0 for x in done), 1),
            "active_days": sum(1 for x in done if (x.get("km") or 0) > 0.2),
            "engine_known": any(x.get("engine_known") for x in done),
            "engine_minutes": sum(x.get("engine_minutes") or 0 for x in done)}


def backup_status(c, gps_id, a=None, b=None):
    """The tag hidden on the same bike (Settings > Backup tag). A thief who finds the wired
    tracker can cut it; a tag tucked away somewhere else keeps being seen by passing phones.
    Returns where the tag was last seen, how far that is from the GPS position, its distance
    on the day, and whether the tag now knows more than the GPS does."""
    tag = db.get_settings(c).get("backup_tag") or ""
    if not tag or tag == gps_id:
        return None
    d = db.get_device(c, tag)
    if not d or d.get("removed") or d.get("archived"):
        return None
    now = int(time.time())
    t_last = c.execute("SELECT ts, lat, lon, accuracy FROM points WHERE device_id=? AND lat IS NOT NULL "
                       "ORDER BY ts DESC LIMIT 1", (tag,)).fetchone()
    g_last = c.execute("SELECT ts, lat, lon FROM points WHERE device_id=? AND lat IS NOT NULL "
                       "ORDER BY ts DESC LIMIT 1", (gps_id,)).fetchone()
    out = {"id": tag, "name": d["name"], "last": t_last["ts"] if t_last else None, "km": None,
           "apart_m": None, "newer": False}
    if a is not None:
        out["km"] = round(track.km(c, tag, a, b - 1), 2)
    if t_last and g_last:
        out["apart_m"] = round(analysis.haversine(t_last["lat"], t_last["lon"], g_last["lat"], g_last["lon"]))
        # the tag has fresher news than a tracker that nobody hears any more: worth shouting about. (A parked one
        # sends no new place for hours because its GPS sleeps, and is fine as long as it is connected.)
        n = livestate.look(c, gps_id).get(gps_id) or {}
        out["newer"] = t_last["ts"] > g_last["ts"] + 600 and now - g_last["ts"] > 1800 and n.get("key") == "lost"
        out["lat"], out["lon"] = t_last["lat"], t_last["lon"]
    return out


def day_overview(c, day=None):
    """Distance per device for one day - so the GPS tracker and a tag on the same bike
    can be compared side by side."""
    import gps
    s = db.get_settings(c)
    a, b, iso = _day_bounds(day)
    rows = []
    for d in db.list_devices(c):
        if d.get("hidden"):
            continue
        j = track.journey(c, d["id"], a, b - 1, s)
        rows.append({"id": d["id"], "name": d["name"], "color": d["color"], "icon": d.get("icon"),
                     "source": "gps" if gps.is_gps(d["id"]) else "tag",
                     "km": round(j["m"] / 1000, 2), "with_km": round(j["with_m"] / 1000, 2), "tag_km": round(j["tag_m"] / 1000, 2),
                     "reports": len(analysis.geo_points(j["points"]))})
    return {"date": iso, "devices": rows}


# ---------------------------------------------------------------- watch helpers + night guard
def arm_watch(c, device_id, radius=None, auto=False):
    """Turn Watch on. Only a fresh position (10 min) can be the parked spot; with an older
    one the next report becomes the parked spot (the tag was probably moved since)."""
    est = analysis.best_estimate(db.get_points(c, device_id, int(time.time()) - 6 * 3600))
    radius = max(30.0, float(radius or _num(db.get_settings(c), "watch_radius_m", 150)))
    if est and time.time() - est["ts"] <= 600:
        db.set_watch(c, device_id, True, est["lat"], est["lon"], radius)
    else:
        db.set_watch(c, device_id, True, None, None, radius)
    if auto:
        c.execute("UPDATE devices SET watch_auto=1 WHERE id=?", (device_id,))


def night_guard(c):
    """Turn Watch on at night_guard_start and off at night_guard_end for tags with Night guard on.
    Acts on the change of state only, so a Watch you switch off at night stays off."""
    s = db.get_settings(c)
    on = events.in_hours(datetime.datetime.now().hour, _num(s, "night_guard_start", 23), _num(s, "night_guard_end", 7))
    state = "on" if on else "off"
    if db.get_status(c).get("night_state") == state:
        return
    db.set_status(c, night_state=state)
    names = []
    for d in db.list_devices(c):
        if on and d.get("night_guard") and not d.get("watch_on"):
            arm_watch(c, d["id"], auto=True)
            names.append(d["name"])
        elif not on and d.get("watch_auto"):
            db.set_watch(c, d["id"], False)
            names.append(d["name"])
    if names:
        verb = "is watching" if on else "stopped watching"
        events.emit(c, "*", None, "guard", int(time.time()), f"Night guard {verb} {', '.join(names)}")


# ---------------------------------------------------------------- health of the collector itself
FAIL_MIN_S = 3600     # ... and for this long, unless it is a login problem only the owner can fix
FAIL_LIMIT = 6        # this many failed checks in a row (about two rounds) -> tell the owner


def record_check(c, ok, why="", device_id="", account=""):
    """Count failed checks in a row. When Google stops answering for every tag (expired login,
    no internet, a broken listener), send one alert; send another when it works again.
    One broken tag alone is shown on that tag, not reported as a TagTrail problem."""
    st = db.get_status(c)
    x = f":{account}" if account else ""          # each Google account is counted by itself
    fails = 0 if ok else int(st.get("fail_streak" + x, "0") or 0) + 1
    tags = set() if ok else set(filter(None, st.get("fail_tags" + x, "").split(","))) | {device_id}
    since = 0 if ok else int(float(st.get("fail_since" + x) or 0)) or int(time.time())
    db.set_status(c, **{"fail_streak" + x: fails, "fail_tags" + x: ",".join(sorted(tags)), "fail_since" + x: since})
    login = any(k in why.lower() for k in ("auth", "token", "401", "403", "login", "credential", "grant"))
    if not login and time.time() - since < FAIL_MIN_S:
        return                       # Google skips answers now and then; it comes back by itself
    tracked = c.execute("SELECT COUNT(*) FROM devices WHERE removed=0 AND archived=0 AND account=?", (account,)).fetchone()[0]
    row = c.execute("SELECT email, label FROM accounts WHERE id=?", (account,)).fetchone() if account else None
    whose = f" for {row['label'] or row['email']}" if row else ""
    if not ok and fails >= FAIL_LIMIT and st.get("fail_alerted" + x) != "1" and (len(tags) >= 2 or tracked <= 1):
        db.set_status(c, **{"fail_alerted" + x: "1"})
        hint = ("The Google login may have expired: make a new login file and add it in Devices > Google accounts."
                if login and account else "The Google login may have expired: log in again on the PC and copy the new secrets.json to the board."
                if login
                else "Check the board's internet. If it stays like this, open the System page.")
        events.emit(c, "*", None, "system", int(time.time()), f"TagTrail cannot get locations from Google{whose} ({why[:120]}). {hint}")
    elif ok and st.get("fail_alerted" + x) == "1":
        db.set_status(c, **{"fail_alerted" + x: "0"})
        events.emit(c, "*", None, "sysinfo", int(time.time()), f"TagTrail is getting locations from Google again{whose}.")


def offline_check(c):
    """At start-up: if the last heartbeat is old, the board was off (power) or the collector was down."""
    last = int(db.get_status(c).get("alive", "0") or 0)
    gap = time.time() - last
    if last and gap > 10 * 60:
        since = analysis.ampm(last)
        # it is over by the time this can be told, so it is only noted in the Alerts tab
        events.emit(c, "*", None, "sysinfo", int(time.time()),
                    f"TagTrail was offline for {_fmt_dur(gap / 60)} (since {since}). Probably a power or internet cut. Tracking is back on.")
    db.set_status(c, alive=int(time.time()), started=int(time.time()))


BLIND_AFTER_S = 30 * 60       # the free Traccar servers have short breaks: only a long one is worth a ring


def guard_blind(c, error):
    """Without Traccar nobody watches the bike. `error`: what the last round said ("" = it worked).
    Told once after BLIND_AFTER_S, and again when the bike is watched again."""
    import events
    now, st = int(time.time()), db.get_status(c)
    since, told = int(float(st.get("blind_since") or 0)), st.get("blind_told") == "1"
    if not error:
        if since:
            db.set_status(c, blind_since=0, blind_told="0")
        if told:
            events.emit(c, "*", None, "system", now, f"The bike is guarded again. Traccar did not answer for {_fmt_dur((now - since) / 60)}.")
        return
    # after a stop of TagTrail itself the clock starts again: nobody asked Traccar in between
    if not since or now - int(float(st.get("blind_seen") or 0)) > 600:
        since = now
    db.set_status(c, blind_since=since, blind_seen=now)
    if not told and now - since >= BLIND_AFTER_S:
        db.set_status(c, blind_told="1")
        events.emit(c, "*", None, "system", now,
                    f"The bike is NOT guarded: Traccar has not answered for {_fmt_dur((now - since) / 60)} ({error[:80]}). Theft alerts cannot come until it does.")


def guard_state(c):
    """For the phone app, which asks every 15 minutes: is TagTrail itself at work? The board's own alerts
    cover everything else, but a stopped collector cannot tell anybody."""
    if db.get_settings(c).get("traccar_enabled") != "1":
        return {"ok": True, "why": ""}
    last = int(float(db.get_status(c).get("gps_last_run") or 0))
    ok = time.time() - last < 600
    return {"ok": ok, "why": "" if ok else "tracking on the board has stopped"}


# ---------------------------------------------------------------- daily backup on the board
BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backups")
KEEP_BACKUPS = 7


def daily_backup(c, force=False):
    """Copy the database once a day into backups/ and keep the last 7 copies."""
    today = datetime.date.today().isoformat()
    if not force and db.get_status(c).get("backup_date") == today:
        return None
    os.makedirs(BACKUP_DIR, exist_ok=True)
    path = os.path.join(BACKUP_DIR, f"tagtrail-{today}.db")
    src = sqlite3.connect(db.DB_PATH)
    dst = sqlite3.connect(path)
    try:
        src.backup(dst)          # consistent copy even while the web server is writing
    finally:
        dst.close()
        src.close()
    for old in list_backups()[KEEP_BACKUPS:]:
        os.remove(os.path.join(BACKUP_DIR, old["name"]))
    db.set_status(c, backup_date=today, backup_at=int(time.time()))
    print(f"[backup] {path}")
    return path


def list_backups():
    out = []
    for p in sorted(glob.glob(os.path.join(BACKUP_DIR, "tagtrail-*.db")), reverse=True):
        out.append({"name": os.path.basename(p), "size_mb": round(os.path.getsize(p) / 2**20, 2), "ts": int(os.path.getmtime(p))})
    return out


# ---------------------------------------------------------------- heatmap
def heat(c, device_id, days=30, cell_m=60):
    """Where the tag was most: reports counted on a ~60 m grid."""
    pts = analysis.geo_points(db.get_points(c, device_id, int(time.time() - days * 86400)))
    if not pts:
        return []
    dlat = cell_m / 111320.0
    cells = {}
    for p in pts:
        import math
        dlon = cell_m / (111320.0 * max(0.2, math.cos(math.radians(p["lat"]))))
        key = (round(p["lat"] / dlat), round(p["lon"] / dlon))
        cl = cells.setdefault(key, [0, 0.0, 0.0])
        cl[0] += 1
        cl[1] += p["lat"]
        cl[2] += p["lon"]
    return sorted(([round(la / n, 6), round(lo / n, 6), n] for n, la, lo in cells.values()), key=lambda x: -x[2])[:800]


# ---------------------------------------------------------------- reports (Reports tab)
REPORT_CACHE_V = f"4.{track.VERSION}"      # 3: riding score per ride, 4: distance along the road
MAX_REPORT_DAYS = 62


HARSH_BRAKE = -2.2      # m/s2 averaged between two reports (~10 s apart): a hard stop
HARSH_ACCEL = 2.0       # m/s2: a fast pull-away
NIGHT = (23, 5)         # riding in these hours counts a little against the score


def ride_score(seg, limit):
    """Safety score 0-100 for one ride from the tracker's speed reports: hard braking, fast
    pull-aways, time above the speed limit and night riding. Reports must be close together
    (<= 20 s) to judge braking; sparse reports give no score."""
    sp = [p for p in seg if isinstance(p.get("speed"), (int, float))]
    out = {"score": None, "brakes": 0, "accels": 0, "over_s": 0}
    gaps = [(p, q, q["ts"] - p["ts"]) for p, q in zip(sp, sp[1:])]
    pairs = [(p, q, dt) for p, q, dt in gaps if 0 < dt <= 20]
    moving_s = sum(dt for p, q, dt in gaps if 0 < dt <= 120 and (p["speed"] >= 3 or q["speed"] >= 3))
    if len(pairs) < 5 or moving_s < 120:
        return out
    last_ev = -999
    for p, q, dt in pairs:
        if q["ts"] - last_ev < 20:          # one manoeuvre, not several
            continue
        acc = (q["speed"] - p["speed"]) / 3.6 / dt
        if acc <= HARSH_BRAKE:
            out["brakes"] += 1
            last_ev = q["ts"]
        elif acc >= HARSH_ACCEL:
            out["accels"] += 1
            last_ev = q["ts"]
    if limit and limit > 0:
        out["over_s"] = sum(dt for p, q, dt in gaps if 0 < dt <= 120 and p["speed"] > limit and q["speed"] > limit)
    hour = lambda t: datetime.datetime.fromtimestamp(t).hour
    night_s = sum(dt for p, q, dt in gaps if 0 < dt <= 120 and (hour(p["ts"]) >= NIGHT[0] or hour(p["ts"]) < NIGHT[1]))
    per_h = lambda n: n / max(moving_s / 3600, 0.25)     # per hour of riding; short rides not punished extra
    score = 100 - 6 * per_h(out["brakes"]) - 4 * per_h(out["accels"]) \
        - min(35, 70 * out["over_s"] / moving_s) - min(8, 8 * night_s / moving_s)
    out["score"] = max(0, min(100, round(score)))
    return out


def _report_day(c, device_id, a, b, s, places, limit, is_gps):
    """Numbers for one local day: distance (km of road), parking, moving / engine time, speeds,
    overspeed events, rides and battery. Pure function of the stored points."""
    j = track.journey(c, device_id, a, b - 1, s, road=True)
    pts, stops, geo = j["points"], j["stops"], analysis.geo_points(j["points"])
    out = {"start": a, "km": round(j["m"] / 1000, 2), "reports": len(geo), "stops": len(stops), "parked_min": 0,
           "moving_min": 0, "engine_min": None, "max_speed": None, "avg_speed": None,
           "overspeed": [], "rides": [], "volts_min": None, "volts_max": None, "battery_min": None,
           "first": geo[0]["ts"] if geo else None, "last": geo[-1]["ts"] if geo else None, "limit": limit}
    if j["own"]:
        out["gps_km"] = round(j["gps_m"] / 1000, 2)
    if j["by_meter"]:
        out["by_meter"] = True
    out["fixed_km"] = round(j["fixed_m"] / 1000, 2)
    if j["tag_m"]:
        out["tag_km"] = round(j["tag_m"] / 1000, 2)
    elif not geo:
        return out
    out["parked_min"] = sum(st["minutes"] for st in stops)
    out["parks"] = [{"start": st["start"], "end": st["end"], "minutes": st["minutes"],
                     "lat": round(st["lat"], 6), "lon": round(st["lon"], 6),
                     "place": analysis.label_place(st["lat"], st["lon"], places)} for st in stops]
    if not is_gps:
        return out

    speeds = [p["speed"] for p in pts if isinstance(p.get("speed"), (int, float))]
    moving = [v for v in speeds if v >= 3]
    out["max_speed"] = round(max(speeds), 1) if speeds else None
    out["avg_speed"] = round(sum(moving) / len(moving), 1) if moving else None
    mv = 0
    for p, q in zip(pts, pts[1:]):
        dt = q["ts"] - p["ts"]
        if 0 < dt <= 300 and (p.get("speed") or 0) >= 3 and (q.get("speed") or 0) >= 3:
            mv += dt
    out["moving_min"] = round(mv / 60)

    # overspeed: one event per stretch above the limit
    if limit and limit > 0:
        ev = None
        for p in pts:
            v = p.get("speed")
            if not isinstance(v, (int, float)):
                continue
            if v > limit:
                if ev is None:
                    ev = {"start": p["ts"], "end": p["ts"], "max": v, "lat": p.get("lat"), "lon": p.get("lon")}
                else:
                    ev["end"] = p["ts"]
                    if v > ev["max"]:
                        ev.update(max=v, lat=p.get("lat"), lon=p.get("lon"))
            elif ev is not None:
                ev["end"] = p["ts"]
                out["overspeed"].append(ev)
                ev = None
        if ev is not None:
            out["overspeed"].append(ev)
        for e in out["overspeed"]:
            e["max"] = round(e["max"], 1)
            e["seconds"] = e["end"] - e["start"]

    rides, engine_s, out["engine_known"] = _rides(c, device_id, j, a, b, places)
    out["engine_min"] = round(engine_s / 60)
    for r in rides:
        seg = [p for p in pts if r["on"] <= p["ts"] <= (r["off"] or b)]
        sp = [p["speed"] for p in seg if isinstance(p.get("speed"), (int, float))]
        r["max_speed"] = round(max(sp), 1) if sp else None
        r.update(ride_score(seg, limit))
    out["rides"] = [r for r in rides if r["minutes"] >= 1 or r["km"] >= 0.1]
    scored = [r for r in out["rides"] if r.get("score") is not None and r["km"] >= 0.5]
    km = sum(r["km"] for r in scored)
    out["score"] = round(sum(r["score"] * r["km"] for r in scored) / km) if km > 0 else None

    volts = [p["extra"]["power"] for p in pts if isinstance((p.get("extra") or {}).get("power"), (int, float))]
    batt = [p["extra"]["battery"] for p in pts if isinstance((p.get("extra") or {}).get("battery"), (int, float))]
    out["volts_min"] = round(min(volts), 2) if volts else None
    out["volts_max"] = round(max(volts), 2) if volts else None
    out["battery_min"] = round(min(batt), 1) if batt else None
    return out


def report(c, device_id, start=None, end=None, limit=None):
    """Reports tab: per-day numbers for a date range (finished days cached), totals,
    trips, parking, overspeed events and a downsampled speed / voltage / battery series.
    start, end: 'YYYY-MM-DD' (inclusive), default the last 7 days."""
    import gps
    s = db.get_settings(c)
    today = datetime.date.today()
    d1 = datetime.date.fromisoformat(end) if end else today
    d0 = datetime.date.fromisoformat(start) if start else d1 - datetime.timedelta(days=6)
    if d0 > d1:
        d0, d1 = d1, d0
    d1 = min(d1, today)
    if (d1 - d0).days >= MAX_REPORT_DAYS:
        d0 = d1 - datetime.timedelta(days=MAX_REPORT_DAYS - 1)
    if limit is None:
        limit = _num(s, "speed_alert_kmh", 0) or _num(s, "report_speed_kmh", 60)
    limit = float(limit)
    is_gps, like = gps.is_gps(device_id), _like_meter(c, device_id, s)
    places = db.list_places(c)

    days, d = [], d0
    while d <= d1:
        iso = d.isoformat()
        a = int(datetime.datetime.combine(d, datetime.time()).timestamp())
        b = int(datetime.datetime.combine(d + datetime.timedelta(days=1), datetime.time()).timestamp())
        item = None
        if d < today:
            row = c.execute("SELECT data FROM report_cache WHERE device_id=? AND day=?", (device_id, iso)).fetchone()
            if row:
                try:
                    item = json.loads(row["data"])
                    if (item.get("v") != REPORT_CACHE_V or item.get("limit") != limit) and track.whole_day(c, device_id, d):
                        item = None
                except ValueError:
                    item = None
        if item is None:
            item = _report_day(c, device_id, a, b, s, places, limit, is_gps)
            item["v"] = REPORT_CACHE_V
            if d < today:
                c.execute("INSERT OR REPLACE INTO report_cache(device_id, day, data) VALUES (?,?,?)",
                          (device_id, iso, json.dumps(item)))
        item["date"] = iso
        days.append(_shown(item, like, device_id))
        d += datetime.timedelta(days=1)

    def tot(k):
        vals = [x.get(k) for x in days if isinstance(x.get(k), (int, float))]
        return vals
    speeds = tot("max_speed")
    eng = tot("engine_min")
    totals = {
        "km": round(sum(tot("km")), 1),
        "tag_km": round(sum(x.get("tag_km") or 0 for x in days if "gps_km" not in x), 1),      # (else its km are the owner's, or the meter's)
        "active_days": sum(1 for x in days if (x.get("km") or 0) > 0.2),
        "moving_min": sum(tot("moving_min")),
        "engine_min": sum(eng) if eng else None,
        "engine_known": any(x.get("engine_known") for x in days),
        "parked_min": sum(tot("parked_min")),
        "stops": sum(tot("stops")),
        "rides": sum(len(x.get("rides") or []) for x in days),
        "max_speed": max(speeds) if speeds else None,
        "overspeed": sum(len(x.get("overspeed") or []) for x in days),
        "volts_min": min(tot("volts_min")) if tot("volts_min") else None,
        "volts_max": max(tot("volts_max")) if tot("volts_max") else None,
    }
    mv = [x["avg_speed"] for x in days if x.get("avg_speed")]
    totals["avg_speed"] = round(sum(mv) / len(mv), 1) if mv else None
    sc = [(x["score"], x.get("km") or 0) for x in days if x.get("score") is not None]
    w = sum(k for _, k in sc)
    totals["score"] = round(sum(v * k for v, k in sc) / w) if w > 0 else None
    totals["brakes"] = sum(r.get("brakes") or 0 for x in days for r in (x.get("rides") or []))
    totals["accels"] = sum(r.get("accels") or 0 for x in days for r in (x.get("rides") or []))

    # chart series over the whole range: at most ~400 buckets
    a0 = int(datetime.datetime.combine(d0, datetime.time()).timestamp())
    b0 = int(datetime.datetime.combine(d1 + datetime.timedelta(days=1), datetime.time()).timestamp())
    series = []
    if is_gps:
        rows = c.execute("SELECT ts, speed, extra FROM points WHERE device_id=? AND ts>=? AND ts<? ORDER BY ts",
                         (device_id, a0, b0)).fetchall()
        step = max(60, (b0 - a0) // 400)
        cur = None
        for r in rows:
            k = r["ts"] - (r["ts"] - a0) % step
            try:
                x = json.loads(r["extra"]) if r["extra"] else {}
            except ValueError:
                x = {}
            if cur is None or cur["ts"] != k:
                if cur:
                    series.append(cur)
                cur = {"ts": k, "speed": None, "power": None, "battery": None, "ign": None}
            v = r["speed"]
            if isinstance(v, (int, float)) and (cur["speed"] is None or v > cur["speed"]):
                cur["speed"] = round(v, 1)
            for src, dst in (("power", "power"), ("battery", "battery")):
                if isinstance(x.get(src), (int, float)):
                    cur[dst] = x[src]
            if x.get("ignition") is not None:
                cur["ign"] = 1 if x["ignition"] else 0
        if cur:
            series.append(cur)

    return {"device": device_id, "gps": is_gps, "from": d0.isoformat(), "to": d1.isoformat(),
            "limit": limit, "days": days, "totals": totals, "series": series, "like_meter": round((like - 1) * 100, 1)}


# ---------------------------------------------------------------- theft mode
def theft_mode(c):
    """The running theft mode {device, since, until, share} or None."""
    try:
        t = json.loads(db.get_settings(c).get("theft_mode") or "{}") or {}
    except ValueError:
        return None
    return t if t and (t.get("until") or 0) > time.time() else None


def start_theft_mode(c, device_id, hours=12):
    """One tap when the bike is stolen: Watch on, the tracker asked for its position and status
    and then checked fast, a live link to share with family or the police, and every movement,
    engine and tracker alert reaches the phone (even kinds that are off).
    Ends by itself after `hours`, or with Stop."""
    import events, gps, secrets
    dev = db.get_device(c, device_id)
    if not dev:
        raise KeyError("no such device")
    now = int(time.time())
    hours = max(1, min(72, float(hours or 12)))
    until = now + int(hours * 3600)
    old = theft_mode(c) or {}
    if not dev.get("watch_on"):
        arm_watch(c, device_id, None)
    token = old.get("share") if old.get("device") == device_id else None
    if not token or not db.get_share(c, token):
        token = secrets.token_urlsafe(16)
        db.add_share(c, token, device_id, hours)
    db.set_settings(c, {"theft_mode": json.dumps({"device": device_id, "since": old.get("since") or now,
                                                  "until": until, "share": token})})
    db.set_status(c, **{f"panic_until_{device_id}": until, "locate_now": "1"})
    if gps.is_gps(device_id):
        gps.mark_moved(c, device_id, now)
        for cmd in ("WHERE#", "STATUS#"):
            try:
                gps.send_text(c, device_id, cmd)
            except Exception as e:
                print(f"[theft] {cmd}: {e}")
    last = c.execute("SELECT lat, lon FROM points WHERE device_id=? AND lat IS NOT NULL ORDER BY ts DESC LIMIT 1",
                     (device_id,)).fetchone()
    events.emit(c, device_id, None, "theftmode", now,
                f"Theft mode ON for {dev['name']} for {hours:g} h - locating fast, every alert rings",
                last["lat"] if last else None, last["lon"] if last else None)
    return theft_mode(c)


def stop_theft_mode(c, keep_link=False):
    import events
    t = theft_mode(c)
    raw = db.get_settings(c).get("theft_mode") or ""
    if not raw or raw == "{}":
        return None
    try:
        t = t or json.loads(raw)
    except ValueError:
        t = {}
    db.set_settings(c, {"theft_mode": ""})
    if t.get("device"):
        db.set_status(c, **{f"panic_until_{t['device']}": 0})
        if t.get("share") and not keep_link:
            db.delete_share(c, t["share"])
        events.emit(c, t["device"], None, "theftmode", int(time.time()), "Theft mode off")
    return t


def end_theft_mode(c):
    """Called by the collector: switch theft mode off when its time is over."""
    raw = db.get_settings(c).get("theft_mode") or ""
    if raw and raw != "{}" and theft_mode(c) is None:
        stop_theft_mode(c)


# ---------------------------------------------------------------- the bike at a glance

def _bike_says(n, at):
    """(state, words) of a bike for the widget, from livestate.now(). The widget is red for "moved" and "theft"."""
    speed = f", {round(n['speed'])} km/h" if n["speed"] is not None else ""
    was = {"riding": "Last seen riding", "on": "Last seen with the engine on", "parked": f"Last seen parked{at}"}.get(n["was"])
    return {"none": ("silent", "No news from the bike"),
            "riding": ("riding", f"Riding{speed}"),
            "idle": ("engine", "Engine is on, standing still" if n["live"] else "Engine is on"),
            "checking": ("checking", "Moving, checking the engine"),
            "stopped": ("stopped", "Last seen riding" if n["was"] == "riding" else f"Stopped{at}"),
            "moved": ("moved", "Moving while parked!" if n["moving"] else "Moved while parked!"),
            "away": ("moved", f"Riding without you{speed}!"),
            "lost": ("silent", was)}.get(n["key"]) or ("parked", f"Parked{at}")


def glance(c, device_id=None):
    """One bike in two short lines, for the home screen widget, and its fuel for the Monitor card."""
    s = db.get_settings(c)
    devs = [d for d in db.list_devices(c) if not d.get("hidden")]
    d = next((x for x in devs if x["id"] == device_id), None) or next((x for x in devs if x["id"] == s.get("default_device")), None) \
        or next((x for x in devs if x.get("source") == "gps"), None) or (devs[0] if devs else None)
    if not d:
        return {"id": None, "name": "TagTrail", "state": "none", "line1": "No bike yet", "line2": "", "ts": None, "fuel": None}
    gps, n = d.get("source") == "gps", d["now"]
    last, heard, engine = d.get("last") or {}, n["heard"], n.get("engine")
    place = analysis.label_place(last["lat"], last["lon"], db.list_places(c)) if last.get("lat") is not None else None
    at = f" at {place}" if place else ""
    theft = theft_mode(c)
    if theft and theft.get("device") == d["id"]:
        state, line = "theft", "Theft mode is on"
    elif gps:
        state, line = _bike_says(n, at)
    elif not heard or n["at"] - heard > 48 * 3600:
        state, line = "silent", f"{d['name']}: {analysis.ampm(heard) if heard else '-'}"
    else:
        state, line = "parked", f"Seen{at}"
    fuel = None
    if gps:
        try:
            import garage
            log = list(reversed(garage.list_log(c)))
            fuel = garage.fuel_range(c, log, garage.odometer(c)) if log else None
        except Exception as e:
            print(f"[glance] fuel: {e}")
    bits = []
    if engine is not None and state in ("parked", "moved", "theft"):
        bits.append("Engine on" if engine else "Engine off")
    if fuel and fuel.get("left_km") is not None:
        r = fuel["reserve"]
        bits.append(f"on reserve, about {r['left_km']} km" if r["on"] else f"{fuel['left_km']} km to reserve")
    return {"id": d["id"], "name": d["name"], "state": state, "line1": line, "line2": " · ".join(bits), "ts": heard, "now": n["at"],
            "place": place, "lat": last.get("lat"), "lon": last.get("lon"), "engine": engine,
            "fuel": {k: fuel.get(k) for k in ("left_km", "status", "need", "used_km", "reserve")} if fuel else None}
