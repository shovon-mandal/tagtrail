"""
What a device is doing right now: one answer for every screen, the home screen widget and the parked guard.

A tracker is heard in three ways, each with its own delay: its positions (every few seconds with the engine on,
hardly ever when parked), its answer to STATUS# (engine, GPS, power; only when TagTrail asks) and Traccar's word
on the connection. When every label weighs these by itself, two of them disagree, and "Riding, 40 km/h" stays for
as long as nothing newer comes. So it is decided here, once:

  - the newest word wins, and it is believed only for as long as it can still be true;
  - what is not known is said to be not known, with what was known last;
  - in doubt the tracker is asked (`ask`, see gps._ask_in_doubt), so a doubt lasts seconds and not ten minutes.

    key       riding    on the way (engine on, or a tracker that never tells)
              idle      the engine is on and it stands, or nothing says that it moves
              checking  it moves, but the last word on the engine was "off": being asked
              stopped   its reports have stopped and the engine is not known yet: being asked
              parked    the engine is off
              moved     moved while parked: an alert was raised (events.moved_alert) and the engine was not on since
              away      riding without the owner's phone (events.away_events)
              lost      nothing can be said about now. `was`: riding, on or parked, the last that was known
              none      never heard
    a tag:    moving, still, seen (some time ago), old (longer than silent_hours), none
"""
import json
import time
import zlib

import analysis
import db

RIDE_KMH = 3          # slower than this is a GPS that wobbles, or a bike at a red light
PUSH_KMH = 6          # with the engine off it takes more to call it moving (gps.PARK_MOVE_KMH)
WORD_S = 180          # an answer about a running engine is believed this long when no positions come with it
TRUST_S = 90          # the engine flag in a position is wrong on some GT06 clones: a STATUS# answer outweighs it this long
MOVED_S = 900         # a move while parked is the headline for this long, after that it is a note
GPS_AWAKE_S = 300     # with the engine off the GPS wakes for a few minutes only
BEAT_S = 330          # connected, it says something at least this often
BLIND_S = 300         # no answer from Traccar for this long: TagTrail itself sees nothing


def look(c, device_id=None):
    """{device id: now()} for the devices on the page, or for one."""
    status, settings, out = db.get_status(c), db.get_settings(c), {}
    for r in c.execute("SELECT id, source, state, config, gps_status, gps_heard FROM devices "
                       "WHERE removed=0 AND archived=0 AND (? IS NULL OR id=?)", (device_id, device_id)).fetchall():
        d = dict(r)
        for k in ("state", "config"):
            d[k] = _json(d[k])
        p = c.execute("SELECT ts, lat, lon, speed, extra FROM points WHERE device_id=? ORDER BY ts DESC LIMIT 1", (d["id"],)).fetchone()
        d["last"] = dict(p, extra=_json(p["extra"])) if p else None
        out[d["id"]] = now(c, d, status, settings)
    return out


def signature(c):
    """A number that changes when a label would. /api/status carries it, so an open page looks again when the tracker
    has answered, and also when nothing came and only time has passed."""
    told = [[did, n["key"], n.get("engine"), n.get("since"), n.get("moved_at"), n.get("moving"), n.get("said"),
             (n.get("net") or {}).get("key"), (n.get("gps") or {}).get("key")] for did, n in sorted(look(c).items())]
    return zlib.crc32(json.dumps(told).encode())


def now(c, d, status=None, settings=None):
    """The answer for one device: a row of `devices` with state and config read, and `last`, its newest point."""
    status = db.get_status(c) if status is None else status
    settings = db.get_settings(c) if settings is None else settings
    return (_tracker if d.get("source") == "gps" else _tag)(c, d, int(time.time()), status, settings)


