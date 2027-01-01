"""
TagTrail - GPS tracker source (Traccar).

A Bluetooth tag is only seen when some Android phone walks past it. A GPS tracker
wired into the bike reports its own position every few seconds over the mobile
network, so it gives a live, continuous trail that a tag never can.

This module talks to a Traccar server (the free demo one, or your own) and copies
every position it has into the same `points` table the tags use. From there on the
rest of TagTrail - map, trail, stops, trips, geofences, alerts, replay, export -
treats a GPS tracker exactly like a tag.

    bike GPS tracker  ->  mobile network  ->  Traccar server  ->  gps.poll()  ->  SQLite  ->  map UI

Device ids are prefixed so the two sources can never collide:

    tag          <Google canonic id>
    GPS tracker  gps:<Traccar uniqueId>          e.g. gps:350000000000017

Traccar REST API (https://www.traccar.org/api-reference/) with HTTP Basic auth:

    GET /api/devices                                   the trackers on the account
    GET /api/positions                                 latest position of each
    GET /api/reports/route?deviceId=&from=&to=         every position in a time range
    POST /api/commands/send                            ask a tracker to do something
"""
import base64
import datetime
import json
import time
import urllib.error
import urllib.parse
import urllib.request

import analysis
import db
import track

PREFIX = "gps:"
# Power saving off ("GPS stays awake"). On the TrackerKing EC33 firmware PWRMD,1# is ignored,
# while PWRMD,0# was accepted (the tracker then reports PWRMD:1). PWRMD,2# is the factory
# power saving. The reported value is read as: 2 = power saving on, anything lower = off.
PWRMD_AWAKE = "PWRMD,0#"
PWRMD_SAVE = "PWRMD,2#"
TIMEOUT = 25
KNOTS_TO_KMH = 1.852
BACKFILL_DAYS = 7          # history pulled in the first time a tracker is seen
FOLLOW_S = 10              # while a tracker is on the move its new positions are fetched this often
LATE_S = (120, 600, 3600, 6 * 3600)     # after a silence: when to look for positions the tracker sent later
WHOLE_H = (3, 27)          # so many hours after a day has ended all of it is asked for once more
MAX_WINDOW_DAYS = 31       # never ask Traccar for more than this in one request


def is_gps(device_id):
    return bool(device_id) and device_id.startswith(PREFIX)


def unique_id(device_id):
    """gps:350000000000017 -> 350000000000017"""
    return device_id[len(PREFIX):] if is_gps(device_id) else device_id


# ---------------------------------------------------------------- client
class TraccarError(Exception):
    pass


class BlockedCommand(TraccarError):
    """A restart / reset command: refused outright, never retried another way."""


class Traccar:
    """Minimal Traccar REST client. Standard library only, no extra dependency."""

    def __init__(self, url, user, password):
        self.url = (url or "").strip().rstrip("/")
        if self.url and "://" not in self.url:
            self.url = "https://" + self.url
        self.user = (user or "").strip()
        self.password = password or ""
        if not self.url:
            raise TraccarError("No Traccar server address set.")

    # -- plumbing ---------------------------------------------------
    def _request(self, path, params=None, method="GET", payload=None):
        url = self.url + path
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.user:
            token = base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
            req.add_header("Authorization", "Basic " + token)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise TraccarError("Traccar refused the email or password.") from e
            if e.code == 404:
                raise TraccarError(f"Traccar has no {path} - is the server address right?") from e
            body = ""
            try:
                body = e.read().decode(errors="replace")[:200].strip()
            except Exception:
                pass
            raise TraccarError(f"Traccar answered {e.code}{': ' + body if body else ''}") from e
        except urllib.error.URLError as e:
            raise TraccarError(f"Cannot reach the Traccar server ({e.reason}).") from e
        except TimeoutError as e:
            raise TraccarError("The Traccar server did not answer in time.") from e
        if not raw:
            return []
        try:
            return json.loads(raw)
        except ValueError as e:
            raise TraccarError("The server answered something that is not Traccar "
                               "(check the address - it should be the web address you log in to).") from e

    @staticmethod
    def _iso(ts):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts)))

    # -- calls ------------------------------------------------------
    def devices(self):
        """Every tracker on the account."""
        return self._request("/api/devices")

    def positions(self):
        """The latest position of every tracker (one request for all of them)."""
        return self._request("/api/positions")

    def route(self, traccar_id, since_ts, until_ts=None):
        """Every position of one tracker in a time range."""
        until_ts = int(until_ts or time.time() + 60)
        since_ts = max(int(since_ts), until_ts - MAX_WINDOW_DAYS * 86400)
        return self._request("/api/reports/route", {
            "deviceId": traccar_id,
            "from": self._iso(since_ts),
            "to": self._iso(until_ts),
        })

    def command_results(self, traccar_id, since_ts, until_ts=None):
        """Answers to commands, as Traccar's commandResult events.

        Why not the positions: Traccar stores a command answer as a position that copies the
        last GPS fix - including that fix's time. With the engine off and the GPS asleep that
        time can be hours old, so a time-window query on positions never returns the answer.
        The event is stamped when the answer arrived."""
        until_ts = int(until_ts or time.time() + 60)
        return self._request("/api/reports/events", {
            "deviceId": traccar_id, "type": "commandResult",
            "from": self._iso(since_ts), "to": self._iso(until_ts),
        })

    def alarms(self, traccar_id, since_ts, until_ts=None):
        """The tracker's own alarms (vibration, power cut, SOS ...), as Traccar's alarm events.

        Same reason as command_results: with the engine off and the GPS asleep, the alarm
        packet carries the last GPS fix and that fix's (old) time, so the route report - a
        window on fix times - never returns it. The event is stamped when the alarm arrived."""
        until_ts = int(until_ts or time.time() + 60)
        return self._request("/api/reports/events", {
            "deviceId": traccar_id, "type": ["alarm", "ignitionOn", "ignitionOff"],
            "from": self._iso(since_ts), "to": self._iso(until_ts),
        })

    def latest(self, traccar_id):
        """The newest position Traccar holds for one tracker, whatever its fix time."""
        return self._request("/api/positions", {"deviceId": traccar_id})

    def send_command(self, traccar_id, cmd_type, attributes=None):
        return self._request("/api/commands/send", method="POST", payload={
            "deviceId": traccar_id,
            "type": cmd_type,
            "attributes": attributes or {},
        })


# ---------------------------------------------------------------- settings
def config(c):
    s = db.get_settings(c)
    return {
        "enabled": s.get("traccar_enabled", "0") == "1",
        "url": s.get("traccar_url", ""),
        "user": s.get("traccar_user", ""),
        "password": s.get("traccar_pass", ""),
        "interval": max(15.0, _num(s.get("traccar_poll_seconds"), 30)),
    }


def _num(v, fallback):
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(fallback)


def on_seconds(c):
    """How often the trackers should report while the engine runs (Settings and the tracker panel)."""
    return int(min(18000, max(5, _num(db.get_settings(c).get("gps_on_sec"), 10))))


def client(c):
    cfg = config(c)
    if not cfg["enabled"] or not cfg["url"]:
        return None
    return Traccar(cfg["url"], cfg["user"], cfg["password"])


# ---------------------------------------------------------------- conversion
def _attr(pos, *names):
    a = pos.get("attributes") or {}
    for n in names:
        if a.get(n) is not None:
            return a[n]
    return None


def _ts(pos):
    """Traccar times are ISO-8601 UTC, e.g. 2026-11-21T14:50:14.000+00:00."""
    raw = pos.get("fixTime") or pos.get("deviceTime") or pos.get("serverTime")
    if not raw:
        return None
    txt = str(raw).replace("Z", "+00:00")
    try:
        import datetime
        return int(datetime.datetime.fromisoformat(txt).timestamp())
    except ValueError:
        return None


def to_point(pos):
    """One Traccar position -> one TagTrail point."""
    ts = _ts(pos)
    if ts is None or pos.get("latitude") is None:
        return None
    # A tracker with no fix yet (just powered on, or LBS with no geolocation service on the
    # server) can send 0,0 - a point in the Atlantic that draws a line across the whole map.
    if abs(pos.get("latitude") or 0) < 0.001 and abs(pos.get("longitude") or 0) < 0.001:
        return None
    sats = _attr(pos, "sat", "satVisible")
    acc = pos.get("accuracy") or 0
    if not acc:
        # A GPS fix carries no accuracy field. Use the satellite count as a stand-in so the
        # path cleaner and the "best estimate" circle have something sensible to work with.
        try:
            n = int(sats)
        except (TypeError, ValueError):
            n = 0
        acc = 8.0 if n >= 8 else 15.0 if n >= 5 else 30.0 if n else 20.0
    extra = {
        "power": _attr(pos, "power"),              # vehicle battery, volts
        "battery": _attr(pos, "battery", "batteryLevel"),
        "charge": _attr(pos, "charge"),
        "ignition": _attr(pos, "ignition"),        # ACC wire: engine on / off
        "motion": _attr(pos, "motion"),
        "sat": sats,
        "rssi": _attr(pos, "rssi"),
        "total_km": (lambda v: round(v / 1000.0, 3) if isinstance(v, (int, float)) else None)(_attr(pos, "totalDistance")),
        "valid": pos.get("valid"),
        "address": (pos.get("address") or None),
        "result": _attr(pos, "result"),            # text reply to a command sent over the data link
        "alarm": _attr(pos, "alarm"),              # the tracker's own alarm: sos, powerCut, vibration ...
        "blocked": _attr(pos, "blocked"),          # engine currently cut by a command
    }
    return {
        "ts": ts,
        "lat": pos.get("latitude"),
        "lon": pos.get("longitude"),
        "alt": pos.get("altitude"),
        "accuracy": float(acc),
        "own_report": 0,
        "semantic": None,
        "speed": round((pos.get("speed") or 0) * KNOTS_TO_KMH, 1),   # knots -> km/h
        "course": pos.get("course"),
        "extra": {k: v for k, v in extra.items() if v is not None},
    }


