"""
TagTrail - how long the road is between two GPS fixes that are far apart, and between two places a tag was seen at.

A tracker that reports every 10 seconds draws the road by itself. Where it was silent (its GPS was still
asleep when the ride began, no mobile network) or reports only every 30 seconds, the straight line between
two fixes is shorter than the road. For those steps the free OpenStreetMap router, the one the map already
draws roads with, is asked for the road once. The answer is kept in `road_steps` and used by every screen
through track.journey(); track.road_fits() decides whether the bike can have come that way.

A tag is seen now and then, so nearly all of its way is measured like this (tagpath.py), unless it rode with the
GPS tracker.

The collector does the asking in its own thread: today first, then the day somebody is looking at, then the
older days, newest first, one request at a time with pauses. "Measure along roads" in Settings switches it off.
"""
import datetime
import json
import threading
import time
import traceback
import urllib.error

import db
import routing
import tagpath
import track

FIRST, SECOND = "car", "bike"   # a motorbike takes the streets of a car; else the lanes a car cannot use
CHUNK = 24              # waypoints in one request
SNAP_M = 45             # a moving bike is this close to the road it is on ...
YARD_M = 90             # ... and a parked one this close to the road it came from
TAG_M = 150             # a tag: this close, or twice the error of its report
PASS_LIMIT = 12         # requests in one go ...
DAY_LIMIT = 1500        # ... and in one day
SETTLE_S = 45           # the newest fixes may still turn out to be wrong: wait for the next ones
PAUSE_S = 900           # after an error (no internet, server busy)


def _key(a, b):
    return f"{a['lat']:.5f},{a['lon']:.5f}>{b['lat']:.5f},{b['lon']:.5f}" + ("|" + a["roads"] if a.get("roads") else "")


def reader(c, missing, profile=None):
    """road(a, b) for track.gps_path and tagpath: (metres, line as JSON) of the road between two path points, None when
    it is not known. Steps that were not asked about yet are added to the list `missing`.
    `profile`: the roads for a tag that is not on the bike (Settings > Road route for)."""
    if profile and profile not in routing.SERVERS:
        profile = "bike"

    def road(a, b):
        a = dict(a, roads=profile)
        r = c.execute("SELECT metres, coords FROM road_steps WHERE key=?", (_key(a, b),)).fetchone()
        if r is None:
            missing.append((a, dict(b)))
        return (r["metres"], r["coords"]) if r and r["metres"] is not None else None
    return road


# ---------------------------------------------------------------- asking
def _length(a, b, leg):
    """Metres from a to b along this answer, None when it is not a road near both. A parked bike stands
    off the road: the way out to it counts too. Where a tag was is not known that well."""
    if len(leg["coords"]) < 2:
        return None
    m = track.line_metres(leg["coords"])
    if "seen" in a:
        return m if all(leg[k] <= max(TAG_M, 2 * (p["accuracy"] or 0)) for p, k in ((a, "snap_a"), (b, "snap_b"))) else None
    for stood, snap in ((a["ts_end"] - a["ts"] > 30, leg["snap_a"]), ((b.get("speed") or 0) < track.STILL_KMH, leg["snap_b"])):
        if snap > (YARD_M if stood else SNAP_M):
            return None
        m += snap if stood else 0
    return m


def _heading(p, leaving):
    """The way it was going, where that is known well enough to tell two streets apart."""
    if (leaving and p["ts_end"] - p["ts"] > 30) or (p.get("speed") or 0) < 12:
        return None
    return track.course(p)


def _ask(profile, way):
    """The road through these path points: (legs or None, requests made). Raises when the service is not there."""
    heads = [_heading(p, k < len(way) - 1) for k, p in enumerate(way)]
    tries = ([heads] if any(h is not None for h in heads) else []) + [None]
    for n, bearings in enumerate(tries, 1):
        try:
            return routing._osrm(profile, way, bearings), n
        except RuntimeError:                        # it answered: no way in that direction, or none at all
            pass
        except urllib.error.HTTPError as e:         # the same, said with a 400
            if e.code != 400:
                raise
    return None, len(tries)