# ---------------------------------------------------------------- a tag
def _tag(c, d, at, status, settings):
    ts = (d.get("last") or {}).get("ts")
    if not ts:
        return {"at": at, "key": "none", "heard": None}
    if at - ts > _num(settings.get("silent_hours"), 12) * 3600:
        key = "old"
    elif at - ts > 1800:
        key = "seen"
    else:
        p = c.execute("SELECT lat, lon, accuracy FROM points WHERE device_id=? AND ts>? AND lat IS NOT NULL ORDER BY ts",
                      (d["id"], at - 1800)).fetchall()
        far = len(p) > 1 and analysis.haversine(p[0]["lat"], p[0]["lon"], p[-1]["lat"], p[-1]["lon"])
        key = "moving" if far and far > max(150, (p[0]["accuracy"] or 50) + (p[-1]["accuracy"] or 50)) else "still"
    return {"at": at, "key": key, "heard": ts}


# ---------------------------------------------------------------- a tracker
def _tracker(c, d, at, status, settings):
    import events
    import gps
    did, st, cfg, last = d["id"], d.get("state") or {}, d.get("config") or {}, d.get("last") or {}
    x, t, speed = last.get("extra") or {}, last.get("ts") or 0, last.get("speed") or 0
    every, said = cfg.get("t1") or gps.on_seconds(c), st.get("ts") or 0
    t2 = _num(cfg.get("t2"), 0)
    fresh = 3 * every + 45                        # three reports missed, and the time one needs to get here
    flag = _flag(c, did, last, at)
    engine, word = _engine(st, flag)
    live = last.get("lat") is not None and x.get("valid") is not False and at - t <= fresh
    rides = live and speed >= RIDE_KMH
    reply = c.execute("SELECT MAX(ts) FROM tracker_replies WHERE device_id=?", (did,)).fetchone()[0]
    heard = min(at, max(t, said, d.get("gps_heard") or 0, reply or 0)) or None

    asked = _num(status.get(f"status_ask_{did}"), 0)
    if engine is False and rides and t > word and _no_answer(c, did, at, word):
        engine = None                             # it rides for minutes and does not answer: the old "off" is worth nothing
    since = _since(c, did, engine, st, flag, last, every, t2)
    net = _net(d, at, _num(status.get("conn_checked"), 0), heard, engine, rides or (engine is None and speed >= RIDE_KMH), fresh, t2, st)
    dark = net in ("silent", "flat", "unknown")
    moved_at, just, away = _alarms(c, did, at, since if engine is False else None, status)
    away = away and (rides or (live and engine is not False))

    was = None
    if not heard:
        key = "none"
    elif away:
        key = "away"
    elif just and engine is not True:
        key = "moved"
    elif dark:
        key = "lost"
        was = "parked" if engine is False or (engine is None and speed < RIDE_KMH) else "riding" if speed >= RIDE_KMH and t >= word else "on"
    elif engine is False and rides and speed >= PUSH_KMH and t > word:
        key = "checking"
    elif engine is False:
        key = "parked"
    elif rides:
        key = "riding"
    elif engine is None:
        key = "stopped" if speed >= RIDE_KMH and at - t <= MOVED_S else "parked"
    elif at - t <= fresh or at - word <= WORD_S:
        key = "idle"
    else:
        key = "stopped"
    if key == "stopped" and engine and net == "online" and at - max(t, word) > MOVED_S:
        key, engine, since = "parked", None, None          # connected, no ride for a quarter of an hour, and no answer
    if key == "stopped":
        was = "riding" if speed >= RIDE_KMH else "on"

    g = _gps(st, last, live, rides, engine, every, fresh, at, dark or net == "gap", settings)
    # no report since the last word, or a word that says nothing about now any more: the tracker should be asked
    ask = key == "checking" \
        or (engine is True and at - t > max(40, 3 * every) and at - said > (60 if said < t + 30 else WORD_S)) \
        or (engine is False and st.get("gps") in ("fixed", "on") and at - said > GPS_AWAKE_S and g["key"] == "unknown" and asked < said)
    return {"at": at, "key": key, "was": was, "engine": engine, "since": since, "said": said or None, "heard": heard,
            "seen": t or None, "speed": speed if live else None, "live": live, "moving": rides, "moved_at": moved_at,
            "guard": engine is False and not dark and settings.get("guard_enabled", "1") == "1",
            "key_wired": events.key_wired(c, did, settings), "net": {"key": net, "t2": t2 or None}, "gps": g, "ask": bool(ask)}