# ---------------------------------------------------------------- polling
_TRACCAR_ID = {}           # TagTrail id -> the server's own number for it, from the last full round


def _positions(raw):
    """The answer of the route report -> points.
    Traccar stores a command reply (and a heartbeat with no fix) as a "position" that
    repeats the last known spot with the new time. Keeping those as points made the app
    say "seen just now" with a location that could be hours old."""
    return [p for p in (to_point(r) for r in (raw or [])
                        if not r.get("outdated") and not (r.get("attributes") or {}).get("result")) if p]


def _newest(c, did):
    return c.execute("SELECT MAX(ts) FROM points WHERE device_id=?", (did,)).fetchone()[0]


def poll(c, tc=None, on_new=None):
    """Fetch everything new from Traccar into the points table.

    `on_new(device_id, device_name, new_points)` is called for each tracker that got
    new positions, so the collector can run geofences and alerts over them.
    Returns (checked, new_points) counts. The database is let go before each request, so a
    slow server never keeps the web page waiting.
    """
    tc = tc or client(c)
    if tc is None:
        return 0, 0
    now = int(time.time())
    devices = tc.devices()
    if not isinstance(devices, list):
        raise TraccarError("Traccar did not return a device list.")

    checked = total_new = 0
    for d in devices:
        uid = str(d.get("uniqueId") or "").strip()
        if not uid:
            continue
        did = PREFIX + uid
        name = (d.get("name") or uid).strip()
        if db.is_removed(c, did):
            continue
        _TRACCAR_ID[did] = d.get("id")
        db.upsert_device(c, did, name, source="gps", icon="motorbike")
        checked += 1
        # The first GPS tracker becomes what the app opens on, unless the owner chose otherwise:
        # a live bike is more useful on the first screen than a tag last seen hours ago.
        if not db.get_settings(c).get("default_device"):
            db.set_settings(c, {"default_device": did})

        last = _newest(c, did)
        c.commit()
        new, err, result = [], "", ""
        try:
            raw = tc.route(d.get("id"), (last + 1) if last else (now - BACKFILL_DAYS * 86400), now + 60)
            pts = _positions(raw)
            new = db.insert_points(c, did, pts)
            _note_silences(c, did, last, new)
            # answers to STATUS#, CXZT, WHERE# ... (see Traccar.command_results for why events)
            for res, ts in _command_answers(c, tc, d.get("id"), did, raw, now):
                _, wp = record_reply(c, did, ts, res, "net", tc, d.get("id"))
                new += db.insert_points(c, did, _where_point(c, did, wp, ts))
            result = f"ok {len(pts)}"
        except TraccarError as e:
            err, result = str(e), "error"

        if not err:
            _device_alarms(c, tc, d.get("id"), did, name, now)
        if result.startswith("ok"):
            result += f" {len(new)}"
        db.set_device_check(c, did, err, result)
        # Traccar's own status is more reliable than "did we just get a point":
        # a parked tracker with the engine off still reports, just rarely.
        if d.get("status"):
            c.execute("UPDATE devices SET gps_status=?, gps_heard=? WHERE id=?",
                      (d.get("status"), min(_iso_ts(d.get("lastUpdate")) or 0, now) or None, did))
        total_new += len(new)
        if new and on_new:
            on_new(did, name, sorted(new, key=lambda p: p["ts"]))
        c.commit()
    import events
    for d in devices:                      # held events nobody answered in time
        did = PREFIX + str(d.get("uniqueId") or "")
        row = c.execute("SELECT name FROM devices WHERE id=? AND removed=0", (did,)).fetchone()
        if row:
            events.settle_holds(c, did, row["name"])
    _watch_connection(c, devices, now)
    # each by itself, so a failed STATUS# round never stops the parked guard
    for job in (ask_status, guard_poll, _ask_parking_spot, _ask_in_doubt, _keep_interval, _late_positions, _whole_days):
        c.commit()
        try:
            job(c, tc, devices)
        except TraccarError:
            pass
    return checked, total_new


TAKEN_S = 600         # silent this long after a theft alert = the tracker was probably pulled out


def known(device_id):
    """Has a full round of this process seen this tracker? Only then can follow() ask for it."""
    return device_id in _TRACCAR_ID


def follow(c, tc=None, on_new=None, device=None):
    """Between two full rounds: the new positions of the trackers that are on the move (or of `device`), one
    small request each, so the bike on the map is seconds behind and not half a minute. Returns how many are new."""
    now, n = int(time.time()), 0
    for did, traccar_id in list(_TRACCAR_ID.items()):
        row = c.execute("SELECT name FROM devices WHERE id=? AND removed=0 AND archived=0", (did,)).fetchone()
        if not row or not (did == device if device else moving(c, did, now)):
            continue
        tc = tc or client(c)
        if tc is None:
            break
        last = _newest(c, did)
        if not last:
            continue
        c.commit()
        new = db.insert_points(c, did, _positions(tc.route(traccar_id, last + 1, now + 60)))
        _note_silences(c, did, last, new)
        n += len(new)
        if new and on_new:
            on_new(did, row["name"], new)
        c.commit()
    return n


def moving(c, did, now=None):
    """On the move: it rode in the last three minutes (a red light does not count as parked)."""
    now = now or time.time()
    return c.execute("SELECT 1 FROM points WHERE device_id=? AND ts>? AND ts<=? AND speed>=3 LIMIT 1",
                     (did, int(now) - 180, int(now) + 60)).fetchone() is not None


# ---------------------------------------------------------------- positions that arrive late
def _note_silences(c, did, last, new):
    """The tracker keeps the positions it could not send (no network) and sends them later, with their own old
    times. Asking only for "newer than the newest" would never see them, and the ride would miss that stretch.
    So every silence on the way is remembered and asked for again a few times (LATE_S)."""
    prev = c.execute("SELECT ts, lat, lon, speed FROM points WHERE device_id=? AND ts=? LIMIT 1", (did, last)).fetchone() if last else None
    gap, now, todo, found = max(30, 3 * on_seconds(c)), int(time.time()), _silences(c, did), False
    for p in new:
        if prev and p["ts"] - prev["ts"] > gap and now - p["ts"] < 86400 and p["lat"] is not None and prev["lat"] is not None \
                and (max(prev["speed"] or 0, p["speed"] or 0) >= 3      # it may have been there and back
                     or analysis.haversine(prev["lat"], prev["lon"], p["lat"], p["lon"]) > 60):
            a, found = max(prev["ts"], p["ts"] - 86400) + 1, True
            if todo and not todo[-1]["n"] and 0 <= p["ts"] - todo[-1]["a"] < 1800:      # a ride with many short ones: one question for all
                todo[-1].update(b=p["ts"] - 1, seen=now)
            else:
                todo.append({"a": a, "b": p["ts"] - 1, "n": 0, "seen": now})
        prev = p
    if found:
        _save_silences(c, did, todo)


def _silences(c, did):
    try:
        return json.loads(db.get_status(c).get(f"silences_{did}") or "[]")
    except ValueError:
        return []


def _save_silences(c, did, items):
    db.set_status(c, **{f"silences_{did}": json.dumps(items[-20:], separators=(",", ":"))})


def _late_positions(c, tc, devices):
    """Look again for what was sent late. It completes the path and the distance of that day; an old position
    is no news, so it raises no alert."""
    now = int(time.time())
    for d in devices:
        did = PREFIX + str(d.get("uniqueId") or "")
        todo = _silences(c, did)
        due = next((x for x in todo if now >= x["seen"] + LATE_S[x["n"]]), None)      # one request a round is enough
        if not due:
            continue
        c.commit()
        _add_late(c, did, _positions(tc.route(d.get("id"), due["a"], due["b"])))
        due["n"] += 1
        _save_silences(c, did, [x for x in todo if x["n"] < len(LATE_S)])


def _add_late(c, did, points):
    import garage
    got = db.insert_points(c, did, points)
    if got:
        db.set_status(c, **{f"roads_at_{did}": 0})   # today has new steps: their roads are not looked up yet (roads.py)
        print(f"[gps] {did}: {len(got)} position(s) arrived late")
        if did == garage.gps_device(c):              # more km than when an odometer was estimated
            garage.measure_again(c, sorted({datetime.date.fromtimestamp(p["ts"]) for p in got}))