def _fits(a, b, m):
    return (tagpath if "seen" in a else track).road_fits(a, b, track.dist(a, b), m)


def look_up(steps, limit=PASS_LIMIT):
    """Ask for the roads of these steps [(a, b), ...]. Returns ([(key, metres, coords)], requests made).
    Steps missing from the answer were not asked about: the limit was reached."""
    runs, out, n = [], [], 0
    for s in steps:                                 # steps that follow each other go in one request
        if runs and len(runs[-1]) < CHUNK - 1 and runs[-1][-1][1]["ts"] == s[0]["ts"]:
            runs[-1].append(s)
        else:
            runs.append([s])
    while runs and n < limit:
        run = runs.pop(0)
        roads = run[0][0].get("roads")
        legs, asked = _ask(roads or FIRST, [run[0][0]] + [b for _, b in run])
        n += asked
        if legs is None and len(run) > 1:           # one bad point spoils the whole request: try the halves
            half = len(run) // 2
            runs[:0] = [run[:half], run[half:]]
            continue
        for k, (a, b) in enumerate(run):
            leg = legs[k] if legs else None
            m = _length(a, b, leg) if leg else None
            if not roads and (m is None or not _fits(a, b, m)):
                if n >= limit:
                    continue
                other, asked = _ask(SECOND, [a, b])
                n += asked
                m2 = _length(a, b, other[0]) if other else None
                if m2 is not None and (m is None or _fits(a, b, m2) or m > m2 >= track.dist(a, b)):
                    leg, m = other[0], m2
            out.append((_key(a, b), m, leg["coords"] if m is not None else None))
    return out, n


# ---------------------------------------------------------------- the background job
def _asked_today(st):
    day, _, n = (st.get("roads_asked") or "").partition(" ")
    return int(n or 0) if day == datetime.date.today().isoformat() else 0


def want(c, device_id, missing):
    """Somebody looks at an older day and some of its roads are not known yet: do that day next."""
    day = datetime.date.fromtimestamp(missing[-1][1]["ts"]) if missing else datetime.date.today()
    job = f"{day.isoformat()} {device_id}"
    if day < datetime.date.today() and db.get_status(c).get("roads_want") != job:
        db.set_status(c, roads_want=job)


def _next(c, st, asking):
    """(device, day, newest fix) to look at now: today when new fixes came in, then the day somebody waits
    for, then the newest older day that is not finished. None when all is done."""
    import garage
    today, one = datetime.date.today(), datetime.timedelta(days=1)
    devs = [r["id"] for r in c.execute("SELECT id FROM devices WHERE removed=0 AND archived=0 ORDER BY source='gps' DESC, created_at")]
    done = {(r["device_id"], r["day"]) for r in c.execute("SELECT device_id, day FROM road_days")}
    bike, tag = garage.gps_device(c), db.get_settings(c).get("backup_tag")      # (that tag tells the bike's way, too)
    for did in devs if asking else []:
        newest = c.execute("SELECT MAX(ts) FROM points WHERE device_id IN (?, ?) AND ts>=? AND ts<?",
                           (did, tag if did == bike else None, track.midnight(today), int(time.time()) - SETTLE_S)).fetchone()[0]
        if newest and str(newest) != st.get(f"roads_at_{did}"):
            return did, today, newest
    iso, _, did = (st.get("roads_want") or "").partition(" ")
    if did in devs and iso < today.isoformat() and (did, iso) not in done:
        return did, datetime.date.fromisoformat(iso), None
    for did in devs:
        first = c.execute("SELECT MIN(ts) FROM points WHERE device_id=?", (did,)).fetchone()[0]
        day = today - one
        while first and day >= datetime.date.fromtimestamp(first):
            if (did, day.isoformat()) not in done:
                if track.whole_day(c, did, day):
                    return did, day, None
                c.execute("INSERT OR IGNORE INTO road_days(device_id, day) VALUES (?,?)", (did, day.isoformat()))
            day -= one
    return None