def _engine(st, flag):
    """(on, off or None, when that was said): the newest word. STATUS# is the tracker's own answer; the flag that some
    trackers put in every position is quicker, but not to be trusted against a fresh answer."""
    said, told = st.get("acc"), st.get("ts") or 0
    if said is None or (flag[0] is not None and flag[1] - told > TRUST_S):
        return flag
    return bool(said), max(told, flag[1]) if flag[0] == said else told


def _flag(c, did, last, at):
    """(on or off, when) by the newest position that says so. Many trackers never do."""
    import features
    v = (last.get("extra") or {}).get("ignition")
    if v is not None:
        return bool(v), last["ts"]
    if not last or not features._ever(c, did, "ignition", at):
        return None, 0
    r = c.execute("SELECT ts, extra FROM points WHERE device_id=? AND ts>? AND extra LIKE '%\"ignition\":%' ORDER BY ts DESC LIMIT 1",
                  (did, at - 30 * 86400)).fetchone()
    return (bool(_json(r["extra"]).get("ignition")), r["ts"]) if r else (None, 0)


def _no_answer(c, did, at, word):
    """Has it been moving for three minutes since the last word on the engine?"""
    return c.execute("SELECT 1 FROM points WHERE device_id=? AND ts BETWEEN ? AND ? AND speed>=? LIMIT 1",
                     (did, max(word + 1, at - 900), at - 180, PUSH_KMH)).fetchone() is not None


_SINCE = {}           # (database, device) -> (what it was worked out for, the answer): it only changes with a new report


def _since(c, did, engine, st, flag, last, every, t2):
    """When the key was really turned. TagTrail asks STATUS# now and then, so the first answer with the new state comes
    late, sometimes ten minutes. The reports know it better: with the engine on they come every few seconds."""
    if engine is None or not last:
        return None
    told = st.get("acc_since") if st.get("acc") == engine else None
    k, want = (db.DB_PATH, did), (engine, told, last["ts"], flag)
    if _SINCE.get(k, (None,))[0] != want:
        _SINCE[k] = (want, _turned(c, did, engine, told, flag, last["ts"], every, t2))
    return _SINCE[k][1]


def _turned(c, did, engine, told, flag, newest, every, t2):
    if flag[0] == engine:                         # every position says it: the first one after the other state
        words = '%"ignition":' + ("true%", "false%")[engine], '%"ignition":' + ("false%", "true%")[engine]
        other = c.execute("SELECT ts FROM points WHERE device_id=? AND ts BETWEEN ? AND ? AND extra LIKE ? ORDER BY ts DESC LIMIT 1",
                          (did, flag[1] - 30 * 86400, flag[1], words[0])).fetchone()
        first = other and c.execute("SELECT ts FROM points WHERE device_id=? AND ts>? AND extra LIKE ? ORDER BY ts LIMIT 1",
                                    (did, other["ts"], words[1])).fetchone()
        if first:
            return first["ts"]
    if not told:
        return None
    if not engine:                                # a ride that no answer saw (no network) ended the old "off" as well
        late = c.execute("SELECT ts FROM points WHERE device_id=? AND ts>? AND speed>=10 ORDER BY ts DESC LIMIT 5",
                         (did, max(told, newest - 2 * 86400))).fetchall()
        if len(late) == 5 and late[0]["ts"] - late[-1]["ts"] < 600 and not c.execute(
                "SELECT 1 FROM alerts WHERE device_id=? AND ts>? AND event IN ('parkmove','parkmovelow','parkmine','away') LIMIT 1", (did, told)).fetchone():
            told = late[0]["ts"] + 1
    step = 2 * every + 5                          # two reports this close: the engine was running
    quick = not t2 or t2 > step                   # parked it reports less often, so the rhythm alone tells
    fast = lambda p: (p["speed"] or 0) >= RIDE_KMH
    runs = []
    for p in c.execute("SELECT ts, speed FROM points WHERE device_id=? AND ts BETWEEN ? AND ? ORDER BY ts", (did, told - 1200, told + 5)):
        gap = p["ts"] - runs[-1][-1]["ts"] if runs else 86400
        if gap <= step or (engine and gap <= 300 and fast(runs[-1][-1])):      # or a stretch of a ride without a signal
            runs[-1].append(p)
        else:
            runs.append([p])
    runs = [r for r in ([p for p in r if quick or fast(p)] for r in runs) if len(r) > 1]
    if not runs:
        return told
    if engine:
        return runs[-1][0]["ts"] if told - runs[-1][-1]["ts"] <= 60 else told
    return min(told, runs[-1][-1]["ts"])