def _whole_days(c, tc, devices):
    """Some positions come hours later: a tracker without network where it is parked sends its last ride the next
    morning. So a day is asked for as a whole when it is over, and again a day later. The days from before
    TagTrail looked for late positions follow one by one, today and the newest first."""
    now, one = int(time.time()), datetime.timedelta(days=1)
    today, kept = datetime.date.fromtimestamp(now), db.setting_float(c, "retention_days")
    for d in devices:
        did = PREFIX + str(d.get("uniqueId") or "")
        key = f"whole_wait_{did}"
        if db.is_removed(c, did) or now < float(db.get_status(c).get(key) or 0) or moving(c, did, now):
            continue
        first = c.execute("SELECT MIN(ts) FROM points WHERE device_id=?", (did,)).fetchone()[0]
        if not first:
            continue
        asked = {r["day"]: r["asked"] for r in c.execute("SELECT day, asked FROM whole_days WHERE device_id=?", (did,))}

        def due(day):
            last, over = asked.get(day.isoformat()), track.midnight(day + one)
            if last is None:
                return not asked or now >= over + WHOLE_H[0] * 3600
            return any(last < over + h * 3600 <= now for h in WHOLE_H)
        days = (today - datetime.date.fromtimestamp(first)).days + 1
        day = next((x for x in (today - n * one for n in range(min(days, int(kept if kept > 0 else 400)))) if due(x)), None)
        db.set_status(c, **{key: now + 900})         # nothing to do, or the server refuses: look again later
        c.commit()
        if day:
            _add_late(c, did, _positions(tc.route(d.get("id"), track.midnight(day), min(track.midnight(day + one) - 1, now + 60))))
            c.execute("INSERT OR REPLACE INTO whole_days(device_id, day, asked) VALUES (?,?,?)", (did, day.isoformat(), now))
            db.set_status(c, **{key: 0})


# ---------------------------------------------------------------- the exact parking place
def _last_fix(c, did):
    """The newest real GPS fix of a tracker."""
    return next(iter(db.points_around(c, did, int(time.time()) + 60, -1)), None)


def _ask_parking_spot(c, tc, devices):
    """A ride has just ended. With the key off this tracker's GPS sleeps at once, so its last report can be a
    few hundred metres before the place where the bike now stands. WHERE# gives the last spot its GPS saw,
    and that is where it was parked (_where_point). STATUS# goes with it: the engine state then follows
    the key within a minute, not at the next ten-minute round. At most three times per ride."""
    now = int(time.time())
    for d in devices:
        did = PREFIX + str(d.get("uniqueId") or "")
        f = _last_fix(c, did) if d.get("status") == "online" and not db.is_removed(c, did) else None
        if not f or (f.get("speed") or 0) < 3 or not max(40, 3 * on_seconds(c)) <= now - f["ts"] <= 3600:
            continue
        key = f"spot_ask_{did}"
        try:
            asked = json.loads(db.get_status(c).get(key) or "{}")
        except ValueError:
            asked = {}
        if asked.get("fix") != f["ts"]:
            asked = {"fix": f["ts"], "n": 0, "at": 0}
        if asked["n"] >= 3 or now - asked["at"] < 60:
            continue
        db.set_status(c, **{key: json.dumps({**asked, "n": asked["n"] + 1, "at": now})})
        c.commit()
        _ask_status_now(c, tc, d.get("id"), did)
        tc.send_command(d.get("id"), "custom", {"data": "WHERE#"})
        print(f"[gps] {did}: the ride ended, asked where it was parked")


def _where_point(c, did, wp, reply_ts):
    """What a WHERE# answer adds to the trail: [point] or []. A fix the GPS has right now is stored when it says
    something new. A sleeping GPS gives the last spot it saw: after a ride that is the parking place, reached
    some seconds after the last report, and it is stored as such. Anything else is old news."""
    if not wp:
        return []
    db.set_status(c, **{f"where_{did}": json.dumps({"ts": int(reply_ts), "live": bool(wp["extra"].get("valid")),
                                                    "lat": wp["lat"], "lon": wp["lon"]}, separators=(",", ":"))})
    if wp["extra"].get("valid"):
        return [wp] if _fix_worth_storing(c, did, wp) else []
    f = _last_fix(c, did)
    if not f or (f.get("speed") or 0) < 3 or wp["accuracy"] > 30 or not 0 < reply_ts - f["ts"] < 86400:
        return []
    v, every = f["speed"] / 3.6, max(on_seconds(c), _config(c, did).get("t1") or 30)     # until its next report was due
    d = track.dist(f, wp)
    if d > 1.5 * v * every + 60:                     # further than it can have come: positions are missing in between
        return []
    ts = f["ts"] + max(1, min(every, round(d / max(0.6 * v, 3))))
    return [{**wp, "ts": min(ts, int(reply_ts)), "speed": 0.0, "extra": {"valid": True, "src": "where", "parked": True}}]


# ---------------------------------------------------------------- how often it reports while riding
def _config(c, did):
    """The tracker's settings as it last reported them (save_config)."""
    row = c.execute("SELECT config FROM devices WHERE id=?", (did,)).fetchone()
    try:
        return json.loads(row["config"]) if row and row["config"] else {}
    except ValueError:
        return {}


def _keep_interval(c, tc, devices):
    """The factory setting is one position every 30 seconds with the engine on: at 40 km/h that is one every
    330 metres, too far apart to see the turns of a road. Tell the tracker the interval chosen in TagTrail
    (10 seconds unless changed) until it confirms it, less and less often if it never does."""
    want, now = on_seconds(c), int(time.time())
    for d in devices:
        did = PREFIX + str(d.get("uniqueId") or "")
        cfg = _config(c, did)
        if d.get("status") != "online" or cfg.get("t1") == want or db.is_removed(c, did):
            continue
        key = f"interval_ask_{did}"
        try:
            asked = json.loads(db.get_status(c).get(key) or "{}")
        except ValueError:
            asked = {}
        n = asked.get("n", 0) if asked.get("want") == want else 0
        if n and now - asked["at"] < (600, 3600, 6 * 3600, 86400)[min(n, 4) - 1]:
            continue
        db.set_status(c, **{key: json.dumps({"want": want, "n": n + 1, "at": now})})
        c.commit()
        text = f"TIMER,{want},{cfg.get('t2') or SAVER_LEVELS[0][2]}#"
        tc.send_command(d.get("id"), "custom", {"data": text})
        _timer_sent(c, did, text)
        print(f"[gps] {did}: asked for a position every {want} s while riding ({text})")


def _watch_connection(c, devices, now):
    """Two silent ways to lose a bike, both told once:
    - the tracker drops off the internet for `offline_alert_min` (SIM pulled, tracker smashed
      or its battery flat) - urgent while parked, since that is what a thief does;
    - the tracker disappears from the Traccar account (the free demo servers are wiped now and
      then) - TagTrail would otherwise just stop hearing from it."""
    import events
    s = db.get_settings(c)
    st = db.get_status(c)
    limit = _num(s.get("offline_alert_min"), 30) * 60
    # after a gap of our own (board off, Traccar down) the clock starts again: nobody looked, so
    # nobody knows how long the tracker was silent
    blind = now - int(float(st.get("conn_checked") or 0)) > 300
    db.set_status(c, conn_checked=now)
    seen = set()
    for d in devices:
        did = PREFIX + str(d.get("uniqueId") or "")
        if db.is_removed(c, did):
            continue
        seen.add(did)
        row = c.execute("SELECT name, state, config, archived FROM devices WHERE id=?", (did,)).fetchone()
        if not row or row["archived"]:
            continue
        key = f"offline_since_{did}"
        if d.get("status") == "online":
            if st.get(f"offline_told_{did}") == "1":
                events.emit(c, did, None, "online", now, f"{row['name']}: tracker back online")
                # it may have lost its settings while dead: let the saver and auto-arm set them again
                db.set_status(c, **{f"saver_{did}": "", f"saver_at_{did}": 0, f"armtry_{did}": 0, f"armtries_{did}": 0})
            db.set_status(c, **{key: 0, f"offline_told_{did}": "0"})
            continue
        since = int(float(st.get(key) or 0))
        if not since or blind:
            db.set_status(c, **{key: now})
            continue
        # Traccar says "unknown"/"offline" as soon as the link drops, but it may still hear a report
        heard = _iso_ts(d.get("lastUpdate")) or 0
        if since < heard <= now:
            since = heard
            db.set_status(c, **{key: since})
        try:
            state = json.loads(row["state"]) if row["state"] else {}
        except ValueError:
            state = {}
        # Parked on its own cell it reports only every T2 and drops its link in between. One missed
        # report is normal there, two are not - unless it was moved just before it went silent.
        try:
            t2 = int(json.loads(row["config"] or "{}").get("t2") or 0)
        except (ValueError, TypeError):
            t2 = 0
        moved = int(float(st.get(f"moved_{did}") or 0))
        touched = 0 <= since - moved < 1800
        # Gone silent soon after a theft alert, engine on or off: that is a tracker being pulled out,
        # not a road without signal. Told sooner, and always as urgent.
        taken = c.execute("SELECT 1 FROM alerts WHERE device_id=? AND event IN ('away','parkmove','parkmovelow','watch') "
                          "AND ts BETWEEN ? AND ? LIMIT 1", (did, since - 3600, since + 60)).fetchone() is not None
        quiet_for = 0 if touched else 2 * t2 + 300 if state.get("source") == "battery" else t2 + 900
        need = 0 if limit <= 0 else min(limit, TAKEN_S) if taken else max(limit, quiet_for)
        if need > 0 and now - since >= need and st.get(f"offline_told_{did}") != "1":
            db.set_status(c, **{f"offline_told_{did}": "1"})
            parked = state.get("acc") is False
            # its own small cell was nearly empty: it switched itself off, nobody took it
            flat = parked and not touched and state.get("source") == "battery" and (state.get("volts") or 9) < 3.65
            last = c.execute("SELECT lat, lon FROM points WHERE device_id=? AND lat IS NOT NULL ORDER BY ts DESC LIMIT 1",
                             (did,)).fetchone()
            events.emit(c, did, None, "offline" if taken or (parked and not flat) else "offlinelow", now,
                        f"{row['name']}: tracker offline for {round((now - since) / 60)} min"
                        + (" right after a theft alert - the tracker may have been pulled out" if taken
                           else f" - its own battery was nearly empty ({state['volts']:.2f} V), it charges on the next ride" if flat
                           else " right after the bike was touched - check it now" if parked and touched
                           else " while parked - check the bike" if parked else ""),
                        last["lat"] if last else None, last["lon"] if last else None)
    # known trackers the Traccar account no longer lists
    for r in c.execute("SELECT id, name FROM devices WHERE source='gps' AND removed=0 AND archived=0").fetchall():
        key = f"missing_since_{r['id']}"
        if r["id"] in seen:
            if st.get(key):
                db.set_status(c, **{key: 0})
            continue
        since = int(float(st.get(key) or 0))
        if not since:
            db.set_status(c, **{key: now})
        elif now - since >= 600 and st.get(f"missing_told_{r['id']}") != str(since):
            db.set_status(c, **{f"missing_told_{r['id']}": str(since)})
            events.emit(c, r["id"], None, "system", now,
                        f"{r['name']} is no longer on the Traccar server - the free demo servers are wiped now and then. "
                        f"Add it again there with IMEI {unique_id(r['id'])} (same account), and TagTrail picks it up.")