def _keep(c, device_id, steps, rows, asked):
    """Store these answers and have the days of these steps measured with them. (A day is measured from where the bike
    was at midnight, so its steps can be those of the evening before.)"""
    today = datetime.date.today().isoformat()
    c.executemany("INSERT OR REPLACE INTO road_steps(key, metres, coords, created_at) VALUES (?,?,?,?)",
                  [(k, m, json.dumps(xy, separators=(",", ":")) if xy else "", int(time.time())) for k, m, xy in rows])
    track.forget(c, device_id, [b["ts"] for _, b in steps], roads_only=True)
    db.set_status(c, roads_asked=f"{today} {_asked_today(db.get_status(c)) + asked}")


def fill(device_id, a, b, limit=8):
    """Somebody looks at the way of a tag from unix time a to b: ask for its missing roads now, as far as `limit`
    requests go; work() does the rest."""
    while limit > 0:
        with db.session() as c:
            if db.get_settings(c).get("road_measure", "1") != "1" or _asked_today(db.get_status(c)) >= DAY_LIMIT:
                return
            missing = track.journey(c, device_id, a, b)["missing"]
        rows, asked = look_up(missing, limit)
        limit -= max(1, asked)
        if not rows:
            return
        with db.session() as c:
            _keep(c, device_id, missing, rows, asked)


def work():
    """Finish one day: look up its missing roads and measure it. Returns the seconds to wait before the next."""
    import features
    import garage
    now = int(time.time())
    with db.session() as c:
        s, st = db.get_settings(c), db.get_status(c)
        asking = s.get("road_measure", "1") == "1"
        if st.get("roads_v") != str(track.VERSION):         # a better way of measuring: all days once more
            c.execute("DELETE FROM road_days")
            db.set_status(c, roads_v=track.VERSION)
        if asking and (now < int(st.get("roads_pause") or 0) or _asked_today(st) >= DAY_LIMIT):
            return 300
        job = _next(c, st, asking)
        if not job:
            return 60
        did, day, newest = job
        missing = track.journey(c, did, track.midnight(day), track.midnight(day + datetime.timedelta(days=1)) - 1, s)["missing"]
    todo = [(a, b) for a, b in missing if b["ts"] <= now - SETTLE_S]
    try:                                            # the database is free while the answers come in
        rows, asked = look_up(todo)
    except Exception as e:                          # no internet or a busy server: later
        print(f"[roads] {e}")
        with db.session() as c:
            db.set_status(c, roads_pause=now + PAUSE_S)
        return 300
    finished = len(rows) == len(todo) and not any("seen" in a for a, b in todo)     # (a tag's roads lead to the next questions)
    with db.session() as c:
        if rows:
            _keep(c, did, todo, rows, asked)
            print(f"[roads] {day}: {sum(1 for r in rows if r[1] is not None)} of {len(rows)} steps measured along the road")
        if finished and newest:
            db.set_status(c, **{f"roads_at_{did}": newest})
        elif finished:                              # the calendar, Insights and Garage find it ready
            c.execute("INSERT OR IGNORE INTO road_days(device_id, day) VALUES (?,?)", (did, day.isoformat()))
            features.day_item(c, did, day)
            if did == garage.gps_device(c):
                garage.keep_day_km(c, day)
                garage.match_meter(c)
                garage.put_right_day(c, day)
    return 20 if todo else 5


def loop(stop):
    while not stop.is_set():
        try:
            wait = work()
        except Exception:
            traceback.print_exc()
            wait = 600
        stop.wait(wait)


def start():
    stop = threading.Event()
    threading.Thread(target=loop, args=(stop,), daemon=True, name="roads").start()
    return stop