def _net(d, at, checked, heard, engine, rode, fresh, t2, st):
    """online, quiet (parked: it drops the link between two reports), gap (riding without a signal), flat (its own battery
    was nearly empty), silent (longer than normal: off, or no signal) or unknown (TagTrail itself cannot see)."""
    if at - checked > BLIND_S or not heard:
        return "unknown" if at - checked > BLIND_S else "online" if d.get("gps_status") == "online" else "silent"
    quiet, parked, own = at - heard, engine is False or (engine is None and not rode), st.get("source") == "battery"
    if d.get("gps_status") == "online" and (parked or quiet <= BEAT_S):
        return "online"
    if not parked and quiet <= fresh:
        return "online"
    if parked and quiet < (2 * t2 + 300 if own else t2 + 900):      # the same limits as gps._watch_connection
        return "quiet"
    if not parked and quiet < t2 + 900:
        return "gap"
    return "flat" if engine is False and own and (st.get("volts") or 9) < 3.65 else "silent"


def _gps(st, last, live, rides, engine, every, fresh, at, dark, settings):
    """Is its GPS on? A real fix since the last answer says yes. Asleep, some trackers repeat their last spot as if it
    were new, so after "off" only a moving one counts, or one that comes with the engine on."""
    x, t, told, said = last.get("extra") or {}, last.get("ts") or 0, st.get("ts") or 0, st.get("gps")
    no = {"key": "unknown", "sats": None, "ts": max(t, told) or None}
    if dark:
        return no
    fix = last.get("lat") is not None and x.get("valid") is not False and x.get("src") != "where" and t > (told if said else 0) \
        and at - t <= (fresh if said else max(300, 3 * every)) and (said != "off" or rides or (engine is True and live))
    if fix:
        return {"key": "on", "sats": x.get("sat"), "ts": t}
    if said == "off":
        return {"key": "off", "sats": None, "ts": told}
    if said in ("fixed", "on"):
        poll = max(_num(settings.get("status_poll_minutes"), 10) * 60, 1800 if st.get("source") == "battery" else 0)
        always = engine is False and st.get("gps_since") and told - st["gps_since"] >= 240      # it does not sleep at all
        if at - told < (2 * poll + 300 if always else GPS_AWAKE_S if engine is False else BEAT_S):
            return {"key": "on" if said == "fixed" else "searching", "sats": st.get("sats"), "ts": told}
    return no


def _alarms(c, did, at, since, status):
    """(its last move in this parking, whether a move is the headline now, whether this ride is without the owner).
    since: the key was turned off then; what was before that belongs to the ride."""
    ride = _json(status.get(f"away_{did}")).get("ride") or at - 600
    away = c.execute("SELECT 1 FROM alerts WHERE device_id=? AND ts>=? AND event='away' LIMIT 1",
                     (did, min(ride - 120, at - 600))).fetchone() is not None
    moved = c.execute("SELECT MAX(ts) FROM alerts WHERE device_id=? AND ts>? AND event IN ('parkmove','parkmovelow','watch')",
                      (did, since or at - MOVED_S)).fetchone()[0]
    return moved, bool(moved) and moved > at - MOVED_S, away


def _json(raw):
    try:
        v = json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        v = {}
    return v if isinstance(v, dict) else {}


def _num(v, default):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default