def _command_answers(c, tc, traccar_id, did, route_positions, now):
    """Every command answer since the last one seen, from three places (duplicates are
    dropped by the replies table): commandResult events, the route positions, and the
    single newest position. Returns [(text, unix time it arrived)]."""
    key = f"answers_since_{did}"
    since = int(float(db.get_status(c).get(key, "0") or 0)) or now - 3600
    found = []
    try:
        for e in tc.command_results(traccar_id, since - 5, now + 60) or []:
            res = (e.get("attributes") or {}).get("result")
            ts = _iso_ts(e.get("eventTime"))
            if res and ts:
                found.append((str(res), ts))
    except TraccarError:
        pass                                     # an older Traccar without the events report
    for r in route_positions or []:
        res = (r.get("attributes") or {}).get("result")
        ts = _iso_ts(r.get("deviceTime") or r.get("serverTime")) or _ts(r)
        if res and ts:
            found.append((str(res), ts))
    try:
        for r in tc.latest(traccar_id) or []:
            res = (r.get("attributes") or {}).get("result")
            ts = _iso_ts(r.get("deviceTime") or r.get("serverTime"))
            if res and ts and ts >= since - 5:
                found.append((str(res), ts))
    except TraccarError:
        pass
    if found:
        db.set_status(c, **{key: max(ts for _, ts in found)})
    else:
        db.set_status(c, **{key: max(since, now - 3600)})
    return sorted(set(found), key=lambda x: x[1])


def _device_alarms(c, tc, traccar_id, did, name, now):
    """Pass on every alarm the tracker pushed since the last look (see Traccar.alarms).
    Alarms that also came with a fresh position are deduplicated in events.device_alarm."""
    key = f"alarms_since_{did}"
    since = int(float(db.get_status(c).get(key, "0") or 0)) or now - 600
    try:
        found = tc.alarms(traccar_id, since + 1, now + 60) or []
    except TraccarError:
        return 0                                 # an older Traccar without the events report
    newest = since
    last = c.execute("SELECT lat, lon FROM points WHERE device_id=? AND lat IS NOT NULL ORDER BY ts DESC LIMIT 1",
                     (did,)).fetchone()
    import events
    for e in sorted(found, key=lambda e: str(e.get("eventTime") or "")):
        ts = _iso_ts(e.get("eventTime"))
        if not ts:
            continue
        newest = max(newest, ts)
        if e.get("type") in ("ignitionOn", "ignitionOff"):
            # The ignition seen in a heartbeat. Some GT06 clones report it wrongly, so it is not
            # announced as it is: ask STATUS# at once, and its ACC answer (seconds later) raises
            # the engine alert as usual. A key turned on a parked bike is known in seconds,
            # instead of at the next 10-minute STATUS# round.
            _ask_status_now(c, tc, traccar_id, did)
            continue
        alarm = (e.get("attributes") or {}).get("alarm")
        if not alarm:
            continue
        print(f"[gps] {did}: alarm {alarm}")
        events.device_alarm(c, did, name, str(alarm), ts, last["lat"] if last else None,
                            last["lon"] if last else None)
    db.set_status(c, **{key: max(newest, now - 600)})
    return len(found)


def ask_status_soon(c, did, force=False):
    """STATUS# for a tracker known only by its TagTrail id. Never raises: the caller is an alert
    check. `force` skips the once-a-minute limit (a possible theft is waiting for the answer)."""
    key = f"status_ask_{did}"
    if not force and time.time() - float(db.get_status(c).get(key, "0") or 0) < 60:
        return False
    try:
        tc = client(c)
        match = next((d for d in tc.devices() if str(d.get("uniqueId")) == unique_id(did)), None) if tc else None
        return bool(match) and _ask_status_now(c, tc, match.get("id"), did, force)
    except TraccarError:
        return False


def _ask_status_now(c, tc, traccar_id, did, force=False):
    """Send STATUS# right away (at most once a minute per tracker)."""
    key = f"status_ask_{did}"
    if not force and time.time() - float(db.get_status(c).get(key, "0") or 0) < 60:
        return False
    db.set_status(c, **{key: int(time.time())})
    c.commit()                # the database is not held while Traccar is asked
    try:
        tc.send_command(traccar_id, "custom", {"data": "STATUS#"})
        print(f"[gps] {did}: asked STATUS# to check the engine")
        return True
    except TraccarError:
        return False


def _ask_in_doubt(c, tc, devices):
    """The reports of a ride have stopped, or a parked bike moves: the last word on the engine may be wrong now, so
    ask at once and not at the next ten-minute round. At most once a minute, and six times for one doubt."""
    import livestate
    for d in devices:
        did = PREFIX + str(d.get("uniqueId") or "")
        n = livestate.look(c, did).get(did) if d.get("status") == "online" else None
        if not n or not n["ask"]:
            continue
        key, about = f"doubt_{did}", [n["key"], n["said"], n["seen"] if n["key"] != "checking" else None]
        try:
            asked = json.loads(db.get_status(c).get(key) or "{}")
        except ValueError:
            asked = {}
        times = asked.get("n", 0) if asked.get("about") == about else 0
        if times < 6 and _ask_status_now(c, tc, d.get("id"), did):
            db.set_status(c, **{key: json.dumps({"about": about, "n": times + 1})})


def waiting(c, seconds=20):
    """Has a tracker been asked for its status just now, without an answer yet? It takes a few seconds to come, and
    the collector then looks again soon, not after a whole round."""
    st, now = db.get_status(c), time.time()
    for r in c.execute("SELECT id, state FROM devices WHERE source='gps' AND removed=0 AND archived=0").fetchall():
        asked = _num(st.get(f"status_ask_{r['id']}"), 0)
        try:
            said = json.loads(r["state"] or "{}").get("ts") or 0
        except ValueError:
            said = 0
        if 0 <= now - asked < seconds and said < asked:
            return True
    return False


def _iso_ts(raw):
    if not raw:
        return None
    try:
        import datetime
        return int(datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def backfill_from_replies(c):
    """Read the settings and status out of replies stored before TagTrail knew how to,
    oldest first, for any tracker whose record is still empty. Safe to run every start."""
    for d in c.execute("SELECT id FROM devices WHERE source='gps' AND (config='' OR state='')").fetchall():
        for r in c.execute("SELECT ts, text FROM tracker_replies WHERE device_id=? ORDER BY ts", (d["id"],)).fetchall():
            save_config(c, d["id"], r["ts"], r["text"])
            if parse_status(r["text"]):
                row = c.execute("SELECT state FROM devices WHERE id=?", (d["id"],)).fetchone()
                if not row["state"] or json.loads(row["state"]).get("ts", 0) < r["ts"]:
                    st = parse_status(r["text"])
                    st.update(ts=int(r["ts"]), raw=r["text"][:300])
                    c.execute("UPDATE devices SET state=? WHERE id=?", (json.dumps(st, separators=(",", ":")), d["id"]))


def test(url, user, password):
    """Check one set of Traccar details. Returns a list of trackers found."""
    tc = Traccar(url, user, password)
    devices = tc.devices()
    if not isinstance(devices, list):
        raise TraccarError("Traccar did not return a device list.")
    return [{"id": d.get("id"), "uniqueId": d.get("uniqueId"), "name": d.get("name"),
             "status": d.get("status"), "lastUpdate": d.get("lastUpdate")} for d in devices]


# ---------------------------------------------------------------- commands
COMMANDS = {
    # label shown in the app        Traccar command type
    "position":   ("Ask for position now", "positionSingle"),
    "engine_off": ("Cut the engine",       "engineStop"),
    "engine_on":  ("Release the engine",   "engineResume"),
    "alarm":      ("Sound the alarm",      "alarmArm"),
}


# ---------------------------------------------------------------- SMS commands
# Commands the tracker understands over SMS, for a GT06 device (TrackerKing EC33 and the
# many clones that share its firmware). The server never sends these: the phone does, so
# the app turns each one into an sms: link with the number and the text already filled in.
# That way a command works even when the tracker has no data, which is exactly when you
# need it most.
SMS_COMMANDS = [
    # group,     key,          label,                   text,                  note
    ("Where is it", "where",   "Position",              "WHERE#",              "Latitude and longitude. Same as Locate now; the card turns it into a Google Maps link."),
    ("Where is it", "url",     "Google Maps link",      "URL#",                "A ready-made maps link. Some firmware only answers this one by SMS - if Send brings nothing back, use SMS or just tap the address on the card."),
    ("Check it",    "status",  "Status",                "STATUS#",             "Power, data link, GPS fix, ignition, signal."),
    ("Check it",    "info",    "Full settings",         "CXZT",                "Firmware, IMEI, server, APN, timezone, intervals."),
    ("Check it",    "server?", "Which server?",         "SERVER#",             "Where the tracker is currently sending its data."),
    ("Data (APN)",  "apn_robi",      "APN: Robi / Airtel", "APN,internet,,#",  "Set this once, for the SIM in the tracker."),
    ("Data (APN)",  "apn_gp",        "APN: Grameenphone",  "APN,gpinternet,,#", ""),
    ("Data (APN)",  "apn_bl",        "APN: Banglalink",    "APN,blweb,,#",     ""),
    ("Data (APN)",  "apn_teletalk",  "APN: Teletalk",      "APN,gprsunlimited,,#", ""),
    ("How often",   "t_park5", "Engine on {t1} s, off 5 min", "TIMER,{t1},300#", "Parked: one report every 5 minutes. Kinder to the tracker's own battery."),
    ("How often",   "t_park15","Engine on {t1} s, off 15 min","TIMER,{t1},900#", "Parked: one report every 15 minutes. The small battery lasts longest."),
    ("How often",   "t_norm",  "Engine on 30 s, off 30 s",  "TIMER,30,30#",    "The factory setting. With 30 seconds the turns of a road are missed."),

    ("Time",        "tz_bd",   "Time zone: Bangladesh", "TIMEZONE,E,6,0#",     "UTC+6."),

    ("Anti-theft",  "arm",     "Arm 1 min after key off", "DEFENSE,1#",       "The shock alarm only works when armed (STATUS# says Defense:ON). The tracker arms itself this long after the key goes off."),
    ("Anti-theft",  "senalm",  "Shock alarm on (internet)", "SENALM,ON,0#",   "A knock on the parked bike sends an alarm over the internet - TagTrail turns it into a loud Moving-while-parked alert. No SMS cost."),
    ("Anti-theft",  "sends",   "GPS on 5 min after a knock", "SENDS,5#",      "After a knock the GPS stays awake 5 minutes, so the guard sees where the bike is going. Longer drains the tracker's own battery faster."),
    ("Anti-theft",  "moving",  "Moved 100 m alarm (internet)", "MOVING,ON,100,0#", "The tracker's own second line: it raises an alarm by itself when it ends up 100 m from where it was armed, even if TagTrail misses the knock."),
    ("Anti-theft",  "batalm",  "Own battery low alarm (internet)", "BATALM,ON,0#", "The tracker says when its own battery is nearly empty, so a dark tracker never comes as a surprise."),
    ("Anti-theft",  "poweralm","Power cut alarm (internet)", "POWERALM,ON,0,10,10#", "Only if the red wire goes straight to the bike battery. With the red wire on the key, every key-off would look like a cut (TagTrail ignores those while the key is off)."),
    ("Anti-theft",  "sleepnet","Stay online while asleep", "SZCS#SLPDISCONNECT=0", "Keeps the internet link while the tracker sleeps, so alarms and commands still get through. Usually already so; check with CXCS#SLPDISCONNECT."),
    ("Anti-theft",  "arm?",    "Check alarm settings",  "SENALM#",             "Should answer SENALM:ON,GPRS. Send DEFENSE# too: it should answer DEFENSE:1."),
]

# Never sent from TagTrail - not by a button, not from the "your own command" box. A wrong tap
# would wipe the server address, and the tracker would stop reporting until it is set up again
# by hand. When one is really needed, the owner sends it by SMS from the phone.
BLOCKED = ("FACTORY", "RESET", "RESTORE", "FORMAT", "INIT")


def is_blocked(text):
    t = (text or "").strip().upper()
    return any(t.startswith(b) for b in BLOCKED)


def sms_catalogue(c):
    """The SMS commands to show in the app, with the two server switches built from
    the user's own settings so the addresses are never typed by hand."""
    s = db.get_settings(c)
    host, port = _server_parts(s.get("traccar_url", ""), s.get("traccar_port", "5023"))
    alt_name = (s.get("sms_alt_name") or "the maker's platform").strip()
    alt = (s.get("sms_alt_server") or "").strip()
    servers = []
    a_host, a_port = "", ""
    if alt and "," in alt:
        a_host, a_port = [x.strip() for x in alt.split(",", 1)]
    # GT06 firmware keeps ONE server: SERVER,0 = by IP, SERVER,1 = by domain name.
    # Sending both just overwrites the first, so there is no "both" command. To feed
    # TagTrail and the maker's app together, run deploy/gt06-tee.py on the Traccar
    # server (see ORACLE_TRACCAR_SETUP.md) and point the tracker there.
    tee = (s.get("tee_public_server") or "").replace(":", ",").strip()
    if tee and "," in tee:
        t_host, t_port = [x.strip() for x in tee.split(",", 1)]
        servers.append({"group": "Server", "key": "srv_tee",
                        "label": f"Send to both apps (proxy {t_host}:{t_port})",
                        "text": f"SERVER,{'0' if _is_ip(t_host) else '1'},{t_host},{t_port},0#",
                        "note": f"Points the tracker at the gt06-tee proxy on the board, which copies every report "
                                f"to your Traccar AND {alt_name}. Both apps work. If the board or its internet is "
                                f"down, neither gets reports - use \"Send to my server\" to go direct again."})
    if host:
        mode = "0" if _is_ip(host) else "1"
        servers.append({"group": "Server", "key": "srv_mine", "label": f"Send to my server ({host})",
                        "text": f"SERVER,{mode},{host},{port},0#",
                        "note": f"Points the tracker at the server TagTrail reads. It should answer SERVER_OK. "
                                f"If gt06-tee runs on that server, {alt_name} keeps getting positions too."})
    if a_host:
        servers.append({"group": "Server", "key": "srv_alt", "label": f"Send to {alt_name} only",
                        "text": f"SERVER,0,{a_host},{a_port},0#",
                        "note": f"Returns the tracker to {alt_name}. TagTrail stops getting positions."})
    t1 = str(on_seconds(c))
    rest = [{"group": g, "key": k, "label": l.replace("{t1}", t1), "text": t.replace("{t1}", t1), "note": n} for g, k, l, t, n in SMS_COMMANDS]
    return servers + rest


def _is_ip(host):
    parts = host.split(".")
    return len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts)


def _server_parts(url, port):
    """https://traccar.example.com:8082 -> ('traccar.example.com', <protocol port>)"""
    host = (url or "").strip()
    for p in ("https://", "http://"):
        if host.startswith(p):
            host = host[len(p):]
    host = host.split("/")[0].split(":")[0].strip()
    try:
        port = str(int(str(port).strip()))
    except (TypeError, ValueError):
        port = "5023"
    return host, port


# ---------------------------------------------------------------- the tracker's own status report
# This tracker (GT06 firmware, TrackerKing EC33) does not put its supply voltage or power
# mode in its GPRS position packets - only in its reply to STATUS#. So TagTrail asks for
# STATUS# over the data link every few minutes and reads the reply, which comes back
# through Traccar as a `result`. A typical reply:
#
#   Charging:12.1V;GPRS:Link Up;NW Signal Level:strong;PPP_STATE:1;GPS+BD:OFF;
#   ACC:OFF;Defense:OFF;PWRMD:2;
#   Only battery:4.00V;GPRS:Link Down; ...                (12 V wire disconnected or cut)
import re

_STATUS_FIELDS = re.compile(r"([A-Za-z_+ ]+):([^;]*)")


def parse_status(text):
    """Turn a STATUS# reply into readings. Unknown fields are ignored, so a different
    firmware still yields whatever it shares."""
    if not text or ";" not in text:
        return None
    # The CXZT settings reply also has "gps:1; ... acc:off;" in it, but its gps:1 means "GPS
    # enabled", not "fixed", and it says nothing about power or the alarm. Read as a STATUS#
    # it wiped those from the card (shock alarm "unknown", GPS "asleep"). Only real STATUS#
    # replies count.
    if re.search(r"\bIMEI:|_v\d+|\bApn:|SERVER", text, re.I) or not re.search(r"GPRS:|Defense:|PWRMD:|battery:|Charging:", text, re.I):
        return None
    raw = {k.strip().lower(): v.strip() for k, v in _STATUS_FIELDS.findall(text)}
    out = {}
    for key, src in (("charging", "bike"), ("only battery", "battery")):
        if key in raw:
            m = re.search(r"([\d.]+)\s*V", raw[key], re.I)
            out["source"] = src                         # where the tracker is drawing power from
            if m:
                out["volts"] = float(m.group(1))
    if "acc" in raw:
        out["acc"] = raw["acc"].upper() == "ON"
    gps_key = next((k for k in raw if k.startswith("gps")), None)
    if gps_key:
        v = raw[gps_key].upper()
        out["gps"] = "fixed" if v.startswith("FIX") else "on" if v.startswith("ON") else "off"
        m = re.search(r"SVS Used in fix:(\d+)", text, re.I)
        if m:
            out["sats"] = int(m.group(1))
    if "pwrmd" in raw:
        try:
            out["pwrmd"] = int(raw["pwrmd"])            # 2 = sleeps with ignition off (factory); lower = stays awake
        except ValueError:
            pass
    if "gprs" in raw:
        out["data"] = raw["gprs"].lower().replace("link ", "")
    if "nw signal level" in raw:
        out["signal"] = raw["nw signal level"].lower()
    if raw.get("defense", "").upper() in ("ON", "OFF"):     # "DEFENSE:1;" is the arming delay, not the state
        out["armed"] = raw["defense"].upper() == "ON"
    return out or None


_WHERE = re.compile(r"Lat:\s*([NS])?\s*(-?[\d.]+).*?Lon:\s*([EW])?\s*(-?[\d.]+)(?:.*?Speed:\s*([\d.]+))?(?:.*?DateTime:\s*([\d-]+ [\d:]+))?", re.I | re.S)


def parse_where(text, reply_ts):
    """WHERE# reply -> a point. Examples:
         Current position!Lat:N23.700,Lon:E90.400,Course:0,Speed:0
         Last position!Lat:N23.700,Lon:E90.400,Course:81,Speed:0
         Lat:N23.700,Lon:E90.400,Course:0,Speed:0,DateTime:2026-01-01 12:00:00
    The tracker says "Current" when the GPS just fixed and "Last" when the GPS is asleep and
    it is giving the last known spot. A "Last" reply, or a DateTime more than two minutes
    older than the reply, is marked valid=False so it is never shown as a fresh "now"."""
    m = _WHERE.search(text or "")
    if not m:
        return None
    lat, lon = float(m.group(2)), float(m.group(4))
    if (m.group(1) or "").upper() == "S":
        lat = -abs(lat)
    if (m.group(3) or "").upper() == "W":
        lon = -abs(lon)
    if abs(lat) < 0.001 and abs(lon) < 0.001:
        return None
    fix_ts = int(reply_ts)
    if m.group(6):
        try:
            fix_ts = int(time.mktime(time.strptime(m.group(6), "%Y-%m-%d %H:%M:%S")))
        except ValueError:
            pass
    says_last = re.search(r"\blast\s+position", text or "", re.I) is not None
    fresh = not says_last and abs(int(reply_ts) - fix_ts) <= 120
    places = min(len(x.partition(".")[2]) for x in (m.group(2), m.group(4)))     # 22.817 is exact to 100 m only
    return {"ts": fix_ts, "lat": lat, "lon": lon, "alt": None, "accuracy": max(10.0, 111000 / 10 ** places), "own_report": 0, "semantic": None,
            "speed": float(m.group(5)) if m.group(5) else None, "course": None,
            "extra": {"valid": fresh, "src": "where"}}


# What the tracker says about its own settings, from three kinds of reply:
#   CXZT    EC33MX_TrackerKing_LA_2PRO2IP_ZKW_v01; IMEI:867...; IP:39.109.70.77 Port:8011; gps:0;
#           T1:30; T2:30; Vol:12.0V; Apn:internet; timezone:E6 00; acc:off; SP:180; GSM:LTE;
#   SERVER  SERVER_OK,Currently in use Server:1,demo.traccar.org,5023,0;
#   STATUS  ...;PWRMD:2;
def parse_config(text):
    t = text or ""
    out = {}
    m = re.search(r"Server:\s*(\d)\s*,\s*([^,;\s]+)\s*,\s*(\d+)", t, re.I)
    if m:
        out.update(server=m.group(2), port=int(m.group(3)), server_by="name" if m.group(1) == "1" else "IP")
    m = re.search(r"ACC\s*ON\s*:\s*(\d+)\s*s?\s*,\s*ACC\s*OFF\s*:\s*(\d+)", t, re.I)   # TIMER reply
    if m:
        out.update(t1=int(m.group(1)), t2=int(m.group(2)))
    m = re.search(r"\bIP:\s*([^\s;]+)\s*Port:\s*(\d+)", t, re.I)
    if m:
        out.update(server=m.group(1), port=int(m.group(2)))
    m = re.match(r"\s*([A-Za-z0-9_.-]*_v\d+[A-Za-z0-9_.-]*)\s*;", t)
    if m:
        out["firmware"] = m.group(1)
    for key, pat in (("imei", r"IMEI:\s*(\d{14,16})"), ("apn", r"Apn:\s*([^;]*)"), ("timezone", r"timezone:\s*([^;]*)"),
                     ("t1", r"\bT1:\s*(\d+)"), ("t2", r"\bT2:\s*(\d+)"), ("sp", r"\bSP:\s*(\d+)"),
                     ("network", r"GSM:\s*([^;]*)"), ("pwrmd", r"PWRMD:\s*(\d)")):
        m = re.search(pat, t, re.I)
        if m:
            v = m.group(1).strip()
            out[key] = int(v) if key in ("t1", "t2", "sp", "pwrmd") else v
    return out


def _timer_sent(c, device_id, text):
    """The tracker answers only TIMER_OK: remember what was asked (see _timer_ok)."""
    m = re.match(r"\s*TIMER\s*,\s*(\d+)\s*,\s*(\d+)\s*#", text, re.I)
    if not m:
        return None
    t1, t2 = int(m.group(1)), int(m.group(2))
    db.set_status(c, **{f"timer_sent_{device_id}": json.dumps({"t1": t1, "t2": t2, "ts": int(time.time())})})
    return t1


def _timer_ok(c, device_id, ts, text):
    """TIMER_OK says the last TIMER,T1,T2# was taken: the values are the ones sent."""
    if not re.search(r"\bTIMER_?OK\b", text or "", re.I):
        return {}
    try:
        sent = json.loads(db.get_status(c).get(f"timer_sent_{device_id}") or "{}")
    except ValueError:
        return {}
    if not sent or abs(int(ts) - sent.get("ts", 0)) > 900:
        return {}
    return {"t1": sent["t1"], "t2": sent["t2"]}


def save_config(c, device_id, ts, text):
    """Merge whatever settings this reply mentions into the device's record, each field with
    the time the tracker last confirmed it. Older replies never overwrite newer facts."""
    new = parse_config(text)
    new.update(_timer_ok(c, device_id, ts, text))
    if not new:
        return None
    row = c.execute("SELECT config FROM devices WHERE id=?", (device_id,)).fetchone()
    try:
        cfg = json.loads(row["config"]) if row and row["config"] else {}
    except ValueError:
        cfg = {}
    when = cfg.setdefault("_ts", {})
    for k, v in new.items():
        if int(ts) >= when.get(k, 0):
            cfg[k] = v
            when[k] = int(ts)
    c.execute("UPDATE devices SET config=? WHERE id=?", (json.dumps(cfg, separators=(",", ":")), device_id))
    return cfg


def record_reply(c, device_id, ts, text, via="net", tc=None, traccar_id=None):
    """Everything a tracker's answer can tell, whichever way it came (internet or SMS):
    keep it, read status and settings from it, and return a position if it holds one."""
    # A reply stamped in the future (a tracker clock or time zone off by hours) would make every
    # later STATUS# look "older" and be ignored - the card would stay stuck on old facts.
    ts = min(int(ts), int(time.time()) + 60)
    c.execute("INSERT OR IGNORE INTO tracker_replies(device_id, ts, text, via) VALUES (?,?,?,?)",
              (device_id, int(ts), str(text)[:600], via))
    st = save_status(c, device_id, ts, str(text), tc, traccar_id)
    save_config(c, device_id, ts, str(text))
    return st, parse_where(str(text), ts)


def save_status(c, device_id, ts, text, tc=None, traccar_id=None):
    """Keep the latest parsed STATUS# reply on the device row (a JSON blob), raise alerts
    for what changed, and put the power mode back if the tracker dropped the one chosen."""
    st = parse_status(text)
    if not st:
        return None
    row = c.execute("SELECT name, state, power_mode FROM devices WHERE id=?", (device_id,)).fetchone()
    try:
        prev = json.loads(row["state"]) if row and row["state"] else None
    except ValueError:
        prev = None
    if prev and prev.get("ts", 0) > time.time() + 300:   # stuck on a future time: start again
        prev = None
    if prev and prev.get("ts", 0) >= int(ts):          # an older reply arriving late changes nothing
        return prev
    # keep what this reply does not mention (a shorter firmware reply must not erase facts)
    if prev:
        st = {**{k: v for k, v in prev.items() if k not in ("ts", "raw")}, **st}
    st["ts"] = int(ts)
    st["raw"] = text[:300]
    # remember when the engine (ACC) last changed, so the card can say "Parked since ..." even
    # though this tracker sends the ignition state only in STATUS#, never with a position
    if st.get("acc") is not None:
        if prev and prev.get("acc") == st["acc"] and prev.get("acc_since"):
            st["acc_since"] = prev["acc_since"]
        else:
            st["acc_since"] = int(ts)
    # and since when every answer says that the GPS is on, or asleep: on for long with the key off, it never sleeps (livestate.py)
    if st.get("gps"):
        same = prev and prev.get("gps") and (prev["gps"] == "off") == (st["gps"] == "off")
        st["gps_since"] = (prev.get("gps_since") or prev["ts"]) if same else int(ts)
    c.execute("UPDATE devices SET state=? WHERE id=?", (json.dumps(st, separators=(",", ":")), device_id))
    # With power saving on, the GPS sleeps while the engine is off and wakes when the tracker
    # feels movement. Asleep -> awake with the key still off: let the guard ask WHERE# at its
    # fast rate for a few minutes, so a moved bike is seen at once (the alert itself still
    # needs the fixes to show real movement, or a knock alarm).
    if st.get("acc") is False and st.get("gps") in ("fixed", "on") and (not prev or prev.get("gps") == "off"):
        mark_moved(c, device_id, ts)
        print(f"[guard] {device_id}: GPS woke with the engine off - checking fast")
    try:
        auto_saver(c, device_id, st)
    except Exception as e:
        print(f"[saver] {e}")
    import events
    events.state_events(c, device_id, row["name"] if row else device_id, prev, st)
    if tc is not None and traccar_id is not None and row:
        keep_power_mode(c, device_id, row["power_mode"], st, tc, traccar_id)
    return st


def keep_power_mode(c, device_id, wanted, st, tc, traccar_id):
    """The tracker forgets its power mode after a reboot or a power cut (PWRMD goes back to
    the factory 2). If the owner chose "always on", put it back - over the data link, at most
    once every 30 minutes, so a tracker that refuses the command is not pestered."""
    mode = st.get("pwrmd")
    if mode is None or wanted not in ("awake", "save"):
        return False
    if db.get_settings(c).get("auto_power_mode", "0") != "1":   # owner sends it himself (the card offers it)
        return False
    want_awake = wanted == "awake"
    if (mode < 2) == want_awake:
        return False
    key = f"pwrmd_fix_{device_id}"
    if time.time() - float(db.get_status(c).get(key, "0") or 0) < 600:
        return False
    db.set_status(c, **{key: int(time.time())})
    try:
        tc.send_command(traccar_id, "custom", {"data": PWRMD_AWAKE if want_awake else PWRMD_SAVE})
        print(f"[gps] {device_id}: power mode was {mode}, sent {PWRMD_AWAKE if want_awake else PWRMD_SAVE}")
        return True
    except TraccarError:
        return False


def _fix_worth_storing(c, device_id, wp):
    """Keep a WHERE# fix only if it moved more than ~12 m from the last stored one, or more
    than 10 minutes passed. A bike parked for hours answers the same spot every poll; without
    this the trail would fill with thousands of identical points."""
    last = c.execute("SELECT ts, lat, lon, speed FROM points WHERE device_id=? AND lat IS NOT NULL "
                     "ORDER BY ts DESC LIMIT 1", (device_id,)).fetchone()
    if not last:
        return True
    if abs(wp["ts"] - last["ts"]) > 600 or (last["speed"] or 0) >= 3:        # or the end of a ride
        return True
    if '"cand"' in (db.get_status(c).get(f"park_spot_{device_id}") or ""):
        return True                              # a suspicious jump is waiting for this second fix
    return analysis.haversine(wp["lat"], wp["lon"], last["lat"], last["lon"]) > 12


def mark_moved(c, device_id, ts):
    """Remember the last moment a tracker is known to have moved, so the guard polls fast."""
    db.set_status(c, **{f"moved_{device_id}": int(ts)})


PARK_MOVE_KMH = 6     # a good fix this fast with the engine off is movement (GPS jitter stays under it)


def _good_fixes(c, device_id, limit=20):
    """The newest real GPS fixes, newest first. A mobile-tower guess (valid=false) can be
    hundreds of metres off, so it never counts as movement."""
    out = []
    for r in c.execute("SELECT ts, lat, lon, speed, extra FROM points WHERE device_id=? AND lat IS NOT NULL "
                       "ORDER BY ts DESC LIMIT ?", (device_id, limit)).fetchall():
        try:
            x = json.loads(r["extra"]) if r["extra"] else {}
        except (ValueError, TypeError):
            x = {}
        if x.get("valid") is False:
            continue
        out.append(r)
    return out


def _park_check(c, device_id, st, move_m, move_window, now):
    """Did the bike move while the engine is off? Compared with where it was parked, not
    only with the previous fix: a bike pushed slowly moves a few metres between two
    reports, which a fix-to-fix jump never sees.

    The parked spot is the newest good fix when the guard first sees this engine-off
    period (STATUS# acc_since). A good fix farther than `move_m` from it, or one with
    speed, raises the moved-while-parked alert; the spot then moves along with the bike,
    so a bike that keeps going raises a new alert every `move_m` (at most one per 2 min).

    A single fix is not proof: a GPS that has just woken up is easily 50-100 m off. The first
    far fix is only a candidate (and makes the guard ask every few seconds); the next one has
    to confirm it."""
    fixes = _good_fixes(c, device_id)
    if not fixes:
        return False
    newest = fixes[0]
    period = str(int(st.get("acc_since") or 0))
    key = f"park_spot_{device_id}"
    try:
        spot = json.loads(db.get_status(c).get(key) or "{}")
    except ValueError:
        spot = {}
    settling = spot.get("ts", 0) < newest["ts"] <= int(period) + 120     # the last metres of the ride
    if spot.get("period") != period or settling:      # a new engine-off period: remember the spot
        db.set_status(c, **{key: json.dumps({"period": period, "lat": newest["lat"], "lon": newest["lon"],
                                             "ts": newest["ts"]}, separators=(",", ":"))})
        return False
    cand = spot.get("cand")
    if newest["ts"] <= max(spot.get("ts", 0), cand or 0):           # nothing new since the last look
        online = c.execute("SELECT gps_status FROM devices WHERE id=?", (device_id,)).fetchone()["gps_status"] == "online"
        if not cand or now - spot.get("cand_at", now) < 240:
            return False
        if online:                                 # asked again and again, no second far fix: a stray
            del spot["cand"]
            spot["ts"] = newest["ts"]
            db.set_status(c, **{key: json.dumps(spot, separators=(",", ":"))})
            return False
        # it jumped and then went dark: do not wait for a confirmation that may never come
    confirmed = bool(cand)
    dist = analysis.haversine(spot["lat"], spot["lon"], newest["lat"], newest["lon"])
    fast = (newest["speed"] or 0) >= PARK_MOVE_KMH and now - newest["ts"] < move_window
    if dist <= move_m and not fast:
        if cand:                                   # back at its spot: the far fix was a stray
            del spot["cand"]
            db.set_status(c, **{key: json.dumps(spot, separators=(",", ":"))})
        return False
    if now - newest["ts"] < 600:
        mark_moved(c, device_id, newest["ts"])
    if not confirmed:
        spot.update(cand=newest["ts"], cand_at=int(now))
        db.set_status(c, **{key: json.dumps(spot, separators=(",", ":"))})
        return False
    db.set_status(c, **{key: json.dumps({"period": period, "lat": newest["lat"], "lon": newest["lon"],
                                         "ts": newest["ts"]}, separators=(",", ":"))})
    nm = c.execute("SELECT name FROM devices WHERE id=?", (device_id,)).fetchone()
    import events
    events.moved_alert(c, device_id, nm["name"] if nm else device_id, newest["ts"], newest["lat"], newest["lon"])
    print(f"[guard] {device_id}: moved {round(dist)} m while parked")
    return True


def guard_poll(c, tc, devices):
    """Smart parked guard. While the engine is off, TagTrail asks each connected tracker where
    it is - over the internet, free - at an interval that follows what is happening:

      moving            every `guard_move_sec` (default 15 s)
      parked and still  every `guard_base_min` (default 60 min)
      still a long time  every `guard_settled_min` (default 180 min)

    "Moving" means a movement-type alarm arrived (the tracker wakes on vibration and pushes
    one), or a good fix is more than `guard_move_m` from where the bike was parked (see
    _park_check) - set within the last `guard_move_window_min`. The owner's Locate now is instant and separate from this.

    With the engine on, the tracker reports on its own (TIMER T1), so the guard stays out."""
    s = db.get_settings(c)
    guard_on = s.get("guard_enabled", "1") == "1"
    base = _num(s.get("guard_base_min"), 60) * 60
    settled = _num(s.get("guard_settled_min"), 180) * 60
    settle_after = _num(s.get("guard_settle_hours"), 2) * 3600
    move_every = max(10.0, _num(s.get("guard_move_sec"), 15))
    move_m = _num(s.get("guard_move_m"), 40)
    move_window = _num(s.get("guard_move_window_min"), 3) * 60
    now = time.time()
    asked = 0
    for d in devices:
        did = PREFIX + str(d.get("uniqueId") or "")
        if db.is_removed(c, did):
            continue
        row = c.execute("SELECT state FROM devices WHERE id=?", (did,)).fetchone()
        try:
            st = json.loads(row["state"]) if row and row["state"] else {}
        except (ValueError, TypeError):
            st = {}
        engine_on = st.get("acc")
        if engine_on is None:                        # it never answered STATUS#: some trackers say it with a position
            ign = c.execute("SELECT extra FROM points WHERE device_id=? AND extra LIKE '%ignition%' "
                            "ORDER BY ts DESC LIMIT 1", (did,)).fetchone()
            try:
                engine_on = json.loads(ign["extra"]).get("ignition") if ign else None
            except (ValueError, TypeError):
                pass
        if engine_on is True:                        # riding: the next stop is a new parked spot
            db.set_status(c, **{f"park_spot_{did}": ""})
        if engine_on is not False:                   # running (reports on its own) or unknown
            continue

        # Movement is looked for on every tracker whose engine is off, connected or not: a
        # position the tracker sent by itself (TIMER T2) counts even if it is offline right now.
        pts = c.execute("SELECT ts, lat, lon FROM points WHERE device_id=? AND lat IS NOT NULL "
                        "ORDER BY ts DESC LIMIT 1", (did,)).fetchall()
        _park_check(c, did, st, move_m, move_window, now)
        if not guard_on:                             # the alert still works; only the asking is off
            continue
        moved_ts = float(db.get_status(c).get(f"moved_{did}", "0") or 0)

        panic = now < float(db.get_status(c).get(f"panic_until_{did}", "0") or 0)   # Panic button
        moving = (now - moved_ts) < move_window or panic
        if moving:
            interval = move_every
            if d.get("status") == "online":          # touched: is the engine being started? (at most once a minute)
                _ask_status_now(c, tc, d.get("id"), did)
        elif moved_ts and (now - moved_ts) > settle_after:
            interval = settled                       # still for a long time: back right off
        else:
            interval = base
        # Key off on a key-wired tracker = running on its small own battery. Once that is
        # getting low, ask at the slow rate while still: the armed shock alarm still wakes
        # it at once if the bike is touched, so nothing is missed - it just lasts longer.
        if not moving and st.get("source") == "battery" and (st.get("volts") or 9) < 3.75:
            interval = max(interval, settled)
        last_fix = pts[0]["ts"] if pts else 0
        last_ask = float(db.get_status(c).get(f"guard_ask_{did}", "0") or 0)
        if now - max(last_fix, last_ask) < interval:
            continue
        if d.get("status") != "online":              # only a connected tracker can be asked
            continue
        try:
            tc.send_command(d.get("id"), "custom", {"data": "WHERE#"})
            asked += 1
        except TraccarError:
            pass
        db.set_status(c, **{f"guard_ask_{did}": int(now)})
    return asked


# ---------------------------------------------------------------- auto battery saver
# Parked, the tracker lives on its own 300 mAh cell. Security costs almost nothing while it
# is still: the armed shock alarm wakes it the instant the bike is touched and pushes an
# alarm at once, whatever the report interval. What drains the cell is waking it up - the
# timed report (T2), our STATUS#/WHERE# questions, and the GPS staying on after a knock
# (SENDS). So as the cell empties, wake it less; never touch the alarm itself.
SAVER_STATUS_MIN = 30
SAVER_LEVELS = (          # (name, from %, T2 seconds, SENDS minutes)
    ("full",   60, 900,  3),
    ("saving", 30, 1800, 2),
    ("low",     0, 1800, 1),
)


def saver_level(pct, current=None):
    """The saver level for this battery %, with a 5% band so it does not flip back and forth."""
    for name, frm, t2, sends in SAVER_LEVELS:
        band = 5 if current and current != name else 0
        if pct >= frm + band:
            return name
    return SAVER_LEVELS[-1][0]


def auto_saver(c, device_id, st):
    """Send the tracker the report interval / GPS-after-knock time for its battery level, once
    per level change (at most every 30 min). Only while parked on its own cell."""
    s = db.get_settings(c)
    if s.get("auto_saver", "1") != "1" or st.get("acc") is not False or st.get("source") != "battery" \
            or st.get("volts") is None:
        return None
    pct = max(0, min(100, round((st["volts"] - 3.5) / 0.7 * 100)))
    status = db.get_status(c)
    cur = status.get(f"saver_{device_id}") or None
    lvl = saver_level(pct, cur)
    if lvl == cur or time.time() - float(status.get(f"saver_at_{device_id}", "0") or 0) < 1800:
        return None
    _, _, t2, sends = next(x for x in SAVER_LEVELS if x[0] == lvl)
    try:
        send_text(c, device_id, f"TIMER,{on_seconds(c)},{t2}#")
        send_text(c, device_id, f"SENDS,{sends}#")
    except Exception as e:
        print(f"[saver] {device_id}: {e}")
        return None
    db.set_status(c, **{f"saver_{device_id}": lvl, f"saver_at_{device_id}": int(time.time())})
    print(f"[saver] {device_id}: battery {pct}% -> {lvl}: report every {t2 // 60} min, GPS {sends} min after a knock")
    return lvl


def ask_status(c, tc, devices):
    """Send STATUS# over the data link to every connected tracker whose last reply is older
    than the set interval. Free and silent: no SMS. Returns how many were asked."""
    s = db.get_settings(c)
    try:
        every = float(s.get("status_poll_minutes", "10") or 0) * 60
    except ValueError:
        every = 600.0
    if every <= 0:
        return 0
    asked, now = 0, time.time()
    for d in devices:
        if d.get("status") != "online":
            continue
        did = PREFIX + str(d.get("uniqueId") or "")
        row = c.execute("SELECT state FROM devices WHERE id=?", (did,)).fetchone()
        last_ask = float(db.get_status(c).get(f"status_ask_{did}", "0") or 0)
        try:
            stt = json.loads(row["state"]) if row and row["state"] else {}
        except ValueError:
            stt = {}
        last_reply = stt.get("ts", 0)
        need = every
        if s.get("auto_saver", "1") == "1" and stt.get("acc") is False and stt.get("source") == "battery":
            need = max(every, SAVER_STATUS_MIN * 60)     # parked on its own cell: ask less often
        since = stt.get("acc_since") or 0
        if stt.get("acc") is False and stt.get("armed") is False and now - since < 3600:
            # Just parked and not armed yet. It arms itself a minute after the key goes off, so look again soon,
            # and every ten minutes until it is armed (state_events arms it). An armed tracker is left alone.
            tried = float(db.get_status(c).get(f"armtry_{did}", "0") or 0)
            need = min(need, 150 if last_reply - since < 120 or tried >= last_reply else 600)
        if now - max(last_ask, last_reply) < need:
            continue
        try:
            tc.send_command(d.get("id"), "custom", {"data": "STATUS#"})
            asked += 1
        except TraccarError:
            pass
        db.set_status(c, **{f"status_ask_{did}": int(now)})
    return asked


def locate(c, device_id):
    """Get a fresh GPS fix now. With power saving on, the GPS is asleep while the ignition is
    off and the tracker would answer with its last spot (or a mobile-tower guess), so wake the
    GPS first (power saving off), then ask for the position (WHERE#). The app waits for a fix newer
    than this moment and then calls locate_done(), which puts power saving back if it was on."""
    st = {}
    row = c.execute("SELECT state FROM devices WHERE id=?", (device_id,)).fetchone()
    try:
        st = json.loads(row["state"]) if row and row["state"] else {}
    except ValueError:
        st = {}
    send_text(c, device_id, "WHERE#")
    return {"sent_at": int(time.time()), "woke": False}


def locate_done(c, device_id):
    """After a Locate: put power saving back on, unless the owner chose it off."""
    row = c.execute("SELECT power_mode FROM devices WHERE id=?", (device_id,)).fetchone()
    if row and row["power_mode"] == "awake":
        return False
    send_text(c, device_id, PWRMD_SAVE)
    return True


def send_text(c, device_id, text):
    """Send an SMS-style command (e.g. STATUS#) over the mobile data link instead of SMS.

    Traccar wraps a `custom` command in the tracker's own protocol (for GT06 an
    "online command" packet), so it reaches the device in a second or two, costs no
    SMS, and the reply comes back through Traccar. It only works while the tracker is
    connected; when it is not, the app falls back to a normal SMS.

    If the text contains multiple commands joined by # (e.g. SERVER,0,...#SERVER,1,...#),
    each one is sent separately with a small pause in between."""
    text = (text or "").strip()
    if not text:
        raise TraccarError("Empty command.")
    if is_blocked(text):
        raise BlockedCommand("Restart and reset commands are not sent from TagTrail. Send it by SMS yourself if you really need it.")
    tc = client(c)
    if tc is None:
        raise TraccarError("GPS trackers are not switched on in Settings.")
    uid = unique_id(device_id)
    match = next((d for d in tc.devices() if str(d.get("uniqueId")) == uid), None)
    if not match:
        raise TraccarError("Traccar does not know this tracker any more.")
    if match.get("status") != "online":
        raise TraccarError("The tracker is not connected to the internet right now - send it by SMS instead.")
    # Split multi-command strings: "SERVER,0,...#SERVER,1,...#" → two commands
    parts = [p.strip() + "#" for p in text.split("#") if p.strip()]
    for part in parts:
        if len(part) > 160:
            raise TraccarError("Command too long.")
        tc.send_command(match.get("id"), "custom", {"data": part})
        if len(parts) > 1:
            time.sleep(2)      # give the tracker time to process each command
    t1 = _timer_sent(c, device_id, text)
    if t1 and t1 != on_seconds(c):                  # sent by hand: from now on this is the interval to keep
        db.set_settings(c, {"gps_on_sec": t1})
    return True


def send_command(c, device_id, key):
    """Ask a GPS tracker to do something, through Traccar."""
    if key not in COMMANDS:
        raise TraccarError("Unknown command.")
    tc = client(c)
    if tc is None:
        raise TraccarError("Traccar is not switched on in Settings.")
    uid = unique_id(device_id)
    match = next((d for d in tc.devices() if str(d.get("uniqueId")) == uid), None)
    if not match:
        raise TraccarError("Traccar does not know this tracker any more.")
    tc.send_command(match.get("id"), COMMANDS[key][1])
    return COMMANDS[key][0]
